#!/usr/bin/env python3
"""Painel Admin Web - Bless Brasil Roleplay.

Backend somente com biblioteca padrao do Python (sem pip install).
Seguranca:
- Login com PAINEL_SENHA_HASH em variavel de ambiente do host. Para
  facilitar no celular, o valor pode ser a senha escolhida em texto
  (guardada so nas variaveis secretas do host, nunca em arquivo/git):
  na subida o backend transforma em hash PBKDF2 com salt aleatorio e
  so confere contra o hash. Um hash PBKDF2 ja gerado (gerar_senha.py)
  tambem continua aceito.
- Sessao no servidor, cookie HttpOnly + SameSite=Strict, expira em 8h.
- CSRF: toda acao exige o token da sessao no cabecalho X-CSRF.
- Limite de tentativas de login por IP.
- A chave da API do servidor de jogo (OPTIKLINK_API_KEY) so existe como
  variavel de ambiente do backend; nunca vai para o navegador.
- Dados do SQLite espelho sao filtrados: senha, IP, token e RCON nunca
  sao devolvidos pela API.
- Acoes no jogo passam por lista fechada e pela ponte painel_admin.inc,
  que tem travas proprias (fundador protegido etc.).
- IA observadora: analisa log/relatorios/status e sugere correcoes.
  So executa sozinha acoes seguras da lista (respawn de veiculos) e
  apenas se IA_AUTO_SEGURO=1; o resto exige aprovacao no painel.
"""
import base64, hashlib, hmac, json, os, re, secrets, socket, sqlite3, struct
import threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote

BASE = Path(__file__).resolve().parent.parent
STATIC = BASE / "static"
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)

USUARIO = os.environ.get("PAINEL_USUARIO", "paulo")
# Valor cru da variavel: pode ser hash PBKDF2 pronto OU a senha escolhida
# em texto. A normalizacao para hash acontece logo apos gerar_hash().
SENHA_HASH_BRUTO = os.environ.get("PAINEL_SENHA_HASH", "")
DEMO = os.environ.get("PAINEL_DEMO", "") == "1"
SAMP_HOST = os.environ.get("SAMP_HOST", "144.217.64.5")
SAMP_PORT = int(os.environ.get("SAMP_PORT", "6797"))
OPT_KEY = os.environ.get("OPTIKLINK_API_KEY", "")
OPT_SERVER = os.environ.get("OPTIKLINK_SERVER_ID", "dc741216")
OPT_BASE = "https://control.optiklink.net"
DB_LOCAL = os.environ.get("PAINEL_DB_PATH", "")
IA_AUTO = os.environ.get("IA_AUTO_SEGURO", "") == "1"
PORT = int(os.environ.get("PORT", "8765"))
# No boot real (__main__) a porta abre antes da restauracao do backup:
# restaurar pode paginar/baixar muitos backups no Discord e o Render
# mata o deploy se nenhuma porta abrir a tempo. Ate a restauracao
# terminar, so /health e downloads publicos respondem; o resto recebe
# 503 para nao gravar por cima de um estado ainda nao restaurado.
RESTAURACAO_PRONTA = threading.Event()
RESTAURACAO_PRONTA.set()

ACOES = {
    "anuncio", "mensagem", "kick", "ban", "desban", "congelar", "descongelar",
    "curar", "mutar", "desmutar", "cadeia", "soltar", "dar_dinheiro",
    "dar_coins", "dar_diamantes", "set_level", "set_admin", "teleportar",
    "org_remover", "org_convidar", "respawn_veiculos", "reiniciar_servidor",
    "corrigir_nick", "resetar_senha",
    # BOT MANUTENCAO (fundador pelo Discord)
    "manut_org_renomear", "manut_org_ativar", "manut_org_desativar",
    "manut_org_criar", "manut_org_dissolver", "manut_org_lider",
    "manut_sistema", "manut_status",
}
ACOES_PERIGOSAS = {"ban", "set_admin", "reiniciar_servidor", "dar_dinheiro",
                   "dar_coins", "dar_diamantes", "cadeia", "corrigir_nick",
                   "resetar_senha"}
NOME_OK = re.compile(r"^[A-Za-z0-9_.\[\]]{3,24}$")
SENSIVEL = re.compile(r"senha|password|passwd|token|rcon|secret|chave|api_?key|ip$|endereco", re.I)
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")

# Sessoes vinculado/legado vivem em sessoes_painel.py (SQLite no
# estado, entra no backup): dicionario em memoria deslogava todo
# mundo a cada deploy/restart.
tentativas = {}       # ip -> [timestamps]
lock = threading.Lock()
cache = {}            # chave -> (quando, valor)


