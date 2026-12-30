#!/usr/bin/env python3
"""Doacoes Bless Brasil: registro confirmado pela staff + anuncio.

Fluxo (escolha do Paulo): o jogador manda o comprovante em ticket;
a staff confere o recebimento e registra com /doacao-registrar
(fica PENDENTE, nada e anunciado); so depois de confirmar o
recebimento com /doacao-confirmar o bot anuncia no canal de
doacoes. Comprovante sozinho nunca anuncia.

Privacidade: guarda somente nick, valor, data e se e anonima.
Nunca CPF, nome real, dados bancarios ou o comprovante. Anonima
anuncia como "Um cidadao anonimo" e entra no ranking sem nick.

Meta configuravel: /doacao-meta (staff) ou variavel
DOACOES_META_REAIS. Meta atual definida pelo Paulo: R$ 100 para
o novo servidor maior.
"""
import json
import os
import re
import secrets
import sqlite3
import string
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("DOACOES_DB_PATH", STATE / "doacoes.db"))
CANAL_ID = os.environ.get(
    "DISCORD_DOACOES_CHANNEL_ID", "1587644714180550696")  # 💜・doações
_trava = threading.Lock()


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS doacoes ("
        "codigo TEXT PRIMARY KEY, nick TEXT NOT NULL,"
        "valor_centavos INTEGER NOT NULL, anonima INTEGER NOT NULL DEFAULT 0,"
        "status TEXT NOT NULL DEFAULT 'pendente',"
        "registrada_por TEXT, confirmada_por TEXT,"
        "criado_em INTEGER NOT NULL, confirmado_em INTEGER,"
        "anuncio_id TEXT)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS doacoes_config ("
        "chave TEXT PRIMARY KEY, valor TEXT)")
    return con


def _limpar_nick(nick):
    texto = str(nick or "").strip()[:40]
    texto = texto.replace("@everyone", "@\u200beveryone")
    texto = texto.replace("@here", "@\u200bhere")
    texto = re.sub(r"<@[!&]?\d+>", "@mencao", texto)
    texto = re.sub(r"<#\d+>", "#canal", texto)
    return texto.replace("`", "'").strip()


def formatar_reais(centavos):
    reais, cent = divmod(int(centavos), 100)
    inteiro = f"{reais:,}".replace(",", ".")
    return f"R$ {inteiro},{cent:02d}"


def meta_centavos():
    with _trava, _con() as con:
        linha = con.execute(
            "SELECT valor FROM doacoes_config WHERE chave='meta_centavos'"
        ).fetchone()
    if linha:
        return int(linha["valor"])
    try:
        return int(round(float(os.environ.get(
            "DOACOES_META_REAIS", "100").replace(",", ".")) * 100))
    except ValueError:
        return 0


def definir_meta(valor_reais):
    centavos = int(round(float(valor_reais) * 100))
    if centavos < 0:
        raise ValueError("meta nao pode ser negativa")
    with _trava, _con() as con:
        con.execute(
            "INSERT INTO doacoes_config(chave, valor) VALUES('meta_centavos',?)"
            " ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
            (str(centavos),))
    return centavos


def registrar(nick, valor_reais, anonima, registrada_por):
    """Registra como PENDENTE. Nada e anunciado aqui."""
    nick = _limpar_nick(nick)
    if not nick:
        raise ValueError("informe o nick do doador")
    try:
        centavos = int(round(float(str(valor_reais).replace(",", ".")) * 100))
    except (TypeError, ValueError):
        raise ValueError("valor invalido")
    if centavos <= 0 or centavos > 100_000_00:
        raise ValueError("valor fora do intervalo aceito")
    alfabeto = string.ascii_uppercase + string.digits
    with _trava, _con() as con:
        for _ in range(50):
            codigo = "BBR-DOA-" + "".join(
                secrets.choice(alfabeto) for _ in range(6))
            existe = con.execute(
                "SELECT 1 FROM doacoes WHERE codigo=?", (codigo,)).fetchone()
            if not existe:
                break
        con.execute(
            "INSERT INTO doacoes(codigo,nick,valor_centavos,anonima,status,"
            "registrada_por,criado_em) VALUES(?,?,?,?, 'pendente',?,?)",
            (codigo, nick, centavos, 1 if anonima else 0,
             str(registrada_por or "")[:80], int(time.time())))
    return {"codigo": codigo, "nick": nick, "valor_centavos": centavos,
            "anonima": bool(anonima), "status": "pendente"}


