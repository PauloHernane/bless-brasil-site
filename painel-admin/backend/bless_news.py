#!/usr/bin/env python3
"""IA Bless News: publica acontecimentos relevantes da cidade e do Discord.

Regras:
- Boletim em letras grandes nos jornais/midias/atualizacoes do
  principal e Organizacoes; Tickets e so atendimento (Paulo
  2027-01-02), nada de noticia/anuncio la. IP oficial so em
  convite/novidade, sem dado pessoal.
- Eventos entram numa fila deduplicada e sao agrupados num boletim,
  no maximo 1 a cada BLESS_NEWS_INTERVALO_MIN (padrao 30 min).
- Evento urgente (prioridade >= 90) pode sair antes, respeitando
  BLESS_NEWS_URGENTE_MIN (padrao 5 min) entre publicacoes.
- Nada de spam: entrada/saida de jogador, ticket, compra e punicao
  viram resumo agregado, sem detalhes privados.
- Sem DISCORD_BOT_TOKEN no host, a fila fica guardada e nada quebra.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))

CHANNEL_ID = os.environ.get("DISCORD_BLESS_NEWS_CHANNEL_ID",
                            "1586956385822965791")  # BLESS-NEWS
ATUALIZACOES_CHANNEL_ID = os.environ.get(
    "DISCORD_ATUALIZACOES_CHANNEL_ID", "1586021676632776865")
IP_CIDADE = "144.217.64.5:6797"
# Jornais/midias/atualizacoes: principal + Organizacoes. Tickets fora:
# so atendimento (Paulo 2027-01-02); anuncios antigo arquivado.
CANAIS_NOTICIAS = [
    ("1586956385822965791", "BLESS NEWS"),
    ("1586960826227494942", "JORNAL BLESS BRASIL"),
    ("1586965232595767357", "MATERIAS DA CIDADE"),
    ("1588228273064644699", "MIDIA"),
    ("1588238275049689312", "MATERIAS-DIVULGACAO"),
    ("1587518778579755069", "NOVIDADES BLESS BRASIL"),
    ("1586021676632776865", "ATUALIZACOES DA CIDADE"),
    ("1586583002731782295", "ATUALIZACOES"),
    ("1587472861117817027", "BLESS NEWS (Organizacoes)"),
    ("1587472806541791242", "ANUNCIOS (Organizacoes)"),
]
SITE_URL = os.environ.get(
    "BLESS_SITE_URL", "https://paulohernane.github.io/bless-brasil-site/")
_anunciador_cidade = None
ATIVA = os.environ.get("BLESS_NEWS_IA_ATIVA", "1") == "1"
INTERVALO_SEG = max(300, int(os.environ.get("BLESS_NEWS_INTERVALO_MIN", "30")) * 60)
URGENTE_SEG = max(60, int(os.environ.get("BLESS_NEWS_URGENTE_MIN", "5")) * 60)
MAX_EVENTOS = 8

IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b")
CONVITE_RE = re.compile(r"(?:https?://)?(?:discord\.gg|discord\.com/invite)/\S+", re.I)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
CPF_RE = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
FONE_RE = re.compile(r"\b\(?\d{2}\)?\s?9\d{4}-?\d{4}\b")
MENCAO_RE = re.compile(r"<@[!&]?\d+>|@everyone|@here", re.I)

# tipo -> (emoji, rotulo, prioridade padrao, agrega?)
TIPOS = {
    "cidade_online": ("🏙️", "CIDADE", 70, False),
    "cidade_movimento": ("🚶", "MOVIMENTO NA CIDADE", 40, True),
    "cidade_evento": ("🎉", "EVENTO NA CIDADE", 90, False),
    "governo": ("🏛️", "GOVERNO", 80, False),
    "recrutamento": ("📝", "RECRUTAMENTO", 75, False),
    "lider_entrevista": ("👑", "LIDERANÇA", 70, False),
    "cadastro_aprovado": ("✅", "NOVO CIDADÃO", 45, True),
    "streamer_aprovado": ("📺", "STREAMER OFICIAL", 65, False),
    "live": ("🔴", "AO VIVO", 85, False),
    "rede_org": ("🌐", "REDE DAS ORGANIZAÇÕES", 70, False),
    "tickets_resumo": ("🎫", "ATENDIMENTO", 35, True),
    "compras_resumo": ("🛒", "LOJA BLESS", 35, True),
    "moderacao_resumo": ("🛡️", "MODERAÇÃO", 35, True),
    "ponto_resumo": ("🕐", "SERVIÇO NA CIDADE", 35, True),
    "anuncio": ("📢", "COMUNICADO", 85, False),
    "fundador": ("👑", "NOVIDADE DO FUNDADOR", 95, False),
    "teste": ("🧪", "TESTE", 95, False),
    "organizacao": ("🏢", "ORGANIZACAO", 75, False),
    "patente": ("🎖️", "PATENTE", 70, False),
    "lider": ("👑", "LIDERANCA", 80, False),
    "lei": ("⚖️", "LEI APROVADA", 85, False),
    "energia": ("⚡", "EQUATORIAL / ENERGIA", 75, False),
    "internet": ("🌐", "INTERNET BLESS", 70, False),
    "sus": ("🏥", "SUS BLESS", 75, False),
    "beneficio": ("🤝", "BENEFICIOS / CRAS", 75, False),
    "evento": ("🎉", "EVENTO", 90, False),
    "correcao": ("🛠️", "CORRECAO / NOVIDADE", 65, False),
    "novidade": ("✨", "NOVIDADE", 85, False),
}
TIPOS_COM_IP = {"fundador", "teste", "novidade", "recrutamento",
                "evento", "cidade_evento"}
PRIVADO_RE = re.compile(
    r"denuncia|documento pessoal|senha|password|token|rcon|"
    r"punicao individual|banido|kickado", re.I)
# NOT-0001 foi o teste manual ja entregue nos 11 canais antes do
# coletor automatico entrar; nunca republicar esse protocolo.
PROTOCOLOS_CIDADE_JA_ENTREGUES = {"NOT-0001"}


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def configurada():
    return ATIVA and bool(_token())


def limpar(texto, limite=240):
    texto = str(texto or "")
    texto = IP_RE.sub("", texto)
    texto = CONVITE_RE.sub("", texto)
    texto = EMAIL_RE.sub("", texto)
    texto = CPF_RE.sub("", texto)
    texto = FONE_RE.sub("", texto)
    texto = MENCAO_RE.sub("", texto)
    texto = re.sub(r"\s+", " ", texto).strip(" -|•")
    return texto[:limite]


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS bless_news_fila(
        chave TEXT PRIMARY KEY, tipo TEXT NOT NULL, titulo TEXT NOT NULL,
        descricao TEXT, fonte TEXT, prioridade INTEGER NOT NULL,
        criado_em INTEGER NOT NULL, publicado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS bless_news_estado(
        chave TEXT PRIMARY KEY, valor TEXT)""")
    cols = {r[1] for r in con.execute(
        "PRAGMA table_info(bless_news_fila)").fetchall()}
    for col in ("local", "organizacao", "autor"):
        if col not in cols:
            con.execute(f"ALTER TABLE bless_news_fila ADD COLUMN {col} TEXT")
    con.execute("""CREATE TABLE IF NOT EXISTS bless_news_entregas(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        publicacao_id INTEGER, canal_id TEXT, canal_nome TEXT,
        mensagem_id TEXT, ok INTEGER, entregue_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS bless_news_publicacoes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, publicado_em INTEGER NOT NULL,
        itens TEXT NOT NULL, resumo TEXT NOT NULL)""")
    return con


