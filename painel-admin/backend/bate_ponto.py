#!/usr/bin/env python3
"""Bate-ponto Bless Brasil — orgs/facções/máfias + administração.

Entrada/saída/pausa com horas por dia, semana e mês, relatório por
organização e ranking. Usado pelo Discord (slash + botões), pelo jogo
(fila BatePonto/fila.ini importada pelo backend) e pelo painel web.

Regras:
- Um turno aberto por pessoa (nick). Entrar de novo sem sair = erro.
- Pausa não conta hora. Sair fecha o turno e soma só tempo trabalhado.
- Turno esquecido aberto há mais de 12h é fechado automaticamente
  contando no máximo 12h (marcado como fechamento automático).
- Origem registrada: discord, jogo ou painel. Evento do jogo é
  idempotente por origem_id (reimportar nunca duplica).
"""
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
TZ = timezone(timedelta(hours=-3))  # America/Sao_Paulo (sem horário de verão)
MAX_TURNO_SEG = 12 * 3600

# id -> (nome, tipo). "administracao" é o ponto dos admins/equipe.
ORGANIZACOES = {
    "prefeitura": ("🏛️ PREFEITURA", "ORGANIZAÇÃO OFICIAL"),
    "policia-federal": ("🚔 POLÍCIA FEDERAL", "ORGANIZAÇÃO OFICIAL"),
    "exercito-brasileiro": ("🪖 EXÉRCITO BRASILEIRO", "ORGANIZAÇÃO OFICIAL"),
    "hospital": ("🏥 HOSPITAL", "ORGANIZAÇÃO OFICIAL"),
    "bless-news": ("📰 BLESS NEWS", "ORGANIZAÇÃO OFICIAL"),
    "policia-penal": ("⛓️ POLÍCIA PENAL", "ORGANIZAÇÃO OFICIAL"),
    "smt": ("🚦 SMT", "ORGANIZAÇÃO OFICIAL"),
    "policia-militar-municipal": ("🚓 POLÍCIA MILITAR MUNICIPAL", "ORGANIZAÇÃO OFICIAL"),
    "policia-militar": ("🚔 POLÍCIA MILITAR", "ORGANIZAÇÃO OFICIAL"),
    "bless-linhas-aereas": ("✈️ BLESS LINHAS AÉREAS", "ORGANIZAÇÃO OFICIAL"),
    "roxos": ("🟣 ROXOS", "FACÇÃO"),
    "verdes": ("🟢 VERDES", "FACÇÃO"),
    "mafia-da-colina": ("⚫ MÁFIA DA COLINA", "MÁFIA"),
    "mafia-do-litoral": ("🔵 MÁFIA DO LITORAL", "MÁFIA"),
    "administracao": ("👑 ADMINISTRAÇÃO", "EQUIPE"),
}
# compatibilidade com o id antigo da mídia
ALIASES = {"rio-news": "bless-news"}


