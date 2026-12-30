#!/usr/bin/env python3
"""Cartorio + Justica Bless Brasil (Discord <-> jogo).

Documentos ficticios do RP: CPF/RG emitidos no cadastro aprovado,
CNH/documento de veiculo/alvara vindos do jogo, diploma com validade
e assinatura da cidade. Processos/audiencias/prisao preventiva com
protocolo unico; decisao do juiz no Discord volta para a cidade pela
fila scriptfiles/CartorioJustica/ordens.ini e o jogo devolve eventos
em fila.ini. Sem token do bot no Render, tudo fica registrado e as
publicacoes/cargos ficam pendentes (nada se perde).
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("CARTORIO_DB", STATE / "cartorio-justica.db"))
CONFIG_PATH = BASE / "cartorio_config.json"
try:
    CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
except Exception:
    CONFIG = {}
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", CONFIG.get("guild_id", "1585410202503741553"))
CARGOS = CONFIG.get("cargos", {})
CANAIS = CONFIG.get("canais", {})
NICK_OK = re.compile(r"^[A-Za-z0-9_.\[\]]{3,24}$")
BR = timezone(timedelta(hours=-3))
VALIDADE_DIAS = {"CPF": 36500, "RG": 3650, "CNH": 1825, "CRLV": 365,
                 "ALVARA": 365, "DIPLOMA": 3650, "CTPS": 36500,
                 "RESIDENCIA": 365, "CERTIDAO": 3650,
                 "TERMO_POSSE": 3650, "TITULO": 3650}
ROTULOS_DOCUMENTO = {
    "CPF": "CPF fictício do personagem", "RG": "RG fictício do personagem",
    "CNH": "CNH fictícia da cidade", "CTPS": "Carteira de trabalho fictícia",
    "RESIDENCIA": "Comprovante de residência da cidade",
    "CERTIDAO": "Certidão de cidadão Bless Brasil",
    "DIPLOMA": "Diploma de cidadão documentado",
    "TERMO_POSSE": "Termo de posse do prefeito/fundador",
    "TITULO": "Título de cidadão Bless Brasil",
    "CRLV": "Documento do veículo", "ALVARA": "Alvará da cidade",
}
ASSINATURA_CIDADE = "Prefeitura e Cartório Bless Brasil — Dg_Games, Prefeito/Fundador"


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS cidadaos(
        nick TEXT PRIMARY KEY, discord_user_id TEXT, cpf TEXT UNIQUE,
        rg TEXT UNIQUE, status TEXT DEFAULT 'CIDADAO',
        cargo_justica TEXT DEFAULT '', criado_em INTEGER,
        atualizado_em INTEGER);
    CREATE TABLE IF NOT EXISTS documentos(
        id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT, tipo TEXT,
        numero TEXT, detalhe TEXT, protocolo TEXT UNIQUE,
        emitido_em INTEGER, validade_em INTEGER, assinatura TEXT,
        status TEXT DEFAULT 'VALIDO', UNIQUE(nick,tipo,numero));
    CREATE TABLE IF NOT EXISTS processos(
        protocolo TEXT PRIMARY KEY, nick TEXT, crime TEXT, status TEXT,
        pena_min INTEGER DEFAULT 0, multa INTEGER DEFAULT 0,
        juiz TEXT DEFAULT '', promotor TEXT DEFAULT '',
        advogado TEXT DEFAULT '', decisao TEXT DEFAULT '',
        origem TEXT DEFAULT '', criado_em INTEGER, atualizado_em INTEGER,
        publicado_em INTEGER);
    CREATE TABLE IF NOT EXISTS historico(
        id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT, tipo TEXT,
        texto TEXT, protocolo TEXT DEFAULT '', criado_em INTEGER,
        UNIQUE(nick,tipo,texto,protocolo));
    CREATE TABLE IF NOT EXISTS eventos_jogo(
        evento_id TEXT PRIMARY KEY, processado_em INTEGER,
        publicado_em INTEGER);
    CREATE TABLE IF NOT EXISTS ordens_jogo(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ordem TEXT, nick TEXT,
        valor TEXT DEFAULT '', motivo TEXT DEFAULT '',
        protocolo TEXT DEFAULT '', criado_em INTEGER,
        enviado_em INTEGER);
    """)
    return con


def _digitos_cpf(base9):
    def dv(nums, peso):
        s = sum(int(n) * p for n, p in zip(nums, range(peso, 1, -1)))
        d = (s * 10) % 11
        return "0" if d == 10 else str(d)
    d1 = dv(base9, 10)
    return base9 + d1 + dv(base9 + d1, 11)


