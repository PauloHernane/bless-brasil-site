#!/usr/bin/env python3
"""Monitoracao geral do Bless Brasil (somente leitura).

Agrega, sem inventar numero: servidores Brasilia (SA-MP/open.mp) e RJ
(jogo proprio/Render), jogadores, APK (versoes publicadas e erros),
Discords (membros, tickets, Patroa), sites e painel Render,
doacoes/diamantes/processos/contas e alertas derivados.

Cada bloco traz "estado": conectado | parcial | indisponivel, para a
tela mostrar a verdade quando uma fonte ainda nao esta ligada (ex.:
servidor RJ sem hospedagem, banco efemero do Render free apagado).
Nenhum segredo, senha, token, email ou CPF sai daqui.
"""
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
SITE = os.environ.get("SITE_OFICIAL_URL",
                      "https://paulohernane.github.io/bless-brasil-site")
PAINEL = os.environ.get("PUBLIC_BASE_URL",
                        "https://bless-brasil-painel-admin.onrender.com")

GUILDS = [
    ("principal", "Principal", "1585410202503741553",
     "https://discord.gg/EM4hHKfAe4"),
    ("organizacoes", "Organizações", "1587470507249508506",
     "https://discord.gg/rpzwZPaWtH"),
    ("tickets", "Tickets", "1587477700770136139",
     "https://discord.gg/ZZUC75bn5V"),
]

_cache = {}
_trava = threading.Lock()


def _cache_get(chave, ttl, produtor):
    agora = time.time()
    with _trava:
        item = _cache.get(chave)
        if item and agora - item[0] < ttl:
            return item[1]
    valor = produtor()
    with _trava:
        _cache[chave] = (agora, valor)
    return valor


