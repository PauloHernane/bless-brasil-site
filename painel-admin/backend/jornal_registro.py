#!/usr/bin/env python3
"""Registro sequencial unico das edicoes do jornal Bless Brasil.

Cada informacao/atualizacao publicada recebe o proximo numero de
edicao (1, 2, 3...), compartilhado entre a Bless News (materias
BBR-NEWS) e o Jornal Bless Brasil (edicao diaria). As edicoes ja publicadas ficam semeadas aqui para a sequencia nunca
voltar ao numero 1 quando o banco do Render e recriado.
"""
import os
import sqlite3
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))

# Edicoes ja publicadas e registradas (arquivo publico:
# https://paulohernane.github.io/bless-brasil-site/jornal/).
EDICOES_SEMEADAS = [
    {
        "numero": 1,
        "protocolo": "BBR-NEWS-0001",
        "data": "2026-12-30",
        "titulo": "Servidor de Brasília já aparece na tela inicial "
                  "do Bless Brasil",
        "tipo": "bless-news",
        "url": "https://paulohernane.github.io/bless-brasil-site/"
               "jornal/bbr-news-0001.html",
        "discord_canal": "1587654161531539588",
        "discord_mensagem": "1587797266239070209",
    },
    {
        "numero": 2,
        "protocolo": None,
        "data": "2026-12-31",
        "titulo": "Cidade tranquila: edição de serviços e agenda do dia",
        "tipo": "jornal-diario",
        "url": "https://discord.com/channels/1585410202503741553/"
               "1586960826227494942/1588150057058836481",
        "discord_canal": "1586960826227494942",
        "discord_mensagem": "1588150057058836481",
    },
    {
        "numero": 3,
        "protocolo": "BBR-NEWS-0002",
        "data": "2026-12-31",
        "titulo": "Vagas abertas: streamers oficiais do Bless Brasil "
                  "Roleplay",
        "tipo": "bless-news",
        "url": "https://paulohernane.github.io/bless-brasil-site/"
               "jornal/bbr-news-0002.html",
        "discord_canal": "1587654161531539588",
        "discord_mensagem": "1588195195009106043",
    },
    {
        "numero": 4,
        "protocolo": None,
        "data": "2027-01-01",
        "titulo": "Cidade tranquila: edição de serviços e agenda do dia",
        "tipo": "jornal-diario",
        "url": "https://discord.com/channels/1585410202503741553/"
               "1586960826227494942/1588710733510742038",
        "discord_canal": "1586960826227494942",
        "discord_mensagem": "1588710733510742038",
    },
]
ULTIMA_EDICAO_SEMEADA = EDICOES_SEMEADAS[-1]["numero"]
ULTIMO_PROTOCOLO_SEMEADO = 2  # BBR-NEWS-0002


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS jornal_registro_edicoes(
        numero INTEGER PRIMARY KEY,
        protocolo TEXT UNIQUE,
        data TEXT NOT NULL,
        titulo TEXT NOT NULL,
        tipo TEXT NOT NULL,
        url TEXT,
        discord_canal TEXT,
        discord_mensagem TEXT,
        criado_em INTEGER NOT NULL)""")
    for edicao in EDICOES_SEMEADAS:
        con.execute(
            "INSERT OR IGNORE INTO jornal_registro_edicoes"
            "(numero,protocolo,data,titulo,tipo,url,discord_canal,"
            "discord_mensagem,criado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (edicao["numero"], edicao["protocolo"], edicao["data"],
             edicao["titulo"], edicao["tipo"], edicao["url"],
             edicao.get("discord_canal"),
             edicao.get("discord_mensagem"), int(time.time())))
        if edicao.get("discord_mensagem"):
            con.execute(
                "UPDATE jornal_registro_edicoes SET discord_canal=?, "
                "discord_mensagem=? WHERE numero=? AND "
                "(discord_mensagem IS NULL OR discord_mensagem='')",
                (edicao["discord_canal"], edicao["discord_mensagem"],
                 edicao["numero"]))
    return con


def listar():
    with db() as con:
        rows = con.execute(
            "SELECT * FROM jornal_registro_edicoes ORDER BY numero"
        ).fetchall()
    return [dict(r) for r in rows]


def ultima():
    edicoes = listar()
    return edicoes[-1] if edicoes else None


def registrar(titulo, tipo, data, protocolo=None, url=None, agora=None):
    """Reserva e registra a proxima edicao sequencial."""
    agora = int(agora or time.time())
    with db() as con:
        if protocolo:
            existente = con.execute(
                "SELECT * FROM jornal_registro_edicoes WHERE protocolo=?",
                (protocolo,)).fetchone()
            if existente:
                return dict(existente)
        if tipo == "jornal-diario":
            existente = con.execute(
                "SELECT * FROM jornal_registro_edicoes "
                "WHERE tipo=? AND data=?", (tipo, data)).fetchone()
            if existente:
                return dict(existente)
        numero = con.execute(
            "SELECT COALESCE(MAX(numero),0)+1 AS proxima "
            "FROM jornal_registro_edicoes").fetchone()["proxima"]
        numero = max(int(numero), ULTIMA_EDICAO_SEMEADA + 1)
        con.execute(
            "INSERT INTO jornal_registro_edicoes"
            "(numero,protocolo,data,titulo,tipo,url,criado_em) "
            "VALUES(?,?,?,?,?,?,?)",
            (numero, protocolo, data, titulo, tipo, url, agora))
        row = con.execute(
            "SELECT * FROM jornal_registro_edicoes WHERE numero=?",
            (numero,)).fetchone()
    return dict(row)


def marcar_discord(numero, canal, mensagem):
    with db() as con:
        con.execute(
            "UPDATE jornal_registro_edicoes SET discord_canal=?, "
            "discord_mensagem=? WHERE numero=?",
            (str(canal), str(mensagem), int(numero)))
