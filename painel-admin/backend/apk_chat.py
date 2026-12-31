#!/usr/bin/env python3
"""Chat dentro do APK Bless Brasil: jogador fala com a Muse/staff sem sair do app.
POST /apk/chat {nick, mensagem} -> guarda e posta no Discord (canal de bugs).
GET /apk/chat/mensagens?desde=ID -> lista mensagens (jogador e staff).
GET /apk/chat/pagina -> HTML do chat para o WebView do APK.
Respostas da staff/Muse entram via POST /apk/chat/responder {mensagem} com
header X-Chat-Token igual a env APK_CHAT_TOKEN (sem token configurado, 503).
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB = STATE / "apk_chat.db"
CANAL_ID = os.environ.get("DISCORD_APK_ERROS_CHANNEL_ID", "1586131476238569523")
_trava = threading.Lock()


def _db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS mensagens ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
                "autor TEXT, nick TEXT, texto TEXT)")
    return con


def _limpar(t, lim):
    t = str(t or "")[:lim].strip()
    t = t.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    return re.sub(r"<@[!&]?\d+>", "@mencao", t)


def _discord(texto):
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return
    token = bruto if bruto.lower().startswith("bot ") else "Bot " + bruto
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{CANAL_ID}/messages",
        data=json.dumps({"content": texto[:1900]}).encode(),
        headers={"Authorization": token, "Content-Type": "application/json",
                 "User-Agent": "BlessBrasilPainel/1.0"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def enviar(dados):
    nick = _limpar(dados.get("nick"), 40) or "jogador"
    texto = _limpar(dados.get("mensagem"), 1000)
    if not texto:
        return 400, {"erro": "mensagem vazia"}
    with _trava:
        con = _db()
        cur = con.execute("INSERT INTO mensagens(ts,autor,nick,texto) VALUES(?,?,?,?)",
                          (time.time(), "jogador", nick, texto))
        con.commit()
        mid = cur.lastrowid
        con.close()
    threading.Thread(target=_discord,
                     args=(f"💬 **Chat do APK** — {nick}: {texto}",),
                     daemon=True).start()
    return 200, {"ok": True, "id": mid}


def responder_staff(dados, token):
    esperado = os.environ.get("APK_CHAT_TOKEN", "")
    if not esperado or token != esperado:
        return 503, {"erro": "resposta nao configurada"}
    texto = _limpar(dados.get("mensagem"), 1000)
    if not texto:
        return 400, {"erro": "mensagem vazia"}
    with _trava:
        con = _db()
        cur = con.execute("INSERT INTO mensagens(ts,autor,nick,texto) VALUES(?,?,?,?)",
                          (time.time(), "staff", "Muse / Staff", texto))
        con.commit()
        mid = cur.lastrowid
        con.close()
    return 200, {"ok": True, "id": mid}


def listar(desde):
    con = _db()
    rows = con.execute("SELECT id,ts,autor,nick,texto FROM mensagens "
                       "WHERE id>? ORDER BY id LIMIT 100", (desde,)).fetchall()
    con.close()
    return {"mensagens": [{"id": r[0], "ts": r[1], "autor": r[2],
                           "nick": r[3], "texto": r[4]} for r in rows]}


PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chat Bless Brasil</title><style>
body{margin:0;font-family:sans-serif;background:#150a2e;color:#fff;display:flex;flex-direction:column;height:100vh}
h1{font-size:18px;margin:12px;color:#ffd23f}
#msgs{flex:1;overflow:auto;padding:12px}
.m{margin:8px 0;padding:10px;border-radius:12px;background:#2a1650;max-width:85%}
.m.staff{background:#0d5c46;margin-left:auto}
.m b{color:#ffd23f}
#barra{display:flex;gap:8px;padding:10px;background:#1d0f3d}
input{flex:1;padding:12px;border-radius:10px;border:0;font-size:16px}
button{padding:12px 18px;border:0;border-radius:10px;background:#ffd23f;font-weight:bold}
</style></head><body><h1>👑 Falar com a Muse / Staff</h1>
<div id="msgs"></div><div id="barra">
<input id="nick" placeholder="Seu nick" style="flex:0 0 28%">
<input id="texto" placeholder="Escreva sua mensagem...">
<button onclick="enviar()">Enviar</button></div>
<script>
let desde=0;
async function carregar(){
 const r=await fetch('/apk/chat/mensagens?desde='+desde);
 const d=await r.json();
 for(const m of d.mensagens){desde=Math.max(desde,m.id);
  const div=document.createElement('div');
  div.className='m '+(m.autor==='staff'?'staff':'');
  div.innerHTML='<b></b><br><span></span>';
  div.querySelector('b').textContent=m.nick;
  div.querySelector('span').textContent=m.texto;
  document.getElementById('msgs').appendChild(div);}
 const box=document.getElementById('msgs');box.scrollTop=box.scrollHeight;}
async function enviar(){
 const nick=document.getElementById('nick').value;
 const texto=document.getElementById('texto').value.trim();
 if(!texto)return;
 document.getElementById('texto').value='';
 await fetch('/apk/chat',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({nick:nick,mensagem:texto})});
 carregar();}
carregar();setInterval(carregar,5000);
</script></body></html>"""
