#!/usr/bin/env python3
"""BOT MANUTENCAO - acesso total do FUNDADOR pelo Discord.

Pedido do Paulo (2026-12-28): depois de identificar erros/bugs, o
bot conserta pelo comando dele no Discord; mesmo comando de
manutencao da cidade: trocar nomes/cargos, ativar/desativar
faccoes e orgs, criar ou dissolver sistemas com problema,
dissolver orgs/favelas/mafias - acesso total da cidade pelo
Discord, com o nome BOT MANUTENCAO.

Como funciona (honesto):
- Somente o FUNDADOR executa (categoria propria na barra de
  comandos admin, clicavel, sem depender de slash - o Discord ja
  bateu o limite de 100 comandos).
- Toda acao pede CONFIRMAR digitado; destrutivas (dissolver org,
  desativar org/sistema) pedem tambem o NOME EXATO digitado.
- Orgs/faccoes/mafias/favelas: renomear, ativar, desativar,
  criar (vaga livre no jogo + cargo/canal no Discord), dissolver
  (jogo limpa lider/membros com backup no log; Discord arquiva
  cargo/canal renomeando para DESATIVADA e escondendo - nada e
  apagado de vez), trocar lider.
- Sistemas: ligar/desligar com estado gravado; sistemas do
  Discord (tickets, jornal, musica, loja...) sao barrados aqui
  no backend; o estado tambem vai para o jogo (placa/anuncio).
- Bugs: varredura da Bless Guardia + aprovar correcao COR-... +
  enfileirar atualizacao segura (cidade vazia, aviso 30s).
  Correcao de codigo/APK nunca sobe sozinha: aprovada aqui, gera
  build de teste e so promove depois de entrar na cidade.
- Nomes/cargos Discord: renomear cargo/canal, criar cargo/canal.
  Precisa do DISCORD_BOT_TOKEN no Render; sem ele a parte Discord
  fica registrada como pendente (nada se perde) e a parte do
  jogo executa normalmente pela ponte.
- Tudo fica na auditoria do painel e no canal de logs admin.
"""
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

NOME = "🛠️ BOT MANUTENÇÃO"
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("BOT_MANUTENCAO_DB",
                              STATE / "bot_manutencao.db"))

# Ganchos ligados pelo discord_painel (evita import circular).
EXECUTAR_JOGO = None      # (acao, alvo, valor, motivo, autor) -> dict
DISCORD_REST = None       # (metodo, caminho, corpo, motivo) -> dados
GUILD_ID = ""
AUDITAR = None            # (ator, acao, detalhe)
LOG_ADMIN = None          # (texto)
GUARDIA = None            # modulo manutencao_ia
RECRUTAMENTO = None       # (org_id, aberto, ator) -> item

# Orgs conhecidas: id Discord -> (nome, tipo, id no jogo)
ORGS = {
    "prefeitura": ("🏛️ PREFEITURA", "ORGANIZAÇÃO OFICIAL", 1),
    "policia-penal": ("⛓️ POLÍCIA PENAL", "ORGANIZAÇÃO OFICIAL", 2),
    "smt": ("🚦 SMT", "ORGANIZAÇÃO OFICIAL", 3),
    "policia-militar-municipal": ("🚓 POLÍCIA MILITAR MUNICIPAL",
                                  "ORGANIZAÇÃO OFICIAL", 4),
    "exercito-brasileiro": ("🪖 EXÉRCITO BRASILEIRO",
                            "ORGANIZAÇÃO OFICIAL", 6),
    "roxos": ("🟣 ROXOS", "FACÇÃO/FAVELA", 11),
    "verdes": ("🟢 VERDES", "FACÇÃO/FAVELA", 13),
    "mafia-da-colina": ("⚫ MÁFIA DA COLINA", "MÁFIA", 15),
    "policia-federal": ("🚔 POLÍCIA FEDERAL",
                        "ORGANIZAÇÃO OFICIAL", 39),
    "mafia-do-litoral": ("🔵 MÁFIA DO LITORAL", "MÁFIA", 41),
    "hospital": ("🏥 HOSPITAL", "ORGANIZAÇÃO OFICIAL", 42),
    "bless-news": ("📰 BLESS NEWS", "ORGANIZAÇÃO OFICIAL", 43),
    "bless-linhas-aereas": ("✈️ BLESS LINHAS AÉREAS",
                            "ORGANIZAÇÃO OFICIAL", 49),
}
TIPOS_ORG = {"organizacao", "faccao", "mafia", "favela", "oficial"}

