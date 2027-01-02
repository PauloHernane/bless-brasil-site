#!/usr/bin/env python3
"""Recrutamento Bless Brasil com codigo sequencial e historico.

Integrado ao site (formularios.html), painel e Discord (aprovado pelo
Paulo em 2026-12-30). Banco em PAINEL_STATE_DIR/recrutamento.db: entra
no backup criptografado da persistencia, contador nao volta em restart.
Nao coleta senha nem dados pessoais: rejeita campos e padroes de email,
CPF, telefone e senha nas respostas.
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("RECRUTAMENTO_DB", STATE / "recrutamento.db"))
BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
# Padrao: canal privado cadastros-recebidos (so staff) do principal.
CANAL_STAFF = os.environ.get(
    "DISCORD_RECRUTAMENTO_STAFF_CHANNEL_ID", "1587818287629213756")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
CATEGORIA_FASE2 = os.environ.get(
    "DISCORD_RECRUTAMENTO_FASE2_CATEGORY_ID", "")
CANAL_PAULO = os.environ.get("DISCORD_PAULO_CHANNEL_ID", "")
# Ex.: {"BOPE":{"nome":"Comandante BOPE","role_id":"123"}}
CARGOS_FASE2 = {}
try:
    CARGOS_FASE2 = json.loads(
        os.environ.get("DISCORD_RECRUTAMENTO_CARGOS_JSON", "{}") or "{}")
except Exception:
    CARGOS_FASE2 = {}
PAPEL_PAREDE = ("https://paulohernane.github.io/bless-brasil-site/"
                "fotos/capa-servidor-1.jpg")
ORGANIZACOES = {
    "PREF", "PF", "EB", "HOSP", "NEWS", "PP", "SMT", "PMM", "PM", "BLA",
    "MEC", "ROXOS", "VERDES", "COLINA", "LITORAL", "PCDF", "PRF",
    "BOPE", "CBMDF", "ROTA",
    # Empresas de aplicativo/transporte (lideranca vendida, sem preco
    # oficial publicado; decisao e setagem so do fundador).
    "UBER", "99", "INDRIVER", "TAXI", "99FOOD",
}
# Formulario/recrutamento gratis somente para vaga sem lider.
# Prefeitura, PF, EB, Verdes e Roxos ja tem lider: nao abrem formulario.
ORGANIZACOES_COM_LIDER = {"PREF", "PF", "EB", "VERDES", "ROXOS"}
ORGANIZACOES_FORMULARIO_ABERTO = ORGANIZACOES - ORGANIZACOES_COM_LIDER
HIERARQUIAS = {"PM": ["[PM] Soldado", "[PM] Cabo", "[PM] Sargento",
                      "[PM] Tenente", "[PM] Capitão", "[PM] Coronel"],
               # ROTA: lideranca paga R$30/30 dias; formulario = interesse de membro
               "ROTA": ["[ROTA] Recruta", "[ROTA] Soldado", "[ROTA] Cabo",
                        "[ROTA] Sargento", "[ROTA] Tenente", "[ROTA] Capitão",
                        "[ROTA] Major", "[ROTA] Coronel",
                        "[ROTA] Vice-Comandante", "[ROTA] Comandante"]}
STAFF_ROLE_IDS = {
    "1586169380738441406",  # FUNDADOR
    "1586918077742714980",  # ADMINISTRADOR
    "1586021557568929875",  # MODERADOR
    "1586021561431892039",  # STAFF
}
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
PROVA_VERSAO = "lider-exigente-30"
PROVA_NOTA_MINIMA = 85.0
PROVA_BLOCO_MINIMO = 80.0
PROVA_COOLDOWN_DIAS = (7, 14, 30)
_trava = threading.Lock()

_EMAIL = re.compile(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b")
_CPF = re.compile(r"\b\d{3}[.\s-]?\d{3}[.\s-]?\d{3}[-\s]?\d{2}\b")
_TELEFONE = re.compile(r"(?:\+?55\s*)?(?:\(?\d{2}\)?\s*)?9?\d{4}[-\s]?\d{4}\b")
_CAMPOS_PROIBIDOS = {
    "senha", "password", "cpf", "rg", "telefone", "celular", "email",
    "e-mail", "endereco", "endereço", "documento",
}


class ErroRecrutamento(Exception):
    def __init__(self, mensagem, status=400):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


def _agora():
    return int(time.time())


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS recrutamento_contador(
        id INTEGER PRIMARY KEY CHECK(id=1),
        ultimo INTEGER NOT NULL DEFAULT 0);
    INSERT OR IGNORE INTO recrutamento_contador(id,ultimo) VALUES(1,0);
    CREATE TABLE IF NOT EXISTS recrutamento_candidaturas(
        codigo TEXT PRIMARY KEY,
        numero INTEGER NOT NULL UNIQUE,
        organizacao TEXT NOT NULL,
        nick TEXT NOT NULL,
        discord_user_id TEXT NOT NULL DEFAULT '',
        discord_nick TEXT NOT NULL DEFAULT '',
        respostas_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'pendente',
        criado_em INTEGER NOT NULL,
        atualizado_em INTEGER NOT NULL,
        decidido_por_id TEXT NOT NULL DEFAULT '',
        decidido_por_nome TEXT NOT NULL DEFAULT '',
        decidido_em INTEGER,
        motivo TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS idx_recrutamento_status
        ON recrutamento_candidaturas(status, criado_em DESC);
    CREATE INDEX IF NOT EXISTS idx_recrutamento_org
        ON recrutamento_candidaturas(organizacao, status, criado_em DESC);
    CREATE TABLE IF NOT EXISTS recrutamento_historico(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        codigo TEXT NOT NULL,
        evento TEXT NOT NULL,
        ator_id TEXT NOT NULL DEFAULT '',
        ator_nome TEXT NOT NULL DEFAULT '',
        detalhe TEXT NOT NULL DEFAULT '',
        criado_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_recrutamento_hist_codigo
        ON recrutamento_historico(codigo, criado_em, id);
    CREATE TABLE IF NOT EXISTS recrutamento_fase2(
        codigo TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'aguardando_call',
        cargo_nome TEXT NOT NULL DEFAULT '',
        cargo_role_id TEXT NOT NULL DEFAULT '',
        canal_texto_id TEXT NOT NULL DEFAULT '',
        canal_voz_id TEXT NOT NULL DEFAULT '',
        link_texto TEXT NOT NULL DEFAULT '',
        link_voz TEXT NOT NULL DEFAULT '',
        agendado_para TEXT NOT NULL DEFAULT '',
        convocado_por_id TEXT NOT NULL DEFAULT '',
        convocado_por_nome TEXT NOT NULL DEFAULT '',
        convocado_em INTEGER NOT NULL,
        decidido_por_id TEXT NOT NULL DEFAULT '',
        decidido_por_nome TEXT NOT NULL DEFAULT '',
        decidido_em INTEGER,
        motivo TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS recrutamento_avaliacoes(
        codigo TEXT PRIMARY KEY,
        nota_rp REAL NOT NULL,
        nota_servidor REAL NOT NULL,
        nota_organizacao REAL NOT NULL,
        nota_total REAL NOT NULL,
        critica_ok INTEGER NOT NULL DEFAULT 1,
        fraude INTEGER NOT NULL DEFAULT 0,
        aprovado INTEGER NOT NULL DEFAULT 0,
        cooldown_ate INTEGER,
        avaliado_por_id TEXT NOT NULL DEFAULT '',
        avaliado_por_nome TEXT NOT NULL DEFAULT '',
        avaliado_em INTEGER NOT NULL,
        observacao TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS recrutamento_setagem_cargo(
        codigo TEXT PRIMARY KEY,
        organizacao TEXT NOT NULL,
        cargo_nome TEXT NOT NULL DEFAULT '',
        cargo_role_id TEXT NOT NULL DEFAULT '',
        discord_user_id TEXT NOT NULL DEFAULT '',
        comando TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'aguardando_aprovacao_paulo',
        solicitado_por_id TEXT NOT NULL DEFAULT '',
        solicitado_por_nome TEXT NOT NULL DEFAULT '',
        solicitado_em INTEGER NOT NULL,
        aprovado_por_id TEXT NOT NULL DEFAULT '',
        aprovado_por_nome TEXT NOT NULL DEFAULT '',
        aprovado_em INTEGER,
        executado_em INTEGER,
        recusado_por_id TEXT NOT NULL DEFAULT '',
        recusado_por_nome TEXT NOT NULL DEFAULT '',
        recusado_em INTEGER,
        motivo TEXT NOT NULL DEFAULT '');
    """)
    return con


