#!/usr/bin/env python3
"""Contas de administracao do Painel Bless Brasil.

Primeiro acesso seguro: enquanto nao existe nenhum administrador, o
fundador (Paulo) cria o proprio login e senha na tela do painel. Para
ninguem criar a conta no lugar dele, a criacao exige um codigo de
instalacao de uso unico:

- se ADMIN_SETUP_CODIGO estiver definido no Render, vale esse codigo;
- senao o backend gera um codigo e posta SOMENTE no canal privado do
  Discord (DISCORD_ADMIN_SETUP_CHANNEL_ID, padrao: canal de acessos do
  Paulo, visivel so para ele e o bot). O codigo nunca vai para o chat,
  para o git nem para log; no banco fica so o hash, com validade de 24h.

Seguranca:
- senha com PBKDF2-HMAC-SHA256 (310 mil iteracoes) e salt individual;
  minimo de 6 caracteres (pedido do Paulo), maximo 128;
- sessoes no servidor: cookie HttpOnly/Secure/SameSite=Strict, token
  guardado so como hash, expira em ADMIN_SESSAO_HORAS (padrao 8h);
- CSRF por sessao (hash guardado, rotacionado a cada /api/sessao);
- limite de tentativas de login/setup por IP e por login;
- papeis com permissoes: fundador, administrador, moderador, observador;
- auditoria de login, setup, criacao/alteracao de contas e revogacoes,
  sem senha, sem codigo e sem token.

Limite conhecido: no Render free o disco e efemero. Se o banco apagar
num restart, o primeiro acesso volta a ser pedido e exige codigo novo
(no canal privado ou ADMIN_SETUP_CODIGO) — ninguem entra sem o codigo.
O login legado por variavel de ambiente (PAINEL_USUARIO/PAINEL_SENHA_HASH)
continua aceito no painel.py como fundador de reserva.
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
DB_PATH = Path(os.environ.get("ADMIN_CONTAS_DB_PATH",
                              STATE / "admin-contas.db"))
SESSAO_SEG = max(1, int(os.environ.get("ADMIN_SESSAO_HORAS", "8"))) * 3600
SETUP_VALIDADE_SEG = 24 * 3600
SENHA_MINIMA = 6
CANAL_SETUP_PADRAO = "1587782029536264313"  # 🔐 acessos-do-paulo (privado)


def login_fundador():
    """Nick fixo do fundador (Paulo); recuperacao nao cria outro perfil."""
    return (os.environ.get("CONTA_FUNDADOR_NICK", "").strip()
            or "Dg_Games")

PAPEIS = ("fundador", "administrador", "moderador", "observador")
PERMISSOES = {
    "fundador": ["*"],
    "administrador": [
        "monitor.ver", "cidade.acoes", "cidade.perigosas",
        "economia.gerenciar", "recrutamento.gerenciar",
        "auditoria.ver", "ia.aprovar",
        "contas.ver", "contas.gerenciar", "admin.aprovar",
    ],
    "moderador": [
        "monitor.ver", "cidade.acoes", "recrutamento.gerenciar",
        "ia.aprovar", "contas.ver",
    ],
    "observador": ["monitor.ver"],
}

LOGIN_OK = re.compile(r"^[A-Za-z0-9_.\-]{3,32}$")
_trava = threading.Lock()


class ErroAdmin(Exception):
    def __init__(self, mensagem, status=400, retry_after=None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status
        self.retry_after = retry_after


def permissoes_do_papel(papel):
    return list(PERMISSOES.get(papel, []))


def tem_permissao(papel, permissao):
    perms = PERMISSOES.get(papel, [])
    return "*" in perms or permissao in perms


def _agora():
    return int(time.time())


def _hash_valor(valor):
    return hashlib.sha256(str(valor).encode()).hexdigest()


def _hash_senha(senha):
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode(), salt, 310000)
    return f"pbkdf2_sha256$310000${salt.hex()}${h.hex()}"


def _conferir_senha(senha, guardado):
    try:
        algo, iters, salt_hex, hash_hex = str(guardado).split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", str(senha).encode(),
                                    bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(calc.hex(), hash_hex)
    except Exception:
        return False


_HASH_FALSO = _hash_senha("conta-inexistente-tempo-constante")


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS admin_usuarios(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        login TEXT NOT NULL,
        login_norm TEXT NOT NULL UNIQUE,
        nome TEXT NOT NULL DEFAULT '',
        senha_hash TEXT NOT NULL,
        papel TEXT NOT NULL DEFAULT 'observador',
        ativo INTEGER NOT NULL DEFAULT 1,
        senha_temporaria INTEGER NOT NULL DEFAULT 0,
        criado_em INTEGER NOT NULL,
        ultimo_login_em INTEGER);
    CREATE TABLE IF NOT EXISTS admin_sessoes(
        token_hash TEXT PRIMARY KEY,
        usuario_id INTEGER NOT NULL REFERENCES admin_usuarios(id),
        csrf_hash TEXT NOT NULL,
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        ultimo_uso_em INTEGER,
        revogada_em INTEGER);
    CREATE TABLE IF NOT EXISTS admin_setup(
        id INTEGER PRIMARY KEY CHECK(id=1),
        codigo_hash TEXT NOT NULL,
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        usado_em INTEGER,
        enviado_em INTEGER);
    CREATE TABLE IF NOT EXISTS admin_tentativas(
        chave_hash TEXT NOT NULL,
        criado_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_admin_tentativas
        ON admin_tentativas(chave_hash, criado_em);
    CREATE TABLE IF NOT EXISTS admin_pedidos(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        login TEXT NOT NULL,
        login_norm TEXT NOT NULL,
        nome TEXT NOT NULL DEFAULT '',
        senha_hash TEXT NOT NULL,
        papel TEXT NOT NULL DEFAULT 'observador',
        status TEXT NOT NULL DEFAULT 'pendente',
        solicitado_por TEXT NOT NULL DEFAULT '',
        decidido_por TEXT NOT NULL DEFAULT '',
        motivo TEXT NOT NULL DEFAULT '',
        criado_em INTEGER NOT NULL,
        decidido_em INTEGER);
    CREATE INDEX IF NOT EXISTS idx_admin_pedidos_status
        ON admin_pedidos(status, criado_em);
    CREATE TABLE IF NOT EXISTS admin_auditoria(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hora INTEGER NOT NULL,
        ator TEXT NOT NULL DEFAULT '',
        evento TEXT NOT NULL,
        detalhe TEXT NOT NULL DEFAULT '');
    """)
    return con


