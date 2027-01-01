#!/usr/bin/env python3
"""Sistema de vagas Bless Brasil (inspirado no fluxo de bots de vagas).
Modelos prontos, candidatura com perguntas, analise da equipe e anuncio.
GET /vagas/pagina -> pagina publica das vagas abertas + candidatura.
GET /vagas/lista -> JSON das vagas abertas.
POST /vagas/candidatar {vaga_id, nick, discord, respostas} -> guarda e avisa
no Discord (canal bugs-e-aprovacoes) para a equipe analisar.
POST /vagas/criar {modelo} com header X-Chat-Token -> cria vaga do modelo.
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
DB = STATE / "vagas.db"
CANAL_ID = os.environ.get("DISCORD_APK_CANAL_ID", "1587450720288903290")
_trava = threading.Lock()

MODELOS = {
    "moderador": {"titulo": "Moderador", "descricao": "Ajudar a manter a ordem na cidade e no Discord.",
                  "perguntas": ["Sua idade?", "Quanto tempo joga na Bless?", "Ja foi staff em outro servidor?", "Por que quer ser moderador?"]},
    "suporte": {"titulo": "Suporte", "descricao": "Atender jogadores e tirar duvidas.",
                "perguntas": ["Sua idade?", "Horarios que fica online?", "Por que quer ser suporte?"]},
    "designer": {"titulo": "Designer", "descricao": "Artes para anuncios, site e redes sociais.",
                 "perguntas": ["Link do seu portfolio?", "Quais programas usa?", "Por que quer entrar para a equipe?"]},
    "eventos": {"titulo": "Eventos", "descricao": "Criar e organizar eventos na cidade.",
                "perguntas": ["Ideia de evento para a cidade?", "Horarios que fica online?", "Por que quer organizar eventos?"]},
    "engajamento": {"titulo": "Engajamento", "descricao": "Movimentar a comunidade e as redes sociais.",
                    "perguntas": ["Suas redes sociais?", "Ideia para atrair jogadores?", "Por que quer entrar para a equipe?"]},
    "parcerias": {"titulo": "Parcerias", "descricao": "Buscar parcerias para a Bless Brasil.",
                  "perguntas": ["Com quem quer fechar parceria?", "Ja fez parcerias antes?", "Por que quer entrar para a equipe?"]},
    "streamer": {"titulo": "Streamer Oficial", "descricao": "Fazer lives da cidade como streamer oficial.",
                 "perguntas": ["Link do seu canal?", "Quantos seguidores?", "Horarios das lives?"]},
}


def _db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS vagas (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts REAL, titulo TEXT, descricao TEXT, perguntas TEXT, aberta INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS candidaturas (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts REAL, vaga_id INTEGER, nick TEXT, discord TEXT, respostas TEXT, status TEXT)")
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
        data=json.dumps({"content": texto[:1900], "allowed_mentions": {"parse": []}},
                        ensure_ascii=False).encode(),
        headers={"Authorization": token, "Content-Type": "application/json",
                 "User-Agent": "BlessBrasilVagas/1.0"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def criar(dados, token):
    esperado = os.environ.get("APK_CHAT_TOKEN", "")
    if not esperado or token != esperado:
        return 503, {"erro": "criacao nao configurada"}
    modelo = MODELOS.get(str(dados.get("modelo", "")).lower())
    if not modelo:
        return 400, {"erro": "modelo invalido", "modelos": list(MODELOS)}
    with _trava:
        con = _db()
        cur = con.execute("INSERT INTO vagas(ts,titulo,descricao,perguntas,aberta) VALUES(?,?,?,?,1)",
                          (time.time(), modelo["titulo"], modelo["descricao"],
                           json.dumps(modelo["perguntas"], ensure_ascii=False)))
        con.commit()
        vid = cur.lastrowid
        con.close()
    threading.Thread(target=_discord, args=(
        f"📋 **Vaga aberta — {modelo['titulo']}**\n{modelo['descricao']}\n"
        f"Candidate-se na pagina de vagas da Bless Brasil.",), daemon=True).start()
    return 200, {"ok": True, "id": vid, "titulo": modelo["titulo"]}


def listar():
    con = _db()
    if not con.execute("SELECT COUNT(*) FROM vagas").fetchone()[0]:
        m = MODELOS["streamer"]
        con.execute("INSERT INTO vagas(ts,titulo,descricao,perguntas,aberta) VALUES(?,?,?,?,1)",
                    (time.time(), m["titulo"], m["descricao"],
                     json.dumps(m["perguntas"], ensure_ascii=False)))
        con.commit()
    rows = con.execute("SELECT id,titulo,descricao,perguntas FROM vagas WHERE aberta=1 ORDER BY id").fetchall()
    con.close()
    return {"vagas": [{"id": r[0], "titulo": r[1], "descricao": r[2],
                       "perguntas": json.loads(r[3])} for r in rows],
            "modelos": list(MODELOS)}


def candidatar(dados):
    try:
        vaga_id = int(dados.get("vaga_id"))
    except Exception:
        return 400, {"erro": "vaga invalida"}
    nick = _limpar(dados.get("nick"), 40)
    discord = _limpar(dados.get("discord"), 60)
    respostas = dados.get("respostas") or []
    if not nick or not isinstance(respostas, list) or not respostas:
        return 400, {"erro": "preencha nick e respostas"}
    respostas = [_limpar(r, 500) for r in respostas[:10]]
    with _trava:
        con = _db()
        vaga = con.execute("SELECT titulo,perguntas FROM vagas WHERE id=? AND aberta=1",
                           (vaga_id,)).fetchone()
        if not vaga:
            con.close()
            return 404, {"erro": "vaga fechada ou nao existe"}
        cur = con.execute("INSERT INTO candidaturas(ts,vaga_id,nick,discord,respostas,status)"
                          " VALUES(?,?,?,?,?,'pendente')",
                          (time.time(), vaga_id, nick, discord,
                           json.dumps(respostas, ensure_ascii=False)))
        con.commit()
        cid = cur.lastrowid
        con.close()
    perguntas = json.loads(vaga[1])
    linhas = [f"📋 **Nova candidatura — {vaga[0]}** (#{cid})",
              f"Nick: {nick} | Discord: {discord or '?'}"]
    for i, resp in enumerate(respostas):
        pergunta = perguntas[i] if i < len(perguntas) else f"Pergunta {i+1}"
        linhas.append(f"**{pergunta}** {resp}")
    linhas.append("Equipe: analisar e aprovar/recusar.")
    threading.Thread(target=_discord, args=("\n".join(linhas),), daemon=True).start()
    return 200, {"ok": True, "id": cid, "mensagem": "Candidatura enviada! A equipe vai analisar."}


PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vagas Bless Brasil</title><style>
body{margin:0;font-family:sans-serif;background:#150a2e;color:#fff;padding:16px}
h1{color:#ffd23f}.vaga{margin:12px 0;padding:16px;border-radius:14px;background:#2a1650}
input,textarea{width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:0;
font-size:15px;margin:6px 0}
button{padding:12px 20px;border:0;border-radius:10px;background:#ffd23f;font-weight:bold}
</style></head><body><h1>👑 Vagas Bless Brasil</h1><div id="lista">Carregando...</div>
<script>
async function carregar(){
 const r=await fetch('/vagas/lista');const d=await r.json();
 const lista=document.getElementById('lista');lista.innerHTML='';
 if(!d.vagas.length){lista.textContent='Nenhuma vaga aberta no momento.';return;}
 d.vagas.forEach(function(v){
  const div=document.createElement('div');div.className='vaga';
  div.innerHTML='<b></b><p></p>';div.querySelector('b').textContent=v.titulo;
  div.querySelector('p').textContent=v.descricao;
  const nick=document.createElement('input');nick.placeholder='Seu nick no jogo';
  const disc=document.createElement('input');disc.placeholder='Seu Discord';
  div.appendChild(nick);div.appendChild(disc);
  const areas=v.perguntas.map(function(p){
   const t=document.createElement('textarea');t.placeholder=p;div.appendChild(t);return t;});
  const b=document.createElement('button');b.textContent='Enviar candidatura';
  b.onclick=async function(){
   const resp=await fetch('/vagas/candidatar',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({vaga_id:v.id,nick:nick.value,discord:disc.value,
     respostas:areas.map(function(a){return a.value;})})});
   const dd=await resp.json();alert(dd.mensagem||dd.erro||'Enviado!');};
  div.appendChild(b);lista.appendChild(div);});}
carregar();
</script></body></html>"""