def _validar_texto(valor, campo, minimo=1, maximo=1500):
    texto = str(valor or "").strip()
    if len(texto) < minimo:
        raise ErroRecrutamento(f"{campo} e obrigatorio")
    if len(texto) > maximo:
        raise ErroRecrutamento(f"{campo} passou de {maximo} caracteres")
    if _EMAIL.search(texto) or _CPF.search(texto) or _TELEFONE.search(texto):
        raise ErroRecrutamento(
            "nao informe email, CPF, telefone ou outro dado pessoal")
    return texto


def _validar_respostas(respostas):
    if not isinstance(respostas, dict) or not respostas:
        raise ErroRecrutamento("respostas do formulario sao obrigatorias")
    if len(respostas) > 30:
        raise ErroRecrutamento("formulario com perguntas demais")
    limpas = {}
    for chave, valor in respostas.items():
        chave = str(chave).strip()[:80]
        if not chave or chave.lower() in _CAMPOS_PROIBIDOS:
            raise ErroRecrutamento("campo nao permitido no recrutamento")
        limpas[chave] = _validar_texto(valor, chave, 1, 1500)
    return limpas


def _fase2_publico(row):
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


def _buscar_fase2(con, codigo):
    return con.execute(
        "SELECT * FROM recrutamento_fase2 WHERE codigo=?",
        (codigo,)).fetchone()


def _buscar_setagem(con, codigo):
    return con.execute(
        "SELECT * FROM recrutamento_setagem_cargo WHERE codigo=?",
        (codigo,)).fetchone()


def _publico(row, incluir_respostas=True, fase2=None, setagem=None, avaliacao=None):
    item = {
        "codigo": row["codigo"],
        "numero": row["numero"],
        "organizacao": row["organizacao"],
        "nick": row["nick"],
        "discord_user_id": row["discord_user_id"],
        "discord_nick": row["discord_nick"],
        "status": row["status"],
        "criado_em": row["criado_em"],
        "atualizado_em": row["atualizado_em"],
        "decidido_por_id": row["decidido_por_id"],
        "decidido_por_nome": row["decidido_por_nome"],
        "decidido_em": row["decidido_em"],
        "motivo": row["motivo"],
    }
    if incluir_respostas:
        item["respostas"] = json.loads(row["respostas_json"] or "{}")
    item["fase2"] = _fase2_publico(fase2)
    item["setagem_cargo"] = _fase2_publico(setagem)
    item["avaliacao_prova"] = _fase2_publico(avaliacao)
    return item


def _historico(con, codigo, evento, ator_id="", ator_nome="", detalhe=""):
    con.execute(
        "INSERT INTO recrutamento_historico"
        "(codigo,evento,ator_id,ator_nome,detalhe,criado_em) "
        "VALUES(?,?,?,?,?,?)",
        (codigo, evento, str(ator_id or "")[:32],
         str(ator_nome or "")[:80], str(detalhe or "")[:300], _agora()))



def _buscar_avaliacao(con, codigo):
    return con.execute(
        "SELECT * FROM recrutamento_avaliacoes WHERE codigo=?",
        (codigo,)).fetchone()


def _prova_exigente(respostas):
    if len(respostas or {}) >= 30:
        return True
    return any(PROVA_VERSAO in str(k) or PROVA_VERSAO in str(v)
               for k, v in (respostas or {}).items())


def _cooldown_ativo(con, nick, discord_user_id="", discord_nick=""):
    agora = _agora()
    rows = con.execute(
        "SELECT c.nick,c.discord_user_id,c.discord_nick,a.cooldown_ate "
        "FROM recrutamento_avaliacoes a JOIN recrutamento_candidaturas c "
        "ON c.codigo=a.codigo WHERE a.cooldown_ate>? "
        "ORDER BY a.cooldown_ate DESC", (agora,)).fetchall()
    nick_l = str(nick or "").strip().lower()
    dn_l = str(discord_nick or "").strip().lower()
    for r in rows:
        if (nick_l and r["nick"].lower() == nick_l or
                discord_user_id and r["discord_user_id"] == discord_user_id or
                dn_l and r["discord_nick"].lower() == dn_l):
            return int(r["cooldown_ate"])
    return None


def _registrar_reprovacao(con, row, ator_id, ator_nome, fraude=False,
                          observacao=""):
    anteriores = con.execute(
        "SELECT COUNT(*) c FROM recrutamento_avaliacoes a "
        "JOIN recrutamento_candidaturas c ON c.codigo=a.codigo "
        "WHERE a.aprovado=0 AND a.codigo<>? AND (lower(c.nick)=lower(?) OR "
        "(?<>'' AND c.discord_user_id=?) OR "
        "(?<>'' AND lower(c.discord_nick)=lower(?)))",
        (row["codigo"], row["nick"], row["discord_user_id"],
         row["discord_user_id"], row["discord_nick"],
         row["discord_nick"])).fetchone()["c"]
    dias = 30 if fraude else PROVA_COOLDOWN_DIAS[min(anteriores, 2)]
    ate = _agora() + dias * 86400
    existente = _buscar_avaliacao(con, row["codigo"])
    if existente:
        con.execute(
            "UPDATE recrutamento_avaliacoes SET aprovado=0,fraude=?,"
            "cooldown_ate=?,avaliado_por_id=?,avaliado_por_nome=?,"
            "avaliado_em=?,observacao=? WHERE codigo=?",
            (1 if fraude else existente["fraude"], ate, str(ator_id or ""),
             ator_nome, _agora(), str(observacao or "")[:300], row["codigo"]))
    else:
        con.execute(
            "INSERT INTO recrutamento_avaliacoes(codigo,nota_rp,nota_servidor,"
            "nota_organizacao,nota_total,critica_ok,fraude,aprovado,"
            "cooldown_ate,avaliado_por_id,avaliado_por_nome,avaliado_em,"
            "observacao) VALUES(?,0,0,0,0,0,?,0,?,?,?,?,?)",
            (row["codigo"], 1 if fraude else 0, ate, str(ator_id or ""),
             ator_nome, _agora(), str(observacao or "")[:300]))
    _historico(con, row["codigo"], "cooldown_reprovacao", ator_id, ator_nome,
               f"{dias} dias; ate={ate}")
    return ate


def avaliar_prova(codigo, nota_rp, nota_servidor, nota_organizacao,
                  critica_ok=True, fraude=False, ator_id="",
                  ator_nome="", observacao=""):
    """85% total, 80% por bloco, critica eliminatoria; libera fase 2."""
    codigo = str(codigo or "").strip().upper()
    ator_nome = _validar_texto(ator_nome, "avaliador", 1, 80)
    notas = []
    for nome, valor in (("nota_rp", nota_rp),
                        ("nota_servidor", nota_servidor),
                        ("nota_organizacao", nota_organizacao)):
        try:
            valor = float(valor)
        except (TypeError, ValueError):
            raise ErroRecrutamento(f"{nome} invalida")
        if not 0 <= valor <= 100:
            raise ErroRecrutamento(f"{nome} deve ficar entre 0 e 100")
        notas.append(valor)
    total = round((notas[0] * 10 + notas[1] * 8 + notas[2] * 12) / 30, 2)
    aprovado = bool(not fraude and critica_ok and total >= PROVA_NOTA_MINIMA
                    and min(notas) >= PROVA_BLOCO_MINIMO)
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado", 404)
        if row["status"] != "pendente":
            raise ErroRecrutamento(f"candidatura ja esta {row['status']}", 409)
        con.execute(
            "INSERT OR REPLACE INTO recrutamento_avaliacoes(codigo,nota_rp,"
            "nota_servidor,nota_organizacao,nota_total,critica_ok,fraude,"
            "aprovado,cooldown_ate,avaliado_por_id,avaliado_por_nome,"
            "avaliado_em,observacao) VALUES(?,?,?,?,?,?,?,?,NULL,?,?,?,?)",
            (codigo, notas[0], notas[1], notas[2], total,
             1 if critica_ok else 0, 1 if fraude else 0,
             1 if aprovado else 0, str(ator_id or ""), ator_nome, _agora(),
             str(observacao or "")[:300]))
        if not aprovado:
            _registrar_reprovacao(con, row, ator_id, ator_nome,
                                  fraude=bool(fraude), observacao=observacao)
        _historico(con, codigo,
                   "prova_aprovada" if aprovado else "prova_reprovada",
                   ator_id, ator_nome,
                   f"total={total}; rp={notas[0]}; servidor={notas[1]}; "
                   f"org={notas[2]}; critica_ok={bool(critica_ok)}")
        avaliacao = _buscar_avaliacao(con, codigo)
        fase2 = _buscar_fase2(con, codigo)
        con.commit()
    return _publico(row, fase2=fase2, avaliacao=avaliacao)


