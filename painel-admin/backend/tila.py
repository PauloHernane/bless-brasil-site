#!/usr/bin/env python3
"""TILA — IA de pesquisa e construção do Bless Brasil.

Comando Discord: /tila (somente administração alta = Paulo, pelo ID
imutável da conta dona; cargo de outra pessoa não autoriza).

Fluxo com protocolo e direitos:
  pesquisar -> protocolo BBR-TILA-000001 + fontes + veredito de direitos
  baixar    -> só HTTPS, quarentena, SHA-256, nunca executa o baixado;
               sem licença clara exige aprovação do Paulo antes
  montar    -> inventário seguro do pacote (sem extrair caminho
               perigoso, sem executar nada)
  construir -> plano de construção; só constrói com protocolo APROVADO
               pelo Paulo e executor ligado; nunca publica sozinha
  aprovar / recusar -> só Paulo, registrado com quem/quando/motivo
  direitos  -> confere licença/direitos de um texto, URL ou protocolo
  status / historico / ajuda

Direitos: licença permissiva (MIT/BSD/Apache/WTFPL/CC0) libera estudo e
uso com crédito; copyleft (GPL/AGPL) exige cumprir a licença; sem
licença, "todos os direitos reservados", vazado/pirata ou marca de
outro projeto = bloqueado para baixar/montar/construir até o Paulo
aprovar assumindo a conferência. Adaptar ideia é permitido; copiar
código/arte/marca sem direito, não.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

NOME = "🧠 TILA — IA DE PESQUISA E CONSTRUÇÃO"
BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("TILA_DB_PATH", STATE / "tila.db"))
QUARENTENA = Path(os.environ.get("TILA_QUARENTENA", STATE / "tila-quarentena"))
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
MAX_DOWNLOAD = int(os.environ.get("TILA_MAX_DOWNLOAD", str(200 * 1024 * 1024)))
EXTENSOES = {".zip", ".rar", ".7z", ".tar", ".gz", ".apk", ".pwn", ".amx",
             ".py", ".js", ".json", ".md", ".txt", ".png", ".jpg", ".jpeg",
             ".webp", ".mp3", ".ogg", ".wav", ".dff", ".txd", ".img"}

# Ligações injetáveis (testáveis / ligadas pelo discord_painel).
BUSCA_WEB = None      # (consulta) -> [{titulo,url,resumo}]
BAIXAR = None         # (url, destino Path, limite) -> bytes baixados
CONSTRUIR = None      # (protocolo dict) -> texto do resultado
AUDITAR = None        # (ator, acao, detalhe)
LOG_CANAL = None      # (texto) -> posta no canal privado da Tila


def db():
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS tila_protocolos(
        codigo TEXT PRIMARY KEY, acao TEXT, pedido TEXT, fonte TEXT,
        direitos TEXT, status TEXT, detalhe TEXT, ator TEXT,
        criado_em INTEGER, atualizado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS tila_auditoria(
        id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT, acao TEXT,
        ator TEXT, detalhe TEXT, criado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS tila_contador(
        id INTEGER PRIMARY KEY CHECK(id=1), n INTEGER)""")
    return con


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.lower()).strip()


def eh_admin_alto(identidade):
    """Administração alta = somente Paulo (ID da conta dona)."""
    return bool(OWNER_ID and str(identidade or "") == str(OWNER_ID))


def _novo_codigo(con):
    con.execute("INSERT OR IGNORE INTO tila_contador VALUES(1,0)")
    con.execute("UPDATE tila_contador SET n=n+1 WHERE id=1")
    n = con.execute("SELECT n FROM tila_contador WHERE id=1").fetchone()[0]
    return f"BBR-TILA-{n:06d}"


def _auditar(codigo, acao, ator, detalhe):
    with db() as con:
        con.execute("INSERT INTO tila_auditoria(codigo,acao,ator,detalhe,"
                    "criado_em) VALUES(?,?,?,?,?)",
                    (codigo, acao, str(ator)[:80], str(detalhe)[:500],
                     int(time.time())))
    if AUDITAR:
        try:
            AUDITAR(ator, f"tila:{acao}", f"{codigo} {str(detalhe)[:160]}")
        except Exception:
            pass
    if LOG_CANAL:
        try:
            LOG_CANAL(f"🧠 **TILA** `{codigo}` {acao} — {str(detalhe)[:180]}")
        except Exception:
            pass


