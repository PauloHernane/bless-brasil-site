#!/usr/bin/env python3
"""Contas do jogador Bless Brasil: site <-> APK.

Uma conta unica liga o perfil do site aos servidores Brasilia (SA-MP)
e RJ (jogo proprio/Render). O site usa sessao web em cookie HttpOnly;
o APK nunca recebe nem guarda a senha: ele pareia com um codigo curto
de uso unico gerado no site e passa a usar um token rotativo proprio.

Seguranca:
- Senha somente como PBKDF2-HMAC-SHA256 com salt aleatorio.
- Tokens de sessao, codigos de pareamento e codigos de recuperacao
  somente como hash SHA-256 no banco; o valor cru aparece uma vez.
- Rate limit por IP (hash) + identificador nas rotas sensiveis.
- Perfil devolve apenas dados do proprio jogador: diamantes,
  processos em que o nick e acusado e tickets abertos pelo nick.
- Registro duravel no Discord (canal de logs/staff) somente com
  conta_id, nick e servidor. Nunca email, senha, codigo ou token.

ATENCAO Render free: o SQLite fica em disco efemero e pode sumir em
deploy/restart. O Discord guarda o rastro dos eventos, mas nao e um
banco de contas: para contas permanentes e preciso disco persistente
ou banco externo. A pagina da conta avisa isso ao jogador.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import string
import threading
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("CONTAS_JOGADOR_DB_PATH",
                              STATE / "contas-jogador.db"))
_trava = threading.Lock()

SERVIDORES = {
    "brasilia": "Brasília",
    "rj": "RJ",
}
NICK_OK = re.compile(r"^[A-Za-z0-9_.\[\]]{3,24}$")
EMAIL_OK = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
ALFABETO_CODIGO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PBKDF2_ITERACOES = 310000
SESSAO_WEB_SEG = 12 * 3600
SESSAO_APK_SEG = 30 * 24 * 3600
CODIGO_APK_SEG = 10 * 60
CODIGO_RESET_SEG = 30 * 60
CANAL_LOGS_PADRAO = "1586131476238569523"


class ErroConta(Exception):
    def __init__(self, status, mensagem, retry_after=None):
        super().__init__(mensagem)
        self.status = status
        self.mensagem = mensagem
        self.retry_after = retry_after


def _agora():
    return int(time.time())


def _hash_valor(valor):
    return hashlib.sha256(str(valor).encode()).hexdigest()


def _normalizar_codigo(codigo):
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def _gerar_codigo(tamanho=8):
    bruto = "".join(secrets.choice(ALFABETO_CODIGO)
                    for _ in range(tamanho))
    meio = tamanho // 2
    return f"{bruto[:meio]}-{bruto[meio:]}"


def _hash_senha(senha):
    salt = secrets.token_bytes(16)
    derivado = hashlib.pbkdf2_hmac(
        "sha256", senha.encode(), salt, PBKDF2_ITERACOES)
    return (f"pbkdf2_sha256${PBKDF2_ITERACOES}$"
            f"{salt.hex()}${derivado.hex()}")


def _conferir_senha(senha, guardado):
    try:
        algo, iteracoes, salt_hex, hash_hex = str(guardado).split("$")
        if algo != "pbkdf2_sha256":
            return False
        calculado = hashlib.pbkdf2_hmac(
            "sha256", str(senha).encode(), bytes.fromhex(salt_hex),
            int(iteracoes))
        return hmac.compare_digest(calculado.hex(), hash_hex)
    except Exception:
        return False


# Hash descartavel para o login nao revelar, pelo tempo de resposta,
# se o identificador existe ou nao.
_HASH_DESCARTAVEL = _hash_senha(secrets.token_urlsafe(24))


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS contas_jogador(
        id TEXT PRIMARY KEY,
        nick TEXT NOT NULL,
        nick_norm TEXT NOT NULL UNIQUE,
        email TEXT NOT NULL,
        email_norm TEXT NOT NULL UNIQUE,
        senha_hash TEXT NOT NULL,
        servidor_principal TEXT NOT NULL DEFAULT 'brasilia',
        status TEXT NOT NULL DEFAULT 'ATIVA',
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL,
        ultimo_login_em INTEGER);
    CREATE TABLE IF NOT EXISTS conta_servidores(
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        servidor TEXT NOT NULL,
        nick TEXT NOT NULL,
        nick_norm TEXT NOT NULL,
        criado_em INTEGER NOT NULL,
        ultimo_login_em INTEGER,
        PRIMARY KEY(conta_id, servidor),
        UNIQUE(servidor, nick_norm));
    CREATE TABLE IF NOT EXISTS conta_sessoes(
        token_hash TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        tipo TEXT NOT NULL,
        servidor TEXT,
        dispositivo TEXT,
        csrf_hash TEXT,
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        ultimo_uso_em INTEGER,
        revogada_em INTEGER);
    CREATE TABLE IF NOT EXISTS conta_codigos_apk(
        codigo_hash TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        servidor TEXT NOT NULL,
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        usado_em INTEGER);
    CREATE TABLE IF NOT EXISTS conta_codigos_recuperacao(
        codigo_hash TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        tipo TEXT NOT NULL DEFAULT 'recuperacao',
        criado_em INTEGER NOT NULL,
        expira_em INTEGER,
        usado_em INTEGER);
    CREATE TABLE IF NOT EXISTS conta_recuperacao_pedidos(
        id TEXT PRIMARY KEY,
        conta_id TEXT,
        status TEXT NOT NULL DEFAULT 'ABERTO',
        criado_em INTEGER NOT NULL,
        resolvido_em INTEGER);
    CREATE TABLE IF NOT EXISTS conta_tentativas(
        chave_hash TEXT NOT NULL,
        criado_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_conta_tentativas
        ON conta_tentativas(chave_hash, criado_em);
    CREATE INDEX IF NOT EXISTS idx_conta_sessoes_conta
        ON conta_sessoes(conta_id, revogada_em, expira_em);
    """)
    return con


