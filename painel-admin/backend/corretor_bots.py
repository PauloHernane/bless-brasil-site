#!/usr/bin/env python3
"""CORRETOR DOS BOTS — diagnostico, logs e autocorrecao segura.

Pedido do Paulo: um sistema onde ele mesmo corrige erros de
funcionamento dos bots pelo Discord, sem depender de outra IA.

O que ele faz:
- diagnostica o bot principal e os sistemas-bot (Lari, Guardia, BOT
  MANUTENCAO, manutencao APK/unificada, IA do Discord, Bless News,
  Jornal, redacao, musica, tickets, avisos, cartorio/justica,
  recrutamento, bate-ponto e Testador_Bless);
- confere configuracao sem mostrar segredo (so configurado sim/nao),
  banco/estado gravavel, filas pendentes, comandos registrados,
  permissoes/hierarquia/canais quando o token esta no Render;
- guarda logs e erros sem duplicar (codigo BOT-...), com historico;
- autocorrige SOMENTE a lista segura: reparar schema/checkpoint do
  banco, deduplicar fila de avisos, reprocessar filas idempotentes,
  religar worker parado quando o religador e idempotente, fechar erro
  que o diagnostico provou resolvido e enfileirar correcao COR-...
  para o que e codigo/configuracao;
- codigo, APK, token, intent, cargo e permissao NUNCA mudam sozinhos:
  viram instrucao exata para o Paulo ou correcao na fila segura.

Somente o Paulo (dono) executa pelo Discord. Nada de segredo em log:
token/senha/webhook/IP sao mascarados antes de gravar.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

NOME = "🩺 CORRETOR DOS BOTS"
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("CORRETOR_BOTS_DB",
                              STATE / "corretor-bots.db"))
AUTO = os.environ.get("CORRETOR_BOTS_AUTO", "1") == "1"
INTERVALO_SEG = max(120, int(os.environ.get(
    "CORRETOR_BOTS_INTERVALO_SEG", "300")))
HEARTBEAT_VELHO_SEG = max(300, int(os.environ.get(
    "CORRETOR_BOTS_HEARTBEAT_SEG", "900")))

# Ganchos ligados pelo discord_painel/painel (testaveis, sem circular).
DISCORD_REST = None       # (metodo, caminho, corpo, motivo) -> dados
GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
APP_ID = os.environ.get("DISCORD_APP_ID", "1586886677857837300")
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
AUDITAR = None            # (ator, acao, detalhe)
LOG_ADMIN = None          # (texto) -> canal privado de logs
GUARDIA = None            # manutencao_ia (fila segura COR-...)
FILAS = None              # () -> {nome: quantidade}
PROCESSAR_FILAS = {}      # nome -> () -> resultado (idempotente)
RELIGAR_WORKERS = {}      # nome -> () -> bool (idempotente)
REPARAR_PERMISSOES = None  # () -> texto; so com CONFIRMAR do Paulo
CONECTE_DADOS = None      # () -> dict ia_hub.conectar_todos

# id -> (nome, modulo, funcao de status ou None)
BOTS = {
    "bless_brasil": ("💬 Bot Bless Brasil (principal)", None, None),
    "lari": ("👑 Lari (IA maior)", "lari", "texto_status"),
    "guardia": ("🤖 Bless Guardia", "manutencao_ia", "texto_status"),
    "bot_manutencao": ("🛠️ BOT MANUTENCAO", "bot_manutencao",
                       "texto_status"),
    "apk_manutencao": ("📱 Manutencao do APK", "apk_manutencao",
                       "texto_status"),
    "manutencao_unificada": ("🧭 Manutencao Unificada",
                             "manutencao_unificada", "texto_mapa"),
    "ia_discord": ("🧠 IA do Discord", "ia_discord", "texto_status"),
    "bless_news": ("📺 Bless News", "bless_news", "status"),
    "jornal": ("🗞️ Jornal Bless Brasil", "jornal_bless", "status"),
    "redacao": ("🎙️ Redacao/midias", "midia_publicacao", "status"),
    "musica": ("🎵 Musica Spotify", "musica_discord", "status"),
    "avisos_admin": ("🔔 Avisos da administracao", "avisos_admin",
                     "status"),
    "testador": ("🧪 Testador_Bless", "personagem_testador",
                 "texto_status"),
    "tickets": ("🎫 Tickets jogo/Discord", None, None),
    "cartorio": ("🏛️ Cartorio e Justica", None, None),
    "recrutamento": ("📝 Recrutamento de lideres", None, None),
    "bate_ponto": ("🕐 Bate-ponto", None, None),
    "loja_pix": ("🛒 Loja Pix direto", None, None),
}

COMANDOS_ESSENCIAIS = {
    "menu", "admin-comandos", "conecte", "lari", "ticket", "comprar",
    "cadastro", "guardia", "ponto", "jornal",
}

# variavel -> (rotulo, obrigatoria para o bot responder)
CONFIGS = {
    "DISCORD_BOT_TOKEN": ("Token do bot no Render", True),
    "DISCORD_PUBLIC_KEY": ("Chave publica das interacoes", True),
    "DISCORD_GUILD_ID": ("ID do servidor Discord", False),
    "DISCORD_APP_ID": ("ID do aplicativo Discord", False),
    "DISCORD_OWNER_ID": ("ID do dono (Paulo)", False),
    "OPTIKLINK_API_KEY": ("Ponte da cidade (OptikLink)", False),
    "PAINEL_SENHA_HASH": ("Senha do painel", False),
    "LOJA_PIX_CHAVE": ("Chave Pix direto", False),
    "BLESS_IA_HUB_TOKEN": ("Token do IA Hub", False),
}

_lock = threading.Lock()
_iniciado = False
_ultima_assinatura_auto = ""


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS bot_erros(
      codigo TEXT PRIMARY KEY, chave TEXT UNIQUE, bot TEXT, tipo TEXT,
      titulo TEXT, detalhe TEXT, severidade TEXT,
      status TEXT DEFAULT 'aberto', ocorrencias INTEGER DEFAULT 1,
      primeiro_em INTEGER, ultimo_em INTEGER, resolucao TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS bot_diagnosticos(
      codigo TEXT PRIMARY KEY, quando INTEGER, ator TEXT,
      resumo TEXT, detalhes TEXT);
    CREATE TABLE IF NOT EXISTS bot_correcoes(
      codigo TEXT PRIMARY KEY, erro TEXT, tipo TEXT, descricao TEXT,
      risco TEXT, status TEXT, ator TEXT, criado_em INTEGER,
      atualizado_em INTEGER, resultado TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS bot_logs(
      id INTEGER PRIMARY KEY AUTOINCREMENT, quando INTEGER,
      nivel TEXT, bot TEXT, evento TEXT, detalhe TEXT, ator TEXT);
    CREATE TABLE IF NOT EXISTS bot_heartbeats(
      bot TEXT PRIMARY KEY, quando INTEGER, detalhe TEXT);
    CREATE INDEX IF NOT EXISTS idx_bot_logs_quando
      ON bot_logs(quando DESC);
    CREATE INDEX IF NOT EXISTS idx_bot_erros_status
      ON bot_erros(status, severidade, ultimo_em DESC);
    """)
    return con