def _auditar(con, ator, evento, detalhe=""):
    con.execute(
        "INSERT INTO admin_auditoria(hora,ator,evento,detalhe) "
        "VALUES(?,?,?,?)",
        (_agora(), str(ator or "")[:64], str(evento)[:64],
         str(detalhe or "")[:300]))


def _limitar(con, acao, ip, identificador, maximo, janela_seg):
    agora = _agora()
    chaves = [_hash_valor(f"{acao}:ip:{ip}"),
              _hash_valor(f"{acao}:id:{str(identificador).lower()}")]
    for chave in chaves:
        n = con.execute(
            "SELECT COUNT(*) c FROM admin_tentativas "
            "WHERE chave_hash=? AND criado_em>?", (chave, agora - janela_seg)
        ).fetchone()["c"]
        if n >= maximo:
            raise ErroAdmin(
                "muitas tentativas; espere alguns minutos e tente de novo",
                429, retry_after=janela_seg)
    for chave in chaves:
        con.execute("INSERT INTO admin_tentativas(chave_hash,criado_em) "
                    "VALUES(?,?)", (chave, agora))
    con.execute("DELETE FROM admin_tentativas WHERE criado_em<?",
                (agora - 86400,))


def _validar_login(login):
    login = str(login or "").strip()
    if not LOGIN_OK.match(login):
        raise ErroAdmin(
            "login invalido: use 3 a 32 letras, numeros, ponto, "
            "hifen ou underline, sem espaco")
    return login


def _validar_senha(senha):
    senha = str(senha or "")
    if len(senha) < SENHA_MINIMA:
        raise ErroAdmin(
            f"senha muito curta: minimo de {SENHA_MINIMA} caracteres")
    if len(senha) > 128:
        raise ErroAdmin("senha muito longa: maximo de 128 caracteres")
    return senha


def _publico(row):
    return {
        "id": row["id"], "login": row["login"], "nome": row["nome"],
        "papel": row["papel"], "ativo": bool(row["ativo"]),
        "senha_temporaria": bool(row["senha_temporaria"]),
        "criado_em": row["criado_em"],
        "ultimo_login_em": row["ultimo_login_em"],
        "permissoes": permissoes_do_papel(row["papel"]),
    }


def total_usuarios():
    with _trava, _con() as con:
        return con.execute(
            "SELECT COUNT(*) c FROM admin_usuarios").fetchone()["c"]


# ---------------- primeiro acesso (setup do fundador) ----------------

def _codigo_env():
    return os.environ.get("ADMIN_SETUP_CODIGO", "").strip()


def _normalizar_codigo(codigo):
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def _gerar_codigo_setup():
    alfabeto = string.ascii_uppercase + string.digits
    parte = lambda: "".join(secrets.choice(alfabeto) for _ in range(4))
    return f"BBR-ADMIN-{parte()}-{parte()}"