def _validar_nick(nick):
    nick = str(nick or "").strip()
    if not NICK_OK.match(nick):
        raise ErroConta(
            400, "nick invalido: use 3 a 24 letras, numeros, _ . [ ]")
    return nick


def _validar_email(email):
    email = str(email or "").strip().lower()
    if len(email) > 254 or not EMAIL_OK.match(email):
        raise ErroConta(400, "email invalido")
    return email


def _validar_senha(senha):
    senha = str(senha or "")
    if len(senha) < 10 or len(senha) > 128:
        raise ErroConta(400, "a senha precisa ter de 10 a 128 caracteres")
    return senha


def _validar_servidor(servidor):
    servidor = str(servidor or "brasilia").strip().lower()
    if servidor not in SERVIDORES:
        raise ErroConta(400, "servidor invalido: use brasilia ou rj")
    return servidor


def _limitar(acao, ip, identificador, maximo, janela_seg):
    chave = _hash_valor(f"{acao}|{ip or ''}|{str(identificador or '').lower()}")
    agora = _agora()
    with _trava, _con() as con:
        con.execute("DELETE FROM conta_tentativas WHERE criado_em<?",
                    (agora - 86400,))
        total = con.execute(
            "SELECT COUNT(*) AS n FROM conta_tentativas "
            "WHERE chave_hash=? AND criado_em>=?",
            (chave, agora - janela_seg)).fetchone()["n"]
        if total >= maximo:
            raise ErroConta(
                429, "muitas tentativas; aguarde e tente de novo",
                retry_after=janela_seg)
        con.execute(
            "INSERT INTO conta_tentativas(chave_hash,criado_em) VALUES(?,?)",
            (chave, agora))


def _mascarar_email(email):
    usuario, _, dominio = str(email or "").partition("@")
    if not dominio:
        return ""
    visivel = usuario[:2] if len(usuario) > 2 else usuario[:1]
    return f"{visivel}***@{dominio}"


def _registrar_discord(evento, conta_id="", nick="", servidor=""):
    """Rastro duravel sem dado sensivel. Falha aqui nao quebra a conta."""
    if os.environ.get("CONTAS_DISCORD_LOG", "1") == "0":
        return False
    token = os.environ.get("DISCORD_BOT_TOKEN", "")
    canal = (os.environ.get("DISCORD_CONTAS_LOG_CHANNEL_ID")
             or os.environ.get("DISCORD_IA_LOG_CHANNEL_ID")
             or CANAL_LOGS_PADRAO)
    if not token or not canal:
        return False
    texto = (f"👤 **CONTA SITE/APK — {evento}**\n"
             f"Conta: `{conta_id or '-'}` · Nick: **{nick or '-'}** · "
             f"Servidor: **{SERVIDORES.get(servidor, servidor or '-')}**\n"
             "Sem email/senha/codigo/token neste registro.")

    def enviar():
        try:
            req = urllib.request.Request(
                f"https://discord.com/api/v10/channels/{canal}/messages",
                data=json.dumps({
                    "content": texto[:1900],
                    "allowed_mentions": {"parse": []},
                }).encode(),
                method="POST")
            req.add_header("Authorization", "Bot " + token)
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "BlessBrasilContas/1.0")
            with urllib.request.urlopen(req, timeout=10):
                pass
        except Exception:
            pass

    threading.Thread(target=enviar, daemon=True,
                     name="conta-discord-log").start()
    return True


