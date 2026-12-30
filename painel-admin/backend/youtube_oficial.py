#!/usr/bin/env python3
"""Notificacoes do YouTube oficial do Bless Brasil.

Canal oficial informado pelo Paulo em 2026-12-29:
https://youtube.com/@BLESSBRASILBRASILOFICIAL

Sem conta nova e sem chave de API: resolve o channelId a partir da
pagina publica do handle, le o RSS publico do canal e anuncia video
novo (live entra no RSS como video) no canal de notificacoes do
Discord. Primeira leitura so semeia o estado, sem anunciar backlog.
"""
import os
import re
import urllib.request
import xml.etree.ElementTree as ET

HANDLE = os.environ.get("YOUTUBE_OFICIAL_HANDLE",
                        "@BLESSBRASILBRASILOFICIAL")
URL = os.environ.get("YOUTUBE_OFICIAL_URL",
                     "https://youtube.com/@BLESSBRASILBRASILOFICIAL")
CANAL_NOTIFICACOES = os.environ.get(
    "DISCORD_YOUTUBE_NOTIFICACOES_CHANNEL_ID", "1587654572342509730")
CANAL_LIVES = os.environ.get(
    "DISCORD_YOUTUBE_LIVES_CHANNEL_ID", "1587654534543450202")
UA = {"User-Agent": "Mozilla/5.0 (compatible; BlessBrasilBot/1.0)"}


def _get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "replace")


def resolver_channel_id(estado):
    cid = (estado.get("youtube") or {}).get("channel_id") or \
        os.environ.get("YOUTUBE_OFICIAL_CHANNEL_ID", "")
    if cid:
        return cid
    html = _get(URL)
    for padrao in (r'"channelId":"(UC[\w-]{22})"',
                   r'"externalId":"(UC[\w-]{22})"',
                   r'channel/(UC[\w-]{22})'):
        m = re.search(padrao, html)
        if m:
            return m.group(1)
    return ""


def videos_recentes(channel_id):
    xml = _get("https://www.youtube.com/feeds/videos.xml?channel_id="
               + channel_id)
    ns = {"a": "http://www.w3.org/2005/Atom",
          "yt": "http://www.youtube.com/xml/schemas/2005"}
    raiz = ET.fromstring(xml)
    videos = []
    for e in raiz.findall("a:entry", ns):
        vid = (e.findtext("yt:videoId", "", ns) or "").strip()
        titulo = (e.findtext("a:title", "", ns) or "").strip()
        if vid:
            videos.append({"id": vid, "titulo": titulo,
                           "url": f"https://www.youtube.com/watch?v={vid}"})
    return videos


def checar(estado, postar):
    """postar(canal_id, texto) -> bool. Retorna acoes feitas."""
    acoes = []
    yt = dict(estado.get("youtube") or {})
    try:
        cid = resolver_channel_id(estado)
        if not cid:
            return acoes
        yt["channel_id"] = cid
        videos = videos_recentes(cid)
    except Exception as exc:
        print(f"[youtube] checagem falhou {type(exc).__name__}",
              flush=True)
        estado["youtube"] = yt
        return acoes
    vistos = list(yt.get("vistos") or [])
    if not yt.get("semeado"):
        yt["vistos"] = [v["id"] for v in videos][:30]
        yt["semeado"] = True
        estado["youtube"] = yt
        return acoes
    for v in reversed(videos):
        if v["id"] in vistos:
            continue
        texto = (f"▶️ **Vídeo novo no YouTube oficial do Bless Brasil!**\n"
                 f"**{v['titulo']}**\n{v['url']}\n"
                 f"Canal: {URL} — inscreva-se e ative o sininho 🔔")
        if postar(CANAL_NOTIFICACOES, texto):
            acoes.append(f"youtube video novo anunciado {v['id']}")
        vistos.append(v["id"])
    yt["vistos"] = vistos[-50:]
    estado["youtube"] = yt
    return acoes