def _postar_codigo_discord(codigo):
    """Posta o codigo so no canal privado do Paulo. True se postou."""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    canal = (os.environ.get("DISCORD_ADMIN_SETUP_CHANNEL_ID", "").strip()
             or CANAL_SETUP_PADRAO)
    if not token or not canal:
        return False
    dono = os.environ.get("DISCORD_OWNER_ID", "").strip()
    texto = ((f"<@{dono}> " if dono else "") +
        "🔐 **Código de recuperação do Painel Bless Brasil**\n"
        "Paulo, este é o código **mais recente** (os anteriores não "
        "valem). No painel, toque em “Sou o fundador — criar nova "
        f"senha”: seu nick **{login_fundador()}** já vem preenchido. "
        "Cole o código, crie a nova senha e você entra direto, sem "
        "criar outro perfil:\n"
        f"**`{codigo}`**\n"
        "Vale por 24 horas e uma única vez. Não compartilhe. Depois "
        "de salvar, a nova senha fica no backup criptografado e não "
        "some em restart/deploy.")
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{canal}/messages",
        data=json.dumps({"content": texto,
                         "allowed_mentions": (
                             {"users": [dono]} if dono
                             else {"parse": []})}).encode(),
        headers={"Authorization": f"Bot {token}",
                 "Content-Type": "application/json",
                 "User-Agent": "BlessBrasilPainel/1.0"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _garantir_codigo_setup(con):
    """Garante codigo de instalacao ativo; posta no Discord se novo."""
    agora = _agora()
    row = con.execute("SELECT * FROM admin_setup WHERE id=1").fetchone()
    if row and not row["usado_em"] and row["expira_em"] > agora:
        return bool(row["enviado_em"])
    codigo = _gerar_codigo_setup()
    con.execute(
        "INSERT INTO admin_setup(id,codigo_hash,criado_em,expira_em,"
        "usado_em,enviado_em) VALUES(1,?,?,?,NULL,NULL) "
        "ON CONFLICT(id) DO UPDATE SET codigo_hash=excluded.codigo_hash,"
        "criado_em=excluded.criado_em,expira_em=excluded.expira_em,"
        "usado_em=NULL,enviado_em=NULL",
        (_hash_valor(_normalizar_codigo(codigo)), agora,
         agora + SETUP_VALIDADE_SEG))
    con.commit()
    enviado = _postar_codigo_discord(codigo)
    if enviado:
        con.execute("UPDATE admin_setup SET enviado_em=? WHERE id=1",
                    (_agora(),))
        con.commit()
    return enviado


def estado_setup():
    """Estado publico do primeiro acesso (sem nenhum segredo)."""
    with _trava, _con() as con:
        total = con.execute(
            "SELECT COUNT(*) c FROM admin_usuarios").fetchone()["c"]
        base = {"fundador_login": login_fundador(),
                "recuperacao_disponivel": True,
                "senha_minima": SENHA_MINIMA}
        if total:
            return {**base, "configurado": True,
                    "setup_disponivel": False}
        if _codigo_env():
            return {**base, "configurado": False,
                    "setup_disponivel": True, "metodo": "render",
                    "instrucao": "Use o codigo de instalacao definido "
                                 "no Render (ADMIN_SETUP_CODIGO)."}
        enviado = _garantir_codigo_setup(con)
        return {**base, "configurado": False, "setup_disponivel": True,
                "metodo": "discord_privado" if enviado else "aguardando",
                "instrucao": (
                    "O codigo foi postado no canal privado "
                    "acessos-do-paulo do Discord (so voce e o bot veem). "
                    "Seu nick ja vem preenchido: crie a nova senha e "
                    "entre direto, sem criar outro perfil."
                    if enviado else
                    "Ainda nao consegui postar o codigo no canal privado "
                    "acessos-do-paulo do Discord. Confira o bot no "
                    "Render ou defina ADMIN_SETUP_CODIGO nas variaveis "
                    "do Render.")}


def _conferir_codigo_setup(con, codigo):
    codigo_norm = _normalizar_codigo(codigo)
    if not codigo_norm:
        return False
    env = _codigo_env()
    if env:
        return hmac.compare_digest(codigo_norm, _normalizar_codigo(env))
    row = con.execute("SELECT * FROM admin_setup WHERE id=1").fetchone()
    if not row or row["usado_em"] or row["expira_em"] <= _agora():
        return False
    return hmac.compare_digest(_hash_valor(codigo_norm),
                               row["codigo_hash"])


def criar_fundador(login, nome, senha, codigo, ip=""):
    """Cria a conta do fundador no primeiro acesso. Retorna sessao."""
    login = _validar_login(login)
    senha = _validar_senha(senha)
    nome = str(nome or login).strip()[:64] or login
    with _trava, _con() as con:
        total = con.execute(
            "SELECT COUNT(*) c FROM admin_usuarios").fetchone()["c"]
        if total:
            raise ErroAdmin(
                "a administracao ja foi configurada; entre com seu "
                "login e senha", 409)
        _limitar(con, "admin_setup", ip, login, 5, 900)
        if not _conferir_codigo_setup(con, codigo):
            con.commit()
            raise ErroAdmin(
                "codigo de instalacao incorreto ou vencido. Confira o "
                "canal privado de acessos no Discord.", 403)
        agora = _agora()
        cur = con.execute(
            "INSERT INTO admin_usuarios(login,login_norm,nome,senha_hash,"
            "papel,ativo,senha_temporaria,criado_em,ultimo_login_em) "
            "VALUES(?,?,?,?, 'fundador',1,0,?,?)",
            (login, login.lower(), nome, _hash_senha(senha), agora, agora))
        con.execute("UPDATE admin_setup SET usado_em=? WHERE id=1",
                    (agora,))
        _auditar(con, login, "admin_setup_fundador",
                 "conta de fundador criada no primeiro acesso")
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (cur.lastrowid,)).fetchone()
        sessao = _nova_sessao(con, row["id"])
        con.commit()
    return {**sessao, "usuario": _publico(row)}


