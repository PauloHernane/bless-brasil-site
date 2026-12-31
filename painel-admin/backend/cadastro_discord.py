#!/usr/bin/env python3
"""Cadastro de player/administracao pelo Discord <-> conta do site.

Mesmas perguntas do site (nick, email, servidor principal), MENOS a
senha: senha NUNCA e pedida no Discord. O candidato preenche o
formulario no canal de cadastro, recebe um codigo de uso unico no
PRIVADO (DM) e conclui no site criando a senha la (minimo 6). Ao usar
o codigo, a conta do site fica vinculada ao Discord automaticamente.

- Player: codigo enviado na DM na hora.
- Administracao: pedido fica pendente; SO a administracao alta
  (fundador/administrador) aprova/recusa, com botoes no canal privado
  de cadastros recebidos ou pelo painel, e so entao o codigo vai na
  DM. Aprovar aqui NAO cria cargo nem acesso admin sozinho.
- Codigo guardado so como hash, validade 30 min, uso unico.
- Email no canal da staff aparece mascarado; codigo nunca vai para
  canal publico nem para log.
- Papel de parede: embeds com a arte oficial da cidade.
- Nome de administracao: cadastro admin pergunta "qual seu nome para
  administradores?"; ao aprovar, apelido vira [CARGO] Nome escolhido
  (best-effort) e fica registrado. Comando /nomeadmin define/consulta.
  Senha segura: nunca no Discord; so no site, minimo 6, codigo unico.
- Setagem automatica: ao concluir no site o cadastro de administracao
  aprovado (codigo unico da DM), o papel do site e aplicado sozinho
  e o nivel de admin do jogo entra na fila com protocolo, para ser
  aplicado na entrada na cidade. A senha ja nasceu no site guardada
  so como hash PBKDF2 com salt; ninguem cria senha por outra pessoa
  e papel fundador nunca entra automatico. Morena ([ADMIN MASTER],
  BBR-LOGIN-000001) esta pre-aprovada pelo Paulo: concluiu o cadastro
  com o codigo do Discord dela, seta automatico nos 3 sistemas.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import urllib.request
from pathlib import Path

import contas_jogador

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("CADASTRO_DISCORD_DB",
                              STATE / "cadastro-discord.db"))
BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
CANAL_RECEBIDOS = os.environ.get(
    "DISCORD_CADASTRO_ADMIN_CHANNEL_ID", "1587818287629213756")
SITE_CONTA = ("https://paulohernane.github.io/"
              "bless-brasil-site/conta.html")
PAPEL_PAREDE = ("https://paulohernane.github.io/bless-brasil-site/"
                "fotos/capa-servidor-1.jpg")
CODIGO_SEG = 30 * 60
STAFF_ROLE_IDS = {
    "1586169380738441406",  # FUNDADOR
    "1586918077742714980",  # ADMINISTRADOR
    "1586021557568929875",  # MODERADOR
    "1586021561431892039",  # STAFF
}
# Administracao alta: unico grupo que aprova cadastro de administracao.
ADMIN_ALTO_ROLE_IDS = {
    "1586169380738441406",  # FUNDADOR
    "1586918077742714980",  # ADMINISTRADOR
}
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _agora():
    return int(time.time())


def _hash(valor):
    return hashlib.sha256(str(valor).encode()).hexdigest()


def _normalizar(codigo):
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def _gerar_codigo():
    bruto = "".join(secrets.choice(ALFABETO) for _ in range(8))
    return f"{bruto[:4]}-{bruto[4:]}"


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS cadastro_discord_pedidos(
        id TEXT PRIMARY KEY,
        tipo TEXT NOT NULL,
        discord_user_id TEXT NOT NULL,
        discord_nick TEXT NOT NULL DEFAULT '',
        guild_id TEXT NOT NULL DEFAULT '',
        nick TEXT NOT NULL,
        email TEXT NOT NULL,
        servidor TEXT NOT NULL DEFAULT 'brasilia',
        cargo TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pendente',
        codigo_hash TEXT,
        codigo_expira_em INTEGER,
        conta_id TEXT,
        decidido_por TEXT,
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_cadastro_discord_user
        ON cadastro_discord_pedidos(discord_user_id, criado_em);
    CREATE TABLE IF NOT EXISTS nome_administracao(
        discord_user_id TEXT PRIMARY KEY,
        nome_admin TEXT NOT NULL,
        cargo TEXT NOT NULL DEFAULT '',
        titulo TEXT NOT NULL DEFAULT '',
        protocolo TEXT NOT NULL DEFAULT '',
        atualizado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS conta_discord_vinculo(
        discord_user_id TEXT PRIMARY KEY,
        conta_id TEXT NOT NULL UNIQUE,
        discord_nick TEXT NOT NULL DEFAULT '',
        nick TEXT NOT NULL DEFAULT '',
        servidor TEXT NOT NULL DEFAULT 'brasilia',
        vinculado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS admin_setagem_automatica(
        discord_user_id TEXT PRIMARY KEY,
        protocolo TEXT NOT NULL,
        conta_id TEXT NOT NULL DEFAULT '',
        nick TEXT NOT NULL DEFAULT '',
        servidor TEXT NOT NULL DEFAULT 'brasilia',
        cargo TEXT NOT NULL DEFAULT '',
        titulo TEXT NOT NULL DEFAULT '',
        papel_site TEXT NOT NULL DEFAULT '',
        nivel_jogo INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'aguardando_cadastro',
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL);
    """)
    cols = {r[1] for r in con.execute(
        "PRAGMA table_info(cadastro_discord_pedidos)")}
    for col in ("nome_admin", "nome_aplicado"):
        if col not in cols:
            con.execute("ALTER TABLE cadastro_discord_pedidos "
                        f"ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    return con


_RESERVADOS = {"fundador", "paulo", "dg_games", "dggames", "admin",
               "administrador", "everyone", "here", "bless", "sistema"}

def validar_nome_admin(nome):
    nome = re.sub(r"\s+", " ", str(nome or "")).strip()
    if not (2 <= len(nome) <= 24):
        raise contas_jogador.ErroConta(
            400, "nome para administradores: 2 a 24 caracteres")
    if any(c in nome for c in "[]@#`<>"):
        raise contas_jogador.ErroConta(
            400, "nome para administradores sem [ ] @ # (o cargo entra sozinho)")
    if nome.lower().replace(" ", "_") in _RESERVADOS:
        raise contas_jogador.ErroConta(
            400, "esse nome e reservado; escolha outro nome de administracao")
    return nome

def titulo_admin(cargo, nome_admin):
    cargo = re.sub(r"[^A-Za-zÀ-ÿ ]", "", str(cargo or "")).strip().upper()
    cargo = cargo[:18] or "ADMINISTRACAO"
    return f"[{cargo}] {nome_admin}"[:32]

def _aplicar_apelido(guild_id, user_id, titulo):
    try:
        _rest("PATCH", f"/guilds/{guild_id or GUILD_ID}/members/{user_id}",
              {"nick": titulo})
        return True
    except Exception:
        return False

def registrar_nome_admin(user_id, nome_admin, cargo, protocolo=""):
    nome_admin = validar_nome_admin(nome_admin)
    titulo = titulo_admin(cargo, nome_admin)
    with _con() as con:
        con.execute(
            "INSERT OR REPLACE INTO nome_administracao(discord_user_id,"
            "nome_admin,cargo,titulo,protocolo,atualizado_em) "
            "VALUES(?,?,?,?,?,?)",
            (str(user_id), nome_admin, str(cargo or "")[:60], titulo,
             str(protocolo or ""), _agora()))
    return {"nome_admin": nome_admin, "titulo": titulo}

def nome_admin_de(user_id):
    with _con() as con:
        row = con.execute("SELECT * FROM nome_administracao WHERE "
                          "discord_user_id=?", (str(user_id),)).fetchone()
    return dict(row) if row else None


def _mascarar_email(email):
    try:
        nome, dominio = str(email).split("@", 1)
        return (nome[:2] + "***@" + dominio) if nome else "***"
    except Exception:
        return "***"


def _rest(metodo, caminho, corpo=None):
    if not BOT_TOKEN:
        raise ValueError("sem DISCORD_BOT_TOKEN no Render")
    token = BOT_TOKEN if BOT_TOKEN.startswith("Bot ") else "Bot " + BOT_TOKEN
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}", data=dados, method=metodo)
    req.add_header("Authorization", token)
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    if dados:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def _embed(titulo, descricao, cor=0x7C3AED, campos=None):
    embed = {"title": titulo, "description": descricao, "color": cor,
             "image": {"url": PAPEL_PAREDE},
             "footer": {"text": "Bless Brasil • A cidade é sua"}}
    if campos:
        embed["fields"] = campos
    return embed


