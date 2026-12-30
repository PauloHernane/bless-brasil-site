#!/usr/bin/env python3
"""Autonomia segura do Bless Brasil (monitor + recuperacao limitada).

Objetivo: se a Muse/humano nao estiver disponivel, os bots continuam
vigilando o essencial e fazendo somente recuperacoes seguras e
reversiveis. Isto NAO e uma IA programadora: nao escreve correcao nova,
nao publica APK, nao apaga canal, nao mexe em senha/conta/dinheiro.

Faz sozinho:
- checa painel publico, site, update.json, links de APK/cache/dados e
  servidor de jogo (OptikLink + query SA-MP);
- alerta no canal de logs/staff quando algo cai e quando volta
  (somente nas transicoes, com confirmacao de 2 checagens);
- reinicia o servidor de jogo se ele ficar offline, com trava
  anti-loop (espera, intervalo minimo e teto de tentativas);
- confere o guia fixado nos anuncios dos 3 Discords e refixa/reposta
  se sumir (no maximo 1 vez por dia em cada canal);
- lembra tickets abertos parados ha muito tempo (nao fecha sozinho);
- classifica relatorios de erro do APK por regras conhecidas e sugere
  o passo da staff.

Segredos somente em variaveis do host (DISCORD_BOT_TOKEN e a chave da
OptikLink, esta ultima usada via gancho de painel.py).
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
ESTADO_PATH = Path(os.environ.get(
    "AUTONOMIA_ESTADO_PATH", STATE / "autonomia-estado.json"))
DB_TICKETS = Path(os.environ.get(
    "DISCORD_PAINEL_DB", STATE / "discord-painel.db"))

ATIVO = os.environ.get("AUTONOMIA_ATIVA", "1") == "1"
INTERVALO_SEG = max(120, int(os.environ.get("AUTONOMIA_INTERVALO_SEG", "300")))
FALHAS_PARA_ALERTAR = max(1, int(os.environ.get("AUTONOMIA_FALHAS", "2")))
CANAL_LOG = os.environ.get(
    "DISCORD_AUTONOMIA_LOG_CHANNEL_ID",
    os.environ.get("DISCORD_ADMIN_LOG_CHANNEL_ID", "1586960365038870672"))
PAINEL_URL = os.environ.get(
    "PUBLIC_BASE_URL", "https://bless-brasil-painel-admin.onrender.com")
SITE_URL = os.environ.get(
    "BLESS_SITE_URL", "https://paulohernane.github.io/bless-brasil-site/")
UPDATE_URL = os.environ.get(
    "BLESS_UPDATE_URL",
    "https://paulohernane.github.io/bless-brasil-site/update.json")
OPT_SERVER = os.environ.get("OPTIKLINK_SERVER_ID", "dc741216")

# Recuperacao do servidor de jogo: conservadora de proposito.
JOGO_OFFLINE_SEG = max(300, int(os.environ.get(
    "AUTONOMIA_JOGO_OFFLINE_SEG", "600")))          # 10 min offline
RESTART_INTERVALO_SEG = max(900, int(os.environ.get(
    "AUTONOMIA_RESTART_INTERVALO_SEG", "1800")))    # 30 min entre tentativas
RESTART_MAX_JANELA = max(1, int(os.environ.get(
    "AUTONOMIA_RESTART_MAX", "2")))                 # tentativas por janela
RESTART_JANELA_SEG = max(3600, int(os.environ.get(
    "AUTONOMIA_RESTART_JANELA_SEG", "21600")))      # janela de 6h
TICKET_PARADO_SEG = max(3600, int(os.environ.get(
    "AUTONOMIA_TICKET_PARADO_SEG", str(72 * 3600))))

# Guia de instalacao fixado nos anuncios (postado em 2026-12-29).
GUIA_TEXTO = (
    "📱 **COMO BAIXAR E ENTRAR NO BLESS BRASIL**\n\n"
    "1. Baixe o APK no site oficial e instale\n"
    "2. Abra o app e permita as permissões que ele pedir\n"
    "3. Toque no botão azul **ATUALIZAR**\n"
    "4. Espere baixar a cidade (887 MB) — use Wi-Fi e tenha pelo "
    "menos 3 GB livres no celular. Não feche o app durante o download\n"
    "5. Quando terminar, o botão vira **JOGAR**. Toque e entre na "
    "cidade 🏙️\n\n"
    "⚠️ Se você já tinha o Bless instalado e der “App não instalado”, "
    "desinstale o antigo primeiro e instale o novo. Sua conta, "
    "personagem e bens ficam salvos no servidor, não perde nada.\n\n"
    "❓ Travou em algum passo? Abra um ticket que a equipe ajuda.")
GUIAS = [
    {"nome": "Principal", "canal": "1586159375544881273",
     "mensagem": "1587626619017760940"},
    {"nome": "Organizações", "canal": "1587472806541791242",
     "mensagem": "1587626645332828322"},
    {"nome": "Tickets", "canal": "1587618989348098100",
     "mensagem": "1587626676123344978"},
]

# Ganchos ligados por painel.py (evita import circular e segredo aqui).
OPTIK = None        # (metodo, caminho, corpo) -> dados da OptikLink
SAMP_INFO = None    # () -> {"online": bool, ...}
AUDITAR = None      # (evento, detalhe) -> None

_lock = threading.Lock()
_iniciado = False
_ultimo = {"quando": 0, "resumo": "ainda nao checou"}


# ---------------- estado persistente ----------------
def _ler_estado():
    try:
        return json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _salvar_estado(estado):
    try:
        tmp = ESTADO_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(estado, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(ESTADO_PATH)
    except Exception as exc:
        print(f"[autonomia] estado nao salvou {type(exc).__name__}",
              flush=True)


# ---------------- Discord ----------------
def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def discord_rest(metodo, caminho, corpo=None):
    if not _token():
        raise RuntimeError("sem DISCORD_BOT_TOKEN")
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}",
        data=json.dumps(corpo, ensure_ascii=False).encode()
        if corpo is not None else None,
        method=metodo)
    req.add_header("Authorization", _token())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilAutonomia/1.0")
    req.add_header("X-Audit-Log-Reason",
                   "Autonomia%20segura%20Bless%20Brasil")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def alertar(texto):
    """Posta no canal de logs/staff. Nunca menciona todo mundo."""
    try:
        discord_rest("POST", f"/channels/{CANAL_LOG}/messages",
                     {"content": texto[:1900],
                      "allowed_mentions": {"parse": []}})
        return True
    except Exception as exc:
        print(f"[autonomia] alerta falhou {type(exc).__name__}",
              flush=True)
        return False


def _auditar(evento, detalhe=""):
    if AUDITAR:
        try:
            AUDITAR(evento, detalhe)
        except Exception:
            pass


# ---------------- checagens HTTP ----------------
def _http_ok(url, parcial=False):
    """(ok, detalhe). parcial=True pede so o 1o byte (links grandes)."""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "BlessBrasilAutonomia/1.0"})
        if parcial:
            req.add_header("Range", "bytes=0-0")
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read(65536)
            return resp.status in (200, 206), f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, type(exc).__name__


def _http_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "BlessBrasilAutonomia/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read(262144).decode("utf-8", "replace"))


def checar_update_e_links():
    """update.json legivel + campos essenciais + links respondendo."""
    try:
        dados = _http_json(UPDATE_URL)
    except Exception as exc:
        return False, f"update.json nao leu ({type(exc).__name__})", {}
    faltando = [c for c in ("apkUrl", "cacheUrl", "cacheSha256",
                            "cacheSize") if not dados.get(c)]
    if faltando:
        return False, "update.json sem " + ", ".join(faltando), dados
    urls = {}
    for campo in ("apkUrl", "cacheUrl", "cacheLiteUrl", "cacheFullUrl",
                  "dataUrl"):
        if dados.get(campo):
            urls[str(dados[campo])] = campo
    quebrados = []
    for url, campo in urls.items():
        ok, detalhe = _http_ok(url, parcial=True)
        if not ok:
            quebrados.append(f"{campo} ({detalhe})")
    if quebrados:
        return False, "link(s) sem responder: " + ", ".join(quebrados), dados
    return True, f"versao {dados.get('versionName', '?')} e links ok", dados


def checar_jogo():
    """(ok, detalhe, estado_optiklink)."""
    estado = ""
    if OPTIK:
        try:
            r = OPTIK("GET", f"/api/client/servers/{OPT_SERVER}/resources",
                      None)
            estado = str((r.get("attributes") or {}).get(
                "current_state") or "")
        except Exception as exc:
            codigo = getattr(exc, "code", "")
            return False, (f"OptikLink nao respondeu "
                           f"({type(exc).__name__} {codigo})").strip(), ""
    samp_ok = None
    if SAMP_INFO:
        try:
            samp_ok = bool((SAMP_INFO() or {}).get("online"))
        except Exception:
            samp_ok = False
    if estado and estado != "running":
        return False, f"servidor de jogo em estado '{estado}'", estado
    if samp_ok is False:
        return False, "servidor nao responde a query do jogo", estado
    detalhe = "servidor de jogo online"
    if estado:
        detalhe += f" ({estado})"
    return True, detalhe, estado


def coletar():
    """Todas as checagens de saude. Retorna {chave: (ok, detalhe)}."""
    resultado = {}
    ok, det = _http_ok(PAINEL_URL.rstrip("/") + "/health")
    resultado["painel"] = (ok, f"painel publico: {det}")
    ok, det = _http_ok(SITE_URL)
    resultado["site"] = (ok, f"site oficial: {det}")
    ok, det, _dados = checar_update_e_links()
    resultado["update"] = (ok, det)
    ok, det, estado = checar_jogo()
    resultado["jogo"] = (ok, det)
    resultado["_estado_jogo"] = estado
    return resultado


# ---------------- recuperacao: servidor de jogo ----------------
def tentar_restart_jogo(estado, agora=None):
    """Restart com trava anti-loop. Retorna texto da acao ou ''."""
    agora = int(agora or time.time())
    offline_desde = int(estado.get("jogo_offline_desde") or 0)
    if not offline_desde or agora - offline_desde < JOGO_OFFLINE_SEG:
        return ""
    tentativas = [int(t) for t in estado.get("restart_tentativas", [])
                  if agora - int(t) < RESTART_JANELA_SEG]
    estado["restart_tentativas"] = tentativas
    if len(tentativas) >= RESTART_MAX_JANELA:
        if not estado.get("restart_teto_avisado"):
            estado["restart_teto_avisado"] = agora
            return ("teto de reinicios automaticos atingido "
                    f"({RESTART_MAX_JANELA} em "
                    f"{RESTART_JANELA_SEG // 3600}h); staff precisa olhar")
        return ""
    if tentativas and agora - tentativas[-1] < RESTART_INTERVALO_SEG:
        return ""
    if not OPTIK:
        return ""
    try:
        OPTIK("POST", f"/api/client/servers/{OPT_SERVER}/power",
              {"signal": "restart"})
    except Exception as exc:
        codigo = getattr(exc, "code", "")
        return (f"tentou reiniciar e a OptikLink recusou "
                f"({type(exc).__name__} {codigo})").strip()
    tentativas.append(agora)
    estado["restart_tentativas"] = tentativas
    _auditar("autonomia_restart_jogo", f"tentativa {len(tentativas)}")
    return (f"servidor offline ha {(agora - offline_desde) // 60} min: "
            f"reinicio automatico enviado "
            f"(tentativa {len(tentativas)}/{RESTART_MAX_JANELA})")


# ---------------- recuperacao: guia fixado ----------------
def conferir_guias(estado, agora=None):
    """Refixa/reposta o guia se sumir. Maximo 1 acao/canal/dia."""
    agora = int(agora or time.time())
    if agora - int(estado.get("guias_checado_em") or 0) < 6 * 3600:
        return []
    estado["guias_checado_em"] = agora
    acoes = []
    ids = dict(estado.get("guias_mensagens") or {})
    ultimas = dict(estado.get("guias_acao_em") or {})
    for guia in GUIAS:
        canal = guia["canal"]
        msg_id = str(ids.get(canal) or guia["mensagem"])
        try:
            fixadas = discord_rest("GET", f"/channels/{canal}/pins") or []
        except Exception:
            continue
        if any(str(m.get("id")) == msg_id for m in fixadas):
            continue
        if agora - int(ultimas.get(canal) or 0) < 24 * 3600:
            continue
        # A mensagem ainda existe? So refixa. Sumiu? Reposta e fixa.
        try:
            discord_rest("GET", f"/channels/{canal}/messages/{msg_id}")
            existe = True
        except urllib.error.HTTPError as exc:
            existe = exc.code != 404
            if not existe:
                pass
            else:
                continue
        except Exception:
            continue
        try:
            if not existe:
                nova = discord_rest(
                    "POST", f"/channels/{canal}/messages",
                    {"content": GUIA_TEXTO,
                     "allowed_mentions": {"parse": []}})
                msg_id = str(nova.get("id") or "")
                ids[canal] = msg_id
            if msg_id:
                discord_rest("PUT", f"/channels/{canal}/pins/{msg_id}")
                ultimas[canal] = agora
                acoes.append(
                    f"guia de instalacao {'repostado e ' if not existe else ''}"
                    f"fixado de novo nos anuncios ({guia['nome']})")
        except Exception as exc:
            print(f"[autonomia] guia {guia['nome']} falhou "
                  f"{type(exc).__name__}", flush=True)
    estado["guias_mensagens"] = ids
    estado["guias_acao_em"] = ultimas
    return acoes


# ---------------- recuperacao: tickets parados ----------------
def lembrar_tickets_parados(estado, agora=None):
    """Lembra ticket aberto parado. Nao fecha nem apaga nada."""
    agora = int(agora or time.time())
    if not DB_TICKETS.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{DB_TICKETS}?mode=ro", uri=True,
                              timeout=5)
        con.row_factory = sqlite3.Row
        linhas = con.execute(
            "SELECT id, protocolo, canal_id, status, criado_em, "
            "COALESCE(atualizado_em, criado_em) AS atualizado "
            "FROM tickets_players WHERE status <> 'FECHADO' "
            "AND canal_id IS NOT NULL AND canal_id <> '' "
            "AND COALESCE(atualizado_em, criado_em) < ? "
            "ORDER BY atualizado LIMIT 20",
            (agora - TICKET_PARADO_SEG,)).fetchall()
        con.close()
    except Exception:
        return []
    lembrados = dict(estado.get("tickets_lembrados") or {})
    acoes = []
    for row in linhas:
        chave = str(row["id"])
        if agora - int(lembrados.get(chave) or 0) < 24 * 3600:
            continue
        protocolo = row["protocolo"]
        rotulo = f"BBR-TKT-{int(protocolo):06d}" if protocolo else chave
        try:
            discord_rest(
                "POST", f"/channels/{row['canal_id']}/messages",
                {"content": (
                    "👑 **Patroa Bless Brasil** — este ticket esta "
                    "parado ha um tempo. Staff, consegue olhar? "
                    "Jogador, se ja resolveu, avisa aqui que a equipe "
                    "fecha com o protocolo."),
                 "allowed_mentions": {"parse": []}})
            lembrados[chave] = agora
            acoes.append(f"ticket parado lembrado ({rotulo})")
        except Exception:
            continue
    # Nao guarda lembrete velho para sempre.
    estado["tickets_lembrados"] = {
        k: v for k, v in lembrados.items() if agora - int(v) < 7 * 86400}
    return acoes


# ---------------- classificacao de erro do APK ----------------
_REGRAS_ERRO = [
    (r"libGTASA\.so|libbass\.so|libsamp\.so|FALTA UM ARQUIVO",
     "arquivo nativo do jogo nao extraido/encontrado",
     "pedir APK atualizado (extractNativeLibs) e reinstalar por cima; "
     "se persistir, exportar cache, desinstalar e instalar limpo"),
    (r"NoSuchFieldError|NoSuchMethodError|ClassNotFound|VerifyError",
     "APK com defeito de compilacao (campo/classe faltando)",
     "nao e o celular do jogador: gerar APK corrigido e publicar "
     "atualizacao; orientar voltar a versao anterior"),
    (r"texdb|cache.*(nao|não) (publicado|encontrado)|CACHE AINDA",
     "cidade/cache nao baixado ou incompleto",
     "conferir cacheUrl no update.json e mandar tocar ATUALIZAR no "
     "Wi-Fi com 3 GB livres; alternativa: importar cache do celular"),
    (r"SHA-256|sha256|corrompid|hash nao confere",
     "download corrompido ou hash do site desatualizado",
     "conferir cacheSha256/dataSha256 do update.json contra o arquivo "
     "hospedado; jogador tenta de novo no Wi-Fi"),
    (r"UnknownHost|SocketTimeout|ConnectException|sem internet|"
     r"network|timeout",
     "falha de rede no download/conexao",
     "jogador tenta no Wi-Fi; se varios relatarem, conferir site e "
     "links do Drive/GitHub"),
    (r"Permission|permissao|permissão|SecurityException",
     "permissao negada no Android",
     "orientar permitir armazenamento/microfone nas configuracoes do "
     "app e abrir de novo"),
    (r"SIGSEGV|SIGABRT|native crash|tombstone|lib.*\.so.*crash",
     "fechamento nativo do jogo (lib)",
     "coletar aparelho/Android/versao; conferir dados da cidade "
     "(data.zip) e compatibilidade da arquitetura"),
    (r"App nao instalado|App não instalado|INSTALL_FAILED|assinatura",
     "conflito de assinatura/versao ao instalar",
     "orientar desinstalar o antigo uma vez e instalar o novo; conta "
     "e personagem ficam no servidor"),
    (r"data/gta\.dat|gta\.dat|dados da cidade",
     "dados do jogo faltando (data.zip)",
     "conferir dataUrl/dataVersion no update.json e mandar atualizar "
     "os dados pelo app"),
]


def _numero(texto):
    achado = re.search(r"(\d+(?:[.,]\d+)?)", str(texto or ""))
    return float(achado.group(1).replace(",", ".")) if achado else None


def resumo_erro_apk(campos):
    """Causa provavel + passo da staff, por regras conhecidas."""
    texto = " ".join(str(campos.get(k) or "") for k in
                     ("etapa", "erro", "log"))
    # Compatibilidade do aparelho (somente dados tecnicos do app).
    android = _numero(campos.get("android"))
    if android is not None and android < 8:
        return ("Android antigo para o APK atual (minimo Android 8)",
                "orientar aparelho/Android mais novo; nao insistir na "
                "instalacao neste celular")
    abis = str(campos.get("abis") or "").lower()
    if abis and "arm64" not in abis and "armeabi" not in abis:
        return ("arquitetura do aparelho sem biblioteca do jogo",
                "registrar modelo/arquitetura e escalar: APK atual "
                "traz arm64-v8a e armeabi-v7a")
    espaco = _numero(campos.get("espaco_livre_gb") or
                     campos.get("espaco") or campos.get("armazenamento"))
    if espaco is not None and espaco < 3:
        return ("pouco espaco livre para baixar/descompactar a cidade",
                "orientar liberar pelo menos 3 GB e tocar ATUALIZAR "
                "de novo no Wi-Fi")
    ram = _numero(campos.get("ram_gb") or campos.get("ram"))
    if ram is not None and ram < 2 and re.search(
            r"fecha|crash|outofmemory|memoria|memória", texto, re.I):
        return ("pouca memoria RAM para o jogo",
                "orientar fechar outros apps e reiniciar o celular; "
                "se repetir, aparelho pode nao aguentar a cidade")
    for padrao, causa, passo in _REGRAS_ERRO:
        if re.search(padrao, texto, re.I):
            return causa, passo
    return ("causa ainda nao conhecida pelas regras",
            "staff coleta aparelho, Android, versao do APK e o passo "
            "exato; se repetir em varios jogadores, escalar para "
            "correcao de codigo")


def registrar_erro_apk(campos, agora=None):
    """Classifica e agrupa por aparelho/Android/causa (padrao p/ staff).

    Guarda somente dados tecnicos enviados pelo app, por 30 dias.
    Retorna causa, passo, contagens de 24h e se virou padrao repetido.
    """
    agora = int(agora or time.time())
    causa, passo = resumo_erro_apk(campos)
    aparelho = str(campos.get("aparelho") or "?")[:80]
    android = str(campos.get("android") or "?")[:40]
    with _lock:
        estado = _ler_estado()
        eventos = [e for e in estado.get("erros_apk", [])
                   if agora - int(e.get("quando") or 0) < 30 * 86400]
        eventos.append({"quando": agora, "aparelho": aparelho,
                        "android": android, "causa": causa})
        estado["erros_apk"] = eventos[-1000:]
        _salvar_estado(estado)
    recentes = [e for e in eventos if agora - int(e["quando"]) < 86400]
    mesmo_aparelho = sum(1 for e in recentes
                         if e["aparelho"] == aparelho)
    mesmo_android = sum(1 for e in recentes
                        if e["android"] == android and e["causa"] == causa)
    mesma_causa = sum(1 for e in recentes if e["causa"] == causa)
    return {"causa": causa, "passo": passo,
            "conhecida": not causa.startswith("causa ainda"),
            "ultimas_24h": {"mesmo_aparelho": mesmo_aparelho,
                            "mesmo_android_e_causa": mesmo_android,
                            "mesma_causa": mesma_causa},
            "padrao_repetido": mesmo_android >= 3 or mesma_causa >= 5}


# ---------------- ciclo principal ----------------
def ciclo(agora=None):
    """Uma rodada completa. Retorna lista de alertas/acoes."""
    agora = int(agora or time.time())
    with _lock:
        estado = _ler_estado()
        saude = coletar()
        estado_jogo = saude.pop("_estado_jogo", "")
        servicos = dict(estado.get("servicos") or {})
        mensagens = []
        for chave, (ok, detalhe) in saude.items():
            anterior = dict(servicos.get(chave) or {})
            falhas = 0 if ok else int(anterior.get("falhas") or 0) + 1
            alertado = bool(anterior.get("alertado"))
            if not ok and falhas >= FALHAS_PARA_ALERTAR and not alertado:
                mensagens.append(
                    f"🚨 **Autonomia Bless Brasil — caiu:** {detalhe}. "
                    "Vou continuar checando e aviso quando voltar.")
                alertado = True
                _auditar("autonomia_caiu", f"{chave}: {detalhe}")
            elif ok and alertado:
                mensagens.append(
                    f"✅ **Autonomia Bless Brasil — voltou:** {detalhe}.")
                alertado = False
                _auditar("autonomia_voltou", f"{chave}: {detalhe}")
            servicos[chave] = {"ok": ok, "falhas": falhas,
                               "alertado": alertado, "detalhe": detalhe,
                               "quando": agora}
        estado["servicos"] = servicos

        jogo_ok = bool((saude.get("jogo") or (True,))[0])
        if jogo_ok:
            estado["jogo_offline_desde"] = 0
            estado["restart_teto_avisado"] = 0
        elif not estado.get("jogo_offline_desde"):
            estado["jogo_offline_desde"] = agora
        if not jogo_ok:
            acao = tentar_restart_jogo(estado, agora)
            if acao:
                mensagens.append(f"🛠️ **Autonomia:** {acao}.")

        for acao in conferir_guias(estado, agora):
            mensagens.append(f"🛠️ **Autonomia:** {acao}.")
        for acao in lembrar_tickets_parados(estado, agora):
            mensagens.append(f"🎫 **Autonomia:** {acao}.")

        try:
            import youtube_oficial

            def _postar(canal, texto):
                try:
                    discord_rest("POST", f"/channels/{canal}/messages",
                                 {"content": texto[:1900],
                                  "allowed_mentions": {"parse": []}})
                    return True
                except Exception:
                    return False

            youtube_oficial.checar(estado, _postar)
        except Exception as exc:
            print(f"[autonomia] youtube falhou {type(exc).__name__}",
                  flush=True)

        _salvar_estado(estado)
        _ultimo["quando"] = agora
        _ultimo["resumo"] = "; ".join(
            f"{k}={'ok' if v[0] else 'FALHA'}" for k, v in saude.items())
        _ultimo["estado_jogo"] = estado_jogo
    for texto in mensagens:
        alertar(texto)
    return mensagens


def status():
    return {"ativo": ATIVO, "ultima_checagem": _ultimo["quando"],
            "resumo": _ultimo["resumo"],
            "intervalo_seg": INTERVALO_SEG,
            "canal_log": CANAL_LOG}


def iniciar():
    global _iniciado
    if _iniciado or not ATIVO:
        return False
    _iniciado = True

    def loop():
        # Primeira checagem logo apos a subida (sem competir com o
        # boot), depois no intervalo configurado.
        time.sleep(60)
        while True:
            try:
                ciclo()
            except Exception as exc:
                print(f"[autonomia] ciclo falhou {type(exc).__name__}",
                      flush=True)
            time.sleep(INTERVALO_SEG)

    threading.Thread(target=loop, daemon=True, name="autonomia").start()
    print("[autonomia] monitor ligado (painel/site/update/cache/jogo, "
          "restart limitado, guia fixado, tickets parados)", flush=True)
    return True