def _estado_get(con, chave, padrao=None):
    row = con.execute("SELECT valor FROM bless_news_estado WHERE chave=?",
                      (chave,)).fetchone()
    return row["valor"] if row else padrao


def _estado_set(con, chave, valor):
    con.execute("INSERT INTO bless_news_estado(chave,valor) VALUES(?,?) "
                "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                (chave, str(valor)))


def registrar_evento(tipo, titulo, descricao="", fonte="discord",
                     prioridade=None, chave=None, agora=None,
                     local="", organizacao="", autor=""):
    """Enfileira evento relevante. Retorna True se entrou (sem duplicar)."""
    if tipo not in TIPOS:
        return False
    titulo, descricao = limpar(titulo, 140), limpar(descricao, 300)
    if not titulo or PRIVADO_RE.search(titulo + " " + descricao):
        return False
    agora = int(agora or time.time())
    prioridade = TIPOS[tipo][2] if prioridade is None else int(prioridade)
    if not chave:
        bruto = f"{tipo}|{titulo}|{descricao}|{agora // 3600}"
        chave = hashlib.sha256(bruto.encode()).hexdigest()[:24]
    with db() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO bless_news_fila"
            "(chave,tipo,titulo,descricao,fonte,prioridade,criado_em,"
            "local,organizacao,autor) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (str(chave)[:120], tipo, titulo, descricao, fonte,
             prioridade, agora, limpar(local, 80),
             limpar(organizacao, 60), limpar(autor, 40)))
        return cur.rowcount > 0


