#!/usr/bin/env python3
"""Painel Grau adaptado Bless Brasil (inspirado no genero, identidade Bless).

Sistemas (backend do painel; aplicacao no veiculo/mundo depende do
gamemode consultar as filas, como mecanica/diamantes):
- Garagem Bless: altura, cambagem, rodas, pintura, neon e som, com
  opcoes e precos em R$ do jogo; pedido gera protocolo BBR-GAR-XXXXXX
  na fila PENDENTE_APLICAR e salva a configuracao do veiculo do nick.
- Modo Grau: pontos de manobra (empinar/grau) com anti-fraude no
  servidor: cooldown entre envios, teto por envio calculado da duracao
  (nao confia no numero do cliente), validacao de angulo/velocidade,
  teto diario e chave de idempotencia. Ranking dia/semana/total.
- Encontros: criar/listar/entrar, com foto (URL https) e codigo visual
  curto para divulgar (ex.: BLESS-7K2P).
- Desafios diarios: 3 por dia (rotacao deterministica pela data de
  Brasilia), progresso medido dos dados reais (grau/encontros/garagem)
  e resgate unico por dia gerando recompensa (diamantes ou R$ jogo)
  na fila PENDENTE_ENTREGA para o gamemode/staff entregar.
- Sala privada: criar sala com codigo curto que expira (padrao 2h,
  maximo 24h), entrar pelo codigo, limite de membros e dono.
"""
import hashlib, os, re, secrets, sqlite3, string, threading, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("GRAU_DB_PATH", STATE / "grau_bless.db"))
_trava = threading.Lock()

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Sao_Paulo")
except Exception:  # pragma: no cover
    TZ = timezone(timedelta(hours=-3))

# ---------------- Garagem ----------------
# categoria: (nome, {opcao: (nome_opcao, preco R$ jogo)})
GARAGEM = {
    "altura": ("Altura da suspensao", {
        "original": ("Original", 0), "rebaixada": ("Rebaixada", 900),
        "rosca": ("Rosca regulavel", 1600), "ar": ("Suspensao a ar", 3200),
        "levantada": ("Levantada (off-road)", 1100)}),
    "cambagem": ("Cambagem", {
        "original": ("Original", 0), "leve": ("Cambagem leve", 700),
        "media": ("Cambagem media", 1100), "extrema": ("Cambagem extrema", 1800)}),
    "rodas": ("Rodas", {
        "original": ("Originais", 0), "esportivas": ("Esportivas aro 17", 1000),
        "grandes": ("Aro 20 cromadas", 2200), "offroad": ("Off-road aro 16", 1400),
        "moto_esportiva": ("Rodas moto esportiva", 1200)}),
    "pintura": ("Pintura", {
        "original": ("Original", 0), "solida": ("Cor solida", 500),
        "metalica": ("Metalica/perolizada", 900), "fosca": ("Fosca", 800),
        "camaleao": ("Camaleao (muda de cor)", 2500)}),
    "neon": ("Neon", {
        "nenhum": ("Sem neon", 0), "azul": ("Neon azul", 800),
        "verde": ("Neon verde", 800), "rosa": ("Neon rosa", 800),
        "rgb": ("Neon RGB pulsante", 1600)}),
    "som": ("Som automotivo", {
        "original": ("Original", 0), "caixa": ("Caixa trio", 1200),
        "paredao": ("Paredao de som", 3500), "competicao": ("Som de competicao", 6000)}),
}

# ---------------- Modo Grau (anti-fraude) ----------------
GRAU_COOLDOWN_SEG = int(os.environ.get("GRAU_COOLDOWN_SEG", "20"))
GRAU_TETO_ENVIO = 1000          # pontos maximos por manobra aceita
GRAU_PONTOS_POR_SEG = 25        # teto = duracao_seg * isto
GRAU_TETO_DIA = 20000           # pontos maximos por nick/dia
GRAU_DURACAO_MIN, GRAU_DURACAO_MAX = 3, 120
GRAU_ANGULO_MIN, GRAU_ANGULO_MAX = 15, 80
GRAU_VEL_MAX = 220              # km/h plausivel

