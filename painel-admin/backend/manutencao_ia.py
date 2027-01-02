#!/usr/bin/env python3
"""BLESS GUARDIA - IA de manutencao da cidade Bless Brasil.

Nome fixo: BLESS GUARDIA (@BLESSGUARDIA). Ela:
- guarda os bugs da cidade num lugar so (relatorios /muse, tickets de
  bug, erros do log do servidor e achados da varredura), sem duplicar;
- procura erros no APK (update.json/download), nas imagens e sons
  (site/stream respondendo) e nos comandos (Discord e log);
- aplica atualizacao automatica SOMENTE com a cidade vazia: anuncia no
  Discord com @here e na cidade 30 segundos antes, confere de novo se
  entrou alguem (se entrou, adia) e so entao reinicia/aplica;
- obedece comandos da administracao de nivel alto no Discord
  (/guardia e botoes na barra de comandos admin).

Seguranca: nada de segredo aqui. Reiniciar exige atualizacao na fila
(colocada pelo fundador) e cidade vazia conferida duas vezes.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

NOME = "🤖 BLESS GUARDIÃ"
APELIDO = "@BLESSGUARDIA"
AVISO_SEG = int(os.environ.get("MANUTENCAO_AVISO_SEG", "30"))
INTERVALO_SEG = int(os.environ.get("MANUTENCAO_INTERVALO_SEG", "60"))
AUTO = os.environ.get("MANUTENCAO_AUTO", "1") == "1"
UPDATE_URL = os.environ.get(
    "APK_UPDATE_URL",
    "https://paulohernane.github.io/bless-brasil-site/update.json")
SITE_URL = os.environ.get(
    "SITE_URL", "https://paulohernane.github.io/bless-brasil-site/")
STREAM_URL = os.environ.get("AUDIOCAST_URL", "http://144.217.64.5:6798/")
BUGS_CHANNEL_ID = os.environ.get("DISCORD_BUGS_CHANNEL_ID", "")
ANUNCIOS_CHANNEL_ID = os.environ.get(
    "DISCORD_ANUNCIOS_CHANNEL_ID", "1586159375544881273")

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("MANUTENCAO_DB", STATE / "manutencao.db"))

# Ganchos ligados pelo discord_painel (evita import circular).
ANUNCIAR_DISCORD = None   # (canal_id, texto) -> bool
ANUNCIAR_CIDADE = None    # (texto) -> dict/bool
JOGADORES_ONLINE = None   # () -> int|None
REINICIAR = None          # (ator) -> dict
COMANDOS_DISCORD = None   # () -> list[str]|None
RELATORIOS = None         # () -> list[dict]
TICKETS_BUG = None        # () -> list[dict]
LOG_SERVIDOR = None       # () -> str

_lock = threading.Lock()
_iniciado = False
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")


def limpar(texto):
    return IP_RE.sub("[ip]", str(texto or ""))[:500]


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS bugs_cidade(
      codigo TEXT PRIMARY KEY, chave TEXT UNIQUE, origem TEXT,
      titulo TEXT, detalhe TEXT, severidade TEXT, local TEXT,
      status TEXT DEFAULT 'aberto', ocorrencias INTEGER DEFAULT 1,
      criado_em INTEGER, atualizado_em INTEGER);
    CREATE TABLE IF NOT EXISTS atualizacoes_fila(
      codigo TEXT PRIMARY KEY, descricao TEXT, status TEXT,
      criado_por TEXT, criado_em INTEGER, anunciado_em INTEGER,
      aplicado_em INTEGER, resultado TEXT);
    CREATE TABLE IF NOT EXISTS varreduras(
      id INTEGER PRIMARY KEY AUTOINCREMENT, quando INTEGER,
      resumo TEXT, achados INTEGER);
    CREATE TABLE IF NOT EXISTS relatorios_automaticos(
      codigo TEXT PRIMARY KEY, assinatura TEXT UNIQUE, tipo TEXT,
      titulo TEXT, diagnostico TEXT, correcao TEXT, severidade TEXT,
      ocorrencias INTEGER DEFAULT 1, criado_em INTEGER,
      atualizado_em INTEGER);
    CREATE TABLE IF NOT EXISTS correcoes_fila(
      codigo TEXT PRIMARY KEY, relatorio TEXT, bug TEXT, tipo TEXT,
      descricao TEXT, risco TEXT, status TEXT, criado_em INTEGER,
      atualizado_em INTEGER, resultado TEXT);
    """)
    return con