def _criar(acao, pedido, fonte, direitos, status, detalhe, ator):
    with db() as con:
        codigo = _novo_codigo(con)
        agora = int(time.time())
        con.execute("INSERT INTO tila_protocolos VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (codigo, acao, str(pedido)[:500], str(fonte)[:500],
                     direitos, status, str(detalhe)[:1500], str(ator)[:80],
                     agora, agora))
    _auditar(codigo, acao, ator, detalhe)
    return codigo


def _buscar(codigo):
    with db() as con:
        row = con.execute("SELECT * FROM tila_protocolos WHERE codigo=?",
                          (str(codigo or "").strip().upper(),)).fetchone()
    return dict(row) if row else None


def _atualizar(codigo, status, detalhe, ator, acao):
    with db() as con:
        con.execute("UPDATE tila_protocolos SET status=?, detalhe=?, "
                    "atualizado_em=? WHERE codigo=?",
                    (status, str(detalhe)[:1500], int(time.time()), codigo))
    _auditar(codigo, acao, ator, detalhe)


# ---------------- Direitos / licença ----------------
_PERMISSIVAS = ("mit license", "licenca mit", "bsd", "apache license",
                "apache-2.0", "wtfpl", "cc0", "unlicense", "zlib license",
                "isc license", "mpl-2.0", "mozilla public")
_COPYLEFT = ("gpl", "agpl", "lgpl", "gnu general public", "copyleft")
_BLOQUEIO = ("todos os direitos reservados", "all rights reserved",
             "vazado", "leaked", "pirata", "crackeado", "sem licenca",
             "no license", "proprietario", "proprietary")


def conferir_direitos(texto):
    """Veredito: liberado | copyleft | bloqueado | desconhecido."""
    t = _norm(texto)
    if any(p in t for p in _BLOQUEIO):
        return ("bloqueado",
                "sem direito de uso confirmado (reservado/vazado/sem "
                "licença): não baixar, não copiar código/arte/marca; "
                "só adaptar a ideia ou pedir autorização do autor")
    if any(p in t for p in _COPYLEFT):
        return ("copyleft",
                "licença copyleft (GPL/AGPL/LGPL): usar só cumprindo a "
                "licença (crédito e código-fonte nas mesmas condições)")
    if any(p in t for p in _PERMISSIVAS):
        return ("liberado",
                "licença permissiva: pode estudar/usar mantendo o "
                "crédito e o texto da licença")
    return ("desconhecido",
            "licença não identificada: tratar como sem direito até "
            "conferir a fonte; baixar/montar/construir só com "
            "aprovação do Paulo")


