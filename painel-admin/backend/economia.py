#!/usr/bin/env python3
"""Economia / moeda Bless Brasil (registro no painel).

Moeda: Real Bless (R$ do jogo, codigo BBR). Este modulo NAO e a
carteira do jogador (quem guarda saldo e o gamemode); e o livro-caixa
(ledger) da cidade: cada emissao (fonte) e cada retirada (ralo) de
R$ do jogo vira uma linha append-only, idempotente pela `chave`, e o
relatorio mostra emitido, retirado, saldo circulante e o indicador
fontes vs ralos (inflacao/deflacao) em 24h e 7d.

Escala auditada (2026-12-29): payday civil ~R$350 a cada 20 min,
atividades R$1.500-4.000, multas R$500-10.000, diamante:
R$1 real = 10 diamantes e 10 diamantes = R$5.000 do jogo
(1 diamante = R$500 do jogo). Tudo isso e meta configuravel
(env ou POST /staff/economia/metas), nao constante gravada em pedra.

Fontes (entra R$ na circulacao): payday, salario, emprego, missao,
venda (parte do dono de negocio), premio, diamante_troca,
ajuste_staff.
Ralos (sai R$ da circulacao): multa, loja, posto, mecanica,
imposto, taxa, compra_negocio, aluguel, ajuste_staff_retirada.

Transferencia entre jogadores nao e fonte nem ralo: quando uma venda
credita o dono, registramos o ralo do comprador (loja/posto) e a
fonte `venda` da parte do dono; o liquido e so o imposto da
Prefeitura. Hooks leves em lojas_postos/mecanica/diamantes/ia_juiza
chamam registrar_seguro() (nunca quebram o fluxo principal).

Endpoints (painel.py): GET /apk/economia (publico),
POST /staff/economia/movimento, /gamemode/economia/movimento,
/gamemode/economia/lote, /staff/economia/metas,
/staff/economia/relatorio (token compartilhado existente).
Ver docs/economia-gamemode.md.

ATENCAO Render free: disco efemero; o SQLite some em deploy/restart.
"""
import json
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
DB_PATH = Path(os.environ.get("ECONOMIA_DB_PATH", STATE / "economia.db"))
_trava = threading.Lock()

MOEDA = {"nome": "Real Bless", "simbolo": "R$", "codigo": "BBR",
         "descricao": "Moeda do jogo do Bless Brasil (nao e dinheiro real)."}

FONTES = ("payday", "salario", "emprego", "missao", "venda", "premio",
          "diamante_troca", "ajuste_staff")
RALOS = ("multa", "loja", "posto", "mecanica", "imposto", "taxa",
         "compra_negocio", "aluguel", "ajuste_staff_retirada")
ALIASES = {"empregos": "emprego", "missoes": "missao", "missão": "missao",
           "vendas": "venda", "multas": "multa", "lojas": "loja",
           "postos": "posto", "impostos": "imposto", "taxas": "taxa",
           "diamantes": "diamante_troca", "troca_diamante": "diamante_troca",
           "salarios": "salario", "premios": "premio"}

# Metas/referencias padrao (sobrescreviveis por env ECONOMIA_<CHAVE>
# ou POST /staff/economia/metas; o valor salvo no banco vence o env).
METAS_PADRAO = {
    "payday_civil": 350,               # R$ jogo por payday civil
    "payday_intervalo_min": 20,        # minutos entre paydays
    "atividade_min": 1500,             # faixa de atividades/empregos
    "atividade_max": 4000,
    "multa_min": 500,                  # faixa de multas ajustadas
    "multa_max": 10000,
    "diamantes_por_real": 10,          # R$1 real = 10 diamantes
    "diamante_em_reais_jogo": 500,     # 10 diamantes = R$5.000 jogo
    "razao_fontes_ralos_alvo": 1.0,    # 1.0 = emite o que retira
    "razao_tolerancia": 0.2,           # +-20% ainda e "equilibrado"
    "saldo_circulante_alvo": 0,        # 0 = sem alvo definido
}
VALOR_MAX = 100_000_000  # teto anti-fraude por movimento


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(
        "CREATE TABLE IF NOT EXISTS economia_ledger ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " chave TEXT UNIQUE NOT NULL, protocolo TEXT UNIQUE NOT NULL,"
        " nick TEXT, servidor TEXT NOT NULL DEFAULT 'brasilia',"
        " categoria TEXT NOT NULL, tipo TEXT NOT NULL,"
        " valor INTEGER NOT NULL, delta INTEGER NOT NULL,"
        " motivo TEXT, referencia TEXT, origem TEXT,"
        " criado_em INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS idx_economia_criado"
        " ON economia_ledger(criado_em);"
        "CREATE INDEX IF NOT EXISTS idx_economia_nick"
        " ON economia_ledger(nick, servidor);"
        "CREATE TABLE IF NOT EXISTS economia_config ("
        " chave TEXT PRIMARY KEY, valor TEXT NOT NULL,"
        " atualizado_em INTEGER NOT NULL);")
    return con


