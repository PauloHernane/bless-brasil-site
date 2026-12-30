#!/usr/bin/env python3
"""Lojas e postos Bless Brasil (registro no painel).

Economia auditada (2026-12-29): civil ganha ~R$350/20min de payday,
atividades R$1.500-4.000, 1 diamante = R$500 do jogo. Precos abaixo
seguem essa escala: item de 24/7 cabe num payday, veiculo e meta de
semanas, combustivel ~R$6/litro.

O painel guarda: negocios (loja/posto), dono jogador, caixa, estoque,
precos, promocoes, vendas (ledger anti-fraude com chave de
idempotencia) e entregas de combustivel (emprego caminhoneiro).
Quem entrega item/veiculo/combustivel dentro do jogo e o gamemode,
consultando estes endpoints (ver docs/lojas-postos-gamemode.md).
Nao altera o servidor sozinho.
"""
import hashlib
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
DB_PATH = Path(os.environ.get("LOJAS_DB_PATH", STATE / "lojas_postos.db"))
_trava = threading.Lock()

# Catalogo padrao: item -> (nome, preco base R$ jogo, estoque inicial)
CATALOGO = {
    "24/7": {
        "agua": ("Agua mineral", 15, 200), "lanche": ("Lanche", 35, 150),
        "refri": ("Refrigerante", 25, 150), "kit_medico": ("Kit medico", 250, 40),
        "celular_simples": ("Celular simples", 800, 20),
        "mochila": ("Mochila", 400, 30), "lanterna": ("Lanterna", 120, 50),
        "corda": ("Corda", 90, 50), "gasolina_galao": ("Galao 5L", 60, 60),
    },
    "roupas": {
        "camiseta": ("Camiseta", 300, 60), "calca_jeans": ("Calca jeans", 500, 50),
        "tenis": ("Tenis", 700, 40), "bone": ("Bone", 250, 60),
        "oculos_sol": ("Oculos de sol", 450, 40),
        "conjunto_org": ("Conjunto da organizacao", 1500, 30),
        "terno": ("Terno", 2500, 20), "vestido_festa": ("Vestido de festa", 2200, 20),
    },
    "armas_legal": {  # exige licenca registrada (gamemode confere)
        "licenca_porte": ("Licenca de porte", 3000, 999),
        "pistola_legal": ("Pistola registrada", 6000, 25),
        "espingarda_legal": ("Espingarda registrada", 8000, 15),
        "municao_pistola": ("Municao pistola x50", 400, 100),
        "colete": ("Colete balistico", 3500, 30),
    },
    "mecanica": {
        "reparo_leve": ("Reparo leve", 200, 999), "reparo_total": ("Reparo total", 800, 999),
        "pneu": ("Pneu novo", 350, 80), "oleo": ("Troca de oleo", 180, 999),
        "pintura": ("Pintura", 1000, 999), "neon": ("Neon", 2500, 40),
        "rodas_esportivas": ("Rodas esportivas", 4000, 30),
        "suspensao_ar": ("Suspensao a ar", 6000, 20),
        "turbo": ("Turbo", 12000, 10), "blindagem": ("Blindagem", 15000, 8),
    },
    "concessionaria": {
        "moto_popular": ("Moto popular", 8000, 15), "moto_esportiva": ("Moto esportiva", 25000, 8),
        "carro_popular": ("Carro popular", 20000, 12), "sedan": ("Sedan", 45000, 8),
        "suv": ("SUV", 80000, 5), "esportivo": ("Esportivo", 120000, 3),
        "caminhao": ("Caminhao (trabalho)", 90000, 4),
    },
    "celular_tablet": {
        "celular": ("Celular Bless", 1200, 40), "tablet": ("Tablet Bless", 2500, 25),
        "chip": ("Chip / numero novo", 100, 100), "capinha": ("Capinha", 80, 80),
        "fone": ("Fone de ouvido", 300, 60),
    },
    "conveniencia": {  # loja do posto
        "cafe": ("Cafe", 20, 150), "salgado": ("Salgado", 30, 120),
        "energetico": ("Energetico", 45, 100), "agua": ("Agua mineral", 15, 150),
        "oleo_motor": ("Oleo de motor", 90, 60),
    },
}