def registrar_bug(origem, titulo, detalhe="", severidade="media",
                  local=""):
    titulo = limpar(titulo)[:160] or "Bug sem titulo"
    chave = hashlib.sha256(
        f"{origem}|{titulo.lower()}|{local}".encode()).hexdigest()
    agora = int(time.time())
    with _lock, db() as con:
        row = con.execute("SELECT * FROM bugs_cidade WHERE chave=?",
                          (chave,)).fetchone()
        if row:
            con.execute(
                "UPDATE bugs_cidade SET ocorrencias=ocorrencias+1,"
                " atualizado_em=?, status=CASE WHEN status='resolvido'"
                " THEN 'aberto' ELSE status END WHERE codigo=?",
                (agora, row["codigo"]))
            return dict(con.execute(
                "SELECT * FROM bugs_cidade WHERE codigo=?",
                (row["codigo"],)).fetchone()), False
        codigo = "BUG-" + secrets.token_hex(3).upper()
        con.execute(
            "INSERT INTO bugs_cidade VALUES (?,?,?,?,?,?,?,'aberto',1,?,?)",
            (codigo, chave, origem, titulo, limpar(detalhe),
             severidade if severidade in ("baixa", "media", "alta",
                                          "critica") else "media",
             limpar(local)[:120], agora, agora))
        return dict(con.execute(
            "SELECT * FROM bugs_cidade WHERE codigo=?",
            (codigo,)).fetchone()), True


def bugs_abertos(limite=20):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM bugs_cidade WHERE status='aberto'"
            " ORDER BY CASE severidade WHEN 'critica' THEN 0"
            " WHEN 'alta' THEN 1 WHEN 'media' THEN 2 ELSE 3 END,"
            " atualizado_em DESC LIMIT ?", (limite,))]


def resolver_bug(codigo, ator=""):
    with _lock, db() as con:
        cur = con.execute(
            "UPDATE bugs_cidade SET status='resolvido', atualizado_em=?"
            " WHERE codigo=?", (int(time.time()), str(codigo).upper()))
        return cur.rowcount > 0


def resolver_bug_por_titulo(origem, titulo, local=""):
    """Fecha bug aberto pelo titulo (varredura provou que sumiu)."""
    chave = hashlib.sha256(
        f"{origem}|{str(titulo).lower()}|{local}".encode()).hexdigest()
    with _lock, db() as con:
        cur = con.execute(
            "UPDATE bugs_cidade SET status='resolvido', atualizado_em=?"
            " WHERE chave=? AND status='aberto'",
            (int(time.time()), chave))
        return cur.rowcount > 0


def texto_bugs():
    bugs = bugs_abertos()
    if not bugs:
        return (f"{NOME} ({APELIDO})\n✅ NENHUM BUG ABERTO NA CIDADE "
                "AGORA.")
    linhas = [f"{NOME} ({APELIDO}) — 🐞 BUGS DA CIDADE "
              f"({len(bugs)} ABERTOS)"]
    for b in bugs:
        linhas.append(
            f"• `{b['codigo']}` [{b['severidade'].upper()}] "
            f"{b['titulo']} — {b['origem']}"
            + (f" · {b['local']}" if b["local"] else "")
            + (f" · {b['ocorrencias']}x" if b["ocorrencias"] > 1 else ""))
    return "\n".join(linhas)[:1900]


# ---------------- varredura: APK, imagens, sons, comandos ------------
PADROES_LOG = [
    (r"array index out of bounds|runtime error", "critica",
     "Erro de script no servidor"),
    (r"\[ERROR\]|Error:|failed to load|nao carregou", "alta",
     "Erro no log do servidor"),
    (r"warning.*deprecated|deprecated", "baixa", "Aviso no log"),
]


def analisar_log(texto):
    achados = []
    for padrao, sev, titulo in PADROES_LOG:
        hits = re.findall(padrao, texto or "", re.I)
        if hits:
            achados.append(("log", titulo, f"{len(hits)} ocorrencias",
                            sev, "log.txt"))
    return achados