def criar_candidatura(organizacao, nick, respostas, discord_user_id="",
                      discord_nick="", avisar_staff=True):
    organizacao = str(organizacao or "").strip().upper()
    if organizacao not in ORGANIZACOES:
        raise ErroRecrutamento("organizacao invalida")
    if organizacao in ORGANIZACOES_COM_LIDER:
        raise ErroRecrutamento(
            "organizacao com lider nao abre formulario de recrutamento", 403)
    nick = _validar_texto(nick, "nick", 2, 32)
    respostas = _validar_respostas(respostas)
    discord_user_id = str(discord_user_id or "").strip()
    if discord_user_id and not discord_user_id.isdigit():
        raise ErroRecrutamento("discord_user_id invalido")
    discord_nick = _validar_texto(discord_nick, "discord_nick", 0, 60) \
        if str(discord_nick or "").strip() else ""
    if _prova_exigente(respostas) and len(respostas) != 30:
        raise ErroRecrutamento(
            "prova exigente de lider precisa das 30 respostas")
    agora = _agora()
    with _trava, _con() as con:
        ate = _cooldown_ativo(con, nick, discord_user_id, discord_nick)
        if ate:
            raise ErroRecrutamento(
                "reprovado na prova exigente: nova candidatura liberada em "
                + time.strftime("%d/%m/%Y", time.gmtime(ate)), 403)
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "UPDATE recrutamento_contador SET ultimo=ultimo+1 WHERE id=1")
        numero = con.execute(
            "SELECT ultimo FROM recrutamento_contador WHERE id=1"
        ).fetchone()["ultimo"]
        codigo = f"BBR-REC-{numero:06d}"
        con.execute(
            "INSERT INTO recrutamento_candidaturas"
            "(codigo,numero,organizacao,nick,discord_user_id,discord_nick,"
            "respostas_json,status,criado_em,atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,'pendente',?,?)",
            (codigo, numero, organizacao, nick, discord_user_id,
             discord_nick, json.dumps(respostas, ensure_ascii=False),
             agora, agora))
        _historico(con, codigo, "criada", discord_user_id, discord_nick,
                   f"organizacao={organizacao}")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        con.commit()
    candidatura = _publico(row)
    if avisar_staff:
        candidatura["aviso_staff_enviado"] = avisar_staff_discord(candidatura)
        candidatura["aviso_candidato_enviado"] = \
            avisar_candidato_recebido_discord(candidatura)
    return candidatura


def listar_candidaturas(status="", organizacao="", limite=100):
    status = str(status or "").strip().lower()
    organizacao = str(organizacao or "").strip().upper()
    if status and status not in ("pendente", "aprovado", "recusado"):
        raise ErroRecrutamento("status invalido")
    if organizacao and organizacao not in ORGANIZACOES:
        raise ErroRecrutamento("organizacao invalida")
    sql = "SELECT * FROM recrutamento_candidaturas WHERE 1=1"
    params = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if organizacao:
        sql += " AND organizacao=?"
        params.append(organizacao)
    sql += " ORDER BY numero DESC LIMIT ?"
    params.append(max(1, min(300, int(limite))))
    with _trava, _con() as con:
        rows = con.execute(sql, params).fetchall()
        contagens = {r["status"]: r["c"] for r in con.execute(
            "SELECT status,COUNT(*) c FROM recrutamento_candidaturas "
            "GROUP BY status").fetchall()}
        fase2_por_codigo = {
            r["codigo"]: r for r in con.execute(
                "SELECT * FROM recrutamento_fase2").fetchall()}
        avaliacoes = {
            r["codigo"]: r for r in con.execute(
                "SELECT * FROM recrutamento_avaliacoes").fetchall()}
        fase2_aguardando = sum(
            1 for r in fase2_por_codigo.values()
            if r["status"] == "aguardando_call")
    return {
        "candidaturas": [
            _publico(r, fase2=fase2_por_codigo.get(r["codigo"]),
                     avaliacao=avaliacoes.get(r["codigo"]))
            for r in rows],
        "contagens": {
            "pendentes": contagens.get("pendente", 0),
            "aprovadas": contagens.get("aprovado", 0),
            "recusadas": contagens.get("recusado", 0),
            "fase2_aguardando_call": fase2_aguardando,
        },
    }


def historico_codigo(codigo):
    codigo = str(codigo or "").strip().upper()
    with _trava, _con() as con:
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        eventos = con.execute(
            "SELECT codigo,evento,ator_id,ator_nome,detalhe,criado_em "
            "FROM recrutamento_historico WHERE codigo=? "
            "ORDER BY criado_em,id", (codigo,)).fetchall()
        fase2 = _buscar_fase2(con, codigo)
        setagem = _buscar_setagem(con, codigo)
        avaliacao = _buscar_avaliacao(con, codigo)
    return {"candidatura": _publico(row, fase2=fase2, setagem=setagem,
                                     avaliacao=avaliacao),
            "historico": [dict(e) for e in eventos]}


def decidir_candidatura(codigo, aprovar, ator_id, ator_nome, motivo="",
                        avisar_candidato=True):
    codigo = str(codigo or "").strip().upper()
    ator_id = str(ator_id or "").strip()
    ator_nome = _validar_texto(ator_nome, "ator", 1, 80)
    motivo = _validar_texto(motivo, "motivo", 0, 300) \
        if str(motivo or "").strip() else ""
    agora = _agora()
    status = "aprovado" if aprovar else "recusado"
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        if row["status"] != "pendente":
            raise ErroRecrutamento(
                f"candidatura ja esta {row['status']}", 409)
        fase2 = _buscar_fase2(con, codigo)
        if fase2 and fase2["status"] == "aguardando_call":
            raise ErroRecrutamento(
                "candidatura esta na fase 2; decida pelo resultado da call",
                409)
        respostas = json.loads(row["respostas_json"] or "{}")
        avaliacao = _buscar_avaliacao(con, codigo)
        if aprovar and _prova_exigente(respostas) and not (
                avaliacao and avaliacao["aprovado"]):
            raise ErroRecrutamento(
                "prova exigente nao aprovada: corrija 85% total, 80% por "
                "bloco e questao critica antes de aprovar", 409)
        if not aprovar and _prova_exigente(respostas):
            _registrar_reprovacao(con, row, ator_id, ator_nome,
                                  observacao=motivo)
        con.execute(
            "UPDATE recrutamento_candidaturas SET status=?,"
            "atualizado_em=?,decidido_por_id=?,decidido_por_nome=?,"
            "decidido_em=?,motivo=? WHERE codigo=? AND status='pendente'",
            (status, agora, ator_id, ator_nome, agora, motivo, codigo))
        _historico(con, codigo, status, ator_id, ator_nome, motivo)
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        con.commit()
    candidatura = _publico(row)
    if avisar_candidato:
        candidatura["aviso_candidato_enviado"] = \
            avisar_candidato_discord(candidatura)
    return candidatura


def vincular_discord(codigo, discord_user_id, ator_id, ator_nome,
                     discord_nick=""):
    """Staff vincula o Discord do candidato (conferido) para avisos,
    fase 2 e setagem. Registra no historico do codigo."""
    codigo = str(codigo or "").strip().upper()
    discord_user_id = str(discord_user_id or "").strip()
    if not discord_user_id.isdigit():
        raise ErroRecrutamento("discord_user_id invalido")
    ator_nome = _validar_texto(ator_nome, "ator", 1, 80)
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        con.execute(
            "UPDATE recrutamento_candidaturas SET discord_user_id=?,"
            "discord_nick=CASE WHEN ?<>'' THEN ? ELSE discord_nick END,"
            "atualizado_em=? WHERE codigo=?",
            (discord_user_id, str(discord_nick or "")[:60],
             str(discord_nick or "")[:60], _agora(), codigo))
        _historico(con, codigo, "discord_vinculado", ator_id, ator_nome,
                   "vinculo conferido pela staff")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        fase2 = _buscar_fase2(con, codigo)
        setagem = _buscar_setagem(con, codigo)
        con.commit()
    return _publico(row, fase2=fase2, setagem=setagem)