def _agrupar(rows):
    """Tipos agregaveis viram uma linha-resumo; demais ficam individuais."""
    itens, grupos = [], {}
    for r in rows:
        emoji, rotulo, _, agrega = TIPOS[r["tipo"]]
        if agrega:
            grupos.setdefault(r["tipo"], []).append(r)
        else:
            itens.append((r["prioridade"], emoji, rotulo,
                          r["titulo"], r["descricao"] or "", r))
    for tipo, lista in grupos.items():
        emoji, rotulo, _, _ = TIPOS[tipo]
        if len(lista) == 1:
            r = lista[0]
            itens.append((r["prioridade"], emoji, rotulo,
                          r["titulo"], r["descricao"] or "", r))
        else:
            titulos = "; ".join(limpar(r["titulo"], 60) for r in lista[:5])
            itens.append((max(r["prioridade"] for r in lista), emoji, rotulo,
                          f"{len(lista)} registros no período", titulos,
                          lista[0]))
    itens.sort(key=lambda x: -x[0])
    return itens[:MAX_EVENTOS]


def montar_payload(rows):
    itens = _agrupar(rows)
    linhas = []
    mostrar_ip = False
    for _, emoji, rotulo, titulo, descricao, r in itens:
        linha = f"## {emoji} {rotulo}: {titulo}"
        if descricao:
            linha += f"\n{descricao}"
        meta = []
        try:
            if r["local"]:
                meta.append(f"📍 {r['local']}")
            if r["organizacao"]:
                meta.append(f"🏢 {r['organizacao']}")
            if r["autor"]:
                meta.append(f"✍️ {r['autor']}")
            if r["tipo"] in TIPOS_COM_IP:
                mostrar_ip = True
        except Exception:
            pass
        if meta:
            linha += "\n" + " • ".join(meta)
        linhas.append(linha)
    import datetime
    agora_txt = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=-3))
    ).strftime("%d/%m/%Y %H:%M")
    cabecalho = "# 📰 BLESS NEWS — ACONTECEU NA CIDADE"
    rodape = f"🗓️ {agora_txt} (Brasilia)"
    if mostrar_ip:
        rodape += f"\n## 🏙️ Entre na cidade: {IP_CIDADE}"
    payload = {
        "content": "@here\n" + cabecalho,
        "embeds": [{
            "title": "📰 BLESS NEWS",
            "description": ("\n\n".join(linhas) + "\n\n" + rodape)[:4000],
            "color": 0xFF8F00,
            "url": SITE_URL + "#novidades",
            "footer": {"text": "BLESS NEWS • BLESS BRASIL ROLEPLAY • "
                               "JORNALISMO DA CIDADE"},
        }],
        "allowed_mentions": {"parse": ["everyone"]},
    }
    texto = json.dumps(payload, ensure_ascii=False).replace(IP_CIDADE, "")
    assert not IP_RE.search(texto.replace("@here", "")), "IP nao oficial"
    return payload