def analisar_update(dados):
    achados = []
    if not isinstance(dados, dict):
        return [("apk", "update.json do APK invalido", "", "alta", "APK")]
    for campo in ("versionCode", "versionName", "apkUrl"):
        if not dados.get(campo):
            achados.append(("apk", f"update.json sem {campo}", "",
                            "alta", "APK"))
    url = str(dados.get("apkUrl") or "")
    if url and "github.com/PauloHernane/" not in url:
        achados.append(("apk", "APK fora do GitHub oficial", url,
                        "critica", "APK"))
    return achados


def analisar_comandos(nomes):
    achados = []
    if nomes is None:
        return achados
    vistos, dup = set(), set()
    for n in nomes:
        (dup if n in vistos else vistos).add(n)
    for n in sorted(dup):
        achados.append(("comandos", f"Comando duplicado /{n}", "",
                        "media", "Discord"))
    for obrigatorio in ("menu", "admin-comandos", "ticket", "comprar"):
        if obrigatorio not in vistos:
            achados.append(("comandos",
                            f"Comando /{obrigatorio} nao registrado", "",
                            "alta", "Discord"))
    return achados


def _http_ok(url, timeout=8):
    try:
        req = urllib.request.Request(url, method="GET", headers={
            "User-Agent": "BlessGuardia/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get_content_type(), r.read(65536)
    except urllib.error.HTTPError as exc:
        # HTTPError prova que o servico RESPONDEU (ex.: AudioCast
        # devolve 404 na raiz sem faixa tocando). Tratar como
        # "nao responde" gerava bug falso (BUG-45FD27).
        return exc.code, "", str(exc).encode()
    except Exception as exc:
        return None, "", str(exc).encode()


def varredura(buscar_http=True):
    """Procura erros e registra como bugs (sem duplicar)."""
    achados = []
    if LOG_SERVIDOR:
        try:
            achados += analisar_log(LOG_SERVIDOR())
        except Exception:
            pass
    if RELATORIOS:
        try:
            for r in RELATORIOS() or []:
                if str(r.get("Status", "")).lower().startswith("pend"):
                    achados.append((
                        "jogo", str(r.get("Texto") or "Relatorio /muse"),
                        f"Relatorio {r.get('Numero','')} de "
                        f"{r.get('Nome','')}", "media",
                        str(r.get("Zona") or "")))
        except Exception:
            pass
    if TICKETS_BUG:
        try:
            for t in TICKETS_BUG() or []:
                achados.append(("ticket", str(t.get("titulo") or "Bug"),
                                str(t.get("codigo") or ""), "media",
                                "Discord"))
        except Exception:
            pass
    if COMANDOS_DISCORD:
        try:
            achados += analisar_comandos(COMANDOS_DISCORD())
        except Exception:
            pass
    if buscar_http:
        status, _tipo, corpo = _http_ok(UPDATE_URL)
        if status != 200:
            achados.append(("apk", "update.json do APK nao responde",
                            f"HTTP {status}", "alta", "APK"))
        else:
            try:
                achados += analisar_update(json.loads(corpo))
            except Exception:
                achados.append(("apk", "update.json ilegivel", "",
                                "alta", "APK"))
        status, tipo, corpo = _http_ok(SITE_URL)
        if status != 200:
            achados.append(("imagens", "Site/imagens nao respondem",
                            f"HTTP {status}", "media", "Site"))
        elif b"Bless" not in corpo:
            achados.append(("imagens", "Site sem a marca Bless Brasil",
                            "", "media", "Site"))
        status, _tipo, _c = _http_ok(STREAM_URL, timeout=5)
        if status is None or status >= 500:
            achados.append(("sons", "Stream de musica nao responde",
                            f"HTTP {status}" if status else "",
                            "media", "AudioCast"))
        else:
            # Porta respondeu (200 ou 404 na raiz): fecha o bug
            # antigo de falso positivo sem duplicar.
            resolver_bug_por_titulo("sons",
                                    "Stream de musica nao responde",
                                    "AudioCast")
    novos = 0
    for origem, titulo, detalhe, sev, local in achados:
        _bug, novo = registrar_bug(origem, titulo, detalhe, sev, local)
        novos += 1 if novo else 0
    resumo = (f"Varredura {NOME}: {len(achados)} achado(s), "
              f"{novos} novo(s), {len(bugs_abertos(100))} bug(s) "
              "aberto(s).")
    with _lock, db() as con:
        con.execute("INSERT INTO varreduras(quando,resumo,achados)"
                    " VALUES (?,?,?)",
                    (int(time.time()), resumo, len(achados)))
    return {"resumo": resumo, "achados": len(achados), "novos": novos,
            "abertos": len(bugs_abertos(100))}


# ---------------- atualizacao automatica sem jogadores ---------------
def enfileirar_atualizacao(descricao, ator):
    codigo = "ATT-" + secrets.token_hex(3).upper()
    with _lock, db() as con:
        con.execute(
            "INSERT INTO atualizacoes_fila VALUES"
            " (?,?, 'aguardando_cidade_vazia', ?, ?, NULL, NULL, '')",
            (codigo, limpar(descricao)[:300] or "Atualizacao da cidade",
             str(ator)[:80], int(time.time())))
    return codigo


def fila():
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM atualizacoes_fila WHERE status LIKE"
            " 'aguardando%' ORDER BY criado_em")]


