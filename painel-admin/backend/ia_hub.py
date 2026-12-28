#!/usr/bin/env python3
"""Hub seguro da IA do Bless Brasil.

Uma porta unica para outra IA (REST, OpenAPI e MCP) conectar nos sistemas
ja configurados do Paulo: cidade SA-MP/open.mp, OptikLink, Discord, site
GitHub Pages, GitHub, Render/painel, APK/update, Bless News, Jornal,
loja Pix direta, tickets, recrutamento, streamers, bate-ponto, musica,
redacao, Bless Guardia, BOT MANUTENCAO e avisos da administracao.

Seguranca:
- O token do hub fica somente em BLESS_IA_HUB_TOKEN nas variaveis do host.
- Nenhum segredo dos outros servicos e devolvido: so "configurado: sim/nao".
- Leitura exige escopo ``read``; acao na cidade exige ``write`` e
  ``confirmar=true`` e passa pela lista fechada do painel.
- Saidas sao sanitizadas (chaves sensiveis e IPs removidos).
- O comando Discord exato e ``/conecte``: testa todos os sistemas e
  mostra o status de cada um, sem expor segredo.
"""
import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

VERSAO = "1.0.0"
COMANDO_DISCORD = "conecte"
BASE_PUBLICA = os.environ.get(
    "PUBLIC_BASE_URL", "https://bless-brasil-painel-admin.onrender.com").rstrip("/")
SITE_URL = os.environ.get(
    "BLESS_SITE_URL", "https://paulohernane.github.io/bless-brasil-site/").rstrip("/") + "/"
GITHUB_REPO = os.environ.get("BLESS_GITHUB_REPO", "PauloHernane/bless-brasil-site")
DISCORD_CONVITE = os.environ.get("BLESS_DISCORD_CONVITE", "https://discord.gg/7mhhkv5XW")

_SENSIVEL = re.compile(
    r"senha|password|passwd|token|secret|rcon|api_?key|chave|cookie|"
    r"authorization|webhook|pix_chave|endereco|ip$", re.I)
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_cache = {"quando": 0.0, "valor": None}
_lock = threading.Lock()
_tentativas = {}


def _env_bool(nome):
    return bool(os.environ.get(nome, "").strip())


def escopos():
    bruto = os.environ.get("BLESS_IA_HUB_SCOPES", "read")
    return {p.strip().lower() for p in bruto.split(",") if p.strip()}


def token_configurado():
    return _env_bool("BLESS_IA_HUB_TOKEN")


def autorizar(cabecalho, escopo="read", cliente=""):
    """Valida Bearer sem revelar se o token existe ou qual parte falhou."""
    esperado = os.environ.get("BLESS_IA_HUB_TOKEN", "")
    if not esperado:
        return False, 503, "hub aguardando BLESS_IA_HUB_TOKEN nas variaveis do Render"
    agora = time.time()
    chave = hashlib.sha256((cliente or "?").encode()).hexdigest()[:16]
    with _lock:
        recentes = [t for t in _tentativas.get(chave, []) if agora - t < 300]
        if len(recentes) >= 30:
            return False, 429, "muitas tentativas; espere 5 minutos"
        _tentativas[chave] = recentes
    recebido = ""
    if (cabecalho or "").lower().startswith("bearer "):
        recebido = cabecalho[7:].strip()
    if not recebido or not hmac.compare_digest(recebido, esperado):
        with _lock:
            _tentativas.setdefault(chave, []).append(agora)
        return False, 401, "token do hub invalido"
    if escopo not in escopos():
        return False, 403, f"escopo {escopo} nao liberado para esta IA"
    return True, 200, "ok"


def sanitizar(valor):
    if isinstance(valor, dict):
        return {str(k): sanitizar(v) for k, v in valor.items()
                if not _SENSIVEL.search(str(k))}
    if isinstance(valor, (list, tuple)):
        return [sanitizar(v) for v in valor[:100]]
    if isinstance(valor, str):
        return _IP.sub("[ip oculto]", valor)[:4000]
    if isinstance(valor, (int, float, bool)) or valor is None:
        return valor
    return _IP.sub("[ip oculto]", str(valor))[:1000]


