#!/usr/bin/env python3
"""Backend seguro das interacoes do Discord - Bless Brasil.

Um unico servico HTTPS recebe as interacoes do bot (slash commands,
botoes e modais), confere a assinatura Ed25519 do Discord e:

- Ordens sensiveis: somente Paulo, dono da guild, identificado
  pelo ID da conta dele. Cargo/permissao de outra pessoa nao autoriza. As acoes reaproveitam a
  ponte painel_admin.inc via painel.executar_acao (lista fechada).
- Loja Pix MANUAL (escolha do Paulo, sem Mercado Pago/provedor):
  o jogador gera o pedido, paga na chave Pix direta e o FUNDADOR
  confirma no Discord depois de conferir no banco. Comprovante/print
  nunca libera. Apos a confirmacao, a entrega e escrita em
  scriptfiles/LojaPixPendentes/<nick>.ini via OptikLink e a gamemode
  aplica Coins/VIP uma unica vez (online em ate 30s, offline no login).

Segredos somente em variaveis do host: DISCORD_PUBLIC_KEY,
OPTIKLINK_API_KEY (lida por painel.py), LOJA_PIX_CHAVE (manual) e
STONE_SECRET_KEY (Pix dinamico Stone v5/Pagar.me, desligado ate
STONE_PIX_ATIVO=1). Nada de token/senha em arquivo ou log.
"""
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import apk_manutencao
import cartorio_justica
import avisos_admin
import bot_manutencao
import bate_ponto
import cadastro_discord
import chaves_discord
import corretor_bots
import doacoes
import documentos_admin
import economia
import ia_discord
import instrucoes_ia
import ia_hub
import musica_discord
import painel
import jornal_bless
import lojas_postos
import lari
import manutencao_ia
import manutencao_unificada
import personagem_testador
import midia_publicacao
import pix_direto
import lives_oficiais
import sala_comando
import stone_pix
import streamer_discord
import tila
import tila_executor

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
PUBLIC_KEY_HEX = os.environ.get("DISCORD_PUBLIC_KEY", "")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
PANEL_CHANNEL_ID = os.environ.get("DISCORD_PAINEL_CHANNEL_ID", "1586919208317620224")
RECRUIT_ANALYSIS_CHANNEL_ID = os.environ.get(
    "DISCORD_RECRUTAMENTO_ANALISE_CHANNEL_ID", "1586943209152581854")
BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
ANUNCIOS_CHANNEL_ID = os.environ.get(
    "DISCORD_ANUNCIOS_CHANNEL_ID", "1586159375544881273")
FORMULARIOS_CHANNEL_ID = os.environ.get(
    "DISCORD_FORMULARIOS_CHANNEL_ID", "1586943964714377336")
RECRUTAMENTO_INTERVALO_SEG = int(os.environ.get(
    "RECRUTAMENTO_INTERVALO_SEG", "1800"))
TICKET_CATEGORIA_ID = os.environ.get(
    "DISCORD_TICKET_CATEGORIA_ID", "1586021649852006530")  # SUPORTE
TICKET_LOG_CHANNEL_ID = os.environ.get(
    "DISCORD_TICKET_LOG_CHANNEL_ID", "1586141794737987754")  # TICKETS-ABERTOS
TICKET_HISTORICO_CHANNEL_ID = os.environ.get(
    "DISCORD_TICKET_HISTORICO_CHANNEL_ID", "1586144221080064091")
TICKET_ARQUIVO_CATEGORIA_ID = os.environ.get(
    "DISCORD_TICKET_ARQUIVO_CATEGORIA_ID", "1586953266120626226")
SALA_ESPERA_ENTREVISTA_ID = os.environ.get(
    "DISCORD_SALA_ESPERA_ENTREVISTA_ID", "1586021696123437197")
ENTREVISTA_LIDERES_ID = os.environ.get(
    "DISCORD_ENTREVISTA_LIDERES_ID", "1586021697302040747")
STAFF_ROLE_IDS = {
    "1586169380738441406",  # FUNDADOR
    "1586918077742714980",  # ADMINISTRADOR
    "1586021557568929875",  # MODERADOR
    "1586021561431892039",  # STAFF
    "1586918079760306341",  # HELPER
}
FOUNDER_ROLE_ID = os.environ.get("DISCORD_FUNDADOR_ROLE_ID", "1586169380738441406")
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
APP_ID = os.environ.get("DISCORD_APP_ID", "1586886677857837300")
PIX_KEY = os.environ.get("LOJA_PIX_CHAVE", "")


def pix_key():
    return os.environ.get("LOJA_PIX_CHAVE", "") or PIX_KEY
PIX_RECEIVER = os.environ.get("LOJA_PIX_RECEBEDOR", "Paulo Hernane")
PIX_CITY = os.environ.get("LOJA_PIX_CIDADE", "Rio de Janeiro")
PUBLIC_BASE_URL = os.environ.get(
    "PUBLIC_BASE_URL", "https://bless-brasil-painel-admin.onrender.com").rstrip("/")
CATALOG_PATH = Path(os.environ.get(
    "LOJA_CATALOGO_PATH",
    BASE.parent / "loja-pix" / "backend" / "catalogo.json"))
PORT = int(os.environ.get("DISCORD_PORT", os.environ.get("PORT", "8766")))
NICK_OK = re.compile(r"^[A-Za-z0-9_.\[\]]{3,24}$")
ORDER_OK = re.compile(r"^BB-[A-Z0-9]{12}$")

# ---------------- Ed25519 verify (somente biblioteca padrao) ----------------
_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _decode_int(data):
    return int.from_bytes(data, "little")


def _decode_point(data):
    y = _decode_int(data) & ((1 << 255) - 1)
    sign = (_decode_int(data) >> 255) & 1
    if y >= _Q:
        raise ValueError("ponto invalido")
    u = (y * y - 1) % _Q
    v = (_D * y * y + 1) % _Q
    x = pow(u * pow(v, _Q - 2, _Q) % _Q, (_Q + 3) // 8, _Q)
    if (v * x * x - u) % _Q != 0:
        x = x * _I % _Q
    if (v * x * x - u) % _Q != 0:
        raise ValueError("ponto invalido")
    if x & 1 != sign:
        x = _Q - x
    return x, y


def _add(p, q):
    x1, y1 = p
    x2, y2 = q
    t = _D * x1 * x2 * y1 * y2 % _Q
    x = (x1 * y2 + x2 * y1) * pow(1 + t, _Q - 2, _Q) % _Q
    y = (y1 * y2 + x1 * x2) * pow(1 - t, _Q - 2, _Q) % _Q
    return x, y


def _mul(point, scalar):
    result = (0, 1)
    addend = point
    while scalar:
        if scalar & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        scalar >>= 1
    return result


_BASE_POINT = _decode_point(bytes.fromhex(
    "5866666666666666666666666666666666666666666666666666666666666666"))


_CRYPTO = None
try:
    _lib = ctypes.util.find_library("crypto")
    if _lib:
        _CRYPTO = ctypes.CDLL(_lib)
        # Sem argtypes, o ctypes trata ponteiros de 64 bits como int de
        # 32 bits: a verificacao pode truncar o endereco e derrubar o
        # processo inteiro (segfault), fazendo o Render reiniciar e o
        # Discord estourar os 3s. Declarar todas as assinaturas.
        _CRYPTO.EVP_PKEY_new_raw_public_key_ex.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p,
            ctypes.c_char_p, ctypes.c_size_t]
        _CRYPTO.EVP_PKEY_new_raw_public_key_ex.restype = ctypes.c_void_p
        _CRYPTO.EVP_MD_CTX_new.argtypes = []
        _CRYPTO.EVP_MD_CTX_new.restype = ctypes.c_void_p
        _CRYPTO.EVP_DigestVerifyInit.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p]
        _CRYPTO.EVP_DigestVerifyInit.restype = ctypes.c_int
        _CRYPTO.EVP_DigestVerify.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t]
        _CRYPTO.EVP_DigestVerify.restype = ctypes.c_int
        _CRYPTO.EVP_MD_CTX_free.argtypes = [ctypes.c_void_p]
        _CRYPTO.EVP_MD_CTX_free.restype = None
        _CRYPTO.EVP_PKEY_free.argtypes = [ctypes.c_void_p]
        _CRYPTO.EVP_PKEY_free.restype = None
except Exception:
    _CRYPTO = None


def _verify_openssl(public, signature, message):
    """Ed25519 via OpenSSL (~ms). O verificador puro em Python leva
    ~0,3s aqui e pode passar do limite de 3s do Discord no plano
    gratuito do Render, fazendo o bot 'nao responder'."""
    pkey = _CRYPTO.EVP_PKEY_new_raw_public_key_ex(
        None, b"ED25519", None, public, len(public))
    if not pkey:
        return None
    ctx = _CRYPTO.EVP_MD_CTX_new()
    if not ctx:
        _CRYPTO.EVP_PKEY_free(pkey)
        return None
    try:
        if _CRYPTO.EVP_DigestVerifyInit(ctx, None, None, None, pkey) != 1:
            return None
        return _CRYPTO.EVP_DigestVerify(
            ctx, signature, len(signature), message, len(message)) == 1
    finally:
        _CRYPTO.EVP_MD_CTX_free(ctx)
        _CRYPTO.EVP_PKEY_free(pkey)


def verify_signature(public_key_hex, signature_hex, timestamp, body):
    try:
        public = bytes.fromhex((public_key_hex or "").strip())
        signature = bytes.fromhex((signature_hex or "").strip())
        if len(public) != 32 or len(signature) != 64:
            return False
        if _CRYPTO is not None:
            resultado = _verify_openssl(
                public, signature, timestamp.encode() + body)
            if resultado is not None:
                return resultado
        r_bytes, s_bytes = signature[:32], signature[32:]
        s = _decode_int(s_bytes)
        if s >= _L:
            return False
        h = _decode_int(hashlib.sha512(
            r_bytes + public + timestamp.encode() + body).digest()) % _L
        left = _mul(_BASE_POINT, s)
        right = _add(_decode_point(r_bytes), _mul(_decode_point(public), h))
        return left == right
    except Exception:
        return False


# ---------------- Catalogo e pedidos manuais ----------------

def catalogo():
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return [p for p in data["produtos"] if p.get("ativo", True)]


def produto(produto_id):
    return next((p for p in catalogo() if p["id"] == produto_id), None)


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS pedidos_manuais(
        id TEXT PRIMARY KEY, nick TEXT NOT NULL, produto_id TEXT NOT NULL,
        produto_nome TEXT NOT NULL, valor_centavos INTEGER NOT NULL,
        status TEXT NOT NULL, discord_user_id TEXT, criado_em INTEGER,
        confirmado_por TEXT, confirmado_em INTEGER, entregue_em INTEGER)""")
    colunas = {r[1] for r in con.execute("PRAGMA table_info(pedidos_manuais)")}
    for nome, tipo in (("provedor", "TEXT"), ("stone_order_id", "TEXT"),
                       ("stone_charge_id", "TEXT"), ("qr_code", "TEXT"),
                       ("qr_code_url", "TEXT"), ("expira_em", "TEXT")):
        if nome not in colunas:
            con.execute(f"ALTER TABLE pedidos_manuais ADD COLUMN {nome} {tipo}")
    con.execute("""CREATE TABLE IF NOT EXISTS candidaturas_lider(
        id TEXT PRIMARY KEY, organizacao_id TEXT NOT NULL,
        organizacao_nome TEXT NOT NULL, tipo TEXT NOT NULL,
        discord_user_id TEXT, discord_username TEXT, respostas TEXT NOT NULL,
        status TEXT NOT NULL, criado_em INTEGER)""")
    colunas_cand = {r[1] for r in con.execute("PRAGMA table_info(candidaturas_lider)")}
    for nome, tipo in (("prova_respostas", "TEXT"), ("prova_acertos", "INTEGER"),
                       ("prova_total", "INTEGER"), ("prova_nota", "REAL"),
                       ("prova_em", "INTEGER"), ("fase3_respostas", "TEXT"),
                       ("fase3_em", "INTEGER")):
        if nome not in colunas_cand:
            con.execute(f"ALTER TABLE candidaturas_lider ADD COLUMN {nome} {tipo}")
    con.execute("""CREATE TABLE IF NOT EXISTS cadastros_players(
        id TEXT PRIMARY KEY, nick TEXT NOT NULL, organizacao_id TEXT,
        organizacao_nome TEXT, discord_user_id TEXT, discord_username TEXT,
        nome_confere INTEGER, status TEXT, criado_em INTEGER,
        aprovado_por TEXT, aprovado_em INTEGER)""")
    colunas_cad = {r[1] for r in con.execute(
        "PRAGMA table_info(cadastros_players)")}
    for nome, tipo in (("leis_rp", "INTEGER DEFAULT 0"),
                       ("verificado_em", "INTEGER")):
        if nome not in colunas_cad:
            con.execute(
                f"ALTER TABLE cadastros_players ADD COLUMN {nome} {tipo}")
    con.execute("""CREATE TABLE IF NOT EXISTS streamers_cadastro(
        id TEXT PRIMARY KEY, nick TEXT, plataforma TEXT, link TEXT,
        nota_ia INTEGER, motivos TEXT, discord_user_id TEXT, status TEXT,
        criado_em INTEGER, aprovado_por TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS codigos_promo(
        codigo TEXT PRIMARY KEY, streamer_nick TEXT, discord_user_id TEXT,
        criado_em INTEGER, usos INTEGER DEFAULT 0, completos INTEGER DEFAULT 0)""")
    con.execute("""CREATE TABLE IF NOT EXISTS usos_codigo(
        id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT, nick TEXT,
        discord_user_id TEXT, horas REAL DEFAULT 0, premios INTEGER DEFAULT 0,
        status TEXT, criado_em INTEGER, atualizado_em INTEGER,
        UNIQUE(codigo, nick))""")
    con.execute("""CREATE TABLE IF NOT EXISTS streamer_recompensas(
        id TEXT PRIMARY KEY, codigo TEXT NOT NULL, streamer_nick TEXT NOT NULL,
        discord_user_id TEXT, convidado_nick TEXT NOT NULL,
        tipo TEXT NOT NULL, diamantes INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL, criado_em INTEGER, enviado_em INTEGER,
        UNIQUE(codigo, convidado_nick, tipo))""")
    con.execute("""CREATE TABLE IF NOT EXISTS streamer_comissoes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id TEXT NOT NULL UNIQUE,
        codigo TEXT NOT NULL, streamer_nick TEXT NOT NULL,
        discord_user_id TEXT, comprador_nick TEXT NOT NULL,
        valor_centavos INTEGER NOT NULL, porcentagem INTEGER NOT NULL,
        comissao_centavos INTEGER NOT NULL, nivel INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'A_PAGAR', criado_em INTEGER,
        pago_por TEXT, pago_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS recrutamento_config(
        organizacao_id TEXT PRIMARY KEY, aberto INTEGER NOT NULL DEFAULT 1,
        anunciar INTEGER NOT NULL DEFAULT 0, ultimo_anuncio INTEGER,
        atualizado_por TEXT, atualizado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS tickets_players(
        id TEXT PRIMARY KEY, tipo TEXT NOT NULL, nick TEXT NOT NULL,
        descricao TEXT NOT NULL, prioridade TEXT NOT NULL,
        discord_user_id TEXT, discord_username TEXT, canal_id TEXT,
        status TEXT NOT NULL, criado_em INTEGER, fechado_por TEXT,
        fechado_em INTEGER)""")
    colunas_tkt = {r[1] for r in con.execute(
        "PRAGMA table_info(tickets_players)")}
    for nome_c, tipo_c in (("protocolo", "INTEGER"),
                           ("reivindicado_por", "TEXT"),
                           ("reivindicado_em", "INTEGER"),
                           ("perguntas", "TEXT"),
                           ("origem", "TEXT NOT NULL DEFAULT 'discord'"),
                           ("origem_id", "TEXT"),
                           ("contexto", "TEXT"),
                           ("atualizado_em", "INTEGER"),
                           ("discord_publicado_em", "INTEGER"),
                           ("log_publicado_em", "INTEGER"),
                           ("fila_publicada_em", "INTEGER"),
                           ("sincronizado_jogo_em", "INTEGER"),
                           ("avaliacao_nota", "INTEGER"),
                           ("avaliacao_comentario", "TEXT"),
                           ("avaliacao_em", "INTEGER"),
                           ("avaliacao_por", "TEXT")):
        if nome_c not in colunas_tkt:
            con.execute(
                f"ALTER TABLE tickets_players ADD COLUMN {nome_c} {tipo_c}")
    for indice in (
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_tickets_origem_id
               ON tickets_players(origem_id)
               WHERE origem_id IS NOT NULL AND origem_id<>''""",
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_tickets_protocolo
               ON tickets_players(protocolo) WHERE protocolo IS NOT NULL"""):
        try:
            con.execute(indice)
        except sqlite3.IntegrityError:
            # Banco antigo com duplicidade nao pode derrubar o backend;
            # a reserva nova usa BEGIN IMMEDIATE e nao cria outra.
            pass
    con.execute("""CREATE TABLE IF NOT EXISTS rede_orgs(
        organizacao_id TEXT PRIMARY KEY, guild_id TEXT UNIQUE,
        guild_nome TEXT, invite_url TEXT, canais TEXT, cargos TEXT,
        status TEXT NOT NULL DEFAULT 'NAO_VINCULADO',
        criado_por TEXT, atualizado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS rede_ticket_mirrors(
        ticket_id TEXT NOT NULL, organizacao_id TEXT NOT NULL,
        message_id TEXT, criado_em INTEGER,
        PRIMARY KEY(ticket_id, organizacao_id))""")
    colunas_rede = {r[1] for r in con.execute(
        "PRAGMA table_info(tickets_players)")}
    for nome_c, tipo_c in (("origem_guild_id", "TEXT"),
                           ("organizacao_id", "TEXT")):
        if nome_c not in colunas_rede:
            con.execute(
                f"ALTER TABLE tickets_players ADD COLUMN {nome_c} {tipo_c}")
    con.execute("""CREATE TABLE IF NOT EXISTS auditoria_discord(
        id INTEGER PRIMARY KEY AUTOINCREMENT, hora INTEGER, ator TEXT,
        acao TEXT, detalhe TEXT)""")
    return con


def auditar(ator, acao, detalhe=""):
    with db() as con:
        con.execute("INSERT INTO auditoria_discord(hora,ator,acao,detalhe) VALUES(?,?,?,?)",
                    (int(time.time()), str(ator)[:80], acao, str(detalhe)[:300]))
    painel.auditoria("discord_" + acao, f"{ator} {detalhe}"[:300])


def criar_pedido(produto_id, nick, discord_user_id):
    prod = produto(produto_id)
    if not prod:
        raise ValueError("produto nao existe")
    if not NICK_OK.match(nick or ""):
        raise ValueError("nick invalido; use o nick exato da cidade")
    usar_stone = stone_pix.ativo()
    if usar_stone and not stone_pix.configurado():
        raise ValueError("Pix Stone ligado, mas STONE_SECRET_KEY falta no backend")
    if not usar_stone and not pix_key():
        raise ValueError("chave Pix ainda nao configurada no backend")
    pedido_id = "BB-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                                 for _ in range(12))
    with db() as con:
        pendente = con.execute(
            "SELECT id FROM pedidos_manuais WHERE lower(nick)=lower(?) "
            "AND status IN ('aguardando_confirmacao','confirmado')", (nick,)).fetchone()
        if pendente:
            raise ValueError(f"ja existe pedido pendente para este nick: {pendente['id']}")
        payload_direto = ""
        if not usar_stone:
            payload_direto = pix_direto.gerar_payload(
                pix_key(), PIX_RECEIVER, PIX_CITY, prod["preco_centavos"],
                pedido_id, f"Bless Brasil {pedido_id} {nick}")
        con.execute(
            "INSERT INTO pedidos_manuais(id,nick,produto_id,produto_nome,"
            "valor_centavos,status,discord_user_id,criado_em,provedor,qr_code) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pedido_id, nick, prod["id"], prod["nome"], prod["preco_centavos"],
             "aguardando_confirmacao", str(discord_user_id), int(time.time()),
             "stone" if usar_stone else "pix_direto", payload_direto))
    if usar_stone:
        try:
            expira = int(os.environ.get("STONE_PIX_EXPIRES_IN", "3600"))
            resumo = stone_pix.StonePix().criar_cobranca_pix(
                pedido_id, nick, prod, prod["preco_centavos"], expira)
            if not resumo["order_id"] or not resumo["qr_code"]:
                raise stone_pix.StoneErro("Stone nao devolveu QR Code")
        except Exception as exc:
            with db() as con:
                con.execute("UPDATE pedidos_manuais SET status='erro_stone',"
                            "provedor='stone' WHERE id=?", (pedido_id,))
            auditar(discord_user_id, "pedido_stone_erro",
                    f"{pedido_id} {type(exc).__name__}")
            raise ValueError("Nao consegui gerar o Pix Stone agora. "
                             "Nenhum valor foi cobrado; tente de novo.") from None
        with db() as con:
            con.execute(
                "UPDATE pedidos_manuais SET provedor='stone',stone_order_id=?,"
                "stone_charge_id=?,qr_code=?,qr_code_url=?,expira_em=? WHERE id=?",
                (resumo["order_id"], resumo["charge_id"], resumo["qr_code"],
                 resumo["qr_code_url"], resumo["expires_at"], pedido_id))
    auditar(discord_user_id, "pedido_criado", f"{pedido_id} {nick} {prod['id']}")
    return pedido_id, prod


def entregar_pedido(row):
    prod = produto(row["produto_id"])
    if not prod:
        raise ValueError("produto nao existe mais no catalogo")
    ini = (f"pedido={row['id']}\r\nnick={row['nick']}\r\ntipo={prod['tipo']}\r\n"
           f"quantidade={prod.get('quantidade', 0)}\r\n"
           f"vip_nivel={prod.get('nivel', 0)}\r\nvip_dias={prod.get('dias', 0)}\r\n"
           f"reversao=0\r\ncriado={int(time.time())}\r\n")
    if not painel.OPT_KEY:
        with open(STATE / "fila-loja-discord.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"pedido": row["id"], "ini": ini}) + "\n")
        return False
    painel.optik_write(f"/scriptfiles/LojaPixPendentes/{row['nick']}.ini", ini.encode())
    return True


def confirmar_pedido(pedido_id, ator):
    if not ORDER_OK.match(pedido_id or ""):
        raise ValueError("codigo de pedido invalido")
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
        if not row:
            raise ValueError("pedido nao encontrado")
        if row["status"] == "entregue":
            return row, "ja estava liberado; nada duplicado"
        if row["status"] == "recusado":
            raise ValueError("pedido recusado nao pode ser confirmado")
        # Marca confirmado antes de entregar: confirmacao repetida nao duplica.
        con.execute("UPDATE pedidos_manuais SET status='confirmado',confirmado_por=?,"
                    "confirmado_em=COALESCE(confirmado_em,?) WHERE id=?",
                    (str(ator), int(time.time()), pedido_id))
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
    enviado = entregar_pedido(row)
    with db() as con:
        con.execute("UPDATE pedidos_manuais SET status=?,entregue_em=? WHERE id=?",
                    ("entregue" if enviado else "confirmado",
                     int(time.time()) if enviado else None, pedido_id))
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
    registrar_comissao_streamer(row)
    auditar(ator, "pedido_confirmado", f"{pedido_id} {row['nick']} enviado={enviado}")
    return row, ("liberado na cidade (online em ate 30s; offline no proximo login)"
                 if enviado else "confirmado e na fila; falta a chave do host no backend")


def recusar_pedido(pedido_id, ator, motivo=""):
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
        if not row:
            raise ValueError("pedido nao encontrado")
        if row["status"] == "entregue":
            raise ValueError("pedido ja liberado nao pode ser recusado")
        con.execute("UPDATE pedidos_manuais SET status='recusado' WHERE id=?",
                    (pedido_id,))
        con.execute("UPDATE streamer_comissoes SET status='CANCELADA' "
                    "WHERE pedido_id=? AND status='A_PAGAR'", (pedido_id,))
    auditar(ator, "pedido_recusado", f"{pedido_id} {motivo}")
    return row


def reconciliar_pedido_stone(pedido_id):
    """Consulta a Stone e libera somente com status/valor conferidos."""
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
    if not row or row["provedor"] != "stone" or not row["stone_order_id"]:
        return row, "sem cobranca Stone"
    if row["status"] == "entregue":
        return row, "ja estava liberado; nada duplicado"
    resumo = stone_pix.StonePix().consultar_pedido(row["stone_order_id"])
    if stone_pix.pagamento_confirmado(resumo, row["id"], row["valor_centavos"]):
        return confirmar_pedido(row["id"], "stone:consulta")
    if resumo["status"] in ("canceled", "failed"):
        with db() as con:
            con.execute("UPDATE pedidos_manuais SET status='cancelado_stone' "
                        "WHERE id=? AND status='aguardando_confirmacao'",
                        (pedido_id,))
    auditar("stone", "consulta_status",
            f"{pedido_id} order={resumo['status']} charge={resumo['charge_status']}")
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
    return row, f"Stone ainda nao confirmou (status {resumo['status'] or '?'})"


def tratar_webhook_stone(payload):
    """Webhook e so aviso: sempre reconsulta o pedido na Stone."""
    tipo = str(payload.get("type") or payload.get("event") or "")
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        return {"ok": True, "ignorado": "payload sem data"}
    order = data.get("order") if isinstance(data.get("order"), dict) else {}
    code = data.get("code") or order.get("code") or ""
    order_id = order.get("id") or ""
    if tipo.startswith("order."):
        order_id = order_id or data.get("id", "")
    with db() as con:
        row = None
        if code:
            row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                              (str(code),)).fetchone()
        if not row and order_id:
            row = con.execute("SELECT * FROM pedidos_manuais "
                              "WHERE stone_order_id=?", (str(order_id),)).fetchone()
        if not row and data.get("id"):
            row = con.execute("SELECT * FROM pedidos_manuais "
                              "WHERE stone_charge_id=?", (str(data["id"]),)).fetchone()
    if not row:
        auditar("stone", "webhook_sem_pedido", tipo)
        return {"ok": True, "ignorado": "pedido desconhecido"}
    if tipo in ("order.paid", "charge.paid"):
        row, msg = reconciliar_pedido_stone(row["id"])
        return {"ok": True, "pedido": row["id"], "status": row["status"],
                "detalhe": msg}
    if tipo in ("charge.refunded", "order.canceled", "charge.payment_failed",
                "order.payment_failed"):
        # Nao revoga beneficio ja entregue automaticamente; fundador decide.
        auditar("stone", "webhook_estorno_ou_falha", f"{row['id']} {tipo}")
        return {"ok": True, "pedido": row["id"], "registrado": tipo}
    return {"ok": True, "ignorado": tipo or "sem tipo"}


# ---------------- Respostas do Discord ----------------

def resposta(texto, ephemeral=True, components=None, embeds=None):
    data = {"content": texto[:2000]}
    if ephemeral:
        data["flags"] = 64
    if components:
        data["components"] = components
    if embeds:
        data["embeds"] = embeds
    return {"type": 4, "data": data}


def dinheiro(centavos):
    return f"R$ {centavos / 100:.2f}".replace(".", ",")


def texto_loja():
    linhas = ["**🛒 LOJA BLESS BRASIL — Pix Stone automatico**" if stone_pix.ativo() else "**🛒 LOJA BLESS BRASIL — Pix direto**", ""]
    for p in catalogo():
        linhas.append(f"• **{p['nome']}** — {dinheiro(p['preco_centavos'])}")
    linhas += ["", "Use `/comprar` ou os botoes do canal de compras.",
               ("Cada pedido gera um QR Pix proprio; a liberacao e automatica "
                "apos a Stone confirmar o pagamento."
                if stone_pix.ativo() else
                "Apos pagar, aguarde o fundador conferir no banco e confirmar. "
                "Comprovante sozinho nao libera.")]
    return "\n".join(linhas)


def texto_pedido(pedido_id, prod, nick):
    if stone_pix.ativo():
        with db() as con:
            row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                              (pedido_id,)).fetchone()
        if row and row["provedor"] == "stone" and row["qr_code"]:
            linhas = [f"**Pedido {pedido_id} criado — Pix Stone**",
                      f"Produto: **{prod['nome']}**",
                      f"Nick: **{nick}**",
                      f"Valor exato: **{dinheiro(prod['preco_centavos'])}**", "",
                      "**Pix copia e cola:**", f"`{row['qr_code']}`"]
            if row["qr_code_url"]:
                linhas.append(f"QR Code: {row['qr_code_url']}")
            if row["expira_em"]:
                linhas.append(f"Validade: {row['expira_em']}")
            linhas += ["", "Depois de pagar, a liberacao e automatica apos a "
                       "Stone confirmar. Use `/pedido` com o codigo para conferir. "
                       "Comprovante sozinho nao libera."]
            return "\n".join(linhas)
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (pedido_id,)).fetchone()
    payload = row["qr_code"] if row else ""
    return (f"**Pedido {pedido_id} criado — Pix direto**\n"
            f"Produto: **{prod['nome']}**\nNick: **{nick}**\n"
            f"Valor exato: **{dinheiro(prod['preco_centavos'])}**\n"
            f"Recebedor: {PIX_RECEIVER}\n\n"
            "**Pix copia e cola:**\n"
            f"`{payload}`\n\n"
            "Escaneie o QR Code da imagem ou cole o codigo no seu banco. "
            f"Depois avise no suporte com o codigo **{pedido_id}**. "
            "O fundador confere o valor e o codigo no banco e confirma; "
            "so entao o beneficio e liberado. Comprovante sozinho nao libera. "
            "Nao envie senha de nada.")


def resposta_pedido(pedido_id, prod, nick):
    """Resposta privada do pedido com o QR Code embutido (imagem do
    proprio backend; o payload nao vai para servico externo)."""
    embeds = None
    if not stone_pix.ativo():
        embeds = [{"title": f"QR Code Pix — {pedido_id}",
                   "description": "Valor exato ja preenchido. A liberacao e "
                                  "manual, apos o fundador conferir no banco.",
                   "image": {"url": f"{PUBLIC_BASE_URL}/pix/qr/{pedido_id}.png"}}]
    return resposta(texto_pedido(pedido_id, prod, nick), embeds=embeds)


def opcoes(interacao):
    out = {}
    for opt in interacao.get("data", {}).get("options", []):
        if "value" in opt:
            out[opt["name"]] = opt["value"]
        for sub in opt.get("options", []):
            out[sub["name"]] = sub.get("value")
    return out


def eh_paulo(interacao):
    """Unico autorizado a dar ordens sensiveis ao bot: Paulo/dono.

    Nao aceita cargo FUNDADOR/ADMIN/MASTER nem permissao Discord de
    outra conta; a identidade e o ID imutavel da conta do dono.
    """
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    return bool(OWNER_ID and str(user.get("id")) == str(OWNER_ID))


def eh_fundador(interacao):
    return eh_paulo(interacao)


def pode_varredura(interacao):
    """Varredura (somente leitura): Paulo, cargo FUNDADOR ou Administrator.

    Antes a varredura do APK exigia so o ID do dono; a conta com o
    cargo FUNDADOR [DGGAMES] recebia "faltam permissoes". Acoes
    destrutivas continuam somente pelo ID do Paulo (eh_fundador).
    """
    if eh_paulo(interacao):
        return True
    member = interacao.get("member") or {}
    if str(FOUNDER_ROLE_ID) in [str(r) for r in member.get("roles") or []]:
        return True
    try:
        return bool(int(member.get("permissions") or 0) & 0x8)
    except (TypeError, ValueError):
        return False


def no_canal_painel(interacao):
    return str(interacao.get("channel_id")) == PANEL_CHANNEL_ID


def exigir_fundador(interacao):
    if not eh_fundador(interacao):
        return resposta("🔒 SOMENTE O PAULO, DONO DO BLESS BRASIL, DÁ ORDENS AO BOT.")
    if not no_canal_painel(interacao):
        return resposta("Use este comando no canal privado do painel do criador.")
    return None


def resumo_texto(tipo):
    dados = painel.resumo()
    servidor = dados.get("servidor") or {}
    ponte = dados.get("ponte") or {}
    sqlite_dados = dados.get("sqlite") or {}
    if tipo == "jogadores":
        players = ponte.get("players") or []
        if not players:
            return f"Nenhum jogador online agora. Servidor: {servidor.get('players', 0)} online."
        linhas = [f"**Jogadores online ({len(players)})**"]
        for p in players[:30]:
            linhas.append(f"• {p['nome']} [{p['id']}] level {p['level']} "
                          f"admin {p['admin']} org {p['org']} ping {p['ping']} vida {p['vida']:.0f}")
        return "\n".join(linhas)
    if tipo == "orgs":
        orgs = sqlite_dados.get("orgs") or []
        if not orgs:
            return "Organizacoes ainda nao lidas (ponte/SQLite sem dados)."
        return "**Organizacoes**\n" + "\n".join(
            f"• {o.get('id')}. {o.get('OrgNome', '?')} — lider {o.get('Lider') or 'sem lider'}"
            for o in orgs)
    if tipo == "relatorios":
        rels = (sqlite_dados.get("relatorios") or [])[-15:]
        if not rels:
            return "Nenhum relatorio lido agora."
        return "**Relatorios recentes**\n" + "\n".join(
            f"• #{r.get('Numero', '?')} {r.get('Nome', '?')} [{r.get('Status', '?')}] "
            f"{str(r.get('Texto', ''))[:90]}" for r in rels)
    if tipo == "servidor":
        rec = dados.get("recursos") or {}
        return (f"**Servidor**\nOnline: {servidor.get('players', 0)}/{servidor.get('max', '?')}\n"
                f"Gamemode: {servidor.get('gamemode', '?')}\n"
                f"Estado: {rec.get('estado', '?')} | RAM {rec.get('memoria_mb', '?')} MB | "
                f"CPU {rec.get('cpu', '?')}% | uptime {rec.get('uptime_min', '?')} min\n"
                f"Ponte painel: {'ligada' if dados.get('ponte_ligada') else 'sem chave do host'}")
    return (f"**Cidade Bless Brasil**\nOnline: {servidor.get('players', 0)} | "
            f"contas: {sqlite_dados.get('contas_total', '?')} | "
            f"relatorios pendentes: {sqlite_dados.get('relatorios_pendentes', '?')}")


CARGOS_ORG = {
    "prefeitura": "1586918082063106131",
    "policia-federal": "1586918084864647260",
    "exercito-brasileiro": "1586948807403511838",
    "hospital": "1586918089512067155",
    "bless-news": "1586918092007538861",
    "policia-penal": "1586948809118978129",
    "smt": "1586918088060829847",
    "policia-militar-municipal": "1586948811178254407",
    "bless-linhas-aereas": "1586948813212622908",
    "roxos": "1586948815217238096",
    "verdes": "1586948816974782474",
    "mafia-da-colina": "1586948819168403476",
    "mafia-do-litoral": "1586948821718667406",
}
# Entregue junto do cargo da org na aprovacao do cadastro (nome igual ao
# personagem + leis RP aceitas): le os canais gerais e, pelo cargo da
# org, o canal privado da organizacao/faccao que participa.
CARGO_VERIFICADO_ID = os.environ.get(
    "DISCORD_CARGO_VERIFICADO_ID", "1586958827268608203")



# ---------------- Bate-ponto (orgs + administracao) ----------------

def nick_membro(member, user):
    nick = str(member.get("nick") or user.get("global_name")
               or user.get("username") or "").strip()
    return nick[:24]


def org_do_membro(member):
    """Org pelo cargo do Discord; equipe cai na administracao."""
    roles = {str(r) for r in member.get("roles", [])}
    for org_id, cargo in CARGOS_ORG.items():
        if cargo in roles:
            return bate_ponto.normalizar_org(org_id)
    if roles & STAFF_ROLE_IDS:
        return "administracao"
    return None


def pode_ponto(member, org_id):
    roles = {str(r) for r in member.get("roles", [])}
    if org_id == "administracao":
        return bool(roles & STAFF_ROLE_IDS)
    cargo = next((c for o, c in CARGOS_ORG.items()
                  if bate_ponto.normalizar_org(o) == org_id), None)
    return bool(cargo and cargo in roles) or bool(roles & STAFF_ROLE_IDS)


def botoes_ponto():
    return [{"type": 1, "components": [
        {"type": 3, "custom_id": "ponto_org",
         "placeholder": "🕐 ESCOLHA SUA ORGANIZAÇÃO / FACÇÃO",
         "options": [{"label": nome[:100], "value": org_id,
                      "description": tipo[:100]}
                     for org_id, (nome, tipo)
                     in bate_ponto.ORGANIZACOES.items()]}]},
        {"type": 1, "components": [
            {"type": 2, "style": 4, "label": "🔴 SAIR DE SERVIÇO",
             "custom_id": "ponto:sair"},
            {"type": 2, "style": 2, "label": "⏸️ PAUSA / VOLTAR",
             "custom_id": "ponto:pausa"},
            {"type": 2, "style": 1, "label": "🕐 MEU PONTO",
             "custom_id": "ponto:status"}]}]


def texto_painel_ponto():
    return ("🕐 **BATE-PONTO — BLESS BRASIL**\n"
            "TODAS AS ORGANIZAÇÕES, FACÇÕES, MÁFIAS E A ADMINISTRAÇÃO.\n\n"
            "🟢 **ENTRAR:** escolha sua organização/facção no menu abaixo.\n"
            "⏸️ **PAUSA:** pausa não conta hora. Toque de novo para voltar.\n"
            "🔴 **SAIR:** fecha o turno e soma suas horas.\n"
            "📊 **MEU PONTO:** horas de hoje, da semana e do mês.\n\n"
            "TAMBÉM NO JOGO: **/ponto** (clicável), **/pontoentrar**, "
            "**/pontosair**, **/pontohoras**.\n"
            "⚠️ TURNO ESQUECIDO ABERTO HÁ MAIS DE 12H FECHA SOZINHO "
            "CONTANDO NO MÁXIMO 12H.")


def acao_ponto(acao, member, user, org_id=None):
    nick = nick_membro(member, user)
    if not nick:
        return resposta("TROQUE SEU APELIDO NO DISCORD PARA O NICK EXATO "
                        "DO JOGO E TENTE DE NOVO.")
    try:
        if acao == "entrar":
            org_id = bate_ponto.normalizar_org(org_id or org_do_membro(member))
            if not org_id:
                return resposta("VOCÊ AINDA NÃO TEM CARGO DE ORGANIZAÇÃO. "
                                "FAÇA O `/cadastro` E AGUARDE APROVAÇÃO.")
            if not pode_ponto(member, org_id):
                nome = bate_ponto.ORGANIZACOES[org_id][0]
                return resposta(f"VOCÊ NÃO TEM O CARGO DA {nome}. "
                                "BATA PONTO SÓ NA SUA ORGANIZAÇÃO.")
            row, _ = bate_ponto.entrar(nick, org_id,
                                       discord_user_id=str(user.get("id")))
            auditar(f"discord:{user.get('id')}", "ponto_entrada",
                    f"{nick} {org_id}")
            return resposta(
                f"🟢 **ENTRADA REGISTRADA — {row['organizacao_nome']}**\n"
                f"**{nick}** de serviço desde "
                f"{bate_ponto.hora_texto(row['entrada_em'])}. Bom trabalho!\n"
                + bate_ponto.texto_status(nick))
        if acao == "sair":
            row, _ = bate_ponto.sair(nick)
            auditar(f"discord:{user.get('id')}", "ponto_saida", nick)
            return resposta(
                f"🔴 **SAÍDA REGISTRADA — {row['organizacao_nome']}**\n"
                f"Turno de **{bate_ponto.tempo_texto(row['trabalhado_seg'])}** "
                f"({bate_ponto.hora_texto(row['entrada_em'])} → "
                f"{bate_ponto.hora_texto(row['saida_em'])}).\n"
                + bate_ponto.texto_status(nick))
        if acao == "pausa":
            aberto = bate_ponto.turno_aberto(nick)
            if aberto and aberto["pausa_inicio"]:
                bate_ponto.voltar(nick)
                return resposta("▶️ **VOLTOU DA PAUSA.** O relógio voltou a "
                                "contar.\n" + bate_ponto.texto_status(nick))
            bate_ponto.pausar(nick)
            return resposta("⏸️ **PAUSA REGISTRADA.** Pausa não conta hora. "
                            "Toque de novo para voltar.")
        return resposta(bate_ponto.texto_status(nick),
                        components=botoes_ponto())
    except ValueError as exc:
        return resposta(str(exc))


def criar_cadastro(nick, org_id, member, leis_rp=False):
    nick = str(nick or "").strip()
    if not NICK_OK.match(nick) or "_" not in nick:
        raise ValueError(
            "NICK INVÁLIDO. USE O NICK EXATO DO PERSONAGEM, NO FORMATO "
            "Nome_Sobrenome.")
    if org_id not in ORGANIZACOES_LIDER:
        raise ValueError("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
    if leis_rp is not True:
        raise ValueError(
            "LEIA AS LEIS RP DA CIDADE E MARQUE leis_rp: True NO "
            "/cadastro. SEM ACEITAR AS LEIS, O CARGO VERIFICADO NÃO É "
            "LIBERADO.")
    user = member.get("user") or {}
    confere, nome_discord = ia_discord.verificar_nome_cadastro(nick, member)
    codigo = "CAD-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
    nome_org, _tipo = ORGANIZACOES_LIDER[org_id]
    with db() as con:
        con.execute(
            "INSERT INTO cadastros_players(id,nick,organizacao_id,"
            "organizacao_nome,discord_user_id,discord_username,nome_confere,"
            "status,criado_em,leis_rp) VALUES(?,?,?,?,?,?,?,?,?,1)",
            (codigo, nick, org_id, nome_org, str(user.get("id")),
             str(user.get("username"))[:60], 1 if confere else 0,
             "AGUARDANDO_APROVACAO" if confere else "NOME_DIFERENTE",
             int(time.time())))
    auditar(f"discord:{user.get('id')}", "cadastro",
            f"{codigo} {nick} {org_id} confere={confere} leis_rp=1")
    return codigo, confere, nome_discord, nome_org


def aprovar_cadastro(codigo, ator):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM cadastros_players WHERE id=?",
                          (codigo,)).fetchone()
    if not row:
        raise ValueError("CADASTRO NÃO ENCONTRADO.")
    ja_aprovado = row["status"] == "APROVADO"
    if not row["nome_confere"]:
        raise ValueError(
            "NOME DO DISCORD DIFERENTE DO PERSONAGEM. O JOGADOR PRECISA "
            "TROCAR O APELIDO NO DISCORD PARA O NICK EXATO E FAZER NOVO "
            "/cadastro. ACESSO NÃO LIBERADO.")
    if not ja_aprovado and not row["leis_rp"]:
        raise ValueError(
            "CADASTRO SEM ACEITE DAS LEIS RP. O JOGADOR PRECISA FAZER "
            "NOVO /cadastro MARCANDO leis_rp: True. VERIFICADO NÃO "
            "LIBERADO.")
    if not BOT_TOKEN:
        raise ValueError("FALTA DISCORD_BOT_TOKEN NO RENDER PARA DAR O CARGO.")
    # Org + VERIFICADO juntos: le o geral e o privado da propria org.
    # Reaprovar e idempotente e completa quem foi aprovado antes.
    try:
        _dar_cargo(row["discord_user_id"],
                   CARGOS_ORG[row["organizacao_id"]],
                   f"Cadastro aprovado {codigo}")
        _dar_cargo(row["discord_user_id"], CARGO_VERIFICADO_ID,
                   f"Verificado cadastro {codigo} leis RP")
    except Exception as exc:
        raise ValueError(
            "O DISCORD RECUSOU DAR O CARGO (hierarquia/permissão do bot). "
            "Arraste o cargo do bot para perto do topo e tente de novo. "
            f"[{type(exc).__name__}]")
    # Cartorio: CPF/RG/diploma + cargo CIDADAO (ou PRESO se ja estiver).
    try:
        cartorio_justica.registrar_cidadao(row["nick"], row["discord_user_id"])
        cartorio_justica.trocar_cargo_status(row["nick"])
        cartorio_justica.publicar(
            "documentos", cartorio_justica.texto_diploma(row["nick"]))
    except Exception:
        pass
    agora = int(time.time())
    with db() as con:
        con.execute(
            "UPDATE cadastros_players SET status='APROVADO', aprovado_por=?, "
            "aprovado_em=COALESCE(aprovado_em,?), verificado_em=? "
            "WHERE id=?", (ator, agora, agora, codigo))
    auditar(ator, "cadastro_aprovado",
            f"{codigo} {row['nick']} org+verificado")
    prefixo = "JÁ ESTAVA APROVADO; CARGOS CONFERIDOS: " if ja_aprovado else ""
    return row, (f"{prefixo}🪪 CPF/RG E DIPLOMA EMITIDOS NO CARTÓRIO + "
                 f"✅ VERIFICADO + CARGO "
                 f"{row['organizacao_nome']} LIBERADOS PARA {row['nick']} "
                 "(LÊ O GERAL E O PRIVADO DA ORGANIZAÇÃO).")


def texto_cadastros(limite=10):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM cadastros_players ORDER BY criado_em DESC "
            "LIMIT ?", (limite,)).fetchall()
    if not rows:
        return "NENHUM CADASTRO DE PLAYER AINDA."
    linhas = ["**📋 CADASTROS DE PLAYERS**"]
    for r in rows:
        linhas.append(
            f"• `{r['id']}` **{r['nick']}** — {r['organizacao_nome']} | "
            f"{r['status']} | nome: {'✅' if r['nome_confere'] else '❌'} "
            f"| leis RP: {'✅' if r['leis_rp'] else '❌'} "
            f"| verificado: {'✅' if r['verificado_em'] else '—'}")
    linhas.append("APROVAR: `/cadastro-aprovar` (SÓ EQUIPE; NOME E LEIS "
                  "RP PRECISAM CONFERIR → ORG + ✅ VERIFICADO).")
    return "\n".join(linhas)[:1900]


CARGO_STREAMER = "1586021564405780520"
CANAL_STREAMERS_ID = "1586947710689222686"
CANAL_LIVES_ID = "1586947694646001734"


def _dar_cargo(user_id, cargo, motivo):
    if not BOT_TOKEN:
        raise ValueError("FALTA DISCORD_BOT_TOKEN NO RENDER PARA DAR O CARGO.")
    token = BOT_TOKEN if BOT_TOKEN.lower().startswith("bot ") else "Bot " + BOT_TOKEN
    req = urllib.request.Request(
        f"https://discord.com/api/v10/guilds/{GUILD_ID}/members/"
        f"{user_id}/roles/{cargo}", method="PUT")
    req.add_header("Authorization", token)
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    req.add_header("X-Audit-Log-Reason", urllib.request.quote(motivo[:120]))
    with urllib.request.urlopen(req, timeout=15):
        pass


def criar_cadastro_streamer(nick, link, member):
    nick = str(nick or "").strip()
    if not NICK_OK.match(nick) or "_" not in nick:
        raise ValueError("NICK INVÁLIDO. USE O PERSONAGEM EXATO Nome_Sobrenome.")
    confere, nome_discord = ia_discord.verificar_nome_cadastro(nick, member)
    if not confere:
        raise ValueError(
            f"NOME DO DISCORD ({nome_discord}) DIFERENTE DO PERSONAGEM "
            f"({nick}). TROQUE O APELIDO PARA O NICK EXATO E TENTE DE NOVO.")
    analise = ia_discord.validar_link_streamer(link, nick)
    codigo = "STR-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
    user = member.get("user") or {}
    with db() as con:
        con.execute(
            "INSERT INTO streamers_cadastro(id,nick,plataforma,link,nota_ia,"
            "motivos,discord_user_id,status,criado_em) VALUES(?,?,?,?,?,?,?,?,?)",
            (codigo, nick, analise.get("plataforma", "?"), str(link)[:300],
             analise["nota"], "; ".join(analise["motivos"]),
             str(user.get("id")),
             "AGUARDANDO_APROVACAO" if analise["ok"] else "REPROVADO_IA",
             int(time.time())))
    auditar(f"discord:{user.get('id')}", "streamer_cadastro",
            f"{codigo} {nick} nota={analise['nota']}")
    return codigo, analise


def aprovar_streamer(codigo, ator):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM streamers_cadastro WHERE id=?",
                          (codigo,)).fetchone()
    if not row:
        raise ValueError("CADASTRO DE STREAMER NÃO ENCONTRADO.")
    if row["status"] == "APROVADO":
        return row, "JÁ ESTAVA APROVADO."
    if row["status"] != "AGUARDANDO_APROVACAO":
        raise ValueError("IA REPROVOU ESTE LINK. O STREAMER PRECISA MANDAR "
                         "LINK REAL DO CANAL COM NOME CONFERINDO.")
    try:
        _dar_cargo(row["discord_user_id"], CARGO_STREAMER,
                   f"Streamer aprovado {codigo}")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("DISCORD RECUSOU O CARGO STREAMER (hierarquia do "
                         f"bot). [{type(exc).__name__}]")
    with db() as con:
        con.execute("UPDATE streamers_cadastro SET status='APROVADO', "
                    "aprovado_por=? WHERE id=?", (ator, codigo))
    # anuncio no canal de streamers oficiais, @here e sem IP
    payload = sanitizar_anuncio({
        "content": f"@here 📺 **NOVO STREAMER OFICIAL — {row['nick']}** ➤ "
                   f"{row['plataforma']}: {row['link']}"})
    if BOT_TOKEN:
        token = BOT_TOKEN if BOT_TOKEN.lower().startswith("bot ") else "Bot " + BOT_TOKEN
        req = urllib.request.Request(
            f"https://discord.com/api/v10/channels/{CANAL_STREAMERS_ID}/messages",
            data=json.dumps(payload, ensure_ascii=False).encode(), method="POST")
        req.add_header("Authorization", token)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except Exception:
            pass
    auditar(ator, "streamer_aprovado", f"{codigo} {row['nick']}")
    return row, (f"STREAMER {row['nick']} APROVADO: CARGO ➤ STREAMER + "
                 "ANÚNCIO NO CANAL DE STREAMERS OFICIAIS.")


def anunciar_live(user, link):
    """Influenciador/streamer aprovado avisa a live: anuncio Discord com
    link do perfil/live, @here e sem IP."""
    with db() as con:
        row = con.execute(
            "SELECT * FROM streamers_cadastro WHERE discord_user_id=? AND "
            "status='APROVADO' ORDER BY criado_em DESC",
            (str(user.get("id")),)).fetchone()
    if not row:
        raise ValueError("SÓ STREAMER/INFLUENCIADOR APROVADO PODE ANUNCIAR "
                         "LIVE. FAÇA `/streamer-cadastro` PRIMEIRO.")
    link = str(link or row["link"]).strip()
    analise = ia_discord.validar_link_streamer(link, row["nick"])
    if not analise.get("plataforma"):
        raise ValueError("LINK DE LIVE INVÁLIDO: " +
                         "; ".join(analise["motivos"]))
    payload = sanitizar_anuncio({
        "content": f"@here 🔴 **{row['nick']} ESTÁ AO VIVO NO BLESS BRASIL!** "
                   f"➤ {analise['plataforma']}: {link}"})
    if not BOT_TOKEN:
        raise ValueError("FALTA DISCORD_BOT_TOKEN NO RENDER PARA ANUNCIAR.")
    token = BOT_TOKEN if BOT_TOKEN.lower().startswith("bot ") else "Bot " + BOT_TOKEN
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{CANAL_LIVES_ID}/messages",
        data=json.dumps(payload, ensure_ascii=False).encode(), method="POST")
    req.add_header("Authorization", token)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15):
        pass
    auditar(f"discord:{user.get('id')}", "live_anunciada", row["nick"])
    return row


# Premios do codigo promocional: 4 premios, 1 por vez, em 5h jogadas.
PREMIOS_CODIGO = [
    (1, "R$ 10.000 em mãos"),
    (2, "R$ 10.000 na conta Pix"),
    (3, "+1 level dentro do jogo"),
    (5, "1 carro"),
]



# Streamer: +10 diamantes por codigo ativado e comissao por nivel.
# Convite = jogador novo unico que ativou o codigo. A comissao incide
# sobre compra Pix CONFIRMADA desse convidado; saldo fica A_PAGAR no
# painel para Paulo pagar/conferir (nunca sai dinheiro sozinho).
DIAMANTES_POR_CODIGO = 10
# Cada nivel sobe exatamente +1 ponto percentual e rende +1 diamante
# bonus (uma unica vez por nivel). Classificacao: Bronze 5-9%,
# Prata 10-14%, Ouro 15-20%.
NIVEIS_STREAMER = [
    # nivel, convites minimos, porcentagem de comissao
    (1, 0, 5), (2, 2, 6), (3, 5, 7), (4, 8, 8), (5, 12, 9),
    (6, 16, 10), (7, 21, 11), (8, 27, 12), (9, 34, 13),
    (10, 42, 14), (11, 51, 15), (12, 61, 16), (13, 72, 17),
    (14, 84, 18), (15, 97, 19), (16, 111, 20),
]
BONUS_DIAMANTES_POR_PORCENTAGEM = 1


def classificacao_streamer(porcentagem):
    if porcentagem >= 15:
        return "OURO"
    if porcentagem >= 10:
        return "PRATA"
    return "BRONZE"


def nivel_streamer(convites):
    convites = max(0, int(convites or 0))
    atual = NIVEIS_STREAMER[0]
    proximo = None
    for item in NIVEIS_STREAMER:
        if convites >= item[1]:
            atual = item
        elif proximo is None:
            proximo = item
    return {"nivel": atual[0], "convites": convites,
            "porcentagem": atual[2],
            "classificacao": classificacao_streamer(atual[2]),
            "proximo_nivel": proximo[0] if proximo else None,
            "convites_proximo": proximo[1] if proximo else None,
            "porcentagem_proximo": proximo[2] if proximo else None,
            "faltam": (proximo[1] - convites) if proximo else 0}


def _stats_streamer_con(con, codigo):
    promo = con.execute("SELECT * FROM codigos_promo WHERE codigo=?",
                        (codigo,)).fetchone()
    if not promo:
        return None
    convites = con.execute(
        "SELECT COUNT(*) c FROM usos_codigo WHERE codigo=?",
        (codigo,)).fetchone()["c"]
    recomp = con.execute(
        "SELECT COALESCE(SUM(diamantes),0) total, "
        "COALESCE(SUM(CASE WHEN status='ENVIADO_JOGO' THEN diamantes "
        "ELSE 0 END),0) enviados, COALESCE(SUM(CASE WHEN "
        "status!='ENVIADO_JOGO' THEN diamantes ELSE 0 END),0) pendentes "
        "FROM streamer_recompensas WHERE codigo=?", (codigo,)).fetchone()
    com = con.execute(
        "SELECT COUNT(*) vendas, COALESCE(SUM(valor_centavos),0) vendas_centavos, "
        "COALESCE(SUM(CASE WHEN status='A_PAGAR' THEN comissao_centavos "
        "ELSE 0 END),0) a_pagar, COALESCE(SUM(CASE WHEN status='PAGA' "
        "THEN comissao_centavos ELSE 0 END),0) pagas "
        "FROM streamer_comissoes WHERE codigo=? AND status!='CANCELADA'",
        (codigo,)).fetchone()
    stats = nivel_streamer(convites)
    stats.update({
        "codigo": promo["codigo"], "streamer_nick": promo["streamer_nick"],
        "discord_user_id": promo["discord_user_id"],
        "completos": promo["completos"] or 0,
        "diamantes_total": recomp["total"],
        "diamantes_enviados": recomp["enviados"],
        "diamantes_pendentes": recomp["pendentes"],
        "vendas": com["vendas"], "vendas_centavos": com["vendas_centavos"],
        "comissao_a_pagar_centavos": com["a_pagar"],
        "comissao_paga_centavos": com["pagas"]})
    return stats


def sincronizar_bonus_nivel(codigo):
    """+1 diamante por cada aumento de porcentagem ja alcancado.

    Idempotente por codigo+nivel: reabrir painel/repetir ativacao nao
    duplica. Nivel 1 (5% inicial) nao e aumento, nao gera bonus."""
    with db() as con:
        promo = con.execute("SELECT * FROM codigos_promo WHERE codigo=?",
                            (str(codigo).upper(),)).fetchone()
        if not promo:
            return []
        convites = con.execute(
            "SELECT COUNT(*) c FROM usos_codigo WHERE codigo=?",
            (promo["codigo"],)).fetchone()["c"]
        nivel_atual = nivel_streamer(convites)["nivel"]
        criados = []
        for nivel, _minimo, porcentagem in NIVEIS_STREAMER:
            if nivel == 1 or nivel > nivel_atual:
                continue
            recompensa_id = "DIA-" + "".join(secrets.choice(
                "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
            cur = con.execute(
                "INSERT OR IGNORE INTO streamer_recompensas(id,codigo,"
                "streamer_nick,discord_user_id,convidado_nick,tipo,"
                "diamantes,status,criado_em) VALUES(?,?,?,?,?,?,?,"
                "'NA_FILA',?)",
                (recompensa_id, promo["codigo"], promo["streamer_nick"],
                 promo["discord_user_id"], f"NIVEL_{nivel}",
                 f"BONUS_PORCENTAGEM_{porcentagem}",
                 BONUS_DIAMANTES_POR_PORCENTAGEM, int(time.time())))
            if cur.rowcount:
                criados.append(recompensa_id)
    for recompensa_id in criados:
        try:
            _enviar_diamantes_jogo(recompensa_id)
        except Exception:
            pass
    if criados:
        auditar("sistema", "streamer_bonus_porcentagem",
                f"{codigo} +{len(criados)} diamante(s) de nivel")
    return criados


def stats_streamer(codigo=None, discord_user_id=None, nick=None):
    with db() as con:
        if codigo:
            row = con.execute("SELECT codigo FROM codigos_promo WHERE codigo=?",
                              (str(codigo).upper(),)).fetchone()
        elif discord_user_id:
            row = con.execute(
                "SELECT codigo FROM codigos_promo WHERE discord_user_id=? "
                "ORDER BY criado_em DESC", (str(discord_user_id),)).fetchone()
        else:
            row = con.execute(
                "SELECT codigo FROM codigos_promo WHERE lower(streamer_nick)=lower(?) "
                "ORDER BY criado_em DESC", (str(nick or ""),)).fetchone()
        return _stats_streamer_con(con, row["codigo"]) if row else None


def streamers_status():
    with db() as con:
        codigos = [r["codigo"] for r in con.execute(
            "SELECT codigo FROM codigos_promo ORDER BY usos DESC, codigo")]
    for codigo in codigos:
        sincronizar_bonus_nivel(codigo)
    with db() as con:
        streamers = [_stats_streamer_con(con, c) for c in codigos]
        comissoes = [dict(r) for r in con.execute(
            "SELECT * FROM streamer_comissoes ORDER BY criado_em DESC LIMIT 50")]
    return {"niveis": [{"nivel": n, "convites": c, "porcentagem": p}
                       for n, c, p in NIVEIS_STREAMER],
            "diamantes_por_codigo": DIAMANTES_POR_CODIGO,
            "bonus_diamantes_por_porcentagem":
                BONUS_DIAMANTES_POR_PORCENTAGEM,
            "classificacoes": [
                {"nome": "BRONZE", "porcentagem": "5-9%"},
                {"nome": "PRATA", "porcentagem": "10-14%"},
                {"nome": "OURO", "porcentagem": "15-20%"}],
            "streamers": streamers, "comissoes": comissoes}


def _ini_valores(texto):
    valores = {}
    for linha in texto.decode("utf-8", "replace").splitlines():
        if "=" in linha:
            chave, valor = linha.split("=", 1)
            valores[chave.strip()] = valor.strip()
    return valores


def _enviar_diamantes_jogo(recompensa_id):
    """Credita pendencia agregada que codigo_promocional.inc entrega no
    login/tick. Ledger unico impede +10 duplicado; sem OptikLink fica
    NA_FILA e o painel pode reenviar."""
    with db() as con:
        row = con.execute("SELECT * FROM streamer_recompensas WHERE id=?",
                          (recompensa_id,)).fetchone()
    if not row or row["status"] == "ENVIADO_JOGO":
        return bool(row)
    if not painel.OPT_KEY:
        with open(STATE / "fila-diamantes-streamer.jsonl", "a",
                  encoding="utf-8") as f:
            f.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        return False
    arquivo = (f"/scriptfiles/CodigosPromo/recompensa_"
               f"{row['streamer_nick']}.ini")
    try:
        valores = _ini_valores(painel.optik_download(arquivo))
    except Exception:
        valores = {}
    stats = stats_streamer(codigo=row["codigo"]) or nivel_streamer(0)
    pendentes = int(valores.get("DiamantesPendentes", "0") or 0)
    valores.update({
        "Streamer": row["streamer_nick"], "Codigo": row["codigo"],
        "Convites": str(stats["convites"]), "Nivel": str(stats["nivel"]),
        "Porcentagem": str(stats["porcentagem"]),
        "DiamantesPendentes": str(pendentes + row["diamantes"]),
        "DiamantesTotal": str(stats["diamantes_total"])})
    ini = "".join(f"{k}={v}\r\n" for k, v in valores.items())
    painel.optik_write(arquivo, ini.encode())
    with db() as con:
        con.execute("UPDATE streamer_recompensas SET status='ENVIADO_JOGO',"
                    "enviado_em=? WHERE id=?",
                    (int(time.time()), recompensa_id))
    return True


def registrar_recompensa_ativacao(promo, convidado_nick):
    recompensa_id = "DIA-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
    with db() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO streamer_recompensas(id,codigo,"
            "streamer_nick,discord_user_id,convidado_nick,tipo,diamantes,"
            "status,criado_em) VALUES(?,?,?,?,?,'DIAMANTES_ATIVACAO',?,"
            "'NA_FILA',?)",
            (recompensa_id, promo["codigo"], promo["streamer_nick"],
             promo["discord_user_id"], convidado_nick,
             DIAMANTES_POR_CODIGO, int(time.time())))
        if not cur.rowcount:
            row = con.execute(
                "SELECT * FROM streamer_recompensas WHERE codigo=? AND "
                "convidado_nick=? AND tipo='DIAMANTES_ATIVACAO'",
                (promo["codigo"], convidado_nick)).fetchone()
            return row, False
    try:
        enviado = _enviar_diamantes_jogo(recompensa_id)
    except Exception:
        enviado = False
    with db() as con:
        row = con.execute("SELECT * FROM streamer_recompensas WHERE id=?",
                          (recompensa_id,)).fetchone()
    auditar("sistema", "streamer_diamantes",
            f"{promo['codigo']} {convidado_nick} +{DIAMANTES_POR_CODIGO} "
            f"enviado={enviado}")
    return row, True


def registrar_comissao_streamer(pedido):
    """Comissao idempotente por pedido Pix confirmado do convidado."""
    with db() as con:
        uso = con.execute(
            "SELECT u.codigo FROM usos_codigo u WHERE lower(u.nick)=lower(?)",
            (pedido["nick"],)).fetchone()
        if not uso:
            return None
        stats = _stats_streamer_con(con, uso["codigo"])
        if not stats or stats["streamer_nick"].lower() == pedido["nick"].lower():
            return None
        valor = int(pedido["valor_centavos"])
        comissao = (valor * stats["porcentagem"] + 50) // 100
        cur = con.execute(
            "INSERT OR IGNORE INTO streamer_comissoes(pedido_id,codigo,"
            "streamer_nick,discord_user_id,comprador_nick,valor_centavos,"
            "porcentagem,comissao_centavos,nivel,status,criado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?,'A_PAGAR',?)",
            (pedido["id"], stats["codigo"], stats["streamer_nick"],
             stats["discord_user_id"], pedido["nick"], valor,
             stats["porcentagem"], comissao, stats["nivel"],
             int(time.time())))
        row = con.execute("SELECT * FROM streamer_comissoes WHERE pedido_id=?",
                          (pedido["id"],)).fetchone()
    if cur.rowcount:
        auditar("sistema", "streamer_comissao",
                f"{pedido['id']} {stats['codigo']} {stats['porcentagem']}% "
                f"R${comissao / 100:.2f}")
    return row


def pagar_comissao_streamer(comissao_id, ator):
    with db() as con:
        cur = con.execute(
            "UPDATE streamer_comissoes SET status='PAGA',pago_por=?,pago_em=? "
            "WHERE id=? AND status='A_PAGAR'",
            (str(ator), int(time.time()), int(comissao_id)))
        row = con.execute("SELECT * FROM streamer_comissoes WHERE id=?",
                          (int(comissao_id),)).fetchone()
    if not row:
        raise ValueError("comissao nao encontrada")
    if cur.rowcount:
        auditar(ator, "streamer_comissao_paga",
                f"#{row['id']} {row['streamer_nick']} "
                f"R${row['comissao_centavos'] / 100:.2f}")
    return dict(row)


def reenviar_diamantes_streamer(codigo):
    with db() as con:
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM streamer_recompensas WHERE codigo=? AND "
            "status!='ENVIADO_JOGO'", (str(codigo).upper(),))]
    enviados = 0
    for recompensa_id in ids:
        try:
            enviados += 1 if _enviar_diamantes_jogo(recompensa_id) else 0
        except Exception:
            pass
    return {"pendentes": len(ids), "enviados": enviados}


def texto_streamer_nivel(stats):
    if not stats:
        return ("VOCÊ AINDA NÃO TEM CÓDIGO. STREAMER APROVADO ESCOLHE COM "
                "`/streamer-codigo`.")
    proximo = (f"PRÓXIMO: NÍVEL {stats['proximo_nivel']} "
               f"({stats['porcentagem_proximo']}%) COM "
               f"{stats['convites_proximo']} CONVITES — FALTAM "
               f"{stats['faltam']}." if stats["proximo_nivel"] else
               "NÍVEL MÁXIMO OURO: COMISSÃO DE **20%**.")
    return (
        f"📺 **STREAMER {stats['streamer_nick']} — CÓDIGO `{stats['codigo']}`**\n"
        f"CLASSIFICAÇÃO **{stats['classificacao']}** · NÍVEL "
        f"**{stats['nivel']}** · COMISSÃO **{stats['porcentagem']}%** · "
        f"CONVITES **{stats['convites']}**\n{proximo}\n"
        f"💎 DIAMANTES: **{stats['diamantes_total']}** "
        f"({stats['diamantes_pendentes']} NA FILA DO JOGO) — "
        f"+{DIAMANTES_POR_CODIGO} POR CÓDIGO ATIVADO E "
        f"+{BONUS_DIAMANTES_POR_PORCENTAGEM} A CADA AUMENTO DE "
        "PORCENTAGEM\n"
        f"🛒 VENDAS DOS CONVIDADOS: **{stats['vendas']}** "
        f"(R$ {stats['vendas_centavos'] / 100:.2f})\n"
        f"💰 COMISSÃO A RECEBER: **R$ "
        f"{stats['comissao_a_pagar_centavos'] / 100:.2f}** · JÁ PAGA: "
        f"R$ {stats['comissao_paga_centavos'] / 100:.2f}\n"
        "CLASSIFICAÇÃO: **BRONZE 5–9% · PRATA 10–14% · OURO 15–20%**\n"
        "TABELA: " + " · ".join(
            f"N{n} {c}={p}%" for n, c, p in NIVEIS_STREAMER))


def escolher_codigo_promo(user, codigo):
    codigo = re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())
    if not (4 <= len(codigo) <= 16):
        raise ValueError("CÓDIGO DE 4 A 16 LETRAS/NÚMEROS, SEM ESPAÇO.")
    with db() as con:
        streamer = con.execute(
            "SELECT * FROM streamers_cadastro WHERE discord_user_id=? AND "
            "status='APROVADO' ORDER BY criado_em DESC",
            (str(user.get("id")),)).fetchone()
        if not streamer:
            raise ValueError("SÓ STREAMER APROVADO ESCOLHE CÓDIGO. FAÇA "
                             "`/streamer-cadastro` PRIMEIRO.")
        existe = con.execute("SELECT * FROM codigos_promo WHERE codigo=?",
                             (codigo,)).fetchone()
        if existe and existe["discord_user_id"] != str(user.get("id")):
            raise ValueError("ESSE CÓDIGO JÁ É DE OUTRO STREAMER. ESCOLHA OUTRO.")
        con.execute(
            "INSERT INTO codigos_promo(codigo,streamer_nick,discord_user_id,"
            "criado_em) VALUES(?,?,?,?) ON CONFLICT(codigo) DO UPDATE SET "
            "streamer_nick=excluded.streamer_nick",
            (codigo, streamer["nick"], str(user.get("id")), int(time.time())))
    auditar(f"discord:{user.get('id')}", "codigo_promo", codigo)
    return codigo, streamer["nick"]


def usar_codigo_promo(user, nick, codigo):
    codigo = re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())
    nick = str(nick or "").strip()
    if not NICK_OK.match(nick) or "_" not in nick:
        raise ValueError("NICK INVÁLIDO. USE O PERSONAGEM EXATO Nome_Sobrenome.")
    with db() as con:
        promo = con.execute("SELECT * FROM codigos_promo WHERE codigo=?",
                            (codigo,)).fetchone()
        if not promo:
            raise ValueError("CÓDIGO NÃO EXISTE. CONFIRA COM O STREAMER.")
        if promo["streamer_nick"].lower() == nick.lower():
            raise ValueError("O STREAMER NÃO PODE USAR O PRÓPRIO CÓDIGO.")
        ja = con.execute("SELECT * FROM usos_codigo WHERE nick=?",
                         (nick,)).fetchone()
        if ja:
            raise ValueError(f"VOCÊ JÁ USOU O CÓDIGO **{ja['codigo']}**. "
                             "UM CÓDIGO POR JOGADOR NOVO.")
        con.execute(
            "INSERT INTO usos_codigo(codigo,nick,discord_user_id,status,"
            "criado_em,atualizado_em) VALUES(?,?,?,'JOGANDO',?,?)",
            (codigo, nick, str(user.get("id")), int(time.time()),
             int(time.time())))
        con.execute("UPDATE codigos_promo SET usos=usos+1 WHERE codigo=?",
                    (codigo,))
    registrar_recompensa_ativacao(promo, nick)
    sincronizar_bonus_nivel(codigo)
    auditar(f"discord:{user.get('id')}", "codigo_usado", f"{codigo} {nick}")
    return promo


def texto_codigo_progresso(nick):
    with db() as con:
        uso = con.execute("SELECT * FROM usos_codigo WHERE nick=?",
                          (str(nick or "").strip(),)).fetchone()
    if not uso:
        return "NENHUM CÓDIGO ATIVO PARA ESTE NICK. USE `/codigo-usar`."
    liberados = sum(1 for hora, _ in PREMIOS_CODIGO if uso["horas"] >= hora)
    linhas = [f"🎁 **CÓDIGO {uso['codigo']} — {uso['nick']}**",
              f"HORAS JOGADAS: **{uso['horas']:.1f}h / 5h** · PRÊMIOS "
              f"LIBERADOS: **{liberados}/4** (1 POR VEZ)"]
    for hora, premio in PREMIOS_CODIGO:
        estado = "✅ LIBERADO" if uso["horas"] >= hora else f"🔒 {hora}h"
        linhas.append(f"• {hora}h — {premio} [{estado}]")
    linhas.append("RESGATE DENTRO DO JOGO COM **/premio**, UM DE CADA VEZ.")
    return "\n".join(linhas)


ADMIN_ACOES = {
    "expulsar": "kick", "banir": "ban", "desbanir": "desban",
    "congelar": "congelar", "descongelar": "descongelar", "curar": "curar",
    "mutar": "mutar", "desmutar": "desmutar", "cadeia": "cadeia",
    "soltar": "soltar", "mensagem-jogador": "mensagem",
    "teleportar": "teleportar", "org-remover": "org_remover",
    "org-convidar": "org_convidar", "respawn-veiculos": "respawn_veiculos",
}


# ---------------- Tickets dos players (denuncias, bugs, geral) ----------------
# So 3 categorias essenciais. O resto (conta, compra, apelo, tags) entra
# no GERAL e a IA tria a prioridade. Canal privado por ticket quando o
# DISCORD_BOT_TOKEN estiver no Render; sem token, registra com codigo e
# avisa a equipe no canal de tickets abertos assim que o token existir.
TIPOS_TICKET = {
    "denuncia": ("🚨 DENÚNCIA", 4, "Denunciar jogador/admin com provas"),
    "doacao": ("💎 DOAÇÃO", 3, "Pix/diamantes nao caiu, com comprovante"),
    "influenciador": ("🎥 INFLUENCIADOR", 1, "Parceria, codigo e divulgacao"),
    "suporte": ("🛟 SUPORTE", 1, "Conta, apelo e outros assuntos"),
    "bug": ("🐞 BUG", 3, "Erro do jogo, APK ou da cidade"),
    # Alias legado: tickets antigos "geral" continuam legiveis.
    "geral": ("🛟 SUPORTE", 1, "Conta, apelo e outros assuntos"),
}


def normalizar_tipo_ticket(tipo):
    tipo = str(tipo or "").strip().lower()
    return "suporte" if tipo == "geral" else tipo


def protocolo_texto(row):
    numero = row["protocolo"] if "protocolo" in row.keys() else None
    return (f"PROTOCOLO Nº {int(numero):04d} · `{row['id']}`"
            if numero else f"`{row['id']}`")


def botoes_atendimento(codigo):
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "🙋 REIVINDICAR ATENDIMENTO",
         "custom_id": f"ticket_claim:{codigo}"},
        {"type": 2, "style": 4, "label": "🔒 FECHAR TICKET",
         "custom_id": f"ticket_close:{codigo}"},
    ]}]


def _log_ticket(texto):
    """Log completo so no canal de historico (admins superiores)."""
    try:
        _discord_rest(
            "POST", f"/channels/{TICKET_HISTORICO_CHANNEL_ID}/messages",
            {"content": texto[:1900], "allowed_mentions": {"parse": []}},
            "Log de ticket")
    except Exception:
        pass


def botoes_ticket():
    return [{"type": 1, "components": [
        {"type": 2, "style": estilo, "label": rotulo,
         "custom_id": f"ticket:{tipo}"}
        for tipo, (rotulo, estilo, _d) in TIPOS_TICKET.items()
        if tipo != "geral"]}]


def texto_painel_ticket():
    return ("🎫 **ABRIR TICKET — BLESS BRASIL**\n"
            "Toque na categoria certa. O atendimento é **privado**: só "
            "você e a equipe veem.\n"
            "🚨 **DENÚNCIA** — jogador/admin, com foto/print ou vídeo.\n"
            "💎 **DOAÇÃO** — Pix/diamantes não caiu, com comprovante.\n"
            "🎥 **INFLUENCIADOR** — parceria, código e divulgação.\n"
            "🛟 **SUPORTE** — conta/senha/nick, apelo de punição e "
            "outros assuntos.\n"
            "🐞 **BUG** — erro do jogo/APK, diga onde e o que fazia.\n"
            "⚠️ **Nunca passe sua senha** para ninguém, nem para quem diz "
            "ser admin. Um ticket por assunto; a IA tria a prioridade.")


def modal_ticket(tipo):
    rotulo = TIPOS_TICKET[tipo][0]
    return {"type": 9, "data": {
        "title": f"Abrir ticket — {rotulo}"[:45],
        "custom_id": f"ticket_modal:{tipo}",
        "components": [
            {"type": 1, "components": [{
                "type": 4, "custom_id": "nick",
                "label": "Nick exato na cidade", "style": 1,
                "required": True, "min_length": 3, "max_length": 24,
                "placeholder": "Nome_Sobrenome"}]},
            {"type": 1, "components": [{
                "type": 4, "custom_id": "descricao",
                "label": "Explique o problema (com provas, se tiver)",
                "style": 2, "required": True, "min_length": 10,
                "max_length": 1000,
                "placeholder": "O que aconteceu, onde, quando e quem estava"}]},
        ]}}


def _prioridade_ticket(tipo, descricao):
    texto = ia_discord._norm(descricao)
    urgentes = ("golpe", "roubou", "hack", "senha", "banido", "pix",
                "paguei", "ameaca", "dados pessoais", "travado")
    if any(p in texto for p in urgentes):
        return "ALTA"
    return "MEDIA" if tipo in ("denuncia", "bug") else "NORMAL"


def _discord_rest(metodo, caminho, corpo=None, motivo="Ticket Bless Brasil"):
    if not BOT_TOKEN:
        raise ValueError("sem DISCORD_BOT_TOKEN no Render")
    token = BOT_TOKEN if BOT_TOKEN.startswith("Bot ") else "Bot " + BOT_TOKEN
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}", data=dados, method=metodo)
    req.add_header("Authorization", token)
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    req.add_header("X-Audit-Log-Reason", urllib.request.quote(motivo[:120]))
    if dados:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def _overwrites_ticket(user_id):
    ver = 1024 | 2048 | 65536 | 32768 | 64  # ver, enviar, historico, anexar, reagir
    ow = [{"id": GUILD_ID, "type": 0, "allow": "0", "deny": "1024"}]
    if user_id:
        ow.append({"id": str(user_id), "type": 1,
                   "allow": str(ver), "deny": "0"})
    if OWNER_ID and str(OWNER_ID) != str(user_id):
        ow.append({"id": str(OWNER_ID), "type": 1,
                   "allow": str(ver | 8192 | 16384), "deny": "0"})
    return ow


def _ticket_por_codigo(codigo):
    with db() as con:
        return con.execute("SELECT * FROM tickets_players WHERE id=?",
                           (codigo,)).fetchone()


def _publicar_ticket_discord(codigo):
    """Publica canal/fila/log uma unica vez, sempre com o protocolo
    ja reservado no banco. Pode ser repetido apos falha/token ausente."""
    row = _ticket_por_codigo(codigo)
    if not row or not BOT_TOKEN:
        return row
    rotulo = TIPOS_TICKET[row["tipo"]][0]
    origem_txt = "🎮 ABERTO NO JOGO" if row["origem"] == "jogo" else "💬 ABERTO NO DISCORD"
    canal_id = row["canal_id"] or ""
    if not canal_id:
        try:
            nome_canal = re.sub(
                r"[^a-z0-9-]", "-",
                f"{row['tipo']}-{row['nick'].lower()}-{codigo[4:].lower()}")
            canal = _discord_rest("POST", f"/guilds/{GUILD_ID}/channels", {
                "name": nome_canal[:90], "type": 0,
                "parent_id": TICKET_CATEGORIA_ID,
                "topic": (f"{rotulo} {protocolo_texto(row)} | {row['nick']} | "
                          f"PRIORIDADE {row['prioridade']} | {origem_txt} | "
                          "PRIVADO: JOGADOR + PAULO")[:1024],
                "permission_overwrites": _overwrites_ticket(
                    row["discord_user_id"]),
            }, f"Ticket {codigo}")
            canal_id = str(canal.get("id", ""))
            if canal_id:
                with db() as con:
                    con.execute(
                        "UPDATE tickets_players SET canal_id=?,"
                        "discord_publicado_em=?,atualizado_em=? WHERE id=?",
                        (canal_id, int(time.time()), int(time.time()), codigo))
                mencao = (f"<@{row['discord_user_id']}> · "
                          if row["discord_user_id"] else "")
                _discord_rest("POST", f"/channels/{canal_id}/messages", {
                    "content": (
                        f"🎫 **{rotulo} — {protocolo_texto(row)}** · "
                        f"PRIORIDADE **{row['prioridade']}** · {origem_txt}\n"
                        f"{mencao}personagem **{row['nick']}**\n\n"
                        f"❓ **PERGUNTA/RELATO DO JOGADOR:**\n"
                        f"{row['descricao'][:1500]}\n"
                        + (f"\n📍 **CONTEXTO DO JOGO:** {row['contexto'][:500]}\n"
                           if row["contexto"] else "")
                        + "\n🤖 IA: ticket registrado e triado. **Admin: toque "
                        "em REIVINDICAR para assumir o atendimento.** "
                        + ("Jogador: acompanhe pelo mesmo protocolo no jogo "
                           "com `/meuticket` e responda aqui se tiver Discord."
                           if row["origem"] == "jogo" else
                           "Jogador: responda aqui e mande foto/print se tiver.")),
                    "components": botoes_atendimento(codigo),
                    "allowed_mentions": (
                        {"users": [str(row["discord_user_id"])]}
                        if row["discord_user_id"] else {"parse": []}),
                }, f"Ticket {codigo}")
        except Exception:
            canal_id = canal_id or ""
    row = _ticket_por_codigo(codigo)
    if not row["log_publicado_em"]:
        try:
            _discord_rest(
                "POST", f"/channels/{TICKET_HISTORICO_CHANNEL_ID}/messages",
                {"content": (
                    f"🎫 **LOG TICKET — {protocolo_texto(row)}**\n"
                    f"{rotulo} · PRIORIDADE **{row['prioridade']}** · "
                    f"**{row['nick']}** · {origem_txt}"
                    + (f" (<@{row['discord_user_id']}>)"
                       if row["discord_user_id"] else "")
                    + f"\n❓ PERGUNTA/RELATO: {row['descricao'][:900]}"
                    + (f"\n📍 CONTEXTO: {row['contexto'][:400]}"
                       if row["contexto"] else ""))[:1900],
                 "allowed_mentions": {"parse": []}},
                "Log de ticket")
            with db() as con:
                con.execute("UPDATE tickets_players SET log_publicado_em=? "
                            "WHERE id=?", (int(time.time()), codigo))
        except Exception:
            pass
    row = _ticket_por_codigo(codigo)
    if not row["fila_publicada_em"]:
        try:
            _discord_rest("POST", f"/channels/{TICKET_LOG_CHANNEL_ID}/messages", {
                "content": (f"🎫 **NOVO TICKET — {protocolo_texto(row)}** — "
                            f"{rotulo} · PRIORIDADE **{row['prioridade']}** · "
                            f"**{row['nick']}** · {origem_txt}"
                            + (f" (<@{row['discord_user_id']}>)"
                               if row["discord_user_id"] else "")
                            + (f" · <#{canal_id}>" if canal_id else
                               " · sem canal privado (falta token/permissao)")),
                "components": botoes_atendimento(codigo),
                "allowed_mentions": {"parse": []},
            }, f"Ticket {codigo}")
            with db() as con:
                con.execute("UPDATE tickets_players SET fila_publicada_em=? "
                            "WHERE id=?", (int(time.time()), codigo))
        except Exception:
            pass
    return _ticket_por_codigo(codigo)


def criar_ticket(tipo, nick, descricao, user=None, origem="discord",
                 origem_id=None, contexto="", origem_guild_id=None,
                 organizacao_id=None):
    tipo = normalizar_tipo_ticket(tipo)
    if tipo not in TIPOS_TICKET:
        raise ValueError("categoria de ticket invalida")
    if origem == "discord" and not bot_manutencao.sistema_ativo(
            "tickets"):
        raise ValueError("Tickets desativados pela manutencao "
                         "da cidade.")
    if origem not in ("discord", "jogo"):
        raise ValueError("origem de ticket invalida")
    user = user or {}
    nick = str(nick or "").strip()
    descricao = " ".join(str(descricao or "").split())
    contexto = " ".join(str(contexto or "").split())[:500]
    origem_id = str(origem_id or "").strip().upper() or None
    if origem == "jogo" and not re.fullmatch(r"JOGO-[A-Z0-9-]{8,48}",
                                             origem_id or ""):
        raise ValueError("identificador do ticket do jogo invalido")
    if not NICK_OK.match(nick):
        raise ValueError("NICK INVÁLIDO. USE O PERSONAGEM EXATO Nome_Sobrenome.")
    if len(descricao) < 10:
        raise ValueError("EXPLIQUE MELHOR: MÍNIMO DE 10 LETRAS.")
    prioridade = _prioridade_ticket(tipo, descricao)
    agora = int(time.time())
    # Reserva atomica: protocolo e codigo nascem uma vez. Reimportar a
    # mesma fila do jogo devolve exatamente o mesmo ticket/protocolo.
    con = db()
    try:
        con.execute("BEGIN IMMEDIATE")
        if origem_id:
            existente = con.execute(
                "SELECT * FROM tickets_players WHERE origem_id=?",
                (origem_id,)).fetchone()
            if existente:
                con.commit()
                row = _publicar_ticket_discord(existente["id"])
                return row["id"], row["prioridade"], row["canal_id"] or ""
        if origem == "jogo":
            aberto = con.execute(
                "SELECT id,protocolo FROM tickets_players "
                "WHERE lower(nick)=lower(?) AND tipo=? "
                "AND status IN ('ABERTO','EM_ATENDIMENTO')",
                (nick, tipo)).fetchone()
        else:
            aberto = con.execute(
                "SELECT id,protocolo FROM tickets_players "
                "WHERE discord_user_id=? AND tipo=? "
                "AND status IN ('ABERTO','EM_ATENDIMENTO')",
                (str(user.get("id")), tipo)).fetchone()
        if aberto:
            raise ValueError(
                f"VOCÊ JÁ TEM UM TICKET ABERTO NESSA CATEGORIA: "
                f"PROTOCOLO Nº {int(aberto['protocolo'] or 0):04d} · "
                f"`{aberto['id']}`. AGUARDE A EQUIPE.")
        while True:
            codigo = "TKT-" + "".join(secrets.choice(
                "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
            if not con.execute("SELECT 1 FROM tickets_players WHERE id=?",
                               (codigo,)).fetchone():
                break
        protocolo = con.execute(
            "SELECT COALESCE(MAX(protocolo),0)+1 AS n FROM tickets_players"
        ).fetchone()["n"]
        con.execute(
            "INSERT INTO tickets_players(id,tipo,nick,descricao,prioridade,"
            "discord_user_id,discord_username,canal_id,status,criado_em,"
            "protocolo,origem,origem_id,contexto,atualizado_em,"
            "origem_guild_id,organizacao_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (codigo, tipo, nick, descricao[:1000], prioridade,
             str(user.get("id") or ""), str(user.get("username", "")), "",
             "ABERTO", agora, protocolo, origem, origem_id, contexto, agora,
             str(origem_guild_id or GUILD_ID), organizacao_id))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    auditar(f"{origem}:{user.get('id') or nick}", "ticket_criado",
            f"{codigo} protocolo={protocolo} {tipo} {nick} {prioridade} "
            f"origem={origem} origem_id={origem_id or '-'}")
    row = _publicar_ticket_discord(codigo)
    return codigo, prioridade, (row["canal_id"] or "") if row else ""

def texto_tickets_abertos(limite=15):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM tickets_players WHERE status IN "
            "('ABERTO','EM_ATENDIMENTO') "
            "ORDER BY CASE prioridade WHEN 'ALTA' THEN 0 WHEN 'MEDIA' "
            "THEN 1 ELSE 2 END, criado_em LIMIT ?", (limite,)).fetchall()
    if not rows:
        return "🎫 NENHUM TICKET ABERTO."
    linhas = ["**🎫 TICKETS ABERTOS** (ALTA primeiro)"]
    for r in rows:
        linhas.append(
            f"• {protocolo_texto(r)} {TIPOS_TICKET[r['tipo']][0]} · "
            f"{'🎮 JOGO' if r['origem'] == 'jogo' else '💬 DISCORD'} · "
            f"**{r['prioridade']}** · {r['nick']} — "
            f"{r['descricao'][:60]}"
            + (f" · 🙋 <@{r['reivindicado_por']}>" if r["reivindicado_por"]
               else " · ⏳ sem admin")
            + (f" · <#{r['canal_id']}>" if r["canal_id"] else ""))
    linhas.append("FECHAR: `/ticket-fechar codigo:TKT-XXXXXXXX`")
    return "\n".join(linhas)[:1900]


def fechar_ticket(codigo, ator):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("TICKET NÃO ENCONTRADO.")
        if row["status"] == "FECHADO":
            return row, "JÁ ESTAVA FECHADO."
        con.execute(
            "UPDATE tickets_players SET status='FECHADO', fechado_por=?, "
            "fechado_em=?, atualizado_em=? WHERE id=?",
            (str(ator), int(time.time()), int(time.time()), codigo))
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
    if row["canal_id"] and BOT_TOKEN:
        try:
            corpo = {"permission_overwrites": [
                o for o in _overwrites_ticket(row["discord_user_id"])
                if o["type"] == 0]}
            if TICKET_ARQUIVO_CATEGORIA_ID:
                corpo["parent_id"] = TICKET_ARQUIVO_CATEGORIA_ID
            _discord_rest("PATCH", f"/channels/{row['canal_id']}", corpo,
                          f"Fechar ticket {codigo}")
            _discord_rest("POST", f"/channels/{row['canal_id']}/messages", {
                "content": (f"🔒 **TICKET `{codigo}` FECHADO** pela equipe. "
                            "Histórico preservado no arquivo. Precisando, "
                            "abra um novo ticket. Avalie o atendimento:"),
                "components": botoes_avaliacao(codigo),
                "allowed_mentions": {"parse": []},
            }, f"Fechar ticket {codigo}")
        except Exception:
            pass
    auditar(ator, "ticket_fechado", codigo)
    _log_ticket(
        f"🔒 **LOG TICKET FECHADO — {protocolo_texto(row)}**\n"
        f"{TIPOS_TICKET[row['tipo']][0]} · **{row['nick']}** · "
        f"atendido por "
        f"{'<@' + str(row['reivindicado_por']) + '>' if row['reivindicado_por'] else '—'}"
        f" · fechado por {ator}\n❓ PERGUNTA/RELATO: "
        f"{row['descricao'][:600]}"
        + (f"\n💬 PERGUNTAS E RESPOSTAS:\n{row['perguntas'][:900]}"
           if row["perguntas"] else ""))
    sincronizar_ticket_jogo(codigo)
    return row, "FECHADO E ARQUIVADO (histórico preservado)."


def botoes_avaliacao(codigo):
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": f"{n} ⭐",
         "custom_id": f"ticket_rate:{codigo}:{n}"} for n in range(1, 6)]}]


def avaliar_ticket(codigo, nota, avaliador_id, comentario=""):
    codigo = str(codigo or "").strip().upper()
    try:
        nota = int(nota)
    except (TypeError, ValueError):
        raise ValueError("NOTA INVALIDA: USE 1 A 5.")
    if nota < 1 or nota > 5:
        raise ValueError("NOTA INVALIDA: USE 1 A 5.")
    with db() as con:
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("TICKET NÃO ENCONTRADO.")
        if row["discord_user_id"] and str(row["discord_user_id"]) != str(avaliador_id):
            raise ValueError("SO O DONO DO TICKET PODE AVALIAR.")
        cur = con.execute(
            "UPDATE tickets_players SET avaliacao_nota=?, "
            "avaliacao_comentario=?, avaliacao_em=?, avaliacao_por=? "
            "WHERE id=? AND avaliacao_nota IS NULL",
            (nota, str(comentario or "")[:300], int(time.time()),
             str(avaliador_id), codigo))
        if not cur.rowcount:
            raise ValueError("TICKET JA AVALIADO.")
        return con.execute("SELECT * FROM tickets_players WHERE id=?",
                           (codigo,)).fetchone()


def avaliacoes_staff():
    with db() as con:
        rows = con.execute(
            "SELECT COALESCE(reivindicado_por, fechado_por) staff, "
            "COUNT(*) qtd, AVG(avaliacao_nota) media "
            "FROM tickets_players WHERE avaliacao_nota IS NOT NULL "
            "GROUP BY staff").fetchall()
    return [{"staff": r["staff"], "qtd": r["qtd"],
             "media": round(r["media"], 2) if r["media"] else None}
            for r in rows]



def reivindicar_ticket(codigo, admin_user):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("TICKET NÃO ENCONTRADO.")
        if row["status"] == "FECHADO":
            raise ValueError("TICKET JÁ FECHADO.")
        if row["reivindicado_por"] and \
                str(row["reivindicado_por"]) != str(admin_user.get("id")):
            raise ValueError(
                f"JÁ REIVINDICADO POR <@{row['reivindicado_por']}>.")
        con.execute(
            "UPDATE tickets_players SET status='EM_ATENDIMENTO', "
            "reivindicado_por=?, reivindicado_em=?, atualizado_em=? "
            "WHERE id=?",
            (str(admin_user.get("id")), int(time.time()),
             int(time.time()), codigo))
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
    auditar(f"discord:{admin_user.get('id')}", "ticket_reivindicado", codigo)
    if row["canal_id"]:
        try:
            _discord_rest("POST", f"/channels/{row['canal_id']}/messages", {
                "content": (f"🙋 **ATENDIMENTO REIVINDICADO** — "
                            f"{protocolo_texto(row)}\n"
                            + (f"<@{row['discord_user_id']}>, "
                             if row["discord_user_id"] else
                             f"**{row['nick']}** (ticket aberto no jogo), ")
                            + f"o admin <@{admin_user.get('id')}> assumiu "
                            "seu ticket e vai te responder aqui."),
                "allowed_mentions": {"users": [
                    u for u in (str(row["discord_user_id"] or ""),
                                str(admin_user.get("id"))) if u]},
            }, f"Reivindicar {codigo}")
        except Exception:
            pass
    _log_ticket(f"🙋 **LOG TICKET REIVINDICADO — {protocolo_texto(row)}** "
                f"por <@{admin_user.get('id')}> · {row['nick']}")
    sincronizar_ticket_jogo(codigo)
    return row


def perguntar_ticket(codigo, pergunta, admin_user):
    """Admin pergunta no canal do ticket; pergunta e resposta ficam no log."""
    codigo = str(codigo or "").strip().upper()
    pergunta = str(pergunta or "").strip()
    if len(pergunta) < 3:
        raise ValueError("ESCREVA A PERGUNTA.")
    with db() as con:
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("TICKET NÃO ENCONTRADO.")
        if row["status"] == "FECHADO":
            raise ValueError("TICKET JÁ FECHADO.")
        registro = (f"❓ ADMIN <@{admin_user.get('id')}>: {pergunta[:500]}")
        con.execute(
            "UPDATE tickets_players SET perguntas=COALESCE(perguntas,'') "
            "|| ?, atualizado_em=? WHERE id=?",
            (registro + "\n", int(time.time()), codigo))
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (codigo,)).fetchone()
    if row["canal_id"] and BOT_TOKEN:
        _discord_rest("POST", f"/channels/{row['canal_id']}/messages", {
            "content": (f"❓ **PERGUNTA DO ADMIN** — "
                        f"{protocolo_texto(row)}\n"
                        + (f"<@{row['discord_user_id']}>, "
                         if row["discord_user_id"] else
                         f"**{row['nick']}** (ticket aberto no jogo), ")
                        + f"{pergunta[:900]}\nResponda aqui neste canal "
                        "ou pelo jogo com o mesmo protocolo."),
            "allowed_mentions": (
                {"users": [str(row["discord_user_id"])]}
                if row["discord_user_id"] else {"parse": []}),
        }, f"Pergunta {codigo}")
    _log_ticket(f"❓ **LOG PERGUNTA — {protocolo_texto(row)}**\n{registro}")
    sincronizar_ticket_jogo(codigo)
    return row


def registrar_resposta_ticket(canal_id, user, conteudo):
    """Resposta do jogador no canal do ticket entra no log (superiores)."""
    with db() as con:
        row = con.execute(
            "SELECT * FROM tickets_players WHERE canal_id=? AND "
            "status IN ('ABERTO','EM_ATENDIMENTO')", (str(canal_id),)
        ).fetchone()
        if not row or str(row["discord_user_id"]) != str(user.get("id")):
            return None
        registro = f"💬 JOGADOR {row['nick']}: {str(conteudo)[:500]}"
        con.execute(
            "UPDATE tickets_players SET perguntas=COALESCE(perguntas,'') "
            "|| ?, atualizado_em=? WHERE id=?",
            (registro + "\n", int(time.time()), row["id"]))
    _log_ticket(f"💬 **LOG RESPOSTA — {protocolo_texto(row)}**\n{registro}")
    return row



# ---------------- Sincronizacao jogo <-> Discord ----------------
# Gamemode grava scriptfiles/TicketsJogo/fila.ini (Total + ticket_N=
# origem_id) e pendentes/<origem_id>.ini. Backend importa uma vez por
# origem_id, reserva o MESMO protocolo/codigo do Discord e devolve
# confirmacoes/<origem_id>.ini + status/<codigo>.ini para o jogo.
TICKETS_JOGO_INTERVALO_SEG = int(os.environ.get(
    "TICKETS_JOGO_INTERVALO_SEG", "30"))


def _ini_seguro(valor):
    return " ".join(str(valor or "").split())[:900]


def _ini_ticket_jogo(row):
    perguntas = _ini_seguro((row["perguntas"] or "").replace("\n", " | "))
    return (
        f"OrigemId={row['origem_id'] or ''}\r\n"
        f"Protocolo={int(row['protocolo'] or 0)}\r\n"
        f"Codigo={row['id']}\r\n"
        f"Tipo={row['tipo']}\r\n"
        f"Nick={row['nick']}\r\n"
        f"Prioridade={row['prioridade']}\r\n"
        f"Status={row['status']}\r\n"
        f"CanalDiscord={row['canal_id'] or ''}\r\n"
        f"ReivindicadoPor={row['reivindicado_por'] or ''}\r\n"
        f"PerguntasRespostas={perguntas}\r\n"
        f"CriadoEm={int(row['criado_em'] or 0)}\r\n"
        f"AtualizadoEm={int(row['atualizado_em'] or row['criado_em'] or 0)}\r\n"
        f"SincronizadoEm={int(time.time())}\r\n")


def sincronizar_ticket_jogo(codigo, escritor=None):
    """Escreve confirmacao/status no servidor. Sem OptikLink, fica
    pendente no banco e o agendador tenta de novo (sem duplicar)."""
    row = _ticket_por_codigo(str(codigo or "").strip().upper())
    if not row or row["origem"] != "jogo" or not row["origem_id"]:
        return False
    escritor = escritor or painel.optik_write
    if escritor is painel.optik_write and not painel.OPT_KEY:
        return False
    conteudo = _ini_ticket_jogo(row).encode()
    escritor(f"/scriptfiles/TicketsJogo/confirmacoes/{row['origem_id']}.ini",
             conteudo)
    escritor(f"/scriptfiles/TicketsJogo/status/{row['id']}.ini", conteudo)
    with db() as con:
        con.execute("UPDATE tickets_players SET sincronizado_jogo_em=? "
                    "WHERE id=?", (int(time.time()), row["id"]))
    return True


def importar_ticket_jogo(dados):
    tipo = str(dados.get("Tipo", "")).strip().lower()
    nick = str(dados.get("Nick", "")).strip()
    descricao = str(dados.get("Descricao", "")).strip()
    origem_id = str(dados.get("OrigemId", "")).strip().upper()
    contexto = _ini_seguro(
        f"level={dados.get('Level','?')} org={dados.get('Org','-')} "
        f"pos={dados.get('Posicao','-')} interior={dados.get('Interior','0')} "
        f"mundo={dados.get('Mundo','0')} veiculo={dados.get('Veiculo','-')} "
        f"hora_jogo={dados.get('Hora','-')}")
    codigo, prioridade, canal = criar_ticket(
        tipo, nick, descricao, {}, origem="jogo", origem_id=origem_id,
        contexto=contexto)
    sincronizar_ticket_jogo(codigo)
    row = _ticket_por_codigo(codigo)
    return {"codigo": codigo, "protocolo": int(row["protocolo"] or 0),
            "prioridade": prioridade, "canal_id": canal,
            "status": row["status"]}



def registrar_resposta_ticket_jogo(origem_id, texto):
    """Resposta digitada no jogo entra no mesmo ticket/protocolo."""
    origem_id = str(origem_id or "").strip().upper()
    texto = " ".join(str(texto or "").split())[:500]
    if len(texto) < 2:
        raise ValueError("resposta curta demais")
    with db() as con:
        row = con.execute(
            "SELECT * FROM tickets_players WHERE origem_id=?",
            (origem_id,)).fetchone()
        if not row:
            raise ValueError("ticket do jogo ainda nao sincronizado")
        if row["status"] == "FECHADO":
            raise ValueError("ticket ja fechado")
        registro = f"🎮💬 JOGADOR NO JOGO {row['nick']}: {texto}"
        if registro in (row["perguntas"] or ""):
            return row
        con.execute(
            "UPDATE tickets_players SET perguntas=COALESCE(perguntas,'') "
            "|| ?, atualizado_em=? WHERE id=?",
            (registro + "\n", int(time.time()), row["id"]))
        row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                          (row["id"],)).fetchone()
    if row["canal_id"] and BOT_TOKEN:
        try:
            _discord_rest("POST", f"/channels/{row['canal_id']}/messages", {
                "content": (f"🎮💬 **RESPOSTA DO JOGO — "
                            f"{protocolo_texto(row)}**\n"
                            f"**{row['nick']}:** {texto}"),
                "allowed_mentions": {"parse": []},
            }, f"Resposta jogo {row['id']}")
        except Exception:
            pass
    _log_ticket(f"🎮💬 **LOG RESPOSTA DO JOGO — {protocolo_texto(row)}**\n"
                f"{registro}")
    sincronizar_ticket_jogo(row["id"])
    return row


def processar_fila_tickets_jogo(baixar=None, escritor=None):
    """Importa fila do jogo e republica pendencias dos dois lados."""
    baixar = baixar or painel.optik_download
    if baixar is painel.optik_download and not painel.OPT_KEY:
        return {"importados": [], "erros": ["sem_optiklink"],
                "sincronizados": 0}
    importados, erros = [], []
    try:
        fila = painel.parse_ini(baixar(
            "/scriptfiles/TicketsJogo/fila.ini").decode("utf-8", "replace"))
    except Exception as exc:
        fila = {}
        erros.append(f"fila:{type(exc).__name__}")
    total = 0
    try:
        total = max(0, min(int(fila.get("Total", 0)), 500))
    except (TypeError, ValueError):
        total = 0
    for i in range(1, total + 1):
        origem_id = str(fila.get(f"ticket_{i}", "")).strip().upper()
        if not re.fullmatch(r"JOGO-[A-Z0-9-]{8,48}", origem_id):
            continue
        with db() as con:
            ja = con.execute(
                "SELECT id FROM tickets_players WHERE origem_id=?",
                (origem_id,)).fetchone()
        if ja:
            continue
        try:
            dados = painel.parse_ini(baixar(
                f"/scriptfiles/TicketsJogo/pendentes/{origem_id}.ini"
            ).decode("utf-8", "replace"))
            dados.setdefault("OrigemId", origem_id)
            importados.append(importar_ticket_jogo(dados))
        except Exception as exc:
            erros.append(f"{origem_id}:{type(exc).__name__}:{exc}"[:180])
    try:
        fila_resp = painel.parse_ini(baixar(
            "/scriptfiles/TicketsJogo/fila_respostas.ini"
        ).decode("utf-8", "replace"))
    except Exception:
        fila_resp = {}
    try:
        total_resp = max(0, min(int(fila_resp.get("Total", 0)), 500))
    except (TypeError, ValueError):
        total_resp = 0
    for i in range(1, total_resp + 1):
        bruto = str(fila_resp.get(f"resposta_{i}", ""))
        if "|" not in bruto:
            continue
        origem_id, texto = bruto.split("|", 1)
        try:
            registrar_resposta_ticket_jogo(origem_id, texto)
        except Exception as exc:
            erros.append(f"resposta:{origem_id}:{type(exc).__name__}")
    # Discord sem token/permissao na criacao: tenta publicar de novo.
    with db() as con:
        pendentes_discord = [r["id"] for r in con.execute(
            "SELECT id FROM tickets_players WHERE status IN "
            "('ABERTO','EM_ATENDIMENTO') AND (canal_id IS NULL OR "
            "canal_id='' OR log_publicado_em IS NULL OR "
            "fila_publicada_em IS NULL) ORDER BY protocolo LIMIT 20")]
        pendentes_jogo = [r["id"] for r in con.execute(
            "SELECT id FROM tickets_players WHERE origem='jogo' AND "
            "(sincronizado_jogo_em IS NULL OR sincronizado_jogo_em < "
            "COALESCE(atualizado_em, criado_em)) ORDER BY protocolo "
            "LIMIT 50")]
    for codigo in pendentes_discord:
        try:
            _publicar_ticket_discord(codigo)
        except Exception as exc:
            erros.append(f"discord:{codigo}:{type(exc).__name__}")
    sincronizados = 0
    for codigo in pendentes_jogo:
        try:
            if sincronizar_ticket_jogo(codigo, escritor=escritor):
                sincronizados += 1
        except Exception as exc:
            erros.append(f"jogo:{codigo}:{type(exc).__name__}")
    return {"importados": importados, "erros": erros,
            "sincronizados": sincronizados}


_SINC_TICKETS_INICIADO = False


def iniciar_sincronizacao_tickets_jogo():
    global _SINC_TICKETS_INICIADO
    if _SINC_TICKETS_INICIADO:
        return False
    _SINC_TICKETS_INICIADO = True

    def loop():
        while True:
            try:
                resultado = processar_fila_tickets_jogo()
                if resultado["importados"] or resultado["sincronizados"]:
                    print("[tickets-jogo] importados="
                          f"{len(resultado['importados'])} sincronizados="
                          f"{resultado['sincronizados']}", flush=True)
            except Exception as exc:
                print(f"[tickets-jogo] erro {type(exc).__name__}", flush=True)
            time.sleep(max(10, TICKETS_JOGO_INTERVALO_SEG))

    threading.Thread(target=loop, daemon=True).start()
    return True


ia_discord.AO_MENSAGEM_TICKET = registrar_resposta_ticket


# ---------------- Rede de Discords das organizacoes ----------------
# Um unico bot/IA/backend atende o Discord geral e os Discords de cada
# organizacao/faccao. O Discord so deixa o bot CRIAR servidor enquanto
# ele estiver em menos de 10 guilds e o servidor nasce do bot; por isso
# /rede-criar cria quando possivel e, no limite, /rede-convite +
# /rede-vincular liga um servidor criado pelo fundador/lider com o
# mesmo bot. Nada e apagado: configurar e idempotente.
REDE_PERM_BASICA = 1024 | 2048 | 65536 | 32768 | 64 | (1 << 20) | (1 << 21)
REDE_PERM_MOD = REDE_PERM_BASICA | 8192 | 16384 | 2 | (1 << 22) | (1 << 24) | (1 << 40)
REDE_PERM_ADMIN = 8
REDE_BOT_PERMISSIONS = (8 | 16 | 32 | 1 | 8192 | 131072 | 268435456
                        | (1 << 40))


def _rede_norm(nome):
    return ia_discord._norm(nome).replace(" ", "")


def rede_convite_bot():
    return ("https://discord.com/oauth2/authorize?client_id=" + APP_ID +
            "&scope=bot%20applications.commands&permissions=" +
            str(REDE_BOT_PERMISSIONS))


def rede_por_guild(guild_id):
    if not guild_id or str(guild_id) == GUILD_ID:
        return None
    try:
        with db() as con:
            row = con.execute(
                "SELECT * FROM rede_orgs WHERE guild_id=? AND status='ATIVO'",
                (str(guild_id),)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    item = dict(row)
    for campo in ("canais", "cargos"):
        try:
            item[campo] = json.loads(item.get(campo) or "{}")
        except Exception:
            item[campo] = {}
    return item


def rede_registro(org_id):
    with db() as con:
        row = con.execute("SELECT * FROM rede_orgs WHERE organizacao_id=?",
                          (org_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    for campo in ("canais", "cargos"):
        try:
            item[campo] = json.loads(item.get(campo) or "{}")
        except Exception:
            item[campo] = {}
    return item


def _rede_salvar(org_id, guild_id, guild_nome, invite_url, canais, cargos,
                 ator):
    with db() as con:
        con.execute(
            "INSERT INTO rede_orgs(organizacao_id,guild_id,guild_nome,"
            "invite_url,canais,cargos,status,criado_por,atualizado_em) "
            "VALUES(?,?,?,?,?,?,'ATIVO',?,?) "
            "ON CONFLICT(organizacao_id) DO UPDATE SET guild_id=excluded.guild_id,"
            "guild_nome=excluded.guild_nome,invite_url=excluded.invite_url,"
            "canais=excluded.canais,cargos=excluded.cargos,status='ATIVO',"
            "atualizado_em=excluded.atualizado_em",
            (org_id, str(guild_id), guild_nome, invite_url,
             json.dumps(canais), json.dumps(cargos), ator, int(time.time())))


def _rede_garantir_cargo(guild_id, roles, nome, cor, permissoes):
    achado = next((r for r in roles
                   if _rede_norm(r.get("name")) == _rede_norm(nome)), None)
    if achado:
        return achado
    try:
        novo = _discord_rest("POST", f"/guilds/{guild_id}/roles", {
            "name": nome, "color": cor, "hoist": True, "mentionable": True,
            "permissions": str(permissoes)}, "Rede Bless Brasil: cargo")
    except Exception:
        # Sem poder conceder Administrator etc.: cria basico e a equipe
        # ajusta a hierarquia; nunca derruba a configuracao inteira.
        novo = _discord_rest("POST", f"/guilds/{guild_id}/roles", {
            "name": nome, "color": cor, "hoist": True, "mentionable": True,
            "permissions": str(REDE_PERM_BASICA)}, "Rede Bless Brasil: cargo")
    roles.append(novo)
    return novo


def _rede_overwrites(guild_id, cargos, modo):
    ver = 1024 | 65536
    enviar = ver | 2048 | 32768 | 64
    if modo == "aberto":
        return []
    ow = [{"id": str(guild_id), "type": 0, "allow": "0", "deny": "1024"}]
    if modo == "readonly":
        ow[0] = {"id": str(guild_id), "type": 0, "allow": str(ver),
                 "deny": "2048"}
        nomes = ("fundador", "administrador", "moderador", "lider")
    elif modo == "membros":
        nomes = ("fundador", "administrador", "moderador", "lider",
                 "sublider", "membro")
    elif modo == "equipe":
        nomes = ("fundador", "administrador", "moderador", "lider")
    else:  # superiores
        nomes = ("fundador", "administrador", "moderador")
    for nome in nomes:
        if cargos.get(nome):
            ow.append({"id": str(cargos[nome]), "type": 0,
                       "allow": str(enviar | 8192 | 16384), "deny": "0"})
    return ow


def _rede_garantir_canal(guild_id, channels, nome, tipo, parent_id,
                         cargos, modo, topico=""):
    achado = next((c for c in channels if c.get("type") == tipo
                   and _rede_norm(c.get("name")) == _rede_norm(nome)), None)
    corpo = {"name": nome, "type": tipo,
             "permission_overwrites": _rede_overwrites(guild_id, cargos, modo)}
    if parent_id:
        corpo["parent_id"] = str(parent_id)
    if topico and tipo == 0:
        corpo["topic"] = topico[:1024]
    if achado:
        try:
            atualizado = _discord_rest(
                "PATCH", f"/channels/{achado['id']}",
                {k: v for k, v in corpo.items() if k != "type"},
                "Rede Bless Brasil: configurar canal")
            achado.update(atualizado)
        except Exception:
            pass
        return achado
    novo = _discord_rest("POST", f"/guilds/{guild_id}/channels", corpo,
                         "Rede Bless Brasil: canal")
    channels.append(novo)
    return novo


def _rede_comandos_guild(guild_id):
    def cmd(nome, desc, opcoes=None, admin=False):
        item = {"name": nome, "description": desc[:100], "type": 1,
                "dm_permission": False}
        if admin:
            item["default_member_permissions"] = "32"
        if opcoes:
            item["options"] = opcoes
        return item

    def opt(nome, desc, tipo=3, obrig=True, escolhas=None):
        item = {"name": nome, "description": desc[:100], "type": tipo,
                "required": obrig}
        if escolhas:
            item["choices"] = [{"name": n, "value": v} for n, v in escolhas]
        return item

    orgs = [(re.sub(r"^[^\w]+", "", nome).strip(), org_id)
            for org_id, (nome, _t) in ORGANIZACOES_LIDER.items()]
    comandos = [
        cmd("ticket", "Abrir ticket denuncia/bug/geral com protocolo"),
        cmd("meu-ticket", "Ver status do seu ticket",
            [opt("codigo", "Codigo TKT-XXXXXXXX")]),
        cmd("tickets", "Fila de tickets da equipe", admin=True),
        cmd("ticket-reivindicar", "Admin reivindica o ticket",
            [opt("codigo", "Codigo TKT-XXXXXXXX")], admin=True),
        cmd("ticket-perguntar", "Perguntar ao jogador no ticket",
            [opt("codigo", "Codigo TKT-XXXXXXXX"),
             opt("pergunta", "Pergunta para o jogador")], admin=True),
        cmd("ticket-fechar", "Fechar ticket com protocolo",
            [opt("codigo", "Codigo TKT-XXXXXXXX")], admin=True),
        cmd("cadastro", "Cadastrar personagem, leis RP e cargo da org",
            [opt("nick", "Nick exato Nome_Sobrenome"),
             opt("organizacao", "Organizacao ou faccao", escolhas=orgs),
             opt("leis_rp", "Li e aceito as leis RP da cidade", tipo=5)]),
        cmd("apelar", "Apelar de punicao da IA",
            [opt("codigo", "Codigo IA-XXXXXX"), opt("motivo", "Motivo")]),
        cmd("ia-status", "Status da IA moderadora", admin=True),
        cmd("ia-punicoes", "Punicoes e apelos da IA", admin=True),
        cmd("rede-status", "Rede de Discords das organizacoes"),
        cmd("rede-sincronizar", "Sincronizar cargos/anuncios/tickets",
            [opt("organizacao", "Organizacao ou faccao", escolhas=orgs)],
            admin=True),
        cmd("loja", "Catalogo da loja Pix do Discord geral"),
        cmd("recrutamento-org", "IA da org: status do recrutamento"),
        cmd("formulario-lider", "Formulario de lider desta organizacao"),
        cmd("tocar", "🎵 Tocar radio legal na sala SPOTIFY",
            [opt("estacao", "Estacao de radio", obrig=False,
                 escolhas=[(e["name"], e["value"])
                           for e in musica_discord.ESCOLHAS_ESTACAO]),
             opt("link", "Link direto de radio/audio", obrig=False)]),
        cmd("fila", "🎵 Fila das salas SPOTIFY"),
        cmd("agora", "🎵 O que esta tocando"),
        cmd("pular", "⏭️ Pular para a proxima"),
        cmd("pausar", "⏸️ Pausar a musica"),
        cmd("continuar", "▶️ Continuar a musica"),
        cmd("parar-musica", "⏹️ Parar e limpar a fila"),
        cmd("volume", "🔊 Volume 0 a 100",
            [opt("volume", "Volume", tipo=4)]),
        cmd("sair-spotify", "⏹️ Bot sai da sala SPOTIFY"),
    ]
    return _discord_rest(
        "PUT", f"/applications/{APP_ID}/guilds/{guild_id}/commands",
        comandos, "Rede Bless Brasil: comandos")


def rede_configurar(org_id, guild_id, ator):
    if org_id not in ORGANIZACOES_LIDER:
        raise ValueError("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
    if not BOT_TOKEN:
        raise ValueError("FALTA DISCORD_BOT_TOKEN NO RENDER PARA CONFIGURAR A REDE.")
    nome_org, tipo_org = ORGANIZACOES_LIDER[org_id]
    cor = TEMAS_RECRUTAMENTO.get(org_id, (0x5865F2, "", ""))[0]
    guild = _discord_rest("GET", f"/guilds/{guild_id}", None,
                          "Rede Bless Brasil: conferir servidor")
    roles = _discord_rest("GET", f"/guilds/{guild_id}/roles", None,
                          "Rede Bless Brasil: cargos")
    channels = _discord_rest("GET", f"/guilds/{guild_id}/channels", None,
                             "Rede Bless Brasil: canais")
    cargos = {}
    for chave, nome, cor_cargo, perms in (
            ("fundador", "👑 FUNDADOR", 0xFFD700, REDE_PERM_ADMIN),
            ("administrador", "🛡️ ADMINISTRADOR", 0xE53935, REDE_PERM_ADMIN),
            ("moderador", "🔨 MODERADOR", 0xFB8C00, REDE_PERM_MOD),
            ("lider", "👑 LÍDER", cor, REDE_PERM_MOD),
            ("sublider", "⭐ SUBLÍDER", cor, REDE_PERM_BASICA),
            ("membro", nome_org, cor, REDE_PERM_BASICA),
            ("jogador", "🎮 JOGADOR", 0x43A047, REDE_PERM_BASICA)):
        cargos[chave] = str(_rede_garantir_cargo(
            guild_id, roles, nome, cor_cargo, perms)["id"])
    canais = {}
    estrutura = [
        ("📌 COMECE AQUI", [
            ("boas-vindas", "👋・𝗕𝗢𝗔𝗦-𝗩𝗜𝗡𝗗𝗔𝗦", 0, "readonly"),
            ("anuncios", "📢・𝗔𝗡𝗨́𝗡𝗖𝗜𝗢𝗦", 0, "readonly"),
            ("regras", "📜・𝗥𝗘𝗚𝗥𝗔𝗦", 0, "readonly")]),
        ("💬 COMUNIDADE", [
            ("chat", "💬・𝗖𝗛𝗔𝗧-𝗗𝗔-𝗢𝗥𝗚", 0, "aberto"),
            ("midias", "📸・𝗠𝗜́𝗗𝗜𝗔𝗦", 0, "aberto")]),
        ("🔒 MEMBROS", [
            ("membros", "🔒・𝗠𝗘𝗠𝗕𝗥𝗢𝗦", 0, "membros"),
            ("ordens", "📋・𝗢𝗥𝗗𝗘𝗡𝗦", 0, "membros")]),
        ("📝 RECRUTAMENTO", [
            ("recrutamento", "📝・𝗥𝗘𝗖𝗥𝗨𝗧𝗔𝗠𝗘𝗡𝗧𝗢", 0, "readonly"),
            ("formulario", "👑・𝗙𝗢𝗥𝗠𝗨𝗟𝗔́𝗥𝗜𝗢-𝗟𝗜́𝗗𝗘𝗥", 0, "readonly"),
            ("analise", "🔒・𝗔𝗡𝗔́𝗟𝗜𝗦𝗘-𝗟𝗜́𝗗𝗘𝗥𝗘𝗦", 0, "equipe")]),
        ("🎫 ATENDIMENTO", [
            ("abrir_ticket", "🎫・𝗔𝗕𝗥𝗜𝗥-𝗧𝗜𝗖𝗞𝗘𝗧", 0, "readonly")]),
        ("🛡️ EQUIPE", [
            ("tickets", "🎫・𝗧𝗜𝗖𝗞𝗘𝗧𝗦-𝗔𝗕𝗘𝗥𝗧𝗢𝗦", 0, "equipe"),
            ("logs", "📜・𝗟𝗢𝗚𝗦-𝗦𝗨𝗣𝗘𝗥𝗜𝗢𝗥𝗘𝗦", 0, "superiores"),
            ("ia_logs", "🤖・𝗔𝗨𝗧𝗢-𝗠𝗢𝗗𝗘𝗥𝗔𝗖̧𝗔̃𝗢", 0, "superiores")]),
        ("🎙️ VOZ", [
            ("voz_geral", "🔊 GERAL", 2, "aberto"),
            ("voz_membros", "🎙️ MEMBROS", 2, "membros"),
            ("voz_entrevista", "🎙️ ENTREVISTA", 2, "equipe")]),
    ]
    for categoria_nome, itens in estrutura:
        categoria = _rede_garantir_canal(
            guild_id, channels, categoria_nome, 4, None, cargos, "aberto")
        for chave, nome, tipo, modo in itens:
            canal = _rede_garantir_canal(
                guild_id, channels, nome, tipo, categoria["id"], cargos, modo,
                f"{nome_org} • {tipo_org} • interligado ao Discord geral "
                "Bless Brasil pelo mesmo bot/IA")
            canais[chave] = str(canal["id"])
    # Painel de ticket local: mesmo protocolo do geral/jogo.
    try:
        mensagens = _discord_rest(
            "GET", f"/channels/{canais['abrir_ticket']}/messages?limit=20",
            None, "Rede Bless Brasil: painel ticket")
        if not any("ABRIR TICKET — BLESS BRASIL" in (m.get("content") or "")
                   for m in mensagens):
            _discord_rest("POST",
                          f"/channels/{canais['abrir_ticket']}/messages",
                          {"content": texto_painel_ticket(),
                           "components": botoes_ticket(),
                           "allowed_mentions": {"parse": []}},
                          "Rede Bless Brasil: painel ticket")
    except Exception:
        pass
    # IA da organizacao: informa recrutamento, formulario e anuncia aqui.
    try:
        mensagens = _discord_rest(
            "GET", f"/channels/{canais['formulario']}/messages?limit=20",
            None, "Rede Bless Brasil: formulario lider")
        if not any("IA DA ORGANIZAÇÃO" in (m.get("content") or "")
                   for m in mensagens):
            _discord_rest("POST",
                          f"/channels/{canais['formulario']}/messages",
                          {"content": texto_ia_org(org_id),
                           "components": botoes_ia_org(org_id),
                           "allowed_mentions": {"parse": []}},
                          "Rede Bless Brasil: formulario lider")
    except Exception:
        pass
    invite_url = ""
    anterior = rede_registro(org_id)
    if anterior and anterior.get("guild_id") == str(guild_id):
        invite_url = anterior.get("invite_url") or ""
    if not invite_url:
        try:
            convite = _discord_rest(
                "POST", f"/channels/{canais['boas-vindas']}/invites",
                {"max_age": 0, "max_uses": 0, "unique": False},
                "Rede Bless Brasil: convite")
            invite_url = "https://discord.gg/" + str(convite.get("code", ""))
        except Exception:
            invite_url = ""
    comandos = []
    try:
        comandos = [c["name"] for c in _rede_comandos_guild(guild_id)]
    except Exception:
        comandos = []
    _rede_salvar(org_id, guild_id, guild.get("name", ""), invite_url,
                 canais, cargos, ator)
    auditar(ator, "rede_configurar", f"{org_id} guild={guild_id}")
    return {"organizacao_id": org_id, "nome": nome_org,
            "guild_id": str(guild_id), "guild_nome": guild.get("name", ""),
            "invite_url": invite_url, "canais": canais, "cargos": cargos,
            "comandos": comandos}


def rede_criar(org_id, ator):
    if org_id not in ORGANIZACOES_LIDER:
        raise ValueError("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
    existente = rede_registro(org_id)
    if existente and existente.get("guild_id"):
        return rede_configurar(org_id, existente["guild_id"], ator), False
    if not BOT_TOKEN:
        raise ValueError("FALTA DISCORD_BOT_TOKEN NO RENDER PARA CRIAR A REDE.")
    guilds = _discord_rest("GET", "/users/@me/guilds", None,
                           "Rede Bless Brasil: contar servidores")
    if len(guilds) >= 10:
        raise ValueError(
            "O DISCORD NÃO DEIXA O BOT CRIAR SERVIDOR NOVO ESTANDO EM 10+. "
            "CRIE O DISCORD DA ORG, ADICIONE O MESMO BOT COM `/rede-convite` "
            "E VINCULE COM `/rede-vincular`.")
    nome_org, _tipo = ORGANIZACOES_LIDER[org_id]
    nome_limpo = re.sub(r"^[^\w]+", "", nome_org).strip()
    guild = _discord_rest("POST", "/guilds", {
        "name": f"BLESS BRASIL | {nome_limpo}"[:100],
        "verification_level": 1, "default_message_notifications": 1,
        "explicit_content_filter": 2}, "Rede Bless Brasil: criar org")
    return rede_configurar(org_id, guild["id"], ator), True


def rede_vincular(org_id, guild_id, ator):
    guild_id = str(guild_id or "").strip()
    if not re.fullmatch(r"\d{17,20}", guild_id):
        raise ValueError("ID DO SERVIDOR INVÁLIDO. ATIVE MODO DESENVOLVEDOR "
                         "E COPIE O ID DO DISCORD DA ORG.")
    if guild_id == GUILD_ID:
        raise ValueError("ESSE É O DISCORD GERAL, NÃO O DA ORGANIZAÇÃO.")
    return rede_configurar(org_id, guild_id, ator)


def rede_sincronizar(org_id, ator):
    registro = rede_registro(org_id)
    if not registro or not registro.get("guild_id"):
        raise ValueError("ESSA ORG AINDA NÃO TEM DISCORD VINCULADO.")
    item = rede_configurar(org_id, registro["guild_id"], ator)
    cargos_ok = cargos_falha = 0
    with db() as con:
        aprovados = con.execute(
            "SELECT * FROM cadastros_players WHERE organizacao_id=? "
            "AND status='APROVADO'", (org_id,)).fetchall()
        tickets = con.execute(
            "SELECT * FROM tickets_players WHERE status IN "
            "('ABERTO','EM_ATENDIMENTO') AND (organizacao_id=? OR "
            "organizacao_id IS NULL) ORDER BY criado_em DESC LIMIT 20",
            (org_id,)).fetchall()
    for cadastro in aprovados:
        try:
            _discord_rest(
                "PUT",
                f"/guilds/{item['guild_id']}/members/"
                f"{cadastro['discord_user_id']}/roles/{item['cargos']['membro']}",
                None, "Rede Bless Brasil: sincronizar cargo")
            cargos_ok += 1
        except Exception:
            cargos_falha += 1
    espelhados = 0
    for ticket in tickets:
        with db() as con:
            ja = con.execute(
                "SELECT 1 FROM rede_ticket_mirrors WHERE ticket_id=? "
                "AND organizacao_id=?", (ticket["id"], org_id)).fetchone()
        if ja:
            continue
        try:
            msg = _discord_rest(
                "POST", f"/channels/{item['canais']['tickets']}/messages",
                {"content": (f"🎫 **TICKET SINCRONIZADO — "
                             f"{protocolo_texto(ticket)}** — "
                             f"{TIPOS_TICKET[ticket['tipo']][0]} · "
                             f"**{ticket['nick']}** · {ticket['status']}\n"
                             f"{ticket['descricao'][:700]}")[:1900],
                 "components": botoes_atendimento(ticket["id"]),
                 "allowed_mentions": {"parse": []}},
                "Rede Bless Brasil: espelhar ticket")
            with db() as con:
                con.execute(
                    "INSERT OR IGNORE INTO rede_ticket_mirrors VALUES(?,?,?,?)",
                    (ticket["id"], org_id, str(msg.get("id", "")),
                     int(time.time())))
            espelhados += 1
        except Exception:
            pass
    auditar(ator, "rede_sincronizar",
            f"{org_id} cargos={cargos_ok}/{cargos_falha} tickets={espelhados}")
    return item, cargos_ok, cargos_falha, espelhados


def rede_anunciar(org_id, texto, ator):
    registro = rede_registro(org_id)
    if not registro or not registro.get("guild_id"):
        raise ValueError("ESSA ORG AINDA NÃO TEM DISCORD VINCULADO.")
    nome_org, _tipo = ORGANIZACOES_LIDER[org_id]
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "", str(texto or ""))
    texto = " ".join(texto.split())[:1400]
    if len(texto) < 5:
        raise ValueError("ESCREVA O ANÚNCIO.")
    conteudo = f"@here\n📢 **{nome_org} — BLESS BRASIL**\n{texto}"
    destinos = []
    canal_org = (registro.get("canais") or {}).get("anuncios")
    if canal_org:
        _discord_rest("POST", f"/channels/{canal_org}/messages",
                      {"content": conteudo,
                       "allowed_mentions": {"parse": ["everyone"]}},
                      "Rede Bless Brasil: anuncio org")
        destinos.append("Discord da org")
    _discord_rest("POST", f"/channels/{ANUNCIOS_CHANNEL_ID}/messages",
                  {"content": conteudo,
                   "allowed_mentions": {"parse": ["everyone"]}},
                  "Rede Bless Brasil: anuncio geral")
    destinos.append("Discord geral")
    auditar(ator, "rede_anunciar", f"{org_id} {texto[:80]}")
    return destinos


def texto_rede_status():
    linhas = ["🌐 **REDE DE DISCORDS — BLESS BRASIL**",
              "MESMO BOT, MESMA IA E MESMO BACKEND EM TODOS."]
    for org_id, (nome, _tipo) in ORGANIZACOES_LIDER.items():
        item = rede_registro(org_id)
        if item and item.get("guild_id"):
            linhas.append(
                f"✅ **{nome}** — {item.get('guild_nome') or item['guild_id']}"
                + (f" · {item['invite_url']}" if item.get("invite_url") else ""))
        else:
            linhas.append(f"⚪ **{nome}** — SEM DISCORD VINCULADO")
    linhas.append("CRIAR: `/rede-criar` · VINCULAR EXISTENTE: `/rede-convite` "
                  "+ `/rede-vincular` · SINCRONIZAR: `/rede-sincronizar`")
    return "\n".join(linhas)[:1900]


def tratar_comando_rede(nome, opts, interacao, user, ator):
    if nome == "rede-status":
        return resposta(texto_rede_status())
    if nome == "rede-convite":
        return resposta(
            "🔗 **ADICIONAR O MESMO BOT NO DISCORD DA ORG**\n"
            f"{rede_convite_bot()}\n"
            "DEPOIS, NO DISCORD GERAL, USE `/rede-vincular` COM A ORG E O "
            "ID DO SERVIDOR. O BOT CONFIGURA CARGOS, CANAIS, IA, TICKETS "
            "E COMANDOS SOZINHO.")
    # Criar/vincular/configurar/anunciar: fundador no painel do geral.
    if str(interacao.get("guild_id", GUILD_ID)) == GUILD_ID:
        bloqueio = exigir_fundador(interacao)
        if bloqueio:
            return bloqueio
    elif nome != "rede-sincronizar" or not eh_equipe_interacao(interacao):
        return resposta("USE ESTE COMANDO NO PAINEL DO CRIADOR DO DISCORD GERAL.")
    org_id = str(opts.get("organizacao", ""))
    try:
        if nome == "rede-criar":
            if opts.get("confirmar") is not True:
                return resposta("CONFIRME COM `confirmar: True` PARA O BOT CRIAR O DISCORD DA ORG.")
            item, criado = rede_criar(org_id, ator)
            return resposta(
                f"{'✅ DISCORD CRIADO' if criado else '✅ DISCORD JÁ EXISTIA'} — "
                f"**{item['nome']}**\nSERVIDOR: **{item['guild_nome']}**\n"
                f"CONVITE: {item['invite_url'] or 'crie um convite no canal boas-vindas'}\n"
                "CARGOS, CANAIS, IA, TICKETS E COMANDOS CONFIGURADOS E "
                "INTERLIGADOS AO GERAL.")
        if nome == "rede-vincular":
            if opts.get("confirmar") is not True:
                return resposta("CONFIRME COM `confirmar: True` PARA VINCULAR E CONFIGURAR.")
            item = rede_vincular(org_id, opts.get("guild_id"), ator)
            return resposta(
                f"✅ **VINCULADO — {item['nome']}**\n"
                f"SERVIDOR: **{item['guild_nome']}** · CONVITE: "
                f"{item['invite_url'] or '—'}\nMESMO BOT/IA, CARGOS, CANAIS, "
                "TICKETS E COMANDOS SINCRONIZADOS COM O GERAL.")
        if nome == "rede-configurar":
            registro = rede_registro(org_id)
            if not registro or not registro.get("guild_id"):
                return resposta("ESSA ORG AINDA NÃO TEM DISCORD VINCULADO.")
            item = rede_configurar(org_id, registro["guild_id"], ator)
            return resposta(f"✅ **CONFIGURADO — {item['nome']}**: cargos, "
                            "canais, permissões, IA, tickets e comandos refeitos.")
        if nome == "rede-sincronizar":
            item, ok, falha, tickets = rede_sincronizar(org_id, ator)
            return resposta(
                f"🔄 **SINCRONIZADO — {item['nome']}**\n"
                f"CARGOS DE MEMBROS: **{ok}** entregues"
                + (f", **{falha}** aguardando entrar no Discord da org" if falha else "")
                + f"\nTICKETS ESPELHADOS AGORA: **{tickets}** (MESMO PROTOCOLO).")
        if nome == "rede-anunciar":
            destinos = rede_anunciar(org_id, opts.get("texto"), ator)
            return resposta("📢 **ANÚNCIO POSTADO COM @here** em "
                            + " + ".join(destinos) + ".")
    except ValueError as exc:
        return resposta("⚠️ " + str(exc))
    except Exception as exc:
        auditar(ator, "rede_erro", f"{nome} {type(exc).__name__}")
        return resposta("⚠️ O DISCORD RECUSOU AGORA (permissão/hierarquia/limite). "
                        "NADA FOI APAGADO; CONFIRA O BOT NO SERVIDOR DA ORG.")
    return resposta("COMANDO DA REDE NÃO RECONHECIDO.")


def eh_equipe_interacao(interacao):
    # Nome historico mantido para os chamadores: atendimento e ordens
    # sensiveis sao somente do Paulo, mesmo para quem tem cargo/permissao.
    return eh_paulo(interacao)



# ---------------- Bate-ponto do jogo (fila -> backend) ----------------
# Gamemode grava scriptfiles/BatePonto/fila.ini (Total + evento_N=id) e
# pendentes/<id>.ini (Acao=entrada|saida|pausa|volta, Nick, Organizacao,
# Hora). Importacao idempotente por id do evento.

def importar_ponto_jogo(dados):
    origem_id = str(dados.get("OrigemId") or "").strip().upper()
    acao = str(dados.get("Acao") or "").strip().lower()
    nick = str(dados.get("Nick") or "").strip()
    org_id = bate_ponto.normalizar_org(dados.get("Organizacao"))
    try:
        hora = int(dados.get("Hora") or 0) or None
    except (TypeError, ValueError):
        hora = None
    if not re.fullmatch(r"PNTJ-[A-Z0-9-]{8,48}", origem_id):
        raise ValueError("origem invalida")
    if acao == "entrada":
        row, novo = bate_ponto.entrar(
            nick, org_id, origem="jogo", origem_id=origem_id, quando=hora)
        return {"origem_id": origem_id, "acao": acao, "novo": novo,
                "turno": row["id"]}
    if acao == "saida":
        row, novo = bate_ponto.sair(nick, origem="jogo",
                                    origem_id=origem_id, quando=hora)
        return {"origem_id": origem_id, "acao": acao, "novo": novo,
                "turno": row["id"],
                "trabalhado_seg": row["trabalhado_seg"]}
    if acao in ("pausa", "volta"):
        fn = bate_ponto.pausar if acao == "pausa" else bate_ponto.voltar
        try:
            row = fn(nick, origem="jogo", origem_id=origem_id, quando=hora)
        except ValueError:
            return {"origem_id": origem_id, "acao": acao, "novo": False}
        return {"origem_id": origem_id, "acao": acao, "novo": True,
                "turno": row["id"]}
    raise ValueError("acao de ponto invalida")


def processar_fila_ponto_jogo(baixar=None):
    baixar = baixar or painel.optik_download
    if baixar is painel.optik_download and not painel.OPT_KEY:
        return {"importados": [], "erros": ["sem_optiklink"]}
    importados, erros = [], []
    try:
        fila = painel.parse_ini(baixar(
            "/scriptfiles/BatePonto/fila.ini").decode("utf-8", "replace"))
    except Exception as exc:
        return {"importados": [], "erros": [f"fila:{type(exc).__name__}"]}
    try:
        total = max(0, min(int(fila.get("Total", 0)), 1000))
    except (TypeError, ValueError):
        total = 0
    for i in range(1, total + 1):
        origem_id = str(fila.get(f"evento_{i}", "")).strip().upper()
        if not re.fullmatch(r"PNTJ-[A-Z0-9-]{8,48}", origem_id):
            continue
        try:
            dados = painel.parse_ini(baixar(
                f"/scriptfiles/BatePonto/pendentes/{origem_id}.ini"
            ).decode("utf-8", "replace"))
            dados.setdefault("OrigemId", origem_id)
            importados.append(importar_ponto_jogo(dados))
        except Exception as exc:
            erros.append(f"{origem_id}:{type(exc).__name__}:{exc}"[:180])
    bate_ponto.fechar_esquecidos()
    return {"importados": importados, "erros": erros}


def iniciar_sincronizacao_ponto_jogo():
    intervalo = max(15, int(os.environ.get("PONTO_JOGO_INTERVALO_SEG", "30")))

    def loop():
        while True:
            try:
                processar_fila_ponto_jogo()
            except Exception as exc:
                print(f"[ponto] sync erro {type(exc).__name__}", flush=True)
            time.sleep(intervalo)

    threading.Thread(target=loop, daemon=True, name="ponto-jogo").start()


# ---------------- Central de Avisos da Administracao ----------------
# Gamemode grava scriptfiles/AvisosAdmin/fila.ini; aqui importa,
# deduplica, agrupa (info vira resumo) e posta no canal de logs da
# administracao. Sem DISCORD_BOT_TOKEN, fica na fila pendente.
def processar_avisos_admin_jogo(baixar=None, poster=None):
    baixar = baixar or painel.optik_download
    try:
        fila = baixar("/scriptfiles/AvisosAdmin/fila.ini").decode(
            "utf-8", "replace")
    except Exception as exc:
        return {"mensagens": 0, "enviadas": 0,
                "erros": [f"fila:{type(exc).__name__}"]}
    mensagens = avisos_admin.registrar(avisos_admin.parse_fila(fila))
    pendentes = avisos_admin.pendentes()
    enviadas = []
    if pendentes and (poster or BOT_TOKEN):
        for msg in pendentes:
            try:
                if poster:
                    poster(msg)
                else:
                    _discord_rest(
                        "POST",
                        f"/channels/{ADMIN_LOG_CHANNEL_ID}/messages",
                        {"content": msg[:1900],
                         "allowed_mentions": {"parse": []}},
                        "Central de avisos administracao")
                enviadas.append(msg)
            except Exception:
                break
        if enviadas:
            avisos_admin.confirmar_envio(enviadas)
    return {"mensagens": len(mensagens), "enviadas": len(enviadas),
            "pendentes": len(avisos_admin.pendentes()), "erros": []}


_SINC_AVISOS_INICIADO = False


# LARI na cidade: /lari do Dg_Games grava scriptfiles/Lari/ordem.ini;
# aqui executa (somente Paulo) e grava resposta.ini para o jogo entregar.
_LARI_CIDADE_SEQ = {"ultimo": 0}
_SINC_LARI_INICIADO = False


def processar_ordem_lari_cidade(baixar=None, escrever=None):
    baixar = baixar or painel.optik_download
    escrever = escrever or painel.optik_write
    try:
        dados = painel.parse_ini(baixar(
            "/scriptfiles/Lari/ordem.ini").decode("utf-8", "replace"))
    except Exception:
        return {"processadas": 0}
    try:
        seq = int(dados.get("seq", 0))
    except (TypeError, ValueError):
        return {"processadas": 0}
    if not seq or seq == _LARI_CIDADE_SEQ["ultimo"]:
        return {"processadas": 0}
    _LARI_CIDADE_SEQ["ultimo"] = seq
    ordem = str(dados.get("ordem", "")).strip()
    nick = str(dados.get("nick", "")).strip()
    resposta = lari.executar_ordem(
        ordem, origem="cidade", identidade=nick,
        ator=f"cidade:{nick}")
    # chat do jogo: sem markdown, uma linha
    limpa = re.sub(r"[*_`#]", "", resposta).replace("\n", " | ")
    corpo = (f"seq={seq}\r\nresposta={limpa[:480]}\r\n"
             f"hora={int(time.time())}\r\n")
    try:
        escrever("/scriptfiles/Lari/resposta.ini",
                 corpo.encode("utf-8", "replace"))
    except Exception as exc:
        return {"processadas": 1, "erro_resposta": type(exc).__name__}
    return {"processadas": 1, "seq": seq}


def iniciar_sincronizacao_lari():
    global _SINC_LARI_INICIADO
    if _SINC_LARI_INICIADO:
        return False
    _SINC_LARI_INICIADO = True
    intervalo = max(10, int(os.environ.get("LARI_CIDADE_INTERVALO_SEG",
                                           "15")))

    def loop():
        while True:
            try:
                r = processar_ordem_lari_cidade()
                if r.get("processadas"):
                    print(f"[lari] ordem da cidade seq={r.get('seq')}",
                          flush=True)
            except Exception as exc:
                print(f"[lari] erro {type(exc).__name__}", flush=True)
            time.sleep(intervalo)

    threading.Thread(target=loop, daemon=True, name="lari-cidade").start()
    return True


def iniciar_sincronizacao_cartorio():
    cartorio_justica.iniciar_sincronizacao()


def iniciar_sincronizacao_avisos_admin():
    global _SINC_AVISOS_INICIADO
    if _SINC_AVISOS_INICIADO:
        return False
    _SINC_AVISOS_INICIADO = True
    intervalo = max(30, int(os.environ.get(
        "AVISOS_ADMIN_INTERVALO_SEG", "60")))

    def loop():
        while True:
            try:
                r = processar_avisos_admin_jogo()
                if r["mensagens"] or r["enviadas"]:
                    print("[avisos-admin] mensagens="
                          f"{r['mensagens']} enviadas={r['enviadas']} "
                          f"pendentes={r['pendentes']}", flush=True)
            except Exception as exc:
                print(f"[avisos-admin] erro {type(exc).__name__}",
                      flush=True)
            time.sleep(intervalo)

    threading.Thread(target=loop, daemon=True,
                     name="avisos-admin").start()
    return True


# ---------------- Comandos administracao nivel alto ----------------
# Espaco privado no Discord (categoria ADMINISTRAÇÃO NÍVEL ALTO):
# somente FUNDADOR, MASTER, SUB CEO, ADMINISTRADOR e ADMIN.
# Moderador/Staff/Helper/jogador nao veem nem executam. Acoes
# sensiveis continuam somente do Fundador, com confirmacao.
ADMIN_ALTO_ROLE_IDS = {
    "1586169380738441406",  # FUNDADOR
    "1585428535798141080",  # MASTER
    "1586021555127849111",  # SUB CEO
    "1586918077742714980",  # ADMINISTRADOR
    "1586021556180492299",  # ADMIN
}
ADMIN_COMANDOS_CHANNEL_ID = os.environ.get(
    "DISCORD_ADMIN_COMANDOS_CHANNEL_ID", "1586960361750270015")
ADMIN_LOG_CHANNEL_ID = os.environ.get(
    "DISCORD_ADMIN_LOG_CHANNEL_ID", "1586960365038870672")

# BLESS GUARDIA (@BLESSGUARDIA): bugs da cidade + atualizacao
# automatica so com cidade vazia, aviso 30s antes Discord/cidade.
def _guardia_anunciar_discord(canal_id, texto):
    if not BOT_TOKEN or not canal_id:
        return False
    _discord_rest("POST", f"/channels/{canal_id}/messages",
                  {"content": texto[:1900],
                   "allowed_mentions": {"parse": ["everyone"]}},
                  "Bless Guardia")
    return True


def _guardia_online():
    info = painel.samp_info()
    return info.get("players") if info.get("online") else None


def _guardia_comandos():
    if not BOT_TOKEN:
        return None
    dados = _discord_rest(
        "GET", f"/applications/{APP_ID}/guilds/{GUILD_ID}/commands")
    return [c.get("name") for c in dados or []]


def _guardia_tickets_bug():
    with db() as con:
        return [{"codigo": r["id"], "titulo": r["descricao"]}
                for r in con.execute(
                    "SELECT id, descricao FROM tickets_players"
                    " WHERE tipo='bug' AND status!='fechado' LIMIT 30")]


manutencao_ia.ANUNCIAR_DISCORD = _guardia_anunciar_discord
manutencao_ia.ANUNCIAR_CIDADE = lambda texto: painel.executar_acao(
    "anuncio", "", texto, "Bless Guardia", "BlessGuardia")
manutencao_ia.JOGADORES_ONLINE = _guardia_online
manutencao_ia.REINICIAR = lambda ator: painel.executar_acao(
    "reiniciar_servidor", "", "", "Atualizacao automatica Guardia", ator)
manutencao_ia.COMANDOS_DISCORD = _guardia_comandos
manutencao_ia.RELATORIOS = lambda: (
    painel.dados_sqlite().get("relatorios") or [])
manutencao_ia.TICKETS_BUG = _guardia_tickets_bug
manutencao_ia.LOG_SERVIDOR = painel.log_servidor

# BOT MANUTENCAO (fundador): acesso total da cidade pelo Discord.
bot_manutencao.EXECUTAR_JOGO = lambda acao, alvo, valor, motivo, ator: \
    painel.executar_acao(acao, alvo, valor, motivo, ator)
bot_manutencao.DISCORD_REST = lambda metodo, caminho, corpo, motivo: \
    _discord_rest(metodo, caminho, corpo, motivo) if BOT_TOKEN else None
bot_manutencao.GUILD_ID = GUILD_ID
bot_manutencao.AUDITAR = auditar
bot_manutencao.LOG_ADMIN = _log_admin if False else None
bot_manutencao.GUARDIA = manutencao_ia
bot_manutencao.RECRUTAMENTO = lambda org_id, aberto, ator: \
    definir_recrutamento(org_id, aberto=aberto, anunciar=False,
                         ator=ator)


def eh_admin_alto(interacao):
    # Nome historico mantido: administracao pelo bot = somente Paulo.
    return eh_paulo(interacao)


_CHAVES_CMDS = None


def _chaves_cmds():
    """Gerador de chaves internas: somente o ID exato do Paulo.

    O banco guarda so metadados/protocolo; o valor da chave aparece uma
    unica vez na resposta efemera e nunca vai para log/auditoria.
    """
    global _CHAVES_CMDS
    if _CHAVES_CMDS is None:
        _CHAVES_CMDS = chaves_discord.DiscordKeyCommands(
            chaves_discord.KeyVault(
                owner_id=os.environ.get("BLESS_OWNER_DISCORD_ID") or OWNER_ID,
                db_path=STATE / "bless_chaves.db",
                audit_path=STATE / "bless_chaves_auditoria.jsonl"))
    return _CHAVES_CMDS


def _apagar_resposta_depois(interacao, segundos):
    token = interacao.get("token")
    if not token:
        return
    app_id = str(interacao.get("application_id") or APP_ID)

    def apagar():
        if segundos:
            time.sleep(segundos)
        req = urllib.request.Request(
            f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
            "/messages/@original", method="DELETE")
        req.add_header("User-Agent", "BlessBrasilPainel/1.0")
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception:
            pass  # efemera some sozinha; nunca logar conteudo da chave

    threading.Thread(target=apagar, daemon=True).start()


def _resposta_chave(payload, interacao):
    apagar_em = payload.pop("delete_after_seconds", None)
    if apagar_em is not None:
        _apagar_resposta_depois(interacao, apagar_em)
    return resposta(payload.get("content", "Pronto."),
                    components=payload.get("components"))


_STREAMER = None
_LIVES = None


def _streamer():
    """Setagem de Streamer Oficial (autorizado pelo Paulo 31/12/2026)."""
    global _STREAMER
    if _STREAMER is None:
        _STREAMER = streamer_discord.SistemaStreamer(
            db_path=str(STATE / "bless_streamer.db"))
    return _STREAMER


def _streamer_autorizado(discord_id):
    """Midia autorizada: streamer aprovado/setado no BBR-STREAM ou
    aprovado no cadastro antigo STR (aprovacao so do Paulo)."""
    for cand in _streamer().listar()["candidaturas"]:
        if (str(cand["discord_id"]) == str(discord_id)
                and cand["status"] in ("aprovado", "setado")):
            return True
    try:
        with db() as con:
            row = con.execute(
                "SELECT 1 FROM streamers_cadastro WHERE discord_user_id=? "
                "AND status='APROVADO' LIMIT 1",
                (str(discord_id),)).fetchone()
        return bool(row)
    except Exception:
        return False


def _lives():
    """Lives oficiais: so streamer autorizado divulga (limitacoes:
    1 live aberta, anti-spam 2h, titulo obrigatorio, sem ping)."""
    global _LIVES
    if _LIVES is None:
        _LIVES = lives_oficiais.EspacoLives(
            db_path=str(STATE / "bless_lives.db"),
            streamer_aprovado=_streamer_autorizado)
    return _LIVES


def _cargos_staff_streamer(interacao):
    """Staff p/ decidir streamer: Paulo ou Administrator/ManageGuild."""
    if eh_paulo(interacao):
        return ["fundador"]
    member = interacao.get("member") or {}
    try:
        perms = int(member.get("permissions") or 0)
    except (TypeError, ValueError):
        perms = 0
    return ["admin"] if perms & 0x28 else []


def _executar_discord(metodo, caminho):
    """Callback de setagem/revogacao: devolve o HTTP status."""
    try:
        _discord_rest(metodo, caminho, None,
                      "Streamer Oficial Bless Brasil")
        return 204
    except urllib.error.HTTPError as exc:
        return exc.code


def _postar_canal(canal_id, payload):
    corpo = {k: v for k, v in payload.items() if k != "channel_id"}
    return _discord_rest("POST", f"/channels/{canal_id}/messages", corpo,
                         "Streamer/Lives Bless Brasil")


def _aplicar_titulo_perfil(user_id, prefixo, base=None):
    """Nome/titulo automatico no perfil (so apelido, sem permissao).

    Ex.: [STREAMER] Nick / [LIDER] Nick. Nao mexe se o titulo ja
    estiver no apelido nem no dono do servidor."""
    if str(user_id) == str(OWNER_ID):
        return "dono (nao mexe)"
    membro = _discord_rest(
        "GET", f"/guilds/{GUILD_ID}/members/{user_id}", None,
        "Titulo no perfil Bless Brasil")
    atual = membro.get("nick") or ""
    palavra = prefixo.strip("[] ").upper()
    if palavra in atual.upper():
        return "ja tinha titulo"
    nome = base or atual or (membro.get("user") or {}).get("username") or ""
    novo = (prefixo + str(nome).strip())[:32].strip()
    if not novo or novo == atual:
        return "sem mudanca"
    _discord_rest("PATCH", f"/guilds/{GUILD_ID}/members/{user_id}",
                  {"nick": novo}, "Titulo no perfil Bless Brasil")
    return f"apelido: {novo}"


def _avatar_url(membro):
    """Avatar do perfil (guild ou conta); bot nao troca avatar alheio."""
    user = membro.get("user") or {}
    uid = str(user.get("id") or "")
    if membro.get("avatar"):
        return (f"https://cdn.discordapp.com/guilds/{GUILD_ID}/users/"
                f"{uid}/avatars/{membro['avatar']}.png?size=256")
    if user.get("avatar"):
        return (f"https://cdn.discordapp.com/avatars/{uid}/"
                f"{user['avatar']}.png?size=256")
    try:
        indice = (int(uid) >> 22) % 6
    except (TypeError, ValueError):
        indice = 0
    return f"https://cdn.discordapp.com/embed/avatars/{indice}.png"


def _titulo_administracao(membro):
    """Titulo de administracao pelo cargo mais alto da pessoa."""
    user = membro.get("user") or {}
    if str(user.get("id")) == str(OWNER_ID):
        return "👑 FUNDADOR — Dg_Games"
    try:
        cargos = _discord_rest("GET", f"/guilds/{GUILD_ID}/roles", None,
                               "Titulo administracao Bless Brasil") or []
    except Exception:
        cargos = []
    nomes = {str(c["id"]): str(c.get("name") or "") for c in cargos}
    meus = [nomes.get(str(r), "") for r in membro.get("roles") or []]
    for palavra, titulo in (("FUNDADOR", "⚜️ FUNDADOR"),
                            ("ADMIN", "🛡️ ADMIN"),
                            ("LÍDER", "👑 LÍDER"),
                            ("LIDER", "👑 LÍDER"),
                            ("MODERADOR", "🔰 MODERADOR"),
                            ("STREAMER", "📷 STREAMER OFICIAL")):
        if any(palavra in n.upper() for n in meus):
            return titulo
    return "🎮 Jogador Bless Brasil"


def _embed_perfil(membro, extra=""):
    user = membro.get("user") or {}
    titulo = _titulo_administracao(membro)
    nome = membro.get("nick") or user.get("username") or "Bless Brasil"
    return {
        "title": f"{titulo} • {nome}",
        "description": (f"Perfil oficial no Bless Brasil\n"
                        f"Usuário: <@{user.get('id')}>\n{extra}").strip(),
        "color": 0x7C3AED,
        "thumbnail": {"url": _avatar_url(membro)},
        "footer": {"text": "Administração Bless Brasil • avatar do perfil"},
    }


def _postar_com_avatar(canal_id, payload, user_id, extra=""):
    """Anuncio com avatar + titulo de administracao da pessoa."""
    corpo = {k: v for k, v in payload.items() if k != "channel_id"}
    try:
        membro = _discord_rest(
            "GET", f"/guilds/{GUILD_ID}/members/{user_id}", None,
            "Avatar anuncio Bless Brasil")
        corpo.setdefault("embeds", []).append(_embed_perfil(membro, extra))
    except Exception:
        pass
    return _discord_rest("POST", f"/channels/{canal_id}/messages", corpo,
                         "Streamer/Lives Bless Brasil")


def _titulo_lideres_ja_setados():
    """Aplica [LIDER] no perfil de quem ja tem cargo de lider."""
    cargos = _discord_rest("GET", f"/guilds/{GUILD_ID}/roles", None,
                           "Titulo lideres Bless Brasil") or []
    lider_ids = {str(c["id"]) for c in cargos
                 if "LÍDER" in str(c.get("name") or "").upper()
                 or "LIDER" in str(c.get("name") or "").upper()}
    membros = _discord_rest(
        "GET", f"/guilds/{GUILD_ID}/members?limit=1000", None,
        "Titulo lideres Bless Brasil") or []
    linhas = []
    for membro in membros:
        user = membro.get("user") or {}
        if user.get("bot"):
            continue
        if not (lider_ids & {str(r) for r in membro.get("roles") or []}):
            continue
        try:
            resultado = _aplicar_titulo_perfil(user.get("id"), "[LÍDER] ")
        except Exception as exc:
            resultado = f"erro {type(exc).__name__}"
        linhas.append(f"• {user.get('username')}: {resultado}")
    return linhas or ["• nenhum líder setado encontrado"]


def _texto_ajuda_streamer():
    req = streamer_discord.REQUISITOS_PAULO
    linhas = ["🎬 **STREAMER OFICIAL — BLESS BRASIL**", "",
              "**Requisitos:**"]
    linhas += [f"• {r}" for r in req["pedimos"]]
    linhas += ["", "**Para se registrar:**",
               "`/streamer acao:registrar nick:Seu_Nick canal:<link> "
               "lives:3 horarios:seg/qua/sex 20h divulgar_ip:true "
               "respeitar_regras:true discord_microfone:true "
               "lives_frequentes:true`",
               "A staff avalia e, se aprovar, confirma a setagem do "
               "cargo [📷] STREAMER (nada automático). Ao setar, o "
               "nome [STREAMER] entra automático no perfil (só "
               "apelido, sem permissão de administração). Líderes já "
               "setados: staff usa `/streamer acao:titulo-lideres` "
               "para o nome [LÍDER] no perfil.",
               f"IP da cidade: {streamer_discord.IP_CIDADE}"]
    return "\n".join(linhas)


def _comando_streamer(interacao, opts, user):
    acao = str(opts.get("acao") or "ajuda")
    sistema = _streamer()
    cargos = _cargos_staff_streamer(interacao)
    nome = user.get("username") or "staff"
    try:
        if acao == "ajuda":
            return resposta(_texto_ajuda_streamer())
        if acao == "perfil":
            alvo = str(user.get("id"))
            codigo = str(opts.get("codigo") or "").strip().upper()
            extra = ""
            if codigo:
                cand = sistema.obter(codigo)
                if str(cand["discord_id"]) != alvo and not cargos:
                    return resposta("🔒 Perfil de outra candidatura só "
                                    "para a staff.")
                alvo = str(cand["discord_id"])
                extra = (f"Candidatura `{codigo}`: {cand['status']} • "
                         f"{cand['plataforma']} • {cand['canal_url']}")
            membro = _discord_rest(
                "GET", f"/guilds/{GUILD_ID}/members/{alvo}", None,
                "Perfil streamer Bless Brasil")
            return resposta("🖼️ **Perfil com avatar e título**",
                            embeds=[_embed_perfil(membro, extra)])
        if acao == "registrar":
            aceites = [k for k in ("divulgar_ip", "respeitar_regras",
                                   "discord_microfone", "lives_frequentes")
                       if opts.get(k) is True]
            cand = sistema.registrar(
                nick=str(opts.get("nick") or ""),
                discord_id=str(user.get("id")),
                canal_url=str(opts.get("canal") or ""),
                lives_semana=opts.get("lives"),
                horarios=str(opts.get("horarios") or ""),
                aceites=aceites)
            try:
                _postar_canal(PANEL_CHANNEL_ID,
                              sistema.payload_staff(cand))
                aviso = " A staff foi avisada para avaliar."
            except Exception:
                aviso = " Guarde o protocolo e avise a staff."
            return resposta(
                f"🎬 Candidatura registrada: `{cand['codigo']}` "
                f"({cand['plataforma']}, {cand['lives_semana']}x/semana)."
                f"{aviso} Cargo só após aprovação e confirmação da "
                "setagem — nada automático.")
        if not cargos:
            return resposta("🔒 Só a staff (Paulo/administração) decide "
                            "streamer. Use `/streamer acao:ajuda`.")
        if acao == "titulo-lideres":
            linhas = _titulo_lideres_ja_setados()
            return resposta("👑 **Nome [LÍDER] nos líderes já setados**\n"
                            + "\n".join(linhas))
        if acao == "listar":
            dados = sistema.listar()
            linhas = ["🎬 **Candidaturas de Streamer Oficial**",
                      f"Contagens: {dados['contagens'] or 'nenhuma'}"]
            for c in dados["candidaturas"][-15:]:
                linhas.append(f"• `{c['codigo']}` {c['nick']} "
                              f"({c['plataforma']}) — {c['status']}")
            return resposta("\n".join(linhas))
        codigo = str(opts.get("codigo") or "").strip().upper()
        if acao in ("aprovar", "recusar"):
            cand = sistema.decidir(codigo, acao == "aprovar",
                                   str(user.get("id")), nome, cargos,
                                   str(opts.get("motivo") or ""))
            if cand["status"] == "aprovado":
                return resposta(
                    f"✅ `{codigo}` aprovado. Confira o comando de "
                    f"setagem:\n`{sistema.comando_setagem(cand)}`\n"
                    "Para setar de verdade: `/streamer acao:setar "
                    f"codigo:{codigo}`",
                    components=[{"type": 1, "components": [
                        {"type": 2, "style": 3, "label": "👑 Confirmar setagem",
                         "custom_id": f"bbr_stream_setar:{codigo}"}]}])
            return resposta(f"❌ `{codigo}` recusado e registrado.")
        if acao == "setar":
            r = sistema.confirmar_setagem(codigo, str(user.get("id")),
                                          nome, cargos,
                                          executar=_executar_discord)
            cand = sistema.obter(codigo)
            try:
                titulo = _aplicar_titulo_perfil(
                    cand["discord_id"], "[STREAMER] ", cand["nick"])
            except Exception as exc:
                titulo = f"titulo nao aplicado ({type(exc).__name__})"
            try:
                _postar_com_avatar(streamer_discord.CANAL_STREAMERS_ID,
                                   r["anuncio_sugerido"],
                                   cand["discord_id"],
                                   f"Protocolo `{codigo}`")
            except Exception:
                pass
            return resposta(f"👑 Cargo {r['cargo']} setado: `{codigo}`. "
                            f"Nome no perfil: {titulo}. "
                            "Anúncio postado em 📺・STREAMERS-OFICIAIS.")
        if acao == "revogar":
            sistema.revogar(codigo, str(user.get("id")), nome, cargos,
                            str(opts.get("motivo") or ""),
                            executar=_executar_discord)
            return resposta(f"🚫 Streamer revogado: `{codigo}` "
                            "(cargo removido, histórico guardado).")
        if acao == "historico":
            linhas = [f"📋 Histórico `{codigo}`:"]
            for h in sistema.historico(codigo):
                linhas.append(f"• {h['em'][:16]} {h['evento']} "
                              f"por {h['ator'] or '-'} {h['detalhe'] or ''}")
            return resposta("\n".join(linhas))
    except streamer_discord.StreamerError as exc:
        return resposta(f"⚠️ {exc}")
    return resposta(_texto_ajuda_streamer())


def _botao_streamer(interacao, custom, user):
    sistema = _streamer()
    cargos = _cargos_staff_streamer(interacao)
    nome = user.get("username") or "staff"
    try:
        r = sistema.tratar_interacao(custom, str(user.get("id")), nome,
                                     cargos, executar=_executar_discord)
    except streamer_discord.StreamerError as exc:
        return resposta(f"⚠️ {exc}")
    if r.get("setado"):
        cand = sistema.obter(r["codigo"])
        try:
            titulo = _aplicar_titulo_perfil(
                cand["discord_id"], "[STREAMER] ", cand["nick"])
        except Exception as exc:
            titulo = f"titulo nao aplicado ({type(exc).__name__})"
        try:
            _postar_com_avatar(streamer_discord.CANAL_STREAMERS_ID,
                               r["anuncio_sugerido"], cand["discord_id"],
                               f"Protocolo `{r['codigo']}`")
        except Exception:
            pass
        return resposta(f"👑 Cargo {r['cargo']} setado: `{r['codigo']}`. "
                        f"Nome no perfil: {titulo}.")
    if "historico" in r:
        linhas = [f"📋 Histórico `{r['codigo']}`:"]
        for h in r["historico"]:
            linhas.append(f"• {h['em'][:16]} {h['evento']} "
                          f"por {h['ator'] or '-'} {h['detalhe'] or ''}")
        return resposta("\n".join(linhas))
    if r.get("status") == "aprovado":
        return resposta(
            f"✅ `{r['codigo']}` aprovado. {r['proximo_passo']}",
            components=[{"type": 1, "components": [
                {"type": 2, "style": 3, "label": "👑 Confirmar setagem",
                 "custom_id": r["botao_setar"]}]}])
    return resposta(f"🎬 `{r['codigo']}`: {r['status']}.")


def _comando_live(interacao, opts, user):
    acao = str(opts.get("acao") or "ajuda")
    sistema = _lives()
    try:
        if acao == "ajuda":
            return resposta(
                "🔴 **LIVES OFICIAIS — BLESS BRASIL**\n"
                "Só streamer oficial autorizado pela administração "
                "divulga aqui (título [📷] STREAMER).\n"
                "**Limitações:** 1 live aberta por streamer, anúncio "
                "a cada 2h no máximo, título obrigatório (3–120 "
                "caracteres), link só de plataforma conhecida e sem "
                "ping em massa.\n"
                "`/live acao:agendar nick:Seu_Nick titulo:<titulo> "
                "link:<link da live>`\n"
                "`/live acao:aovivo codigo:BBR-LIVE-000001` — anuncia "
                "em 🔴・LIVES-AO-VIVO\n"
                "`/live acao:encerrar codigo:BBR-LIVE-000001`\n"
                "`/live acao:listar` — ao vivo e próximas")
        if acao == "listar":
            feed = sistema.feed_site()
            linhas = ["🔴 **Ao vivo agora:**"]
            linhas += [f"• {l['nick']} — {l['titulo']} ({l['url']})"
                       for l in feed["ao_vivo"]] or ["• nenhuma"]
            linhas.append("📅 **Próximas:**")
            linhas += [f"• `{l['codigo']}` {l['nick']} — {l['titulo']}"
                       for l in feed["proximas"]] or ["• nenhuma"]
            return resposta("\n".join(linhas))
        if acao == "agendar":
            live = sistema.registrar(
                nick=str(opts.get("nick") or user.get("username") or ""),
                discord_id=str(user.get("id")),
                url=str(opts.get("link") or ""),
                titulo=str(opts.get("titulo") or ""),
                cidade=str(opts.get("cidade") or "Brasília"))
            return resposta(
                f"📅 Live agendada: `{live['codigo']}` — {live['titulo']}. "
                f"Quando começar: `/live acao:aovivo codigo:{live['codigo']}`")
        codigo = str(opts.get("codigo") or "").strip().upper()
        live = sistema.obter(codigo)
        if (str(live["discord_id"]) != str(user.get("id"))
                and not _cargos_staff_streamer(interacao)):
            return resposta("🔒 Só o dono da live ou a staff mexe nela.")
        if acao == "aovivo":
            if (not _streamer_autorizado(live["discord_id"])
                    and not _cargos_staff_streamer(interacao)):
                return resposta(
                    "🔒 Mídia não autorizada: o streamer precisa estar "
                    "aprovado/setado pela administração para anunciar.")
            sistema.entrar_ao_vivo(codigo)
            payload = sistema.payloads_anuncio(codigo)
            _postar_com_avatar(lives_oficiais.CANAL_LIVES_ID,
                               payload["discord"], live["discord_id"],
                               f"Live `{codigo}` ao vivo agora")
            return resposta(f"🔴 AO VIVO anunciado em "
                            f"🔴・LIVES-AO-VIVO: `{codigo}`.")
        if acao == "encerrar":
            sistema.encerrar(codigo)
            return resposta(f"⏹️ Live encerrada: `{codigo}`.")
        if acao == "cancelar":
            sistema.cancelar(codigo)
            return resposta(f"🚫 Live cancelada: `{codigo}`.")
    except lives_oficiais.LiveError as exc:
        return resposta(f"⚠️ {exc}")
    return resposta("Use `/live acao:ajuda`.")


def _campo(cid, rotulo, obrigatorio=True, dica="", longo=False):
    return (cid, rotulo, obrigatorio, dica, 2 if longo else 1)


_NICK = _campo("nick", "Nick exato na cidade", True, "Nome_Sobrenome")
_MOTIVO = _campo("motivo", "Motivo", False, "Motivo registrado na auditoria")
_CONFIRMAR = _campo("confirmar", "Digite CONFIRMAR para executar", True,
                    "CONFIRMAR")

# acao -> (categoria, rotulo, estilo, somente_fundador, campos|None=leitura)
ACOES_ADMIN = {
    "jogadores": ("cidade", "👥 JOGADORES ONLINE", 1, False, None),
    "cidade": ("cidade", "🏙️ STATUS DA CIDADE", 1, False, None),
    "servidor": ("cidade", "🖥️ STATUS DO SERVIDOR", 1, False, None),
    "relatorios": ("cidade", "📋 RELATÓRIOS /MUSE", 2, False, None),
    "anuncio": ("cidade", "📢 ANÚNCIO NA CIDADE", 3, False,
                [_campo("texto", "Texto do anúncio", True, "", True)]),
    "teleportar": ("cidade", "🌀 TELEPORTAR JOGADOR", 2, False,
                   [_NICK, _campo("destino", "Destino (praca/prefeitura/"
                                  "delegacia/hospital/forum/smt)"), _MOTIVO]),
    "respawn-veiculos": ("cidade", "🚗 RESPAWN VEÍCULOS", 2, False,
                         [_CONFIRMAR]),
    "expulsar": ("punicoes", "👢 EXPULSAR", 2, False, [_NICK, _MOTIVO]),
    "banir": ("punicoes", "🔨 BANIR", 4, False, [_NICK, _MOTIVO]),
    "desbanir": ("punicoes", "✅ DESBANIR", 3, False, [_NICK, _MOTIVO]),
    "cadeia": ("punicoes", "⛓️ CADEIA", 4, False,
               [_NICK, _campo("minutos", "Minutos de cadeia"), _MOTIVO]),
    "soltar": ("punicoes", "🔓 SOLTAR DA CADEIA", 3, False, [_NICK]),
    "mutar": ("punicoes", "🔇 MUTAR", 2, False,
              [_NICK, _campo("minutos", "Minutos de mute"), _MOTIVO]),
    "desmutar": ("punicoes", "🔊 DESMUTAR", 3, False, [_NICK]),
    "congelar": ("punicoes", "🧊 CONGELAR", 2, False, [_NICK, _MOTIVO]),
    "descongelar": ("punicoes", "☀️ DESCONGELAR", 3, False, [_NICK]),
    "curar": ("punicoes", "❤️ CURAR", 3, False, [_NICK]),
    "mensagem-jogador": ("punicoes", "✉️ MENSAGEM AO JOGADOR", 1, False,
                         [_NICK, _campo("texto", "Mensagem", True, "", True)]),
    "jogador": ("conta", "🔎 CONSULTAR JOGADOR", 1, False, [_NICK]),
    "corrigir-nick": ("conta", "✏️ CORRIGIR NICK", 2, True,
                      [_campo("nick_antigo", "Nick atual"),
                       _campo("nick_novo", "Nick novo"), _MOTIVO, _CONFIRMAR]),
    "resetar-senha": ("conta", "🔑 RESETAR SENHA", 4, True,
                      [_NICK, _MOTIVO, _CONFIRMAR]),
    "eco-dinheiro": ("economia", "💵 DAR DINHEIRO", 3, True,
                     [_NICK, _campo("quantidade", "Quantidade"), _MOTIVO,
                      _CONFIRMAR]),
    "eco-coins": ("economia", "🪙 DAR BLESS COINS", 3, True,
                  [_NICK, _campo("quantidade", "Quantidade"), _MOTIVO,
                   _CONFIRMAR]),
    "eco-diamantes": ("economia", "💎 DAR DIAMANTES", 3, True,
                      [_NICK, _campo("quantidade", "Quantidade"), _MOTIVO,
                       _CONFIRMAR]),
    "eco-level": ("economia", "⭐ DEFINIR LEVEL", 2, True,
                  [_NICK, _campo("quantidade", "Level"), _MOTIVO, _CONFIRMAR]),
    "eco-admin": ("economia", "👑 DEFINIR ADMIN", 4, True,
                  [_NICK, _campo("quantidade", "Nível admin 0-6"), _MOTIVO,
                   _CONFIRMAR]),
    "orgs": ("orgs", "🏛️ ORGANIZAÇÕES E LÍDERES", 1, False, None),
    "org-convidar": ("orgs", "➕ CONVIDAR PARA ORG", 3, False,
                     [_NICK, _campo("org", "ID/nome da organização")]),
    "org-remover": ("orgs", "➖ REMOVER DA ORG", 4, False, [_NICK, _MOTIVO]),
    "pedidos": ("loja", "🛒 PEDIDOS AGUARDANDO", 1, False, None),
    "confirmar-pagamento": ("loja", "✅ CONFIRMAR PAGAMENTO", 3, True,
                            [_campo("codigo", "Código do pedido BB-..."),
                             _campo("conferi", "Conferiu no banco? Digite SIM"),
                             _CONFIRMAR]),
    "recusar-pagamento": ("loja", "❌ RECUSAR PAGAMENTO", 4, True,
                          [_campo("codigo", "Código do pedido BB-..."),
                           _MOTIVO, _CONFIRMAR]),
    "recrutamento": ("recrutamento", "📝 STATUS DO RECRUTAMENTO", 1,
                     False, None),
    "candidaturas": ("recrutamento", "👑 CANDIDATURAS A LÍDER", 2,
                     False, None),
    "recrutamento-abrir": ("recrutamento", "🟢 SOLTAR RECRUTAMENTO", 3,
                           True, [_campo("organizacao",
                                         "ID da org/facção (ex.: roxos)")]),
    "recrutamento-fechar": ("recrutamento", "🔴 FECHAR RECRUTAMENTO", 4,
                            True, [_campo("organizacao",
                                          "ID da org/facção (ex.: roxos)")]),
    "tickets": ("tickets_ia", "🎫 TICKETS ABERTOS", 1, False, None),
    "ia-status": ("tickets_ia", "🤖 STATUS DA IA", 2, False, None),
    "ia-punicoes": ("tickets_ia", "⚖️ PUNIÇÕES DA IA", 2, False, None),
    "ponto-relatorio": ("tickets_ia", "🕐 RELATÓRIO DE PONTO", 2, False,
                        None),
    "servidor-status": ("servidor", "🖥️ STATUS DO SERVIDOR", 1, False,
                        None),
    "conecte": ("servidor", "🔌 /conecte — TODOS OS SISTEMAS", 3,
                False, None),
    "reiniciar-servidor": ("servidor", "🔄 REINICIAR SERVIDOR", 4, True,
                           [_CONFIRMAR]),
    "guardia-status": ("manutencao", "🤖 BLESS GUARDIÃ — STATUS", 1,
                       False, None),
    "guardia-bugs": ("manutencao", "🐞 BUGS DA CIDADE", 2, False, None),
    "guardia-varredura": ("manutencao",
                          "🔎 VARREDURA APK/IMAGENS/SONS/COMANDOS", 1,
                          False, None),
    "guardia-atualizar": ("manutencao",
                          "🔄 ATUALIZAR SEM JOGADORES (AVISO 30S)", 3,
                          True,
                          [_campo("descricao",
                                  "O que a atualização muda", True,
                                  "", True), _CONFIRMAR]),
    "guardia-cancelar": ("manutencao", "🛑 CANCELAR ATUALIZAÇÃO", 4,
                         True, [_campo("codigo", "Código ATT-...")]),
    "guardia-resolver-bug": ("manutencao", "✅ RESOLVER BUG", 3, False,
                             [_campo("codigo", "Código BUG-...")]),
    "guardia-relatorio": ("manutencao",
                          "📋 RELATÓRIO AUTOMÁTICO (COLAR LOG)", 1,
                          False,
                          [_campo("log", "Cole o LOG DE ENTRADA",
                                  True, "", True)]),
    "guardia-correcoes": ("manutencao", "🛠️ CORREÇÕES NA FILA", 2,
                          False, None),
    "avisos-cidade": ("avisos", "🔔 AVISOS DA CIDADE (ÚLTIMOS)", 1,
                      False, None),
    "avisos-status": ("avisos", "📥 FILA DE AVISOS / STATUS", 2,
                      False, None),
    "manut-status": ("bot_manutencao",
                     "🛠️ BOT MANUTENÇÃO — STATUS TOTAL", 1, True, None),
    "manut-sistemas": ("bot_manutencao",
                       "⚙️ SISTEMAS DA CIDADE (LISTA)", 2, True, None),
    "manut-historico": ("bot_manutencao",
                        "📜 HISTÓRICO DE OPERAÇÕES", 2, True, None),
    "manut-varredura": ("bot_manutencao",
                        "🔎 IDENTIFICAR BUGS AGORA", 1, True,
                        [_CONFIRMAR]),
    "manut-corrigir-bug": ("bot_manutencao",
                           "🛠️ CORRIGIR BUG — APROVAR OU NÃO", 3,
                           True, None),
    "manut-org-renomear": ("bot_manutencao",
                           "✏️ RENOMEAR ORG/FACÇÃO/MÁFIA", 1, True,
                           [_campo("organizacao",
                                   "ID da org (ex.: roxos)"),
                            _campo("nome_novo", "Nome novo"),
                            _CONFIRMAR]),
    "manut-org-ativar": ("bot_manutencao",
                         "🟢 ATIVAR ORG/FACÇÃO/MÁFIA", 3, True,
                         [_campo("organizacao",
                                 "ID da org (ex.: roxos)"),
                          _CONFIRMAR]),
    "manut-org-desativar": ("bot_manutencao",
                            "🔴 DESATIVAR ORG/FACÇÃO/MÁFIA", 4, True,
                            [_campo("organizacao",
                                    "ID da org (ex.: roxos)"),
                             _campo("nome_exato",
                                    "Digite o NOME EXATO da org"),
                             _CONFIRMAR]),
    "manut-org-criar": ("bot_manutencao",
                        "🆕 CRIAR ORG/FACÇÃO/MÁFIA/FAVELA", 3, True,
                        [_campo("nome_novo", "Nome da nova org"),
                         _campo("tipo",
                                "Tipo: organizacao/faccao/mafia/favela"),
                         _CONFIRMAR]),
    "manut-org-dissolver": ("bot_manutencao",
                            "💥 DISSOLVER ORG/FACÇÃO/MÁFIA", 4, True,
                            [_campo("organizacao",
                                    "ID da org (ex.: roxos)"),
                             _campo("nome_exato",
                                    "Digite o NOME EXATO da org"),
                             _CONFIRMAR]),
    "manut-org-lider": ("bot_manutencao",
                        "👑 TROCAR LÍDER DA ORG", 2, True,
                        [_campo("organizacao",
                                "ID da org (ex.: roxos)"),
                         _campo("nick", "Nick do líder ou NENHUM"),
                         _CONFIRMAR]),
    "manut-sistema-ativar": ("bot_manutencao",
                             "🟢 ATIVAR SISTEMA", 3, True,
                             [_campo("sistema",
                                     "ID do sistema (ex.: tickets)"),
                              _CONFIRMAR]),
    "manut-sistema-desativar": ("bot_manutencao",
                                "🔴 DESATIVAR SISTEMA COM PROBLEMA",
                                4, True,
                                [_campo("sistema",
                                        "ID do sistema (ex.: tickets)"),
                                 _campo("nome_exato",
                                        "Digite o ID EXATO do sistema"),
                                 _CONFIRMAR]),
    "manut-discord-renomear": ("bot_manutencao",
                               "✏️ RENOMEAR CARGO/CANAL DISCORD", 1,
                               True,
                               [_campo("tipo", "cargo ou canal"),
                                _campo("alvo_id", "ID do cargo/canal"),
                                _campo("nome_novo", "Nome novo"),
                                _CONFIRMAR]),
    "manut-discord-criar": ("bot_manutencao",
                            "🆕 CRIAR CARGO/CANAL/CATEGORIA", 3, True,
                            [_campo("tipo",
                                    "cargo, canal ou categoria"),
                             _campo("nome_novo", "Nome"),
                             _CONFIRMAR]),
    "apk-status": ("apk_manutencao",
                   "📱 MANUTENÇÃO APK — STATUS", 1, True, None),
    "apk-varredura": ("apk_manutencao",
                      "🔎 VARREDURA GERAL DOS SISTEMAS", 1, True,
                      [_CONFIRMAR]),
    "apk-bugs": ("apk_manutencao", "🐞 BUGS ABERTOS", 2, True, None),
    "apk-correcoes": ("apk_manutencao",
                      "🛠️ CORREÇÕES NA FILA", 2, True, None),
    "apk-log": ("apk_manutencao",
                "📋 COLAR LOG DO APK", 1, True,
                [_campo("log", "Cole o LOG DE ENTRADA",
                        True, "", True)]),
    "apk-registrar-bug": ("apk_manutencao",
                          "➕ REGISTRAR BUG DE UM SISTEMA", 3, True,
                          [_campo("sistema",
                                  "Sistema: apk/cidade/discord/site/"
                                  "painel/loja_pix/jornal/musica"),
                           _campo("titulo", "Bug em poucas palavras"),
                           _campo("detalhe", "Detalhe do bug",
                                  False, "", True),
                           _campo("severidade",
                                  "baixa/media/alta/critica",
                                  False)]),
    "apk-corrigir": ("apk_manutencao",
                     "✅ CORRIGIR BUG — APROVAR OU NÃO", 3, True,
                     None),
    "apk-atualizacao": ("apk_manutencao",
                        "🔄 PEDIR ATUALIZAÇÃO", 1, True,
                        [_campo("sistema",
                                "Sistema: apk/cidade/discord/site/"
                                "painel/loja_pix/jornal/musica"),
                         _campo("descricao",
                                "O que a atualização muda",
                                True, "", True), _CONFIRMAR]),
    "apk-versao-teste": ("apk_manutencao",
                         "🧪 REGISTRAR VERSÃO DE TESTE", 2, True,
                         [_campo("version_code",
                                 "VersionCode (ex.: 150)"),
                          _campo("version_name",
                                 "VersionName (ex.: build_1.4.5)"),
                          _campo("url",
                                 "Link oficial GitHub (opcional)",
                                 False),
                          _campo("sha256", "SHA-256 (opcional)",
                                 False),
                          _campo("notas", "Notas da versão",
                                 False, "", True)]),
    "apk-confirmar-teste": ("apk_manutencao",
                            "🏙️ CONFIRMAR TESTE NA CIDADE", 3, True,
                            [_campo("codigo",
                                    "Versão (ex.: 149 ou APK-149)"),
                             _campo("entrou",
                                    "Entrou e andou? SIM ou NAO"),
                             _CONFIRMAR]),
    "apk-promover": ("apk_manutencao",
                     "🚀 PROMOVER VERSÃO TESTADA", 3, True,
                     [_campo("codigo", "Versão (ex.: APK-149)"),
                      _CONFIRMAR]),
    "apk-rollback": ("apk_manutencao",
                     "↩️ ROLLBACK DE VERSÃO", 4, True,
                     [_campo("codigo", "Versão (ex.: APK-149)"),
                      _campo("motivo", "Motivo do rollback",
                             False, "", True), _CONFIRMAR]),
    "apk-tarefas": ("apk_manutencao",
                    "📥 TAREFAS ABERTAS", 2, True, None),
    "apk-historico": ("apk_manutencao",
                      "📜 HISTÓRICO DA MANUTENÇÃO APK", 2, True,
                      None),
    "apk-sistemas": ("apk_manutencao",
                     "⚙️ SISTEMAS NESTA PASTA", 2, True, None),
    "uni-status": ("manutencao_unificada",
                   "🧭 STATUS DE TUDO (UNIFICADO)", 1, True, None),
    "uni-conecte": ("manutencao_unificada",
                    "🔌 CONECTE TUDO", 3, True, None),
    "uni-mapa": ("manutencao_unificada",
                 "🗺️ MAPA DE TODOS OS SERVIÇOS", 2, True, None),
    "uni-varredura": ("manutencao_unificada",
                      "🔎 VARREDURA GERAL UNIFICADA", 1, True,
                      [_CONFIRMAR]),
    "uni-bugs": ("manutencao_unificada", "🐞 BUGS ABERTOS", 2, True, None),
    "uni-registrar-bug": ("manutencao_unificada",
                          "➕ REGISTRAR BUG DE UM SERVIÇO", 3, True,
                          [_campo("sistema",
                                  "Serviço: apk/site/cidade/discord/"
                                  "render/github/loja_pix/jornal"),
                           _campo("titulo", "Bug em poucas palavras"),
                           _campo("detalhe", "Detalhe do bug",
                                  False, "", True),
                           _campo("severidade",
                                  "baixa/media/alta/critica", False)]),
    "uni-corrigir": ("manutencao_unificada",
                     "✅ CORRIGIR BUG — APROVAR OU NÃO", 3, True,
                     None),
    "uni-atualizacao": ("manutencao_unificada",
                        "🔄 PEDIR ATUALIZAÇÃO DE UM SERVIÇO", 1, True,
                        [_campo("sistema",
                                "Serviço: apk/site/cidade/discord/"
                                "render/github/loja_pix/jornal"),
                         _campo("descricao", "O que a atualização muda",
                                True, "", True), _CONFIRMAR]),
    "uni-tarefas": ("manutencao_unificada", "📥 TAREFAS ABERTAS", 2,
                    True, None),
    "uni-historico": ("manutencao_unificada",
                      "📜 HISTÓRICO UNIFICADO", 2, True, None),
    "uni-sistema-ativar": ("manutencao_unificada",
                           "🟢 ATIVAR SISTEMA", 3, True,
                           [_campo("sistema", "ID do serviço/sistema"),
                            _CONFIRMAR]),
    "uni-sistema-desativar": ("manutencao_unificada",
                              "🔴 DESATIVAR SISTEMA", 4, True,
                              [_campo("sistema", "ID do serviço/sistema"),
                               _campo("nome_exato",
                                      "Digite o ID EXATO do serviço"),
                               _CONFIRMAR]),
    "uni-testador-rodar": ("manutencao_unificada",
                           "🧪 RODAR TESTADOR_BLESS (ROTA COMPLETA)",
                           3, True, [_CONFIRMAR]),
    "uni-testador-status": ("manutencao_unificada",
                            "🧪 STATUS DO TESTADOR", 2, True, None),
    "uni-testador-historico": ("manutencao_unificada",
                               "🧪 ROTAS DO TESTADOR", 2, True, None),
    "guardia-aprovar-correcao": ("manutencao",
                                 "✅ CORREÇÃO — APROVAR OU NÃO", 3,
                                 True, None),
    "bots-status": ("corretor_bots", "🩺 STATUS DOS BOTS", 1,
                    True, None),
    "bots-diagnosticar": ("corretor_bots",
                          "🔎 DIAGNOSTICAR BOTS", 1, True, None),
    "bots-autocorrigir": ("corretor_bots",
                          "🛠️ AUTOCORRIGIR SEGURO", 3, True,
                          [_campo("reparar_permissoes",
                                  "Reparar canais privados? "
                                  "SIM/NAO", False),
                           _CONFIRMAR]),
    "bots-erros": ("corretor_bots", "🐞 ERROS ABERTOS", 2,
                   True, None),
    "bots-registrar-erro": ("corretor_bots",
                            "➕ REGISTRAR ERRO DE BOT", 3, True,
                            [_campo("bot",
                                    "Bot/sistema: principal/lari/"
                                    "guardia/tickets/musica"),
                             _campo("titulo",
                                    "Erro em poucas palavras"),
                             _campo("detalhe", "Detalhe do erro",
                                    False, "", True),
                             _campo("severidade",
                                    "baixa/media/alta/critica",
                                    False)]),
    "bots-resolver-erro": ("corretor_bots",
                           "✅ RESOLVER ERRO BOT-...", 3, True,
                           [_campo("codigo", "Código BOT-..."),
                            _campo("motivo", "Como resolveu",
                                   False, "", True),
                            _CONFIRMAR]),
    "bots-aprovar-correcao": ("corretor_bots",
                              "✅ CORREÇÃO DOS BOTS — APROVAR OU NÃO",
                              3, True, None),
    "bots-logs": ("corretor_bots", "📜 LOGS DOS BOTS", 2,
                  True, None),
    "bots-historico": ("corretor_bots",
                       "📜 HISTÓRICO DO CORRETOR", 2, True, None),
    "sala-status": ("sala_comando", "🎛️ SALA DE COMANDO — STATUS",
                    1, True, None),
    "sala-por-cargo": ("sala_comando", "📋 COMANDOS POR CARGO",
                       1, True, None),
    "sala-autorizacoes": ("sala_comando", "✅ AUTORIZAÇÕES ATIVAS",
                          3, True, None),
    "sala-solicitacoes": ("sala_comando", "📥 SOLICITAÇÕES PENDENTES",
                          2, True, None),
    "sala-beneficios": ("sala_comando", "🎁 BENEFÍCIOS LIBERÁVEIS",
                        2, True, None),
    "sala-historico": ("sala_comando", "📜 HISTÓRICO AUTORIZAÇÕES",
                       2, True, None),
}
CATEGORIAS_ADMIN = [
    ("cidade", "🏙️ CIDADE E SERVIDOR", "JOGADORES, ANÚNCIO, TELEPORTE E STATUS"),
    ("punicoes", "🚔 PUNIÇÕES", "EXPULSAR, BANIR, CADEIA, MUTE E CONGELAR"),
    ("conta", "👤 CONTA DO JOGADOR", "CONSULTAR, CORRIGIR NICK E RESETAR SENHA"),
    ("economia", "💰 ECONOMIA", "DINHEIRO, COINS, DIAMANTES, LEVEL E ADMIN"),
    ("orgs", "🏛️ ORGANIZAÇÕES", "LÍDERES, CONVIDAR E REMOVER MEMBRO"),
    ("loja", "🛒 LOJA PIX", "PEDIDOS, CONFIRMAR E RECUSAR PAGAMENTO"),
    ("recrutamento", "📝 RECRUTAMENTO", "SOLTAR, FECHAR E ANÚNCIOS DE LÍDERES"),
    ("tickets_ia", "🎫 TICKETS, IA E PONTO", "FILA, IA MODERADORA E HORAS"),
    ("servidor", "🖥️ SERVIDOR", "STATUS E REINICIAR COM CONFIRMAÇÃO"),
    ("avisos", "🔔 AVISOS DA CIDADE",
     "TUDO QUE ACONTECE NA CIDADE, SEM SPAM"),
    ("manutencao", "🤖 BLESS GUARDIÃ",
     "BUGS, VARREDURA E ATUALIZAÇÃO SEM JOGADORES"),
    ("bot_manutencao", "🛠️ BOT MANUTENÇÃO — FUNDADOR",
     "ACESSO TOTAL: BUGS, ORGS, FACÇÕES, MÁFIAS, SISTEMAS, CARGOS"),
    ("apk_manutencao", "📱 MANUTENÇÃO DO APK — SÓ PAULO",
     "ATUALIZAR E CORRIGIR BUGS DE VÁRIOS SISTEMAS NUM LUGAR SÓ"),
    ("manutencao_unificada", "🧭 MANUTENÇÃO UNIFICADA — SÓ PAULO",
     "APK, SITE, CIDADE E TODOS OS SERVIÇOS INTERLIGADOS"),
    ("corretor_bots", "🩺 CORRETOR DOS BOTS — SÓ PAULO",
     "DIAGNÓSTICO, AUTOCORREÇÃO SEGURA, ERROS E LOGS"),
    ("sala_comando", "🎛️ SALA DE COMANDO — CARGOS E AUTORIZAÇÕES",
     "COMANDOS POR CARGO, LIBERAR COMANDOS E BENEFÍCIOS"),
]


def texto_painel_admin():
    return ("👑 **COMANDOS DA ADMINISTRAÇÃO — NÍVEL ALTO**\n"
            "SOMENTE **FUNDADOR, MASTER, SUB CEO, ADMINISTRADOR E ADMIN**.\n"
            "👇 ESCOLHA A CATEGORIA E TOQUE NO COMANDO. TUDO CLICÁVEL.\n"
            "🔒 AÇÕES SENSÍVEIS SÓ O **FUNDADOR**, COM CONFIRMAÇÃO. "
            "TODA AÇÃO FICA NA AUDITORIA E EM LOGS-ADMIN.")


def componentes_painel_admin(categoria=None):
    linhas = [{"type": 1, "components": [
        {"type": 3, "custom_id": "adm_cat",
         "placeholder": "👑 ESCOLHA A CATEGORIA DE COMANDOS",
         "options": [{"label": rotulo[:100], "value": cid,
                      "description": desc[:100]}
                     for cid, rotulo, desc in CATEGORIAS_ADMIN]}]}]
    if categoria:
        botoes = [{"type": 2, "style": estilo, "label": rotulo[:80],
                   "custom_id": f"adm_act:{acao}"}
                  for acao, (cat, rotulo, estilo, _f, _c)
                  in ACOES_ADMIN.items() if cat == categoria]
        for i in range(0, len(botoes), 5):
            linhas.append({"type": 1, "components": botoes[i:i + 5]})
    return linhas


def _log_admin(texto):
    try:
        _discord_rest("POST", f"/channels/{ADMIN_LOG_CHANNEL_ID}/messages",
                      {"content": texto[:1900],
                       "allowed_mentions": {"parse": []}},
                      "Log administracao nivel alto")
    except Exception:
        pass


bot_manutencao.LOG_ADMIN = _log_admin
# SALA DE COMANDO: comandos por cargo + autorizacoes do Paulo.
sala_comando.AUDITAR = auditar
sala_comando.LOG_ADMIN = _log_admin
sala_comando.EXECUTAR_JOGO = lambda acao, alvo, valor, motivo, autor: \
    painel.executar_acao(acao, alvo, valor, motivo, autor)
instrucoes_ia.AUDITAR = auditar
instrucoes_ia.LOG_ADMIN = _log_admin
instrucoes_ia.RESPONDER_GERAL = ia_discord.responder_pergunta
instrucoes_ia.IA_ORG_TEXTO = lambda org_id: texto_ia_org(org_id)
instrucoes_ia.RECRUTAMENTO_ABERTO = lambda org_id: recrutamento_aberto(org_id)

# MANUTENCAO DO APK: pasta privada do fundador, varios sistemas.
apk_manutencao.GUARDIA = manutencao_ia
apk_manutencao.BOT_MANUTENCAO = bot_manutencao
apk_manutencao.CONECTE = lambda: ia_hub.texto_conecte(
    painel.contexto_ia_hub(), forcar=False)
apk_manutencao.AUDITAR = auditar
apk_manutencao.LOG_ADMIN = _log_admin

# MANUTENCAO UNIFICADA: central privada interligando todos os servicos.
manutencao_unificada.APK = apk_manutencao
manutencao_unificada.BOT = bot_manutencao
manutencao_unificada.GUARDIA = manutencao_ia
manutencao_unificada.CONECTE_DADOS = lambda: ia_hub.conectar_todos(
    painel.contexto_ia_hub(), forcar=True)
manutencao_unificada.CONECTE_TEXTO = lambda: ia_hub.texto_conecte(
    painel.contexto_ia_hub(), forcar=True)
manutencao_unificada.AVISOS = avisos_admin
manutencao_unificada.CORRETOR_BOTS = corretor_bots
manutencao_unificada.AUDITAR = auditar
manutencao_unificada.LOG_ADMIN = _log_admin

# TESTADOR_BLESS: personagem ficticio, rota entrada/cidade/saida.
personagem_testador.CONECTE_DADOS = lambda: ia_hub.conectar_todos(
    painel.contexto_ia_hub(), forcar=True)
personagem_testador.GUARDIA = manutencao_ia
personagem_testador.APK = apk_manutencao
personagem_testador.LOG_ADMIN = _log_admin
personagem_testador.AUDITAR = auditar

# LARI: IA maior, somente ordens do Paulo; manda no bot e nas IAs.
LARI_ORDENS_CHANNEL_ID = os.environ.get(
    "DISCORD_LARI_ORDENS_CHANNEL_ID", "1587168982962544892")
lari.CONECTE_TEXTO = lambda: ia_hub.texto_conecte(
    painel.contexto_ia_hub(), forcar=True)
lari.CONECTE_DADOS = lambda: ia_hub.conectar_todos(
    painel.contexto_ia_hub(), forcar=True)
lari.EXECUTAR_JOGO = lambda acao, alvo, valor, motivo, ator: \
    painel.executar_acao(acao, alvo, valor, motivo, ator)
lari.RESUMO_CIDADE = resumo_texto
lari.BOT_MANUTENCAO = bot_manutencao
lari.GUARDIA = manutencao_ia
lari.APK_MANUTENCAO = apk_manutencao
lari.CORRETOR_BOTS = corretor_bots
lari.AUDITAR = auditar
tila.AUDITAR = auditar
# TILA executor ligado (aprovado pelo Paulo): constroi pacote aprovado
# (skins/mapas/veiculos, correcao de texturas, dialogos) e loga no
# escritorio privado dela. Nunca instala/publica sozinha.
tila.CONSTRUIR = tila_executor.construir
TILA_LOG_CHANNEL_ID = os.environ.get(
    "DISCORD_TILA_LOG_CHANNEL_ID", "1588254380996427836")


def _tila_log_canal(texto):
    if not BOT_TOKEN:
        return
    _discord_rest("POST",
                  f"/channels/{TILA_LOG_CHANNEL_ID}/messages",
                  {"content": texto[:1900],
                   "allowed_mentions": {"parse": []}},
                  "Escritorio da Tila")


tila.LOG_CANAL = _tila_log_canal


def _lari_log_escritorio(texto):
    if not BOT_TOKEN:
        return
    _discord_rest("POST",
                  f"/channels/{LARI_ORDENS_CHANNEL_ID}/messages",
                  {"content": texto[:1900],
                   "allowed_mentions": {"parse": []}},
                  "Escritorio da Lari")


lari.LOG_ESCRITORIO = _lari_log_escritorio
lari.TESTADOR = personagem_testador
# Mensagem comum do Paulo ("Lari, ...", mencao ou escritorio) tambem
# chega na Lari pelo gateway; antes so /lari, botao e modal respondiam.
ia_discord.AO_ORDEM_LARI = lambda ordem, autor_id: (
    lari.executar_ordem(ordem, origem="discord",
                        identidade=str(autor_id),
                        ator=f"discord:{autor_id}"),
    lari.componentes())
personagem_testador.LARI_LOG = _lari_log_escritorio


# CORRETOR DOS BOTS: diagnostico, autocorrecao segura e logs.
# Somente Paulo; codigo/token/intent/cargo nunca mudam sozinhos.
def _corretor_filas():
    filas = {}
    try:
        filas["avisos_admin"] = avisos_admin.status().get(
            "pendentes", 0)
    except Exception:
        pass
    try:
        with db() as con:
            filas["tickets"] = con.execute(
                "SELECT COUNT(*) c FROM tickets_players WHERE "
                "status IN ('ABERTO','EM_ATENDIMENTO') AND "
                "(canal_id IS NULL OR canal_id='' OR "
                "log_publicado_em IS NULL OR "
                "fila_publicada_em IS NULL)").fetchone()["c"]
    except Exception:
        pass
    try:
        filas["redacao_midias"] = midia_publicacao.status().get(
            "pendentes", 0)
    except Exception:
        pass
    return filas


def _corretor_processar_filas():
    return {
        "avisos_admin": processar_avisos_admin_jogo,
        "tickets": processar_fila_tickets_jogo,
        "bate_ponto": processar_fila_ponto_jogo,
        "cartorio": cartorio_justica.processar_fila_jogo,
        "redacao": midia_publicacao.processar_fila,
        "recrutamento": lambda: processar_anuncios_recrutamento(),
    }


def _corretor_religar_workers():
    return {
        "guardia": manutencao_ia.iniciar,
        "tickets": iniciar_sincronizacao_tickets_jogo,
        "avisos_admin": iniciar_sincronizacao_avisos_admin,
        "lari": iniciar_sincronizacao_lari,
        "recrutamento": lambda: iniciar_agendador_recrutamento(),
        "redacao": midia_publicacao.iniciar,
        "jornal": lambda: jornal_bless.iniciar(
            escritor_jogo=(painel.optik_write
                           if painel.OPT_KEY else None)),
    }


def _corretor_reparar_permissoes_privadas():
    """Reaplica privado somente nas categorias privadas conhecidas.

    Nao mexe em canal publico, cargo, token ou intent. Cargo com
    Administrador continua vendo por regra do Discord.
    """
    if not BOT_TOKEN:
        raise ValueError("sem DISCORD_BOT_TOKEN no Render")
    canais = _discord_rest(
        "GET", f"/guilds/{GUILD_ID}/channels",
        motivo="Corretor dos bots: canais privados") or []
    cargos = _discord_rest(
        "GET", f"/guilds/{GUILD_ID}/roles",
        motivo="Corretor dos bots: cargos") or []
    bot = _discord_rest(
        "GET", "/users/@me",
        motivo="Corretor dos bots: bot") or {}
    membro = _discord_rest(
        "GET", f"/guilds/{GUILD_ID}/members/{bot.get('id')}",
        motivo="Corretor dos bots: membro bot") or {}
    nomes_privados = (
        "ARQUIVO DO CRIADOR", "ACESSOS DO PAULO",
        "MANUTENÇÃO DO APK", "MANUTENCAO DO APK",
        "ESCRITÓRIO DA LARI", "ESCRITORIO DA LARI",
        "MANUTENÇÃO UNIFICADA", "MANUTENCAO UNIFICADA",
        "CORRETOR DOS BOTS")
    categorias = {
        str(c["id"]) for c in canais
        if c.get("type") == 4 and any(
            nome in str(c.get("name", "")).upper()
            for nome in nomes_privados)}
    if not categorias:
        return {"canais_reparados": 0,
                "detalhe": "nenhuma categoria privada conhecida"}
    cargos_bot = [str(r) for r in membro.get("roles", [])]
    overwrites = [{
        "id": str(GUILD_ID), "type": 0,
        "allow": "0", "deny": "1024"}]
    if OWNER_ID:
        overwrites.append({
            "id": str(OWNER_ID), "type": 1,
            "allow": "1024", "deny": "0"})
    for cargo in cargos:
        if str(cargo.get("id")) in cargos_bot:
            overwrites.append({
                "id": str(cargo["id"]), "type": 0,
                "allow": "1024", "deny": "0"})
    reparados = 0
    for canal in canais:
        if str(canal.get("id")) not in categorias and \
                str(canal.get("parent_id")) not in categorias:
            continue
        _discord_rest(
            "PATCH", f"/channels/{canal['id']}",
            {"permission_overwrites": overwrites},
            "Corretor dos bots: reparar privado")
        reparados += 1
    return {"canais_reparados": reparados,
            "categorias": len(categorias)}


corretor_bots.DISCORD_REST = (
    (lambda metodo, caminho, corpo=None, motivo="Corretor":
     _discord_rest(metodo, caminho, corpo, motivo))
    if BOT_TOKEN else None)
corretor_bots.GUILD_ID = GUILD_ID
corretor_bots.APP_ID = APP_ID
corretor_bots.OWNER_ID = OWNER_ID
corretor_bots.AUDITAR = auditar
corretor_bots.LOG_ADMIN = _log_admin
corretor_bots.GUARDIA = manutencao_ia
corretor_bots.FILAS = _corretor_filas
corretor_bots.PROCESSAR_FILAS = _corretor_processar_filas()
corretor_bots.RELIGAR_WORKERS = _corretor_religar_workers()
corretor_bots.REPARAR_PERMISSOES = lambda: (
    "canais privados reparados: "
    f"{_corretor_reparar_permissoes_privadas()}")
corretor_bots.CONECTE_DADOS = lambda: ia_hub.conectar_todos(
    painel.contexto_ia_hub(), forcar=False)


def _sistema_bloqueado(sistema):
    """BOT MANUTENCAO desligou: sistema para de responder."""
    if bot_manutencao.sistema_ativo(sistema):
        return None
    nome = bot_manutencao.SISTEMAS.get(sistema, sistema)
    return resposta(f"🔴 **{nome}** está desativado pela "
                    "manutenção da cidade. Volte mais tarde.")


def _executar_bot_manutencao(acao, campos, ator):
    """BOT MANUTENCAO: somente fundador (trava em _executar_admin)
    + CONFIRMAR; destrutivas exigem nome exato digitado."""
    if acao == "manut-status":
        return bot_manutencao.texto_status()
    if acao == "manut-sistemas":
        return bot_manutencao.texto_sistemas()
    if acao == "manut-historico":
        return bot_manutencao.texto_historico()
    if acao == "manut-varredura":
        return bot_manutencao.varredura_e_relatorio(ator)
    if acao == "manut-corrigir-bug":
        return bot_manutencao.corrigir_bug(
            str(campos.get("codigo", "")).strip().upper(), ator)
    if acao == "manut-org-renomear":
        return bot_manutencao.org_renomear(
            campos.get("organizacao"), campos.get("nome_novo"), ator)
    if acao == "manut-org-ativar":
        return bot_manutencao.org_ativar(
            campos.get("organizacao"), True, ator)
    if acao in ("manut-org-desativar", "manut-org-dissolver"):
        org = bot_manutencao.resolver_org(campos.get("organizacao"))
        if not org:
            raise ValueError("ORG/FACÇÃO NÃO ENCONTRADA.")
        nome_exato = str(campos.get("nome_exato", "")).strip()
        esperado = bot_manutencao._sem_emoji(org["nome"])
        if nome_exato.lower() != esperado.lower():
            raise ValueError(
                f"NÃO EXECUTADO: digite o nome exato **{esperado}** "
                "para confirmar esta ação destrutiva.")
        if acao == "manut-org-desativar":
            return bot_manutencao.org_ativar(
                campos.get("organizacao"), False, ator)
        return bot_manutencao.org_dissolver(
            campos.get("organizacao"), ator)
    if acao == "manut-org-criar":
        return bot_manutencao.org_criar(
            campos.get("nome_novo"), campos.get("tipo"), ator)
    if acao == "manut-org-lider":
        return bot_manutencao.org_lider(
            campos.get("organizacao"), campos.get("nick"), ator)
    if acao == "manut-sistema-ativar":
        return bot_manutencao.sistema_definir(
            campos.get("sistema"), True, ator)
    if acao == "manut-sistema-desativar":
        sid = bot_manutencao._slug(
            campos.get("sistema")).replace("-", "_")
        if str(campos.get("nome_exato", "")).strip().lower() != sid:
            raise ValueError(
                f"NÃO EXECUTADO: digite o ID exato **{sid}** para "
                "desativar o sistema.")
        return bot_manutencao.sistema_definir(
            campos.get("sistema"), False, ator)
    if acao == "manut-discord-renomear":
        return bot_manutencao.discord_renomear(
            str(campos.get("tipo", "")).strip().lower(),
            campos.get("alvo_id"), campos.get("nome_novo"), ator)
    if acao == "manut-discord-criar":
        return bot_manutencao.discord_criar(
            str(campos.get("tipo", "")).strip().lower(),
            campos.get("nome_novo"), ator)
    raise ValueError("Ação do BOT MANUTENÇÃO não reconhecida.")


def _executar_apk_manutencao(acao, campos, ator):
    """MANUTENCAO DO APK: somente fundador (trava em
    _executar_admin); acoes de escrita pedem CONFIRMAR quando o
    formulario traz o campo."""
    if acao == "apk-status":
        return apk_manutencao.texto_status()
    if acao == "apk-varredura":
        return apk_manutencao.varredura_geral(ator)
    if acao == "apk-bugs":
        return manutencao_ia.texto_bugs()
    if acao == "apk-correcoes":
        return manutencao_ia.texto_relatorio_geral()
    if acao == "apk-log":
        return apk_manutencao.relatorio_log(campos.get("log", ""), ator)
    if acao == "apk-registrar-bug":
        return apk_manutencao.registrar_bug(
            campos.get("sistema"), campos.get("titulo"),
            campos.get("detalhe"), campos.get("severidade"), ator)
    if acao == "apk-corrigir":
        return apk_manutencao.corrigir_bug(campos.get("codigo"), ator)
    if acao == "apk-atualizacao":
        return apk_manutencao.pedir_atualizacao(
            campos.get("sistema"), campos.get("descricao"), ator)
    if acao == "apk-versao-teste":
        return apk_manutencao.registrar_versao_teste(
            campos.get("version_code"), campos.get("version_name"),
            campos.get("url"), campos.get("sha256"),
            campos.get("notas"), ator)
    if acao == "apk-confirmar-teste":
        return apk_manutencao.confirmar_teste(
            campos.get("codigo"), campos.get("entrou"), ator)
    if acao == "apk-promover":
        return apk_manutencao.promover(campos.get("codigo"), ator)
    if acao == "apk-rollback":
        return apk_manutencao.rollback(
            campos.get("codigo"), campos.get("motivo"), ator)
    if acao == "apk-tarefas":
        return apk_manutencao.texto_tarefas()
    if acao == "apk-historico":
        return apk_manutencao.texto_historico()
    if acao == "apk-sistemas":
        return apk_manutencao.texto_sistemas()
    raise ValueError("Ação da manutenção do APK não reconhecida.")


def _executar_unificada(acao, campos, ator):
    """MANUTENCAO UNIFICADA: somente fundador (trava em _executar_admin)."""
    if acao == "uni-status":
        return manutencao_unificada.texto_status(ator)
    if acao == "uni-conecte":
        return manutencao_unificada.texto_conecte(ator)
    if acao == "uni-mapa":
        return manutencao_unificada.texto_mapa()
    if acao == "uni-varredura":
        return manutencao_unificada.varredura(ator)
    if acao == "uni-bugs":
        return manutencao_ia.texto_bugs()
    if acao == "uni-registrar-bug":
        return manutencao_unificada.registrar_bug(
            campos.get("sistema"), campos.get("titulo"),
            campos.get("detalhe"), campos.get("severidade"), ator)
    if acao == "uni-corrigir":
        return manutencao_unificada.corrigir(campos.get("codigo"), ator)
    if acao == "uni-atualizacao":
        return manutencao_unificada.pedir_atualizacao(
            campos.get("sistema"), campos.get("descricao"), ator)
    if acao == "uni-tarefas":
        return manutencao_unificada.texto_tarefas()
    if acao == "uni-historico":
        return manutencao_unificada.texto_historico()
    if acao == "uni-testador-rodar":
        return personagem_testador.executar_rota(ator)
    if acao == "uni-testador-status":
        return personagem_testador.texto_status()
    if acao == "uni-testador-historico":
        return personagem_testador.texto_historico()
    if acao in ("uni-sistema-ativar", "uni-sistema-desativar"):
        sid = manutencao_unificada._servico(campos.get("sistema"))
        if acao == "uni-sistema-desativar" and \
                str(campos.get("nome_exato", "")).strip().lower() != sid:
            raise ValueError(
                f"NÃO EXECUTADO: digite o ID exato **{sid}** para "
                "desativar o sistema.")
        return manutencao_unificada.sistema_definir(
            sid, acao == "uni-sistema-ativar", ator)
    raise ValueError("Ação da manutenção unificada não reconhecida.")


def _executar_corretor_bots(acao, campos, ator):
    if acao == "bots-status":
        return corretor_bots.texto_status()
    if acao == "bots-diagnosticar":
        return corretor_bots.texto_diagnostico(ator)
    if acao == "bots-autocorrigir":
        reparar = str(campos.get(
            "reparar_permissoes", "")).strip().upper() == "SIM"
        return corretor_bots.autocorrigir(
            ator, confirmar=reparar)
    if acao == "bots-erros":
        return corretor_bots.texto_erros()
    if acao == "bots-registrar-erro":
        return corretor_bots.registrar_erro_manual(
            campos.get("bot", "principal"),
            campos.get("titulo", ""),
            campos.get("detalhe", ""),
            campos.get("severidade") or "media",
            ator)
    if acao == "bots-resolver-erro":
        erro = corretor_bots.resolver_erro(
            campos.get("codigo", ""),
            campos.get("motivo", "") or "resolvido pelo Paulo",
            ator)
        return f"✅ Erro `{erro['codigo']}` resolvido."
    if acao == "bots-aprovar-correcao":
        cor = corretor_bots.aprovar_correcao(
            campos.get("codigo", ""), ator)
        return (f"✅ Correção `{cor['codigo']}` aprovada: "
                f"{cor['status'].replace('_', ' ')}.")
    if acao == "bots-logs":
        return corretor_bots.texto_logs()
    if acao == "bots-historico":
        return corretor_bots.texto_historico()
    raise ValueError("Ação do corretor dos bots não reconhecida.")


def _executar_admin(acao, campos, interacao):
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    ator = f"discord:{user.get('id')}"
    _cat, rotulo, _estilo, so_fundador, _campos = ACOES_ADMIN[acao]
    if not eh_paulo(interacao):
        return resposta("🔒 SOMENTE O PAULO, DONO DO BLESS BRASIL, "
                        "DÁ ORDENS AO BOT.")
    if so_fundador and not eh_fundador(interacao):
        return resposta(f"🔒 **{rotulo}** — SOMENTE O FUNDADOR EXECUTA "
                        "ESTA AÇÃO.")
    if campos.get("confirmar") is not None and \
            str(campos["confirmar"]).strip().upper() != "CONFIRMAR":
        return resposta("⚠️ NÃO EXECUTADO: DIGITE **CONFIRMAR** NO "
                        "FORMULÁRIO PARA VALER.")
    try:
        if acao in ("jogadores", "cidade", "servidor", "servidor-status",
                    "relatorios", "orgs"):
            tipo = {"servidor-status": "servidor"}.get(acao, acao)
            return resposta(resumo_texto(tipo))
        if acao == "conecte":
            auditar(ator, "conecte", "todos os sistemas")
            return resposta(ia_hub.texto_conecte(
                painel.contexto_ia_hub(), forcar=True))
        if acao.startswith("manut-"):
            return resposta(_executar_bot_manutencao(
                acao, campos, ator))
        if acao.startswith("apk-"):
            return resposta(_executar_apk_manutencao(
                acao, campos, ator),
                components=apk_manutencao.componentes())
        if acao.startswith("uni-"):
            return resposta(_executar_unificada(acao, campos, ator),
                            components=manutencao_unificada.componentes())
        if acao.startswith("bots-"):
            return resposta(
                _executar_corretor_bots(acao, campos, ator),
                components=corretor_bots.componentes())
        if acao.startswith("sala-"):
            textos_sala = {
                "sala-status": lambda: sala_comando.texto_status(
                    member, user),
                "sala-por-cargo": sala_comando.texto_por_cargo,
                "sala-autorizacoes": sala_comando.texto_autorizacoes,
                "sala-solicitacoes": sala_comando.texto_solicitacoes,
                "sala-beneficios": sala_comando.texto_beneficios,
                "sala-historico": sala_comando.texto_historico,
            }
            return resposta(textos_sala[acao](),
                            components=sala_comando.componentes(
                                paulo=True))
        if acao == "avisos-cidade":
            return resposta(avisos_admin.texto_ultimos())
        if acao == "avisos-status":
            st = avisos_admin.status()
            return resposta(
                "🔔 **CENTRAL DE AVISOS DA ADMINISTRAÇÃO**\n"
                f"• Eventos registrados: {st['registrados']}\n"
                f"• Mensagens aguardando envio: {st['pendentes']}\n"
                f"• Infos agrupadas p/ resumo: {st['infos_agrupadas']}\n"
                "Urgentes/importantes saem agrupados; info vira resumo "
                "a cada 5 min. No jogo: `/avisosadmin` ou menu `/staff`.")
        if acao == "guardia-status":
            return resposta(manutencao_ia.texto_status(),
                            components=manutencao_ia.componentes())
        if acao == "guardia-bugs":
            return resposta(manutencao_ia.texto_bugs())
        if acao == "guardia-varredura":
            r = manutencao_ia.varredura()
            return resposta("🔎 " + r["resumo"] + "\n\n"
                            + manutencao_ia.texto_bugs())
        if acao == "guardia-atualizar":
            codigo = manutencao_ia.enfileirar_atualizacao(
                campos.get("descricao", ""), ator)
            resultado = (f"Atualização `{codigo}` na fila da "
                         f"{manutencao_ia.NOME}: sai sozinha quando a "
                         "cidade esvaziar, com aviso de "
                         f"{manutencao_ia.AVISO_SEG}s no Discord e na "
                         "cidade.")
        elif acao == "guardia-cancelar":
            if not manutencao_ia.cancelar_atualizacao(
                    campos.get("codigo", "")):
                return resposta("Atualização não encontrada na fila.")
            resultado = "Atualização cancelada."
        elif acao == "guardia-relatorio":
            r = manutencao_ia.gerar_relatorio_entrada(
                campos.get("log", ""))
            return resposta(manutencao_ia.texto_relatorio_entrada(r))
        elif acao == "guardia-correcoes":
            return resposta(manutencao_ia.texto_relatorio_geral())
        elif acao == "guardia-aprovar-correcao":
            cor = manutencao_ia.aprovar_correcao(
                campos.get("codigo", ""), ator)
            if not cor:
                return resposta("Correção não encontrada.")
            resultado = (f"Correção `{cor['codigo']}` aprovada: "
                         f"{cor['status'].replace('_', ' ')}.")
        elif acao == "guardia-resolver-bug":
            if not manutencao_ia.resolver_bug(campos.get("codigo", ""),
                                              ator):
                return resposta("Bug não encontrado.")
            resultado = "Bug marcado como resolvido."
        elif acao == "tickets":
            return resposta(texto_tickets_abertos())
        elif acao == "ia-status":
            return resposta(ia_discord.texto_status())
        elif acao == "ia-punicoes":
            return resposta(ia_discord.texto_punicoes())
        elif acao == "ponto-relatorio":
            return resposta(bate_ponto.texto_relatorio("semana", None))
        elif acao == "recrutamento":
            return resposta(texto_recrutamento_status())
        elif acao == "candidaturas":
            return resposta(texto_candidaturas_lider())
        elif acao == "pedidos":
            with db() as con:
                rows = con.execute(
                    "SELECT * FROM pedidos_manuais "
                    "WHERE status='aguardando_confirmacao' "
                    "ORDER BY criado_em DESC LIMIT 20").fetchall()
            if not rows:
                return resposta("Nenhum pedido aguardando confirmacao.")
            return resposta("**Pedidos aguardando confirmacao**\n" + "\n".join(
                f"• `{r['id']}` {r['produto_nome']} — {r['nick']} — "
                f"{dinheiro(r['valor_centavos'])}" for r in rows))
        elif acao == "jogador":
            nick = str(campos.get("nick", ""))
            dados = painel.resumo()
            contas = (dados.get("sqlite") or {}).get("contas") or []
            conta = next((c for c in contas
                          if c["nome"].lower() == nick.lower()), None)
            if not conta:
                return resposta("Conta nao encontrada no espelho.")
            seguro = {k: v for k, v in conta.items()
                      if not painel.SENSIVEL.search(k)}
            return resposta("**Jogador**\n" + "\n".join(
                f"• {k}: {v}" for k, v in seguro.items()))
        elif acao == "confirmar-pagamento":
            if str(campos.get("conferi", "")).strip().upper() != "SIM":
                return resposta("So confirme depois de conferir o Pix no "
                                "banco: digite SIM. Comprovante nao libera.")
            row, msg = confirmar_pedido(
                str(campos.get("codigo", "")).strip().upper(), ator)
            resultado = f"Pedido **{row['id']}** ({row['produto_nome']} " \
                        f"para **{row['nick']}**): {msg}."
        elif acao == "recusar-pagamento":
            row = recusar_pedido(str(campos.get("codigo", "")).strip().upper(),
                                 ator, campos.get("motivo", ""))
            resultado = f"Pedido **{row['id']}** recusado. Nada foi liberado."
        elif acao in ("recrutamento-abrir", "recrutamento-fechar"):
            org_id = str(campos.get("organizacao", "")).strip()
            abrir = acao.endswith("abrir")
            item = definir_recrutamento(org_id, aberto=abrir,
                                        anunciar=abrir, ator=ator)
            if abrir:
                processar_anuncios_recrutamento()
            resultado = (f"{'🟢 RECRUTAMENTO SOLTO' if abrir else '🔴 RECRUTAMENTO FECHADO'}"
                         f" — **{item['nome']}**")
        elif acao == "reiniciar-servidor":
            r = painel.executar_acao("reiniciar_servidor", "", "", "", ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        elif acao == "corrigir-nick":
            r = painel.executar_acao("corrigir_nick",
                                     campos.get("nick_antigo"),
                                     campos.get("nick_novo"),
                                     campos.get("motivo", ""), ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        elif acao == "resetar-senha":
            r = painel.executar_acao("resetar_senha", campos.get("nick"),
                                     "", campos.get("motivo", ""), ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        elif acao.startswith("eco-"):
            tipo = {"eco-dinheiro": "dar_dinheiro", "eco-coins": "dar_coins",
                    "eco-diamantes": "dar_diamantes",
                    "eco-level": "set_level",
                    "eco-admin": "set_admin"}[acao]
            r = painel.executar_acao(tipo, campos.get("nick"),
                                     campos.get("quantidade"),
                                     campos.get("motivo", ""), ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        elif acao == "anuncio":
            texto = str(campos.get("texto", ""))[:160]
            r = painel.executar_acao("anuncio", "", texto, "", ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        elif acao in ADMIN_ACOES:
            valor = campos.get("minutos", campos.get(
                "destino", campos.get("org", campos.get("texto", ""))))
            r = painel.executar_acao(ADMIN_ACOES[acao],
                                     campos.get("nick", ""), valor,
                                     campos.get("motivo", ""), ator)
            resultado = r.get("msg", "")
            if not r.get("ok"):
                return resposta("⚠️ " + resultado)
        else:
            return resposta("Ação de administração não reconhecida.")
    except ValueError as exc:
        return resposta("⚠️ " + str(exc))
    except Exception as exc:
        auditar(ator, "erro_admin", f"{acao} {type(exc).__name__}")
        try:
            corretor_bots.registrar_erro(
                "principal", f"Erro na ação admin {acao}",
                f"{type(exc).__name__}: {exc}", "alta",
                ator=ator)
        except Exception:
            pass
        return resposta("⚠️ Erro interno registrado no 🩺 "
                        "CORRETOR DOS BOTS. Nada foi liberado.")
    auditar(ator, f"admin:{acao}",
            str(campos.get("nick") or campos.get("codigo") or "")[:80])
    _log_admin(f"👑 **{rotulo}** por <@{user.get('id')}> — {resultado}")
    return resposta("✅ " + resultado)


# Pedido do Paulo (2027-01-01): decisao de correcao somente
# Aprovar/Nao aprovar, um clique, sem formulario, sem digitar
# codigo COR-... e sem CONFIRMAR. O assunto vai explicado antes
# dos botoes, com impacto de aprovar e de nao aprovar.
ACOES_DECISAO_COR = ("manut-corrigir-bug", "apk-corrigir",
                     "uni-corrigir", "guardia-aprovar-correcao")


def _botoes_decisao(prefixo, codigo):
    return {"type": 1, "components": [
        {"type": 2, "style": 3, "label": f"✅ Aprovar {codigo}",
         "custom_id": f"{prefixo}:aprovar:{codigo}"},
        {"type": 2, "style": 4, "label": f"❌ Não aprovar {codigo}",
         "custom_id": f"{prefixo}:nao:{codigo}"}]}


def resposta_decisao_correcoes(tipo="cor"):
    """Lista correcoes esperando decisao, explicadas, com botoes."""
    if tipo == "cbot":
        pendentes = corretor_bots.correcoes_aguardando_aprovacao(5)
        titulo = "🩺 **CORREÇÕES DOS BOTS — APROVAR OU NÃO**"
        prefixo = "cbot_decisao"
        impacto = ("✅ **Se aprovar:** a correção entra na fila de "
                   "execução dos bots.\n❌ **Se não aprovar:** a "
                   "correção é cancelada e nada muda nos bots.")
    else:
        pendentes = manutencao_ia.correcoes_aguardando_aprovacao(5)
        titulo = "📱 **MANUTENÇÃO DOS APKS — CORREÇÕES PARA DECIDIR**"
        prefixo = "cor_decisao"
        impacto = ("✅ **Se aprovar:** a correção é liberada para "
                   "gerar build de teste e atualização segura na "
                   "fila (cidade vazia, com aviso); nada é publicado "
                   "para os jogadores sem seu teste na cidade.\n"
                   "❌ **Se não aprovar:** a correção é cancelada, "
                   "nada é gerado nem publicado e o bug continua na "
                   "fila para outra solução.")
    if not pendentes:
        return resposta(
            titulo + "\n\n✅ Nenhuma correção esperando decisão "
            "agora. Quando uma correção de bug ficar pronta, ela "
            "aparece aqui explicada, só para tocar em Aprovar ou "
            "Não aprovar.")
    linhas = [titulo, "",
              "É só tocar em **Aprovar** ou **Não aprovar** em cada "
              "correção. Sem formulário, sem digitar código.", ""]
    componentes = []
    for cor in pendentes:
        linhas.append(
            f"🛠️ `{cor['codigo']}` — {cor['descricao'][:220]}\n"
            f"Tipo: {str(cor.get('tipo') or '').replace('_', ' ')} · "
            f"risco: {cor.get('risco') or 'medio'}")
        componentes.append(_botoes_decisao(prefixo, cor["codigo"]))
    linhas += ["", impacto]
    return resposta("\n".join(linhas)[:1950],
                    components=componentes)


def decidir_correcao(interacao, tipo, aprovar, codigo):
    """Um clique do Paulo decide a correcao COR/CBOT."""
    if not eh_paulo(interacao):
        return resposta("🔒 SOMENTE O PAULO DECIDE CORREÇÃO: "
                        "APROVAR OU NÃO APROVAR.")
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    ator = f"discord:{user.get('id')}"
    codigo = str(codigo or "").strip().upper()
    try:
        if tipo == "cbot":
            cor = (corretor_bots.aprovar_correcao(codigo, ator)
                   if aprovar else
                   corretor_bots.recusar_correcao(codigo, ator))
            auditar(ator, "cbot_decisao", codigo)
            return resposta(
                f"{'✅ Aprovada' if aprovar else '❌ Não aprovada'} "
                f"`{cor['codigo']}` em um clique — "
                f"{cor['status'].replace('_', ' ')}.")
        atual = manutencao_ia.buscar_correcao(codigo)
        if not atual:
            return resposta("⚠️ Correção não encontrada na fila.")
        if atual["status"] != "aguardando_aprovacao_fundador":
            return resposta(
                f"⚠️ `{codigo}` já foi decidida: "
                f"{atual['status'].replace('_', ' ')}.")
        if aprovar:
            resultado = apk_manutencao.corrigir_bug(codigo, ator)
            auditar(ator, "cor_decisao_aprovar", codigo)
            return resposta("✅ **Aprovada em um clique.**\n"
                            + resultado)
        cor = manutencao_ia.recusar_correcao(codigo, ator)
        auditar(ator, "cor_decisao_nao_aprovar", codigo)
        return resposta(
            f"❌ **Não aprovada em um clique.** `{cor['codigo']}` "
            "cancelada: nada foi gerado nem publicado e o bug "
            "continua na fila para outra solução.")
    except ValueError as exc:
        return resposta("⚠️ " + str(exc))


def modal_admin(acao):
    _cat, rotulo, _estilo, _fund, campos = ACOES_ADMIN[acao]
    return {"type": 9, "data": {
        "title": rotulo[:45], "custom_id": f"adm_modal:{acao}",
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": rotulo_c[:45],
            "style": estilo, "required": obrigatorio,
            "max_length": 4000 if estilo == 2 else 100,
            "placeholder": dica[:100]}]}
            for cid, rotulo_c, obrigatorio, dica, estilo in campos]}}


def tratar_admin_componente(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    if not eh_admin_alto(interacao):
        return resposta("🔒 SOMENTE O PAULO, DONO DO BLESS BRASIL, "
                        "DÁ ORDENS AO BOT.")
    if custom == "adm_cat":
        valores = interacao.get("data", {}).get("values") or []
        categoria = valores[0] if valores else None
        rotulo = next((r for cid, r, _d in CATEGORIAS_ADMIN
                       if cid == categoria), "")
        return resposta(texto_painel_admin() + f"\n\n**{rotulo}** — "
                        "TOQUE NO COMANDO:",
                        components=componentes_painel_admin(categoria))
    if custom.startswith("adm_act:"):
        acao = custom.split(":", 1)[1]
        if acao not in ACOES_ADMIN:
            return resposta("Comando de administração não reconhecido.")
        if acao in ACOES_DECISAO_COR:
            return resposta_decisao_correcoes("cor")
        if acao == "bots-aprovar-correcao":
            return resposta_decisao_correcoes("cbot")
        if ACOES_ADMIN[acao][4] is None:
            return _executar_admin(acao, {}, interacao)
        return modal_admin(acao)
    return resposta("Botao nao reconhecido.")


def tratar_admin_modal(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    if not eh_admin_alto(interacao):
        return resposta("🔒 SOMENTE O PAULO, DONO DO BLESS BRASIL, "
                        "DÁ ORDENS AO BOT.")
    if acao not in ACOES_ADMIN:
        return resposta("Formulario nao reconhecido.")
    campos = {}
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            campos[comp.get("custom_id", "")] = \
                str(comp.get("value", "")).strip()
    return _executar_admin(acao, campos, interacao)


def _comando_documentos(interacao, opts, user):
    """Administração puxa documentos/ficha do player no Discord.

    Resposta sempre privada (ephemeral), números mascarados, toda
    consulta auditada com protocolo BBR-DOC. Fundador é exceção:
    só o próprio Paulo puxa a ficha dele."""
    acao = str(opts.get("acao") or "ajuda")
    if acao == "ajuda":
        return resposta(
            "🪪 **Documentos do player — administração**\n"
            "`/documentos acao:puxar nick:Nome_Sobrenome` — ficha completa "
            "(documentos fictícios, vínculos site/Discord/jogo, organização/"
            "líder, processos).\n"
            "`/documentos acao:vinculados busca:trecho` — lista de players "
            "vinculados nos 3 sistemas.\n"
            "`/documentos acao:auditoria` — últimas consultas (quem puxou "
            "quem, com protocolo).\n"
            "🔒 Só administração. Resposta privada, número mascarado "
            "(completo só no painel). Fundador é exceção: só ele puxa a "
            "própria ficha.")
    cargos = _cargos_staff_streamer(interacao)
    if not cargos:
        return resposta("🔒 Só a administração (Paulo/admin) puxa "
                        "documentos de player.")
    papel = "fundador" if "fundador" in cargos else "administrador"
    quem = user.get("username") or str(user.get("id"))
    try:
        if acao == "puxar":
            ficha = documentos_admin.puxar(
                str(opts.get("nick") or ""), quem, papel)
            return resposta(documentos_admin.texto_ficha(ficha))
        if acao == "vinculados":
            dados = documentos_admin.lista_vinculados(
                quem, papel, busca=str(opts.get("busca") or ""))
            return resposta(documentos_admin.texto_vinculados(dados)
                            + f"\nConsulta `{dados['protocolo_consulta']}`")
        if acao == "auditoria":
            linhas = ["🧾 **Auditoria de consultas de documentos**"]
            for a in documentos_admin.auditoria(15):
                linhas.append(
                    f"• `{a.get('protocolo')}` {a.get('quem')} "
                    f"({a.get('papel')}) → {a.get('alvo')} · "
                    f"{a.get('resultado')} · {documentos_admin._data(a.get('criado_em'))}")
            return resposta("\n".join(linhas)[:1900])
    except documentos_admin.ErroDocumentos as exc:
        return resposta(f"⚠️ {exc.mensagem}")
    return resposta("⚠️ Ação não reconhecida. Use `acao:ajuda`.")


def tratar_comando(interacao):
    nome = interacao.get("data", {}).get("name", "")
    opts = opcoes(interacao)
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    ator = f"discord:{user.get('id')}"
    if nome == "conecte":
        if not eh_admin_alto(interacao):
            return resposta("🔒 O **/conecte** É SOMENTE DO PAULO.")
        auditar(ator, "conecte", "todos os sistemas")
        return resposta(ia_hub.texto_conecte(
            painel.contexto_ia_hub(), forcar=True))
    if nome == "chave":
        if not eh_paulo(interacao):
            return resposta("🔒 O **/chave** É SOMENTE DO PAULO.")
        return _resposta_chave(_chaves_cmds().handle_command(
            user.get("id"), str(opts.get("acao") or "ajuda"),
            str(opts.get("tipo") or "")), interacao)
    if nome == "streamer":
        return _comando_streamer(interacao, opts, user)
    if nome == "live":
        return _comando_live(interacao, opts, user)
    if nome == "documentos":
        return _comando_documentos(interacao, opts, user)
    if nome == "tila":
        if not eh_admin_alto(interacao):
            return resposta("🔒 A **TILA** SÓ OBEDECE À ADMINISTRAÇÃO "
                            "ALTA (PAULO).")
        return resposta(tila.executar(
            str(opts.get("acao") or "ajuda"),
            texto=str(opts.get("texto") or ""),
            protocolo=str(opts.get("protocolo") or ""),
            identidade=str(user.get("id")), ator=ator),
            components=tila.componentes())
    if nome == "lari":
        if not eh_paulo(interacao):
            return resposta("🔒 A **LARI** SÓ OBEDECE AO PAULO.")
        ordem = str(opts.get("ordem") or "").strip()
        if not ordem:
            return resposta(lari.texto_ajuda(),
                            components=lari.componentes())
        return resposta(lari.executar_ordem(
            ordem, origem="discord", identidade=str(user.get("id")),
            ator=ator), components=lari.componentes())
    if nome in ("doacao-registrar", "doacao-confirmar", "doacao-meta",
                "doacoes"):
        # Doacoes: registrar fica pendente (nada anunciado); so a
        # confirmacao da staff, apos conferir o recebimento, anuncia
        # no canal de doacoes. Nunca CPF/comprovante/dado pessoal.
        if nome == "doacoes":
            return resposta("💜 **DOACOES — BLESS BRASIL**\n"
                            + doacoes.texto_total_ranking(),
                            ephemeral=False)
        if not pode_varredura(interacao):
            return resposta("🔒 Doacoes sao registradas/confirmadas "
                            "somente pelo FUNDADOR/equipe admin.")
        try:
            if nome == "doacao-registrar":
                d = doacoes.registrar(
                    opts.get("nick"), opts.get("valor"),
                    bool(opts.get("anonima")), ator)
                auditar(ator, "doacao_registrar", d["codigo"])
                return resposta(
                    f"🧾 Doacao registrada como **pendente**: "
                    f"`{d['codigo']}` — {d['nick']} — "
                    f"{doacoes.formatar_reais(d['valor_centavos'])}"
                    f"{' (anonima)' if d['anonima'] else ''}.\n"
                    "Confira o recebimento e use "
                    f"`/doacao-confirmar codigo:{d['codigo']}` "
                    "para anunciar no canal de doacoes.")
            if nome == "doacao-confirmar":
                r = doacoes.confirmar(opts.get("codigo"), ator)
                auditar(ator, "doacao_confirmar", r["codigo"])
                if r["ja_confirmada"]:
                    return resposta(f"ℹ️ `{r['codigo']}` ja estava "
                                    "confirmada; nao anunciei de novo.")
                return resposta(f"✅ Doacao `{r['codigo']}` confirmada "
                                "e anunciada no canal 💜・doacoes.")
            meta = doacoes.definir_meta(opts.get("valor"))
            auditar(ator, "doacao_meta", str(meta))
            return resposta("🎯 Meta de doacoes definida: "
                            + doacoes.formatar_reais(meta))
        except (ValueError, RuntimeError) as exc:
            return resposta(f"⚠️ {exc}")
    if nome == "economia-cidade" or (
            nome == "economia" and not opts.get("tipo")):
        return resposta(economia.texto_discord(), ephemeral=False)
    if nome in ("lojas", "postos", "preco-combustivel"):
        tipo = "posto" if nome in ("postos", "preco-combustivel") else "loja"
        return resposta(lojas_postos.texto_discord(tipo), ephemeral=False)
    if nome == "manutencao":
        if not pode_varredura(interacao):
            return resposta("🔒 A varredura é do FUNDADOR/equipe admin.")
        # Varredura completa: APK (update.json/download), site/sons,
        # log do servidor, comandos e canais dos 3 Discords.
        try:
            r = manutencao_ia.varredura()
            cabecalho = "🔎 " + r["resumo"] + "\n" + manutencao_ia.texto_bugs() + "\n\n"
        except Exception as exc:
            cabecalho = f"⚠️ Varredura do APK falhou: {type(exc).__name__}\n\n"
        return resposta((cabecalho + ia_discord.varrer_bugs_manutencao(
            quem=f"IA Manutenção (pedido de {user.get('username')})"))[:1900])
    if nome in ("moderadora", "atendimento",
                "organizacoes", "bless-news", "ia-loja"):
        nomes_ia = {"moderadora": "IA Moderadora",
                    "manutencao": "IA Manutenção",
                    "atendimento": "IA Atendimento",
                    "organizacoes": "IA Organizações",
                    "bless-news": "IA Bless News", "ia-loja": "IA Loja"}
        pergunta = str(opts.get("pergunta") or "").strip()
        return resposta(
            f"🤖 **{nomes_ia[nome]} — BLESS BRASIL**\n"
            + (f"Recebi: {pergunta}\n" if pergunta else "")
            + "Estou ativa neste Discord. Escreva sua pergunta no canal "
              "da minha área ou toque nos botões de ticket/recrutamento.\n"
              "Criador: Dggames")
    if nome in ("menu", "inicio", "ajuda"):
        return resposta(texto_menu_principal(), components=componentes_menu())
    if nome in ("guardia", "guardia-bugs", "guardia-varredura",
                "guardia-atualizar", "guardia-cancelar",
                "guardia-resolver-bug", "guardia-relatorio",
                "guardia-correcoes", "guardia-aprovar-correcao"):
        if not eh_admin_alto(interacao):
            return resposta("🔒 A BLESS GUARDIÃ SÓ OBEDECE AO PAULO.")
        if nome == "guardia":
            return resposta(manutencao_ia.texto_status(),
                            components=manutencao_ia.componentes())
        if nome == "guardia-bugs":
            return resposta(manutencao_ia.texto_bugs())
        if nome == "guardia-relatorio":
            if opts.get("log"):
                r = manutencao_ia.gerar_relatorio_entrada(opts["log"])
                return resposta(
                    manutencao_ia.texto_relatorio_entrada(r))
            return resposta(manutencao_ia.texto_relatorio_geral())
        if nome == "guardia-correcoes":
            return resposta(manutencao_ia.texto_relatorio_geral())
        if nome == "guardia-aprovar-correcao":
            if not eh_fundador(interacao):
                return resposta("🔒 SOMENTE O PAULO DECIDE "
                                "CORREÇÃO.")
            return resposta_decisao_correcoes("cor")
        if nome == "guardia-varredura":
            r = manutencao_ia.varredura()
            return resposta("🔎 " + r["resumo"] + "\n\n"
                            + manutencao_ia.texto_bugs())
        if not eh_fundador(interacao) and nome in (
                "guardia-atualizar", "guardia-cancelar"):
            return resposta("🔒 SOMENTE O FUNDADOR ENFILEIRA/CANCELA "
                            "ATUALIZAÇÃO AUTOMÁTICA.")
        if nome == "guardia-atualizar":
            if str(opts.get("confirmar", "")).strip().upper() != "CONFIRMAR":
                return resposta("Digite CONFIRMAR para enfileirar.")
            codigo = manutencao_ia.enfileirar_atualizacao(
                opts.get("descricao", ""), ator)
            auditar(ator, "guardia_atualizar", codigo)
            return resposta(f"🔄 `{codigo}` na fila: aplica sozinha "
                            "com a cidade vazia, aviso de "
                            f"{manutencao_ia.AVISO_SEG}s antes no "
                            "Discord (@here) e na cidade.")
        if nome == "guardia-cancelar":
            ok = manutencao_ia.cancelar_atualizacao(opts.get("codigo", ""))
            return resposta("🛑 Cancelada." if ok else "Não encontrada.")
        ok = manutencao_ia.resolver_bug(opts.get("codigo", ""), ator)
        return resposta("✅ Bug resolvido." if ok else "Bug não encontrado.")
    if nome == "admin-comandos":
        if not eh_admin_alto(interacao):
            return resposta("🔒 SOMENTE O PAULO USA ESTE ESPAÇO.")
        return resposta(texto_painel_admin(),
                        components=componentes_painel_admin())


    if nome in ("tocar", "fila", "agora", "pular", "pausar", "continuar",
                "parar-musica", "volume", "sair-spotify"):
        bloqueio = _sistema_bloqueado("musica")
        if bloqueio:
            return bloqueio
        guild_id = str(interacao.get("guild_id") or GUILD_ID)
        try:
            if nome == "tocar":
                quem = (member.get("nick") or user.get("global_name")
                        or user.get("username") or "jogador")
                return resposta(musica_discord.pedir(
                    guild_id, user.get("id"), quem,
                    estacao=opts.get("estacao"), link=opts.get("link")))
            if nome in ("fila", "agora"):
                return resposta(musica_discord.sala(guild_id).texto())
            if nome == "pular":
                return resposta(musica_discord.pular(guild_id))
            if nome == "pausar":
                return resposta(musica_discord.pausar(guild_id))
            if nome == "continuar":
                return resposta(musica_discord.continuar(guild_id))
            if nome == "parar-musica":
                return resposta(musica_discord.parar(guild_id))
            if nome == "sair-spotify":
                return resposta(musica_discord.parar(guild_id, sair=True))
            return resposta(musica_discord.definir_volume(
                guild_id, opts.get("volume")))
        except ValueError as exc:
            return resposta("⚠️ " + str(exc))
    if nome in ("redacao", "publicar-materia"):
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO PUBLICA MATÉRIA PELO BOT.")
        if nome == "redacao":
            return resposta(midia_publicacao.texto_redacao(),
                            components=midia_publicacao.componentes_redacao())
        try:
            materia = midia_publicacao.publicar_materia(
                str(opts.get("bot") or ""), opts.get("titulo"),
                opts.get("texto"), opts.get("participantes"),
                autor_id=user.get("id"),
                autor_nome=nick_membro(member, user))
        except ValueError as exc:
            return resposta("⚠️ " + str(exc))
        bot_midia = midia_publicacao.BOTS[materia["bot"]]
        auditar(ator, "publicar_materia",
                f"{materia['codigo']} {materia['bot']}")
        if materia["publicado"]:
            return resposta(
                f"📣 **MATÉRIA PUBLICADA — `{materia['codigo']}`**\n"
                f"{bot_midia['nome']} ({bot_midia['apelido']}) em "
                f"<#{materia['canal_id']}> com **@here** e os "
                "participantes creditados.")
        return resposta(
            f"🕐 **MATÉRIA NA FILA — `{materia['codigo']}`**\n"
            f"{bot_midia['nome']} ({bot_midia['apelido']}): sai em "
            f"<#{materia['canal_id']}> com **@here** assim que o token "
            "do bot estiver ativo no servidor do painel.")
    if nome == "jornal":
        bloqueio = _sistema_bloqueado("jornal")
        if bloqueio:
            return bloqueio
        edicao = jornal_bless.edicao_atual()
        payload = jornal_bless.payload_discord(edicao)
        return resposta(payload["content"].replace("@here\n", ""),
                        ephemeral=False, embeds=payload["embeds"])
    if nome == "jornal-publicar":
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO PUBLICA O JORNAL PELO BOT.")
        resultado = jornal_bless.publicar(
            escritor_jogo=painel.optik_write if painel.OPT_KEY else None,
            forcar=bool(opts.get("forcar")))
        return resposta(
            f"🗞️ JORNAL BLESS BRASIL Nº {resultado['numero']} "
            f"({resultado['data']}): Discord="
            f"{'publicado' if resultado['discord'] else 'aguardando token'}"
            f" • Jogo={'sincronizado' if resultado['jogo'] else 'pendente'}"
            " • Site=publicado.")
    if nome == "ponto":
        return resposta(texto_painel_ponto(), components=botoes_ponto())
    if nome in ("ponto-entrar", "ponto-sair", "ponto-pausa", "ponto-status"):
        acao = nome.split("-", 1)[1]
        return acao_ponto(acao, member, user, opts.get("organizacao"))
    if nome == "ponto-relatorio":
        roles = {str(r) for r in member.get("roles", [])}
        org_id = opts.get("organizacao")
        if not eh_paulo(interacao):
            return resposta(bate_ponto.texto_status(nick_membro(member, user)))
        return resposta(bate_ponto.texto_relatorio(
            opts.get("periodo") or "semana", org_id))
    if nome == "ticket":
        bloqueio = _sistema_bloqueado("tickets")
        if bloqueio:
            return bloqueio
        return resposta(texto_painel_ticket(), components=botoes_ticket())
    if nome == "meu-ticket":
        codigo = str(opts.get("codigo", "")).strip().upper()
        with db() as con:
            row = con.execute("SELECT * FROM tickets_players WHERE id=?",
                              (codigo,)).fetchone()
        if not row or str(row["discord_user_id"]) != str(user.get("id")):
            return resposta("TICKET NÃO ENCONTRADO PARA VOCÊ.")
        return resposta(
            f"🎫 {protocolo_texto(row)} {TIPOS_TICKET[row['tipo']][0]} — "
            f"**{row['status']}** · PRIORIDADE **{row['prioridade']}**"
            + (f" · <#{row['canal_id']}>" if row["canal_id"] else ""))
    if nome in ("tickets", "ticket-fechar", "ticket-reivindicar",
                "ticket-perguntar"):
        if not eh_equipe_interacao(interacao):
            return resposta("🔒 SOMENTE O PAULO VÊ E FECHA TICKETS.")
        if nome == "tickets":
            return resposta(texto_tickets_abertos())
        if nome == "ticket-reivindicar":
            try:
                row = reivindicar_ticket(opts.get("codigo"), user)
            except ValueError as exc:
                return resposta(str(exc))
            return resposta(
                f"🙋 **VOCÊ REIVINDICOU** {protocolo_texto(row)} — "
                f"{TIPOS_TICKET[row['tipo']][0]} de **{row['nick']}**."
                + (f" Atenda em <#{row['canal_id']}>" if row["canal_id"]
                   else ""))
        if nome == "ticket-perguntar":
            try:
                row = perguntar_ticket(opts.get("codigo"),
                                       opts.get("pergunta"), user)
            except ValueError as exc:
                return resposta(str(exc))
            return resposta(
                f"❓ Pergunta enviada no {protocolo_texto(row)}. "
                "A resposta do jogador entra no log dos superiores.")
        try:
            _row, msg = fechar_ticket(opts.get("codigo"), ator)
        except ValueError as exc:
            return resposta(str(exc))
        return resposta(f"🔒 `{str(opts.get('codigo','')).upper()}` — {msg}")
    if nome in ("loja", "catalogo"):
        return resposta(texto_loja(), ephemeral=False)
    if nome == "comprar":
        bloqueio = _sistema_bloqueado("loja_pix")
        if bloqueio:
            return bloqueio
        try:
            pedido_id, prod = criar_pedido(opts.get("produto"), opts.get("nick"),
                                           user.get("id"))
            return resposta_pedido(pedido_id, prod, opts.get("nick"))
        except ValueError as exc:
            return resposta(str(exc))
    if nome == "pedido":
        codigo = str(opts.get("codigo", "")).strip().upper()
        with db() as con:
            row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                              (codigo,)).fetchone()
        if not row:
            return resposta("Pedido nao encontrado.")
        if row["provedor"] == "stone" and row["status"] == "aguardando_confirmacao":
            try:
                row, _ = reconciliar_pedido_stone(row["id"])
            except Exception:
                pass
        if (row["status"] == "aguardando_confirmacao"
                and row["provedor"] == "pix_direto" and row["qr_code"]):
            prod = produto(row["produto_id"]) or {
                "nome": row["produto_nome"],
                "preco_centavos": row["valor_centavos"]}
            return resposta_pedido(row["id"], prod, row["nick"])
        return resposta(f"Pedido **{row['id']}**: {row['produto_nome']} para "
                        f"**{row['nick']}** — status **{row['status']}**.")

    if nome == "streamer-codigo":
        try:
            codigo, nick = escolher_codigo_promo(user, opts.get("codigo"))
        except ValueError as exc:
            return resposta(str(exc))
        return resposta(
            f"🎁 **CÓDIGO PROMOCIONAL CRIADO: `{codigo}`** (STREAMER {nick})\n"
            "JOGADOR NOVO USA NO JOGO COM **/usarcodigo " + codigo + "** OU "
            "NO DISCORD COM `/codigo-usar`. JOGANDO **5 HORAS**, OS PRÊMIOS "
            "LIBERAM **1 POR VEZ**: 1H R$10 MIL EM MÃOS → 2H R$10 MIL "
            "NA CONTA PIX → 3H +1 LEVEL → 5H 1 CARRO.\n"
            "VOCÊ GANHA **+10 DIAMANTES** POR CÓDIGO ATIVADO E COMISSÃO "
            "NAS COMPRAS DOS CONVIDADOS: **BRONZE 5–9% · PRATA 10–14% · "
            "OURO 15–20%**, +1 PONTO POR NÍVEL E **+1 DIAMANTE** A CADA "
            "AUMENTO DE PORCENTAGEM. VEJA `/streamer-nivel`.")
    if nome == "codigo-usar":
        try:
            promo = usar_codigo_promo(user, opts.get("nick"),
                                      opts.get("codigo"))
        except ValueError as exc:
            return resposta(str(exc))
        return resposta(
            f"🎁 **CÓDIGO ATIVADO — {str(opts.get('codigo')).upper()}** DO "
            f"STREAMER **{promo['streamer_nick']}**\nJOGUE **5 HORAS** NA "
            "CIDADE: OS PRÊMIOS LIBERAM **1 POR VEZ** (1H, 2H, 3H E 5H), "
            "RESGATE COM **/premio** "
            "DENTRO DO JOGO. PROGRESSO: `/codigo-progresso`. O STREAMER "
            "GANHOU **+10 DIAMANTES** POR ESTA ATIVAÇÃO.")
    if nome == "streamer-nivel":
        nick_opt = str(opts.get("nick") or "").strip()
        stats = (stats_streamer(nick=nick_opt) if nick_opt else
                 stats_streamer(discord_user_id=user.get("id")))
        return resposta(texto_streamer_nivel(stats))
    if nome == "codigo-progresso":
        return resposta(texto_codigo_progresso(opts.get("nick")))
    if nome == "streamer-cadastro":
        try:
            codigo, analise = criar_cadastro_streamer(
                opts.get("nick"), opts.get("link"), member)
        except ValueError as exc:
            return resposta(str(exc))
        if not analise["ok"]:
            return resposta(
                f"❌ **REPROVADO PELA IA — `{codigo}` (NOTA {analise['nota']}/100)**\n"
                + "\n".join("• " + m for m in analise["motivos"])
                + "\nMANDE O LINK REAL DO SEU CANAL, COM O NOME IGUAL AO "
                  "PERSONAGEM, E TENTE DE NOVO.")
        ia_discord._postar_log(
            f"📺 **STREAMER** `{codigo}` <@{user.get('id')}> — "
            f"{opts.get('nick')} nota IA {analise['nota']}/100 "
            f"({analise['plataforma']}). EQUIPE: `/streamer-aprovar`.")
        return resposta(
            f"✅ **LINK CONFERIDO PELA IA — `{codigo}` (NOTA {analise['nota']}/100)**\n"
            "AGUARDE A EQUIPE APROVAR: VOCÊ RECEBE O CARGO ➤ STREAMER E O "
            "ANÚNCIO COM SEU PERFIL. DEPOIS, ANUNCIE LIVE COM `/live-avisar` "
            "E DENTRO DO JOGO COM **/live**.")
    if nome in ("streamers", "streamer-aprovar"):
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO APROVA STREAMERS.")
        if nome == "streamers":
            with db() as con:
                rows = con.execute(
                    "SELECT * FROM streamers_cadastro ORDER BY criado_em DESC "
                    "LIMIT 10").fetchall()
            if not rows:
                return resposta("NENHUM CADASTRO DE STREAMER.")
            return resposta("**📺 STREAMERS**\n" + "\n".join(
                f"• `{r['id']}` **{r['nick']}** {r['plataforma']} nota "
                f"{r['nota_ia']}/100 | {r['status']}" for r in rows))
        try:
            row, msg = aprovar_streamer(opts.get("codigo"), ator)
        except ValueError as exc:
            return resposta("⚠️ " + str(exc))
        return resposta(f"✅ `{row['id']}` — {msg}")
    if nome == "live-avisar":
        try:
            row = anunciar_live(user, opts.get("link", ""))
        except ValueError as exc:
            return resposta(str(exc))
        except Exception as exc:
            return resposta(f"⚠️ NÃO CONSEGUI ANUNCIAR ({type(exc).__name__}).")
        return resposta(f"🔴 **LIVE ANUNCIADA, {row['nick']}!** @here NO "
                        "CANAL DE LIVES AO VIVO.")
    if nome == "cadastro":
        try:
            codigo, confere, nome_discord, nome_org = criar_cadastro(
                opts.get("nick"), str(opts.get("organizacao", "")), member,
                leis_rp=opts.get("leis_rp") is True)
        except ValueError as exc:
            return resposta(str(exc))
        if not confere:
            return resposta(
                f"⚠️ **CADASTRO SEGURADO — `{codigo}`**\n"
                f"SEU PERSONAGEM: **{opts.get('nick')}** · SEU NOME NO "
                f"DISCORD: **{nome_discord}**\n"
                "A IA SÓ LIBERA O ACESSO SE O NOME DO DISCORD FOR **IGUAL "
                "AO PERSONAGEM DO JOGO**. TROQUE SEU APELIDO NESTE SERVIDOR "
                f"PARA **{opts.get('nick')}** E FAÇA `/cadastro` DE NOVO.")
        ia_discord._postar_log(
            f"📋 **CADASTRO** `{codigo}` <@{user.get('id')}> — "
            f"{opts.get('nick')} → {nome_org} (nome ✅ leis RP ✅). "
            "EQUIPE: `/cadastro-aprovar`.")
        return resposta(
            f"✅ **CADASTRO ENVIADO — `{codigo}`**\n"
            f"PERSONAGEM **{opts.get('nick')}** = NOME NO DISCORD ✅\n"
            f"ORGANIZAÇÃO/FACÇÃO: **{nome_org}**\n"
            "LEIS RP ACEITAS ✅\n"
            "AGUARDE A EQUIPE APROVAR: VOCÊ RECEBE ✅ **VERIFICADO** + "
            "CARGO DA ORGANIZAÇÃO, LÊ O GERAL E O CANAL PRIVADO DOS "
            "MEMBROS. LEMBRETE: MANTENHA O NOME DO "
            "DISCORD IGUAL AO DO PERSONAGEM.")
    if nome in ("cadastros", "cadastro-aprovar"):
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO APROVA CADASTROS.")
        if nome == "cadastros":
            return resposta(texto_cadastros())
        try:
            row, msg = aprovar_cadastro(opts.get("codigo"), ator)
        except ValueError as exc:
            return resposta("⚠️ " + str(exc))
        return resposta(f"✅ `{row['id']}` — {msg}")
    if nome == "apelar":
        try:
            row = ia_discord.registrar_apelo(
                opts.get("codigo"), user.get("id"), opts.get("motivo", ""))
        except ValueError as exc:
            return resposta(str(exc))
        ia_discord._postar_log(
            f"⚖️ **APELO** `{row['id']}` <@{user.get('id')}> — "
            f"{str(opts.get('motivo', ''))[:300]}")
        return resposta(f"⚖️ **APELO REGISTRADO — `{row['id']}`**\n"
                        "A EQUIPE VAI REVISAR E TE RESPONDE NO DISCORD.")
    if nome in ("ia-status", "ia-punicoes"):
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO VÊ A IA MODERADORA.")
        return resposta(ia_discord.texto_status() if nome == "ia-status"
                        else ia_discord.texto_punicoes())
    if nome == "candidaturas-lider":
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO VÊ AS CANDIDATURAS.")
        if str(interacao.get("channel_id")) != RECRUIT_ANALYSIS_CHANNEL_ID:
            return resposta("USE ESTE COMANDO NO CANAL PRIVADO DE ANÁLISE DE LÍDERES.")
        return resposta(texto_candidaturas_lider())

    if nome in ("recrutamento-org", "formulario-lider"):
        registro = rede_por_guild(interacao.get("guild_id"))
        org_id = (registro or {}).get("organizacao_id") or opts.get("organizacao")
        if org_id not in ORGANIZACOES_LIDER:
            return resposta("USE NO DISCORD DA ORGANIZAÇÃO OU NO CANAL DE FORMULÁRIOS DO GERAL.")
        if nome == "formulario-lider":
            if not recrutamento_aberto(org_id):
                return resposta("🔴 RECRUTAMENTO FECHADO NO MOMENTO. A IA AVISA AQUI QUANDO ABRIR.")
            return modal_lider(org_id)
        return resposta(texto_ia_org(org_id), components=botoes_ia_org(org_id))
    if nome.startswith("rede-"):
        return tratar_comando_rede(nome, opts, interacao, user, ator)

    # Daqui em diante: somente fundador, no canal privado.
    bloqueio = exigir_fundador(interacao)
    if bloqueio:
        return bloqueio
    try:
        if nome == "painel":
            return resposta("**👑 Painel do Criador**\n"
                            "Jogadores: `/jogadores` • Punicoes: `/banir` `/expulsar` `/cadeia`\n"
                            "Conta: `/corrigir-nick` `/resetar-senha`\n"
                            "Economia: `/economia` • Orgs: `/orgs` `/org-convidar`\n"
                            "Cidade: `/cidade` `/anuncio` • Relatorios: `/relatorios`\n"
                            "Servidor: `/servidor` `/reiniciar-servidor`\n"
                            "Loja: `/pedidos` `/confirmar-pagamento`\n"
                            "IA: `/ia-status` `/ia-punicoes` • Recrutamento: `/recrutamento` `/recrutamento-abrir` "
                            "`/recrutamento-fechar` `/recrutamento-anuncios`\n"
                            "Rede orgs: `/rede-status` `/rede-criar` `/rede-vincular` "
                            "`/rede-configurar` `/rede-sincronizar` `/rede-anunciar`")
        if nome in ("jogadores", "orgs", "relatorios", "servidor", "cidade",
                    "status-cidade"):
            return resposta(resumo_texto(nome))
        if nome == "jogador":
            nick = str(opts.get("nick", ""))
            dados = painel.resumo()
            contas = (dados.get("sqlite") or {}).get("contas") or []
            conta = next((c for c in contas if c["nome"].lower() == nick.lower()), None)
            if not conta:
                return resposta("Conta nao encontrada no espelho.")
            seguro = {k: v for k, v in conta.items()
                      if not painel.SENSIVEL.search(k)}
            return resposta("**Jogador**\n" + "\n".join(
                f"• {k}: {v}" for k, v in seguro.items()))
        if nome == "corrigir-nick":
            if opts.get("confirmar") is not True:
                return resposta("Confirme com `confirmar: True` para corrigir o nick.")
            r = painel.executar_acao("corrigir_nick", opts.get("nick_antigo"),
                                     opts.get("nick_novo"), opts.get("motivo", ""), ator)
            auditar(ator, "corrigir_nick", f"{opts.get('nick_antigo')}->{opts.get('nick_novo')}")
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome == "resetar-senha":
            if opts.get("confirmar") is not True:
                return resposta("Confirme com `confirmar: True`. O jogador cria senha nova "
                                "no proximo login; nenhuma senha e mostrada aqui.")
            r = painel.executar_acao("resetar_senha", opts.get("nick"), "",
                                     opts.get("motivo", ""), ator)
            auditar(ator, "resetar_senha", str(opts.get("nick")))
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome == "economia":
            tipo = {"dinheiro": "dar_dinheiro", "coins": "dar_coins",
                    "diamantes": "dar_diamantes", "level": "set_level",
                    "admin": "set_admin"}.get(str(opts.get("tipo", "")))
            if not tipo:
                return resposta("Tipo invalido: dinheiro, coins, diamantes, level ou admin.")
            if opts.get("confirmar") is not True:
                return resposta("Confirme com `confirmar: True` para mexer na economia.")
            r = painel.executar_acao(tipo, opts.get("nick"), opts.get("quantidade"),
                                     opts.get("motivo", ""), ator)
            auditar(ator, "economia", f"{tipo} {opts.get('nick')} {opts.get('quantidade')}")
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome == "anuncio":
            texto = str(opts.get("texto", ""))[:160]
            r = painel.executar_acao("anuncio", "", texto, "", ator)
            auditar(ator, "anuncio", texto[:80])
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome == "reiniciar-servidor":
            if opts.get("confirmar") is not True:
                return resposta("Confirme com `confirmar: True` para reiniciar.")
            r = painel.executar_acao("reiniciar_servidor", "", "", "", ator)
            auditar(ator, "reiniciar_servidor")
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome in ADMIN_ACOES:
            acao = ADMIN_ACOES[nome]
            valor = opts.get("valor", opts.get("minutos", opts.get("destino",
                        opts.get("org", opts.get("texto", "")))))
            r = painel.executar_acao(acao, opts.get("nick", ""), valor,
                                     opts.get("motivo", ""), ator)
            auditar(ator, acao, str(opts.get("nick", "")))
            return resposta(("✅ " if r.get("ok") else "⚠️ ") + r.get("msg", ""))
        if nome == "pedidos":
            with db() as con:
                rows = con.execute(
                    "SELECT * FROM pedidos_manuais WHERE status='aguardando_confirmacao' "
                    "ORDER BY criado_em DESC LIMIT 20").fetchall()
            if not rows:
                return resposta("Nenhum pedido aguardando confirmacao.")
            return resposta("**Pedidos aguardando confirmacao**\n" + "\n".join(
                f"• `{r['id']}` {r['produto_nome']} — {r['nick']} — "
                f"{dinheiro(r['valor_centavos'])}" for r in rows))
        if nome == "confirmar-pagamento":
            if opts.get("conferi_no_banco") is not True:
                return resposta("So confirme depois de conferir o Pix no banco: "
                                "use `conferi_no_banco: True`. Comprovante nao libera.")
            row, msg = confirmar_pedido(str(opts.get("codigo", "")).strip().upper(), ator)
            return resposta(f"✅ Pedido **{row['id']}** ({row['produto_nome']} para "
                            f"**{row['nick']}**): {msg}.")
        if nome == "recusar-pagamento":
            row = recusar_pedido(str(opts.get("codigo", "")).strip().upper(), ator,
                                 opts.get("motivo", ""))
            return resposta(f"Pedido **{row['id']}** recusado. Nada foi liberado.")
        if nome == "recrutamento":
            return resposta(texto_recrutamento_status())
        if nome in ("recrutamento-abrir", "recrutamento-fechar",
                    "recrutamento-anuncios"):
            org_id = str(opts.get("organizacao", ""))
            if nome == "recrutamento-abrir":
                item = definir_recrutamento(
                    org_id, aberto=True,
                    anunciar=opts.get("anunciar") is not False, ator=ator)
                # primeiro anuncio na hora, se o token ja estiver no Render
                resultado = processar_anuncios_recrutamento()
                extra = ("\n📢 PRIMEIRO ANÚNCIO POSTADO AGORA; OS PRÓXIMOS "
                         "A CADA 30 MINUTOS." if item["id"] in resultado["enviados"]
                         else "\n📢 ANÚNCIO LIGADO: SAI ASSIM QUE O BOT "
                              "TIVER O TOKEN NO RENDER, DEPOIS A CADA 30 MINUTOS."
                         if item["anunciar"] else "")
                return resposta(f"🟢 **RECRUTAMENTO SOLTO — {item['nome']}**{extra}")
            if nome == "recrutamento-fechar":
                item = definir_recrutamento(org_id, aberto=False,
                                            anunciar=False, ator=ator)
                return resposta(f"🔴 **RECRUTAMENTO FECHADO — {item['nome']}**\n"
                                "FORMULÁRIO BLOQUEADO E ANÚNCIOS PARADOS.")
            item = definir_recrutamento(
                org_id, anunciar=opts.get("ligar") is True, ator=ator)
            if item["anunciar"]:
                processar_anuncios_recrutamento()
            return resposta(
                f"{'📢 ANÚNCIO LIGADO' if item['anunciar'] else '🔇 ANÚNCIO DESLIGADO'}"
                f" — **{item['nome']}** (A CADA 30 MINUTOS).")
        if nome in ("cargos", "suporte"):
            return resposta(resumo_texto("orgs" if nome == "cargos" else "relatorios"))
    except ValueError as exc:
        return resposta("⚠️ " + str(exc))
    except Exception as exc:
        auditar(ator, "erro", type(exc).__name__)
        return resposta("⚠️ Erro interno registrado na auditoria. Nada foi liberado.")
    return resposta("Comando nao reconhecido pelo backend do painel.")



def texto_ia_org(org_id):
    nome, tipo = ORGANIZACOES_LIDER[org_id]
    cor, slogan, foco = TEMAS_RECRUTAMENTO[org_id]
    estado = "🟢 ABERTO" if recrutamento_aberto(org_id) else "🔴 FECHADO"
    return (f"🤖 **IA DA ORGANIZAÇÃO — {nome}** ({tipo})\n"
            f"**RECRUTAMENTO DE LÍDER: {estado}**\n"
            f"**{slogan}**\n**MISSÃO:** {foco}\n\n"
            "**3 FASES:** 1) FORMULÁRIO SOBRE O PLAYER · "
            "2) CÓDIGOS Q E LEIS DO RP (90%+ PARA PASSAR) · "
            f"3) PERGUNTAS DE {nome}. DEPOIS: ENTREVISTA NA CALL COM ADMINS.\n"
            "TOQUE NO BOTÃO ABAIXO PARA FAZER O FORMULÁRIO. "
            "OS ANÚNCIOS SAEM NESTE CANAL E NO DISCORD GERAL, COM @here E SEM IP. "
            "NUNCA PAGUE NEM ENVIE SENHA PARA SER LÍDER.")


def botoes_ia_org(org_id):
    return [{"type": 1, "components": [{
        "type": 2, "style": 1, "label": "📝 FAZER FORMULÁRIO DE LÍDER",
        "custom_id": f"lider:{org_id}"}]}]


# ---------------- Recrutamento de lideres ----------------
ORGANIZACOES_LIDER = {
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
}

# Regra do Paulo (APR-1011): so nome, sem ID/codigo. O sistema resolve
# o nome comum da organizacao/faccao por dentro; a chave antiga continua
# aceita por compatibilidade.
APELIDOS_ORGANIZACAO = {
    "pf": "policia-federal", "federal": "policia-federal",
    "eb": "exercito-brasileiro", "exercito": "exercito-brasileiro",
    "hp": "hospital", "hospital central": "hospital",
    "news": "bless-news", "jornal": "bless-news",
    "penal": "policia-penal", "presidio": "policia-penal",
    "transito": "smt",
    "pm": "policia-militar",
    "policia militar": "policia-militar",
    "pmm": "policia-militar-municipal",
    "municipal": "policia-militar-municipal",
    "policia militar municipal": "policia-militar-municipal",
    "linhas aereas": "bless-linhas-aereas", "aeroporto": "bless-linhas-aereas",
    "mafia colina": "mafia-da-colina", "colina": "mafia-da-colina",
    "mafia litoral": "mafia-do-litoral", "litoral": "mafia-do-litoral",
}


def _normalizar_nome(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^a-zA-Z0-9 ]+", " ", texto.lower())
    return " ".join(texto.split())


def resolver_organizacao(nome):
    """Nome comum -> chave interna. Ambiguidade lista opcoes por nome."""
    bruto = str(nome or "").strip()
    if bruto in ORGANIZACOES_LIDER:
        return bruto
    alvo = _normalizar_nome(bruto)
    if not alvo:
        raise ValueError("DIGITE O NOME DA ORGANIZAÇÃO/FACÇÃO.")
    if alvo in APELIDOS_ORGANIZACAO:
        return APELIDOS_ORGANIZACAO[alvo]
    candidatos = []
    for org_id, (nome_org, _tipo) in ORGANIZACOES_LIDER.items():
        formas = {_normalizar_nome(nome_org), _normalizar_nome(org_id)}
        if alvo in formas:
            return org_id
        if any(alvo in f or f in alvo for f in formas):
            candidatos.append(org_id)
    if len(candidatos) == 1:
        return candidatos[0]
    if len(candidatos) > 1:
        opcoes = ", ".join(ORGANIZACOES_LIDER[c][0] for c in candidatos)
        raise ValueError(f"QUAL DELAS, PAULO? {opcoes}. DIGITE O NOME COMPLETO.")
    nomes = ", ".join(n for n, _t in ORGANIZACOES_LIDER.values())
    raise ValueError(f"ORGANIZAÇÃO NÃO ENCONTRADA. NOMES ACEITOS: {nomes}.")

# Tema de anuncio por organizacao/faccao: cor, slogan e foco do cargo.
TEMAS_RECRUTAMENTO = {
    "prefeitura": (0xFFD700, "A CIDADE PRECISA DE UM PREFEITO DE VERDADE",
                   "GOVERNAR A CIDADE, CUIDAR DO CAIXA, DAS OBRAS E DAS ORGANIZAÇÕES."),
    "policia-federal": (0x1B3A6B, "A LEI FEDERAL ESTÁ RECRUTANDO LÍDER",
                        "COMANDAR A DELEGACIA, AS OPERAÇÕES E A ORDEM NA CIDADE."),
    "exercito-brasileiro": (0x2E7D32, "O EXÉRCITO BRASILEIRO PROCURA UM COMANDANTE",
                            "COMANDAR A BASE, A TROPA E A DEFESA DA CIDADE."),
    "hospital": (0xE53935, "O HOSPITAL CENTRAL PRECISA DE UM LÍDER",
                 "ORGANIZAR A EQUIPE MÉDICA E SALVAR VIDAS TODOS OS DIAS."),
    "bless-news": (0xFB8C00, "A BLESS NEWS ESTÁ ATRÁS DE UM DIRETOR",
                 "COMANDAR AS NOTÍCIAS, AS REPORTAGENS E OS ANÚNCIOS DA CIDADE."),
    "policia-penal": (0x424242, "A POLÍCIA PENAL PROCURA UM LÍDER FIRME",
                      "CUIDAR DO PRESÍDIO, DAS ESCOLTAS E DA DISCIPLINA DOS PRESOS."),
    "smt": (0xF9A825, "A SMT ESTÁ RECRUTANDO LÍDER DE TRÂNSITO",
            "ORGANIZAR O TRÂNSITO, AS MULTAS E OS SEMÁFOROS — SEM ARMA, COM AUTORIDADE."),
    "policia-militar-municipal": (0x283593, "A POLÍCIA MILITAR MUNICIPAL PROCURA COMANDANTE",
                                  "PATRULHAR AS RUAS, CUIDAR DAS CÂMERAS E PROTEGER A PRAÇA."),
    "policia-militar": (0x1E40AF, "A POLÍCIA MILITAR PROCURA COMANDANTE",
                        "PATRULHAMENTO OSTENSIVO COM HIERARQUIA [PM] SOLDADO A CORONEL, CORPORAÇÃO PAGA E CORES PMDF."),
    "bless-linhas-aereas": (0x29B6F6, "A BLESS LINHAS AÉREAS PROCURA UM LÍDER",
                            "COMANDAR OS VOOS, A TRIPULAÇÃO E AS PASSAGENS DA CIDADE."),
    "roxos": (0x8E24AA, "OS ROXOS ESTÃO ATRÁS DE UM LÍDER DE RESPEITO",
              "COMANDAR A FAVELA, MANTER A TROPA UNIDA E O TERRITÓRIO ROXO FORTE."),
    "verdes": (0x43A047, "OS VERDES PROCURAM UM LÍDER DE RESPEITO",
               "COMANDAR A FAVELA, MANTER A TROPA UNIDA E O TERRITÓRIO VERDE FORTE."),
    "mafia-da-colina": (0x212121, "A MÁFIA DA COLINA PROCURA UM CHEFE",
                        "COMANDAR A FAMÍLIA COM RESPEITO, ORGANIZAÇÃO E DISCRIÇÃO."),
    "mafia-do-litoral": (0x1565C0, "A MÁFIA DO LITORAL PROCURA UM CHEFE",
                         "COMANDAR A FAMÍLIA DO PORTO COM RESPEITO E ORGANIZAÇÃO."),
}


def recrutamento_status():
    """Estado de cada org/faccao. Padrao: formulario ABERTO (como ja
    estava) e anuncio automatico DESLIGADO ate o fundador soltar."""
    with db() as con:
        rows = {r["organizacao_id"]: r for r in con.execute(
            "SELECT * FROM recrutamento_config")}
    status = []
    for org_id, (nome, tipo) in ORGANIZACOES_LIDER.items():
        row = rows.get(org_id)
        status.append({
            "id": org_id, "nome": nome, "tipo": tipo,
            "aberto": bool(row["aberto"]) if row else True,
            "anunciar": bool(row["anunciar"]) if row else False,
            "ultimo_anuncio": row["ultimo_anuncio"] if row else None,
            "intervalo_seg": RECRUTAMENTO_INTERVALO_SEG,
        })
    return status


def recrutamento_aberto(org_id):
    try:
        org_id = resolver_organizacao(org_id)
    except ValueError:
        return False
    item = next((i for i in recrutamento_status() if i["id"] == org_id), None)
    return bool(item and item["aberto"])


def definir_recrutamento(org_id, aberto=None, anunciar=None, ator="painel"):
    org_id = resolver_organizacao(org_id)
    atual = next(i for i in recrutamento_status() if i["id"] == org_id)
    novo_aberto = atual["aberto"] if aberto is None else bool(aberto)
    novo_anunciar = atual["anunciar"] if anunciar is None else bool(anunciar)
    if novo_anunciar and not novo_aberto:
        raise ValueError("ABRA O RECRUTAMENTO ANTES DE LIGAR O ANÚNCIO.")
    # Ao soltar (ligar anuncio), o primeiro anuncio sai ja: zera o relogio.
    ultimo = atual["ultimo_anuncio"]
    if novo_anunciar and not atual["anunciar"]:
        ultimo = None
    with db() as con:
        con.execute(
            "INSERT INTO recrutamento_config(organizacao_id,aberto,anunciar,"
            "ultimo_anuncio,atualizado_por,atualizado_em) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(organizacao_id) DO UPDATE SET aberto=excluded.aberto,"
            "anunciar=excluded.anunciar,ultimo_anuncio=excluded.ultimo_anuncio,"
            "atualizado_por=excluded.atualizado_por,"
            "atualizado_em=excluded.atualizado_em",
            (org_id, int(novo_aberto), int(novo_anunciar), ultimo,
             str(ator)[:80], int(time.time())))
    auditar(ator, "recrutamento_config",
            f"{org_id} aberto={novo_aberto} anunciar={novo_anunciar}")
    return next(i for i in recrutamento_status() if i["id"] == org_id)


def sanitizar_anuncio(payload):
    """Regra do Paulo: TODO anuncio no Discord sai com @here e SEM IP
    (o APK ja entra direto). Remove IP:porta de qualquer texto e garante
    o @here com mencao liberada."""
    ip = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b")
    def limpar(valor):
        if isinstance(valor, str):
            return ip.sub("", valor).replace("  ", " ").strip()
        if isinstance(valor, list):
            return [limpar(v) for v in valor]
        if isinstance(valor, dict):
            return {k: limpar(v) for k, v in valor.items()}
        return valor
    payload = limpar(payload)
    conteudo = str(payload.get("content") or "")
    if "@here" not in conteudo:
        payload["content"] = ("@here " + conteudo).strip()
    payload["allowed_mentions"] = {"parse": ["everyone"]}
    return payload


def anuncio_recrutamento_payload(org_id):
    nome, tipo = ORGANIZACOES_LIDER[org_id]
    cor, slogan, foco = TEMAS_RECRUTAMENTO[org_id]
    link = f"https://discord.com/channels/{GUILD_ID}/{FORMULARIOS_CHANNEL_ID}"
    return {
        "content": "@here",
        "allowed_mentions": {"parse": ["everyone"]},
        "embeds": [{
            "title": f"📝 RECRUTAMENTO DE LÍDER ABERTO — {nome}",
            "description": (
                f"**{slogan}**\n\n"
                f"**CARGO:** LÍDER — {nome} ({tipo})\n"
                f"**MISSÃO:** {foco}\n\n"
                "**RECRUTAMENTO EM 3 FASES DE PERGUNTAS**\n"
                f"**FASE 1 — SOBRE O PLAYER:** TOQUE NO BOTÃO ABAIXO, ABRA "
                f"<#{FORMULARIOS_CHANNEL_ID}> E TOQUE NO BOTÃO **{nome}**.\n"
                "**FASE 2 — CÓDIGOS Q E LEIS DO RP:** 10 PERGUNTAS, "
                "**90% OU MAIS PARA PASSAR**.\n"
                f"**FASE 3 — {nome}:** PERGUNTAS DA ORGANIZAÇÃO/FACÇÃO "
                "DA SUA CANDIDATURA.\n"
                "**DEPOIS DAS 3 FASES:** ENTREVISTA NA CALL COM OS ADMINS.\n\n"
                "⚠️ NUNCA PAGUE E NUNCA ENVIE SENHA PARA SER LÍDER. "
                "A DECISÃO FINAL É DO FUNDADOR."),
            "color": cor,
            "footer": {"text": "📰 BLESS NEWS • BLESS BRASIL ROLEPLAY • RECRUTAMENTO DE LÍDERES"},
        }],
        "components": [{"type": 1, "components": [{
            "type": 2, "style": 5, "label": "📝 FAZER MINHA CANDIDATURA",
            "url": link}]}],
    }


def _postar_anuncio_discord(payload):
    if not BOT_TOKEN:
        raise ValueError("DISCORD_BOT_TOKEN nao configurado no backend")
    token = BOT_TOKEN if BOT_TOKEN.startswith("Bot ") else "Bot " + BOT_TOKEN
    payload = sanitizar_anuncio(payload)
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{ANUNCIOS_CHANNEL_ID}/messages",
        data=json.dumps(payload, ensure_ascii=False).encode(), method="POST")
    req.add_header("Authorization", token)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read() or b"{}")


def processar_anuncios_recrutamento(agora=None, poster=None):
    """Anuncia cada org/faccao solta a cada 30 min. So marca o
    horario depois que o Discord aceita; sem token, nao marca e
    tenta de novo quando o token entrar."""
    agora = int(agora or time.time())
    poster = poster or _postar_anuncio_discord
    enviados, erros = [], []
    for item in recrutamento_status():
        if not (item["aberto"] and item["anunciar"]):
            continue
        ultimo = item["ultimo_anuncio"] or 0
        if agora - ultimo < RECRUTAMENTO_INTERVALO_SEG:
            continue
        try:
            poster(anuncio_recrutamento_payload(item["id"]))
            # IA da org anuncia tambem no Discord da organizacao (rede).
            try:
                registro = rede_registro(item["id"])
                canal = (registro or {}).get("canais", {}).get("recrutamento")
                if canal and BOT_TOKEN:
                    _discord_rest("POST", f"/channels/{canal}/messages",
                                  sanitizar_anuncio(
                                      anuncio_recrutamento_payload(item["id"])),
                                  "IA org: anuncio recrutamento")
            except Exception:
                pass
        except Exception as exc:
            erros.append({"id": item["id"], "erro": type(exc).__name__})
            continue
        with db() as con:
            con.execute(
                "UPDATE recrutamento_config SET ultimo_anuncio=? "
                "WHERE organizacao_id=?", (agora, item["id"]))
        auditar("sistema", "recrutamento_anuncio", item["id"])
        enviados.append(item["id"])
    return {"enviados": enviados, "erros": erros,
            "bot_token_configurado": bool(BOT_TOKEN)}


_AGENDADOR_INICIADO = False


def registrar_comandos_doacoes():
    """Registra /doacao-* e /doacoes na guild principal, sem apagar
    comandos existentes (POST individual so dos que faltam)."""
    def opt(nome, desc, tipo=3, obrig=True):
        return {"name": nome, "description": desc[:100], "type": tipo,
                "required": obrig}

    comandos = [
        {"name": "doacao-registrar", "type": 1, "dm_permission": False,
         "default_member_permissions": "32",
         "description": "Staff: registra doacao pendente (nao anuncia)",
         "options": [opt("nick", "Nick do doador"),
                     opt("valor", "Valor em reais", tipo=10),
                     opt("anonima", "Anunciar sem nick", tipo=5,
                         obrig=False)]},
        {"name": "doacao-confirmar", "type": 1, "dm_permission": False,
         "default_member_permissions": "32",
         "description": "Staff: confirma recebimento e anuncia a doacao",
         "options": [opt("codigo", "Codigo BBR-DOA-XXXXXX")]},
        {"name": "doacao-meta", "type": 1, "dm_permission": False,
         "default_member_permissions": "32",
         "description": "Staff: define a meta de doacoes em reais",
         "options": [opt("valor", "Meta em reais (0 apaga)", tipo=10)]},
        {"name": "lojas", "type": 1, "dm_permission": False,
         "description": "Lojas da cidade: donos, precos e promocoes"},
        {"name": "postos", "type": 1, "dm_permission": False,
         "description": "Postos: preco do litro, lavagem e donos"},
        {"name": "preco-combustivel", "type": 1, "dm_permission": False,
         "description": "Preco atual do combustivel nos postos"},
        {"name": "economia-cidade", "type": 1, "dm_permission": False,
         "description": "Economia da cidade: moeda, circulacao e cambio"},
        tila.definicao_comando(),
        dict(chaves_discord.SLASH_COMMAND),
        streamer_discord.definicao_comando(),
        lives_oficiais.definicao_comando(),
        documentos_admin.definicao_comando(),
        cadastro_discord.definicao_comando(),
        {"name": "doacoes", "type": 1, "dm_permission": False,
         "description": "Total, meta e ranking de doacoes confirmadas"},
    ]
    existentes = _discord_rest(
        "GET", f"/applications/{APP_ID}/guilds/{GUILD_ID}/commands",
        None, "Doacoes: listar comandos") or []
    nomes = {str(c.get("name")) for c in existentes}
    globais = _discord_rest(
        "GET", f"/applications/{APP_ID}/commands",
        None, "Doacoes: listar comandos globais") or []
    nomes_globais = {str(c.get("name")) for c in globais}
    for comando in comandos:
        if comando["name"] in nomes or comando["name"] in nomes_globais:
            continue
        try:
            if len(nomes) < 100:
                _discord_rest(
                    "POST",
                    f"/applications/{APP_ID}/guilds/{GUILD_ID}/commands",
                    comando, "Doacoes: registrar comando")
                nomes.add(comando["name"])
            elif len(nomes_globais) < 100:
                # Guild no teto de 100 comandos: registra global (vale nos
                # 3 Discords, mesmo endpoint de interacoes).
                _discord_rest(
                    "POST", f"/applications/{APP_ID}/commands",
                    comando, "Doacoes: registrar comando global")
                nomes_globais.add(comando["name"])
        except Exception as exc:
            # Um comando recusado nao pode bloquear os demais.
            print(f"AVISO: comando {comando['name']} nao registrado: "
                  f"{type(exc).__name__}", flush=True)
    return sorted((nomes | nomes_globais) & {c["name"] for c in comandos})


def iniciar_agendador_recrutamento():
    global _AGENDADOR_INICIADO
    if _AGENDADOR_INICIADO:
        return False
    _AGENDADOR_INICIADO = True

    def loop():
        while True:
            try:
                resultado = processar_anuncios_recrutamento()
                if resultado["enviados"]:
                    print("[recrutamento] anuncios enviados: "
                          + ",".join(resultado["enviados"]), flush=True)
            except Exception as exc:
                print(f"[recrutamento] erro {type(exc).__name__}", flush=True)
            time.sleep(60)

    threading.Thread(target=loop, daemon=True).start()
    return True


def texto_chamada_entrevista(codigo, nome):
    return (
        f"🎙️ **ENTREVISTA NA CALL COM OS ADMINS — {nome}**\n"
        f"ENTRE AGORA NA CALL <#{SALA_ESPERA_ENTREVISTA_ID}> "
        "(SALA DE ESPERA — ENTREVISTA) COM O MICROFONE LIGADO.\n"
        f"OS ADMINS VÃO TE PUXAR PARA A CALL <#{ENTREVISTA_LIDERES_ID}> "
        "(ENTREVISTA — LÍDERES).\n"
        f"FALE SEU CÓDIGO **{codigo}** QUANDO ENTRAR.\n"
        "SE NENHUM ADMIN ESTIVER ONLINE, AGUARDE NA SALA DE ESPERA "
        "OU VOLTE NO HORÁRIO COMBINADO NO SUPORTE. "
        "A DECISÃO FINAL É DO FUNDADOR.")


def texto_recrutamento_status():
    linhas = ["**📝 RECRUTAMENTO DE LÍDERES — PAINEL**",
              "ANÚNCIO AUTOMÁTICO A CADA 30 MINUTOS NO CANAL DE ANÚNCIOS "
              "PARA QUEM ESTIVER SOLTO.", ""]
    for item in recrutamento_status():
        estado = "🟢 ABERTO" if item["aberto"] else "🔴 FECHADO"
        anuncio = "📢 ANUNCIANDO" if item["anunciar"] else "🔇 SEM ANÚNCIO"
        linhas.append(f"{estado} · {anuncio} — **{item['nome']}** ({item['tipo']})")
    if not BOT_TOKEN:
        linhas += ["", "⚠️ FALTA `DISCORD_BOT_TOKEN` NAS VARIÁVEIS DO RENDER "
                   "PARA O BOT POSTAR OS ANÚNCIOS."]
    linhas += ["", "SOLTAR: `/recrutamento-abrir` · FECHAR: "
               "`/recrutamento-fechar` · ANÚNCIO: `/recrutamento-anuncios`"]
    return "\n".join(linhas)



PERGUNTAS_LIDER = [
    ("dados", "NICK / IDADE / LEVEL NA CIDADE", 2, 20, 300,
     "NICK EXATO:\nIDADE:\nLEVEL NA CIDADE:\nTEMPO JOGANDO NO BLESS BRASIL:"),
    ("experiencia", "EXPERIÊNCIA / HORÁRIOS / MICROFONE", 2, 30, 1000,
     "EXPERIÊNCIA EM RP E LIDERANÇA:\nORGANIZAÇÕES/FACÇÕES ANTERIORES:\nHORÁRIOS ONLINE:\nTEM MICROFONE? SIM/NÃO:"),
    ("historico", "PUNIÇÕES / REGRAS / COMPROMISSO", 2, 20, 1000,
     "JÁ FOI PUNIDO? EXPLIQUE:\nCONHECE AS REGRAS DA CIDADE E DA ORGANIZAÇÃO?\nCONSEGUE MANTER MEMBROS ATIVOS E ORGANIZADOS?"),
    ("proposta", "SUA PROPOSTA PARA LIDERAR", 2, 50, 1500,
     "COMO VAI ORGANIZAR A EQUIPE, RECRUTAR, TREINAR E MANTER A ATIVIDADE? QUAIS SÃO SUAS IDEIAS PARA A ORGANIZAÇÃO/FACÇÃO?"),
    ("motivo", "POR QUE ESCOLHER VOCÊ?", 2, 30, 1000,
     "POR QUE DEVEMOS ESCOLHER VOCÊ?\nALGO MAIS QUE A EQUIPE DEVE SABER?"),
]

def modal_lider(org_id):
    nome, tipo = ORGANIZACOES_LIDER[org_id]
    return {"type": 9, "data": {
        "title": f"FASE 1 — SOBRE VOCÊ: {nome}"[:45],
        "custom_id": f"lider_modal:{org_id}",
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": label, "style": style,
            "required": True, "min_length": minimo, "max_length": maximo,
            "placeholder": placeholder[:100]}]}
            for cid, label, style, minimo, maximo, placeholder in PERGUNTAS_LIDER]}}

def salvar_candidatura_lider(org_id, respostas, user):
    if org_id not in ORGANIZACOES_LIDER:
        raise ValueError("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
    if not recrutamento_aberto(org_id):
        raise ValueError("RECRUTAMENTO FECHADO PARA ESTA ORGANIZAÇÃO/FACÇÃO.")
    limpas = {}
    for cid, label, _style, minimo, maximo, _ph in PERGUNTAS_LIDER:
        valor = str(respostas.get(cid, "")).strip()
        if len(valor) < minimo or len(valor) > maximo:
            raise ValueError(f"PREENCHA COMPLETO: {label}.")
        limpas[cid] = valor
    codigo = "LID-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
    nome, tipo = ORGANIZACOES_LIDER[org_id]
    with db() as con:
        con.execute(
            "INSERT INTO candidaturas_lider(id,organizacao_id,organizacao_nome,tipo,discord_user_id,discord_username,respostas,status,criado_em) VALUES(?,?,?,?,?,?,?,?,?)",
            (codigo, org_id, nome, tipo, str(user.get("id", "")),
             str(user.get("username", ""))[:80],
             json.dumps(limpas, ensure_ascii=False), "AGUARDANDO_PROVA", int(time.time())))
    auditar(f"discord:{user.get('id')}", "candidatura_lider", f"{codigo} {org_id}")
    return codigo, nome, tipo

PROVA_LIDER = [
    # Fase 2, parte 1: codigos Q da radio
    ("NA RÁDIO, QAP SIGNIFICA:",
     ["DESLIGANDO O RÁDIO", "NA ESCUTA, PRONTO PARA OUVIR", "MINHA LOCALIZAÇÃO"], "B"),
    ("NA RÁDIO, QSL SIGNIFICA:",
     ["REPITA A MENSAGEM", "EMERGÊNCIA", "ENTENDIDO / RECEBIDO"], "C"),
    ("NA RÁDIO, QRV SIGNIFICA:",
     ["PRONTO / DISPONÍVEL", "OCUPADO, NÃO POSSO FALAR", "SEM SINAL"], "A"),
    ("NA RÁDIO, QTH SIGNIFICA:",
     ["MEU NOME", "MINHA LOCALIZAÇÃO / ONDE ESTOU", "MINHA VIATURA"], "B"),
    ("NA RÁDIO, QRA SIGNIFICA:",
     ["FREQUÊNCIA DO CANAL", "CHAMADO URGENTE", "NOME / IDENTIFICAÇÃO"], "C"),
    # Fase 2, parte 2: leis do RP
    ("EM ÁREA SAFE, QUEM PODE USAR ARMA?",
     ["QUALQUER JOGADOR", "POLICIAL AUTORIZADO EM SERVIÇO", "MEMBRO NOVO"], "B"),
    ("A SMT EM SERVIÇO PODE USAR ARMA?",
     ["SIM, QUALQUER ARMA", "SÓ PISTOLA", "NÃO"], "C"),
    ("JOGADOR COMUM PODE FALAR NA VOZ A PARTIR DE QUAL LEVEL?",
     ["LEVEL 1", "LEVEL 3", "SÓ VIP"], "B"),
    ("MATAR OUTRO JOGADOR SEM MOTIVO DE RP É:",
     ["PERMITIDO", "PERMITIDO SÓ PARA FACÇÃO", "PROIBIDO"], "C"),
    ("PRESO POR ADMIN OU JUIZ AUTOMÁTICO PODE SER SOLTO PELO LÍDER?",
     ["SIM", "NÃO, NEM TER PENA REDUZIDA", "SIM, PAGANDO MULTA"], "B"),
]
NOTA_MINIMA_PROVA = 90.0

def texto_prova_lider():
    linhas = ["**📝 FASE 2 — CÓDIGOS Q E LEIS DO RP (10 PERGUNTAS)**",
              "PERGUNTAS 1 A 5: CÓDIGOS Q DA RÁDIO · 6 A 10: LEIS DO RP.",
              "**NOTA MÍNIMA PARA PASSAR: 90% (9 DE 10).**", ""]
    for i, (pergunta, opcoes, _correta) in enumerate(PROVA_LIDER, 1):
        linhas.append(f"**{i}. {pergunta}**")
        linhas.append("  ".join(f"{letra}) {opcao}" for letra, opcao in zip("ABC", opcoes)))
    linhas += ["", "TOQUE NO BOTÃO ABAIXO E RESPONDA NO FORMATO: **1B 2C 3B...**",
               "VOCÊ TEM **UMA TENTATIVA** NESTA CANDIDATURA."]
    return "\n".join(linhas)

def modal_prova_lider(codigo):
    campos = []
    for inicio in range(0, 10, 2):
        campos.append({"type": 1, "components": [{
            "type": 4, "custom_id": f"q{inicio+1}_{inicio+2}",
            "label": f"RESPOSTAS {inicio+1} E {inicio+2}", "style": 1,
            "required": True, "min_length": 2, "max_length": 20,
            "placeholder": f"EXEMPLO: {inicio+1}B {inicio+2}C"}]})
    return {"type": 9, "data": {
        "title": "FASE 2 — CÓDIGOS Q E LEIS DO RP"[:45],
        "custom_id": f"lider_prova_modal:{codigo}", "components": campos}}

def corrigir_prova_lider(codigo, respostas, user):
    texto = " ".join(str(v) for v in respostas.values()).upper()
    encontradas = {int(n): letra for n, letra in
                   re.findall(r"\b(10|[1-9])\s*[-.:)]?\s*([ABC])\b", texto)}
    if len(encontradas) != len(PROVA_LIDER):
        raise ValueError("RESPONDA TODAS AS 10 PERGUNTAS NO FORMATO 1B 2C 3B...")
    with db() as con:
        row = con.execute("SELECT * FROM candidaturas_lider WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("CANDIDATURA NÃO ENCONTRADA.")
        if str(row["discord_user_id"]) != str(user.get("id", "")):
            raise ValueError("ESTA PROVA PERTENCE A OUTRO CANDIDATO.")
        if row["prova_em"]:
            raise ValueError("VOCÊ JÁ FEZ A PROVA DESTA CANDIDATURA.")
        acertos = sum(1 for i, (_p, _o, correta) in enumerate(PROVA_LIDER, 1)
                      if encontradas.get(i) == correta)
        total = len(PROVA_LIDER)
        nota = acertos * 100.0 / total
        aprovado = nota >= NOTA_MINIMA_PROVA
        status = "APROVADO_PROVA" if aprovado else "REPROVADO_PROVA"
        con.execute(
            "UPDATE candidaturas_lider SET status=?, prova_respostas=?, "
            "prova_acertos=?, prova_total=?, prova_nota=?, prova_em=? WHERE id=?",
            (status, json.dumps(encontradas), acertos, total, nota,
             int(time.time()), codigo))
    auditar(f"discord:{user.get('id')}", "prova_lider",
            f"{codigo} {acertos}/{total} {nota:.0f}% {status}")
    return row, acertos, total, nota, aprovado

def perguntas_fase3(org_id):
    nome, tipo = ORGANIZACOES_LIDER[org_id]
    _cor, _slogan, foco = TEMAS_RECRUTAMENTO[org_id]
    return [
        ("conhecimento", f"O QUE VOCÊ SABE DE {nome}?"[:45], 50, 1000,
         f"CONTE O QUE VOCÊ SABE DE {nome}: FUNÇÃO NA CIDADE, BASE, "
         "EQUIPE E COMO ELA TRABALHA NO DIA A DIA."),
        ("proposta", "SUA PROPOSTA PARA LIDERAR", 50, 1500,
         f"COMO VOCÊ VAI CUMPRIR A MISSÃO: {foco}"),
        ("equipe", "RECRUTAR, TREINAR E MANTER ATIVO", 30, 1000,
         "COMO VAI RECRUTAR MEMBROS, TREINAR OS NOVOS, CRIAR ESCALAS "
         "E MANTER A ORGANIZAÇÃO/FACÇÃO ATIVA TODOS OS DIAS?"),
        ("regras_org", "REGRAS DA ORGANIZAÇÃO/FACÇÃO", 30, 1000,
         "QUAIS REGRAS VOCÊ VAI COBRAR DA EQUIPE? O QUE ACONTECE COM "
         "MEMBRO QUE QUEBRAR REGRA, FALTAR OU ABUSAR DO CARGO?"),
        ("motivo_org", "POR QUE VOCÊ NESTA ORGANIZAÇÃO?", 30, 1000,
         f"POR QUE VOCÊ QUER LIDERAR {nome} E NÃO OUTRA? "
         "POR QUE DEVEMOS ESCOLHER VOCÊ?"),
    ]


def modal_fase3(codigo, org_id):
    nome, _tipo = ORGANIZACOES_LIDER[org_id]
    return {"type": 9, "data": {
        "title": f"FASE 3 — {nome}"[:45],
        "custom_id": f"lider_fase3_modal:{codigo}",
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": label, "style": 2,
            "required": True, "min_length": minimo, "max_length": maximo,
            "placeholder": placeholder[:100]}]}
            for cid, label, minimo, maximo, placeholder
            in perguntas_fase3(org_id)]}}


def salvar_fase3(codigo, respostas, user):
    with db() as con:
        row = con.execute("SELECT * FROM candidaturas_lider WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("CANDIDATURA NÃO ENCONTRADA.")
        if str(row["discord_user_id"]) != str(user.get("id", "")):
            raise ValueError("ESTA CANDIDATURA PERTENCE A OUTRO CANDIDATO.")
        if row["fase3_em"]:
            raise ValueError("VOCÊ JÁ RESPONDEU A FASE 3.")
        if row["status"] != "APROVADO_PROVA":
            raise ValueError("FAÇA E PASSE NA FASE 2 (90%) ANTES DA FASE 3.")
        limpas = {}
        for cid, label, minimo, maximo, _ph in perguntas_fase3(
                row["organizacao_id"]):
            valor = str(respostas.get(cid, "")).strip()
            if len(valor) < minimo or len(valor) > maximo:
                raise ValueError(f"PREENCHA COMPLETO: {label}.")
            limpas[cid] = valor
        con.execute(
            "UPDATE candidaturas_lider SET status='AGUARDANDO_ENTREVISTA',"
            "fase3_respostas=?,fase3_em=? WHERE id=?",
            (json.dumps(limpas, ensure_ascii=False), int(time.time()), codigo))
    auditar(f"discord:{user.get('id')}", "fase3_lider",
            f"{codigo} {row['organizacao_id']}")
    return row


def texto_candidaturas_lider(limite=10):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM candidaturas_lider ORDER BY criado_em DESC LIMIT ?",
            (limite,)).fetchall()
    if not rows:
        return "NENHUMA CANDIDATURA DE LÍDER."
    linhas = ["**👑 CANDIDATURAS DE LÍDER**"]
    for row in rows:
        nota_r = (f"{row['prova_nota']:.0f}%" if row["prova_em"]
                  else "SEM PROVA")
        linhas.append(f"• **{row['id']} — {row['organizacao_nome']}** | "
                      f"{row['status']} | FASE 2: {nota_r}")
    linhas.append("\n**DETALHES DA MAIS RECENTE:**")
    for row in rows[:1]:
        respostas = json.loads(row["respostas"])
        nota = (f"{row['prova_acertos']}/{row['prova_total']} = {row['prova_nota']:.0f}%"
                if row["prova_em"] else "PROVA NÃO FEITA")
        linhas += ["", f"**{row['id']} — {row['organizacao_nome']} ({row['tipo']})**",
                   f"DISCORD: <@{row['discord_user_id']}> | STATUS: **{row['status']}** | NOTA: **{nota}**"]
        for cid, label, *_ in PERGUNTAS_LIDER:
            linhas.append(f"**FASE 1 · {label}:** {respostas.get(cid, '')[:180]}")
        if row["fase3_em"]:
            fase3 = json.loads(row["fase3_respostas"] or "{}")
            for cid, label, *_ in perguntas_fase3(row["organizacao_id"]):
                linhas.append(f"**FASE 3 · {label}:** {fase3.get(cid, '')[:180]}")
            linhas.append("🎙️ **PRONTO PARA ENTREVISTA NA CALL COM OS ADMINS.**")
        parecer = ia_discord.avaliar_respostas(
            row["organizacao_id"], respostas,
            json.loads(row["fase3_respostas"] or "{}")
            if row["fase3_em"] else {})
        linhas.append(
            f"🤖 **PARECER DA IA (FASES 1 E 3): {parecer['nota']}/100 — "
            f"{parecer['parecer']}**"
            + (f"\nPontos fracos: {'; '.join(parecer['motivos'])}"
               if parecer["motivos"] else "")
            + "\nA NOTA QUE BARRA É A FASE 2 (90%+); DECISÃO FINAL: "
              "ENTREVISTA + FUNDADOR.")
    return "\n".join(linhas)[:1900]


# ---------------- Menu principal clicavel (sem obrigar slash) ----------------
# Painel fixado com menu de categorias + botoes + formularios. Toda
# funcao do Discord e alcancavel tocando; os slash continuam existindo
# como alternativa. Acoes reaproveitam tratar_comando (mesmas travas de
# cargo/canal/fundador), entao clicar nao libera nada a mais que digitar.
SITE_OFICIAL_URL = os.environ.get(
    "SITE_OFICIAL_URL", "https://paulohernane.github.io/bless-brasil-site/")
CANAIS_MENU = {
    "duvidas": "1586918144075636909", "regras": "1585410215422206079",
    "baixar": "1586918124320591935", "como_entrar": "1586918126694572093",
    "site": "1586959869179731990", "bless_news": "1586956385822965791",
    "jornal": "1586960826227494942", "compras": "1586920684573958245",
    "materias": midia_publicacao.MATERIAS_CHANNEL_ID,
    "redacao": midia_publicacao.REDACAO_CHANNEL_ID,
    "formularios": FORMULARIOS_CHANNEL_ID,
    "abrir_ticket": "1586918149050335274",
    "bate_ponto": "1586958733064278176",
    "pedir_musica": "1586959751739211877",
}

MENU_CATEGORIAS = [
    ("inicio", "🏠 INÍCIO", "SITE, BAIXAR O JOGO, JORNAL E ORGANIZAÇÕES"),
    ("cadastro", "📋 CADASTRO", "VERIFICADO + CARGO DA SUA ORGANIZAÇÃO/FACÇÃO"),
    ("recrutamento", "👑 RECRUTAMENTO DE LÍDER", "FORMULÁRIO, PROVA 90% E ENTREVISTA"),
    ("loja", "🛒 LOJA PIX", "COINS E VIP COM QR PIX DIRETO"),
    ("tickets", "🎫 TICKETS", "DENÚNCIA, BUG, GERAL, MEU TICKET E APELO"),
    ("ponto", "🕐 BATE-PONTO", "ENTRAR, PAUSA, SAIR E MINHAS HORAS"),
    ("streamers", "📺 STREAMERS", "CADASTRO, LIVE, CÓDIGO E PRÊMIOS"),
    ("musica", "🎵 MÚSICA SPOTIFY", "ESTAÇÕES, FILA, PULAR, PAUSAR E VOLUME"),
    ("noticias", "📰 BLESS NEWS E JORNAL", "EDIÇÃO DO DIA E NOTÍCIAS DA CIDADE"),
    ("ajuda", "❓ AJUDA", "DÚVIDAS, REGRAS E COMO ENTRAR NA CIDADE"),
    ("instrucoes", "📚 INSTRUÇÕES E IA", "COMANDOS DO SEU CARGO + FALAR COM A IA DA ÁREA"),
    ("equipe", "🛡️ EQUIPE", "TICKETS, CADASTROS, IA E APROVAÇÕES (EQUIPE)"),
    ("admin", "👑 ADMINISTRAÇÃO", "COMANDOS DA CIDADE (NÍVEL ALTO)"),
    ("fundador", "👑 CRIADOR", "PAINEL DO FUNDADOR (SÓ NO CANAL DO CRIADOR)"),
]
MENU_TEXTOS = {
    "inicio": "🏠 **INÍCIO — BLESS BRASIL**\nTOQUE NOS BOTÕES: SITE, DOWNLOAD, JORNAL E ORGANIZAÇÕES.",
    "cadastro": "📋 **CADASTRO DE PLAYER**\nESCOLHA SUA ORGANIZAÇÃO/FACÇÃO NO MENU, PREENCHA O NICK EXATO DO PERSONAGEM E ACEITE AS LEIS RP. A IA CONFERE SE O NOME DO DISCORD É IGUAL AO DO JOGO; APROVADO, VOCÊ RECEBE ✅ **VERIFICADO** + CARGO DA ORGANIZAÇÃO.",
    "recrutamento": "👑 **RECRUTAMENTO DE LÍDER**\nESCOLHA A ORGANIZAÇÃO/FACÇÃO NO MENU: A IA DELA MOSTRA A MISSÃO E ABRE O FORMULÁRIO. SÃO 3 FASES DE PERGUNTAS + ENTREVISTA NA CALL COM ADMINS. NA PROVA, SÓ PASSA COM **90% OU MAIS**.",
    "loja": "🛒 **LOJA BLESS BRASIL — PIX DIRETO**\nTOQUE NO PRODUTO, PREENCHA SEU NICK E PAGUE O QR COM VALOR EXATO. O FUNDADOR CONFERE NO BANCO E CONFIRMA; COMPROVANTE SOZINHO NÃO LIBERA.",
    "tickets": "🎫 **ATENDIMENTO**\nTOQUE NA CATEGORIA DO TICKET OU CONSULTE O SEU PELO PROTOCOLO. DENÚNCIA, BUG E GERAL, COM ATENDIMENTO PRIVADO.",
    "ponto": None,  # texto_painel_ponto()
    "streamers": "📺 **STREAMERS E INFLUENCIADORES**\nCADASTRO RIGOROSO COM A IA CONFERINDO O LINK REAL, AVISO DE LIVE, CÓDIGO PROMOCIONAL, NÍVEL BRONZE/PRATA/OURO ATÉ 20% E PRÊMIOS DE 5 HORAS.",
    "musica": "🎵 **MÚSICA — SALAS SPOTIFY**\nENTRE NUMA SALA **SPOTIFY 1, 2 OU 3**, ESCOLHA A ESTAÇÃO NO MENU OU MANDE LINK DIRETO DE ÁUDIO. CONTROLE TUDO PELOS BOTÕES.",
    "noticias": "📰 **BLESS NEWS E JORNAL BLESS BRASIL**\nLEIA A EDIÇÃO DO DIA DO JORNAL IMPRESSO E ACOMPANHE AS NOTÍCIAS DA CIDADE E DO DISCORD.",
    "instrucoes": "📚 **INSTRUÇÕES E IA POR CARGO**\nVEJA AS INSTRUÇÕES DO SEU CARGO, OS COMANDOS POR CARGO E CONVERSE COM A IA RESPONSÁVEL PELA SUA ÁREA.",
    "ajuda": "❓ **AJUDA**\nPERGUNTE NO CANAL DE DÚVIDAS (A IA RESPONDE E DIRECIONA), LEIA AS REGRAS E VEJA COMO ENTRAR NA CIDADE. NUNCA PASSE SUA SENHA PARA NINGUÉM.",
    "equipe": "🛡️ **EQUIPE**\nFILA DE TICKETS, CADASTROS, STREAMERS, CANDIDATURAS, IA MODERADORA, PONTO E APROVAÇÕES. SOMENTE A EQUIPE EXECUTA.",
    "admin": None,  # texto_painel_admin()
    "fundador": "👑 **PAINEL DO CRIADOR**\nCIDADE, JOGADORES, PEDIDOS PIX, RECRUTAMENTO E REDE DE ORGANIZAÇÕES. SOMENTE O FUNDADOR, NESTE CANAL PRIVADO.",
}


def texto_menu_principal():
    return ("🧭 **MENU PRINCIPAL — BLESS BRASIL ROLEPLAY**\n"
            "**TUDO CLICÁVEL: NÃO PRECISA DIGITAR COMANDO COM `/`.**\n\n"
            "👇 **ESCOLHA UMA CATEGORIA NO MENU** OU TOQUE NUM ATALHO:\n"
            "📋 CADASTRO · 👑 RECRUTAMENTO · 🛒 LOJA PIX · 🎫 TICKETS · "
            "🕐 BATE-PONTO\n"
            "📺 STREAMERS · 🎵 MÚSICA · 📰 JORNAL · ❓ AJUDA · "
            "🛡️ EQUIPE · 👑 ADMINISTRAÇÃO\n\n"
            "⚠️ NUNCA PASSE SENHA, CÓDIGO OU PAGAMENTO FORA DA LOJA "
            "OFICIAL. OS COMANDOS COM `/` CONTINUAM FUNCIONANDO PARA "
            "QUEM PREFERIR.")


def _btn(rotulo, custom_id, estilo=1):
    return {"type": 2, "style": estilo, "label": rotulo[:80],
            "custom_id": custom_id}


def _link(rotulo, url):
    return {"type": 2, "style": 5, "label": rotulo[:80], "url": url}


def _canal_link(canal_id):
    return f"https://discord.com/channels/{GUILD_ID}/{canal_id}"


def _select_menu(categoria=None):
    return {"type": 1, "components": [{
        "type": 3, "custom_id": "menu_cat",
        "placeholder": "🧭 ESCOLHA O QUE VOCÊ QUER FAZER",
        "options": [{"label": rotulo[:100], "value": cid,
                     "description": desc[:100],
                     "default": cid == categoria}
                    for cid, rotulo, desc in MENU_CATEGORIAS]}]}


def _select_orgs(custom_id, placeholder):
    return {"type": 1, "components": [{
        "type": 3, "custom_id": custom_id, "placeholder": placeholder,
        "options": [{"label": nome[:100], "value": org_id,
                     "description": (tipo + (" · 🟢 ABERTO"
                                      if recrutamento_aberto(org_id)
                                      else " · 🔴 FECHADO"))[:100]}
                    for org_id, (nome, tipo)
                    in ORGANIZACOES_LIDER.items()]}]}


def _linhas_botoes(botoes):
    return [{"type": 1, "components": botoes[i:i + 5]}
            for i in range(0, len(botoes), 5)]


def componentes_menu(categoria=None):
    """Menu principal (sem categoria) ou submenu da categoria.
    No maximo 5 linhas de componentes, limite do Discord."""
    if not categoria:
        return [_select_menu(),
                {"type": 1, "components": [
                    _btn("📋 CADASTRO", "menu:cat:cadastro", 3),
                    _btn("👑 RECRUTAMENTO", "menu:cat:recrutamento"),
                    _btn("🛒 LOJA PIX", "menu:cat:loja", 3),
                    _btn("🎫 TICKETS", "menu:cat:tickets"),
                    _btn("🕐 BATE-PONTO", "menu:cat:ponto")]},
                {"type": 1, "components": [
                    _btn("📺 STREAMERS", "menu:cat:streamers"),
                    _btn("🎵 MÚSICA", "menu:cat:musica"),
                    _btn("📰 JORNAL", "menu:cat:noticias"),
                    _btn("❓ AJUDA", "menu:cat:ajuda", 2),
                    _btn("⬇️ BAIXAR O JOGO", "menu:cat:inicio", 3)]}]
    voltar = _btn("⬅️ MENU PRINCIPAL", "menu:voltar", 2)
    if categoria == "inicio":
        linhas = [_select_menu(categoria), {"type": 1, "components": [
            _link("🌐 SITE OFICIAL", SITE_OFICIAL_URL),
            _link("⬇️ BAIXAR O JOGO", SITE_OFICIAL_URL),
            _btn("🗞️ LER O JORNAL", "menu:jornal", 3),
            _btn("🏛️ ORGANIZAÇÕES", "menu:orgs"),
            voltar]}]
    elif categoria == "cadastro":
        linhas = [_select_menu(categoria),
                  _select_orgs("menu_org_cadastro",
                               "📋 ESCOLHA SUA ORGANIZAÇÃO / FACÇÃO"),
                  {"type": 1, "components": [
                      _btn("📋 MEU CADASTRO", "menu:meu-cadastro"),
                      _btn("🏛️ VER ORGANIZAÇÕES", "menu:orgs"), voltar]}]
    elif categoria == "recrutamento":
        linhas = [_select_menu(categoria),
                  _select_orgs("menu_org_lider",
                               "👑 ESCOLHA A ORGANIZAÇÃO / FACÇÃO"),
                  {"type": 1, "components": [
                      _btn("📝 QUAIS ESTÃO ABERTOS?", "menu:recrutamento-status"),
                      _link("📝 FORMULÁRIOS", _canal_link(CANAIS_MENU["formularios"])),
                      voltar]}]
    elif categoria == "loja":
        botoes = [{"type": 2, "style": 3,
                   "label": f"{p['nome']} — {dinheiro(p['preco_centavos'])}"[:80],
                   "custom_id": f"comprar:{p['id']}"} for p in catalogo()]
        botoes += [_btn("🧾 MEU PEDIDO", "menu:meu-pedido"), voltar]
        linhas = [_select_menu(categoria)] + _linhas_botoes(botoes)[:4]
    elif categoria == "tickets":
        linhas = [_select_menu(categoria)] + botoes_ticket() + [
            {"type": 1, "components": [
                _btn("🎫 MEU TICKET", "menu:meu-ticket"),
                _btn("⚖️ APELAR DE PUNIÇÃO", "menu:apelar", 2), voltar]}]
    elif categoria == "ponto":
        linhas = [_select_menu(categoria)] + botoes_ponto() + [
            {"type": 1, "components": [voltar]}]
    elif categoria == "streamers":
        linhas = [_select_menu(categoria),
                  {"type": 1, "components": [
                      _btn("📺 QUERO SER STREAMER", "menu:streamer-cadastro", 3),
                      _btn("🔴 AVISAR LIVE", "menu:live-avisar", 4),
                      _btn("🎁 MEU CÓDIGO", "menu:streamer-codigo"),
                      _btn("📊 MEU NÍVEL", "menu:streamer-nivel")]},
                  {"type": 1, "components": [
                      _btn("🎟️ USAR CÓDIGO", "menu:codigo-usar", 3),
                      _btn("⏱️ MEUS PRÊMIOS", "menu:codigo-progresso"),
                      voltar]}]
    elif categoria == "musica":
        linhas = [_select_menu(categoria),
                  {"type": 1, "components": [{
                      "type": 3, "custom_id": "menu_estacao",
                      "placeholder": "🎵 ESCOLHA A ESTAÇÃO PARA TOCAR",
                      "options": [{"label": nome[:100], "value": chave}
                                  for chave, (nome, _u)
                                  in musica_discord.ESTACOES.items()]}]},
                  {"type": 1, "components": [
                      _btn("🎶 FILA / AGORA", "menu:musica-fila"),
                      _btn("⏭️ PULAR", "menu:musica-pular"),
                      _btn("⏸️ PAUSAR", "menu:musica-pausar"),
                      _btn("▶️ CONTINUAR", "menu:musica-continuar", 3)]},
                  {"type": 1, "components": [
                      _btn("🔗 LINK DE ÁUDIO", "menu:musica-link"),
                      _btn("🔊 VOLUME", "menu:musica-volume"),
                      _btn("⏹️ PARAR", "menu:musica-parar", 4),
                      _btn("🚪 SAIR DA SALA", "menu:musica-sair", 2),
                      voltar]}]
    elif categoria == "noticias":
        linhas = [_select_menu(categoria), {"type": 1, "components": [
            _btn("🗞️ LER O JORNAL DE HOJE", "menu:jornal", 3),
            _link("📰 BLESS NEWS", _canal_link(CANAIS_MENU["bless_news"])),
            _link("🗞️ JORNAL IMPRESSO", _canal_link(CANAIS_MENU["jornal"])),
            _link("🌐 SITE / NOVIDADES", SITE_OFICIAL_URL), voltar]},
                  {"type": 1, "components": [
                      _link("📣 MATÉRIAS DA CIDADE",
                            _canal_link(CANAIS_MENU["materias"])),
                      _btn("✍️ REDAÇÃO: PUBLICAR MATÉRIA", "menu:redacao", 3),
                      _link("✍️ CANAL DA REDAÇÃO",
                            _canal_link(CANAIS_MENU["redacao"]))]}]
    elif categoria == "ajuda":
        linhas = [_select_menu(categoria), {"type": 1, "components": [
            _link("❓ DÚVIDAS", _canal_link(CANAIS_MENU["duvidas"])),
            _link("📚 REGRAS", _canal_link(CANAIS_MENU["regras"])),
            _link("🚪 COMO ENTRAR", _canal_link(CANAIS_MENU["como_entrar"])),
            _link("⬇️ BAIXAR O JOGO", _canal_link(CANAIS_MENU["baixar"])),
            voltar]},
            {"type": 1, "components": [
                _btn("🎫 ABRIR TICKET", "menu:cat:tickets"),
                _btn("📋 FAZER CADASTRO", "menu:cat:cadastro", 3),
                _btn("⚖️ APELAR", "menu:apelar", 2)]}]
    elif categoria == "instrucoes":
        linhas = [_select_menu(categoria)] + instrucoes_ia.componentes()
    elif categoria == "equipe":
        linhas = [_select_menu(categoria),
                  {"type": 1, "components": [
                      _btn("🎫 TICKETS ABERTOS", "menu:equipe-tickets"),
                      _btn("📋 CADASTROS", "menu:equipe-cadastros"),
                      _btn("📺 STREAMERS", "menu:equipe-streamers"),
                      _btn("👑 CANDIDATURAS", "menu:equipe-candidaturas")]},
                  {"type": 1, "components": [
                      _btn("✅ APROVAR CADASTRO", "menu:aprovar-cadastro", 3),
                      _btn("✅ APROVAR STREAMER", "menu:aprovar-streamer", 3),
                      _btn("🙋 REIVINDICAR TICKET", "menu:reivindicar-ticket"),
                      _btn("❓ PERGUNTAR NO TICKET", "menu:perguntar-ticket"),
                      _btn("🔒 FECHAR TICKET", "menu:fechar-ticket", 4)]},
                  {"type": 1, "components": [
                      _btn("🤖 STATUS DA IA", "menu:equipe-ia"),
                      _btn("⚖️ PUNIÇÕES DA IA", "menu:equipe-punicoes"),
                      _btn("🕐 RELATÓRIO DE PONTO", "menu:equipe-ponto"),
                      _btn("🗞️ PUBLICAR JORNAL", "menu:publicar-jornal", 3),
                      voltar]}]
    elif categoria == "admin":
        linhas = [_select_menu(categoria)] + componentes_painel_admin()
    elif categoria == "fundador":
        linhas = [_select_menu(categoria),
                  {"type": 1, "components": [
                      _btn("👥 JOGADORES", "menu:fund-jogadores"),
                      _btn("🏙️ CIDADE", "menu:fund-cidade"),
                      _btn("🖥️ SERVIDOR", "menu:fund-servidor"),
                      _btn("📋 RELATÓRIOS", "menu:fund-relatorios"),
                      _btn("🏛️ ORGANIZAÇÕES", "menu:fund-orgs")]},
                  {"type": 1, "components": [
                      _btn("🛒 PEDIDOS PIX", "menu:fund-pedidos"),
                      _btn("✅ CONFIRMAR PIX", "menu:confirmar-pix", 3),
                      _btn("❌ RECUSAR PIX", "menu:recusar-pix", 4),
                      _btn("📢 ANÚNCIO NA CIDADE", "menu:fund-anuncio")]},
                  {"type": 1, "components": [
                      _btn("📝 RECRUTAMENTO", "menu:fund-recrutamento"),
                      _btn("🟢 SOLTAR RECRUTAMENTO", "menu:soltar-recrutamento", 3),
                      _btn("🔴 FECHAR RECRUTAMENTO", "menu:fechar-recrutamento", 4),
                      _btn("🌐 REDE DE ORGS", "menu:fund-rede"),
                      voltar]}]
    else:
        return componentes_menu()
    return linhas[:5]


def _via_comando(interacao, nome, opts=None):
    """Executa a mesma logica do slash a partir de botao/formulario,
    com as mesmas travas. opts: dict nome->valor."""
    copia = dict(interacao)
    copia["data"] = {"name": nome, "options": [
        {"name": k, "value": v} for k, v in (opts or {}).items()
        if v is not None]}
    return tratar_comando(copia)


# acao do modal -> (titulo, [(campo, rotulo, obrigatorio, dica, longo)],
#                   comando slash reaproveitado)
MENU_MODAIS = {
    "meu-pedido": ("🧾 MEU PEDIDO PIX",
                   [("codigo", "Código do pedido (BB-...)", True, "BB-...", 0)],
                   "pedido"),
    "meu-ticket": ("🎫 MEU TICKET",
                   [("codigo", "Código do ticket (TKT-...)", True, "TKT-...", 0)],
                   "meu-ticket"),
    "apelar": ("⚖️ APELAR DE PUNIÇÃO DA IA",
               [("codigo", "Código da punição (IA-...)", True, "IA-...", 0),
                ("motivo", "Explique seu apelo", True, "", 1)],
               "apelar"),
    "streamer-cadastro": ("📺 CADASTRO DE STREAMER",
                          [("nick", "Nick exato na cidade", True,
                            "Nome_Sobrenome", 0),
                           ("link", "Link real do seu canal", True,
                            "https://...", 0)],
                          "streamer-cadastro"),
    "live-avisar": ("🔴 AVISAR QUE ESTOU AO VIVO",
                    [("link", "Link da live (vazio = seu canal)", False,
                      "https://...", 0)],
                    "live-avisar"),
    "streamer-codigo": ("🎁 ESCOLHER CÓDIGO PROMOCIONAL",
                        [("codigo", "Seu código (4 a 16 letras/números)",
                          True, "EX.: BLESS10", 0)],
                        "streamer-codigo"),
    "codigo-usar": ("🎟️ USAR CÓDIGO DE STREAMER",
                    [("nick", "Seu nick exato na cidade", True,
                      "Nome_Sobrenome", 0),
                     ("codigo", "Código do streamer", True, "", 0)],
                    "codigo-usar"),
    "codigo-progresso": ("⏱️ MEUS PRÊMIOS DO CÓDIGO",
                         [("nick", "Seu nick exato na cidade", True,
                           "Nome_Sobrenome", 0)],
                         "codigo-progresso"),
    "musica-link": ("🎵 TOCAR LINK DIRETO DE ÁUDIO",
                    [("link", "Link direto (mp3/ogg/m3u8)", True,
                      "https://...", 0)],
                    "tocar"),
    "musica-volume": ("🔊 VOLUME DA SALA SPOTIFY",
                      [("volume", "Volume de 0 a 100", True, "50", 0)],
                      "volume"),
    "aprovar-cadastro": ("✅ APROVAR CADASTRO",
                         [("codigo", "Código do cadastro (CAD-...)", True,
                           "CAD-...", 0)],
                         "cadastro-aprovar"),
    "aprovar-streamer": ("✅ APROVAR STREAMER",
                         [("codigo", "Código do streamer (STR-...)", True,
                           "STR-...", 0)],
                         "streamer-aprovar"),
    "reivindicar-ticket": ("🙋 REIVINDICAR TICKET",
                           [("codigo", "Código do ticket (TKT-...)", True,
                             "TKT-...", 0)],
                           "ticket-reivindicar"),
    "perguntar-ticket": ("❓ PERGUNTAR NO TICKET",
                         [("codigo", "Código do ticket (TKT-...)", True,
                           "TKT-...", 0),
                          ("pergunta", "Sua pergunta ao jogador", True, "", 1)],
                         "ticket-perguntar"),
    "fechar-ticket": ("🔒 FECHAR TICKET",
                      [("codigo", "Código do ticket (TKT-...)", True,
                        "TKT-...", 0)],
                      "ticket-fechar"),
    "confirmar-pix": ("✅ CONFIRMAR PAGAMENTO PIX",
                      [("codigo", "Código do pedido (BB-...)", True,
                        "BB-...", 0),
                       ("conferi", "Conferiu no banco? Digite SIM", True,
                        "SIM", 0)],
                      "confirmar-pagamento"),
    "recusar-pix": ("❌ RECUSAR PAGAMENTO PIX",
                    [("codigo", "Código do pedido (BB-...)", True, "BB-...", 0),
                     ("motivo", "Motivo", False, "", 0)],
                    "recusar-pagamento"),
    "fund-anuncio": ("📢 ANÚNCIO NA CIDADE",
                     [("texto", "Texto do anúncio", True, "", 1)],
                     "anuncio"),
    "soltar-recrutamento": ("🟢 SOLTAR RECRUTAMENTO",
                            [("organizacao", "ID da org/facção (ex.: roxos)",
                              True, "roxos", 0)],
                            "recrutamento-abrir"),
    "fechar-recrutamento": ("🔴 FECHAR RECRUTAMENTO",
                            [("organizacao", "ID da org/facção (ex.: roxos)",
                              True, "roxos", 0)],
                            "recrutamento-fechar"),
}


def modal_menu(acao, org_id=None):
    if acao == "cadastro":
        nome, _tipo = ORGANIZACOES_LIDER[org_id]
        return {"type": 9, "data": {
            "title": f"📋 CADASTRO — {nome}"[:45],
            "custom_id": f"menu_modal:cadastro:{org_id}",
            "components": [
                {"type": 1, "components": [{
                    "type": 4, "custom_id": "nick",
                    "label": "Nick exato do personagem (igual ao Discord)",
                    "style": 1, "required": True, "min_length": 3,
                    "max_length": 24, "placeholder": "Nome_Sobrenome"}]},
                {"type": 1, "components": [{
                    "type": 4, "custom_id": "leis_rp",
                    "label": "Li e aceito as leis RP? Digite SIM",
                    "style": 1, "required": True, "min_length": 3,
                    "max_length": 3, "placeholder": "SIM"}]}]}}
    titulo, campos, _comando = MENU_MODAIS[acao]
    return {"type": 9, "data": {
        "title": titulo[:45], "custom_id": f"menu_modal:{acao}",
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": cid, "label": rotulo[:45],
            "style": 2 if longo else 1, "required": obrigatorio,
            "max_length": 1000 if longo else 200,
            "placeholder": dica[:100]}]}
            for cid, rotulo, obrigatorio, dica, longo in campos]}}


def _texto_orgs_publico():
    linhas = ["🏛️ **ORGANIZAÇÕES, FACÇÕES E MÁFIAS DO BLESS BRASIL**", ""]
    for org_id, (nome, tipo) in ORGANIZACOES_LIDER.items():
        estado = "🟢 RECRUTAMENTO ABERTO" if recrutamento_aberto(org_id) \
            else "🔴 RECRUTAMENTO FECHADO"
        linhas.append(f"• **{nome}** ({tipo}) — {estado}")
    linhas += ["", "PARA ENTRAR: 📋 **CADASTRO** NO MENU PRINCIPAL. "
               "PARA LIDERAR: 👑 **RECRUTAMENTO DE LÍDER**."]
    return "\n".join(linhas)


def _meu_cadastro_texto(user):
    with db() as con:
        row = con.execute(
            "SELECT * FROM cadastros_players WHERE discord_user_id=? "
            "ORDER BY criado_em DESC", (str(user.get("id")),)).fetchone()
    if not row:
        return ("📋 VOCÊ AINDA NÃO FEZ CADASTRO. ESCOLHA SUA "
                "ORGANIZAÇÃO/FACÇÃO NO MENU DE CADASTRO.")
    return (f"📋 **SEU CADASTRO — `{row['id']}`**\n"
            f"PERSONAGEM: **{row['nick']}** · {row['organizacao_nome']}\n"
            f"STATUS: **{row['status']}** · NOME CONFERE: "
            f"{'✅' if row['nome_confere'] else '❌'} · LEIS RP: "
            f"{'✅' if row['leis_rp'] else '❌'}\n"
            + ("✅ VOCÊ JÁ TEM VERIFICADO + CARGO DA ORGANIZAÇÃO."
               if row["status"] == "APROVADO" else
               "AGUARDE A EQUIPE APROVAR PARA RECEBER ✅ VERIFICADO + "
               "CARGO DA ORGANIZAÇÃO."))


def tratar_menu_componente(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    valores = interacao.get("data", {}).get("values") or []
    if custom == "menu_cat":
        categoria = valores[0] if valores else None
        return _resposta_categoria(categoria, interacao)
    if custom == "menu_org_cadastro":
        org_id = valores[0] if valores else ""
        if org_id not in ORGANIZACOES_LIDER:
            return resposta("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
        return modal_menu("cadastro", org_id)
    if custom == "menu_org_lider":
        org_id = valores[0] if valores else ""
        if org_id not in ORGANIZACOES_LIDER:
            return resposta("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
        return resposta(texto_ia_org(org_id),
                        components=botoes_ia_org(org_id) + [
                            {"type": 1, "components": [
                                _btn("⬅️ MENU PRINCIPAL", "menu:voltar", 2)]}])
    if custom == "menu_estacao":
        return _via_comando(interacao, "tocar",
                            {"estacao": valores[0] if valores else None})
    if not custom.startswith("menu:"):
        return resposta("Botão não reconhecido.")
    acao = custom.split(":", 1)[1]
    if acao == "voltar":
        return resposta(texto_menu_principal(), components=componentes_menu())
    if acao.startswith("cat:"):
        return _resposta_categoria(acao.split(":", 1)[1], interacao)
    if acao.startswith("midia-publicar:"):
        bot_chave = acao.split(":", 1)[1]
        if bot_chave not in midia_publicacao.BOTS:
            return resposta("Bot da mídia não reconhecido.")
        roles = {str(r) for r in member.get("roles", [])}
        if not eh_paulo(interacao):
            return resposta("🔒 SOMENTE O PAULO PUBLICA MATÉRIA PELO BOT.")
        bot_midia = midia_publicacao.BOTS[bot_chave]
        return {"type": 9, "data": {
            "title": f"📣 PUBLICAR — {bot_midia['nome']}"[:45],
            "custom_id": f"menu_modal:midia:{bot_chave}",
            "components": [
                {"type": 1, "components": [{
                    "type": 4, "custom_id": "titulo",
                    "label": "Título da matéria", "style": 1,
                    "required": True, "min_length": 4, "max_length": 140,
                    "placeholder": "Ex.: Praça cheia no Réveillon"}]},
                {"type": 1, "components": [{
                    "type": 4, "custom_id": "texto",
                    "label": "Texto da matéria", "style": 2,
                    "required": True, "min_length": 10, "max_length": 1800,
                    "placeholder": "Conte o que aconteceu na cidade..."}]},
                {"type": 1, "components": [{
                    "type": 4, "custom_id": "participantes",
                    "label": "Quem participou da matéria?", "style": 1,
                    "required": True, "max_length": 500,
                    "placeholder": "Nomes ou @ separados por vírgula"}]},
            ]}}
    if acao in MENU_MODAIS:
        return modal_menu(acao)
    simples = {
        "jornal": ("jornal", {}),
        "streamer-nivel": ("streamer-nivel", {}),
        "musica-fila": ("fila", {}), "musica-pular": ("pular", {}),
        "musica-pausar": ("pausar", {}),
        "musica-continuar": ("continuar", {}),
        "musica-parar": ("parar-musica", {}),
        "musica-sair": ("sair-spotify", {}),
        "equipe-tickets": ("tickets", {}),
        "equipe-cadastros": ("cadastros", {}),
        "equipe-streamers": ("streamers", {}),
        "equipe-candidaturas": ("candidaturas-lider", {}),
        "equipe-ia": ("ia-status", {}),
        "equipe-punicoes": ("ia-punicoes", {}),
        "equipe-ponto": ("ponto-relatorio", {"periodo": "semana"}),
        "publicar-jornal": ("jornal-publicar", {}),
        "redacao": ("redacao", {}),
        "fund-jogadores": ("jogadores", {}), "fund-cidade": ("cidade", {}),
        "fund-servidor": ("servidor", {}),
        "fund-relatorios": ("relatorios", {}), "fund-orgs": ("orgs", {}),
        "fund-pedidos": ("pedidos", {}),
        "fund-recrutamento": ("recrutamento", {}),
        "fund-rede": ("rede-status", {}),
    }
    if acao in simples:
        nome, opts = simples[acao]
        return _via_comando(interacao, nome, opts)
    if acao == "orgs":
        return resposta(_texto_orgs_publico(),
                        components=componentes_menu("inicio"))
    if acao == "recrutamento-status":
        return resposta(_texto_orgs_publico(),
                        components=componentes_menu("recrutamento"))
    if acao == "meu-cadastro":
        return resposta(_meu_cadastro_texto(user),
                        components=componentes_menu("cadastro"))
    return resposta("Botão não reconhecido.")


def _resposta_categoria(categoria, interacao):
    if categoria not in MENU_TEXTOS:
        return resposta(texto_menu_principal(), components=componentes_menu())
    if categoria == "equipe" and not eh_equipe_interacao(interacao):
        return resposta("🔒 SOMENTE O PAULO USA ESTA PARTE DO MENU.",
                        components=componentes_menu())
    if categoria == "admin" and not eh_admin_alto(interacao):
        return resposta("🔒 SOMENTE O PAULO USA ESTA PARTE DO MENU.", components=componentes_menu())
    if categoria == "fundador" and not eh_fundador(interacao):
        return resposta("👑 SOMENTE O FUNDADOR USA O PAINEL DO CRIADOR.",
                        components=componentes_menu())
    texto = MENU_TEXTOS[categoria]
    if categoria == "ponto":
        texto = texto_painel_ponto()
    elif categoria == "admin":
        texto = texto_painel_admin()
    return resposta(texto, components=componentes_menu(categoria))


def tratar_menu_modal(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    campos = {}
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            campos[comp.get("custom_id", "")] = \
                str(comp.get("value", "")).strip()
    if custom.startswith("menu_modal:cadastro:"):
        org_id = custom.split(":", 2)[2]
        return _via_comando(interacao, "cadastro", {
            "nick": campos.get("nick"), "organizacao": org_id,
            "leis_rp": campos.get("leis_rp", "").upper() == "SIM"})
    if custom.startswith("menu_modal:midia:"):
        bot_chave = custom.split(":", 2)[2]
        return _via_comando(interacao, "publicar-materia", {
            "bot": bot_chave, "titulo": campos.get("titulo"),
            "texto": campos.get("texto"),
            "participantes": campos.get("participantes")})
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    if acao not in MENU_MODAIS:
        return resposta("Formulário não reconhecido.")
    _titulo, _campos, comando = MENU_MODAIS[acao]
    opts = dict(campos)
    if acao == "musica-volume":
        try:
            opts["volume"] = int(float(opts.get("volume") or 0))
        except ValueError:
            return resposta("VOLUME INVÁLIDO: DIGITE UM NÚMERO DE 0 A 100.")
    if acao == "confirmar-pix":
        opts["conferi_no_banco"] = \
            campos.get("conferi", "").upper() == "SIM"
        opts.pop("conferi", None)
    return _via_comando(interacao, comando, opts)



def tratar_componente(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    if custom.startswith(("cor_decisao:", "cbot_decisao:")):
        prefixo, decisao, codigo = custom.split(":", 2)
        return decidir_correcao(
            interacao, "cbot" if prefixo == "cbot_decisao" else "cor",
            decisao == "aprovar", codigo)
    if custom.startswith("bbr_chave:"):
        if not eh_paulo(interacao):
            return resposta("🔒 O **/chave** É SOMENTE DO PAULO.")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        if custom == "bbr_chave:delete":
            _apagar_resposta_depois(interacao, 0)
            return {"type": 7, "data": {
                "content": "🗑️ Resposta privada apagada.",
                "components": [], "flags": 64}}
        return _resposta_chave(
            _chaves_cmds().handle_button(user.get("id"), custom), interacao)
    if custom.startswith("bbr_stream_"):
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        return _botao_streamer(interacao, custom, user)
    if custom.startswith("tila:"):
        if not eh_admin_alto(interacao):
            return resposta("🔒 A **TILA** SÓ OBEDECE À ADMINISTRAÇÃO "
                            "ALTA (PAULO).")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        acao_t = custom.split(":", 1)[1]
        if acao_t in ("status", "ajuda", "historico"):
            return resposta(tila.executar(
                acao_t, identidade=str(user.get("id")), ator=ator),
                components=tila.componentes())
        if acao_t in ("pesquisar", "direitos"):
            return resposta(
                f"🧠 Use `/tila acao:{acao_t} texto:<o que procurar>` "
                "para a Tila pesquisar com protocolo.",
                components=tila.componentes())
        return resposta("Botão da Tila não reconhecido.")
    if custom.startswith("lari:"):
        if not eh_paulo(interacao):
            return resposta("🔒 A **LARI** SÓ OBEDECE AO PAULO.")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        acao_l = custom.split(":", 1)[1]
        if acao_l in ("falar", "pesquisar"):
            return {"type": 9, "data": lari.modal(acao_l)}
        ordens_l = {"status": "Lari status",
                    "monitorar": "Lari monitora tudo",
                    "bugs": "Lari procura bugs",
                    "bots": "Lari corrige os bots",
                    "tarefas": "Lari tarefas",
                    "historico": "Lari historico"}
        if acao_l in ordens_l:
            return resposta(lari.executar_ordem(
                ordens_l[acao_l], origem="discord",
                identidade=str(user.get("id")), ator=ator),
                components=lari.componentes())
        return resposta("Botao da Lari nao reconhecido.")
    if custom.startswith("corretor:"):
        if not eh_paulo(interacao):
            return resposta("🔒 O 🩺 **CORRETOR DOS BOTS** É "
                            "SOMENTE DO PAULO.")
        acao_c = custom.split(":", 1)[1]
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        if acao_c == "aprovar-correcao":
            return resposta_decisao_correcoes("cbot")
        modais_c = {
            "autocorrigir": "bots-autocorrigir",
            "registrar-erro": "bots-registrar-erro",
            "resolver-erro": "bots-resolver-erro"}
        if acao_c in modais_c:
            return modal_admin(modais_c[acao_c])
        if acao_c == "unificada":
            return resposta(
                manutencao_unificada.texto_status(ator),
                components=manutencao_unificada.componentes())
        if acao_c == "lari":
            return resposta(
                lari.executar_ordem(
                    "Lari status", origem="discord",
                    identidade=str(user.get("id")), ator=ator),
                components=lari.componentes())
        if acao_c == "bot-manutencao":
            return resposta(bot_manutencao.texto_status(),
                            components=corretor_bots.componentes())
        leituras_c = {
            "status": "bots-status",
            "diagnosticar": "bots-diagnosticar",
            "erros": "bots-erros",
            "logs": "bots-logs",
            "historico": "bots-historico"}
        if acao_c in leituras_c:
            try:
                return resposta(
                    _executar_corretor_bots(
                        leituras_c[acao_c], {}, ator),
                    components=corretor_bots.componentes())
            except ValueError as exc:
                return resposta("⚠️ " + str(exc))
        return resposta("Botão do corretor não reconhecido.")
    if custom.startswith("instru:"):
        return instrucoes_ia.tratar_componente(interacao, resposta)
    if custom.startswith("sala:"):
        return sala_comando.tratar_componente(
            interacao, resposta, eh_paulo(interacao))
    if custom.startswith("cartjust:"):
        return cartorio_justica.tratar_componente(
            interacao, resposta, eh_fundador(interacao))
    if custom == "adm_cat" or custom.startswith("adm_act:"):
        return tratar_admin_componente(interacao)
    if custom.startswith("unif:"):
        if not eh_paulo(interacao):
            return resposta("🔒 A MANUTENÇÃO UNIFICADA É SOMENTE DO "
                            "PAULO.")
        acao_u = custom.split(":", 1)[1]
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        if acao_u == "corrigir":
            return resposta_decisao_correcoes("cor")
        modais_u = {"registrar-bug": "uni-registrar-bug",
                    "atualizacao": "uni-atualizacao",
                    "varredura": "uni-varredura",
                    "sistema-ativar": "uni-sistema-ativar",
                    "sistema-desativar": "uni-sistema-desativar",
                    "testador-rodar": "uni-testador-rodar"}
        if acao_u in modais_u:
            return modal_admin(modais_u[acao_u])
        if acao_u == "bot-manutencao":
            return resposta(bot_manutencao.texto_status(),
                            components=manutencao_unificada.componentes())
        leituras_u = {"status": "uni-status", "conecte": "uni-conecte",
                      "mapa": "uni-mapa", "bugs": "uni-bugs",
                      "tarefas": "uni-tarefas",
                      "historico": "uni-historico",
                      "testador-status": "uni-testador-status",
                      "testador-historico": "uni-testador-historico"}
        if acao_u in leituras_u:
            try:
                return resposta(
                    _executar_unificada(leituras_u[acao_u], {}, ator),
                    components=manutencao_unificada.componentes())
            except ValueError as exc:
                return resposta("⚠️ " + str(exc))
        return resposta("Botao nao reconhecido.")
    if custom.startswith("apkmanut:"):
        acao_a = custom.split(":", 1)[1]
        # Leitura/varredura: cargo FUNDADOR tambem pode. O resto
        # (promover, rollback, registrar) continua so o Paulo.
        if acao_a in ("varredura", "status", "bugs", "correcoes",
                      "tarefas", "historico", "sistemas"):
            if not pode_varredura(interacao):
                return resposta("🔒 A varredura do APK é do FUNDADOR.")
        elif not eh_fundador(interacao):
            return resposta("🔒 A MANUTENÇÃO DO APK É SOMENTE DO "
                            "FUNDADOR (PAULO).")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        if acao_a == "corrigir":
            return resposta_decisao_correcoes("cor")
        modais = {"log": "apk-log",
                  "registrar-bug": "apk-registrar-bug",
                  "atualizacao": "apk-atualizacao",
                  "versao-teste": "apk-versao-teste",
                  "confirmar-teste": "apk-confirmar-teste",
                  "promover": "apk-promover",
                  "rollback": "apk-rollback",
                  "varredura": "apk-varredura"}
        if acao_a in modais:
            return modal_admin(modais[acao_a])
        leituras = {"status": "apk-status", "bugs": "apk-bugs",
                    "correcoes": "apk-correcoes",
                    "tarefas": "apk-tarefas",
                    "historico": "apk-historico",
                    "sistemas": "apk-sistemas"}
        if acao_a in leituras:
            try:
                return resposta(
                    _executar_apk_manutencao(
                        leituras[acao_a], {}, ator),
                    components=apk_manutencao.componentes())
            except ValueError as exc:
                return resposta("⚠️ " + str(exc))
        return resposta("Botao nao reconhecido.")
    if custom.startswith("guardia:"):
        if not eh_admin_alto(interacao):
            return resposta("🔒 A BLESS GUARDIÃ SÓ OBEDECE AO PAULO.")
        acao_g = custom.split(":", 1)[1]
        if acao_g == "bugs":
            return resposta(manutencao_ia.texto_bugs())
        if acao_g == "status":
            return resposta(manutencao_ia.texto_status(),
                            components=manutencao_ia.componentes())
        if acao_g == "varredura":
            r = manutencao_ia.varredura()
            return resposta("🔎 " + r["resumo"] + "\n\n"
                            + manutencao_ia.texto_bugs())
        if acao_g == "atualizar":
            return modal_admin("guardia-atualizar")
        if acao_g == "relatorio":
            return modal_admin("guardia-relatorio")
        if acao_g == "correcoes":
            return resposta_decisao_correcoes("cor")
        return resposta("Botao nao reconhecido.")
    if custom == "menu_cat" or custom.startswith(
            ("menu:", "menu_org_", "menu_estacao")):
        return tratar_menu_componente(interacao)

    if custom == "ponto_org":
        valores = interacao.get("data", {}).get("values") or []
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        return acao_ponto("entrar", member, user,
                          valores[0] if valores else None)
    if custom.startswith("ponto:"):
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        return acao_ponto(custom.split(":", 1)[1], member, user)
    if custom.startswith("lider:"):
        org_id = custom.split(":", 1)[1]
        if org_id not in ORGANIZACOES_LIDER:
            return resposta("ORGANIZAÇÃO/FACÇÃO NÃO ENCONTRADA.")
        if not recrutamento_aberto(org_id):
            nome, _tipo = ORGANIZACOES_LIDER[org_id]
            return resposta(f"🔴 **RECRUTAMENTO FECHADO — {nome}**\n"
                            "AGUARDE O ANÚNCIO DE ABERTURA NO DISCORD.")
        return modal_lider(org_id)
    if custom.startswith("lider_prova:"):
        codigo = custom.split(":", 1)[1]
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        with db() as con:
            row = con.execute("SELECT * FROM candidaturas_lider WHERE id=?",
                              (codigo,)).fetchone()
        if not row:
            return resposta("CANDIDATURA NÃO ENCONTRADA.")
        if str(row["discord_user_id"]) != str(user.get("id", "")):
            return resposta("ESTA PROVA PERTENCE A OUTRO CANDIDATO.")
        if row["prova_em"]:
            return resposta(f"VOCÊ JÁ FEZ A PROVA: **{row['prova_acertos']}/{row['prova_total']} = {row['prova_nota']:.0f}%** — **{row['status']}**.")
        return modal_prova_lider(codigo)
    if custom.startswith("lider_fase3:"):
        codigo = custom.split(":", 1)[1]
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        with db() as con:
            row = con.execute("SELECT * FROM candidaturas_lider WHERE id=?",
                              (codigo,)).fetchone()
        if not row:
            return resposta("CANDIDATURA NÃO ENCONTRADA.")
        if str(row["discord_user_id"]) != str(user.get("id", "")):
            return resposta("ESTA CANDIDATURA PERTENCE A OUTRO CANDIDATO.")
        if row["fase3_em"]:
            return resposta("VOCÊ JÁ RESPONDEU A FASE 3.\n\n"
                            + texto_chamada_entrevista(
                                codigo, row["organizacao_nome"]))
        if row["status"] != "APROVADO_PROVA":
            return resposta("FAÇA E PASSE NA FASE 2 (90%) ANTES DA FASE 3.")
        return modal_fase3(codigo, row["organizacao_id"])
    if custom.startswith("ticket_rate:"):
        partes = custom.split(":")
        try:
            row = avaliar_ticket(partes[1], partes[2], user.get("id"))
            return resposta(f"⭐ Obrigado! Avaliação {row['avaliacao_nota']}/5 "
                            f"registrada no ticket `{partes[1]}`.")
        except (ValueError, IndexError) as exc:
            return resposta(str(exc))
    if custom.startswith(("ticket_claim:", "ticket_close:")):
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        if not eh_equipe_interacao(interacao):
            return resposta("🔒 SOMENTE O PAULO REIVINDICA/FECHA TICKETS.")
        codigo = custom.split(":", 1)[1]
        try:
            if custom.startswith("ticket_claim:"):
                row = reivindicar_ticket(codigo, user)
                return resposta(
                    f"🙋 **VOCÊ REIVINDICOU** {protocolo_texto(row)} — "
                    f"atenda **{row['nick']}** aqui.")
            _row, msg = fechar_ticket(codigo, f"discord:{user.get('id')}")
            return resposta(f"🔒 `{codigo}` — {msg}")
        except ValueError as exc:
            return resposta(str(exc))
    if custom.startswith("ticket:"):
        tipo = normalizar_tipo_ticket(custom.split(":", 1)[1])
        if tipo not in TIPOS_TICKET:
            return resposta("CATEGORIA DE TICKET INVÁLIDA.")
        return modal_ticket(tipo)
    if custom.startswith("comprar:"):
        produto_id = custom.split(":", 1)[1]
        prod = produto(produto_id)
        if not prod:
            return resposta("Produto nao existe mais.")
        return {"type": 9, "data": {
            "title": f"Comprar {prod['nome']}",
            "custom_id": f"comprar_modal:{produto_id}",
            "components": [{"type": 1, "components": [{
                "type": 4, "custom_id": "nick", "label": "Nick exato na cidade",
                "style": 1, "required": True, "min_length": 3, "max_length": 24,
                "placeholder": "Nome_Sobrenome"}]}]}}
    return resposta("Botao nao reconhecido.")


def tratar_modal(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
    if custom.startswith("lari_modal:"):
        if not eh_paulo(interacao):
            return resposta("🔒 A **LARI** SÓ OBEDECE AO PAULO.")
        respostas = {}
        for row in interacao.get("data", {}).get("components", []):
            for comp in row.get("components", []):
                respostas[comp.get("custom_id", "")] = comp.get("value", "")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        ator = f"discord:{user.get('id')}"
        if custom == "lari_modal:pesquisar":
            ordem = "Lari pesquisa na internet " + str(
                respostas.get("consulta", ""))
        else:
            ordem = str(respostas.get("ordem", ""))
        return resposta(lari.executar_ordem(
            ordem, origem="discord", identidade=str(user.get("id")),
            ator=ator), components=lari.componentes())
    if custom.startswith("instru_modal:"):
        return instrucoes_ia.tratar_modal(interacao, resposta)
    if custom.startswith("sala_modal:"):
        return sala_comando.tratar_modal(
            interacao, resposta, eh_paulo(interacao))
    if custom.startswith("cartjust_modal:"):
        return cartorio_justica.tratar_modal(
            interacao, resposta, eh_fundador(interacao))
    if custom.startswith("adm_modal:"):
        return tratar_admin_modal(interacao)
    if custom.startswith("menu_modal:"):
        return tratar_menu_modal(interacao)
    if custom.startswith("lider_prova_modal:"):
        codigo = custom.split(":", 1)[1]
        respostas = {}
        for row in interacao.get("data", {}).get("components", []):
            for comp in row.get("components", []):
                respostas[comp.get("custom_id", "")] = comp.get("value", "")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        try:
            row, acertos, total, nota, aprovado = corrigir_prova_lider(
                codigo, respostas, user)
        except ValueError as exc:
            return resposta(str(exc))
        if aprovado:
            return resposta(
                f"✅ **FASE 2 — APROVADO NA PROVA: {row['organizacao_nome']}**\n"
                f"NOTA: **{acertos}/{total} = {nota:.0f}%** (MÍNIMO: 90%)\n"
                f"CÓDIGO: **{codigo}**\n\n"
                f"**AGORA A FASE 3 — PERGUNTAS DE {row['organizacao_nome']}:**\n"
                "TOQUE NO BOTÃO ABAIXO E RESPONDA SOBRE A ORGANIZAÇÃO/"
                "FACÇÃO DA SUA CANDIDATURA. DEPOIS DAS 3 FASES, VOCÊ "
                "ENTRA NA CALL DE ENTREVISTA COM OS ADMINS.",
                components=[{"type": 1, "components": [{
                    "type": 2, "style": 3,
                    "label": "📝 RESPONDER FASE 3",
                    "custom_id": f"lider_fase3:{codigo}"}]}])
        return resposta(
            f"❌ **REPROVADO NA PROVA — {row['organizacao_nome']}**\n"
            f"NOTA: **{acertos}/{total} = {nota:.0f}%** (MÍNIMO: 90%)\n"
            f"CÓDIGO: **{codigo}**\n\n"
            "VOCÊ NÃO PASSOU DESTA VEZ. ESTUDE AS REGRAS DA CIDADE "
            "E FAÇA NOVA CANDIDATURA QUANDO ESTIVER PREPARADO.")
    if custom.startswith("lider_fase3_modal:"):
        codigo = custom.split(":", 1)[1]
        respostas = {}
        for row_c in interacao.get("data", {}).get("components", []):
            for comp in row_c.get("components", []):
                respostas[comp.get("custom_id", "")] = comp.get("value", "")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        try:
            row = salvar_fase3(codigo, respostas, user)
        except ValueError as exc:
            return resposta(str(exc))
        return resposta(
            f"✅ **3 FASES CONCLUÍDAS — {row['organizacao_nome']}**\n"
            f"CÓDIGO: **{codigo}**\n\n"
            + texto_chamada_entrevista(codigo, row["organizacao_nome"]),
            components=[{"type": 1, "components": [{
                "type": 2, "style": 5,
                "label": "🎙️ ENTRAR NA CALL DE ENTREVISTA",
                "url": f"https://discord.com/channels/{GUILD_ID}/"
                       f"{SALA_ESPERA_ENTREVISTA_ID}"}]}])
    if custom.startswith("lider_modal:"):
        org_id = custom.split(":", 1)[1]
        respostas = {}
        for row in interacao.get("data", {}).get("components", []):
            for comp in row.get("components", []):
                respostas[comp.get("custom_id", "")] = comp.get("value", "")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        try:
            codigo, nome, tipo = salvar_candidatura_lider(org_id, respostas, user)
        except ValueError as exc:
            return resposta(str(exc))
        return resposta(
            f"✅ **CANDIDATURA ENVIADA — {nome}**\n"
            f"CÓDIGO: **{codigo}**\nTIPO: **{tipo}**\n\n"
            + "**FASE 1 CONCLUÍDA ✅ — AGORA A FASE 2:**\n\n"
            + texto_prova_lider() + "\n\n"
            "NÃO ENVIE SENHA, CÓDIGO OU PAGAMENTO PARA SER LÍDER.",
            components=[{"type": 1, "components": [{
                "type": 2, "style": 3, "label": "RESPONDER PROVA",
                "custom_id": f"lider_prova:{codigo}"}]}])
    if custom.startswith(("ticket_modal:", "adm_modal:")):
        tipo = custom.split(":", 1)[1]
        campos = {}
        for row_c in interacao.get("data", {}).get("components", []):
            for comp in row_c.get("components", []):
                campos[comp.get("custom_id", "")] = comp.get("value", "")
        member = interacao.get("member") or {}
        user = member.get("user") or interacao.get("user") or {}
        try:
            rede = rede_por_guild(interacao.get("guild_id"))
            codigo, prioridade, canal_id = criar_ticket(
                tipo, campos.get("nick"), campos.get("descricao"), user,
                origem_guild_id=interacao.get("guild_id"),
                organizacao_id=(rede or {}).get("organizacao_id"))
        except ValueError as exc:
            return resposta(str(exc))
        extra = (f"\nAtendimento privado: <#{canal_id}> — mande foto/print "
                 "lá se tiver." if canal_id else
                 "\nA equipe foi avisada; guarde o código.")
        return resposta(
            f"🎫 **TICKET ABERTO — `{codigo}`**\n"
            "Guarde o código: ele é o seu protocolo de atendimento.\n"
            f"{TIPOS_TICKET[tipo][0]} · PRIORIDADE **{prioridade}** "
            f"(triagem da IA){extra}\n"
            f"Conferir depois: `/meu-ticket codigo:{codigo}`")
    if not custom.startswith("comprar_modal:"):
        return resposta("Formulario nao reconhecido.")
    produto_id = custom.split(":", 1)[1]
    nick = ""
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            if comp.get("custom_id") == "nick":
                nick = comp.get("value", "").strip()
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    try:
        pedido_id, prod = criar_pedido(produto_id, nick, user.get("id"))
        return resposta_pedido(pedido_id, prod, nick)
    except ValueError as exc:
        return resposta(str(exc))


# lari/conecte fazem rede (ordem/status): deferir (type 5) e editar depois,
# senao o Discord corta em 3s e o Paulo ve erro de permissao/sem resposta.
# Somente comandos locais/sem rede podem responder direto. Qualquer
# comando que chama Discord, OptikLink, voz ou valida link externo fica
# fora desta lista: o Discord corta a interacao em 3 segundos, entao ele
# recebe o "pensando" (type 5) na hora e a resposta e editada depois.
# "formulario-lider" precisa ser imediato porque a resposta e um modal
# (type 9); modal nao pode ser aberto depois de deferir a interacao.
COMANDOS_RAPIDOS = {"menu", "inicio", "ajuda",
                    "guardia", "manutencao", "moderadora",
                    "organizacao", "atendimento", "cartorio",
                    "news", "cidade", "isac", "muse", "aprovar",
                    "recusar", "sistema-ia", "ias",
                    "jornal", "redacao",
                    "admin-comandos", "ponto", "ponto-entrar", "ponto-sair",
                    "ponto-pausa", "ponto-status", "ponto-relatorio",
                    "painel", "loja", "catalogo", "comprar", "pedido",
                    "apelar", "ia-status", "ia-punicoes", "cadastro",
                    "cadastros", "streamers", "streamer-codigo",
                    "codigo-progresso", "streamer-nivel", "pedidos",
                    "candidaturas-lider", "recrutamento", "ticket",
                    "meu-ticket", "tickets", "rede-status", "rede-convite",
                    "recrutamento-org", "formulario-lider", "fila",
                    "agora", "pular", "pausar", "continuar",
                    "parar-musica", "volume", "sair-spotify", "chave"}


def _comando_rapido(nome):
    if stone_pix.ativo() and nome in ("comprar", "pedido"):
        return False  # chamada Stone pode passar dos 3s do Discord
    return nome in COMANDOS_RAPIDOS


def _responder_depois(interacao, funcao=None):
    """Comandos que leem/escrevem via OptikLink podem passar dos 3s
    do Discord. Responde 'pensando' (type 5) na hora e edita a
    resposta original pelo webhook da interacao (sem token do bot)."""
    token = interacao.get("token", "")
    app_id = str(interacao.get("application_id") or APP_ID)

    def trabalhar():
        inicio = time.time()
        rotulo = ((interacao.get("data") or {}).get("name")
                  or (interacao.get("data") or {}).get("custom_id")
                  or "?")
        try:
            resultado = (funcao or tratar_comando)(interacao)
            dados = resultado.get("data", {}) if isinstance(resultado, dict) else {}
            if isinstance(resultado, dict) and resultado.get("type") == 9:
                # Modal nao abre depois do defer; nunca deveria cair aqui.
                corpo = {"content": "Toque no botao de novo para abrir "
                                    "o formulario."}
            else:
                corpo = {"content": dados.get("content", "Pronto.")}
                if dados.get("components"):
                    corpo["components"] = dados["components"]
                if dados.get("embeds"):
                    corpo["embeds"] = dados["embeds"]
        except Exception as exc:
            print(f"[discord] deferido erro {type(exc).__name__} "
                  f"interacao={rotulo}", flush=True)
            try:
                corretor_bots.registrar_erro(
                    "principal",
                    f"Erro deferido na interação {rotulo}",
                    f"{type(exc).__name__}: {exc}", "alta",
                    ator="discord:deferido")
            except Exception:
                pass
            corpo = {"content": "⚠️ Erro interno registrado no "
                                "🩺 CORRETOR DOS BOTS. "
                                "Nada foi liberado."}
        for tentativa in (1, 2):
            req = urllib.request.Request(
                f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
                "/messages/@original",
                data=json.dumps(corpo, ensure_ascii=False).encode(),
                method="PATCH")
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "BlessBrasilPainel/1.0")
            try:
                urllib.request.urlopen(req, timeout=15).read()
                print(f"[discord] deferido ok interacao={rotulo} "
                      f"{int((time.time() - inicio) * 1000)}ms",
                      flush=True)
                return
            except Exception as exc:
                print(f"[discord] deferido PATCH falhou "
                      f"tentativa={tentativa} {type(exc).__name__} "
                      f"interacao={rotulo}", flush=True)
                if tentativa == 1:
                    time.sleep(1)

    threading.Thread(target=trabalhar, daemon=True).start()
    return {"type": 5, "data": {"flags": 64}}


def _componente_lento(custom):
    """Botoes/menus que fazem rede antes de responder.

    Botoes que abrem modal (lider, ticket, comprar, menu_modal e
    adm_act com campos) ficam imediatos de proposito: depois de deferir,
    o Discord nao deixa abrir o formulario.
    """
    if custom.startswith(("ticket_claim:", "ticket_close:",
                          "menu:fund-", "menu:equipe-",
                          "menu:publicar-jornal", "menu:musica-",
                          "guardia:bugs", "guardia:status",
                          "guardia:varredura", "guardia:correcoes",
                          "unif:status", "unif:conecte", "unif:mapa",
                          "unif:bugs", "unif:tarefas", "unif:historico",
                          "unif:testador-status",
                          "unif:testador-historico",
                          "unif:bot-manutencao",
                          "apkmanut:status", "apkmanut:bugs",
                          "apkmanut:correcoes", "apkmanut:tarefas",
                          "apkmanut:historico", "apkmanut:sistemas",
                          "lari:status", "lari:monitorar",
                          "lari:bugs", "lari:bots",
                          "corretor:status",
                          "corretor:diagnosticar",
                          "corretor:erros", "corretor:logs",
                          "corretor:historico",
                          "corretor:unificada",
                          "corretor:lari",
                          "corretor:bot-manutencao")):
        return True
    if custom == "menu_estacao":
        return True
    if custom.startswith("adm_act:"):
        acao = custom.split(":", 1)[1]
        return acao in ACOES_ADMIN and ACOES_ADMIN[acao][4] is None
    return False


def qr_png_do_pedido(codigo):
    """PNG do QR do pedido (codigo aleatorio de 12 caracteres e a
    unica credencial; quem tem o codigo ja recebeu o copia-e-cola)."""
    if not ORDER_OK.match(codigo or ""):
        return None
    with db() as con:
        row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                          (codigo,)).fetchone()
    if not row or row["provedor"] != "pix_direto" or not row["qr_code"]:
        return None
    return pix_direto.qr_png(row["qr_code"])


def tratar_interacao(interacao):
    tipo = interacao.get("type")
    if tipo == 1:
        return {"type": 1}
    guild_interacao = str(interacao.get("guild_id", GUILD_ID))
    # Botoes Bless (bbr_) reconhecidos em todos os DCs, inclusive principal.
    if str(interacao.get("data", {}).get("custom_id", "")).startswith(
            "bbr_chave:"):
        return tratar_componente(interacao)
    # Cadastro/nome de administracao: botoes aprovar/recusar/historico,
    # modal e comando /nomeadmin (senha segura so no site).
    _cad = cadastro_discord.tratar_interacao(interacao)
    if _cad is not None:
        return _cad
    if str(interacao.get("data", {}).get("custom_id", "")).startswith("bbr_"):
        resultado_bbr = ia_discord.processar_botao_http(interacao)
        if resultado_bbr is not None:
            return resultado_bbr
    if guild_interacao != GUILD_ID:
        # DCs oficiais Bless Brasil: vinculados por padrao.
        if guild_interacao in ("1587470507249508506",
                               "1587477700770136139"):
            custom_oficial = interacao.get("data", {}).get("custom_id", "")
            if str(custom_oficial).startswith("bbr_"):
                resultado_botao = ia_discord.processar_botao_http(interacao)
                if resultado_botao is not None:
                    return resultado_botao
            rede = {"organizacao_id": None, "oficial": True}
        else:
            rede = rede_por_guild(guild_interacao)
        if not rede:
            return resposta("Este Discord ainda não foi vinculado à rede Bless Brasil.")
        permitidos = {"ticket", "meu-ticket", "tickets", "ticket-fechar",
                      "ticket-reivindicar", "ticket-perguntar", "apelar",
                      "ia-status", "ia-punicoes", "rede-status",
                      "rede-sincronizar", "cadastro", "loja", "catalogo",
                      "tocar", "fila", "agora", "pular", "pausar",
                      "continuar", "parar-musica", "volume",
                      "sair-spotify", "menu", "inicio", "ajuda", "ponto",
                      "ponto-entrar", "ponto-sair", "ponto-pausa",
                      "ponto-status", "recrutamento-org",
                      "formulario-lider", "jornal", "comprar", "pedido",
                      "cadastro", "apelar", "chave", "nomeadmin"}
        nome_interacao = interacao.get("data", {}).get("name", "")
        custom_interacao = interacao.get("data", {}).get("custom_id", "")
        if tipo == 2 and nome_interacao not in permitidos:
            return resposta("Use este comando no Discord geral Bless Brasil.")
        if tipo in (3, 5) and not custom_interacao.startswith(
                ("ticket", "comprar", "menu", "ponto", "lider", "bbr_")):
            return resposta("Use este botão/formulário no Discord geral Bless Brasil.")
    if tipo == 2:
        nome = interacao.get("data", {}).get("name", "")
        # Sistema da IA separado do bot (backend/sistema_ia): responde
        # as IAs pelo nome na hora, sem rede; None = bot antigo.
        # Se ele falhar, lari/conecte seguem deferidos (rede do bot).
        try:
            import sistema_ia
            resultado_ia = sistema_ia.tratar_interacao(interacao)
        except Exception:
            resultado_ia = None
        if resultado_ia is not None:
            return resultado_ia
        if not _comando_rapido(nome) and interacao.get("token"):
            return _responder_depois(interacao)
        return tratar_comando(interacao)
    if tipo == 3:
        custom_c = interacao.get("data", {}).get("custom_id", "")
        if interacao.get("token") and _componente_lento(custom_c):
            return _responder_depois(interacao, tratar_componente)
        return tratar_componente(interacao)
    if tipo == 5:
        # Formulario ja enviado nunca precisa abrir outro modal; deferir
        # todos protege contra Discord/OptikLink/validacao de link
        # passarem dos 3s (ticket, admin, menu, lider e compra).
        if interacao.get("token"):
            return _responder_depois(interacao, tratar_modal)
        return tratar_modal(interacao)
    return resposta("Interacao nao suportada.")


ia_discord.REDE_GUILD_INFO = rede_por_guild


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def responder(self, codigo, obj):
        corpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path.startswith("/pix/qr/") and self.path.endswith(".png"):
            codigo = self.path[len("/pix/qr/"):-4].upper()
            png = qr_png_do_pedido(codigo)
            if not png:
                return self.responder(404, {"erro": "pedido nao encontrado"})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("Content-Length", str(len(png)))
            self.end_headers()
            self.wfile.write(png)
            return
        if self.path == "/health":
            return self.responder(200, {"ok": True, "servico": "discord-painel-loja",
                                        "pix_configurado": bool(pix_key()), "menu_clicavel": True,
                                        "assinatura_configurada": bool(PUBLIC_KEY_HEX)})
        return self.responder(404, {"erro": "nao encontrado"})

    def do_POST(self):
        if self.path != "/discord/interactions":
            return self.responder(404, {"erro": "nao encontrado"})
        n = int(self.headers.get("Content-Length", 0))
        if n <= 0 or n > 65536:
            return self.responder(400, {"erro": "corpo invalido"})
        body = self.rfile.read(n)
        signature = self.headers.get("X-Signature-Ed25519", "")
        timestamp = self.headers.get("X-Signature-Timestamp", "")
        if not PUBLIC_KEY_HEX or not verify_signature(
                PUBLIC_KEY_HEX, signature, timestamp, body):
            return self.responder(401, {"erro": "assinatura invalida"})
        try:
            interacao = json.loads(body)
        except Exception:
            return self.responder(400, {"erro": "json invalido"})
        return self.responder(200, tratar_interacao(interacao))


if __name__ == "__main__":
    db().close()
    print(f"[DISCORD PAINEL] ouvindo em 0.0.0.0:{PORT} "
          f"pix={'configurado' if pix_key() else 'FALTA LOJA_PIX_CHAVE'}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