def _resposta(texto, embeds=None):
    data = {"content": texto, "flags": 64}
    if embeds:
        data["embeds"] = embeds
    return {"type": 4, "data": data}


def _dm_codigo(user_id, pedido, codigo):
    canal = _rest("POST", "/users/@me/channels",
                  {"recipient_id": str(user_id)})
    servidor = contas_jogador.SERVIDORES.get(pedido["servidor"], "Brasília")
    _rest("POST", f"/channels/{canal['id']}/messages", {
        "embeds": [_embed(
            "👑 Seu código de cadastro Bless Brasil",
            f"Olá, **{pedido['nick']}**! Seu cadastro "
            f"({'administração' if pedido['tipo'] == 'admin' else 'player'}) "
            f"para o servidor **{servidor}** foi recebido.\n\n"
            f"🔐 **Código: `{codigo}`** (vale 30 minutos, uso único)\n\n"
            f"1. Abra Minha conta no site: {SITE_CONTA}\n"
            "2. Crie a conta com o mesmo nick e email do formulário\n"
            "3. Cole este código no campo **Código do Discord** e "
            "crie sua senha (mínimo 6) **só no site**\n\n"
            "⚠️ Nunca passe este código nem sua senha para ninguém. "
            "A equipe nunca pede senha no Discord.")]})


