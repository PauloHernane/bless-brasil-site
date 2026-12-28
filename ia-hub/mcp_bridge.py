#!/usr/bin/env python3
"""Ponte MCP stdio -> Bless Brasil IA Hub HTTPS.

Uso por outra IA: configure BLESS_IA_HUB_TOKEN no ambiente secreto dela.
Nunca cole o token neste arquivo, no GitHub ou no chat.
"""
import json
import os
import sys
import urllib.request

BASE = os.environ.get(
    "BLESS_IA_HUB_URL",
    "https://bless-brasil-painel-admin.onrender.com").rstrip("/")
TOKEN = os.environ.get("BLESS_IA_HUB_TOKEN", "")


def chamar(payload):
    req = urllib.request.Request(
        BASE + "/ia/mcp",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + TOKEN,
                 "User-Agent": "BlessBrasil-MCP-Bridge/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def main():
    if not TOKEN:
        print("Falta BLESS_IA_HUB_TOKEN no ambiente secreto da IA.",
              file=sys.stderr)
        return 2
    for linha in sys.stdin:
        linha = linha.strip()
        if not linha:
            continue
        try:
            payload = json.loads(linha)
            resultado = chamar(payload)
        except Exception as exc:
            resultado = {"jsonrpc": "2.0", "id": None, "error": {
                "code": -32000, "message": f"hub indisponivel: {type(exc).__name__}"}}
        sys.stdout.write(json.dumps(resultado, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