# ---------------- Desafios diarios ----------------
# id: (nome, descricao, meta, metrica, recompensa_tipo, recompensa_qtd)
DESAFIOS_POOL = [
    ("grau_1000", "Rei do Grau I", "Some 1.000 pontos no Modo Grau hoje",
     1000, "pontos_grau", "diamantes", 5),
    ("grau_5000", "Rei do Grau II", "Some 5.000 pontos no Modo Grau hoje",
     5000, "pontos_grau", "diamantes", 15),
    ("manobras_10", "Treino pesado", "Faca 10 manobras de grau hoje",
     10, "manobras", "money", 1500),
    ("manobras_25", "Sem cair", "Faca 25 manobras de grau hoje",
     25, "manobras", "money", 3000),
    ("encontro_1", "Presenca confirmada", "Entre em 1 encontro hoje",
     1, "encontros", "money", 1000),
    ("garagem_1", "Visual novo", "Faca 1 pedido na Garagem Bless hoje",
     1, "garagem", "diamantes", 3),
]

SALA_EXPIRA_PADRAO_MIN = 120
SALA_EXPIRA_MAX_MIN = 24 * 60
SALA_CAPACIDADE_MAX = 32
_ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem 0/O/1/I/L


def _con():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH); con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS garagem_pedidos (
        protocolo TEXT PRIMARY KEY, nick TEXT NOT NULL, veiculo TEXT,
        itens TEXT NOT NULL, total INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDENTE_APLICAR',
        criado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS garagem_config (
        nick TEXT NOT NULL, veiculo TEXT NOT NULL, config TEXT NOT NULL,
        atualizado_em INTEGER NOT NULL, PRIMARY KEY (nick, veiculo));
    CREATE TABLE IF NOT EXISTS grau_pontos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT NOT NULL,
        pontos INTEGER NOT NULL, duracao_seg REAL, angulo REAL,
        velocidade REAL, chave TEXT UNIQUE, dia TEXT NOT NULL,
        criado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS encontros (
        codigo TEXT PRIMARY KEY, titulo TEXT NOT NULL, local TEXT,
        descricao TEXT, foto_url TEXT, dono TEXT NOT NULL,
        quando INTEGER NOT NULL, criado_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS encontros_membros (
        codigo TEXT NOT NULL, nick TEXT NOT NULL, entrou_em INTEGER NOT NULL,
        PRIMARY KEY (codigo, nick));
    CREATE TABLE IF NOT EXISTS desafios_resgates (
        nick TEXT NOT NULL, dia TEXT NOT NULL, desafio TEXT NOT NULL,
        protocolo TEXT NOT NULL, criado_em INTEGER NOT NULL,
        PRIMARY KEY (nick, dia, desafio));
    CREATE TABLE IF NOT EXISTS grau_recompensas (
        protocolo TEXT PRIMARY KEY, nick TEXT NOT NULL, tipo TEXT NOT NULL,
        quantidade INTEGER NOT NULL, motivo TEXT,
        status TEXT NOT NULL DEFAULT 'PENDENTE_ENTREGA',
        criado_em INTEGER NOT NULL, entregue_em INTEGER);
    CREATE TABLE IF NOT EXISTS salas_privadas (
        codigo TEXT PRIMARY KEY, nome TEXT NOT NULL, dono TEXT NOT NULL,
        capacidade INTEGER NOT NULL, criado_em INTEGER NOT NULL,
        expira_em INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS salas_membros (
        codigo TEXT NOT NULL, nick TEXT NOT NULL, entrou_em INTEGER NOT NULL,
        PRIMARY KEY (codigo, nick));
    CREATE TABLE IF NOT EXISTS encontros_interesses (
        nick TEXT NOT NULL, encontro TEXT NOT NULL, dia TEXT NOT NULL,
        criado_em INTEGER NOT NULL, PRIMARY KEY (nick, encontro, dia));
    CREATE TABLE IF NOT EXISTS desafios_progresso_apk (
        nick TEXT NOT NULL, dia TEXT NOT NULL, desafio TEXT NOT NULL,
        feito INTEGER NOT NULL, atualizado_em INTEGER NOT NULL,
        PRIMARY KEY (nick, dia, desafio));
    """)
    return con


def _nick(n):
    n = re.sub(r"[^A-Za-z0-9_.\- ]", "", str(n or "")).strip()[:40]
    if not n:
        raise ValueError("informe o nick")
    return n


def _hoje(agora=None):
    return datetime.fromtimestamp(agora or time.time(), TZ).strftime("%Y-%m-%d")


def _protocolo(prefixo):
    alfabeto = string.ascii_uppercase + string.digits
    return prefixo + "".join(secrets.choice(alfabeto) for _ in range(6))


def _codigo_curto(tamanho=6):
    return "".join(secrets.choice(_ALFABETO_CODIGO) for _ in range(tamanho))


# ---------------- Garagem ----------------
def garagem_catalogo(nick=None, veiculo=None):
    dados = {"categorias": [
        {"categoria": k, "nome": v[0],
         "opcoes": [{"opcao": ok, "nome": ov[0], "preco": ov[1]}
                    for ok, ov in v[1].items()]}
        for k, v in GARAGEM.items()],
        "moeda": "R$ jogo",
        # Formato do APK v40 (GET /apk/grau/garagem): lista de veiculos
        # escolhiveis; a tunagem paga continua em "categorias".
        "garagem": [
            {"nome": "Sultan rebaixado",
             "descricao": "Grau e encontro - favorito da cidade"},
            {"nome": "Elegy de drift",
             "descricao": "Curva e manobra no Modo Grau"},
            {"nome": "Buffalo classico",
             "descricao": "Passeio em Brasilia"},
            {"nome": "Moto esportiva",
             "descricao": "Entrega e fuga rapida"},
            {"nome": "Caminhonete de trabalho",
             "descricao": "Servico e carga"}]}
    if nick:
        import json as _json
        with _trava, _con() as con:
            r = con.execute(
                "SELECT config, atualizado_em FROM garagem_config "
                "WHERE nick=? COLLATE NOCASE AND veiculo=?",
                (_nick(nick), str(veiculo or "padrao")[:60])).fetchone()
        dados["config_salva"] = _json.loads(r["config"]) if r else None
    return dados


def garagem_pedido(nick, veiculo="", itens=None):
    """itens: {categoria: opcao}. Cobra so o que nao e original/nenhum."""
    import json as _json
    nick = _nick(nick)
    veiculo = str(veiculo or "padrao")[:60]
    if not isinstance(itens, dict) or not itens:
        raise ValueError("informe os itens da garagem (categoria: opcao)")
    escolhidos, total = {}, 0
    for categoria, opcao in itens.items():
        if categoria not in GARAGEM:
            raise ValueError(f"categoria desconhecida: {categoria}")
        opcoes = GARAGEM[categoria][1]
        if opcao not in opcoes:
            raise ValueError(f"opcao desconhecida em {categoria}: {opcao}")
        escolhidos[categoria] = opcao
        total += opcoes[opcao][1]
    if total <= 0:
        raise ValueError("nenhum item pago escolhido")
    protocolo = _protocolo("BBR-GAR-")
    agora = int(time.time())
    with _trava, _con() as con:
        con.execute("INSERT INTO garagem_pedidos VALUES(?,?,?,?,?,?,?)",
                    (protocolo, nick, veiculo, _json.dumps(escolhidos),
                     total, "PENDENTE_APLICAR", agora))
        # Config salva = merge com a anterior (categorias nao mexidas ficam).
        r = con.execute("SELECT config FROM garagem_config WHERE nick=? "
                        "COLLATE NOCASE AND veiculo=?",
                        (nick, veiculo)).fetchone()
        config = _json.loads(r["config"]) if r else {}
        config.update(escolhidos)
        con.execute("INSERT INTO garagem_config VALUES(?,?,?,?) "
                    "ON CONFLICT(nick,veiculo) DO UPDATE SET "
                    "config=excluded.config, atualizado_em=excluded.atualizado_em",
                    (nick, veiculo, _json.dumps(config), agora))
    return {"protocolo": protocolo, "nick": nick, "veiculo": veiculo,
            "itens": escolhidos, "total": total, "moeda": "R$ jogo",
            "status": "PENDENTE_APLICAR", "config": config,
            "aviso": "Pedido na fila; a Garagem Bless aplica no veiculo "
                     "dentro do jogo (debito pelo gamemode)."}


def garagem_escolher(nick, veiculo=""):
    """Alias APK v40 (POST /apk/grau/garagem/escolher): escolher o
    veiculo da garagem, sem cobranca nem pedido. Salva a escolha na
    config do nick; tunagem paga continua via garagem_pedido."""
    import json as _json
    nick = _nick(nick)
    veiculo = str(veiculo or "").strip()[:60]
    if not veiculo:
        raise ValueError("informe o veiculo")
    agora = int(time.time())
    with _trava, _con() as con:
        r = con.execute("SELECT config FROM garagem_config WHERE nick=? "
                        "COLLATE NOCASE AND veiculo='padrao'",
                        (nick,)).fetchone()
        config = _json.loads(r["config"]) if r else {}
        config["veiculo_escolhido"] = veiculo
        con.execute("INSERT INTO garagem_config VALUES(?,?,?,?) "
                    "ON CONFLICT(nick,veiculo) DO UPDATE SET "
                    "config=excluded.config, "
                    "atualizado_em=excluded.atualizado_em",
                    (nick, "padrao", _json.dumps(config), agora))
    return {"ok": True, "nick": nick, "veiculo": veiculo,
            "config": config,
            "aviso": "Veiculo salvo na garagem; vale na proxima "
                     "entrada na cidade."}


def garagem_fila():
    import json as _json
    with _trava, _con() as con:
        rows = con.execute("SELECT * FROM garagem_pedidos WHERE "
                           "status='PENDENTE_APLICAR' ORDER BY criado_em").fetchall()
    return [{**dict(r), "itens": _json.loads(r["itens"])} for r in rows]


def garagem_marcar_aplicado(protocolo):
    with _trava, _con() as con:
        cur = con.execute("UPDATE garagem_pedidos SET status='APLICADO' "
                          "WHERE protocolo=? AND status='PENDENTE_APLICAR'",
                          (str(protocolo).upper(),))
        return cur.rowcount > 0


# ---------------- Modo Grau ----------------
def grau_registrar_pontos(nick, pontos, duracao_seg=None, angulo=None,
                          velocidade=None, chave=None, agora=None):
    nick = _nick(nick)
    agora = int(agora or time.time())
    try:
        pontos = int(pontos)
        duracao = float(duracao_seg) if duracao_seg is not None else None
        ang = float(angulo) if angulo is not None else None
        vel = float(velocidade) if velocidade is not None else None
    except (TypeError, ValueError):
        raise ValueError("pontos/duracao/angulo/velocidade invalidos")
    if pontos <= 0:
        raise ValueError("pontos devem ser positivos")
    if duracao is None or not (GRAU_DURACAO_MIN <= duracao <= GRAU_DURACAO_MAX):
        raise ValueError(f"duracao_seg obrigatoria entre {GRAU_DURACAO_MIN} "
                         f"e {GRAU_DURACAO_MAX} segundos")
    if ang is not None and not (GRAU_ANGULO_MIN <= ang <= GRAU_ANGULO_MAX):
        raise ValueError(f"angulo fora do plausivel "
                         f"({GRAU_ANGULO_MIN}-{GRAU_ANGULO_MAX} graus)")
    if vel is not None and not (0 <= vel <= GRAU_VEL_MAX):
        raise ValueError(f"velocidade fora do plausivel (0-{GRAU_VEL_MAX} km/h)")
    # Anti-fraude: servidor recalcula o teto; cliente nao dita o placar.
    teto = min(GRAU_TETO_ENVIO, int(duracao * GRAU_PONTOS_POR_SEG))
    aceitos = min(pontos, teto)
    dia = _hoje(agora)
    chave = str(chave)[:80] if chave else None
    with _trava, _con() as con:
        if chave:
            r = con.execute("SELECT pontos FROM grau_pontos WHERE chave=?",
                            (chave,)).fetchone()
            if r:
                return {"ok": True, "duplicado": True, "nick": nick,
                        "pontos_aceitos": r["pontos"]}
        ultimo = con.execute("SELECT MAX(criado_em) m FROM grau_pontos "
                             "WHERE nick=? COLLATE NOCASE", (nick,)).fetchone()["m"]
        if ultimo and agora - ultimo < GRAU_COOLDOWN_SEG:
            raise ValueError(f"cooldown do Modo Grau: aguarde "
                             f"{GRAU_COOLDOWN_SEG - (agora - ultimo)}s")
        hoje = con.execute("SELECT COALESCE(SUM(pontos),0) s FROM grau_pontos "
                           "WHERE nick=? COLLATE NOCASE AND dia=?",
                           (nick, dia)).fetchone()["s"]
        if hoje >= GRAU_TETO_DIA:
            raise ValueError("teto diario de pontos do Modo Grau atingido")
        aceitos = min(aceitos, GRAU_TETO_DIA - hoje)
        con.execute("INSERT INTO grau_pontos(nick,pontos,duracao_seg,angulo,"
                    "velocidade,chave,dia,criado_em) VALUES(?,?,?,?,?,?,?,?)",
                    (nick, aceitos, duracao, ang, vel, chave, dia, agora))
        total_dia = hoje + aceitos
    return {"ok": True, "nick": nick, "pontos_pedidos": pontos,
            "pontos_aceitos": aceitos, "teto_envio": teto,
            "total_dia": total_dia, "cooldown_seg": GRAU_COOLDOWN_SEG}


def grau_ranking(periodo="dia", limite=20, agora=None):
    agora = int(agora or time.time())
    limite = max(1, min(100, int(limite or 20)))
    if periodo == "dia":
        desde = int(datetime.fromtimestamp(agora, TZ)
                    .replace(hour=0, minute=0, second=0).timestamp())
    elif periodo == "semana":
        desde = agora - 7 * 86400
    elif periodo in ("total", "geral"):
        desde, periodo = 0, "total"
    else:
        raise ValueError("periodo invalido: dia, semana ou total")
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT nick, SUM(pontos) pontos, COUNT(*) manobras, "
            "MAX(pontos) melhor FROM grau_pontos WHERE criado_em>=? "
            "GROUP BY nick COLLATE NOCASE ORDER BY pontos DESC LIMIT ?",
            (desde, limite)).fetchall()
    return {"periodo": periodo,
            "ranking": [{"posicao": i + 1, **dict(r)}
                        for i, r in enumerate(rows)]}


# ---------------- Encontros ----------------
def _foto_url(url):
    url = str(url or "").strip()[:500]
    if url and not url.startswith("https://"):
        raise ValueError("foto_url deve ser https://")
    return url or None


def _quando(valor):
    if valor is None or valor == "":
        return int(time.time()) + 3600
    try:
        quando = int(float(valor))
    except (TypeError, ValueError):
        try:
            quando = int(datetime.fromisoformat(
                str(valor).replace("Z", "+00:00")).timestamp())
        except ValueError:
            raise ValueError("quando invalido (epoch ou ISO 8601)")
    if quando < int(time.time()) - 3600 or quando > int(time.time()) + 90 * 86400:
        raise ValueError("quando fora da janela permitida (ate 90 dias)")
    return quando


def encontro_criar(nick, titulo, local="", descricao="", foto_url="",
                   quando=None):
    nick = _nick(nick)
    titulo = str(titulo or "").strip()[:80]
    if len(titulo) < 3:
        raise ValueError("informe o titulo do encontro")
    foto = _foto_url(foto_url)
    quando_ts = _quando(quando)
    agora = int(time.time())
    with _trava, _con() as con:
        for _ in range(20):
            codigo = "BLESS-" + _codigo_curto(4)
            if not con.execute("SELECT 1 FROM encontros WHERE codigo=?",
                               (codigo,)).fetchone():
                break
        con.execute("INSERT INTO encontros VALUES(?,?,?,?,?,?,?,?)",
                    (codigo, titulo, str(local)[:120], str(descricao)[:300],
                     foto, nick, quando_ts, agora))
        con.execute("INSERT OR IGNORE INTO encontros_membros VALUES(?,?,?)",
                    (codigo, nick, agora))
    return {"codigo": codigo, "codigo_visual": codigo, "titulo": titulo,
            "local": str(local)[:120], "foto_url": foto, "dono": nick,
            "quando": quando_ts, "membros": 1,
            "aviso": "Divulgue o codigo visual para a galera entrar."}


def encontro_entrar(nick, codigo):
    nick = _nick(nick)
    codigo = str(codigo or "").strip().upper()
    agora = int(time.time())
    with _trava, _con() as con:
        r = con.execute("SELECT * FROM encontros WHERE codigo=?",
                        (codigo,)).fetchone()
        if not r:
            raise ValueError("encontro nao encontrado")
        cur = con.execute("INSERT OR IGNORE INTO encontros_membros "
                          "VALUES(?,?,?)", (codigo, nick, agora))
        membros = con.execute("SELECT COUNT(*) c FROM encontros_membros "
                              "WHERE codigo=?", (codigo,)).fetchone()["c"]
    return {"codigo": codigo, "titulo": r["titulo"], "local": r["local"],
            "foto_url": r["foto_url"], "quando": r["quando"],
            "membros": membros, "ja_estava": cur.rowcount == 0}


def encontro_interesse(nick, encontro):
    """Alias APK v40 (POST /apk/grau/encontros/interesse): o APK manda
    o titulo do encontro. Se ele existe no painel, entra nele; se nao,
    registra o interesse do dia sem inventar encontro nem progresso."""
    nick = _nick(nick)
    alvo = str(encontro or "").strip()[:80]
    if not alvo:
        raise ValueError("informe o encontro")
    agora = int(time.time())
    with _trava, _con() as con:
        r = con.execute(
            "SELECT codigo FROM encontros WHERE codigo=? OR "
            "titulo=? COLLATE NOCASE ORDER BY quando LIMIT 1",
            (alvo.upper(), alvo)).fetchone()
    if r:
        resultado = encontro_entrar(nick, r["codigo"])
        resultado["interesse"] = True
        resultado["entrou"] = True
        return resultado
    with _trava, _con() as con:
        con.execute("INSERT OR IGNORE INTO encontros_interesses "
                    "VALUES(?,?,?,?)", (nick, alvo, _hoje(agora), agora))
    return {"ok": True, "nick": nick, "encontro": alvo,
            "interesse": True, "entrou": False,
            "aviso": "Interesse registrado; esse encontro ainda nao "
                     "esta criado no painel."}


def encontros_listar(limite=30, agora=None):
    agora = int(agora or time.time())
    limite = max(1, min(100, int(limite or 30)))
    with _trava, _con() as con:
        rows = con.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM encontros_membros m "
            "WHERE m.codigo=e.codigo) membros FROM encontros e "
            "WHERE e.quando>=? ORDER BY e.quando LIMIT ?",
            (agora - 6 * 3600, limite)).fetchall()
    return {"encontros": [{**dict(r), "codigo_visual": r["codigo"]}
                          for r in rows]}


# ---------------- Desafios diarios ----------------
def _desafios_do_dia(dia):
    seed = int(hashlib.sha256(f"bless-desafios-{dia}".encode())
               .hexdigest()[:8], 16)
    pool = list(DESAFIOS_POOL)
    escolhidos = []
    # 1 de pontos, 1 de manobras, 1 social/garagem: variedade garantida.
    grupos = [[d for d in pool if d[4] == "pontos_grau"],
              [d for d in pool if d[4] == "manobras"],
              [d for d in pool if d[4] in ("encontros", "garagem")]]
    for i, grupo in enumerate(grupos):
        escolhidos.append(grupo[(seed >> (i * 5)) % len(grupo)])
    return escolhidos


def _progresso(con, nick, dia, inicio_dia):
    pontos = con.execute("SELECT COALESCE(SUM(pontos),0) s, COUNT(*) c "
                         "FROM grau_pontos WHERE nick=? COLLATE NOCASE "
                         "AND dia=?", (nick, dia)).fetchone()
    encontros = con.execute("SELECT COUNT(*) c FROM encontros_membros "
                            "WHERE nick=? COLLATE NOCASE AND entrou_em>=?",
                            (nick, inicio_dia)).fetchone()["c"]
    garagem = con.execute("SELECT COUNT(*) c FROM garagem_pedidos WHERE "
                          "nick=? COLLATE NOCASE AND criado_em>=?",
                          (nick, inicio_dia)).fetchone()["c"]
    return {"pontos_grau": int(pontos["s"]), "manobras": int(pontos["c"]),
            "encontros": int(encontros), "garagem": int(garagem)}


def desafios_diarios(nick=None, agora=None):
    agora = int(agora or time.time())
    dia = _hoje(agora)
    inicio = int(datetime.fromtimestamp(agora, TZ)
                 .replace(hour=0, minute=0, second=0).timestamp())
    desafios = _desafios_do_dia(dia)
    progresso, resgatados = {}, set()
    if nick:
        nick = _nick(nick)
        with _trava, _con() as con:
            progresso = _progresso(con, nick, dia, inicio)
            resgatados = {r["desafio"] for r in con.execute(
                "SELECT desafio FROM desafios_resgates WHERE nick=? "
                "COLLATE NOCASE AND dia=?", (nick, dia))}
    return {"dia": dia, "desafios": [
        {"desafio": d[0], "nome": d[1], "descricao": d[2], "meta": d[3],
         "metrica": d[4],
         "recompensa": {"tipo": d[5], "quantidade": d[6]},
         "progresso": progresso.get(d[4], 0) if nick else None,
         "concluido": bool(nick and progresso.get(d[4], 0) >= d[3]),
         "resgatado": d[0] in resgatados}
        for d in desafios]}


def desafio_resgatar(nick, desafio, agora=None):
    nick = _nick(nick)
    agora = int(agora or time.time())
    dia = _hoje(agora)
    inicio = int(datetime.fromtimestamp(agora, TZ)
                 .replace(hour=0, minute=0, second=0).timestamp())
    alvo = next((d for d in _desafios_do_dia(dia) if d[0] == desafio), None)
    if not alvo:
        raise ValueError("desafio nao esta ativo hoje")
    protocolo = _protocolo("BBR-DES-")
    with _trava, _con() as con:
        progresso = _progresso(con, nick, dia, inicio)
        if progresso.get(alvo[4], 0) < alvo[3]:
            raise ValueError(f"meta nao atingida: {progresso.get(alvo[4], 0)}"
                             f"/{alvo[3]}")
        try:
            con.execute("INSERT INTO desafios_resgates VALUES(?,?,?,?,?)",
                        (nick, dia, desafio, protocolo, agora))
        except sqlite3.IntegrityError:
            raise ValueError("desafio ja resgatado hoje")
        con.execute("INSERT INTO grau_recompensas VALUES(?,?,?,?,?,?,?,NULL)",
                    (protocolo, nick, alvo[5], alvo[6],
                     f"desafio diario {desafio} ({dia})",
                     "PENDENTE_ENTREGA", agora))
    return {"protocolo": protocolo, "desafio": desafio,
            "recompensa": {"tipo": alvo[5], "quantidade": alvo[6]},
            "status": "PENDENTE_ENTREGA",
            "aviso": "Recompensa na fila; entrega dentro do jogo."}


def desafio_progresso_apk(nick, desafio, agora=None):
    """Alias APK v40 (POST /apk/grau/desafios/progresso): o APK manda
    'nome|dia|true|false' ao marcar o desafio no aparelho. Registra o
    progresso marcado; a recompensa so sai pelo resgate com a meta
    real atingida (anti-fraude do desafio_resgatar continua valendo)."""
    nick = _nick(nick)
    agora = int(agora or time.time())
    dia = _hoje(agora)
    partes = [p.strip() for p in str(desafio or "").split("|")]
    nome = partes[0][:80] if partes else ""
    if not nome:
        raise ValueError("informe o desafio")
    feito = True
    if len(partes) >= 3:
        feito = partes[2].lower() in ("true", "1", "sim", "feito")
    alvo = next((d for d in _desafios_do_dia(dia)
                 if d[0] == nome or d[1].lower() == nome.lower()), None)
    chave = alvo[0] if alvo else nome
    with _trava, _con() as con:
        con.execute("INSERT INTO desafios_progresso_apk VALUES(?,?,?,?,?) "
                    "ON CONFLICT(nick,dia,desafio) DO UPDATE SET "
                    "feito=excluded.feito, "
                    "atualizado_em=excluded.atualizado_em",
                    (nick, dia, chave, 1 if feito else 0, agora))
    resultado = {"ok": True, "nick": nick, "dia": dia,
                 "desafio": chave, "nome": alvo[1] if alvo else nome,
                 "feito": feito, "resgate": None}
    if feito and alvo:
        try:
            resultado["resgate"] = desafio_resgatar(nick, alvo[0], agora)
        except ValueError as exc:
            resultado["aviso"] = ("Progresso registrado; recompensa "
                                  "pendente: " + str(exc))
    elif feito:
        resultado["aviso"] = ("Progresso registrado; desafio fora da "
                              "rotacao de hoje, sem recompensa.")
    return resultado


def recompensas_fila():
    with _trava, _con() as con:
        rows = con.execute("SELECT * FROM grau_recompensas WHERE "
                           "status='PENDENTE_ENTREGA' ORDER BY criado_em").fetchall()
    return [dict(r) for r in rows]


def recompensa_marcar_entregue(protocolo):
    with _trava, _con() as con:
        cur = con.execute("UPDATE grau_recompensas SET status='ENTREGUE', "
                          "entregue_em=? WHERE protocolo=? AND "
                          "status='PENDENTE_ENTREGA'",
                          (int(time.time()), str(protocolo).upper()))
        return cur.rowcount > 0


# ---------------- Sala privada ----------------
def sala_criar(nick, nome="", capacidade=10, expira_min=None):
    nick = _nick(nick)
    nome = str(nome or f"Sala de {nick}").strip()[:60]
    try:
        capacidade = int(capacidade or 10)
        expira_min = int(expira_min or SALA_EXPIRA_PADRAO_MIN)
    except (TypeError, ValueError):
        raise ValueError("capacidade/expira_min invalidos")
    if not (2 <= capacidade <= SALA_CAPACIDADE_MAX):
        raise ValueError(f"capacidade entre 2 e {SALA_CAPACIDADE_MAX}")
    if not (5 <= expira_min <= SALA_EXPIRA_MAX_MIN):
        raise ValueError(f"expira_min entre 5 e {SALA_EXPIRA_MAX_MIN}")
    agora = int(time.time())
    expira = agora + expira_min * 60
    with _trava, _con() as con:
        for _ in range(30):
            codigo = _codigo_curto(6)
            r = con.execute("SELECT expira_em FROM salas_privadas "
                            "WHERE codigo=?", (codigo,)).fetchone()
            if not r or r["expira_em"] < agora:
                break
        con.execute("INSERT OR REPLACE INTO salas_privadas VALUES(?,?,?,?,?,?)",
                    (codigo, nome, nick, capacidade, agora, expira))
        con.execute("DELETE FROM salas_membros WHERE codigo=?", (codigo,))
        con.execute("INSERT INTO salas_membros VALUES(?,?,?)",
                    (codigo, nick, agora))
    return {"codigo": codigo, "nome": nome, "dono": nick,
            "capacidade": capacidade, "membros": [nick],
            "expira_em": expira, "expira_min": expira_min,
            "aviso": "Passe o codigo para quem vai entrar; ele expira."}


def _sala(con, codigo, agora):
    r = con.execute("SELECT * FROM salas_privadas WHERE codigo=?",
                    (codigo,)).fetchone()
    if not r:
        raise ValueError("sala nao encontrada")
    if r["expira_em"] <= agora:
        raise ValueError("codigo da sala expirou; crie uma nova sala")
    return r


def sala_entrar(nick, codigo, agora=None):
    nick = _nick(nick)
    codigo = str(codigo or "").strip().upper()
    agora = int(agora or time.time())
    with _trava, _con() as con:
        r = _sala(con, codigo, agora)
        membros = [m["nick"] for m in con.execute(
            "SELECT nick FROM salas_membros WHERE codigo=? ORDER BY entrou_em, rowid",
            (codigo,))]
        if nick.lower() not in [m.lower() for m in membros]:
            if len(membros) >= r["capacidade"]:
                raise ValueError("sala cheia")
            con.execute("INSERT INTO salas_membros VALUES(?,?,?)",
                        (codigo, nick, agora))
            membros.append(nick)
    return {"codigo": codigo, "nome": r["nome"], "dono": r["dono"],
            "capacidade": r["capacidade"], "membros": membros,
            "expira_em": r["expira_em"]}


def sala_info(codigo, agora=None):
    codigo = str(codigo or "").strip().upper()
    agora = int(agora or time.time())
    with _trava, _con() as con:
        r = _sala(con, codigo, agora)
        membros = [m["nick"] for m in con.execute(
            "SELECT nick FROM salas_membros WHERE codigo=? ORDER BY entrou_em, rowid",
            (codigo,))]
    return {"codigo": codigo, "nome": r["nome"], "dono": r["dono"],
            "capacidade": r["capacidade"], "membros": membros,
            "expira_em": r["expira_em"],
            "restam_seg": r["expira_em"] - agora}