def cancelar_atualizacao(codigo):
    with _lock, db() as con:
        cur = con.execute(
            "UPDATE atualizacoes_fila SET status='cancelada'"
            " WHERE codigo=? AND status LIKE 'aguardando%'",
            (str(codigo).upper(),))
        return cur.rowcount > 0


def _anunciar(texto, canal=None):
    ok_discord = ok_cidade = False
    if ANUNCIAR_DISCORD:
        try:
            ok_discord = bool(ANUNCIAR_DISCORD(
                canal or ANUNCIOS_CHANNEL_ID, texto))
        except Exception:
            pass
    if ANUNCIAR_CIDADE:
        try:
            r = ANUNCIAR_CIDADE(limpar(texto.replace("@here", ""))[:160])
            ok_cidade = bool(r.get("ok") if isinstance(r, dict) else r)
        except Exception:
            pass
    return ok_discord, ok_cidade


def processar_fila(dormir=time.sleep):
    """Uma passada: so aplica com cidade vazia, aviso 30s antes."""
    pendentes = fila()
    if not pendentes:
        return {"estado": "fila_vazia"}
    item = pendentes[0]
    online = JOGADORES_ONLINE() if JOGADORES_ONLINE else None
    if online is None:
        return {"estado": "sem_leitura_jogadores",
                "codigo": item["codigo"]}
    if online > 0:
        return {"estado": "aguardando_cidade_vazia",
                "codigo": item["codigo"], "online": online}
    aviso = (f"@here\n{NOME} ({APELIDO})\n"
             f"🔄 **ATUALIZAÇÃO DA CIDADE EM {AVISO_SEG} SEGUNDOS**\n"
             f"{item['descricao']} (`{item['codigo']}`)\n"
             "A cidade está vazia; ninguém será derrubado.")
    _anunciar(aviso)
    with _lock, db() as con:
        con.execute("UPDATE atualizacoes_fila SET anunciado_em=?"
                    " WHERE codigo=?",
                    (int(time.time()), item["codigo"]))
    dormir(AVISO_SEG)
    online = JOGADORES_ONLINE() if JOGADORES_ONLINE else None
    if online is None or online > 0:
        _anunciar(f"@here\n{NOME}: atualização `{item['codigo']}` "
                  "**adiada** — jogador entrou na cidade. "
                  "Ela sai sozinha quando esvaziar.")
        return {"estado": "adiada_jogador_entrou",
                "codigo": item["codigo"], "online": online}
    resultado = "sem gancho de reinicio"
    ok = False
    if REINICIAR:
        r = REINICIAR(f"guardia:{item['codigo']}")
        ok = bool(r.get("ok") if isinstance(r, dict) else r)
        resultado = limpar(r.get("msg") if isinstance(r, dict) else r)
    with _lock, db() as con:
        con.execute(
            "UPDATE atualizacoes_fila SET status=?, aplicado_em=?,"
            " resultado=? WHERE codigo=?",
            ("aplicada" if ok else "falhou", int(time.time()),
             resultado, item["codigo"]))
    _anunciar(f"@here\n{NOME}: atualização `{item['codigo']}` "
              + ("**aplicada** ✅ A cidade já está de volta."
                 if ok else "**falhou** ⚠️ Equipe avisada nos bugs."))
    if not ok:
        registrar_bug("atualizacao",
                      f"Atualizacao {item['codigo']} falhou",
                      resultado, "alta", "Servidor")
    return {"estado": "aplicada" if ok else "falhou",
            "codigo": item["codigo"]}