def _nick(n, obrigatorio=False):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if obrigatorio and not n:
        raise ValueError("informe o nick")
    return n or None


def _servidor(s):
    s = re.sub(r"[^a-z0-9_-]", "", str(s or "brasilia").lower())[:30]
    return s or "brasilia"


def _categoria(c):
    c = ALIASES.get(str(c or "").strip().lower(),
                    str(c or "").strip().lower())
    if c in FONTES:
        return c, "fonte"
    if c in RALOS:
        return c, "ralo"
    raise ValueError(
        "categoria invalida; fontes: " + ", ".join(FONTES)
        + "; ralos: " + ", ".join(RALOS))


def metas():
    """Metas vigentes: padrao < env ECONOMIA_* < banco (staff)."""
    resultado = dict(METAS_PADRAO)
    for chave in resultado:
        bruto = os.environ.get("ECONOMIA_" + chave.upper())
        if bruto is None and chave == "diamantes_por_real":
            bruto = os.environ.get("DIAMANTES_POR_REAL")
        if bruto is not None:
            try:
                resultado[chave] = (float(bruto) if isinstance(
                    METAS_PADRAO[chave], float) else int(float(bruto)))
            except ValueError:
                pass
    try:
        with _trava, _con() as con:
            for r in con.execute("SELECT chave,valor FROM economia_config"):
                if r["chave"] in resultado:
                    resultado[r["chave"]] = json.loads(r["valor"])
    except Exception:
        pass
    return resultado


def definir_metas(novas):
    """Staff ajusta metas (so chaves conhecidas, valores sadios)."""
    if not isinstance(novas, dict) or not novas:
        raise ValueError("informe as metas a ajustar")
    limpas = {}
    for chave, valor in novas.items():
        chave = str(chave).strip().lower()
        if chave not in METAS_PADRAO:
            raise ValueError(f"meta desconhecida: {chave}")
        try:
            numero = (float(valor) if isinstance(METAS_PADRAO[chave], float)
                      else int(float(valor)))
        except (TypeError, ValueError):
            raise ValueError(f"meta {chave} deve ser numerica")
        if numero < 0 or numero > 10**12:
            raise ValueError(f"meta {chave} fora da faixa")
        if chave in ("diamantes_por_real", "diamante_em_reais_jogo",
                     "payday_intervalo_min") and numero < 1:
            raise ValueError(f"meta {chave} deve ser >= 1")
        limpas[chave] = numero
    with _trava, _con() as con:
        for chave, numero in limpas.items():
            con.execute(
                "INSERT INTO economia_config(chave,valor,atualizado_em)"
                " VALUES(?,?,?) ON CONFLICT(chave) DO UPDATE SET"
                " valor=excluded.valor,"
                " atualizado_em=excluded.atualizado_em",
                (chave, json.dumps(numero), int(time.time())))
    return {"metas": metas(), "atualizadas": sorted(limpas)}


def cambio():
    m = metas()
    por_real = int(m["diamantes_por_real"])
    por_diamante = int(m["diamante_em_reais_jogo"])
    return {
        "diamantes_por_real": por_real,
        "reais_jogo_por_diamante": por_diamante,
        "troca_padrao": {"diamantes": 10,
                         "reais_jogo": 10 * por_diamante},
        "exemplos": [
            {"reais_reais": r, "diamantes": r * por_real,
             "reais_jogo_se_trocar_tudo": r * por_real * por_diamante}
            for r in (1, 5, 10, 50, 100)],
    }