def limpar(texto, limite=600):
    """Mascara segredo/IP antes de qualquer log ou resposta."""
    t = str(texto or "")
    t = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]", t)
    t = re.sub(r"(?i)\bBot\s+[A-Za-z0-9._-]{10,}\b", "Bot [oculto]", t)
    t = re.sub(r"(?i)\b(token|senha|password|secret|webhook|chave|"
               r"authorization|api[_ -]?key|cookie)\b\s*[:=]\s*"
               r"(?:Bot\s+)?\S+",
               r"\1=[oculto]", t)
    t = re.sub(r"https://discord(?:app)?\.com/api/webhooks/\S+",
               "[webhook oculto]", t)
    return t.strip()[:limite]


def _slug(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_")[:48]


def bot_id(texto):
    sid = _slug(texto)
    aliases = {
        "bot": "bless_brasil", "principal": "bless_brasil",
        "discord": "bless_brasil", "bless": "bless_brasil",
        "manutencao": "bot_manutencao", "apk": "apk_manutencao",
        "unificada": "manutencao_unificada", "ia": "ia_discord",
        "news": "bless_news", "midias": "redacao",
        "spotify": "musica", "avisos": "avisos_admin",
        "justica": "cartorio", "loja": "loja_pix", "pix": "loja_pix",
        "ponto": "bate_ponto",
    }
    sid = aliases.get(sid, sid)
    if sid not in BOTS:
        raise ValueError("BOT NAO ENCONTRADO. Use um destes: "
                         + ", ".join(BOTS) + ".")
    return sid


def registrar_log(nivel, bot, evento, detalhe="", ator="sistema"):
    agora = int(time.time())
    with _lock, db() as con:
        con.execute(
            "INSERT INTO bot_logs(quando,nivel,bot,evento,detalhe,ator)"
            " VALUES(?,?,?,?,?,?)",
            (agora, str(nivel)[:16], str(bot)[:48],
             limpar(evento, 120), limpar(detalhe, 500),
             str(ator)[:80]))
        # retencao: guarda os ultimos 5000 logs, sem crescer infinito
        con.execute(
            "DELETE FROM bot_logs WHERE id NOT IN "
            "(SELECT id FROM bot_logs ORDER BY id DESC LIMIT 5000)")
    return agora


def heartbeat(bot, detalhe="vivo"):
    try:
        sid = bot_id(bot)
    except ValueError:
        sid = _slug(bot) or "desconhecido"
    with _lock, db() as con:
        con.execute(
            "INSERT INTO bot_heartbeats VALUES(?,?,?) "
            "ON CONFLICT(bot) DO UPDATE SET quando=excluded.quando,"
            "detalhe=excluded.detalhe",
            (sid, int(time.time()), limpar(detalhe, 160)))
    return sid


def classificar(texto):
    """Assinatura conhecida -> (tipo, causa, correcao segura)."""
    t = _slug(texto).replace("_", " ")
    regras = [
        (("discord_bot_token", "sem token", "token ausente",
          "token nao configurado"),
         "configuracao", "Token do bot ausente no Render",
         "Paulo cola DISCORD_BOT_TOKEN direto nas variaveis do "
         "Render (nunca no chat) e reinicia o servico."),
        (("message content", "intent", "gateway op 9", "4014"),
         "configuracao", "MESSAGE CONTENT INTENT desligado",
         "Ligar MESSAGE CONTENT INTENT no app Bless Brasil "
         "(Discord Developers > Bot) e reiniciar o backend."),
        (("assinatura", "public key", "ed25519", "401"),
         "configuracao", "Assinatura das interacoes recusada",
         "Conferir DISCORD_PUBLIC_KEY e a URL de interacoes no "
         "app; nao colar chave no chat."),
        (("missing permissions", "permissao", "403", "hierarquia",
          "cargo abaixo"),
         "permissao", "Bot sem permissao ou cargo abaixo do alvo",
         "Subir o cargo Bless Brasil roleplay para perto do topo "
         "e dar as permissoes do canal/cargo afetado."),
        (("rate limit", "429", "retry_after"),
         "limite", "Limite de requisicoes do Discord",
         "Esperar o retry_after, agrupar mensagens e nao repetir "
         "a mesma chamada em loop."),
        (("timeout", "timed out", "render dormindo", "cold start",
          "nao responde", "sem resposta"),
         "lentidao", "Backend lento/dormindo ou chamada demorada",
         "Responder deferido (pensando) e editar depois; repetir "
         "uma vez apos acordar o Render."),
        (("comando nao registrado", "unknown command",
          "comando ausente", "duplicado"),
         "comandos", "Comando ausente ou duplicado no Discord",
         "Conferir a lista registrada (limite de 100); corrigir "
         "pelo script de configuracao, sem apagar sistema."),
        (("database is locked", "banco travado", "sqlite"),
         "banco", "Banco SQLite travado ou com erro",
         "Checkpoint WAL, fechar conexao antiga e reprocessar a "
         "fila; nunca apagar o banco."),
        (("fila", "pendente", "travado"),
         "fila", "Fila pendente/travada",
         "Reprocessar a fila idempotente uma vez e conferir o "
         "resultado antes de repetir."),
        (("optiklink", "ponte da cidade"),
         "ponte", "Ponte com a cidade falhou",
         "Conferir OptikLink pelo cofre seguro e o log do "
         "servidor; nao colar chave no chat."),
        (("gateway", "websocket", "reconectando"),
         "gateway", "Gateway do Discord reconectando",
         "Conferir token/intents; o loop ja reconecta com espera "
         "crescente sem duplicar punicao."),
        (("voz", "voice", "ffmpeg", "musica"),
         "voz", "Player de voz/musica falhou",
         "Conferir token, dependencias e permissao de voz nas "
         "salas SPOTIFY."),
    ]
    for marcas, tipo, causa, correcao in regras:
        if any(m in t for m in marcas):
            return tipo, causa, correcao
    return ("codigo", "Erro de funcionamento ainda sem assinatura",
            "Registrar log, reproduzir pelo botao de teste e gerar "
            "correcao na fila segura para aprovacao do Paulo.")


def registrar_erro(bot, titulo, detalhe="", severidade="media",
                   tipo=None, ator="sistema", incrementar=True):
    sid = bot_id(bot)
    titulo = limpar(titulo, 160) or "Erro sem titulo"
    detalhe = limpar(detalhe, 500)
    tipo_auto, causa, correcao = classificar(
        f"{titulo} {detalhe}")
    tipo = _slug(tipo) or tipo_auto
    if severidade not in ("baixa", "media", "alta", "critica"):
        severidade = "media"
    chave = hashlib.sha256(
        f"{sid}|{tipo}|{titulo.lower()}".encode()).hexdigest()
    agora = int(time.time())
    with _lock, db() as con:
        row = con.execute("SELECT * FROM bot_erros WHERE chave=?",
                          (chave,)).fetchone()
        if row:
            con.execute(
                "UPDATE bot_erros SET ocorrencias=ocorrencias+?,"
                "ultimo_em=?,detalhe=?,status=CASE WHEN "
                "status='resolvido' THEN 'aberto' ELSE status END "
                "WHERE codigo=?",
                (1 if incrementar or row["status"] == "resolvido"
                 else 0, agora, detalhe, row["codigo"]))
            erro = dict(con.execute(
                "SELECT * FROM bot_erros WHERE codigo=?",
                (row["codigo"],)).fetchone())
            novo = False
        else:
            codigo = "BOT-" + secrets.token_hex(3).upper()
            con.execute(
                "INSERT INTO bot_erros VALUES(?,?,?,?,?,?,?,"
                "'aberto',1,?,?,'')",
                (codigo, chave, sid, tipo, titulo, detalhe,
                 severidade, agora, agora))
            erro = dict(con.execute(
                "SELECT * FROM bot_erros WHERE codigo=?",
                (codigo,)).fetchone())
            novo = True
    if novo or incrementar:
        registrar_log("erro", sid, titulo,
                      f"{erro['codigo']} {causa}. {detalhe}", ator)
    erro["causa"] = causa
    erro["correcao_sugerida"] = correcao
    erro["novo"] = novo
    return erro


def erros_abertos(limite=30):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM bot_erros WHERE status='aberto' ORDER BY "
            "CASE severidade WHEN 'critica' THEN 0 WHEN 'alta' THEN 1 "
            "WHEN 'media' THEN 2 ELSE 3 END, ultimo_em DESC LIMIT ?",
            (limite,))]