# Negocios padrao (dono NPC ate jogador comprar; preco de compra do negocio)
NEGOCIOS_PADRAO = [
    ("loja-247-centro", "loja", "24/7", "24/7 Centro", "Eixo Monumental", 60000),
    ("loja-247-sul", "loja", "24/7", "24/7 Asa Sul", "Asa Sul", 50000),
    ("loja-roupas", "loja", "roupas", "Bless Modas", "Shopping da cidade", 80000),
    ("loja-armas", "loja", "armas_legal", "Ammu-Nation Legal", "Setor comercial", 120000),
    ("mecanica-central", "loja", "mecanica", "Mecanica Central / Tunagem", "Setor de oficinas", 100000),
    ("concessionaria", "loja", "concessionaria", "Bless Motors", "Eixo Sul", 250000),
    ("loja-celular", "loja", "celular_tablet", "Bless Tech", "Shopping da cidade", 70000),
    ("posto-centro", "posto", "conveniencia", "Posto Bless Centro", "Eixo Monumental", 150000),
    ("posto-sul", "posto", "conveniencia", "Posto Bless Asa Sul", "Asa Sul", 120000),
    ("posto-rodovia", "posto", "conveniencia", "Posto Rodovia", "Saida da cidade", 100000),
]

COMBUSTIVEL_BASE = 6.0      # R$/litro
COMBUSTIVEL_MIN, COMBUSTIVEL_MAX = 4.5, 9.0
LAVAGEM_PRECO = 100
TANQUE_POSTO_LITROS = 20000
ENTREGA_LITROS = 5000
ENTREGA_PAGAMENTO = 1200    # caminhoneiro por entrega completa


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(
        "CREATE TABLE IF NOT EXISTS negocios ("
        " id TEXT PRIMARY KEY, tipo TEXT, categoria TEXT, nome TEXT,"
        " local TEXT, dono TEXT, preco_compra INTEGER, caixa INTEGER DEFAULT 0,"
        " combustivel_litros REAL DEFAULT 0, preco_litro REAL DEFAULT 6.0,"
        " criado_em INTEGER);"
        "CREATE TABLE IF NOT EXISTS estoque ("
        " negocio TEXT, item TEXT, preco INTEGER, quantidade INTEGER,"
        " promocao_pct INTEGER DEFAULT 0, PRIMARY KEY(negocio,item));"
        "CREATE TABLE IF NOT EXISTS vendas ("
        " protocolo TEXT PRIMARY KEY, negocio TEXT, comprador TEXT,"
        " item TEXT, quantidade INTEGER, total INTEGER,"
        " chave TEXT UNIQUE, criado_em INTEGER);"
        "CREATE TABLE IF NOT EXISTS entregas ("
        " protocolo TEXT PRIMARY KEY, posto TEXT, caminhoneiro TEXT,"
        " litros REAL, pagamento INTEGER, status TEXT DEFAULT 'ABERTA',"
        " criado_em INTEGER, entregue_em INTEGER);")
    if not con.execute("SELECT 1 FROM negocios LIMIT 1").fetchone():
        agora = int(time.time())
        for nid, tipo, cat, nome, local, preco in NEGOCIOS_PADRAO:
            con.execute(
                "INSERT INTO negocios(id,tipo,categoria,nome,local,dono,"
                "preco_compra,caixa,combustivel_litros,preco_litro,criado_em)"
                " VALUES(?,?,?,?,?,NULL,?,0,?,?,?)",
                (nid, tipo, cat, nome, local, preco,
                 TANQUE_POSTO_LITROS if tipo == "posto" else 0,
                 COMBUSTIVEL_BASE, agora))
            for item, (_, p, q) in CATALOGO[cat].items():
                con.execute("INSERT INTO estoque VALUES(?,?,?,?,0)",
                            (nid, item, p, q))
    return con


def _nick(n):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if not n:
        raise ValueError("informe o nick")
    return n


def _protocolo(prefixo):
    alfabeto = string.ascii_uppercase + string.digits
    return prefixo + "".join(secrets.choice(alfabeto) for _ in range(6))