def _nova_sessao(con, conta_id, tipo, servidor=None, dispositivo=""):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24) if tipo == "web" else ""
    validade = SESSAO_WEB_SEG if tipo == "web" else SESSAO_APK_SEG
    agora = _agora()
    con.execute(
        "INSERT INTO conta_sessoes(token_hash,conta_id,tipo,servidor,"
        "dispositivo,csrf_hash,criado_em,expira_em,ultimo_uso_em) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (_hash_valor(token), conta_id, tipo, servidor,
         str(dispositivo or "")[:80], _hash_valor(csrf) if csrf else None,
         agora, agora + validade, agora))
    return token, csrf, agora + validade


def _gerar_codigos_recuperacao(con, conta_id, quantidade=6):
    codigos = []
    agora = _agora()
    for _ in range(quantidade):
        codigo = "BBR-REC-" + _gerar_codigo(8)
        con.execute(
            "INSERT INTO conta_codigos_recuperacao(codigo_hash,conta_id,"
            "tipo,criado_em) VALUES(?,?,?,?)",
            (_hash_valor(_normalizar_codigo(codigo)), conta_id,
             "recuperacao", agora))
        codigos.append(codigo)
    return codigos


def _conta_por_identificador(con, identificador):
    ident = str(identificador or "").strip().lower()
    if not ident:
        return None
    return con.execute(
        "SELECT * FROM contas_jogador WHERE email_norm=? OR nick_norm=?",
        (ident, ident)).fetchone()


def _perfis(con, conta_id):
    rows = con.execute(
        "SELECT servidor,nick,criado_em,ultimo_login_em "
        "FROM conta_servidores WHERE conta_id=? ORDER BY servidor",
        (conta_id,)).fetchall()
    return [{
        "servidor": r["servidor"],
        "servidor_nome": SERVIDORES.get(r["servidor"], r["servidor"]),
        "nick": r["nick"],
        "criado_em": r["criado_em"],
        "ultimo_login_em": r["ultimo_login_em"],
    } for r in rows]


def _diamantes_perfil(nick, servidor):
    try:
        import diamantes
        dados = diamantes.saldo(nick, servidor)
        return {
            "saldo": dados.get("saldo", 0),
            "historico": (dados.get("historico") or [])[:10],
        }
    except Exception:
        return {"saldo": 0, "historico": []}


def _ler_sqlite_externo(caminho, consulta, parametros):
    caminho = Path(caminho)
    if not caminho.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(consulta, parametros)]
        finally:
            con.close()
    except Exception:
        return []


def _processos_do_nick(nick):
    caminho = Path(os.environ.get(
        "CARTORIO_DB", STATE / "cartorio-justica.db"))
    return _ler_sqlite_externo(
        caminho,
        "SELECT numero,acusado,status,veredito,crime,pena_min,multa,"
        "apelo_status,criado_em,decidido_em FROM processos_prova "
        "WHERE acusado=? COLLATE NOCASE ORDER BY criado_em DESC LIMIT 20",
        (nick,))