def _cargo_fase2(organizacao, cargo_nome="", cargo_role_id=""):
    config = CARGOS_FASE2.get(organizacao) or {}
    if isinstance(config, str):
        config = {"role_id": config}
    nome = str(cargo_nome or config.get("nome") or
               f"Recrutador {organizacao}").strip()[:80]
    role_id = str(cargo_role_id or config.get("role_id") or "").strip()
    if role_id and not role_id.isdigit():
        raise ErroRecrutamento("cargo_role_id invalido")
    return nome, role_id


def _slug_canal(texto):
    slug = re.sub(r"[^a-z0-9]+", "-", str(texto).lower()).strip("-")
    return slug[:40] or "candidato"


def _overwrites_fechados(candidatura, cargo_role_id, voz=False):
    """Canal fechado: so candidato, cargo especifico e staff."""
    permitir = 1024 | 65536 | (1048576 | 2097152 if voz else 2048)
    overwrites = [{"id": GUILD_ID, "type": 0, "allow": "0", "deny": "1024"}]
    if candidatura.get("discord_user_id"):
        overwrites.append({
            "id": candidatura["discord_user_id"], "type": 1,
            "allow": str(permitir), "deny": "0"})
    cargos = set(STAFF_ROLE_IDS)
    if cargo_role_id:
        cargos.add(cargo_role_id)
    for role_id in sorted(cargos):
        overwrites.append({
            "id": role_id, "type": 0,
            "allow": str(permitir), "deny": "0"})
    return overwrites


def criar_canais_fase2_discord(candidatura, cargo_role_id):
    """Cria texto+voz fechados e devolve ids/links. Exige bot+guild."""
    if not BOT_TOKEN or not GUILD_ID:
        raise ErroRecrutamento(
            "fase 2 sem DISCORD_BOT_TOKEN/DISCORD_GUILD_ID configurado", 503)
    if not candidatura.get("discord_user_id"):
        raise ErroRecrutamento(
            "candidato sem Discord vinculado para a call da fase 2", 409)
    base = (f"{_slug_canal(candidatura['nick'])}-"
            f"{candidatura['codigo'].lower()}")
    criados = {}
    for chave, tipo, nome, voz in (
            ("texto", 0, f"🔒・fase2-{base}", False),
            ("voz", 2, f"🎙️ Fase 2 • {candidatura['nick']} • "
                      f"{candidatura['codigo']}", True)):
        corpo = {
            "name": nome[:100], "type": tipo,
            "topic": (f"Recrutamento fase 2 • {candidatura['nick']} • "
                      f"{candidatura['codigo']} • canal fechado"),
            "permission_overwrites": _overwrites_fechados(
                candidatura, cargo_role_id, voz=voz),
        }
        if CATEGORIA_FASE2:
            corpo["parent_id"] = CATEGORIA_FASE2
        canal = _rest("POST", f"/guilds/{GUILD_ID}/channels", corpo)
        criados[chave] = str(canal["id"])
    return {
        "canal_texto_id": criados["texto"],
        "canal_voz_id": criados["voz"],
        "link_texto": f"https://discord.com/channels/{GUILD_ID}/{criados['texto']}",
        "link_voz": f"https://discord.com/channels/{GUILD_ID}/{criados['voz']}",
    }


def convocar_fase2(codigo, ator_id, ator_nome, cargo_nome="",
                   cargo_role_id="", agendado_para="",
                   criar_canais=True, avisar=True):
    """Convoca para call de audio com cargo especifico, mesmo codigo."""
    codigo = str(codigo or "").strip().upper()
    ator_nome = _validar_texto(ator_nome, "ator", 1, 80)
    agendado_para = _validar_texto(agendado_para, "agendado_para", 0, 80) \
        if str(agendado_para or "").strip() else ""
    with _trava, _con() as con:
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        if row["status"] != "pendente":
            raise ErroRecrutamento(
                f"candidatura ja esta {row['status']}", 409)
        respostas = json.loads(row["respostas_json"] or "{}")
        avaliacao = _buscar_avaliacao(con, codigo)
        if _prova_exigente(respostas) and not (
                avaliacao and avaliacao["aprovado"]):
            raise ErroRecrutamento(
                "fase 2 em call so depois da prova exigente aprovada "
                "(85% total, 80% por bloco, critica ok)", 409)
        existente = _buscar_fase2(con, codigo)
        if existente and existente["status"] == "aguardando_call":
            raise ErroRecrutamento("fase 2 ja convocada para este codigo", 409)
        candidatura = _publico(row)
    nome_cargo, role_id = _cargo_fase2(
        candidatura["organizacao"], cargo_nome, cargo_role_id)
    canais = {"canal_texto_id": "", "canal_voz_id": "",
              "link_texto": "", "link_voz": ""}
    if criar_canais:
        canais = criar_canais_fase2_discord(candidatura, role_id)
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "INSERT OR REPLACE INTO recrutamento_fase2"
            "(codigo,status,cargo_nome,cargo_role_id,canal_texto_id,"
            "canal_voz_id,link_texto,link_voz,agendado_para,"
            "convocado_por_id,convocado_por_nome,convocado_em) "
            "VALUES(?,'aguardando_call',?,?,?,?,?,?,?,?,?,?)",
            (codigo, nome_cargo, role_id, canais["canal_texto_id"],
             canais["canal_voz_id"], canais["link_texto"],
             canais["link_voz"], agendado_para, str(ator_id or ""),
             ator_nome, agora))
        con.execute(
            "UPDATE recrutamento_candidaturas SET atualizado_em=? "
            "WHERE codigo=?", (agora, codigo))
        _historico(con, codigo, "fase2_convocado", ator_id, ator_nome,
                   f"cargo={nome_cargo}; call={canais['link_voz']}")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        fase2 = _buscar_fase2(con, codigo)
        con.commit()
    candidatura = _publico(row, fase2=fase2)
    if avisar:
        candidatura["aviso_admin_fase2_enviado"] = \
            avisar_admin_fase2_discord(candidatura)
        candidatura["aviso_candidato_fase2_enviado"] = \
            avisar_candidato_fase2_discord(candidatura)
        if canais["canal_texto_id"]:
            candidatura["aviso_canal_fase2_enviado"] = \
                avisar_canal_fase2_discord(candidatura)
    return candidatura


def decidir_fase2(codigo, aprovar, ator_id, ator_nome, motivo="",
                  avisar_candidato=True, fechar_canais=True):
    """Resultado da call no MESMO codigo; fecha os canais privados."""
    codigo = str(codigo or "").strip().upper()
    ator_nome = _validar_texto(ator_nome, "ator", 1, 80)
    motivo = _validar_texto(motivo, "motivo", 0, 300) \
        if str(motivo or "").strip() else ""
    agora = _agora()
    status = "aprovado" if aprovar else "recusado"
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        fase2 = _buscar_fase2(con, codigo)
        if not fase2 or fase2["status"] != "aguardando_call":
            raise ErroRecrutamento(
                "fase 2 nao esta aguardando resultado da call", 409)
        con.execute(
            "UPDATE recrutamento_fase2 SET status=?,decidido_por_id=?,"
            "decidido_por_nome=?,decidido_em=?,motivo=? WHERE codigo=?",
            (status, str(ator_id or ""), ator_nome, agora, motivo, codigo))
        con.execute(
            "UPDATE recrutamento_candidaturas SET status=?,"
            "atualizado_em=?,decidido_por_id=?,decidido_por_nome=?,"
            "decidido_em=?,motivo=? WHERE codigo=?",
            (status, agora, str(ator_id or ""), ator_nome, agora,
             motivo, codigo))
        if not aprovar:
            _registrar_reprovacao(con, row, ator_id, ator_nome,
                                  observacao=motivo)
        _historico(con, codigo, f"fase2_{status}", ator_id, ator_nome, motivo)
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        fase2 = _buscar_fase2(con, codigo)
        con.commit()
    candidatura = _publico(row, fase2=fase2)
    if fechar_canais:
        candidatura["canais_fase2_fechados"] = \
            fechar_canais_fase2_discord(candidatura)
    if avisar_candidato:
        candidatura["aviso_candidato_enviado"] = \
            avisar_candidato_discord(candidatura)
    return candidatura