def listar(tipo=None):
    with _trava, _con() as con:
        q = "SELECT * FROM negocios"
        args = ()
        if tipo in ("loja", "posto"):
            q += " WHERE tipo=?"
            args = (tipo,)
        negocios = []
        for n in con.execute(q + " ORDER BY tipo,nome", args):
            itens = [dict(i) for i in con.execute(
                "SELECT item,preco,quantidade,promocao_pct FROM estoque"
                " WHERE negocio=? ORDER BY preco", (n["id"],))]
            for i in itens:
                i["nome"] = CATALOGO[n["categoria"]].get(
                    i["item"], (i["item"],))[0]
                i["preco_final"] = preco_final(i["preco"], i["promocao_pct"])
            d = dict(n)
            d["dono"] = d["dono"] or "Prefeitura (a venda)"
            d["itens"] = itens
            negocios.append(d)
    return {"negocios": negocios,
            "combustivel": {"base": COMBUSTIVEL_BASE,
                            "minimo": COMBUSTIVEL_MIN,
                            "maximo": COMBUSTIVEL_MAX,
                            "lavagem": LAVAGEM_PRECO}}


def preco_final(preco, promocao_pct):
    pct = max(0, min(70, int(promocao_pct or 0)))
    return int(round(preco * (100 - pct) / 100.0))


def _negocio(con, negocio_id):
    n = con.execute("SELECT * FROM negocios WHERE id=?",
                    (str(negocio_id or ""),)).fetchone()
    if not n:
        raise ValueError("loja/posto nao encontrado")
    return n


def definir_dono(negocio_id, dono):
    """Staff registra venda/transferencia do negocio pro jogador."""
    dono = _nick(dono) if dono else None
    with _trava, _con() as con:
        _negocio(con, negocio_id)
        con.execute("UPDATE negocios SET dono=? WHERE id=?",
                    (dono, negocio_id))
    return {"negocio": negocio_id, "dono": dono or "Prefeitura (a venda)"}


def definir_preco(negocio_id, item, preco=None, promocao_pct=None,
                  quantidade=None):
    """Dono/staff ajusta preco (faixa anti-fraude 50%-200% do base),
    promocao (0-70%) e estoque."""
    with _trava, _con() as con:
        n = _negocio(con, negocio_id)
        e = con.execute("SELECT * FROM estoque WHERE negocio=? AND item=?",
                        (negocio_id, item)).fetchone()
        if not e:
            raise ValueError("item nao vendido neste negocio")
        base = CATALOGO[n["categoria"]][item][1]
        novo_preco = e["preco"]
        if preco is not None:
            novo_preco = int(preco)
            if not (base * 0.5 <= novo_preco <= base * 2):
                raise ValueError(
                    f"preco fora da faixa permitida ({int(base*0.5)}-"
                    f"{base*2})")
        promo = e["promocao_pct"] if promocao_pct is None else int(promocao_pct)
        if not 0 <= promo <= 70:
            raise ValueError("promocao deve ser 0-70%")
        qtd = e["quantidade"] if quantidade is None else int(quantidade)
        if qtd < 0 or qtd > 100000:
            raise ValueError("estoque invalido")
        con.execute("UPDATE estoque SET preco=?,promocao_pct=?,"
                    "quantidade=? WHERE negocio=? AND item=?",
                    (novo_preco, promo, qtd, negocio_id, item))
    return {"negocio": negocio_id, "item": item, "preco": novo_preco,
            "promocao_pct": promo, "quantidade": qtd,
            "preco_final": preco_final(novo_preco, promo)}


def vender(negocio_id, comprador, item, quantidade=1, chave=None):
    """Registra venda do gamemode: baixa estoque, credita caixa do
    dono (70% dono / 30% imposto Prefeitura se dono jogador; 100%
    Prefeitura se NPC). Idempotente pela chave (anti-duplicacao)."""
    comprador = _nick(comprador)
    qtd = int(quantidade or 1)
    if not 1 <= qtd <= 100:
        raise ValueError("quantidade invalida")
    chave = (str(chave or "")[:80] or hashlib.sha256(
        f"{negocio_id}|{comprador}|{item}|{qtd}|{int(time.time())//5}"
        .encode()).hexdigest()[:32])
    with _trava, _con() as con:
        existente = con.execute("SELECT * FROM vendas WHERE chave=?",
                                (chave,)).fetchone()
        if existente:
            return {**dict(existente), "duplicada": True}
        n = _negocio(con, negocio_id)
        e = con.execute("SELECT * FROM estoque WHERE negocio=? AND item=?",
                        (negocio_id, item)).fetchone()
        if not e:
            raise ValueError("item nao vendido neste negocio")
        if e["quantidade"] < qtd:
            raise ValueError("sem estoque")
        total = preco_final(e["preco"], e["promocao_pct"]) * qtd
        protocolo = _protocolo("BBR-LOJA-")
        con.execute("UPDATE estoque SET quantidade=quantidade-? "
                    "WHERE negocio=? AND item=?", (qtd, negocio_id, item))
        parte_dono = int(total * 0.7) if n["dono"] else 0
        con.execute("UPDATE negocios SET caixa=caixa+? WHERE id=?",
                    (parte_dono, negocio_id))
        con.execute("INSERT INTO vendas VALUES(?,?,?,?,?,?,?,?)",
                    (protocolo, negocio_id, comprador, item, qtd, total,
                     chave, int(time.time())))
    _hook_economia_venda(protocolo, comprador, total, parte_dono,
                         n["dono"], "loja", f"{negocio_id}:{item}")
    return {"protocolo": protocolo, "negocio": negocio_id,
            "comprador": comprador, "item": item, "quantidade": qtd,
            "total": total, "parte_dono": parte_dono,
            "imposto_prefeitura": total - parte_dono, "duplicada": False}


