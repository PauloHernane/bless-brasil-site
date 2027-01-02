#!/usr/bin/env python3
"""Jornal Bless Brasil: jornal impresso diario da cidade.

- Edicao diaria (08:00 America/Sao_Paulo) montada dos acontecimentos
  reais coletados pela Bless News (fila + boletins das ultimas 24h).
  Sem noticia, a edicao sai com agenda/servicos - nunca inventa fato.
- Publica no Discord (@here, sem IP), no site (/jornal.json e
  /jornal.html imprimivel) e no jogo (scriptfiles/JornalBless/
  edicao.ini, lido pelo /jornal nas bancas).
- Sem DISCORD_BOT_TOKEN, a edicao fica guardada e sai no site/jogo;
  o Discord recebe quando o token entrar.
"""
import html
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import bless_news
import jornal_registro

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
TZ = ZoneInfo("America/Sao_Paulo")
HORA_PUBLICACAO = int(os.environ.get("JORNAL_HORA", "8"))
CHANNEL_ID = os.environ.get("DISCORD_JORNAL_CHANNEL_ID",
                            "1586960826227494942")  # JORNAL-BLESS-BRASIL
SITE_URL = bless_news.SITE_URL
PRECO_JOGO = 50  # R$ na banca do jogo

SECOES = [
    ("cidade", "🏙️ CIDADE"),
    ("governo", "🏛️ GOVERNO E ORGANIZAÇÕES"),
    ("cidadaos", "✅ NOVOS CIDADÃOS"),
    ("streamers", "📺 STREAMERS E LIVES"),
    ("servicos", "🛎️ SERVIÇOS DA CIDADE"),
    ("comunicados", "📢 COMUNICADOS"),
    ("agenda", "🗓️ AGENDA DO DIA"),
]
TIPO_SECAO = {
    "cidade_online": "cidade", "cidade_movimento": "cidade",
    "cidade_evento": "cidade", "governo": "governo",
    "recrutamento": "governo", "lider_entrevista": "governo",
    "rede_org": "governo", "cadastro_aprovado": "cidadaos",
    "streamer_aprovado": "streamers", "live": "streamers",
    "tickets_resumo": "servicos", "compras_resumo": "servicos",
    "moderacao_resumo": "servicos", "ponto_resumo": "servicos",
    "anuncio": "comunicados",
}
DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho",
         "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS jornal_edicoes(
        numero INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT UNIQUE NOT NULL,
        manchete TEXT NOT NULL, secoes TEXT NOT NULL, criado_em INTEGER,
        discord_em INTEGER, jogo_em INTEGER)""")
    return con


def _data_local(agora):
    return datetime.fromtimestamp(agora, TZ)


def data_extenso(dt):
    return (f"{DIAS[dt.weekday()]}, {dt.day} de {MESES[dt.month - 1]} "
            f"de {dt.year}")


def _tabela(con, nome):
    return bool(con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (nome,)).fetchone())


def coletar_noticias(agora):
    """Acontecimentos reais das ultimas 24h (fila Bless News)."""
    desde = agora - 86400
    noticias, vistos = [], set()
    with db() as con:
        if not _tabela(con, "bless_news_fila"):
            return noticias
        rows = con.execute(
            "SELECT tipo,titulo,descricao,prioridade,criado_em "
            "FROM bless_news_fila WHERE criado_em>? "
            "ORDER BY prioridade DESC, criado_em DESC LIMIT 60",
            (desde,)).fetchall()
    for r in rows:
        titulo = bless_news.limpar(r["titulo"], 140)
        chave = titulo.lower()
        if not titulo or chave in vistos:
            continue
        vistos.add(chave)
        noticias.append({
            "secao": TIPO_SECAO.get(r["tipo"], "cidade"),
            "titulo": titulo,
            "descricao": bless_news.limpar(r["descricao"] or "", 300),
            "prioridade": r["prioridade"]})
    return noticias


def _agenda(agora):
    itens = []
    with db() as con:
        if _tabela(con, "recrutamento_config"):
            abertos = con.execute(
                "SELECT organizacao_id FROM recrutamento_config "
                "WHERE aberto=1").fetchall()
            for r in abertos[:6]:
                nome = str(r["organizacao_id"]).replace("-", " ").title()
                itens.append({
                    "titulo": f"Recrutamento de líder aberto: {nome}",
                    "descricao": "Formulário + prova de 90% + entrevista "
                                 "com os admins no Discord."})
    itens += [
        {"titulo": "Bancas do jornal na cidade",
         "descricao": f"Edição impressa por R$ {PRECO_JOGO} na Prefeitura, "
                      "Praça, Hospital, Delegacia e SMT. No jogo: /jornal."},
        {"titulo": "Loja Bless no Discord",
         "descricao": "Coins e VIP por Pix direto, com QR do pedido. "
                      "Liberação após o fundador conferir no banco."},
        {"titulo": "Precisa de ajuda?",
         "descricao": "Ticket de denúncia, bug ou geral no Discord e no "
                      "jogo (/ticket), com o mesmo protocolo."},
    ]
    return itens


def montar_edicao(agora=None):
    agora = int(agora or time.time())
    dt = _data_local(agora)
    noticias = coletar_noticias(agora)
    secoes = {chave: [] for chave, _ in SECOES}
    for n in noticias:
        if len(secoes[n["secao"]]) < 5:
            secoes[n["secao"]].append(
                {"titulo": n["titulo"], "descricao": n["descricao"]})
    secoes["agenda"] = _agenda(agora)
    if noticias:
        manchete = noticias[0]["titulo"]
    else:
        manchete = "Cidade tranquila: edição de serviços e agenda do dia"
        secoes["cidade"] = [{
            "titulo": "Sem ocorrências registradas nas últimas 24 horas",
            "descricao": "A redação da Bless News segue de plantão. "
                         "Aconteceu algo na cidade? Abra um ticket ou "
                         "fale com a equipe."}]
    secoes = {k: v for k, v in secoes.items() if v}
    return {"data": dt.strftime("%Y-%m-%d"), "data_extenso": data_extenso(dt),
            "manchete": manchete, "secoes": secoes, "criado_em": agora}


def gerar_edicao(agora=None, forcar=False):
    """Uma edicao por dia; forcar regenera mantendo o numero."""
    agora = int(agora or time.time())
    edicao = montar_edicao(agora)
    with db() as con:
        row = con.execute("SELECT * FROM jornal_edicoes WHERE data=?",
                          (edicao["data"],)).fetchone()
        if row and not forcar:
            return _row_edicao(row)
        if row:
            con.execute(
                "UPDATE jornal_edicoes SET manchete=?, secoes=?, "
                "criado_em=?, discord_em=NULL, jogo_em=NULL WHERE data=?",
                (edicao["manchete"],
                 json.dumps(edicao["secoes"], ensure_ascii=False),
                 agora, edicao["data"]))
            numero = row["numero"]
        elif any(e["tipo"] == "jornal-diario"
                 and e["data"] == edicao["data"]
                 for e in jornal_registro.listar()):
            # Edicao diaria ja publicada (semeada no registro):
            # recriar o banco nao pode renumerar nem republicar.
            registro = [e for e in jornal_registro.listar()
                        if e["tipo"] == "jornal-diario"
                        and e["data"] == edicao["data"]][0]
            edicao["manchete"] = registro["titulo"]
            con.execute(
                "INSERT INTO jornal_edicoes"
                "(numero,data,manchete,secoes,criado_em,discord_em) "
                "VALUES(?,?,?,?,?,?)",
                (registro["numero"], edicao["data"], edicao["manchete"],
                 json.dumps(edicao["secoes"], ensure_ascii=False), agora,
                 agora if registro.get("discord_mensagem") else None))
            numero = registro["numero"]
        else:
            registro = jornal_registro.registrar(
                edicao["manchete"], "jornal-diario", edicao["data"],
                agora=agora)
            numero = registro["numero"]
            con.execute(
                "INSERT INTO jornal_edicoes"
                "(numero,data,manchete,secoes,criado_em) "
                "VALUES(?,?,?,?,?)",
                (numero, edicao["data"], edicao["manchete"],
                 json.dumps(edicao["secoes"], ensure_ascii=False), agora))
    edicao["numero"] = numero
    return edicao


def _row_edicao(row):
    dt = datetime.strptime(row["data"], "%Y-%m-%d").replace(tzinfo=TZ)
    return {"numero": row["numero"], "data": row["data"],
            "data_extenso": data_extenso(dt), "manchete": row["manchete"],
            "secoes": json.loads(row["secoes"]),
            "criado_em": row["criado_em"],
            "discord_em": row["discord_em"], "jogo_em": row["jogo_em"]}


def edicao_atual(agora=None):
    agora = int(agora or time.time())
    data = _data_local(agora).strftime("%Y-%m-%d")
    with db() as con:
        row = con.execute(
            "SELECT * FROM jornal_edicoes WHERE data<=? "
            "ORDER BY data DESC LIMIT 1", (data,)).fetchone()
    return _row_edicao(row) if row else gerar_edicao(agora)


def texto_jornal(edicao):
    linhas = ["🗞️ JORNAL BLESS BRASIL",
              f"Edição Nº {edicao['numero']} • {edicao['data_extenso']} • "
              "Brasília",
              "", f"MANCHETE: {edicao['manchete']}", ""]
    rotulos = dict(SECOES)
    for chave, itens in edicao["secoes"].items():
        linhas.append(rotulos.get(chave, chave.upper()))
        for item in itens:
            linha = f"• {item['titulo']}"
            if item.get("descricao"):
                linha += f" — {item['descricao']}"
            linhas.append(linha)
        linhas.append("")
    linhas.append("Jornal Bless Brasil • Redação Bless News • "
                  "Bless Brasil Roleplay")
    return "\n".join(linhas)


def payload_discord(edicao):
    rotulos = dict(SECOES)
    fields = []
    for chave, itens in list(edicao["secoes"].items())[:6]:
        valor = "\n".join(
            f"• **{i['titulo']}**" +
            (f" — {i['descricao']}" if i.get("descricao") else "")
            for i in itens[:4])[:1024]
        fields.append({"name": rotulos.get(chave, chave.upper()),
                       "value": valor or "—", "inline": False})
    payload = {
        "content": f"@here\n🗞️ **JORNAL BLESS BRASIL — EDIÇÃO "
                   f"Nº {edicao['numero']}**",
        "embeds": [{
            "title": f"🗞️ {edicao['manchete']}"[:256],
            "description": f"{edicao['data_extenso']} • Brasília • "
                           f"Edição impressa nas bancas da cidade "
                           f"(R$ {PRECO_JOGO}) e no site.",
            "color": 0xFF8F00, "fields": fields,
            "url": SITE_URL + "#jornal",
            "footer": {"text": "JORNAL BLESS BRASIL • REDAÇÃO BLESS NEWS"},
        }],
        "allowed_mentions": {"parse": ["everyone"]},
    }
    texto = json.dumps(payload, ensure_ascii=False)
    assert not bless_news.IP_RE.search(texto.replace("@here", "")), \
        "IP no jornal"
    return payload


def ini_jogo(edicao):
    """Edicao em INI (DOF2) para o /jornal ler nas bancas."""
    def limpo(t, n=180):
        return bless_news.limpar(t, n).replace("=", "-").replace("\n", " ")
    rotulos = dict(SECOES)
    # DOF2: sem cabecalho de secao e linha <= 128 caracteres.
    linhas = [f"Numero={edicao['numero']}",
              f"Data={edicao['data']}",
              f"DataExtenso={limpo(edicao['data_extenso'], 80)}",
              f"Manchete={limpo(edicao['manchete'], 110)}",
              f"Preco={PRECO_JOGO}"]
    secoes = list(edicao["secoes"].items())[:7]
    linhas.append(f"Secoes={len(secoes)}")
    for i, (chave, itens) in enumerate(secoes, 1):
        linhas.append(f"Secao{i}Titulo={limpo(rotulos.get(chave, chave), 60)}")
        linhas.append(f"Secao{i}Itens={min(len(itens), 5)}")
        for j, item in enumerate(itens[:5], 1):
            texto = item["titulo"]
            if item.get("descricao"):
                texto += " - " + item["descricao"]
            linhas.append(f"Secao{i}Item{j}={limpo(texto, 105)}")
    return "\n".join(linhas) + "\n"


def publicar(agora=None, poster=None, escritor_jogo=None, forcar=False,
             anunciador_cidade=None):
    """Gera a edicao do dia e publica Discord + jogo (site le do banco)."""
    agora = int(agora or time.time())
    edicao = gerar_edicao(agora, forcar=forcar)
    resultado = {"numero": edicao["numero"], "data": edicao["data"],
                 "discord": False, "jogo": False, "site": True}
    with db() as con:
        row = con.execute("SELECT discord_em, jogo_em FROM jornal_edicoes "
                          "WHERE numero=?", (edicao["numero"],)).fetchone()
    novo = False
    if not row["discord_em"] or forcar:
        poster_real = poster is None
        poster = poster or (lambda p: bless_news._postar(p, CHANNEL_ID))
        try:
            resultado["discord"] = bool(poster(payload_discord(edicao)))
        except Exception:
            resultado["discord"] = False
        if resultado["discord"]:
            novo = True
            with db() as con:
                con.execute("UPDATE jornal_edicoes SET discord_em=? "
                            "WHERE numero=?", (agora, edicao["numero"]))
    else:
        resultado["discord"] = True
    if escritor_jogo and (not row["jogo_em"] or forcar):
        try:
            escritor_jogo("/scriptfiles/JornalBless/edicao.ini",
                          ini_jogo(edicao).encode())
            resultado["jogo"] = True
            novo = True
            with db() as con:
                con.execute("UPDATE jornal_edicoes SET jogo_em=? "
                            "WHERE numero=?", (agora, edicao["numero"]))
        except Exception:
            resultado["jogo"] = False
    elif row["jogo_em"]:
        resultado["jogo"] = True
    if anunciador_cidade and novo:
        try:
            anunciador_cidade(
                f"JORNAL BLESS BRASIL Nº {edicao['numero']}: "
                f"{edicao['manchete']} (bancas: /jornal)")
        except Exception:
            pass
    return resultado


def feed_publico(agora=None):
    edicao = edicao_atual(agora)
    rotulos = dict(SECOES)
    return {"jornal": "JORNAL BLESS BRASIL", "numero": edicao["numero"],
            "data": edicao["data"], "data_extenso": edicao["data_extenso"],
            "manchete": edicao["manchete"], "preco_jogo": PRECO_JOGO,
            "registro_edicoes": jornal_registro.listar(),
            "secoes": [{"titulo": rotulos.get(k, k.upper()), "itens": v}
                       for k, v in edicao["secoes"].items()]}


def html_jornal(edicao=None):
    edicao = edicao or edicao_atual()
    rotulos = dict(SECOES)
    secoes_html = []
    for chave, itens in edicao["secoes"].items():
        artigos = "".join(
            f"<article><h3>{html.escape(i['titulo'])}</h3>"
            + (f"<p>{html.escape(i['descricao'])}</p>"
               if i.get("descricao") else "") + "</article>"
            for i in itens)
        secoes_html.append(
            f"<section><h2>{html.escape(rotulos.get(chave, chave))}</h2>"
            f"{artigos}</section>")
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jornal Bless Brasil — Edição Nº {edicao['numero']}</title>
<style>
body{{font-family:Georgia,'Times New Roman',serif;background:#e8e2d4;
margin:0;padding:16px;color:#1a1a1a}}
.folha{{max-width:900px;margin:auto;background:#fdfaf2;padding:28px;
box-shadow:0 2px 18px rgba(0,0,0,.25)}}
.topo{{text-align:center;border-bottom:4px double #1a1a1a;padding-bottom:10px}}
.topo .selo{{font-size:13px;letter-spacing:3px}}
h1{{font-size:52px;margin:4px 0;letter-spacing:1px}}
.linha{{display:flex;justify-content:space-between;font-size:13px;
border-bottom:1px solid #1a1a1a;padding:4px 0}}
.manchete{{font-size:34px;text-align:center;margin:20px 0 6px;line-height:1.15}}
.sub{{text-align:center;font-style:italic;margin-bottom:16px}}
.colunas{{column-count:2;column-gap:28px;column-rule:1px solid #bbb}}
section{{break-inside:avoid;margin-bottom:14px}}
h2{{font-size:17px;background:#1a1a1a;color:#fdfaf2;padding:3px 8px;
letter-spacing:1px}}
h3{{font-size:16px;margin:10px 0 2px}} p{{margin:0 0 8px;text-align:justify}}
.rodape{{border-top:4px double #1a1a1a;margin-top:18px;padding-top:8px;
text-align:center;font-size:13px}}
@media(max-width:640px){{h1{{font-size:34px}}.manchete{{font-size:24px}}
.colunas{{column-count:1}}}}
@media print{{body{{background:#fff;padding:0}}.folha{{box-shadow:none}}}}
</style></head><body><div class="folha">
<div class="topo"><div class="selo">👑 BLESS BRASIL ROLEPLAY • BRASÍLIA</div>
<h1>JORNAL BLESS BRASIL</h1></div>
<div class="linha"><span>Edição Nº {edicao['numero']}</span>
<span>{html.escape(edicao['data_extenso'])}</span>
<span>Bancas da cidade: R$ {PRECO_JOGO}</span></div>
<div class="manchete">{html.escape(edicao['manchete'])}</div>
<div class="sub">Redação Bless News — tudo que aconteceu na cidade</div>
<div class="colunas">{''.join(secoes_html)}</div>
<div class="rodape">Jornal Bless Brasil • Bless News • Edição diária às
{HORA_PUBLICACAO}h • Leia também no Discord e nas bancas da cidade (/jornal)
</div></div></body></html>"""


def status():
    edicao = edicao_atual()
    ultima = jornal_registro.ultima()
    return {"jornal": "JORNAL BLESS BRASIL", "numero": edicao["numero"],
            "ultima_edicao_registrada":
                ultima["numero"] if ultima else edicao["numero"],
            "registro_edicoes": jornal_registro.listar(),
            "data": edicao["data"], "hora_publicacao": HORA_PUBLICACAO,
            "canal": CHANNEL_ID, "preco_jogo": PRECO_JOGO,
            "discord_publicado": bool(edicao.get("discord_em")),
            "jogo_sincronizado": bool(edicao.get("jogo_em"))}


_iniciado = False


def iniciar(escritor_jogo=None, anunciador_cidade=None):
    """Thread: publica a edicao do dia a partir das 08:00 (Brasilia)."""
    global _iniciado
    if _iniciado:
        return
    _iniciado = True

    def loop():
        while True:
            try:
                agora = int(time.time())
                if _data_local(agora).hour >= HORA_PUBLICACAO:
                    publicar(agora, escritor_jogo=escritor_jogo,
                             anunciador_cidade=anunciador_cidade)
            except Exception:
                pass
            time.sleep(300)

    threading.Thread(target=loop, daemon=True, name="jornal-bless").start()