def auditoria(evento, detalhe=""):
    linha = {"hora": int(time.time()), "evento": evento,
             "detalhe": IP_RE.sub("[ip]", str(detalhe))[:300]}
    with lock:
        with open(STATE / "auditoria.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False) + "\n")
    return linha


def conferir_senha(senha):
    if DEMO:
        return hmac.compare_digest(senha, os.environ.get("PAINEL_DEMO_SENHA", "demo"))
    try:
        algo, iters, salt_hex, hash_hex = SENHA_HASH.split("$")
        assert algo == "pbkdf2_sha256"
        calc = hashlib.pbkdf2_hmac("sha256", senha.encode(),
                                    bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(calc.hex(), hash_hex)
    except Exception:
        return False


def gerar_hash(senha, iters=310000):
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode(), salt, iters)
    return f"pbkdf2_sha256${iters}${salt.hex()}${h.hex()}"


def _eh_hash_pbkdf2(valor):
    try:
        algo, iters, salt_hex, hash_hex = valor.split("$")
        return (algo == "pbkdf2_sha256" and int(iters) > 0
                and len(bytes.fromhex(salt_hex)) >= 8
                and len(bytes.fromhex(hash_hex)) >= 16)
    except Exception:
        return False


def normalizar_senha_configurada(valor):
    """PAINEL_SENHA_HASH aceita hash pronto ou a senha escolhida em texto.

    Texto vira hash PBKDF2 (salt aleatorio) aqui dentro, na subida; o
    texto em si nao e guardado nem registrado em log/auditoria.
    """
    valor = (valor or "").strip()
    if not valor:
        return ""
    if _eh_hash_pbkdf2(valor):
        return valor
    return gerar_hash(valor)


SENHA_HASH = normalizar_senha_configurada(SENHA_HASH_BRUTO)
del SENHA_HASH_BRUTO


# ---------- SA-MP query (UDP) ----------
def samp_query(opcode, timeout=2.5):
    pkt = b"SAMP" + bytes(int(x) for x in SAMP_HOST.split(".")) + \
        struct.pack("<H", SAMP_PORT) + opcode
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(pkt, (SAMP_HOST, SAMP_PORT))
        data, _ = s.recvfrom(8192)
        return data[11:]
    finally:
        s.close()


def samp_info():
    try:
        d = samp_query(b"i")
        senha, players, maxp = d[0], struct.unpack_from("<H", d, 1)[0], \
            struct.unpack_from("<H", d, 3)[0]
        pos = 5
        campos = []
        for _ in range(3):
            n = struct.unpack_from("<I", d, pos)[0]; pos += 4
            campos.append(d[pos:pos + n].decode("utf-8", "replace")); pos += n
        lista = []
        try:
            c = samp_query(b"c")
            qtd = struct.unpack_from("<H", c, 0)[0]; pos = 2
            for _ in range(qtd):
                n = c[pos]; pos += 1
                nome = c[pos:pos + n].decode("utf-8", "replace"); pos += n
                score = struct.unpack_from("<i", c, pos)[0]; pos += 4
                lista.append({"nome": nome, "score": score})
        except Exception:
            pass
        return {"online": True, "players": players, "max": maxp,
                "hostname": campos[0], "gamemode": campos[1],
                "linguagem": campos[2], "com_senha": bool(senha),
                "lista_query": lista, "fonte": "query UDP"}
    except Exception as e:
        # Reserva: lista publica open.mp (alguns hosts bloqueiam UDP de saida)
        try:
            agora = time.time()
            if "openmp" not in cache or agora - cache["openmp"][0] > 60:
                req = urllib.request.Request("https://api.open.mp/servers",
                                             headers={"User-Agent": "Mozilla/5.0 BlessPainel"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    cache["openmp"] = (agora, json.loads(r.read()))
            alvo = f"{SAMP_HOST}:{SAMP_PORT}"
            for s in cache["openmp"][1]:
                if s.get("ip") == alvo:
                    return {"online": True, "players": s.get("pc", 0),
                            "max": s.get("pm", 999), "hostname": s.get("hn", ""),
                            "gamemode": s.get("gm", ""), "linguagem": s.get("la", ""),
                            "com_senha": bool(s.get("pa")), "lista_query": [],
                            "fonte": "lista publica open.mp"}
        except Exception:
            pass
        return {"online": False, "erro": type(e).__name__}


# ---------- OptikLink (ponte com o servidor de jogo) ----------
def optik(method, path, body=None, raw=False):
    if not OPT_KEY:
        raise RuntimeError("sem OPTIKLINK_API_KEY")
    data = body if raw else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(OPT_BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + OPT_KEY)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36")
    if data:
        req.add_header("Content-Type", "text/plain" if raw else "application/json")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            raise RuntimeError("redirect recusado")
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as r:
            conteudo = r.read()
    except urllib.error.HTTPError as e:
        # files/contents as vezes redireciona para URL assinada de download.
        # Segue somente HTTPS e SEM o cabecalho de autorizacao.
        if e.code not in (301, 302, 303, 307, 308):
            raise
        destino = e.headers.get("Location", "")
        if not destino.startswith("https://"):
            raise RuntimeError("redirect nao-https recusado")
        req2 = urllib.request.Request(destino, method="GET")
        req2.add_header("User-Agent", "Mozilla/5.0 BlessPainel")
        with urllib.request.urlopen(req2, timeout=30) as r:
            conteudo = r.read()
    if raw:
        return conteudo
    return json.loads(conteudo) if conteudo else {"ok": True}


def optik_download(arquivo):
    return optik("GET", f"/api/client/servers/{OPT_SERVER}/files/contents?file={quote(arquivo)}", raw=True)


def optik_write(arquivo, conteudo_bytes):
    return optik("POST", f"/api/client/servers/{OPT_SERVER}/files/write?file={quote(arquivo)}",
                 body=conteudo_bytes, raw=True)


def parse_ini(texto):
    out = {}
    for linha in texto.splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def status_ponte():
    """status.ini gravado pela gamemode a cada 5s."""
    if not OPT_KEY:
        return None
    global _ponte_ultimo_erro
    try:
        ini = parse_ini(optik_download("/scriptfiles/PainelAdmin/status.ini").decode("utf-8", "replace"))
        _ponte_ultimo_erro = ""
    except Exception as exc:
        _ponte_ultimo_erro = f"{type(exc).__name__}:{getattr(exc, 'code', '')}"
        return None
    players = []
    for k, v in ini.items():
        if k.startswith("player_"):
            p = v.split("|")
            if len(p) >= 10:
                players.append({"nome": p[0], "id": int(p[1]), "level": int(p[2]),
                                "admin": int(p[3]), "org_id": int(p[4]), "org": p[5],
                                "ping": int(p[6]), "vida": float(p[7]),
                                "preso": p[8] == "1", "logado": p[9] == "1"})
    return {"hora": int(ini.get("hora", 0)), "online": int(ini.get("online", 0)),
            "logados": int(ini.get("logados", 0)), "players": players}


def eventos_ponte():
    if not OPT_KEY:
        return []
    try:
        txt = optik_download("/scriptfiles/PainelAdmin/eventos.log").decode("utf-8", "replace")
        return [l for l in txt.splitlines() if l.strip()][-60:]
    except Exception:
        return []


_noticias_ponte_erro = ""
_ponte_ultimo_erro = ""


def mensagem_erro_ponte(exc):
    """Causa clara sem expor segredo nem corpo da resposta do host."""
    codigo = getattr(exc, "code", None)
    if codigo in (401, 403):
        return (f"chave OptikLink do Render recusada ({codigo}): "
                "atualize OPTIKLINK_API_KEY em Render > "
                "bless-brasil-painel-admin > Environment, cole a chave "
                "atual direto la (nunca no chat) e salve; o servidor "
                "Brasilia esta no ar, a acao nao foi executada")
    if codigo:
        return f"OptikLink respondeu HTTP {codigo}; a acao nao foi executada"
    return "falha na ponte com o servidor; tente de novo"


def estado_ponte():
    erro = _ponte_ultimo_erro or _noticias_ponte_erro
    return {"configurada": bool(OPT_KEY), "erro": erro,
            "chave_recusada": erro.endswith(":401") or erro.endswith(":403")}


def noticias_ponte():
    """Fila de noticias publicas gravada pela cidade."""
    global _noticias_ponte_erro
    if not OPT_KEY:
        _noticias_ponte_erro = "sem-chave"
        return ""
    for caminho in ("/scriptfiles/NoticiasCidade/fila.txt",
                    "scriptfiles/NoticiasCidade/fila.txt"):
        try:
            texto = optik_download(caminho).decode("utf-8", "replace")
            if texto.strip():
                _noticias_ponte_erro = ""
                return texto
            _noticias_ponte_erro = "fila-vazia"
        except Exception as exc:
            codigo = getattr(exc, "code", "")
            _noticias_ponte_erro = f"{type(exc).__name__}:{codigo}"
    return ""


def coletor_noticias_cidade():
    """Coleta isolada: falha em eventos/status nao bloqueia a fila."""
    try:
        eventos = eventos_ponte()
    except Exception:
        eventos = []
    try:
        online = (status_ponte() or {}).get("online", 0)
    except Exception:
        online = 0
    return eventos, online, noticias_ponte()


def log_servidor():
    if not OPT_KEY:
        return ""
    agora = time.time()
    if "log" in cache and agora - cache["log"][0] < 60:
        return cache["log"][1]
    try:
        txt = optik_download("/log.txt").decode("utf-8", "replace")
        txt = txt[-400_000:]
    except Exception:
        txt = ""
    cache["log"] = (agora, txt)
    return txt


# ---------- SQLite espelho (somente leitura, filtrado) ----------
def caminho_db():
    if DB_LOCAL and Path(DB_LOCAL).exists():
        return DB_LOCAL
    if OPT_KEY:
        destino = STATE / "bless_brasil-espelho.db"
        agora = time.time()
        if not destino.exists() or agora - destino.stat().st_mtime > 300:
            try:
                destino.write_bytes(optik_download("/scriptfiles/bless_brasil.db"))
                os.chmod(destino, 0o600)
            except Exception:
                return str(destino) if destino.exists() else ""
        return str(destino)
    return ""


def dados_sqlite():
    caminho = caminho_db()
    if not caminho:
        return None
    try:
        con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        def conta(pat):
            return con.execute("select count(distinct arquivo) from dados where arquivo like ?",
                               (pat,)).fetchone()[0]
        meta = {r[0]: r[1] for r in con.execute("select chave,valor from meta")}
        # contas: so campos seguros
        contas = []
        arquivos = [r[0] for r in con.execute(
            "select distinct arquivo from dados where arquivo like 'Contas/%' order by arquivo")]
        for arq in arquivos:
            campos = {}
            for r in con.execute("select chave,valor from dados where arquivo=?", (arq,)):
                if r[0] in ("Level", "Admin", "Vip", "Dinheiro", "SaldoBancario",
                            "Coins", "Diamantes", "OrgLider", "OrgMembro", "IDF"):
                    campos[r[0]] = r[1]
            contas.append({"nome": Path(arq).stem, **campos})
        orgs = []
        for r in con.execute(
                "select arquivo,chave,valor from dados where arquivo like 'Orgs/Org%.ini' "
                "and chave in ('OrgNome','Lider','SubLider') order by arquivo"):
            nome_arq = Path(r[0]).stem
            org = next((o for o in orgs if o["arquivo"] == nome_arq), None)
            if org is None:
                org = {"arquivo": nome_arq}; orgs.append(org)
            org[r[1]] = r[2]
        def org_id(o):
            m = re.fullmatch(r"Org(\d+)", o["arquivo"])
            return int(m.group(1)) if m else 999
        # 13 organizacoes ativas da cidade; resto e arquivo antigo/cofre
        orgs = sorted([o for o in orgs if o.get("OrgNome") and 1 <= org_id(o) <= 13],
                      key=org_id)
        for o in orgs:
            o["id"] = org_id(o)
        banidos = []
        for arq in [r[0] for r in con.execute(
                "select distinct arquivo from dados where arquivo like 'Banidos/%'")]:
            campos = {r[0]: r[1] for r in con.execute(
                "select chave,valor from dados where arquivo=? and chave in ('Admin','Motivo')", (arq,))}
            banidos.append({"nome": Path(arq).stem, **campos})
        relatorios = []
        for arq in [r[0] for r in con.execute(
                "select distinct arquivo from dados where arquivo like 'RelatoriosMuse/relatorio%' order by arquivo")]:
            campos = {r[0]: r[1] for r in con.execute(
                "select chave,valor from dados where arquivo=? and chave in "
                "('Numero','Nome','Tipo','Texto','Status','DataHora','Protocolo','Zona')", (arq,))}
            if campos:
                relatorios.append(campos)
        resultado = {
            "meta": meta, "contas_total": len(contas), "contas": contas,
            "orgs": orgs, "banidos": banidos,
            "casas": conta("Casas/%"), "empresas": conta("Empresas/%"),
            "veiculos": conta("Veiculos/%"), "relatorios": relatorios[-30:],
            "relatorios_pendentes": sum(1 for r in relatorios
                                        if str(r.get("Status", "")).lower().startswith("pend")),
            "registros": con.execute("select count(*) from dados").fetchone()[0],
        }
        con.close()
        return resultado
    except Exception as e:
        return {"erro": type(e).__name__}


# ---------- IA observadora ----------
PADROES_ERRO = [
    (r"Array index out of bounds", "alta", "Erro de indice fora do limite no gamemode",
     "Investigar o trecho citado no log; correcao de codigo com teste antes de subir."),
    (r"\[SQLITE\] erro", "alta", "Erro ao espelhar escrita no SQLite",
     "Jogo segue no INI; verificar disco/permissao do bless_brasil.db."),
    (r"\[LOGIN\].*(falha|erro)", "media", "Falha no fluxo de login",
     "Pedir foto do jogador e reproduzir; nao mexer sem teste."),
    (r"Segmentation|crash|Crash", "critica", "Sinal de crash no servidor",
     "Reiniciar somente com aprovacao e guardar o log para analise."),
    (r"\[MUSE\]", "baixa", "Novo relatorio de jogador pelo /muse",
     "Ler em Justica & Relatorios e responder/corrigir."),
    (r"warning.*(overflow|stack)", "media", "Aviso de pilha/overflow",
     "Revisar buffers grandes na proxima manutencao programada."),
]


def ia_observar(info, ponte, sqlite_dados, log_txt):
    achados = []
    def add(tipo, sev, titulo, evidencia, solucao, acao_segura=None):
        chave = hashlib.sha256(f"{tipo}|{titulo}|{evidencia[:120]}".encode()).hexdigest()[:12]
        achados.append({"id": chave, "tipo": tipo, "severidade": sev, "titulo": titulo,
                        "evidencia": IP_RE.sub("[ip]", evidencia)[:240],
                        "solucao_sugerida": solucao, "acao_segura": acao_segura,
                        "requer_aprovacao": acao_segura is None or not IA_AUTO})
    if not info.get("online"):
        add("servidor", "critica", "Servidor nao respondeu a consulta",
            f"query UDP sem resposta ({info.get('erro','')})",
            "Conferir no painel do host; reiniciar somente com aprovacao.",
            "reiniciar_servidor")
    if ponte and time.time() - ponte.get("hora", 0) > 120 and info.get("online"):
        add("ponte", "media", "Ponte do painel sem atualizar",
            f"status.ini parado ha {int(time.time()-ponte['hora'])}s",
            "Gamemode pode estar travada ou ponte nao instalada; verificar log.")
    if ponte:
        for p in ponte["players"]:
            if p["ping"] > 600:
                add("jogador", "baixa", f"Ping alto: {p['nome']}",
                    f"ping {p['ping']}ms", "So observar; pode ser a internet do jogador.")
            if p["logado"] and p["vida"] <= 0:
                add("jogador", "media", f"Jogador logado com vida zerada: {p['nome']}",
                    "vida 0 no status", "Curar pelo painel se ele estiver travado.", "curar")
    if sqlite_dados and not sqlite_dados.get("erro"):
        if sqlite_dados.get("relatorios_pendentes", 0) > 0:
            add("relatorios", "media",
                f"{sqlite_dados['relatorios_pendentes']} relatorio(s) de bug pendente(s)",
                "RelatoriosMuse com Status=Pendente",
                "Ler, reproduzir e corrigir um por um com teste.")
    if log_txt:
        linhas = log_txt.splitlines()[-3000:]
        for padrao, sev, titulo, solucao in PADROES_ERRO:
            hits = [l for l in linhas if re.search(padrao, l)]
            if hits:
                add("log", sev, f"{titulo} ({len(hits)}x no log recente)",
                    hits[-1][-200:], solucao,
                    "reiniciar_servidor" if sev == "critica" else None)
    if info.get("online") and info.get("players", 0) >= 45:
        add("capacidade", "media", "Cidade perto do limite do plano (~50 slots)",
            f"{info['players']} online", "Considerar aumentar o plano no host.")
    ordem = {"critica": 0, "alta": 1, "media": 2, "baixa": 3}
    achados.sort(key=lambda a: ordem.get(a["severidade"], 9))
    return achados


# ---------- Catalogo de categorias/opcoes do RP ----------
CATEGORIAS = [
    {"id": "monitor", "nome": "Monitoração Geral", "icone": "📡",
     "descricao": "Cidade, APK, Discord, sites, servidores Brasília/RJ, "
                  "doações, diamantes, processos, contas e alertas."},
    {"id": "comandos", "nome": "Central de Comandos", "icone": "🎛️",
     "descricao": "Comandos por categoria, busca, permissao, risco, "
                  "aprovacoes um clique, status e atalhos Lari/Patroa/Muse."},
    {"id": "apk", "nome": "APK / Construção", "icone": "📱",
     "descricao": "Versao oficial, erros, pipeline de construcao/correcao "
                  "e preparador de atualizacao do APK com aprovacao."},
    {"id": "visao", "nome": "Visao Geral", "icone": "🏙️",
     "descricao": "Players online, servidor, cidade e acontecimentos ao vivo."},
    {"id": "jogadores", "nome": "Jogadores Online", "icone": "👥",
     "descricao": "Quem esta na cidade: level, org, ping, vida e acoes rapidas."},
    {"id": "punicoes", "nome": "Punicoes", "icone": "🚔",
     "descricao": "Expulsar, banir, desbanir, cadeia, soltar, mutar e congelar."},
    {"id": "contas", "nome": "Contas & Economia", "icone": "💰",
     "descricao": "Contas do SQLite, dinheiro, Bless Coins, diamantes, level e admin."},
    {"id": "orgs", "nome": "Organizacoes", "icone": "🏛️",
     "descricao": "13 organizacoes, lideres, convidar e remover membros."},
    {"id": "streamers", "nome": "Streamers", "icone": "📺",
     "descricao": "Codigos, convites, Bronze/Prata/Ouro, diamantes e comissao ate 20%."},
    {"id": "ponto", "nome": "Bate-Ponto", "icone": "🕐",
     "descricao": "Entrada, saida, pausa e horas de orgs, faccoes e administracao."},
    {"id": "recrutamento", "nome": "Recrutamento", "icone": "📝",
     "descricao": "Soltar/fechar recrutamento de lider por org/faccao e anuncio no Discord a cada 30 minutos."},
    {"id": "cidade", "nome": "Cidade & Governo", "icone": "👑",
     "descricao": "Anuncio para todos, teleportar jogador, respawn de veiculos."},
    {"id": "cartorio", "nome": "Cartório da Cidade", "icone": "🏛️",
     "descricao": "Documentação fictícia completa, protocolo do prefeito e lista privada de cidadãos."},
    {"id": "justica", "nome": "Justica & Relatorios", "icone": "⚖️",
     "descricao": "Relatorios /muse, banidos e protocolos da cidade."},
    {"id": "servidor", "nome": "Servidor", "icone": "🖥️",
     "descricao": "Recursos, eventos, log e reiniciar com confirmacao."},
    {"id": "ia", "nome": "IA Observadora", "icone": "🤖",
     "descricao": "Bugs e erros detectados, severidade e solucao segura com aprovacao."},
    {"id": "seguranca", "nome": "Seguranca & Auditoria", "icone": "🔐",
     "descricao": "Quem fez o que no painel, sessoes e travas de protecao."},
    {"id": "liberacao", "nome": "Liberação de Contas", "icone": "🔓",
     "descricao": "Nick/senha de players e admins: pendentes, aprovadas "
                  "e bloqueadas, reset temporario e revogacoes."},
    {"id": "administracao", "nome": "Administração", "icone": "👑",
     "descricao": "Contas de administração, papéis, permissões, sessões "
                  "e aprovacao de novos admins (administracao alta)."},
]


def executar_acao(acao, alvo, valor, motivo, autor):
    if acao not in ACOES:
        return {"ok": False, "msg": "acao nao permitida"}
    if alvo and not NOME_OK.match(alvo):
        return {"ok": False, "msg": "nome de jogador invalido"}
    valor = str(valor or "")[:160].replace("\r", " ").replace("\n", " ")
    if acao == "corrigir_nick" and not NOME_OK.match(valor):
        return {"ok": False, "msg": "nick novo invalido"}
    motivo = str(motivo or "")[:120].replace("\r", " ").replace("\n", " ")
    if acao == "reiniciar_servidor":
        if not OPT_KEY:
            return {"ok": False, "msg": "backend sem chave do host: reinicie pelo painel do host"}
        optik("POST", f"/api/client/servers/{OPT_SERVER}/power", {"signal": "restart"})
        auditoria("acao", f"{autor} reiniciar_servidor")
        return {"ok": True, "msg": "reinicio enviado ao servidor"}
    seq = int(time.time() * 1000) % 2000000000
    ini = (f"seq={seq}\r\nacao={acao}\r\nalvo={alvo or ''}\r\nvalor={valor}\r\n"
           f"motivo={motivo}\r\nautor={autor}\r\n")
    auditoria("acao", f"{autor} {acao} alvo={alvo} valor={valor} motivo={motivo}")
    if not OPT_KEY:
        with open(STATE / "fila-ponte.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": seq, "ini": ini}) + "\n")
        return {"ok": True, "pendente_ponte": True,
                "msg": "acao registrada na fila; falta ligar a chave do host no backend"}
    optik_write("/scriptfiles/PainelAdmin/comandos.ini", ini.encode())
    # espera a gamemode processar (timer de 5s) e le o resultado
    for _ in range(14):
        time.sleep(1)
        try:
            res = parse_ini(optik_download("/scriptfiles/PainelAdmin/resultado.ini")
                            .decode("utf-8", "replace"))
            if int(res.get("seq", 0)) == seq:
                return {"ok": res.get("ok") == "1", "msg": res.get("msg", ""), "seq": seq}
        except Exception:
            continue
    return {"ok": True, "pendente_ponte": True, "seq": seq,
            "msg": "acao enviada; resultado ainda nao voltou (confira Eventos)"}


def resumo():
    info = samp_info()
    ponte = status_ponte()
    dados = dados_sqlite()
    log_txt = log_servidor()
    recursos = None
    if OPT_KEY:
        try:
            r = optik("GET", f"/api/client/servers/{OPT_SERVER}/resources")["attributes"]
            recursos = {"estado": r["current_state"],
                        "memoria_mb": round(r["resources"]["memory_bytes"] / 1048576),
                        "cpu": r["resources"]["cpu_absolute"],
                        "disco_mb": round(r["resources"]["disk_bytes"] / 1048576),
                        "uptime_min": round(r["resources"]["uptime"] / 60000)}
        except Exception as exc:
            recursos = None
            globals()["_ponte_ultimo_erro"] = (
                f"{type(exc).__name__}:{getattr(exc, 'code', '')}")
    return {"hora": int(time.time()), "servidor": info, "ponte": ponte,
            "ponte_estado": estado_ponte(),
            "recursos": recursos, "sqlite": dados,
            "eventos": eventos_ponte(),
            "log_recente": [IP_RE.sub("[ip]", l) for l in log_txt.splitlines()[-40:]],
            "ia": ia_observar(info, ponte, dados, log_txt),
            "ia_auto_seguro": IA_AUTO, "ponte_ligada": bool(OPT_KEY),
            "categorias": CATEGORIAS}



def contexto_ia_hub():
    """Liga o hub da IA aos sistemas reais sem expor segredos."""
    def optik_status():
        r = optik("GET", f"/api/client/servers/{OPT_SERVER}/resources")["attributes"]
        return {"estado": r["current_state"],
                "memoria_mb": round(r["resources"]["memory_bytes"] / 1048576),
                "cpu": r["resources"]["cpu_absolute"],
                "disco_mb": round(r["resources"]["disk_bytes"] / 1048576),
                "uptime_min": round(r["resources"]["uptime"] / 60000)}

    extras = {
        "arquivo_privado": {
            "estado": "parcial",
            "detalhe": "categoria ARQUIVO DO CRIADOR criada so para o Paulo; "
                       "conferencia ao vivo depende do token do bot no Render",
            "acao_necessaria": "manter Administrador fora dos cargos de outras pessoas"},
        "jogo_proprio": {
            "estado": "parcial",
            "detalhe": "Bless Brasil Brasilia esta no projeto; visual realista "
                       "e servidor 24h ainda pendentes",
            "acao_necessaria": "aprovar cena visual e criar conta Altare"},
    }
    try:
        import discord_painel
        recrutamento = discord_painel.recrutamento_status()
        extras.update({
            "tickets": {"estado": "conectado",
                        "detalhe": "protocolo unico jogo/Discord ativo",
                        "dados": {"resumo": discord_painel.texto_tickets_abertos(5)[:500]}},
            "recrutamento": {"estado": "conectado",
                             "detalhe": "formularios e painel por org/faccao ativos",
                             "dados": {"organizacoes": len(recrutamento),
                                       "abertos": sum(1 for x in recrutamento if x.get("aberto"))}},
            "streamers": {"estado": "conectado",
                          "detalhe": "codigo promocional, diamantes e comissao ativos",
                          "dados": discord_painel.streamers_status()},
            "rede_orgs": {"estado": "parcial",
                          "detalhe": discord_painel.texto_rede_status()[:700],
                          "acao_necessaria": "vincular Discords das orgs quando forem criados"},
        })
    except Exception as exc:
        for sid in ("tickets", "recrutamento", "streamers", "rede_orgs"):
            extras[sid] = {"estado": "parcial",
                           "detalhe": f"backend Discord indisponivel ({type(exc).__name__})"}
    try:
        import bate_ponto
        extras["bate_ponto"] = {
            "estado": "conectado", "detalhe": "ponto jogo/Discord/painel ativo",
            "dados": bate_ponto.relatorio(periodo="semana")}
    except Exception as exc:
        extras["bate_ponto"] = {"estado": "parcial",
                                "detalhe": f"status falhou ({type(exc).__name__})"}
    return {"cidade_status": samp_info, "optiklink_status": optik_status,
            "executar_acao": executar_acao, "sistemas_extras": extras}


MENU_PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Configuracoes Bless Brasil</title><style>
body{margin:0;font-family:sans-serif;background:#150a2e;color:#fff;padding:16px}
h1{color:#ffd23f;font-size:20px}
a{display:block;margin:12px 0;padding:16px;border-radius:14px;background:#2a1650;
color:#fff;text-decoration:none;font-size:17px}
small{color:#cbb8ff}
</style></head><body><h1>⚙️ Configurações Bless Brasil</h1>
<a href="/apk/chat/pagina">💬 Falar com a Muse<br><small>Chat dentro do APK, sem sair do jogo</small></a>
<a href="/apk/servidores/pagina">🏙️ Servidores<br><small>Brasília, Rio de Janeiro (administração) e espaços fechados</small></a>
<a href="https://discord.gg/7mhhkv5XW">🎧 Discord oficial<br><small>Comunidade, avisos e suporte</small></a>
<a href="https://paulohernane.github.io/bless-brasil-site/">🌐 Site oficial<br><small>Conta, jornal, forum e download</small></a>
<a href="/vagas/pagina">📋 Vagas da equipe<br><small>Streamer oficial e outras vagas abertas</small></a>
</body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def responder(self, codigo, obj, tipo="application/json", extras=None):
        corpo = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo + "; charset=utf-8")
        for chave, valor in (extras or {}).items():
            if isinstance(valor, (list, tuple)):
                for item in valor:
                    self.send_header(chave, item)
            else:
                self.send_header(chave, valor)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def sessao(self, rotacionar_csrf=False):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        token = cookie["sessao"].value if "sessao" in cookie else ""
        if not token:
            return None, None
        try:
            import admin_contas
            auth = admin_contas.autenticar(
                token, rotacionar_csrf=rotacionar_csrf)
        except Exception:
            auth = None
        if auth:
            return token, {
                "usuario": auth["usuario"], "nome": auth["nome"],
                "papel": auth["papel"],
                "permissoes": auth["permissoes"],
                "usuario_id": auth["usuario_id"],
                "senha_temporaria": auth["senha_temporaria"],
                "csrf": auth.get("csrf"), "expira": auth["expira_em"],
                "admin_conta": True}
        try:
            import sessoes_painel
            s = sessoes_painel.autenticar(
                token, rotacionar_csrf=rotacionar_csrf)
        except Exception:
            s = None
        if s:
            return token, s
        return None, None

    def _csrf_ok(self, token, s):
        enviado = self.headers.get("X-CSRF", "")
        if s.get("admin_conta"):
            try:
                import admin_contas
                return admin_contas.conferir_csrf(token, enviado)
            except Exception:
                return False
        if s.get("painel_sessao"):
            try:
                import sessoes_painel
                return sessoes_painel.conferir_csrf(token, enviado)
            except Exception:
                return False
        return hmac.compare_digest(enviado, s.get("csrf") or "")

    def _pode(self, s, permissao):
        perms = (s or {}).get("permissoes") or []
        return "*" in perms or permissao in perms

    def _gamemode_quem(self, fundador=False, escrita=False):
        """Quem pode usar o sistema de gamemode (BBR-GM).

        - Token BLESS_GAMEMODE_ADMIN_TOKEN (criado pelo /chave, colado
          no Render): Pipa le/baixa/autoriza com autorizacao do Paulo.
        - Sessao do painel: fundador faz tudo; administrador sobe, lista
          e le. Autorizar/distribuir/rollback/baixar so fundador/token.
        Devolve o nome de quem agiu, ou None (erro em self._gm_erro).
        """
        import gamemode_upload
        if gamemode_upload.token_valido(
                self.headers.get("X-Bless-Token", "")):
            return "Paulo/Pipa (token autorizado)"
        token, sessao = self.sessao()
        if not sessao:
            self._gm_erro = (401, "faca login no painel ou use o token "
                                  "do fundador/Pipa")
            return None
        papel = sessao.get("papel")
        if papel not in ("fundador", "administrador"):
            self._gm_erro = (403, "somente a administracao usa o "
                                  "sistema de gamemode")
            return None
        if fundador and papel != "fundador":
            self._gm_erro = (403, "somente o fundador (ou o token dele) "
                                  "autoriza, distribui, faz rollback "
                                  "e baixa gamemode")
            return None
        if escrita and not self._csrf_ok(token, sessao):
            self._gm_erro = (403, "token CSRF invalido; recarregue a "
                                  "pagina")
            return None
        return sessao.get("nome") or sessao.get("usuario") or papel

    def _ia_papel(self):
        """Papel para a IA propria: NUNCA vem do cliente.

        Sessao do fundador = Paulo (unico que a Tila obedece); sessao
        da equipe = staff; sem sessao = jogador (Patroa atende).
        """
        _token, sessao = self.sessao()
        if not sessao:
            return "jogador", None, None
        if sessao.get("papel") == "fundador":
            return "paulo", _token, sessao
        return "staff", _token, sessao

    def _ia_backup(self):
        try:
            import persistencia
            persistencia.agendar_backup("ia_propria")
        except Exception:
            pass

    def _gamemode_backup(self):
        try:
            import persistencia
            persistencia.agendar_backup("gamemode")
        except Exception:
            pass

    def _manutencao_bloqueia(self, rota):
        """Interruptor do fundador: desligado so se ele apertar.

        Desligado = jogadores/publico recebem manutencao; o fundador
        continua entrando (login, sessao, interruptor e health livres)
        para religar quando quiser.
        """
        liberadas = ("/health", "/", "/index.html", "/admin", "/monitor",
                     "/api/login", "/api/logout", "/api/admin/setup",
                     "/api/admin/recuperar-fundador",
                     "/api/admin/recuperar-fundador/codigo",
                     "/api/admin/estado", "/api/sessao")
        if rota in liberadas or rota.startswith("/api/sistema/"):
            return False
        try:
            import persistencia
            if not persistencia.sistema_desligado():
                return False
        except Exception:
            return False
        _token, s = self.sessao()
        return not (s and s.get("papel") == "fundador")

    def _restauracao_bloqueia(self, rota):
        if RESTAURACAO_PRONTA.is_set():
            return False
        liberadas = ("/health", "/apk/update/latest.json",
                     "/apk/gamedata/manifest.json",
                     "/artwork/manifest.json")
        return not (rota in liberadas
                    or rota.startswith("/artwork/models/"))

    def _cookie_sessao(self, token, max_age=28800):
        seguro = "; Secure" if self.headers.get(
            "X-Forwarded-Proto") == "https" else ""
        return (f"sessao={token}; HttpOnly; SameSite=Strict; "
                f"Path=/{seguro}; Max-Age={max_age}")

    def _backup_sincrono(self, motivo):
        """Sessao/revogacao no backup privado antes de responder.

        Deploy logo apos o login restaurava backup anterior a sessao
        e deslogava; falha de backup nao quebra a rota."""
        try:
            import persistencia
            persistencia.backup_sincrono(motivo)
        except Exception:
            pass

    def _responder_login(self, resultado):
        self._backup_sincrono("login-painel")
        token = resultado.pop("_sessao_token")
        corpo = {"ok": True, "csrf": resultado.get("csrf"),
                 "usuario": resultado.get("usuario")}
        return self.responder(
            200, corpo,
            extras={"Set-Cookie": self._cookie_sessao(token),
                    "Cache-Control": "no-store"})

    def corpo_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > 65536:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    # ---- Conta do jogador (site <-> APK) ----
    def _conta_origem_permitida(self):
        origem = self.headers.get("Origin", "").rstrip("/")
        permitidas = {
            item.strip().rstrip("/")
            for item in os.environ.get(
                "CONTAS_ALLOWED_ORIGINS",
                "https://paulohernane.github.io,"
                "http://localhost:8000,http://127.0.0.1:8000").split(",")
            if item.strip()}
        return origem if origem in permitidas else ""

    def _conta_cors(self):
        extras = {"Cache-Control": "no-store", "Vary": "Origin"}
        origem = self._conta_origem_permitida()
        if origem:
            extras.update({
                "Access-Control-Allow-Origin": origem,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Headers":
                    "Content-Type, Authorization, X-CSRF",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            })
        return extras

    def _conta_ip(self):
        xff = self.headers.get("X-Forwarded-For", "")
        return (xff.rsplit(",", 1)[-1].strip() if xff.strip()
                else self.client_address[0])

    def _conta_token(self):
        autorizacao = self.headers.get("Authorization", "")
        if autorizacao.lower().startswith("bearer "):
            return autorizacao[7:].strip()
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie["conta_sessao"].value if "conta_sessao" in cookie else ""

    def _conta_responder(self, codigo, resultado, cookie_token=None,
                         limpar_cookie=False):
        resultado = dict(resultado or {})
        token_sessao = resultado.pop("_sessao_token", cookie_token)
        extras = self._conta_cors()
        if token_sessao:
            extras["Set-Cookie"] = (
                f"conta_sessao={token_sessao}; HttpOnly; Secure; "
                "SameSite=None; Partitioned; Path=/conta; "
                "Max-Age=2592000")
        elif limpar_cookie:
            extras["Set-Cookie"] = (
                "conta_sessao=; HttpOnly; Secure; SameSite=None; "
                "Partitioned; Path=/conta; Max-Age=0")
        return self.responder(codigo, resultado, extras=extras)

    def _conta_erro(self, exc):
        extras = self._conta_cors()
        if getattr(exc, "retry_after", None):
            extras["Retry-After"] = str(exc.retry_after)
        return self.responder(
            exc.status, {"erro": exc.mensagem}, extras=extras)

    def do_OPTIONS(self):
        rota = urlparse(self.path).path
        if rota.startswith(("/conta/", "/recrutamento/")) or rota == "/ia/responder":
            if self.headers.get("Origin") and not self._conta_origem_permitida():
                return self.responder(403, {"erro": "origem nao permitida"})
            return self.responder(204, b"", extras=self._conta_cors())
        return self.responder(404, {"erro": "nao encontrado"})

    def _rg_sincronizar(self, conta_id):
        """Cadastro RG do dono logado: nick da conta + Discord vinculado
        por codigo (verificado) + conta do site = checklist do site."""
        import cadastro_rg, contas_jogador
        perfil = contas_jogador.perfil(conta_id)
        nick = perfil["conta"]["nick"]
        discord_id = ""
        try:
            import cadastro_discord
            discord_id, _nick = cadastro_discord.discord_user_id_conta(
                conta_id)
        except Exception:
            discord_id = ""
        return cadastro_rg.iniciar_cadastro(
            nick, discord_user_id=discord_id, conta_site=True)

    def do_HEAD(self):
        rota = urlparse(self.path).path
        if rota in ("/apk/cache-cidade.zip", "/apk/data-cidade.zip"):
            try:
                import apk_cache_proxy
                return apk_cache_proxy.servir(self, rota, True)
            except Exception as exc:
                return self.responder(502, {"erro": "cache indisponivel", "detalhe": type(exc).__name__ + ": " + str(exc)[:160]})
        return self.responder(404, {"erro": "nao encontrado"})

    def do_GET(self):
        rota = urlparse(self.path).path
        if rota in ("/apk/cache-cidade.zip", "/apk/data-cidade.zip"):
            try:
                import apk_cache_proxy
                return apk_cache_proxy.servir(self, rota)
            except Exception as exc:
                return self.responder(502, {"erro": "cache indisponivel", "detalhe": type(exc).__name__ + ": " + str(exc)[:160]})
        if self._restauracao_bloqueia(rota):
            return self.responder(503, {
                "erro": "restaurando backup, tente em instantes",
                "restaurando": True}, extras={"Retry-After": "5"})
        if self._manutencao_bloqueia(rota):
            return self.responder(503, {
                "erro": "sistema em manutencao pelo fundador",
                "manutencao": True})
        if rota in ("/conta/sessao", "/conta/perfil", "/conta/cartorio",
                    "/conta/apk/sessao", "/conta/rg",
                    "/conta/rg/cartao") \
                or rota.startswith("/conta/forum/"):
            import contas_jogador
            try:
                if rota == "/conta/apk/sessao":
                    resultado = contas_jogador.sessao_apk(self._conta_token())
                elif rota == "/conta/perfil":
                    auth = contas_jogador.autenticar(self._conta_token())
                    resultado = contas_jogador.perfil(auth["conta_id"])
                elif rota == "/conta/rg":
                    auth = contas_jogador.autenticar(self._conta_token())
                    resultado = self._rg_sincronizar(auth["conta_id"])
                elif rota == "/conta/rg/cartao":
                    auth = contas_jogador.autenticar(self._conta_token())
                    st = self._rg_sincronizar(auth["conta_id"])
                    import cadastro_rg
                    try:
                        png = cadastro_rg.cartao_bytes(st["nick"])
                    except cadastro_rg.ErroCadastro as exc:
                        return self._conta_responder(
                            400, {"erro": str(exc)})
                    extras = self._conta_cors()
                    extras["Cache-Control"] = "private, no-store"
                    return self.responder(200, png, "image/png",
                                          extras=extras)
                elif rota == "/conta/cartorio":
                    # Dono logado ve a propria carteira completa ficticia.
                    auth = contas_jogador.autenticar(self._conta_token())
                    perfil = contas_jogador.perfil(auth["conta_id"])
                    import cartorio_justica
                    resultado = cartorio_justica.documentacao(
                        perfil["conta"]["nick"], completo=True)
                elif rota.startswith("/conta/forum/"):
                    # Forum: visitante le o publico; sessao web valida
                    # (se houver) libera denuncias proprias/moderacao.
                    qs = parse_qs(urlparse(self.path).query)
                    conta_id = None
                    try:
                        conta_id = contas_jogador.autenticar(
                            self._conta_token(), "web")["conta_id"]
                    except contas_jogador.ErroConta:
                        conta_id = None
                    if rota == "/conta/forum/categorias":
                        resultado = contas_jogador.forum_categorias(conta_id)
                    elif rota == "/conta/forum/topicos":
                        resultado = contas_jogador.forum_topicos(
                            (qs.get("categoria") or [""])[0], conta_id)
                    elif rota == "/conta/forum/topico":
                        resultado = contas_jogador.forum_topico(
                            (qs.get("id") or [""])[0], conta_id)
                    elif rota == "/conta/forum/perfil":
                        resultado = contas_jogador.forum_perfil_publico(
                            (qs.get("nick") or [""])[0])
                    else:
                        return self._conta_responder(
                            404, {"erro": "rota de conta nao encontrada"})
                else:
                    resultado = contas_jogador.sessao_web(self._conta_token())
            except contas_jogador.ErroConta as exc:
                return self._conta_erro(exc)
            return self._conta_responder(
                200, resultado, cookie_token=self._conta_token())
        if rota == "/health":
            try:
                import contas_jogador
                codigos_expostos_invalidados = (
                    contas_jogador.migracao_codigos_expostos_aplicada())
            except Exception:
                codigos_expostos_invalidados = False
            try:
                import aprovacoes as _apr_health
                aprovacoes_piloto = _apr_health.estado_piloto()
            except Exception:
                aprovacoes_piloto = {"existe": False, "publicado": False,
                                     "status": "", "erro": "import"}
            try:
                import bless_news as _bn_health
                _bn = _bn_health.status()
                bless_news_status = {
                    "ativa": _bn["ativa"],
                    "configurada": _bn["configurada"],
                    "pendentes": _bn["pendentes"],
                    "canais": len(_bn["canais"]),
                    "ultima_publicacao": _bn["ultima_publicacao"],
                    "ultima_coleta_cidade": _bn.get("ultima_coleta_cidade", 0),
                    "ultima_fila_linhas": _bn.get("ultima_fila_linhas", -1),
                    "ultimo_erro": _bn.get("ultimo_erro", ""),
                    "ponte_erro": _noticias_ponte_erro,
                }
            except Exception:
                bless_news_status = {"ativa": False, "configurada": False,
                                     "pendentes": -1, "canais": 0,
                                     "ultima_publicacao": 0,
                                     "ultima_coleta_cidade": 0,
                                     "ultima_fila_linhas": -1,
                                     "ultimo_erro": "import"}
            return self.responder(200, {
                "aprovacoes_piloto": aprovacoes_piloto,
                "codigos_expostos_invalidados":
                    codigos_expostos_invalidados,
                "conta_codigos_clicaveis": True,
                "conta_sessao_30_dias": True,
                "conta_backup_imediato": True,
                "conta_restauracao_sem_vazio": True,
                "ok": True, "servico": "bless-painel",
                "restauracao_pronta": RESTAURACAO_PRONTA.is_set(),
                "pix_direto_configurado": bool(os.environ.get("LOJA_PIX_CHAVE")),
                "stone_pix_ativo": os.environ.get("STONE_PIX_ATIVO", "0") == "1",
                "recrutamento_bot_token": bool(os.environ.get("DISCORD_BOT_TOKEN")),
                "discord_bot_token_configurado": bool(
                    os.environ.get("DISCORD_BOT_TOKEN")),
                "discord_resposta_rapida": True,
                "sistema_ia_separado": True,
                "interligacao_discords": True,
                "midias_todos_discords": True,
                "protocolo_unico_bbr": True,
                "recrutamento_intervalo_min": 30,
                "streamer_diamantes_por_codigo": 10,
                "streamer_bonus_por_porcentagem": 1,
                "streamer_comissao_maxima": 20,
                "ponte_optiklink": estado_ponte(),
                "ia_discord_ativa": os.environ.get("IA_DISCORD_ATIVA", "1") == "1",
                "ia_discord_modo": os.environ.get("IA_DISCORD_MODO", "punir"),
                "tickets_jogo_discord": True,
                "rede_orgs_discord": True, "bate_ponto": True,
                "bless_news_ia": True,
                "bless_news_status": bless_news_status,
                "musica_spotify": True,
                "bless_news_site_discord_cidade": True,
                "jornal_bless_brasil": True, "menu_clicavel": True,
                "bless_news_materias": True,
                "bless_news_aprovacao_obrigatoria": True,
                "redacao_midia": True, "bless_guardia": True,
                "guardia_aviso_seg": 30,
                "guardia_relatorio_automatico": True,
                "central_avisos_admin": True,
                "cartorio_justica": True,
                "cartorio_documentacao_completa": True,
                "cartorio_protocolo_prefeito": True,
                "cartorio_lista_privada": True,
                "cartorio_puxar_admin": True,
                "cartorio_ficha_lider": True,
                "cartorio_lista_vinculados": True,
                "cartorio_fundador_excecao": True,
                "cartorio_conta_phone_site": True,
                "ia_hub": True, "comando_conecte": "/conecte",
                "ia_hub_token_configurado": bool(os.environ.get("BLESS_IA_HUB_TOKEN")),
                "bot_manutencao": True,
                "bot_somente_paulo": True,
                "apk_manutencao": True, "apk_erros_discord": True,
                "apk_log_discord": True,
                "doacoes_confirmadas": True,
                "diamantes": True, "mecanica": True, "banker": True,
                "contas_jogador": True, "conta_site_apk": True,
                "painel_monitoracao_geral": True,
                "admin_contas_primeiro_acesso": True,
                "admin_login_vinculado_site_jogo": True,
                "recuperacao_fundador_nick_fixo": True,
                "admin_setagem_automatica": True,
                "admin_senha_so_hash": "pbkdf2_sha256",
                "documentos_discord_admin": True,
                "documentos_comando": "/documentos",
                "nome_administracao": True,
                "nomeadmin_comando": "/nomeadmin",
                "cadastro_botoes_aprovar": True,
                "cadastro_rg_foto": True,
                "cadastro_rg_protocolo": "BBR-RG",
                "cadastro_rg_rota": "/conta/rg",
                "cadastro_rg_liberacao_geral": True,
                "admin_papeis_permissoes": True,
                "liberacao_contas_painel": True,
                "recrutamento_codigo_botoes": True,
                "recrutamento_fase2_call": True,
                "recrutamento_setagem_paulo": True,
                "persistencia_backup": True,
                "sistema_so_desliga_fundador": True,
                "senhas_salvas_backup": True,
                "novos_admins_so_administracao_alta": True,
                "player_conta_site_acesso_direto": True,
                "conta_pareamento_apk": True,
                "forum_conta": True, "conexao_direta_apk": True,
                "login_site_automatico": True,
                "tablet": True, "ticket_categorias": True,
                "ticket_avaliacao": True,
                "lojas_postos": True, "economia": True,
                "grau_bless": True, "garagem_bless": True,
                "encontros": True, "desafios_diarios": True,
                "sala_privada": True,
                "moeda_bless": "Real Bless (R$ jogo)",
                "tila_ia_construtora": True,
                "tila_comando": "/tila",
                "tila_so_admin_alto": True,
                "tila_acesso_trabalho": ["servidor", "site",
                                         "discord", "apk"],
                "tila_executor": True,
                "tila_executor_texturas_dialogos": True,
                "tila_log_escritorio": "1588254380996427836",
                "tila_publica_sozinha": False,
                "chave_discord": True,
                "chave_comando": "/chave",
                "chave_so_paulo": True,
                "streamer_discord": True,
                "streamer_comando": "/streamer",
                "streamer_protocolo": "BBR-STREAM",
                "streamer_setagem_2_passos": True,
                "streamer_titulo_automatico_perfil": True,
                "lideres_titulo_perfil": "/streamer acao:titulo-lideres",
                "avatar_titulo_administracao": True,
                "perfil_streamer_admin_lider": "/streamer acao:perfil",
                "lives_oficiais": True,
                "live_comando": "/live",
                "live_protocolo": "BBR-LIVE",
                "live_so_autorizado_admin": True,
                "live_limitacoes": "1 aberta, anuncio 2h, sem ping",
                "gamemode_upload": True,
                "gamemode_pagina": "/gamemode",
                "gamemode_protocolo": "BBR-GM",
                "gamemode_token_configurado": bool(
                    os.environ.get("BLESS_GAMEMODE_ADMIN_TOKEN")),
                "ia_propria": True,
                "ia_propria_rota": "/ia/responder",
                "ia_propria_custo": 0,
                "ia_propria_personas": ["patroa", "tila", "muse"],
                "ia_propria_tila_so_paulo": True,
                "ia_juiza": True,
                "ia_juiza_auto": os.environ.get("IA_JUIZA_AUTO", "0") == "1",
                "ia_juiza_token_configurado": bool(
                    os.environ.get("IA_JUIZA_TOKEN")
                    or os.environ.get("BLESS_IA_HUB_TOKEN")),
                "ia_juiza_evento_gamemode": True,
                "ia_juiza_apelo_reversao": True,
                "suporte_ia_antibug": True,
                "autonomia_monitor": True,
                "autonomia_recuperacao_segura": True,
                "apk_manutencao_privado_fundador": True,
                "lari_ia_maior": True,
                "lari_somente_paulo": True,
                "manutencao_unificada": True,
                "manutencao_unificada_privada_paulo": True,
                "personagem_testador": True,
                "corretor_bots": True,
                "corretor_bots_privado_paulo": True,
                "corretor_bots_autocorrecao_segura": True,
                "sala_comando": True,
                "central_comandos_painel": True,
                "instrucoes_ia_por_cargo": True,
                "falar_com_ia_da_area": True,
                "comandos_por_cargo": True,
                "autorizacoes_paulo": True,
                "tickets_jogo_intervalo_seg": int(os.environ.get(
                    "TICKETS_JOGO_INTERVALO_SEG", "30"))})
        if rota == "/gamemode":
            quem = self._gamemode_quem()
            if not quem:
                codigo, msg = self._gm_erro
                return self.responder(codigo, (
                    "<!doctype html><html lang=\"pt-BR\"><meta "
                    "charset=\"utf-8\"><body style=\"font-family:"
                    "system-ui;background:#17102b;color:#f5efff;"
                    "padding:24px\"><h1>👑 Gamemodes Bless Brasil</h1>"
                    f"<p>{msg}.</p><p><a style=\"color:#f2c94c\" "
                    "href=\"/\">Entrar no painel</a> e depois abrir "
                    "/gamemode de novo.</p></body></html>").encode(),
                    "text/html", extras={"Cache-Control": "no-store"})
            arq = STATIC / "gamemode.html"
            return self.responder(200, arq.read_bytes(), "text/html",
                                  extras={"Cache-Control": "no-store"})
        if rota in ("/gamemode/api/lista", "/gamemode/api/ler",
                    "/gamemode/api/baixar"):
            import gamemode_upload
            quem = self._gamemode_quem(
                fundador=(rota == "/gamemode/api/baixar"))
            if not quem:
                codigo, msg = self._gm_erro
                return self.responder(codigo, {"erro": msg},
                                      extras={"Cache-Control": "no-store"})
            qs = parse_qs(urlparse(self.path).query)
            try:
                if rota == "/gamemode/api/lista":
                    return self.responder(200, {
                        "gamemodes": gamemode_upload.listar(
                            (qs.get("cidade") or [""])[0])},
                        extras={"Cache-Control": "no-store"})
                protocolo = (qs.get("protocolo") or [""])[0]
                if rota == "/gamemode/api/ler":
                    item = gamemode_upload.ler(protocolo)
                    if not item:
                        return self.responder(
                            404, {"erro": "protocolo nao encontrado"})
                    return self.responder(
                        200, item, extras={"Cache-Control": "no-store"})
                nome, dados = gamemode_upload.baixar(protocolo, quem)
                auditoria("gamemode_baixou", f"{protocolo} {quem}")
                self._gamemode_backup()
                return self.responder(
                    200, dados, "application/octet-stream", extras={
                        "Content-Disposition":
                            f'attachment; filename="{nome}"',
                        "Cache-Control": "no-store"})
            except (KeyError, ValueError) as exc:
                return self.responder(400, {"erro": str(exc)})
        if rota == "/ia/fila":
            papel, _token, _sessao = self._ia_papel()
            if papel != "paulo":
                return self.responder(403, {
                    "erro": "somente o fundador ve a fila da IA"},
                    extras={"Cache-Control": "no-store"})
            import ia_bless
            return self.responder(200, {"fila": ia_bless.IABless().fila()},
                                  extras={"Cache-Control": "no-store"})
        if rota == "/.well-known/bless-ia.json":
            import ia_hub
            return self.responder(200, ia_hub.descoberta(), extras={
                "Cache-Control": "public, max-age=300"})
        if rota == "/ia/openapi.json":
            import ia_hub
            return self.responder(200, ia_hub.openapi(), extras={
                "Cache-Control": "public, max-age=300"})
        if rota in ("/ia/v1/conecte", "/ia/v1/sistemas"):
            import ia_hub
            ok, codigo, msg = ia_hub.autorizar(
                self.headers.get("Authorization", ""), "read",
                self.client_address[0])
            if not ok:
                return self.responder(codigo, {"erro": msg})
            if rota.endswith("/sistemas"):
                return self.responder(200, ia_hub.descoberta())
            auditoria("ia_hub_conecte", "leitura de todos os sistemas")
            return self.responder(200, ia_hub.conectar_todos(
                contexto_ia_hub(), forcar=True))
        if rota == "/bless-news.json":
            import bless_news
            return self.responder(200, bless_news.feed_publico(), extras={
                "Access-Control-Allow-Origin":
                    "https://paulohernane.github.io",
                "Cache-Control": "public, max-age=60"})
        if rota == "/jornal.json":
            import jornal_bless
            return self.responder(200, jornal_bless.feed_publico(), extras={
                "Access-Control-Allow-Origin":
                    "https://paulohernane.github.io",
                "Cache-Control": "public, max-age=300"})
        if rota == "/jornal.html":
            import jornal_bless
            return self.responder(
                200, jornal_bless.html_jornal().encode(), "text/html",
                extras={"Cache-Control": "public, max-age=300"})
        if rota in ("/jornal/materias.json", "/bless-news/materias.json"):
            import jornal_materias
            qs = parse_qs(urlparse(self.path).query)
            q = lambda k, d="": (qs.get(k) or [d])[0]
            return self.responder(200, jornal_materias.feed_publico(
                q=q("q"), categoria=q("categoria"), data=q("data"),
                limite=q("limite", 30)), extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=60"})
        if rota == "/jornal/materias.html":
            import jornal_materias
            qs = parse_qs(urlparse(self.path).query)
            q = lambda k, d="": (qs.get(k) or [d])[0]
            return self.responder(
                200, jornal_materias.html_arquivo(
                    q=q("q"), categoria=q("categoria")).encode(),
                "text/html", extras={"Cache-Control": "public, max-age=60"})
        if rota.startswith("/jornal/materia/"):
            import jornal_materias
            materia = jornal_materias.obter(rota[len("/jornal/materia/"):])
            if not materia or materia["status"] != "publicada":
                return self.responder(404, {"erro": "materia nao encontrada"})
            return self.responder(
                200, jornal_materias.html_materia(materia).encode(),
                "text/html", extras={"Cache-Control": "public, max-age=300"})
        if rota.startswith("/pix/qr/") and rota.endswith(".png"):
            try:
                import discord_painel
                png = discord_painel.qr_png_do_pedido(
                    rota[len("/pix/qr/"):-4].upper())
            except Exception:
                png = None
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

        if rota == "/apk/gamedata/manifest.json":
            import apk_gamedata
            return self.responder(200, apk_gamedata.MANIFEST,
                                  extras={"Cache-Control": "public, max-age=300"})
        if rota == "/artwork/manifest.json":
            import artwork_fastdl
            return self.responder(200, artwork_fastdl.manifest(),
                                  extras={"Cache-Control": "public, max-age=300"})
        if rota.startswith("/artwork/models/"):
            import artwork_fastdl
            nome = rota.rsplit("/", 1)[-1]
            try:
                conteudo = artwork_fastdl.obter(nome)
            except Exception:
                return self.responder(502, {"erro": "artwork indisponivel"})
            if conteudo is None:
                return self.responder(404, {"erro": "modelo nao encontrado"})
            return self.responder(200, conteudo, "application/octet-stream",
                                  extras={"Cache-Control": "public, max-age=86400"})
        if rota == "/apk/update/latest.json":
            import apk_update
            return self.responder(200, apk_update.MANIFEST,
                                  extras={"Cache-Control": "public, max-age=300"})
        if rota == "/apk/chat/pagina":
            import apk_chat
            corpo = apk_chat.PAGINA.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if rota == "/apk/chat/mensagens":
            import apk_chat
            qs = parse_qs(urlparse(self.path).query)
            try:
                desde = int((qs.get("desde") or ["0"])[0])
            except Exception:
                desde = 0
            return self.responder(200, apk_chat.listar(desde))
        if rota == "/apk/servidores/pagina":
            import apk_servidores
            corpo = apk_servidores.pagina().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if rota == "/apk/servidores/admin":
            import apk_servidores
            qs = parse_qs(urlparse(self.path).query)
            nick = (qs.get("nick") or [""])[0]
            return self.responder(200, {"admin": apk_servidores.eh_admin(nick)})
        if rota == "/vagas/pagina":
            import vagas
            corpo = vagas.PAGINA.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if rota == "/vagas/lista":
            import vagas
            return self.responder(200, vagas.listar())
        if rota == "/apk/menu/pagina":
            corpo = MENU_PAGINA.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if rota == "/apk/erros/lista":
            import apk_erros
            qs = parse_qs(urlparse(self.path).query)
            try:
                desde = int((qs.get("desde") or ["0"])[0])
            except Exception:
                desde = 0
            return self.responder(200, apk_erros.listar(desde))
        if rota in ("/apk/lojas", "/apk/postos", "/lojas", "/postos"):
            import lojas_postos
            tipo = "posto" if rota.endswith("postos") else "loja"
            return self.responder(200, lojas_postos.listar(tipo), extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=60"})
        if rota == "/apk/diamantes":
            import diamantes
            qs = parse_qs(urlparse(self.path).query)
            try:
                dados = diamantes.saldo((qs.get("nick") or [""])[0],
                                        (qs.get("servidor") or ["brasilia"])[0])
            except ValueError as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota in ("/apk/economia", "/economia"):
            import economia
            qs = parse_qs(urlparse(self.path).query)
            try:
                dados = economia.resumo_publico(
                    nick=(qs.get("nick") or [None])[0],
                    servidor=(qs.get("servidor") or ["brasilia"])[0])
            except ValueError as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=60"})
        if rota in ("/apk/banco", "/apk/banker"):
            import banker
            qs = parse_qs(urlparse(self.path).query)
            status, corpo, eh_texto = banker.tratar_rota(
                "/apk/banker", {}, qs)
            if eh_texto:
                return self.responder(status, corpo.encode(),
                                      "text/plain; charset=utf-8")
            return self.responder(status, corpo, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota in ("/cartorio/validar", "/apk/cartorio"):
            import cartorio_justica
            qs = parse_qs(urlparse(self.path).query)
            if rota == "/cartorio/validar":
                return self.responder(200, {
                    "resultado": cartorio_justica.validar_documento(
                        (qs.get("codigo") or [""])[0]),
                    "ficticio": True}, extras={
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "no-store"})
            nick = (qs.get("nick") or [""])[0]
            return self.responder(
                200, cartorio_justica.documentacao(nick), extras={
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "no-store"})
        if rota == "/apk/tablet":
            import tablet, banker, diamantes, ia_juiza
            qs = parse_qs(urlparse(self.path).query)
            nick = (qs.get("nick") or [""])[0]
            servidor = (qs.get("servidor") or ["brasilia"])[0]
            def _seguro(fn):
                try:
                    return fn()
                except Exception:
                    return None
            noticias = []
            for mod_nome in ("bless_news", "jornal_bless"):
                try:
                    mod = __import__(mod_nome)
                    noticias += mod.feed_publico().get("noticias", []) \
                        if isinstance(mod.feed_publico(), dict) else []
                except Exception:
                    pass
            orgs = _seguro(lambda: [
                {"id": k, "nome": v} for k, v in
                __import__("discord_painel").ORGANIZACOES_LIDER.items()]) or []
            dados = tablet.montar(
                nick=nick, servidor=servidor,
                banker=_seguro(lambda: banker.extrato(nick, servidor))
                if nick else None,
                diamantes=_seguro(lambda: diamantes.saldo(nick, servidor))
                if nick else None,
                noticias=noticias, organizacoes=orgs,
                leis=_seguro(lambda: ia_juiza.leis()) or [],
                cartorio=_seguro(lambda: __import__(
                    "cartorio_justica").documentacao(nick)) if nick else None)
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota == "/apk/mecanica":
            import mecanica
            return self.responder(200, mecanica.catalogo(), extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        # Aliases /apk/grau/*: rotas que o APK v40 (build 189) chama.
        if rota in ("/apk/garagem", "/apk/grau/garagem",
                    "/apk/grau/ranking", "/apk/encontros",
                    "/apk/grau/encontros", "/apk/desafios-diarios",
                    "/apk/grau/desafios", "/apk/sala-privada"):
            import grau_bless
            qs = parse_qs(urlparse(self.path).query)
            q = lambda k, d=None: (qs.get(k) or [d])[0]
            try:
                if rota in ("/apk/garagem", "/apk/grau/garagem"):
                    dados = grau_bless.garagem_catalogo(q("nick"), q("veiculo"))
                elif rota == "/apk/grau/ranking":
                    dados = grau_bless.grau_ranking(q("periodo", "dia"),
                                                    q("limite", 20))
                elif rota in ("/apk/encontros", "/apk/grau/encontros"):
                    dados = grau_bless.encontros_listar(q("limite", 30))
                elif rota in ("/apk/desafios-diarios", "/apk/grau/desafios"):
                    dados = grau_bless.desafios_diarios(q("nick"))
                else:
                    dados = grau_bless.sala_info(q("codigo", ""))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})

        if (rota.startswith("/processo/") or rota == "/processo"
                or rota.startswith("/apk/processo/")
                or rota == "/apk/processo"):
            # Consulta publica do processo (sem dados sensiveis).
            # Alias /apk/processo/<numero>: rota que o APK consulta.
            import ia_juiza
            if rota.startswith("/apk/processo/"):
                numero = rota[len("/apk/processo/"):]
            elif rota.startswith("/processo/"):
                numero = rota[len("/processo/"):]
            else:
                numero = (parse_qs(urlparse(self.path).query).get("numero")
                          or [""])[0]
            dados = ia_juiza.consultar(numero, publico=True)
            if not dados:
                return self.responder(404, {"erro": "processo nao encontrado"})
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=30"})
        if rota in ("/gamemode/sentencas", "/staff/processos"):
            import ia_juiza
            qs = parse_qs(urlparse(self.path).query)
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""),
                (qs.get("token") or [""])[0])
            if not ok:
                return self.responder(codigo, {"erro": msg})
            if rota == "/staff/processos":
                return self.responder(200, {
                    **ia_juiza.processos_pendentes()})
            nick = (qs.get("nick") or [None])[0]
            fila = ia_juiza.sentencas_pendentes(nick)
            if (qs.get("formato") or [""])[0] == "texto":
                # Formato simples pro Pawn: id|nick|pena|multa|crime|processo
                linhas = ["|".join(str(x) for x in (
                    f["id"], f["nick"], f["pena_min"], f["multa"],
                    f["crime"].replace("|", " "), f["processo"]))
                    for f in fila]
                return self.responder(
                    200, ("\n".join(linhas) + "\n").encode(),
                    "text/plain; charset=utf-8")
            return self.responder(200, {"sentencas": fila})
        if rota in ("/gamemode/reversoes", "/gamemode/suporte-acoes"):
            # Filas do gamemode (token): reversoes de sentenca e acoes
            # seguras do suporte IA anti-bug.
            import ia_juiza
            qs = parse_qs(urlparse(self.path).query)
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""),
                (qs.get("token") or [""])[0])
            if not ok:
                return self.responder(codigo, {"erro": msg})
            nick = (qs.get("nick") or [None])[0]
            if rota == "/gamemode/reversoes":
                fila = ia_juiza.reversoes_pendentes(nick)
                chave = "reversoes"
            else:
                import suporte_ia
                fila = suporte_ia.acoes_pendentes(
                    nick, (qs.get("servidor") or [None])[0])
                chave = "acoes"
            if (qs.get("formato") or [""])[0] == "texto":
                linhas = ["|".join(str(x) for x in (
                    f["id"], f["nick"],
                    f.get("acao", "soltar_e_devolver_multa"),
                    f.get("multa_devolver", f.get("item", "")),
                    f.get("processo", f.get("protocolo", ""))))
                    for f in fila]
                return self.responder(
                    200, ("\n".join(linhas) + "\n").encode(),
                    "text/plain; charset=utf-8")
            return self.responder(200, {chave: fila})
        if rota.startswith("/apk/suporte-ajuda/"):
            import suporte_ia
            dados = suporte_ia.consultar(rota[len("/apk/suporte-ajuda/"):])
            if not dados:
                return self.responder(404, {"erro": "protocolo nao encontrado"})
            return self.responder(200, dados, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota in ("/", "/index.html", "/admin", "/monitor"):
            arq = STATIC / "index.html"
            return self.responder(200, arq.read_bytes(), "text/html",
                                  extras={"Cache-Control": "no-store"})
        if rota == "/api/admin/estado":
            import admin_contas
            try:
                estado = admin_contas.estado_setup()
            except Exception:
                estado = {"configurado": False,
                          "setup_disponivel": False}
            estado["login_legado_disponivel"] = bool(SENHA_HASH or DEMO)
            return self.responder(200, estado,
                                  extras={"Cache-Control": "no-store"})
        if rota == "/api/sessao":
            _, s = self.sessao(rotacionar_csrf=True)
            return self.responder(200, {
                "logado": bool(s),
                "usuario": s["usuario"] if s else None,
                "nome": s.get("nome") if s else None,
                "papel": s.get("papel") if s else None,
                "nick": s.get("nick") if s else None,
                "vinculado_site_jogo": bool(
                    s.get("vinculado_site_jogo")) if s else False,
                "servidores": s.get("servidores") if s else [],
                "permissoes": s.get("permissoes") if s else [],
                "senha_temporaria": bool(
                    s.get("senha_temporaria")) if s else False,
                "csrf": s.get("csrf") if s else None,
                "demo": DEMO},
                extras={"Cache-Control": "no-store"})
        token, s = self.sessao()
        if not s:
            return self.responder(401, {"erro": "faca login"})
        if rota == "/api/sistema/status":
            import persistencia
            return self.responder(
                200, persistencia.status(),
                extras={"Cache-Control": "no-store"})
        if rota == "/api/monitor-geral":
            if not self._pode(s, "monitor.ver"):
                return self.responder(403, {"erro": "sem permissao"})
            import monitor_geral
            return self.responder(
                200, monitor_geral.coletar(resumo()),
                extras={"Cache-Control": "no-store"})
        if rota == "/api/contas":
            if not self._pode(s, "contas.ver"):
                return self.responder(
                    403, {"erro": "sem permissao para ver contas"})
            import contas_jogador
            qs = parse_qs(urlparse(self.path).query)
            try:
                resultado = contas_jogador.admin_listar_contas(
                    status=(qs.get("status") or [""])[0],
                    busca=(qs.get("busca") or [""])[0],
                    ver_email=self._pode(s, "contas.gerenciar"))
            except contas_jogador.ErroConta as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            resultado["auditoria"] = \
                contas_jogador.admin_auditoria_contas(50)
            return self.responder(
                200, resultado, extras={"Cache-Control": "no-store"})
        if rota == "/api/contas/detalhe":
            if not self._pode(s, "contas.ver"):
                return self.responder(
                    403, {"erro": "sem permissao para ver contas"})
            import contas_jogador
            qs = parse_qs(urlparse(self.path).query)
            try:
                resultado = contas_jogador.admin_detalhe_conta(
                    (qs.get("id") or [""])[0],
                    ver_email=self._pode(s, "contas.gerenciar"))
            except contas_jogador.ErroConta as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            return self.responder(
                200, resultado, extras={"Cache-Control": "no-store"})
        if rota == "/api/admin/usuarios":
            if not (self._pode(s, "admin.gerenciar")
                    or self._pode(s, "admin.aprovar")):
                return self.responder(
                    403, {"erro": "somente a administracao alta "
                                 "gerencia administradores"})
            import admin_contas
            pedidos_discord = {"pedidos": [], "contagens": {}}
            try:
                import cadastro_discord
                pedidos_discord = \
                    cadastro_discord.listar_pedidos_painel()
            except Exception:
                pass
            return self.responder(200, {
                "usuarios": admin_contas.listar_usuarios(),
                "sessoes": admin_contas.listar_sessoes(),
                "pedidos": admin_contas.listar_pedidos(),
                "pedidos_discord": pedidos_discord,
                "auditoria": admin_contas.auditoria(50)},
                extras={"Cache-Control": "no-store"})
        if rota == "/api/cartorio/lista":
            if not self._pode(s, "contas.ver"):
                return self.responder(403, {"erro": "sem permissao"})
            import cartorio_justica
            return self.responder(
                200, cartorio_justica.lista_privada(),
                extras={"Cache-Control": "no-store"})
        if rota in ("/api/cartorio/puxar", "/api/cartorio/vinculados"):
            # Admin puxa documentos/ficha completa do player ou líder e
            # a lista de vinculados. Fundador é exceção (só ele mesmo).
            if not self._pode(s, "contas.ver"):
                return self.responder(403, {"erro": "sem permissao"})
            import documentos_admin
            qs = parse_qs(urlparse(self.path).query)
            quem = s.get("nome") or s.get("usuario") or s.get("papel")
            try:
                if rota == "/api/cartorio/puxar":
                    resultado = documentos_admin.puxar(
                        (qs.get("nick") or [""])[0], quem, s.get("papel"))
                else:
                    resultado = documentos_admin.lista_vinculados(
                        quem, s.get("papel"),
                        busca=(qs.get("busca") or [""])[0])
                    resultado["auditoria"] = documentos_admin.auditoria(30)
            except documentos_admin.ErroDocumentos as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            return self.responder(
                200, resultado, extras={"Cache-Control": "no-store"})
        if rota == "/api/cadastro-rg":
            if not self._pode(s, "contas.ver"):
                return self.responder(403, {"erro": "sem permissao"})
            import cadastro_rg
            qs = parse_qs(urlparse(self.path).query)
            return self.responder(
                200, cadastro_rg.listar(
                    estado=(qs.get("estado") or [""])[0] or None),
                extras={"Cache-Control": "no-store"})
        if rota == "/api/recrutamento/candidaturas":
            if not self._pode(s, "recrutamento.gerenciar"):
                return self.responder(403, {"erro": "sem permissao"})
            import recrutamento
            qs = parse_qs(urlparse(self.path).query)
            try:
                resultado = recrutamento.listar_candidaturas(
                    status=(qs.get("status") or [""])[0],
                    organizacao=(qs.get("organizacao") or [""])[0])
                codigo = (qs.get("codigo") or [""])[0]
                if codigo:
                    resultado["detalhe"] = \
                        recrutamento.historico_codigo(codigo)
            except recrutamento.ErroRecrutamento as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            return self.responder(
                200, resultado, extras={"Cache-Control": "no-store"})
        if rota == "/api/central-comandos":
            import central_comandos as _cc
            comandos = _cc.carregar()
            try:
                import aprovacoes as _apr
                pendentes = [_cc.aprovacao_publica(a)
                             for a in _apr.pendentes(limite=30)]
            except Exception:
                pendentes = []
            try:
                import bless_news as _bn
                noticias = _bn.status()
                noticias = {k: noticias.get(k) for k in
                            ("ativa", "configurada", "pendentes",
                             "ultima_publicacao", "ultimo_erro")}
                noticias["canais"] = len(_bn.status().get("canais") or [])
            except Exception:
                noticias = {"ativa": False, "configurada": False}
            apk = {}
            try:
                dados_apk = json.loads(
                    (BASE.parent / "update.json").read_text(
                        encoding="utf-8"))
                apk = {k: dados_apk.get(k) for k in
                       ("versionName", "versionCode", "versao", "app")
                       if dados_apk.get(k) is not None}
            except Exception:
                apk = {}
            info = samp_info()
            return self.responder(200, {
                "total": len(comandos),
                "categorias": _cc.categorias(comandos),
                "comandos": comandos,
                "acoes_seguras": _cc.ACOES_SEGURAS,
                "atalhos_ia": _cc.ATALHOS_IA,
                "aprovacoes_pendentes": pendentes,
                "sou_fundador": s.get("papel") == "fundador",
                "status": {
                    "cidade": {"online": bool(info.get("online")),
                               "players": info.get("players", 0),
                               "hostname": info.get("hostname", "")},
                    "discord": {"bot_configurado": bool(
                        os.environ.get("DISCORD_BOT_TOKEN"))},
                    "apk": apk,
                    "pix": {"configurado": bool(
                        os.environ.get("LOJA_PIX_CHAVE"))},
                    "noticias": noticias,
                }}, extras={"Cache-Control": "no-store"})
        if rota == "/api/resumo":
            return self.responder(200, resumo())
        if rota == "/api/recrutamento":
            if not self._pode(s, "recrutamento.gerenciar"):
                return self.responder(403, {"erro": "sem permissao"})
            import discord_painel
            return self.responder(200, {
                "organizacoes": discord_painel.recrutamento_status(),
                "bot_token_configurado": bool(discord_painel.BOT_TOKEN),
                "intervalo_min": discord_painel.RECRUTAMENTO_INTERVALO_SEG // 60})
        if rota == "/api/streamers":
            if dados.get("acao") == "pagar_comissao" and not self._pode(
                    s, "streamers.pagar"):
                return self.responder(
                    403, {"erro": "somente o fundador marca comissao "
                                 "como paga"})
            if not self._pode(s, "cidade.acoes"):
                return self.responder(403, {"erro": "sem permissao"})
            import discord_painel
            return self.responder(200, discord_painel.streamers_status())
        if rota == "/api/ponto":
            import bate_ponto
            qs = parse_qs(urlparse(self.path).query)
            periodo = (qs.get("periodo") or ["semana"])[0]
            if periodo not in ("dia", "semana", "mes"):
                periodo = "semana"
            org = (qs.get("organizacao") or [None])[0]
            return self.responder(200, bate_ponto.relatorio(
                periodo=periodo, org_id=org))
        if rota == "/api/auditoria":
            if not self._pode(s, "auditoria.ver"):
                return self.responder(403, {"erro": "sem permissao"})
            linhas = []
            arq = STATE / "auditoria.jsonl"
            if arq.exists():
                linhas = [json.loads(l) for l in arq.read_text(encoding="utf-8").splitlines()[-80:]]
            return self.responder(200, {"auditoria": list(reversed(linhas))})
        return self.responder(404, {"erro": "nao encontrado"})

    def do_POST(self):
        rota = urlparse(self.path).path
        if self._restauracao_bloqueia(rota):
            return self.responder(503, {
                "erro": "restaurando backup, tente em instantes",
                "restaurando": True}, extras={"Retry-After": "5"})
        if self._manutencao_bloqueia(rota):
            return self.responder(503, {
                "erro": "sistema em manutencao pelo fundador",
                "manutencao": True})
        if rota in ("/ia/responder", "/ia/ensinar"):
            import ia_bless
            if rota == "/ia/ensinar":
                papel, token, sessao = self._ia_papel()
                if papel != "paulo":
                    return self.responder(403, {
                        "erro": "somente o fundador ensina a IA"},
                        extras={"Cache-Control": "no-store"})
                if not self._csrf_ok(token, sessao):
                    return self.responder(403, {
                        "erro": "token CSRF invalido; recarregue a pagina"},
                        extras={"Cache-Control": "no-store"})
                dados = self.corpo_json()
                resultado = ia_bless.IABless().ensinar(
                    str(dados.get("pergunta", ""))[:500],
                    str(dados.get("resposta", ""))[:1000],
                    persona=dados.get("persona", "todas")
                    if dados.get("persona", "todas") in
                    ("todas", "patroa", "tila", "muse") else "todas",
                    aprovado_por="paulo")
                auditoria("ia_propria_ensinar",
                          "ok" if resultado.get("ok") else "recusado")
                self._ia_backup()
                return self.responder(
                    200 if resultado.get("ok") else 400, resultado,
                    extras={"Cache-Control": "no-store"})
            if self.headers.get("Origin") and \
                    not self._conta_origem_permitida():
                return self.responder(403, {"erro": "origem nao permitida"},
                                      extras=self._conta_cors())
            ip = self._conta_ip()
            agora = time.time()
            recentes = [x for x in tentativas.get("ia:" + ip, [])
                        if agora - x < 3600]
            if len(recentes) >= 30:
                return self.responder(429, {
                    "erro": "muitas perguntas; espere um pouco"},
                    extras=self._conta_cors())
            tentativas["ia:" + ip] = recentes + [agora]
            dados = self.corpo_json()
            mensagem = str(dados.get("mensagem", "")).strip()[:500]
            if not mensagem:
                return self.responder(400, {"erro": "manda a pergunta"},
                                      extras=self._conta_cors())
            persona = dados.get("persona", "auto")
            if persona not in ("auto", "patroa", "tila", "muse"):
                persona = "auto"
            papel, _token, _sessao = self._ia_papel()
            saida = ia_bless.IABless().responder(
                mensagem, persona=persona, papel=papel)
            auditoria("ia_propria_responder",
                      f"{saida['persona']} {saida.get('protocolo') or '-'}")
            if saida.get("protocolo"):
                self._ia_backup()
            return self.responder(200, saida, extras=self._conta_cors())
        if rota.startswith("/gamemode/api/"):
            import gamemode_upload
            acao = rota[len("/gamemode/api/"):]
            quem = self._gamemode_quem(
                fundador=(acao in ("autorizar", "distribuir",
                                   "rollback")),
                escrita=True)
            if not quem:
                codigo, msg = self._gm_erro
                return self.responder(codigo, {"erro": msg},
                                      extras={"Cache-Control": "no-store"})
            try:
                if acao == "upload":
                    tamanho = int(self.headers.get(
                        "Content-Length", 0) or 0)
                    if tamanho > gamemode_upload.MAX_BYTES:
                        return self.responder(413, {
                            "erro": "arquivo maior que "
                                    f"{gamemode_upload.MAX_BYTES // 1024 // 1024} MB"})
                    corpo = self.rfile.read(tamanho) if tamanho else b""
                    qs = parse_qs(urlparse(self.path).query)
                    item = gamemode_upload.salvar_upload(
                        (qs.get("cidade") or ["teste"])[0],
                        (qs.get("nome") or ["gamemode.pwn"])[0],
                        (qs.get("autor") or [quem])[0],
                        (qs.get("changelog") or [""])[0], corpo)
                    item.pop("arquivo", None)
                    auditoria("gamemode_upload",
                              f"{item.get('protocolo')} {quem} "
                              f"{item.get('estado')}")
                    self._gamemode_backup()
                    return self.responder(201, item, extras={
                        "Cache-Control": "no-store"})
                dados = self.corpo_json()
                if acao == "autorizar":
                    resultado = gamemode_upload.autorizar(
                        dados.get("protocolo", ""), quem,
                        bool(dados.get("aprovar")),
                        dados.get("motivo", ""))
                elif acao == "distribuir":
                    resultado = gamemode_upload.distribuir(
                        dados.get("protocolo", ""), quem)
                elif acao == "rollback":
                    resultado = gamemode_upload.rollback(
                        dados.get("cidade", "brasilia"), quem)
                else:
                    return self.responder(
                        404, {"erro": "rota de gamemode nao encontrada"})
                auditoria(f"gamemode_{acao}",
                          f"{resultado.get('protocolo')} {quem}")
                self._gamemode_backup()
                return self.responder(200, resultado, extras={
                    "Cache-Control": "no-store"})
            except (KeyError, ValueError) as exc:
                return self.responder(400, {"erro": str(exc)})
        if rota in ("/recrutamento/candidaturas",
                    "/conta/recrutamento/candidaturas"):
            # Publico (site): codigo sequencial BBR-REC-000001.
            # Nunca aceita discord_user_id do navegador (sem prova);
            # se logado na conta do site com Discord vinculado, usa o
            # vinculo verificado para avisar o candidato no privado.
            if self.headers.get("Origin") and \
                    not self._conta_origem_permitida():
                return self.responder(403, {"erro": "origem nao permitida"})
            ip = self._conta_ip()
            agora = time.time()
            recentes = [t for t in tentativas.get("rec:" + ip, [])
                        if agora - t < 3600]
            if len(recentes) >= 5:
                return self.responder(429, {
                    "erro": "muitas candidaturas; espere 1 hora"},
                    extras=self._conta_cors())
            dados = self.corpo_json()
            discord_user_id, discord_nick = "", ""
            try:
                import contas_jogador, cadastro_discord
                auth = contas_jogador.autenticar(self._conta_token(), "web")
                discord_user_id, discord_nick = \
                    cadastro_discord.discord_user_id_conta(auth["conta_id"])
            except Exception:
                pass
            import recrutamento
            try:
                candidatura = recrutamento.criar_candidatura(
                    dados.get("organizacao"), dados.get("nick"),
                    dados.get("respostas") or {},
                    discord_user_id=discord_user_id,
                    discord_nick=discord_nick or dados.get("discord_nick", ""))
            except recrutamento.ErroRecrutamento as exc:
                return self.responder(
                    exc.status, {"erro": exc.mensagem},
                    extras=self._conta_cors())
            tentativas["rec:" + ip] = recentes + [agora]
            auditoria("recrutamento_candidatura", candidatura["codigo"])
            try:
                import persistencia
                persistencia.agendar_backup("recrutamento")
            except Exception:
                pass
            return self.responder(201, {
                "ok": True, "codigo": candidatura["codigo"],
                "organizacao": candidatura["organizacao"],
                "nick": candidatura["nick"], "status": "pendente",
                "aviso_staff_enviado":
                    candidatura.get("aviso_staff_enviado", False),
                "aviso_candidato_enviado":
                    candidatura.get("aviso_candidato_enviado", False),
                "discord_vinculado": bool(discord_user_id)},
                extras=self._conta_cors())
        if rota == "/conta/rg/foto":
            # Foto do personagem: JSON {tipo:avatar} ou imagem crua
            # (image/*, ate 3 MB). EXIF removido no modulo; nunca
            # documento real. Sessao web + CSRF obrigatorios.
            import cadastro_rg, contas_jogador
            try:
                auth = contas_jogador.autenticar(
                    self._conta_token(), "web")
                contas_jogador.conferir_csrf(
                    auth, self.headers.get("X-CSRF", ""))
                st = self._rg_sincronizar(auth["conta_id"])
                tipo_ct = (self.headers.get("Content-Type") or "")
                if tipo_ct.startswith("image/"):
                    n = int(self.headers.get("Content-Length", 0))
                    if n <= 0 or n > 3 * 1024 * 1024:
                        return self._conta_responder(400, {
                            "erro": "foto ate 3 MB"})
                    resultado = cadastro_rg.registrar_foto(
                        st["nick"], tipo="enviada",
                        imagem_bytes=self.rfile.read(n))
                else:
                    dados_foto = self.corpo_json()
                    resultado = cadastro_rg.registrar_foto(
                        st["nick"],
                        tipo=dados_foto.get("tipo") or "avatar")
                auditoria("cadastro_rg_foto",
                          f"{st['nick']} {resultado['protocolo']}")
                try:
                    import persistencia
                    persistencia.agendar_backup("cadastro_rg")
                except Exception:
                    pass
                return self._conta_responder(200, resultado)
            except contas_jogador.ErroConta as exc:
                return self._conta_erro(exc)
            except cadastro_rg.ErroCadastro as exc:
                return self._conta_responder(400, {"erro": str(exc)})
        if rota.startswith("/conta/") or rota in (
                "/staff/conta/recuperacao/codigo", "/staff/conta/papel"):
            import contas_jogador
            dados = self.corpo_json()
            try:
                if rota in ("/staff/conta/recuperacao/codigo",
                            "/staff/conta/papel"):
                    import ia_juiza
                    ok, codigo, msg = ia_juiza.autorizar(
                        self.headers.get("Authorization", ""),
                        self.headers.get("X-Bless-Token", ""),
                        dados.get("token", ""))
                    if not ok:
                        return self.responder(codigo, {"erro": msg})
                    if rota == "/staff/conta/papel":
                        resultado = contas_jogador.staff_trocar_papel(
                            dados.get("identificador") or dados.get("nick")
                            or dados.get("email"), dados.get("papel"))
                        auditoria("conta_papel_staff",
                                  f"{resultado['conta_id']} "
                                  f"{resultado['papel']}")
                    else:
                        resultado = contas_jogador.staff_gerar_codigo_reset(
                            dados.get("identificador") or dados.get("nick")
                            or dados.get("email"))
                        auditoria("conta_reset_staff", resultado["conta_id"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/cadastro":
                    codigo_discord = str(
                        dados.get("codigo_discord") or "").strip()
                    if codigo_discord:
                        # Confere antes de criar: nick/email iguais ao
                        # formulario do Discord, codigo unico e valido.
                        import cadastro_discord
                        cadastro_discord.conferir_codigo(
                            codigo_discord, dados.get("nick"),
                            dados.get("email"))
                    resultado = contas_jogador.registrar(
                        dados.get("nick"), dados.get("email"),
                        dados.get("senha"), dados.get("servidor", "brasilia"),
                        self._conta_ip())
                    conta_id = resultado["perfil"]["conta"]["id"]
                    auditoria("conta_cadastro", conta_id)
                    if codigo_discord:
                        # Vincula Discord<->site e, se for administracao
                        # aprovada/pre-aprovada, seta o cargo automatico
                        # (papel no site + nivel do jogo na fila). A
                        # senha ja ficou guardada so como hash PBKDF2.
                        import cadastro_discord
                        vinculo = cadastro_discord.vincular_codigo(
                            conta_id, codigo_discord, dados.get("nick"),
                            dados.get("email"))
                        resultado["vinculo_discord"] = vinculo
                        resultado["perfil"] = contas_jogador.perfil(
                            conta_id)
                        setagem = (vinculo or {}).get(
                            "setagem_automatica")
                        if setagem:
                            auditoria(
                                "admin_setagem_automatica",
                                f"{conta_id} {setagem['protocolo']} "
                                f"papel={setagem['papel_site']} "
                                f"nivel_jogo={setagem['nivel_jogo']}")
                    return self._conta_responder(201, resultado)
                if rota == "/conta/login":
                    resultado = contas_jogador.login(
                        dados.get("identificador") or dados.get("email")
                        or dados.get("nick"), dados.get("senha"),
                        self._conta_ip())
                    auditoria("conta_login",
                              resultado["perfil"]["conta"]["id"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/apk/parear":
                    resultado = contas_jogador.parear_apk(
                        dados.get("codigo"), dados.get("dispositivo", ""),
                        self._conta_ip(), dados.get("aparelho_id", ""))
                    auditoria("conta_apk_pareado",
                              resultado["perfil"]["conta_id"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/apk/conexao/iniciar":
                    resultado = contas_jogador.conexao_apk_iniciar(
                        dados.get("servidor", "brasilia"),
                        dados.get("dispositivo", ""), self._conta_ip(),
                        dados.get("aparelho_id", ""))
                    auditoria("conta_conexao_apk_iniciada",
                              resultado["servidor"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/apk/conexao/status":
                    resultado = contas_jogador.conexao_apk_status(
                        dados.get("device_code"), self._conta_ip())
                    if resultado.get("token"):
                        auditoria("conta_conexao_apk_entregue",
                                  resultado["perfil"]["conta_id"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/apk/site-login":
                    resultado = contas_jogador.apk_gerar_site_login(
                        self._conta_token())
                    auditoria("conta_site_login_gerado", "apk")
                    return self._conta_responder(200, resultado)
                if rota == "/conta/site/entrar-token":
                    resultado = contas_jogador.entrar_com_token_site(
                        dados.get("token"), self._conta_ip())
                    auditoria("conta_site_login_automatico",
                              resultado["perfil"]["conta"]["id"])
                    return self._conta_responder(200, resultado)
                if rota == "/conta/recuperar/codigo":
                    resultado = contas_jogador.recuperar_com_codigo(
                        dados.get("email"), dados.get("codigo_recuperacao")
                        or dados.get("codigo"), dados.get("nova_senha"),
                        self._conta_ip())
                    auditoria("conta_recuperada", "codigo")
                    return self._conta_responder(
                        200, resultado, limpar_cookie=True)
                if rota == "/conta/recuperar/solicitar":
                    resultado = contas_jogador.solicitar_recuperacao(
                        dados.get("identificador") or dados.get("email")
                        or dados.get("nick"), self._conta_ip())
                    auditoria("conta_recuperacao_solicitada", "generico")
                    return self._conta_responder(200, resultado)
                if rota in ("/conta/apk/renovar",
                            "/conta/apk/desconectar"):
                    if rota.endswith("/renovar"):
                        resultado = contas_jogador.renovar_apk(
                            self._conta_token())
                    else:
                        resultado = contas_jogador.desconectar_apk(
                            self._conta_token())
                    auditoria("conta_apk_sessao", rota)
                    return self._conta_responder(200, resultado)

                # Daqui em diante: sessao web + CSRF obrigatorio.
                token = self._conta_token()
                auth = contas_jogador.autenticar(token, "web")
                contas_jogador.conferir_csrf(
                    auth, self.headers.get("X-CSRF", ""))
                if rota == "/conta/logout":
                    resultado = contas_jogador.logout(token)
                    return self._conta_responder(
                        200, resultado, limpar_cookie=True)
                if rota == "/conta/perfil/servidor":
                    resultado = contas_jogador.adicionar_servidor(
                        auth["conta_id"], dados.get("servidor"),
                        dados.get("nick"))
                elif rota == "/conta/senha":
                    resultado = contas_jogador.trocar_senha(
                        auth["conta_id"], dados.get("senha_atual"),
                        dados.get("nova_senha"), token)
                elif rota == "/conta/apk/codigo":
                    resultado = contas_jogador.gerar_codigo_apk(
                        auth["conta_id"], dados.get("servidor", "brasilia"))
                elif rota == "/conta/recuperacao/codigos":
                    resultado = contas_jogador.regenerar_codigos_recuperacao(
                        auth["conta_id"])
                elif rota == "/conta/apk/conexao/consultar":
                    resultado = contas_jogador.conexao_apk_consultar(
                        auth["conta_id"], dados.get("codigo_usuario"))
                elif rota == "/conta/apk/conexao/aprovar":
                    resultado = contas_jogador.conexao_apk_aprovar(
                        auth["conta_id"], dados.get("codigo_usuario"))
                elif rota == "/conta/aparelhos/listar":
                    resultado = contas_jogador.dispositivos_listar(
                        auth["conta_id"])
                elif rota == "/conta/aparelhos/liberar":
                    resultado = contas_jogador.dispositivo_liberar(
                        auth["conta_id"], dados.get("id"))
                    auditoria("conta_aparelho_liberado", auth["conta_id"])
                elif rota == "/conta/aparelhos/revogar":
                    resultado = contas_jogador.dispositivo_revogar(
                        auth["conta_id"], dados.get("id"))
                    auditoria("conta_aparelho_revogado", auth["conta_id"])
                elif rota == "/conta/apk/conexao/negar":
                    resultado = contas_jogador.conexao_apk_negar(
                        auth["conta_id"], dados.get("codigo_usuario"))
                elif rota == "/conta/forum/topicos":
                    resultado = contas_jogador.forum_criar_topico(
                        auth["conta_id"], dados.get("categoria"),
                        dados.get("titulo"), dados.get("texto"),
                        self._conta_ip())
                elif rota == "/conta/forum/respostas":
                    resultado = contas_jogador.forum_criar_resposta(
                        auth["conta_id"],
                        dados.get("topico_id") or dados.get("id"),
                        dados.get("texto"), self._conta_ip())
                elif rota == "/conta/forum/editar":
                    resultado = contas_jogador.forum_editar(
                        auth["conta_id"], dados.get("tipo"),
                        dados.get("id"), dados.get("titulo"),
                        dados.get("texto"))
                elif rota == "/conta/forum/apagar":
                    resultado = contas_jogador.forum_apagar(
                        auth["conta_id"], dados.get("tipo"),
                        dados.get("id"))
                elif rota == "/conta/forum/moderar":
                    resultado = contas_jogador.forum_moderar(
                        auth["conta_id"],
                        dados.get("topico_id") or dados.get("id"),
                        dados.get("acao"))
                elif rota == "/conta/perfil/forum":
                    resultado = contas_jogador.atualizar_perfil_forum(
                        auth["conta_id"], dados.get("bio", ""),
                        dados.get("assinatura", ""),
                        dados.get("organizacao", ""),
                        dados.get("discord", ""),
                        dados.get("cor") or dados.get("cor_avatar", ""))
                else:
                    return self._conta_responder(
                        404, {"erro": "rota de conta nao encontrada"})
                auditoria("conta_acao", f"{auth['conta_id']} {rota}")
                return self._conta_responder(
                    200, resultado, cookie_token=token)
            except contas_jogador.ErroConta as exc:
                return self._conta_erro(exc)
        if rota in ("/ia/mcp", "/ia/v1/cidade/acao"):
            import ia_hub
            dados_hub = self.corpo_json()
            escopo = "write" if rota.endswith("/cidade/acao") else "read"
            ok, codigo, msg = ia_hub.autorizar(
                self.headers.get("Authorization", ""), escopo,
                self.client_address[0])
            if not ok:
                return self.responder(codigo, {"erro": msg})
            pode_escrever = "write" in ia_hub.escopos()
            try:
                if rota == "/ia/mcp":
                    # tools/call cidade_acao tambem exige write.
                    params = dados_hub.get("params") or {}
                    if params.get("name") == "cidade_acao" and not pode_escrever:
                        return self.responder(403, {"erro": "escopo write nao liberado"})
                    resultado = ia_hub.tratar_mcp(
                        dados_hub, contexto_ia_hub(), pode_escrever)
                    auditoria("ia_hub_mcp", str(dados_hub.get("method", ""))[:80])
                    if resultado is None:
                        return self.responder(202, {"ok": True})
                    return self.responder(200, resultado)
                resultado = ia_hub.chamar_ferramenta(
                    "cidade_acao", dados_hub, contexto_ia_hub(), pode_escrever)
                auditoria("ia_hub_acao_cidade", str(dados_hub.get("acao", ""))[:80])
                return self.responder(200, resultado)
            except PermissionError as exc:
                return self.responder(403, {"erro": str(exc)})
            except ValueError as exc:
                return self.responder(400, {"erro": str(exc)})
            except Exception as exc:
                auditoria("ia_hub_erro", type(exc).__name__)
                return self.responder(502, {"erro": "falha no hub da IA"})

        if rota in ("/gamemode/lojas/venda", "/gamemode/postos/abastecer",
                    "/gamemode/postos/entrega-abrir",
                    "/gamemode/postos/entrega-concluir",
                    "/staff/lojas/dono", "/staff/lojas/preco",
                    "/staff/lojas/sacar-caixa"):
            import lojas_postos, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/venda"):
                    resultado = lojas_postos.vender(
                        dados.get("negocio"), dados.get("comprador"),
                        dados.get("item"), dados.get("quantidade", 1),
                        dados.get("chave"))
                elif rota.endswith("/abastecer"):
                    resultado = lojas_postos.abastecer(
                        dados.get("posto") or dados.get("negocio"),
                        dados.get("comprador"), dados.get("litros"),
                        dados.get("chave"))
                elif rota.endswith("/entrega-abrir"):
                    resultado = lojas_postos.entrega_abrir(
                        dados.get("posto") or dados.get("negocio"))
                elif rota.endswith("/entrega-concluir"):
                    resultado = lojas_postos.entrega_concluir(
                        dados.get("protocolo"), dados.get("caminhoneiro"))
                elif rota.endswith("/dono"):
                    resultado = lojas_postos.definir_dono(
                        dados.get("negocio"), dados.get("dono"))
                elif rota.endswith("/preco"):
                    resultado = lojas_postos.definir_preco(
                        dados.get("negocio"), dados.get("item"),
                        dados.get("preco"), dados.get("promocao_pct"),
                        dados.get("quantidade"))
                else:
                    resultado = lojas_postos.sacar_caixa(
                        dados.get("negocio"), dados.get("dono"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("lojas_postos", rota)
            return self.responder(200, resultado)
        if rota in ("/gamemode/banker/saldo", "/gamemode/banker/extrato",
                    "/gamemode/banker/operacao",
                    "/gamemode/banker/pendentes",
                    "/gamemode/banker/confirmar",
                    "/staff/banker/ajuste", "/staff/banker/conta",
                    "/staff/tickets/avaliacoes"):
            import banker
            dados = self.corpo_json()
            ok, codigo, msg = banker.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            if rota == "/staff/tickets/avaliacoes":
                import discord_painel
                return self.responder(
                    200, {"avaliacoes": discord_painel.avaliacoes_staff()})
            status, corpo, eh_texto = banker.tratar_rota(rota, dados)
            auditoria("banker", rota)
            if eh_texto:
                return self.responder(status, corpo.encode(),
                                      "text/plain; charset=utf-8")
            return self.responder(status, corpo)
        if rota in ("/staff/jornal/materia", "/staff/jornal/pendentes",
                    "/staff/jornal/aprovar", "/staff/jornal/publicar",
                    "/staff/jornal/recusar"):
            # Jornal Bless News: materia nova SO com fonte real e
            # aprovacao staff; publicar sem aprovar e recusado.
            import jornal_materias, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/materia"):
                    resultado = jornal_materias.criar_rascunho(
                        dados.get("manchete"), dados.get("texto"),
                        dados.get("categoria"), dados.get("fonte_tipo"),
                        dados.get("fonte_ref"),
                        subtitulo=dados.get("subtitulo", ""),
                        foto_url=dados.get("foto_url", ""),
                        legenda_foto=dados.get("legenda_foto", ""),
                        criado_por=dados.get("criado_por", "redacao"))
                    resultado["staff_avisada"] = \
                        jornal_materias.avisar_staff(resultado)
                elif rota.endswith("/pendentes"):
                    resultado = {"pendentes": jornal_materias.pendentes(),
                                 "status": jornal_materias.status()}
                elif rota.endswith("/aprovar"):
                    resultado = jornal_materias.aprovar(
                        dados.get("id") or dados.get("protocolo"),
                        dados.get("aprovado_por", "staff"))
                    if dados.get("publicar"):
                        resultado = jornal_materias.publicar(resultado["id"])
                elif rota.endswith("/publicar"):
                    resultado = jornal_materias.publicar(
                        dados.get("id") or dados.get("protocolo"))
                else:
                    resultado = jornal_materias.recusar(
                        dados.get("id") or dados.get("protocolo"),
                        dados.get("motivo", ""))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("jornal_materias", rota)
            return self.responder(200, resultado)
        if rota == "/apk/diamantes/pedido":
            import diamantes
            dados = self.corpo_json()
            try:
                resultado = diamantes.pedido(dados.get("nick"),
                    dados.get("item"), dados.get("servidor", "brasilia"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("diamantes_pedido", resultado["protocolo"])
            return self.responder(200, resultado)
        if rota in ("/staff/diamantes/creditar",
                    "/staff/diamantes/entregue",
                    "/gamemode/diamantes/pedidos"):
            import diamantes, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/creditar"):
                    resultado = diamantes.creditar(dados.get("nick"),
                        dados.get("quantidade"), dados.get("servidor", "brasilia"),
                        dados.get("motivo", "credito staff"))
                elif rota.endswith("/entregue"):
                    resultado = {"ok": diamantes.marcar_entregue(
                        dados.get("protocolo"))}
                else:
                    resultado = {"pedidos": diamantes.pedidos_pendentes()}
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, resultado)
        if rota in ("/staff/economia/movimento",
                    "/gamemode/economia/movimento",
                    "/gamemode/economia/lote",
                    "/staff/economia/metas",
                    "/staff/economia/relatorio"):
            import economia, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/lote"):
                    resultado = economia.registrar_lote(
                        dados.get("movimentos"))
                elif rota.endswith("/metas"):
                    resultado = economia.definir_metas(dados.get("metas"))
                elif rota.endswith("/relatorio"):
                    resultado = economia.relatorio(
                        servidor=dados.get("servidor"),
                        ultimos=dados.get("ultimos", 20))
                else:
                    resultado = economia.registrar(
                        dados.get("categoria"), dados.get("valor"),
                        nick=dados.get("nick"),
                        servidor=dados.get("servidor", "brasilia"),
                        motivo=dados.get("motivo", ""),
                        referencia=dados.get("referencia", ""),
                        origem=("gamemode" if rota.startswith("/gamemode")
                                else "staff"),
                        chave=dados.get("chave"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("economia", rota)
            return self.responder(200, resultado)

        # Aliases POST /apk/grau/* do APK v40: garagem/escolher,
        # encontros/interesse, desafios/progresso, sala/criar|entrar.
        if rota in ("/apk/garagem", "/apk/garagem/pedido",
                    "/apk/grau/garagem/escolher",
                    "/apk/grau/pontos", "/apk/encontros",
                    "/apk/encontros/entrar",
                    "/apk/grau/encontros/interesse",
                    "/apk/desafios-diarios/resgatar",
                    "/apk/grau/desafios/progresso",
                    "/apk/sala-privada", "/apk/sala-privada/criar",
                    "/apk/sala-privada/entrar",
                    "/apk/grau/sala/criar", "/apk/grau/sala/entrar"):
            import grau_bless
            dados = self.corpo_json()
            try:
                if rota == "/apk/grau/garagem/escolher":
                    resultado = grau_bless.garagem_escolher(
                        dados.get("nick"), dados.get("veiculo", ""))
                elif rota.startswith("/apk/garagem"):
                    resultado = grau_bless.garagem_pedido(
                        dados.get("nick"), dados.get("veiculo", ""),
                        dados.get("itens"))
                elif rota == "/apk/grau/pontos":
                    resultado = grau_bless.grau_registrar_pontos(
                        dados.get("nick"), dados.get("pontos"),
                        dados.get("duracao_seg"), dados.get("angulo"),
                        dados.get("velocidade"), dados.get("chave"))
                elif rota == "/apk/encontros":
                    resultado = grau_bless.encontro_criar(
                        dados.get("nick"), dados.get("titulo"),
                        dados.get("local", ""), dados.get("descricao", ""),
                        dados.get("foto_url", ""), dados.get("quando"))
                elif rota == "/apk/encontros/entrar":
                    resultado = grau_bless.encontro_entrar(
                        dados.get("nick"), dados.get("codigo"))
                elif rota == "/apk/grau/encontros/interesse":
                    resultado = grau_bless.encontro_interesse(
                        dados.get("nick"),
                        dados.get("encontro") or dados.get("codigo")
                        or dados.get("titulo", ""))
                elif rota == "/apk/desafios-diarios/resgatar":
                    resultado = grau_bless.desafio_resgatar(
                        dados.get("nick"), dados.get("desafio"))
                elif rota == "/apk/grau/desafios/progresso":
                    resultado = grau_bless.desafio_progresso_apk(
                        dados.get("nick"), dados.get("desafio", ""))
                elif rota in ("/apk/sala-privada/entrar",
                              "/apk/grau/sala/entrar"):
                    resultado = grau_bless.sala_entrar(
                        dados.get("nick"), dados.get("codigo"))
                else:
                    resultado = grau_bless.sala_criar(
                        dados.get("nick"), dados.get("nome", ""),
                        dados.get("capacidade", 10),
                        dados.get("expira_min"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("grau_bless", rota)
            return self.responder(200, resultado, extras={
                "Access-Control-Allow-Origin": "*"})
        if rota in ("/gamemode/grau/fila", "/staff/grau/recompensa/entregue",
                    "/staff/garagem/aplicado"):
            import grau_bless, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/fila"):
                    resultado = {"garagem": grau_bless.garagem_fila(),
                                 "recompensas": grau_bless.recompensas_fila()}
                elif rota.endswith("/entregue"):
                    resultado = {"ok": grau_bless.recompensa_marcar_entregue(
                        dados.get("protocolo"))}
                else:
                    resultado = {"ok": grau_bless.garagem_marcar_aplicado(
                        dados.get("protocolo"))}
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, resultado)
        if rota == "/apk/mecanica/pedido":
            import mecanica
            dados = self.corpo_json()
            try:
                resultado = mecanica.pedido(dados.get("nick"),
                    dados.get("servico"), dados.get("veiculo", ""),
                    dados.get("local", ""), dados.get("oficina",
                    "Oficina Central Bless"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("mecanica_pedido", resultado["protocolo"])
            return self.responder(200, resultado)
        if rota in ("/staff/mecanica/atualizar", "/staff/mecanica/estoque",
                    "/staff/mecanica/dono", "/gamemode/mecanica/fila"):
            import mecanica, ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota.endswith("/atualizar"):
                    resultado = mecanica.atualizar(dados.get("protocolo"),
                        dados.get("status"), dados.get("mecanico", ""),
                        dados.get("patente", 1))
                elif rota.endswith("/estoque"):
                    resultado = {"estoque": mecanica.repor_estoque(
                        dados.get("peca"), dados.get("quantidade"))}
                elif rota.endswith("/dono"):
                    resultado = {"oficinas": mecanica.definir_dono(
                        dados.get("oficina"), dados.get("dono"))}
                else:
                    resultado = {"pedidos": mecanica.fila(dados.get("status"))}
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(200, resultado)
        if rota in ("/staff/processo/veredito",
                    "/gamemode/sentencas/aplicada"):
            import ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""),
                dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota == "/gamemode/sentencas/aplicada":
                    ident = dados.get("id") or dados.get("processo") or ""
                    if not ia_juiza.marcar_aplicada(ident):
                        return self.responder(404, {
                            "erro": "sentenca pendente nao encontrada"})
                    return self.responder(200, {"ok": True,
                                                "aplicada": str(ident)})
                resultado = ia_juiza.registrar_veredito(
                    dados.get("processo"), dados.get("decisao"),
                    dados.get("crime", ""), dados.get("pena_min", 0),
                    dados.get("multa", 0), dados.get("juiz", "staff"))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("ia_juiza_veredito",
                      f"{resultado['processo']} {resultado['veredito']}")
            return self.responder(200, resultado)
        if rota in ("/gamemode/evento-crime",
                    "/staff/processo/reverter",
                    "/staff/processo/apelo/decisao",
                    "/gamemode/reversoes/aplicada",
                    "/gamemode/suporte-acoes",
                    "/gamemode/suporte-acoes/aplicada"):
            # IA juiza reforçada + suporte anti-bug: tudo com token
            # compartilhado (nunca no APK). Evento do gamemode e a
            # unica fonte alem da prova autorizada do APK.
            import ia_juiza
            dados = self.corpo_json()
            ok, codigo, msg = ia_juiza.autorizar(
                self.headers.get("Authorization", ""),
                self.headers.get("X-Bless-Token", ""),
                dados.get("token", ""))
            if not ok:
                return self.responder(codigo, {"erro": msg})
            try:
                if rota == "/gamemode/evento-crime":
                    resultado = ia_juiza.abrir_processo_evento(dados)
                    auditoria("ia_juiza_evento_crime",
                              f"{resultado['processo']} "
                              f"{resultado['status']}")
                    return self.responder(200, resultado)
                if rota == "/staff/processo/reverter":
                    resultado = ia_juiza.reverter_sentenca(
                        dados.get("processo"),
                        dados.get("staff") or dados.get("juiz", "staff"),
                        dados.get("motivo", ""))
                    auditoria("ia_juiza_reversao", resultado["processo"])
                    return self.responder(200, resultado)
                if rota == "/staff/processo/apelo/decisao":
                    resultado = ia_juiza.decidir_apelo(
                        dados.get("processo"), dados.get("decisao"),
                        dados.get("staff") or dados.get("juiz", "staff"),
                        dados.get("motivo", ""))
                    auditoria("ia_juiza_apelo_decisao",
                              f"{resultado['processo']} "
                              f"{resultado.get('apelo_status')}")
                    return self.responder(200, resultado)
                if rota == "/gamemode/reversoes/aplicada":
                    ident = dados.get("id") or dados.get("processo") or ""
                    if not ia_juiza.marcar_reversao_aplicada(ident):
                        return self.responder(404, {
                            "erro": "reversao pendente nao encontrada"})
                    return self.responder(200, {"ok": True,
                                                "revertida": str(ident)})
                import suporte_ia
                if rota == "/gamemode/suporte-acoes":
                    # Buscar via POST (Pawn a_http sem header de query).
                    return self.responder(200, {"acoes":
                        suporte_ia.acoes_pendentes(
                            dados.get("nick"), dados.get("servidor"))})
                ident = dados.get("id") or dados.get("protocolo") or ""
                if not suporte_ia.marcar_aplicada(
                        ident, dados.get("resultado", ""),
                        sucesso=dados.get("sucesso", True) is not False):
                    return self.responder(404, {
                        "erro": "acao de suporte pendente nao encontrada"})
                return self.responder(200, {"ok": True,
                                            "aplicada": str(ident)})
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
        if rota in ("/apk/processo/apelo", "/processo/apelo"):
            # Defesa/apelo do acusado (publico; so o nick acusado,
            # um por processo; continua no ticket do Discord).
            import ia_juiza
            dados = self.corpo_json()
            try:
                resultado = ia_juiza.registrar_apelo(
                    dados.get("processo"), dados.get("nick"),
                    dados.get("defesa"), dados.get("ticket", ""))
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)},
                                      extras={"Access-Control-Allow-Origin": "*"})
            return self.responder(200, resultado, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota == "/apk/suporte-ajuda":
            # Suporte IA anti-bug (publico, com cooldown nick/IP).
            import suporte_ia
            dados = self.corpo_json()
            xff = self.headers.get("X-Forwarded-For", "")
            ip = (xff.rsplit(",", 1)[-1].strip() if xff.strip()
                  else self.client_address[0])
            try:
                resultado = suporte_ia.criar_ajuda(dados, ip)
            except suporte_ia.Cooldown as exc:
                return self.responder(429, {
                    "erro": "cooldown anti-abuso: aguarde antes de "
                            "pedir ajuda de novo",
                    "retry_after_seg": exc.retry_after},
                    extras={"Access-Control-Allow-Origin": "*",
                            "Retry-After": str(exc.retry_after)})
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)},
                                      extras={"Access-Control-Allow-Origin": "*"})
            return self.responder(200, resultado, extras={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store"})
        if rota == "/stone/webhook":
            # Autenticacao opcional configurada no dashboard Stone/Pagar.me.
            usuario = os.environ.get("STONE_WEBHOOK_USER", "")
            senha = os.environ.get("STONE_WEBHOOK_PASSWORD", "")
            if usuario or senha:
                esperado = "Basic " + base64.b64encode(
                    f"{usuario}:{senha}".encode()).decode()
                if not hmac.compare_digest(
                        self.headers.get("Authorization", ""), esperado):
                    return self.responder(401, {"erro": "webhook nao autorizado"})
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 262144:
                return self.responder(400, {"erro": "corpo invalido"})
            try:
                payload = json.loads(self.rfile.read(n))
                import discord_painel
                resultado = discord_painel.tratar_webhook_stone(payload)
            except Exception as exc:
                print(f"[stone] webhook erro {type(exc).__name__}", flush=True)
                return self.responder(502, {"erro": "falha ao processar webhook"})
            print(f"[stone] webhook {payload.get('type', '?')} "
                  f"{resultado.get('status', resultado.get('ignorado', ''))}",
                  flush=True)
            return self.responder(200, resultado)
        if rota == "/apk/erro":
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 32768:
                return self.responder(400, {"erro": "corpo invalido"})
            try:
                dados_erro = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self.responder(400, {"erro": "json invalido"})
            import apk_erros
            codigo, resp = apk_erros.tratar(
                dados_erro, self.client_address[0])
            return self.responder(codigo, resp)
        if rota in ("/apk/chat", "/apk/chat/responder"):
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 8192:
                return self.responder(400, {"erro": "corpo invalido"})
            try:
                dados_chat = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self.responder(400, {"erro": "json invalido"})
            import apk_chat
            if rota == "/apk/chat":
                codigo, resp = apk_chat.enviar(dados_chat)
            else:
                codigo, resp = apk_chat.responder_staff(
                    dados_chat, self.headers.get("X-Chat-Token", ""))
            return self.responder(codigo, resp)
        if rota in ("/vagas/candidatar", "/vagas/criar"):
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 16384:
                return self.responder(400, {"erro": "corpo invalido"})
            try:
                dados_vaga = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self.responder(400, {"erro": "json invalido"})
            import vagas
            if rota == "/vagas/candidatar":
                codigo, resp = vagas.candidatar(dados_vaga)
            else:
                codigo, resp = vagas.criar(
                    dados_vaga, self.headers.get("X-Chat-Token", ""))
            return self.responder(codigo, resp)
        if rota == "/apk/prova":
            # Prova de clipe do APK (multipart, video ate 25 MB).
            import apk_provas
            try:
                n = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                n = 0
            if n <= 0:
                return self.responder(400, {"erro": "corpo invalido"})
            if n > apk_provas.MAX_CORPO:
                self.close_connection = True
                return self.responder(413, {"erro": apk_provas.MSG_GRANDE})
            corpo = self.rfile.read(n)
            # Atras do proxy do Render, client_address e o proxy; o
            # ultimo IP do X-Forwarded-For e o que o proxy acrescentou.
            xff = self.headers.get("X-Forwarded-For", "")
            ip = (xff.rsplit(",", 1)[-1].strip() if xff.strip()
                  else self.client_address[0])
            codigo, resp = apk_provas.tratar(
                corpo, self.headers.get("Content-Type", ""), ip)
            return self.responder(codigo, resp)
        if rota == "/apk/log":
            # Log de erro/crash do APK (multipart, log ate 16 KB +
            # print opcional png/jpg ate 5 MB; protocolo BBR-LOG).
            import apk_log
            try:
                n = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                n = 0
            if n <= 0:
                return self.responder(400, {"erro": "corpo invalido"})
            if n > apk_log.MAX_CORPO:
                self.close_connection = True
                return self.responder(413, {"erro": apk_log.MSG_GRANDE})
            corpo = self.rfile.read(n)
            # Atras do proxy do Render, client_address e o proxy; o
            # ultimo IP do X-Forwarded-For e o que o proxy acrescentou.
            xff = self.headers.get("X-Forwarded-For", "")
            ip = (xff.rsplit(",", 1)[-1].strip() if xff.strip()
                  else self.client_address[0])
            codigo, resp = apk_log.tratar(
                corpo, self.headers.get("Content-Type", ""), ip)
            return self.responder(codigo, resp)
        if rota == "/discord/interactions":
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 65536:
                return self.responder(400, {"erro": "corpo invalido"})
            body = self.rfile.read(n)
            try:
                import discord_painel
            except Exception:
                return self.responder(503, {"erro": "backend Discord indisponivel"})
            inicio = time.time()
            if not discord_painel.PUBLIC_KEY_HEX or not discord_painel.verify_signature(
                    discord_painel.PUBLIC_KEY_HEX,
                    self.headers.get("X-Signature-Ed25519", ""),
                    self.headers.get("X-Signature-Timestamp", ""), body):
                print("[discord] assinatura recusada", flush=True)
                return self.responder(401, {"erro": "assinatura invalida"})
            try:
                interacao = json.loads(body)
            except Exception:
                return self.responder(400, {"erro": "json invalido"})
            nome = (interacao.get("data") or {}).get("name", "")
            custom_id = str((interacao.get("data") or {}).get(
                "custom_id", ""))
            # Botoes bbr_ (Create ticket etc.) fazem chamadas REST ao
            # Discord (listar canais, criar canal, postar mensagem)
            # antes de responder; sincronos, passam dos 3s do Discord
            # e o jogador ve "O aplicativo nao respondeu a tempo".
            # Nenhum abre modal: defere (type 5) na hora e a criacao
            # do ticket conclui na thread, editando a resposta.
            bbr_lento = custom_id in (
                "bbr_ticket", "bbr_denuncia", "bbr_suporte", "bbr_duvida",
                "bbr_rec_legal", "bbr_rec_ilegal", "bbr_rec_lider",
                "bbr_divulgar_recrutamento", "bbr_bug_aprovar",
                "bbr_bug_recusar", "bbr_staff_form") or custom_id.startswith(
                ("bbr_form_", "bbr_ponto_", "bbr_recrutamento_"))
            try:
                if (interacao.get("type") == 3 and interacao.get("token")
                        and bbr_lento):
                    import recrutamento as _rec
                    _funcao = (_rec.tratar_interacao
                               if custom_id.startswith("bbr_recrutamento_")
                               else discord_painel.tratar_interacao)
                    resultado = discord_painel._responder_depois(
                        interacao, _funcao)
                    print(f"[discord] tipo=3 interacao={custom_id} "
                          "resposta=deferida", flush=True)
                    return self.responder(200, resultado)
                # Aprovacoes por cargo: pedido do Paulo
                # (2027-01-01) decisao em um clique, Aprovar/Nao
                # aprovar, sem formulario. O clique decide e faz
                # REST (DM/historico/PATCH), entao defere para nao
                # passar dos 3s do Discord.
                if custom_id.startswith("bbr_aprovacao_"):
                    import aprovacoes as _apr

                    def _tratar_aprovacao(interacao_apr):
                        resultado_apr = _apr.tratar_interacao(
                            interacao_apr)
                        try:
                            import persistencia
                            persistencia.agendar_backup("aprovacoes")
                        except Exception:
                            pass
                        return resultado_apr

                    if (interacao.get("token")
                            and (interacao.get("type") == 5
                                 or "_aprovar:" in custom_id
                                 or "_reprovar:" in custom_id)):
                        resultado = discord_painel._responder_depois(
                            interacao, _tratar_aprovacao)
                        print(f"[discord] tipo={interacao.get('type')} interacao={custom_id} "
                              "resposta=deferida", flush=True)
                        return self.responder(200, resultado)
                    resultado = _tratar_aprovacao(interacao)
                    print(f"[discord] tipo={interacao.get('type')} "
                          f"interacao={custom_id} resposta=direta "
                          f"{int((time.time() - inicio) * 1000)}ms",
                          flush=True)
                    return self.responder(200, resultado)
                # Sistema da IA separado do bot responde primeiro;
                # comando que nao e da IA (None) cai para o bot
                # antigo, sem quebrar nada.
                resultado = None
                if custom_id.startswith("bbr_recrutamento_"):
                    import recrutamento as _rec
                    resultado = _rec.tratar_interacao(interacao)
                    try:
                        import persistencia
                        persistencia.agendar_backup("recrutamento")
                    except Exception:
                        pass
                try:
                    import sistema_ia
                    if resultado is None:
                        resultado = sistema_ia.tratar_interacao(interacao)
                except Exception:
                    resultado = None
                if resultado is None:
                    resultado = discord_painel.tratar_interacao(interacao)
            except Exception as exc:
                print(f"[discord] erro {type(exc).__name__} comando={nome}",
                      flush=True)
                try:
                    import corretor_bots
                    corretor_bots.registrar_erro(
                        "principal",
                        f"Erro na interação {nome or 'componente'}",
                        f"{type(exc).__name__}: {exc}", "alta",
                        ator="discord:interacao")
                except Exception:
                    pass
                resultado = {"type": 4, "data": {
                    "content": "⚠️ Erro interno registrado no 🩺 "
                               "CORRETOR DOS BOTS. Nada foi liberado.",
                    "flags": 64}}
            rotulo = nome or (interacao.get("data") or {}).get(
                "custom_id", "")
            deferida = (isinstance(resultado, dict)
                        and resultado.get("type") == 5)
            print(f"[discord] tipo={interacao.get('type')} "
                  f"interacao={rotulo} "
                  f"resposta={'deferida' if deferida else 'direta'} "
                  f"{int((time.time() - inicio) * 1000)}ms", flush=True)
            return self.responder(200, resultado)
        dados = self.corpo_json()
        if rota == "/api/admin/setup":
            import admin_contas
            try:
                resultado = admin_contas.criar_fundador(
                    dados.get("login"), dados.get("nome"),
                    dados.get("senha"), dados.get("codigo"),
                    self.client_address[0])
            except admin_contas.ErroAdmin as exc:
                extras = {}
                if exc.retry_after:
                    extras["Retry-After"] = str(exc.retry_after)
                return self.responder(exc.status, {"erro": exc.mensagem},
                                      extras=extras)
            auditoria("admin_setup_fundador",
                      resultado["usuario"]["login"])
            return self._responder_login(resultado)
        if rota == "/api/admin/recuperar-fundador/codigo":
            import admin_contas
            try:
                resultado = admin_contas.solicitar_codigo_recuperacao(
                    self.client_address[0])
            except admin_contas.ErroAdmin as exc:
                extras = {}
                if exc.retry_after:
                    extras["Retry-After"] = str(exc.retry_after)
                return self.responder(exc.status, {"erro": exc.mensagem},
                                      extras=extras)
            return self.responder(200, resultado,
                                  extras={"Cache-Control": "no-store"})
        if rota == "/api/admin/recuperar-fundador":
            import admin_contas
            try:
                resultado = admin_contas.recuperar_fundador(
                    dados.get("senha"), dados.get("codigo"),
                    self.client_address[0])
            except admin_contas.ErroAdmin as exc:
                extras = {}
                if exc.retry_after:
                    extras["Retry-After"] = str(exc.retry_after)
                return self.responder(exc.status, {"erro": exc.mensagem},
                                      extras=extras)
            auditoria("admin_recuperacao_fundador",
                      resultado["usuario"]["login"])
            return self._responder_login(resultado)
        if rota == "/api/login":
            ip = self.client_address[0]
            agora = time.time()
            recentes = [t for t in tentativas.get(ip, []) if agora - t < 900]
            if len(recentes) >= 5:
                auditoria("login_bloqueado", ip)
                return self.responder(429, {"erro": "muitas tentativas; espere 15 minutos"})
            usuario = str(dados.get("usuario", ""))
            senha = str(dados.get("senha", ""))
            # 1) Conta de administracao criada no painel (admin_contas).
            try:
                import admin_contas
                resultado = admin_contas.login(
                    usuario, senha, self.client_address[0])
                auditoria("login_ok", usuario)
                return self._responder_login(resultado)
            except Exception:
                pass
            # 2) Mesmo login do site/jogo (conta unica vinculada):
            # administrador/moderador/fundador entra no painel com o
            # nick do jogo e a senha da Minha conta; jogador comum
            # nao entra. A sessao carrega nick e servidores.
            try:
                import admin_vinculado
                vinc = admin_vinculado.autenticar(
                    usuario, senha, self.client_address[0])
                token = secrets.token_urlsafe(32)
                import sessoes_painel
                token, csrf, _expira = sessoes_painel.criar({
                    "usuario": vinc["usuario"], "nome": vinc["nome"],
                    "papel": vinc["papel"],
                    "permissoes": vinc["permissoes"],
                    "nick": vinc["nick"], "conta_id": vinc["conta_id"],
                    "servidores": vinc["servidores"],
                    "vinculado_site_jogo": True,
                    "senha_temporaria": vinc["senha_temporaria"]})
                auditoria("login_vinculado_ok",
                          f"{vinc['nick']} papel={vinc['papel']}")
                cookies = [self._cookie_sessao(token)]
                # Entrar no painel ja deixa a Minha conta logada.
                # Mesmo cookie do fluxo da Minha conta (Path=/conta,
                # Partitioned): Path=/ sem Partitioned criava um
                # segundo cookie homonimo e comportamento inconsistente.
                if vinc.get("_conta_token"):
                    cookies.append(
                        f"conta_sessao={vinc['_conta_token']}; "
                        "HttpOnly; Secure; SameSite=None; Partitioned; "
                        "Path=/conta; Max-Age=2592000")
                # As duas sessoes (painel + Minha conta) ja no backup
                # antes de responder: deploy nao desloga nenhuma.
                self._backup_sincrono("login-vinculado")
                extras = {"Set-Cookie": cookies,
                          "Cache-Control": "no-store"}
                return self.responder(200, {
                    "ok": True, "csrf": csrf,
                    "usuario": vinc["usuario"], "nick": vinc["nick"],
                    "papel": vinc["papel"],
                    "vinculado_site_jogo": True,
                    "servidores": vinc["servidores"]}, extras=extras)
            except Exception:
                pass
            # 3) Login legado por variavel de ambiente (reserva).
            if hmac.compare_digest(usuario, USUARIO) and conferir_senha(senha) and (SENHA_HASH or DEMO):
                token = secrets.token_urlsafe(32)
                import sessoes_painel
                token, csrf, _expira = sessoes_painel.criar(
                    {"usuario": usuario, "nome": usuario,
                     "papel": "fundador", "permissoes": ["*"]})
                auditoria("login_ok", usuario)
                self._backup_sincrono("login-legado")
                corpo = json.dumps({"ok": True, "csrf": csrf}).encode()
                self.send_response(200)
                seguro = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                self.send_header("Set-Cookie",
                                 self._cookie_sessao(token))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers(); self.wfile.write(corpo)
                return
            tentativas[ip] = recentes + [agora]
            auditoria("login_falha", usuario)
            return self.responder(401, {"erro": "usuario ou senha incorretos"})
        token, s = self.sessao()
        if not s:
            return self.responder(401, {"erro": "faca login"})
        if not self._csrf_ok(token, s):
            return self.responder(403, {"erro": "token CSRF invalido; recarregue a pagina"})
        if rota in ("/api/sistema/manutencao", "/api/sistema/backup"):
            if s.get("papel") != "fundador":
                return self.responder(403, {
                    "erro": "somente o fundador liga/desliga o sistema"})
            import persistencia
            if rota == "/api/sistema/backup":
                try:
                    resultado = persistencia.enviar_backup("manual")
                except Exception as exc:
                    return self.responder(502, {
                        "erro": f"backup falhou: {type(exc).__name__}"})
                auditoria("backup_manual", s["usuario"])
                return self.responder(200, resultado)
            estado = persistencia.manutencao_definir(
                bool(dados.get("desligado")), s["usuario"],
                dados.get("motivo", ""))
            auditoria("sistema_manutencao",
                      f"{s['usuario']} desligado={estado['desligado']}")
            try:
                persistencia.enviar_backup("manutencao")
            except Exception:
                pass
            return self.responder(200, {"ok": True, "manutencao": estado})
        if rota == "/api/cadastro-rg/decidir":
            if not self._pode(s, "contas.gerenciar"):
                return self.responder(403, {
                    "erro": "somente a administracao alta decide o "
                            "cadastro RG"})
            import cadastro_rg
            niveis = {"fundador": 6, "administrador": 4,
                      "moderador": 2, "observador": 0}
            try:
                resultado = cadastro_rg.decidir(
                    dados.get("nick"), bool(dados.get("aprovar")),
                    quem=s.get("nome") or s["usuario"],
                    nivel_quem=niveis.get(s.get("papel"), 0),
                    nivel_alvo=int(dados.get("nivel_alvo") or 0),
                    motivo=dados.get("motivo", ""))
            except cadastro_rg.ErroCadastro as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("cadastro_rg_decidir",
                      f"{resultado['nick']} {resultado['estado']} "
                      f"{resultado['protocolo']}")
            try:
                import persistencia
                persistencia.agendar_backup("cadastro_rg")
            except Exception:
                pass
            return self.responder(200, resultado)
        if rota.startswith("/api/contas/"):
            if not self._pode(s, "contas.gerenciar"):
                return self.responder(
                    403, {"erro": "somente a administracao alta "
                                 "gerencia contas de players"})
            import contas_jogador
            try:
                if rota == "/api/contas/status":
                    resultado = contas_jogador.admin_alterar_status(
                        s["usuario"], s.get("papel"),
                        dados.get("conta_id"), dados.get("status"),
                        dados.get("motivo", ""))
                elif rota == "/api/contas/papel":
                    resultado = contas_jogador.admin_trocar_papel(
                        s["usuario"], s.get("papel"),
                        dados.get("conta_id"), dados.get("papel"))
                elif rota == "/api/contas/reset-senha":
                    resultado = \
                        contas_jogador.admin_reset_senha_temporaria(
                            s["usuario"], s.get("papel"),
                            dados.get("conta_id"),
                            dados.get("nova_senha", ""))
                elif rota == "/api/contas/codigo-reset":
                    conta = contas_jogador.admin_detalhe_conta(
                        dados.get("conta_id"), ver_email=True)
                    resultado = contas_jogador.staff_gerar_codigo_reset(
                        conta["email"])
                elif rota == "/api/contas/revogar-sessoes":
                    resultado = contas_jogador.admin_revogar_sessoes(
                        s["usuario"], dados.get("conta_id"))
                    self._backup_sincrono("revogar-sessoes-conta")
                elif rota == "/api/contas/revogar-aparelhos":
                    resultado = \
                        contas_jogador.admin_revogar_dispositivos(
                            s["usuario"], dados.get("conta_id"),
                            dados.get("dispositivo_id", ""))
                elif rota == "/api/contas/liberar-aparelho":
                    resultado = \
                        contas_jogador.admin_liberar_dispositivo(
                            s["usuario"], dados.get("conta_id"),
                            dados.get("dispositivo_id"))
                else:
                    return self.responder(
                        404, {"erro": "nao encontrado"})
            except contas_jogador.ErroConta as exc:
                return self.responder(exc.status,
                                      {"erro": exc.mensagem})
            auditoria("conta_player_" + rota.rsplit("/", 1)[-1],
                      f"{s['usuario']}->{dados.get('conta_id')}")
            return self.responder(200, resultado,
                                  extras={"Cache-Control": "no-store"})
        if rota.startswith("/api/admin/"):
            import admin_contas
            try:
                if rota == "/api/admin/minha-senha":
                    if not s.get("admin_conta"):
                        return self.responder(400, {
                            "erro": "login legado: troque a senha nas "
                                    "variaveis do Render"})
                    return self.responder(200, admin_contas.trocar_minha_senha(
                        s["usuario_id"], dados.get("senha_atual"),
                        dados.get("nova_senha"), token))
                if not (self._pode(s, "admin.gerenciar")
                        or self._pode(s, "admin.aprovar")):
                    return self.responder(
                        403, {"erro": "somente a administracao alta "
                                     "aprova novos administradores"})
                if rota == "/api/admin/pedidos/criar":
                    pedido = admin_contas.solicitar_usuario(
                        s["usuario"], s.get("papel"), dados.get("login"),
                        dados.get("nome"), dados.get("senha"),
                        dados.get("papel", "observador"))
                    auditoria("admin_pedido_criado", pedido["login"])
                    return self.responder(200, {"ok": True,
                                                "pedido": pedido})
                if rota == "/api/admin/pedidos/decidir":
                    resultado = admin_contas.decidir_pedido(
                        s["usuario"], s.get("papel"), dados.get("id"),
                        bool(dados.get("aprovar")),
                        dados.get("motivo", ""))
                    auditoria("admin_pedido_decidido",
                              resultado["pedido"]["login"])
                    return self.responder(200, resultado)
                if rota == "/api/admin/pedidos-discord/decidir":
                    import cadastro_discord
                    import contas_jogador as _cj
                    try:
                        pedido = cadastro_discord.decidir(
                            dados.get("id"), bool(dados.get("aprovar")),
                            s["usuario"])
                    except _cj.ErroConta as exc:
                        return self.responder(
                            exc.status, {"erro": exc.mensagem})
                    auditoria("cadastro_discord_decidido",
                              str(dados.get("id")))
                    return self.responder(200, {
                        "ok": True, "pedido_id": pedido["id"],
                        "status": pedido["status"]})
                if rota == "/api/admin/usuarios/criar":
                    if not self._pode(s, "admin.gerenciar"):
                        return self.responder(403, {
                            "erro": "administrador solicita e outro "
                                    "da administracao alta aprova; "
                                    "criar direto e so o fundador"})
                    novo = admin_contas.criar_usuario(
                        s["usuario"], dados.get("login"),
                        dados.get("nome"), dados.get("senha"),
                        dados.get("papel", "observador"),
                        ator_papel=s.get("papel"))
                    auditoria("admin_usuario_criado", novo["login"])
                    return self.responder(200, {"ok": True,
                                                "usuario": novo})
                if rota == "/api/admin/usuarios/alterar":
                    alterado = admin_contas.alterar_usuario(
                        s["usuario"], dados.get("id"),
                        papel=dados.get("papel"),
                        ativo=dados.get("ativo"),
                        nome=dados.get("nome"),
                        ator_papel=s.get("papel"))
                    auditoria("admin_usuario_alterado",
                              alterado["login"])
                    return self.responder(200, {"ok": True,
                                                "usuario": alterado})
                if rota == "/api/admin/usuarios/reset-senha":
                    resultado = admin_contas.resetar_senha(
                        s["usuario"], dados.get("id"),
                        dados.get("nova_senha"),
                        ator_papel=s.get("papel"))
                    auditoria("admin_senha_resetada",
                              resultado["login"])
                    return self.responder(200, resultado)
                if rota == "/api/admin/sessoes/revogar":
                    resultado = admin_contas.revogar_sessoes(
                        s["usuario"], dados.get("usuario_id"),
                        manter_token=token
                        if dados.get("usuario_id") == s.get("usuario_id")
                        else "")
                    auditoria("admin_sessoes_revogadas",
                              str(dados.get("usuario_id")))
                    self._backup_sincrono("revogar-sessoes-admin")
                    return self.responder(200, resultado)
            except admin_contas.ErroAdmin as exc:
                return self.responder(exc.status,
                                      {"erro": exc.mensagem})
            return self.responder(404, {"erro": "nao encontrado"})
        if rota == "/api/cartorio/emitir":
            if not self._pode(s, "contas.gerenciar"):
                return self.responder(403, {"erro": "sem permissao"})
            import cartorio_justica
            prefeito = bool(dados.get("prefeito"))
            if prefeito and s.get("papel") != "fundador":
                return self.responder(403, {
                    "erro": "termo de prefeito so o fundador emite"})
            try:
                resultado = cartorio_justica.emitir_documentacao_completa(
                    str(dados.get("nick") or "").strip(),
                    str(dados.get("discord_user_id") or ""),
                    prefeito=prefeito)
            except ValueError as exc:
                return self.responder(400, {"erro": str(exc)})
            auditoria("cartorio_emitir",
                      f"{s['usuario']}->{resultado['nick']}:"
                      f"{resultado['protocolo_prefeito']}")
            try:
                import persistencia
                persistencia.agendar_backup("cartorio")
            except Exception:
                pass
            return self.responder(200, {"ok": True, "cartorio": resultado},
                                  extras={"Cache-Control": "no-store"})
        if rota.startswith("/api/recrutamento/candidaturas/"):
            if not self._pode(s, "recrutamento.gerenciar"):
                return self.responder(403, {"erro": "sem permissao"})
            import recrutamento
            ator_id = str(s.get("usuario_id") or s["usuario"])
            ator_nome = s.get("nome") or s["usuario"]
            try:
                if rota == "/api/recrutamento/candidaturas/avaliar":
                    resultado = recrutamento.avaliar_prova(
                        dados.get("codigo"), dados.get("nota_rp"),
                        dados.get("nota_servidor"),
                        dados.get("nota_organizacao"),
                        critica_ok=bool(dados.get("critica_ok", True)),
                        fraude=bool(dados.get("fraude", False)),
                        ator_id=ator_id, ator_nome=ator_nome,
                        observacao=dados.get("observacao", ""))
                elif rota == "/api/recrutamento/candidaturas/decidir":
                    resultado = recrutamento.decidir_candidatura(
                        dados.get("codigo"), bool(dados.get("aprovar")),
                        ator_id, ator_nome, dados.get("motivo", ""))
                elif rota == "/api/recrutamento/candidaturas/fase2":
                    resultado = recrutamento.convocar_fase2(
                        dados.get("codigo"), ator_id, ator_nome,
                        cargo_nome=dados.get("cargo_nome", ""),
                        cargo_role_id=dados.get("cargo_role_id", ""))
                elif rota == "/api/recrutamento/candidaturas/fase2-decidir":
                    resultado = recrutamento.decidir_fase2(
                        dados.get("codigo"), bool(dados.get("aprovar")),
                        ator_id, ator_nome, dados.get("motivo", ""))
                elif rota == "/api/recrutamento/candidaturas/setagem":
                    # Prepara e manda ao Paulo conferir; nada automatico.
                    resultado = recrutamento.preparar_setagem_cargo(
                        dados.get("codigo"), ator_id, ator_nome,
                        cargo_nome=dados.get("cargo_nome", ""),
                        cargo_role_id=dados.get("cargo_role_id", ""))
                elif rota == "/api/recrutamento/candidaturas/vincular":
                    resultado = recrutamento.vincular_discord(
                        dados.get("codigo"), dados.get("discord_user_id"),
                        ator_id, ator_nome,
                        discord_nick=dados.get("discord_nick", ""))
                else:
                    return self.responder(404, {"erro": "nao encontrado"})
            except recrutamento.ErroRecrutamento as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            auditoria("recrutamento_" + rota.rsplit("/", 1)[-1],
                      f"{s['usuario']}->{dados.get('codigo')}")
            try:
                import persistencia
                persistencia.agendar_backup("recrutamento")
            except Exception:
                pass
            return self.responder(200, {"ok": True,
                                        "candidatura": resultado},
                                  extras={"Cache-Control": "no-store"})
        if rota == "/api/recrutamento":
            import discord_painel
            try:
                item = discord_painel.definir_recrutamento(
                    str(dados.get("organizacao", "")),
                    aberto=dados.get("aberto"), anunciar=dados.get("anunciar"),
                    ator="Painel:" + s["usuario"])
            except ValueError as exc:
                return self.responder(400, {"erro": str(exc)})
            resultado = {"enviados": [], "erros": []}
            if item["anunciar"]:
                resultado = discord_painel.processar_anuncios_recrutamento()
            auditoria("recrutamento_config",
                      f"{item['id']} aberto={item['aberto']} anunciar={item['anunciar']}")
            return self.responder(200, {"ok": True, "organizacao": item,
                                        "anuncio_agora": resultado})
        if rota == "/api/streamers":
            import discord_painel
            try:
                if dados.get("acao") == "pagar_comissao":
                    if dados.get("confirmar") is not True:
                        return self.responder(400, {"erro": "confirmar pagamento"})
                    item = discord_painel.pagar_comissao_streamer(
                        int(dados.get("comissao_id", 0)), "Painel:" + s["usuario"])
                    auditoria("streamer_comissao_paga", str(item["id"]))
                    return self.responder(200, {"ok": True, "comissao": item})
                if dados.get("acao") == "reenviar_diamantes":
                    item = discord_painel.reenviar_diamantes_streamer(
                        str(dados.get("codigo", "")))
                    return self.responder(200, {"ok": True, **item})
            except (ValueError, TypeError) as exc:
                return self.responder(400, {"erro": str(exc)})
            return self.responder(400, {"erro": "acao invalida"})
        if rota == "/api/logout":
            try:
                import sessoes_painel
                sessoes_painel.revogar(token)
            except Exception:
                pass
            if s.get("admin_conta"):
                try:
                    import admin_contas
                    admin_contas.logout(token)
                except Exception:
                    pass
            auditoria("logout", s["usuario"])
            # Revogacao no backup antes de responder: restaurar um
            # backup anterior nao pode ressuscitar a sessao encerrada.
            self._backup_sincrono("logout-painel")
            return self.responder(
                200, {"ok": True},
                extras={"Set-Cookie": self._cookie_sessao("", 0)})
        if rota == "/api/central-comandos/decidir":
            if s.get("papel") != "fundador":
                return self.responder(403, {
                    "erro": "somente o fundador decide aprovacoes "
                            "pelo painel"})
            if not isinstance(dados.get("aprovar"), bool):
                return self.responder(400, {
                    "erro": "escolha Aprovar ou Nao aprovar"})
            import aprovacoes as _apr
            try:
                resultado = _apr.decidir_painel(
                    dados.get("codigo"), dados.get("aprovar"),
                    s.get("nome") or s.get("usuario") or "Paulo")
            except _apr.ErroAprovacao as exc:
                return self.responder(exc.status, {"erro": exc.mensagem})
            auditoria("central_comandos_decisao",
                      f"{resultado['codigo']} {resultado['status']}")
            try:
                import persistencia
                persistencia.agendar_backup("aprovacoes")
            except Exception:
                pass
            return self.responder(200, resultado)
        if rota == "/api/acao":
            acao = str(dados.get("acao", ""))
            if acao == "reiniciar_servidor":
                permissao = "sistema.reiniciar"
            elif acao in ("dar_dinheiro", "dar_coins", "dar_diamantes",
                          "set_level", "set_admin"):
                permissao = "economia.gerenciar"
            elif acao in ACOES_PERIGOSAS:
                permissao = "cidade.perigosas"
            else:
                permissao = "cidade.acoes"
            if not self._pode(s, permissao):
                return self.responder(
                    403, {"erro": "seu papel nao permite esta acao; "
                                 "peca aprovacao ao fundador"})
            if acao in ACOES_PERIGOSAS and dados.get("confirmar") is not True:
                return self.responder(400, {"erro": "acao perigosa exige confirmacao"})
            try:
                r = executar_acao(acao, str(dados.get("alvo", "")),
                                  dados.get("valor", ""), dados.get("motivo", ""),
                                  "Painel:" + s["usuario"])
                return self.responder(200, r)
            except Exception as e:
                auditoria("acao_erro", f"{acao} {type(e).__name__}:{getattr(e, 'code', '')}")
                globals()["_ponte_ultimo_erro"] = (
                    f"{type(e).__name__}:{getattr(e, 'code', '')}")
                return self.responder(502, {"erro": mensagem_erro_ponte(e),
                                            "ponte_estado": estado_ponte()})
        if rota == "/api/ia/aprovar":
            if not self._pode(s, "ia.aprovar"):
                return self.responder(403, {"erro": "sem permissao"})
            if dados.get("acao_segura") == "reiniciar_servidor" \
                    and not self._pode(s, "sistema.reiniciar"):
                return self.responder(
                    403, {"erro": "reiniciar e somente do fundador"})
            # aprovacao de solucao sugerida pela IA observadora
            acao = str(dados.get("acao_segura", ""))
            alvo = str(dados.get("alvo", ""))
            if acao not in ("respawn_veiculos", "curar", "reiniciar_servidor"):
                return self.responder(400, {"erro": "solucao nao esta na lista segura"})
            if acao == "reiniciar_servidor" and dados.get("confirmar") is not True:
                return self.responder(400, {"erro": "reiniciar exige confirmacao"})
            auditoria("ia_aprovada", f"{s['usuario']} aprovou {acao} alvo={alvo}")
            try:
                return self.responder(200, executar_acao(acao, alvo, "", "IA observadora aprovada",
                                                         "PainelIA:" + s["usuario"]))
            except Exception as e:
                globals()["_ponte_ultimo_erro"] = (
                    f"{type(e).__name__}:{getattr(e, 'code', '')}")
                return self.responder(502, {"erro": mensagem_erro_ponte(e),
                                            "ponte_estado": estado_ponte()})
        return self.responder(404, {"erro": "nao encontrado"})


if __name__ == "__main__":
    # Porta primeiro: a restauracao do backup (Discord) pode demorar
    # minutos; se ela rodar antes do bind, o Render nao detecta porta
    # aberta e mata o deploy (health timeout), mesmo com build OK.
    RESTAURACAO_PRONTA.clear()
    servidor = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    def restaurar_backup():
        try:
            import persistencia
            persistencia.restaurar_se_preciso()
            persistencia.iniciar_agendador()
        except Exception as exc:
            print(f"AVISO persistencia nao iniciou: {type(exc).__name__}",
                  flush=True)
        finally:
            RESTAURACAO_PRONTA.set()
            print("Restauracao de boot concluida; rotas liberadas.",
                  flush=True)
    if not SENHA_HASH and not DEMO:
        print("AVISO: login legado desligado; primeiro acesso do "
              "fundador pela tela do painel com codigo no canal "
              "privado do Discord ou ADMIN_SETUP_CODIGO no Render")
    print(f"Painel Admin Bless Brasil em http://0.0.0.0:{PORT} "
          f"(ponte host: {'ligada' if OPT_KEY else 'desligada'}, demo: {DEMO})",
          flush=True)
    def iniciar_background():
        # O HTTP sobe primeiro: numa partida fria do Render, a primeira
        # interacao do Discord nao pode competir com sincronizacoes que
        # chamam OptikLink/Discord logo na subida.
        RESTAURACAO_PRONTA.wait()
        time.sleep(5)
        try:
            import bless_news
            bless_news.iniciar(
                coletor_noticias_cidade,
                anunciador_cidade=lambda texto: executar_acao(
                    "anuncio", "", texto, "Bless News",
                    "BlessNews").get("ok"))
        except Exception as exc:
            print(f"AVISO: coletor de noticias nao iniciou: "
                  f"{type(exc).__name__}", flush=True)
        try:
            import discord_painel
            try:
                discord_painel.registrar_comandos_doacoes()
            except Exception as exc:
                print(f"AVISO: comandos de doacoes nao registrados: "
                      f"{type(exc).__name__}", flush=True)
            discord_painel.iniciar_agendador_recrutamento()
            discord_painel.iniciar_sincronizacao_tickets_jogo()
            discord_painel.iniciar_sincronizacao_ponto_jogo()
            discord_painel.iniciar_sincronizacao_avisos_admin()
            discord_painel.iniciar_sincronizacao_cartorio()
            try:
                import cartorio_justica
                cartorio_justica.emitir_documentacao_completa(
                    "Dg_Games", prefeito=True)
                import persistencia
                persistencia.agendar_backup("cartorio-dg-games")
            except Exception as exc:
                print(f"AVISO: documentacao Dg_Games nao emitida: "
                      f"{type(exc).__name__}", flush=True)
            discord_painel.iniciar_sincronizacao_lari()
            import ia_discord
            ia_discord.iniciar_ia()
            import musica_discord
            musica_discord.iniciar_player()
            import bless_news
            bless_news.iniciar(
                coletor_noticias_cidade,
                anunciador_cidade=lambda texto: executar_acao(
                    "anuncio", "", texto, "Bless News",
                    "BlessNews").get("ok"))
            import midia_publicacao
            midia_publicacao.iniciar()
            import manutencao_ia
            manutencao_ia.iniciar()
            import corretor_bots
            corretor_bots.iniciar()
            import autonomia
            autonomia.OPTIK = optik if OPT_KEY else None
            autonomia.SAMP_INFO = samp_info
            autonomia.AUDITAR = auditoria
            autonomia.iniciar()
            import jornal_bless
            jornal_bless.iniciar(
                escritor_jogo=optik_write if OPT_KEY else None,
                anunciador_cidade=lambda texto: executar_acao(
                    "anuncio", "", texto, "Jornal Bless Brasil",
                    "JornalBless").get("ok"))
            print("Agendador de recrutamento ligado (anuncio a cada 30 min "
                  "para org/faccao solta).", flush=True)
        except Exception as exc:
            print(f"AVISO: agendador de recrutamento nao iniciou: "
                  f"{type(exc).__name__}", flush=True)

    # Piloto de aprovacoes por cargo em thread propria, sem esperar
    # as sincronizacoes de subida: um assunto de teste sem efeito
    # real no canal privado do Paulo, uma vez so (idempotente entre
    # deploys). Backup sincrono logo apos publicar para o registro
    # sobreviver a um deploy.
    def _tentar_piloto(tentativa=1):
        RESTAURACAO_PRONTA.wait()
        time.sleep(8 if tentativa == 1 else 60)
        try:
            import aprovacoes
            _piloto, _piloto_novo = aprovacoes.garantir_piloto()
            _teste, _teste_novo = \
                aprovacoes.garantir_teste_manutencao_apk()
            import regra_paulo
            _regra, _regra_novo = \
                regra_paulo.garantir_assunto_regra()
            _cache, _cache_novo = \
                aprovacoes.garantir_correcao_cache_cidade()
            aprovacoes._piloto_erro = ""
            if _piloto:
                print(f"[aprovacoes] piloto {_piloto['codigo']} "
                      f"status={_piloto['status']} "
                      f"novo={_piloto_novo}", flush=True)
            if _teste:
                print(f"[aprovacoes] teste manutencao APK "
                      f"{_teste['codigo']} status={_teste['status']} "
                      f"novo={_teste_novo}", flush=True)
            if _regra:
                print(f"[regra-paulo] assunto {_regra['codigo']} "
                      f"status={_regra['status']} "
                      f"novo={_regra_novo}", flush=True)
            if _cache:
                print(f"[aprovacoes] correcao cache {_cache['codigo']} "
                      f"status={_cache['status']} "
                      f"novo={_cache_novo}", flush=True)
            if _piloto_novo or _teste_novo or _regra_novo or _cache_novo:
                import persistencia
                persistencia.backup_sincrono("aprovacoes-piloto")
        except Exception as exc:
            try:
                import aprovacoes
                aprovacoes._piloto_erro = (
                    exc.mensagem if isinstance(
                        exc, aprovacoes.ErroAprovacao)
                    else type(exc).__name__)
            except Exception:
                pass
            print(f"AVISO: piloto de aprovacoes nao iniciou: "
                  f"{type(exc).__name__} (tentativa {tentativa})",
                  flush=True)
            if tentativa < 5:
                _tentar_piloto(tentativa + 1)

    threading.Thread(target=restaurar_backup, daemon=True,
                     name="restaurar-backup").start()
    threading.Thread(target=_tentar_piloto, daemon=True,
                     name="aprovacoes-piloto").start()
    threading.Thread(target=iniciar_background, daemon=True,
                     name="background").start()
    servidor.serve_forever()