def _tickets_do_nick(nick):
    caminho = Path(os.environ.get(
        "DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
    rows = _ler_sqlite_externo(
        caminho,
        "SELECT id,tipo,nick,prioridade,status,protocolo,origem,"
        "criado_em,atualizado_em FROM tickets_players "
        "WHERE nick=? COLLATE NOCASE ORDER BY criado_em DESC LIMIT 20",
        (nick,))
    for row in rows:
        protocolo = row.get("protocolo")
        row["protocolo_texto"] = (
            f"PROTOCOLO Nº {int(protocolo):04d}" if protocolo else row["id"])
    return rows


def perfil(conta_id):
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (conta_id,)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        perfis = _perfis(con, conta_id)
        sessoes = con.execute(
            "SELECT tipo,servidor,dispositivo,criado_em,expira_em,"
            "ultimo_uso_em FROM conta_sessoes WHERE conta_id=? "
            "AND revogada_em IS NULL AND expira_em>? "
            "ORDER BY ultimo_uso_em DESC LIMIT 20",
            (conta_id, _agora())).fetchall()
    for item in perfis:
        item["diamantes"] = _diamantes_perfil(item["nick"], item["servidor"])
        item["processos"] = _processos_do_nick(item["nick"])
        item["tickets"] = _tickets_do_nick(item["nick"])
    return {
        "conta": {
            "id": conta["id"],
            "nick": conta["nick"],
            "email_mascarado": _mascarar_email(conta["email"]),
            "servidor_principal": conta["servidor_principal"],
            "servidor_principal_nome": SERVIDORES.get(
                conta["servidor_principal"], conta["servidor_principal"]),
            "status": conta["status"],
            "criado_em": conta["criado_em"],
            "ultimo_login_em": conta["ultimo_login_em"],
        },
        "perfis": perfis,
        "sessoes": [dict(s) for s in sessoes],
        "aviso_banco": (
            "Banco atual em SQLite no Render free: pode reiniciar em "
            "deploy/restart. Guarde os codigos de recuperacao."),
    }


def registrar(nick, email, senha, servidor="brasilia", ip=""):
    nick = _validar_nick(nick)
    email = _validar_email(email)
    senha = _validar_senha(senha)
    servidor = _validar_servidor(servidor)
    _limitar("cadastro", ip, email, 5, 3600)
    conta_id = "BBR-ACC-" + "".join(
        secrets.choice(ALFABETO_CODIGO) for _ in range(8))
    agora = _agora()
    try:
        with _trava, _con() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "INSERT INTO contas_jogador(id,nick,nick_norm,email,"
                "email_norm,senha_hash,servidor_principal,criado_em,"
                "atualizado_em,ultimo_login_em) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (conta_id, nick, nick.lower(), email, email,
                 _hash_senha(senha), servidor, agora, agora, agora))
            con.execute(
                "INSERT INTO conta_servidores(conta_id,servidor,nick,"
                "nick_norm,criado_em,ultimo_login_em) VALUES(?,?,?,?,?,?)",
                (conta_id, servidor, nick, nick.lower(), agora, agora))
            codigos = _gerar_codigos_recuperacao(con, conta_id)
            token, csrf, expira = _nova_sessao(con, conta_id, "web")
            con.commit()
    except sqlite3.IntegrityError:
        raise ErroConta(409, "nick ou email ja esta em uso")
    _registrar_discord("conta criada", conta_id, nick, servidor)
    return {
        "ok": True,
        "csrf": csrf,
        "sessao_expira_em": expira,
        "codigos_recuperacao": codigos,
        "aviso_codigos": "Guarde estes codigos agora: eles nao aparecem de novo.",
        "perfil": perfil(conta_id),
        "_sessao_token": token,
    }


def login(identificador, senha, ip=""):
    identificador = str(identificador or "").strip()
    senha = str(senha or "")
    _limitar("login", ip, identificador, 10, 900)
    with _trava, _con() as con:
        conta = _conta_por_identificador(con, identificador)
        hash_guardado = conta["senha_hash"] if conta else _HASH_DESCARTAVEL
        if not conta or conta["status"] != "ATIVA" or not _conferir_senha(
                senha, hash_guardado):
            raise ErroConta(401, "login ou senha incorretos")
        agora = _agora()
        con.execute(
            "UPDATE contas_jogador SET ultimo_login_em=?,atualizado_em=? "
            "WHERE id=?", (agora, agora, conta["id"]))
        token, csrf, expira = _nova_sessao(con, conta["id"], "web")
        con.commit()
    return {
        "ok": True,
        "csrf": csrf,
        "sessao_expira_em": expira,
        "perfil": perfil(conta["id"]),
        "_sessao_token": token,
    }


