#!/usr/bin/env python3
"""Backend seguro das interacoes do Discord - Bless Brasil.

Um unico servico HTTPS recebe as interacoes do bot (slash commands,
botoes e modais), confere a assinatura Ed25519 do Discord e:

- Painel do criador: somente o dono da guild (ou cargo Fundador
  configurado) no canal privado do painel. As acoes reaproveitam a
  ponte painel_admin.inc via painel.executar_acao (lista fechada).
- Loja Pix MANUAL (escolha do Paulo, sem Mercado Pago/provedor):
  o jogador gera o pedido, paga na chave Pix direta e o FUNDADOR
  confirma no Discord depois de conferir no banco. Comprovante/print
  nunca libera. Apos a confirmacao, a entrega e escrita em
  scriptfiles/LojaPixPendentes/<nick>.ini via OptikLink e a gamemode
  aplica Coins/VIP uma unica vez (online em ate 30s, offline no login).

Segredos somente em variaveis do host: DISCORD_PUBLIC_KEY,
OPTIKLINK_API_KEY (lida por painel.py). A chave Pix exibida vem de
LOJA_PIX_CHAVE. Nada de token/senha em arquivo ou log.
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
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import painel

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))
PUBLIC_KEY_HEX = os.environ.get("DISCORD_PUBLIC_KEY", "")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
PANEL_CHANNEL_ID = os.environ.get("DISCORD_PAINEL_CHANNEL_ID", "1586919208317620224")
FOUNDER_ROLE_ID = os.environ.get("DISCORD_FUNDADOR_ROLE_ID", "1586169380738441406")
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "")
APP_ID = os.environ.get("DISCORD_APP_ID", "1586886677857837300")
PIX_KEY = os.environ.get("LOJA_PIX_CHAVE", "")
PIX_RECEIVER = os.environ.get("LOJA_PIX_RECEBEDOR", "Paulo Hernane")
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
        _CRYPTO.EVP_PKEY_new_raw_public_key_ex.restype = ctypes.c_void_p
        _CRYPTO.EVP_MD_CTX_new.restype = ctypes.c_void_p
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
    if not PIX_KEY:
        raise ValueError("chave Pix ainda nao configurada no backend")
    pedido_id = "BB-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                                 for _ in range(12))
    with db() as con:
        pendente = con.execute(
            "SELECT id FROM pedidos_manuais WHERE lower(nick)=lower(?) "
            "AND status IN ('aguardando_confirmacao','confirmado')", (nick,)).fetchone()
        if pendente:
            raise ValueError(f"ja existe pedido pendente para este nick: {pendente['id']}")
        con.execute(
            "INSERT INTO pedidos_manuais(id,nick,produto_id,produto_nome,"
            "valor_centavos,status,discord_user_id,criado_em) VALUES(?,?,?,?,?,?,?,?)",
            (pedido_id, nick, prod["id"], prod["nome"], prod["preco_centavos"],
             "aguardando_confirmacao", str(discord_user_id), int(time.time())))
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
    auditar(ator, "pedido_recusado", f"{pedido_id} {motivo}")
    return row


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
    linhas = ["**🛒 LOJA BLESS BRASIL — Pix direto**", ""]
    for p in catalogo():
        linhas.append(f"• **{p['nome']}** — {dinheiro(p['preco_centavos'])}")
    linhas += ["", "Use `/comprar` ou os botoes do canal de compras.",
               "Apos pagar, aguarde o fundador conferir no banco e confirmar. "
               "Comprovante sozinho nao libera."]
    return "\n".join(linhas)


def texto_pedido(pedido_id, prod, nick):
    return (f"**Pedido {pedido_id} criado**\n"
            f"Produto: **{prod['nome']}**\nNick: **{nick}**\n"
            f"Valor exato: **{dinheiro(prod['preco_centavos'])}**\n"
            f"Chave Pix (e-mail): `{PIX_KEY}`\nRecebedor: {PIX_RECEIVER}\n\n"
            f"Pague o valor exato e avise no suporte com o codigo **{pedido_id}**. "
            "O fundador confere no banco e confirma; so entao o beneficio e liberado. "
            "Nao envie senha de nada.")


def opcoes(interacao):
    out = {}
    for opt in interacao.get("data", {}).get("options", []):
        if "value" in opt:
            out[opt["name"]] = opt["value"]
        for sub in opt.get("options", []):
            out[sub["name"]] = sub.get("value")
    return out


def eh_fundador(interacao):
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    if OWNER_ID and str(user.get("id")) == OWNER_ID:
        return True
    return FOUNDER_ROLE_ID in [str(r) for r in member.get("roles", [])]


def no_canal_painel(interacao):
    return str(interacao.get("channel_id")) == PANEL_CHANNEL_ID


def exigir_fundador(interacao):
    if not eh_fundador(interacao):
        return resposta("Somente o Fundador pode usar o painel do criador.")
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


ADMIN_ACOES = {
    "expulsar": "kick", "banir": "ban", "desbanir": "desban",
    "congelar": "congelar", "descongelar": "descongelar", "curar": "curar",
    "mutar": "mutar", "desmutar": "desmutar", "cadeia": "cadeia",
    "soltar": "soltar", "mensagem-jogador": "mensagem",
    "teleportar": "teleportar", "org-remover": "org_remover",
    "org-convidar": "org_convidar", "respawn-veiculos": "respawn_veiculos",
}


def tratar_comando(interacao):
    nome = interacao.get("data", {}).get("name", "")
    opts = opcoes(interacao)
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    ator = f"discord:{user.get('id')}"

    if nome in ("loja", "catalogo"):
        return resposta(texto_loja(), ephemeral=False)
    if nome == "comprar":
        try:
            pedido_id, prod = criar_pedido(opts.get("produto"), opts.get("nick"),
                                           user.get("id"))
            return resposta(texto_pedido(pedido_id, prod, opts.get("nick")))
        except ValueError as exc:
            return resposta(str(exc))
    if nome == "pedido":
        codigo = str(opts.get("codigo", "")).strip().upper()
        with db() as con:
            row = con.execute("SELECT * FROM pedidos_manuais WHERE id=?",
                              (codigo,)).fetchone()
        if not row:
            return resposta("Pedido nao encontrado.")
        return resposta(f"Pedido **{row['id']}**: {row['produto_nome']} para "
                        f"**{row['nick']}** — status **{row['status']}**.")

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
                            "Loja: `/pedidos` `/confirmar-pagamento`")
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
        if nome in ("cargos", "suporte"):
            return resposta(resumo_texto("orgs" if nome == "cargos" else "relatorios"))
    except ValueError as exc:
        return resposta("⚠️ " + str(exc))
    except Exception as exc:
        auditar(ator, "erro", type(exc).__name__)
        return resposta("⚠️ Erro interno registrado na auditoria. Nada foi liberado.")
    return resposta("Comando nao reconhecido pelo backend do painel.")


def tratar_componente(interacao):
    custom = interacao.get("data", {}).get("custom_id", "")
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
        return resposta(texto_pedido(pedido_id, prod, nick))
    except ValueError as exc:
        return resposta(str(exc))


COMANDOS_RAPIDOS = {"painel", "loja", "catalogo", "comprar", "pedido",
                    "pedidos", "recusar-pagamento"}


def _responder_depois(interacao):
    """Comandos que leem/escrevem via OptikLink podem passar dos 3s
    do Discord. Responde 'pensando' (type 5) na hora e edita a
    resposta original pelo webhook da interacao (sem token do bot)."""
    token = interacao.get("token", "")
    app_id = str(interacao.get("application_id") or APP_ID)

    def trabalhar():
        try:
            resultado = tratar_comando(interacao)
            dados = resultado.get("data", {}) if isinstance(resultado, dict) else {}
            corpo = {"content": dados.get("content", "Pronto.")}
            if dados.get("components"):
                corpo["components"] = dados["components"]
            if dados.get("embeds"):
                corpo["embeds"] = dados["embeds"]
        except Exception:
            corpo = {"content": "⚠️ Erro interno. Nada foi liberado."}
        req = urllib.request.Request(
            f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
            "/messages/@original",
            data=json.dumps(corpo, ensure_ascii=False).encode(),
            method="PATCH")
        req.add_header("Content-Type", "application/json")
        req.add_header("User-Agent", "BlessBrasilPainel/1.0")
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception:
            pass

    threading.Thread(target=trabalhar, daemon=True).start()
    return {"type": 5, "data": {"flags": 64}}


def tratar_interacao(interacao):
    tipo = interacao.get("type")
    if tipo == 1:
        return {"type": 1}
    if str(interacao.get("guild_id", GUILD_ID)) != GUILD_ID:
        return resposta("Este bot atende somente o servidor Bless Brasil.")
    if tipo == 2:
        nome = interacao.get("data", {}).get("name", "")
        if nome not in COMANDOS_RAPIDOS and interacao.get("token"):
            return _responder_depois(interacao)
        return tratar_comando(interacao)
    if tipo == 3:
        return tratar_componente(interacao)
    if tipo == 5:
        return tratar_modal(interacao)
    return resposta("Interacao nao suportada.")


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
        if self.path == "/health":
            return self.responder(200, {"ok": True, "servico": "discord-painel-loja",
                                        "pix_configurado": bool(PIX_KEY),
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
          f"pix={'configurado' if PIX_KEY else 'FALTA LOJA_PIX_CHAVE'}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