def _embed(titulo, descricao, cor=0x7C3AED, campos=None):
    embed = {"title": titulo, "description": descricao, "color": cor,
             "image": {"url": PAPEL_PAREDE},
             "footer": {"text": "Bless Brasil • Recrutamento"}}
    if campos:
        embed["fields"] = campos
    return embed


def payload_staff(candidatura):
    """Mensagem staff com botoes; sem respostas completas no canal."""
    codigo = candidatura["codigo"]
    mencao = (f"<@{candidatura['discord_user_id']}>"
              if candidatura.get("discord_user_id") else
              candidatura.get("discord_nick") or "sem Discord vinculado")
    return {
        "embeds": [_embed(
            "📝 Nova candidatura de recrutamento",
            f"Código `{codigo}` • {mencao}",
            campos=[
                {"name": "Nick", "value": candidatura["nick"],
                 "inline": True},
                {"name": "Organização",
                 "value": candidatura["organizacao"], "inline": True},
                {"name": "Status", "value": candidatura["status"],
                 "inline": True},
                {"name": "Documentação",
                 "value": (f"{len(candidatura.get('respostas') or {})} "
                           "respostas recebidas — prova exigente: corrigir "
                           "no painel (85% total, 80% por bloco, critica "
                           "eliminatoria) antes da fase 2 em call."),
                 "inline": False},
            ])],
        "components": [{"type": 1, "components": [
            {"type": 2, "style": 3, "label": "✅ Aprovar",
             "custom_id": f"bbr_recrutamento_aprovar:{codigo}"},
            {"type": 2, "style": 4, "label": "❌ Recusar",
             "custom_id": f"bbr_recrutamento_recusar:{codigo}"},
            {"type": 2, "style": 2, "label": "📋 Histórico",
             "custom_id": f"bbr_recrutamento_historico:{codigo}"},
        ]}, {"type": 1, "components": [
            {"type": 2, "style": 1, "label": "🎙️ Fase 2 / Call",
             "custom_id": f"bbr_recrutamento_fase2_convocar:{codigo}"},
        ]}],
        "allowed_mentions": {"parse": []},
    }


def payload_candidato(candidatura):
    aprovado = candidatura["status"] == "aprovado"
    texto = (
        f"{'✅' if aprovado else '❌'} Sua candidatura "
        f"`{candidatura['codigo']}` para **{candidatura['organizacao']}** "
        f"foi **{'aprovada' if aprovado else 'recusada'}**.\n"
        f"Decisão de: {candidatura['decidido_por_nome']}")
    if candidatura.get("motivo"):
        texto += f"\nMotivo: {candidatura['motivo']}"
    texto += "\n\nA equipe nunca pede senha nem dados pessoais."
    return {"embeds": [_embed("📝 Resultado do recrutamento", texto,
                              0x22C55E if aprovado else 0xEF4444)],
            "allowed_mentions": {"parse": []}}


def _rest(metodo, caminho, corpo=None):
    if not BOT_TOKEN:
        raise ValueError("sem DISCORD_BOT_TOKEN")
    token = BOT_TOKEN if BOT_TOKEN.startswith("Bot ") else "Bot " + BOT_TOKEN
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}", data=dados, method=metodo)
    req.add_header("Authorization", token)
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    if dados:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def avisar_staff_discord(candidatura):
    if not BOT_TOKEN or not CANAL_STAFF:
        return False
    try:
        _rest("POST", f"/channels/{CANAL_STAFF}/messages",
              payload_staff(candidatura))
        return True
    except Exception:
        return False


def avisar_candidato_discord(candidatura):
    user_id = str(candidatura.get("discord_user_id") or "")
    if not BOT_TOKEN or not user_id:
        return False
    try:
        canal = _rest("POST", "/users/@me/channels",
                      {"recipient_id": user_id})
        _rest("POST", f"/channels/{canal['id']}/messages",
              payload_candidato(candidatura))
        return True
    except Exception:
        return False


def payload_candidato_recebido(candidatura):
    texto = (
        f"✅ Recebemos seu cadastro de recrutamento!\n"
        f"Código: `{candidatura['codigo']}` • Organização/empresa: "
        f"**{candidatura['organizacao']}** • Status: **pendente**\n\n"
        "Condições: candidatar não garante cargo; a decisão final é do "
        "fundador Paulo. Líder novo só é setado com 10 pessoas entrando "
        "com ele (líder + 10 = 11), na ordem Discord → site → jogo. "
        "Organização/empresa paga vale R$ 30 por 30 dias (renovar até "
        "o dia 29). Prova exigente de 30 questões: mínimo 85% no total, "
        "80% em cada bloco e questão crítica eliminatória. Aprovado na "
        "prova, você é chamado para a fase 2 em call. Reprovação gera "
        "espera de 7, 14 ou 30 dias.\n\n"
        "Guarde seu código. A equipe nunca pede senha nem dados pessoais.")
    return {"embeds": [_embed("📝 Cadastro recebido — Bless Brasil", texto)],
            "allowed_mentions": {"parse": []}}


def avisar_candidato_recebido_discord(candidatura):
    user_id = str(candidatura.get("discord_user_id") or "")
    if not BOT_TOKEN or not user_id:
        return False
    try:
        canal = _rest("POST", "/users/@me/channels",
                      {"recipient_id": user_id})
        _rest("POST", f"/channels/{canal['id']}/messages",
              payload_candidato_recebido(candidatura))
        return True
    except Exception:
        return False


def _botoes_fase2(codigo):
    return [{"type": 1, "components": [
        {"type": 2, "style": 3, "label": "✅ Aprovar fase 2",
         "custom_id": f"bbr_recrutamento_fase2_aprovar:{codigo}"},
        {"type": 2, "style": 4, "label": "❌ Recusar fase 2",
         "custom_id": f"bbr_recrutamento_fase2_recusar:{codigo}"},
        {"type": 2, "style": 2, "label": "🏷️ Preparar setagem",
         "custom_id": f"bbr_recrutamento_setagem_preparar:{codigo}"},
        {"type": 2, "style": 2, "label": "📋 Histórico",
         "custom_id": f"bbr_recrutamento_historico:{codigo}"},
    ]}]


def payload_admin_fase2(candidatura):
    """Admin avisado: nome do candidato, codigo, cargo e links."""
    fase2 = candidatura.get("fase2") or {}
    codigo = candidatura["codigo"]
    role_id = fase2.get("cargo_role_id") or ""
    mencao_cargo = f"<@&{role_id}>" if role_id else fase2.get("cargo_nome", "")
    texto = (
        f"{mencao_cargo} 🎙️ **Fase 2 — call de áudio**\n"
        f"Candidato: **{candidatura['nick']}** "
        f"(<@{candidatura.get('discord_user_id')}>)\n"
        f"Código: `{codigo}` • Organização/facção: "
        f"**{candidatura['organizacao']}**\n"
        f"Cargo específico: **{fase2.get('cargo_nome', '')}**\n"
        f"Canal fechado: {fase2.get('link_texto') or '—'}\n"
        f"Call de áudio: {fase2.get('link_voz') or '—'}")
    if fase2.get("agendado_para"):
        texto += f"\nAgendado: {fase2['agendado_para']}"
    return {
        "content": texto,
        "embeds": [_embed("🎙️ Recrutamento fase 2", texto)],
        "components": _botoes_fase2(codigo),
        "allowed_mentions": {
            "parse": [],
            "roles": [role_id] if role_id else [],
            "users": [candidatura["discord_user_id"]]
            if candidatura.get("discord_user_id") else [],
        },
    }


def payload_candidato_fase2(candidatura):
    fase2 = candidatura.get("fase2") or {}
    texto = (
        f"🎙️ Você passou para a **fase 2** do recrutamento "
        f"**{candidatura['organizacao']}**.\n"
        f"Código: `{candidatura['codigo']}`\n"
        f"Entre no canal fechado: {fase2.get('link_texto') or '—'}\n"
        f"Call de áudio: {fase2.get('link_voz') or '—'}\n"
        f"Quem chama: {fase2.get('cargo_nome', 'staff da organização')}.")
    if fase2.get("agendado_para"):
        texto += f"\nAgendado: {fase2['agendado_para']}"
    texto += "\n\nA equipe nunca pede senha nem dados pessoais."
    return {"embeds": [_embed("🎙️ Fase 2 — call de áudio", texto)],
            "allowed_mentions": {"parse": []}}


def avisar_admin_fase2_discord(candidatura):
    if not BOT_TOKEN or not CANAL_STAFF:
        return False
    try:
        _rest("POST", f"/channels/{CANAL_STAFF}/messages",
              payload_admin_fase2(candidatura))
        return True
    except Exception:
        return False