def gerar_cpf(nick):
    h = hashlib.sha256(("BLESS-CPF:" + nick.lower()).encode()).hexdigest()
    base = "".join(str(int(c, 16) % 10) for c in h[:9])
    if len(set(base)) == 1:
        base = base[:8] + "7"
    cpf = _digitos_cpf(base)
    return f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"


def gerar_rg(nick):
    h = hashlib.sha256(("BLESS-RG:" + nick.lower()).encode()).hexdigest()
    n = "".join(str(int(c, 16) % 10) for c in h[:9])
    return f"{n[:2]}.{n[2:5]}.{n[5:8]}-{n[8]}"


def _protocolo(prefixo, chave):
    h = hashlib.sha256(chave.encode()).hexdigest()[:8].upper()
    return f"{prefixo}-{h}"


def _assinatura(nick, protocolo):
    return hashlib.sha256(
        f"BLESS-BRASIL:{nick.lower()}:{protocolo}".encode()).hexdigest()[:12].upper()


def _data(ts):
    return datetime.fromtimestamp(int(ts), BR).strftime("%d/%m/%Y")


def mascarar(numero):
    digitos = re.sub(r"\D", "", str(numero or ""))
    if len(digitos) <= 4:
        return "***"
    return "***.***." + digitos[-5:-2] + "-" + digitos[-2:] \
        if len(digitos) == 11 else "***" + digitos[-3:]


def emitir_documento(nick, tipo, numero, detalhe="", agora=None):
    agora = int(agora or time.time())
    tipo = tipo.upper()
    protocolo = _protocolo("DOC", f"{nick.lower()}:{tipo}:{numero}")
    validade = agora + VALIDADE_DIAS.get(tipo, 365) * 86400
    with db() as con:
        con.execute(
            "INSERT INTO documentos(nick,tipo,numero,detalhe,protocolo,"
            "emitido_em,validade_em,assinatura,status) VALUES(?,?,?,?,?,?,?,?,"
            "'VALIDO') ON CONFLICT(nick,tipo,numero) DO UPDATE SET "
            "detalhe=excluded.detalhe, validade_em=excluded.validade_em, "
            "status='VALIDO'",
            (nick, tipo, numero, detalhe, protocolo, agora, validade,
             _assinatura(nick, protocolo)))
        row = con.execute("SELECT * FROM documentos WHERE protocolo=?",
                          (protocolo,)).fetchone()
    return dict(row)


def registrar_cidadao(nick, discord_user_id=""):
    if not NICK_OK.match(nick or ""):
        raise ValueError("nick invalido")
    agora = int(time.time())
    cpf, rg = gerar_cpf(nick), gerar_rg(nick)
    with db() as con:
        con.execute(
            "INSERT INTO cidadaos(nick,discord_user_id,cpf,rg,status,"
            "criado_em,atualizado_em) VALUES(?,?,?,?, 'CIDADAO',?,?) "
            "ON CONFLICT(nick) DO UPDATE SET "
            "discord_user_id=CASE WHEN excluded.discord_user_id<>'' "
            "THEN excluded.discord_user_id ELSE cidadaos.discord_user_id END, "
            "atualizado_em=excluded.atualizado_em",
            (nick, str(discord_user_id or ""), cpf, rg, agora, agora))
    emitir_documento(nick, "CPF", cpf, "Cadastro de cidadão Bless Brasil")
    emitir_documento(nick, "RG", rg, "Identidade Bless Brasil")
    emitir_documento(nick, "DIPLOMA", _protocolo("DIP", nick.lower()),
                     "Cidadão devidamente documentado: CPF e RG")
    enfileirar_ordem("documentos", nick, f"{cpf}|{rg}",
                     "CPF/RG do cadastro Discord")
    return cidadao(nick)


def _numero_ficticio(nick, tipo, prefixo, digitos=9):
    h = hashlib.sha256(f"BLESS-{tipo}:{nick.lower()}".encode()).hexdigest()
    n = "".join(str(int(c, 16) % 10) for c in h[:digitos])
    return f"{prefixo}-{n}"


def protocolo_prefeito(nick):
    """Protocolo único de apresentação da documentação ao prefeito."""
    return _protocolo("BBR-CART", f"prefeito:{nick.lower()}")