def converter(diamantes=None, reais_reais=None, reais_jogo=None):
    """Conversor de cambio (qualquer uma das tres pontas)."""
    m = metas()
    por_real = int(m["diamantes_por_real"])
    por_diamante = int(m["diamante_em_reais_jogo"])
    if diamantes is not None:
        d = int(diamantes)
    elif reais_reais is not None:
        d = int(float(reais_reais) * por_real)
    elif reais_jogo is not None:
        d = int(reais_jogo) // por_diamante
    else:
        raise ValueError("informe diamantes, reais_reais ou reais_jogo")
    if d < 0:
        raise ValueError("quantidade invalida")
    return {"diamantes": d, "reais_jogo": d * por_diamante,
            "reais_reais_equivalente": round(d / por_real, 2),
            "cambio": cambio()}


def _protocolo():
    alfabeto = string.ascii_uppercase + string.digits
    return "BBR-ECO-" + "".join(secrets.choice(alfabeto) for _ in range(6))


def registrar(categoria, valor, nick=None, servidor="brasilia",
              motivo="", referencia="", origem="staff", chave=None):
    """Registra um movimento no ledger (idempotente pela chave).

    Sem chave, gera uma (protocolo) -- ai repetir a chamada duplica;
    gamemode/staff devem mandar chave estavel (ex.: 'payday:<nick>:<ts>',
    protocolo da venda/multa). Mesma chave de novo: devolve o registro
    original com duplicado=True (e divergente=True se valor/categoria
    nao batem, sem gravar nada).
    """
    categoria, tipo = _categoria(categoria)
    try:
        valor = int(valor)
    except (TypeError, ValueError):
        raise ValueError("valor invalido")
    if valor <= 0 or valor > VALOR_MAX:
        raise ValueError(f"valor deve ser 1..{VALOR_MAX}")
    nick = _nick(nick)
    servidor = _servidor(servidor)
    chave = str(chave or "").strip()[:120] or _protocolo()
    delta = valor if tipo == "fonte" else -valor
    with _trava, _con() as con:
        existente = con.execute(
            "SELECT * FROM economia_ledger WHERE chave=?",
            (chave,)).fetchone()
        if existente:
            d = dict(existente)
            d["duplicado"] = True
            d["divergente"] = (d["valor"] != valor
                               or d["categoria"] != categoria)
            return d
        protocolo = _protocolo()
        con.execute(
            "INSERT INTO economia_ledger(chave,protocolo,nick,servidor,"
            "categoria,tipo,valor,delta,motivo,referencia,origem,"
            "criado_em) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (chave, protocolo, nick, servidor, categoria, tipo, valor,
             delta, str(motivo or "")[:160], str(referencia or "")[:80],
             str(origem or "staff")[:40], int(time.time())))
        linha = con.execute("SELECT * FROM economia_ledger WHERE chave=?",
                            (chave,)).fetchone()
    d = dict(linha)
    d["duplicado"] = False
    d["divergente"] = False
    return d


def registrar_seguro(*args, **kwargs):
    """Hook leve: registra se der, nunca quebra o fluxo chamador."""
    try:
        return registrar(*args, **kwargs)
    except Exception:
        return None


def registrar_lote(movimentos, origem="gamemode"):
    """Lote do gamemode (ex.: payday de todos online). Max 500."""
    if not isinstance(movimentos, list) or not movimentos:
        raise ValueError("informe a lista de movimentos")
    if len(movimentos) > 500:
        raise ValueError("lote maximo de 500 movimentos")
    registrados = duplicados = 0
    erros = []
    for i, mov in enumerate(movimentos):
        if not isinstance(mov, dict):
            erros.append({"indice": i, "erro": "movimento invalido"})
            continue
        try:
            r = registrar(mov.get("categoria"), mov.get("valor"),
                          nick=mov.get("nick"),
                          servidor=mov.get("servidor", "brasilia"),
                          motivo=mov.get("motivo", ""),
                          referencia=mov.get("referencia", ""),
                          origem=mov.get("origem", origem),
                          chave=mov.get("chave"))
            if r["duplicado"]:
                duplicados += 1
            else:
                registrados += 1
        except ValueError as exc:
            erros.append({"indice": i, "erro": str(exc)})
    return {"registrados": registrados, "duplicados": duplicados,
            "erros": erros}