def resolver_erro(codigo, resolucao, ator):
    codigo = str(codigo or "").strip().upper()
    with _lock, db() as con:
        cur = con.execute(
            "UPDATE bot_erros SET status='resolvido',resolucao=?,"
            "ultimo_em=? WHERE codigo=? AND status='aberto'",
            (limpar(resolucao, 300), int(time.time()), codigo))
        if not cur.rowcount:
            raise ValueError("ERRO NAO ENCONTRADO OU JA RESOLVIDO.")
        erro = dict(con.execute(
            "SELECT * FROM bot_erros WHERE codigo=?",
            (codigo,)).fetchone())
    registrar_log("ok", erro["bot"], f"Erro {codigo} resolvido",
                  resolucao, ator)
    if AUDITAR:
        AUDITAR(ator, "corretor_bots:resolver", codigo)
    return erro


def _correcao_local(erro, descricao, risco, ator):
    with _lock, db() as con:
        aberta = con.execute(
            "SELECT * FROM bot_correcoes WHERE erro=? AND status NOT "
            "IN ('aplicada','cancelada') ORDER BY criado_em DESC",
            (erro["codigo"],)).fetchone()
        if aberta:
            return dict(aberta), False
        codigo = "CBOT-" + secrets.token_hex(3).upper()
        agora = int(time.time())
        con.execute(
            "INSERT INTO bot_correcoes VALUES(?,?,?,?,?,"
            "'aguardando_aprovacao_paulo',?,?,?,'')",
            (codigo, erro["codigo"], erro["tipo"],
             limpar(descricao, 400), risco, str(ator)[:80],
             agora, agora))
        return dict(con.execute(
            "SELECT * FROM bot_correcoes WHERE codigo=?",
            (codigo,)).fetchone()), True


def enfileirar_correcao(erro, ator):
    """Codigo/config vai para a fila segura da Guardia (COR-...)."""
    _tipo, causa, correcao = classificar(
        f"{erro['titulo']} {erro['detalhe']}")
    descricao = (f"[{BOTS[erro['bot']][0]}] {causa}: {correcao}")
    local, nova = _correcao_local(erro, descricao, "medio", ator)
    cor_guardia = ""
    if GUARDIA is not None:
        try:
            bug, _novo = GUARDIA.registrar_bug(
                "discord", f"Bot: {erro['titulo']}",
                f"{erro['codigo']} {causa}. {erro['detalhe']}",
                erro["severidade"], "corretor dos bots")
            # Reaproveita a fila COR da Guardia sem inventar API nova:
            # o relatorio de entrada nao serve aqui, entao o bug fica
            # registrado e a correcao local CBOT acompanha a aprovacao.
            cor_guardia = bug["codigo"]
        except Exception:
            cor_guardia = ""
    registrar_log("correcao", erro["bot"],
                  f"Correcao {local['codigo']} na fila",
                  descricao + (f" Bug Guardia {cor_guardia}"
                               if cor_guardia else ""), ator)
    return local, nova, cor_guardia