def avisar_candidato_fase2_discord(candidatura):
    user_id = str(candidatura.get("discord_user_id") or "")
    if not BOT_TOKEN or not user_id:
        return False
    try:
        canal = _rest("POST", "/users/@me/channels",
                      {"recipient_id": user_id})
        _rest("POST", f"/channels/{canal['id']}/messages",
              payload_candidato_fase2(candidatura))
        return True
    except Exception:
        return False


def avisar_canal_fase2_discord(candidatura):
    fase2 = candidatura.get("fase2") or {}
    canal_id = fase2.get("canal_texto_id") or ""
    if not BOT_TOKEN or not canal_id:
        return False
    try:
        _rest("POST", f"/channels/{canal_id}/messages",
              payload_admin_fase2(candidatura))
        return True
    except Exception:
        return False


def fechar_canais_fase2_discord(candidatura):
    """Trava texto/voz apos resultado; nao apaga historico."""
    fase2 = candidatura.get("fase2") or {}
    if not BOT_TOKEN:
        return False
    ok = True
    for canal_id, voz in ((fase2.get("canal_texto_id"), False),
                          (fase2.get("canal_voz_id"), True)):
        if not canal_id:
            continue
        try:
            overwrites = _overwrites_fechados(
                candidatura, fase2.get("cargo_role_id", ""), voz=voz)
            # Candidato perde enviar/falar depois do resultado.
            for ow in overwrites:
                if ow["id"] == candidatura.get("discord_user_id"):
                    ow["allow"] = str(1024 | 65536)
                    ow["deny"] = str(2048 | 1048576 | 2097152)
            _rest("PATCH", f"/channels/{canal_id}",
                  {"permission_overwrites": overwrites})
        except Exception:
            ok = False
    return ok


def comando_setagem(candidatura, cargo_nome, cargo_role_id):
    """Comando funcional pronto para Paulo conferir; nao executa sozinho."""
    return (
        f"/setar-cargo codigo:{candidatura['codigo']} "
        f"usuario:<@{candidatura.get('discord_user_id')}> "
        f"organizacao:{candidatura['organizacao']} "
        f"cargo:<@&{cargo_role_id}> ({cargo_nome})")


def payload_paulo_setagem(candidatura):
    setagem = candidatura.get("setagem_cargo") or {}
    codigo = candidatura["codigo"]
    texto = (
        f"👑 **Paulo, confira antes de setar**\n"
        f"Candidato: **{candidatura['nick']}** "
        f"(<@{candidatura.get('discord_user_id')}>)\n"
        f"Código: `{codigo}` • Organização/facção: "
        f"**{candidatura['organizacao']}**\n"
        f"Cargo: **{setagem.get('cargo_nome', '')}** "
        f"(<@&{setagem.get('cargo_role_id', '')}>)\n"
        f"Solicitado por: {setagem.get('solicitado_por_nome', '')}\n"
        f"Comando pronto:\n```\n{setagem.get('comando', '')}\n```\n"
        "Nada foi setado ainda. Só executa se você aprovar.")
    return {
        "content": texto,
        "embeds": [_embed("🏷️ Setagem de cargo — aprovação do Paulo", texto)],
        "components": [{"type": 1, "components": [
            {"type": 2, "style": 3, "label": "✅ Aprovar e setar",
             "custom_id": f"bbr_recrutamento_setar_aprovar:{codigo}"},
            {"type": 2, "style": 4, "label": "❌ Recusar setagem",
             "custom_id": f"bbr_recrutamento_setar_recusar:{codigo}"},
            {"type": 2, "style": 2, "label": "📋 Histórico",
             "custom_id": f"bbr_recrutamento_historico:{codigo}"},
        ]}],
        "allowed_mentions": {"parse": []},
    }


def avisar_paulo_setagem_discord(candidatura):
    if not BOT_TOKEN:
        return False
    try:
        if CANAL_PAULO:
            canal_id = CANAL_PAULO
        else:
            canal = _rest("POST", "/users/@me/channels",
                          {"recipient_id": OWNER_ID})
            canal_id = canal["id"]
        _rest("POST", f"/channels/{canal_id}/messages",
              payload_paulo_setagem(candidatura))
        return True
    except Exception:
        return False


# --- Setagem ligada (regra de Paulo, 2027-01-01) -------------------------
# Pessoa setada no painel/Discord por Paulo so recebe posse/lideranca
# depois de confirmar, com o MESMO nick: logou na cidade, cadastro
# completo e registrado na cidade (Contas/<nick>.ini). Aprovado por
# Paulo: Discord -> site -> jogo (fila.ini p/ filterscript conferir de
# novo e setar OrgLider + Lider da organizacao).
ORG_ID_CIDADE = {"PREF": 1, "PP": 2, "SMT": 3, "PMM": 4, "CBMDF": 5,
                 "EB": 6, "BOPE": 7, "PM": 8, "PRF": 9, "PCDF": 10,
                 "ROXOS": 11, "VERDES": 13, "MEC": 14, "COLINA": 15,
                 "PF": 39, "LITORAL": 41, "HOSP": 42, "NEWS": 43,
                 "BLA": 49, "UBER": 60, "99": 61, "INDRIVER": 62,
                 "TAXI": 63, "99FOOD": 64, "ROTA": 65}
OPT_KEY = os.environ.get("OPTIKLINK_API_KEY", "")
OPT_SERVER = os.environ.get("OPTIKLINK_SERVER_ID", "dc741216")


