#!/usr/bin/env python3
"""Jornal Bless News: materias com aprovacao, protocolo e arquivo.

Regras (pedido do Paulo):
- Postagem SO de atualizacao real: toda materia exige fonte verificavel
  (tipo + referencia: commit, release, servidor, evento, ticket etc.).
  Sem fonte, nao entra nem como rascunho. Nada de fato inventado.
- Formato jornal: manchete, subtitulo, foto, texto e categoria.
- Protocolo sequencial BBR-NEWS-0001, 0002... atribuido na aprovacao,
  junto com o numero da noticia do dia (1a, 2a... do dia).
- Arquivo consultavel: busca por texto, categoria, data e protocolo.
- IA reporter com persona/@ usando o bot atual (sem conta nova):
  a assinatura sai no embed/post pelo mesmo bot; rodizio de reporter
  com nomes diferentes a cada materia.
- NENHUMA materia nova publica sem aprovacao: fluxo obrigatorio
  rascunho -> aguardando_aprovacao -> aprovada -> publicada
  (ou recusada). Publicar sem aprovar e impossivel por construcao.
"""
import hashlib
import html
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import bless_news
import jornal_registro

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
TZ = ZoneInfo("America/Sao_Paulo")

# Canal publico do jornal (Jornal News) e canal de staff p/ aviso.
CHANNEL_ID = os.environ.get("DISCORD_JORNAL_NEWS_CHANNEL_ID",
                            "1587654161531539588")  # jornal-news
STAFF_CHANNEL_ID = os.environ.get("DISCORD_NEWS_STAFF_CHANNEL_ID",
                                  "1586131476238569523")  # logs/staff
SITE_URL = bless_news.SITE_URL
PAINEL_URL = os.environ.get(
    "BLESS_PAINEL_URL", "https://bless-brasil-painel-admin.onrender.com")