def aprovar_correcao(codigo, ator):
    codigo = str(codigo or "").strip().upper()
    with _lock, db() as con:
        row = con.execute(
            "SELECT * FROM bot_correcoes WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ValueError("CORRECAO CBOT NAO ENCONTRADA.")
        if row["status"] in ("aplicada", "cancelada"):
            raise ValueError("CORRECAO JA ENCERRADA.")
        con.execute(
            "UPDATE bot_correcoes SET status="
            "'aprovada_aguardando_execucao',atualizado_em=?,"
            "resultado=? WHERE codigo=?",
            (int(time.time()), f"aprovada por {ator}"[:160], codigo))
        item = dict(con.execute(
            "SELECT * FROM bot_correcoes WHERE codigo=?",
            (codigo,)).fetchone())
    registrar_log("correcao", "bless_brasil",
                  f"Correcao {codigo} aprovada pelo Paulo",
                  item["descricao"], ator)
    if AUDITAR:
        AUDITAR(ator, "corretor_bots:aprovar", codigo)
    return item


def correcoes_aguardando_aprovacao(limite=5):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM bot_correcoes WHERE "
            "status='aguardando_aprovacao_paulo' "
            "ORDER BY criado_em LIMIT ?", (limite,))]


def recusar_correcao(codigo, ator):
    """Paulo nao aprovou: cancela a correcao CBOT."""
    codigo = str(codigo or "").strip().upper()
    with _lock, db() as con:
        row = con.execute(
            "SELECT * FROM bot_correcoes WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ValueError("CORRECAO CBOT NAO ENCONTRADA.")
        if row["status"] != "aguardando_aprovacao_paulo":
            return dict(row)
        con.execute(
            "UPDATE bot_correcoes SET status='cancelada',"
            "atualizado_em=?,resultado=? WHERE codigo=?",
            (int(time.time()), f"nao aprovada por {ator}"[:160],
             codigo))
        item = dict(con.execute(
            "SELECT * FROM bot_correcoes WHERE codigo=?",
            (codigo,)).fetchone())
    registrar_log("correcao", "bless_brasil",
                  f"Correcao {codigo} nao aprovada pelo Paulo",
                  item["descricao"], ator)
    if AUDITAR:
        AUDITAR(ator, "corretor_bots:recusar", codigo)
    return item


def _configurado(nome):
    return bool(os.environ.get(nome, "").strip())


def _status_modulo(sid):
    _nome, modulo, funcao = BOTS[sid]
    if not modulo:
        return {"estado": "parcial",
                "detalhe": "conferido por filas/configuracao"}
    try:
        mod = __import__(modulo)
        dados = getattr(mod, funcao)() if funcao else {}
        if isinstance(dados, dict):
            texto = json.dumps(dados, ensure_ascii=False)
            estado = "conectado"
            baixo = texto.lower()
            if any(k in baixo for k in (
                    "aguardando", "sem token", "desligado",
                    "erro ao ligar", "reconectando")):
                estado = "parcial"
            return {"estado": estado, "detalhe": limpar(texto, 220),
                    "dados": dados}
        return {"estado": "conectado",
                "detalhe": limpar(str(dados).splitlines()[0]
                                  if str(dados) else "ativo", 180)}
    except Exception as exc:
        return {"estado": "offline",
                "detalhe": f"status falhou ({type(exc).__name__})"}


def _diagnostico_discord(achados):
    """Leitura Discord quando ha token; sem token, instrucao exata."""
    if not _configurado("DISCORD_BOT_TOKEN"):
        achados.append({
            "bot": "bless_brasil", "nivel": "critica",
            "titulo": "Token do bot ausente no Render",
            "detalhe": "Interacoes/botoes podem responder pelo "
                       "backend, mas postar, cargos, canais privados, "
                       "IA de chat e musica ao vivo ficam na fila.",
            "correcao": "Paulo: Render > bless-brasil-painel-admin "
                        "> Environment > DISCORD_BOT_TOKEN (colar "
                        "direto la, nunca no chat) e salvar."})
        return {"token": False}
    if not DISCORD_REST:
        achados.append({
            "bot": "bless_brasil", "nivel": "alta",
            "titulo": "Token presente, ponte REST nao ligada",
            "detalhe": "Backend nao injetou DISCORD_REST no corretor.",
            "correcao": "Ligar corretor_bots.DISCORD_REST no "
                        "discord_painel e publicar o backend."})
        return {"token": True, "rest": False}
    info = {"token": True, "rest": True}
    try:
        me = DISCORD_REST("GET", "/users/@me", None,
                          "Corretor dos Bots diagnostico") or {}
        info["bot"] = me.get("username")
        info["bot_id"] = str(me.get("id") or APP_ID)
    except Exception as exc:
        achados.append({
            "bot": "bless_brasil", "nivel": "critica",
            "titulo": "Discord recusou o bot",
            "detalhe": f"GET /users/@me falhou ({type(exc).__name__})",
            "correcao": "Conferir token/intents no app Bless Brasil "
                        "pelo cofre seguro; nao colar token no chat."})
        return info
    try:
        guild = DISCORD_REST("GET", f"/guilds/{GUILD_ID}", None,
                             "Corretor dos Bots diagnostico") or {}
        info["guild"] = guild.get("name")
        info["dono_confere"] = str(guild.get("owner_id")) == str(OWNER_ID)
        if not info["dono_confere"]:
            achados.append({
                "bot": "bless_brasil", "nivel": "alta",
                "titulo": "Dono configurado nao confere com a guild",
                "detalhe": "Ordens sensiveis podem bloquear o Paulo.",
                "correcao": "Conferir DISCORD_OWNER_ID nas variaveis "
                            "do Render."})
    except Exception as exc:
        achados.append({
            "bot": "bless_brasil", "nivel": "alta",
            "titulo": "Nao consegui ler o servidor Discord",
            "detalhe": type(exc).__name__,
            "correcao": "Conferir se o bot continua no servidor e "
                        "com permissao de leitura."})
    try:
        comandos = DISCORD_REST(
            "GET",
            f"/applications/{APP_ID}/guilds/{GUILD_ID}/commands",
            None, "Corretor dos Bots comandos") or []
        nomes = [str(c.get("name")) for c in comandos]
        info["comandos"] = len(nomes)
        faltando = sorted(COMANDOS_ESSENCIAIS - set(nomes))
        duplicados = sorted({n for n in nomes if nomes.count(n) > 1})
        if faltando:
            achados.append({
                "bot": "bless_brasil", "nivel": "alta",
                "titulo": "Comandos essenciais ausentes",
                "detalhe": ", ".join("/" + n for n in faltando),
                "correcao": "Re-registrar pelo script de configuracao "
                            "respeitando o limite de 100 comandos; "
                            "botoes continuam como caminho principal."})
        if duplicados:
            achados.append({
                "bot": "bless_brasil", "nivel": "media",
                "titulo": "Comandos duplicados",
                "detalhe": ", ".join("/" + n for n in duplicados),
                "correcao": "Remover duplicidade pelo script de "
                            "configuracao, sem apagar sistema."})
        if len(nomes) >= 100:
            info["limite_comandos"] = "100/100 (usar botoes)"
    except Exception as exc:
        achados.append({
            "bot": "bless_brasil", "nivel": "media",
            "titulo": "Nao consegui listar comandos",
            "detalhe": type(exc).__name__,
            "correcao": "Conferir permissao applications.commands do "
                        "bot no servidor."})
    try:
        roles = DISCORD_REST("GET", f"/guilds/{GUILD_ID}/roles", None,
                             "Corretor dos Bots cargos") or []
        channels = DISCORD_REST(
            "GET", f"/guilds/{GUILD_ID}/channels", None,
            "Corretor dos Bots canais") or []
        info["cargos"] = len(roles)
        info["canais"] = len(channels)
        bot_role = next((r for r in roles
                         if str((r.get("tags") or {}).get("bot_id"))
                         == str(info.get("bot_id"))), None)
        if bot_role:
            info["cargo_bot_posicao"] = bot_role.get("position")
            acima = [r.get("name") for r in roles
                     if int(r.get("position", 0))
                     > int(bot_role.get("position", 0))
                     and r.get("name") != "@everyone"]
            info["cargos_acima_do_bot"] = len(acima)
            if acima:
                achados.append({
                    "bot": "bless_brasil", "nivel": "media",
                    "titulo": "Ha cargos acima do bot",
                    "detalhe": f"{len(acima)} cargo(s) acima; o bot "
                               "nao altera cargo igual/acima dele.",
                    "correcao": "Arrastar Bless Brasil roleplay para "
                                "perto do topo, abaixo so do dono."})
        admin = [r.get("name") for r in roles
                 if int(r.get("permissions", 0)) & 8]
        info["cargos_administrador"] = len(admin)
        if admin:
            achados.append({
                "bot": "bless_brasil", "nivel": "media",
                "titulo": "Cargos com Administrador enxergam privado",
                "detalhe": f"{len(admin)} cargo(s) com Administrador; "
                           "canal privado nao esconde deles.",
                "correcao": "Desligar Administrador dos cargos "
                            "antigos sem uso em Configuracoes > "
                            "Cargos."})
    except Exception as exc:
        achados.append({
            "bot": "bless_brasil", "nivel": "media",
            "titulo": "Nao consegui conferir cargos/canais",
            "detalhe": type(exc).__name__,
            "correcao": "Conferir permissoes do bot no servidor."})
    return info


def diagnosticar(ator="sistema", profundo=True, registrar=True):
    """Diagnostico completo; achado vira erro deduplicado BOT-..."""
    achados = []
    heartbeat("bless_brasil", "diagnostico do corretor")
    configs = {}
    for nome, (rotulo, obrigatoria) in CONFIGS.items():
        ok = _configurado(nome)
        configs[nome] = ok
        if obrigatoria and not ok:
            achados.append({
                "bot": "bless_brasil", "nivel": "critica",
                "titulo": f"{rotulo} ausente",
                "detalhe": f"{nome} nao configurado no Render "
                           "(valor nunca mostrado).",
                "correcao": f"Preencher {nome} direto nas variaveis "
                            "do Render, nunca no chat."})
    # estado gravavel + integridade do banco do corretor
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with db() as con:
            integridade = con.execute(
                "PRAGMA integrity_check").fetchone()[0]
        if integridade != "ok":
            achados.append({
                "bot": "bless_brasil", "nivel": "critica",
                "titulo": "Banco do corretor com integridade ruim",
                "detalhe": str(integridade)[:160],
                "correcao": "Nao apagar: backup do arquivo, "
                            "checkpoint e correcao acompanhada."})
    except Exception as exc:
        achados.append({
            "bot": "bless_brasil", "nivel": "critica",
            "titulo": "Estado do backend nao gravavel",
            "detalhe": type(exc).__name__,
            "correcao": "Conferir disco/PAINEL_STATE_DIR no Render; "
                        "filas podem nao persistir em redeploy."})
    bots = {}
    for sid in BOTS:
        st = _status_modulo(sid)
        bots[sid] = st
        if st["estado"] == "offline":
            achados.append({
                "bot": sid, "nivel": "alta",
                "titulo": f"{BOTS[sid][0]} nao respondeu no status",
                "detalhe": st["detalhe"],
                "correcao": "Ver logs do bot e reprocessar fila; "
                            "codigo vai para fila segura."})
    filas = {}
    if FILAS:
        try:
            filas = {str(k): int(v or 0)
                     for k, v in (FILAS() or {}).items()}
            for nome, qtd in filas.items():
                if qtd >= 50:
                    achados.append({
                        "bot": "bless_brasil", "nivel": "media",
                        "titulo": f"Fila grande: {nome}",
                        "detalhe": f"{qtd} item(ns) aguardando.",
                        "correcao": "Autocorrigir seguro reprocessa "
                                    "a fila idempotente uma vez."})
        except Exception as exc:
            achados.append({
                "bot": "bless_brasil", "nivel": "media",
                "titulo": "Nao consegui ler as filas",
                "detalhe": type(exc).__name__,
                "correcao": "Conferir hooks de fila do backend."})
    agora = int(time.time())
    with db() as con:
        beats = {r["bot"]: dict(r) for r in con.execute(
            "SELECT * FROM bot_heartbeats")}
    for sid, beat in beats.items():
        idade = agora - int(beat["quando"])
        if idade > HEARTBEAT_VELHO_SEG and sid in BOTS:
            achados.append({
                "bot": sid, "nivel": "media",
                "titulo": f"{BOTS[sid][0]} sem sinal recente",
                "detalhe": f"Ultimo heartbeat ha {idade // 60} min.",
                "correcao": "Autocorrigir seguro religa worker "
                            "idempotente; se repetir, fila COR."})
    discord = _diagnostico_discord(achados) if profundo else {}
    # registra achados sem duplicar; some do diagnostico != resolvido
    # sozinho (quem resolve e a autocorrecao provada ou o Paulo).
    erros = []
    if registrar:
        vistos = set()
        for a in achados:
            chave = (a["bot"], a["titulo"])
            if chave in vistos:
                continue
            vistos.add(chave)
            erros.append(registrar_erro(
                a["bot"], a["titulo"],
                f"{a['detalhe']} Correcao: {a['correcao']}",
                a["nivel"], ator=ator, incrementar=False))
    resumo = {
        "ok": not any(a["nivel"] in ("critica", "alta")
                      for a in achados),
        "achados": len(achados),
        "criticos": sum(1 for a in achados
                        if a["nivel"] == "critica"),
        "altos": sum(1 for a in achados if a["nivel"] == "alta"),
        "bots": {sid: st["estado"] for sid, st in bots.items()},
        "configs": configs, "filas": filas, "discord": discord,
        "erros_abertos": len(erros_abertos(100)),
    }
    codigo = "DIAG-" + secrets.token_hex(3).upper()
    with _lock, db() as con:
        con.execute(
            "INSERT INTO bot_diagnosticos VALUES(?,?,?,?,?)",
            (codigo, agora, str(ator)[:80],
             limpar(json.dumps(resumo, ensure_ascii=False), 900),
             limpar(json.dumps(achados, ensure_ascii=False), 4000)))
    registrar_log("diagnostico", "bless_brasil",
                  f"Diagnostico {codigo}",
                  f"{len(achados)} achado(s), "
                  f"{resumo['criticos']} critico(s)", ator)
    return {"codigo": codigo, "resumo": resumo,
            "achados": achados, "erros": erros}


def _deduplicar_avisos():
    """Fila de avisos: remove repetida exata, mantem a primeira."""
    try:
        import avisos_admin
        with avisos_admin._LOCK:
            estado = avisos_admin._carregar()
            fila = estado.get("pendentes") or []
            unicas = list(dict.fromkeys(fila))
            removidas = len(fila) - len(unicas)
            if removidas:
                estado["pendentes"] = unicas
                avisos_admin._salvar(estado)
            return removidas
    except Exception:
        return 0


def autocorrigir(ator, confirmar=False, automatico=False):
    """Lista segura. Confirmar libera reparos de permissao/worker."""
    acoes = []
    pendencias = []
    # 1) banco/schema/checkpoint (nao apaga nada)
    try:
        with db() as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            integridade = con.execute(
                "PRAGMA integrity_check").fetchone()[0]
        acoes.append(f"Banco do corretor conferido ({integridade}) "
                     "e checkpoint feito.")
    except Exception as exc:
        pendencias.append(f"Banco: {type(exc).__name__}")
    # 2) deduplicar avisos pendentes
    removidas = _deduplicar_avisos()
    if removidas:
        acoes.append(f"{removidas} aviso(s) duplicado(s) removido(s) "
                     "da fila, sem perder o original.")
    # 3) reprocessar filas idempotentes (uma passada por fila)
    for nome, fn in list(PROCESSAR_FILAS.items()):
        try:
            resultado = fn()
            acoes.append(f"Fila {nome} reprocessada: "
                         f"{limpar(json.dumps(resultado, default=str), 180)}")
            heartbeat("bless_brasil", f"fila {nome} reprocessada")
        except Exception as exc:
            erro = registrar_erro(
                "bless_brasil", f"Fila {nome} falhou ao reprocessar",
                type(exc).__name__, "alta", ator=ator)
            pendencias.append(f"Fila {nome}: {erro['codigo']}")
    # 4) religar workers parados (religador precisa ser idempotente)
    agora = int(time.time())
    with db() as con:
        beats = {r["bot"]: dict(r) for r in con.execute(
            "SELECT * FROM bot_heartbeats")}
    for nome, fn in list(RELIGAR_WORKERS.items()):
        beat = beats.get(nome)
        parado = (not beat or agora - int(beat["quando"])
                  > HEARTBEAT_VELHO_SEG)
        if not parado:
            continue
        if automatico and nome not in ("avisos_admin", "guardia",
                                       "redacao"):
            pendencias.append(
                f"Worker {nome} parado: religar pede CONFIRMAR.")
            continue
        try:
            religou = fn()
            heartbeat(nome, "religado pelo corretor")
            acoes.append(f"Worker {nome} religado/verificado "
                         f"({bool(religou)}).")
        except Exception as exc:
            erro = registrar_erro(
                nome if nome in BOTS else "bless_brasil",
                f"Worker {nome} nao religou", type(exc).__name__,
                "alta", ator=ator)
            pendencias.append(f"Worker {nome}: {erro['codigo']}")
    # 5) permissoes/canais privados: so com CONFIRMAR do Paulo
    if REPARAR_PERMISSOES:
        if confirmar:
            try:
                acoes.append("Permissoes privadas reparadas: "
                             + limpar(REPARAR_PERMISSOES(), 220))
            except Exception as exc:
                pendencias.append(
                    f"Permissoes: {type(exc).__name__}")
        else:
            pendencias.append(
                "Reparar permissoes/canais privados pede CONFIRMAR.")
    # 6) diagnostico pos-correcao: fecha so o que provou resolvido
    diag = diagnosticar(ator=ator, profundo=True, registrar=True)
    titulos_atuais = {(a["bot"], a["titulo"])
                      for a in diag["achados"]}
    resolvidos = []
    for erro in erros_abertos(100):
        if (erro["bot"], erro["titulo"]) not in titulos_atuais:
            # So fecha automaticamente erro de configuracao/fila que
            # sumiu do diagnostico; codigo espera teste do Paulo.
            if erro["tipo"] in ("configuracao", "fila", "limite",
                                "lentidao", "gateway"):
                resolver_erro(
                    erro["codigo"],
                    "Diagnostico pos-autocorrecao nao achou mais "
                    "este erro.", ator)
                resolvidos.append(erro["codigo"])
    if resolvidos:
        acoes.append("Erros provados resolvidos e fechados: "
                     + ", ".join(resolvidos))
    # 7) resto vira correcao na fila segura, sem subir codigo sozinho
    enfileiradas = []
    for erro in erros_abertos(30):
        local, nova, _bug = enfileirar_correcao(erro, ator)
        if nova:
            enfileiradas.append(local["codigo"])
    if enfileiradas:
        acoes.append("Correcoes na fila segura para sua aprovacao: "
                     + ", ".join(enfileiradas))
    for a in diag["achados"]:
        if a["nivel"] in ("critica", "alta"):
            pendencias.append(f"{a['titulo']}: {a['correcao']}")
    registrar_log("autocorrecao", "bless_brasil",
                  "Autocorrecao segura executada",
                  f"{len(acoes)} acao(oes), "
                  f"{len(pendencias)} pendencia(s)", ator)
    if AUDITAR:
        AUDITAR(ator, "corretor_bots:autocorrigir",
                f"confirmar={confirmar} automatico={automatico}")
    if LOG_ADMIN:
        try:
            LOG_ADMIN(f"{NOME} — autocorrecao segura por {ator}: "
                      f"{len(acoes)} acao(oes), "
                      f"{len(pendencias)} pendencia(s).")
        except Exception:
            pass
    linhas = [f"{NOME} — ✅ AUTOCORREÇÃO SEGURA",
              "Só lista segura: nada de código/token/cargo sozinho."]
    linhas += [f"• {a}" for a in acoes[:10]]
    if pendencias:
        linhas.append("⚠️ **Ainda precisa de você/código:**")
        linhas += [f"• {p}" for p in pendencias[:8]]
    else:
        linhas.append("✅ Nenhuma pendência crítica/alta no "
                      "diagnóstico pós-correção.")
    linhas.append(f"Diagnóstico `{diag['codigo']}` · erros abertos "
                  f"**{len(erros_abertos(100))}**.")
    return "\n".join(linhas)[:1950]


def registrar_erro_manual(bot, titulo, detalhe, severidade, ator):
    erro = registrar_erro(bot, titulo, detalhe, severidade, ator=ator)
    local, _nova, _bug = enfileirar_correcao(erro, ator)
    return (f"{NOME} — erro registrado sem duplicar\n"
            f"• `{erro['codigo']}` [{erro['severidade'].upper()}] "
            f"**{erro['titulo']}** ({erro['ocorrencias']}x)\n"
            f"• Bot: {BOTS[erro['bot']][0]}\n"
            f"• Causa provável: {erro['causa']}\n"
            f"• Correção sugerida: {erro['correcao_sugerida']}\n"
            f"• Fila segura: `{local['codigo']}` aguardando sua "
            "aprovação. Toque em AUTOCORRIGIR SEGURO para a lista "
            "segura agora.")[:1950]


def texto_erros(limite=15):
    erros = erros_abertos(limite)
    if not erros:
        return (f"{NOME}\n✅ NENHUM ERRO DE BOT ABERTO AGORA, PAULO.")
    linhas = [f"{NOME} — 🐞 ERROS ABERTOS ({len(erros)})"]
    for e in erros:
        linhas.append(
            f"• `{e['codigo']}` [{e['severidade'].upper()}] "
            f"**{e['titulo']}** — {BOTS[e['bot']][0]} "
            f"({e['ocorrencias']}x)")
    linhas.append("Resolver: botão RESOLVER ERRO com o código, "
                  "depois de testar o bot.")
    return "\n".join(linhas)[:1950]


def texto_logs(limite=15):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM bot_logs ORDER BY id DESC LIMIT ?",
            (limite,))]
    if not rows:
        return f"{NOME} — nenhum log ainda."
    linhas = [f"{NOME} — 📜 LOGS RECENTES (sem segredo)"]
    for r in rows:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(r["quando"]))
        linhas.append(f"• {quando} [{r['nivel']}] {r['bot']}: "
                      f"{r['evento']} — {r['detalhe'][:90]}")
    return "\n".join(linhas)[:1950]


