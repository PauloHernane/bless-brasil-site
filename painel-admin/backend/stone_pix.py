#!/usr/bin/env python3
"""Cliente minimo da API Stone v5 (Pagar.me) para Pix dinamico.

Sem credencial em arquivo: a chave secreta vem somente da variavel
STONE_SECRET_KEY do host (Render). A integracao fica desligada ate
STONE_PIX_ATIVO=1, para nao trocar a loja manual sem teste real.
"""
import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request


class StoneErro(RuntimeError):
    pass


def ativo():
    return os.environ.get("STONE_PIX_ATIVO", "0") == "1"


def configurado():
    return bool(os.environ.get("STONE_SECRET_KEY", "").strip())


def ambiente():
    chave = os.environ.get("STONE_SECRET_KEY", "")
    return "teste" if chave.startswith("sk_test_") else "producao"


class StonePix:
    def __init__(self, secret_key=None, base_url=None, timeout=12, opener=None):
        self.secret_key = (secret_key if secret_key is not None
                           else os.environ.get("STONE_SECRET_KEY", "")).strip()
        self.base_url = (base_url or os.environ.get(
            "STONE_API_BASE", "https://api.stone.com.br/core/v5")).rstrip("/")
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen

    def _request(self, method, path, payload=None):
        if not self.secret_key:
            raise StoneErro("STONE_SECRET_KEY nao configurada no backend")
        body = None
        headers = {
            "Authorization": "Basic " + base64.b64encode(
                (self.secret_key + ":").encode()).decode(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "BlessBrasilLoja/1.0",
        }
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(self.base_url + path, data=body,
                                     headers=headers, method=method)
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            # Nao ecoar corpo/headers: pode conter dado da conta.
            raise StoneErro(f"Stone recusou a chamada (HTTP {exc.code})") from None
        except Exception as exc:
            raise StoneErro(f"Stone inacessivel ({type(exc).__name__})") from None
        try:
            return json.loads(raw or b"{}")
        except Exception:
            raise StoneErro("Stone respondeu em formato invalido") from None

    def criar_cobranca_pix(self, pedido_id, nick, produto, valor_centavos,
                           expira_em_segundos=3600):
        payload = {
            "code": pedido_id,
            "items": [{
                "amount": int(valor_centavos),
                "description": f"Bless Brasil - {produto['nome']}"[:256],
                "quantity": 1,
                "code": produto["id"],
            }],
            # Somente o nick do jogo; nao inventar e-mail/CPF do jogador.
            "customer": {"name": nick[:64]},
            "payments": [{
                "payment_method": "pix",
                "pix": {"expires_in": int(expira_em_segundos)},
            }],
            "metadata": {
                "pedido_bless": pedido_id,
                "nick": nick,
                "produto": produto["id"],
            },
        }
        order = self._request("POST", "/orders", payload)
        return resumir_pedido(order)

    def consultar_pedido(self, order_id):
        if not order_id:
            raise StoneErro("pedido Stone sem id")
        order = self._request(
            "GET", "/orders/" + urllib.parse.quote(str(order_id), safe=""))
        return resumir_pedido(order)


def resumir_pedido(order):
    charges = order.get("charges") or []
    charge = charges[0] if charges and isinstance(charges[0], dict) else {}
    tx = charge.get("last_transaction") or {}
    return {
        "order_id": order.get("id", ""),
        "code": order.get("code", ""),
        "status": order.get("status", ""),
        "amount": order.get("amount"),
        "paid_amount": order.get("paid_amount"),
        "charge_id": charge.get("id", ""),
        "charge_status": charge.get("status", ""),
        "charge_amount": charge.get("amount"),
        "charge_paid_amount": charge.get("paid_amount"),
        "payment_method": charge.get("payment_method", ""),
        "qr_code": tx.get("qr_code", ""),
        "qr_code_url": tx.get("qr_code_url", ""),
        "expires_at": tx.get("expires_at", ""),
    }


def pagamento_confirmado(resumo, pedido_id, valor_centavos):
    """Confere a consulta feita na Stone; webhook sozinho nunca libera."""
    if resumo.get("code") != pedido_id:
        return False
    if resumo.get("status") != "paid":
        return False
    if resumo.get("charge_status") not in ("paid", ""):
        return False
    valores = [resumo.get("paid_amount"), resumo.get("charge_paid_amount"),
               resumo.get("amount"), resumo.get("charge_amount")]
    return any(v == int(valor_centavos) for v in valores if isinstance(v, int))
