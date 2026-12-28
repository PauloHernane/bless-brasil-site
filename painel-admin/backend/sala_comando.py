#!/usr/bin/env python3
"""SALA DE COMANDO - comandos por cargo + autorizacoes do Paulo.

Pedido do Paulo (2026-12-28): listar comandos dos admins de acordo
com o cargo e todos os comandos dele; canal separado onde player ja
com cargo ativado no jogo e no Discord usa comandos de acordo com o
cargo; painel de autorizacao para liberar comandos e beneficios.

Regras que NAO mudam:
- Bot so obedece ordens sensiveis do Paulo (dono). Listar comando de
  um cargo nao autoriza ninguem a mandar no bot.
- Autorizar/revogar comando ou beneficio: somente Paulo, com
  CONFIRMAR, tudo auditado com codigo AUT-...
- Player com cargo ve os comandos do cargo dele e pode SOLICITAR
  liberacao; quem decide e o Paulo.
- Beneficio com entrega conhecida (dinheiro/coins/diamantes/level/
  admin/org) vai pela ponte do painel; os demais ficam registrados
  como autorizacao pendente de entrega manual - sem fingir entrega.
- Comando de jogo continua valendo pelo cargo/nivel dentro da
  gamemode; a autorizacao aqui registra a liberacao do Paulo e
  libera o uso no Discord/sala. Para comando admin acima do nivel,
  o caminho real e o Paulo subir o admin do jogador (beneficio
  admin) - a sala mostra isso em vez de prometer o que nao executa.
"""
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

NOME = "🎛️ SALA DE COMANDO"
BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("SALA_COMANDO_DB",
                              STATE / "sala_comando.db"))
CATALOGO_PATH = Path(os.environ.get(
    "COMANDOS_CATALOGO_PATH", BASE / "comandos_catalogo.json"))

# Ganchos ligados pelo discord_painel.
AUDITAR = None        # (ator, acao, detalhe)
LOG_ADMIN = None      # (texto)
EXECUTAR_JOGO = None  # (acao, alvo, valor, motivo, autor) -> dict
CADASTRO_DE = None    # (discord_user_id) -> dict|None (nick/org/status)

OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")

# Cargos Discord conhecidos (id -> rotulo, grupo). Grupo decide a
# lista mostrada; nao autoriza ordem sensivel ao bot.
CARGOS = {
    "1586169380738441406": ("👑 FUNDADOR", "admin_alto"),
    "1585428535798141080": ("[🔰] MASTER", "admin_alto"),
    "1586021555127849111": ("[🔰] SUB CEO", "admin_alto"),
    "1586021556180492299": ("[⚜️] ADMIN", "admin_alto"),
    "1586918077742714980": ("🛡️ ADMINISTRADOR", "admin_alto"),
    "1586021557568929875": ("[🔰] MODERADOR", "equipe"),
    "1586021561431892039": ("[🔰] STAFF", "equipe"),
    "1586918079760306341": ("🧑‍💻 HELPER", "equipe"),
    "1586021558978351247": ("[🔰] CONFIGURADOR DISCORD", "equipe"),
    "1586064609993826334": ("[🔰] MANAGER", "equipe"),
    "1585423110319120616": ("👑 LÍDER", "lider"),
    "1586918082063106131": ("🏛️ PREFEITURA", "org"),
    "1586948807403511838": ("🪖 EXÉRCITO BRASILEIRO", "org"),
    "1586948809118978129": ("⛓️ POLÍCIA PENAL", "org"),
    "1586948811178254407": ("🚓 POLÍCIA MILITAR MUNICIPAL", "org"),
    "1586918084864647260": ("🚔 POLÍCIA", "org"),
    "1586918088060829847": ("🚦 SMT", "org"),
    "1586918089512067155": ("🏥 HOSPITAL", "org"),
    "1586918092007538861": ("📰 BLESS NEWS", "org"),
    "1586948813212622908": ("✈️ BLESS LINHAS AÉREAS", "org"),
    "1586948815217238096": ("🟣 ROXOS", "org"),
    "1586948816974782474": ("🟢 VERDES", "org"),
    "1586948819168403476": ("⚫ MÁFIA DA COLINA", "org"),
    "1586948821718667406": ("🔵 MÁFIA DO LITORAL", "org"),
    "1587167114085793832": ("⚖️ JUIZ", "justica"),
    "1587167116144939078": ("📜 PROMOTOR", "justica"),
    "1586021568381853696": ("[💼] ADVOGADO", "justica"),
    "1587167118951194694": ("🏛️ CARTÓRIO", "justica"),
    "1586021564405780520": ("[📷] STREAMER", "streamer"),
    "1586918094696349706": ("💎 VIP DIAMANTE", "vip"),
    "1586918096952631467": ("🥇 VIP OURO", "vip"),
    "1586918099112698058": ("🥈 VIP PRATA", "vip"),
    "1586918104145989652": ("🥉 VIP BRONZE", "vip"),
    "1586958827268608203": ("✅ VERIFICADO", "jogador"),
    "1587167109501427944": ("🪪 CIDADÃO", "jogador"),
    "1586918100710854828": ("🎮 JOGADOR", "jogador"),
    "1586021638258823301": ("[🧑] CIVIL", "jogador"),
    "1587167112156160070": ("🔒 PRESO", "preso"),
}
# Cargo de lider de org (nome contem LIDER) entra como lider mesmo
# sem estar na tabela: resolvido pelo nome quando o backend passa.
GRUPOS_ORDEM = ["paulo", "admin_alto", "equipe", "lider", "justica",
                "org", "streamer", "vip", "jogador", "preso"]