def autenticar(token, tipo=None):
    token = str(token or "").strip()
    if not token:
        raise ErroConta(401, "faca login")
    with _trava, _con() as con:
        sessao = con.execute(
            "SELECT s.*,c.nick,c.status FROM conta_sessoes s "
            "JOIN contas_jogador c ON c.id=s.conta_id "
            "WHERE s.token_hash=?", (_hash_valor(token),)).fetchone()
        if (not sessao or sessao["revogada_em"] is not None
                or sessao["expira_em"] <= _agora()
                or sessao["status"] != "ATIVA"
                or (tipo and sessao["tipo"] != tipo)):
            raise ErroConta(401, "sessao expirada; faca login de novo")
        con.execute(
            "UPDATE conta_sessoes SET ultimo_uso_em=? WHERE token_hash=?",
            (_agora(), _hash_valor(token)))
        con.commit()
        return dict(sessao)


def sessao_web(token):
    auth = autenticar(token, "web")
    csrf = secrets.token_urlsafe(24)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_sessoes SET csrf_hash=? WHERE token_hash=?",
            (_hash_valor(csrf), _hash_valor(token)))
        con.commit()
    return {"logado": True, "csrf": csrf,
            "sessao_expira_em": auth["expira_em"],
            "perfil": perfil(auth["conta_id"])}


def conferir_csrf(auth, csrf):
    esperado = auth.get("csrf_hash") or ""
    if not esperado or not hmac.compare_digest(
            _hash_valor(str(csrf or "")), esperado):
        raise ErroConta(403, "token CSRF invalido; recarregue a pagina")


def logout(token):
    autenticar(token)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE token_hash=?",
            (_agora(), _hash_valor(token)))
        con.commit()
    return {"ok": True}


def adicionar_servidor(conta_id, servidor, nick):
    servidor = _validar_servidor(servidor)
    nick = _validar_nick(nick)
    agora = _agora()
    try:
        with _trava, _con() as con:
            con.execute("BEGIN IMMEDIATE")
            existente = con.execute(
                "SELECT nick FROM conta_servidores WHERE conta_id=? "
                "AND servidor=?", (conta_id, servidor)).fetchone()
            if existente:
                if existente["nick"].lower() != nick.lower():
                    raise ErroConta(
                        409, "este servidor ja tem outro nick vinculado")
            else:
                con.execute(
                    "INSERT INTO conta_servidores(conta_id,servidor,nick,"
                    "nick_norm,criado_em) VALUES(?,?,?,?,?)",
                    (conta_id, servidor, nick, nick.lower(), agora))
            con.commit()
    except sqlite3.IntegrityError:
        raise ErroConta(409, "este nick ja esta vinculado a outra conta")
    _registrar_discord("servidor vinculado", conta_id, nick, servidor)
    return {"ok": True, "perfil": perfil(conta_id)}


def trocar_senha(conta_id, senha_atual, nova_senha, token_atual=""):
    nova_senha = _validar_senha(nova_senha)
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (conta_id,)).fetchone()
        if not conta or not _conferir_senha(
                str(senha_atual or ""), conta["senha_hash"]):
            raise ErroConta(401, "senha atual incorreta")
        agora = _agora()
        con.execute(
            "UPDATE contas_jogador SET senha_hash=?,atualizado_em=? "
            "WHERE id=?", (_hash_senha(nova_senha), agora, conta_id))
        if token_atual:
            con.execute(
                "UPDATE conta_sessoes SET revogada_em=? WHERE conta_id=? "
                "AND token_hash<>? AND revogada_em IS NULL",
                (agora, conta_id, _hash_valor(token_atual)))
        else:
            con.execute(
                "UPDATE conta_sessoes SET revogada_em=? WHERE conta_id=? "
                "AND revogada_em IS NULL", (agora, conta_id))
        con.commit()
    _registrar_discord("senha trocada", conta_id, conta["nick"],
                       conta["servidor_principal"])
    return {"ok": True, "outras_sessoes_revogadas": True}


def gerar_codigo_apk(conta_id, servidor):
    servidor = _validar_servidor(servidor)
    with _trava, _con() as con:
        perfil_servidor = con.execute(
            "SELECT nick FROM conta_servidores WHERE conta_id=? "
            "AND servidor=?", (conta_id, servidor)).fetchone()
        if not perfil_servidor:
            raise ErroConta(
                400, "vincule primeiro um nick neste servidor")
        agora = _agora()
        con.execute(
            "UPDATE conta_codigos_apk SET usado_em=? WHERE conta_id=? "
            "AND usado_em IS NULL", (agora, conta_id))
        codigo = _gerar_codigo(8)
        con.execute(
            "INSERT INTO conta_codigos_apk(codigo_hash,conta_id,servidor,"
            "criado_em,expira_em) VALUES(?,?,?,?,?)",
            (_hash_valor(_normalizar_codigo(codigo)), conta_id, servidor,
             agora, agora + CODIGO_APK_SEG))
        con.commit()
    return {
        "ok": True,
        "codigo": codigo,
        "servidor": servidor,
        "servidor_nome": SERVIDORES[servidor],
        "nick": perfil_servidor["nick"],
        "expira_em": agora + CODIGO_APK_SEG,
        "validade_seg": CODIGO_APK_SEG,
        "instrucao": "No APK, toque CONECTAR CONTA DO SITE e digite este codigo.",
    }