def solicitar_codigo_recuperacao(ip=""):
    """Posta (ou reaproveita) o codigo no acessos-do-paulo.

    Codigo ativo nao e repostado: o mais recente do canal e o valido.
    """
    with _trava, _con() as con:
        _limitar(con, "admin_recuperacao_codigo", ip,
                 login_fundador(), 5, 900)
        if _codigo_env():
            con.commit()
            return {"ok": True, "fundador_login": login_fundador(),
                    "metodo": "render",
                    "instrucao": "Use o codigo definido no Render "
                                 "(ADMIN_SETUP_CODIGO)."}
        enviado = _garantir_codigo_setup(con)
        row = con.execute(
            "SELECT expira_em FROM admin_setup WHERE id=1").fetchone()
        con.commit()
    return {"ok": bool(enviado), "fundador_login": login_fundador(),
            "metodo": "discord_privado" if enviado else "aguardando",
            "expira_em": row["expira_em"] if row else None,
            "instrucao": (
                "Codigo mais recente no canal privado acessos-do-paulo "
                "do Discord. Vale 24 horas, uma unica vez."
                if enviado else
                "Nao consegui postar no acessos-do-paulo agora; "
                "tente de novo em alguns minutos.")}


def _conferir_codigo_recuperacao(con, codigo):
    """Codigo de uso unico: vale tambem para o codigo do Render."""
    codigo_norm = _normalizar_codigo(codigo)
    if not codigo_norm:
        return False
    row = con.execute("SELECT * FROM admin_setup WHERE id=1").fetchone()
    if row and row["usado_em"] and hmac.compare_digest(
            _hash_valor(codigo_norm), row["codigo_hash"]):
        return False  # ja usado, nao vale de novo
    return _conferir_codigo_setup(con, codigo)


def recuperar_fundador(senha, codigo, ip=""):
    """Nova senha do fundador no nick fixo, sem criar outro perfil.

    Se a conta ja existe, so troca a senha (papel fundador, ativa) e
    revoga as sessoes antigas. Se o banco voltou vazio de um deploy,
    recria a MESMA conta Dg_Games. Retorna sessao: entra direto.
    """
    senha = _validar_senha(senha)
    login = login_fundador()
    with _trava, _con() as con:
        _limitar(con, "admin_recuperacao", ip, login, 5, 900)
        if not _conferir_codigo_recuperacao(con, codigo):
            con.commit()
            raise ErroAdmin(
                "codigo incorreto, vencido ou ja usado. Confira o "
                "codigo mais recente no canal privado acessos-do-paulo "
                "do Discord.", 403)
        agora = _agora()
        row = con.execute(
            "SELECT * FROM admin_usuarios WHERE login_norm=?",
            (login.lower(),)).fetchone()
        if row:
            con.execute(
                "UPDATE admin_usuarios SET senha_hash=?, "
                "papel='fundador', ativo=1, senha_temporaria=0, "
                "ultimo_login_em=? WHERE id=?",
                (_hash_senha(senha), agora, row["id"]))
            usuario_id = row["id"]
        else:
            cur = con.execute(
                "INSERT INTO admin_usuarios(login,login_norm,nome,"
                "senha_hash,papel,ativo,senha_temporaria,criado_em,"
                "ultimo_login_em) VALUES(?,?,?,?,'fundador',1,0,?,?)",
                (login, login.lower(), "Paulo", _hash_senha(senha),
                 agora, agora))
            usuario_id = cur.lastrowid
        con.execute("DELETE FROM admin_sessoes WHERE usuario_id=?",
                    (usuario_id,))
        con.execute(
            "INSERT INTO admin_setup(id,codigo_hash,criado_em,"
            "expira_em,usado_em,enviado_em) VALUES(1,?,?,?, ?,NULL) "
            "ON CONFLICT(id) DO UPDATE SET "
            "codigo_hash=excluded.codigo_hash, "
            "usado_em=excluded.usado_em",
            (_hash_valor(_normalizar_codigo(codigo)), agora,
             agora + SETUP_VALIDADE_SEG, agora))
        _auditar(con, login, "admin_recuperacao_fundador",
                 "nova senha criada com codigo do canal privado")
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (usuario_id,)).fetchone()
        sessao = _nova_sessao(con, usuario_id)
        con.commit()
    return {**sessao, "usuario": _publico(row)}


