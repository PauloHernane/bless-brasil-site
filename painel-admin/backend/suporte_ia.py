#!/usr/bin/env python3
"""Suporte IA anti-bug Bless Brasil: jogador bugado pede ajuda no APK.

POST /apk/suporte-ajuda {nick, servidor, tipo, descricao, item?,
registro_item?} -> protocolo copiavel BBR-AJUDA-XXXXXX, diagnostico
por regras e UMA acao segura da lista fechada enfileirada pro
gamemode executar (quem mexe no jogador e o gamemode, nao o painel):

  bugado  -> teleport_spawn     (tira do bug e volta pro spawn)
  preso   -> teleport_spawn     (preso em parede/objeto/interior)
  veiculo -> desbug_veiculo     (destrava/respawna o veiculo do nick)
  morto   -> reviver            (revive no hospital/spawn)
  item    -> devolver_item      (SO com item + registro_item: item
                                 registrado; sem registro vai pra
                                 analise da staff, nada e criado)

Anti-abuso: cooldown por nick OU IP (SUPORTE_IA_COOLDOWN_SEG, padrao
300s), descricao limitada e mencoes neutralizadas. Log no Discord
logs/staff (DISCORD_SUPORTE_IA_CHANNEL_ID, fallback
DISCORD_IA_LOG_CHANNEL_ID / 1586131476238569523). Gamemode busca a
fila e marca aplicada com o token compartilhado (ia_juiza.autorizar):
GET/POST /gamemode/suporte-acoes, POST /gamemode/suporte-acoes/aplicada.

Render free: disco efemero; o registro duravel e o embed no Discord.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import string
import time
import unicodedata
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
DB_PATH = Path(os.environ.get("SUPORTE_IA_DB", STATE / "suporte-ia.db"))
CANAL_LOGS_STAFF = "1586131476238569523"
PROTOCOLO_OK = re.compile(r"^BBR-AJUDA-[A-Z0-9]{6}$")
NICK_OK = re.compile(r"^[A-Za-z0-9_.]{3,24}$")

# tipo -> (acao segura, diagnostico base, orientacao ao jogador)
TIPOS = {
    "bugado": ("teleport_spawn",
               "personagem bugado (posicao/animacao travada)",
               "voce sera teleportado pro spawn; se repetir, grave "
               "um clipe e envie como prova"),
    "preso": ("teleport_spawn",
              "personagem preso em objeto/interior sem saida",
              "voce sera teleportado pro spawn"),
    "veiculo": ("desbug_veiculo",
                "veiculo travado/bugado",
                "seu veiculo sera destravado/respawnado perto de voce"),
    "morto": ("reviver",
              "morto sem reviver (tela travada)",
              "voce sera revivido no hospital/spawn"),
    "item": ("devolver_item",
             "item perdido por bug",
             "item registrado sera devolvido pelo gamemode"),
}
ALIASES = {
    "bug": "bugado", "travado": "bugado", "preso_objeto": "preso",
    "carro": "veiculo", "moto": "veiculo", "veiculo_bugado": "veiculo",
    "morte": "morto", "reviver": "morto", "item_perdido": "item",
    "perdi_item": "item",
}


class Cooldown(Exception):
    def __init__(self, retry_after):
        super().__init__("cooldown anti-abuso ativo")
        self.retry_after = int(retry_after)


def cooldown_seg():
    try:
        return max(0, int(os.environ.get("SUPORTE_IA_COOLDOWN_SEG", "300")))
    except ValueError:
        return 300


def _normalizar(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9_]+", "_", texto.lower()).strip("_")


def _limpar(texto, limite):
    texto = str(texto or "")[:limite]
    texto = texto.replace("@everyone", "@\u200beveryone")
    texto = texto.replace("@here", "@\u200bhere")
    texto = re.sub(r"<@[!&]?\d+>", "@mencao", texto)
    return texto.replace("```", "`\u200b``").strip()


def _hash_ip(ip):
    return hashlib.sha256(str(ip or "?").encode()).hexdigest()[:32]


def canal_logs():
    return (os.environ.get("DISCORD_SUPORTE_IA_CHANNEL_ID", "").strip()
            or os.environ.get("DISCORD_IA_LOG_CHANNEL_ID", "").strip()
            or CANAL_LOGS_STAFF)


def db():
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS ajudas(
        id INTEGER PRIMARY KEY AUTOINCREMENT, protocolo TEXT UNIQUE,
        nick TEXT, servidor TEXT, tipo TEXT, descricao TEXT,
        diagnostico TEXT, acao TEXT, item TEXT DEFAULT '',
        registro_item TEXT DEFAULT '',
        status TEXT DEFAULT 'PENDENTE', ip_hash TEXT,
        criado_em INTEGER, aplicada_em INTEGER, resultado TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS idx_ajudas_nick ON ajudas(nick, criado_em);
    CREATE INDEX IF NOT EXISTS idx_ajudas_ip ON ajudas(ip_hash, criado_em);
    """)
    return con