def _http(url, timeout=4):
    inicio = time.time()
    req = urllib.request.Request(
        url, headers={"User-Agent": "BlessBrasilMonitor/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            corpo = resp.read(200000)
            return {"ok": 200 <= resp.status < 400,
                    "status": resp.status,
                    "ms": round((time.time() - inicio) * 1000),
                    "corpo": corpo}
    except Exception as exc:
        return {"ok": False, "status": None,
                "ms": round((time.time() - inicio) * 1000),
                "erro": type(exc).__name__, "corpo": b""}


def _http_json(url, timeout=4):
    r = _http(url, timeout)
    dados = None
    if r["corpo"]:
        try:
            dados = json.loads(r["corpo"].decode("utf-8", "replace"))
        except Exception:
            dados = None
    r["json"] = dados
    r.pop("corpo", None)
    return r


def _db(nome_env, arquivo):
    caminho = Path(os.environ.get(nome_env, STATE / arquivo))
    if not caminho.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True,
                              timeout=3)
        con.row_factory = sqlite3.Row
        return con
    except Exception:
        return None


def _contar(con, sql, params=()):
    try:
        row = con.execute(sql, params).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:
        return None


def _soma(con, sql, params=()):
    try:
        row = con.execute(sql, params).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:
        return None


# ---------------- servidores ----------------

def _servidor_brasilia(resumo):
    info = (resumo or {}).get("servidor") or {}
    ponte = (resumo or {}).get("ponte") or {}
    jogadores = ponte.get("players") or [
        {"nome": p.get("nome"), "level": p.get("score"),
         "org": "—", "ping": "-", "logado": True}
        for p in (info.get("lista_query") or [])]
    online = bool(info.get("online"))
    return {
        "id": "brasilia", "nome": "Brasília", "tipo": "SA-MP / open.mp",
        "estado": "conectado" if online else "indisponivel",
        "online": online,
        "jogadores_online": ponte.get("online", info.get("players", 0))
        if online else 0,
        "jogadores_max": info.get("max"),
        "hostname": info.get("hostname"), "gamemode": info.get("gamemode"),
        "mapa": info.get("mapa") or info.get("mapname"),
        "com_senha": info.get("com_senha"),
        "recursos": (resumo or {}).get("recursos"),
        "ponte_ligada": bool((resumo or {}).get("ponte_ligada")),
        "jogadores": jogadores[:100],
        "detalhe": ("servidor respondendo" if online else
                    "servidor sem resposta na consulta agora"),
    }


def _servidor_rj():
    def buscar():
        r = _http_json(f"{SITE}/servidor-godot.json")
        cfg = r.get("json") or {}
        online = bool(cfg.get("online")) and bool(cfg.get("endereco"))
        return {
            "id": "rj", "nome": cfg.get("nome") or "RJ",
            "tipo": "Jogo próprio (Godot) / Render",
            "estado": "conectado" if online else "parcial",
            "online": online,
            "jogadores_online": cfg.get("jogadores") if online else 0,
            "jogadores_max": cfg.get("max_jogadores"),
            "endereco_configurado": bool(cfg.get("endereco")),
            "config_publicada": bool(r["ok"] and cfg),
            "detalhe": ("servidor RJ ligado na configuração oficial"
                        if online else
                        "configuração publicada, mas servidor RJ ainda "
                        "não hospedado/ligado — o botão ONLINE do APK "
                        "só conecta depois da hospedagem"),
        }
    return _cache_get("rj", 60, buscar)


# ---------------- APK ----------------

def _apk():
    def buscar():
        r = _http_json(f"{SITE}/update.json")
        u = r.get("json") or {}
        erros = {"ultimas_24h": 0, "ultimos_7d": 0, "recentes": []}
        caminho = Path(os.environ.get(
            "AUTONOMIA_ESTADO_PATH", STATE / "autonomia-estado.json"))
        if caminho.exists():
            try:
                estado = json.loads(caminho.read_text(encoding="utf-8"))
                eventos = estado.get("erros_apk") or []
                agora = int(time.time())
                erros["ultimas_24h"] = sum(
                    1 for e in eventos
                    if agora - int(e.get("quando") or 0) < 86400)
                erros["ultimos_7d"] = sum(
                    1 for e in eventos
                    if agora - int(e.get("quando") or 0) < 7 * 86400)
                erros["recentes"] = [
                    {"quando": e.get("quando"),
                     "aparelho": e.get("aparelho"),
                     "android": e.get("android"),
                     "causa": e.get("causa")}
                    for e in eventos[-10:]][::-1]
            except Exception:
                pass
        return {
            "estado": "conectado" if r["ok"] and u else "indisponivel",
            "update_publicado": bool(r["ok"] and u),
            "versao_oficial": u.get("versionName") or u.get("version"),
            "version_code": u.get("versionCode"),
            "obrigatoria": u.get("mandatory"),
            "cache_versao": u.get("cacheVersion"),
            "dados_versao": u.get("dataVersion"),
            "apk_url": u.get("apkUrl"),
            "erros": erros,
            "detalhe": ("update.json oficial respondendo"
                        if r["ok"] else "update.json sem resposta"),
        }
    return _cache_get("apk", 60, buscar)


# ---------------- Discord / Patroa / tickets ----------------

def _discord_membros():
    def buscar():
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        saida = []
        for gid, nome, guild_id, convite in GUILDS:
            item = {"id": gid, "nome": nome, "guild_id": guild_id,
                    "convite": convite, "membros": None,
                    "online_aproximado": None,
                    "estado": "parcial",
                    "detalhe": "bot sem token no Render"}
            if token:
                req = urllib.request.Request(
                    "https://discord.com/api/v10/guilds/"
                    f"{guild_id}?with_counts=true",
                    headers={"Authorization": f"Bot {token}",
                             "User-Agent": "BlessBrasilMonitor/1.0"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        dados = json.loads(resp.read().decode())
                    item.update({
                        "membros": dados.get("approximate_member_count"),
                        "online_aproximado":
                            dados.get("approximate_presence_count"),
                        "estado": "conectado",
                        "detalhe": "contagem aproximada do Discord"})
                except Exception as exc:
                    item["detalhe"] = (
                        "não consegui contar agora "
                        f"({type(exc).__name__}); confira intents do bot")
            saida.append(item)
        return saida
    return _cache_get("discord_membros", 180, buscar)


def _tickets_e_patroa():
    tickets = {"estado": "indisponivel", "abertos": None,
               "em_atendimento": None, "fechados": None,
               "parados_24h": None, "por_tipo": {}, "recentes": []}
    con = _db("DISCORD_PAINEL_DB", "discord-painel.db")
    if con:
        try:
            tickets["abertos"] = _contar(
                con, "SELECT COUNT(*) FROM tickets_players WHERE "
                     "status IN ('ABERTO','PENDENTE','NOVO')")
            tickets["em_atendimento"] = _contar(
                con, "SELECT COUNT(*) FROM tickets_players WHERE "
                     "status='EM_ATENDIMENTO'")
            tickets["fechados"] = _contar(
                con, "SELECT COUNT(*) FROM tickets_players WHERE "
                     "status='FECHADO'")
            tickets["parados_24h"] = _contar(
                con, "SELECT COUNT(*) FROM tickets_players WHERE "
                     "status IN ('ABERTO','PENDENTE','NOVO') AND "
                     "criado_em<?", (int(time.time()) - 86400,))
            try:
                tickets["por_tipo"] = {
                    r[0]: r[1] for r in con.execute(
                        "SELECT tipo, COUNT(*) FROM tickets_players "
                        "WHERE status NOT IN ('FECHADO') GROUP BY tipo")}
            except Exception:
                pass
            try:
                tickets["recentes"] = [dict(r) for r in con.execute(
                    "SELECT protocolo,tipo,nick,prioridade,status,"
                    "criado_em FROM tickets_players "
                    "ORDER BY criado_em DESC LIMIT 10")]
            except Exception:
                pass
            tickets["estado"] = "conectado"
        finally:
            con.close()
    ativa = os.environ.get("IA_DISCORD_ATIVA", "1") == "1"
    gateway = None
    modulo = sys.modules.get("ia_discord")
    if modulo is not None:
        try:
            gateway = dict(getattr(modulo, "ESTADO", {}) or {})
        except Exception:
            gateway = None
    patroa = {
        "estado": "conectado" if ativa else "parcial",
        "ativa": ativa,
        "modo": os.environ.get("IA_DISCORD_MODO", "punir"),
        "gateway": (gateway or {}).get("gateway"),
        "mensagens_processadas": (gateway or {}).get("mensagens"),
        "detalhe": ("Patroa ligada: responde tickets e perguntas "
                    "chamadas/sem staff" if ativa else
                    "Patroa desligada por IA_DISCORD_ATIVA=0"),
    }
    return tickets, patroa


# ---------------- sites / Render ----------------

def _sites():
    alvos = [
        ("site_oficial", "Site oficial", f"{SITE}/"),
        ("conta", "Minha conta (site ↔ APK)", f"{SITE}/conta.html"),
        ("painel_publico", "Painel público / monitor",
         f"{SITE}/painel.html"),
        ("forum", "Fórum oficial", f"{SITE}/forum.html"),
        ("update_json", "update.json do APK", f"{SITE}/update.json"),
        ("servidor_godot", "Config servidor RJ",
         f"{SITE}/servidor-godot.json"),
        ("painel_render", "Painel admin (Render)", f"{PAINEL}/health"),
        ("jornal", "Jornal Bless News", f"{PAINEL}/jornal.html"),
    ]

    def buscar():
        def um(alvo):
            sid, nome, url = alvo
            r = _http(url, timeout=6)
            return {"id": sid, "nome": nome, "url": url,
                    "online": bool(r["ok"]), "status_http": r["status"],
                    "ms": r["ms"],
                    "estado": "conectado" if r["ok"] else "indisponivel"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(um, alvos))
    return _cache_get("sites", 60, buscar)


# ---------------- economia / contas / processos ----------------

def _economia():
    doacoes = {"estado": "indisponivel", "confirmadas": None,
               "pendentes": None, "total_centavos": None,
               "meta_centavos": None, "recentes": []}
    con = _db("DOACOES_DB_PATH", "doacoes.db")
    if con:
        try:
            doacoes["confirmadas"] = _contar(
                con, "SELECT COUNT(*) FROM doacoes "
                     "WHERE status='confirmada'")
            doacoes["pendentes"] = _contar(
                con, "SELECT COUNT(*) FROM doacoes "
                     "WHERE status='pendente'")
            doacoes["total_centavos"] = _soma(
                con, "SELECT COALESCE(SUM(valor_centavos),0) FROM "
                     "doacoes WHERE status='confirmada'")
            try:
                row = con.execute(
                    "SELECT valor FROM doacoes_config WHERE "
                    "chave='meta_centavos'").fetchone()
                doacoes["meta_centavos"] = int(row[0]) if row else 10000
            except Exception:
                doacoes["meta_centavos"] = 10000
            try:
                doacoes["recentes"] = [dict(r) for r in con.execute(
                    "SELECT codigo,CASE WHEN anonima THEN 'Anônimo' "
                    "ELSE nick END AS nick,valor_centavos,status,"
                    "criado_em FROM doacoes ORDER BY criado_em DESC "
                    "LIMIT 10")]
            except Exception:
                pass
            doacoes["estado"] = "conectado"
        finally:
            con.close()

    diamantes = {"estado": "indisponivel", "saldo_total": None,
                 "movimentos": None, "pedidos_pendentes": None,
                 "recentes": []}
    con = _db("DIAMANTES_DB_PATH", "diamantes.db")
    if con:
        try:
            diamantes["saldo_total"] = _soma(
                con, "SELECT COALESCE(SUM(delta),0) FROM "
                     "diamantes_ledger")
            diamantes["movimentos"] = _contar(
                con, "SELECT COUNT(*) FROM diamantes_ledger")
            diamantes["pedidos_pendentes"] = _contar(
                con, "SELECT COUNT(*) FROM diamantes_pedidos WHERE "
                     "status='PENDENTE_ENTREGA'")
            try:
                diamantes["recentes"] = [dict(r) for r in con.execute(
                    "SELECT nick,servidor,delta,motivo,criado_em FROM "
                    "diamantes_ledger ORDER BY id DESC LIMIT 10")]
            except Exception:
                pass
            diamantes["estado"] = "conectado"
        finally:
            con.close()

    processos = {"estado": "indisponivel", "abertos": None,
                 "total": None, "recentes": []}
    con = _db("CARTORIO_DB", "cartorio-justica.db")
    if con:
        try:
            processos["total"] = _contar(
                con, "SELECT COUNT(*) FROM processos")
            processos["abertos"] = _contar(
                con, "SELECT COUNT(*) FROM processos WHERE "
                     "status NOT IN ('ENCERRADO','ARQUIVADO','FECHADO',"
                     "'JULGADO')")
            try:
                processos["recentes"] = [dict(r) for r in con.execute(
                    "SELECT protocolo,nick,crime,status,multa,criado_em "
                    "FROM processos ORDER BY criado_em DESC LIMIT 10")]
            except Exception:
                pass
            processos["estado"] = "conectado"
        finally:
            con.close()

    contas = {"estado": "indisponivel", "total": None,
              "brasilia": None, "rj": None, "sessoes_apk_ativas": None,
              "recuperacoes_abertas": None}
    con = _db("CONTAS_JOGADOR_DB_PATH", "contas-jogador.db")
    if con:
        try:
            agora = int(time.time())
            contas["total"] = _contar(
                con, "SELECT COUNT(*) FROM contas_jogador")
            contas["brasilia"] = _contar(
                con, "SELECT COUNT(*) FROM conta_servidores WHERE "
                     "servidor='brasilia'")
            contas["rj"] = _contar(
                con, "SELECT COUNT(*) FROM conta_servidores WHERE "
                     "servidor='rj'")
            contas["sessoes_apk_ativas"] = _contar(
                con, "SELECT COUNT(*) FROM conta_sessoes WHERE "
                     "tipo='apk' AND revogada_em IS NULL AND "
                     "expira_em>?", (agora,))
            contas["recuperacoes_abertas"] = _contar(
                con, "SELECT COUNT(*) FROM conta_recuperacao_pedidos "
                     "WHERE status='ABERTO'")
            contas["estado"] = "conectado"
        finally:
            con.close()
    return doacoes, diamantes, processos, contas


# ---------------- alertas e coleta ----------------

def _alertas(dados, resumo):
    alertas = []

    def add(nivel, titulo, detalhe, acao=None):
        alertas.append({"nivel": nivel, "titulo": titulo,
                        "detalhe": detalhe, "acao_segura": acao})

    bsb = dados["servidores"]["brasilia"]
    rj = dados["servidores"]["rj"]
    if not bsb["online"]:
        add("critica", "Servidor Brasília sem resposta",
            "A consulta ao SA-MP/open.mp não respondeu agora. "
            "Verifique antes de reiniciar.", "reiniciar_servidor")
    if not rj["online"]:
        add("media", "Servidor RJ ainda não ligado",
            rj["detalhe"])
    erros24 = dados["apk"]["erros"]["ultimas_24h"]
    if erros24 >= 5:
        add("alta", f"{erros24} erros de APK nas últimas 24h",
            "Padrão repetido: veja aparelhos/causas recentes no "
            "bloco APK antes de publicar correção.")
    elif erros24:
        add("baixa", f"{erros24} erro(s) de APK nas últimas 24h",
            "Acompanhe se repetir no mesmo aparelho/Android.")
    tickets = dados["discord"]["tickets"]
    if tickets.get("parados_24h"):
        add("alta", f"{tickets['parados_24h']} ticket(s) parados "
                    "há mais de 24h",
            "Priorize atendimento ou peça ajuda da staff.")
    elif tickets.get("abertos"):
        add("media", f"{tickets['abertos']} ticket(s) abertos",
            "Tickets aguardando atendimento.")
    if not dados["discord"]["patroa"]["ativa"]:
        add("media", "Patroa desligada",
            dados["discord"]["patroa"]["detalhe"])
    for site in dados["sites"]:
        if not site["online"]:
            add("alta", f"{site['nome']} sem resposta",
                f"{site['url']} não respondeu na última checagem.")
    eco = dados["economia"]
    if eco["doacoes"].get("pendentes"):
        add("media",
            f"{eco['doacoes']['pendentes']} doação(ões) pendentes",
            "Só confirme depois de conferir o recebimento; anúncio "
            "só após confirmação.")
    if eco["diamantes"].get("pedidos_pendentes"):
        add("media",
            f"{eco['diamantes']['pedidos_pendentes']} pedido(s) de "
            "diamantes pendentes de entrega",
            "Entrega no jogo pelo protocolo BBR-DIA.")
    if eco["processos"].get("abertos"):
        add("baixa", f"{eco['processos']['abertos']} processo(s) "
                     "abertos", "Justiça da cidade com casos em aberto.")
    if eco["contas"].get("recuperacoes_abertas"):
        add("media",
            f"{eco['contas']['recuperacoes_abertas']} recuperação(ões) "
            "de conta abertas",
            "Staff gera código temporário após conferir identidade.")
    for achado in (resumo or {}).get("ia") or []:
        if achado.get("severidade") in ("critica", "alta"):
            add(achado["severidade"],
                "IA observadora: " + str(achado.get("titulo", "")),
                str(achado.get("solucao_sugerida", "")),
                achado.get("acao_segura"))
    ordem = {"critica": 0, "alta": 1, "media": 2, "baixa": 3}
    alertas.sort(key=lambda a: ordem.get(a["nivel"], 9))
    return alertas


def coletar(resumo_cidade=None):
    """Monta o painel geral. resumo_cidade vem de painel.resumo()."""
    resumo = resumo_cidade or {}
    tickets, patroa = _tickets_e_patroa()
    doacoes, diamantes, processos, contas = _economia()
    dados = {
        "hora": int(time.time()),
        "servidores": {
            "brasilia": _servidor_brasilia(resumo),
            "rj": _servidor_rj(),
        },
        "cidade": {
            "sqlite": resumo.get("sqlite"),
            "eventos_recentes": (resumo.get("eventos") or [])[-25:],
            "ia_achados": resumo.get("ia") or [],
            "ia_auto_seguro": bool(resumo.get("ia_auto_seguro")),
            "ponte_estado": resumo.get("ponte_estado") or {},
        },
        "apk": _apk(),
        "discord": {
            "servidores": _discord_membros(),
            "tickets": tickets,
            "patroa": patroa,
        },
        "sites": _sites(),
        "economia": {
            "doacoes": doacoes, "diamantes": diamantes,
            "processos": processos, "contas": contas,
        },
        "avisos_banco": (
            "Render free tem disco efêmero: contas/doações/diamantes "
            "podem apagar em deploy/restart; o registro durável fica "
            "no Discord. Para lançamento oficial, disco/banco "
            "persistente precisa de aprovação."),
    }
    dados["alertas"] = _alertas(dados, resumo)
    dados["resumo_geral"] = {
        "brasilia_online": dados["servidores"]["brasilia"]["online"],
        "rj_online": dados["servidores"]["rj"]["online"],
        "jogadores_brasilia":
            dados["servidores"]["brasilia"]["jogadores_online"],
        "jogadores_rj": dados["servidores"]["rj"]["jogadores_online"],
        "tickets_abertos": tickets.get("abertos"),
        "alertas_criticos": sum(
            1 for a in dados["alertas"] if a["nivel"] == "critica"),
        "alertas_total": len(dados["alertas"]),
        "sites_online": sum(1 for s in dados["sites"] if s["online"]),
        "sites_total": len(dados["sites"]),
    }
    return dados