def _janela(con, desde, m):
    r = con.execute(
        "SELECT COALESCE(SUM(CASE WHEN tipo='fonte' THEN valor END),0) f,"
        " COALESCE(SUM(CASE WHEN tipo='ralo' THEN valor END),0) r,"
        " COUNT(*) n FROM economia_ledger WHERE criado_em>=?",
        (desde,)).fetchone()
    fontes, ralos = int(r["f"]), int(r["r"])
    razao = round(fontes / ralos, 3) if ralos else None
    alvo = float(m["razao_fontes_ralos_alvo"]) or 1.0
    tol = float(m["razao_tolerancia"])
    if not fontes and not ralos:
        indicador = "sem_dados"
    elif razao is None:
        indicador = "inflacionario"  # so emitiu, nao retirou nada
    elif razao > alvo * (1 + tol):
        indicador = "inflacionario"
    elif razao < alvo * (1 - tol):
        indicador = "deflacionario"
    else:
        indicador = "equilibrado"
    return {"fontes": fontes, "ralos": ralos,
            "liquido": fontes - ralos, "movimentos": int(r["n"]),
            "razao_fontes_ralos": razao, "indicador": indicador}


def relatorio(servidor=None, ultimos=0):
    """Relatorio economico completo (sem lista de nicks por padrao)."""
    m = metas()
    agora = int(time.time())
    filtro, args = "", ()
    if servidor:
        filtro, args = " WHERE servidor=?", (_servidor(servidor),)
    with _trava, _con() as con:
        total = con.execute(
            "SELECT COALESCE(SUM(CASE WHEN tipo='fonte' THEN valor END),0)"
            " emitido, COALESCE(SUM(CASE WHEN tipo='ralo' THEN valor"
            " END),0) retirado, COUNT(*) n,"
            " COUNT(DISTINCT nick) jogadores FROM economia_ledger"
            + filtro, args).fetchone()
        por_categoria = {}
        for r in con.execute(
                "SELECT categoria,tipo,SUM(valor) total,COUNT(*) n"
                " FROM economia_ledger" + filtro
                + " GROUP BY categoria,tipo ORDER BY total DESC", args):
            por_categoria[r["categoria"]] = {
                "tipo": r["tipo"], "total": int(r["total"]),
                "movimentos": int(r["n"])}
        janelas = {}
        for nome, segundos in (("24h", 86400), ("7d", 7 * 86400)):
            if filtro:
                # _janela nao filtra servidor; janela global e o
                # indicador da cidade (servidor unico hoje: brasilia).
                pass
            janelas[nome] = _janela(con, agora - segundos, m)
        recentes = []
        if ultimos:
            recentes = [dict(r) for r in con.execute(
                "SELECT protocolo,nick,servidor,categoria,tipo,valor,"
                "motivo,referencia,origem,criado_em FROM economia_ledger"
                + filtro + " ORDER BY id DESC LIMIT ?",
                args + (max(1, min(100, int(ultimos))),))]
    emitido, retirado = int(total["emitido"]), int(total["retirado"])
    circulante = emitido - retirado
    alvo_saldo = int(m["saldo_circulante_alvo"])
    return {
        "moeda": MOEDA,
        "emitido": emitido,
        "retirado": retirado,
        "saldo_circulante": circulante,
        "movimentos": int(total["n"]),
        "jogadores_registrados": int(total["jogadores"]),
        "por_categoria": por_categoria,
        "janelas": janelas,
        "inflacao": {
            "indicador_24h": janelas["24h"]["indicador"],
            "indicador_7d": janelas["7d"]["indicador"],
            "razao_fontes_ralos_24h": janelas["24h"]["razao_fontes_ralos"],
            "razao_fontes_ralos_7d": janelas["7d"]["razao_fontes_ralos"],
            "leitura": ("razao > alvo+tolerancia = emitindo mais do que "
                        "retira (inflacionario); abaixo = deflacionario."),
        },
        "metas": m,
        "saldo_circulante_alvo": alvo_saldo or None,
        "saldo_vs_alvo_pct": (round(circulante * 100.0 / alvo_saldo, 1)
                              if alvo_saldo else None),
        "cambio_diamante": cambio(),
        "referencias": {
            "payday_civil": m["payday_civil"],
            "payday_intervalo_min": m["payday_intervalo_min"],
            "atividade_faixa": [m["atividade_min"], m["atividade_max"]],
            "multa_faixa": [m["multa_min"], m["multa_max"]],
        },
        "ultimos_movimentos": recentes,
        "gerado_em": agora,
    }