GRUPO_ROTULO = {
    "paulo": "👑 PAULO — DONO/FUNDADOR (TODOS)",
    "admin_alto": "👑 ADMINISTRAÇÃO ALTA",
    "equipe": "🛡️ EQUIPE (MODERADOR/STAFF/HELPER)",
    "lider": "👑 LÍDER DE ORGANIZAÇÃO/FACÇÃO",
    "justica": "⚖️ JUSTIÇA (JUIZ/PROMOTOR/ADVOGADO/CARTÓRIO)",
    "org": "🏛️ MEMBRO DE ORGANIZAÇÃO/FACÇÃO/MÁFIA",
    "streamer": "📷 STREAMER",
    "vip": "💎 VIP",
    "jogador": "🎮 JOGADOR VERIFICADO/CIDADÃO",
    "preso": "🔒 PRESO",
}
# Nivel admin do jogo equivalente para a LISTA (nao concede nada):
# equipe ve Admin 1-2, admin alto ve Admin 1-6, Paulo ve tudo (1-7).
GRUPO_ADMIN_MAX = {"paulo": 7, "admin_alto": 6, "equipe": 2}

BENEFICIOS = {
    "dinheiro": ("💵 DINHEIRO NA CIDADE", "dar_dinheiro"),
    "coins": ("🪙 BLESS COINS", "dar_coins"),
    "diamantes": ("💎 DIAMANTES", "dar_diamantes"),
    "level": ("⭐ LEVEL", "set_level"),
    "admin": ("👑 NÍVEL ADMIN (0-6)", "set_admin"),
    "org": ("🏛️ ENTRAR EM ORGANIZAÇÃO", "org_convidar"),
    "vip_bronze": ("🥉 VIP BRONZE", None),
    "vip_prata": ("🥈 VIP PRATA", None),
    "vip_ouro": ("🥇 VIP OURO", None),
    "vip_diamante": ("💎 VIP DIAMANTE", None),
    "streamer": ("📷 CARGO STREAMER", None),
    "verificado": ("✅ VERIFICADO/CIDADÃO", None),
    "documentos": ("🪪 DOCUMENTOS DO CARTÓRIO", None),
    "licencas": ("🚗 LICENÇAS/CNH", None),
    "veiculo": ("🚗 VEÍCULO/GARAGEM", None),
    "skin": ("👕 SKIN DO CRIADOR", None),
    "casa": ("🏠 CASA/EMPRESA", None),
    "codigo_promo": ("🎟️ CÓDIGO PROMOCIONAL", None),
}

