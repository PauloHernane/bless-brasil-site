#!/usr/bin/env python3
"""IA juiza Bless Brasil: prova/evento -> processo -> veredito -> sentenca.

Fluxo (ver painel-admin/docs/ia-juiza.md):
1. Duas fontes, e so elas (sem vigilancia oculta): prova autorizada do
   APK (POST /apk/prova -> abrir_processo()) ou evento explicito do
   gamemode (POST /gamemode/evento-crime, autenticado com token ->
   abrir_processo_evento()). Gera numero copiavel BBR-PROC-<ano>-XXXXXX,
   grava no SQLite do cartorio e posta embed no canal de julgamentos
   (cartorio_config.json canais.julgamentos; env
   DISCORD_JULGAMENTOS_CHANNEL_ID sobrescreve; fallback logs/staff).
2. A IA por regras apenas SUGERE crime/pena/multa conforme LEIS abaixo.
   Por padrao NAO pune sozinha: status AGUARDANDO_STAFF ate um staff
   registrar o veredito. So sentencia automatico se IA_JUIZA_AUTO=1
   (regra aprovada pelo dono) E a lei for CLARA/aprovada
   (LEIS_CLARAS_PADRAO / IA_JUIZA_LEIS_CLARAS). Lei ambigua (ofensa,
   anti-RP generico, homicidio sem contexto) nunca sentencia sozinha.
   Evento do gamemode so entra no automatico com codigo de lei
   explicito (tipo_crime/lei); descricao solta vira sugestao p/ staff.
3. Staff registra veredito em POST /staff/processo/veredito (token).
   Culpado -> entra na fila de sentencas pendentes.
4. Gamemode consulta GET /gamemode/sentencas (token compartilhado:
   IA_JUIZA_TOKEN, ou o ja existente BLESS_IA_HUB_TOKEN) e marca
   aplicada em POST /gamemode/sentencas/aplicada. Quem prende e o
   gamemode; sem ele colado (docs/gamemode-ia-juiza.pwn) nada prende.
5. GET /processo/<numero> e publico e sem dados sensiveis (sem quem
   enviou/testemunhas/descricao), pro app/jogador acompanhar.
6. Defesa/apelo: acusado registra em POST /apk/processo/apelo
   {processo, nick, defesa, ticket} (um apelo por processo; continua
   no ticket do Discord). Staff decide em
   POST /staff/processo/apelo/decisao (reverter|manter) ou reverte
   direto em POST /staff/processo/reverter: sentenca pendente e
   cancelada; ja aplicada entra na fila de reversao do gamemode
   (GET /gamemode/reversoes, POST /gamemode/reversoes/aplicada) pra
   soltar o jogador e devolver a multa.

ATENCAO Render free: disco efemero; o SQLite some em deploy/restart.
O registro duravel e o embed no Discord com o numero do processo.
"""
import hmac
import json
import os
import re
import secrets
import sqlite3
import string
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
DB_PATH = Path(os.environ.get("CARTORIO_DB", STATE / "cartorio-justica.db"))
BR = timezone(timedelta(hours=-3))
CANAL_LOGS_STAFF = "1586131476238569523"
NUMERO_OK = re.compile(r"^BBR-PROC-\d{4}-[A-Z0-9]{6}$")

# Leis conhecidas (sugestao): palavra-chave -> (crime, pena_min, multa).
# Sobrescreva com IA_JUIZA_LEIS_JSON='{"chave":["Crime",30,10000]}'.
LEIS_PADRAO = {
    "rdm": ("RDM (matar sem motivo RP)", 45, 5000),
    "matou sem motivo": ("RDM (matar sem motivo RP)", 45, 5000),
    "homicidio": ("Homicidio", 45, 5000),
    "assalto": ("Assalto", 30, 3000),
    "roubou": ("Roubo", 30, 3000),
    "furto": ("Furto", 15, 1000),
    "anti-rp": ("Anti-RP", 20, 1500),
    "anti rp": ("Anti-RP", 20, 1500),
    "vdm": ("VDM (atropelar de proposito)", 30, 2500),
    "atropelou": ("VDM (atropelar de proposito)", 30, 2500),
    "cheat": ("Uso de cheat/hack", 180, 10000),
    "hack": ("Uso de cheat/hack", 180, 10000),
    "bug abuse": ("Abuso de bug", 60, 5000),
    "ofensa": ("Ofensa/xingamento", 10, 500),
    "xingou": ("Ofensa/xingamento", 10, 500),
}