def _postar(payload, channel_id=None):
    return bool(_postar_detalhe(payload, channel_id))


def _postar_detalhe(payload, channel_id=None):
    token = _token()
    if not token:
        return ""
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{channel_id or CHANNEL_ID}/messages",
        data=json.dumps(payload).encode(), method="POST")
    req.add_header("Authorization", token)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "DiscordBot (BlessBrasil, 1.0)")
    req.add_header("X-Audit-Log-Reason", "Bless News IA")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            raise RuntimeError("redirect recusado")
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as r:
            corpo = json.loads(r.read() or b"{}")
            return str(corpo.get("id") or "") if r.status in (200, 201) else ""
    except (urllib.error.URLError, RuntimeError, TimeoutError, ValueError):
        return ""


def _itens_publicos(rows):
    return [{"emoji": emoji, "rotulo": rotulo, "titulo": titulo,
             "descricao": descricao}
            for _, emoji, rotulo, titulo, descricao, _r in _agrupar(rows)]


def _resumo_cidade(itens):
    partes = [f"{i['rotulo']}: {i['titulo']}" for i in itens[:3]]
    return limpar("BLESS NEWS: " + " | ".join(partes), 160)


def feed_publico(limite=10):
    """Boletins publicados para o site (sem dado pessoal, sem IP)."""
    with db() as con:
        rows = con.execute(
            "SELECT publicado_em, itens FROM bless_news_publicacoes "
            "ORDER BY id DESC LIMIT ?", (max(1, min(30, int(limite))),)).fetchall()
    return {"fonte": "BLESS NEWS", "site": SITE_URL,
            "boletins": [{"publicado_em": r["publicado_em"],
                          "itens": json.loads(r["itens"])} for r in rows]}


def processar(agora=None, poster=None, forcar=False, anunciador_cidade=None):
    """Publica boletim se houver evento e o intervalo anti-spam permitir."""
    if not ATIVA:
        return {"publicado": False, "motivo": "desativada"}
    agora = int(agora or time.time())
    with db() as con:
        rows = con.execute(
            "SELECT * FROM bless_news_fila WHERE publicado_em IS NULL "
            "ORDER BY prioridade DESC, criado_em ASC LIMIT 12").fetchall()
        if not rows:
            return {"publicado": False, "motivo": "fila vazia"}
        ultima = int(_estado_get(con, "ultima_publicacao", "0") or 0)
        urgente = any(r["prioridade"] >= 90 for r in rows)
        espera = URGENTE_SEG if urgente else INTERVALO_SEG
        if ultima > agora + espera:  # estado restaurado do futuro
            ultima = 0
        if not forcar and ultima and agora - ultima < espera:
            return {"publicado": False, "motivo": "anti-spam",
                    "pendentes": len(rows)}
        payload = montar_payload(rows)
        poster_real = poster is None
        mensagem_principal = ""
        if poster_real:
            mensagem_principal = _postar_detalhe(payload, CHANNEL_ID)
            postou = bool(mensagem_principal)
        else:
            postou = bool(poster(payload))
        if not postou:
            return {"publicado": False, "motivo": "sem token ou Discord recusou",
                    "pendentes": len(rows)}
        itens = _itens_publicos(rows)
        resumo = _resumo_cidade(itens)
        cur = con.execute(
            "INSERT INTO bless_news_publicacoes(publicado_em,itens,resumo) "
            "VALUES(?,?,?)",
            (agora, json.dumps(itens, ensure_ascii=False), resumo))
        pub_id = cur.lastrowid
        entregas = []
        if poster_real:
            for canal_id, canal_nome in CANAIS_NOTICIAS:
                msg_id = (mensagem_principal if canal_id == CHANNEL_ID
                          else _postar_detalhe(payload, canal_id))
                entregas.append((canal_id, canal_nome, msg_id))
                con.execute(
                    "INSERT INTO bless_news_entregas(publicacao_id,"
                    "canal_id,canal_nome,mensagem_id,ok,entregue_em) "
                    "VALUES(?,?,?,?,?,?)",
                    (pub_id, canal_id, canal_nome, msg_id,
                     1 if msg_id else 0, agora))
        atualizacoes_ok = any(ok for _c, _n, ok in entregas)
        chaves = [r["chave"] for r in rows]
        con.executemany(
            "UPDATE bless_news_fila SET publicado_em=? WHERE chave=?",
            [(agora, c) for c in chaves])
        _estado_set(con, "ultima_publicacao", agora)
    cidade_ok = False
    anunciador = anunciador_cidade or _anunciador_cidade
    if anunciador:
        try:
            cidade_ok = bool(anunciador(resumo))
        except Exception:
            cidade_ok = False
    return {"publicado": True, "eventos": len(rows), "site": True,
            "atualizacoes_discord": atualizacoes_ok, "cidade": cidade_ok,
            "canais": [n for _c, n in CANAIS_NOTICIAS]}


