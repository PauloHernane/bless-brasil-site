#!/usr/bin/env python3
"""Recebe relatorios de erro do APK Bless Brasil e posta no Discord.

- Endpoint publico POST /apk/erro (sem login): o APK nao carrega
  token/webhook; quem posta no Discord e o bot ja configurado aqui
  (DISCORD_BOT_TOKEN em variavel do host).
- Somente dados tecnicos: versao, aparelho/Android, etapa e trecho do
  log. Nada de conta, senha ou chat: campos fora da lista sao
  ignorados e mencoes sao neutralizadas.
- Rate limit por IP e tamanho maximo por campo/mensagem.
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
from collections import defaultdict, deque
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB = STATE / "apk_erros.db"

CANAL_ID = os.environ.get(
    "DISCORD_APK_CANAL_ID", "1587450720288903290")  # logs/staff
LIMITE_POR_HORA = int(os.environ.get("APK_ERROS_LIMITE_HORA", "200"))
_janela = defaultdict(deque)
_trava = threading.Lock()

_CAMPOS = {
    "versao": 60, "build": 20, "aparelho": 80, "android": 40,
    "abis": 80, "ram_gb": 20, "espaco_livre_gb": 20,
    "etapa": 120, "erro": 400, "log": 6000,
    # Opcionais, quando o app sabe o ticket do jogador: permitem
    # responder o passo conhecido direto no ticket. Sem dado pessoal.
    "protocolo": 40, "canal_id": 25,
}


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def _limpar(texto, limite):
    texto = str(texto or "")[:limite]
    texto = texto.replace("@everyone", "@\u200beveryone")
    texto = texto.replace("@here", "@\u200bhere")
    texto = re.sub(r"<@[!&]?\d+>", "@mencao", texto)
    texto = texto.replace("```", "`\u200b``")
    return texto.strip()


def _rate_limit(ip):
    agora = time.time()
    with _trava:
        fila = _janela[ip]
        while fila and fila[0] < agora - 3600:
            fila.popleft()
        if len(fila) >= LIMITE_POR_HORA:
            return False
        fila.append(agora)
        return True


def tratar(dados, ip):
    """Retorna (codigo_http, dict_resposta)."""
    if not isinstance(dados, dict):
        return 400, {"erro": "corpo invalido"}
    if not _rate_limit(str(ip or "?")):
        return 429, {"erro": "muitos relatorios, tente mais tarde"}
    campos = {k: _limpar(dados.get(k), lim) for k, lim in _CAMPOS.items()}
    if not campos["erro"] and not campos["log"]:
        return 400, {"erro": "relatorio vazio"}
    if not _token():
        return 503, {"erro": "bot nao configurado"}
    # Classificacao + agrupamento por aparelho/Android (autonomia.py).
    resumo = {"causa": "causa ainda nao conhecida pelas regras",
              "passo": "staff coleta aparelho, Android e versao",
              "conhecida": False, "padrao_repetido": False,
              "ultimas_24h": {}}
    try:
        import autonomia
        resumo = autonomia.registrar_erro_apk(campos)
    except Exception as exc:
        print(f"[apk-erros] classificacao falhou {type(exc).__name__}",
              flush=True)
    cont = resumo.get("ultimas_24h") or {}
    padrao = ("\n⚠️ **Padrao repetido nas ultimas 24h** — olhar "
              "compatibilidade deste aparelho/Android."
              if resumo.get("padrao_repetido") else "")
    cabecalho = (
        "🛠️ **Erro no APK Bless Brasil** (relato automatico)\n"
        f"Versao: {campos['versao'] or '?'} ({campos['build'] or '?'}) | "
        f"Aparelho: {campos['aparelho'] or '?'} | "
        f"Android: {campos['android'] or '?'} | "
        f"ABIs: {campos['abis'] or '?'} | "
        f"RAM: {campos['ram_gb'] or '?'} GB | "
        f"Livre: {campos['espaco_livre_gb'] or '?'} GB\n"
        f"Etapa: {campos['etapa'] or '?'}\n"
        f"Erro: {campos['erro'] or '(ver log)'}\n"
        f"🔎 **Causa provavel:** {resumo['causa']}\n"
        f"👉 **Acao recomendada:** {resumo['passo']}\n"
        f"📊 Ultimas 24h: mesmo aparelho "
        f"{cont.get('mesmo_aparelho', 1)}x · mesmo Android+causa "
        f"{cont.get('mesmo_android_e_causa', 1)}x · mesma causa "
        f"{cont.get('mesma_causa', 1)}x{padrao}")
    mensagens = [cabecalho]
    log = campos["log"]
    while log:
        parte, log = log[:1700], log[1700:]
        mensagens.append(f"```\n{parte}\n```")
    # Guarda no banco antes do Discord: se o bot falhar, o relatorio nao se perde.
    try:
        con = sqlite3.connect(DB)
        con.execute("CREATE TABLE IF NOT EXISTS erros (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " ts REAL, texto TEXT)")
        con.execute("INSERT INTO erros(ts,texto) VALUES(?,?)",
                    (time.time(), "\n".join(mensagens)[:8000]))
        con.commit()
        con.close()
    except Exception:
        pass
    try:
        for texto in mensagens[:5]:
            req = urllib.request.Request(
                f"https://discord.com/api/v10/channels/{CANAL_ID}/messages",
                data=json.dumps(
                    {"content": texto[:1990],
                     "allowed_mentions": {"parse": []}},
                    ensure_ascii=False).encode(),
                method="POST")
            req.add_header("Authorization", _token())
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "BlessBrasilAPKErros/1.0")
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
    except Exception as exc:
        print(f"[apk-erros] falha ao postar {type(exc).__name__}",
              flush=True)
        return 200, {"ok": True, "guardado": True,
                     "causa_provavel": resumo["causa"]}
    # Resposta no ticket do jogador, somente com passo ja conhecido e
    # canal numerico enviado pelo app. Falha aqui nao perde o registro.
    canal_ticket = campos.get("canal_id") or ""
    if resumo.get("conhecida") and canal_ticket.isdigit():
        try:
            req = urllib.request.Request(
                f"https://discord.com/api/v10/channels/"
                f"{canal_ticket}/messages",
                data=json.dumps(
                    {"content": (
                        "👑 **Patroa Bless Brasil** — recebi o erro "
                        "do seu APK automaticamente.\n"
                        f"🔎 Causa provavel: {resumo['causa']}.\n"
                        f"👉 Tenta assim: {resumo['passo']}.\n"
                        "Se continuar, manda print aqui que a staff "
                        "segue com voce.")[:1990],
                     "allowed_mentions": {"parse": []}},
                    ensure_ascii=False).encode(),
                method="POST")
            req.add_header("Authorization", _token())
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "BlessBrasilAPKErros/1.0")
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
        except Exception as exc:
            print(f"[apk-erros] resposta no ticket falhou "
                  f"{type(exc).__name__}", flush=True)
    return 200, {"ok": True, "causa_provavel": resumo["causa"]}


def listar(desde=0):
    try:
        con = sqlite3.connect(DB)
        con.execute("CREATE TABLE IF NOT EXISTS erros (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " ts REAL, texto TEXT)")
        rows = con.execute("SELECT id,ts,texto FROM erros WHERE id>? ORDER BY id LIMIT 50",
                           (desde,)).fetchall()
        con.close()
    except Exception:
        rows = []
    return {"erros": [{"id": r[0], "ts": r[1], "texto": r[2]} for r in rows]}