def emitir_documentacao_completa(nick, discord_user_id="", prefeito=False):
    """Emite a carteira completa fictícia do personagem (idempotente).

    CPF/RG/diploma nascem no cadastro; aqui entram CNH, carteira de
    trabalho, residência, certidão e título. Prefeito/fundador recebe
    também o termo de posse. Nenhum número é documento real.
    """
    registrar_cidadao(nick, discord_user_id)
    emitir_documento(nick, "CNH", _numero_ficticio(nick, "CNH", "CNH-BBR", 11),
                     "Habilitação fictícia Bless Brasil — categorias A/B do jogo")
    emitir_documento(nick, "CTPS", _numero_ficticio(nick, "CTPS", "CTPS-BBR"),
                     "Carteira de trabalho fictícia do personagem")
    emitir_documento(nick, "RESIDENCIA",
                     _numero_ficticio(nick, "RESIDENCIA", "RES-BBR"),
                     "Residência registrada na cidade Bless Brasil")
    emitir_documento(nick, "CERTIDAO",
                     _numero_ficticio(nick, "CERTIDAO", "CERT-BBR"),
                     "Certidão de cidadão Bless Brasil")
    emitir_documento(nick, "TITULO", _numero_ficticio(nick, "TITULO", "TIT-BBR", 12),
                     "Título de cidadão Bless Brasil")
    if prefeito:
        emitir_documento(
            nick, "TERMO_POSSE",
            _numero_ficticio(nick, "TERMO_POSSE", "POSSE-BBR"),
            "Prefeito/fundador da cidade Bless Brasil — ciência do cartório")
    registrar_historico(
        nick, "documentacao_completa",
        "Documentação completa fictícia emitida pelo Cartório da Cidade",
        protocolo_prefeito(nick))
    return documentacao(nick, completo=True)


def documentacao(nick, completo=False):
    """Carteira do personagem p/ conta, Phone, site e administração.

    completo=True só para o dono logado, lista privada e administração;
    nas superfícies públicas os números vão mascarados.
    """
    c = cidadao(nick)
    if not c:
        return {"nick": nick, "registrado": False, "documentos": [],
                "protocolo_prefeito": protocolo_prefeito(nick),
                "aviso": "Sem cadastro no cartório ainda."}
    agora = int(time.time())
    docs = []
    for d in documentos(nick):
        docs.append({
            "tipo": d["tipo"],
            "rotulo": ROTULOS_DOCUMENTO.get(d["tipo"], d["tipo"]),
            "numero": d["numero"] if completo else mascarar(d["numero"]),
            "detalhe": d["detalhe"], "protocolo": d["protocolo"],
            "emitido_em": d["emitido_em"], "validade_em": d["validade_em"],
            "emitido": _data(d["emitido_em"]),
            "validade": _data(d["validade_em"]),
            "valido": d["validade_em"] >= agora and d["status"] == "VALIDO",
            "assinatura": d["assinatura"],
        })
    return {
        "nick": c["nick"], "registrado": True, "status": c["status"],
        "cargo_justica": c["cargo_justica"],
        "protocolo_prefeito": protocolo_prefeito(nick),
        "documentos": docs,
        "total_documentos": len(docs),
        "completa": {"CPF", "RG", "CNH", "CTPS", "RESIDENCIA",
                     "CERTIDAO", "DIPLOMA"}.issubset(
                         {d["tipo"] for d in docs}),
        "assinatura_cidade": ASSINATURA_CIDADE,
        "ficticio": True,
    }


def lista_privada(limite=200):
    """Lista privada do cartório (administração): cidadãos e documentos
    mascarados, com protocolo do prefeito de cada um."""
    with db() as con:
        cidadaos = [dict(r) for r in con.execute(
            "SELECT nick,status,cargo_justica,criado_em,atualizado_em "
            "FROM cidadaos ORDER BY nick COLLATE NOCASE LIMIT ?",
            (max(1, min(int(limite or 200), 1000)),))]
    itens = []
    for c in cidadaos:
        doc = documentacao(c["nick"], completo=False)
        itens.append({**c, "protocolo_prefeito": doc["protocolo_prefeito"],
                      "total_documentos": doc["total_documentos"],
                      "completa": doc["completa"],
                      "documentos": doc["documentos"]})
    return {"total": len(itens), "cidadaos": itens, "privada": True}


def texto_apresentacao_prefeito(nick):
    """Apresentação formal da documentação ao prefeito (Discord)."""
    doc = documentacao(nick, completo=False)
    tipos = ", ".join(d["tipo"] for d in doc["documentos"]) or "nenhum"
    return (
        f"👑 **APRESENTAÇÃO AO PREFEITO — CARTÓRIO BLESS BRASIL**\n"
        f"Protocolo `{doc['protocolo_prefeito']}` · cidadão **{nick}**\n"
        f"Documentação fictícia do personagem registrada: **{tipos}** "
        f"({doc['total_documentos']} documentos, completa: "
        f"{'sim' if doc['completa'] else 'não'}).\n"
        "Números completos só na lista privada do cartório e na conta do "
        "dono; aqui vão mascarados. Nenhum documento real.\n"
        f"✍️ {ASSINATURA_CIDADE}")[:1900]


def cidadao(nick):
    with db() as con:
        row = con.execute("SELECT * FROM cidadaos WHERE nick=? COLLATE NOCASE",
                          (nick,)).fetchone()
    return dict(row) if row else None