# Leis claras/aprovadas p/ sentenca automatica (IA_JUIZA_AUTO=1):
# conduta objetiva, sem juizo de contexto. Fora daqui (ofensa, anti-RP
# generico, homicidio solto) a IA so sugere e a staff decide.
# Sobrescreva com IA_JUIZA_LEIS_CLARAS="rdm,vdm,assalto".
LEIS_CLARAS_PADRAO = {
    "rdm", "matou sem motivo", "assalto", "roubou", "furto", "vdm",
    "atropelou", "cheat", "hack", "bug abuse",
}
# Codigos explicitos que o gamemode pode mandar em tipo_crime/lei
# (aliases -> chave da lei). Codigo fora daqui nao sentencia sozinho.
CODIGOS_GAMEMODE = {
    "rdm": "rdm", "vdm": "vdm", "assalto": "assalto", "roubo": "roubou",
    "furto": "furto", "cheat": "cheat", "hack": "hack",
    "bug_abuse": "bug abuse", "abuso_bug": "bug abuse",
    "homicidio": "homicidio", "anti_rp": "anti-rp", "antirp": "anti-rp",
    "ofensa": "ofensa",
}
NICK_OK = re.compile(r"^[A-Za-z0-9_.]{3,24}$")


def leis():
    bruto = os.environ.get("IA_JUIZA_LEIS_JSON", "")
    if bruto:
        try:
            dados = json.loads(bruto)
            return {str(k).lower(): (str(v[0]), int(v[1]), int(v[2]))
                    for k, v in dados.items()}
        except Exception:
            pass
    return LEIS_PADRAO


def leis_claras():
    bruto = os.environ.get("IA_JUIZA_LEIS_CLARAS", "").strip()
    if bruto:
        return {c.strip().lower() for c in bruto.split(",") if c.strip()}
    return LEIS_CLARAS_PADRAO


def lei_clara(chave):
    return bool(chave) and str(chave).lower() in leis_claras() \
        and str(chave).lower() in leis()


def auto_ativo():
    return os.environ.get("IA_JUIZA_AUTO", "0") == "1"


def canal_julgamentos():
    env = os.environ.get("DISCORD_JULGAMENTOS_CHANNEL_ID", "").strip()
    if env:
        return env
    try:
        config = json.loads((BASE / "cartorio_config.json")
                            .read_text(encoding="utf-8"))
        return str(config.get("canais", {}).get("julgamentos")
                   or CANAL_LOGS_STAFF)
    except Exception:
        return CANAL_LOGS_STAFF


