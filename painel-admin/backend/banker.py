#!/usr/bin/env python3
"""Banker Bless Brasil — banco do jogador, in-game primeiro.

O banker e um sistema DENTRO do jogo (NPC/caixa no gamemode, ver
docs/banker-gamemode.pwn). Este modulo e a fila/cofre do painel que o
gamemode consulta e confirma; o APK so espelha saldo/extrato
(GET /apk/banker, somente leitura, sem transferir pelo app).

Contas por nick+servidor. Duas moedas, sem duplicar saldo:
- dinheiro do jogo: ledger proprio (banker_ledger, append-only);
- diamantes: a MESMA carteira de diamantes.py (tabela
  diamantes_ledger no mesmo SQLite). Saldo de diamantes aqui e a soma
  desse ledger; transferencia de diamantes grava -/+ nele, na mesma
  transacao. Nao existe um segundo saldo de diamantes.

Fluxo com o gamemode (dinheiro na mao so o gamemode mexe):
- deposito: operacao nasce PENDENTE_JOGO sem creditar; gamemode debita
  a mao e confirma "aplicado" -> painel credita uma unica vez.
- saque: painel debita/reserva a conta na hora (PENDENTE_JOGO);
  gamemode entrega na mao e confirma "aplicado" -> CONCLUIDO.
  Confirmar "falhou" estorna uma unica vez.
- transferencia conta->conta, emprestimo, pagamento de emprestimo e
  ajuste de staff: aplicados na hora no painel (CONCLUIDO).
Toda operacao tem protocolo BBR-BAN-XXXXXX e idempotency_key unica:
repetir a mesma chave com os mesmos dados devolve a mesma operacao,
sem debitar de novo; mesma chave com dados diferentes e erro.

Anti-fraude: valor inteiro positivo, teto por operacao e teto diario
de saidas (env), saldo conferido dentro da transacao (BEGIN
IMMEDIATE), nunca saldo negativo (nem ajuste de staff), sem
autotransferencia, taxa de transferencia configuravel, ledger
append-only com saldo_apos, emprestimo unico ativo com teto/juros.

ATENCAO Render free: disco efemero; o SQLite some em deploy/restart
(mesmo limite de diamantes/IA juiza). Protocolo/extrato no Discord ou
backup sao o registro duravel ate haver banco persistente.
"""
import hmac
import os
import re
import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
# Mesmo arquivo da carteira de diamantes: e o que permite debitar
# diamantes e dinheiro na mesma transacao, sem duplicar saldo.
DB_PATH = Path(os.environ.get("BANKER_DB_PATH")
               or os.environ.get("DIAMANTES_DB_PATH")
               or STATE / "diamantes.db")
_trava = threading.Lock()

TIPOS = ("deposito", "saque", "transferencia", "emprestimo",
         "pagamento_emprestimo", "ajuste_staff")
MOEDAS = ("dinheiro", "diamantes")


def _env_int(nome, padrao):
    try:
        return int(os.environ.get(nome, padrao))
    except (TypeError, ValueError):
        return padrao


def limites():
    return {
        "limite_operacao_dinheiro": _env_int(
            "BANKER_LIMITE_OPERACAO", 500_000),
        "limite_diario_saidas": _env_int("BANKER_LIMITE_DIARIO", 1_000_000),
        "limite_operacao_diamantes": _env_int(
            "BANKER_LIMITE_DIAMANTES", 10_000),
        "taxa_transferencia_pct": _env_int(
            "BANKER_TAXA_TRANSFERENCIA_PCT", 1),
        "emprestimo_ativo": os.environ.get(
            "BANKER_EMPRESTIMO_ATIVO", "1") == "1",
        "emprestimo_max": _env_int("BANKER_EMPRESTIMO_MAX", 50_000),
        "emprestimo_juros_pct": _env_int("BANKER_EMPRESTIMO_JUROS_PCT", 10),
        "emprestimo_prazo_dias": _env_int("BANKER_EMPRESTIMO_PRAZO_DIAS", 7),
    }