# -------- relatorio automatico: erro de entrada + bugs gerais -------
# Assinaturas conhecidas do log de entrada do APK (PC/funcao -> causa
# provavel e correcao). Nenhum arquivo do GTA e copiado; correcao de
# codigo/APK nunca e aplicada sozinha: entra na fila e so anda com
# aprovacao do fundador. Correcao segura automatica = registrar,
# deduplicar, anunciar e enfileirar atualizacao com cidade vazia.
ASSINATURAS_ENTRADA = [
    ("0x410588", "CREATE_OBJECT com modelo invalido",
     "Guarda no handler CREATE_OBJECT e modelo dummy seguro."),
    ("0x33be70", "IPL com entidade nula no carregamento do mapa",
     "Dummy enterrado para modelo sem DFF/colisao; nunca retornar nulo."),
    ("0x280934", "Animacao ausente (ped.ifp) derrubando a entrada",
     "Pular arquivo de animacao ausente e proteger RwStream nulo."),
    ("0x619874", "Grupo de animacao do ped vazio sem ped.ifp",
     "Pular SetAnimOffset sem ped.ifp."),
    ("0x4f6ed0", "Modelo sem colisao no renderizador",
     "Nao renderizar modelo sem colModel."),
    ("0x3a15a0", "Modelo sem colisao na camera",
     "Colisao dummy segura para modelo sem .col."),
    ("0x5990a8", "Passos do ped sem associacao de animacao",
     "Pular PlayFootSteps sem associacao valida."),
    ("0x33d25c", "Slot de IPL vazio no streaming do mapa",
     "Validar slot do pool de IPL antes de usar."),
    ("libsamp+0xd7e0c", "Offset de animacao zerado no cliente",
     "Chamar a funcao original do jogo para associacao do clump."),
    ("0x31bf44", "Arquivo de streaming que nao abriu (handle nulo)",
     "Handle nulo vira erro seguro na classe de arquivos."),
    ("0x489444", "Audio de veiculo sem BANKSLOT.DAT",
     "Tabela de volumes propria zerada no modo sem audio seguro."),
]


def analisar_log_entrada(texto):
    """Le o LOG DE ENTRADA do APK e devolve diagnostico estruturado."""
    t = str(texto or "")
    def busca(padrao, grupo=1):
        m = re.search(padrao, t, re.I)
        return m.group(grupo).strip() if m else ""
    info = {
        "versao": busca(r"app:\s*(build_[\w.]+\s*\(\d+\))"),
        "aparelho": busca(r"aparelho:\s*([^|\n]+)"),
        "sinal": busca(r"sinal:\s*(\d+)"),
        "endereco": busca(r"endereco:\s*(0x[0-9a-f]+)"),
        "pc": busca(r"pc:\s*\S+\s*\(([^)]+)\)"),
        "ultimo_arquivo": busca(r"ultimo arquivo:\s*(\S+)"),
        "chegou_login": "showDialog" in t,
        "chegou_cidade": "hideLoadingScreen" in t,
        "faltas": [],
    }
    for rotulo, padrao in [
            ("animacao ped.ifp", r"ped\.ifp=AUSENTE"),
            ("audio BANKSLOT.DAT", r"BANKSLOT\.DAT AUSENTE"),
            ("texdb/samp", r"samp=nenhuma"),
            ("data/numplate.dat", r"numplate\.dat"),
            ("data/paths.dat", r"paths\.dat"),
            ("data/decision.dat", r"decision\.dat")]:
        if re.search(padrao, t):
            info["faltas"].append(rotulo)
    causa = correcao = ""
    for marca, c, corr in ASSINATURAS_ENTRADA:
        if marca.lower() in t.lower():
            causa, correcao = c, corr
            break
    if not causa and info["sinal"]:
        causa = "Queda nativa na entrada (assinatura nova)"
        correcao = ("Identificar a funcao pelo PC, proteger a classe "
                    "inteira e gerar build de teste.")
    if not info["sinal"] and "travou" in t.lower():
        causa = "Travamento sem queda registrada"
        correcao = ("Conferir ultimo marco do log e proteger o "
                    "caminho; pedir foto da tela.")
    info["causa"] = causa or "Sem erro de entrada no log"
    info["correcao"] = correcao or "Nenhuma correcao necessaria."
    info["severidade"] = ("critica" if info["sinal"] else
                          "alta" if causa else "baixa")
    base = info["pc"] or info["causa"]
    info["assinatura"] = hashlib.sha256(
        f"entrada|{base}|{info['endereco']}".encode()).hexdigest()
    return info


