#!/usr/bin/env python3
"""Sessoes do painel vinculado/legado persistidas em SQLite.

Antes essas sessoes viviam so num dicionario em memoria no painel.py:
todo deploy/restart do Render criava um processo novo e deslogava
quem entrou pelo login vinculado (site/jogo) ou pelo login legado.

Agora a sessao vai para PAINEL_STATE_DIR/sessoes-painel.db (entra no
backup criptografado da persistencia.py como qualquer outro .db do
estado), guardando somente hash do token e hash do CSRF. Expiracao
de 8h e revogacao (logout) continuam valendo; o CSRF rotaciona a
cada /api/sessao, igual ao caminho admin_contas.
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = STATE / "sessoes-painel.db"
SESSAO_SEG = 8 * 3600

_trava = threading.Lock()


def _hash_valor(valor):
    return hashlib.sha256(str(valor).encode()).hexdigest()


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("""
    CREATE TABLE IF NOT EXISTS painel_sessoes(
        token_hash TEXT PRIMARY KEY,
        csrf_hash TEXT NOT NULL,
        dados_json TEXT NOT NULL DEFAULT '{}',
        criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL,
        ultimo_uso_em INTEGER,
        revogada_em INTEGER)""")
    return con


def criar(dados, duracao=SESSAO_SEG):
    """Cria a sessao e devolve (token, csrf, expira_em).

    `dados` e o que a rota precisa depois (usuario, nome, papel,
    permissoes, nick, conta_id, servidores...). Token e CSRF em
    texto puro nunca sao guardados: so os hashes.
    """
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    agora = int(time.time())
    expira = agora + int(duracao)
    limpos = {chave: valor for chave, valor in dict(dados or {}).items()
              if chave not in ("csrf", "_conta_token", "_conta_csrf",
                               "_sessao_token")}
    with _trava, _con() as con:
        con.execute(
            "INSERT INTO painel_sessoes(token_hash,csrf_hash,dados_json,"
            "criado_em,expira_em,ultimo_uso_em) VALUES(?,?,?,?,?,?)",
            (_hash_valor(token), _hash_valor(csrf),
             json.dumps(limpos, ensure_ascii=False), agora, expira, agora))
        con.commit()
    return token, csrf, expira


def autenticar(token, rotacionar_csrf=False):
    """Dict da sessao ou None. Nao expoe hashes.

    Com rotacionar_csrf=True gera um CSRF novo (hash atualizado no
    banco) e devolve o valor em texto para a rota entregar ao
    navegador, igual ao admin_contas.autenticar.
    """
    if not token:
        return None
    agora = int(time.time())
    with _trava, _con() as con:
        row = con.execute(
            "SELECT * FROM painel_sessoes WHERE token_hash=? "
            "AND revogada_em IS NULL AND expira_em>?",
            (_hash_valor(token), agora)).fetchone()
        if not row:
            return None
        csrf = None
        if rotacionar_csrf:
            csrf = secrets.token_urlsafe(24)
            con.execute(
                "UPDATE painel_sessoes SET csrf_hash=?,ultimo_uso_em=? "
                "WHERE token_hash=?",
                (_hash_valor(csrf), agora, row["token_hash"]))
        else:
            con.execute(
                "UPDATE painel_sessoes SET ultimo_uso_em=? "
                "WHERE token_hash=?", (agora, row["token_hash"]))
        con.commit()
        dados = json.loads(row["dados_json"] or "{}")
    dados.setdefault("papel", "fundador")
    dados.setdefault("permissoes", ["*"])
    dados.setdefault("nome", dados.get("usuario"))
    dados["csrf"] = csrf
    dados["expira"] = row["expira_em"]
    dados["painel_sessao"] = True
    return dados


def conferir_csrf(token, csrf):
    if not token or not csrf:
        return False
    with _trava, _con() as con:
        row = con.execute(
            "SELECT csrf_hash FROM painel_sessoes WHERE token_hash=? "
            "AND revogada_em IS NULL AND expira_em>?",
            (_hash_valor(token), int(time.time()))).fetchone()
    return bool(row) and hmac.compare_digest(_hash_valor(csrf),
                                              row["csrf_hash"])


def revogar(token):
    """Logout: marca a sessao como revogada (nao apaga a linha, para
    a mescla de restauracao nao ressuscitar sessao encerrada)."""
    if not token:
        return False
    with _trava, _con() as con:
        cur = con.execute(
            "UPDATE painel_sessoes SET revogada_em=? WHERE token_hash=? "
            "AND revogada_em IS NULL",
            (int(time.time()), _hash_valor(token)))
        con.commit()
        return cur.rowcount > 0