def cidadao_por_discord(user_id):
    with db() as con:
        row = con.execute(
            "SELECT * FROM cidadaos WHERE discord_user_id=? ORDER BY "
            "atualizado_em DESC", (str(user_id),)).fetchone()
    return dict(row) if row else None


def documentos(nick):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM documentos WHERE nick=? COLLATE NOCASE "
            "ORDER BY tipo, emitido_em", (nick,)).fetchall()
    return [dict(r) for r in rows]


def historico(nick, limite=30):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM historico WHERE nick=? COLLATE NOCASE "
            "ORDER BY criado_em DESC, id DESC LIMIT ?", (nick, limite)).fetchall()
    return [dict(r) for r in rows]


def registrar_historico(nick, tipo, texto, protocolo=""):
    with db() as con:
        con.execute(
            "INSERT OR IGNORE INTO historico(nick,tipo,texto,protocolo,"
            "criado_em) VALUES(?,?,?,?,?)",
            (nick, tipo, str(texto)[:500], protocolo, int(time.time())))


def texto_documentos(nick, completo=True):
    c = cidadao(nick)
    if not c:
        return (f"🪪 **{nick}** ainda não tem cadastro no Cartório. "
                "Faça o cadastro no Discord ou use **/cartorio** no jogo.")
    linhas = [f"🏛️ **CARTÓRIO BLESS BRASIL — {nick}**",
              f"STATUS: **{'🔒 PRESO' if c['status'] == 'PRESO' else '🪪 CIDADÃO'}**"
              + (f" · JUSTIÇA: **{c['cargo_justica'].upper()}**"
                 if c["cargo_justica"] else "")]
    agora = int(time.time())
    for d in documentos(nick):
        numero = d["numero"] if completo else mascarar(d["numero"])
        estado = "✅ VÁLIDO" if d["validade_em"] >= agora and d["status"] == "VALIDO" \
            else "⚠️ VENCIDO"
        linhas.append(
            f"• **{d['tipo']}** `{numero}` — {d['detalhe']}\n"
            f"  Protocolo `{d['protocolo']}` · emitido {_data(d['emitido_em'])} · "
            f"validade **{_data(d['validade_em'])}** · {estado}\n"
            f"  Assinatura da cidade: `{d['assinatura']}`")
    linhas.append(f"✍️ {ASSINATURA_CIDADE}")
    return "\n".join(linhas)[:1900]


def texto_diploma(nick):
    c = cidadao(nick)
    if not c:
        return texto_documentos(nick)
    docs = documentos(nick)
    itens = ", ".join(sorted({d["tipo"] for d in docs})) or "CPF, RG"
    dip = next((d for d in docs if d["tipo"] == "DIPLOMA"), None)
    if not dip:
        dip = emitir_documento(nick, "DIPLOMA", _protocolo("DIP", nick.lower()),
                               "Cidadão devidamente documentado")
    return (f"🎓 **DIPLOMA DE CIDADÃO DOCUMENTADO**\n"
            f"Certificamos que **{nick}** está devidamente documentado na "
            f"cidade Bless Brasil.\nDocumentos registrados: **{itens}**.\n"
            f"CPF `{mascarar(c['cpf'])}` · RG `{mascarar(c['rg'])}` · "
            f"status **{c['status']}**.\n"
            f"Protocolo `{dip['protocolo']}` · validade **{_data(dip['validade_em'])}** · "
            f"assinatura digital `{dip['assinatura']}`.\n"
            f"✍️ {ASSINATURA_CIDADE}")[:1900]


def validar_documento(codigo):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute(
            "SELECT * FROM documentos WHERE protocolo=? OR numero=?",
            (codigo, codigo)).fetchone()
    if not row:
        return "⚠️ Documento não encontrado no Cartório Bless Brasil."
    valido = row["validade_em"] >= int(time.time()) and row["status"] == "VALIDO"
    return (f"{'✅ DOCUMENTO VÁLIDO' if valido else '⚠️ DOCUMENTO VENCIDO/INVÁLIDO'}\n"
            f"**{row['tipo']}** de **{row['nick']}** · `{mascarar(row['numero'])}`\n"
            f"Protocolo `{row['protocolo']}` · validade **{_data(row['validade_em'])}** · "
            f"assinatura `{row['assinatura']}`\n✍️ {ASSINATURA_CIDADE}")


