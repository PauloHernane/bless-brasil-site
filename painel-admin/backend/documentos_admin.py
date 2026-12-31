#!/usr/bin/env python3
"""Puxar documentos / ficha completa do player — só administração.

O admin puxa pelo nick e recebe a ficha completa: documentos fictícios
do cartório, vínculos (conta do site, servidores, Discord), liderança
de organização/facção, processos e histórico. A lista de vinculados
mostra todos os players com conta/Discord/documentos ligados.

Regra do Paulo: vale só para quem está ABAIXO do cargo de fundador.
O fundador é exceção: nenhum admin puxa a ficha dele — só o próprio
fundador. Tentativa barrada fica registrada na auditoria.

Toda consulta gera protocolo BBR-DOC-000001 e fica auditada (quem
puxou, quem foi puxado, quando). Documentos são fictícios do
personagem; e-mail sai mascarado e senha/hash nunca sai daqui.
"""
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
BR = timezone(timedelta(hours=-3))
PAPEIS_ADMIN = ("fundador", "administrador")
NICKS_FUNDADOR = {"dg_games"}
ROTULOS = {
    "CPF": "CPF fictício do personagem", "RG": "RG fictício do personagem",
    "CNH": "CNH fictícia da cidade", "CTPS": "Carteira de trabalho fictícia",
    "RESIDENCIA": "Comprovante de residência da cidade",
    "CERTIDAO": "Certidão de cidadão Bless Brasil",
    "DIPLOMA": "Diploma de cidadão documentado",
    "TERMO_POSSE": "Termo de posse do prefeito/fundador",
    "TITULO": "Título de cidadão Bless Brasil",
    "CRLV": "Documento do veículo", "ALVARA": "Alvará da cidade",
}
DOCS_COMPLETA = {"CPF", "RG", "CNH", "CTPS", "RESIDENCIA", "CERTIDAO",
                 "DIPLOMA"}


class ErroDocumentos(Exception):
    def __init__(self, status, mensagem):
        super().__init__(mensagem)
        self.status = status
        self.mensagem = mensagem


def _state():
    return Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))


def _caminho(env, nome):
    bruto = os.environ.get(env)
    return Path(bruto) if bruto else _state() / nome


def _ler(env, nome):
    """Conexão somente leitura; None se o banco ainda não existe."""
    caminho = _caminho(env, nome)
    if not caminho.exists():
        return None
    con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True, timeout=3)
    con.row_factory = sqlite3.Row
    return con


def _rows(con, sql, args=()):
    if con is None:
        return []
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.Error:
        return []


def _row(con, sql, args=()):
    linhas = _rows(con, sql, args)
    return linhas[0] if linhas else None


def _data(ts):
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts), BR).strftime("%d/%m/%Y")


def _mascarar_email(email):
    email = str(email or "")
    if "@" not in email:
        return "***"
    nome, dominio = email.split("@", 1)
    return (nome[:2] + "***@" + dominio) if len(nome) > 2 else "***@" + dominio


def _mascarar_numero(numero):
    digitos = re.sub(r"\D", "", str(numero or ""))
    if len(digitos) <= 4:
        return "***"
    return "***" + digitos[-3:]


