#!/usr/bin/env python3
"""Sistema de mecanica Bless Brasil.

Oficina com reparo, pintura, tunagem (altura/cambagem/neon/adesivos),
troca de pecas, guincho chamado pelo jogador, mecanico com patente e
comissao, dono de oficina e estoque de pecas.

Precos equilibrados com a economia auditada (civil ~R$350/20min de
payday; atividades R$1.500-4.000): servico comum custa menos que uma
atividade; tunagem completa e projeto de medio prazo.

Registro de pedidos no painel: protocolo BBR-MEC-XXXXXX, status
AGUARDANDO -> EM_SERVICO -> PRONTO -> ENTREGUE (ou CANCELADO).
Entrega/aplicacao no veiculo depende do gamemode consultar a fila.
"""
import os, re, secrets, sqlite3, string, threading, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("MECANICA_DB_PATH", STATE / "mecanica.db"))
_trava = threading.Lock()

# servico: (nome, preco R$ jogo, minutos, peca estoque ou None, patente minima)
SERVICOS = {
    "reparo_leve": ("Reparo leve (lataria)", 300, 2, None, 1),
    "reparo_medio": ("Reparo medio (lataria + motor)", 700, 4, "kit_reparo", 1),
    "reparo_total": ("Reparo total (restauracao)", 1200, 8, "kit_reparo", 2),
    "pintura": ("Pintura completa", 500, 3, "tinta", 1),
    "pintura_metalica": ("Pintura metalica/perolizada", 900, 5, "tinta_premium", 2),
    "altura": ("Suspensao altura (fixa/rosca/ar)", 900, 6, "suspensao", 2),
    "cambagem": ("Cambagem", 700, 5, "suspensao", 2),
    "neon": ("Neon (cor a escolha)", 800, 4, "neon", 1),
    "adesivo": ("Adesivos/vinil", 600, 4, "vinil", 1),
    "rodas": ("Rodas esportivas", 1000, 4, "rodas", 1),
    "motor": ("Motor reforcado", 2500, 10, "motor", 3),
    "freios": ("Freios esportivos", 900, 5, "freios", 2),
    "pneus": ("Pneus novos (jogo)", 400, 3, "pneus", 1),
    "blindagem": ("Blindagem veicular", 3000, 12, "blindagem", 3),
    "guincho": ("Guincho (chamada na cidade)", 350, 0, None, 1),
}

PATENTES = {
    1: ("Aprendiz", 0.10),
    2: ("Mecanico", 0.15),
    3: ("Mecanico Senior", 0.20),
    4: ("Chefe de Oficina", 0.25),
    5: ("Dono de Oficina", 0.30),
}

ESTOQUE_PADRAO = {"kit_reparo": 20, "tinta": 30, "tinta_premium": 10,
                  "suspensao": 8, "neon": 12, "vinil": 15, "rodas": 8,
                  "motor": 4, "freios": 10, "pneus": 20, "blindagem": 3}

def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH); con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS mecanica_pedidos ("
        "protocolo TEXT PRIMARY KEY, nick TEXT NOT NULL, veiculo TEXT,"
        "servico TEXT NOT NULL, preco INTEGER NOT NULL, minutos INTEGER,"
        "mecanico TEXT, patente INTEGER DEFAULT 1, comissao INTEGER DEFAULT 0,"
        "oficina TEXT DEFAULT 'Oficina Central Bless',"
        "status TEXT NOT NULL DEFAULT 'AGUARDANDO', local TEXT,"
        "criado_em INTEGER NOT NULL, atualizado_em INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS mecanica_estoque ("
        "peca TEXT PRIMARY KEY, quantidade INTEGER NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS mecanica_oficinas ("
        "nome TEXT PRIMARY KEY, dono TEXT, caixa INTEGER DEFAULT 0)")
    for peca, q in ESTOQUE_PADRAO.items():
        con.execute("INSERT OR IGNORE INTO mecanica_estoque VALUES(?,?)", (peca, q))
    con.execute("INSERT OR IGNORE INTO mecanica_oficinas(nome,dono) "
                "VALUES('Oficina Central Bless','')")
    return con

def _nick(n):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if not n: raise ValueError("informe o nick")
    return n

def catalogo():
    with _trava, _con() as con:
        estoque = {r["peca"]: r["quantidade"] for r in
                   con.execute("SELECT * FROM mecanica_estoque")}
        oficinas = [dict(r) for r in con.execute("SELECT * FROM mecanica_oficinas")]
    return {"servicos": [{"servico": k, "nome": v[0], "preco": v[1],
                          "minutos": v[2], "peca": v[3],
                          "patente_minima": v[4],
                          "estoque_peca": estoque.get(v[3]) if v[3] else None}
                         for k, v in SERVICOS.items()],
            "patentes": [{"nivel": k, "nome": v[0],
                          "comissao_pct": int(v[1] * 100)}
                         for k, v in PATENTES.items()],
            "estoque": estoque, "oficinas": oficinas}