# ---------------- login e sessoes ----------------

def _nova_sessao(con, usuario_id):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    agora = _agora()
    con.execute(
        "INSERT INTO admin_sessoes(token_hash,usuario_id,csrf_hash,"
        "criado_em,expira_em,ultimo_uso_em) VALUES(?,?,?,?,?,?)",
        (_hash_valor(token), usuario_id, _hash_valor(csrf), agora,
         agora + SESSAO_SEG, agora))
    return {"_sessao_token": token, "csrf": csrf,
            "expira_em": agora + SESSAO_SEG}


def login(login, senha, ip=""):
    login = str(login or "").strip()
    with _trava, _con() as con:
        _limitar(con, "admin_login", ip, login, 5, 900)
        row = con.execute(
            "SELECT * FROM admin_usuarios WHERE login_norm=?",
            (login.lower(),)).fetchone()
        ok = bool(row) and bool(row["ativo"]) and _conferir_senha(
            senha, row["senha_hash"])
        if not row:
            _conferir_senha(senha, _HASH_FALSO)  # tempo constante
        if not ok:
            _auditar(con, login[:64], "admin_login_falha", "")
            con.commit()
            raise ErroAdmin("login ou senha incorretos", 401)
        con.execute(
            "UPDATE admin_usuarios SET ultimo_login_em=? WHERE id=?",
            (_agora(), row["id"]))
        _auditar(con, row["login"], "admin_login_ok", row["papel"])
        sessao = _nova_sessao(con, row["id"])
        con.commit()
    return {**sessao, "usuario": _publico(row)}


def autenticar(token, rotacionar_csrf=False):
    """Retorna dict da sessao/usuario ou None. Nao expoe hashes."""
    if not token:
        return None
    with _trava, _con() as con:
        row = con.execute(
            "SELECT s.token_hash, s.expira_em, s.criado_em AS sessao_criada,"
            " u.* FROM admin_sessoes s "
            "JOIN admin_usuarios u ON u.id=s.usuario_id "
            "WHERE s.token_hash=? AND s.revogada_em IS NULL "
            "AND s.expira_em>? AND u.ativo=1",
            (_hash_valor(token), _agora())).fetchone()
        if not row:
            return None
        csrf = None
        if rotacionar_csrf:
            csrf = secrets.token_urlsafe(24)
            con.execute(
                "UPDATE admin_sessoes SET csrf_hash=?, ultimo_uso_em=? "
                "WHERE token_hash=?",
                (_hash_valor(csrf), _agora(), row["token_hash"]))
        else:
            con.execute(
                "UPDATE admin_sessoes SET ultimo_uso_em=? "
                "WHERE token_hash=?", (_agora(), row["token_hash"]))
        con.commit()
    return {"usuario_id": row["id"], "usuario": row["login"],
            "nome": row["nome"], "papel": row["papel"],
            "permissoes": permissoes_do_papel(row["papel"]),
            "senha_temporaria": bool(row["senha_temporaria"]),
            "csrf": csrf, "expira_em": row["expira_em"],
            "sessao_criada_em": row["sessao_criada"]}


def conferir_csrf(token, csrf):
    if not token or not csrf:
        return False
    with _trava, _con() as con:
        row = con.execute(
            "SELECT csrf_hash FROM admin_sessoes WHERE token_hash=? "
            "AND revogada_em IS NULL AND expira_em>?",
            (_hash_valor(token), _agora())).fetchone()
    return bool(row) and hmac.compare_digest(_hash_valor(csrf),
                                              row["csrf_hash"])