def gerar_relatorio_entrada(texto, origem="apk"):
    """Relatorio automatico + bug deduplicado + correcao na fila."""
    info = analisar_log_entrada(texto)
    agora = int(time.time())
    titulo = ("Erro de entrada: " + info["causa"])[:160]
    diagnostico = (
        f"Versao {info['versao'] or '?'} | {info['aparelho'] or '?'} | "
        f"chegou na cidade={info['chegou_cidade']} "
        f"login={info['chegou_login']} | sinal={info['sinal'] or '-'} "
        f"endereco={info['endereco'] or '-'} pc={info['pc'] or '-'} | "
        f"ultimo arquivo={info['ultimo_arquivo'] or '-'} | "
        f"cache faltando: {', '.join(info['faltas']) or 'nada'}")
    bug, _novo = registrar_bug(origem, titulo, diagnostico,
                               info["severidade"], "entrada da cidade")
    with _lock, db() as con:
        row = con.execute(
            "SELECT * FROM relatorios_automaticos WHERE assinatura=?",
            (info["assinatura"],)).fetchone()
        if row:
            con.execute(
                "UPDATE relatorios_automaticos SET ocorrencias="
                "ocorrencias+1, atualizado_em=? WHERE codigo=?",
                (agora, row["codigo"]))
            rel = dict(con.execute(
                "SELECT * FROM relatorios_automaticos WHERE codigo=?",
                (row["codigo"],)).fetchone())
            novo = False
        else:
            codigo = "REL-" + secrets.token_hex(3).upper()
            con.execute(
                "INSERT INTO relatorios_automaticos VALUES"
                " (?,?,?,?,?,?,?,1,?,?)",
                (codigo, info["assinatura"], "entrada", titulo,
                 limpar(diagnostico), limpar(info["correcao"]),
                 info["severidade"], agora, agora))
            rel = dict(con.execute(
                "SELECT * FROM relatorios_automaticos WHERE codigo=?",
                (codigo,)).fetchone())
            novo = True
        cor = con.execute(
            "SELECT * FROM correcoes_fila WHERE relatorio=? AND"
            " status NOT IN ('aplicada','cancelada')",
            (rel["codigo"],)).fetchone()
        if not cor:
            ccodigo = "COR-" + secrets.token_hex(3).upper()
            con.execute(
                "INSERT INTO correcoes_fila VALUES"
                " (?,?,?,?,?,?,'aguardando_aprovacao_fundador',?,?,'')",
                (ccodigo, rel["codigo"], bug["codigo"], "codigo_apk",
                 limpar(info["correcao"]), "medio", agora, agora))
            cor = dict(con.execute(
                "SELECT * FROM correcoes_fila WHERE codigo=?",
                (ccodigo,)).fetchone())
        else:
            cor = dict(cor)
    return {"relatorio": rel, "bug": bug, "correcao": cor,
            "info": info, "novo": novo}


def texto_relatorio_entrada(resultado):
    rel, bug, cor = (resultado["relatorio"], resultado["bug"],
                     resultado["correcao"])
    return (f"{NOME} ({APELIDO}) — 📋 RELATÓRIO AUTOMÁTICO "
            f"`{rel['codigo']}`\n"
            f"🐞 Bug: `{bug['codigo']}` [{rel['severidade'].upper()}] "
            f"{rel['titulo']} ({rel['ocorrencias']}x)\n"
            f"🔎 Diagnóstico: {rel['diagnostico']}\n"
            f"🛠️ Correção proposta: {rel['correcao']}\n"
            f"📥 Fila segura: `{cor['codigo']}` — "
            f"{cor['status'].replace('_', ' ')}. Correção de código "
            "nunca sobe sozinha: fundador aprova, gera build de "
            "teste e só promove depois de entrar na cidade.")


def correcoes_abertas(limite=20):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM correcoes_fila WHERE status NOT IN"
            " ('aplicada','cancelada') ORDER BY criado_em LIMIT ?",
            (limite,))]