def _avisar_staff(pedido, com_botoes=False):
    if not CANAL_RECEBIDOS:
        return
    servidor = contas_jogador.SERVIDORES.get(pedido["servidor"], "Brasília")
    corpo = {"embeds": [_embed(
        ("👑 Cadastro de ADMINISTRAÇÃO aguardando aprovação"
         if pedido["tipo"] == "admin" else "📝 Novo cadastro de player"),
        f"Protocolo `{pedido['id']}` • <@{pedido['discord_user_id']}>",
        cor=0xD4AF37 if pedido["tipo"] == "admin" else 0x7C3AED,
        campos=[
            {"name": "Nick", "value": pedido["nick"], "inline": True},
            {"name": "Servidor", "value": servidor, "inline": True},
            {"name": "Email", "value": _mascarar_email(pedido["email"]),
             "inline": True},
            {"name": "Status", "value": pedido["status"], "inline": True},
            {"name": "Nome de administração",
             "value": (titulo_admin(pedido.get("cargo"),
                                    pedido["nome_admin"])
                       if pedido.get("nome_admin") else "—"),
             "inline": True},
            {"name": "Senha", "value": "🔐 só no site (mín. 6), "
             "nunca no Discord", "inline": True},
        ])]}
    if com_botoes:
        corpo["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 3, "label": "✅ Aprovar e enviar código",
             "custom_id": f"bbr_cadastro_aprovar:{pedido['id']}"},
            {"type": 2, "style": 4, "label": "❌ Recusar",
             "custom_id": f"bbr_cadastro_recusar:{pedido['id']}"},
            {"type": 2, "style": 2, "label": "🕘 Histórico",
             "custom_id": f"bbr_cadastro_historico:{pedido['id']}"},
        ]}]
    try:
        _rest("POST", f"/channels/{CANAL_RECEBIDOS}/messages", corpo)
    except Exception:
        pass