def texto_historico(limite=12):
    with db() as con:
        diags = [dict(r) for r in con.execute(
            "SELECT * FROM bot_diagnosticos ORDER BY quando DESC "
            "LIMIT ?", (limite,))]
        cors = [dict(r) for r in con.execute(
            "SELECT * FROM bot_correcoes ORDER BY criado_em DESC "
            "LIMIT ?", (limite,))]
    linhas = [f"{NOME} — 📜 HISTÓRICO"]
    for d in diags[:6]:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(d["quando"]))
        linhas.append(f"• `{d['codigo']}` {quando} diagnóstico "
                      f"por {d['ator']}")
    for c in cors[:8]:
        linhas.append(f"• `{c['codigo']}` [{c['status']}] "
                      f"{c['descricao'][:100]}")
    if len(linhas) == 1:
        linhas.append("Nada registrado ainda.")
    return "\n".join(linhas)[:1950]


def texto_diagnostico(ator="sistema"):
    diag = diagnosticar(ator=ator, profundo=True, registrar=True)
    r = diag["resumo"]
    linhas = [f"{NOME} — 🔎 DIAGNÓSTICO `{diag['codigo']}`",
              f"Achados: **{r['achados']}** · críticos "
              f"**{r['criticos']}** · altos **{r['altos']}** · "
              f"erros abertos **{r['erros_abertos']}**"]
    estados = r["bots"]
    linhas.append("Bots: " + " · ".join(
        f"{'🟢' if e == 'conectado' else '🟡' if e == 'parcial' else '🔴'} "
        f"{sid}" for sid, e in list(estados.items())[:10]))
    if r["filas"]:
        linhas.append("Filas: " + " · ".join(
            f"{k}={v}" for k, v in r["filas"].items()))
    for a in diag["achados"][:9]:
        linhas.append(f"• [{a['nivel'].upper()}] **{a['titulo']}** "
                      f"— {a['detalhe'][:130]}\n"
                      f"  Correção: {a['correcao'][:150]}")
    if not diag["achados"]:
        linhas.append("✅ Nenhum erro de funcionamento achado agora.")
    linhas.append("Toque em AUTOCORRIGIR SEGURO para a lista segura; "
                  "código/config fica na fila para sua aprovação.")
    return "\n".join(linhas)[:1950]