def normalizar_org(org_id):
    org_id = str(org_id or "").strip().lower()
    return ALIASES.get(org_id, org_id)


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS bate_ponto_turnos(
        id TEXT PRIMARY KEY, nick TEXT NOT NULL, organizacao_id TEXT NOT NULL,
        organizacao_nome TEXT NOT NULL, discord_user_id TEXT,
        origem TEXT NOT NULL DEFAULT 'discord', origem_id TEXT,
        entrada_em INTEGER NOT NULL, saida_em INTEGER,
        pausa_inicio INTEGER, pausa_seg INTEGER NOT NULL DEFAULT 0,
        trabalhado_seg INTEGER, status TEXT NOT NULL DEFAULT 'ABERTO',
        fechado_por TEXT)""")
    con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_ponto_aberto
        ON bate_ponto_turnos(lower(nick)) WHERE status='ABERTO'""")
    con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_ponto_origem
        ON bate_ponto_turnos(origem_id)
        WHERE origem_id IS NOT NULL AND origem_id<>''""")
    con.execute("""CREATE TABLE IF NOT EXISTS bate_ponto_eventos(
        id INTEGER PRIMARY KEY AUTOINCREMENT, turno_id TEXT, nick TEXT,
        organizacao_id TEXT, acao TEXT NOT NULL, origem TEXT,
        origem_id TEXT UNIQUE, hora INTEGER NOT NULL)""")
    return con


def _agora(quando=None):
    return int(quando if quando is not None else time.time())


def _registrar_evento(con, turno_id, nick, org_id, acao, origem, origem_id, hora):
    con.execute(
        "INSERT OR IGNORE INTO bate_ponto_eventos"
        "(turno_id,nick,organizacao_id,acao,origem,origem_id,hora) "
        "VALUES(?,?,?,?,?,?,?)",
        (turno_id, nick, org_id, acao, origem, origem_id or None, hora))


def turno_aberto(nick, con=None):
    fechar = con is None
    con = con or db()
    try:
        return con.execute(
            "SELECT * FROM bate_ponto_turnos WHERE lower(nick)=lower(?) "
            "AND status='ABERTO'", (nick,)).fetchone()
    finally:
        if fechar:
            con.close()


def _trabalhado(row, agora):
    fim = row["saida_em"] or agora
    pausa = row["pausa_seg"] or 0
    if row["pausa_inicio"]:
        pausa += max(0, fim - row["pausa_inicio"])
    return max(0, min(MAX_TURNO_SEG, fim - row["entrada_em"] - pausa))


def fechar_esquecidos(quando=None):
    """Fecha turnos abertos há mais de 12h contando no máximo 12h."""
    agora = _agora(quando)
    fechados = 0
    with db() as con:
        rows = con.execute(
            "SELECT * FROM bate_ponto_turnos WHERE status='ABERTO' "
            "AND entrada_em < ?", (agora - MAX_TURNO_SEG,)).fetchall()
        for row in rows:
            saida = row["entrada_em"] + MAX_TURNO_SEG
            con.execute(
                "UPDATE bate_ponto_turnos SET saida_em=?, trabalhado_seg=?, "
                "status='FECHADO_AUTO', fechado_por='automatico-12h', "
                "pausa_inicio=NULL WHERE id=?",
                (saida, _trabalhado(row, saida), row["id"]))
            _registrar_evento(con, row["id"], row["nick"],
                              row["organizacao_id"], "saida_auto",
                              "sistema", f"auto:{row['id']}", saida)
            fechados += 1
    return fechados


def entrar(nick, org_id, discord_user_id=None, origem="discord",
           origem_id=None, quando=None):
    nick = str(nick or "").strip()
    org_id = normalizar_org(org_id)
    if org_id not in ORGANIZACOES:
        raise ValueError("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
    if len(nick) < 3:
        raise ValueError("NICK INVÁLIDO.")
    agora = _agora(quando)
    fechar_esquecidos(agora)
    with db() as con:
        if origem_id:
            ja = con.execute(
                "SELECT * FROM bate_ponto_turnos WHERE origem_id=?",
                (origem_id,)).fetchone()
            if ja:
                return ja, False
        aberto = turno_aberto(nick, con)
        if aberto:
            raise ValueError(
                f"VOCÊ JÁ ESTÁ DE SERVIÇO NA {aberto['organizacao_nome']} "
                f"DESDE {hora_texto(aberto['entrada_em'])}. SAIA ANTES DE "
                "ENTRAR DE NOVO.")
        turno_id = "PNT-" + "".join(secrets.choice(
            "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
        nome_org = ORGANIZACOES[org_id][0]
        con.execute(
            "INSERT INTO bate_ponto_turnos(id,nick,organizacao_id,"
            "organizacao_nome,discord_user_id,origem,origem_id,entrada_em) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (turno_id, nick, org_id, nome_org, discord_user_id, origem,
             origem_id or None, agora))
        _registrar_evento(con, turno_id, nick, org_id, "entrada", origem,
                          f"{origem_id}:entrada" if origem_id else None, agora)
        row = con.execute("SELECT * FROM bate_ponto_turnos WHERE id=?",
                          (turno_id,)).fetchone()
    return row, True


def _exigir_aberto(con, nick):
    aberto = turno_aberto(nick, con)
    if not aberto:
        raise ValueError("VOCÊ NÃO ESTÁ DE SERVIÇO. BATA A ENTRADA PRIMEIRO.")
    return aberto


def pausar(nick, origem="discord", origem_id=None, quando=None):
    agora = _agora(quando)
    with db() as con:
        row = _exigir_aberto(con, nick)
        if row["pausa_inicio"]:
            raise ValueError("VOCÊ JÁ ESTÁ EM PAUSA.")
        con.execute("UPDATE bate_ponto_turnos SET pausa_inicio=? WHERE id=?",
                    (agora, row["id"]))
        _registrar_evento(con, row["id"], nick, row["organizacao_id"],
                          "pausa", origem, origem_id, agora)
        return con.execute("SELECT * FROM bate_ponto_turnos WHERE id=?",
                           (row["id"],)).fetchone()


def voltar(nick, origem="discord", origem_id=None, quando=None):
    agora = _agora(quando)
    with db() as con:
        row = _exigir_aberto(con, nick)
        if not row["pausa_inicio"]:
            raise ValueError("VOCÊ NÃO ESTÁ EM PAUSA.")
        pausa = (row["pausa_seg"] or 0) + max(0, agora - row["pausa_inicio"])
        con.execute(
            "UPDATE bate_ponto_turnos SET pausa_inicio=NULL, pausa_seg=? "
            "WHERE id=?", (pausa, row["id"]))
        _registrar_evento(con, row["id"], nick, row["organizacao_id"],
                          "volta", origem, origem_id, agora)
        return con.execute("SELECT * FROM bate_ponto_turnos WHERE id=?",
                           (row["id"],)).fetchone()


def sair(nick, origem="discord", origem_id=None, quando=None, fechado_por=None):
    agora = _agora(quando)
    with db() as con:
        if origem_id:
            ev = con.execute(
                "SELECT turno_id FROM bate_ponto_eventos WHERE origem_id=?",
                (origem_id,)).fetchone()
            if ev:
                row = con.execute(
                    "SELECT * FROM bate_ponto_turnos WHERE id=?",
                    (ev["turno_id"],)).fetchone()
                return row, False
        row = _exigir_aberto(con, nick)
        trabalhado = _trabalhado(row, agora)
        con.execute(
            "UPDATE bate_ponto_turnos SET saida_em=?, trabalhado_seg=?, "
            "status='FECHADO', pausa_inicio=NULL, fechado_por=? WHERE id=?",
            (agora, trabalhado, fechado_por or origem, row["id"]))
        _registrar_evento(con, row["id"], nick, row["organizacao_id"],
                          "saida", origem, origem_id, agora)
        fechado = con.execute("SELECT * FROM bate_ponto_turnos WHERE id=?",
                              (row["id"],)).fetchone()
    return fechado, True


def _inicio_periodo(periodo, agora):
    dt = datetime.fromtimestamp(agora, TZ)
    if periodo == "dia":
        inicio = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    elif periodo == "semana":
        inicio = (dt - timedelta(days=dt.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
    elif periodo == "mes":
        inicio = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        return 0
    return int(inicio.timestamp())


def horas(nick=None, org_id=None, periodo="semana", quando=None):
    """Segundos trabalhados no período (turno aberto conta até agora)."""
    agora = _agora(quando)
    fechar_esquecidos(agora)
    desde = _inicio_periodo(periodo, agora)
    sql = "SELECT * FROM bate_ponto_turnos WHERE entrada_em>=?"
    args = [desde]
    if nick:
        sql += " AND lower(nick)=lower(?)"
        args.append(nick)
    if org_id:
        sql += " AND organizacao_id=?"
        args.append(normalizar_org(org_id))
    total = 0
    turnos = 0
    with db() as con:
        for row in con.execute(sql, args):
            total += (row["trabalhado_seg"] if row["trabalhado_seg"] is not None
                      else _trabalhado(row, agora))
            turnos += 1
    return {"segundos": total, "turnos": turnos, "periodo": periodo,
            "desde": desde}


def relatorio(periodo="semana", org_id=None, quando=None, limite=50):
    """Ranking por pessoa + totais por organização + quem está de serviço."""
    agora = _agora(quando)
    fechar_esquecidos(agora)
    desde = _inicio_periodo(periodo, agora)
    sql = "SELECT * FROM bate_ponto_turnos WHERE entrada_em>=?"
    args = [desde]
    if org_id:
        sql += " AND organizacao_id=?"
        args.append(normalizar_org(org_id))
    pessoas, orgs, abertos = {}, {}, []
    with db() as con:
        rows = con.execute(sql + " ORDER BY entrada_em DESC", args).fetchall()
        for row in rows:
            seg = (row["trabalhado_seg"] if row["trabalhado_seg"] is not None
                   else _trabalhado(row, agora))
            chave = (row["nick"].lower(), row["organizacao_id"])
            p = pessoas.setdefault(chave, {
                "nick": row["nick"], "organizacao_id": row["organizacao_id"],
                "organizacao_nome": row["organizacao_nome"],
                "segundos": 0, "turnos": 0, "em_servico": False})
            p["segundos"] += seg
            p["turnos"] += 1
            o = orgs.setdefault(row["organizacao_id"], {
                "id": row["organizacao_id"], "nome": row["organizacao_nome"],
                "tipo": ORGANIZACOES.get(row["organizacao_id"], ("", ""))[1],
                "segundos": 0, "turnos": 0, "em_servico": 0})
            o["segundos"] += seg
            o["turnos"] += 1
            if row["status"] == "ABERTO":
                p["em_servico"] = True
                o["em_servico"] += 1
                abertos.append({
                    "nick": row["nick"],
                    "organizacao_id": row["organizacao_id"],
                    "organizacao_nome": row["organizacao_nome"],
                    "entrada_em": row["entrada_em"],
                    "em_pausa": bool(row["pausa_inicio"]),
                    "segundos": seg, "origem": row["origem"]})
    ranking = sorted(pessoas.values(), key=lambda x: -x["segundos"])[:limite]
    for item in ranking + list(orgs.values()) + abertos:
        item["horas"] = round(item["segundos"] / 3600, 2)
        item["tempo"] = tempo_texto(item["segundos"])
    return {"periodo": periodo, "desde": desde, "gerado_em": agora,
            "ranking": ranking,
            "organizacoes": sorted(orgs.values(), key=lambda x: -x["segundos"]),
            "em_servico": sorted(abertos, key=lambda x: x["entrada_em"]),
            "catalogo": [{"id": k, "nome": v[0], "tipo": v[1]}
                         for k, v in ORGANIZACOES.items()]}


def status_pessoa(nick, quando=None):
    agora = _agora(quando)
    fechar_esquecidos(agora)
    aberto = turno_aberto(nick)
    resultado = {"nick": nick, "em_servico": bool(aberto)}
    if aberto:
        resultado.update({
            "organizacao_id": aberto["organizacao_id"],
            "organizacao_nome": aberto["organizacao_nome"],
            "entrada_em": aberto["entrada_em"],
            "em_pausa": bool(aberto["pausa_inicio"]),
            "segundos_turno": _trabalhado(aberto, agora),
            "tempo_turno": tempo_texto(_trabalhado(aberto, agora))})
    for periodo in ("dia", "semana", "mes"):
        h = horas(nick=nick, periodo=periodo, quando=agora)
        resultado[periodo] = {"segundos": h["segundos"],
                              "tempo": tempo_texto(h["segundos"]),
                              "turnos": h["turnos"]}
    return resultado


def tempo_texto(segundos):
    segundos = int(segundos or 0)
    h, resto = divmod(segundos, 3600)
    m = resto // 60
    if h:
        return f"{h}h{m:02d}min"
    return f"{m}min"


def hora_texto(epoch):
    return datetime.fromtimestamp(int(epoch), TZ).strftime("%d/%m %H:%M")


def texto_status(nick):
    s = status_pessoa(nick)
    if s["em_servico"]:
        linha = (f"🟢 **DE SERVIÇO — {s['organizacao_nome']}** desde "
                 f"{hora_texto(s['entrada_em'])} · turno **{s['tempo_turno']}**"
                 + (" · ⏸️ **EM PAUSA**" if s["em_pausa"] else ""))
    else:
        linha = "🔴 **FORA DE SERVIÇO** — bata a entrada com `/ponto-entrar`."
    return (f"🕐 **BATE-PONTO DE {nick}**\n{linha}\n"
            f"Hoje: **{s['dia']['tempo']}** · Semana: **{s['semana']['tempo']}** "
            f"· Mês: **{s['mes']['tempo']}**")


def texto_relatorio(periodo="semana", org_id=None):
    r = relatorio(periodo=periodo, org_id=org_id)
    rotulo = {"dia": "HOJE", "semana": "ESTA SEMANA", "mes": "ESTE MÊS"}.get(
        periodo, periodo.upper())
    linhas = [f"🕐 **RELATÓRIO DE PONTO — {rotulo}**"]
    if r["em_servico"]:
        linhas.append("\n🟢 **DE SERVIÇO AGORA:**")
        for a in r["em_servico"]:
            linhas.append(
                f"• **{a['nick']}** — {a['organizacao_nome']} desde "
                f"{hora_texto(a['entrada_em'])} ({a['tempo']})"
                + (" ⏸️ pausa" if a["em_pausa"] else ""))
    else:
        linhas.append("\n🔴 Ninguém de serviço agora.")
    if r["ranking"]:
        linhas.append("\n🏆 **HORAS NO PERÍODO:**")
        for i, p in enumerate(r["ranking"][:20], 1):
            linhas.append(
                f"{i}. **{p['nick']}** — {p['organizacao_nome']}: "
                f"**{p['tempo']}** ({p['turnos']} turno(s))")
    if not org_id and r["organizacoes"]:
        linhas.append("\n🏛️ **POR ORGANIZAÇÃO:**")
        for o in r["organizacoes"]:
            linhas.append(f"• {o['nome']}: **{o['tempo']}** · "
                          f"{o['em_servico']} em serviço")
    return "\n".join(linhas)[:1900]