def logout(token):
    if not token:
        return False
    with _trava, _con() as con:
        row = con.execute(
            "SELECT u.login FROM admin_sessoes s JOIN admin_usuarios u "
            "ON u.id=s.usuario_id WHERE s.token_hash=?",
            (_hash_valor(token),)).fetchone()
        cur = con.execute(
            "UPDATE admin_sessoes SET revogada_em=? WHERE token_hash=? "
            "AND revogada_em IS NULL", (_agora(), _hash_valor(token)))
        if row:
            _auditar(con, row["login"], "admin_logout", "")
        con.commit()
        return cur.rowcount > 0


# ---------------- gestao de contas (fundador) ----------------

def listar_usuarios():
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT * FROM admin_usuarios ORDER BY id").fetchall()
        sessoes = {r["usuario_id"]: r["c"] for r in con.execute(
            "SELECT usuario_id, COUNT(*) c FROM admin_sessoes "
            "WHERE revogada_em IS NULL AND expira_em>? "
            "GROUP BY usuario_id", (_agora(),)).fetchall()}
    saida = []
    for row in rows:
        item = _publico(row)
        item["sessoes_ativas"] = sessoes.get(row["id"], 0)
        saida.append(item)
    return saida


def criar_usuario(ator, login, nome, senha, papel, ator_papel='fundador'):
    login = _validar_login(login)
    senha = _validar_senha(senha)
    if papel not in PAPEIS:
        raise ErroAdmin("papel invalido")
    if ator_papel not in ("fundador", "administrador"):
        raise ErroAdmin(
            "so a administracao alta aprova novos administradores", 403)
    if papel == "fundador" and ator_papel != "fundador":
        raise ErroAdmin("so o fundador cria outro fundador", 403)
    nome = str(nome or login).strip()[:64] or login
    with _trava, _con() as con:
        try:
            cur = con.execute(
                "INSERT INTO admin_usuarios(login,login_norm,nome,"
                "senha_hash,papel,ativo,senha_temporaria,criado_em) "
                "VALUES(?,?,?,?,?,1,1,?)",
                (login, login.lower(), nome, _hash_senha(senha), papel,
                 _agora()))
        except sqlite3.IntegrityError:
            raise ErroAdmin("ja existe um administrador com este login",
                            409)
        _auditar(con, ator, "admin_usuario_criado",
                 f"{login} papel={papel}")
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (cur.lastrowid,)).fetchone()
        con.commit()
    return _publico(row)


def alterar_usuario(ator, usuario_id, papel=None, ativo=None, nome=None,
                    ator_papel='fundador'):
    with _trava, _con() as con:
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (int(usuario_id),)).fetchone()
        if not row:
            raise ErroAdmin("administrador nao encontrado", 404)
        novo_papel = papel if papel is not None else row["papel"]
        novo_ativo = (1 if ativo else 0) if ativo is not None \
            else row["ativo"]
        if novo_papel not in PAPEIS:
            raise ErroAdmin("papel invalido")
        if ator_papel not in ("fundador", "administrador"):
            raise ErroAdmin(
                "so a administracao alta altera administradores", 403)
        if row["papel"] == "fundador" and ator_papel != "fundador":
            raise ErroAdmin(
                "so o fundador altera outro fundador", 403)
        if novo_papel == "fundador" and ator_papel != "fundador":
            raise ErroAdmin("so o fundador concede papel de fundador",
                            403)
        if row["papel"] == "fundador" and (
                novo_papel != "fundador" or not novo_ativo):
            outros = con.execute(
                "SELECT COUNT(*) c FROM admin_usuarios WHERE "
                "papel='fundador' AND ativo=1 AND id<>?",
                (row["id"],)).fetchone()["c"]
            if not outros:
                raise ErroAdmin(
                    "nao da para rebaixar/desativar o unico fundador "
                    "ativo; crie outro fundador antes", 409)
        con.execute(
            "UPDATE admin_usuarios SET papel=?, ativo=?, nome=? "
            "WHERE id=?",
            (novo_papel, novo_ativo,
             str(nome).strip()[:64] if nome is not None else row["nome"],
             row["id"]))
        if not novo_ativo:
            con.execute(
                "UPDATE admin_sessoes SET revogada_em=? "
                "WHERE usuario_id=? AND revogada_em IS NULL",
                (_agora(), row["id"]))
        _auditar(con, ator, "admin_usuario_alterado",
                 f"{row['login']} papel={novo_papel} ativo={novo_ativo}")
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (row["id"],)).fetchone()
        con.commit()
    return _publico(row)