def _optik_arquivo(metodo, arquivo, conteudo=None):
    if not OPT_KEY:
        raise ErroRecrutamento(
            "sem acesso ao servidor da cidade para conferir a setagem", 503)
    from urllib.parse import quote as _q
    url = ("https://control.optiklink.net/api/client/servers/"
           f"{OPT_SERVER}/files/"
           + ("contents" if metodo == "GET" else "write")
           + f"?file={_q(arquivo)}")
    req = urllib.request.Request(
        url, method=metodo,
        data=conteudo.encode() if conteudo is not None else None,
        headers={"Authorization": f"Bearer {OPT_KEY}",
                 "Accept": "application/json",
                 "Content-Type": "text/plain"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def _trava_cidade(nick):
    """Os 3 itens de Paulo. Retorna pendencias (vazio = liberado).
    Senha nunca e lida: so a presenca das chaves conta."""
    if not re.match(r"^[A-Za-z0-9_\.\[\]\(\)]{3,24}$", str(nick or "")):
        return ["nick invalido para conferir na cidade"]
    try:
        texto = _optik_arquivo("GET", f"/scriptfiles/Contas/{nick}.ini")
    except ErroRecrutamento:
        raise
    except Exception as exc:
        codigo_http = getattr(exc, "code", None)
        if codigo_http in (401, 403):
            raise ErroRecrutamento(
                "chave OptikLink do painel recusada: nao deu para "
                "conferir a cidade (atualizar OPTIKLINK_API_KEY no "
                "Render); nada foi setado", 503)
        return [f"nao registrado na cidade: sem conta {nick} "
                "(precisa logar na cidade com esse nome e completar "
                "o cadastro antes da posse)"]
    chaves = {linha.split("=", 1)[0].strip()
              for linha in texto.splitlines() if "=" in linha}
    pendencias = []
    faltando = [c for c in ("Senha", "Level", "Dinheiro")
                if c not in chaves]
    if faltando:
        pendencias.append("cadastro incompleto na cidade: falta "
                          + ", ".join(faltando))
    if "UltimoLogin" not in chaves:
        pendencias.append("ainda nao logou na cidade com esse nome")
    return pendencias


def _conferir_trava_setagem(row):
    pendencias = _trava_cidade(row["nick"])
    if pendencias:
        raise ErroRecrutamento(
            "trava da setagem (nada setado): " + "; ".join(pendencias),
            409)


def _ordem_jogo_setagem(row, codigo, cargo_nome=""):
    """Escreve a ordem na fila da cidade; filterscript confere de novo."""
    org_id = ORG_ID_CIDADE.get(row["organizacao"], 0)
    if not org_id:
        return "sem_org_cidade"
    ini = ("[setagem]\n"
           f"codigo={codigo}\n"
           f"nick={row['nick']}\n"
           f"organizacao={row['organizacao']}\n"
           f"org_id={org_id}\n"
           f"discord_user_id={row['discord_user_id']}\n"
           f"cargo={cargo_nome}\n"
           "origem=painel\n"
           "acao=setar_lider\n")
    _optik_arquivo("POST", "/scriptfiles/SetagemLideranca/fila.ini", ini)
    return "ordem_enviada"


def preparar_setagem_cargo(codigo, solicitado_por_id, solicitado_por_nome,
                           cargo_nome="", cargo_role_id="",
                           avisar_paulo=True):
    """Prepara comando e manda ao Paulo. NUNCA seta automaticamente."""
    codigo = str(codigo or "").strip().upper()
    solicitado_por_nome = _validar_texto(
        solicitado_por_nome, "solicitante", 1, 80)
    agora = _agora()
    with _trava, _con() as con:
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        if row["status"] == "recusado":
            raise ErroRecrutamento(
                "protecao: candidatura recusada nao recebe cargo", 409)
        if row["status"] != "aprovado":
            raise ErroRecrutamento(
                "cargo so depois da candidatura aprovada", 409)
        if not row["discord_user_id"]:
            raise ErroRecrutamento(
                "candidato sem Discord vinculado para setar cargo", 409)
        _conferir_trava_setagem(row)
        existente = _buscar_setagem(con, codigo)
        if existente and existente["status"] in (
                "aguardando_aprovacao_paulo", "executado"):
            raise ErroRecrutamento(
                f"setagem ja esta {existente['status']}", 409)
        fase2 = _buscar_fase2(con, codigo)
        candidatura = _publico(row, fase2=fase2)
        nome_cargo, role_id = _cargo_fase2(
            row["organizacao"],
            cargo_nome or (fase2["cargo_nome"] if fase2 else ""),
            cargo_role_id or (fase2["cargo_role_id"] if fase2 else ""))
        if not role_id:
            raise ErroRecrutamento(
                "cargo_role_id obrigatorio para preparar a setagem", 400)
        comando = comando_setagem(candidatura, nome_cargo, role_id)
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "INSERT OR REPLACE INTO recrutamento_setagem_cargo"
            "(codigo,organizacao,cargo_nome,cargo_role_id,discord_user_id,"
            "comando,status,solicitado_por_id,solicitado_por_nome,"
            "solicitado_em) VALUES(?,?,?,?,?,?,'aguardando_aprovacao_paulo',"
            "?,?,?)",
            (codigo, row["organizacao"], nome_cargo, role_id,
             row["discord_user_id"], comando, str(solicitado_por_id or ""),
             solicitado_por_nome, agora))
        _historico(con, codigo, "setagem_preparada", solicitado_por_id,
                   solicitado_por_nome,
                   f"cargo={nome_cargo}; aguardando aprovacao do Paulo")
        setagem = _buscar_setagem(con, codigo)
        con.commit()
    candidatura = _publico(row, fase2=fase2, setagem=setagem)
    if avisar_paulo:
        candidatura["aviso_paulo_setagem_enviado"] = \
            avisar_paulo_setagem_discord(candidatura)
    return candidatura


GUILDS_SETAGEM = [g for g in dict.fromkeys([
    GUILD_ID,
    os.environ.get("DISCORD_ORGS_GUILD_ID", "1587470507249508506"),
]) if g]


def _executar_setagem_discord(setagem):
    """Cargo da organizacao pode viver no principal ou em Organizacoes;
    tenta os dois (404 = membro/cargo nao esta naquele servidor)."""
    if not BOT_TOKEN or not GUILDS_SETAGEM:
        raise ErroRecrutamento("sem bot/guild para setar cargo", 503)
    ultimo = None
    for guild in GUILDS_SETAGEM:
        try:
            _rest("PUT",
                  f"/guilds/{guild}/members/{setagem['discord_user_id']}"
                  f"/roles/{setagem['cargo_role_id']}")
            return guild
        except Exception as exc:
            ultimo = exc
            if getattr(exc, "code", None) not in (404,):
                raise
    raise ErroRecrutamento(
        "cargo/membro nao encontrado no Discord principal nem em "
        "Organizacoes; nada foi setado", 404) from ultimo


def aprovar_setagem_cargo(codigo, aprovado_por_id, aprovado_por_nome,
                          executar=True):
    """So Paulo aprova; so entao seta. Registra codigo/quem/quando."""
    codigo = str(codigo or "").strip().upper()
    if str(aprovado_por_id or "") != OWNER_ID:
        raise ErroRecrutamento(
            "so o Paulo aprova a setagem de cargo", 403)
    aprovado_por_nome = _validar_texto(aprovado_por_nome, "aprovador", 1, 80)
    agora = _agora()
    with _trava, _con() as con:
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        if row["status"] != "aprovado":
            raise ErroRecrutamento(
                "protecao: candidatura nao aprovada nao recebe cargo", 409)
        setagem = _buscar_setagem(con, codigo)
        if not setagem:
            raise ErroRecrutamento("setagem nao preparada", 404)
        if setagem["status"] != "aguardando_aprovacao_paulo":
            raise ErroRecrutamento(
                f"setagem ja esta {setagem['status']}", 409)
        fase2 = _buscar_fase2(con, codigo)
        setagem_dict = _fase2_publico(setagem)
    _conferir_trava_setagem(row)
    ordem_jogo = "nao_executado"
    if executar:
        _executar_setagem_discord(setagem_dict)
        ordem_jogo = _ordem_jogo_setagem(
            row, codigo, setagem_dict.get("cargo_nome", ""))
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "UPDATE recrutamento_setagem_cargo SET status=?,"
            "aprovado_por_id=?,aprovado_por_nome=?,aprovado_em=?,"
            "executado_em=? WHERE codigo=?",
            ("executado" if executar else "aprovado_paulo",
             str(aprovado_por_id), aprovado_por_nome, agora,
             agora if executar else None, codigo))
        _historico(con, codigo, "setagem_aprovada_paulo",
                   aprovado_por_id, aprovado_por_nome,
                   f"cargo={setagem_dict['cargo_nome']}")
        if executar:
            _historico(con, codigo, "setagem_executada",
                       aprovado_por_id, aprovado_por_nome,
                       f"cargo={setagem_dict['cargo_nome']}")
            _historico(con, codigo, "setagem_jogo",
                       aprovado_por_id, aprovado_por_nome,
                       f"nick={row['nick']}; ordem={ordem_jogo}")
        setagem = _buscar_setagem(con, codigo)
        con.commit()
    return _publico(row, fase2=fase2, setagem=setagem)


def recusar_setagem_cargo(codigo, recusado_por_id, recusado_por_nome,
                          motivo=""):
    """Recusa do Paulo trava a setagem; nada e executado."""
    codigo = str(codigo or "").strip().upper()
    if str(recusado_por_id or "") != OWNER_ID:
        raise ErroRecrutamento("so o Paulo recusa a setagem de cargo", 403)
    recusado_por_nome = _validar_texto(recusado_por_nome, "recusador", 1, 80)
    motivo = _validar_texto(motivo, "motivo", 0, 300) \
        if str(motivo or "").strip() else ""
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroRecrutamento("codigo nao encontrado: confira o codigo BBR-REC-000000 ou peca nova candidatura", 404)
        setagem = _buscar_setagem(con, codigo)
        if not setagem or setagem["status"] != "aguardando_aprovacao_paulo":
            raise ErroRecrutamento(
                "setagem nao esta aguardando aprovacao", 409)
        con.execute(
            "UPDATE recrutamento_setagem_cargo SET status='recusado',"
            "recusado_por_id=?,recusado_por_nome=?,recusado_em=?,motivo=? "
            "WHERE codigo=?",
            (str(recusado_por_id), recusado_por_nome, agora, motivo, codigo))
        _historico(con, codigo, "setagem_recusada", recusado_por_id,
                   recusado_por_nome, motivo)
        fase2 = _buscar_fase2(con, codigo)
        setagem = _buscar_setagem(con, codigo)
        con.commit()
    return _publico(row, fase2=fase2, setagem=setagem)


def _eh_staff(interacao):
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    if str(user.get("id", "")) == OWNER_ID:
        return True
    cargos = set((interacao.get("member") or {}).get("roles") or [])
    permissoes = int((interacao.get("member") or {}).get("permissions") or 0)
    return bool(cargos & STAFF_ROLE_IDS) or bool(permissoes & 0x8)


def _resposta(texto):
    return {"type": 4, "data": {"content": texto, "flags": 64,
                                "allowed_mentions": {"parse": []}}}