# ---------- auditoria (banco próprio, protocolo sequencial) ----------
def _auditoria_db():
    caminho = _caminho("DOCUMENTOS_ADMIN_DB", "documentos-admin.db")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(caminho, timeout=5)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS documentos_admin_contador(
        id INTEGER PRIMARY KEY CHECK(id=1), ultimo INTEGER NOT NULL DEFAULT 0);
    INSERT OR IGNORE INTO documentos_admin_contador(id,ultimo) VALUES(1,0);
    CREATE TABLE IF NOT EXISTS documentos_admin_auditoria(
        protocolo TEXT PRIMARY KEY, acao TEXT, quem TEXT, papel TEXT,
        alvo TEXT, resultado TEXT, criado_em INTEGER);
    """)
    return con


def _registrar(acao, quem, papel, alvo, resultado):
    with _auditoria_db() as con:
        con.execute("UPDATE documentos_admin_contador SET ultimo=ultimo+1 "
                    "WHERE id=1")
        n = con.execute("SELECT ultimo FROM documentos_admin_contador "
                        "WHERE id=1").fetchone()[0]
        protocolo = f"BBR-DOC-{n:06d}"
        con.execute(
            "INSERT INTO documentos_admin_auditoria VALUES(?,?,?,?,?,?,?)",
            (protocolo, acao, str(quem or "")[:80], str(papel or "")[:40],
             str(alvo or "")[:80], resultado, int(time.time())))
    return protocolo


def auditoria(limite=50):
    with _auditoria_db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM documentos_admin_auditoria "
            "ORDER BY criado_em DESC, protocolo DESC LIMIT ?",
            (max(1, min(int(limite or 50), 500)),))]


def _exigir_admin(papel):
    if papel not in PAPEIS_ADMIN:
        raise ErroDocumentos(
            403, "somente a administração (fundador/administrador) "
                 "puxa documentos de player")


# ---------- fontes ----------
def _fontes():
    return {
        "cartorio": _ler("CARTORIO_DB", "cartorio-justica.db"),
        "contas": _ler("CONTAS_JOGADOR_DB_PATH", "contas-jogador.db"),
        "cadastro": _ler("CADASTRO_DISCORD_DB", "cadastro-discord.db"),
        "recrutamento": _ler("RECRUTAMENTO_DB", "recrutamento.db"),
        "discord": _ler("DISCORD_PAINEL_DB", "discord-painel.db"),
    }


def _fechar(fontes):
    for con in fontes.values():
        if con is not None:
            con.close()


def _conta(fontes, nick):
    return _row(fontes["contas"],
                "SELECT * FROM contas_jogador WHERE nick=? COLLATE NOCASE",
                (nick,))


def _eh_fundador(nick, conta):
    if str(nick or "").strip().lower() in NICKS_FUNDADOR:
        return True
    return bool(conta and str(conta.get("papel") or "").lower() == "fundador")


def _vinculados(fontes, nick, conta, cidadao):
    servidores = []
    if conta:
        servidores = _rows(
            fontes["contas"],
            "SELECT servidor,nick,criado_em,ultimo_login_em "
            "FROM conta_servidores WHERE conta_id=? ORDER BY servidor",
            (conta["id"],))
    vinculo = None
    if conta:
        vinculo = _row(fontes["cadastro"],
                       "SELECT * FROM conta_discord_vinculo WHERE conta_id=?",
                       (conta["id"],))
    if not vinculo:
        vinculo = _row(fontes["cadastro"],
                       "SELECT * FROM conta_discord_vinculo "
                       "WHERE nick=? COLLATE NOCASE", (nick,))
    discord_id = (vinculo or {}).get("discord_user_id") or \
        (cidadao or {}).get("discord_user_id") or ""
    return {
        "conta_site": {
            "vinculada": bool(conta),
            "nick": conta["nick"] if conta else "",
            "email_mascarado": _mascarar_email(conta["email"]) if conta else "",
            "status": conta["status"] if conta else "",
            "papel": (conta.get("papel") or "jogador") if conta else "",
            "servidor_principal": conta["servidor_principal"] if conta else "",
            "criado_em": conta["criado_em"] if conta else None,
            "ultimo_login_em": conta["ultimo_login_em"] if conta else None,
        },
        "servidores": servidores,
        "discord": {
            "vinculado": bool(discord_id),
            "discord_nick": (vinculo or {}).get("discord_nick") or "",
            "discord_user_id": str(discord_id),
            "servidor": (vinculo or {}).get("servidor") or "",
            "vinculado_em": (vinculo or {}).get("vinculado_em"),
        },
    }


def _lideranca(fontes, nick, conta):
    """Organização/facção do player: recrutamento aprovado, cadastro
    aprovado no Discord ou organização da conta do site."""
    candidaturas = _rows(
        fontes["recrutamento"],
        "SELECT codigo,organizacao,status,criado_em,decidido_em,motivo "
        "FROM recrutamento_candidaturas WHERE nick=? COLLATE NOCASE "
        "ORDER BY criado_em DESC", (nick,))
    setagem = _row(
        fontes["recrutamento"],
        "SELECT codigo,organizacao,cargo_nome,status,executado_em "
        "FROM recrutamento_setagem_cargo WHERE codigo IN "
        "(SELECT codigo FROM recrutamento_candidaturas "
        " WHERE nick=? COLLATE NOCASE) ORDER BY solicitado_em DESC LIMIT 1",
        (nick,))
    cadastro = _row(
        fontes["discord"],
        "SELECT organizacao_id,organizacao_nome,status,criado_em "
        "FROM cadastros_players WHERE nick=? COLLATE NOCASE "
        "ORDER BY criado_em DESC LIMIT 1", (nick,))
    aprovada = next((c for c in candidaturas
                     if str(c["status"]).lower() in
                     ("aprovada", "aprovado", "setado", "lider")), None)
    organizacao = ""
    cargo = ""
    status = ""
    if setagem and setagem.get("status") == "executado":
        organizacao, cargo, status = (setagem["organizacao"],
                                      setagem["cargo_nome"] or "Líder",
                                      "setado")
    elif aprovada:
        organizacao, cargo, status = aprovada["organizacao"], "Líder", \
            aprovada["status"]
    elif cadastro and str(cadastro["status"]).upper() == "APROVADO":
        organizacao = cadastro["organizacao_nome"] or \
            cadastro["organizacao_id"]
        cargo, status = "Membro/organização", "cadastro aprovado"
    elif conta and (conta.get("organizacao") or ""):
        organizacao, cargo, status = conta["organizacao"], "", "conta do site"
    return {
        "eh_lider": bool(organizacao and cargo and
                         ("líder" in cargo.lower() or "lider" in cargo.lower()
                          or status in ("setado",))),
        "organizacao": organizacao,
        "cargo": cargo,
        "status": status,
        "candidaturas": candidaturas,
        "setagem": setagem,
        "cadastro_discord": cadastro,
    }


def _documentos(fontes, nick):
    agora = int(time.time())
    docs = []
    for d in _rows(fontes["cartorio"],
                   "SELECT * FROM documentos WHERE nick=? COLLATE NOCASE "
                   "ORDER BY tipo, emitido_em", (nick,)):
        docs.append({
            "tipo": d["tipo"], "rotulo": ROTULOS.get(d["tipo"], d["tipo"]),
            "numero": d["numero"], "numero_mascarado": _mascarar_numero(
                d["numero"]),
            "detalhe": d["detalhe"], "protocolo": d["protocolo"],
            "emitido_em": d["emitido_em"], "validade_em": d["validade_em"],
            "emitido": _data(d["emitido_em"]),
            "validade": _data(d["validade_em"]),
            "valido": d["validade_em"] >= agora and d["status"] == "VALIDO",
            "assinatura": d["assinatura"],
        })
    return docs


def _sugestoes(fontes, busca):
    termo = f"%{busca}%"
    achados = []
    for con, sql in (
            (fontes["cartorio"],
             "SELECT nick FROM cidadaos WHERE nick LIKE ? COLLATE NOCASE"),
            (fontes["contas"],
             "SELECT nick FROM contas_jogador WHERE nick LIKE ? "
             "COLLATE NOCASE")):
        for r in _rows(con, sql + " ORDER BY nick LIMIT 10", (termo,)):
            if r["nick"] not in achados:
                achados.append(r["nick"])
    return achados[:10]


# ---------- ações ----------
def puxar(busca, quem, papel):
    """Ficha completa do player/líder puxada pelo admin."""
    _exigir_admin(papel)
    nick = str(busca or "").strip()
    if len(nick) < 3:
        raise ErroDocumentos(400, "informe o nick do player (mínimo 3 letras)")
    fontes = _fontes()
    try:
        cidadao = _row(fontes["cartorio"],
                       "SELECT * FROM cidadaos WHERE nick=? COLLATE NOCASE",
                       (nick,))
        conta = _conta(fontes, nick)
        if not cidadao and not conta:
            protocolo = _registrar("puxar", quem, papel, nick,
                                   "nao_encontrado")
            return {"encontrado": False, "busca": nick,
                    "sugestoes": _sugestoes(fontes, nick),
                    "protocolo_consulta": protocolo}
        nick_real = (cidadao or conta)["nick"]
        # Fundador é exceção: só o próprio fundador puxa a ficha dele.
        if _eh_fundador(nick_real, conta) and papel != "fundador":
            _registrar("puxar", quem, papel, nick_real,
                       "barrado_fundador_excecao")
            raise ErroDocumentos(
                403, "o fundador é exceção: nenhum admin puxa a ficha "
                     "dele, só o próprio fundador")
        docs = _documentos(fontes, nick_real)
        lideranca = _lideranca(fontes, nick_real, conta)
        processos = _rows(
            fontes["cartorio"],
            "SELECT protocolo,crime,status,pena_min,multa,decisao,criado_em "
            "FROM processos WHERE nick=? COLLATE NOCASE "
            "ORDER BY criado_em DESC LIMIT 15", (nick_real,))
        historico = _rows(
            fontes["cartorio"],
            "SELECT tipo,texto,protocolo,criado_em FROM historico "
            "WHERE nick=? COLLATE NOCASE ORDER BY criado_em DESC, id DESC "
            "LIMIT 12", (nick_real,))
        protocolo = _registrar("puxar", quem, papel, nick_real, "ok")
        return {
            "encontrado": True,
            "nick": nick_real,
            "protocolo_consulta": protocolo,
            "puxado_por": quem,
            "cidadao": {
                "registrado_cartorio": bool(cidadao),
                "status": cidadao["status"] if cidadao else "",
                "cargo_justica": cidadao["cargo_justica"] if cidadao else "",
                "desde": _data(cidadao["criado_em"]) if cidadao else "",
            },
            "lideranca": lideranca,
            "documentos": docs,
            "total_documentos": len(docs),
            "documentacao_completa": DOCS_COMPLETA.issubset(
                {d["tipo"] for d in docs}),
            "vinculados": _vinculados(fontes, nick_real, conta, cidadao),
            "processos": processos,
            "historico": historico,
            "ficticio": True,
            "aviso": "Documentos fictícios do personagem. Consulta "
                     "registrada na auditoria da administração.",
        }
    finally:
        _fechar(fontes)


def lista_vinculados(quem, papel, limite=200, busca=""):
    """Lista de players vinculados (conta site/Discord/documentos).

    Fundador aparece só como protegido para quem não é fundador:
    sem documentos, sem vínculos, sem detalhes.
    """
    _exigir_admin(papel)
    fontes = _fontes()
    try:
        nicks = {}
        for r in _rows(fontes["cartorio"], "SELECT nick FROM cidadaos"):
            nicks[r["nick"].lower()] = r["nick"]
        for r in _rows(fontes["contas"],
                       "SELECT nick FROM contas_jogador"):
            nicks.setdefault(r["nick"].lower(), r["nick"])
        for r in _rows(fontes["cadastro"],
                       "SELECT nick FROM conta_discord_vinculo"):
            if r["nick"]:
                nicks.setdefault(r["nick"].lower(), r["nick"])
        termo = str(busca or "").strip().lower()
        itens = []
        for chave in sorted(nicks):
            if termo and termo not in chave:
                continue
            nick = nicks[chave]
            conta = _conta(fontes, nick)
            if _eh_fundador(nick, conta) and papel != "fundador":
                itens.append({"nick": nick, "protegido": True,
                              "motivo": "fundador é exceção"})
                continue
            cidadao = _row(fontes["cartorio"],
                           "SELECT * FROM cidadaos WHERE nick=? "
                           "COLLATE NOCASE", (nick,))
            docs = _documentos(fontes, nick)
            vinc = _vinculados(fontes, nick, conta, cidadao)
            lider = _lideranca(fontes, nick, conta)
            itens.append({
                "nick": nick, "protegido": False,
                "total_documentos": len(docs),
                "documentacao_completa": DOCS_COMPLETA.issubset(
                    {d["tipo"] for d in docs}),
                "conta_site": vinc["conta_site"]["vinculada"],
                "discord_vinculado": vinc["discord"]["vinculado"],
                "discord_nick": vinc["discord"]["discord_nick"],
                "servidores": [s["servidor"] for s in vinc["servidores"]],
                "eh_lider": lider["eh_lider"],
                "organizacao": lider["organizacao"],
            })
            if len(itens) >= max(1, min(int(limite or 200), 1000)):
                break
        protocolo = _registrar("lista_vinculados", quem, papel,
                               busca or "todos", "ok")
        return {"total": len(itens), "vinculados": itens,
                "protocolo_consulta": protocolo, "privada": True}
    finally:
        _fechar(fontes)


def texto_ficha(ficha):
    """Texto da ficha para Discord (resposta privada/ephemeral).

    Números de documento vão mascarados aqui; número completo só no
    painel da administração.
    """
    if not ficha.get("encontrado"):
        sug = ", ".join(ficha.get("sugestoes") or []) or "nenhum parecido"
        return (f"🪪 Player **{ficha.get('busca')}** não encontrado. "
                f"Parecidos: {sug}.")
    vinc = ficha["vinculados"]
    lider = ficha["lideranca"]
    linhas = [
        f"🗂️ **FICHA COMPLETA — {ficha['nick']}**"
        + (" 👑 LÍDER" if lider["eh_lider"] else ""),
        f"Consulta `{ficha['protocolo_consulta']}` · puxada por "
        f"**{ficha['puxado_por']}** · documentos fictícios do personagem",
        f"Cidadão: **{ficha['cidadao']['status'] or 'sem cadastro'}**"
        + (f" · justiça: {ficha['cidadao']['cargo_justica']}"
           if ficha["cidadao"]["cargo_justica"] else ""),
    ]
    if lider["organizacao"]:
        linhas.append(f"Organização: **{lider['organizacao']}**"
                      + (f" · {lider['cargo']}" if lider["cargo"] else "")
                      + f" ({lider['status']})")
    linhas.append(
        f"Vínculos: conta do site "
        f"{'✅ ' + vinc['conta_site']['email_mascarado'] if vinc['conta_site']['vinculada'] else '❌'}"
        f" · Discord "
        f"{'✅ ' + (vinc['discord']['discord_nick'] or vinc['discord']['discord_user_id']) if vinc['discord']['vinculado'] else '❌'}"
        f" · servidores: "
        f"{', '.join(s['servidor'] for s in vinc['servidores']) or 'nenhum'}")
    linhas.append(f"**Documentos ({ficha['total_documentos']}, completa: "
                  f"{'sim' if ficha['documentacao_completa'] else 'não'}):**")
    for d in ficha["documentos"]:
        linhas.append(f"• **{d['tipo']}** `{d['numero_mascarado']}` · "
                      f"{'✅ válido' if d['valido'] else '⚠️ vencido'} até "
                      f"{d['validade']} · `{d['protocolo']}`")
    if ficha["processos"]:
        linhas.append("**Processos:** " + "; ".join(
            f"`{p['protocolo']}` {p['crime']} ({p['status']})"
            for p in ficha["processos"][:5]))
    else:
        linhas.append("**Processos:** nenhum registro.")
    return "\n".join(linhas)[:1900]


def definicao_comando():
    """Comando global /documentos (administração, resposta privada).

    default_member_permissions 32 = ManageGuild: jogador comum nem vê
    o comando; o handler ainda confere Paulo/Administrator/ManageGuild
    e a regra do fundador exceção vale dentro de puxar()."""
    def opt(nome, desc, obrig=False, choices=None):
        o = {"name": nome, "description": desc[:100], "type": 3,
             "required": obrig}
        if choices:
            o["choices"] = [{"name": c, "value": c} for c in choices]
        return o
    return {
        "name": "documentos", "type": 1, "dm_permission": False,
        "default_member_permissions": "32",
        "description": "Administração: puxar documentos/ficha do player pelo nick",
        "options": [
            opt("acao", "O que fazer", obrig=True, choices=[
                "ajuda", "puxar", "vinculados", "auditoria"]),
            opt("nick", "Nick do player (acao:puxar)"),
            opt("busca", "Filtro da lista de vinculados"),
        ],
    }


def texto_vinculados(dados, limite=20):
    """Lista de vinculados em texto p/ Discord (privado, sem número)."""
    players = dados.get("players") or dados.get("vinculados") or []
    linhas = [f"🪪 **Players vinculados ({dados.get('total', len(players))})**"
              " — site + Discord + jogo"]
    for p in players[:limite]:
        if p.get("protegido"):
            linhas.append(f"• **{p.get('nick')}** 🔒 protegido (fundador)")
            continue
        linhas.append(
            f"• **{p.get('nick')}**"
            + (" 👑 líder" if p.get("eh_lider") or p.get("lider") else "")
            + f" · docs {p.get('total_documentos', 0)}"
            + f" · site {'✅' if p.get('conta_site') else '❌'}"
            + f" · Discord {'✅' if p.get('discord_vinculado') or p.get('discord') else '❌'}")
    if len(players) > limite:
        linhas.append(f"…e mais {len(players) - limite}. "
                      "Use `busca:` para filtrar pelo nick.")
    return "\n".join(linhas)[:1900]