def criar_pedido(tipo, user, guild_id, nick, email, servidor, cargo="",
                 nome_admin=""):
    nick = contas_jogador._validar_nick(nick)
    email = contas_jogador._validar_email(email)
    servidor = contas_jogador._validar_servidor(servidor or "brasilia")
    nome_admin = validar_nome_admin(nome_admin) if tipo == "admin" else ""
    user_id = str((user or {}).get("id", ""))
    if not user_id:
        raise contas_jogador.ErroConta(400, "usuário do Discord não identificado")
    agora = _agora()
    with _con() as con:
        recentes = con.execute(
            "SELECT COUNT(*) c FROM cadastro_discord_pedidos "
            "WHERE discord_user_id=? AND criado_em>?",
            (user_id, agora - 3600)).fetchone()["c"]
        if recentes >= 3:
            raise contas_jogador.ErroConta(
                429, "muitos pedidos de cadastro; espere 1 hora")
        pedido_id = "BBR-CAD-" + "".join(
            secrets.choice(ALFABETO) for _ in range(6))
        status = "aguardando_aprovacao" if tipo == "admin" else "codigo_enviado"
        codigo = None if tipo == "admin" else _gerar_codigo()
        con.execute(
            "INSERT INTO cadastro_discord_pedidos(id,tipo,discord_user_id,"
            "discord_nick,guild_id,nick,email,servidor,cargo,status,"
            "codigo_hash,codigo_expira_em,criado_em,atualizado_em,nome_admin) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pedido_id, tipo, user_id,
             str((user or {}).get("username", ""))[:60], str(guild_id or ""),
             nick, email, servidor, str(cargo or "")[:60], status,
             _hash(_normalizar(codigo)) if codigo else None,
             agora + CODIGO_SEG if codigo else None, agora, agora,
             nome_admin))
        pedido = dict(con.execute(
            "SELECT * FROM cadastro_discord_pedidos WHERE id=?",
            (pedido_id,)).fetchone())
    if codigo:
        _dm_codigo(user_id, pedido, codigo)
    _avisar_staff(pedido, com_botoes=(tipo == "admin"))
    return pedido


def _eh_staff(interacao):
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    if str(user.get("id", "")) == OWNER_ID:
        return True
    cargos = set((interacao.get("member") or {}).get("roles") or [])
    permissoes = int((interacao.get("member") or {}).get("permissions") or 0)
    return bool(cargos & STAFF_ROLE_IDS) or bool(permissoes & 0x8)


def _eh_admin_alto(interacao):
    """Fundador/administrador (ou dono do servidor) no Discord."""
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    if str(user.get("id", "")) == OWNER_ID:
        return True
    cargos = set((interacao.get("member") or {}).get("roles") or [])
    permissoes = int((interacao.get("member") or {}).get("permissions") or 0)
    return bool(cargos & ADMIN_ALTO_ROLE_IDS) or bool(permissoes & 0x8)


def decidir(pedido_id, aprovar, ator_id):
    agora = _agora()
    with _con() as con:
        row = con.execute(
            "SELECT * FROM cadastro_discord_pedidos WHERE id=?",
            (pedido_id,)).fetchone()
        if not row:
            raise contas_jogador.ErroConta(404, "pedido não encontrado")
        if row["status"] != "aguardando_aprovacao":
            raise contas_jogador.ErroConta(
                409, f"pedido já está {row['status']}")
        codigo = _gerar_codigo() if aprovar else None
        con.execute(
            "UPDATE cadastro_discord_pedidos SET status=?,codigo_hash=?,"
            "codigo_expira_em=?,decidido_por=?,atualizado_em=? WHERE id=?",
            ("codigo_enviado" if aprovar else "recusado",
             _hash(_normalizar(codigo)) if codigo else None,
             agora + CODIGO_SEG if codigo else None,
             str(ator_id), agora, pedido_id))
        pedido = dict(con.execute(
            "SELECT * FROM cadastro_discord_pedidos WHERE id=?",
            (pedido_id,)).fetchone())
    if codigo:
        _dm_codigo(pedido["discord_user_id"], pedido, codigo)
        if pedido.get("nome_admin"):
            reg = registrar_nome_admin(pedido["discord_user_id"],
                                       pedido["nome_admin"],
                                       pedido.get("cargo"), pedido_id)
            aplicado = _aplicar_apelido(pedido.get("guild_id"),
                                        pedido["discord_user_id"],
                                        reg["titulo"])
            with _con() as con:
                con.execute("UPDATE cadastro_discord_pedidos SET "
                            "nome_aplicado=? WHERE id=?",
                            (reg["titulo"] if aplicado else
                             "pendente:" + reg["titulo"], pedido_id))
            pedido["nome_aplicado"] = reg["titulo"] if aplicado else ""
            pedido["titulo_admin"] = reg["titulo"]
    return pedido