SISTEMAS = {
    "tickets": "🎫 TICKETS (denúncia/bug/geral)",
    "jornal": "🗞️ JORNAL BLESS BRASIL",
    "bless_news": "📺 BLESS NEWS",
    "musica": "🎵 MÚSICA SPOTIFY",
    "bate_ponto": "🕐 BATE-PONTO",
    "recrutamento": "📝 RECRUTAMENTO DE LÍDERES",
    "loja_pix": "🛒 LOJA PIX",
    "uber": "🚕 UBER BLESS",
    "cidade_rio": "🏖️ CIDADE RIO",
    "pacote_rp": "🎭 PACOTE RP (criador/garagem)",
    "avisos_admin": "🔔 AVISOS DA ADMINISTRAÇÃO",
    "guardia": "🤖 BLESS GUARDIÃ",
    "ia_discord": "🧠 IA DO DISCORD",
    "rede_orgs": "🌐 REDE DE DISCORDS DAS ORGS",
}


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS manut_orgs(
      org_id TEXT PRIMARY KEY, nome TEXT, tipo TEXT,
      jogo_id INTEGER, ativa INTEGER DEFAULT 1,
      cargo_id TEXT, canal_id TEXT, atualizado_em INTEGER);
    CREATE TABLE IF NOT EXISTS manut_sistemas(
      sistema TEXT PRIMARY KEY, ativo INTEGER DEFAULT 1,
      atualizado_em INTEGER, atualizado_por TEXT);
    CREATE TABLE IF NOT EXISTS manut_operacoes(
      codigo TEXT PRIMARY KEY, acao TEXT, alvo TEXT, detalhe TEXT,
      resultado TEXT, ator TEXT, criado_em INTEGER);
    """)
    return con


def _slug(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    return t[:40] or "org"


def _sem_emoji(texto):
    return re.sub(r"^[^\w]+", "", str(texto or ""), flags=re.UNICODE).strip()


def orgs():
    """Orgs conhecidas + criadas pelo BOT MANUTENCAO."""
    with db() as con:
        rows = {r["org_id"]: dict(r) for r in
                con.execute("SELECT * FROM manut_orgs")}
    out = {}
    for org_id, (nome, tipo, jogo_id) in ORGS.items():
        row = rows.get(org_id, {})
        out[org_id] = {
            "id": org_id, "nome": row.get("nome") or nome,
            "tipo": row.get("tipo") or tipo,
            "jogo_id": row.get("jogo_id") or jogo_id,
            "ativa": bool(row.get("ativa", 1)),
            "cargo_id": row.get("cargo_id"),
            "canal_id": row.get("canal_id"),
        }
    for org_id, row in rows.items():
        if org_id not in out:
            out[org_id] = {
                "id": org_id, "nome": row["nome"], "tipo": row["tipo"],
                "jogo_id": row["jogo_id"],
                "ativa": bool(row["ativa"]),
                "cargo_id": row.get("cargo_id"),
                "canal_id": row.get("canal_id"),
            }
    return out


def resolver_org(texto):
    """Aceita id (roxos), nome (ROXOS) ou id do jogo (11)."""
    t = _slug(texto)
    todas = orgs()
    if t in todas:
        return todas[t]
    for org in todas.values():
        if _slug(_sem_emoji(org["nome"])) == t:
            return org
        if str(org["jogo_id"]) == str(texto).strip():
            return org
    return None


def sistemas():
    with db() as con:
        rows = {r["sistema"]: dict(r) for r in
                con.execute("SELECT * FROM manut_sistemas")}
    return {sid: {"id": sid, "nome": nome,
                  "ativo": bool(rows.get(sid, {}).get("ativo", 1))}
            for sid, nome in SISTEMAS.items()}


def sistema_ativo(sistema):
    return sistemas().get(sistema, {}).get("ativo", True)


def _registrar(acao, alvo, detalhe, resultado, ator):
    codigo = "MAN-" + secrets.token_hex(3).upper()
    with db() as con:
        con.execute(
            "INSERT INTO manut_operacoes VALUES (?,?,?,?,?,?,?)",
            (codigo, acao, str(alvo)[:80], str(detalhe)[:300],
             str(resultado)[:300], str(ator)[:80], int(time.time())))
    if AUDITAR:
        AUDITAR(ator, f"bot_manutencao:{acao}",
                f"{alvo} {detalhe}"[:200])
    if LOG_ADMIN:
        LOG_ADMIN(f"{NOME} `{codigo}` **{acao}** — {detalhe} → "
                  f"{resultado} (por {ator})")
    return codigo


def _jogo(acao, alvo, valor, ator):
    if not EXECUTAR_JOGO:
        return {"ok": False, "msg": "ponte do jogo nao ligada"}
    return EXECUTAR_JOGO(acao, str(alvo), str(valor),
                         "BOT MANUTENCAO fundador", ator)


def _discord(metodo, caminho, corpo, motivo):
    if not DISCORD_REST:
        return None, "sem token do bot no Render (pendente)"
    try:
        return DISCORD_REST(metodo, caminho, corpo, motivo), ""
    except Exception as exc:
        return None, f"Discord recusou ({type(exc).__name__})"


def _salvar_org(org, **campos):
    atual = orgs().get(org["id"], org)
    atual.update(campos)
    with db() as con:
        con.execute(
            "INSERT INTO manut_orgs VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(org_id) DO UPDATE SET nome=excluded.nome,"
            "tipo=excluded.tipo,jogo_id=excluded.jogo_id,"
            "ativa=excluded.ativa,cargo_id=excluded.cargo_id,"
            "canal_id=excluded.canal_id,"
            "atualizado_em=excluded.atualizado_em",
            (atual["id"], atual["nome"], atual["tipo"],
             atual["jogo_id"], 1 if atual["ativa"] else 0,
             atual.get("cargo_id"), atual.get("canal_id"),
             int(time.time())))


# ---------------- operacoes (somente fundador) ----------------

def texto_status():
    todas = orgs()
    ativas = [o for o in todas.values() if o["ativa"]]
    off = [s for s in sistemas().values() if not s["ativo"]]
    linhas = [f"{NOME} — ACESSO TOTAL DO FUNDADOR",
              f"🏛️ Orgs/facções/máfias/favelas: **{len(ativas)} "
              f"ativas** de {len(todas)}"]
    for o in todas.values():
        linhas.append(
            f"{'🟢' if o['ativa'] else '🔴'} **{o['nome']}** "
            f"({o['tipo']}) — jogo #{o['jogo_id']} · id `{o['id']}`")
    linhas.append(f"⚙️ Sistemas desligados: **{len(off)}**"
                  + (": " + ", ".join(s["nome"] for s in off)
                     if off else ""))
    if GUARDIA:
        linhas.append(f"🐞 Bugs abertos: "
                      f"**{len(GUARDIA.bugs_abertos(100))}** · "
                      f"correções na fila: "
                      f"**{len(GUARDIA.correcoes_abertas(100))}**")
    linhas.append("🔒 Só o fundador executa. Destrutivas pedem "
                  "CONFIRMAR + nome exato. Tudo fica em log.")
    return "\n".join(linhas)[:1900]


def texto_sistemas():
    linhas = [f"{NOME} — ⚙️ SISTEMAS DA CIDADE"]
    for s in sistemas().values():
        linhas.append(f"{'🟢' if s['ativo'] else '🔴'} {s['nome']} "
                      f"— id `{s['id']}`")
    return "\n".join(linhas)[:1900]


def texto_historico(limite=15):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM manut_operacoes ORDER BY criado_em DESC"
            " LIMIT ?", (limite,))]
    if not rows:
        return f"{NOME} — nenhuma operação registrada ainda."
    linhas = [f"{NOME} — 📜 ÚLTIMAS OPERAÇÕES"]
    for r in rows:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(r["criado_em"]))
        linhas.append(f"• `{r['codigo']}` {quando} **{r['acao']}** "
                      f"{r['detalhe']} → {r['resultado']}")
    return "\n".join(linhas)[:1900]


def org_renomear(org_texto, nome_novo, ator):
    org = resolver_org(org_texto)
    if not org:
        raise ValueError("ORG/FACÇÃO NÃO ENCONTRADA. Use o id "
                         "(ex.: roxos) ou o nome exato.")
    nome_novo = str(nome_novo or "").strip()[:40]
    if len(nome_novo) < 3:
        raise ValueError("Nome novo muito curto (mínimo 3 letras).")
    r = _jogo("manut_org_renomear", org["jogo_id"],
              _sem_emoji(nome_novo), ator)
    if not r.get("ok"):
        raise ValueError("Jogo recusou: " + r.get("msg", ""))
    antigo = org["nome"]
    _salvar_org(org, nome=nome_novo)
    discord_msg = ""
    if org.get("cargo_id"):
        _d, erro = _discord(
            "PATCH", f"/guilds/{GUILD_ID}/roles/{org['cargo_id']}",
            {"name": nome_novo}, "BOT MANUTENCAO renomear cargo org")
        discord_msg = " cargo Discord renomeado." if not erro \
            else f" Cargo Discord pendente: {erro}."
    codigo = _registrar("org_renomear", org["id"],
                        f"{antigo} -> {nome_novo}",
                        r.get("msg", "ok") + discord_msg, ator)
    return (f"`{codigo}` 🏛️ **{antigo}** agora é **{nome_novo}** "
            f"na cidade.{discord_msg}")


def org_ativar(org_texto, ativar, ator):
    org = resolver_org(org_texto)
    if not org:
        raise ValueError("ORG/FACÇÃO NÃO ENCONTRADA.")
    acao = "manut_org_ativar" if ativar else "manut_org_desativar"
    r = _jogo(acao, org["jogo_id"], "", ator)
    if not r.get("ok"):
        raise ValueError("Jogo recusou: " + r.get("msg", ""))
    _salvar_org(org, ativa=bool(ativar))
    if RECRUTAMENTO and org["id"] in ORGS:
        try:
            RECRUTAMENTO(org["id"], bool(ativar), ator)
        except Exception:
            pass
    codigo = _registrar(
        "org_ativar" if ativar else "org_desativar", org["id"],
        org["nome"], r.get("msg", "ok"), ator)
    return (f"`{codigo}` {'🟢 ATIVADA' if ativar else '🔴 DESATIVADA'}"
            f" — **{org['nome']}**. {r.get('msg', '')}")


def org_criar(nome, tipo, ator):
    nome = str(nome or "").strip()[:40]
    tipo = _slug(tipo) or "organizacao"
    if len(nome) < 3:
        raise ValueError("Nome muito curto (mínimo 3 letras).")
    if tipo not in TIPOS_ORG:
        raise ValueError("Tipo inválido: organizacao, faccao, "
                         "mafia, favela ou oficial.")
    org_id = _slug(_sem_emoji(nome))
    if resolver_org(org_id):
        raise ValueError("Já existe org/facção com esse nome/id.")
    r = _jogo("manut_org_criar", tipo, _sem_emoji(nome), ator)
    if not r.get("ok"):
        raise ValueError("Jogo recusou: " + r.get("msg", ""))
    m = re.search(r"id (\d+)", r.get("msg", ""))
    jogo_id = int(m.group(1)) if m else 0
    cargo_id = canal_id = None
    pendencias = []
    cargo, erro = _discord(
        "POST", f"/guilds/{GUILD_ID}/roles",
        {"name": nome, "mentionable": True},
        "BOT MANUTENCAO criar cargo org")
    if cargo:
        cargo_id = str(cargo.get("id"))
    else:
        pendencias.append("cargo Discord: " + erro)
    canal, erro = _discord(
        "POST", f"/guilds/{GUILD_ID}/channels",
        {"name": "🔒・" + org_id, "type": 0,
         "topic": f"{nome} ({tipo}) — Bless Brasil"},
        "BOT MANUTENCAO criar canal org")
    if canal:
        canal_id = str(canal.get("id"))
    else:
        pendencias.append("canal Discord: " + erro)
    _salvar_org({"id": org_id, "nome": nome, "tipo": tipo.upper(),
                 "jogo_id": jogo_id, "ativa": True,
                 "cargo_id": cargo_id, "canal_id": canal_id})
    codigo = _registrar("org_criar", org_id, f"{nome} ({tipo})",
                        r.get("msg", "ok")
                        + ("; pendente " + "; ".join(pendencias)
                           if pendencias else "; Discord ok"), ator)
    return (f"`{codigo}` 🆕 **{nome}** criada na cidade "
            f"(jogo #{jogo_id}). Sede provisória na praça."
            + ("\n⚠️ Pendente: " + "; ".join(pendencias)
               if pendencias else
               "\n✅ Cargo e canal criados no Discord."))


def org_dissolver(org_texto, ator):
    org = resolver_org(org_texto)
    if not org:
        raise ValueError("ORG/FACÇÃO NÃO ENCONTRADA.")
    if org["id"] == "prefeitura":
        raise ValueError("A Prefeitura não pode ser dissolvida.")
    r = _jogo("manut_org_dissolver", org["jogo_id"], "", ator)
    if not r.get("ok"):
        raise ValueError("Jogo recusou: " + r.get("msg", ""))
    _salvar_org(org, ativa=False)
    pendencias = []
    if org.get("cargo_id"):
        _d, erro = _discord(
            "PATCH", f"/guilds/{GUILD_ID}/roles/{org['cargo_id']}",
            {"name": ("🔴 DESATIVADA " + _sem_emoji(org["nome"]))[:100]},
            "BOT MANUTENCAO arquivar cargo org")
        if erro:
            pendencias.append("cargo Discord: " + erro)
    if org.get("canal_id"):
        _d, erro = _discord(
            "PATCH", f"/channels/{org['canal_id']}",
            {"name": "🔴-desativada-" + org["id"][:60]},
            "BOT MANUTENCAO arquivar canal org")
        if erro:
            pendencias.append("canal Discord: " + erro)
    codigo = _registrar("org_dissolver", org["id"], org["nome"],
                        r.get("msg", "ok"), ator)
    return (f"`{codigo}` 💥 **{org['nome']} DISSOLVIDA**. "
            f"{r.get('msg', '')} Backup ficou no log do jogo; "
            "cargo/canal do Discord foram arquivados (não apagados)."
            + ("\n⚠️ Pendente: " + "; ".join(pendencias)
               if pendencias else ""))


def org_lider(org_texto, nick, ator):
    org = resolver_org(org_texto)
    if not org:
        raise ValueError("ORG/FACÇÃO NÃO ENCONTRADA.")
    nick = str(nick or "").strip()
    if nick.lower() in ("nenhum", "remover", ""):
        nick = "Nenhum"
    elif not re.match(r"^[A-Za-z0-9_.]{3,24}$", nick):
        raise ValueError("Nick inválido (Nome_Sobrenome).")
    r = _jogo("manut_org_lider", org["jogo_id"], nick, ator)
    if not r.get("ok"):
        raise ValueError("Jogo recusou: " + r.get("msg", ""))
    codigo = _registrar("org_lider", org["id"],
                        f"{org['nome']} lider={nick}",
                        r.get("msg", "ok"), ator)
    return f"`{codigo}` 👑 {r.get('msg', 'Líder atualizado.')}"


def sistema_definir(sistema_texto, ativar, ator):
    sid = _slug(sistema_texto).replace("-", "_")
    if sid not in SISTEMAS:
        raise ValueError("SISTEMA NÃO ENCONTRADO. Veja a lista em "
                         "SISTEMAS DA CIDADE (ex.: tickets, jornal).")
    with db() as con:
        con.execute(
            "INSERT INTO manut_sistemas VALUES (?,?,?,?) "
            "ON CONFLICT(sistema) DO UPDATE SET "
            "ativo=excluded.ativo,"
            "atualizado_em=excluded.atualizado_em,"
            "atualizado_por=excluded.atualizado_por",
            (sid, 1 if ativar else 0, int(time.time()), ator))
    r = _jogo("manut_sistema", sid, "on" if ativar else "off", ator)
    codigo = _registrar(
        "sistema_ativar" if ativar else "sistema_desativar", sid,
        SISTEMAS[sid],
        "backend ok; jogo: " + r.get("msg", "sem ponte"), ator)
    return (f"`{codigo}` {'🟢 ATIVADO' if ativar else '🔴 DESATIVADO'}"
            f" — **{SISTEMAS[sid]}**."
            + ("" if r.get("ok") else
               f"\n⚠️ No jogo ficou pendente: {r.get('msg', '')}"))


def corrigir_bug(codigo_cor, ator):
    """Aprova a correcao e enfileira atualizacao segura."""
    if not GUARDIA:
        raise ValueError("Bless Guardiã não ligada.")
    cor = GUARDIA.aprovar_correcao(codigo_cor, ator)
    if not cor:
        raise ValueError("Correção não encontrada. Veja CORREÇÕES "
                         "NA FILA e toque em Aprovar ou Não aprovar.")
    att = GUARDIA.enfileirar_atualizacao(
        f"Correcao {cor['codigo']}: {cor['descricao'][:120]}", ator)
    codigo = _registrar("corrigir_bug", cor["codigo"],
                        cor["descricao"][:120],
                        f"aprovada; atualizacao {att} na fila "
                        "cidade vazia", ator)
    return (f"`{codigo}` 🛠️ Correção `{cor['codigo']}` **aprovada** "
            f"pelo fundador e atualização `{att}` na fila segura: "
            "aplica sozinha quando a cidade esvaziar, com aviso de "
            f"{GUARDIA.AVISO_SEG}s no Discord e na cidade. "
            "Correção de código/APK gera build de teste antes de "
            "promover.")


def varredura_e_relatorio(ator):
    if not GUARDIA:
        raise ValueError("Bless Guardiã não ligada.")
    r = GUARDIA.varredura()
    codigo = _registrar("varredura_bugs", "cidade", r["resumo"],
                        "relatorio gerado", ator)
    return (f"`{codigo}` 🔎 {r['resumo']}\n\n"
            + GUARDIA.texto_relatorio_geral())


def discord_renomear(tipo, alvo_id, nome_novo, ator):
    """Renomeia cargo ou canal do Discord pelo id."""
    alvo_id = re.sub(r"\D", "", str(alvo_id or ""))
    nome_novo = str(nome_novo or "").strip()[:100]
    if not alvo_id or len(nome_novo) < 2:
        raise ValueError("Informe o ID do cargo/canal e o nome novo.")
    if tipo == "cargo":
        caminho = f"/guilds/{GUILD_ID}/roles/{alvo_id}"
    elif tipo == "canal":
        caminho = f"/channels/{alvo_id}"
    else:
        raise ValueError("Tipo inválido: cargo ou canal.")
    _d, erro = _discord("PATCH", caminho, {"name": nome_novo},
                        "BOT MANUTENCAO renomear " + tipo)
    if erro:
        raise ValueError("Não renomeou: " + erro +
                         ". Confira o token do bot no Render e a "
                         "posição do cargo do bot.")
    codigo = _registrar(f"discord_renomear_{tipo}", alvo_id,
                        nome_novo, "ok", ator)
    return f"`{codigo}` ✏️ {tipo.capitalize()} renomeado para **{nome_novo}**."


def discord_criar(tipo, nome, ator):
    nome = str(nome or "").strip()[:100]
    if len(nome) < 2:
        raise ValueError("Nome muito curto.")
    if tipo == "cargo":
        dados, erro = _discord(
            "POST", f"/guilds/{GUILD_ID}/roles",
            {"name": nome, "mentionable": True},
            "BOT MANUTENCAO criar cargo")
    elif tipo == "canal":
        dados, erro = _discord(
            "POST", f"/guilds/{GUILD_ID}/channels",
            {"name": nome, "type": 0},
            "BOT MANUTENCAO criar canal")
    elif tipo == "categoria":
        dados, erro = _discord(
            "POST", f"/guilds/{GUILD_ID}/channels",
            {"name": nome, "type": 4},
            "BOT MANUTENCAO criar categoria")
    else:
        raise ValueError("Tipo inválido: cargo, canal ou categoria.")
    if erro or not dados:
        raise ValueError("Não criou: " + (erro or "sem resposta") +
                         ". Confira o token do bot no Render.")
    codigo = _registrar(f"discord_criar_{tipo}", dados.get("id"),
                        nome, "ok", ator)
    return (f"`{codigo}` 🆕 {tipo.capitalize()} **{nome}** criado "
            f"(id `{dados.get('id')}`).")