def resumo_publico(nick=None, servidor="brasilia"):
    """Resumo pro APK/site/Discord: sem dados sensiveis."""
    r = relatorio(servidor=servidor)
    r.pop("ultimos_movimentos", None)
    if nick:
        r["jogador"] = saldo_jogador(nick, servidor)
    return r


def saldo_jogador(nick, servidor="brasilia"):
    """Agregado registrado do jogador (nao e a carteira do gamemode)."""
    nick = _nick(nick, obrigatorio=True)
    servidor = _servidor(servidor)
    with _trava, _con() as con:
        r = con.execute(
            "SELECT COALESCE(SUM(CASE WHEN tipo='fonte' THEN valor END),0)"
            " ganhou, COALESCE(SUM(CASE WHEN tipo='ralo' THEN valor END),0)"
            " gastou, COUNT(*) n FROM economia_ledger"
            " WHERE nick=? COLLATE NOCASE AND servidor=?",
            (nick, servidor)).fetchone()
        por_categoria = {x["categoria"]: int(x["total"]) for x in con.execute(
            "SELECT categoria,SUM(valor) total FROM economia_ledger"
            " WHERE nick=? COLLATE NOCASE AND servidor=?"
            " GROUP BY categoria", (nick, servidor))}
    return {"nick": nick, "servidor": servidor,
            "ganhou_registrado": int(r["ganhou"]),
            "gastou_registrado": int(r["gastou"]),
            "liquido_registrado": int(r["ganhou"]) - int(r["gastou"]),
            "movimentos": int(r["n"]), "por_categoria": por_categoria,
            "aviso": "Agregado do ledger do painel; o saldo real fica "
                     "na conta do jogo (gamemode)."}


def _fmt(v):
    return "R$ " + f"{int(v):,}".replace(",", ".")


def texto_discord():
    r = relatorio()
    j24, j7 = r["janelas"]["24h"], r["janelas"]["7d"]
    emoji = {"inflacionario": "📈", "deflacionario": "📉",
             "equilibrado": "⚖️", "sem_dados": "⏳"}
    linhas = [
        "💰 **ECONOMIA — BLESS BRASIL**",
        f"Moeda: **{MOEDA['nome']} ({MOEDA['simbolo']} do jogo)**",
        f"Emitido: **{_fmt(r['emitido'])}** · Retirado: "
        f"**{_fmt(r['retirado'])}** · Em circulação: "
        f"**{_fmt(r['saldo_circulante'])}**",
        f"{emoji[j24['indicador']]} Últimas 24h: fontes "
        f"{_fmt(j24['fontes'])} × ralos {_fmt(j24['ralos'])} "
        f"({j24['indicador']})",
        f"{emoji[j7['indicador']]} Últimos 7 dias: fontes "
        f"{_fmt(j7['fontes'])} × ralos {_fmt(j7['ralos'])} "
        f"({j7['indicador']})",
        f"💎 Câmbio: R$1 real = {r['cambio_diamante']['diamantes_por_real']}"
        f" diamantes · 10 💎 = "
        f"{_fmt(r['cambio_diamante']['troca_padrao']['reais_jogo'])} do jogo",
        f"🕐 Payday civil ~{_fmt(r['referencias']['payday_civil'])} a cada "
        f"{r['referencias']['payday_intervalo_min']} min · atividades "
        f"{_fmt(r['referencias']['atividade_faixa'][0])}–"
        f"{_fmt(r['referencias']['atividade_faixa'][1])} · multas "
        f"{_fmt(r['referencias']['multa_faixa'][0])}–"
        f"{_fmt(r['referencias']['multa_faixa'][1])}",
    ]
    return "\n".join(linhas)[:1990]