# ---------------- Pesquisa ----------------
def _busca_padrao(consulta):
    url = ("https://lite.duckduckgo.com/lite/?q="
           + urllib.parse.quote(consulta))
    req = urllib.request.Request(url, headers={"User-Agent": "BlessTila/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        html = r.read(300_000).decode("utf-8", "ignore")
    achados = []
    for m in re.finditer(r'href="(https?://[^"]+)"[^>]*>([^<]{4,120})</a>',
                         html):
        link, titulo = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if "duckduckgo.com" in link:
            continue
        achados.append({"titulo": titulo, "url": link, "resumo": ""})
        if len(achados) >= 5:
            break
    return achados


def pesquisar(consulta, ator):
    consulta = str(consulta or "").strip()
    if not consulta:
        return "🧠 **TILA** — diga o que pesquisar: `/tila acao:pesquisar texto:...`"
    try:
        fontes = (BUSCA_WEB or _busca_padrao)(consulta) or []
    except Exception as exc:
        fontes = []
        erro = type(exc).__name__
    else:
        erro = ""
    texto_fontes = " ".join(f"{f.get('titulo','')} {f.get('resumo','')}"
                            for f in fontes)
    veredito, explicacao = conferir_direitos(consulta + " " + texto_fontes)
    detalhe = "; ".join(f"{f.get('titulo','')[:80]} <{f.get('url','')}>"
                        for f in fontes) or f"sem fonte ({erro or 'vazio'})"
    codigo = _criar("pesquisar", consulta, fontes[0]["url"] if fontes else "",
                    veredito, "pesquisado", detalhe, ator)
    linhas = [f"🧠 **TILA — PESQUISA** `{codigo}`",
              f"Pedido: {consulta[:180]}",
              f"⚖️ Direitos: **{veredito}** — {explicacao}"]
    for f in fontes[:5]:
        linhas.append(f"• {str(f.get('titulo',''))[:100]}\n  {f.get('url','')}")
    if not fontes:
        linhas.append("Nenhuma fonte retornou agora; tente de novo ou "
                      "mande o link direto para eu conferir os direitos.")
    linhas.append(f"Baixar: `/tila acao:baixar texto:<url> protocolo:{codigo}`"
                  + (" (exige sua aprovação antes)" if veredito != "liberado"
                     else ""))
    return "\n".join(linhas)[:1900]


# ---------------- Download em quarentena ----------------
def _baixar_padrao(url, destino, limite):
    req = urllib.request.Request(url, headers={"User-Agent": "BlessTila/1.0"})
    total = 0
    with urllib.request.urlopen(req, timeout=60) as r, \
            open(destino, "wb") as f:
        while True:
            bloco = r.read(1024 * 256)
            if not bloco:
                break
            total += len(bloco)
            if total > limite:
                f.close()
                destino.unlink(missing_ok=True)
                raise ValueError(f"arquivo passa do limite de "
                                 f"{limite // (1024*1024)} MB")
            f.write(bloco)
    return total


def baixar(url, protocolo, ator):
    url = str(url or "").strip()
    if not url.lower().startswith("https://"):
        return "🧠 **TILA** — só baixo por **https://** (link seguro)."
    nome = Path(urllib.parse.urlparse(url).path).name or "arquivo"
    if Path(nome).suffix.lower() not in EXTENSOES:
        return (f"🧠 **TILA** — extensão `{Path(nome).suffix}` fora da "
                "lista segura; não baixo executável/script solto.")
    reg = _buscar(protocolo) if protocolo else None
    veredito, explicacao = conferir_direitos(url + " " + nome)
    if reg:
        veredito = reg["direitos"]
    aprovado = bool(reg and reg["status"] == "aprovado")
    if veredito != "liberado" and not aprovado:
        codigo = _criar("baixar", url, url, veredito, "aguardando_aprovacao",
                        f"download aguardando aprovação: {explicacao}", ator)
        return (f"🧠 **TILA — AGUARDANDO APROVAÇÃO** `{codigo}`\n"
                f"⚖️ Direitos: **{veredito}** — {explicacao}\n"
                f"Aprovar: `/tila acao:aprovar protocolo:{codigo}` e depois "
                f"`/tila acao:baixar texto:{url[:120]} protocolo:{codigo}`")
    QUARENTENA.mkdir(parents=True, exist_ok=True)
    destino = QUARENTENA / re.sub(r"[^A-Za-z0-9._-]", "_", nome)
    try:
        tamanho = (BAIXAR or _baixar_padrao)(url, destino, MAX_DOWNLOAD)
    except Exception as exc:
        return f"🧠 **TILA** — download falhou: {exc}"
    sha = hashlib.sha256(destino.read_bytes()).hexdigest()
    detalhe = (f"quarentena {destino.name} {tamanho} bytes sha256 {sha} "
               f"direitos {veredito} aprovado={aprovado}")
    if reg:
        _atualizar(reg["codigo"], "baixado", detalhe, ator, "baixar")
        codigo = reg["codigo"]
    else:
        codigo = _criar("baixar", url, url, veredito, "baixado", detalhe, ator)
    return (f"🧠 **TILA — BAIXADO EM QUARENTENA** `{codigo}`\n"
            f"Arquivo: `{destino.name}` ({tamanho} bytes)\n"
            f"SHA-256: `{sha[:16]}…`\n"
            "Não executei nada. Montar/inventariar: "
            f"`/tila acao:montar protocolo:{codigo}`")


# ---------------- Montar (inventário seguro) ----------------
def montar(protocolo, ator):
    reg = _buscar(protocolo)
    if not reg:
        return "🧠 **TILA** — protocolo não encontrado."
    if reg["status"] not in ("baixado", "aprovado", "montado"):
        return (f"🧠 **TILA** — `{reg['codigo']}` está "
                f"`{reg['status']}`; monte depois de baixar/aprovar.")
    m = re.search(r"quarentena (\S+)", reg["detalhe"] or "")
    arquivo = QUARENTENA / m.group(1) if m else None
    itens, perigosos = [], []
    if arquivo and arquivo.exists() and arquivo.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(arquivo) as z:
                for info in z.infolist()[:2000]:
                    nome = info.filename
                    if nome.startswith(("/", "\\")) or ".." in Path(nome).parts:
                        perigosos.append(nome)
                    else:
                        itens.append(nome)
        except Exception as exc:
            return f"🧠 **TILA** — pacote ilegível: {type(exc).__name__}"
    elif arquivo and arquivo.exists():
        itens = [arquivo.name]
    detalhe = (f"montado: {len(itens)} itens, {len(perigosos)} caminhos "
               f"perigosos ignorados; exemplos: {', '.join(itens[:8])}")
    _atualizar(reg["codigo"], "montado", detalhe, ator, "montar")
    return (f"🧠 **TILA — MONTADO (inventário)** `{reg['codigo']}`\n"
            f"{len(itens)} itens conferidos, {len(perigosos)} perigosos "
            "ignorados, nada executado.\n"
            + "\n".join(f"• {i[:110]}" for i in itens[:10])
            + f"\nConstruir: `/tila acao:construir protocolo:{reg['codigo']}`"
              " (exige aprovação)")


# ---------------- Construir (só aprovado) ----------------
def construir(protocolo, ator):
    reg = _buscar(protocolo)
    if not reg:
        return "🧠 **TILA** — protocolo não encontrado."
    if reg["status"] != "aprovado":
        return (f"🧠 **TILA** — construção bloqueada: `{reg['codigo']}` "
                f"está `{reg['status']}`. Só construo com aprovação do "
                f"Paulo: `/tila acao:aprovar protocolo:{reg['codigo']}`")
    if not CONSTRUIR:
        detalhe = ("plano de construção pronto; executor não ligado — "
                   "nada foi construído nem publicado")
        _atualizar(reg["codigo"], "aguardando_executor", detalhe, ator,
                   "construir")
        return (f"🧠 **TILA — PLANO PRONTO** `{reg['codigo']}`\n{detalhe}. "
                "Ligue o executor no painel para construir de verdade.")
    try:
        resultado = str(CONSTRUIR(reg))[:800]
    except Exception as exc:
        return f"🧠 **TILA** — construção falhou: {type(exc).__name__}: {exc}"
    _atualizar(reg["codigo"], "construido", resultado, ator, "construir")
    return (f"🧠 **TILA — CONSTRUÍDO** `{reg['codigo']}`\n{resultado}\n"
            "Nada publicado: publicação continua item a item com o Paulo.")


# ---------------- Aprovação / status ----------------
def decidir(protocolo, aprovar, motivo, ator):
    reg = _buscar(protocolo)
    if not reg:
        return "🧠 **TILA** — protocolo não encontrado."
    if reg["status"] in ("construido", "recusado"):
        return (f"🧠 **TILA** — `{reg['codigo']}` já está "
                f"`{reg['status']}`; decisão não muda.")
    status = "aprovado" if aprovar else "recusado"
    # Preserva o detalhe anterior (ex.: arquivo na quarentena) para o
    # executor encontrar o pacote depois da aprovacao.
    detalhe = (f"{status} por {ator}"
               + (f": {motivo}" if motivo else "")
               + (f" | {reg['detalhe']}" if reg.get("detalhe") else ""))
    _atualizar(reg["codigo"], status, detalhe, ator,
               "aprovar" if aprovar else "recusar")
    return f"🧠 **TILA** — `{reg['codigo']}` **{status}**. {detalhe}"


def texto_status():
    with db() as con:
        rows = con.execute("SELECT status, COUNT(*) c FROM tila_protocolos "
                           "GROUP BY status").fetchall()
        ultimos = con.execute("SELECT * FROM tila_protocolos ORDER BY "
                              "criado_em DESC LIMIT 8").fetchall()
    linhas = [f"{NOME} — ativa, só administração alta (Paulo). "
              "Executor ligado: constrói pacote aprovado (skins, mapas, "
              "veículos, correção de texturas e diálogos); nunca "
              "publica sozinha.",
              "Acesso de trabalho (ordem do Paulo 2027-01-01): "
              "servidor do jogo, site/painel, Discord (cargo "
              "TILA — IA MAIOR nos 3 servidores) e APK. Instalar/"
              "publicar continua só com aprovação dele, item a item."]
    linhas.append("Protocolos: " + (", ".join(
        f"{r['status']}={r['c']}" for r in rows) or "nenhum"))
    for r in ultimos:
        linhas.append(f"• `{r['codigo']}` [{r['status']}] "
                      f"{r['pedido'][:90]}")
    return "\n".join(linhas)[:1900]


def texto_historico(limite=12):
    with db() as con:
        rows = con.execute("SELECT * FROM tila_auditoria ORDER BY id DESC "
                           "LIMIT ?", (limite,)).fetchall()
    if not rows:
        return "🧠 **TILA** — ainda sem histórico."
    return "\n".join([f"{NOME} — HISTÓRICO"] + [
        f"• `{r['codigo']}` {r['acao']} por {r['ator']}: "
        f"{r['detalhe'][:100]}" for r in rows])[:1900]


def texto_ajuda():
    return (
        f"{NOME}\n"
        "Só administração alta (Paulo). Pesquiso, confiro direitos, "
        "baixo em quarentena, monto e construo (skins, mapas, veículos, "
        "correção de texturas e criação de diálogos) — sempre com protocolo "
        "e aprovação sua antes de baixar sem licença ou construir.\n"
        "• `/tila acao:pesquisar texto:<o que procurar>`\n"
        "• `/tila acao:direitos texto:<licença, link ou descrição>`\n"
        "• `/tila acao:baixar texto:<url https> protocolo:BBR-TILA-000001`\n"
        "• `/tila acao:montar protocolo:BBR-TILA-000001`\n"
        "• `/tila acao:aprovar protocolo:BBR-TILA-000001 texto:<motivo>`\n"
        "• `/tila acao:recusar protocolo:BBR-TILA-000001 texto:<motivo>`\n"
        "• `/tila acao:construir protocolo:BBR-TILA-000001`\n"
        "• `/tila acao:status` · `/tila acao:historico` · `/tila acao:ajuda`")


def componentes():
    botoes = [("🔎 Pesquisar", "tila:pesquisar"), ("⚖️ Direitos", "tila:direitos"),
              ("📊 Status", "tila:status"), ("❓ Ajuda", "tila:ajuda")]
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": rotulo, "custom_id": cid}
        for rotulo, cid in botoes]}]