def conferir_codigo(codigo, nick=None, email=None):
    """Valida sem consumir (antes de criar a conta no site)."""
    if not str(codigo or "").strip():
        return None
    with _con() as con:
        row = con.execute(
            "SELECT * FROM cadastro_discord_pedidos WHERE codigo_hash=?",
            (_hash(_normalizar(codigo)),)).fetchone()
    if not row or row["status"] != "codigo_enviado":
        raise contas_jogador.ErroConta(
            400, "código do Discord inválido ou já usado")
    if row["codigo_expira_em"] and row["codigo_expira_em"] < _agora():
        raise contas_jogador.ErroConta(
            400, "código do Discord expirado; peça um novo no Discord")
    if nick and str(nick).strip().lower() != row["nick"].lower():
        raise contas_jogador.ErroConta(
            400, "o nick precisa ser o mesmo do formulário do Discord")
    if email and str(email).strip().lower() != row["email"].lower():
        raise contas_jogador.ErroConta(
            400, "o email precisa ser o mesmo do formulário do Discord")
    return dict(row)


# Setagem pre-aprovada pelo Paulo (decisao dele, protocolo registrado).
# Ao concluir o cadastro no site com o codigo unico enviado na DM
# deste Discord, o cargo entra automatico: papel no site, titulo
# [CARGO] Nome e nivel do jogo na fila. Senha continua sendo criada
# so pela pessoa, no site, guardada so como hash.
SETAGEM_PRE_APROVADA = {
    "1583891507486920776": {  # cristiane03834
        "nome_admin": "MORENA",
        "cargo": "ADMIN MASTER",
        "papel_site": "administrador",
        "nivel_jogo": 5,
        "protocolo": "BBR-LOGIN-000001",
    },
}


def _mapear_cargo(cargo):
    """Cargo pedido -> (papel_site, nivel_jogo). Fundador nunca."""
    texto = re.sub(r"[^a-z ]", "", str(cargo or "").lower())
    texto = re.sub(r"\s+", " ", texto).strip()
    if "admin master" in texto or "administrador master" in texto:
        return "administrador", 5
    if "gerente" in texto:
        return "administrador", 4
    if "administrador" in texto or texto == "admin" or " admin" in texto:
        return "administrador", 3
    if "moderador" in texto:
        return "moderador", 2
    if "ajudante" in texto or "helper" in texto:
        return "", 1
    return "", 0


def _aplicar_setagem_automatica(pedido, conta_id):
    """Aplica cargo automatico ao concluir cadastro aprovado.

    Discord ja esta setado (cargo/apelido). Site: papel aplicado na
    conta recem-criada, cuja senha ja esta guardada so como hash.
    Jogo: nivel entra na fila admin_setagem_automatica com protocolo,
    aguardando a entrada na cidade para aplicar/conferir com /staff.
    Retorna None para player comum sem pre-aprovacao.
    """
    pre = SETAGEM_PRE_APROVADA.get(str(pedido["discord_user_id"]))
    if pedido["tipo"] != "admin" and not pre:
        return None
    if pre:
        cargo = pre["cargo"]
        papel_site = pre["papel_site"]
        nivel_jogo = pre["nivel_jogo"]
        nome_admin = pre["nome_admin"]
        protocolo = pre["protocolo"]
    else:
        cargo = str(pedido.get("cargo") or "").strip()
        papel_site, nivel_jogo = _mapear_cargo(cargo)
        nome_admin = pedido.get("nome_admin") or ""
        protocolo = pedido["id"]
    titulo = titulo_admin(cargo, nome_admin) if nome_admin else ""
    aplicado_site = None
    if papel_site:
        aplicado_site = contas_jogador.aplicar_papel_automatico(
            conta_id, papel_site, ator="setagem_automatica",
            motivo=f"cadastro aprovado {protocolo}")
    if nome_admin:
        try:
            registrar_nome_admin(pedido["discord_user_id"], nome_admin,
                                 cargo, protocolo)
        except Exception:
            pass
    agora = _agora()
    status = ("aguardando_entrada_jogo" if nivel_jogo
              else "aplicado_site")
    with _con() as con:
        con.execute(
            "INSERT OR REPLACE INTO admin_setagem_automatica("
            "discord_user_id,protocolo,conta_id,nick,servidor,cargo,"
            "titulo,papel_site,nivel_jogo,status,criado_em,atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(pedido["discord_user_id"]), protocolo, conta_id,
             pedido["nick"], pedido["servidor"], cargo, titulo,
             papel_site, nivel_jogo, status, agora, agora))
    return {
        "protocolo": protocolo,
        "titulo": titulo,
        "cargo": cargo,
        "papel_site": (aplicado_site or {}).get("papel_site", papel_site),
        "nivel_jogo": nivel_jogo,
        "status_jogo": status,
        "senha": "hash PBKDF2 com salt (nunca texto puro)",
        "discord": "cargo e apelido ja setados",
    }


