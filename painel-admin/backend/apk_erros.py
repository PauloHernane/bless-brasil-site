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
import threading
import time
import urllib.request
from collections import defaultdict, deque

CANAL_ID = os.environ.get(
    "DISCORD_APK_ERROS_CHANNEL_ID", "1586131476238569523")  # logs/staff
LIMITE_POR_HORA = int(os.environ.get("APK_ERROS_LIMITE_HORA", "10"))
_janela = defaultdict(deque)
_trava = threading.Lock()

_CAMPOS = {
    "versao": 60, "build": 20, "aparelho": 80, "android": 40,
    "abis": 80, "etapa": 120, "erro": 400, "log": 6000,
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
    cabecalho = (
        "🛠️ **Erro no APK Bless Brasil** (relato automatico)\n"
        f"Versao: {campos['versao'] or '?'} ({campos['build'] or '?'}) | "
        f"Aparelho: {campos['aparelho'] or '?'} | "
        f"Android: {campos['android'] or '?'} | "
        f"ABIs: {campos['abis'] or '?'}\n"
        f"Etapa: {campos['etapa'] or '?'}\n"
        f"Erro: {campos['erro'] or '(ver log)'}")
    mensagens = [cabecalho]
    log = campos["log"]
    while log:
        parte, log = log[:1700], log[1700:]
        mensagens.append(f"```\n{parte}\n```")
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
        return 502, {"erro": "falha ao registrar"}
    return 200, {"ok": True}