def executar(acao, texto="", protocolo="", identidade="", ator=""):
    """Entrada única do /tila. identidade = ID Discord de quem chamou."""
    if not eh_admin_alto(identidade):
        return "🔒 A **TILA** SÓ OBEDECE À ADMINISTRAÇÃO ALTA (PAULO)."
    acao = _norm(acao) or "ajuda"
    ator = ator or f"discord:{identidade}"
    if acao in ("ajuda", "help", ""):
        return texto_ajuda()
    if acao == "status":
        return texto_status()
    if acao == "historico":
        return texto_historico()
    if acao == "pesquisar":
        return pesquisar(texto, ator)
    if acao == "direitos":
        reg = _buscar(protocolo) if protocolo else None
        alvo = (reg["pedido"] + " " + reg["detalhe"]) if reg else texto
        veredito, explicacao = conferir_direitos(alvo)
        codigo = _criar("direitos", alvo, "", veredito, "conferido",
                        explicacao, ator)
        return (f"🧠 **TILA — DIREITOS** `{codigo}`\n"
                f"Veredito: **{veredito}** — {explicacao}")
    if acao == "baixar":
        return baixar(texto, protocolo, ator)
    if acao == "montar":
        return montar(protocolo, ator)
    if acao == "construir":
        return construir(protocolo, ator)
    if acao == "aprovar":
        return decidir(protocolo, True, texto, ator)
    if acao == "recusar":
        return decidir(protocolo, False, texto, ator)
    return texto_ajuda()


def definicao_comando():
    """Definição slash /tila para registrar no Discord."""
    escolhas = [{"name": a, "value": a} for a in (
        "pesquisar", "direitos", "baixar", "montar", "construir",
        "aprovar", "recusar", "status", "historico", "ajuda")]
    # Sem default_member_permissions: a trava Administrator do
    # Discord bloqueava ate o Paulo ("Faltam permissoes", print
    # 2027-01-01). Quem autoriza e o handler, somente pelo ID
    # imutavel do Paulo (eh_admin_alto); outra pessoa que chamar
    # recebe recusa e nada executa.
    return {"name": "tila", "type": 1, "dm_permission": False,
            "description": "Tila: pesquisar, baixar, montar e construir "
                           "(admin alto, com protocolo)",
            "options": [
                {"name": "acao", "description": "O que a Tila faz",
                 "type": 3, "required": True, "choices": escolhas},
                {"name": "texto", "description": "Pesquisa, URL ou motivo",
                 "type": 3, "required": False},
                {"name": "protocolo", "description": "BBR-TILA-000001",
                 "type": 3, "required": False}]}