def _token_bot():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def _postar_embed(embed):
    if not _token_bot():
        return False
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{canal_logs()}/messages",
        data=json.dumps({"embeds": [embed],
                         "allowed_mentions": {"parse": []}},
                        ensure_ascii=False).encode(),
        method="POST")
    req.add_header("Authorization", _token_bot())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilSuporteIA/1.0")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        return True
    except Exception as exc:
        print(f"[suporte-ia] embed falhou {type(exc).__name__}", flush=True)
        return False


def _campo(nome, valor, inline=True):
    return {"name": nome, "value": str(valor or "(nao informado)")[:1000],
            "inline": inline}


def diagnosticar(tipo, descricao, item="", registro_item=""):
    """(acao|None, diagnostico, orientacao, status_inicial)."""
    acao, base, orientacao = TIPOS[tipo]
    texto = _normalizar(descricao)
    extra = ""
    if tipo == "bugado" and any(k in texto for k in
                                ("queda", "caindo", "mapa", "chao")):
        extra = " (possivel queda do mapa)"
    elif tipo == "veiculo" and any(k in texto for k in
                                   ("sumiu", "desapareceu")):
        extra = " (veiculo sumiu; respawn do veiculo do nick)"
    elif tipo == "morto" and "hospital" in texto:
        extra = " (travado no hospital)"
    if tipo == "item" and not (item and registro_item):
        # Sem registro nao se cria item do nada: staff confere.
        return (None, base + " sem registro comprovado",
                "abra ticket no Discord com o protocolo e a prova do "
                "item (print/registro); a staff confere antes de "
                "devolver qualquer item", "AGUARDANDO_STAFF")
    return acao, base + extra, orientacao, "PENDENTE"