def _resumo(con):
    total = con.execute(
        "SELECT COALESCE(SUM(valor_centavos),0) t, COUNT(*) n FROM doacoes"
        " WHERE status='confirmada'").fetchone()
    ranking = con.execute(
        "SELECT CASE WHEN anonima THEN 'Anonimo' ELSE nick END nome,"
        " SUM(valor_centavos) soma FROM doacoes WHERE status='confirmada'"
        " GROUP BY nome ORDER BY soma DESC LIMIT 10").fetchall()
    return total["t"], total["n"], ranking


def texto_total_ranking():
    with _trava, _con() as con:
        total, n, ranking = _resumo(con)
    meta = meta_centavos()
    linhas = [f"💜 **Total arrecadado: {formatar_reais(total)}**"
              f" em {n} doacao(oes) confirmada(s)."]
    if meta > 0:
        pct = min(100.0, total * 100.0 / meta)
        cheio = int(pct // 10)
        linhas.append(
            f"🎯 Meta: {formatar_reais(meta)} para o novo servidor "
            f"maior — {formatar_reais(total)}/{formatar_reais(meta)} "
            f"({pct:.1f}%) [{'█' * cheio}{'░' * (10 - cheio)}]")
    else:
        linhas.append("🎯 Meta ainda nao definida pela administracao.")
    if ranking:
        medalhas = ["🥇", "🥈", "🥉"]
        linhas.append("🏆 **Ranking de contribuidores:**")
        for i, r in enumerate(ranking):
            marca = medalhas[i] if i < 3 else f"{i + 1}."
            linhas.append(f"{marca} {r['nome']} — {formatar_reais(r['soma'])}")
    return "\n".join(linhas)


def _postar(texto, canal_id=None):
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{canal_id or CANAL_ID}/messages",
        data=json.dumps(
            {"content": texto[:1990], "allowed_mentions": {"parse": []}},
            ensure_ascii=False).encode(),
        method="POST")
    req.add_header("Authorization", _token())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilDoacoes/1.0")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def confirmar(codigo, confirmada_por, anunciar=True):
    """Confirma recebimento e anuncia. Idempotente: confirmar de novo
    nao anuncia duas vezes."""
    codigo = str(codigo or "").strip().upper()
    with _trava, _con() as con:
        linha = con.execute(
            "SELECT * FROM doacoes WHERE codigo=?", (codigo,)).fetchone()
        if not linha:
            raise ValueError("codigo de doacao nao encontrado")
        if linha["status"] == "confirmada":
            return {"codigo": codigo, "ja_confirmada": True,
                    "anunciada": bool(linha["anuncio_id"])}
        con.execute(
            "UPDATE doacoes SET status='confirmada', confirmada_por=?,"
            " confirmado_em=? WHERE codigo=?",
            (str(confirmada_por or "")[:80], int(time.time()), codigo))
        doacao = dict(linha)
    nome = "Um cidadao anonimo" if doacao["anonima"] else doacao["nick"]
    data = datetime.fromtimestamp(
        doacao["criado_em"], timezone.utc).strftime("%d/%m/%Y")
    texto = (
        f"💜 **{nome} contribuiu com a cidade com o valor de "
        f"{formatar_reais(doacao['valor_centavos'])} para o crescimento "
        f"do projeto!**\n"
        f"📅 {data} · 🧾 {codigo}\n\n"
        + texto_total_ranking()
        + "\n\nObrigado por fortalecer o Bless Brasil! 🏙️")
    anuncio_id = None
    if anunciar:
        if not _token():
            raise RuntimeError("bot nao configurado para anunciar")
        mensagem = _postar(texto)
        anuncio_id = mensagem.get("id") if isinstance(mensagem, dict) else None
        with _trava, _con() as con:
            con.execute("UPDATE doacoes SET anuncio_id=? WHERE codigo=?",
                        (anuncio_id, codigo))
    diamantes_info = None
    try:
        import diamantes
        diamantes_info = diamantes.creditar_doacao(
            doacao["nick"], doacao["valor_centavos"], codigo)
    except Exception:
        diamantes_info = None
    return {"codigo": codigo, "ja_confirmada": False,
            "anunciada": bool(anuncio_id), "texto": texto,
            "diamantes": diamantes_info}