def setagem_automatica_de(discord_user_id):
    with _con() as con:
        row = con.execute(
            "SELECT * FROM admin_setagem_automatica "
            "WHERE discord_user_id=?", (str(discord_user_id),)).fetchone()
    return dict(row) if row else None


def vincular_codigo(conta_id, codigo, nick=None, email=None):
    pedido = conferir_codigo(codigo, nick, email)
    if not pedido:
        return None
    agora = _agora()
    with _con() as con:
        existente = con.execute(
            "SELECT * FROM conta_discord_vinculo WHERE discord_user_id=? "
            "OR conta_id=?", (pedido["discord_user_id"], conta_id)).fetchone()
        if existente and (existente["discord_user_id"] != pedido["discord_user_id"]
                          or existente["conta_id"] != conta_id):
            raise contas_jogador.ErroConta(
                409, "este Discord ou esta conta já está vinculado a outro cadastro")
        con.execute(
            "INSERT OR REPLACE INTO conta_discord_vinculo(discord_user_id,"
            "conta_id,discord_nick,nick,servidor,vinculado_em,atualizado_em) "
            "VALUES(?,?,?,?,?,?,?)",
            (pedido["discord_user_id"], conta_id, pedido["discord_nick"],
             pedido["nick"], pedido["servidor"], agora, agora))
        con.execute(
            "UPDATE cadastro_discord_pedidos SET status='concluido',"
            "conta_id=?,codigo_hash=NULL,atualizado_em=? WHERE id=?",
            (conta_id, agora, pedido["id"]))
    setagem = _aplicar_setagem_automatica(pedido, conta_id)
    resultado = {"vinculado": True, "discord_nick": pedido["discord_nick"],
                 "nick": pedido["nick"], "servidor": pedido["servidor"],
                 "tipo": pedido["tipo"], "protocolo": pedido["id"]}
    if setagem:
        resultado["setagem_automatica"] = setagem
    return resultado


def status_conta(conta_id):
    with _con() as con:
        row = con.execute(
            "SELECT * FROM conta_discord_vinculo WHERE conta_id=?",
            (conta_id,)).fetchone()
    if not row:
        return {"vinculado": False}
    return {"vinculado": True, "discord_nick": row["discord_nick"],
            "nick": row["nick"], "servidor": row["servidor"],
            "vinculado_em": row["vinculado_em"]}


def discord_user_id_conta(conta_id):
    """ID do Discord vinculado a conta do site (verificado por codigo)."""
    with _con() as con:
        row = con.execute(
            "SELECT discord_user_id, discord_nick FROM "
            "conta_discord_vinculo WHERE conta_id=?", (conta_id,)).fetchone()
    if not row:
        return "", ""
    return row["discord_user_id"], row["discord_nick"]


def _modal(tipo):
    titulo = ("Cadastro Administração" if tipo == "admin"
              else "Cadastro Player Bless Brasil")
    if tipo == "admin":
        # Modal Discord: max 5 campos. Servidor padrao Brasilia.
        campos = [
            ("nick", "Nick no jogo (igual ao site)", "Ex.: Dg_Games", 24),
            ("email", "Email (igual ao site)", "voce@email.com", 120),
            ("nome_admin", "Qual seu nome para administradores?",
             "Ex.: Morena (vira [CARGO] Morena)", 24),
            ("cargo", "Cargo que quer assumir",
             "Ex.: moderador, helper, administrador", 60),
            ("regras", "Digite SIM: li as regras e a senha é só no site",
             "SIM", 10),
        ]
    else:
        campos = [
            ("nick", "Nick no jogo (igual ao site)", "Ex.: Dg_Games", 24),
            ("email", "Email (igual ao site)", "voce@email.com", 120),
            ("servidor", "Servidor principal: brasilia ou rj",
             "brasilia", 20),
            ("regras", "Digite SIM: li as regras e a senha é só no site",
             "SIM", 10),
        ]
    return {"type": 9, "data": {
        "custom_id": f"bbr_cadastro_modal_{tipo}", "title": titulo,
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": label, "style": 1,
            "placeholder": ph, "max_length": mx, "required": True}]}
            for cid, label, ph, mx in campos]}}