# ---------------- Coletores ----------------

def _tabela_existe(con, nome):
    return bool(con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (nome,)).fetchone())


def coletar_discord(agora=None):
    """Le o banco do backend e enfileira o que e noticia (sem privado)."""
    agora = int(agora or time.time())
    novos = 0
    with db() as con:
        cursor = _estado_get(con, "cursor_discord")
        if cursor is None:  # primeira vez: nao publica o passado
            _estado_set(con, "cursor_discord", agora)
            return 0
        desde = int(cursor)
        consultas = []
        if _tabela_existe(con, "cadastros_players"):
            consultas.append((
                "SELECT nick, organizacao_nome, aprovado_em t "
                "FROM cadastros_players WHERE status='APROVADO' "
                "AND aprovado_em>? AND aprovado_em<=?", "cadastro_aprovado",
                lambda r: (f"{r['nick']} entrou para "
                           f"{r['organizacao_nome'] or 'a cidade'}", "")))
        if _tabela_existe(con, "streamers_cadastro"):
            consultas.append((
                "SELECT nick, plataforma, criado_em t FROM streamers_cadastro "
                "WHERE status='APROVADO' AND criado_em>? AND criado_em<=?",
                "streamer_aprovado",
                lambda r: (f"{r['nick']} é o novo streamer oficial",
                           r["plataforma"] or "")))
        if _tabela_existe(con, "candidaturas_lider"):
            consultas.append((
                "SELECT organizacao_nome, fase3_em t FROM candidaturas_lider "
                "WHERE status='AGUARDANDO_ENTREVISTA' AND fase3_em>? "
                "AND fase3_em<=?", "lider_entrevista",
                lambda r: (f"Candidato a líder de {r['organizacao_nome']} "
                           "passou nas 3 fases e vai para a entrevista", "")))
        if _tabela_existe(con, "recrutamento_config"):
            consultas.append((
                "SELECT organizacao_id, atualizado_em t "
                "FROM recrutamento_config WHERE aberto=1 AND anunciar=1 "
                "AND atualizado_em>? AND atualizado_em<=?", "recrutamento",
                lambda r: (f"Recrutamento de líder aberto: "
                           f"{str(r['organizacao_id']).replace('-', ' ').title()}",
                           "Formulário + prova 90% + entrevista")))
        if _tabela_existe(con, "rede_orgs"):
            consultas.append((
                "SELECT organizacao_id, atualizado_em t FROM rede_orgs "
                "WHERE status='VINCULADO' AND atualizado_em>? "
                "AND atualizado_em<=?", "rede_org",
                lambda r: (f"Discord de {str(r['organizacao_id']).replace('-', ' ').title()} "
                           "interligado ao geral", "")))
        if _tabela_existe(con, "tickets_players"):
            consultas.append((
                "SELECT COUNT(*) qtd, MAX(fechado_em) t FROM tickets_players "
                "WHERE fechado_em>? AND fechado_em<=? HAVING qtd>0",
                "tickets_resumo",
                lambda r: (f"{r['qtd']} ticket(s) atendido(s) e fechado(s)", "")))
        if _tabela_existe(con, "pedidos_manuais"):
            consultas.append((
                "SELECT COUNT(*) qtd, MAX(confirmado_em) t "
                "FROM pedidos_manuais WHERE confirmado_em>? "
                "AND confirmado_em<=? HAVING qtd>0", "compras_resumo",
                lambda r: (f"{r['qtd']} compra(s) Pix confirmada(s) na loja", "")))
        if _tabela_existe(con, "ia_punicoes"):
            consultas.append((
                "SELECT COUNT(*) qtd, MAX(criado_em) t FROM ia_punicoes "
                "WHERE criado_em>? AND criado_em<=? HAVING qtd>0",
                "moderacao_resumo",
                lambda r: (f"IA moderadora atuou em {r['qtd']} caso(s)", "")))
        if _tabela_existe(con, "auditoria_discord"):
            consultas.append((
                "SELECT detalhe, hora t FROM auditoria_discord "
                "WHERE acao='live_anunciada' AND hora>? AND hora<=?",
                "live", lambda r: (f"{r['detalhe']} entrou ao vivo", "")))
            consultas.append((
                "SELECT detalhe, hora t FROM auditoria_discord "
                "WHERE acao='anuncio' AND hora>? AND hora<=?",
                "anuncio", lambda r: (str(r["detalhe"]), "")))
        for sql, tipo, montar in consultas:
            for r in con.execute(sql, (desde, agora)).fetchall():
                titulo, descricao = montar(r)
                chave = hashlib.sha256(
                    f"{tipo}|{titulo}|{r['t']}".encode()).hexdigest()[:24]
                # registrar fora desta conexao para nao travar o cursor
                novos += 1 if _registrar_na_conexao(
                    con, tipo, titulo, descricao, chave, agora) else 0
        _estado_set(con, "cursor_discord", agora)
    return novos