def pedido(nick, servico, veiculo="", local="", oficina="Oficina Central Bless"):
    nick = _nick(nick)
    if servico not in SERVICOS: raise ValueError("servico nao existe")
    nome, preco, minutos, peca, patente_min = SERVICOS[servico]
    alfabeto = string.ascii_uppercase + string.digits
    with _trava, _con() as con:
        if peca:
            r = con.execute("SELECT quantidade FROM mecanica_estoque WHERE peca=?",
                            (peca,)).fetchone()
            if not r or r["quantidade"] <= 0:
                raise ValueError(f"sem estoque da peca {peca}, aguarde reposicao")
            con.execute("UPDATE mecanica_estoque SET quantidade=quantidade-1 "
                        "WHERE peca=?", (peca,))
        protocolo = "BBR-MEC-" + "".join(secrets.choice(alfabeto) for _ in range(6))
        con.execute("INSERT INTO mecanica_pedidos(protocolo,nick,veiculo,servico,"
                    "preco,minutos,oficina,local,criado_em) VALUES(?,?,?,?,?,?,?,?,?)",
                    (protocolo, nick, str(veiculo)[:60], servico, preco, minutos,
                     str(oficina)[:60], str(local)[:120], int(time.time())))
    return {"protocolo": protocolo, "servico": servico, "nome": nome,
            "preco": preco, "minutos": minutos, "status": "AGUARDANDO",
            "aviso": "Mecanico chamado; guarde o protocolo."}

def atualizar(protocolo, status, mecanico="", patente=1):
    status = str(status).upper()
    if status not in ("AGUARDANDO", "EM_SERVICO", "PRONTO", "ENTREGUE", "CANCELADO"):
        raise ValueError("status invalido")
    patente = max(1, min(5, int(patente or 1)))
    with _trava, _con() as con:
        r = con.execute("SELECT * FROM mecanica_pedidos WHERE protocolo=?",
                        (str(protocolo).upper(),)).fetchone()
        if not r: raise ValueError("protocolo nao encontrado")
        comissao = r["comissao"]
        if status == "ENTREGUE" and r["status"] != "ENTREGUE":
            comissao = int(r["preco"] * PATENTES[patente][1])
            con.execute("UPDATE mecanica_oficinas SET caixa=caixa+? WHERE nome=?",
                        (r["preco"] - comissao, r["oficina"]))
        if status == "CANCELADO" and r["status"] != "CANCELADO":
            peca = SERVICOS[r["servico"]][3]
            if peca:
                con.execute("UPDATE mecanica_estoque SET quantidade=quantidade+1 "
                            "WHERE peca=?", (peca,))
        con.execute("UPDATE mecanica_pedidos SET status=?, mecanico=?, patente=?,"
                    "comissao=?, atualizado_em=? WHERE protocolo=?",
                    (status, _nick(mecanico) if mecanico else r["mecanico"],
                     patente, comissao, int(time.time()), str(protocolo).upper()))
        r = con.execute("SELECT * FROM mecanica_pedidos WHERE protocolo=?",
                        (str(protocolo).upper(),)).fetchone()
    if status == "ENTREGUE":
        # Ledger: ralo mecanica do cliente + fonte emprego (comissao).
        try:
            import economia
            economia.registrar_seguro(
                "mecanica", r["preco"], nick=r["nick"],
                motivo=f"servico {r['servico']}", referencia=r["protocolo"],
                origem="mecanica", chave=f"mecanica:{r['protocolo']}")
            if r["comissao"] > 0 and r["mecanico"]:
                economia.registrar_seguro(
                    "emprego", r["comissao"], nick=r["mecanico"],
                    motivo="comissao mecanico", referencia=r["protocolo"],
                    origem="mecanica",
                    chave=f"mecanica-comissao:{r['protocolo']}")
        except Exception:
            pass
    return dict(r)

def fila(status=None):
    with _trava, _con() as con:
        if status:
            rows = con.execute("SELECT * FROM mecanica_pedidos WHERE status=? "
                               "ORDER BY criado_em", (str(status).upper(),)).fetchall()
        else:
            rows = con.execute("SELECT * FROM mecanica_pedidos WHERE status IN "
                               "('AGUARDANDO','EM_SERVICO') ORDER BY criado_em").fetchall()
    return [dict(r) for r in rows]

def repor_estoque(peca, quantidade):
    if peca not in ESTOQUE_PADRAO: raise ValueError("peca desconhecida")
    q = int(quantidade)
    if q <= 0 or q > 10000: raise ValueError("quantidade invalida")
    with _trava, _con() as con:
        con.execute("UPDATE mecanica_estoque SET quantidade=quantidade+? WHERE peca=?",
                    (q, peca))
    return catalogo()["estoque"]

def definir_dono(oficina, dono):
    with _trava, _con() as con:
        con.execute("INSERT INTO mecanica_oficinas(nome,dono) VALUES(?,?) "
                    "ON CONFLICT(nome) DO UPDATE SET dono=excluded.dono",
                    (str(oficina)[:60], _nick(dono)))
    return catalogo()["oficinas"]