def texto_ficha(nick):
    c = cidadao(nick)
    if not c:
        return texto_documentos(nick)
    linhas = [f"🗂️ **FICHA DO CIDADÃO — {nick}**",
              f"Status: **{c['status']}** · CPF `{mascarar(c['cpf'])}` · "
              f"RG `{mascarar(c['rg'])}`"]
    with db() as con:
        procs = con.execute(
            "SELECT * FROM processos WHERE nick=? COLLATE NOCASE "
            "ORDER BY criado_em DESC LIMIT 15", (nick,)).fetchall()
    if procs:
        linhas.append("**Processos/crimes:**")
        for p in procs:
            linhas.append(
                f"• `{p['protocolo']}` {p['crime']} — **{p['status']}**"
                + (f" · pena {p['pena_min']} min" if p["pena_min"] else "")
                + (f" · decisão: {p['decisao']}" if p["decisao"] else ""))
    else:
        linhas.append("**Processos/crimes:** nenhum registro.")
    hist = historico(nick, 12)
    if hist:
        linhas.append("**Histórico:**")
        linhas += [f"• {_data(h['criado_em'])} — {h['texto']}" for h in hist]
    return "\n".join(linhas)[:1900]


def processos_abertos(limite=15):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM processos WHERE status NOT IN "
            "('ENCERRADO','SOLTO','ABSOLVIDO') ORDER BY criado_em DESC LIMIT ?",
            (limite,)).fetchall()
    if not rows:
        return "⚖️ Nenhum processo/audiência aberto agora."
    linhas = ["⚖️ **PROCESSOS E AUDIÊNCIAS ABERTOS**"]
    for p in rows:
        linhas.append(
            f"• `{p['protocolo']}` **{p['nick']}** — {p['crime']} · "
            f"**{p['status']}** · pena {p['pena_min']} min · multa R${p['multa']}")
    return "\n".join(linhas)[:1900]


def enfileirar_ordem(ordem, nick, valor="", motivo="", protocolo=""):
    with db() as con:
        con.execute(
            "INSERT INTO ordens_jogo(ordem,nick,valor,motivo,protocolo,"
            "criado_em) VALUES(?,?,?,?,?,?)",
            (ordem, nick, str(valor)[:200], str(motivo)[:300], protocolo,
             int(time.time())))


def _ini_limpo(v):
    return re.sub(r"[\r\n=|]", " ", str(v or ""))[:220].strip()


def publicar_ordens(escritor):
    """Escreve ordens pendentes para o jogo (scriptfiles/.../ordens.ini)."""
    with db() as con:
        rows = con.execute(
            "SELECT * FROM ordens_jogo WHERE enviado_em IS NULL "
            "ORDER BY id LIMIT 100").fetchall()
    if not rows or not escritor:
        return 0
    linhas = [f"Total={len(rows)}"]
    for i, r in enumerate(rows):
        linhas.append(
            f"ordem_{i}={r['id']}|{_ini_limpo(r['ordem'])}|"
            f"{_ini_limpo(r['nick'])}|{_ini_limpo(r['valor'])}|"
            f"{_ini_limpo(r['motivo'])}|{_ini_limpo(r['protocolo'])}")
    escritor("/scriptfiles/CartorioJustica/ordens.ini",
             ("\n".join(linhas) + "\n").encode())
    with db() as con:
        con.executemany("UPDATE ordens_jogo SET enviado_em=? WHERE id=?",
                        [(int(time.time()), r["id"]) for r in rows])
    return len(rows)


# ---------------- Discord REST (Render, token em variavel) ----------------

def _token():
    t = os.environ.get("DISCORD_BOT_TOKEN", "")
    return t if t.lower().startswith("bot ") else ("Bot " + t if t else "")


def discord_rest(metodo, caminho, corpo=None):
    token = _token()
    if not token:
        return None
    req = urllib.request.Request(
        "https://discord.com/api/v10" + caminho,
        data=json.dumps(corpo, ensure_ascii=False).encode() if corpo else None,
        method=metodo)
    req.add_header("Authorization", token)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilCartorio/1.0")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def publicar(canal_chave, texto):
    canal = CANAIS.get(canal_chave)
    if not canal or not _token():
        return False
    try:
        discord_rest("POST", f"/channels/{canal}/messages",
                     {"content": texto[:1900]})
        return True
    except Exception:
        return False


def trocar_cargo_status(nick):
    """Preso <-> Cidadao no Discord, conforme status registrado."""
    c = cidadao(nick)
    if not c or not c["discord_user_id"] or not _token():
        return False
    dar = CARGOS.get("preso" if c["status"] == "PRESO" else "cidadao")
    tirar = CARGOS.get("cidadao" if c["status"] == "PRESO" else "preso")
    try:
        if dar:
            discord_rest("PUT", f"/guilds/{GUILD_ID}/members/"
                         f"{c['discord_user_id']}/roles/{dar}")
        if tirar:
            discord_rest("DELETE", f"/guilds/{GUILD_ID}/members/"
                         f"{c['discord_user_id']}/roles/{tirar}")
        return True
    except Exception:
        return False