def _registrar_na_conexao(con, tipo, titulo, descricao, chave, agora):
    titulo, descricao = limpar(titulo, 140), limpar(descricao, 300)
    if not titulo:
        return False
    cur = con.execute(
        "INSERT OR IGNORE INTO bless_news_fila"
        "(chave,tipo,titulo,descricao,fonte,prioridade,criado_em) "
        "VALUES(?,?,?,?,?,?,?)",
        (chave, tipo, titulo, descricao, "discord", TIPOS[tipo][2], agora))
    return cur.rowcount > 0


def coletar_cidade(eventos, online, agora=None):
    """Eventos da ponte do jogo: movimento agregado + marco de online."""
    agora = int(agora or time.time())
    novos = 0
    with db() as con:
        cursor = _estado_get(con, "cursor_cidade")
        linhas = [l for l in (eventos or []) if l.strip()]
        if cursor is None:
            _estado_set(con, "cursor_cidade", len(linhas))
            _estado_set(con, "pico_online", int(online or 0))
            return 0
        desde = int(cursor)
        if desde > len(linhas):  # log rotacionou
            desde = 0
        novas = linhas[desde:]
        _estado_set(con, "cursor_cidade", len(linhas))
        entraram = []
        for linha in novas:
            m = re.search(r"\bentrou\s+([A-Za-z0-9_.[\]]+)", linha)
            if m:
                entraram.append(m.group(1))
        if entraram:
            nomes = ", ".join(entraram[:5])
            novos += 1 if _registrar_na_conexao(
                con, "cidade_movimento",
                f"{len(entraram)} cidadão(ões) entraram na cidade",
                nomes, hashlib.sha256(
                    f"mov|{desde}|{len(linhas)}".encode()).hexdigest()[:24],
                agora) else 0
        online = int(online or 0)
        pico = int(_estado_get(con, "pico_online", "0") or 0)
        for marco in (5, 10, 15, 20, 30, 40, 50):
            if pico < marco <= online:
                novos += 1 if _registrar_na_conexao(
                    con, "cidade_online",
                    f"Cidade cheia: {online} jogadores online agora",
                    f"Marco de {marco} online alcançado",
                    f"marco-online-{marco}-{agora // 86400}", agora) else 0
        if online > pico:
            _estado_set(con, "pico_online", online)
    return novos


