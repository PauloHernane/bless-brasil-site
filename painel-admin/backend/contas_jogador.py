#!/usr/bin/env python3
"""Contas do jogador Bless Brasil: site <-> APK.

Uma conta unica liga o perfil do site aos servidores Brasilia (SA-MP)
e RJ (jogo proprio/Render). O site usa sessao web em cookie HttpOnly;
o APK nunca recebe nem guarda a senha: ele pareia com um codigo curto
de uso unico gerado no site e passa a usar um token rotativo proprio.
Tambem ha conexao direta (device flow: o APK abre o link da conta e o
jogador aprova com 1 toque), login do site automatico vindo do APK
(token de uso unico de 5 min) e o forum da comunidade na mesma conta
(papeis jogador/moderador/administrador/fundador, denuncias privadas).
Player cria a conta no site e o acesso e liberado direto (status ATIVA);
a administracao gerencia pelo painel: pendentes/aprovadas/bloqueadas,
reset temporario, revogar sessoes/aparelhos, papeis e auditoria.
A senha atual NUNCA e mostrada (so existe como hash).

Seguranca:
- Senha somente como PBKDF2-HMAC-SHA256 com salt aleatorio.
- Tokens de sessao, codigos de pareamento e codigos de recuperacao
  somente como hash SHA-256 no banco; o valor cru aparece uma vez.
- Rate limit por IP (hash) + identificador nas rotas sensiveis.
- Perfil devolve apenas dados do proprio jogador: diamantes,
  processos em que o nick e acusado e tickets abertos pelo nick.
- Registro duravel no Discord (canal de logs/staff) somente com
  conta_id, nick e servidor. Nunca email, senha, codigo ou token.

Persistencia: cadastro/login/senha/APK agendam backup criptografado
quase imediato (persistencia.py) para um deploy/restart do Render nao
restaurar um estado anterior e apagar a conta recem-criada.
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
SESSAO_WEB_SEG = 30 * 24 * 3600  # Minha conta: 30 dias, renovavel
SESSAO_APK_SEG = 30 * 24 * 3600
CODIGO_APK_SEG = 10 * 60
CODIGO_RESET_SEG = 30 * 60
CONEXAO_APK_SEG = 10 * 60
CONEXAO_APK_INTERVALO_SEG = 3
SITE_LOGIN_SEG = 5 * 60
SITE_CONTA_URL = ("https://paulohernane.github.io/"
                  "bless-brasil-site/conta.html")
CANAL_LOGS_PADRAO = "1586131476238569523"
# Migracao unica de seguranca (2026-12-30): os codigos de recuperacao
# da conta Dg_Games foram expostos em print pelo proprio dono. Apaga
# os hashes antigos dessa conta uma unica vez (flag em conta_migracoes)
# para eles nunca mais valerem; codigos gerados depois do corte abaixo
# (inclusive os novos que ele gerar logado) nao sao tocados. Nenhum
# codigo novo e gerado nem registrado aqui.
MIGRACAO_CODIGOS_EXPOSTOS = "invalidar-recuperacao-dg-games-2026-12-30"
MIGRACAO_CODIGOS_EXPOSTOS_NICK_NORM = "dg_games"
MIGRACAO_CODIGOS_EXPOSTOS_CORTE = 1798636591  # 2026-12-30T13:16:31Z

PAPEIS = ("jogador", "moderador", "administrador", "fundador")
NIVEL_PAPEL = {papel: nivel for nivel, papel in enumerate(PAPEIS)}
COR_AVATAR_PADRAO = "#7c3aed"
CATEGORIAS_FORUM = {
    "apresentacao": {"nome": "Apresentação", "emoji": "👋",
                     "descricao": "Chegou agora? Apresente seu personagem.",
                     "privada": False, "somente_staff_cria": False},
    "recrutamento": {"nome": "Recrutamento", "emoji": "👥",
                     "descricao": "Organizações recrutando e candidaturas.",
                     "privada": False, "somente_staff_cria": False},
    "sugestoes": {"nome": "Sugestões", "emoji": "💡",
                  "descricao": "Ideias para a cidade, o APK e o site.",
                  "privada": False, "somente_staff_cria": False},
    "duvidas": {"nome": "Dúvidas", "emoji": "❓",
                "descricao": "Pergunte e ajude outros jogadores.",
                "privada": False, "somente_staff_cria": False},
    "novidades": {"nome": "Novidades", "emoji": "📰",
                  "descricao": "Avisos oficiais da equipe Bless Brasil.",
                  "privada": False, "somente_staff_cria": True},
    "denuncias": {"nome": "Denúncias", "emoji": "🚨",
                  "descricao": "Privada: só você e a moderação veem.",
                  "privada": True, "somente_staff_cria": False},
}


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


def _invalidar_codigos_expostos(con):
    """Apaga, uma unica vez, os hashes de recuperacao expostos.

    Roda na abertura do banco (antes de qualquer rota de conta). A flag
    em conta_migracoes impede repetir; o corte por criado_em protege
    codigos novos gerados depois da exposicao, mesmo se o banco for
    recriado e a conta cadastrada de novo. So apaga tipo='recuperacao'
    da conta Dg_Games; nao gera codigo novo nem registra valor algum.
    """
    con.execute("BEGIN IMMEDIATE")
    try:
        ja = con.execute(
            "SELECT 1 FROM conta_migracoes WHERE chave=?",
            (MIGRACAO_CODIGOS_EXPOSTOS,)).fetchone()
        if ja:
            con.rollback()
            return False
        con.execute(
            "DELETE FROM conta_codigos_recuperacao "
            "WHERE tipo='recuperacao' AND criado_em<=? AND conta_id IN ("
            "SELECT id FROM contas_jogador WHERE nick_norm=? "
            "UNION SELECT conta_id FROM conta_servidores "
            "WHERE nick_norm=?)",
            (MIGRACAO_CODIGOS_EXPOSTOS_CORTE,
             MIGRACAO_CODIGOS_EXPOSTOS_NICK_NORM,
             MIGRACAO_CODIGOS_EXPOSTOS_NICK_NORM))
        con.execute(
            "INSERT INTO conta_migracoes(chave,aplicado_em) VALUES(?,?)",
            (MIGRACAO_CODIGOS_EXPOSTOS, _agora()))
        con.commit()
        return True
    except Exception:
        con.rollback()
        raise


def migracao_codigos_expostos_aplicada():
    """True se a invalidacao unica ja rodou (dispara a migracao)."""
    with _con() as con:
        return con.execute(
            "SELECT 1 FROM conta_migracoes WHERE chave=?",
            (MIGRACAO_CODIGOS_EXPOSTOS,)).fetchone() is not None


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
    CREATE TABLE IF NOT EXISTS conta_conexoes_apk(
        device_code_hash TEXT PRIMARY KEY,
        codigo_usuario_hash TEXT NOT NULL,
        servidor TEXT NOT NULL,
        dispositivo TEXT,
        status TEXT NOT NULL DEFAULT 'aguardando',
        conta_id TEXT REFERENCES contas_jogador(id),
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        aprovado_em INTEGER,
        entregue_em INTEGER);
    CREATE INDEX IF NOT EXISTS idx_conexoes_codigo_usuario
        ON conta_conexoes_apk(codigo_usuario_hash, status, expira_em);
    CREATE TABLE IF NOT EXISTS conta_dispositivos(
        id TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        aparelho_hash TEXT NOT NULL,
        nome TEXT NOT NULL DEFAULT 'APK Bless Brasil',
        status TEXT NOT NULL DEFAULT 'pendente',
        criado_em INTEGER NOT NULL,
        aprovado_em INTEGER,
        revogado_em INTEGER,
        ultimo_uso_em INTEGER,
        UNIQUE(conta_id, aparelho_hash));
    CREATE INDEX IF NOT EXISTS idx_dispositivos_conta
        ON conta_dispositivos(conta_id, status);
    CREATE TABLE IF NOT EXISTS conta_tokens_site(
        token_hash TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        usado_em INTEGER);
    CREATE TABLE IF NOT EXISTS forum_topicos(
        id TEXT PRIMARY KEY,
        categoria TEXT NOT NULL,
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        titulo TEXT NOT NULL,
        texto TEXT NOT NULL,
        fixado INTEGER NOT NULL DEFAULT 0,
        trancado INTEGER NOT NULL DEFAULT 0,
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL,
        apagado_em INTEGER);
    CREATE INDEX IF NOT EXISTS idx_forum_topicos_categoria
        ON forum_topicos(categoria, apagado_em, fixado, atualizado_em);
    CREATE TABLE IF NOT EXISTS forum_respostas(
        id TEXT PRIMARY KEY,
        topico_id TEXT NOT NULL REFERENCES forum_topicos(id),
        conta_id TEXT NOT NULL REFERENCES contas_jogador(id),
        texto TEXT NOT NULL,
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL,
        apagado_em INTEGER);
    CREATE INDEX IF NOT EXISTS idx_forum_respostas_topico
        ON forum_respostas(topico_id, apagado_em, criado_em);
    CREATE TABLE IF NOT EXISTS conta_migracoes(
        chave TEXT PRIMARY KEY,
        aplicado_em INTEGER NOT NULL);
    """)
    # Migracao aditiva: papel do forum + perfil publico na conta.
    colunas = {r[1] for r in con.execute(
        "PRAGMA table_info(contas_jogador)")}
    for coluna, definicao in (
            ("papel", "TEXT NOT NULL DEFAULT 'jogador'"),
            ("bio", "TEXT NOT NULL DEFAULT ''"),
            ("assinatura", "TEXT NOT NULL DEFAULT ''"),
            ("organizacao", "TEXT NOT NULL DEFAULT ''"),
            ("discord_nick", "TEXT NOT NULL DEFAULT ''"),
            ("cor_avatar",
             f"TEXT NOT NULL DEFAULT '{COR_AVATAR_PADRAO}'"),
            ("senha_temporaria", "INTEGER NOT NULL DEFAULT 0"),
            ("status_motivo", "TEXT NOT NULL DEFAULT ''"),
            ("status_alterado_por", "TEXT NOT NULL DEFAULT ''"),
            ("status_alterado_em", "INTEGER")):
        if coluna not in colunas:
            con.execute(
                f"ALTER TABLE contas_jogador ADD COLUMN {coluna} {definicao}")
    con.execute("""CREATE TABLE IF NOT EXISTS conta_auditoria(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hora INTEGER NOT NULL,
        ator TEXT NOT NULL DEFAULT '',
        evento TEXT NOT NULL,
        conta_id TEXT NOT NULL DEFAULT '',
        detalhe TEXT NOT NULL DEFAULT '')""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_conta_auditoria_conta "
                "ON conta_auditoria(conta_id, id)")
    _invalidar_codigos_expostos(con)
    for tabela, coluna, definicao in (
            ("conta_sessoes", "aparelho_id", "TEXT"),
            ("conta_conexoes_apk", "aparelho_hash", "TEXT"),
            ("conta_conexoes_apk", "aparelho_nome", "TEXT")):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({tabela})")}
        if coluna not in cols:
            con.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}")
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
    if len(senha) < 6 or len(senha) > 128:
        raise ErroConta(400, "a senha precisa ter de 6 a 128 caracteres")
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


def _auditar(con, ator, evento, conta_id="", detalhe=""):
    con.execute(
        "INSERT INTO conta_auditoria(hora,ator,evento,conta_id,detalhe) "
        "VALUES(?,?,?,?,?)",
        (_agora(), str(ator or "")[:64], str(evento)[:64],
         str(conta_id or "")[:64], str(detalhe or "")[:300]))


def _backup_conta(motivo):
    """Agenda backup criptografado sem bloquear nem quebrar a rota."""
    try:
        import persistencia
        persistencia.agendar_backup(motivo)
    except Exception:
        pass


def _backup_conta_sincrono(motivo):
    """Backup antes de responder login/cadastro/logout.

    Sem isso, deploy logo apos o login restaurava backup anterior a
    sessao e deslogava a Minha conta. Falha de backup nao quebra a
    rota (persistencia.backup_sincrono ja trata e registra)."""
    try:
        import persistencia
        return persistencia.backup_sincrono(motivo)
    except Exception:
        return False


def _registrar_discord(evento, conta_id="", nick="", servidor=""):
    """Rastro duravel sem dado sensivel. Falha aqui nao quebra a conta."""
    _backup_conta("conta")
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


MSG_APARELHO_PENDENTE = (
    "📱 Aparelho novo aguardando liberação: entre no site oficial, "
    "Minha conta → Meus aparelhos, e toque LIBERAR neste aparelho. "
    "Depois volte ao jogo.")


def _hash_aparelho(aparelho_id):
    aparelho_id = str(aparelho_id or "").strip()
    return _hash_valor(aparelho_id) if len(aparelho_id) >= 16 else ""


def _registrar_aparelho(con, conta_id, aparelho_id, nome=""):
    """Devolve (dispositivo|None, liberado_bool, novo_bool).

    Primeiro aparelho da conta entra como confiavel (bootstrap).
    Aparelho novo com outro ja confiavel fica PENDENTE ate o dono
    liberar logado no site (Minha conta -> Meus aparelhos).
    Sem aparelho_id (APK antigo) segue o fluxo anterior.
    """
    aparelho_hash = _hash_aparelho(aparelho_id)
    if not aparelho_hash:
        return None, True, False
    agora = _agora()
    disp = con.execute(
        "SELECT * FROM conta_dispositivos WHERE conta_id=? "
        "AND aparelho_hash=?", (conta_id, aparelho_hash)).fetchone()
    if disp:
        con.execute(
            "UPDATE conta_dispositivos SET ultimo_uso_em=?, nome=? "
            "WHERE id=?", (agora, str(nome or disp["nome"])[:80], disp["id"]))
        return disp, disp["status"] == "confiavel", False
    tem_confiavel = con.execute(
        "SELECT 1 FROM conta_dispositivos WHERE conta_id=? "
        "AND status='confiavel'", (conta_id,)).fetchone()
    status = "pendente" if tem_confiavel else "confiavel"
    disp_id = "BBR-DEV-" + "".join(
        secrets.choice(ALFABETO_CODIGO) for _ in range(8))
    con.execute(
        "INSERT INTO conta_dispositivos(id,conta_id,aparelho_hash,nome,"
        "status,criado_em,aprovado_em,ultimo_uso_em) VALUES(?,?,?,?,?,?,?,?)",
        (disp_id, conta_id, aparelho_hash,
         str(nome or "APK Bless Brasil")[:80], status, agora,
         agora if status == "confiavel" else None, agora))
    disp = con.execute("SELECT * FROM conta_dispositivos WHERE id=?",
                       (disp_id,)).fetchone()
    return disp, status == "confiavel", True


def _aparelho_dict(d):
    return {"id": d["id"], "nome": d["nome"], "status": d["status"],
            "criado_em": d["criado_em"], "aprovado_em": d["aprovado_em"],
            "ultimo_uso_em": d["ultimo_uso_em"]}


def dispositivos_listar(conta_id):
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT * FROM conta_dispositivos WHERE conta_id=? "
            "AND status<>'revogado' ORDER BY criado_em DESC",
            (conta_id,)).fetchall()
    return {"ok": True, "aparelhos": [_aparelho_dict(d) for d in rows],
            "pendentes": sum(1 for d in rows if d["status"] == "pendente")}


def dispositivo_liberar(conta_id, dispositivo_id):
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        disp = con.execute(
            "SELECT * FROM conta_dispositivos WHERE id=? AND conta_id=?",
            (str(dispositivo_id or ""), conta_id)).fetchone()
        if not disp or disp["status"] == "revogado":
            con.rollback()
            raise ErroConta(404, "aparelho nao encontrado")
        con.execute(
            "UPDATE conta_dispositivos SET status='confiavel',"
            "aprovado_em=?,revogado_em=NULL WHERE id=?", (agora, disp["id"]))
        # Conexao direta que esperava este aparelho segue sozinha:
        # o APK em polling recebe o token sem tocar de novo.
        con.execute(
            "UPDATE conta_conexoes_apk SET status='aprovado',aprovado_em=? "
            "WHERE conta_id=? AND aparelho_hash=? "
            "AND status='aguardando_aparelho' AND expira_em>?",
            (agora, conta_id, disp["aparelho_hash"], agora))
        con.commit()
        conta = con.execute("SELECT nick,servidor_principal FROM "
                            "contas_jogador WHERE id=?",
                            (conta_id,)).fetchone()
    _registrar_discord("aparelho liberado no site", conta_id,
                       conta["nick"] if conta else "",
                       conta["servidor_principal"] if conta else "")
    return {"ok": True, "mensagem": "Aparelho liberado! Volte ao jogo.",
            **dispositivos_listar(conta_id)}


def dispositivo_revogar(conta_id, dispositivo_id):
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        disp = con.execute(
            "SELECT * FROM conta_dispositivos WHERE id=? AND conta_id=?",
            (str(dispositivo_id or ""), conta_id)).fetchone()
        if not disp:
            con.rollback()
            raise ErroConta(404, "aparelho nao encontrado")
        con.execute(
            "UPDATE conta_dispositivos SET status='revogado',"
            "revogado_em=? WHERE id=?", (agora, disp["id"]))
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE conta_id=? "
            "AND aparelho_id=? AND revogada_em IS NULL",
            (agora, conta_id, disp["id"]))
        con.execute(
            "UPDATE conta_conexoes_apk SET status='negado' "
            "WHERE conta_id=? AND aparelho_hash=? "
            "AND status='aguardando_aparelho'",
            (conta_id, disp["aparelho_hash"]))
        con.commit()
        conta = con.execute("SELECT nick,servidor_principal FROM "
                            "contas_jogador WHERE id=?",
                            (conta_id,)).fetchone()
    _registrar_discord("aparelho revogado no site", conta_id,
                       conta["nick"] if conta else "",
                       conta["servidor_principal"] if conta else "")
    return {"ok": True, "mensagem": "Aparelho revogado e desconectado.",
            **dispositivos_listar(conta_id)}


def _nova_sessao(con, conta_id, tipo, servidor=None, dispositivo="",
                 aparelho_id=None):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24) if tipo == "web" else ""
    validade = SESSAO_WEB_SEG if tipo == "web" else SESSAO_APK_SEG
    agora = _agora()
    con.execute(
        "INSERT INTO conta_sessoes(token_hash,conta_id,tipo,servidor,"
        "dispositivo,csrf_hash,criado_em,expira_em,ultimo_uso_em,"
        "aparelho_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (_hash_valor(token), conta_id, tipo, servidor,
         str(dispositivo or "")[:80], _hash_valor(csrf) if csrf else None,
         agora, agora + validade, agora, aparelho_id))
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


def _cartorio_do_nick(nick):
    caminho = Path(os.environ.get(
        "CARTORIO_DB", STATE / "cartorio-justica.db"))
    cidadao = _ler_sqlite_externo(
        caminho,
        "SELECT nick,status,cargo_justica FROM cidadaos "
        "WHERE nick=? COLLATE NOCASE", (nick,))
    if not cidadao:
        return {"registrado": False, "documentos": [],
                "aviso": "Documentação nasce no cadastro/cartório da cidade."}
    docs = _ler_sqlite_externo(
        caminho,
        "SELECT tipo,numero,detalhe,protocolo,emitido_em,validade_em,"
        "assinatura,status FROM documentos WHERE nick=? COLLATE NOCASE "
        "ORDER BY tipo", (nick,))
    for d in docs:
        numero = str(d.get("numero") or "")
        digitos = "".join(ch for ch in numero if ch.isdigit())
        d["numero"] = ("***" + digitos[-4:]) if len(digitos) > 4 else "***"
        d["valido"] = d.get("status") == "VALIDO"
    return {"registrado": True, "status": cidadao[0]["status"],
            "documentos": docs, "total_documentos": len(docs),
            "ficticio": True}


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
        aparelhos = con.execute(
            "SELECT * FROM conta_dispositivos WHERE conta_id=? "
            "AND status<>'revogado' ORDER BY criado_em DESC",
            (conta_id,)).fetchall()
        total_topicos = con.execute(
            "SELECT COUNT(*) AS n FROM forum_topicos WHERE conta_id=? "
            "AND apagado_em IS NULL", (conta_id,)).fetchone()["n"]
        total_respostas = con.execute(
            "SELECT COUNT(*) AS n FROM forum_respostas WHERE conta_id=? "
            "AND apagado_em IS NULL", (conta_id,)).fetchone()["n"]
    for item in perfis:
        item["diamantes"] = _diamantes_perfil(item["nick"], item["servidor"])
        item["cartorio"] = _cartorio_do_nick(item["nick"])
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
            "senha_temporaria": bool(conta["senha_temporaria"])
            if "senha_temporaria" in conta.keys() else False,
            "papel": conta["papel"] if "papel" in conta.keys() else "jogador",
            "criado_em": conta["criado_em"],
            "ultimo_login_em": conta["ultimo_login_em"],
        },
        "forum": {
            "bio": conta["bio"] or "",
            "assinatura": conta["assinatura"] or "",
            "organizacao": conta["organizacao"] or "",
            "discord": conta["discord_nick"] or "",
            "cor_avatar": conta["cor_avatar"] or COR_AVATAR_PADRAO,
            "topicos": total_topicos,
            "respostas": total_respostas,
            "permissoes": permissoes_do_papel(conta["papel"]),
        },
        "perfis": perfis,
        "aparelhos": [_aparelho_dict(d) for d in aparelhos],
        "sessoes": [dict(s) for s in sessoes],
        "aviso_banco": (
            "Conta com backup criptografado automatico. Guarde os "
            "codigos de recuperacao e nunca mande print deles."),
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
            _auditar(con, nick, "conta_criada_liberada_direto", conta_id,
                     f"servidor={servidor}")
            con.commit()
    except sqlite3.IntegrityError:
        raise ErroConta(409, "nick ou email ja esta em uso")
    _registrar_discord("conta criada", conta_id, nick, servidor)
    # Conta + sessao ja no backup antes de responder: deploy logo
    # apos o cadastro nao pode apagar a conta recem-criada.
    _backup_conta_sincrono("cadastro-conta")
    return {
        "ok": True,
        "csrf": csrf,
        "sessao_expira_em": expira,
        "codigos_recuperacao": codigos,
        "aviso_codigos": "Guarde estes codigos agora: eles nao aparecem de novo.",
        "acesso_liberado": True,
        "perfil": perfil(conta_id),
        "_sessao_token": token,
    }


def login(identificador, senha, ip="", backup_sincrono=True):
    identificador = str(identificador or "").strip()
    senha = str(senha or "")
    _limitar("login", ip, identificador, 10, 900)
    with _trava, _con() as con:
        conta = _conta_por_identificador(con, identificador)
        hash_guardado = conta["senha_hash"] if conta else _HASH_DESCARTAVEL
        if not conta or not _conferir_senha(senha, hash_guardado):
            raise ErroConta(401, "login ou senha incorretos")
        if conta["status"] == "BLOQUEADA":
            raise ErroConta(
                403, "conta bloqueada pela administracao; "
                     "abra um ticket no Discord")
        if conta["status"] != "ATIVA":
            raise ErroConta(
                403, "conta aguardando liberacao da administracao")
        agora = _agora()
        con.execute(
            "UPDATE contas_jogador SET ultimo_login_em=?,atualizado_em=? "
            "WHERE id=?", (agora, agora, conta["id"]))
        token, csrf, expira = _nova_sessao(con, conta["id"], "web")
        con.commit()
    if backup_sincrono:
        # Sessao no backup antes do cookie chegar ao navegador:
        # deploy em seguida nao desloga a Minha conta. O login
        # vinculado do painel desliga isto porque ele faz o backup
        # sincrono depois de criar tambem a sessao do painel.
        _backup_conta_sincrono("login-conta")
    else:
        _backup_conta("login-conta")
    return {
        "ok": True,
        "csrf": csrf,
        "sessao_expira_em": expira,
        "senha_temporaria": bool(conta["senha_temporaria"])
        if "senha_temporaria" in conta.keys() else False,
        "perfil": perfil(conta["id"]),
        "_sessao_token": token,
    }


def autenticar(token, tipo=None):
    token = str(token or "").strip()
    if not token:
        raise ErroConta(401, "faca login")
    with _trava, _con() as con:
        sessao = con.execute(
            "SELECT s.*,c.nick,c.status,c.papel FROM conta_sessoes s "
            "JOIN contas_jogador c ON c.id=s.conta_id "
            "WHERE s.token_hash=?", (_hash_valor(token),)).fetchone()
        if (not sessao or sessao["revogada_em"] is not None
                or sessao["expira_em"] <= _agora()
                or sessao["status"] != "ATIVA"
                or (tipo and sessao["tipo"] != tipo)):
            raise ErroConta(401, "sessao expirada; faca login de novo")
        agora = _agora()
        expira_em = sessao["expira_em"]
        # Sessao longa deslizante: quem usa a Minha conta nao e
        # deslogado so porque passaram 12h; renova para 30 dias
        # quando falta menos da metade. APK mantem rotacao propria.
        renovou = False
        if sessao["tipo"] == "web" and expira_em - agora < SESSAO_WEB_SEG // 2:
            expira_em = agora + SESSAO_WEB_SEG
            renovou = True
        con.execute(
            "UPDATE conta_sessoes SET ultimo_uso_em=?,expira_em=? "
            "WHERE token_hash=?",
            (agora, expira_em, _hash_valor(token)))
        con.commit()
        if renovou:
            # A extensao de 30 dias tambem precisa sobreviver a deploy.
            _backup_conta("sessao-conta-renovada")
        resultado = dict(sessao)
        resultado["expira_em"] = expira_em
        resultado["ultimo_uso_em"] = agora
        return resultado


def sessao_web(token):
    auth = autenticar(token, "web")
    csrf = secrets.token_urlsafe(24)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_sessoes SET csrf_hash=? WHERE token_hash=?",
            (_hash_valor(csrf), _hash_valor(token)))
        con.commit()
    _backup_conta("sessao-conta-csrf")
    return {"logado": True, "csrf": csrf,
            "sessao_expira_em": auth["expira_em"],
            "perfil": perfil(auth["conta_id"])}


def conferir_csrf(auth, csrf):
    esperado = auth.get("csrf_hash") or ""
    if not esperado or not hmac.compare_digest(
            _hash_valor(str(csrf or "")), esperado):
        raise ErroConta(403, "token CSRF invalido; recarregue a pagina")


def logout(token, backup_sincrono=True):
    autenticar(token)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE token_hash=?",
            (_agora(), _hash_valor(token)))
        con.commit()
    if backup_sincrono:
        # Revogacao tambem sobrevive a deploy: sem backup sincrono,
        # restaurar backup anterior ressuscitaria a sessao encerrada.
        _backup_conta_sincrono("logout-conta")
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
            "UPDATE contas_jogador SET senha_hash=?,atualizado_em=?, "
            "senha_temporaria=0 WHERE id=?",
            (_hash_senha(nova_senha), agora, conta_id))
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


def parear_apk(codigo, dispositivo="", ip="", aparelho_id=""):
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
        disp, liberado, novo = _registrar_aparelho(
            con, registro["conta_id"], aparelho_id, dispositivo)
        if not liberado:
            con.commit()  # aparelho pendente fica salvo p/ liberar no site
            _registrar_discord(
                "ALERTA novo aparelho aguardando liberacao",
                registro["conta_id"], registro["nick_servidor"],
                registro["servidor"])
            raise ErroConta(403, MSG_APARELHO_PENDENTE)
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
            dispositivo or "APK Bless Brasil",
            disp["id"] if disp else None)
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


def _conferir_aparelho_sessao(auth):
    aparelho_id = auth.get("aparelho_id") if isinstance(auth, dict) else None
    if not aparelho_id:
        return
    with _con() as con:
        disp = con.execute(
            "SELECT status FROM conta_dispositivos WHERE id=?",
            (aparelho_id,)).fetchone()
    if disp and disp["status"] != "confiavel":
        raise ErroConta(
            401, "este aparelho foi revogado ou aguarda liberacao no "
                 "site (Minha conta -> Meus aparelhos)")


def sessao_apk(token):
    auth = autenticar(token, "apk")
    _conferir_aparelho_sessao(auth)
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
    _conferir_aparelho_sessao(auth)
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "UPDATE conta_sessoes SET revogada_em=? WHERE token_hash=?",
            (agora, _hash_valor(token)))
        novo_token, _, expira = _nova_sessao(
            con, auth["conta_id"], "apk", auth["servidor"],
            auth.get("dispositivo") or "APK Bless Brasil",
            auth.get("aparelho_id"))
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
            "UPDATE contas_jogador SET senha_hash=?,atualizado_em=?, "
            "senha_temporaria=0 WHERE id=?",
            (_hash_senha(nova_senha), agora, conta["id"]))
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


def _postar_codigo_recuperacao_privado(codigo):
    """Codigo so no canal privado do Paulo; nunca em canal publico."""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    canal = (os.environ.get("DISCORD_ADMIN_SETUP_CHANNEL_ID", "").strip()
             or "1587782029536264313")
    if not token or not canal:
        return False
    dono = os.environ.get("DISCORD_OWNER_ID", "").strip()
    texto = ((f"<@{dono}> " if dono else "") +
        "🔐 **Recuperação da Minha conta (site)**\n"
        "Paulo, foi pedida recuperação da sua conta do site. Use este "
        "código **uma única vez** em Minha conta → Recuperar senha, "
        "com seu email e uma senha nova (mínimo 6):\n"
        f"**`{codigo}`**\n"
        "Vale por 30 minutos. Se não foi você, ignore: ele expira "
        "sozinho e a senha atual continua valendo.")
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{canal}/messages",
        data=json.dumps({"content": texto,
                         "allowed_mentions": (
                             {"users": [dono]} if dono
                             else {"parse": []})}).encode(),
        headers={"Authorization": f"Bot {token}",
                 "Content-Type": "application/json",
                 "User-Agent": "BlessBrasilContas/1.0"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _recuperacao_fundador_privada(conta):
    """Fundador recupera sem depender de painel admin configurado.

    So a conta do fundador (nick configuravel, padrao Dg_Games) recebe
    codigo, e somente no canal privado dele. Resposta da rota segue
    generica para nao revelar se a conta existe.
    """
    fundador = os.environ.get(
        "CONTA_FUNDADOR_NICK", "Dg_Games").strip().lower()
    if not fundador or conta["nick"].lower() != fundador:
        return False
    agora = _agora()
    codigo = "BBR-RESET-" + _gerar_codigo(8)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_codigos_recuperacao SET usado_em=? "
            "WHERE conta_id=? AND tipo='reset_staff' AND usado_em IS NULL",
            (agora, conta["id"]))
        con.execute(
            "INSERT INTO conta_codigos_recuperacao(codigo_hash,conta_id,"
            "tipo,criado_em,expira_em) VALUES(?,?,?,?,?)",
            (_hash_valor(_normalizar_codigo(codigo)), conta["id"],
             "reset_staff", agora, agora + CODIGO_RESET_SEG))
        con.commit()
    enviado = _postar_codigo_recuperacao_privado(codigo)
    _backup_conta("recuperacao-conta")
    return enviado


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
        _recuperacao_fundador_privada(conta)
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


# ------------------------------------------------------------------
# Papeis do forum
# ------------------------------------------------------------------
def _papel_valido(papel):
    papel = str(papel or "jogador").strip().lower()
    return papel if papel in PAPEIS else "jogador"


def permissoes_do_papel(papel):
    papel = _papel_valido(papel)
    permissoes = ["ler_publico", "criar_topico", "responder",
                  "editar_proprios", "apagar_proprios", "denunciar"]
    if NIVEL_PAPEL[papel] >= NIVEL_PAPEL["moderador"]:
        permissoes += ["moderar", "fixar", "trancar", "apagar_qualquer",
                       "criar_novidades", "ver_denuncias",
                       "responder_trancado"]
    if NIVEL_PAPEL[papel] >= NIVEL_PAPEL["administrador"]:
        permissoes += ["administrar"]
    return permissoes


def _eh_moderador(papel):
    return NIVEL_PAPEL[_papel_valido(papel)] >= NIVEL_PAPEL["moderador"]


def _conta_e_papel(con, conta_id):
    conta = con.execute(
        "SELECT * FROM contas_jogador WHERE id=? AND status='ATIVA'",
        (conta_id,)).fetchone()
    if not conta:
        raise ErroConta(401, "faca login")
    return conta, _papel_valido(conta["papel"])


def staff_trocar_papel(identificador, papel):
    papel = str(papel or "").strip().lower()
    if papel not in PAPEIS:
        raise ErroConta(
            400, "papel invalido: use jogador, moderador, "
                 "administrador ou fundador")
    with _trava, _con() as con:
        conta = _conta_por_identificador(con, identificador)
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        con.execute(
            "UPDATE contas_jogador SET papel=?,atualizado_em=? WHERE id=?",
            (papel, _agora(), conta["id"]))
        con.commit()
    _registrar_discord(f"papel do forum alterado para {papel}",
                       conta["id"], conta["nick"],
                       conta["servidor_principal"])
    return {"ok": True, "conta_id": conta["id"], "nick": conta["nick"],
            "papel": papel}


def aplicar_papel_automatico(conta_id, papel, ator="sistema",
                             motivo="setagem automatica"):
    """Seta o papel do site sem tocar na senha.

    Usado quando o cadastro de administracao aprovado no Discord e
    concluido no site com o codigo unico: a conta ja nasceu com a
    senha criada pela propria pessoa, guardada so como hash PBKDF2
    com salt (senha_hash). Aqui so conferimos o formato do hash e
    aplicamos o papel; senha em texto puro nunca e lida, criada ou
    registrada. Papel fundador NUNCA entra por setagem automatica.
    """
    papel = str(papel or "").strip().lower()
    if papel not in ("moderador", "administrador"):
        raise ErroConta(400, "setagem automatica nao concede esse papel")
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (conta_id,)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        hash_ok = str(conta["senha_hash"] or "").startswith(
            "pbkdf2_sha256$")
        if not hash_ok:
            raise ErroConta(
                409, "senha da conta fora do padrao hash; "
                     "setagem automatica recusada")
        atual = _papel_valido(conta["papel"])
        # Nunca rebaixa quem ja tem papel maior (ex.: fundador).
        if NIVEL_PAPEL.get(atual, 0) >= NIVEL_PAPEL.get(papel, 0):
            papel_final = atual
        else:
            papel_final = papel
            con.execute(
                "UPDATE contas_jogador SET papel=?,atualizado_em=? "
                "WHERE id=?", (papel, _agora(), conta_id))
        _auditar(con, str(ator or "sistema"),
                 "papel_automatico_aplicado", conta_id,
                 f"papel={papel_final} motivo={str(motivo)[:80]} "
                 "senha=hash_pbkdf2")
        con.commit()
    return {"ok": True, "conta_id": conta_id, "nick": conta["nick"],
            "papel_site": papel_final,
            "senha": "hash PBKDF2 com salt (nunca texto puro)"}


# ------------------------------------------------------------------
# Conexao direta do APK (device flow, sem digitar codigo)
# O APK inicia, abre url_conexao no navegador e consulta o status.
# device_code e codigo_usuario so existem como hash no banco; o
# token do APK nasce na entrega e e devolvido uma unica vez.
# ------------------------------------------------------------------
def conexao_apk_iniciar(servidor, dispositivo="", ip="", aparelho_id=""):
    servidor = _validar_servidor(servidor)
    _limitar("conexao_apk_iniciar", ip, servidor, 20, 3600)
    agora = _agora()
    device_code = secrets.token_urlsafe(32)
    with _trava, _con() as con:
        codigo_usuario = None
        for _ in range(20):
            candidato = _gerar_codigo(8)
            existe = con.execute(
                "SELECT 1 FROM conta_conexoes_apk "
                "WHERE codigo_usuario_hash=? AND status='aguardando' "
                "AND expira_em>?",
                (_hash_valor(_normalizar_codigo(candidato)),
                 agora)).fetchone()
            if not existe:
                codigo_usuario = candidato
                break
        if not codigo_usuario:
            raise ErroConta(503, "tente de novo em instantes")
        con.execute(
            "INSERT INTO conta_conexoes_apk(device_code_hash,"
            "codigo_usuario_hash,servidor,dispositivo,status,criado_em,"
            "expira_em,aparelho_hash,aparelho_nome) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (_hash_valor(device_code),
             _hash_valor(_normalizar_codigo(codigo_usuario)), servidor,
             str(dispositivo or "APK Bless Brasil")[:80], "aguardando",
             agora, agora + CONEXAO_APK_SEG,
             _hash_aparelho(aparelho_id) or None,
             str(dispositivo or "APK Bless Brasil")[:80]))
        con.commit()
    return {
        "ok": True,
        "device_code": device_code,
        "codigo_usuario": codigo_usuario,
        "url_conexao": f"{SITE_CONTA_URL}#conectar={codigo_usuario}",
        "servidor": servidor,
        "servidor_nome": SERVIDORES[servidor],
        "expira_em": agora + CONEXAO_APK_SEG,
        "intervalo_seg": CONEXAO_APK_INTERVALO_SEG,
    }


def _conexao_por_codigo_usuario(con, codigo_usuario):
    codigo_norm = _normalizar_codigo(codigo_usuario)
    if len(codigo_norm) != 8:
        raise ErroConta(400, "codigo de conexao invalido")
    registro = con.execute(
        "SELECT * FROM conta_conexoes_apk WHERE codigo_usuario_hash=? "
        "ORDER BY criado_em DESC LIMIT 1",
        (_hash_valor(codigo_norm),)).fetchone()
    if not registro or registro["status"] != "aguardando":
        raise ErroConta(
            404, "conexao nao encontrada ou ja respondida; "
                 "toque CONECTAR no APK de novo")
    if registro["expira_em"] <= _agora():
        con.execute(
            "UPDATE conta_conexoes_apk SET status='expirado' "
            "WHERE device_code_hash=?", (registro["device_code_hash"],))
        con.commit()
        raise ErroConta(
            410, "conexao expirada; toque CONECTAR no APK de novo")
    return registro


def conexao_apk_consultar(conta_id, codigo_usuario):
    """Dados para o cartao 'Conectar este APK?' (1 toque, sem digitar)."""
    with _trava, _con() as con:
        registro = _conexao_por_codigo_usuario(con, codigo_usuario)
        conta, _ = _conta_e_papel(con, conta_id)
        perfil_servidor = con.execute(
            "SELECT nick FROM conta_servidores WHERE conta_id=? "
            "AND servidor=?", (conta_id, registro["servidor"])).fetchone()
    return {
        "ok": True,
        "status": "aguardando",
        "servidor": registro["servidor"],
        "servidor_nome": SERVIDORES[registro["servidor"]],
        "dispositivo": registro["dispositivo"] or "APK Bless Brasil",
        "nick": perfil_servidor["nick"] if perfil_servidor else None,
        "nick_conta": conta["nick"],
        "expira_em": registro["expira_em"],
    }


def conexao_apk_aprovar(conta_id, codigo_usuario):
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            registro = _conexao_por_codigo_usuario(con, codigo_usuario)
            perfil_servidor = con.execute(
                "SELECT nick FROM conta_servidores WHERE conta_id=? "
                "AND servidor=?",
                (conta_id, registro["servidor"])).fetchone()
            if not perfil_servidor:
                raise ErroConta(
                    400,
                    "sua conta nao tem nick no servidor "
                    f"{SERVIDORES[registro['servidor']]}; vincule um nick "
                    "nesse servidor na conta e toque CONECTAR no APK de novo")
            # Aparelho: 1o da conta vira confiavel; trocou de celular,
            # fica pendente ate liberar em Minha conta -> Meus aparelhos.
            disp = None
            liberado = True
            if registro["aparelho_hash"]:
                # reusa _registrar_aparelho via hash ja calculado:
                existente = con.execute(
                    "SELECT * FROM conta_dispositivos WHERE conta_id=? "
                    "AND aparelho_hash=?",
                    (conta_id, registro["aparelho_hash"])).fetchone()
                if existente:
                    disp = existente
                    liberado = existente["status"] == "confiavel"
                else:
                    tem = con.execute(
                        "SELECT 1 FROM conta_dispositivos WHERE conta_id=? "
                        "AND status='confiavel'", (conta_id,)).fetchone()
                    agora2 = _agora()
                    disp_id = "BBR-DEV-" + "".join(
                        secrets.choice(ALFABETO_CODIGO) for _ in range(8))
                    status_disp = "pendente" if tem else "confiavel"
                    con.execute(
                        "INSERT INTO conta_dispositivos(id,conta_id,"
                        "aparelho_hash,nome,status,criado_em,aprovado_em,"
                        "ultimo_uso_em) VALUES(?,?,?,?,?,?,?,?)",
                        (disp_id, conta_id, registro["aparelho_hash"],
                         registro["aparelho_nome"] or "APK Bless Brasil",
                         status_disp, agora2,
                         agora2 if status_disp == "confiavel" else None,
                         agora2))
                    liberado = status_disp == "confiavel"
            novo_status = "aprovado" if liberado else "aguardando_aparelho"
            con.execute(
                "UPDATE conta_conexoes_apk SET status=?,"
                "conta_id=?,aprovado_em=?,expira_em=MAX(expira_em,?) "
                "WHERE device_code_hash=?",
                (novo_status, conta_id, _agora(), _agora() + 1800,
                 registro["device_code_hash"]))
            con.commit()
        except Exception:
            con.rollback()
            raise
    if not liberado:
        _registrar_discord(
            "ALERTA novo aparelho aguardando liberacao", conta_id,
            perfil_servidor["nick"], registro["servidor"])
        return {
            "ok": True, "status": "aguardando_aparelho",
            "nick": perfil_servidor["nick"],
            "servidor": registro["servidor"],
            "servidor_nome": SERVIDORES[registro["servidor"]],
            "mensagem": MSG_APARELHO_PENDENTE}
    _registrar_discord("conexao direta APK aprovada", conta_id,
                       perfil_servidor["nick"], registro["servidor"])
    return {
        "ok": True,
        "status": "aprovado",
        "nick": perfil_servidor["nick"],
        "servidor": registro["servidor"],
        "servidor_nome": SERVIDORES[registro["servidor"]],
        "mensagem": "APK conectado! Volte para o jogo.",
    }


def conexao_apk_negar(conta_id, codigo_usuario):
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            registro = _conexao_por_codigo_usuario(con, codigo_usuario)
            con.execute(
                "UPDATE conta_conexoes_apk SET status='negado',conta_id=? "
                "WHERE device_code_hash=?",
                (conta_id, registro["device_code_hash"]))
            con.commit()
        except Exception:
            con.rollback()
            raise
    return {"ok": True, "status": "negado",
            "mensagem": "Conexao negada. Nenhum APK foi conectado."}


def conexao_apk_status(device_code, ip=""):
    device_code = str(device_code or "").strip()
    _limitar("conexao_apk_status", ip, _hash_valor(device_code)[:16],
             600, 3600)
    agora = _agora()
    entregue = None
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        registro = con.execute(
            "SELECT * FROM conta_conexoes_apk WHERE device_code_hash=?",
            (_hash_valor(device_code),)).fetchone()
        if not registro:
            con.rollback()
            return {"ok": True, "status": "expirado"}
        status = registro["status"]
        if status in ("aguardando", "aprovado", "aguardando_aparelho") \
                and registro["expira_em"] <= agora:
            con.execute(
                "UPDATE conta_conexoes_apk SET status='expirado' "
                "WHERE device_code_hash=?",
                (registro["device_code_hash"],))
            con.commit()
            return {"ok": True, "status": "expirado"}
        if status != "aprovado":
            con.rollback()
            resultado = {"ok": True, "status": status}
            if status == "aguardando_aparelho":
                resultado["mensagem"] = MSG_APARELHO_PENDENTE
                resultado["intervalo_seg"] = CONEXAO_APK_INTERVALO_SEG
                # espera maior: liberar no site pode demorar
                resultado["expira_em"] = registro["expira_em"]
            if status == "aguardando":
                resultado["intervalo_seg"] = CONEXAO_APK_INTERVALO_SEG
                resultado["expira_em"] = registro["expira_em"]
            return resultado
        # Aprovado: cria a sessao do APK agora e entrega o token 1 vez.
        perfil_servidor = con.execute(
            "SELECT nick FROM conta_servidores WHERE conta_id=? "
            "AND servidor=?",
            (registro["conta_id"], registro["servidor"])).fetchone()
        if not perfil_servidor:
            con.execute(
                "UPDATE conta_conexoes_apk SET status='expirado' "
                "WHERE device_code_hash=?",
                (registro["device_code_hash"],))
            con.commit()
            return {"ok": True, "status": "expirado"}
        disp = None
        if registro["aparelho_hash"]:
            disp = con.execute(
                "SELECT * FROM conta_dispositivos WHERE conta_id=? "
                "AND aparelho_hash=?",
                (registro["conta_id"],
                 registro["aparelho_hash"])).fetchone()
            if disp and disp["status"] != "confiavel":
                con.execute(
                    "UPDATE conta_conexoes_apk "
                    "SET status='aguardando_aparelho' "
                    "WHERE device_code_hash=?",
                    (registro["device_code_hash"],))
                con.commit()
                return {"ok": True, "status": "aguardando_aparelho",
                        "mensagem": MSG_APARELHO_PENDENTE,
                        "intervalo_seg": CONEXAO_APK_INTERVALO_SEG,
                        "expira_em": registro["expira_em"]}
        token, _, expira = _nova_sessao(
            con, registro["conta_id"], "apk", registro["servidor"],
            registro["dispositivo"] or "APK Bless Brasil",
            disp["id"] if disp else None)
        con.execute(
            "UPDATE conta_conexoes_apk SET status='entregue',"
            "entregue_em=? WHERE device_code_hash=?",
            (agora, registro["device_code_hash"]))
        con.execute(
            "UPDATE conta_servidores SET ultimo_login_em=? "
            "WHERE conta_id=? AND servidor=?",
            (agora, registro["conta_id"], registro["servidor"]))
        con.execute(
            "UPDATE contas_jogador SET ultimo_login_em=?,atualizado_em=? "
            "WHERE id=?", (agora, agora, registro["conta_id"]))
        con.commit()
        entregue = (token, expira, registro["conta_id"],
                    perfil_servidor["nick"], registro["servidor"])
    token, expira, conta_id, nick, servidor = entregue
    _registrar_discord("APK conectado (direto)", conta_id, nick, servidor)
    return {
        "ok": True,
        "status": "aprovado",
        "token": token,
        "expira_em": expira,
        "perfil": {
            "conta_id": conta_id,
            "nick": nick,
            "servidor": servidor,
            "servidor_nome": SERVIDORES[servidor],
        },
        "conta": perfil(conta_id),
    }


# ------------------------------------------------------------------
# Login do site automatico vindo do APK (token de uso unico, 5 min)
# ------------------------------------------------------------------
def apk_gerar_site_login(token_apk):
    auth = autenticar(token_apk, "apk")
    agora = _agora()
    token = secrets.token_urlsafe(32)
    with _trava, _con() as con:
        con.execute(
            "UPDATE conta_tokens_site SET usado_em=? WHERE conta_id=? "
            "AND usado_em IS NULL", (agora, auth["conta_id"]))
        con.execute(
            "INSERT INTO conta_tokens_site(token_hash,conta_id,criado_em,"
            "expira_em) VALUES(?,?,?,?)",
            (_hash_valor(token), auth["conta_id"], agora,
             agora + SITE_LOGIN_SEG))
        con.commit()
    return {
        "ok": True,
        "url_login": f"{SITE_CONTA_URL}#entrar={token}",
        "expira_em": agora + SITE_LOGIN_SEG,
    }


def entrar_com_token_site(token, ip=""):
    token = str(token or "").strip()
    _limitar("site_entrar_token", ip, _hash_valor(token)[:16], 20, 900)
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        registro = con.execute(
            "SELECT t.*,c.status FROM conta_tokens_site t "
            "JOIN contas_jogador c ON c.id=t.conta_id "
            "WHERE t.token_hash=?", (_hash_valor(token),)).fetchone()
        if (not registro or registro["usado_em"] is not None
                or registro["expira_em"] <= agora
                or registro["status"] != "ATIVA"):
            con.rollback()
            raise ErroConta(
                401, "link de login invalido ou expirado; "
                     "entre normalmente com email/nick e senha")
        con.execute(
            "UPDATE conta_tokens_site SET usado_em=? WHERE token_hash=?",
            (agora, _hash_valor(token)))
        con.execute(
            "UPDATE contas_jogador SET ultimo_login_em=?,atualizado_em=? "
            "WHERE id=?", (agora, agora, registro["conta_id"]))
        sessao_token, csrf, expira = _nova_sessao(
            con, registro["conta_id"], "web")
        con.commit()
    return {
        "ok": True,
        "csrf": csrf,
        "sessao_expira_em": expira,
        "perfil": perfil(registro["conta_id"]),
        "_sessao_token": sessao_token,
    }


# ------------------------------------------------------------------
# Forum da comunidade (conta estilo forum)
# Visitante le o publico; jogador posta; moderador+ modera.
# Denuncias sao privadas: so autor e moderador+ veem.
# ------------------------------------------------------------------
def _texto_campo(valor, campo, minimo, maximo):
    texto = str(valor or "").strip()
    if len(texto) < minimo or len(texto) > maximo:
        raise ErroConta(
            400, f"{campo} precisa ter de {minimo} a {maximo} caracteres")
    return texto


def _categoria_forum(categoria):
    slug = str(categoria or "").strip().lower()
    if slug not in CATEGORIAS_FORUM:
        raise ErroConta(400, "categoria do forum invalida")
    return slug


def _autor_publico(con, conta_id):
    conta = con.execute(
        "SELECT id,nick,papel,servidor_principal,assinatura,organizacao,"
        "cor_avatar FROM contas_jogador WHERE id=?",
        (conta_id,)).fetchone()
    if not conta:
        return {"conta_id": conta_id, "nick": "jogador",
                "papel": "jogador", "cor_avatar": COR_AVATAR_PADRAO,
                "assinatura": "", "organizacao": ""}
    return {
        "conta_id": conta["id"],
        "nick": conta["nick"],
        "papel": _papel_valido(conta["papel"]),
        "servidor": conta["servidor_principal"],
        "servidor_nome": SERVIDORES.get(conta["servidor_principal"],
                                        conta["servidor_principal"]),
        "cor_avatar": conta["cor_avatar"] or COR_AVATAR_PADRAO,
        "assinatura": conta["assinatura"] or "",
        "organizacao": conta["organizacao"] or "",
    }


def _papel_de(con, conta_id):
    if not conta_id:
        return None
    conta = con.execute(
        "SELECT papel FROM contas_jogador WHERE id=? AND status='ATIVA'",
        (conta_id,)).fetchone()
    return _papel_valido(conta["papel"]) if conta else None


def _topico_dict(con, topico, conta_id=None, papel=None, com_texto=True):
    respostas = con.execute(
        "SELECT COUNT(*) AS n FROM forum_respostas WHERE topico_id=? "
        "AND apagado_em IS NULL", (topico["id"],)).fetchone()["n"]
    dados = {
        "id": topico["id"],
        "categoria": topico["categoria"],
        "titulo": topico["titulo"],
        "fixado": bool(topico["fixado"]),
        "trancado": bool(topico["trancado"]),
        "criado_em": topico["criado_em"],
        "atualizado_em": topico["atualizado_em"],
        "respostas": respostas,
        "autor": _autor_publico(con, topico["conta_id"]),
        "pode_editar": bool(conta_id and conta_id == topico["conta_id"]),
        "pode_apagar": bool(
            conta_id and (conta_id == topico["conta_id"]
                          or _eh_moderador(papel or "jogador"))),
        "pode_moderar": bool(papel and _eh_moderador(papel)),
        "pode_responder": bool(
            conta_id and (not topico["trancado"]
                          or _eh_moderador(papel or "jogador"))),
    }
    if com_texto:
        dados["texto"] = topico["texto"]
    return dados


def _resposta_dict(con, resposta, conta_id=None, papel=None):
    return {
        "id": resposta["id"],
        "topico_id": resposta["topico_id"],
        "texto": resposta["texto"],
        "criado_em": resposta["criado_em"],
        "atualizado_em": resposta["atualizado_em"],
        "autor": _autor_publico(con, resposta["conta_id"]),
        "pode_editar": bool(conta_id
                            and conta_id == resposta["conta_id"]),
        "pode_apagar": bool(
            conta_id and (conta_id == resposta["conta_id"]
                          or _eh_moderador(papel or "jogador"))),
    }


def forum_categorias(conta_id=None):
    with _trava, _con() as con:
        papel = _papel_de(con, conta_id)
        categorias = []
        for slug, info in CATEGORIAS_FORUM.items():
            if info["privada"] and not (papel and _eh_moderador(papel)):
                if conta_id:
                    total = con.execute(
                        "SELECT COUNT(*) AS n FROM forum_topicos "
                        "WHERE categoria=? AND conta_id=? "
                        "AND apagado_em IS NULL",
                        (slug, conta_id)).fetchone()["n"]
                else:
                    total = 0
            else:
                total = con.execute(
                    "SELECT COUNT(*) AS n FROM forum_topicos "
                    "WHERE categoria=? AND apagado_em IS NULL",
                    (slug,)).fetchone()["n"]
            pode_criar = bool(conta_id) and (
                not info["somente_staff_cria"]
                or (papel and _eh_moderador(papel)))
            categorias.append({
                "slug": slug, "nome": info["nome"],
                "emoji": info["emoji"], "descricao": info["descricao"],
                "privada": info["privada"],
                "somente_staff_cria": info["somente_staff_cria"],
                "topicos": total, "pode_criar": pode_criar,
            })
    return {"ok": True, "logado": bool(conta_id), "papel": papel,
            "categorias": categorias}


def forum_topicos(categoria, conta_id=None, limite=50, offset=0):
    slug = _categoria_forum(categoria)
    info = CATEGORIAS_FORUM[slug]
    limite = max(1, min(int(limite or 50), 100))
    offset = max(0, int(offset or 0))
    with _trava, _con() as con:
        papel = _papel_de(con, conta_id)
        if info["privada"]:
            if not conta_id:
                raise ErroConta(
                    403, "denuncias sao privadas: faca login para ver "
                         "as suas")
            if papel and _eh_moderador(papel):
                rows = con.execute(
                    "SELECT * FROM forum_topicos WHERE categoria=? "
                    "AND apagado_em IS NULL ORDER BY fixado DESC,"
                    "atualizado_em DESC LIMIT ? OFFSET ?",
                    (slug, limite, offset)).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM forum_topicos WHERE categoria=? "
                    "AND conta_id=? AND apagado_em IS NULL "
                    "ORDER BY fixado DESC,atualizado_em DESC "
                    "LIMIT ? OFFSET ?",
                    (slug, conta_id, limite, offset)).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM forum_topicos WHERE categoria=? "
                "AND apagado_em IS NULL ORDER BY fixado DESC,"
                "atualizado_em DESC LIMIT ? OFFSET ?",
                (slug, limite, offset)).fetchall()
        topicos = [_topico_dict(con, r, conta_id, papel, com_texto=False)
                   for r in rows]
    return {"ok": True, "categoria": slug, "logado": bool(conta_id),
            "papel": papel,
            "pode_criar": bool(conta_id) and (
                not info["somente_staff_cria"]
                or (papel and _eh_moderador(papel))),
            "topicos": topicos}


def _topico_visivel(con, topico_id, conta_id, papel):
    topico = con.execute(
        "SELECT * FROM forum_topicos WHERE id=? AND apagado_em IS NULL",
        (str(topico_id or ""),)).fetchone()
    if not topico:
        raise ErroConta(404, "topico nao encontrado")
    if CATEGORIAS_FORUM[topico["categoria"]]["privada"] and not (
            conta_id == topico["conta_id"]
            or (papel and _eh_moderador(papel))):
        raise ErroConta(404, "topico nao encontrado")
    return topico


def forum_topico(topico_id, conta_id=None):
    with _trava, _con() as con:
        papel = _papel_de(con, conta_id)
        topico = _topico_visivel(con, topico_id, conta_id, papel)
        respostas = con.execute(
            "SELECT * FROM forum_respostas WHERE topico_id=? "
            "AND apagado_em IS NULL ORDER BY criado_em ASC",
            (topico["id"],)).fetchall()
        return {
            "ok": True, "logado": bool(conta_id), "papel": papel,
            "topico": _topico_dict(con, topico, conta_id, papel),
            "respostas": [_resposta_dict(con, r, conta_id, papel)
                          for r in respostas],
        }


def forum_perfil_publico(nick):
    nick = str(nick or "").strip()
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE nick_norm=? "
            "AND status='ATIVA'", (nick.lower(),)).fetchone()
        if not conta:
            raise ErroConta(404, "jogador nao encontrado no forum")
        topicos = con.execute(
            "SELECT COUNT(*) AS n FROM forum_topicos WHERE conta_id=? "
            "AND apagado_em IS NULL AND categoria<>'denuncias'",
            (conta["id"],)).fetchone()["n"]
        respostas = con.execute(
            "SELECT COUNT(*) AS n FROM forum_respostas r "
            "JOIN forum_topicos t ON t.id=r.topico_id "
            "WHERE r.conta_id=? AND r.apagado_em IS NULL "
            "AND t.categoria<>'denuncias'",
            (conta["id"],)).fetchone()["n"]
    cor = conta["cor_avatar"] or COR_AVATAR_PADRAO
    return {"ok": True, "perfil": {
        "nick": conta["nick"],
        "papel": _papel_valido(conta["papel"]),
        "servidor": conta["servidor_principal"],
        "servidor_nome": SERVIDORES.get(conta["servidor_principal"],
                                        conta["servidor_principal"]),
        "bio": conta["bio"] or "",
        "assinatura": conta["assinatura"] or "",
        "organizacao": conta["organizacao"] or "",
        "cor_avatar": cor,
        "cor": cor,
        "criado_em": conta["criado_em"],
        "topicos": topicos,
        "respostas": respostas,
    }}


def forum_criar_topico(conta_id, categoria, titulo, texto, ip=""):
    slug = _categoria_forum(categoria)
    titulo = _texto_campo(titulo, "titulo", 5, 120)
    texto = _texto_campo(texto, "texto", 1, 5000)
    _limitar("forum_topico", ip, conta_id, 20, 3600)
    agora = _agora()
    topico_id = "BBR-TOP-" + "".join(
        secrets.choice(ALFABETO_CODIGO) for _ in range(10))
    with _trava, _con() as con:
        _, papel = _conta_e_papel(con, conta_id)
        if CATEGORIAS_FORUM[slug]["somente_staff_cria"] \
                and not _eh_moderador(papel):
            raise ErroConta(
                403, "somente a equipe (moderador+) cria topicos "
                     "em Novidades")
        con.execute(
            "INSERT INTO forum_topicos(id,categoria,conta_id,titulo,"
            "texto,criado_em,atualizado_em) VALUES(?,?,?,?,?,?,?)",
            (topico_id, slug, conta_id, titulo, texto, agora, agora))
        con.commit()
    return {"ok": True, "topico": forum_topico(topico_id, conta_id)["topico"]}


def forum_criar_resposta(conta_id, topico_id, texto, ip=""):
    texto = _texto_campo(texto, "texto", 1, 5000)
    _limitar("forum_resposta", ip, conta_id, 60, 3600)
    agora = _agora()
    resposta_id = "BBR-RES-" + "".join(
        secrets.choice(ALFABETO_CODIGO) for _ in range(10))
    with _trava, _con() as con:
        _, papel = _conta_e_papel(con, conta_id)
        topico = _topico_visivel(con, topico_id, conta_id, papel)
        if topico["trancado"] and not _eh_moderador(papel):
            raise ErroConta(
                403, "topico trancado pela moderacao; "
                     "nao aceita novas respostas")
        con.execute(
            "INSERT INTO forum_respostas(id,topico_id,conta_id,texto,"
            "criado_em,atualizado_em) VALUES(?,?,?,?,?,?)",
            (resposta_id, topico["id"], conta_id, texto, agora, agora))
        con.execute(
            "UPDATE forum_topicos SET atualizado_em=? WHERE id=?",
            (agora, topico["id"]))
        con.commit()
        resposta = con.execute(
            "SELECT * FROM forum_respostas WHERE id=?",
            (resposta_id,)).fetchone()
        return {"ok": True,
                "resposta": _resposta_dict(con, resposta, conta_id, papel)}


def forum_editar(conta_id, tipo, item_id, titulo=None, texto=None):
    tipo = str(tipo or "").strip().lower()
    if tipo not in ("topico", "resposta"):
        raise ErroConta(400, "tipo invalido: use topico ou resposta")
    agora = _agora()
    with _trava, _con() as con:
        _conta_e_papel(con, conta_id)
        tabela = "forum_topicos" if tipo == "topico" else "forum_respostas"
        item = con.execute(
            f"SELECT * FROM {tabela} WHERE id=? AND apagado_em IS NULL",
            (str(item_id or ""),)).fetchone()
        if not item:
            raise ErroConta(404, "publicacao nao encontrada")
        if item["conta_id"] != conta_id:
            raise ErroConta(403, "voce so edita as suas publicacoes")
        novo_texto = _texto_campo(
            texto if texto is not None else item["texto"],
            "texto", 1, 5000)
        if tipo == "topico":
            novo_titulo = _texto_campo(
                titulo if titulo is not None else item["titulo"],
                "titulo", 5, 120)
            con.execute(
                "UPDATE forum_topicos SET titulo=?,texto=?,"
                "atualizado_em=? WHERE id=?",
                (novo_titulo, novo_texto, agora, item["id"]))
        else:
            con.execute(
                "UPDATE forum_respostas SET texto=?,atualizado_em=? "
                "WHERE id=?", (novo_texto, agora, item["id"]))
        con.commit()
    if tipo == "topico":
        return {"ok": True,
                "topico": forum_topico(item_id, conta_id)["topico"]}
    return {"ok": True}


def forum_apagar(conta_id, tipo, item_id):
    tipo = str(tipo or "").strip().lower()
    if tipo not in ("topico", "resposta"):
        raise ErroConta(400, "tipo invalido: use topico ou resposta")
    with _trava, _con() as con:
        _, papel = _conta_e_papel(con, conta_id)
        tabela = "forum_topicos" if tipo == "topico" else "forum_respostas"
        item = con.execute(
            f"SELECT * FROM {tabela} WHERE id=? AND apagado_em IS NULL",
            (str(item_id or ""),)).fetchone()
        if not item:
            raise ErroConta(404, "publicacao nao encontrada")
        if item["conta_id"] != conta_id and not _eh_moderador(papel):
            raise ErroConta(
                403, "voce so apaga as suas publicacoes "
                     "(moderador+ apaga qualquer uma)")
        con.execute(
            f"UPDATE {tabela} SET apagado_em=?,atualizado_em=? WHERE id=?",
            (_agora(), _agora(), item["id"]))
        con.commit()
    return {"ok": True, "apagado": True}


def forum_moderar(conta_id, topico_id, acao):
    acao = str(acao or "").strip().lower()
    if acao not in ("fixar", "desfixar", "trancar", "destrancar"):
        raise ErroConta(
            400, "acao invalida: use fixar, desfixar, trancar ou destrancar")
    with _trava, _con() as con:
        _, papel = _conta_e_papel(con, conta_id)
        if not _eh_moderador(papel):
            raise ErroConta(
                403, "somente moderador+ fixa ou tranca topicos")
        topico = con.execute(
            "SELECT * FROM forum_topicos WHERE id=? "
            "AND apagado_em IS NULL", (str(topico_id or ""),)).fetchone()
        if not topico:
            raise ErroConta(404, "topico nao encontrado")
        coluna, valor = {
            "fixar": ("fixado", 1), "desfixar": ("fixado", 0),
            "trancar": ("trancado", 1), "destrancar": ("trancado", 0),
        }[acao]
        con.execute(
            f"UPDATE forum_topicos SET {coluna}=?,atualizado_em=? "
            "WHERE id=?", (valor, _agora(), topico["id"]))
        con.commit()
    return {"ok": True,
            "topico": forum_topico(topico_id, conta_id)["topico"]}


def atualizar_perfil_forum(conta_id, bio="", assinatura="",
                           organizacao="", discord="", cor=""):
    bio = _texto_campo(bio, "bio", 0, 500) if str(bio or "").strip() else ""
    assinatura = (_texto_campo(assinatura, "assinatura", 0, 200)
                  if str(assinatura or "").strip() else "")
    organizacao = (_texto_campo(organizacao, "organizacao", 0, 80)
                   if str(organizacao or "").strip() else "")
    discord = (_texto_campo(discord, "discord", 0, 64)
               if str(discord or "").strip() else "")
    cor = str(cor or "").strip().lower()
    if cor and not re.match(r"^#[0-9a-f]{6}$", cor):
        raise ErroConta(400, "cor invalida: use o formato #rrggbb")
    cor = cor or COR_AVATAR_PADRAO
    with _trava, _con() as con:
        _conta_e_papel(con, conta_id)
        con.execute(
            "UPDATE contas_jogador SET bio=?,assinatura=?,organizacao=?,"
            "discord_nick=?,cor_avatar=?,atualizado_em=? WHERE id=?",
            (bio, assinatura, organizacao, discord, cor, _agora(),
             conta_id))
        con.commit()
    return {"ok": True, "perfil": perfil(conta_id)}


# ------------------------------------------------------------------
# Painel da administracao: liberacao de nick/senha dos players
# Player cria a conta no site e entra direto (ATIVA). Aqui a
# administracao ve pendentes/aprovadas/bloqueadas, abre a conta do
# player, bloqueia/libera, troca papel, gera senha TEMPORARIA (a
# atual nunca aparece: so existe como hash), revoga sessoes e
# aparelhos. Tudo com auditoria, sem senha/codigo/token no registro.
# ------------------------------------------------------------------
STATUS_CONTA = ("PENDENTE", "ATIVA", "BLOQUEADA")
ROTULO_STATUS = {"PENDENTE": "pendente", "ATIVA": "aprovada",
                 "BLOQUEADA": "bloqueada"}


def _conta_admin_dict(con, conta, ver_email=False):
    conta_id = conta["id"]
    sessoes = con.execute(
        "SELECT COUNT(*) n FROM conta_sessoes WHERE conta_id=? "
        "AND revogada_em IS NULL AND expira_em>?",
        (conta_id, _agora())).fetchone()["n"]
    aparelhos = con.execute(
        "SELECT status, COUNT(*) n FROM conta_dispositivos "
        "WHERE conta_id=? AND status<>'revogado' GROUP BY status",
        (conta_id,)).fetchall()
    disp = {r["status"]: r["n"] for r in aparelhos}
    return {
        "id": conta_id,
        "nick": conta["nick"],
        "email": conta["email"] if ver_email
        else _mascarar_email(conta["email"]),
        "email_mascarado": _mascarar_email(conta["email"]),
        "servidor_principal": conta["servidor_principal"],
        "servidor_principal_nome": SERVIDORES.get(
            conta["servidor_principal"], conta["servidor_principal"]),
        "status": conta["status"],
        "status_rotulo": ROTULO_STATUS.get(conta["status"],
                                           conta["status"].lower()),
        "status_motivo": conta["status_motivo"]
        if "status_motivo" in conta.keys() else "",
        "papel": _papel_valido(conta["papel"]),
        "senha_temporaria": bool(conta["senha_temporaria"])
        if "senha_temporaria" in conta.keys() else False,
        "criado_em": conta["criado_em"],
        "ultimo_login_em": conta["ultimo_login_em"],
        "perfis": _perfis(con, conta_id),
        "sessoes_ativas": sessoes,
        "aparelhos_confiaveis": disp.get("confiavel", 0),
        "aparelhos_pendentes": disp.get("pendente", 0),
    }


def admin_listar_contas(status="", busca="", ver_email=False, limite=200):
    status = str(status or "").strip().upper()
    if status and status not in STATUS_CONTA:
        raise ErroConta(400, "status invalido: PENDENTE, ATIVA ou BLOQUEADA")
    busca = str(busca or "").strip().lower()[:80]
    with _trava, _con() as con:
        contagens = {r["status"]: r["n"] for r in con.execute(
            "SELECT status, COUNT(*) n FROM contas_jogador "
            "GROUP BY status").fetchall()}
        sql = "SELECT * FROM contas_jogador WHERE 1=1"
        params = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if busca:
            sql += (" AND (nick_norm LIKE ? OR email_norm LIKE ? "
                    "OR id LIKE ?)")
            params += [f"%{busca}%", f"%{busca}%",
                       f"%{busca.upper()}%"]
        rows = con.execute(
            sql + " ORDER BY criado_em DESC LIMIT ?",
            (*params, max(1, min(500, int(limite))))).fetchall()
        contas = [_conta_admin_dict(con, r, ver_email) for r in rows]
        pedidos_rec = con.execute(
            "SELECT COUNT(*) n FROM conta_recuperacao_pedidos "
            "WHERE status='ABERTO'").fetchone()["n"]
        aparelhos_pend = con.execute(
            "SELECT COUNT(*) n FROM conta_dispositivos "
            "WHERE status='pendente'").fetchone()["n"]
    return {
        "contagens": {
            "pendentes": contagens.get("PENDENTE", 0),
            "aprovadas": contagens.get("ATIVA", 0),
            "bloqueadas": contagens.get("BLOQUEADA", 0),
            "total": sum(contagens.values()),
            "pedidos_recuperacao_abertos": pedidos_rec,
            "aparelhos_pendentes": aparelhos_pend,
        },
        "contas": contas,
        "aviso": ("A senha atual do player nunca aparece aqui: ela so "
                  "existe como hash. Para ajudar, gere uma senha "
                  "temporaria ou um codigo de reset."),
    }


def admin_detalhe_conta(conta_id, ver_email=False):
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        dados = _conta_admin_dict(con, conta, ver_email)
        sessoes = con.execute(
            "SELECT tipo,servidor,dispositivo,criado_em,expira_em,"
            "ultimo_uso_em FROM conta_sessoes WHERE conta_id=? "
            "AND revogada_em IS NULL AND expira_em>? "
            "ORDER BY ultimo_uso_em DESC LIMIT 20",
            (conta["id"], _agora())).fetchall()
        aparelhos = con.execute(
            "SELECT * FROM conta_dispositivos WHERE conta_id=? "
            "AND status<>'revogado' ORDER BY criado_em DESC",
            (conta["id"],)).fetchall()
        auditoria = con.execute(
            "SELECT hora,ator,evento,detalhe FROM conta_auditoria "
            "WHERE conta_id=? ORDER BY id DESC LIMIT 30",
            (conta["id"],)).fetchall()
    for item in dados["perfis"]:
        item["diamantes"] = _diamantes_perfil(item["nick"],
                                              item["servidor"])
        item["processos"] = _processos_do_nick(item["nick"])
        item["tickets"] = _tickets_do_nick(item["nick"])
    dados["forum"] = {
        "bio": conta["bio"] or "", "assinatura": conta["assinatura"] or "",
        "organizacao": conta["organizacao"] or "",
        "discord": conta["discord_nick"] or "",
    }
    dados["sessoes"] = [dict(s) for s in sessoes]
    dados["aparelhos"] = [_aparelho_dict(d) for d in aparelhos]
    dados["auditoria"] = [dict(a) for a in auditoria]
    return dados


def _revogar_tudo(con, conta_id):
    agora = _agora()
    sessoes = con.execute(
        "UPDATE conta_sessoes SET revogada_em=? WHERE conta_id=? "
        "AND revogada_em IS NULL", (agora, conta_id)).rowcount
    con.execute(
        "UPDATE conta_codigos_apk SET usado_em=? WHERE conta_id=? "
        "AND usado_em IS NULL", (agora, conta_id))
    con.execute(
        "UPDATE conta_tokens_site SET usado_em=? WHERE conta_id=? "
        "AND usado_em IS NULL", (agora, conta_id))
    con.execute(
        "UPDATE conta_conexoes_apk SET status='negado' "
        "WHERE conta_id=? AND status IN ('aguardando','aprovado',"
        "'aguardando_aparelho')", (conta_id,))
    return sessoes


def admin_alterar_status(ator, ator_papel, conta_id, status, motivo=""):
    status = str(status or "").strip().upper()
    if status not in STATUS_CONTA:
        raise ErroConta(400, "status invalido: PENDENTE, ATIVA ou BLOQUEADA")
    motivo = str(motivo or "").strip()[:200]
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        if (_papel_valido(conta["papel"]) == "fundador"
                and str(ator_papel or "") != "fundador"):
            raise ErroConta(
                403, "so o fundador altera a conta de outro fundador")
        agora = _agora()
        con.execute(
            "UPDATE contas_jogador SET status=?,status_motivo=?,"
            "status_alterado_por=?,status_alterado_em=?,atualizado_em=? "
            "WHERE id=?",
            (status, motivo, str(ator or "")[:64], agora, agora,
             conta["id"]))
        revogadas = _revogar_tudo(con, conta["id"]) \
            if status != "ATIVA" else 0
        _auditar(con, ator, f"conta_status_{status.lower()}",
                 conta["id"],
                 f"{conta['nick']} motivo={motivo or '-'} "
                 f"sessoes_revogadas={revogadas}")
        con.commit()
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (conta["id"],)).fetchone()
        dados = _conta_admin_dict(con, conta, ver_email=True)
    _registrar_discord(f"conta {ROTULO_STATUS[status]} pela administracao",
                       conta["id"], conta["nick"],
                       conta["servidor_principal"])
    return {"ok": True, "conta": dados, "sessoes_revogadas": revogadas}


def admin_trocar_papel(ator, ator_papel, conta_id, papel):
    papel = str(papel or "").strip().lower()
    if papel not in PAPEIS:
        raise ErroConta(400, "papel invalido")
    if papel in ("administrador", "fundador") and \
            str(ator_papel or "") not in ("fundador", "administrador"):
        raise ErroConta(
            403, "so a administracao alta aprova novo administrador")
    if papel == "fundador" and str(ator_papel or "") != "fundador":
        raise ErroConta(403, "so o fundador concede o papel de fundador")
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        if (_papel_valido(conta["papel"]) == "fundador"
                and str(ator_papel or "") != "fundador"):
            raise ErroConta(
                403, "so o fundador altera o papel de outro fundador")
        con.execute(
            "UPDATE contas_jogador SET papel=?,atualizado_em=? WHERE id=?",
            (papel, _agora(), conta["id"]))
        _auditar(con, ator, "conta_papel_alterado", conta["id"],
                 f"{conta['nick']} papel={papel}")
        con.commit()
    return {"ok": True, "conta_id": conta["id"], "nick": conta["nick"],
            "papel": papel}


def admin_reset_senha_temporaria(ator, ator_papel, conta_id,
                                 nova_senha=""):
    """Gera senha temporaria (mostrada 1x ao admin p/ entregar no privado).

    A senha atual nunca e lida nem mostrada. Sessoes sao revogadas e o
    player e avisado a trocar ao entrar (senha_temporaria).
    """
    temporaria = str(nova_senha or "").strip()
    if temporaria:
        _validar_senha(temporaria)
    else:
        temporaria = "Bless-" + "".join(
            secrets.choice(ALFABETO_CODIGO) for _ in range(8))
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        if (_papel_valido(conta["papel"]) == "fundador"
                and str(ator_papel or "") != "fundador"):
            raise ErroConta(
                403, "so o fundador reseta a senha de outro fundador")
        agora = _agora()
        con.execute(
            "UPDATE contas_jogador SET senha_hash=?,senha_temporaria=1,"
            "atualizado_em=? WHERE id=?",
            (_hash_senha(temporaria), agora, conta["id"]))
        revogadas = _revogar_tudo(con, conta["id"])
        con.execute(
            "UPDATE conta_recuperacao_pedidos SET status='RESOLVIDO',"
            "resolvido_em=? WHERE conta_id=? AND status='ABERTO'",
            (agora, conta["id"]))
        _auditar(con, ator, "conta_senha_temporaria_gerada", conta["id"],
                 f"{conta['nick']} sessoes_revogadas={revogadas}")
        con.commit()
    _registrar_discord("senha temporaria gerada pela administracao",
                       conta["id"], conta["nick"],
                       conta["servidor_principal"])
    return {"ok": True, "conta_id": conta["id"], "nick": conta["nick"],
            "senha_temporaria": temporaria,
            "sessoes_revogadas": revogadas,
            "aviso": ("Entregue somente ao dono confirmado, no privado. "
                      "Ela aparece uma unica vez; o player deve trocar "
                      "ao entrar.")}


def admin_revogar_sessoes(ator, conta_id):
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        revogadas = _revogar_tudo(con, conta["id"])
        _auditar(con, ator, "conta_sessoes_revogadas", conta["id"],
                 f"{conta['nick']} total={revogadas}")
        con.commit()
    return {"ok": True, "nick": conta["nick"],
            "sessoes_revogadas": revogadas}


def admin_revogar_dispositivos(ator, conta_id, dispositivo_id=""):
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        agora = _agora()
        if dispositivo_id:
            cur = con.execute(
                "UPDATE conta_dispositivos SET status='revogado',"
                "revogado_em=? WHERE conta_id=? AND id=? "
                "AND status<>'revogado'",
                (agora, conta["id"], str(dispositivo_id)))
        else:
            cur = con.execute(
                "UPDATE conta_dispositivos SET status='revogado',"
                "revogado_em=? WHERE conta_id=? AND status<>'revogado'",
                (agora, conta["id"]))
        revogadas = _revogar_tudo(con, conta["id"])
        _auditar(con, ator, "conta_aparelhos_revogados", conta["id"],
                 f"{conta['nick']} aparelhos={cur.rowcount} "
                 f"sessoes={revogadas}")
        con.commit()
        total = cur.rowcount
    return {"ok": True, "nick": conta["nick"],
            "aparelhos_revogados": total,
            "sessoes_revogadas": revogadas}


def admin_liberar_dispositivo(ator, conta_id, dispositivo_id):
    with _trava, _con() as con:
        conta = con.execute(
            "SELECT * FROM contas_jogador WHERE id=?",
            (str(conta_id or ""),)).fetchone()
        if not conta:
            raise ErroConta(404, "conta nao encontrada")
        cur = con.execute(
            "UPDATE conta_dispositivos SET status='confiavel',"
            "aprovado_em=? WHERE conta_id=? AND id=? "
            "AND status='pendente'",
            (_agora(), conta["id"], str(dispositivo_id or "")))
        if not cur.rowcount:
            raise ErroConta(404, "aparelho pendente nao encontrado")
        con.execute(
            "UPDATE conta_conexoes_apk SET status='aprovado',"
            "aprovado_em=? WHERE conta_id=? "
            "AND status='aguardando_aparelho' AND expira_em>?",
            (_agora(), conta["id"], _agora()))
        _auditar(con, ator, "conta_aparelho_liberado", conta["id"],
                 conta["nick"])
        con.commit()
    return {"ok": True, "nick": conta["nick"],
            "mensagem": "Aparelho liberado pela administracao."}


def admin_auditoria_contas(limite=80):
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT a.hora,a.ator,a.evento,a.conta_id,a.detalhe,"
            "c.nick FROM conta_auditoria a "
            "LEFT JOIN contas_jogador c ON c.id=a.conta_id "
            "ORDER BY a.id DESC LIMIT ?",
            (max(1, min(300, int(limite))),)).fetchall()
    return [dict(r) for r in rows]