def dar_cargo_justica(nick, cargo):
    c = cidadao(nick)
    role = CARGOS.get(cargo)
    if not c or not c["discord_user_id"] or not role or not _token():
        return False
    try:
        discord_rest("PUT", f"/guilds/{GUILD_ID}/members/"
                     f"{c['discord_user_id']}/roles/{role}")
        return True
    except Exception:
        return False


# ---------------- Eventos vindos do jogo ----------------

def _registrar_processo(protocolo, nick, crime, status, pena=0, multa=0,
                        origem="jogo", decisao=""):
    agora = int(time.time())
    with db() as con:
        con.execute(
            "INSERT INTO processos(protocolo,nick,crime,status,pena_min,"
            "multa,origem,decisao,criado_em,atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(protocolo) DO UPDATE SET "
            "crime=excluded.crime,status=excluded.status,"
            "pena_min=excluded.pena_min,multa=excluded.multa,"
            "decisao=CASE WHEN excluded.decisao<>'' THEN excluded.decisao "
            "ELSE processos.decisao END, atualizado_em=excluded.atualizado_em",
            (protocolo, nick, crime[:300], status, int(pena or 0),
             int(multa or 0), origem, decisao[:300], agora, agora))


def _mudar_status(nick, status, texto, protocolo=""):
    registrar_cidadao(nick) if not cidadao(nick) else None
    with db() as con:
        con.execute("UPDATE cidadaos SET status=?, atualizado_em=? "
                    "WHERE nick=? COLLATE NOCASE",
                    (status, int(time.time()), nick))
    registrar_historico(nick, status, texto, protocolo)
    trocar_cargo_status(nick)