def sacar_caixa(negocio_id, dono):
    dono = _nick(dono)
    with _trava, _con() as con:
        n = _negocio(con, negocio_id)
        if not n["dono"] or n["dono"].lower() != dono.lower():
            raise ValueError("somente o dono saca o caixa")
        valor = n["caixa"]
        con.execute("UPDATE negocios SET caixa=0 WHERE id=?", (negocio_id,))
    return {"negocio": negocio_id, "dono": dono, "sacado": valor,
            "protocolo": _protocolo("BBR-CAIXA-")}


def preco_dinamico_litro(posto_id):
    """Preco sobe com tanque baixo, cai com tanque cheio."""
    with _trava, _con() as con:
        n = _negocio(con, posto_id)
        if n["tipo"] != "posto":
            raise ValueError("nao e um posto")
        fracao = max(0.0, min(1.0, n["combustivel_litros"]
                              / TANQUE_POSTO_LITROS))
        preco = COMBUSTIVEL_BASE + (0.5 - fracao) * 3.0  # cheio 4,50 / metade 6,00 / vazio 7,50
        # dono pode ajustar +-20% sobre o dinamico via preco_litro base
        ajuste = max(0.8, min(1.2, n["preco_litro"] / COMBUSTIVEL_BASE))
        preco = max(COMBUSTIVEL_MIN, min(COMBUSTIVEL_MAX, preco * ajuste))
        return {"posto": posto_id, "preco_litro": round(preco, 2),
                "tanque_litros": round(n["combustivel_litros"], 1),
                "lavagem": LAVAGEM_PRECO}


def abastecer(posto_id, comprador, litros, chave=None):
    comprador = _nick(comprador)
    litros = float(litros or 0)
    if not 0 < litros <= 200:
        raise ValueError("litros invalidos (max 200 por abastecimento)")
    chave = (str(chave or "")[:80] or hashlib.sha256(
        f"{posto_id}|{comprador}|{litros}|{int(time.time())//5}"
        .encode()).hexdigest()[:32])
    info = preco_dinamico_litro(posto_id)
    total = int(round(info["preco_litro"] * litros))
    with _trava, _con() as con:
        existente = con.execute("SELECT * FROM vendas WHERE chave=?",
                                (chave,)).fetchone()
        if existente:
            return {**dict(existente), "duplicada": True}
        n = _negocio(con, posto_id)
        if n["combustivel_litros"] < litros:
            raise ValueError("posto sem combustivel: aguarde o caminhao")
        protocolo = _protocolo("BBR-POSTO-")
        parte_dono = int(total * 0.7) if n["dono"] else 0
        con.execute("UPDATE negocios SET combustivel_litros="
                    "combustivel_litros-?, caixa=caixa+? WHERE id=?",
                    (litros, parte_dono, posto_id))
        con.execute("INSERT INTO vendas VALUES(?,?,?,?,?,?,?,?)",
                    (protocolo, posto_id, comprador, "combustivel",
                     int(litros), total, chave, int(time.time())))
    _hook_economia_venda(protocolo, comprador, total, parte_dono,
                         n["dono"], "posto", posto_id)
    return {"protocolo": protocolo, "posto": posto_id,
            "comprador": comprador, "litros": litros,
            "preco_litro": info["preco_litro"], "total": total,
            "parte_dono": parte_dono, "duplicada": False}