def _valores_modal(interacao):
    valores = {}
    for linha in (interacao.get("data") or {}).get("components") or []:
        for comp in linha.get("components") or []:
            valores[comp.get("custom_id", "")] = comp.get("value", "")
    return valores


def definicao_comando():
    return {"name": "nomeadmin", "type": 1, "dm_permission": False,
            "description": "Nome de administração: definir/ver [CARGO] Nome",
            "options": [
                {"name": "acao", "description": "O que fazer", "type": 3,
                 "required": True, "choices": [
                     {"name": c, "value": c}
                     for c in ("ajuda", "definir", "ver")]},
                {"name": "nome", "description":
                 "Qual seu nome para administradores?", "type": 3,
                 "required": False},
                {"name": "cargo", "description":
                 "Cargo do título (ex.: ADMIN MASTER)", "type": 3,
                 "required": False}]}

def _comando_nomeadmin(interacao):
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    opts = {o.get("name"): o.get("value") for o in
            (interacao.get("data") or {}).get("options") or []}
    acao = str(opts.get("acao") or "ajuda")
    if acao == "ver":
        reg = nome_admin_de(user.get("id"))
        return _resposta("👑 Seu nome de administração: **" +
                         (reg["titulo"] if reg else "ainda não definido") +
                         "**. Use `/nomeadmin acao:definir nome:SeuNome`.")
    if acao != "definir":
        return _resposta(
            "👑 **/nomeadmin** — nome de administração no padrão "
            "`[CARGO] Nome` (Paulo: `[FUNDADOR] Dg_Games`).\n"
            "`/nomeadmin acao:definir nome:Morena cargo:ADMIN MASTER`\n"
            "🔐 Senha nunca é pedida aqui: cadastro aprovado recebe "
            "código no privado e cria a senha só no site (mínimo 6).")
    if not _eh_staff(interacao):
        return _resposta("🔒 Só quem já é administração/streamer/líder "
                         "setado define nome de administração. Cadastro "
                         "novo: botão de cadastro de administração.")
    try:
        reg = registrar_nome_admin(user.get("id"), opts.get("nome"),
                                   opts.get("cargo") or "ADMINISTRACAO")
    except contas_jogador.ErroConta as exc:
        return _resposta(f"⚠️ {exc.mensagem}")
    aplicado = _aplicar_apelido(interacao.get("guild_id"),
                                user.get("id"), reg["titulo"])
    return _resposta(f"✅ Nome de administração registrado: "
                     f"**{reg['titulo']}**" +
                     (" e aplicado no seu apelido." if aplicado else
                      ". Apelido não mudou (hierarquia do Discord); "
                      "administração aplica manualmente."))