def aprovar_correcao(codigo, ator=""):
    """Fundador aprova: atualizacao segura entra na fila da cidade
    vazia; codigo/APK fica aprovado aguardando build de teste."""
    with _lock, db() as con:
        row = con.execute("SELECT * FROM correcoes_fila WHERE codigo=?",
                          (str(codigo).upper(),)).fetchone()
        if not row:
            return None
        if row["status"] != "aguardando_aprovacao_fundador":
            return dict(row)
        novo_status = ("aprovada_aguardando_build"
                       if row["tipo"] in ("codigo_apk", "gamemode")
                       else "aprovada")
        con.execute(
            "UPDATE correcoes_fila SET status=?, atualizado_em=?,"
            " resultado=? WHERE codigo=?",
            (novo_status, int(time.time()),
             f"aprovada por {ator}"[:120], row["codigo"]))
        return dict(con.execute(
            "SELECT * FROM correcoes_fila WHERE codigo=?",
            (row["codigo"],)).fetchone())


def correcoes_aguardando_aprovacao(limite=5):
    """COR-... esperando o Paulo decidir (Aprovar/Nao aprovar)."""
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM correcoes_fila WHERE "
            "status='aguardando_aprovacao_fundador' "
            "ORDER BY criado_em LIMIT ?", (limite,))]


def buscar_correcao(codigo):
    with db() as con:
        row = con.execute(
            "SELECT * FROM correcoes_fila WHERE codigo=?",
            (str(codigo or "").strip().upper(),)).fetchone()
    return dict(row) if row else None


def recusar_correcao(codigo, ator=""):
    """Paulo nao aprovou: cancela a correcao, nada e aplicado."""
    with _lock, db() as con:
        row = con.execute(
            "SELECT * FROM correcoes_fila WHERE codigo=?",
            (str(codigo or "").strip().upper(),)).fetchone()
        if not row:
            return None
        if row["status"] != "aguardando_aprovacao_fundador":
            return dict(row)
        con.execute(
            "UPDATE correcoes_fila SET status='cancelada', "
            "atualizado_em=?, resultado=? WHERE codigo=?",
            (int(time.time()), f"nao aprovada por {ator}"[:120],
             row["codigo"]))
        return dict(con.execute(
            "SELECT * FROM correcoes_fila WHERE codigo=?",
            (row["codigo"],)).fetchone())


def registrar_correcao_pendente(chave, titulo_bug, descricao,
                                tipo="codigo_apk", risco="medio",
                                origem="apk", local="APK",
                                severidade="alta", codigo_forcado=""):
    """Bug + correcao aguardando o Paulo, idempotente pela chave.

    A mesma chave nunca duplica: se ja existe correcao aberta para
    ela, devolve a existente; se o Paulo ja decidiu (aprovada ou
    cancelada), nao recria. Correcao nunca sobe sozinha.
    """
    bug, _novo = registrar_bug(origem, titulo_bug, descricao,
                               severidade, local)
    agora = int(time.time())
    with _lock, db() as con:
        row = con.execute(
            "SELECT * FROM correcoes_fila WHERE relatorio=? "
            "ORDER BY criado_em LIMIT 1", (str(chave)[:80],)).fetchone()
        if row:
            return dict(row), False
        codigo = (str(codigo_forcado).strip().upper()
                  or "COR-" + secrets.token_hex(3).upper())
        con.execute(
            "INSERT INTO correcoes_fila VALUES"
            " (?,?,?,?,?,?,'aguardando_aprovacao_fundador',?,?,'')",
            (codigo, str(chave)[:80], bug["codigo"], tipo,
             limpar(descricao), risco, agora, agora))
        return dict(con.execute(
            "SELECT * FROM correcoes_fila WHERE codigo=?",
            (codigo,)).fetchone()), True


def garantir_correcao_cache_cidade(codigo_forcado=""):
    """Erro atual do Paulo (2027-01-02): APK para em 'Erro ao
    baixar: cache da cidade'. Registra uma unica vez na fila."""
    return registrar_correcao_pendente(
        chave="cache-cidade-2027-01-02",
        titulo_bug="Erro ao baixar cache da cidade no APK",
        descricao=(
            "Corrigir o download da cache da cidade no APK "
            "(com.bless.cidade): conferir link/arquivo da cache, "
            "tamanho e hash no update.json, retomada do download, "
            "espaco e permissao no aparelho e extracao dos "
            "arquivos da cidade, provando o download ponta a "
            "ponta antes de entregar. Nao publicar para jogadores "
            "sem teste de entrada aprovado pelo Paulo."),
        tipo="codigo_apk", risco="medio", origem="apk",
        local="cache da cidade", severidade="alta",
        codigo_forcado=codigo_forcado)