def coletar_fila_cidade(texto, agora=None):
    """Fila do jogo NoticiasCidade/fila.txt -> fila deduplicada.

    Linha: protocolo|data|tipo|titulo|descricao|local|org|autor|prioridade
    Privado nunca entra; protocolo e a chave de deduplicacao.
    """
    agora = int(agora or time.time())
    novos = 0
    for linha in str(texto or "").splitlines():
        partes = linha.strip().split("|")
        if len(partes) < 9:
            continue
        protocolo, _data, tipo, titulo, descricao, local, org, autor, prio = partes[:9]
        if protocolo in PROTOCOLOS_CIDADE_JA_ENTREGUES:
            continue
        if tipo not in TIPOS or PRIVADO_RE.search(titulo + " " + descricao):
            continue
        try:
            prioridade = int(prio)
        except ValueError:
            prioridade = None
        if registrar_evento(tipo, titulo, descricao, fonte="cidade",
                            prioridade=prioridade,
                            chave=f"cidade-{protocolo}", agora=agora,
                            local=local, organizacao=org, autor=autor):
            novos += 1
    return novos


def status():
    with db() as con:
        pendentes = con.execute(
            "SELECT COUNT(*) c FROM bless_news_fila "
            "WHERE publicado_em IS NULL").fetchone()["c"]
        ultima = int(_estado_get(con, "ultima_publicacao", "0") or 0)
    return {"ativa": ATIVA, "configurada": configurada(),
            "canal": CHANNEL_ID, "pendentes": pendentes,
            "canais": [{"id": c, "nome": n} for c, n in CANAIS_NOTICIAS],
            "ultima_publicacao": ultima,
            "ultima_coleta_cidade": _ultima_coleta_cidade,
            "ultima_fila_linhas": _ultima_fila_linhas,
            "ultimo_erro": _ultimo_erro,
            "intervalo_min": INTERVALO_SEG // 60}


_iniciada = False
_ultima_coleta_cidade = 0
_ultima_fila_linhas = -1
_ultimo_erro = ""


def iniciar(coletor_cidade=None, anunciador_cidade=None):
    """Thread: coleta cidade+Discord a cada minuto e publica o boletim."""
    global _iniciada, _anunciador_cidade
    if anunciador_cidade:
        _anunciador_cidade = anunciador_cidade
    if _iniciada or not ATIVA:
        return
    _iniciada = True

    def loop():
        global _ultima_coleta_cidade, _ultima_fila_linhas, _ultimo_erro
        while True:
            # Fila da cidade primeiro: nada pode atrasar a noticia.
            if coletor_cidade:
                try:
                    resultado = coletor_cidade()
                    eventos, online = resultado[0], resultado[1]
                    fila = resultado[2] if len(resultado) > 2 else ""
                    _ultima_coleta_cidade = int(time.time())
                    _ultima_fila_linhas = len(
                        [l for l in str(fila or "").splitlines() if l.strip()])
                    if fila:
                        coletar_fila_cidade(fila)
                    coletar_cidade(eventos, online)
                except Exception as exc:
                    _ultimo_erro = f"cidade:{type(exc).__name__}"
                    print(f"[bless-news] coletor cidade: "
                          f"{type(exc).__name__}", flush=True)
            try:
                coletar_discord()
            except Exception as exc:
                _ultimo_erro = f"discord:{type(exc).__name__}"
                print(f"[bless-news] coletor Discord: {type(exc).__name__}",
                      flush=True)
            try:
                processar()
            except Exception as exc:
                _ultimo_erro = f"publicar:{type(exc).__name__}"
                print(f"[bless-news] publicar: {type(exc).__name__}",
                      flush=True)
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="bless-news").start()