def parear_apk(codigo, dispositivo="", ip=""):
    codigo_norm = _normalizar_codigo(codigo)
    _limitar("parear_apk", ip, codigo_norm[:4], 10, 900)
    if len(codigo_norm) != 8:
        raise ErroConta(400, "codigo de pareamento invalido")
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        registro = con.execute(
            "SELECT k.*,c.nick,c.status,p.nick AS nick_servidor "
            "FROM conta_codigos_apk k "
            "JOIN contas_jogador c ON c.id=k.conta_id "
            "JOIN conta_servidores p ON p.conta_id=k.conta_id "
            "AND p.servidor=k.servidor WHERE k.codigo_hash=?",
            (_hash_valor(codigo_norm),)).fetchone()
        if (not registro or registro["usado_em"] is not None
                or registro["expira_em"] <= agora
                or registro["status"] != "ATIVA"):
            con.rollback()
            raise ErroConta(
                401, "codigo invalido, expirado ou ja usado; gere outro no site")
        con.execute(
            "UPDATE conta_codigos_apk SET usado_em=? WHERE codigo_hash=?",
            (agora, _hash_valor(codigo_norm)))
        con.execute(
            "UPDATE conta_servidores SET ultimo_login_em=? "
            "WHERE conta_id=? AND servidor=?",
            (agora, registro["conta_id"], registro["servidor"]))
        con.execute(
            "UPDATE contas_jogador SET ultimo_login_em=?,atualizado_em=? "
            "WHERE id=?", (agora, agora, registro["conta_id"]))
        token, _, expira = _nova_sessao(
            con, registro["conta_id"], "apk", registro["servidor"],
            dispositivo or "APK Bless Brasil")
        con.commit()
    _registrar_discord("APK conectado", registro["conta_id"],
                       registro["nick_servidor"], registro["servidor"])
    dados_perfil = perfil(registro["conta_id"])
    return {
        "ok": True,
        "token": token,
        "expira_em": expira,
        "perfil": {
            "conta_id": registro["conta_id"],
            "nick": registro["nick_servidor"],
            "servidor": registro["servidor"],
            "servidor_nome": SERVIDORES[registro["servidor"]],
        },
        "conta": dados_perfil,
    }


def sessao_apk(token):
    auth = autenticar(token, "apk")
    dados = perfil(auth["conta_id"])
    perfil_servidor = next(
        (p for p in dados["perfis"] if p["servidor"] == auth["servidor"]),
        None)
    return {
        "ok": True,
        "expira_em": auth["expira_em"],
        "perfil": {
            "conta_id": auth["conta_id"],
            "nick": perfil_servidor["nick"] if perfil_servidor else auth["nick"],
            "servidor": auth["servidor"],
            "servidor_nome": SERVIDORES.get(auth["servidor"], auth["servidor"]),
        },
        "conta": dados,
    }


def renovar_apk(token):
    auth = autenticar(token, "apk")
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE token_hash=?",
            (agora, _hash_valor(token)))
        novo_token, _, expira = _nova_sessao(
            con, auth["conta_id"], "apk", auth["servidor"],
            auth.get("dispositivo") or "APK Bless Brasil")
        con.commit()
    resultado = sessao_apk(novo_token)
    resultado.update({"token": novo_token, "expira_em": expira})
    return resultado


def desconectar_apk(token):
    auth = autenticar(token, "apk")
    logout(token)
    _registrar_discord("APK desconectado", auth["conta_id"],
                       auth["nick"], auth["servidor"])
    return {"ok": True}


def regenerar_codigos_recuperacao(conta_id):
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_codigos_recuperacao SET usado_em=? "
            "WHERE conta_id=? AND tipo='recuperacao' AND usado_em IS NULL",
            (_agora(), conta_id))
        codigos = _gerar_codigos_recuperacao(con, conta_id)
        con.commit()
    return {"ok": True, "codigos_recuperacao": codigos,
            "aviso_codigos": "Guarde estes codigos agora: eles nao aparecem de novo."}