def texto_status():
    erros = erros_abertos(100)
    with db() as con:
        ultimo = con.execute(
            "SELECT * FROM bot_diagnosticos ORDER BY quando DESC "
            "LIMIT 1").fetchone()
        cors = con.execute(
            "SELECT COUNT(*) c FROM bot_correcoes WHERE status NOT "
            "IN ('aplicada','cancelada')").fetchone()["c"]
        logs = con.execute(
            "SELECT COUNT(*) c FROM bot_logs").fetchone()["c"]
    token = _configurado("DISCORD_BOT_TOKEN")
    return (f"{NOME} — 🔐 SOMENTE O PAULO\n"
            f"• Bots vigiados: **{len(BOTS)}**\n"
            f"• Token do bot no Render: "
            f"**{'SIM' if token else 'NÃO — ações ao vivo na fila'}**\n"
            f"• Erros abertos: **{len(erros)}** · correções na fila: "
            f"**{cors}** · logs guardados: **{logs}**\n"
            f"• Último diagnóstico: "
            f"{ultimo['codigo'] if ultimo else 'ainda não'}\n"
            f"• Autocorreção automática segura: "
            f"**{'ligada' if AUTO else 'desligada'}** "
            f"(a cada {INTERVALO_SEG // 60} min, só lista segura)\n"
            "• Código/token/cargo nunca muda sozinho.")[:1950]