def criar_ajuda(dados, ip="", postar=True):
    """Valida, aplica cooldown e enfileira a acao segura.

    Levanta ValueError (400) ou Cooldown (429, com retry_after).
    """
    if not isinstance(dados, dict):
        raise ValueError("corpo invalido")
    nick = str(dados.get("nick") or "").strip()
    if not NICK_OK.match(nick):
        raise ValueError("nick invalido")
    servidor = _normalizar(dados.get("servidor") or "brasilia")[:30] \
        or "brasilia"
    tipo = _normalizar(dados.get("tipo"))
    tipo = ALIASES.get(tipo, tipo)
    if tipo not in TIPOS:
        raise ValueError("tipo invalido; use bugado, preso, veiculo, "
                         "morto ou item")
    descricao = _limpar(dados.get("descricao"), 500)
    if len(descricao) < 5:
        raise ValueError("descricao muito curta (minimo 5 caracteres)")
    item = _limpar(dados.get("item"), 80)
    registro_item = _limpar(
        dados.get("registro_item") or dados.get("registro"), 80)
    acao, diagnostico, orientacao, status = diagnosticar(
        tipo, descricao, item, registro_item)
    agora = int(time.time())
    ip_hash = _hash_ip(ip)
    espera = cooldown_seg()
    with db() as con:
        if espera:
            ultimo = con.execute(
                "SELECT MAX(criado_em) AS t FROM ajudas WHERE "
                "nick=? COLLATE NOCASE OR ip_hash=?",
                (nick, ip_hash)).fetchone()["t"]
            if ultimo and agora - int(ultimo) < espera:
                raise Cooldown(espera - (agora - int(ultimo)))
        protocolo = None
        for _ in range(50):
            codigo = "".join(secrets.choice(
                string.ascii_uppercase + string.digits) for _ in range(6))
            candidato = f"BBR-AJUDA-{codigo}"
            if not con.execute(
                    "SELECT 1 FROM ajudas WHERE protocolo=?",
                    (candidato,)).fetchone():
                protocolo = candidato
                break
        if not protocolo:
            raise RuntimeError("falha ao gerar protocolo")
        con.execute(
            "INSERT INTO ajudas(protocolo,nick,servidor,tipo,descricao,"
            "diagnostico,acao,item,registro_item,status,ip_hash,criado_em)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (protocolo, nick, servidor, tipo, descricao, diagnostico,
             acao or "", item, registro_item, status, ip_hash, agora))
    discord_ok = False
    if postar:
        discord_ok = _postar_embed({
            "title": "🆘 Suporte IA anti-bug — ajuda pedida",
            "description": f"Protocolo (copie):\n```\n{protocolo}\n```",
            "color": 0x9B59B6,
            "fields": [
                _campo("👤 Nick", nick),
                _campo("🌆 Servidor", servidor),
                _campo("🏷️ Tipo", tipo),
                _campo("📝 Descrição", descricao, False),
                _campo("🔎 Diagnóstico IA", diagnostico, False),
                _campo("🛠️ Ação enfileirada",
                       acao or "nenhuma (aguardando staff)", False),
                _campo("📌 Status", status, False)],
            "footer": {"text": "Bless Brasil · suporte IA anti-bug "
                               "(logs/staff)"}})
    return {
        "ok": True, "protocolo": protocolo, "nick": nick,
        "servidor": servidor, "tipo": tipo, "diagnostico": diagnostico,
        "acao": acao, "status": status, "orientacao": orientacao,
        "discord_registrado": discord_ok,
        "mensagem": (f"Protocolo {protocolo}: {orientacao}. Guarde o "
                     "protocolo; se nao resolver, abra ticket no "
                     "Discord citando ele."),
    }


def consultar(protocolo):
    protocolo = str(protocolo or "").strip().upper()
    if not PROTOCOLO_OK.match(protocolo):
        return None
    with db() as con:
        r = con.execute("SELECT * FROM ajudas WHERE protocolo=?",
                        (protocolo,)).fetchone()
    if not r:
        return None
    return {"protocolo": r["protocolo"], "nick": r["nick"],
            "servidor": r["servidor"], "tipo": r["tipo"],
            "diagnostico": r["diagnostico"], "acao": r["acao"] or None,
            "status": r["status"], "criado_em": r["criado_em"],
            "aplicada_em": r["aplicada_em"]}


def acoes_pendentes(nick=None, servidor=None):
    sql = "SELECT * FROM ajudas WHERE status='PENDENTE'"
    args = []
    if nick:
        sql += " AND nick=? COLLATE NOCASE"
        args.append(str(nick))
    if servidor:
        sql += " AND servidor=?"
        args.append(_normalizar(servidor))
    sql += " ORDER BY id LIMIT 100"
    with db() as con:
        rows = con.execute(sql, args).fetchall()
    return [{"id": r["id"], "protocolo": r["protocolo"], "nick": r["nick"],
             "servidor": r["servidor"], "tipo": r["tipo"],
             "acao": r["acao"], "item": r["item"],
             "registro_item": r["registro_item"],
             "diagnostico": r["diagnostico"], "criado_em": r["criado_em"]}
            for r in rows]


def marcar_aplicada(identificador, resultado="", sucesso=True):
    """Gamemode confirma a execucao. False se nao estava pendente."""
    status = "APLICADA" if sucesso else "FALHOU"
    with db() as con:
        if str(identificador).isdigit():
            linha = con.execute(
                "SELECT * FROM ajudas WHERE id=? AND status='PENDENTE'",
                (int(identificador),)).fetchone()
        else:
            linha = con.execute(
                "SELECT * FROM ajudas WHERE protocolo=? AND "
                "status='PENDENTE'",
                (str(identificador).strip().upper(),)).fetchone()
        if not linha:
            return False
        con.execute(
            "UPDATE ajudas SET status=?,aplicada_em=?,resultado=? "
            "WHERE id=? AND status='PENDENTE'",
            (status, int(time.time()), _limpar(resultado, 300),
             linha["id"]))
    return True