CATEGORIAS = {
    "atualizacao": "🔄 ATUALIZAÇÃO",
    "cidade": "🏙️ CIDADE",
    "governo": "🏛️ GOVERNO",
    "policia": "🚓 POLÍCIA E SEGURANÇA",
    "economia": "💰 ECONOMIA",
    "organizacoes": "🏢 ORGANIZAÇÕES",
    "eventos": "🎉 EVENTOS",
    "grau": "🏍️ GRAU E VEÍCULOS",
    "comunidade": "👥 COMUNIDADE",
    "servicos": "🛎️ SERVIÇOS",
}
# Fonte da atualizacao real: sem uma destas + referencia, nao publica.
FONTES = {
    "commit", "release", "apk", "servidor", "site", "painel",
    "discord", "evento", "ticket", "processo", "doacao", "outro",
}
# Rodizio de reporter IA (persona/@, mesmo bot, sem conta nova).
REPORTERES = [
    {"nome": "Marina Duarte", "handle": "@MarinaBlessNews",
     "editoria": "cidade e governo"},
    {"nome": "Rafael Costa", "handle": "@RafaelBlessNews",
     "editoria": "polícia e segurança"},
    {"nome": "Camila Rocha", "handle": "@CamilaBlessNews",
     "editoria": "economia e comércio"},
    {"nome": "Thiago Almeida", "handle": "@ThiagoBlessNews",
     "editoria": "grau, veículos e encontros"},
    {"nome": "Juliana Prado", "handle": "@JulianaBlessNews",
     "editoria": "organizações e comunidade"},
    {"nome": "Felipe Santos", "handle": "@FelipeBlessNews",
     "editoria": "eventos e serviços"},
]
PROTOCOLO_RE = re.compile(r"^BBR-NEWS-(\d{4,})$")


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS jornal_materias(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        protocolo TEXT UNIQUE, numero_dia INTEGER, data TEXT,
        manchete TEXT NOT NULL, subtitulo TEXT, texto TEXT NOT NULL,
        categoria TEXT NOT NULL, foto_url TEXT, legenda_foto TEXT,
        fonte_tipo TEXT NOT NULL, fonte_ref TEXT NOT NULL,
        reporter TEXT NOT NULL, reporter_handle TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'aguardando_aprovacao',
        hash_conteudo TEXT UNIQUE NOT NULL,
        criado_por TEXT, aprovado_por TEXT, motivo_recusa TEXT,
        criado_em INTEGER NOT NULL, aprovado_em INTEGER,
        publicado_em INTEGER, discord_canal TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS jornal_materias_estado(
        chave TEXT PRIMARY KEY, valor TEXT)""")
    colunas = {r[1] for r in con.execute(
        "PRAGMA table_info(jornal_materias)").fetchall()}
    if "edicao" not in colunas:
        con.execute(
            "ALTER TABLE jornal_materias ADD COLUMN edicao INTEGER")
    return con


def _estado_get(con, chave, padrao=None):
    row = con.execute("SELECT valor FROM jornal_materias_estado "
                      "WHERE chave=?", (chave,)).fetchone()
    return row["valor"] if row else padrao


def _estado_set(con, chave, valor):
    con.execute("INSERT INTO jornal_materias_estado(chave,valor) VALUES(?,?) "
                "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                (chave, str(valor)))


def _proximo_reporter(con):
    idx = int(_estado_get(con, "rodizio_reporter", "0") or 0)
    reporter = REPORTERES[idx % len(REPORTERES)]
    _estado_set(con, "rodizio_reporter", idx + 1)
    return reporter


def _foto_valida(url):
    if not url:
        return ""
    url = str(url).strip()
    p = urlparse(url)
    if p.scheme != "https" or not p.netloc:
        raise ValueError("foto precisa ser URL https publica")
    if bless_news.IP_RE.search(url):
        raise ValueError("foto nao pode apontar para IP")
    return url[:500]


def criar_rascunho(manchete, texto, categoria, fonte_tipo, fonte_ref,
                   subtitulo="", foto_url="", legenda_foto="",
                   criado_por="redacao", agora=None):
    """Cria materia AGUARDANDO APROVACAO. Exige atualizacao real/fonte."""
    agora = int(agora or time.time())
    manchete = bless_news.limpar(manchete, 180)
    texto = str(texto or "").strip()
    # Texto mantem paragrafos, mas sem IP/dado pessoal/mencao.
    texto = bless_news.IP_RE.sub("", texto)
    texto = bless_news.EMAIL_RE.sub("", texto)
    texto = bless_news.CPF_RE.sub("", texto)
    texto = bless_news.MENCAO_RE.sub("", texto)[:6000].strip()
    categoria = str(categoria or "").strip().lower()
    fonte_tipo = str(fonte_tipo or "").strip().lower()
    fonte_ref = bless_news.limpar(fonte_ref, 200)
    if len(manchete) < 8:
        raise ValueError("manchete muito curta")
    if len(texto) < 40:
        raise ValueError("texto da materia muito curto (min. 40 caracteres)")
    if categoria not in CATEGORIAS:
        raise ValueError("categoria invalida: " + ", ".join(CATEGORIAS))
    if fonte_tipo not in FONTES or not fonte_ref:
        raise ValueError(
            "so postamos atualizacao real: informe fonte_tipo ("
            + ", ".join(sorted(FONTES)) + ") e fonte_ref verificavel "
            "(commit, versao, evento, protocolo...)")
    foto_url = _foto_valida(foto_url)
    hash_conteudo = hashlib.sha256(
        f"{manchete.lower()}|{fonte_tipo}|{fonte_ref.lower()}"
        .encode()).hexdigest()
    with db() as con:
        if con.execute("SELECT 1 FROM jornal_materias WHERE hash_conteudo=?",
                       (hash_conteudo,)).fetchone():
            raise ValueError("essa atualizacao ja virou materia "
                             "(sem postagem duplicada)")
        reporter = _proximo_reporter(con)
        cur = con.execute(
            "INSERT INTO jornal_materias(manchete,subtitulo,texto,categoria,"
            "foto_url,legenda_foto,fonte_tipo,fonte_ref,reporter,"
            "reporter_handle,status,hash_conteudo,criado_por,criado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,'aguardando_aprovacao',?,?,?)",
            (manchete, bless_news.limpar(subtitulo, 240), texto, categoria,
             foto_url, bless_news.limpar(legenda_foto, 200), fonte_tipo,
             fonte_ref, reporter["nome"], reporter["handle"],
             hash_conteudo, bless_news.limpar(criado_por, 80), agora))
        materia_id = cur.lastrowid
    return obter(materia_id)


def _row(r):
    if r is None:
        return None
    d = dict(r)
    d["categoria_rotulo"] = CATEGORIAS.get(d["categoria"], d["categoria"])
    d["assinatura"] = f"{d['reporter']} {d['reporter_handle']}"
    return d


def obter(ref):
    """Busca por id interno ou protocolo BBR-NEWS-0001."""
    with db() as con:
        if isinstance(ref, str) and PROTOCOLO_RE.match(ref.strip().upper()):
            row = con.execute("SELECT * FROM jornal_materias "
                              "WHERE protocolo=?",
                              (ref.strip().upper(),)).fetchone()
        else:
            row = con.execute("SELECT * FROM jornal_materias WHERE id=?",
                              (int(ref),)).fetchone()
    return _row(row)


def pendentes():
    with db() as con:
        rows = con.execute(
            "SELECT * FROM jornal_materias "
            "WHERE status='aguardando_aprovacao' ORDER BY id").fetchall()
    return [_row(r) for r in rows]


def aprovar(ref, aprovado_por, agora=None):
    """Aprova e atribui protocolo sequencial + numero da noticia do dia."""
    agora = int(agora or time.time())
    materia = obter(ref)
    if not materia:
        raise ValueError("materia nao encontrada")
    if materia["status"] != "aguardando_aprovacao":
        raise ValueError(f"materia nao esta aguardando aprovacao "
                         f"(status: {materia['status']})")
    data = datetime.fromtimestamp(agora, TZ).strftime("%Y-%m-%d")
    with db() as con:
        seq = max(
            int(_estado_get(con, "sequencia_protocolo", "0") or 0),
            jornal_registro.ULTIMO_PROTOCOLO_SEMEADO) + 1
        protocolo = f"BBR-NEWS-{seq:04d}"
        numero_dia = con.execute(
            "SELECT COUNT(*) c FROM jornal_materias WHERE data=? "
            "AND protocolo IS NOT NULL", (data,)).fetchone()["c"] + 1
        _estado_set(con, "sequencia_protocolo", seq)
    # Cada informacao/atualizacao aprovada vira a proxima edicao
    # sequencial do jornal (1, 2, 3...), registrada no arquivo.
    registro = jornal_registro.registrar(
        materia["manchete"], "bless-news", data, protocolo=protocolo,
        url=f"{PAINEL_URL}/jornal/materia/{protocolo}", agora=agora)
    with db() as con:
        con.execute(
            "UPDATE jornal_materias SET status='aprovada', protocolo=?, "
            "edicao=?, numero_dia=?, data=?, aprovado_por=?, "
            "aprovado_em=? "
            "WHERE id=? AND status='aguardando_aprovacao'",
            (protocolo, registro["numero"], numero_dia, data,
             bless_news.limpar(aprovado_por, 80) or "staff", agora,
             materia["id"]))
    return obter(materia["id"])


def recusar(ref, motivo="", agora=None):
    materia = obter(ref)
    if not materia:
        raise ValueError("materia nao encontrada")
    if materia["status"] not in ("aguardando_aprovacao", "aprovada"):
        raise ValueError(f"nao da para recusar materia {materia['status']}")
    with db() as con:
        con.execute("UPDATE jornal_materias SET status='recusada', "
                    "motivo_recusa=? WHERE id=?",
                    (bless_news.limpar(motivo, 300), materia["id"]))
    return obter(materia["id"])


def payload_discord(m):
    """Embed formato jornal, assinado pelo reporter (mesmo bot)."""
    data_ext = ""
    if m.get("data"):
        dt = datetime.strptime(m["data"], "%Y-%m-%d")
        data_ext = dt.strftime("%d/%m/%Y")
    embed = {
        "author": {"name": f"📰 {m['reporter']} {m['reporter_handle']} "
                           "• Bless News"},
        "title": m["manchete"][:256],
        "description": (f"**{m['subtitulo']}**\n\n" if m.get("subtitulo")
                        else "") + m["texto"][:3500],
        "color": 0xF0762B,
        "fields": [
            {"name": "Categoria", "value": m["categoria_rotulo"],
             "inline": True},
            {"name": "Protocolo", "value": m["protocolo"], "inline": True},
            {"name": "Edição",
             "value": f"Nº {m.get('edicao') or '—'}", "inline": True},
            {"name": "Notícia do dia",
             "value": f"Nº {m['numero_dia']} • {data_ext}", "inline": True},
            {"name": "Fonte da atualização",
             "value": f"{m['fonte_tipo']}: {m['fonte_ref']}"[:1024],
             "inline": False},
        ],
        "footer": {"text": f"BLESS NEWS • {m['protocolo']} • "
                           f"Reportagem de {m['reporter']} "
                           f"{m['reporter_handle']}"},
        "url": f"{PAINEL_URL}/jornal/materia/{m['protocolo']}",
    }
    if m.get("foto_url"):
        embed["image"] = {"url": m["foto_url"]}
        if m.get("legenda_foto"):
            embed["fields"].append(
                {"name": "📷 Foto", "value": m["legenda_foto"][:1024],
                 "inline": False})
    payload = {
        "content": f"🗞️ **BLESS NEWS — EDIÇÃO Nº {m.get('edicao')}**\n"
                   f"{m['categoria_rotulo']} • Notícia do dia "
                   f"Nº {m['numero_dia']} • `{m['protocolo']}`",
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }
    texto = json.dumps(payload, ensure_ascii=False)
    assert not bless_news.IP_RE.search(texto), "IP na materia"
    return payload


def publicar(ref, poster=None, agora=None):
    """Publica SO materia aprovada. Sem aprovacao, nao sai."""
    agora = int(agora or time.time())
    materia = obter(ref)
    if not materia:
        raise ValueError("materia nao encontrada")
    if materia["status"] == "publicada":
        return {**materia, "ja_publicada": True}
    if materia["status"] != "aprovada":
        raise ValueError("materia sem aprovacao nao publica "
                         f"(status: {materia['status']})")
    poster = poster or (lambda p: bless_news._postar(p, CHANNEL_ID))
    if not poster(payload_discord(materia)):
        raise ValueError("Discord nao aceitou a postagem; materia segue "
                         "aprovada para tentar de novo")
    with db() as con:
        con.execute("UPDATE jornal_materias SET status='publicada', "
                    "publicado_em=?, discord_canal=? WHERE id=?",
                    (agora, CHANNEL_ID, materia["id"]))
    return obter(materia["id"])


def avisar_staff(materia, poster=None):
    """Avisa staff no Discord que ha materia aguardando aprovacao."""
    payload = {
        "content": "📰 **BLESS NEWS — matéria aguardando aprovação**\n"
                   f"**{materia['manchete']}**\n"
                   f"Categoria: {materia['categoria_rotulo']} • "
                   f"Reporter: {materia['assinatura']}\n"
                   f"Fonte: {materia['fonte_tipo']}: {materia['fonte_ref']}\n"
                   "Nada publica sem aprovação no painel "
                   f"(`/staff/jornal/aprovar` id {materia['id']}).",
        "allowed_mentions": {"parse": []},
    }
    poster = poster or (lambda p: bless_news._postar(p, STAFF_CHANNEL_ID))
    try:
        return bool(poster(payload))
    except Exception:
        return False


def buscar(q="", categoria="", data="", protocolo="", limite=30):
    """Arquivo consultavel: so materias publicadas."""
    sql = ["SELECT * FROM jornal_materias WHERE status='publicada'"]
    args = []
    if q:
        sql.append("AND (manchete LIKE ? OR texto LIKE ? OR reporter LIKE ?)")
        like = f"%{q.strip()}%"
        args += [like, like, like]
    if categoria:
        sql.append("AND categoria=?")
        args.append(categoria.strip().lower())
    if data:
        sql.append("AND data=?")
        args.append(data.strip())
    if protocolo:
        sql.append("AND protocolo=?")
        args.append(protocolo.strip().upper())
    sql.append("ORDER BY publicado_em DESC, id DESC LIMIT ?")
    args.append(max(1, min(100, int(limite))))
    with db() as con:
        rows = con.execute(" ".join(sql), args).fetchall()
    return [_row(r) for r in rows]


def feed_publico(q="", categoria="", data="", limite=30):
    materias = buscar(q=q, categoria=categoria, data=data, limite=limite)
    return {
        "jornal": "BLESS NEWS",
        "categorias": CATEGORIAS,
        "reporteres": REPORTERES,
        "total": len(materias),
        "registro_edicoes": jornal_registro.listar(),
        "materias": [{
            "protocolo": m["protocolo"], "edicao": m.get("edicao"),
            "numero_dia": m["numero_dia"],
            "data": m["data"], "manchete": m["manchete"],
            "subtitulo": m["subtitulo"], "texto": m["texto"],
            "categoria": m["categoria"],
            "categoria_rotulo": m["categoria_rotulo"],
            "foto_url": m["foto_url"], "legenda_foto": m["legenda_foto"],
            "reporter": m["reporter"],
            "reporter_handle": m["reporter_handle"],
            "assinatura": m["assinatura"],
            "publicado_em": m["publicado_em"],
            "url": f"{PAINEL_URL}/jornal/materia/{m['protocolo']}",
        } for m in materias],
    }


def html_materia(m):
    foto = (f'<figure><img src="{html.escape(m["foto_url"])}" '
            f'alt="{html.escape(m.get("legenda_foto") or m["manchete"])}">'
            + (f"<figcaption>{html.escape(m['legenda_foto'])}</figcaption>"
               if m.get("legenda_foto") else "") + "</figure>"
            if m.get("foto_url") else "")
    paragrafos = "".join(f"<p>{html.escape(p)}</p>"
                         for p in m["texto"].split("\n") if p.strip())
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(m['manchete'])} — Bless News</title>
<style>body{{font-family:Georgia,serif;background:#e8e2d4;margin:0;
padding:16px;color:#1a1a1a}}.folha{{max-width:800px;margin:auto;
background:#fdfaf2;padding:28px;box-shadow:0 2px 18px rgba(0,0,0,.25)}}
.selo{{text-align:center;letter-spacing:3px;font-size:13px}}
h1{{font-size:36px;line-height:1.15;margin:10px 0}}
.sub{{font-style:italic;font-size:18px;color:#444}}
.meta{{border-top:1px solid #999;border-bottom:1px solid #999;
padding:6px 0;font-size:14px;display:flex;gap:16px;flex-wrap:wrap}}
img{{width:100%;border-radius:6px}}figcaption{{font-size:13px;color:#555;
text-align:center}}p{{text-align:justify;line-height:1.55}}
.assinatura{{margin-top:20px;border-top:4px double #1a1a1a;padding-top:8px}}
</style></head><body><div class="folha">
<div class="selo">📰 BLESS NEWS • JORNAL DA CIDADE</div>
<h1>{html.escape(m['manchete'])}</h1>
{f'<div class="sub">{html.escape(m["subtitulo"])}</div>' if m.get('subtitulo') else ''}
<div class="meta"><span>{html.escape(m['categoria_rotulo'])}</span>
<span>Edição Nº {m.get('edicao') or '—'}</span>
<span>Protocolo {html.escape(m['protocolo'] or '')}</span>
<span>Notícia do dia Nº {m['numero_dia']}</span>
<span>{html.escape(m['data'] or '')}</span></div>
{foto}{paragrafos}
<div class="assinatura">Reportagem de <strong>{html.escape(m['reporter'])}
</strong> {html.escape(m['reporter_handle'])} • Bless News</div>
</div></body></html>"""


def html_arquivo(q="", categoria=""):
    materias = buscar(q=q, categoria=categoria, limite=50)
    cards = "".join(
        f'<article><div class="meta">Edição Nº {m.get("edicao") or "—"} • '
        f'{html.escape(m["categoria_rotulo"])} • '
        f'{html.escape(m["protocolo"])} • Notícia do dia '
        f'Nº {m["numero_dia"]} • {html.escape(m["data"] or "")}</div>'
        f'<h2><a href="/jornal/materia/{html.escape(m["protocolo"])}">'
        f'{html.escape(m["manchete"])}</a></h2>'
        + (f'<img src="{html.escape(m["foto_url"])}" alt="">'
           if m.get("foto_url") else "")
        + f'<p>{html.escape(m["texto"][:280])}…</p>'
        f'<div class="meta">Por {html.escape(m["assinatura"])}</div>'
        "</article>" for m in materias)
    opcoes = "".join(
        f'<option value="{k}"{" selected" if k == categoria else ""}>'
        f"{html.escape(v)}</option>" for k, v in CATEGORIAS.items())
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bless News — Arquivo do jornal</title>
<style>body{{font-family:Georgia,serif;background:#e8e2d4;margin:0;
padding:16px;color:#1a1a1a}}.folha{{max-width:860px;margin:auto;
background:#fdfaf2;padding:28px}}h1{{text-align:center}}
article{{border-bottom:1px solid #bbb;padding:14px 0}}
article img{{width:100%;max-height:320px;object-fit:cover}}
.meta{{font-size:13px;color:#555}}a{{color:#8a3b00}}
form{{display:flex;gap:8px;flex-wrap:wrap}}input,select,button{{
padding:10px;font-size:16px}}input{{flex:1}}</style></head>
<body><div class="folha"><h1>📰 BLESS NEWS</h1>
<p style="text-align:center">Arquivo consultável do jornal da cidade</p>
<form method="get" action="/jornal/materias.html">
<input name="q" value="{html.escape(q)}" placeholder="Buscar no arquivo...">
<select name="categoria"><option value="">Todas as categorias</option>
{opcoes}</select><button>Buscar</button></form>
{cards or "<p>Nenhuma matéria publicada ainda.</p>"}
</div></body></html>"""


def status():
    with db() as con:
        cont = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM jornal_materias "
            "GROUP BY status").fetchall()}
        seq = int(_estado_get(con, "sequencia_protocolo", "0") or 0)
    ultima = jornal_registro.ultima()
    return {"jornal": "BLESS NEWS", "canal": CHANNEL_ID,
            "categorias": list(CATEGORIAS), "reporteres": REPORTERES,
            "materias": cont,
            "ultimo_protocolo": max(
                seq, jornal_registro.ULTIMO_PROTOCOLO_SEMEADO),
            "ultima_edicao": ultima["numero"] if ultima else None,
            "registro_edicoes": jornal_registro.listar(),
            "aprovacao_obrigatoria": True}