def _eh_cargo_fase2(interacao, codigo):
    cargos = set((interacao.get("member") or {}).get("roles") or [])
    with _trava, _con() as con:
        fase2 = _buscar_fase2(con, codigo)
    return bool(fase2 and fase2["cargo_role_id"]
                and fase2["cargo_role_id"] in cargos)


def _normalizar_codigo(bruto):
    """Aceita BBR-REC-1 / bbr-rec-000001 e devolve BBR-REC-000001."""
    m = re.search(r"BBR-REC-(\d{1,6})", str(bruto or "").upper())
    return f"BBR-REC-{int(m.group(1)):06d}" if m else str(
        bruto or "").strip().upper()


def _reconstruir_da_mensagem(interacao, codigo):
    """Botao antigo com banco zerado (redeploy Render): recria a
    candidatura a partir do embed da propria mensagem do botao, em vez
    de responder 'codigo nao encontrado'. So staff/Paulo chama isto
    (ver tratar_interacao). Contador avanca para nao repetir codigo."""
    m = re.fullmatch(r"BBR-REC-(\d{6})", codigo or "")
    if not m:
        return False
    numero = int(m.group(1))
    msg = interacao.get("message") or {}
    campos = {}
    descricao = ""
    for embed in msg.get("embeds") or []:
        descricao += str(embed.get("description") or "") + "\n"
        for campo in embed.get("fields") or []:
            campos[str(campo.get("name") or "").strip().lower()] = str(
                campo.get("value") or "").strip()
    nick = (campos.get("nick") or "Candidato")[:32]
    org = (campos.get("organização") or campos.get("organizacao")
           or "").strip().upper()
    if org not in ORGANIZACOES:
        org = "BOPE" if org == "BOPE" else org[:20] or "PREF"
        if org not in ORGANIZACOES:
            org = "PREF"
    status = (campos.get("status") or "pendente").strip().lower()
    if status not in ("pendente", "aprovado", "recusado"):
        status = "pendente"
    mencao = re.search(r"<@(\d{5,25})>", descricao)
    discord_id = mencao.group(1) if mencao else ""
    agora = _agora()
    with _trava, _con() as con:
        existe = con.execute(
            "SELECT 1 FROM recrutamento_candidaturas WHERE codigo=?",
            (codigo,)).fetchone()
        if existe:
            return False
        con.execute(
            "INSERT INTO recrutamento_candidaturas"
            "(codigo,numero,organizacao,nick,discord_user_id,discord_nick,"
            "respostas_json,status,criado_em,atualizado_em) "
            "VALUES(?,?,?,?,?,?,?, ?,?,?)",
            (codigo, numero, org, nick, discord_id, "",
             json.dumps({"recuperada": "botao Discord apos redeploy"},
                        ensure_ascii=False), status, agora, agora))
        con.execute(
            "UPDATE recrutamento_contador SET ultimo=MAX(ultimo,?) "
            "WHERE id=1", (numero,))
        _historico(con, codigo, "recuperada_botao", "", "sistema",
                   "banco zerado no redeploy; recriada do embed do botao")
        con.commit()
    return True

def tratar_interacao(interacao):
    """Botoes Discord. Retorna None para outros sistemas."""
    custom = str((interacao.get("data") or {}).get("custom_id", ""))
    prefixos = (
        "bbr_recrutamento_aprovar:", "bbr_recrutamento_recusar:",
        "bbr_recrutamento_historico:",
        "bbr_recrutamento_fase2_convocar:",
        "bbr_recrutamento_fase2_aprovar:",
        "bbr_recrutamento_fase2_recusar:",
        "bbr_recrutamento_setagem_preparar:",
        "bbr_recrutamento_setar_aprovar:",
        "bbr_recrutamento_setar_recusar:",
    )
    if not custom.startswith(prefixos):
        return None
    if interacao.get("type") != 3:
        return _resposta("⚠️ Interação de recrutamento não reconhecida.")
    codigo = _normalizar_codigo(custom.split(":", 1)[1])
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    nome = user.get("global_name") or user.get("username") or user.get("id")
    # Codigo sumiu do banco (disco efemero/redeploy): staff/Paulo
    # recria do embed do botao antes de decidir; nunca "nao encontrado"
    # para botao legitimo ja postado.
    if _eh_staff(interacao) or str(user.get("id", "")) == OWNER_ID:
        try:
            _reconstruir_da_mensagem(interacao, codigo)
        except Exception:
            pass
    # Setagem: somente Paulo confere/aprova/recusa. Nada automatico.
    if custom.startswith(("bbr_recrutamento_setar_aprovar:",
                          "bbr_recrutamento_setar_recusar:")):
        if str(user.get("id", "")) != OWNER_ID:
            return _resposta("🔒 Só o Paulo aprova/recusa a setagem de cargo.")
    elif custom.startswith(("bbr_recrutamento_fase2_aprovar:",
                            "bbr_recrutamento_fase2_recusar:")):
        if not (_eh_staff(interacao) or _eh_cargo_fase2(interacao, codigo)):
            return _resposta(
                "🔒 Só a staff ou o cargo específico decide a fase 2.")
    elif not _eh_staff(interacao):
        return _resposta("🔒 Só a staff decide candidatura de recrutamento.")
    try:
        if custom.startswith("bbr_recrutamento_historico:"):
            dados = historico_codigo(codigo)
            linhas = [f"📋 Histórico `{codigo}`"]
            for e in dados["historico"]:
                linhas.append(
                    f"• {e['evento']} — {e['ator_nome'] or 'sistema'} "
                    f"em {e['criado_em']}"
                    + (f" — {e['detalhe']}" if e["detalhe"] else ""))
            return _resposta("\n".join(linhas)[:1900])
        if custom.startswith("bbr_recrutamento_fase2_convocar:"):
            candidatura = convocar_fase2(codigo, user.get("id"), nome)
            fase2 = candidatura.get("fase2") or {}
            return _resposta(
                f"🎙️ Fase 2 convocada `{codigo}` para "
                f"**{candidatura['nick']}**.\n"
                f"Canal fechado: {fase2.get('link_texto') or '—'}\n"
                f"Call: {fase2.get('link_voz') or '—'}\n"
                "Admin/cargo e candidato avisados.")
        if custom.startswith(("bbr_recrutamento_fase2_aprovar:",
                              "bbr_recrutamento_fase2_recusar:")):
            aprovar = custom.startswith("bbr_recrutamento_fase2_aprovar:")
            candidatura = decidir_fase2(
                codigo, aprovar, user.get("id"), nome)
            return _resposta(
                f"{'✅ Fase 2 aprovada' if aprovar else '❌ Fase 2 recusada'} "
                f"`{codigo}` por {nome}. Resultado no mesmo código; "
                "candidato avisado. Cargo NÃO setado automaticamente.")
        if custom.startswith("bbr_recrutamento_setagem_preparar:"):
            candidatura = preparar_setagem_cargo(
                codigo, user.get("id"), nome)
            setagem = candidatura.get("setagem_cargo") or {}
            return _resposta(
                f"🏷️ Setagem preparada `{codigo}` e enviada ao Paulo "
                f"conferir/aprovar.\n```\n{setagem.get('comando', '')}\n```\n"
                "Nada setado ainda.")
        if custom.startswith("bbr_recrutamento_setar_aprovar:"):
            candidatura = aprovar_setagem_cargo(
                codigo, user.get("id"), nome)
            setagem = candidatura.get("setagem_cargo") or {}
            return _resposta(
                f"✅ Cargo setado `{codigo}`: "
                f"**{setagem.get('cargo_nome', '')}** em "
                f"**{candidatura['nick']}**, aprovado por {nome}.")
        if custom.startswith("bbr_recrutamento_setar_recusar:"):
            recusar_setagem_cargo(codigo, user.get("id"), nome)
            return _resposta(
                f"❌ Setagem recusada `{codigo}` por {nome}. "
                "Nenhum cargo foi setado.")
        aprovar = custom.startswith("bbr_recrutamento_aprovar:")
        candidatura = decidir_candidatura(
            codigo, aprovar, user.get("id"), nome)
        aviso = (" Candidato avisado no privado."
                 if candidatura.get("aviso_candidato_enviado") else
                 " Não consegui avisar no privado; confira as DMs.")
        return _resposta(
            f"{'✅ Aprovada' if aprovar else '❌ Recusada'} "
            f"`{codigo}` por {nome}.{aviso} Cargo não setado automaticamente.")
    except ErroRecrutamento as exc:
        return _resposta(f"⚠️ {exc.mensagem}")