def db():
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS processos_prova(
        numero TEXT PRIMARY KEY, protocolo_prova TEXT UNIQUE,
        quem_enviou TEXT, acusado TEXT, vitima TEXT, testemunhas TEXT,
        descricao TEXT, versao TEXT, arquivo TEXT,
        discord_mensagem_id TEXT, sugestao_crime TEXT DEFAULT '',
        sugestao_pena_min INTEGER DEFAULT 0,
        sugestao_multa INTEGER DEFAULT 0,
        status TEXT DEFAULT 'AGUARDANDO_STAFF',
        veredito TEXT DEFAULT '', crime TEXT DEFAULT '',
        pena_min INTEGER DEFAULT 0, multa INTEGER DEFAULT 0,
        juiz TEXT DEFAULT '', criado_em INTEGER, decidido_em INTEGER);
    CREATE TABLE IF NOT EXISTS sentencas(
        id INTEGER PRIMARY KEY AUTOINCREMENT, numero TEXT UNIQUE,
        nick TEXT, crime TEXT, pena_min INTEGER, multa INTEGER,
        status TEXT DEFAULT 'PENDENTE', criado_em INTEGER,
        aplicada_em INTEGER);
    """)
    # Migracao leve (bancos ja criados em producao/teste).
    colunas = {r[1] for r in con.execute(
        "PRAGMA table_info(processos_prova)")}
    for nome, tipo in (
            ("origem", "TEXT DEFAULT 'prova'"), ("lei_chave", "TEXT DEFAULT ''"),
            ("defesa", "TEXT DEFAULT ''"),
            ("apelo_status", "TEXT DEFAULT ''"),
            ("apelo_ticket", "TEXT DEFAULT ''"),
            ("apelo_em", "INTEGER"),
            ("revertido_por", "TEXT DEFAULT ''"),
            ("revertido_motivo", "TEXT DEFAULT ''"),
            ("revertido_em", "INTEGER")):
        if nome not in colunas:
            con.execute(
                f"ALTER TABLE processos_prova ADD COLUMN {nome} {tipo}")
    colunas_s = {r[1] for r in con.execute("PRAGMA table_info(sentencas)")}
    if "revertida_em" not in colunas_s:
        con.execute(
            "ALTER TABLE sentencas ADD COLUMN revertida_em INTEGER")
    con.commit()
    return con


def sugerir(descricao, lei_chave=None):
    tabela = leis()
    chave = str(lei_chave or "").strip().lower()
    chave = CODIGOS_GAMEMODE.get(chave, chave)
    if chave and chave in tabela:
        crime, pena, multa = tabela[chave]
        return {"crime": crime, "pena_min": pena, "multa": multa,
                "regra": chave, "clara": lei_clara(chave),
                "explicita": True}
    texto = str(descricao or "").lower()
    for chave, (crime, pena, multa) in tabela.items():
        if chave in texto:
            return {"crime": crime, "pena_min": pena, "multa": multa,
                    "regra": chave, "clara": lei_clara(chave),
                    "explicita": False}
    return None


def _limpar_texto(texto, limite):
    texto = str(texto or "")[:limite]
    texto = texto.replace("@everyone", "@\u200beveryone")
    texto = texto.replace("@here", "@\u200bhere")
    texto = re.sub(r"<@[!&]?\d+>", "@mencao", texto)
    return texto.replace("```", "`\u200b``").strip()


def _novo_numero(con):
    ano = datetime.now(BR).year
    alfabeto = string.ascii_uppercase + string.digits
    for _ in range(50):
        codigo = "".join(secrets.choice(alfabeto) for _ in range(6))
        numero = f"BBR-PROC-{ano}-{codigo}"
        if not con.execute("SELECT 1 FROM processos_prova WHERE numero=?",
                           (numero,)).fetchone():
            return numero
    return None


def _token_bot():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def _postar_embed(embed):
    """Posta no canal de julgamentos; retorna id da mensagem ou None."""
    if not _token_bot():
        return None
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{canal_julgamentos()}"
        "/messages",
        data=json.dumps({"embeds": [embed],
                         "allowed_mentions": {"parse": []}},
                        ensure_ascii=False).encode(),
        method="POST")
    req.add_header("Authorization", _token_bot())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilIAJuiza/1.0")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}").get("id")
    except Exception as exc:
        print(f"[ia-juiza] embed falhou {type(exc).__name__}", flush=True)
        return None


def _campo(nome, valor, inline=True):
    return {"name": nome, "value": str(valor or "(nao informado)")[:1000],
            "inline": inline}


def abrir_processo(protocolo_prova, campos, arquivo="",
                   discord_mensagem_id=None, postar=True,
                   origem="prova", lei_chave=None):
    """Cria o processo ligado a prova/evento. Retorna dict do processo.

    origem: 'prova' (clipe autorizado do APK) ou 'gamemode' (evento
    explicito autenticado). Sentenca automatica so com IA_JUIZA_AUTO=1
    E lei clara; evento do gamemode ainda exige codigo de lei
    explicito (descricao solta nunca pune sozinha).
    """
    origem = "gamemode" if origem == "gamemode" else "prova"
    sugestao = sugerir(campos.get("descricao"), lei_chave)
    agora = int(time.time())
    with db() as con:
        existente = con.execute(
            "SELECT numero FROM processos_prova WHERE protocolo_prova=?",
            (protocolo_prova,)).fetchone()
        if existente:
            ja = consultar(existente["numero"], publico=False)
            ja["automatico"] = False
            ja["duplicado"] = True
            return ja
        numero = _novo_numero(con)
        if not numero:
            raise RuntimeError("falha ao gerar numero de processo")
        con.execute(
            "INSERT INTO processos_prova(numero,protocolo_prova,"
            "quem_enviou,acusado,vitima,testemunhas,descricao,versao,"
            "arquivo,discord_mensagem_id,sugestao_crime,"
            "sugestao_pena_min,sugestao_multa,criado_em,origem,lei_chave) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (numero, protocolo_prova, campos.get("quem_enviou", ""),
             campos.get("acusado", ""), campos.get("vitima", ""),
             campos.get("testemunhas", ""), campos.get("descricao", ""),
             campos.get("versao", ""), arquivo,
             str(discord_mensagem_id or ""),
             sugestao["crime"] if sugestao else "",
             sugestao["pena_min"] if sugestao else 0,
             sugestao["multa"] if sugestao else 0, agora, origem,
             sugestao["regra"] if sugestao else ""))
    if postar:
        sug = (f"{sugestao['crime']} — {sugestao['pena_min']} min · "
               f"multa R${sugestao['multa']} (regra: {sugestao['regra']})"
               if sugestao else "sem regra conhecida; staff decide")
        _postar_embed({
            "title": "⚖️ Processo aberto — IA juíza",
            "description": (f"Número do processo (copie):\n"
                            f"```\n{numero}\n```\n"
                            f"Prova: **{protocolo_prova}** (vídeo no canal "
                            "de logs/staff)"),
            "color": 0xF1C40F,
            "fields": [
                _campo("🎯 Acusado", campos.get("acusado")),
                _campo("🩸 Vítima", campos.get("vitima")),
                _campo("👤 Quem enviou", campos.get("quem_enviou")),
                _campo("👀 Testemunhas", campos.get("testemunhas")),
                _campo("📝 Descrição", campos.get("descricao"), False),
                _campo("🤖 Sugestão da IA (não é sentença)", sug, False),
                _campo("📌 Status",
                       "AGUARDANDO_STAFF — staff registra o veredito em "
                       "POST /staff/processo/veredito", False)],
            "footer": {"text": "Bless Brasil · IA juíza (sugere; "
                               "quem decide é a staff)"}})
    processo = consultar(numero, publico=False)
    automatico = bool(
        auto_ativo() and sugestao and sugestao.get("clara")
        and (origem == "prova" or sugestao.get("explicita")))
    if automatico:
        # IA_JUIZA_AUTO=1 + lei clara aprovada: sentencia e enfileira
        # prisao/multa pro gamemode. Fora disso, staff decide.
        processo = registrar_veredito(
            numero, "culpado", sugestao["crime"], sugestao["pena_min"],
            sugestao["multa"], juiz="IA juiza (auto)", postar=postar)
    processo["automatico"] = automatico
    processo["lei_clara"] = bool(sugestao and sugestao.get("clara"))
    return processo


def abrir_processo_evento(dados, postar=True):
    """Evento de crime do gamemode (ja autenticado na rota).

    dados: {acusado|nick, vitima, tipo_crime|lei|codigo, descricao,
    testemunhas, servidor, evento_id}. evento_id repetido devolve o
    processo ja aberto (idempotente, retry do gamemode nao duplica).
    Sem codigo de lei explicito o processo abre como sugestao p/ staff
    e nunca sentencia sozinho, mesmo com IA_JUIZA_AUTO=1.
    """
    if not isinstance(dados, dict):
        raise ValueError("corpo invalido")
    acusado = str(dados.get("acusado") or dados.get("nick") or "").strip()
    if not NICK_OK.match(acusado):
        raise ValueError("acusado/nick invalido")
    codigo = str(dados.get("tipo_crime") or dados.get("lei")
                 or dados.get("codigo") or "").strip().lower()
    descricao = _limpar_texto(dados.get("descricao"), 1000)
    if not codigo and not descricao:
        raise ValueError("informe tipo_crime (lei) ou descricao do evento")
    evento_id = re.sub(r"[^A-Za-z0-9_-]", "",
                       str(dados.get("evento_id") or ""))[:40]
    protocolo = (f"BBR-EVT-{evento_id}" if evento_id else
                 "BBR-EVT-" + "".join(secrets.choice(
                     string.ascii_uppercase + string.digits)
                     for _ in range(6)))
    campos = {
        "quem_enviou": "gamemode"
                       + (f" ({_limpar_texto(dados.get('servidor'), 30)})"
                          if dados.get("servidor") else ""),
        "acusado": acusado,
        "vitima": _limpar_texto(dados.get("vitima"), 60),
        "testemunhas": _limpar_texto(dados.get("testemunhas"), 300),
        "descricao": descricao or f"Evento do gamemode: {codigo}",
        "versao": _limpar_texto(dados.get("versao"), 30),
    }
    return abrir_processo(protocolo, campos, postar=postar,
                          origem="gamemode", lei_chave=codigo or None)


def registrar_veredito(numero, decisao, crime="", pena_min=0, multa=0,
                       juiz="", postar=True):
    numero = str(numero or "").strip().upper()
    decisao = str(decisao or "").strip().lower()
    if decisao not in ("culpado", "inocente"):
        raise ValueError("decisao deve ser culpado ou inocente")
    pena_min = max(0, min(int(pena_min or 0), 10080))
    multa = max(0, min(int(multa or 0), 10_000_000))
    with db() as con:
        p = con.execute("SELECT * FROM processos_prova WHERE numero=?",
                        (numero,)).fetchone()
        if not p:
            raise ValueError("processo nao encontrado")
        if p["veredito"]:
            raise ValueError(f"processo ja decidido: {p['veredito']}")
        if decisao == "culpado":
            crime = str(crime or p["sugestao_crime"] or "Crime").strip()[:200]
            if not pena_min:
                pena_min = int(p["sugestao_pena_min"] or 0)
            if not multa:
                multa = int(p["sugestao_multa"] or 0)
            status = "CONDENADO"
        else:
            crime, pena_min, multa, status = "", 0, 0, "ABSOLVIDO"
        agora = int(time.time())
        con.execute(
            "UPDATE processos_prova SET veredito=?,crime=?,pena_min=?,"
            "multa=?,juiz=?,status=?,decidido_em=? WHERE numero=?",
            (decisao, crime, pena_min, multa, str(juiz or "staff")[:80],
             status, agora, numero))
        if decisao == "culpado":
            con.execute(
                "INSERT OR IGNORE INTO sentencas(numero,nick,crime,"
                "pena_min,multa,criado_em) VALUES(?,?,?,?,?,?)",
                (numero, p["acusado"], crime, pena_min, multa, agora))
    if postar:
        _postar_embed({
            "title": ("🔒 Sentença — culpado" if decisao == "culpado"
                      else "🕊️ Veredito — inocente"),
            "description": f"Processo:\n```\n{numero}\n```",
            "color": 0xE74C3C if decisao == "culpado" else 0x2ECC71,
            "fields": [
                _campo("🎯 Acusado", p["acusado"]),
                _campo("⚖️ Crime", crime or "—"),
                _campo("⏱️ Pena", f"{pena_min} min"),
                _campo("💸 Multa", f"R${multa}"),
                _campo("🧑‍⚖️ Decidido por", juiz or "staff"),
                _campo("📌 Execução",
                       "na fila do gamemode (GET /gamemode/sentencas)"
                       if decisao == "culpado" else "arquivado", False)],
            "footer": {"text": "Bless Brasil · IA juíza"}})
    return consultar(numero, publico=False)


def registrar_apelo(numero, nick, defesa, ticket="", postar=True):
    """Defesa/apelo do acusado (um por processo; segue no ticket)."""
    numero = str(numero or "").strip().upper()
    nick = str(nick or "").strip()
    defesa = _limpar_texto(defesa, 1000)
    ticket = _limpar_texto(ticket, 120)
    if not NUMERO_OK.match(numero):
        raise ValueError("processo invalido")
    if len(defesa) < 10:
        raise ValueError("defesa muito curta (minimo 10 caracteres)")
    with db() as con:
        p = con.execute("SELECT * FROM processos_prova WHERE numero=?",
                        (numero,)).fetchone()
        if not p:
            raise ValueError("processo nao encontrado")
        if nick.lower() != str(p["acusado"] or "").lower():
            raise ValueError("so o acusado pode apelar neste processo")
        if p["apelo_status"]:
            raise ValueError(
                f"apelo ja registrado ({p['apelo_status']}); "
                "continue no ticket do Discord citando o processo")
        con.execute(
            "UPDATE processos_prova SET defesa=?,apelo_status='ABERTO',"
            "apelo_ticket=?,apelo_em=? WHERE numero=?",
            (defesa, ticket, int(time.time()), numero))
    if postar:
        _postar_embed({
            "title": "🛡️ Defesa/apelo — IA juíza",
            "description": f"Processo:\n```\n{numero}\n```",
            "color": 0x3498DB,
            "fields": [
                _campo("🎯 Acusado", nick),
                _campo("📝 Defesa", defesa, False),
                _campo("🎫 Ticket", ticket or "(abrir ticket no Discord "
                       "citando o processo)", False),
                _campo("📌 Staff",
                       "decidir em POST /staff/processo/apelo/decisao "
                       "{processo, decisao: reverter|manter}", False)],
            "footer": {"text": "Bless Brasil · IA juíza (apelo)"}})
    dados = consultar(numero, publico=True)
    dados["mensagem"] = ("Apelo registrado. Abra/continue o ticket no "
                         "Discord citando o numero do processo; a staff "
                         "decide e pode reverter a sentenca.")
    return dados


def reverter_sentenca(numero, staff="", motivo="", postar=True):
    """Staff reverte a sentenca: pendente cancela; aplicada vira
    reversao na fila do gamemode (soltar + devolver multa)."""
    numero = str(numero or "").strip().upper()
    staff = _limpar_texto(staff, 80) or "staff"
    motivo = _limpar_texto(motivo, 500)
    with db() as con:
        p = con.execute("SELECT * FROM processos_prova WHERE numero=?",
                        (numero,)).fetchone()
        if not p:
            raise ValueError("processo nao encontrado")
        if p["status"] == "REVERTIDO":
            raise ValueError("sentenca ja revertida")
        if p["veredito"] != "culpado":
            raise ValueError("sem sentenca de culpado para reverter")
        s = con.execute("SELECT * FROM sentencas WHERE numero=?",
                        (numero,)).fetchone()
        agora = int(time.time())
        fila = "sem sentenca na fila"
        if s and s["status"] == "PENDENTE":
            con.execute("UPDATE sentencas SET status='CANCELADA',"
                        "revertida_em=? WHERE id=?", (agora, s["id"]))
            fila = "sentenca pendente cancelada (nao sera aplicada)"
        elif s and s["status"] == "APLICADA":
            con.execute(
                "UPDATE sentencas SET status='REVERTER_PENDENTE' "
                "WHERE id=?", (s["id"],))
            fila = ("reversao na fila do gamemode "
                    "(GET /gamemode/reversoes): soltar e devolver multa")
        con.execute(
            "UPDATE processos_prova SET status='REVERTIDO',"
            "apelo_status=CASE WHEN apelo_status='ABERTO' "
            "THEN 'FECHADO_REVERTIDO' ELSE apelo_status END,"
            "revertido_por=?,revertido_motivo=?,revertido_em=? "
            "WHERE numero=?", (staff, motivo, agora, numero))
    if postar:
        _postar_embed({
            "title": "↩️ Sentença revertida pela staff",
            "description": f"Processo:\n```\n{numero}\n```",
            "color": 0x2ECC71,
            "fields": [
                _campo("🎯 Acusado", p["acusado"]),
                _campo("🧑‍⚖️ Revertido por", staff),
                _campo("📝 Motivo", motivo or "(nao informado)", False),
                _campo("📌 Execução", fila, False)],
            "footer": {"text": "Bless Brasil · IA juíza (reversao)"}})
    dados = consultar(numero, publico=False)
    dados["reversao"] = fila
    return dados


def decidir_apelo(numero, decisao, staff="", motivo="", postar=True):
    """decisao: 'reverter' (reverte a sentenca) ou 'manter'."""
    decisao = str(decisao or "").strip().lower()
    numero = str(numero or "").strip().upper()
    if decisao not in ("reverter", "manter"):
        raise ValueError("decisao deve ser reverter ou manter")
    with db() as con:
        p = con.execute("SELECT apelo_status FROM processos_prova "
                        "WHERE numero=?", (numero,)).fetchone()
        if not p:
            raise ValueError("processo nao encontrado")
        if p["apelo_status"] != "ABERTO":
            raise ValueError("nenhum apelo aberto neste processo")
    if decisao == "reverter":
        return reverter_sentenca(numero, staff, motivo, postar=postar)
    with db() as con:
        con.execute(
            "UPDATE processos_prova SET apelo_status='FECHADO_MANTIDO' "
            "WHERE numero=? AND apelo_status='ABERTO'", (numero,))
    if postar:
        _postar_embed({
            "title": "⚖️ Apelo analisado — sentença mantida",
            "description": f"Processo:\n```\n{numero}\n```",
            "color": 0xE67E22,
            "fields": [_campo("🧑‍⚖️ Decidido por", staff or "staff"),
                       _campo("📝 Motivo", motivo or "(nao informado)",
                              False)],
            "footer": {"text": "Bless Brasil · IA juíza (apelo)"}})
    return consultar(numero, publico=False)


def reversoes_pendentes(nick=None):
    with db() as con:
        if nick:
            rows = con.execute(
                "SELECT * FROM sentencas WHERE "
                "status='REVERTER_PENDENTE' AND nick=? COLLATE NOCASE "
                "ORDER BY id", (nick,)).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM sentencas WHERE "
                "status='REVERTER_PENDENTE' ORDER BY id LIMIT 100"
            ).fetchall()
    return [{"id": r["id"], "processo": r["numero"], "nick": r["nick"],
             "crime": r["crime"], "pena_min": r["pena_min"],
             "multa_devolver": r["multa"], "acao": "soltar_e_devolver_multa"}
            for r in rows]


def marcar_reversao_aplicada(identificador):
    with db() as con:
        if str(identificador).isdigit():
            linha = con.execute(
                "SELECT * FROM sentencas WHERE id=? AND "
                "status='REVERTER_PENDENTE'",
                (int(identificador),)).fetchone()
        else:
            linha = con.execute(
                "SELECT * FROM sentencas WHERE numero=? AND "
                "status='REVERTER_PENDENTE'",
                (str(identificador).strip().upper(),)).fetchone()
        if not linha:
            return False
        con.execute(
            "UPDATE sentencas SET status='REVERTIDA',revertida_em=? "
            "WHERE id=? AND status='REVERTER_PENDENTE'",
            (int(time.time()), linha["id"]))
    return True


def consultar(numero, publico=True):
    numero = str(numero or "").strip().upper()
    if not NUMERO_OK.match(numero):
        return None
    with db() as con:
        p = con.execute("SELECT * FROM processos_prova WHERE numero=?",
                        (numero,)).fetchone()
        s = con.execute("SELECT status FROM sentencas WHERE numero=?",
                        (numero,)).fetchone()
    if not p:
        return None
    dados = {
        "processo": p["numero"], "protocolo_prova": p["protocolo_prova"],
        "acusado": p["acusado"], "status": p["status"],
        "origem": p["origem"] or "prova",
        "veredito": p["veredito"] or None, "crime": p["crime"] or None,
        "pena_min": p["pena_min"], "multa": p["multa"],
        "sentenca": s["status"] if s else None,
        "apelo_status": p["apelo_status"] or None,
        "criado_em": p["criado_em"], "decidido_em": p["decidido_em"],
        "defesa_apelo": ("acusado pode apelar em POST "
                         "/apk/processo/apelo {processo, nick, defesa, "
                         "ticket} e seguir no ticket do Discord"),
        "prova_no_discord": "copie o numero do processo e busque no "
                            "Discord (canal de julgamentos/logs staff)"}
    if not publico:
        dados.update({k: p[k] for k in (
            "quem_enviou", "vitima", "testemunhas", "descricao", "versao",
            "arquivo", "sugestao_crime", "sugestao_pena_min",
            "sugestao_multa", "juiz", "lei_chave", "defesa",
            "apelo_ticket", "apelo_em", "revertido_por",
            "revertido_motivo", "revertido_em")})
    return dados


def processos_pendentes(limite=50):
    with db() as con:
        rows = con.execute(
            "SELECT numero,protocolo_prova,origem,lei_chave,acusado,"
            "vitima,descricao,sugestao_crime,sugestao_pena_min,"
            "sugestao_multa,apelo_status,criado_em "
            "FROM processos_prova WHERE status='AGUARDANDO_STAFF' "
            "ORDER BY criado_em LIMIT ?", (limite,)).fetchall()
        apelos = con.execute(
            "SELECT numero,acusado,crime,pena_min,multa,defesa,"
            "apelo_ticket,apelo_em FROM processos_prova "
            "WHERE apelo_status='ABERTO' ORDER BY apelo_em LIMIT ?",
            (limite,)).fetchall()
    return {"aguardando_staff": [dict(r) for r in rows],
            "apelos_abertos": [dict(r) for r in apelos]}


def sentencas_pendentes(nick=None):
    with db() as con:
        if nick:
            rows = con.execute(
                "SELECT * FROM sentencas WHERE status='PENDENTE' AND "
                "nick=? COLLATE NOCASE ORDER BY id", (nick,)).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM sentencas WHERE status='PENDENTE' "
                "ORDER BY id LIMIT 100").fetchall()
    return [{"id": r["id"], "processo": r["numero"], "nick": r["nick"],
             "crime": r["crime"], "pena_min": r["pena_min"],
             "multa": r["multa"], "criado_em": r["criado_em"]}
            for r in rows]


def marcar_aplicada(identificador):
    """identificador: id numerico ou numero do processo."""
    with db() as con:
        if str(identificador).isdigit():
            linha = con.execute(
                "SELECT * FROM sentencas WHERE id=? AND status='PENDENTE'",
                (int(identificador),)).fetchone()
        else:
            linha = con.execute(
                "SELECT * FROM sentencas WHERE numero=? "
                "AND status='PENDENTE'",
                (str(identificador).strip().upper(),)).fetchone()
        if not linha:
            return False
        con.execute(
            "UPDATE sentencas SET status='APLICADA',aplicada_em=? "
            "WHERE id=? AND status='PENDENTE'",
            (int(time.time()), linha["id"]))
    if linha["multa"]:
        # Ralo multa no ledger economico (idempotente pelo processo).
        try:
            import economia
            economia.registrar_seguro(
                "multa", linha["multa"], nick=linha["nick"],
                motivo=str(linha["crime"] or "multa")[:120],
                referencia=linha["numero"], origem="ia_juiza",
                chave=f"multa:{linha['numero']}")
        except Exception:
            pass
    return True


def autorizar(cabecalho, token_header="", token_query=""):
    """Token compartilhado existente: IA_JUIZA_TOKEN ou BLESS_IA_HUB_TOKEN.

    Aceita 'Authorization: Bearer <token>' ou 'X-Bless-Token: <token>'
    (facil no Pawn). Retorna (ok, codigo_http, mensagem).
    """
    esperado = (os.environ.get("IA_JUIZA_TOKEN", "").strip()
                or os.environ.get("BLESS_IA_HUB_TOKEN", "").strip())
    if not esperado:
        return False, 503, ("token nao configurado: defina IA_JUIZA_TOKEN "
                            "ou BLESS_IA_HUB_TOKEN no Render")
    recebido = str(token_header or "").strip()
    if not recebido and token_query and \
            os.environ.get("IA_JUIZA_TOKEN_QUERY", "0") == "1":
        # a_http do Pawn nao manda header; so com esta env ligada o
        # token pode vir na query/body (risco: aparece em log).
        recebido = str(token_query).strip()
    if not recebido and (cabecalho or "").lower().startswith("bearer "):
        recebido = cabecalho[7:].strip()
    if not recebido or not hmac.compare_digest(recebido, esperado):
        return False, 401, "token invalido"
    return True, 200, "ok"
