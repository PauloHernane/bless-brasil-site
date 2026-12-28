#!/usr/bin/env python3
"""LARI — IA maior do Bless Brasil, somente ordens do Paulo.

A Lari fica acima do bot e das outras IAs (Guardia, BOT MANUTENCAO,
manutencao do APK, IA do Discord, Bless News/Jornal): ela recebe a ordem
do Paulo por texto ou voz transcrita, entende a intencao em portugues e
manda o sistema certo executar. Ela monitora cidade, site, APK, Discord
e paineis pelo /conecte, pesquisa na internet e registra tarefas.

Autonomia segura (nunca autonomia cega):
- So o Paulo manda: identidade conferida pela conta Discord dona da guild
  ou pela conta Dg_Games Admin 6 na cidade. Cargo de outra pessoa nao vale.
- Leitura/status/pesquisa/anuncio/tarefa: executa na hora.
- Desligar sistema/org e dissolver: pede confirmacao com codigo
  (``Lari confirma LARI-XXXX``), expira em 10 minutos.
- Codigo/APK nunca sobe sozinho: correcao entra na fila segura da
  Guardia e so promove depois do teste do Paulo na cidade.
- Voz: a identidade e a da conta/canal (Discord dono, Dg_Games na
  cidade); nao ha biometria de voz. Transcricao de audio usa servico
  de STT configurado por variavel (LARI_STT_API_KEY) quando existir;
  sem ele, a Lari aceita a transcricao que o aparelho/Discord entrega.
"""
import html
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

NOME = "👑 LARI — IA MAIOR DO BLESS BRASIL"
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("LARI_DB_PATH", STATE / "lari.db"))
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
NICK_PAULO_JOGO = os.environ.get("LARI_NICK_PAULO", "Dg_Games")
CONFIRMA_SEG = 600