def resetar_senha(ator, usuario_id, nova_senha, ator_papel='fundador'):
    nova_senha = _validar_senha(nova_senha)
    with _trava, _con() as con:
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (int(usuario_id),)).fetchone()
        if not row:
            raise ErroAdmin("administrador nao encontrado", 404)
        if row["papel"] == "fundador" and ator_papel != "fundador":
            raise ErroAdmin(
                "so o fundador reseta a senha de outro fundador", 403)
        con.execute(
            "UPDATE admin_usuarios SET senha_hash=?, "
            "senha_temporaria=1 WHERE id=?",
            (_hash_senha(nova_senha), row["id"]))
        con.execute(
            "UPDATE admin_sessoes SET revogada_em=? WHERE usuario_id=? "
            "AND revogada_em IS NULL", (_agora(), row["id"]))
        _auditar(con, ator, "admin_senha_resetada", row["login"])
        con.commit()
    return {"ok": True, "login": row["login"],
            "aviso": "senha temporaria definida; sessoes revogadas"}


def trocar_minha_senha(usuario_id, senha_atual, nova_senha,
                       token_atual=""):
    nova_senha = _validar_senha(nova_senha)
    with _trava, _con() as con:
        row = con.execute("SELECT * FROM admin_usuarios WHERE id=?",
                          (int(usuario_id),)).fetchone()
        if not row or not _conferir_senha(senha_atual,
                                          row["senha_hash"]):
            raise ErroAdmin("senha atual incorreta", 401)
        con.execute(
            "UPDATE admin_usuarios SET senha_hash=?, "
            "senha_temporaria=0 WHERE id=?",
            (_hash_senha(nova_senha), row["id"]))
        con.execute(
            "UPDATE admin_sessoes SET revogada_em=? WHERE usuario_id=? "
            "AND revogada_em IS NULL AND token_hash<>?",
            (_agora(), row["id"], _hash_valor(token_atual)))
        _auditar(con, row["login"], "admin_senha_trocada", "")
        con.commit()
    return {"ok": True}


def listar_sessoes(usuario_id=None):
    with _trava, _con() as con:
        sql = ("SELECT s.token_hash, s.criado_em, s.expira_em, "
               "s.ultimo_uso_em, u.login, u.papel, u.id AS usuario_id "
               "FROM admin_sessoes s JOIN admin_usuarios u "
               "ON u.id=s.usuario_id WHERE s.revogada_em IS NULL "
               "AND s.expira_em>?")
        params = [_agora()]
        if usuario_id is not None:
            sql += " AND u.id=?"
            params.append(int(usuario_id))
        rows = con.execute(sql + " ORDER BY s.criado_em DESC",
                           params).fetchall()
    # token_hash nunca sai inteiro: so um prefixo para identificar.
    return [{"sessao": r["token_hash"][:12], "usuario_id": r["usuario_id"],
             "login": r["login"], "papel": r["papel"],
             "criado_em": r["criado_em"], "expira_em": r["expira_em"],
             "ultimo_uso_em": r["ultimo_uso_em"]} for r in rows]


def revogar_sessoes(ator, usuario_id, manter_token=""):
    with _trava, _con() as con:
        cur = con.execute(
            "UPDATE admin_sessoes SET revogada_em=? WHERE usuario_id=? "
            "AND revogada_em IS NULL AND token_hash<>?",
            (_agora(), int(usuario_id), _hash_valor(manter_token)))
        _auditar(con, ator, "admin_sessoes_revogadas",
                 f"usuario_id={usuario_id} total={cur.rowcount}")
        con.commit()
        return {"ok": True, "revogadas": cur.rowcount}


def auditoria(limite=100):
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT hora,ator,evento,detalhe FROM admin_auditoria "
            "ORDER BY id DESC LIMIT ?", (max(1, min(300, int(limite))),)
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------- pedidos de novo administrador ----------------
# Moderador/observador nao cria admin. Administrador (administracao
# alta) pode SOLICITAR; o pedido fica pendente ate outro da
# administracao alta aprovar (fundador aprova qualquer papel, inclusive
# fundador; administrador nao aprova fundador nem o proprio pedido).
# Fundador pode criar direto pela rota de criar.

def _pedido_publico(row):
    return {"id": row["id"], "login": row["login"], "nome": row["nome"],
            "papel": row["papel"], "status": row["status"],
            "solicitado_por": row["solicitado_por"],
            "decidido_por": row["decidido_por"],
            "motivo": row["motivo"], "criado_em": row["criado_em"],
            "decidido_em": row["decidido_em"]}