def tratar_interacao(interacao):
    """Retorna None se nao for cadastro (outros sistemas seguem)."""
    if (interacao.get("type") == 2 and
            (interacao.get("data") or {}).get("name") == "nomeadmin"):
        return _comando_nomeadmin(interacao)
    custom = str((interacao.get("data") or {}).get("custom_id", ""))
    if not custom.startswith("bbr_cadastro"):
        return None
    tipo_interacao = interacao.get("type")
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    try:
        if tipo_interacao == 3 and custom in (
                "bbr_cadastro_player", "bbr_cadastro_admin"):
            return _modal("admin" if custom.endswith("_admin") else "player")
        if tipo_interacao == 3 and custom.startswith(
                "bbr_cadastro_historico:"):
            if not _eh_staff(interacao):
                return _resposta("🔒 Histórico só para a administração.")
            with _con() as con:
                row = con.execute(
                    "SELECT * FROM cadastro_discord_pedidos WHERE id=?",
                    (custom.split(":", 1)[1],)).fetchone()
            if not row:
                return _resposta("⚠️ Pedido não encontrado.")
            return _resposta(
                f"🕘 `{row['id']}` {row['nick']} • {row['tipo']} • "
                f"status **{row['status']}** • nome administração: "
                f"**{titulo_admin(row['cargo'], row['nome_admin']) if row['nome_admin'] else '—'}**"
                f" • decidido por: {row['decidido_por'] or '—'}")
        if tipo_interacao == 3 and custom.startswith(
                ("bbr_cadastro_aprovar:", "bbr_cadastro_recusar:")):
            if not _eh_admin_alto(interacao):
                return _resposta("🔒 Só a administração alta (fundador/administrador) aprova cadastro de administração.")
            aprovar = custom.startswith("bbr_cadastro_aprovar:")
            pedido = decidir(custom.split(":", 1)[1], aprovar, user.get("id"))
            return _resposta(
                f"{'✅ Aprovado! Código enviado no privado do candidato.' if aprovar else '❌ Pedido recusado.'} "
                f"Protocolo `{pedido['id']}`.")
        if tipo_interacao == 5 and custom in (
                "bbr_cadastro_modal_player", "bbr_cadastro_modal_admin"):
            tipo = "admin" if custom.endswith("_admin") else "player"
            v = _valores_modal(interacao)
            if str(v.get("regras", "")).strip().lower() not in (
                    "sim", "s", "li", "aceito"):
                return _resposta(
                    "⚠️ Digite **SIM** confirmando as regras para enviar.")
            pedido = criar_pedido(
                tipo, user, interacao.get("guild_id"), v.get("nick"),
                v.get("email"),
                str(v.get("servidor", "brasilia")).strip().lower() or
                "brasilia", v.get("cargo", ""), v.get("nome_admin", ""))
            if tipo == "admin":
                return _resposta(
                    "👑 Pedido de administração enviado para aprovação da "
                    f"staff. Protocolo `{pedido['id']}`. Nome de "
                    f"administração: **{titulo_admin(pedido.get('cargo'), pedido['nome_admin'])}**. "
                    "Botões Aprovar/Recusar/Histórico foram para a staff; "
                    "se aprovado, o código chega no seu privado e você "
                    "cria a senha segura só no site (mínimo 6). Senha "
                    "nunca é pedida aqui.")
            return _resposta(
                "✅ Cadastro recebido! Enviei seu **código no privado** "
                f"(protocolo `{pedido['id']}`). Abra Minha conta no site, "
                "cole o código e crie sua senha só lá: " + SITE_CONTA)
    except contas_jogador.ErroConta as exc:
        return _resposta(f"⚠️ {exc.mensagem}")
    except Exception:
        return _resposta(
            "⚠️ Não consegui enviar o código no privado agora. Abra suas "
            "DMs para o servidor e tente de novo em alguns minutos.")
    return _resposta("⚠️ Formulário de cadastro não reconhecido.")


def listar_pedidos_painel(status="aguardando_aprovacao", limite=100):
    """Pedidos de cadastro para o painel (email mascarado, sem codigo)."""
    status = str(status or "").strip()
    with _con() as con:
        if status:
            rows = con.execute(
                "SELECT * FROM cadastro_discord_pedidos WHERE status=? "
                "ORDER BY criado_em DESC LIMIT ?",
                (status, max(1, min(300, int(limite))))).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM cadastro_discord_pedidos "
                "ORDER BY criado_em DESC LIMIT ?",
                (max(1, min(300, int(limite))),)).fetchall()
        contagens = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM cadastro_discord_pedidos "
            "GROUP BY status").fetchall()}
    return {
        "pedidos": [{
            "id": r["id"], "tipo": r["tipo"], "nick": r["nick"],
            "email_mascarado": _mascarar_email(r["email"]),
            "servidor": r["servidor"], "cargo": r["cargo"],
            "discord_nick": r["discord_nick"], "status": r["status"],
            "nome_admin": r["nome_admin"] if "nome_admin" in r.keys() else "",
            "titulo_admin": (titulo_admin(r["cargo"], r["nome_admin"])
                             if "nome_admin" in r.keys() and r["nome_admin"]
                             else ""),
            "conta_id": r["conta_id"], "criado_em": r["criado_em"],
            "atualizado_em": r["atualizado_em"],
        } for r in rows],
        "contagens": contagens,
    }