# Ligacoes injetadas pelo discord_painel/painel (testaveis).
CONECTE_TEXTO = None        # () -> texto /conecte
CONECTE_DADOS = None        # () -> dict ia_hub.conectar_todos
EXECUTAR_JOGO = None        # (acao, alvo, valor, motivo, ator) -> dict
RESUMO_CIDADE = None        # (tipo) -> texto jogadores/cidade/orgs
BOT_MANUTENCAO = None       # modulo bot_manutencao
GUARDIA = None              # modulo manutencao_ia
APK_MANUTENCAO = None       # modulo apk_manutencao
CORRETOR_BOTS = None        # modulo corretor_bots
TESTADOR = None             # modulo personagem_testador
AUDITAR = None
LOG_ESCRITORIO = None       # (texto) -> posta no escritorio da Lari
BUSCA_WEB = None            # (consulta) -> [{titulo,url,resumo}]


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS lari_ordens(
        codigo TEXT PRIMARY KEY, origem TEXT, texto TEXT, intencao TEXT,
        resultado TEXT, ator TEXT, criado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS lari_tarefas(
        codigo TEXT PRIMARY KEY, texto TEXT, origem TEXT, status TEXT,
        criado_em INTEGER, concluido_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS lari_confirmacoes(
        codigo TEXT PRIMARY KEY, acao TEXT, alvo TEXT, detalhe TEXT,
        ator TEXT, expira_em INTEGER, usado INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS lari_monitor(
        id INTEGER PRIMARY KEY CHECK(id=1), resumo TEXT, sistemas TEXT,
        atualizado_em INTEGER)""")
    return con


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.lower()).strip(" .!?")


def reconhecer_paulo(origem, identidade):
    """Identidade do Paulo por conta, nunca por cargo de outra pessoa."""
    ident = str(identidade or "")
    if origem == "discord":
        return bool(OWNER_ID and ident == str(OWNER_ID))
    if origem == "cidade":
        return ident == NICK_PAULO_JOGO
    if origem in ("voz-discord",):
        return bool(OWNER_ID and ident == str(OWNER_ID))
    if origem in ("voz-cidade",):
        return ident == NICK_PAULO_JOGO
    return False


def _registrar(origem, texto, intencao, resultado, ator):
    codigo = "LARI-" + secrets.token_hex(3).upper()
    with db() as con:
        con.execute("INSERT INTO lari_ordens VALUES (?,?,?,?,?,?,?)",
                    (codigo, origem, str(texto)[:500], intencao,
                     str(resultado)[:500], str(ator)[:80], int(time.time())))
    if AUDITAR:
        AUDITAR(ator, f"lari:{intencao}", str(texto)[:200])
    if LOG_ESCRITORIO:
        try:
            LOG_ESCRITORIO(f"👑 **LARI** `{codigo}` ({origem}) — "
                           f"“{str(texto)[:180]}” → {intencao}")
        except Exception:
            pass
    return codigo


def _tarefa(texto, origem):
    codigo = "TAREFA-" + secrets.token_hex(3).upper()
    with db() as con:
        con.execute("INSERT INTO lari_tarefas VALUES (?,?,?,?,?,0)",
                    (codigo, str(texto)[:500], origem, "aberta",
                     int(time.time())))
    return codigo


def texto_tarefas():
    with db() as con:
        rows = con.execute(
            "SELECT * FROM lari_tarefas WHERE status='aberta' "
            "ORDER BY criado_em DESC LIMIT 20").fetchall()
    if not rows:
        return "👑 **LARI** — nenhuma tarefa aberta, Paulo. ✅"
    linhas = ["👑 **LARI — TAREFAS ABERTAS**"]
    for r in rows:
        linhas.append(f"• `{r['codigo']}` {r['texto'][:140]}")
    linhas.append("Concluir: `Lari conclui TAREFA-XXXXXX`")
    return "\n".join(linhas)[:1900]


def texto_historico(limite=12):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM lari_ordens ORDER BY criado_em DESC LIMIT ?",
            (limite,)).fetchall()
    if not rows:
        return "👑 **LARI** — ainda sem ordens registradas."
    linhas = ["👑 **LARI — ÚLTIMAS ORDENS DO PAULO**"]
    for r in rows:
        linhas.append(f"• `{r['codigo']}` [{r['origem']}] "
                      f"{r['texto'][:100]} → {r['intencao']}")
    return "\n".join(linhas)[:1900]


def texto_ajuda():
    return (
        "👑 **LARI — IA MAIOR DO BLESS BRASIL**\n"
        "Paulo, é só chamar: **“Lari, …”** por texto ou voz. Eu mando "
        "no bot e nas outras IAs; só obedeço a você.\n"
        "• `Lari status` / `Lari conecte` — cidade, site, APK, "
        "Discord e painéis\n"
        "• `Lari monitora tudo` — varredura completa com alerta do "
        "que mudou\n"
        "• `Lari pesquisa na internet …` — eu procuro e trago fontes\n"
        "• `Lari anuncia na cidade …`\n"
        "• `Lari quem está online` / `Lari organizações`\n"
        "• `Lari procura bugs` / `Lari status do apk`\n"
        "• `Lari diagnostica os bots` / `Lari corrige os bots` / "
        "`Lari por que o bot não responde`\n"
        "• `Lari ativa/desativa o sistema tickets` (desativar pede "
        "confirmação)\n"
        "• `Lari ativa/desativa a org roxos`\n"
        "• `Lari anota tarefa …` / `Lari tarefas` / `Lari histórico`\n"
        "🔒 Desligar/dissolver pede `Lari confirma LARI-XXXXXX`. "
        "Código/APK nunca sobe sozinho.")[:1900]


def componentes():
    def btn(rotulo, cid, estilo=1):
        return {"type": 2, "style": estilo, "label": rotulo[:80],
                "custom_id": cid}
    return [
        {"type": 1, "components": [
            btn("👑 FALAR COM A LARI", "lari:falar", 3),
            btn("🔌 STATUS / CONECTE", "lari:status"),
            btn("📡 MONITORAR TUDO", "lari:monitorar", 2)]},
        {"type": 1, "components": [
            btn("🔎 PESQUISAR NA INTERNET", "lari:pesquisar"),
            btn("🐞 PROCURAR BUGS", "lari:bugs", 2),
            btn("🩺 CORRIGIR BOTS", "lari:bots", 3),
            btn("📋 TAREFAS", "lari:tarefas"),
            btn("📜 HISTÓRICO", "lari:historico", 2)]},
    ]


def modal(tipo="falar"):
    if tipo == "pesquisar":
        titulo, campo, dica = ("Lari, pesquisa na internet",
                               "consulta", "O que você quer que eu procure?")
    else:
        titulo, campo, dica = ("Falar com a Lari", "ordem",
                               "Ex.: Lari, status da cidade")
    return {"title": titulo[:45], "custom_id": f"lari_modal:{tipo}",
            "components": [{"type": 1, "components": [{
                "type": 4, "custom_id": campo, "label": dica[:45],
                "style": 2, "required": True, "max_length": 500}]}]}


# ---------------- internet ----------------
def buscar_web(consulta, limite=5):
    """Pesquisa web simples (DuckDuckGo lite), sem chave e sem segredo."""
    if BUSCA_WEB:
        return BUSCA_WEB(consulta)[:limite]
    url = ("https://lite.duckduckgo.com/lite/?q=" +
           urllib.parse.quote_plus(consulta))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 BlessBrasil-Lari/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        pagina = resp.read(262144).decode("utf-8", "replace")
    achados = []
    for m in re.finditer(
            r'<a[^>]+href="([^"]+)"[^>]*class=[\'"]result-link[\'"]'
            r'[^>]*>(.*?)</a>', pagina, re.S | re.I):
        href, titulo = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        if "uddg=" in href:
            href = urllib.parse.unquote(
                href.split("uddg=", 1)[1].split("&", 1)[0])
        achados.append({"titulo": html.unescape(titulo).strip()[:140],
                        "url": href[:300], "resumo": ""})
        if len(achados) >= limite:
            break
    return achados


def texto_pesquisa(consulta):
    try:
        achados = buscar_web(consulta)
    except Exception as exc:
        return (f"👑 **LARI** — a pesquisa falhou agora "
                f"({type(exc).__name__}). Tenta de novo em instantes, "
                "Paulo.")
    if not achados:
        return (f"👑 **LARI** — não achei resultado claro para "
                f"“{consulta[:120]}”. Reformula que eu procuro de novo.")
    linhas = [f"🔎 **LARI PESQUISOU:** {consulta[:140]}"]
    for a in achados:
        linhas.append(f"• **{a['titulo']}**\n  {a['url']}")
    linhas.append("Fonte conferida na internet; se quiser, mando "
                  "transformar em tarefa/sistema.")
    return "\n".join(linhas)[:1900]


# ---------------- monitoramento ----------------
def monitorar():
    if not CONECTE_DADOS:
        return ("👑 **LARI** — monitoramento aguardando a ligação com "
                "o /conecte no backend.")
    dados = CONECTE_DADOS() or {}
    sistemas = {s.get("id"): s.get("estado")
                for s in dados.get("sistemas", [])}
    with db() as con:
        anterior = con.execute(
            "SELECT * FROM lari_monitor WHERE id=1").fetchone()
        con.execute(
            "INSERT INTO lari_monitor VALUES (1,?,?,?) ON CONFLICT(id) "
            "DO UPDATE SET resumo=excluded.resumo, "
            "sistemas=excluded.sistemas, "
            "atualizado_em=excluded.atualizado_em",
            (json.dumps(dados.get("resumo", {})),
             json.dumps(sistemas), int(time.time())))
    mudancas = []
    if anterior:
        antes = json.loads(anterior["sistemas"] or "{}")
        for sid, estado in sistemas.items():
            if antes.get(sid) and antes[sid] != estado:
                mudancas.append(f"{sid}: {antes[sid]} → {estado}")
    resumo = dados.get("resumo", {})
    texto = (f"📡 **LARI MONITORANDO TUDO** — "
             f"🟢 {resumo.get('conectado', 0)} · "
             f"🟡 {resumo.get('parcial', 0)} · "
             f"🟠 {resumo.get('aguardando', 0)} · "
             f"🔴 {resumo.get('offline', 0)} offline\n"
             + ("⚠️ Mudou desde a última varredura: " +
                "; ".join(mudancas) if mudancas else
                "✅ Nada piorou desde a última varredura."))
    if CONECTE_TEXTO:
        texto += "\n\n" + CONECTE_TEXTO()
    return texto[:1950]


def status():
    cab = ("👑 **LARI PRESENTE, PAULO.** Mando no bot, na Guardiã, "
           "no BOT MANUTENÇÃO, na manutenção do APK e nas outras IAs.\n")
    if CONECTE_TEXTO:
        return (cab + CONECTE_TEXTO())[:1950]
    return cab + "Status detalhado aguardando ligação do /conecte."


# ---------------- confirmacao de acao sensivel ----------------
def _pedir_confirmacao(acao, alvo, detalhe, ator):
    codigo = "LARI-" + secrets.token_hex(3).upper()
    with db() as con:
        con.execute("INSERT INTO lari_confirmacoes VALUES (?,?,?,?,?,?,0)",
                    (codigo, acao, str(alvo)[:120], str(detalhe)[:300],
                     str(ator)[:80], int(time.time()) + CONFIRMA_SEG))
    return (f"⚠️ **LARI** — ação sensível: {detalhe}\n"
            f"Para valer, diz: `Lari confirma {codigo}` "
            f"(vale 10 minutos). Sem confirmar, nada muda.")


def _confirmar(codigo, ator):
    with db() as con:
        row = con.execute(
            "SELECT * FROM lari_confirmacoes WHERE codigo=?",
            (codigo.upper(),)).fetchone()
        if not row or row["usado"] or row["expira_em"] < time.time():
            return "👑 **LARI** — confirmação inválida ou vencida, Paulo."
        con.execute("UPDATE lari_confirmacoes SET usado=1 WHERE codigo=?",
                    (codigo.upper(),))
    acao, alvo = row["acao"], row["alvo"]
    if acao == "sistema_desativar" and BOT_MANUTENCAO:
        return BOT_MANUTENCAO.sistema_definir(alvo, False, ator)
    if acao == "org_desativar" and BOT_MANUTENCAO:
        return BOT_MANUTENCAO.org_ativar(alvo, False, ator)
    if acao == "org_dissolver" and BOT_MANUTENCAO:
        return BOT_MANUTENCAO.org_dissolver(alvo, ator)
    return "👑 **LARI** — sistema executor não ligado agora."


# ---------------- cerebro de ordens ----------------
def executar_ordem(texto, origem="discord", identidade="", ator=None):
    """Ordem do Paulo (texto ou voz transcrita). So ele manda."""
    bruto = str(texto or "").strip()
    ator = ator or f"lari:{origem}:{identidade}"
    if not reconhecer_paulo(origem, identidade):
        return ("🔒 **LARI** — eu só obedeço ao Paulo, dono do "
                "Bless Brasil.")
    t = _norm(bruto)
    t = re.sub(r"^(oi|ola|ei)?\s*lari\b[, ]*", "", t).strip()
    if not t or t in ("oi", "ola", "presente", "acorda"):
        _registrar(origem, bruto, "saudacao", "presente", ator)
        return ("👑 **LARI PRESENTE, PAULO.** Diz o que você quer: "
                "status, monitorar, pesquisar, anunciar, bugs, "
                "tarefa… Eu executo e mando nas outras IAs.")
    try:
        m = re.match(r"confirma\s+(lari-[a-z0-9]{6})", t)
        if m:
            r = _confirmar(m.group(1), ator)
            _registrar(origem, bruto, "confirmacao", r, ator)
            return r
        if any(k in t for k in ("ajuda", "o que voce faz",
                                "comandos", "menu")):
            return texto_ajuda()
        if "historico" in t:
            return texto_historico()
        if t in ("tarefas", "minhas tarefas", "lista de tarefas"):
            return texto_tarefas()
        m = re.match(r"(?:conclui|concluir|termina|feito)\s+"
                     r"(tarefa-[a-z0-9]{6})", t)
        if m:
            with db() as con:
                cur = con.execute(
                    "UPDATE lari_tarefas SET status='concluida',"
                    "concluido_em=? WHERE codigo=? AND status='aberta'",
                    (int(time.time()), m.group(1).upper()))
            r = (f"✅ **LARI** — `{m.group(1).upper()}` concluída."
                 if cur.rowcount else
                 "👑 **LARI** — tarefa não encontrada/aberta.")
            _registrar(origem, bruto, "tarefa_concluir", r, ator)
            return r
        m = re.match(r"(?:pesquisa|pesquisar|procura|procurar|busca|"
                     r"buscar)(?:\s+na\s+internet)?\s+(.+)", t)
        if m:
            r = texto_pesquisa(m.group(1))
            _registrar(origem, bruto, "pesquisa_internet", r, ator)
            return r
        if any(k in t for k in ("monitora", "monitorar", "vigia",
                                "varredura geral", "conecte")):
            r = monitorar()
            _registrar(origem, bruto, "monitoramento", r, ator)
            return r
        if any(k in t for k in ("testador", "personagem de teste",
                                "rota de teste", "testa a cidade",
                                "testar a cidade")):
            r = (TESTADOR.executar_rota(ator) if TESTADOR else
                 "🧪 Testador_Bless nao ligado agora.")
            _registrar(origem, bruto, "testador_rota", r, ator)
            return r
        if "status do apk" in t or t == "apk":
            r = (APK_MANUTENCAO.texto_status() if APK_MANUTENCAO else
                 "📱 Manutenção do APK não ligada agora.")
            _registrar(origem, bruto, "apk_status", r, ator)
            return r
        if any(k in t for k in (
                "corrige os bots", "corrigir os bots",
                "autocorrige", "autocorrigir",
                "conserta os bots", "consertar os bots")):
            if not CORRETOR_BOTS:
                r = "🩺 Corretor dos bots não ligado agora."
            else:
                r = ("👑 **LARI** — mandei o 🩺 CORRETOR DOS "
                     "BOTS diagnosticar e autocorrigir só o "
                     "seguro.\n" + CORRETOR_BOTS.autocorrigir(ator))
            _registrar(origem, bruto, "corretor_bots", r, ator)
            return r
        if any(k in t for k in (
                "diagnostica os bots", "diagnosticar os bots",
                "por que o bot nao responde",
                "porque o bot nao responde",
                "bot nao responde", "bots nao respondem",
                "status dos bots", "erros dos bots",
                "logs dos bots", "corretor dos bots")):
            if not CORRETOR_BOTS:
                r = "🩺 Corretor dos bots não ligado agora."
            elif "logs" in t:
                r = CORRETOR_BOTS.texto_logs()
            elif "erros" in t:
                r = CORRETOR_BOTS.texto_erros()
            elif "status" in t:
                r = CORRETOR_BOTS.texto_status()
            else:
                r = ("👑 **LARI** — diagnóstico do 🩺 CORRETOR "
                     "DOS BOTS:\n" +
                     CORRETOR_BOTS.texto_diagnostico(ator))
            _registrar(origem, bruto, "corretor_bots", r, ator)
            return r
        if any(k in t for k in ("bug", "erro", "guardia")):
            if BOT_MANUTENCAO:
                r = BOT_MANUTENCAO.varredura_e_relatorio(ator)
            elif GUARDIA:
                r = GUARDIA.texto_bugs()
            else:
                r = "🐞 Guardiã não ligada agora."
            _registrar(origem, bruto, "bugs", r, ator)
            return r
        m = re.match(r"anuncia(?:r)?\s+(?:na\s+cidade\s+)?(.+)", t)
        if m:
            anuncio = m.group(1).strip()
            if EXECUTAR_JOGO:
                res = EXECUTAR_JOGO("anuncio", "", anuncio,
                                    "ordem da Lari/Paulo", ator)
                r = (f"📢 **LARI** — anúncio mandado para a cidade: "
                     f"“{anuncio[:160]}”"
                     if (res or {}).get("ok", True) else
                     f"⚠️ **LARI** — a cidade recusou: "
                     f"{(res or {}).get('msg', 'sem detalhe')}")
            else:
                r = "📢 Ponte da cidade não ligada agora."
            _registrar(origem, bruto, "anuncio_cidade", r, ator)
            return r
        if any(k in t for k in ("quem esta online", "jogadores",
                                "online agora")):
            r = (RESUMO_CIDADE("jogadores") if RESUMO_CIDADE else
                 "👥 Resumo da cidade não ligado agora.")
            _registrar(origem, bruto, "jogadores", r, ator)
            return r
        if "organizac" in t or t in ("orgs", "faccoes"):
            r = (RESUMO_CIDADE("orgs") if RESUMO_CIDADE else
                 "🏛️ Resumo de orgs não ligado agora.")
            _registrar(origem, bruto, "orgs", r, ator)
            return r
        m = re.match(r"(ativa|ativar|liga|ligar|desativa|desativar|"
                     r"desliga|desligar)\s+(?:o\s+|a\s+)?sistema\s+"
                     r"([a-z0-9_ -]+)", t)
        if m:
            ativar = m.group(1) in ("ativa", "ativar", "liga", "ligar")
            sistema = m.group(2).strip().replace(" ", "_")
            if not BOT_MANUTENCAO:
                return "⚙️ BOT MANUTENÇÃO não ligado agora."
            if ativar:
                r = BOT_MANUTENCAO.sistema_definir(sistema, True, ator)
            else:
                r = _pedir_confirmacao(
                    "sistema_desativar", sistema,
                    f"desativar o sistema **{sistema}**", ator)
            _registrar(origem, bruto, "sistema", r, ator)
            return r
        m = re.match(r"(ativa|ativar|desativa|desativar|dissolve|"
                     r"dissolver)\s+(?:a\s+|o\s+)?"
                     r"(?:org|organizacao|faccao|mafia|favela)\s+"
                     r"([a-z0-9_ -]+)", t)
        if m:
            verbo, org = m.group(1), m.group(2).strip()
            if not BOT_MANUTENCAO:
                return "🏛️ BOT MANUTENÇÃO não ligado agora."
            if verbo in ("ativa", "ativar"):
                r = BOT_MANUTENCAO.org_ativar(org, True, ator)
            elif verbo in ("dissolve", "dissolver"):
                r = _pedir_confirmacao(
                    "org_dissolver", org,
                    f"dissolver a org/facção **{org}** (com backup)",
                    ator)
            else:
                r = _pedir_confirmacao(
                    "org_desativar", org,
                    f"desativar a org/facção **{org}**", ator)
            _registrar(origem, bruto, "org", r, ator)
            return r
        m = re.match(r"(?:anota|anotar|cria|criar|lembra|lembrar)"
                     r"(?:\s+(?:uma\s+)?tarefa)?\s+(.+)", t)
        if m:
            codigo = _tarefa(m.group(1), origem)
            r = (f"📋 **LARI** — tarefa `{codigo}` anotada e na fila "
                 f"das IAs: “{m.group(1)[:160]}”")
            _registrar(origem, bruto, "tarefa_criar", r, ator)
            return r
        if any(k in t for k in ("status", "como esta", "tudo bem",
                                "sistemas")):
            r = status()
            _registrar(origem, bruto, "status", r, ator)
            return r
        # Sugestao/ordem nova: autonomia segura = vira tarefa na fila
        # das IAs com registro, nunca execucao cega de codigo.
        codigo = _tarefa(bruto, origem)
        r = (f"👑 **LARI** — entendido, Paulo. Registrei como tarefa "
             f"`{codigo}` e coloquei na fila das IAs para executar "
             f"com segurança: “{bruto[:160]}”\n"
             "Se for status/pesquisa/anúncio/sistema/org, diz com "
             "essas palavras que eu faço na hora.")
        _registrar(origem, bruto, "tarefa_sugestao", r, ator)
        return r
    except Exception as exc:
        return (f"⚠️ **LARI** — tropecei executando "
                f"({type(exc).__name__}: {str(exc)[:160]}). "
                "Registrei e não mudei nada perigoso.")


def executar_voz(transcricao, origem="voz-discord", identidade="",
                 ator=None):
    """Voz do Paulo ja transcrita (Discord/cidade). Exige chamar Lari."""
    t = _norm(transcricao)
    if "lari" not in t.split()[:4]:
        return ("👑 **LARI** — ouvi, Paulo. Me chama pelo nome: "
                "“Lari, …” que eu executo.")
    return executar_ordem(transcricao, origem=origem,
                          identidade=identidade, ator=ator)


def transcrever_audio(url_audio):
    """STT opcional: so com LARI_STT_API_KEY nas variaveis do host.

    Aceita apenas audio hospedado no Discord (anti-SSRF). Sem chave,
    devolve None e a Lari usa a transcricao do aparelho/Discord.
    """
    chave = os.environ.get("LARI_STT_API_KEY", "")
    host = urllib.parse.urlparse(url_audio or "").hostname or ""
    if not chave or not (host.endswith("discordapp.com") or
                         host.endswith("discordapp.net")):
        return None
    req = urllib.request.Request(url_audio, headers={
        "User-Agent": "BlessBrasil-Lari/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        audio = resp.read(10 * 1024 * 1024)
    limite = "----LariBlessBrasil"
    corpo = (
        f"--{limite}\r\nContent-Disposition: form-data; "
        f"name=\"model\"\r\n\r\nwhisper-1\r\n"
        f"--{limite}\r\nContent-Disposition: form-data; "
        f"name=\"language\"\r\n\r\npt\r\n"
        f"--{limite}\r\nContent-Disposition: form-data; "
        f"name=\"file\"; filename=\"voz.ogg\"\r\n"
        f"Content-Type: audio/ogg\r\n\r\n").encode() + audio + \
        f"\r\n--{limite}--\r\n".encode()
    req = urllib.request.Request(
        os.environ.get("LARI_STT_URL",
                       "https://api.openai.com/v1/audio/transcriptions"),
        data=corpo, headers={
            "Authorization": f"Bearer {chave}",
            "Content-Type": f"multipart/form-data; boundary={limite}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        dados = json.loads(resp.read().decode("utf-8", "replace"))
    return (dados.get("text") or "").strip() or None


def texto_status():
    with db() as con:
        tarefas = con.execute(
            "SELECT COUNT(*) c FROM lari_tarefas WHERE status='aberta'"
        ).fetchone()["c"]
        ordens = con.execute(
            "SELECT COUNT(*) c FROM lari_ordens").fetchone()["c"]
        mon = con.execute(
            "SELECT atualizado_em FROM lari_monitor WHERE id=1").fetchone()
    return (f"{NOME}\n"
            f"• Só obedece ao Paulo (conta dona/Dg_Games)\n"
            f"• Ordens executadas/registradas: **{ordens}** · "
            f"tarefas abertas: **{tarefas}**\n"
            f"• Último monitoramento: "
            f"{'feito' if mon else 'ainda não'} "
            f"(cidade/site/APK/Discord/painéis)\n"
            f"• Voz: chamar “Lari, …” (transcrição do aparelho/"
            f"Discord ou STT configurado)\n"
            f"• Pesquisa na internet: ativa")[:1900]