def _redefinir_senha_com_codigo(email, codigo, nova_senha, ip, tipos):
    email = _validar_email(email)
    nova_senha = _validar_senha(nova_senha)
    codigo_norm = _normalizar_codigo(codigo)
    _limitar("recuperar", ip, email, 10, 3600)
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE email_norm=?",
            (email,)).fetchone()
        registro = None
        if conta:
            marcadores = ",".join("?" for _ in tipos)
            registro = con.execute(
                "SELECT * FROM conta_codigos_recuperacao "
                f"WHERE codigo_hash=? AND conta_id=? AND tipo IN ({marcadores})",
                (_hash_valor(codigo_norm), conta["id"], *tipos)).fetchone()
        if (not conta or not registro or registro["usado_em"] is not None
                or (registro["expira_em"] is not None
                    and registro["expira_em"] <= agora)):
            con.rollback()
            raise ErroConta(401, "email ou codigo de recuperacao invalido")
        con.execute(
            "UPDATE conta_codigos_recuperacao SET usado_em=? "
            "WHERE codigo_hash=?", (agora, _hash_valor(codigo_norm)))
        con.execute(
            "UPDATE contas_jogador SET senha_hash=?,atualizado_em=? "
            "WHERE id=?", (_hash_senha(nova_senha), agora, conta["id"]))
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE conta_id=? "
            "AND revogada_em IS NULL", (agora, conta["id"]))
        con.execute(
            "UPDATE conta_recuperacao_pedidos SET status='RESOLVIDO',"
            "resolvido_em=? WHERE conta_id=? AND status='ABERTO'",
            (agora, conta["id"]))
        con.commit()
    _registrar_discord("senha recuperada", conta["id"], conta["nick"],
                       conta["servidor_principal"])
    return {"ok": True, "mensagem": "Senha redefinida. Faca login de novo."}


def recuperar_com_codigo(email, codigo, nova_senha, ip=""):
    return _redefinir_senha_com_codigo(
        email, codigo, nova_senha, ip, ("recuperacao", "reset_staff"))


def solicitar_recuperacao(identificador, ip=""):
    identificador = str(identificador or "").strip()
    _limitar("solicitar_recuperacao", ip, identificador, 5, 3600)
    pedido_id = "BBR-REC-" + "".join(
        secrets.choice(ALFABETO_CODIGO) for _ in range(8))
    conta = None
    with _trava, _con() as con:
        conta = _conta_por_identificador(con, identificador)
        con.execute(
            "INSERT INTO conta_recuperacao_pedidos(id,conta_id,criado_em) "
            "VALUES(?,?,?)",
            (pedido_id, conta["id"] if conta else None, _agora()))
        con.commit()
    if conta:
        _registrar_discord(
            f"recuperacao solicitada {pedido_id}", conta["id"],
            conta["nick"], conta["servidor_principal"])
    return {
        "ok": True,
        "mensagem": (
            "Se a conta existir, o pedido foi registrado para a staff. "
            "Use um codigo de recuperacao ou abra ticket no Discord."),
    }


def staff_gerar_codigo_reset(identificador):
    with _trava, _con() as con:
        conta = _conta_por_identificador(con, identificador)
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        agora = _agora()
        con.execute(
            "UPDATE conta_codigos_recuperacao SET usado_em=? "
            "WHERE conta_id=? AND tipo='reset_staff' AND usado_em IS NULL",
            (agora, conta["id"]))
        codigo = "BBR-RESET-" + _gerar_codigo(8)
        con.execute(
            "INSERT INTO conta_codigos_recuperacao(codigo_hash,conta_id,"
            "tipo,criado_em,expira_em) VALUES(?,?,?,?,?)",
            (_hash_valor(_normalizar_codigo(codigo)), conta["id"],
             "reset_staff", agora, agora + CODIGO_RESET_SEG))
        con.commit()
    _registrar_discord("codigo reset gerado pela staff", conta["id"],
                       conta["nick"], conta["servidor_principal"])
    return {
        "ok": True,
        "conta_id": conta["id"],
        "nick": conta["nick"],
        "codigo_reset": codigo,
        "expira_em": agora + CODIGO_RESET_SEG,
        "aviso": "Entregue somente ao dono confirmado, fora de canal publico.",
    }