def processar_evento(campos):
    """evento_id|tipo|nick|valor|detalhe|protocolo"""
    if len(campos) < 3:
        return False
    evento_id, tipo, nick = campos[0], campos[1], campos[2]
    valor = campos[3] if len(campos) > 3 else ""
    detalhe = campos[4] if len(campos) > 4 else ""
    protocolo = campos[5] if len(campos) > 5 else ""
    with db() as con:
        if con.execute("SELECT 1 FROM eventos_jogo WHERE evento_id=?",
                       (evento_id,)).fetchone():
            return False
        con.execute("INSERT INTO eventos_jogo(evento_id,processado_em) "
                    "VALUES(?,?)", (evento_id, int(time.time())))
    if not cidadao(nick):
        registrar_cidadao(nick)
    publicado = False
    if tipo in ("documento", "cnh", "veiculo", "empresa"):
        tipo_doc = {"documento": valor.split(":")[0].upper() or "RG",
                    "cnh": "CNH", "veiculo": "CRLV",
                    "empresa": "ALVARA"}[tipo]
        numero = valor.split(":", 1)[1] if ":" in valor else valor
        doc = emitir_documento(nick, tipo_doc, numero or protocolo, detalhe)
        if tipo_doc in ("CPF", "RG", "CNH", "CRLV", "ALVARA"):
            emitir_documento(nick, "DIPLOMA", _protocolo("DIP", nick.lower()),
                             "Cidadão devidamente documentado")
        registrar_historico(nick, "DOCUMENTO",
                            f"{tipo_doc} registrado: {detalhe}", doc["protocolo"])
        publicado = publicar(
            "documentos",
            f"🎓 **DIPLOMA/REGISTRO — {nick}**\n**{tipo_doc}** registrado: "
            f"{detalhe}\nProtocolo `{doc['protocolo']}` · validade "
            f"**{_data(doc['validade_em'])}** · assinatura `{doc['assinatura']}`\n"
            f"✍️ {ASSINATURA_CIDADE}")
    elif tipo == "processo":
        pena, _, multa = valor.partition(":")
        _registrar_processo(protocolo or _protocolo("PROC", evento_id), nick,
                            detalhe or "processo aberto", "AUDIENCIA",
                            int(pena or 0), int(multa or 0))
        registrar_historico(nick, "PROCESSO",
                            f"Processo aberto: {detalhe}", protocolo)
        publicado = publicar(
            "audiencias",
            f"⚖️ **AUDIÊNCIA ABERTA — `{protocolo}`**\nRéu: **{nick}**\n"
            f"Crime/motivo: {detalhe}\nPena em discussão: {pena or 0} min · "
            f"multa R${multa or 0}\nJuiz, promotor e advogado: conduzam aqui "
            "e no Fórum da cidade.")
        publicar("processos", texto_ficha(nick))
    elif tipo == "prisao_preventiva":
        pena = int(valor or 0)
        _registrar_processo(protocolo or _protocolo("PROC", evento_id), nick,
                            detalhe or "prisão preventiva", "PRESO_PREVENTIVO",
                            pena, 0)
        _mudar_status(nick, "PRESO",
                      f"Preso preventivamente ({pena} min): {detalhe}", protocolo)
        publicado = publicar(
            "presos",
            f"🔒 **PRISÃO PREVENTIVA — `{protocolo}`**\n**{nick}** foi preso "
            f"na cidade por {pena} min. Motivo: {detalhe}\nCargo trocado: "
            "CIDADÃO → **PRESO**. Histórico gravado nos documentos.")
        publicar("audiencias",
                 f"⚖️ `{protocolo}` **{nick}** preso preventivamente. "
                 "Audiência de custódia aberta para juiz/promotor/advogado.")
    elif tipo in ("solto", "absolvido"):
        _registrar_processo(protocolo or _protocolo("PROC", evento_id), nick,
                            detalhe or "decisão judicial",
                            "SOLTO" if tipo == "solto" else "ABSOLVIDO",
                            0, 0, decisao=detalhe)
        _mudar_status(nick, "CIDADAO",
                      f"{'Solto' if tipo == 'solto' else 'Absolvido'}: {detalhe}",
                      protocolo)
        publicado = publicar(
            "julgamentos",
            f"📜 **JULGAMENTO — `{protocolo}`**\n**{nick}**: "
            f"{'SOLTO' if tipo == 'solto' else 'ABSOLVIDO'} por decisão do juiz.\n"
            f"{detalhe}\nCargo trocado: PRESO → **CIDADÃO**. "
            "A prisão e o processo ficam no histórico dos documentos.")
        publicar("presos", f"🪪 `{protocolo}` **{nick}** voltou a CIDADÃO.")
    elif tipo == "condenado":
        pena, _, multa = valor.partition(":")
        _registrar_processo(protocolo or _protocolo("PROC", evento_id), nick,
                            detalhe or "condenação", "CONDENADO",
                            int(pena or 0), int(multa or 0), decisao=detalhe)
        _mudar_status(nick, "PRESO",
                      f"Condenado ({pena} min, multa R${multa or 0}): {detalhe}",
                      protocolo)
        publicado = publicar(
            "julgamentos",
            f"📜 **JULGAMENTO — `{protocolo}`**\n**{nick}** CONDENADO: "
            f"{pena or 0} min · multa R${multa or 0}.\n{detalhe}")
    elif tipo == "cargo_justica":
        cargo = valor.lower()
        with db() as con:
            con.execute("UPDATE cidadaos SET cargo_justica=?, atualizado_em=? "
                        "WHERE nick=? COLLATE NOCASE",
                        (cargo, int(time.time()), nick))
        dar_cargo_justica(nick, cargo)
        registrar_historico(nick, "JUSTICA",
                            f"Nomeado {cargo} da Justiça Bless Brasil")
        publicado = publicar(
            "audiencias",
            f"⚖️ **{nick}** foi nomeado **{cargo.upper()}** da Justiça "
            "Bless Brasil e já pode atuar nas audiências.")
    elif tipo == "crime":
        registrar_historico(nick, "CRIME", detalhe or valor, protocolo)
        publicado = publicar("processos", texto_ficha(nick))
    if publicado:
        with db() as con:
            con.execute("UPDATE eventos_jogo SET publicado_em=? WHERE evento_id=?",
                        (int(time.time()), evento_id))
    return True


def processar_fila_jogo(baixar=None, escritor=None):
    import painel
    baixar = baixar or painel.optik_download
    escritor = escritor or (painel.optik_write if painel.OPT_KEY else None)
    resultado = {"eventos": 0, "ordens": 0, "erros": []}
    try:
        fila = painel.parse_ini(baixar(
            "/scriptfiles/CartorioJustica/fila.ini").decode("utf-8", "replace"))
    except Exception as exc:
        fila = {}
        resultado["erros"].append(f"fila:{type(exc).__name__}")
    total = max(0, min(int(fila.get("Total", 0) or 0), 500))
    for i in range(total):
        bruto = str(fila.get(f"evento_{i}", ""))
        if bruto and processar_evento(bruto.split("|")):
            resultado["eventos"] += 1
    try:
        resultado["ordens"] = publicar_ordens(escritor)
    except Exception as exc:
        resultado["erros"].append(f"ordens:{type(exc).__name__}")
    return resultado


def iniciar_sincronizacao():
    def loop():
        while True:
            try:
                r = processar_fila_jogo()
                if r["eventos"] or r["ordens"]:
                    print(f"[cartorio] sync eventos={r['eventos']} "
                          f"ordens={r['ordens']}", flush=True)
            except Exception as exc:
                print(f"[cartorio] sync erro {type(exc).__name__}", flush=True)
            time.sleep(60)
    threading.Thread(target=loop, daemon=True, name="cartorio-justica").start()


# ---------------- Acoes do Discord (botoes/modais) ----------------