def listar_pedidos(status="pendente"):
    status = str(status or "").strip().lower()
    with _trava, _con() as con:
        if status:
            rows = con.execute(
                "SELECT * FROM admin_pedidos WHERE status=? "
                "ORDER BY criado_em DESC LIMIT 100", (status,)).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM admin_pedidos "
                "ORDER BY criado_em DESC LIMIT 100").fetchall()
        contagens = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM admin_pedidos "
            "GROUP BY status").fetchall()}
    return {"pedidos": [_pedido_publico(r) for r in rows],
            "contagens": {"pendentes": contagens.get("pendente", 0),
                          "aprovados": contagens.get("aprovado", 0),
                          "recusados": contagens.get("recusado", 0)}}


def solicitar_usuario(ator, ator_papel, login, nome, senha, papel):
    """Cria pedido pendente de novo administrador (senha temporaria)."""
    login = _validar_login(login)
    senha = _validar_senha(senha)
    if papel not in PAPEIS:
        raise ErroAdmin("papel invalido")
    if ator_papel not in ("fundador", "administrador"):
        raise ErroAdmin(
            "so a administracao alta solicita novos administradores", 403)
    if papel == "fundador" and ator_papel != "fundador":
        raise ErroAdmin("so o fundador solicita outro fundador", 403)
    nome = str(nome or login).strip()[:64] or login
    with _trava, _con() as con:
        if con.execute(
                "SELECT 1 FROM admin_usuarios WHERE login_norm=?",
                (login.lower(),)).fetchone():
            raise ErroAdmin("ja existe um administrador com este login",
                            409)
        if con.execute(
                "SELECT 1 FROM admin_pedidos WHERE login_norm=? "
                "AND status='pendente'", (login.lower(),)).fetchone():
            raise ErroAdmin(
                "ja existe pedido pendente para este login", 409)
        cur = con.execute(
            "INSERT INTO admin_pedidos(login,login_norm,nome,senha_hash,"
            "papel,status,solicitado_por,criado_em) "
            "VALUES(?,?,?,?,?,'pendente',?,?)",
            (login, login.lower(), nome, _hash_senha(senha), papel,
             str(ator or "")[:64], _agora()))
        _auditar(con, ator, "admin_pedido_criado",
                 f"{login} papel={papel}")
        row = con.execute("SELECT * FROM admin_pedidos WHERE id=?",
                          (cur.lastrowid,)).fetchone()
        con.commit()
    return _pedido_publico(row)


def decidir_pedido(ator, ator_papel, pedido_id, aprovar, motivo=""):
    """Aprova/recusa pedido. So administracao alta; sem auto-aprovacao."""
    if ator_papel not in ("fundador", "administrador"):
        raise ErroAdmin(
            "so a administracao alta aprova novos administradores", 403)
    with _trava, _con() as con:
        row = con.execute("SELECT * FROM admin_pedidos WHERE id=?",
                          (int(pedido_id),)).fetchone()
        if not row:
            raise ErroAdmin("pedido nao encontrado", 404)
        if row["status"] != "pendente":
            raise ErroAdmin(f"pedido ja esta {row['status']}", 409)
        if row["papel"] == "fundador" and ator_papel != "fundador":
            raise ErroAdmin(
                "so o fundador aprova novo fundador", 403)
        if (str(ator or "").lower() == row["solicitado_por"].lower()
                and ator_papel != "fundador"):
            raise ErroAdmin(
                "quem solicitou nao aprova o proprio pedido; "
                "outro da administracao alta decide", 403)
        agora = _agora()
        usuario = None
        if aprovar:
            try:
                cur = con.execute(
                    "INSERT INTO admin_usuarios(login,login_norm,nome,"
                    "senha_hash,papel,ativo,senha_temporaria,criado_em) "
                    "VALUES(?,?,?,?,?,1,1,?)",
                    (row["login"], row["login_norm"], row["nome"],
                     row["senha_hash"], row["papel"], agora))
            except sqlite3.IntegrityError:
                raise ErroAdmin(
                    "ja existe um administrador com este login", 409)
            usuario_row = con.execute(
                "SELECT * FROM admin_usuarios WHERE id=?",
                (cur.lastrowid,)).fetchone()
            usuario = _publico(usuario_row)
        con.execute(
            "UPDATE admin_pedidos SET status=?,decidido_por=?,motivo=?,"
            "decidido_em=? WHERE id=?",
            ("aprovado" if aprovar else "recusado",
             str(ator or "")[:64], str(motivo or "")[:200], agora,
             row["id"]))
        _auditar(con, ator,
                 "admin_pedido_aprovado" if aprovar
                 else "admin_pedido_recusado",
                 f"{row['login']} papel={row['papel']}")
        row = con.execute("SELECT * FROM admin_pedidos WHERE id=?",
                          (row["id"],)).fetchone()
        con.commit()
    return {"ok": True, "pedido": _pedido_publico(row),
            "usuario": usuario}