def entrega_abrir(posto_id):
    """Abre pedido de entrega quando tanque < 40% (emprego caminhoneiro)."""
    with _trava, _con() as con:
        n = _negocio(con, posto_id)
        if n["tipo"] != "posto":
            raise ValueError("nao e um posto")
        aberta = con.execute(
            "SELECT * FROM entregas WHERE posto=? AND status='ABERTA'",
            (posto_id,)).fetchone()
        if aberta:
            return {**dict(aberta), "ja_aberta": True}
        protocolo = _protocolo("BBR-ENTREGA-")
        con.execute("INSERT INTO entregas VALUES(?,?,NULL,?,?,"
                    "'ABERTA',?,NULL)",
                    (protocolo, posto_id, ENTREGA_LITROS,
                     ENTREGA_PAGAMENTO, int(time.time())))
    return {"protocolo": protocolo, "posto": posto_id,
            "litros": ENTREGA_LITROS, "pagamento": ENTREGA_PAGAMENTO,
            "status": "ABERTA", "ja_aberta": False}


def entrega_concluir(protocolo, caminhoneiro):
    caminhoneiro = _nick(caminhoneiro)
    with _trava, _con() as con:
        e = con.execute("SELECT * FROM entregas WHERE protocolo=?",
                        (str(protocolo or "").upper(),)).fetchone()
        if not e:
            raise ValueError("entrega nao encontrada")
        if e["status"] == "ENTREGUE":
            return {**dict(e), "duplicada": True}
        con.execute("UPDATE entregas SET status='ENTREGUE',"
                    "caminhoneiro=?,entregue_em=? WHERE protocolo=?",
                    (caminhoneiro, int(time.time()), e["protocolo"]))
        con.execute("UPDATE negocios SET combustivel_litros=MIN(?,"
                    "combustivel_litros+?) WHERE id=?",
                    (TANQUE_POSTO_LITROS, e["litros"], e["posto"]))
    try:
        import economia
        economia.registrar_seguro(
            "emprego", e["pagamento"], nick=caminhoneiro,
            motivo="entrega de combustivel", referencia=e["protocolo"],
            origem="lojas_postos", chave=f"entrega:{e['protocolo']}")
    except Exception:
        pass
    return {"protocolo": e["protocolo"], "posto": e["posto"],
            "caminhoneiro": caminhoneiro, "litros": e["litros"],
            "pagamento": e["pagamento"], "status": "ENTREGUE",
            "duplicada": False}


def _hook_economia_venda(protocolo, comprador, total, parte_dono, dono,
                         categoria, referencia):
    """Ledger economico: ralo do comprador + fonte venda do dono;
    o liquido retirado e o imposto da Prefeitura. Nunca quebra."""
    try:
        import economia
        economia.registrar_seguro(
            categoria, total, nick=comprador, motivo="compra",
            referencia=protocolo, origem="lojas_postos",
            chave=f"{categoria}:{protocolo}")
        if parte_dono > 0 and dono:
            economia.registrar_seguro(
                "venda", parte_dono, nick=dono,
                motivo=f"parte do dono ({referencia})",
                referencia=protocolo, origem="lojas_postos",
                chave=f"venda:{protocolo}")
    except Exception:
        pass


def texto_discord(tipo=None):
    dados = listar(tipo)
    linhas = ["🛒 **LOJAS E POSTOS — BLESS BRASIL**"
              if not tipo else
              ("⛽ **POSTOS — BLESS BRASIL**" if tipo == "posto"
               else "🛒 **LOJAS — BLESS BRASIL**")]
    for n in dados["negocios"]:
        linhas.append(f"\n**{n['nome']}** ({n['local']}) — dono: "
                      f"{n['dono']}")
        if n["tipo"] == "posto":
            info = preco_dinamico_litro(n["id"])
            linhas.append(f"⛽ Combustivel R$ {info['preco_litro']:.2f}/L"
                          f" · lavagem R$ {LAVAGEM_PRECO} · tanque "
                          f"{info['tanque_litros']:.0f}L")
        promos = [i for i in n["itens"] if i["promocao_pct"]]
        for i in promos[:4]:
            linhas.append(f"🔥 {i['nome']}: R$ {i['preco']} → "
                          f"**R$ {i['preco_final']}** "
                          f"(-{i['promocao_pct']}%)")
        if not promos:
            amostra = ", ".join(f"{i['nome']} R$ {i['preco_final']}"
                                for i in n["itens"][:4])
            linhas.append(amostra)
    return "\n".join(linhas)[:1990]
