#!/usr/bin/env python3
"""Carteira de diamantes Bless Brasil.

Taxa padrao (configuravel por DIAMANTES_POR_REAL): R$ 1 = 10 diamantes.
Meta R$100 = 1.000 diamantes distribuidos. Troca padrao: 10 diamantes
= R$ 5.000 do jogo (1 diamante = R$500, auditoria economia).
Ledger append-only por nick+servidor; saldo = soma. Pedidos de loja
debitam na hora e ficam PENDENTE_ENTREGA ate gamemode/staff entregar.
"""
import os, re, secrets, sqlite3, string, threading, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("DIAMANTES_DB_PATH", STATE / "diamantes.db"))
_trava = threading.Lock()

LOJA = {
    "vip_bronze_30": ("VIP Bronze 30 dias", 100),
    "vip_ouro_30": ("VIP Ouro 30 dias", 200),
    "skin_exclusiva": ("Skin exclusiva", 80),
    "carro_esportivo": ("Carro esportivo", 300),
    "moto": ("Moto", 150),
    "kit_arma": ("Kit arma (licenca)", 120),
    "troca_dinheiro": ("Trocar 10 diamantes por R$ 5.000 do jogo", 10),
}

def taxa():
    try: return max(1, int(os.environ.get("DIAMANTES_POR_REAL", "10")))
    except ValueError: return 10

def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH); con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS diamantes_ledger ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT NOT NULL,"
        "servidor TEXT NOT NULL DEFAULT 'brasilia', delta INTEGER NOT NULL,"
        "motivo TEXT, referencia TEXT, criado_em INTEGER NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS diamantes_pedidos ("
        "protocolo TEXT PRIMARY KEY, nick TEXT NOT NULL,"
        "servidor TEXT NOT NULL DEFAULT 'brasilia', item TEXT NOT NULL,"
        "preco INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDENTE_ENTREGA',"
        "criado_em INTEGER NOT NULL, entregue_em INTEGER)")
    return con

def _nick(n):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if not n: raise ValueError("informe o nick")
    return n

def _servidor(s):
    s = re.sub(r"[^a-z0-9_-]", "", str(s or "brasilia").lower())[:30]
    return s or "brasilia"

def saldo(nick, servidor="brasilia"):
    nick, servidor = _nick(nick), _servidor(servidor)
    with _trava, _con() as con:
        r = con.execute("SELECT COALESCE(SUM(delta),0) s FROM diamantes_ledger "
                        "WHERE nick=? COLLATE NOCASE AND servidor=?",
                        (nick, servidor)).fetchone()
        hist = con.execute("SELECT delta,motivo,referencia,criado_em FROM "
            "diamantes_ledger WHERE nick=? COLLATE NOCASE AND servidor=? "
            "ORDER BY id DESC LIMIT 20", (nick, servidor)).fetchall()
    return {"nick": nick, "servidor": servidor, "saldo": int(r["s"]),
            "taxa_diamantes_por_real": taxa(),
            "loja": [{"item": k, "nome": v[0], "preco_diamantes": v[1]}
                     for k, v in LOJA.items()],
            "historico": [dict(h) for h in hist]}

def creditar(nick, quantidade, servidor="brasilia", motivo="credito staff",
             referencia=""):
    nick, servidor = _nick(nick), _servidor(servidor)
    q = int(quantidade)
    if q <= 0 or q > 1_000_000: raise ValueError("quantidade invalida")
    with _trava, _con() as con:
        con.execute("INSERT INTO diamantes_ledger(nick,servidor,delta,motivo,"
                    "referencia,criado_em) VALUES(?,?,?,?,?,?)",
                    (nick, servidor, q, str(motivo)[:120],
                     str(referencia)[:80], int(time.time())))
    return saldo(nick, servidor)

def creditar_doacao(nick, valor_centavos, codigo, servidor="brasilia"):
    """Idempotente por codigo da doacao."""
    q = int(valor_centavos) * taxa() // 100
    if q <= 0: return None
    nick, servidor = _nick(nick), _servidor(servidor)
    with _trava, _con() as con:
        existe = con.execute("SELECT 1 FROM diamantes_ledger WHERE referencia=?",
                             (str(codigo),)).fetchone()
        if existe: return {"ja_creditado": True, "diamantes": q}
        con.execute("INSERT INTO diamantes_ledger(nick,servidor,delta,motivo,"
                    "referencia,criado_em) VALUES(?,?,?,?,?,?)",
                    (nick, servidor, q, "doacao confirmada", str(codigo),
                     int(time.time())))
    return {"ja_creditado": False, "diamantes": q}

ALIASES = {"vip_bronze_30d": "vip_bronze_30", "vip_ouro_30d": "vip_ouro_30",
           "arma_licenca_kit": "kit_arma",
           "trocar_10_diamantes_5000": "troca_dinheiro"}

def pedido(nick, item, servidor="brasilia"):
    nick, servidor = _nick(nick), _servidor(servidor)
    item = ALIASES.get(str(item), item)
    if item not in LOJA: raise ValueError("item nao existe na loja")
    nome, preco = LOJA[item]
    alfabeto = string.ascii_uppercase + string.digits
    with _trava, _con() as con:
        r = con.execute("SELECT COALESCE(SUM(delta),0) s FROM diamantes_ledger "
                        "WHERE nick=? COLLATE NOCASE AND servidor=?",
                        (nick, servidor)).fetchone()
        if int(r["s"]) < preco:
            raise ValueError(f"saldo insuficiente: {r['s']} de {preco} diamantes")
        protocolo = "BBR-DIA-" + "".join(secrets.choice(alfabeto) for _ in range(6))
        con.execute("INSERT INTO diamantes_ledger(nick,servidor,delta,motivo,"
                    "referencia,criado_em) VALUES(?,?,?,?,?,?)",
                    (nick, servidor, -preco, f"loja: {nome}", protocolo,
                     int(time.time())))
        con.execute("INSERT INTO diamantes_pedidos(protocolo,nick,servidor,"
                    "item,preco,criado_em) VALUES(?,?,?,?,?,?)",
                    (protocolo, nick, servidor, item, preco, int(time.time())))
    if item == "troca_dinheiro":
        # 10 diamantes = R$5.000 do jogo: fonte no ledger economico.
        try:
            import economia
            reais = economia.converter(diamantes=preco)["reais_jogo"]
            economia.registrar_seguro(
                "diamante_troca", reais, nick=nick, servidor=servidor,
                motivo="troca de diamantes", referencia=protocolo,
                origem="diamantes", chave=f"diamante-troca:{protocolo}")
        except Exception:
            pass
    return {"protocolo": protocolo, "item": item, "nome": nome,
            "preco_diamantes": preco, "status": "PENDENTE_ENTREGA",
            "aviso": "Entrega dentro do jogo pela staff/gamemode com este protocolo."}

def pedidos_pendentes():
    with _trava, _con() as con:
        rows = con.execute("SELECT * FROM diamantes_pedidos WHERE "
            "status='PENDENTE_ENTREGA' ORDER BY criado_em").fetchall()
    return [dict(r) for r in rows]

def marcar_entregue(protocolo):
    with _trava, _con() as con:
        cur = con.execute("UPDATE diamantes_pedidos SET status='ENTREGUE',"
            "entregue_em=? WHERE protocolo=? AND status='PENDENTE_ENTREGA'",
            (int(time.time()), str(protocolo).upper()))
        return cur.rowcount > 0