def status():
    with db() as con:
        correcoes = con.execute(
            "SELECT COUNT(*) c FROM bot_correcoes WHERE status NOT "
            "IN ('aplicada','cancelada')").fetchone()["c"]
        logs = con.execute(
            "SELECT COUNT(*) c FROM bot_logs").fetchone()["c"]
    return {"corretor_bots": True,
            "token_configurado": _configurado("DISCORD_BOT_TOKEN"),
            "erros_abertos": len(erros_abertos(100)),
            "correcoes_abertas": correcoes, "logs": logs,
            "bots_vigiados": len(BOTS), "auto_seguro": AUTO}


def componentes():
    def btn(rotulo, cid, estilo=2):
        return {"type": 2, "style": estilo, "label": rotulo[:80],
                "custom_id": cid}
    return [
        {"type": 1, "components": [
            btn("🩺 STATUS DOS BOTS", "corretor:status", 1),
            btn("🔎 DIAGNOSTICAR AGORA", "corretor:diagnosticar"),
            btn("✅ AUTOCORRIGIR SEGURO", "corretor:autocorrigir", 3),
            btn("🐞 ERROS ABERTOS", "corretor:erros")]},
        {"type": 1, "components": [
            btn("➕ REGISTRAR ERRO", "corretor:registrar-erro", 3),
            btn("✔️ RESOLVER ERRO", "corretor:resolver-erro"),
            btn("🛠️ APROVAR CORREÇÃO", "corretor:aprovar-correcao"),
            btn("📜 LOGS", "corretor:logs"),
            btn("📚 HISTÓRICO", "corretor:historico")]},
        {"type": 1, "components": [
            btn("🧭 MANUTENÇÃO UNIFICADA", "unif:status"),
            btn("👑 LARI", "lari:status"),
            btn("🛠️ BOT MANUTENÇÃO", "unif:bot-manutencao")]},
    ]