DISCORD_JOGADOR = [
    "/menu — menu clicável de tudo", "/cadastro — cadastro de player",
    "/ticket e /meu-ticket — atendimento com protocolo",
    "/loja, /comprar, /pedido — loja Pix direto",
    "/ponto — bate-ponto da sua org", "/jornal — Jornal Bless Brasil",
    "/tocar e salas SPOTIFY — música",
    "/formulario-lider — recrutamento de líder (quando aberto)",
]
DISCORD_PAULO = [
    "/admin-comandos — barra completa da administração",
    "/conecte — todos os sistemas", "/lari — IA maior",
    "BOT MANUTENÇÃO — orgs/sistemas/bugs/cargos",
    "MANUTENÇÃO DO APK e MANUTENÇÃO UNIFICADA",
    "BLESS GUARDIÃ — bugs e atualização segura",
    "Painel do criador, loja Pix (confirmar), cadastros, tickets, "
    "recrutamento, rede de orgs, jornal/Bless News",
    "SALA DE COMANDO — autorizar/revogar comandos e benefícios",
]

_catalogo = None


def catalogo():
    global _catalogo
    if _catalogo is None:
        try:
            dados = json.loads(CATALOGO_PATH.read_text(encoding="utf-8"))
            _catalogo = dados.get("comandos") or []
        except Exception:
            _catalogo = []
    return _catalogo


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS sala_autorizacoes(
      codigo TEXT PRIMARY KEY, alvo_tipo TEXT, alvo TEXT,
      item_tipo TEXT, item TEXT, efeito TEXT, valor TEXT,
      expira_em INTEGER, motivo TEXT, status TEXT,
      criado_por TEXT, criado_em INTEGER, revogado_por TEXT,
      revogado_em INTEGER, entrega TEXT);
    CREATE TABLE IF NOT EXISTS sala_solicitacoes(
      codigo TEXT PRIMARY KEY, discord_user_id TEXT, nick TEXT,
      item_tipo TEXT, item TEXT, motivo TEXT, status TEXT,
      criado_em INTEGER, decidido_por TEXT, decidido_em INTEGER);
    CREATE TABLE IF NOT EXISTS sala_historico(
      id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT, acao TEXT,
      detalhe TEXT, ator TEXT, criado_em INTEGER);
    """)
    return con


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", t.lower())


def _limpar(texto, limite=200):
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]",
                   str(texto or ""))
    return texto.strip()[:limite]


def grupos_do_membro(member, user):
    """Grupos pelo cargo Discord + Paulo pelo ID do dono."""
    if str((user or {}).get("id")) == str(OWNER_ID):
        return ["paulo"]
    grupos = []
    for rid in (member or {}).get("roles", []) or []:
        item = CARGOS.get(str(rid))
        if item and item[1] not in grupos:
            grupos.append(item[1])
    return sorted(grupos, key=lambda g: GRUPOS_ORDEM.index(g)
                  if g in GRUPOS_ORDEM else 99)


def cargos_do_membro(member):
    return [CARGOS[str(r)][0] for r in (member or {}).get("roles", []) or []
            if str(r) in CARGOS]


def admin_max(grupos):
    return max([GRUPO_ADMIN_MAX.get(g, 0) for g in grupos] or [0])


def comandos_para(grupos):
    """Comandos da cidade que o cargo alcanca (lista, nao concessao)."""
    teto = admin_max(grupos)
    out = []
    for c in catalogo():
        if c["admin_min"]:
            if c["admin_min"] <= teto:
                out.append(c)
        elif c["escopo"] == "vip":
            if "vip" in grupos or teto:
                out.append(c)
        elif c["escopo"] == "lider":
            if "lider" in grupos or teto:
                out.append(c)
        elif c["escopo"] == "cargo":
            if grupos and grupos != ["preso"]:
                out.append(c)
        else:
            out.append(c)
    return out


def _registrar(codigo, acao, detalhe, ator):
    with db() as con:
        con.execute("INSERT INTO sala_historico(codigo,acao,detalhe,ator,"
                    "criado_em) VALUES(?,?,?,?,?)",
                    (codigo, acao, _limpar(detalhe, 300), str(ator)[:80],
                     int(time.time())))
    if AUDITAR:
        AUDITAR(ator, f"sala_comando:{acao}", _limpar(detalhe, 200))
    if LOG_ADMIN:
        LOG_ADMIN(f"{NOME} `{codigo}` **{acao}** — "
                  f"{_limpar(detalhe, 220)} (por {ator})")


def autorizacoes_ativas(alvo=None, limite=50):
    agora = int(time.time())
    with db() as con:
        rows = con.execute(
            "SELECT * FROM sala_autorizacoes WHERE status='ATIVA' "
            "ORDER BY criado_em DESC LIMIT ?", (limite,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d["expira_em"] and d["expira_em"] < agora:
            continue
        if alvo and _norm(d["alvo"]) != _norm(alvo):
            continue
        out.append(d)
    return out


def _item_valido(item_tipo, item):
    item = str(item or "").strip().lower()
    if item_tipo == "beneficio":
        if item not in BENEFICIOS:
            raise ValueError("BENEFÍCIO NÃO ENCONTRADO. Use um destes: "
                             + ", ".join(BENEFICIOS) + ".")
        return item
    nome = item if item.startswith("/") else "/" + item
    nome = nome.split()[0]
    if nome not in {c["nome"] for c in catalogo()}:
        raise ValueError(f"COMANDO {nome} NÃO ESTÁ NO CATÁLOGO DA CIDADE.")
    return nome


def autorizar(alvo_tipo, alvo, item_tipo, item, efeito="permitir",
              valor="", dias=0, motivo="", ator="paulo"):
    """Somente Paulo (trava no discord_painel). Cria AUT-... ."""
    alvo_tipo = str(alvo_tipo or "").strip().lower()
    if alvo_tipo not in ("nick", "cargo", "discord"):
        raise ValueError("ALVO: use nick, cargo ou discord.")
    alvo = _limpar(alvo, 60)
    if not alvo:
        raise ValueError("INFORME O ALVO (nick/cargo/ID Discord).")
    item_tipo = str(item_tipo or "").strip().lower()
    if item_tipo not in ("comando", "beneficio"):
        raise ValueError("ITEM: use comando ou beneficio.")
    item = _item_valido(item_tipo, item)
    efeito = str(efeito or "permitir").strip().lower()
    if efeito not in ("permitir", "negar"):
        raise ValueError("EFEITO: permitir ou negar.")
    try:
        dias = int(dias or 0)
    except (TypeError, ValueError):
        dias = 0
    expira = int(time.time()) + dias * 86400 if dias > 0 else 0
    codigo = "AUT-" + secrets.token_hex(3).upper()
    entrega = "registrada"
    # Beneficio com entrega conhecida e alvo nick: ponte do painel.
    if (item_tipo == "beneficio" and efeito == "permitir"
            and alvo_tipo == "nick"):
        acao_jogo = BENEFICIOS[item][1]
        if acao_jogo and EXECUTAR_JOGO:
            try:
                r = EXECUTAR_JOGO(acao_jogo, alvo, str(valor or ""),
                                  "SALA DE COMANDO autorizacao " + codigo,
                                  ator) or {}
                entrega = ("entregue: " + str(r.get("msg") or "ok")[:120]
                           if r.get("ok") else
                           "pendente: " + str(r.get("msg") or "ponte")[:120])
            except Exception as exc:
                entrega = f"pendente: ponte falhou ({type(exc).__name__})"
        elif acao_jogo:
            entrega = "pendente: ponte do jogo nao ligada"
        else:
            entrega = "pendente de entrega manual do Paulo"
    with db() as con:
        con.execute(
            "INSERT INTO sala_autorizacoes VALUES(?,?,?,?,?,?,?,?,?,"
            "'ATIVA',?,?,NULL,NULL,?)",
            (codigo, alvo_tipo, alvo, item_tipo, item, efeito,
             _limpar(valor, 60), expira, _limpar(motivo, 200), ator,
             int(time.time()), entrega))
    _registrar(codigo, "autorizar",
               f"{efeito} {item_tipo} {item} para {alvo_tipo}:{alvo} "
               f"valor={valor} dias={dias} entrega={entrega}", ator)
    return {"codigo": codigo, "item": item, "entrega": entrega,
            "expira_em": expira}


def revogar(codigo, ator="paulo"):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        cur = con.execute(
            "UPDATE sala_autorizacoes SET status='REVOGADA',"
            "revogado_por=?,revogado_em=? WHERE codigo=? AND "
            "status='ATIVA'", (ator, int(time.time()), codigo))
    if not cur.rowcount:
        raise ValueError("AUTORIZAÇÃO NÃO ENCONTRADA OU JÁ REVOGADA.")
    _registrar(codigo, "revogar", "autorizacao revogada", ator)
    return codigo


def solicitar(user, nick, item_tipo, item, motivo=""):
    item_tipo = str(item_tipo or "").strip().lower()
    if item_tipo not in ("comando", "beneficio"):
        raise ValueError("ITEM: use comando ou beneficio.")
    item = _item_valido(item_tipo, item)
    codigo = "SOL-" + secrets.token_hex(3).upper()
    with db() as con:
        con.execute("INSERT INTO sala_solicitacoes VALUES(?,?,?,?,?,"
                    "?,'PENDENTE',?,NULL,NULL)",
                    (codigo, str((user or {}).get("id", "")),
                     _limpar(nick, 24), item_tipo, item,
                     _limpar(motivo, 200), int(time.time())))
    _registrar(codigo, "solicitar",
               f"{nick} pede {item_tipo} {item}: {motivo}",
               f"discord:{(user or {}).get('id')}")
    return codigo


def decidir_solicitacao(codigo, aprovar, ator="paulo", dias=0, valor=""):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM sala_solicitacoes WHERE "
                          "codigo=?", (codigo,)).fetchone()
        if not row or row["status"] != "PENDENTE":
            raise ValueError("SOLICITAÇÃO NÃO ENCONTRADA OU JÁ DECIDIDA.")
        con.execute("UPDATE sala_solicitacoes SET status=?,"
                    "decidido_por=?,decidido_em=? WHERE codigo=?",
                    ("APROVADA" if aprovar else "RECUSADA", ator,
                     int(time.time()), codigo))
    if not aprovar:
        _registrar(codigo, "recusar_solicitacao", row["item"], ator)
        return {"codigo": codigo, "aprovada": False}
    aut = autorizar("nick", row["nick"], row["item_tipo"], row["item"],
                    "permitir", valor=valor, dias=dias,
                    motivo="solicitacao " + codigo, ator=ator)
    return {"codigo": codigo, "aprovada": True, "autorizacao": aut}


def solicitacoes_pendentes(limite=20):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM sala_solicitacoes WHERE status='PENDENTE' "
            "ORDER BY criado_em LIMIT ?", (limite,))]


def texto_status(member=None, user=None):
    total = len(catalogo())
    admin = sum(1 for c in catalogo() if c["admin_min"])
    grupos = grupos_do_membro(member, user) if user else []
    linhas = [f"{NOME} — COMANDOS POR CARGO + AUTORIZAÇÕES",
              f"🏙️ Catálogo da cidade: **{total} comandos** "
              f"({admin} de admin, por nível 1-7).",
              "🔒 Bot só obedece ordens sensíveis do **Paulo**. "
              "Cargo lista comando; não manda no bot."]
    if grupos:
        linhas.append("🎖️ Seu cargo: " + ", ".join(
            GRUPO_ROTULO[g] for g in grupos))
        linhas.append(f"📋 Comandos ao seu alcance na lista: "
                      f"**{len(comandos_para(grupos))}**")
    linhas.append(f"✅ Autorizações ativas: "
                  f"**{len(autorizacoes_ativas(limite=200))}** · "
                  f"solicitações pendentes: "
                  f"**{len(solicitacoes_pendentes(100))}**")
    linhas.append("👇 Toque: MEUS COMANDOS · COMANDOS POR CARGO · "
                  "BENEFÍCIOS · SOLICITAR LIBERAÇÃO.")
    return "\n".join(linhas)[:1900]


def texto_por_cargo():
    linhas = [f"{NOME} — 📋 COMANDOS POR CARGO",
              "Admin é cumulativo (Admin 4 usa Admin 1-4). "
              "Lista completa no arquivo COMANDOS-POR-CARGO.md "
              "fixado nesta sala."]
    for nivel in range(1, 8):
        grupo = [c for c in catalogo() if c["admin_min"] == nivel]
        nomes = ", ".join(c["nome"] for c in grupo[:14])
        linhas.append(f"**Admin {nivel}+ ({len(grupo)}):** {nomes}"
                      + (" …" if len(grupo) > 14 else ""))
    for escopo, rotulo in (("lider", "👑 Líder/prefeito"),
                           ("cargo", "🏛️ Org/facção/profissão"),
                           ("vip", "💎 VIP"),
                           ("jogador", "🎮 Jogador")):
        grupo = [c for c in catalogo()
                 if not c["admin_min"] and c["escopo"] == escopo]
        linhas.append(f"**{rotulo} ({len(grupo)}):** "
                      + ", ".join(c["nome"] for c in grupo[:12])
                      + (" …" if len(grupo) > 12 else ""))
    linhas.append("**Discord (jogador):** " + " · ".join(DISCORD_JOGADOR))
    linhas.append("**Discord (Paulo):** " + " · ".join(DISCORD_PAULO))
    return "\n".join(linhas)[:1950]


def texto_meus_comandos(member, user, pagina=0):
    grupos = grupos_do_membro(member, user)
    if not grupos:
        return ("🔒 VOCÊ AINDA NÃO TEM CARGO ATIVADO. Faça o cadastro "
                "no canal de cadastro, aguarde aprovação e volte aqui.")
    cmds = comandos_para(grupos)
    por_pagina = 40
    paginas = max(1, (len(cmds) + por_pagina - 1) // por_pagina)
    pagina = max(0, min(int(pagina or 0), paginas - 1))
    parte = cmds[pagina * por_pagina:(pagina + 1) * por_pagina]
    linhas = [f"{NOME} — 🎖️ SEUS COMANDOS "
              f"({', '.join(GRUPO_ROTULO[g] for g in grupos)})",
              f"Total ao seu alcance: **{len(cmds)}** · página "
              f"{pagina + 1}/{paginas}"]
    atual = None
    for c in parte:
        nivel = c["admin_min"]
        rotulo = f"Admin {nivel}+" if nivel else c["categoria"]
        if rotulo != atual:
            linhas.append(f"**{rotulo}**")
            atual = rotulo
        linhas.append(f"`{c['uso']}` — {c['descricao'][:70]}")
    if "paulo" in grupos:
        linhas.append("**Discord (só você):** " + " · ".join(DISCORD_PAULO))
    return "\n".join(linhas)[:1950]


def texto_beneficios():
    linhas = [f"{NOME} — 🎁 BENEFÍCIOS QUE O PAULO PODE LIBERAR"]
    for bid, (nome, acao) in BENEFICIOS.items():
        linhas.append(f"• **{nome}** (`{bid}`)"
                      + (" — entrega pela ponte do painel" if acao
                         else " — entrega manual registrada"))
    linhas.append("Player solicita pelo botão; Paulo aprova ou recusa "
                  "no painel de autorizações. Pix continua manual: "
                  "comprovante sozinho não libera nada.")
    return "\n".join(linhas)[:1900]


def texto_autorizacoes(limite=20):
    rows = autorizacoes_ativas(limite=limite)
    if not rows:
        return f"{NOME} — ✅ NENHUMA AUTORIZAÇÃO ATIVA."
    linhas = [f"{NOME} — ✅ AUTORIZAÇÕES ATIVAS ({len(rows)})"]
    for r in rows:
        validade = (time.strftime("%d/%m/%Y", time.localtime(r["expira_em"]))
                    if r["expira_em"] else "sem validade")
        linhas.append(
            f"`{r['codigo']}` {r['efeito']} **{r['item']}** para "
            f"{r['alvo_tipo']}:{r['alvo']} · {validade} · {r['entrega']}")
    return "\n".join(linhas)[:1950]


def texto_solicitacoes():
    rows = solicitacoes_pendentes()
    if not rows:
        return f"{NOME} — 📥 NENHUMA SOLICITAÇÃO PENDENTE."
    linhas = [f"{NOME} — 📥 SOLICITAÇÕES PENDENTES ({len(rows)})"]
    for r in rows:
        linhas.append(f"`{r['codigo']}` **{r['nick']}** pede "
                      f"{r['item_tipo']} **{r['item']}**"
                      + (f" — {r['motivo']}" if r["motivo"] else ""))
    linhas.append("Paulo decide no painel: APROVAR/RECUSAR SOLICITAÇÃO.")
    return "\n".join(linhas)[:1950]


def texto_historico(limite=20):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM sala_historico ORDER BY id DESC LIMIT ?",
            (limite,))]
    if not rows:
        return f"{NOME} — 📜 HISTÓRICO VAZIO."
    linhas = [f"{NOME} — 📜 HISTÓRICO DE AUTORIZAÇÕES"]
    for r in rows:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(r["criado_em"]))
        linhas.append(f"{quando} `{r['codigo']}` **{r['acao']}** — "
                      f"{r['detalhe'][:120]}")
    return "\n".join(linhas)[:1950]


def componentes(paulo=False, pagina=0):
    def btn(rotulo, cid, estilo=1):
        return {"type": 2, "style": estilo, "label": rotulo[:80],
                "custom_id": cid}
    linhas = [
        {"type": 1, "components": [
            btn("🎖️ MEUS COMANDOS", "sala:meus", 3),
            btn("📋 COMANDOS POR CARGO", "sala:por-cargo"),
            btn("🎁 BENEFÍCIOS", "sala:beneficios", 2),
            btn("📥 SOLICITAR LIBERAÇÃO", "sala:solicitar", 3)]},
        {"type": 1, "components": [
            btn("◀️ PÁGINA ANTERIOR", f"sala:meus:{max(0, pagina - 1)}", 2),
            btn("▶️ PRÓXIMA PÁGINA", f"sala:meus:{pagina + 1}", 2),
            btn("📊 STATUS DA SALA", "sala:status", 2)]},
    ]
    if paulo:
        linhas += [
            {"type": 1, "components": [
                btn("✅ AUTORIZAR", "sala:autorizar", 3),
                btn("🚫 REVOGAR", "sala:revogar", 4),
                btn("✅ AUTORIZAÇÕES ATIVAS", "sala:autorizacoes"),
                btn("📥 SOLICITAÇÕES", "sala:solicitacoes", 2)]},
            {"type": 1, "components": [
                btn("🟢 APROVAR SOLICITAÇÃO", "sala:aprovar", 3),
                btn("🔴 RECUSAR SOLICITAÇÃO", "sala:recusar", 4),
                btn("📜 HISTÓRICO", "sala:historico", 2)]},
        ]
    return linhas


def modal(acao):
    campos = {
        "solicitar": [("nick", "Nick exato na cidade", True),
                      ("item_tipo", "comando ou beneficio", True),
                      ("item", "Ex.: /criador ou vip_ouro", True),
                      ("motivo", "Motivo do pedido", False)],
        "autorizar": [("alvo_tipo", "nick, cargo ou discord", True),
                      ("alvo", "Nick/cargo/ID Discord", True),
                      ("item_tipo", "comando ou beneficio", True),
                      ("item", "Ex.: /ban ou diamantes", True),
                      ("valor", "Valor (beneficio) ou vazio", False)],
        "revogar": [("codigo", "Codigo AUT-...", True),
                    ("confirmar", "Digite CONFIRMAR", True)],
        "aprovar": [("codigo", "Codigo SOL-...", True),
                    ("valor", "Valor (beneficio) ou vazio", False),
                    ("confirmar", "Digite CONFIRMAR", True)],
        "recusar": [("codigo", "Codigo SOL-...", True),
                    ("confirmar", "Digite CONFIRMAR", True)],
    }[acao]
    # autorizar pede efeito/dias/motivo/confirmar em campos extras
    if acao == "autorizar":
        campos = campos[:4] + [("efeito_dias",
                                "permitir/negar + dias (ex.: permitir 30)",
                                False),
                               ("confirmar", "Digite CONFIRMAR", True)]
    return {"title": f"{NOME} — {acao.upper()}"[:45],
            "custom_id": f"sala_modal:{acao}",
            "components": [{"type": 1, "components": [{
                "type": 4, "custom_id": cid, "label": rotulo[:45],
                "style": 1, "required": obrig, "max_length": 100}]}
                for cid, rotulo, obrig in campos]}


def tratar_componente(interacao, resposta, eh_paulo, pagina=0):
    custom = interacao.get("data", {}).get("custom_id", "")
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    if acao in ("autorizar", "revogar", "aprovar", "recusar",
                "autorizacoes", "solicitacoes", "historico"):
        if not eh_paulo:
            return resposta("🔒 O PAINEL DE AUTORIZAÇÕES É SOMENTE "
                            "DO PAULO.")
        if acao in ("autorizar", "revogar", "aprovar", "recusar"):
            return {"type": 9, "data": modal(acao)}
        texto = {"autorizacoes": texto_autorizacoes,
                 "solicitacoes": texto_solicitacoes,
                 "historico": texto_historico}[acao]()
        return resposta(texto, components=componentes(paulo=True))
    if acao == "solicitar":
        return {"type": 9, "data": modal("solicitar")}
    if acao == "meus" or acao.startswith("meus:"):
        if ":" in acao:
            try:
                pagina = int(acao.split(":", 1)[1])
            except ValueError:
                pagina = 0
        return resposta(texto_meus_comandos(member, user, pagina),
                        components=componentes(paulo=eh_paulo,
                                               pagina=pagina))
    if acao == "por-cargo":
        return resposta(texto_por_cargo(),
                        components=componentes(paulo=eh_paulo))
    if acao == "beneficios":
        return resposta(texto_beneficios(),
                        components=componentes(paulo=eh_paulo))
    return resposta(texto_status(member, user),
                    components=componentes(paulo=eh_paulo))


def tratar_modal(interacao, resposta, eh_paulo):
    custom = interacao.get("data", {}).get("custom_id", "")
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    campos = {}
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            campos[comp.get("custom_id", "")] = str(
                comp.get("value", "")).strip()
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    ator = f"discord:{user.get('id')}"
    try:
        if acao == "solicitar":
            if not grupos_do_membro(member, user):
                return resposta("🔒 FAÇA O CADASTRO E AGUARDE O CARGO "
                                "ANTES DE SOLICITAR LIBERAÇÃO.")
            codigo = solicitar(user, campos.get("nick", ""),
                               campos.get("item_tipo", ""),
                               campos.get("item", ""),
                               campos.get("motivo", ""))
            return resposta(f"📥 **SOLICITAÇÃO REGISTRADA** `{codigo}`\n"
                            "O Paulo decide no painel de autorizações.",
                            components=componentes(paulo=eh_paulo))
        if not eh_paulo:
            return resposta("🔒 SOMENTE O PAULO AUTORIZA/REVOGA.")
        if campos.get("confirmar", "").upper() != "CONFIRMAR":
            return resposta("Digite CONFIRMAR para executar.")
        if acao == "autorizar":
            efeito, dias = "permitir", 0
            bruto = campos.get("efeito_dias", "").lower().split()
            if bruto:
                efeito = bruto[0]
                if len(bruto) > 1 and bruto[1].isdigit():
                    dias = int(bruto[1])
            r = autorizar(campos.get("alvo_tipo", ""),
                          campos.get("alvo", ""),
                          campos.get("item_tipo", ""),
                          campos.get("item", ""), efeito,
                          valor=campos.get("valor", ""), dias=dias,
                          ator=ator)
            return resposta(
                f"✅ **AUTORIZAÇÃO CRIADA** `{r['codigo']}` — "
                f"**{r['item']}** · entrega: {r['entrega']}",
                components=componentes(paulo=True))
        if acao == "revogar":
            codigo = revogar(campos.get("codigo", ""), ator)
            return resposta(f"🚫 **REVOGADA** `{codigo}`",
                            components=componentes(paulo=True))
        if acao in ("aprovar", "recusar"):
            r = decidir_solicitacao(campos.get("codigo", ""),
                                    acao == "aprovar", ator,
                                    valor=campos.get("valor", ""))
            if r["aprovada"]:
                aut = r["autorizacao"]
                return resposta(
                    f"🟢 **APROVADA** `{r['codigo']}` → autorização "
                    f"`{aut['codigo']}` (**{aut['item']}**) · "
                    f"entrega: {aut['entrega']}",
                    components=componentes(paulo=True))
            return resposta(f"🔴 **RECUSADA** `{r['codigo']}`",
                            components=componentes(paulo=True))
    except ValueError as exc:
        return resposta("⚠️ " + str(exc),
                        components=componentes(paulo=eh_paulo))
    return resposta("Formulario nao reconhecido.")