def autorizar(cabecalho="", token_header="", token_body=""):
    """Token staff/gamemode: BANKER_TOKEN, ou os ja existentes
    IA_JUIZA_TOKEN / BLESS_IA_HUB_TOKEN. Header Bearer/X-Bless-Token;
    token no body so com BANKER_TOKEN_BODY=1 ou IA_JUIZA_TOKEN_QUERY=1
    (a_http do Pawn nao manda header; risco de log, rotacione)."""
    esperado = (os.environ.get("BANKER_TOKEN", "").strip()
                or os.environ.get("IA_JUIZA_TOKEN", "").strip()
                or os.environ.get("BLESS_IA_HUB_TOKEN", "").strip())
    if not esperado:
        return False, 503, ("token nao configurado: defina BANKER_TOKEN "
                            "(ou IA_JUIZA_TOKEN) no Render")
    recebido = str(token_header or "").strip()
    if not recebido and token_body and (
            os.environ.get("BANKER_TOKEN_BODY", "0") == "1"
            or os.environ.get("IA_JUIZA_TOKEN_QUERY", "0") == "1"):
        recebido = str(token_body).strip()
    if not recebido and (cabecalho or "").lower().startswith("bearer "):
        recebido = cabecalho[7:].strip()
    if not recebido or not hmac.compare_digest(recebido, esperado):
        return False, 401, "token invalido"
    return True, 200, "ok"


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS diamantes_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT NOT NULL,
        servidor TEXT NOT NULL DEFAULT 'brasilia', delta INTEGER NOT NULL,
        motivo TEXT, referencia TEXT, criado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS banker_contas (
        nick_norm TEXT NOT NULL, servidor TEXT NOT NULL, nick TEXT NOT NULL,
        criado_em INTEGER NOT NULL, atualizado_em INTEGER NOT NULL,
        PRIMARY KEY (nick_norm, servidor));
    CREATE TABLE IF NOT EXISTS banker_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT, protocolo TEXT NOT NULL,
        nick_norm TEXT NOT NULL, servidor TEXT NOT NULL,
        delta INTEGER NOT NULL, saldo_apos INTEGER NOT NULL,
        tipo TEXT NOT NULL, contraparte TEXT, motivo TEXT,
        criado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS banker_operacoes (
        protocolo TEXT PRIMARY KEY, tipo TEXT NOT NULL,
        nick_norm TEXT NOT NULL, nick TEXT NOT NULL,
        servidor TEXT NOT NULL, destino_norm TEXT, destino TEXT,
        moeda TEXT NOT NULL DEFAULT 'dinheiro', valor INTEGER NOT NULL,
        taxa INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
        idempotency_key TEXT UNIQUE, detalhe TEXT,
        criado_em INTEGER NOT NULL, atualizado_em INTEGER NOT NULL,
        concluido_em INTEGER);
    CREATE TABLE IF NOT EXISTS banker_emprestimos (
        protocolo TEXT PRIMARY KEY, nick_norm TEXT NOT NULL,
        servidor TEXT NOT NULL, principal INTEGER NOT NULL,
        total_devido INTEGER NOT NULL, pago INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'ATIVO',
        criado_em INTEGER NOT NULL, vence_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_banker_ledger_conta
        ON banker_ledger(nick_norm, servidor, id);
    CREATE INDEX IF NOT EXISTS idx_banker_op_status
        ON banker_operacoes(status, servidor, criado_em);
    """)
    return con


def _nick(n):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if len(n) < 3:
        raise ValueError("informe o nick exato do personagem")
    return n


def _servidor(s):
    s = re.sub(r"[^a-z0-9_-]", "", str(s or "brasilia").lower())[:30]
    return s or "brasilia"


def _valor(v, teto):
    if isinstance(v, bool):
        raise ValueError("valor invalido")
    if isinstance(v, float) and not v.is_integer():
        raise ValueError("valor deve ser inteiro")
    try:
        v = int(str(v).strip())
    except (TypeError, ValueError):
        raise ValueError("valor invalido")
    if v <= 0:
        raise ValueError("valor deve ser positivo")
    if v > teto:
        raise ValueError(f"valor acima do limite por operacao ({teto})")
    return v


def _protocolo(con):
    alfabeto = string.ascii_uppercase + string.digits
    while True:
        p = "BBR-BAN-" + "".join(secrets.choice(alfabeto) for _ in range(6))
        if not con.execute("SELECT 1 FROM banker_operacoes WHERE "
                           "protocolo=?", (p,)).fetchone():
            return p


def _garantir_conta(con, nick, servidor, agora):
    con.execute(
        "INSERT INTO banker_contas(nick_norm,servidor,nick,criado_em,"
        "atualizado_em) VALUES(?,?,?,?,?) ON CONFLICT(nick_norm,servidor) "
        "DO UPDATE SET nick=excluded.nick, atualizado_em=excluded.atualizado_em",
        (nick.lower(), servidor, nick, agora, agora))


def _saldo_dinheiro(con, nick_norm, servidor):
    r = con.execute("SELECT COALESCE(SUM(delta),0) s FROM banker_ledger "
                    "WHERE nick_norm=? AND servidor=?",
                    (nick_norm, servidor)).fetchone()
    return int(r["s"])


def _saldo_diamantes(con, nick, servidor):
    # Mesma soma de diamantes.saldo(): carteira unica, sem duplicar.
    r = con.execute("SELECT COALESCE(SUM(delta),0) s FROM diamantes_ledger "
                    "WHERE nick=? COLLATE NOCASE AND servidor=?",
                    (nick, servidor)).fetchone()
    return int(r["s"])


def _lancar_dinheiro(con, protocolo, nick, servidor, delta, tipo,
                     contraparte="", motivo=""):
    novo = _saldo_dinheiro(con, nick.lower(), servidor) + delta
    if novo < 0:
        raise ValueError("saldo insuficiente")
    con.execute(
        "INSERT INTO banker_ledger(protocolo,nick_norm,servidor,delta,"
        "saldo_apos,tipo,contraparte,motivo,criado_em) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (protocolo, nick.lower(), servidor, delta, novo, tipo,
         contraparte, str(motivo)[:120], int(time.time())))
    return novo


def _lancar_diamantes(con, protocolo, nick, servidor, delta, motivo):
    if _saldo_diamantes(con, nick, servidor) + delta < 0:
        raise ValueError("saldo de diamantes insuficiente")
    con.execute(
        "INSERT INTO diamantes_ledger(nick,servidor,delta,motivo,referencia,"
        "criado_em) VALUES(?,?,?,?,?,?)",
        (nick, servidor, delta, str(motivo)[:120], protocolo,
         int(time.time())))


def _emprestimo_ativo(con, nick_norm, servidor):
    return con.execute(
        "SELECT * FROM banker_emprestimos WHERE nick_norm=? AND servidor=? "
        "AND status='ATIVO' ORDER BY criado_em DESC LIMIT 1",
        (nick_norm, servidor)).fetchone()


def _resumo(con, nick, servidor):
    emp = _emprestimo_ativo(con, nick.lower(), servidor)
    return {
        "nick": nick, "servidor": servidor,
        "dinheiro": _saldo_dinheiro(con, nick.lower(), servidor),
        "diamantes": _saldo_diamantes(con, nick, servidor),
        "emprestimo": ({"protocolo": emp["protocolo"],
                        "principal": emp["principal"],
                        "total_devido": emp["total_devido"],
                        "pago": emp["pago"],
                        "restante": emp["total_devido"] - emp["pago"],
                        "vence_em": emp["vence_em"],
                        "vencido": emp["vence_em"] < int(time.time())}
                       if emp else None),
        "limites": limites(),
    }


def saldo(nick, servidor="brasilia"):
    nick, servidor = _nick(nick), _servidor(servidor)
    with _trava, _con() as con:
        _garantir_conta(con, nick, servidor, int(time.time()))
        return _resumo(con, nick, servidor)


def extrato(nick, servidor="brasilia", limite=50):
    nick, servidor = _nick(nick), _servidor(servidor)
    limite = max(1, min(int(limite or 50), 100))
    with _trava, _con() as con:
        _garantir_conta(con, nick, servidor, int(time.time()))
        dinheiro = [dict(r) for r in con.execute(
            "SELECT protocolo,delta,saldo_apos,tipo,contraparte,motivo,"
            "criado_em FROM banker_ledger WHERE nick_norm=? AND servidor=? "
            "ORDER BY id DESC LIMIT ?", (nick.lower(), servidor, limite))]
        diamantes = [dict(r) for r in con.execute(
            "SELECT referencia AS protocolo,delta,motivo,criado_em FROM "
            "diamantes_ledger WHERE nick=? COLLATE NOCASE AND servidor=? "
            "ORDER BY id DESC LIMIT ?", (nick, servidor, limite))]
        pendentes = [dict(r) for r in con.execute(
            "SELECT protocolo,tipo,moeda,valor,taxa,status,criado_em FROM "
            "banker_operacoes WHERE nick_norm=? AND servidor=? AND "
            "status='PENDENTE_JOGO' ORDER BY criado_em",
            (nick.lower(), servidor))]
        base = _resumo(con, nick, servidor)
    itens = ([dict(i, moeda="dinheiro") for i in dinheiro]
             + [dict(i, moeda="diamantes", tipo="diamantes",
                     saldo_apos=None, contraparte="") for i in diamantes])
    itens.sort(key=lambda i: i["criado_em"], reverse=True)
    base.update({"extrato": itens[:limite], "pendentes": pendentes})
    return base


def _saidas_24h(con, nick_norm, servidor):
    r = con.execute(
        "SELECT COALESCE(SUM(valor+taxa),0) s FROM banker_operacoes WHERE "
        "nick_norm=? AND servidor=? AND moeda='dinheiro' AND tipo IN "
        "('saque','transferencia','pagamento_emprestimo') AND status IN "
        "('PENDENTE_JOGO','CONCLUIDO') AND criado_em>=?",
        (nick_norm, servidor, int(time.time()) - 86400)).fetchone()
    return int(r["s"])


def _operacao_dict(con, row):
    d = dict(row)
    d.update(_resumo(con, row["nick"], row["servidor"]))
    return d


def operacao(tipo, nick, valor, servidor="brasilia", destino=None,
             moeda="dinheiro", idempotency_key=None, motivo=""):
    """Cria/aplica uma operacao. Ver docstring do modulo p/ os estados."""
    tipo = str(tipo or "").strip().lower()
    if tipo not in TIPOS or tipo == "ajuste_staff":
        raise ValueError("tipo de operacao invalido")
    moeda = str(moeda or "dinheiro").strip().lower()
    if moeda not in MOEDAS:
        raise ValueError("moeda invalida (dinheiro ou diamantes)")
    if moeda == "diamantes" and tipo != "transferencia":
        raise ValueError("diamantes: so transferencia entre jogadores "
                         "(deposito/saque sao da loja/doacao)")
    nick, servidor = _nick(nick), _servidor(servidor)
    lim = limites()
    teto = (lim["limite_operacao_diamantes"] if moeda == "diamantes"
            else lim["emprestimo_max"] if tipo == "emprestimo"
            else lim["limite_operacao_dinheiro"])
    valor = _valor(valor, teto)
    destino = _nick(destino) if destino else None
    if tipo == "transferencia":
        if not destino:
            raise ValueError("informe o nick de destino")
        if destino.lower() == nick.lower():
            raise ValueError("nao pode transferir para si mesmo")
    chave = str(idempotency_key or "").strip()[:80] or None
    if not chave:
        raise ValueError("idempotency_key obrigatoria (anti-duplicidade)")
    taxa = 0
    if tipo == "transferencia" and moeda == "dinheiro":
        taxa = -(-valor * lim["taxa_transferencia_pct"] // 100)
    agora = int(time.time())
    with _trava:
        con = _con()
        try:
            con.execute("BEGIN IMMEDIATE")
            existente = con.execute(
                "SELECT * FROM banker_operacoes WHERE idempotency_key=?",
                (chave,)).fetchone()
            if existente:
                mesmo = (existente["tipo"] == tipo
                         and existente["nick_norm"] == nick.lower()
                         and existente["servidor"] == servidor
                         and existente["valor"] == valor
                         and existente["moeda"] == moeda
                         and (existente["destino_norm"] or None)
                         == (destino.lower() if destino else None))
                if not mesmo:
                    raise ValueError("idempotency_key ja usada com "
                                     "dados diferentes")
                con.commit()
                return dict(_operacao_dict(con, existente),
                            ja_existia=True)
            _garantir_conta(con, nick, servidor, agora)
            if destino:
                _garantir_conta(con, destino, servidor, agora)
            if moeda == "dinheiro" and tipo in (
                    "saque", "transferencia", "pagamento_emprestimo"):
                if _saidas_24h(con, nick.lower(), servidor) + valor + taxa \
                        > lim["limite_diario_saidas"]:
                    raise ValueError("limite diario de saidas atingido")
            protocolo = _protocolo(con)
            status = "CONCLUIDO"
            if tipo == "deposito":
                status = "PENDENTE_JOGO"  # credita so apos confirmar
            elif tipo == "saque":
                status = "PENDENTE_JOGO"
                _lancar_dinheiro(con, protocolo, nick, servidor, -valor,
                                 "saque_reserva", motivo=motivo)
            elif tipo == "transferencia" and moeda == "dinheiro":
                _lancar_dinheiro(con, protocolo, nick, servidor,
                                 -(valor + taxa), "transferencia_saida",
                                 contraparte=destino, motivo=motivo)
                _lancar_dinheiro(con, protocolo, destino, servidor, valor,
                                 "transferencia_entrada",
                                 contraparte=nick, motivo=motivo)
            elif tipo == "transferencia":  # diamantes, carteira unica
                _lancar_diamantes(con, protocolo, nick, servidor, -valor,
                                  f"banker transferencia p/ {destino}")
                _lancar_diamantes(con, protocolo, destino, servidor, valor,
                                  f"banker transferencia de {nick}")
            elif tipo == "emprestimo":
                if not lim["emprestimo_ativo"]:
                    raise ValueError("emprestimo desativado")
                if _emprestimo_ativo(con, nick.lower(), servidor):
                    raise ValueError("ja existe emprestimo ativo; "
                                     "quite antes de outro")
                total = valor + -(-valor * lim["emprestimo_juros_pct"] // 100)
                con.execute(
                    "INSERT INTO banker_emprestimos(protocolo,nick_norm,"
                    "servidor,principal,total_devido,criado_em,vence_em) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (protocolo, nick.lower(), servidor, valor, total, agora,
                     agora + lim["emprestimo_prazo_dias"] * 86400))
                _lancar_dinheiro(con, protocolo, nick, servidor, valor,
                                 "emprestimo_credito", motivo=motivo)
            elif tipo == "pagamento_emprestimo":
                emp = _emprestimo_ativo(con, nick.lower(), servidor)
                if not emp:
                    raise ValueError("sem emprestimo ativo")
                restante = emp["total_devido"] - emp["pago"]
                if valor > restante:
                    raise ValueError(
                        f"pagamento acima do restante ({restante})")
                _lancar_dinheiro(con, protocolo, nick, servidor, -valor,
                                 "emprestimo_pagamento", motivo=motivo)
                pago = emp["pago"] + valor
                con.execute(
                    "UPDATE banker_emprestimos SET pago=?, status=? WHERE "
                    "protocolo=?",
                    (pago, "PAGO" if pago >= emp["total_devido"] else "ATIVO",
                     emp["protocolo"]))
            con.execute(
                "INSERT INTO banker_operacoes(protocolo,tipo,nick_norm,nick,"
                "servidor,destino_norm,destino,moeda,valor,taxa,status,"
                "idempotency_key,detalhe,criado_em,atualizado_em,"
                "concluido_em) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (protocolo, tipo, nick.lower(), nick, servidor,
                 destino.lower() if destino else None, destino, moeda,
                 valor, taxa, status, chave, str(motivo)[:120], agora,
                 agora, agora if status == "CONCLUIDO" else None))
            row = con.execute("SELECT * FROM banker_operacoes WHERE "
                              "protocolo=?", (protocolo,)).fetchone()
            resultado = _operacao_dict(con, row)
            con.commit()
            return resultado
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def confirmar(protocolo, resultado):
    """Gamemode confirma operacao PENDENTE_JOGO: aplicado|falhou.

    Idempotente: confirmar de novo devolve o estado final sem
    creditar/estornar outra vez."""
    protocolo = str(protocolo or "").strip().upper()
    resultado = str(resultado or "").strip().lower()
    if resultado not in ("aplicado", "falhou"):
        raise ValueError("resultado deve ser aplicado ou falhou")
    agora = int(time.time())
    with _trava:
        con = _con()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM banker_operacoes WHERE "
                              "protocolo=?", (protocolo,)).fetchone()
            if not row:
                raise ValueError("protocolo nao encontrado")
            if row["status"] != "PENDENTE_JOGO":
                con.commit()
                return dict(_operacao_dict(con, row), ja_existia=True)
            if row["tipo"] == "deposito" and resultado == "aplicado":
                _lancar_dinheiro(con, protocolo, row["nick"],
                                 row["servidor"], row["valor"],
                                 "deposito", motivo=row["detalhe"] or "")
                novo = "CONCLUIDO"
            elif row["tipo"] == "deposito":
                novo = "CANCELADO"
            elif row["tipo"] == "saque" and resultado == "aplicado":
                novo = "CONCLUIDO"
            elif row["tipo"] == "saque":
                _lancar_dinheiro(con, protocolo, row["nick"],
                                 row["servidor"], row["valor"],
                                 "saque_estorno")
                novo = "ESTORNADO"
            else:
                raise ValueError("operacao nao aguarda confirmacao do jogo")
            con.execute(
                "UPDATE banker_operacoes SET status=?, atualizado_em=?, "
                "concluido_em=? WHERE protocolo=? AND status='PENDENTE_JOGO'",
                (novo, agora, agora, protocolo))
            row = con.execute("SELECT * FROM banker_operacoes WHERE "
                              "protocolo=?", (protocolo,)).fetchone()
            resultado_dict = _operacao_dict(con, row)
            con.commit()
            return resultado_dict
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def pendentes(servidor="brasilia", limite=50):
    servidor = _servidor(servidor)
    # Deposito pendente velho (>24h) expira sem creditar. Saque pendente
    # NUNCA estorna sozinho: o dinheiro pode ja ter sido entregue.
    with _trava, _con() as con:
        con.execute(
            "UPDATE banker_operacoes SET status='CANCELADO', "
            "atualizado_em=? WHERE tipo='deposito' AND "
            "status='PENDENTE_JOGO' AND criado_em<?",
            (int(time.time()), int(time.time()) - 86400))
        rows = con.execute(
            "SELECT protocolo,tipo,nick,servidor,destino,moeda,valor,taxa,"
            "status,criado_em FROM banker_operacoes WHERE "
            "status='PENDENTE_JOGO' AND servidor=? ORDER BY criado_em "
            "LIMIT ?", (servidor, max(1, min(int(limite or 50), 100)))
        ).fetchall()
    return [dict(r) for r in rows]


def ajuste_staff(nick, moeda, delta, servidor="brasilia", motivo="",
                 idempotency_key=None):
    """Staff credita/debita (token no painel). Nunca saldo negativo."""
    nick, servidor = _nick(nick), _servidor(servidor)
    moeda = str(moeda or "").strip().lower()
    if moeda not in MOEDAS:
        raise ValueError("moeda invalida (dinheiro ou diamantes)")
    if isinstance(delta, bool):
        raise ValueError("delta invalido")
    try:
        delta = int(str(delta).strip())
    except (TypeError, ValueError):
        raise ValueError("delta invalido")
    if delta == 0 or abs(delta) > 10_000_000:
        raise ValueError("delta fora do permitido")
    chave = str(idempotency_key or "").strip()[:80] or None
    if not chave:
        raise ValueError("idempotency_key obrigatoria (anti-duplicidade)")
    agora = int(time.time())
    with _trava:
        con = _con()
        try:
            con.execute("BEGIN IMMEDIATE")
            existente = con.execute(
                "SELECT * FROM banker_operacoes WHERE idempotency_key=?",
                (chave,)).fetchone()
            if existente:
                con.commit()
                return dict(_operacao_dict(con, existente), ja_existia=True)
            _garantir_conta(con, nick, servidor, agora)
            protocolo = _protocolo(con)
            if moeda == "dinheiro":
                _lancar_dinheiro(con, protocolo, nick, servidor, delta,
                                 "ajuste_staff", motivo=motivo)
            else:
                _lancar_diamantes(con, protocolo, nick, servidor, delta,
                                  f"ajuste staff: {motivo}"[:120])
            con.execute(
                "INSERT INTO banker_operacoes(protocolo,tipo,nick_norm,nick,"
                "servidor,moeda,valor,taxa,status,idempotency_key,detalhe,"
                "criado_em,atualizado_em,concluido_em) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (protocolo, "ajuste_staff", nick.lower(), nick, servidor,
                 moeda, delta, 0, "CONCLUIDO", chave, str(motivo)[:120],
                 agora, agora, agora))
            row = con.execute("SELECT * FROM banker_operacoes WHERE "
                              "protocolo=?", (protocolo,)).fetchone()
            resultado = _operacao_dict(con, row)
            con.commit()
            return resultado
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


# ---------- formato texto p/ Pawn (a_http nao parseia JSON bem) ----------
def _limpo(texto):
    return re.sub(r"[|\r\n]", " ", str(texto or ""))[:120]


def texto_operacao(r):
    return "OK|{}|{}|{}|{}|{}|{}|{}".format(
        r["protocolo"], r["status"], r["dinheiro"], r["diamantes"],
        r["valor"], r["taxa"], _limpo(r["tipo"]))


def texto_saldo(r):
    emp = r.get("emprestimo") or {}
    return "OK|SALDO|{}|{}|{}|{}".format(
        r["dinheiro"], r["diamantes"], emp.get("restante", 0),
        _limpo(r["nick"]))


def texto_extrato(r):
    linhas = [texto_saldo(r)]
    for i in r["extrato"][:15]:
        linhas.append("EXT|{}|{}|{}|{}|{}".format(
            i["criado_em"], i["moeda"], i["delta"],
            _limpo(i.get("tipo") or i.get("motivo")),
            _limpo(i.get("protocolo"))))
    return "\n".join(linhas) + "\n"


def texto_pendentes(rows):
    return "".join(
        "PEN|{}|{}|{}|{}|{}\n".format(
            r["protocolo"], r["tipo"], _limpo(r["nick"]), r["valor"],
            r["moeda"]) for r in rows)


def tratar_rota(rota, dados, qs=None):
    """Despacha rotas do banker. Retorna (status, corpo, eh_texto).

    Quem chama (painel.py) ja conferiu o token nas rotas
    /gamemode/* e /staff/* com autorizar(); /apk/banker e leitura.
    """
    dados, qs = dados or {}, qs or {}
    formato_texto = str(dados.get("formato") or qs.get("formato")
                        or "").lower() == "texto"
    try:
        if rota in ("/apk/banker", "/gamemode/banker/saldo",
                    "/staff/banker/conta"):
            nick = dados.get("nick") or (qs.get("nick") or [""])[0]
            servidor = dados.get("servidor") or (qs.get("servidor")
                                                 or ["brasilia"])[0]
            r = extrato(nick, servidor) if rota == "/apk/banker" \
                else saldo(nick, servidor)
            return (200, texto_saldo(r) + "\n", True) if formato_texto \
                else (200, r, False)
        if rota == "/gamemode/banker/extrato":
            r = extrato(dados.get("nick"), dados.get("servidor", "brasilia"))
            return (200, texto_extrato(r), True) if formato_texto \
                else (200, r, False)
        if rota == "/gamemode/banker/operacao":
            r = operacao(dados.get("tipo"), dados.get("nick"),
                         dados.get("valor"),
                         dados.get("servidor", "brasilia"),
                         destino=dados.get("destino"),
                         moeda=dados.get("moeda", "dinheiro"),
                         idempotency_key=dados.get("idempotency_key"),
                         motivo=dados.get("motivo", ""))
            return (200, texto_operacao(r) + "\n", True) if formato_texto \
                else (200, r, False)
        if rota == "/gamemode/banker/pendentes":
            rows = pendentes(dados.get("servidor", "brasilia"))
            return (200, texto_pendentes(rows), True) if formato_texto \
                else (200, {"pendentes": rows}, False)
        if rota == "/gamemode/banker/confirmar":
            r = confirmar(dados.get("protocolo"), dados.get("resultado"))
            return (200, texto_operacao(r) + "\n", True) if formato_texto \
                else (200, r, False)
        if rota == "/staff/banker/ajuste":
            r = ajuste_staff(dados.get("nick"), dados.get("moeda"),
                             dados.get("delta"),
                             dados.get("servidor", "brasilia"),
                             motivo=dados.get("motivo", ""),
                             idempotency_key=dados.get("idempotency_key"))
            return (200, texto_operacao(r) + "\n", True) if formato_texto \
                else (200, r, False)
    except (ValueError, TypeError) as exc:
        if formato_texto:
            return 400, f"ERRO|{_limpo(exc)}\n", True
        return 400, {"erro": str(exc)}, False
    return 404, {"erro": "rota banker nao encontrada"}, False


ROTAS_GAMEMODE = ("/gamemode/banker/saldo", "/gamemode/banker/extrato",
                  "/gamemode/banker/operacao", "/gamemode/banker/pendentes",
                  "/gamemode/banker/confirmar")
ROTAS_STAFF = ("/staff/banker/ajuste", "/staff/banker/conta")