def iniciar():
    """Monitor leve: diagnostico + autocorrecao so da lista segura."""
    global _iniciado
    if _iniciado or not AUTO:
        return False
    _iniciado = True

    def loop():
        global _ultima_assinatura_auto
        while True:
            try:
                heartbeat("bless_brasil", "monitor do corretor")
                diag = diagnosticar(ator="corretor-automatico",
                                    profundo=False, registrar=True)
                assinatura = hashlib.sha256(json.dumps(
                    [(a["bot"], a["titulo"])
                     for a in diag["achados"]],
                    ensure_ascii=False).encode()).hexdigest()
                # So autocorrige quando o quadro muda, sem loop/spam.
                if assinatura != _ultima_assinatura_auto:
                    _ultima_assinatura_auto = assinatura
                    if diag["achados"]:
                        autocorrigir("corretor-automatico",
                                     confirmar=False,
                                     automatico=True)
                print("[corretor-bots] achados="
                      f"{diag['resumo']['achados']} "
                      f"erros={diag['resumo']['erros_abertos']}",
                      flush=True)
            except Exception as exc:
                print(f"[corretor-bots] erro {type(exc).__name__}",
                      flush=True)
            time.sleep(INTERVALO_SEG)

    threading.Thread(target=loop, daemon=True,
                     name="corretor-bots").start()
    return True