def _nick_do_usuario(user):
    c = cidadao_por_discord(user.get("id"))
    return c["nick"] if c else None


def _eh_justica(member, cargo=None):
    roles = {str(r) for r in (member or {}).get("roles", [])}
    if cargo:
        return CARGOS.get(cargo) in roles
    return bool(roles & {CARGOS.get(k) for k in
                         ("juiz", "promotor", "advogado", "cartorio")})


def _modal(titulo, custom, campos):
    return {"type": 9, "data": {
        "title": titulo[:45], "custom_id": custom,
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": rotulo[:45],
            "style": 2 if longo else 1, "required": True,
            "max_length": 500 if longo else 100,
            "placeholder": dica[:100]}]}
            for cid, rotulo, dica, longo in campos]}}


def componentes():
    def btn(label, cid, style=1):
        return {"type": 2, "style": style, "label": label, "custom_id": cid}
    return [
        {"type": 1, "components": [
            btn("🪪 MEUS DOCUMENTOS", "cartjust:documentos"),
            btn("🎓 MEU DIPLOMA", "cartjust:diploma", 3),
            btn("✅ VALIDAR", "cartjust:validar", 2)]},
        {"type": 1, "components": [
            btn("⚖️ MEUS PROCESSOS", "cartjust:processos", 4),
            btn("📜 AUDIÊNCIAS", "cartjust:audiencias", 2),
            btn("🗂️ MINHA FICHA", "cartjust:ficha", 2)]}]


def tratar_componente(interacao, resposta, eh_fundador):
    custom = interacao.get("data", {}).get("custom_id", "")
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    nick = _nick_do_usuario(user)
    if acao == "validar":
        return _modal("✅ VALIDAR DOCUMENTO", "cartjust_modal:validar",
                      [("codigo", "Protocolo ou número do documento",
                        "Ex.: DOC-ABCD1234", False)])
    if acao in ("veiculo", "empresa"):
        return resposta(
            "🚗🏪 Esse registro nasce no jogo, onde o veículo/loja está: "
            "use **/cartorio** na cidade (registrar veículo ou loja/posto). "
            "O diploma aparece aqui em 🪪・documentos-diplomas.",
            components=componentes())
    if acao == "audiencias":
        return resposta(processos_abertos(), components=componentes())
    if not nick:
        return resposta(
            "🪪 Você ainda não tem cadastro aprovado com CPF/RG. Faça o "
            "cadastro no canal de entrada (nick igual ao personagem + leis "
            "RP); aprovado, o Cartório emite CPF, RG e diploma.",
            components=componentes())
    if acao == "documentos":
        return resposta(texto_documentos(nick), components=componentes())
    if acao == "diploma":
        return resposta(texto_diploma(nick), components=componentes())
    if acao == "ficha":
        return resposta(texto_ficha(nick), components=componentes())
    if acao == "processos":
        return resposta(texto_ficha(nick), components=componentes())
    return resposta("Botão não reconhecido.", components=componentes())


def tratar_modal(interacao, resposta, eh_fundador):
    custom = interacao.get("data", {}).get("custom_id", "")
    campos = {}
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            campos[comp.get("custom_id", "")] = str(comp.get("value", "")).strip()
    if custom == "cartjust_modal:validar":
        return resposta(validar_documento(campos.get("codigo")),
                        components=componentes())
    return resposta("Formulário não reconhecido.")


def decidir_processo(protocolo, decisao, ator_nick, member, eh_fundador_flag):
    """Decisao do juiz (ou fundador) no Discord -> ordem para a cidade."""
    if not (_eh_justica(member, "juiz") or eh_fundador_flag):
        raise ValueError("Só o JUIZ (ou o Fundador) decide o processo.")
    protocolo = str(protocolo or "").strip().upper()
    with db() as con:
        p = con.execute("SELECT * FROM processos WHERE protocolo=?",
                        (protocolo,)).fetchone()
    if not p:
        raise ValueError("Processo não encontrado.")
    decisao = decisao.lower()
    if decisao in ("solto", "absolvido"):
        enfileirar_ordem(decisao, p["nick"], "", f"Decisão do juiz {ator_nick}",
                         protocolo)
        processar_evento([f"DISC-{protocolo}-{decisao}-{int(time.time())}",
                          decisao, p["nick"], "",
                          f"Decisão do juiz {ator_nick} no Discord", protocolo])
    elif decisao == "preventiva":
        enfileirar_ordem("prisao_preventiva", p["nick"], str(p["pena_min"] or 30),
                         f"Prisão preventiva decretada pelo juiz {ator_nick}",
                         protocolo)
    else:
        raise ValueError("Decisão inválida: solto, absolvido ou preventiva.")
    return f"⚖️ `{protocolo}` decisão **{decisao.upper()}** registrada e enviada para a cidade."