def _item(sistema, nome, estado, detalhe, acao="", dados=None):
    return sanitizar({
        "id": sistema, "nome": nome, "estado": estado,
        "conectado": estado == "conectado", "detalhe": detalhe,
        "acao_necessaria": acao, "dados": dados or {},
    })


def _http_json(url, timeout=6):
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": "BlessBrasil-IA-Hub/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read(262144).decode("utf-8", "replace"))


def _http_status(url, timeout=6):
    req = urllib.request.Request(url, headers={
        "User-Agent": "BlessBrasil-IA-Hub/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read(4096)
        return resp.status


def _probe_site():
    try:
        codigo = _http_status(SITE_URL)
        return _item("site", "Site oficial (GitHub Pages)", "conectado",
                     f"site respondeu HTTP {codigo}", dados={"url": SITE_URL})
    except Exception as exc:
        return _item("site", "Site oficial (GitHub Pages)", "offline",
                     f"nao respondeu ({type(exc).__name__})",
                     "conferir GitHub Pages", {"url": SITE_URL})


def _probe_github():
    try:
        _, dados = _http_json(f"https://api.github.com/repos/{GITHUB_REPO}")
        return _item("github", "GitHub do site/backend", "conectado",
                     "repositorio acessivel para leitura publica",
                     dados={"repositorio": dados.get("full_name", GITHUB_REPO),
                            "branch": dados.get("default_branch"),
                            "atualizado_em": dados.get("updated_at")})
    except Exception as exc:
        return _item("github", "GitHub do site/backend", "parcial",
                     f"leitura publica falhou ({type(exc).__name__}); "
                     "escrita depende da conta autorizada do Paulo",
                     "autorizar o GitHub na IA que for publicar")


def _probe_apk():
    url = SITE_URL + "update.json"
    try:
        _, dados = _http_json(url)
        versao = dados.get("versionName") or dados.get("version") or dados.get("versao")
        codigo = dados.get("versionCode") or dados.get("build")
        return _item("apk", "APK e atualizacao automatica", "conectado",
                     "update.json publico respondeu",
                     dados={"versao_publicada": versao, "build_publicada": codigo,
                            "url_update": url})
    except Exception as exc:
        return _item("apk", "APK e atualizacao automatica", "parcial",
                     f"update.json nao respondeu ({type(exc).__name__})",
                     "conferir update.json no GitHub Pages", {"url_update": url})


def _probe_render():
    configurados = {
        "painel_senha": _env_bool("PAINEL_SENHA_HASH"),
        "optiklink": _env_bool("OPTIKLINK_API_KEY"),
        "discord_assinatura": _env_bool("DISCORD_PUBLIC_KEY"),
        "discord_bot": _env_bool("DISCORD_BOT_TOKEN"),
        "pix_direto": _env_bool("LOJA_PIX_CHAVE"),
        "ia_hub": token_configurado(),
    }
    faltando = [k for k, v in configurados.items() if not v]
    estado = "conectado" if not faltando else "parcial"
    detalhe = "backend no ar; variaveis conferidas sem mostrar valores"
    acao = ""
    if faltando:
        acao = "preencher no Render, nunca no chat: " + ", ".join(faltando)
    return _item("render", "Render / painel e backend", estado, detalhe, acao,
                 {"url": BASE_PUBLICA, "configurado": configurados,
                  "escopos_ia_hub": sorted(escopos())})


def _probe_discord(contexto):
    callback = (contexto or {}).get("discord_status")
    if callback:
        try:
            dados = callback() or {}
            estado = dados.pop("estado", "parcial")
            detalhe = dados.pop("detalhe", "Discord conferido pelo backend")
            acao = dados.pop("acao_necessaria", "")
            return _item("discord", "Discord Bless Brasil", estado, detalhe, acao, dados)
        except Exception as exc:
            return _item("discord", "Discord Bless Brasil", "parcial",
                         f"conferencia interna falhou ({type(exc).__name__})")
    token = os.environ.get("DISCORD_BOT_TOKEN", "")
    public = _env_bool("DISCORD_PUBLIC_KEY")
    guild = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
    if not token:
        return _item(
            "discord", "Discord Bless Brasil", "parcial",
            "interacoes e comando /conecte prontos; acoes ao vivo do bot "
            "aguardam o token no Render",
            "colar DISCORD_BOT_TOKEN direto nas variaveis do Render e ligar "
            "MESSAGE CONTENT INTENT no app Bless Brasil",
            {"convite": DISCORD_CONVITE, "assinatura_configurada": public,
             "bot_token_configurado": False, "comando": "/conecte"})
    try:
        req = urllib.request.Request(
            "https://discord.com/api/v10/users/@me", headers={
                "Authorization": token if token.lower().startswith("bot ")
                else "Bot " + token,
                "User-Agent": "DiscordBot (BlessBrasil, 1.0)"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            me = json.loads(resp.read().decode("utf-8", "replace"))
        return _item("discord", "Discord Bless Brasil", "conectado",
                     "bot autenticado na API do Discord",
                     dados={"convite": DISCORD_CONVITE, "bot": me.get("username"),
                            "bot_token_configurado": True,
                            "assinatura_configurada": public,
                            "servidor_id": guild, "comando": "/conecte"})
    except Exception as exc:
        return _item("discord", "Discord Bless Brasil", "parcial",
                     f"token presente, mas a API recusou/falhou ({type(exc).__name__})",
                     "conferir token/intents/cargo do bot sem colar segredo no chat",
                     {"convite": DISCORD_CONVITE, "bot_token_configurado": True})


def _probe_cidade(contexto):
    callback = (contexto or {}).get("cidade_status")
    if not callback:
        return _item("cidade", "Cidade SA-MP/open.mp", "parcial",
                     "ponte da cidade nao foi injetada neste processo",
                     "usar o hub pelo backend do painel no Render")
    try:
        dados = callback() or {}
        online = bool(dados.get("online"))
        return _item(
            "cidade", "Cidade SA-MP/open.mp",
            "conectado" if online else "offline",
            (f"{dados.get('hostname') or 'Bless Brasil Roleplay'} online com "
             f"{dados.get('players', 0)} jogador(es)") if online
            else "servidor nao respondeu a consulta",
            "" if online else "conferir OptikLink e log do servidor",
            {k: dados.get(k) for k in
             ("online", "players", "max", "hostname", "gamemode", "fonte")})
    except Exception as exc:
        return _item("cidade", "Cidade SA-MP/open.mp", "offline",
                     f"consulta falhou ({type(exc).__name__})",
                     "conferir OptikLink e log do servidor")


def _probe_optiklink(contexto):
    if not _env_bool("OPTIKLINK_API_KEY"):
        return _item("optiklink", "OptikLink (host da cidade)", "aguardando",
                     "chave nao configurada no backend",
                     "colar OPTIKLINK_API_KEY direto nas variaveis do Render")
    callback = (contexto or {}).get("optiklink_status")
    if not callback:
        return _item("optiklink", "OptikLink (host da cidade)", "parcial",
                     "chave configurada; leitura de recursos nao injetada")
    try:
        dados = callback() or {}
        estado = "conectado" if dados.get("estado") == "running" else "parcial"
        return _item("optiklink", "OptikLink (host da cidade)", estado,
                     f"servidor {dados.get('estado', 'desconhecido')}",
                     "" if estado == "conectado" else "conferir painel OptikLink",
                     dados)
    except Exception as exc:
        return _item("optiklink", "OptikLink (host da cidade)", "parcial",
                     f"API nao respondeu ({type(exc).__name__})",
                     "conferir chave/painel pelo cofre seguro, sem colar no chat")


def _probe_local(sistema, nome, modulo, funcao="status", detalhe_ok="modulo ativo"):
    try:
        mod = __import__(modulo)
        dados = getattr(mod, funcao)()
        if isinstance(dados, str):
            dados = {"resumo": dados[:1200]}
        return _item(sistema, nome, "conectado", detalhe_ok, dados=dados or {})
    except Exception as exc:
        return _item(sistema, nome, "parcial",
                     f"modulo presente, status falhou ({type(exc).__name__})")


def _probe_pix():
    ok = _env_bool("LOJA_PIX_CHAVE")
    return _item(
        "loja_pix", "Loja Pix direta", "conectado" if ok else "aguardando",
        "QR/copia-e-cola na chave do Paulo; liberacao manual apos conferir "
        "valor e codigo no banco" if ok else "chave Pix nao configurada no backend",
        "" if ok else "preencher LOJA_PIX_CHAVE direto nas variaveis do Render",
        {"confirmacao": "manual pelo Paulo", "provedor_automatico": False})


def _probe_ia_hub():
    ok = token_configurado()
    return _item(
        "ia_hub", "Hub da IA (REST/OpenAPI/MCP)",
        "conectado" if ok else "aguardando",
        "outra IA entra por uma porta so, com token proprio revogavel" if ok
        else "codigo pronto; falta criar o token do hub no Render",
        "" if ok else "criar BLESS_IA_HUB_TOKEN nas variaveis do Render e "
                      "entregar so para a IA escolhida",
        {"base": BASE_PUBLICA + "/ia/v1", "mcp": BASE_PUBLICA + "/ia/mcp",
         "openapi": BASE_PUBLICA + "/ia/openapi.json",
         "descoberta": BASE_PUBLICA + "/.well-known/bless-ia.json",
         "escopos": sorted(escopos())})


def conectar_todos(contexto=None, forcar=False):
    """Testa/conecta todos os sistemas e devolve status individual."""
    agora = time.time()
    with _lock:
        if (not forcar and _cache["valor"] is not None
                and agora - _cache["quando"] < 30):
            return _cache["valor"]
    contexto = contexto or {}
    tarefas = [
        ("cidade", lambda: _probe_cidade(contexto)),
        ("optiklink", lambda: _probe_optiklink(contexto)),
        ("discord", lambda: _probe_discord(contexto)),
        ("site", _probe_site),
        ("github", _probe_github),
        ("apk", _probe_apk),
        ("render", _probe_render),
        ("ia_hub", _probe_ia_hub),
        ("loja_pix", _probe_pix),
        ("guardia", lambda: _probe_local(
            "guardia", "Bless Guardia / relatorio automatico", "manutencao_ia",
            "texto_status", "bugs, relatorios e fila segura ativos")),
        ("bot_manutencao", lambda: _probe_local(
            "bot_manutencao", "BOT MANUTENCAO", "bot_manutencao",
            "texto_status", "manutencao do fundador pelo Discord ativa")),
        ("apk_manutencao", lambda: _probe_local(
            "apk_manutencao", "Manutencao do APK (pasta privada)",
            "apk_manutencao", "texto_status",
            "atualizar e corrigir bugs de varios sistemas")),
        ("manutencao_unificada", lambda: _probe_local(
            "manutencao_unificada",
            "Manutencao Unificada (so Paulo)",
            "manutencao_unificada", "texto_mapa",
            "APK, site, cidade e todos os servicos interligados")),
        ("corretor_bots", lambda: _probe_local(
            "corretor_bots", "Corretor dos Bots (so Paulo)",
            "corretor_bots", "status",
            "diagnostico, autocorrecao segura, erros e logs")),
        ("avisos_admin", lambda: _probe_local(
            "avisos_admin", "Central de avisos dos admins", "avisos_admin")),
        ("bless_news", lambda: _probe_local(
            "bless_news", "Bless News IA", "bless_news")),
        ("jornal", lambda: _probe_local(
            "jornal", "Jornal Bless Brasil", "jornal_bless")),
        ("redacao", lambda: _probe_local(
            "redacao", "Redacao e midias", "midia_publicacao")),
        ("musica", lambda: _probe_local(
            "musica", "Musica Discord / salas Spotify", "musica_discord")),
        ("ia_discord", lambda: _probe_local(
            "ia_discord", "IA do Discord", "ia_discord", "texto_status")),
    ]
    # Sistemas que vivem dentro do discord_painel sao conferidos pelo
    # contexto quando disponivel; sem contexto, ficam honestamente parciais.
    extras = contexto.get("sistemas_extras") or {}
    resultados = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futuros = {pool.submit(fn): sid for sid, fn in tarefas}
        for futuro in concurrent.futures.as_completed(futuros, timeout=20):
            sid = futuros[futuro]
            try:
                resultados[sid] = futuro.result()
            except Exception as exc:
                resultados[sid] = _item(sid, sid, "offline",
                                        f"teste falhou ({type(exc).__name__})")
    ordem = [sid for sid, _ in tarefas]
    sistemas = [resultados[sid] for sid in ordem if sid in resultados]
    for sid, nome in (
            ("tickets", "Tickets jogo <-> Discord"),
            ("recrutamento", "Recrutamento de lideres"),
            ("streamers", "Streamers e codigo promocional"),
            ("bate_ponto", "Bate-ponto"),
            ("rede_orgs", "Rede de Discords das orgs"),
            ("arquivo_privado", "Arquivo do Criador (so Paulo)"),
            ("jogo_proprio", "Bless Brasil Brasilia (jogo proprio)")):
        if sid in extras:
            dado = extras[sid] or {}
            sistemas.append(_item(
                sid, nome, dado.get("estado", "parcial"),
                dado.get("detalhe", "conferido pelo backend"),
                dado.get("acao_necessaria", ""), dado.get("dados") or {}))
        else:
            sistemas.append(_item(
                sid, nome, "parcial",
                "sistema configurado no projeto; conferencia detalhada pelo "
                "backend/Discord", "usar /conecte no Discord geral"))
    resumo = {"conectado": 0, "parcial": 0, "aguardando": 0, "offline": 0}
    for sistema in sistemas:
        resumo[sistema["estado"]] = resumo.get(sistema["estado"], 0) + 1
    valor = sanitizar({
        "ok": resumo.get("offline", 0) == 0,
        "comando": "/conecte", "versao_hub": VERSAO,
        "hora": int(agora), "resumo": resumo, "sistemas": sistemas,
        "regra": "segredos nunca sao mostrados; so configurado sim/nao",
    })
    with _lock:
        _cache.update({"quando": agora, "valor": valor})
    return valor


def texto_conecte(contexto=None, forcar=True):
    dados = conectar_todos(contexto, forcar=forcar)
    icones = {"conectado": "🟢", "parcial": "🟡",
              "aguardando": "🟠", "offline": "🔴"}
    linhas = ["🔌 **/conecte — TODOS OS SISTEMAS BLESS BRASIL**",
              f"🟢 {dados['resumo'].get('conectado', 0)} · "
              f"🟡 {dados['resumo'].get('parcial', 0)} · "
              f"🟠 {dados['resumo'].get('aguardando', 0)} · "
              f"🔴 {dados['resumo'].get('offline', 0)} offline"]
    for sistema in dados["sistemas"]:
        detalhe = str(sistema.get("detalhe", "")).replace("\n", " ")
        if len(detalhe) > 42:
            detalhe = detalhe[:41].rstrip() + "…"
        nome = sistema["nome"].replace(" (host da cidade)", "").replace(
            " / relatorio automatico", "").replace(
            " e atualizacao automatica", "/update").replace(
            " do site/backend", "").replace(" oficial (GitHub Pages)", "")
        linhas.append(
            f"{icones.get(sistema['estado'], '⚪')} **{nome}** "
            f"— {sistema['estado'].upper()}: {detalhe}")
    linhas.append("🔐 Segredos nunca mostrados; só configurado sim/não.")
    return "\n".join(linhas)[:1950]

def descoberta():
    return {
        "nome": "Bless Brasil IA Hub", "versao": VERSAO,
        "comando_discord": "/conecte",
        "base_url": BASE_PUBLICA,
        "rest": BASE_PUBLICA + "/ia/v1",
        "mcp": BASE_PUBLICA + "/ia/mcp",
        "openapi": BASE_PUBLICA + "/ia/openapi.json",
        "autenticacao": "Bearer token proprio do hub (BLESS_IA_HUB_TOKEN)",
        "escopos": ["read", "write"],
        "sistemas": ["cidade", "optiklink", "discord", "site", "github",
                     "apk", "render", "loja_pix", "guardia",
                     "bot_manutencao", "apk_manutencao", "manutencao_unificada",
                     "corretor_bots",
                     "avisos_admin", "bless_news",
                     "jornal", "redacao", "musica", "ia_discord",
                     "tickets", "recrutamento", "streamers", "bate_ponto",
                     "rede_orgs", "arquivo_privado", "jogo_proprio"],
        "regra": "nunca pedir nem mostrar senha/token/chave dos servicos",
    }


def openapi():
    seguranca = [{"bearerAuth": []}]
    acao_schema = {
        "type": "object", "required": ["acao", "confirmar"],
        "properties": {
            "acao": {"type": "string"}, "alvo": {"type": "string"},
            "valor": {"type": ["string", "number"]},
            "motivo": {"type": "string"},
            "confirmar": {"type": "boolean"}}}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Bless Brasil IA Hub", "version": VERSAO,
                 "description": "Conexao direta e segura da IA com cidade, "
                                "Discord, site e servicos do Paulo."},
        "servers": [{"url": BASE_PUBLICA}],
        "components": {"securitySchemes": {"bearerAuth": {
            "type": "http", "scheme": "bearer",
            "description": "Token proprio do hub, criado pelo Paulo no Render."}}},
        "paths": {
            "/ia/v1/conecte": {"get": {
                "operationId": "conecte", "security": seguranca,
                "summary": "Conecta/testa todos os sistemas e mostra cada status",
                "responses": {"200": {"description": "Status de cada sistema"}}}},
            "/ia/v1/sistemas": {"get": {
                "operationId": "sistemas", "security": seguranca,
                "summary": "Lista sistemas e enderecos publicos",
                "responses": {"200": {"description": "Catalogo"}}}},
            "/ia/v1/cidade/acao": {"post": {
                "operationId": "acaoCidade", "security": seguranca,
                "summary": "Acao fechada na cidade (write + confirmar=true)",
                "requestBody": {"required": True, "content": {
                    "application/json": {"schema": acao_schema}}},
                "responses": {"200": {"description": "Resultado"}}}},
            "/ia/mcp": {"post": {
                "operationId": "mcp", "security": seguranca,
                "summary": "MCP JSON-RPC: initialize, tools/list, tools/call",
                "responses": {"200": {"description": "Resposta MCP"}}}},
        },
    }

FERRAMENTAS_MCP = [
    {"name": "conecte", "description": "Conecta/testa todos os sistemas "
     "Bless Brasil e devolve o status de cada um.",
     "inputSchema": {"type": "object", "properties": {
         "forcar": {"type": "boolean", "default": True}}}},
    {"name": "sistemas", "description": "Catalogo publico dos sistemas e "
     "enderecos, sem segredos.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "cidade_acao", "description": "Executa acao da lista fechada "
     "na cidade. Exige escopo write e confirmar=true.",
     "inputSchema": {"type": "object", "required": ["acao", "confirmar"],
                     "properties": {
                         "acao": {"type": "string"},
                         "alvo": {"type": "string"},
                         "valor": {"type": ["string", "number"]},
                         "motivo": {"type": "string"},
                         "confirmar": {"type": "boolean"}}}},
]


def chamar_ferramenta(nome, argumentos, contexto=None, pode_escrever=False):
    argumentos = argumentos or {}
    if nome == "conecte":
        return conectar_todos(contexto, forcar=bool(argumentos.get("forcar", True)))
    if nome == "sistemas":
        return descoberta()
    if nome == "cidade_acao":
        if not pode_escrever:
            raise PermissionError("escopo write nao liberado")
        if argumentos.get("confirmar") is not True:
            raise ValueError("confirmar=true obrigatorio")
        executar = (contexto or {}).get("executar_acao")
        if not executar:
            raise RuntimeError("ponte da cidade indisponivel neste processo")
        return sanitizar(executar(
            str(argumentos.get("acao", "")), str(argumentos.get("alvo", "")),
            argumentos.get("valor", ""), str(argumentos.get("motivo", "")),
            "IAHub"))
    raise ValueError(f"ferramenta desconhecida: {nome}")


def tratar_mcp(payload, contexto=None, pode_escrever=False):
    payload = payload or {}
    metodo = payload.get("method", "")
    rid = payload.get("id")
    if metodo == "initialize":
        resultado = {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "bless-brasil-ia-hub", "version": VERSAO},
        }
    elif metodo == "ping":
        resultado = {}
    elif metodo == "tools/list":
        resultado = {"tools": FERRAMENTAS_MCP}
    elif metodo == "tools/call":
        params = payload.get("params") or {}
        try:
            dados = chamar_ferramenta(
                params.get("name", ""), params.get("arguments") or {},
                contexto, pode_escrever)
            resultado = {"content": [{"type": "text", "text": json.dumps(
                dados, ensure_ascii=False)}], "structuredContent": dados,
                "isError": False}
        except Exception as exc:
            resultado = {"content": [{"type": "text", "text": str(exc)}],
                         "isError": True}
    elif metodo.startswith("notifications/"):
        return None
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32601, "message": f"metodo nao suportado: {metodo}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": resultado}