def texto_relatorio_geral():
    bugs = bugs_abertos(100)
    cors = correcoes_abertas(100)
    with db() as con:
        rels = [dict(r) for r in con.execute(
            "SELECT * FROM relatorios_automaticos"
            " ORDER BY atualizado_em DESC LIMIT 10")]
    por_sev = {}
    for b in bugs:
        por_sev[b["severidade"]] = por_sev.get(b["severidade"], 0) + 1
    linhas = [f"{NOME} ({APELIDO}) — 📋 RELATÓRIO GERAL DE BUGS",
              f"🐞 Abertos: **{len(bugs)}** (" +
              ", ".join(f"{k} {v}" for k, v in sorted(por_sev.items()))
              + ")",
              f"🛠️ Correções na fila segura: **{len(cors)}**"]
    for r in rels[:5]:
        linhas.append(f"• `{r['codigo']}` {r['titulo']} "
                      f"({r['ocorrencias']}x)")
    for c in cors[:5]:
        linhas.append(f"• `{c['codigo']}` {c['descricao'][:90]} — "
                      f"{c['status'].replace('_', ' ')}")
    if not bugs and not cors:
        linhas.append("✅ Cidade sem bug aberto e fila limpa.")
    return "\n".join(linhas)[:1900]


def texto_status():
    pendentes = fila()
    online = JOGADORES_ONLINE() if JOGADORES_ONLINE else None
    with db() as con:
        ult = con.execute("SELECT resumo FROM varreduras"
                          " ORDER BY id DESC LIMIT 1").fetchone()
    linhas = [f"{NOME} ({APELIDO}) — IA DE MANUTENÇÃO DA CIDADE",
              f"🐞 Bugs abertos: **{len(bugs_abertos(100))}**",
              f"👥 Jogadores agora: **{online if online is not None else '?'}**",
              f"🔄 Atualizações na fila: **{len(pendentes)}**"
              + ("" if not pendentes else
                 " — " + ", ".join(p["codigo"] for p in pendentes)),
              f"🛠️ Correções aguardando: **{len(correcoes_abertas(100))}**",
              f"⏱️ Aviso antes de atualizar: **{AVISO_SEG}s** no Discord "
              "(@here) e na cidade; só aplica com a cidade vazia."]
    if ult:
        linhas.append("🔎 " + ult["resumo"])
    return "\n".join(linhas)


def componentes():
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "🐞 BUGS DA CIDADE",
         "custom_id": "guardia:bugs"},
        {"type": 2, "style": 2, "label": "🔎 VARREDURA AGORA",
         "custom_id": "guardia:varredura"},
        {"type": 2, "style": 3, "label": "🔄 ATUALIZAR SEM JOGADORES",
         "custom_id": "guardia:atualizar"},
        {"type": 2, "style": 2, "label": "📊 STATUS",
         "custom_id": "guardia:status"}]},
        {"type": 1, "components": [
        {"type": 2, "style": 1, "label": "📋 RELATÓRIO AUTOMÁTICO",
         "custom_id": "guardia:relatorio"},
        {"type": 2, "style": 2, "label": "🛠️ CORREÇÕES NA FILA",
         "custom_id": "guardia:correcoes"}]}]


def iniciar():
    global _iniciado
    if _iniciado or not AUTO:
        return False
    _iniciado = True

    def loop():
        ultima_varredura = 0
        while True:
            try:
                processar_fila()
                if time.time() - ultima_varredura >= int(
                        os.environ.get("MANUTENCAO_VARREDURA_SEG",
                                       "1800")):
                    ultima_varredura = time.time()
                    varredura()
                    print("[guardia] " + texto_relatorio_geral()
                          .replace("\n", " | ")[:300], flush=True)
            except Exception as exc:
                print(f"[guardia] erro {type(exc).__name__}", flush=True)
            time.sleep(max(15, INTERVALO_SEG))

    threading.Thread(target=loop, daemon=True, name="bless-guardia").start()
    return True
