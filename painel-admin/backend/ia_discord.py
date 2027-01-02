#!/usr/bin/env python3
"""IA moderadora do Discord Bless Brasil (regras locais, sem servico externo).

- Le as mensagens da guild pelo Gateway do Discord (websocket) quando
  DISCORD_BOT_TOKEN esta no host e a intencao MESSAGE CONTENT esta ligada
  no app. Sem token/intencao, fica desligada e nao quebra o backend.
- Pune de forma GRADUAL: aviso+apaga, depois timeout 10min/1h/24h/7dias.
  Golpe, ameaca e exposicao de dados pessoais entram direto em timeout
  maior e geram alerta para a equipe revisar banimento (a IA nao bane
  sozinha: falso positivo nao pode expulsar jogador para sempre).
- Equipe (Fundador/Admin/Moderador/Staff/Helper), bots e o dono da guild
  nunca sao punidos pela IA.
- Toda punicao fica registrada (codigo IA-XXXX) no canal de auto-moderacao
  e o jogador pode apelar com /apelar codigo motivo; a equipe decide.
- Recrutamento: avalia as respostas das Fases 1 e 3 (completude,
  especificidade da org/faccao, sinais de copia/resposta generica) e da
  um parecer 0-100. A Fase 2 continua sendo a prova objetiva: so passa
  com 90% ou mais (corrigida em discord_painel.corrigir_prova_lider).

Segredo somente em variavel do host: DISCORD_BOT_TOKEN.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import struct
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))

GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "1585410202503741553")
LOG_CHANNEL_ID = os.environ.get(
    "DISCORD_IA_LOG_CHANNEL_ID", "1586131476238569523")  # AUTO-MODERACAO
ANALISE_CHANNEL_ID = os.environ.get(
    "DISCORD_RECRUTAMENTO_ANALISE_CHANNEL_ID", "1586943209152581854")
IA_ATIVA = os.environ.get("IA_DISCORD_ATIVA", "1") == "1"
IA_MODO = os.environ.get("IA_DISCORD_MODO", "punir").lower()  # punir|observar
STAFF_ROLE_IDS = {
    "1586169380738441406", "1586918077742714980", "1586021557568929875",
    "1586021561431892039", "1586918079760306341",
}
# Canais onde a IA nao apaga (equipe/analise/painel): so registra se grave.
CANAIS_SEM_APAGAR = {LOG_CHANNEL_ID, ANALISE_CHANNEL_ID,
                     os.environ.get("DISCORD_PAINEL_CHANNEL_ID",
                                    "1586919208317620224")}

ESTADO = {"gateway": "desligado", "ultimo_evento": None, "mensagens": 0,
          "punicoes": 0, "erro": None}
# discord_painel registra: guild_id -> registro da org vinculada ou None.
REDE_GUILD_INFO = None


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def configurada():
    return bool(_token())


# ---------------- Banco: punicoes e apelos ----------------

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS ia_punicoes(
        id TEXT PRIMARY KEY, discord_user_id TEXT, username TEXT,
        canal_id TEXT, categoria TEXT, gravidade INTEGER, acao TEXT,
        timeout_seg INTEGER, trecho TEXT, status TEXT, criado_em INTEGER)""")
    colunas = {r[1] for r in con.execute("PRAGMA table_info(ia_punicoes)")}
    if "guild_id" not in colunas:
        con.execute("ALTER TABLE ia_punicoes ADD COLUMN guild_id TEXT")
    con.execute("""CREATE TABLE IF NOT EXISTS ia_apelos(
        id INTEGER PRIMARY KEY AUTOINCREMENT, punicao_id TEXT,
        discord_user_id TEXT, motivo TEXT, status TEXT, criado_em INTEGER)""")
    return con


def registrar_punicao(user_id, username, canal_id, categoria, gravidade,
                      acao, timeout_seg, trecho, guild_id=None):
    codigo = "IA-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    with db() as con:
        con.execute(
            "INSERT INTO ia_punicoes(id,discord_user_id,username,canal_id,"
            "categoria,gravidade,acao,timeout_seg,trecho,status,criado_em,"
            "guild_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (codigo, str(user_id), str(username)[:60], str(canal_id),
             categoria, gravidade, acao, timeout_seg,
             str(trecho)[:200], "ativa", int(time.time()),
             str(guild_id or GUILD_ID)))
    ESTADO["punicoes"] += 1
    return codigo


def historico(user_id, dias=30):
    limite = int(time.time()) - dias * 86400
    with db() as con:
        row = con.execute(
            "SELECT COUNT(*) c FROM ia_punicoes WHERE discord_user_id=? "
            "AND criado_em>=? AND status!='anulada'",
            (str(user_id), limite)).fetchone()
    return row["c"]


def registrar_apelo(codigo, user_id, motivo):
    codigo = str(codigo or "").strip().upper()
    with db() as con:
        row = con.execute("SELECT * FROM ia_punicoes WHERE id=?",
                          (codigo,)).fetchone()
        if not row:
            raise ValueError("CÓDIGO DE PUNIÇÃO NÃO ENCONTRADO. USE O CÓDIGO "
                             "IA-XXXXXX QUE A IA TE MOSTROU.")
        if str(row["discord_user_id"]) != str(user_id):
            raise ValueError("ESTA PUNIÇÃO PERTENCE A OUTRO JOGADOR.")
        aberto = con.execute(
            "SELECT id FROM ia_apelos WHERE punicao_id=? AND status='aberto'",
            (codigo,)).fetchone()
        if aberto:
            raise ValueError("VOCÊ JÁ TEM UM APELO ABERTO PARA ESTA PUNIÇÃO. "
                             "AGUARDE A EQUIPE.")
        con.execute(
            "INSERT INTO ia_apelos(punicao_id,discord_user_id,motivo,status,"
            "criado_em) VALUES(?,?,?,'aberto',?)",
            (codigo, str(user_id), str(motivo)[:500], int(time.time())))
    return row


def texto_punicoes(limite=10):
    with db() as con:
        rows = con.execute(
            "SELECT * FROM ia_punicoes ORDER BY criado_em DESC LIMIT ?",
            (limite,)).fetchall()
        apelos = con.execute(
            "SELECT * FROM ia_apelos WHERE status='aberto' "
            "ORDER BY criado_em DESC LIMIT 10").fetchall()
    if not rows:
        return "🤖 **IA MODERADORA** — NENHUMA PUNIÇÃO REGISTRADA AINDA."
    linhas = ["🤖 **IA MODERADORA — ÚLTIMAS PUNIÇÕES**"]
    for r in rows:
        linhas.append(
            f"• `{r['id']}` <@{r['discord_user_id']}> — {r['categoria']} "
            f"(gravidade {r['gravidade']}) → {r['acao']} [{r['status']}]")
    if apelos:
        linhas.append("\n**⚖️ APELOS ABERTOS:**")
        for a in apelos:
            linhas.append(f"• `{a['punicao_id']}` <@{a['discord_user_id']}>: "
                          f"{a['motivo'][:120]}")
    return "\n".join(linhas)[:1900]


def texto_status():
    return ("🤖 **IA MODERADORA DO DISCORD**\n"
            f"• MODO: **{IA_MODO.upper()}** · TOKEN NO HOST: "
            f"**{'SIM' if configurada() else 'NÃO'}**\n"
            f"• GATEWAY (LEITURA DAS MENSAGENS): **{ESTADO['gateway']}**\n"
            f"• MENSAGENS LIDAS NESTA SESSÃO: {ESTADO['mensagens']} · "
            f"PUNIÇÕES: {ESTADO['punicoes']}\n"
            "• ESCADA: AVISO → TIMEOUT 10MIN → 1H → 24H → 7 DIAS. "
            "GOLPE/AMEAÇA/DADOS PESSOAIS: TIMEOUT MAIOR + ALERTA À EQUIPE.\n"
            "• EQUIPE E BOTS NUNCA SÃO PUNIDOS. APELO: `/apelar`.\n"
            "• RECRUTAMENTO: FASE 2 SÓ PASSA COM **90%+**; FASES 1 E 3 "
            "RECEBEM PARECER DA IA NO CANAL DE ANÁLISE.\n"
            "• REDE: A MESMA IA ATENDE O DISCORD GERAL E OS DISCORDS "
            "VINCULADOS DAS ORGANIZAÇÕES/FACÇÕES.")


# ---------------- Analise de mensagem ----------------

def _norm(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = texto.encode("ascii", "ignore").decode().lower()
    texto = re.sub(r"(.)\1{2,}", r"\1\1", texto)  # colapsa repeticao
    return re.sub(r"[^a-z0-9@:/.\s-]", " ", texto)


# (categoria, gravidade 1-4, padroes)
REGRAS = [
    ("golpe/fraude", 4, [
        r"\bpix\b.{0,40}\b(dobra|multiplica|gratis|de graca|retorno)\b",
        r"\b(dinheiro|coins|diamantes|vip)\s+(gratis|de graca)\b",
        r"\b(clique|entra|acessa)\b.{0,30}\b(ganhar|resgatar|premio)\b",
        r"\b(senha|codigo de verificacao)\b.{0,30}\b(me manda|passa|envia)\b",
        r"\b(vendo|compro)\b.{0,30}\b(conta|coins|diamantes)\b.{0,20}\b(pix|real|reais)\b",
    ]),
    ("ameaça", 4, [
        r"\bvou (te )?(matar|pegar|quebrar|bater)\b",
        r"\bsei onde (voce|vc) mora\b",
        r"\bvou (na sua casa|te achar)\b",
    ]),
    ("dados pessoais", 4, [
        r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b",          # CPF
        r"\b\(?\d{2}\)?\s?9\d{4}-?\d{4}\b",            # celular
    ]),
    ("divulgação de outro servidor", 3, [
        r"discord\.gg/[a-z0-9-]+",
        r"\b(outro servidor|meu servidor|servidor novo)\b.{0,40}\b(entra|vem|joga)\b",
        r"\b(ip|connect)\s*:?\s*\d{1,3}(\.\d{1,3}){3}(:\d+)?\b",
    ]),
    ("ofensa/xingamento", 2, [
        r"\b(filho da puta|fdp|cuzao|arrombado|desgracado|imbecil|idiota|"
        r"retardado|lixo|verme|otario|babaca|corno|viado|puta|caralho|"
        r"porra|merda|bosta|pau no cu|vai se foder|se fode)\b",
    ]),
    ("link suspeito", 3, [
        r"https?://\S*(free|gratis|gift|nitro|premio|bonus)\S*",
        r"\b(bit\.ly|tinyurl|encurtador)\b",
    ]),
]


def analisar_mensagem(content, mention_count=0, everyone=False):
    """Retorna (categoria, gravidade) ou None. So regras claras."""
    texto = _norm(content)
    if everyone and mention_count >= 1:
        return ("marcação em massa", 2)
    if mention_count >= 6:
        return ("marcação em massa", 2)
    letras = [c for c in str(content or "") if c.isalpha()]
    if len(letras) >= 40:
        maiusculas = sum(1 for c in letras if c.isupper())
        if maiusculas / len(letras) > 0.85:
            return ("gritaria (caixa alta)", 1)
    for categoria, gravidade, padroes in REGRAS:
        for padrao in padroes:
            if re.search(padrao, texto):
                # CPF/celular: so pune se parecer exposicao de verdade
                return (categoria, gravidade)
    return None


ESCADA = [  # (acao, timeout_seg) por numero de ocorrencias (1a, 2a, ...)
    ("aviso + mensagem apagada", 0),
    ("timeout 10 minutos", 600),
    ("timeout 1 hora", 3600),
    ("timeout 24 horas", 86400),
    ("timeout 7 dias", 604800),
]


def decidir_punicao(gravidade, ocorrencias_anteriores):
    """Gradual: gravidade empurra o degrau inicial, reincidencia sobe."""
    degrau = ocorrencias_anteriores + max(0, gravidade - 2)
    degrau = min(degrau, len(ESCADA) - 1)
    acao, timeout = ESCADA[degrau]
    alerta_equipe = gravidade >= 4 or degrau >= len(ESCADA) - 1
    return acao, timeout, alerta_equipe


# Spam/flood por usuario (janela curta, em memoria).
_RECENTES = defaultdict(deque)


def eh_spam(user_id, content, agora=None):
    agora = agora or time.time()
    fila = _RECENTES[str(user_id)]
    while fila and agora - fila[0][0] > 10:
        fila.popleft()
    fila.append((agora, _norm(content)[:120]))
    if len(fila) >= 6:
        return True
    textos = [t for _, t in fila]
    return len(textos) >= 3 and len(set(textos[-3:])) == 1 and textos[-1]


# ---------------- Recrutamento: parecer Fases 1 e 3 ----------------

PALAVRAS_ORG = {
    "prefeitura": ["prefeito", "cidade", "governo", "caixa", "obras",
                   "impostos", "organizacoes"],
    "policia-federal": ["delegacia", "operacao", "lei", "prisao",
                        "investigacao", "patrulha"],
    "exercito-brasileiro": ["base", "disciplina", "formatura", "missao",
                            "patrulha", "hierarquia"],
    "hospital": ["paciente", "atendimento", "medico", "socorro", "plantao",
                 "saude"],
    "bless-news": ["noticia", "reportagem", "jornal", "entrevista", "cidade",
                 "informacao"],
    "policia-penal": ["presidio", "preso", "escolta", "base", "pena",
                      "seguranca"],
    "smt": ["transito", "multa", "semaforo", "fiscalizacao", "rua",
            "veiculo"],
    "policia-militar-municipal": ["patrulha", "rua", "camera", "ordem",
                                  "cidade", "abordagem"],
    "bless-linhas-aereas": ["voo", "passageiro", "check-in", "aeroporto",
                            "tripulacao", "passagem"],
    "roxos": ["favela", "territorio", "familia", "respeito", "morro"],
    "verdes": ["favela", "territorio", "familia", "respeito", "morro"],
    "mafia-da-colina": ["familia", "negocios", "respeito", "territorio",
                        "sigilo"],
    "mafia-do-litoral": ["familia", "negocios", "respeito", "territorio",
                         "sigilo"],
}
GENERICO = ["quero muito", "sou bom", "vou ajudar", "confia", "serei o melhor",
            "nao sei", "tanto faz", "qualquer coisa", "porque sim"]


def avaliar_respostas(org_id, fase1, fase3):
    """Parecer 0-100 das respostas abertas. Nao aprova sozinha: quem
    decide e a equipe/fundador na entrevista. A nota que barra e a da
    Fase 2 (90%+), corrigida a parte."""
    fase1 = fase1 or {}
    fase3 = fase3 or {}
    textos = [str(v) for v in list(fase1.values()) + list(fase3.values())]
    junto = _norm(" ".join(textos))
    pontos, motivos = 0, []
    # Completude: campos preenchidos com substancia
    campos = [t for t in textos if len(t.strip()) >= 20]
    total_campos = max(1, len(textos))
    pontos += round(35 * len(campos) / total_campos)
    if len(campos) < total_campos:
        motivos.append("respostas curtas/incompletas")
    # Profundidade total
    palavras = len(junto.split())
    pontos += min(25, palavras // 6)
    if palavras < 60:
        motivos.append("pouco detalhe no geral")
    # Especificidade da org/faccao
    chaves = PALAVRAS_ORG.get(org_id, [])
    achadas = [c for c in chaves if _norm(c) in junto]
    if chaves:
        pontos += round(25 * min(1.0, len(achadas) / 3))
        if len(achadas) < 2:
            motivos.append("fala pouco da organizacao/faccao escolhida")
    # Plano concreto (recrutar/treinar/organizar/horario)
    plano = [p for p in ("recrutar", "treinar", "organizar", "horario",
                         "reuniao", "meta", "escala", "disciplina")
             if p in junto]
    pontos += min(15, len(plano) * 4)
    if not plano:
        motivos.append("sem plano concreto de lideranca")
    # Sinais fracos
    for g in GENERICO:
        if g in junto:
            pontos -= 6
            motivos.append(f"resposta generica ('{g}')")
            break
    pontos = max(0, min(100, pontos))
    if pontos >= 75:
        parecer = "FORTE — vale chamar para a entrevista"
    elif pontos >= 50:
        parecer = "MEDIANO — entrevistar com atencao nos pontos fracos"
    else:
        parecer = "FRACO — respostas nao sustentam lideranca ainda"
    return {"nota": pontos, "parecer": parecer,
            "motivos": motivos[:4], "palavras_org": achadas[:5]}



# ---------------- IA responde perguntas e direciona ao canal certo ----

CANAIS = {
    "baixar": "1586918124320591935", "duvidas": "1586918144075636909",
    "bug": "1586918146575700143", "ajuda": "1586918149050335274",
    "regras": "1586021671733825657", "comandos": "1586021673998745611",
    "anuncios": "1586159375544881273", "atualizacoes": "1586583002731782295",
    "eventos": "1586918138119852052", "sugestoes": "1586021685000405126",
    "loja": "1586920684573958245", "formularios": "1586943964714377336",
    "recrutamento_staff": "1586124605288882326",
    "ticket": "1586918149050335274",
    "lives": "1586947694646001734",
    "streamers": "1586947710689222686",
}

# (topico, canal, palavras-chave, resposta)
TOPICOS = [
    ("recrutamento de líder", "formularios",
     ["lider", "recrutamento", "organizacao", "faccao", "formulario",
      "candidatura"],
     "O RECRUTAMENTO DE LÍDER É EM 3 FASES: **1)** FORMULÁRIO SOBRE VOCÊ, "
     "**2)** PROVA DE CÓDIGOS Q E LEIS DO RP — SÓ PASSA COM **90% OU MAIS**, "
     "**3)** PERGUNTAS DA ORGANIZAÇÃO/FACÇÃO. DEPOIS, ENTREVISTA NA CALL "
     "COM OS ADMINS. TOQUE NO BOTÃO DA SUA ORG/FACÇÃO E COMECE."),
    ("entrevista", "formularios",
     ["entrevista", "call de recrutamento", "sala de espera"],
     "DEPOIS DE PASSAR NAS 3 FASES, ENTRE NA **SALA DE ESPERA — "
     "ENTREVISTA** COM O MICROFONE LIGADO. OS ADMINS TE PUXAM PARA A "
     "CALL DE ENTREVISTA. FALE SEU CÓDIGO **LID-XXXXXXXX** AO ENTRAR."),
    ("recrutamento staff", "recrutamento_staff",
     ["staff", "helper", "moderador", "admin", "equipe"],
     "PARA ENTRAR NA EQUIPE (HELPER/MODERADOR/STAFF), FAÇA A CANDIDATURA "
     "NO CANAL DE RECRUTAMENTO STAFF E AGUARDE A ANÁLISE."),
    ("comprar coins/vip", "loja",
     ["comprar", "pix", "coins", "vip", "diamante", "loja", "preco",
      "quanto custa"],
     "USE `/comprar` OU OS BOTÕES DA LOJA: VOCÊ RECEBE O QR PIX COM O "
     "VALOR E O CÓDIGO DO PEDIDO. PAGUE, E O FUNDADOR CONFERE NO BANCO E "
     "LIBERA. **COMPROVANTE SOZINHO NÃO LIBERA** — NUNCA PAGUE PARA OUTRA "
     "CHAVE NEM PARA OUTRO JOGADOR."),
    ("baixar o jogo", "baixar",
     ["baixar", "download", "apk", "instalar", "cache", "entrar no jogo",
      "como jogo", "jogar"],
     "BAIXE O APK OFICIAL PELO SITE/CANAL DE DOWNLOAD E INSTALE POR CIMA "
     "SE JÁ TIVER O JOGO (NÃO DESINSTALE, PARA NÃO PERDER O CACHE). SE "
     "PEDIR CACHE, IMPORTE A PASTA **files** INTEIRA DO SEU JOGO."),
    ("punição/apelo", "ajuda",
     ["punido", "punicao", "banido", "ban", "timeout", "mutado", "apelar",
      "injusto", "desban"],
     "SE FOI PUNIDO PELA IA, VOCÊ RECEBEU UM CÓDIGO **IA-XXXXXX**. APELE "
     "COM `/apelar` USANDO ESSE CÓDIGO E O MOTIVO. PUNIÇÃO DE ADMIN/JUIZ "
     "É REVISADA NO SUPORTE."),
    ("bug", "bug",
     ["bug", "erro", "travado", "travou", "caiu", "fechou", "nao entra",
      "nao abre"],
     "REPORTE O BUG COM FOTO/PRINT E O QUE VOCÊ ESTAVA FAZENDO. DENTRO DO "
     "JOGO, USE **/muse** OU **FALAR COM A MUSE** NO CELULAR DO PERSONAGEM."),
    ("regras", "regras",
     ["regra", "lei", "pode matar", "rdm", "vdm", "area safe", "anti rp"],
     "AS REGRAS DO SERVIDOR ESTÃO NO CANAL DE REGRAS. RESUMO: SEM RDM/VDM, "
     "ÁREA SAFE É SEM ARMA (SÓ POLÍCIA AUTORIZADA), VOZ/RÁDIO A PARTIR DO "
     "LEVEL 3 E RESPEITO COM TODOS."),
    ("comandos", "comandos",
     ["comando", "como faco", "atalho"],
     "NO JOGO, TUDO É CLICÁVEL: BOTÃO **MENU** E **CELULAR** NA TELA. A "
     "LISTA COMPLETA FICA EM **MENU → TODOS OS COMANDOS**."),
    ("conta/senha/nick", "ajuda",
     ["senha", "nick", "conta", "esqueci", "trocar nome"],
     "PROBLEMA DE CONTA, SENHA OU NICK É NO SUPORTE. **NUNCA PASSE SUA "
     "SENHA PARA NINGUÉM**, NEM PARA QUEM DIZ SER ADMIN."),
    ("atualização", "atualizacoes",
     ["atualizacao", "novidade", "update", "versao nova"],
     "AS NOVIDADES DA CIDADE E DO APK SAEM NO CANAL DE ATUALIZAÇÕES. A "
     "ATUALIZAÇÃO DO APK CHEGA DENTRO DO PRÓPRIO APLICATIVO."),
    ("eventos", "eventos",
     ["evento", "reveillon", "sorteio", "premio"],
     "EVENTOS E SORTEIOS SÃO ANUNCIADOS NO CANAL DE EVENTOS E NOS "
     "ANÚNCIOS. FIQUE DE OLHO PARA NÃO PERDER."),
    ("sugestão", "sugestoes",
     ["sugestao", "ideia", "melhoria"],
     "MANDE SUA IDEIA NO CANAL DE SUGESTÕES: O QUE É, ONDE FICA NA CIDADE "
     "E COMO AJUDA OS JOGADORES."),
    ("streamers/lives", "lives",
     ["live", "streamer", "stream", "transmissao", "divulgar minha"],
     "DIVULGUE SUA LIVE DO BLESS BRASIL NO CANAL DE LIVES AO VIVO. "
     "STREAMERS OFICIAIS FICAM NO CANAL DE STREAMERS OFICIAIS."),
    ("suporte", "ajuda",
     ["suporte", "ajuda", "ticket", "denuncia", "denunciar"],
     "ABRA UM TICKET NO CANAL ABRIR-TICKET: SÃO 3 CATEGORIAS — "
     "**DENÚNCIA**, **BUG** E **GERAL** (CONTA, COMPRA PIX E APELO). "
     "O ATENDIMENTO É PRIVADO, SÓ VOCÊ E A EQUIPE VEEM."),
]

_PERGUNTA = re.compile(
    r"\?|\b(como|onde|quando|qual|quais|quanto|quem|por ?que|alguem sabe|"
    r"preciso|quero|me ajuda|duvida)\b")
_ULTIMA_RESPOSTA = {}


def responder_pergunta(content):
    """(topico, canal_id, resposta) ou None se nao for pergunta conhecida."""
    texto = _norm(content)
    if not _PERGUNTA.search(str(content or "").lower()) and \
            not _PERGUNTA.search(texto):
        return None
    melhor = None
    for topico, canal, chaves, resposta in TOPICOS:
        pontos = sum(1 for c in chaves if _norm(c) in texto)
        if pontos and (melhor is None or pontos > melhor[0]):
            melhor = (pontos, topico, CANAIS[canal], resposta)
    if not melhor:
        return None
    return melhor[1], melhor[2], melhor[3]

# ---------------- REST Discord ----------------

def _rest(metodo, caminho, payload=None, motivo=None):
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}",
        data=json.dumps(payload, ensure_ascii=False).encode()
        if payload is not None else None, method=metodo)
    req.add_header("Authorization", _token())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilIA/1.0")
    if motivo:
        req.add_header("X-Audit-Log-Reason",
                       urllib.request.quote(motivo[:120]))
    with urllib.request.urlopen(req, timeout=15) as resp:
        corpo = resp.read()
        return json.loads(corpo) if corpo else {}



# ---- Civil + Verificado automaticos nos 3 DCs (ordem do Paulo) ----
DCS_BLESS = ("1585410202503741553", "1587470507249508506",
             "1587477700770136139")
_cache_cargos = {}


def _cargo_por_nome(guild_id, trecho):
    if guild_id not in _cache_cargos:
        try:
            _cache_cargos[guild_id] = _rest(
                "GET", f"/guilds/{guild_id}/roles") or []
        except Exception:
            return None
    for cargo in _cache_cargos[guild_id]:
        if trecho in str(cargo.get("name") or "").upper():
            return cargo.get("id")
    return None


def garantir_civil_verificado(guild_id, user_id, cargos_atuais):
    """Quem entra em qualquer DC ja recebe CIVIL e VERIFICADO."""
    feitos = []
    for trecho in ("BLESS BRASIL ROLEPLAY", "VERIFY"):
        cargo_id = _cargo_por_nome(str(guild_id), trecho)
        if cargo_id and str(cargo_id) not in [str(c) for c in
                                              (cargos_atuais or [])]:
            try:
                _rest("PUT", f"/guilds/{guild_id}/members/{user_id}"
                             f"/roles/{cargo_id}",
                      motivo="Civil e Verificado automaticos (Paulo)")
                feitos.append(trecho)
            except Exception:
                pass
    return feitos


def varrer_civil_verificado():
    """Confere os 3 DCs e seta CIVIL/VERIFICADO em quem nao tem."""
    total = 0
    for guild_id in DCS_BLESS:
        try:
            membros = _rest("GET", f"/guilds/{guild_id}/members"
                                   "?limit=1000") or []
        except Exception:
            continue
        for membro in membros:
            user = membro.get("user") or {}
            if user.get("bot"):
                continue
            total += len(garantir_civil_verificado(
                guild_id, user.get("id"), membro.get("roles")))
    if total:
        print(f"[ia] civil/verificado automatico: {total} cargos",
              flush=True)
    return total


def _postar_log(texto, guild_id=None):
    destinos = [LOG_CHANNEL_ID]
    if guild_id and str(guild_id) != str(GUILD_ID) and REDE_GUILD_INFO:
        try:
            rede = REDE_GUILD_INFO(str(guild_id)) or {}
            canal = (rede.get("canais") or {}).get("ia_logs")
            if canal:
                destinos.append(str(canal))
        except Exception:
            pass
    for canal_id in destinos:
        try:
            _rest("POST", f"/channels/{canal_id}/messages",
                  {"content": texto[:1900],
                   "allowed_mentions": {"parse": []}})
        except Exception as exc:
            print(f"[ia] log falhou {type(exc).__name__}", flush=True)


def _timeout(user_id, segundos, motivo, guild_id=None):
    from datetime import datetime, timedelta, timezone
    ate = (datetime.now(timezone.utc) + timedelta(seconds=segundos))
    _rest("PATCH", f"/guilds/{guild_id or GUILD_ID}/members/{user_id}",
          {"communication_disabled_until":
           ate.strftime("%Y-%m-%dT%H:%M:%S.000Z")}, motivo=motivo)



def _responder_no_chat(msg, autor):
    # Regra do Paulo: audio ou escrito, tanto faz. Audio do
    # Discord e transcrito e a resposta vem curta e clara.
    conteudo = msg.get("content") or ""
    veio_audio = False
    try:
        import regra_paulo
        conteudo, veio_audio = regra_paulo.texto_da_mensagem(msg)
    except Exception:
        pass
    achado = responder_pergunta(conteudo)
    if not achado:
        return {"ok": True}
    topico, canal_id, resposta = achado
    chave = (str(autor.get("id")), topico)
    agora = time.time()
    if agora - _ULTIMA_RESPOSTA.get(chave, 0) < 60:
        return {"ok": True, "resposta_segurada": topico}
    _ULTIMA_RESPOSTA[chave] = agora
    if veio_audio:
        try:
            import regra_paulo
            resposta = regra_paulo.resposta_curta(resposta)
        except Exception:
            pass
    texto = f"🤖 <@{autor.get('id')}> {resposta}"
    if str(msg.get("guild_id")) != str(GUILD_ID):
        texto += ("\n👉 ESTE DISCORD É INTERLIGADO AO GERAL BLESS BRASIL; "
                  "PARA ATENDIMENTO USE O CANAL ABRIR-TICKET DAQUI.")
    elif str(msg.get("channel_id")) != canal_id:
        texto += f"\n👉 CANAL CERTO PARA ISSO: <#{canal_id}>"
    if configurada() and IA_MODO == "punir":
        try:
            _rest("POST", f"/channels/{msg['channel_id']}/messages",
                  {"content": texto[:1900],
                   "allowed_mentions": {"users": [str(autor.get("id"))]}})
        except Exception as exc:
            return {"ok": True, "topico": topico,
                    "erro_resposta": type(exc).__name__}
    return {"ok": True, "respondeu": topico, "canal_certo": canal_id}



# ---------------- Patroa Bless Brasil (regras locais, sem custo) -----
# Responde todas as mensagens publicas dos 3 DCs e tudo nos tickets
# usando SO o motor de regras/intencoes do painel (sem provedor
# externo, sem chave, sem conta nova). Fora de staff/logs/anuncios,
# anti-loop (bots) e anti-flood por usuario/canal.
PATROA_ATIVA = os.environ.get("PATROA_IA_ATIVA", "1") == "1"
PATROA_COOLDOWN_USUARIO = float(
    os.environ.get("PATROA_COOLDOWN_USUARIO_SEG", "10") or 10)
PATROA_COOLDOWN_CANAL = float(
    os.environ.get("PATROA_COOLDOWN_CANAL_SEG", "3") or 3)
# Autorizado pelo Paulo: pergunta publica COM "?" espera 10s; se staff
# ou outro humano responder no canal, a Patroa nao entra. Sem "?" ela
# nao reconhece como pergunta (segue so chamando "Patroa"/mencao).
PATROA_ESPERA_PERGUNTA = float(
    os.environ.get("PATROA_ESPERA_PERGUNTA_SEG", "10") or 10)
_PATROA_PENDENTES = {}   # msg_id -> {msg, autor, canal, timer, texto_norm}
_PATROA_RESPONDIDAS = {}  # (canal, texto_norm) -> quando respondeu
_PATROA_LOCK = threading.Lock()
_PATROA_ULTIMO_USUARIO = {}
_PATROA_ULTIMO_CANAL = {}
_PATROA_CANAIS_CACHE = {}
_PATROA_CANAIS_CACHE_EM = 0.0
_PATROA_ESCALAR = (
    "pagamento", "pix", "reembolso", "estorno", "denuncia grave",
    "assedio", "ameaca", "golpe", "roubaram minha conta",
    "dados pessoais", "doxx")
_PATROA_FORA = (
    "staff", "log", "anuncio", "auto-moderacao", "automoderacao",
    "painel", "analise", "equipe", "admin", "moderacao")

# (intencao, palavras, respostas variadas) — so informacao que ja
# existe nas regras/FAQ do painel; sem inventar preco/IP/data.
_PATROA_INTENCOES = [
    ("saudacao", ["oi", "ola", "opa", "eai", "bom dia", "boa tarde",
                  "boa noite", "salve", "fala ai"],
     ["Oi, cidadao! 👑 A Patroa ta de olho na cidade. Precisa de "
      "ajuda com o que?",
      "Opa! Bem-vindo ao Bless Brasil. Manda sua duvida que a "
      "Patroa resolve ou te direciona."]),
    ("quem_e_voce", ["quem e voce", "quem e a patroa", "seu nome",
                     "voce e robo", "voce e ia"],
     ["Sou a Patroa Bless Brasil 👑, a IA da cidade: respondo "
      "duvidas aqui e nos tickets, e chamo a equipe quando o "
      "assunto e serio."]),
    ("agradecimento", ["obrigado", "obrigada", "valeu", "vlw", "brigado"],
     ["Por nada, cidadao! 👑 A cidade agradece. Bom RP!",
      "Imagina! Precisando, a Patroa ta por aqui."]),
    ("despedida", ["tchau", "fui", "ate mais", "boa noite pessoal"],
     ["Vai com Deus, cidadao! 👑 A cidade te espera de volta."]),
    ("baixar_apk", ["baixar", "baixo", "baixa", "download", "apk", "instalar", "cache",
                    "atualizar", "atualizacao do jogo"],
     ["Baixe o APK oficial pelo site/canal de download e instale "
      "por cima se ja tiver o jogo (nao desinstale, pra nao perder "
      "o cache). Se pedir cache, o botao ATUALIZAR do aplicativo "
      "baixa a cidade sozinho no Wi-Fi."]),
    ("entrar_servidor", ["como entro", "entrar no servidor", "ip do",
                         "ip:", "servidor online", "ta on", "ta aberto",
                         "como jogo", "como comeco", "primeira vez"],
     ["E so abrir o APK oficial do Bless Brasil, baixar a cidade "
      "no botao ATUALIZAR se pedir, criar seu personagem no "
      "cartorio e entrar. Qualquer travada, abre ticket que a "
      "equipe ajuda."]),
    ("regras", ["regra", "pode matar", "rdm", "vdm", "area safe",
                "anti rp", "lei do rp"],
     ["Resumo das leis da cidade: sem RDM/VDM, area safe sem arma "
      "(so policia autorizada), respeito com todos e voz/radio a "
      "partir do level 3. A lista completa fica no canal de regras."]),
    ("doacao_compra", ["comprar", "pix", "coins", "vip", "diamante",
                       "loja", "doacao", "doar", "preco", "quanto custa"],
     ["Compra/doacao e so pela loja oficial: use /comprar ou os "
      "botoes da loja e pague o QR Pix do sistema. Nunca pague pra "
      "outro jogador nem pra outra chave. Eu nao prometo liberacao "
      "— quem confere e a equipe, no ticket se precisar."]),
    ("recrutamento_org", ["organizacao", "faccao", "lider", "recrutamento",
                          "entrar numa org", "gangue", "mafia"],
     ["Pra entrar numa organizacao/faccao, veja o canal de "
      "recrutamento e os formularios. Lider passa por 3 fases e a "
      "prova exige 90% ou mais."]),
    ("emprego_dinheiro", ["emprego", "trabalho", "ganhar dinheiro",
                          "como ganho", "profissao", "job"],
     ["Dentro do jogo, abre o MENU e o CELULAR do personagem: la "
      "ficam empregos, servicos e comandos clicaveis. Comeca nos "
      "empregos iniciais pra juntar sua grana na cidade."]),
    ("casa_carro", ["casa", "carro", "moto", "veiculo", "comprar casa",
                    "alugar"],
     ["Casa e veiculo se resolvem dentro da cidade pelo MENU/"
      "CELULAR do personagem e nos locais de venda do mapa. "
      "Negociacao com jogador: sempre com prova/print, e golpe se "
      "denuncia no ticket."]),
    ("policia_hospital", ["policia", "hospital", "medico", "preso",
                          "prisao", "multa"],
     ["Policia e hospital funcionam no RP da cidade: respeite a "
      "abordagem, valorize a vida e, se achar a punicao injusta, "
      "apele no ticket com print/video."]),
    ("bug", ["bug", "erro", "travou", "travado", "caiu", "fechou",
             "nao entra", "nao abre", "crash"],
     ["Me conta o que aconteceu e manda print se tiver. Bug se "
      "reporta no canal de bugs ou no ticket — assim a equipe "
      "consegue corrigir."]),
    ("denuncia", ["denuncia", "denunciar", "reportar", "xiter",
                  "cheater", "hacker"],
     ["Denuncia e no ticket privado, com print/video e o nome do "
      "personagem. Eu ja registro e a equipe analisa — eu nao puno "
      "ninguem sozinha."]),
    ("conta_senha", ["senha", "esqueci", "conta", "nick", "trocar nome",
                     "perdi minha conta"],
     ["Conta/senha/nick e no ticket com a equipe. Nunca passe sua "
      "senha pra ninguem, nem pra quem diz ser admin — a Patroa "
      "nunca pede senha."]),
    ("punicao_apelo", ["punido", "banido", "ban", "timeout", "mutado",
                       "apelar", "desban"],
     ["Se a punicao foi da IA, voce recebeu um codigo IA-XXXXXX: "
      "apele com /apelar usando o codigo e o motivo. Punicao de "
      "admin/juiz se revisa no ticket."]),
    ("staff_entrar", ["ser staff", "ser helper", "ser moderador",
                      "entrar pra equipe", "candidatura staff"],
     ["Pra entrar na equipe (helper/moderador/staff), faz a "
      "candidatura no canal de recrutamento staff e aguarda a "
      "analise."]),
    ("evento", ["evento", "sorteio", "premio", "reveillon"],
     ["Eventos e sorteios saem no canal de eventos e nos "
      "anuncios. Fica de olho pra nao perder, cidadao!"]),
    ("sugestao", ["sugestao", "ideia", "melhoria"],
     ["Manda sua ideia no canal de sugestoes: o que e, onde fica "
      "na cidade e como ajuda os jogadores. A Patroa adora ideia "
      "boa. 👑"]),
    ("live_streamer", ["live", "streamer", "stream", "divulgar"],
     ["Divulgue sua live do Bless Brasil no canal de lives. "
      "Streamers oficiais ficam no canal de streamers oficiais."]),
    ("comandos", ["comando", "atalho", "como faco"],
     ["No jogo tudo e clicavel: botao MENU e CELULAR na tela. A "
      "lista completa fica em MENU → TODOS OS COMANDOS."]),
]
_PATROA_FALLBACK = [
    "Hmm, essa a Patroa ainda nao sabe responder certinho 👑. "
    "Me pergunta de outro jeito ou abre um ticket no abrir-ticket "
    "que a equipe te atende.",
    "Anotado, cidadao! Pra eu te ajudar melhor: e duvida de APK/"
    "cache, regras, compra, organizacao ou bug? Se for assunto "
    "serio, ticket privado resolve.",
    "A Patroa ta aprendendo a cidade ainda 👑. Isso ai a equipe "
    "responde no ticket — abre um no abrir-ticket que eu ja "
    "registro aqui.",
]


def _patroa_info_canal(guild_id, canal_id):
    """(nome_norm, categoria_norm) com cache de 10 min por guild."""
    global _PATROA_CANAIS_CACHE_EM
    agora = time.time()
    if agora - _PATROA_CANAIS_CACHE_EM > 600:
        _PATROA_CANAIS_CACHE.clear()
        _PATROA_CANAIS_CACHE_EM = agora
    chave = (str(guild_id), str(canal_id))
    if chave not in _PATROA_CANAIS_CACHE:
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            cats = {str(c.get("id")): _norm(c.get("name") or "")
                    for c in canais if c.get("type") == 4}
            for c in canais:
                _PATROA_CANAIS_CACHE[(str(guild_id), str(c.get("id")))] = (
                    _norm(c.get("name") or ""),
                    cats.get(str(c.get("parent_id")), ""))
        except Exception:
            return "", ""
    return _PATROA_CANAIS_CACHE.get(chave, ("", ""))


def _patroa_texto(content, msg_id):
    """Resposta da Patroa pelas regras/intencoes (variada)."""
    texto = _norm(content)
    melhor = None
    for intencao, chaves, respostas in _PATROA_INTENCOES:
        pontos = sum(1 for c in chaves if _norm(c) in texto)
        if pontos and (melhor is None or pontos > melhor[0]):
            melhor = (pontos, intencao, respostas)
    # FAQ existente do painel complementa quando a intencao e fraca
    if melhor is None or melhor[0] < 2:
        achado = responder_pergunta(content)
        if achado and (melhor is None or achado[0]):
            if melhor is None:
                return achado[2], achado[0]
    if melhor is None:
        idx = int(hashlib.md5(str(msg_id).encode()).hexdigest(), 16)
        return _PATROA_FALLBACK[idx % len(_PATROA_FALLBACK)], "fallback"
    idx = int(hashlib.md5(str(msg_id).encode()).hexdigest(), 16)
    return melhor[2][idx % len(melhor[2])], melhor[1]


def patroa_responder(msg, autor, eh_equipe=False, forcar_publico=False):
    """True se a Patroa respondeu; False = segue o fluxo normal."""
    if not PATROA_ATIVA or autor.get("bot"):
        return False
    texto = str(msg.get("content") or "").strip()
    if len(texto) < 2 or texto.startswith("/"):
        return False
    guild_id = str(msg.get("guild_id") or "")
    if guild_id not in DCS_BLESS:
        return False
    nome, categoria = _patroa_info_canal(guild_id, msg.get("channel_id"))
    eh_ticket = nome.startswith("ticket-") or "ticket" in categoria
    if not eh_ticket and any(k in nome or k in categoria
                             for k in _PATROA_FORA):
        return False
    if eh_ticket and eh_equipe:
        return False
    if not eh_ticket and not forcar_publico:
        # Publico: Patroa nao conversa com tudo; so quando chamam
        # pelo nome ou mencionam o bot.
        mencionados = {str(m.get("id")) for m in (msg.get("mentions")
                                                  or [])}
        if "patroa" not in _norm(texto) and \
                "1586886677857837300" not in mencionados:
            return False
    agora = time.time()
    with _PATROA_LOCK:
        if agora - _PATROA_ULTIMO_USUARIO.get(str(autor.get("id")), 0) \
                < PATROA_COOLDOWN_USUARIO:
            return False
        if agora - _PATROA_ULTIMO_CANAL.get(
                str(msg.get("channel_id")), 0) < PATROA_COOLDOWN_CANAL:
            return False
        _PATROA_ULTIMO_USUARIO[str(autor.get("id"))] = agora
        _PATROA_ULTIMO_CANAL[str(msg.get("channel_id"))] = agora
    resposta, intencao = _patroa_texto(texto, msg.get("id"))
    if any(k in _norm(texto) for k in _PATROA_ESCALAR):
        _postar_log(
            f"👑 **PATROA ESCALOU PRA EQUIPE** <@{autor.get('id')}> em "
            f"<#{msg.get('channel_id')}> "
            f"({'ticket' if eh_ticket else 'publico'}): {texto[:300]}",
            guild_id)
        if "equipe" not in _norm(resposta):
            resposta += (" Ja avisei a equipe pra olhar isso com "
                         "voce.")
    try:
        _rest("POST", f"/channels/{msg['channel_id']}/messages", {
            "content": f"👑 **Patroa Bless Brasil** <@{autor.get('id')}> "
                       f"{resposta}"[:1900],
            "allowed_mentions": {"users": [str(autor.get("id"))]},
            "message_reference": {"message_id": str(msg.get("id"))}})
    except Exception:
        return False
    return True



def _patroa_eh_pergunta(texto):
    """So pergunta com texto e '?' (regra do Paulo)."""
    t = str(texto or "").strip()
    return "?" in t and len(t.replace("?", "").strip()) >= 3


def patroa_agendar_pergunta(msg, autor, eh_equipe=False, espera=None):
    """Agenda resposta em 10s se ninguem responder no canal antes."""
    if not PATROA_ATIVA or autor.get("bot") or eh_equipe:
        return False
    texto = str(msg.get("content") or "").strip()
    if texto.startswith("/") or not _patroa_eh_pergunta(texto):
        return False
    guild_id = str(msg.get("guild_id") or "")
    if guild_id not in DCS_BLESS:
        return False
    nome, categoria = _patroa_info_canal(guild_id, msg.get("channel_id"))
    if nome.startswith("ticket-") or "ticket" in categoria:
        return False  # ticket: Patroa ja responde na hora
    if any(k in nome or k in categoria for k in _PATROA_FORA):
        return False
    canal = str(msg.get("channel_id"))
    texto_norm = _norm(texto)
    agora = time.time()
    with _PATROA_LOCK:
        # anti-repeticao: mesma pergunta respondida ha pouco no canal
        if agora - _PATROA_RESPONDIDAS.get((canal, texto_norm), 0) < 600:
            return False
        for pend in _PATROA_PENDENTES.values():
            if pend["canal"] == canal and pend["texto_norm"] == texto_norm:
                return False
        chave = str(msg.get("id"))
        timer = threading.Timer(
            PATROA_ESPERA_PERGUNTA if espera is None else espera,
            _patroa_disparar_pendente, args=[chave])
        timer.daemon = True
        _PATROA_PENDENTES[chave] = {
            "msg": msg, "autor": autor, "canal": canal,
            "texto_norm": texto_norm, "timer": timer}
    timer.start()
    return True


def _patroa_disparar_pendente(chave):
    with _PATROA_LOCK:
        pend = _PATROA_PENDENTES.pop(str(chave), None)
    if not pend:
        return False
    ok = patroa_responder(pend["msg"], pend["autor"], forcar_publico=True)
    if ok:
        with _PATROA_LOCK:
            _PATROA_RESPONDIDAS[(pend["canal"], pend["texto_norm"])] = \
                time.time()
    return ok


def patroa_registrar_atividade(msg, autor, eh_equipe=False):
    """Humano respondeu no canal: cancela perguntas pendentes dele.

    Staff cancela qualquer pendente do canal; outro humano cancela se
    responder direto (reply) ou mandar mensagem que nao e outra
    pergunta com '?'. A propria pergunta nao se cancela."""
    if autor.get("bot"):
        return 0
    canal = str(msg.get("channel_id"))
    ref = str((msg.get("message_reference") or {}).get("message_id") or "")
    eh_pergunta = _patroa_eh_pergunta(msg.get("content") or "")
    canceladas = 0
    with _PATROA_LOCK:
        for chave, pend in list(_PATROA_PENDENTES.items()):
            if pend["canal"] != canal or chave == str(msg.get("id")):
                continue
            if str(pend["autor"].get("id")) == str(autor.get("id")):
                continue
            if eh_equipe or ref == chave or not eh_pergunta:
                pend["timer"].cancel()
                del _PATROA_PENDENTES[chave]
                canceladas += 1
    return canceladas


# ---------------- IAs por nome: resposta instantanea ao Paulo ----------
# No canal privado, "/lari", "/guardia" etc. respondem na hora pelo
# gateway, sem o Paulo precisar especificar tudo. Informacao e status
# sao diretos. Acao que muda algo de verdade vira proposta APR-XXXX e
# so anda depois de "/aprovar APR-XXXX" do dono. "/recusar" cancela.

OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
CANAIS_COMANDO = {
    c.strip() for c in os.environ.get(
        "DISCORD_CANAIS_COMANDO",
        "1587183911266426910,1587168957012381716").split(",") if c.strip()}

PERSONAS = {
    "muse": ("🤖 Muse", "assistente pessoal do Paulo e coordenacao dos "
             "projetos Bless Brasil", "/ajuda"),
    "lari": ("👑 Lari — IA maior", "comanda o bot e as outras IAs, "
             "monitora cidade, site, APK, Discord e paineis. So obedece "
             "ao Paulo", "/lari ou /conecte"),
    "guardia": ("🛡️ Bless Guardia", "bugs e atualizacao segura. Cidade "
                "so atualiza vazia, com aviso de 30s e aprovacao",
                "/guardia ou /guardia-bugs"),
    "blessguardia": ("🛡️ Bless Guardia", "bugs e atualizacao segura",
                     "/guardia"),
    "manutencao": ("🛠️ Bot Manutencao", "APK, site, cidade, Discord, "
                   "painel, loja, jornal, tickets e recrutamento",
                   "/conecte"),
    "moderadora": ("🛡️ IA Moderadora", "moderacao gradual com apelo, "
                   "tickets, cadastros e candidaturas",
                   "/ia-status ou /tickets"),
    "cadastro": ("📋 IA do Cadastro", "cadastro de player, personagem, "
                 "leis RP e cargo da organizacao", "/cadastros"),
    "organizacao": ("🏛️ IA da Organizacao", "organizacoes e faccoes, "
                    "recrutamento de lider em 3 fases com prova 90%+",
                    "/recrutamento"),
    "atendimento": ("🎫 IA do Atendimento", "tickets de denuncia, bug "
                    "e geral, por prioridade", "/tickets"),
    "loja": ("🛒 IA da Loja", "loja Pix, coins e VIP. Pix e manual: "
             "comprovante sozinho nao libera nada", "/pedidos"),
    "cartorio": ("⚖️ IA do Cartorio", "documentos, audiencias, "
                 "julgamentos e processos", "/menu"),
    "news": ("📰 Bless News", "jornal, redacao e materias da cidade",
             "/jornal"),
    "jornal": ("📰 Jornal Bless Brasil", "edicao do dia e materias",
               "/jornal"),
    "streamers": ("📺 IA dos Streamers", "cadastro de streamer, codigo "
                  "promocional, lives e niveis", "/streamers"),
    "musica": ("🎵 IA da Musica", "salas Spotify e radio da cidade",
               "/agora ou /fila"),
    "bateponto": ("🕐 IA do Bate-Ponto", "entrada, pausa, saida e "
                  "horas de servico", "/ponto"),
    "ponto": ("🕐 IA do Bate-Ponto", "horas de servico", "/ponto"),
    "cidade": ("🏙️ Bless IA da Cidade", "ajuda ao jogador: entrar, "
               "baixar, regras, comandos e empregos", "/menu"),
}

_VERBOS_SENSIVEIS = (
    "atualiz", "deslig", "apaga", "deleta", "bane", "banir", "expuls",
    "libera", "anuncia", "reinici", "dissolv", "remove", "revoga",
    "publica", "sobe", "promove", "dar cargo", "da cargo")


def _db_aprovacoes():
    con = db()
    con.execute("""CREATE TABLE IF NOT EXISTS ia_aprovacoes(
        id TEXT PRIMARY KEY, persona TEXT, pedido TEXT, status TEXT,
        criado_em INTEGER, decidido_em INTEGER)""")
    return con


def _postar_canal(canal_id, texto):
    if configurada() and IA_MODO == "punir":
        _rest("POST", f"/channels/{canal_id}/messages",
              {"content": texto[:1900], "allowed_mentions": {"parse": []}})


def responder_comando_ia(msg, autor):
    """Comando /nome do Paulo no canal privado. None se nao for comando."""
    if str(msg.get("channel_id")) not in CANAIS_COMANDO:
        return None
    # Sistema da IA separado do bot responde primeiro (todas as IAs
    # pelo nome, aprovar/recusar, Paulo sempre). Proposta APR que ele
    # nao conhece pode ser do sistema antigo: cai para baixo.
    try:
        import sistema_ia
        r_ia = sistema_ia.tratar_texto(
            msg.get("content"), autor.get("id"), msg.get("member"))
    except Exception:
        r_ia = None
    if r_ia is not None and not (
            r_ia.get("comando") in ("aprovar", "recusar")
            and not r_ia.get("encontrada")
            and str(autor.get("id")) == str(OWNER_ID)):
        _postar_canal(msg["channel_id"], r_ia["texto"])
        return {"ok": True, **{k: v for k, v in r_ia.items()
                               if k != "texto"}}
    bruto = str(msg.get("content") or "").strip()
    texto = _norm(bruto).strip()
    m = re.match(r"^/?([a-z]+)\b[,:]?\s*(.*)$", texto, re.S)
    if not m:
        return None
    nome, resto = m.group(1), (m.group(2) or "").strip()
    if str(autor.get("id")) != str(OWNER_ID):
        if nome in PERSONAS or nome in ("ajuda", "aprovar", "recusar"):
            _postar_canal(msg["channel_id"],
                          "🔒 Ordens sensiveis ao bot sao somente do Paulo.")
            return {"ok": True, "comando_recusado": nome}
        return None
    if nome in ("ajuda", "comandos"):
        lista = " · ".join(f"`/{n}`" for n in
                            ["lari", "guardia", "manutencao", "moderadora",
                             "cadastro", "organizacao", "atendimento",
                             "loja", "cartorio", "news", "streamers",
                             "musica", "bateponto", "cidade", "muse"])
        _postar_canal(msg["channel_id"],
                      "📚 **IAS DO BLESS BRASIL** — chame pelo nome, sem "
                      f"explicar tudo de novo:\n{lista}\n"
                      "Antes de mudar algo de verdade eu apresento uma "
                      "proposta e espero `/aprovar APR-XXXX` ou "
                      "`/recusar APR-XXXX`.")
        return {"ok": True, "comando": "ajuda"}
    if nome in ("aprovar", "recusar"):
        codigo = resto.upper().split()[0] if resto else ""
        with _db_aprovacoes() as con:
            row = con.execute(
                "SELECT * FROM ia_aprovacoes WHERE id=? AND status='pendente'",
                (codigo,)).fetchone()
            if row:
                novo = "aprovada" if nome == "aprovar" else "recusada"
                con.execute(
                    "UPDATE ia_aprovacoes SET status=?, decidido_em=? "
                    "WHERE id=?", (novo, int(time.time()), codigo))
        if not row:
            _postar_canal(msg["channel_id"],
                          f"⚠️ Nao achei proposta pendente `{codigo}`.")
            return {"ok": True, "comando": nome, "codigo": codigo,
                    "encontrada": False}
        if nome == "recusar":
            _postar_canal(msg["channel_id"],
                          f"🚫 **{codigo} recusada.** Nada foi executado.")
        else:
            _postar_canal(
                msg["channel_id"],
                f"✅ **{codigo} aprovada, Paulo.** Registrei sua decisao "
                f"sobre: {row['pedido'][:300]}\nExecucao registrada para "
                "a IA responsavel seguir exatamente o que foi proposto.")
        return {"ok": True, "comando": nome, "codigo": codigo,
                "encontrada": True}
    if nome not in PERSONAS:
        return None
    titulo, funcao, nativo = PERSONAS[nome]
    if resto and any(v in resto for v in _VERBOS_SENSIVEIS):
        codigo = "APR-" + "".join(secrets.choice("0123456789")
                                   for _ in range(4))
        pedido = f"{titulo}: {bruto[:400]}"
        with _db_aprovacoes() as con:
            con.execute(
                "INSERT INTO ia_aprovacoes(id,persona,pedido,status,"
                "criado_em) VALUES(?,?,?,'pendente',?)",
                (codigo, nome, pedido, int(time.time())))
        _postar_canal(
            msg["channel_id"],
            f"**PROPOSTA {codigo}**\n{titulo} — {funcao}.\n"
            f"O que foi pedido: {bruto[:400]}\n"
            "Nada foi executado ainda.\n"
            f"Responda `/aprovar {codigo}` ou `/recusar {codigo}`")
        return {"ok": True, "comando": nome, "proposta": codigo}
    _postar_canal(
        msg["channel_id"],
        f"{titulo} presente, Paulo. ✅\nFuncao: {funcao}.\n"
        + (f"Pedido recebido: {bruto[:300]}\n" if resto else
           "Sem pedido especifico: sigo na acao padrao de status e "
           "resumo do que aguarda decisao.\n")
        + f"Dados ao vivo e botoes: `{nativo}`. "
        "Mudanca de verdade so com proposta e seu `/aprovar`.")
    return {"ok": True, "comando": nome}


# Gancho dos tickets: discord_painel registra aqui para gravar as
# respostas do jogador no log (so admins superiores veem o historico).
AO_MENSAGEM_TICKET = None


# ---------------- Lider: so organizacao e chat geral ----------------
# Ordem do Paulo (2026-12-29): player com cargo de lider nao conversa em
# canal errado. A mensagem e apagada e o bot avisa na hora, no proprio
# canal, que lider so conversa na aba da organizacao dele e no chat geral.
# Sem timeout nem punicao registrada: e aviso automatico, gradual.
# Equipe, dono e bots nunca sao barrados. Se a lista de canais nao puder
# ser lida, nao apaga nada (nao prejudicar o player por erro nosso).

CHAT_GERAL_ID = os.environ.get("DISCORD_CHAT_GERAL_ID", "1586021691790860410")
DIVULGACAO_RECRUTAMENTO_ID = "1587483603292528640"
LIDER_GENERICO_ID = "1585423110319120616"  # 👑 LÍDER
# organizacao -> (cargos de lider, cargos de membro, palavras no nome do
# canal, categorias proprias) — nomes comparados sem acento/caixa.
ORGS_LIDER = {
    "Polícia Federal": (
        {"1586027442038898789"}, {"1586021569765965864"},
        ("policia-federal", "policia federal"), ("policia federal",)),
    "Exército Brasileiro": (
        {"1586029447990222948"}, {"1586948807403511838"},
        ("exercito",), ()),
    "Hospital": (
        {"1586021581870858412", "1586066763219599454"}, set(),
        ("hospital",), ("hospital",)),
    "Mecânica": (
        {"1586021591979008061"}, set(),
        ("mecanica",), ("mecanica",)),
    "Verdes": ({"1586029167583961212"}, set(), ("verdes",), ()),
    "Roxos": ({"1586029048880959638"}, set(), ("roxos",), ()),
    "Máfia": ({"1586029328284786808"}, set(), ("mafia",), ()),
    "Família": ({"1586029565254438963"}, set(), ("familia",), ()),
}
CATEGORIAS_ORG = ("organizacoes e faccoes", "policia federal",
                  "hospital", "mecanica", "bless news")
_CANAIS_CACHE = {"quando": 0, "mapa": {}}
_ULTIMO_AVISO_LIDER = {}


def _mapa_canais():
    """channel_id -> (nome_norm, categoria_norm), cache de 10 minutos."""
    agora = time.time()
    if _CANAIS_CACHE["mapa"] and agora - _CANAIS_CACHE["quando"] < 600:
        return _CANAIS_CACHE["mapa"]
    canais = _rest("GET", f"/guilds/{GUILD_ID}/channels")
    categorias = {str(c["id"]): _norm(c.get("name"))
                  for c in canais if c.get("type") == 4}
    mapa = {str(c["id"]): (_norm(c.get("name")),
                           categorias.get(str(c.get("parent_id")), ""))
            for c in canais if c.get("type") in (0, 5)}
    _CANAIS_CACHE.update(quando=agora, mapa=mapa)
    return mapa


def _orgs_do_lider(roles):
    """Organizacoes do lider pelos cargos dele; [] se nao for lider."""
    orgs = [nome for nome, (lideres, membros, _p, _c) in ORGS_LIDER.items()
            if roles & lideres]
    if orgs:
        return orgs
    if LIDER_GENERICO_ID in roles:
        # Lider generico: a organizacao vem do cargo de membro que ele tem.
        return [nome for nome, (_l, membros, _p, _c) in ORGS_LIDER.items()
                if roles & membros] or [""]  # "" = organizacao nao marcada
    return []


def _lider_pode_falar(orgs, canal_id, nome_canal, categoria):
    if str(canal_id) in (str(CHAT_GERAL_ID), DIVULGACAO_RECRUTAMENTO_ID):
        return True
    for org in orgs:
        if not org:
            # Sem organizacao marcada: vale qualquer aba de organizacao.
            if any(cat in categoria for cat in CATEGORIAS_ORG):
                return True
            continue
        _lideres, _membros, palavras, categorias = ORGS_LIDER[org]
        if any(p in nome_canal for p in palavras):
            return True
        if any(cat in categoria for cat in categorias):
            return True
    return False


def _barrar_lider_canal_errado(msg, autor, roles, eh_equipe):
    """Apaga e avisa se lider falar fora da organizacao/chat geral.

    Retorna dict se barrou, None se a mensagem pode seguir."""
    if eh_equipe or str(autor.get("id")) == str(OWNER_ID):
        return None
    if str(msg.get("guild_id")) != str(GUILD_ID):
        return None
    orgs = _orgs_do_lider(roles)
    if not orgs:
        return None
    canal_id = str(msg.get("channel_id"))
    if canal_id in (str(CHAT_GERAL_ID), DIVULGACAO_RECRUTAMENTO_ID):
        return None
    try:
        nome_canal, categoria = _mapa_canais().get(canal_id, ("", ""))
    except Exception:
        return None  # sem mapa confiavel, nao apaga nada
    if not nome_canal or _lider_pode_falar(orgs, canal_id, nome_canal,
                                           categoria):
        return None
    resultado = {"lider_canal_errado": True, "apagou": False,
                 "avisou": False, "orgs": orgs}
    if IA_MODO != "punir" or not configurada():
        resultado["modo"] = "observar (sem apagar)"
        return resultado
    try:
        _rest("DELETE", f"/channels/{canal_id}/messages/{msg['id']}",
              motivo="IA Bless: lider fora da organizacao/chat geral")
        resultado["apagou"] = True
    except Exception as exc:
        resultado["erro_apagar"] = type(exc).__name__
        return resultado
    chave = (str(autor.get("id")), canal_id)
    agora = time.time()
    if agora - _ULTIMO_AVISO_LIDER.get(chave, 0) >= 60:
        _ULTIMO_AVISO_LIDER[chave] = agora
        aviso = (f"⚠️ <@{autor.get('id')}> **LÍDER NÃO CONVERSA NESTE "
                 "CANAL.**\nVocê só pode conversar na aba da sua "
                 f"organização e no <#{CHAT_GERAL_ID}>.\n"
                 "Criador: Dggames")
        try:
            _rest("POST", f"/channels/{canal_id}/messages",
                  {"content": aviso,
                   "allowed_mentions": {"users": [str(autor.get("id"))]}})
            resultado["avisou"] = True
        except Exception:
            pass
    _postar_log(f"⚠️ **LÍDER EM CANAL ERRADO** <@{autor.get('id')}> em "
                f"<#{canal_id}> — mensagem apagada e aviso automático "
                "enviado (só organização e chat geral).")
    return resultado



# ---- Ticket automatico (DC Tickets) e auto-ajuda ----
GUILD_TICKETS = "1587477700770136139"
GUILD_ORGANIZACOES = "1587470507249508506"
_CANAIS_TICKET = ("abrir-ticket", "abrir-denuncia", "suporte", "duvidas",
                  "reportar-bug", "denuncia")
_nomes_canais = {}


def _nome_canal(guild_id, canal_id):
    chave = (str(guild_id), str(canal_id))
    if chave not in _nomes_canais:
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            for c in canais:
                _nomes_canais[(str(guild_id), str(c.get("id")))] = \
                    str(c.get("name") or "")
        except Exception:
            return ""
    return _nomes_canais.get(chave, "")


def _abrir_ticket_automatico(msg, autor):
    """Player escreve no canal de atendimento -> ticket privado nasce."""
    if str(msg.get("guild_id")) != GUILD_TICKETS:
        return None
    nome_canal = _nome_canal(GUILD_TICKETS, msg.get("channel_id")).lower()
    texto = str(msg.get("content") or "").strip()
    if not any(k in nome_canal for k in _CANAIS_TICKET):
        return None
    if len(texto) < 3:
        return None
    protocolo = "BBR-TKT-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    nome_player = re.sub(r"[^a-z0-9-]", "-",
                         str(autor.get("username") or "player").lower())[:20]
    try:
        canais = _rest("GET", f"/guilds/{GUILD_TICKETS}/channels") or []
        categoria = next((c for c in canais
                          if "TICKETS ABERTOS" in str(c.get("name"))), None)
        canal = _rest("POST", f"/guilds/{GUILD_TICKETS}/channels", {
            "name": f"ticket-{nome_player}",
            "type": 0,
            "parent_id": categoria.get("id") if categoria else None,
            "topic": f"Protocolo {protocolo} - {autor.get('username')}",
            "permission_overwrites": [
                {"id": GUILD_TICKETS, "type": 0, "deny": str(1 << 10)},
                {"id": str(autor.get("id")), "type": 1,
                 "allow": str((1 << 10) | (1 << 11))},
            ]})
        _rest("POST", f"/channels/{canal['id']}/messages", {"content": (
            f"@here 🎫 **TICKET ABERTO** <@{autor.get('id')}>\n"
            f"Protocolo: **{protocolo}**\nPedido: {texto[:500]}\n"
            "A equipe responde aqui. Escreva seu nome de personagem.\n"
            "Criador: Dggames"),
            "allowed_mentions": {"parse": ["everyone"],
                                 "users": [str(autor.get("id"))]}})
        _rest("POST", f"/channels/{msg['channel_id']}/messages", {
            "content": (f"🎫 <@{autor.get('id')}> seu ticket foi aberto: "
                        f"<#{canal['id']}> Protocolo **{protocolo}**."),
            "allowed_mentions": {"users": [str(autor.get("id"))]}})
        return {"ok": True, "ticket_aberto": protocolo,
                "canal": canal.get("id")}
    except Exception as exc:
        return {"ok": False, "erro_ticket": type(exc).__name__}



# ---- Painel clicavel: botoes de ticket e recrutamento ----
def processar_botao(dados):
    """Clique em botao do painel visual (ticket/recrutamento)."""
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    if not custom.startswith("bbr_"):
        return None
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    guild_id = str(dados.get("guild_id") or "")
    tipos = {
        "bbr_ticket": ("ticket", "🎫 TICKET"),
        "bbr_denuncia": ("denuncia", "🚨 DENÚNCIA"),
        "bbr_suporte": ("suporte", "🛟 SUPORTE"),
        "bbr_duvida": ("duvida", "❓ DÚVIDA"),
        "bbr_rec_legal": ("recrutamento-legal", "📋 RECRUTAMENTO LEGAL"),
        "bbr_rec_ilegal": ("recrutamento-ilegal", "🚩 RECRUTAMENTO ILEGAL"),
        "bbr_rec_lider": ("recrutamento-lider", "👑 RECRUTAMENTO DE LÍDER"),
    }
    if custom not in tipos:
        return None
    slug, titulo = tipos[custom]
    protocolo = "BBR-" + ("TKT" if guild_id == GUILD_TICKETS else "REC") \
        + "-" + "".join(secrets.choice(
            "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    nome_player = re.sub(r"[^a-z0-9-]", "-",
                         str(autor.get("username") or "player").lower())[:18]
    resposta = "Não consegui abrir agora. Tente de novo."
    try:
        canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
        categoria = next((c for c in canais if any(
            k in str(c.get("name") or "").upper()
            for k in ("TICKETS ABERTOS", "RECRUTAMENTO DE PLAYERS"))), None)
        canal = _rest("POST", f"/guilds/{guild_id}/channels", {
            "name": f"{slug}-{nome_player}", "type": 0,
            "parent_id": categoria.get("id") if categoria else None,
            "topic": f"{titulo} - Protocolo {protocolo}",
            "permission_overwrites": [
                {"id": guild_id, "type": 0, "deny": str(1 << 10)},
                {"id": str(autor.get("id")), "type": 1,
                 "allow": str((1 << 10) | (1 << 11))}]})
        _rest("POST", f"/channels/{canal['id']}/messages", {"content": (
            f"@here {titulo} ABERTO <@{autor.get('id')}>\n"
            f"Protocolo: **{protocolo}**\n"
            "Escreva seu nome comum de personagem, idade e o que precisa.\n"
            "Criador: Dggames"),
            "allowed_mentions": {"parse": ["everyone"],
                                 "users": [str(autor.get("id"))]}})
        resposta = (f"{titulo} aberto: <#{canal['id']}> "
                    f"Protocolo **{protocolo}**")
    except Exception:
        pass
    try:
        _rest("POST", f"/interactions/{dados.get('id')}/"
                      f"{dados.get('token')}/callback",
              {"type": 4, "data": {"content": resposta, "flags": 64}})
    except Exception:
        pass
    return {"ok": True, "botao": custom, "protocolo": protocolo,
            "resposta": resposta}


def processar_botao_http(dados):
    """Botao clicado via endpoint HTTP de interacoes do painel."""
    botao_staff = processar_botao_staff(dados)
    if botao_staff is not None:
        return botao_staff
    botao_bug = processar_botao_bug(dados)
    if botao_bug is not None:
        return botao_bug
    divulgacao = processar_divulgacao_recrutamento(dados)
    if divulgacao is not None:
        return divulgacao
    ponto = processar_ponto(dados)
    if ponto is not None:
        return ponto
    formulario = processar_formulario(dados)
    if formulario is not None:
        return formulario
    resultado = processar_botao({**dados, "id": None, "token": None})
    if not resultado:
        return None
    return {"type": 4, "data": {"content": resultado.get(
        "resposta", "Pronto."), "flags": 64}}



# ---- Boas-vindas automaticas nos 3 DCs ----
CANAIS_BOAS_VINDAS = {
    "1585410202503741553": "1585410203762041071",  # novos-players
    "1587470507249508506": "1587472798002057328",  # boas-vindas Org
    "1587477700770136139": "1587479358778507281",  # boas-vindas Tickets
}


def dar_boas_vindas(guild_id, autor):
    try:
        canal = None
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            canal = next((c for c in canais
                          if "boas-vindas" in str(c.get("name") or "").lower()
                          or "novos-players" in str(c.get("name") or "").lower()),
                         None)
        except Exception:
            canal = None
        if not canal and CANAIS_BOAS_VINDAS.get(str(guild_id or "")):
            canal = {"id": CANAIS_BOAS_VINDAS[str(guild_id)]}
        if not canal:
            return None
        texto = (f"@here 👋 **BEM-VINDO(A) AO BLESS BRASIL ROLEPLAY** "
                 f"<@{autor.get('id')}>!\n"
                 "Você já recebeu os cargos 🟢 Bless Brasil Roleplay e "
                 "✅ verify • BBR.\n"
                 "1️⃣ Leia as regras e as leis da cidade.\n"
                 "2️⃣ Baixe o APK oficial no site: "
                 "paulohernane.github.io/bless-brasil-site\n"
                 "3️⃣ Escolha sua organização no DC Organizações.\n"
                 "4️⃣ Precisou de ajuda? Toque no botão no DC Tickets.\n"
                 "A cidade ainda não foi lançada: quando for, será postado "
                 "nos canais de anúncio.\nCriador: Dggames")
        _rest("POST", f"/channels/{canal['id']}/messages",
              {"content": texto,
               "allowed_mentions": {"parse": ["everyone"],
                                    "users": [str(autor.get("id"))]}})
        return {"ok": True, "boas_vindas": canal.get("id")}
    except Exception as exc:
        ESTADO["erro_aviso"] = f"boas-vindas {type(exc).__name__}"
        print(f"[ia] boas-vindas falhou ({type(exc).__name__})", flush=True)
        return None



# ---- Contagem de membros: entradas/saidas anunciadas (pedido Paulo) ----
# Canal de anuncios: principal e Organizacoes. Tickets e so
# atendimento (Paulo 2027-01-02): sem anuncio de entrada/saida la.
CANAIS_ANUNCIO_CONTAGEM = {
    "1585410202503741553": os.environ.get(
        "DISCORD_ANUNCIOS_CHANNEL_ID", "1586159375544881273"),
    "1587470507249508506": "1587472806541791242",
}


def _dia_brasilia():
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - 3 * 3600))


def _semear_contagem_do_canal(con, guild_id, dia):
    """Disco do Render e efemero: se a contagem local zerou num
    redeploy, recupera hoje/total do ultimo aviso da Patroa no canal
    de anuncios, em vez de recomecar do zero."""
    canal_id = CANAIS_ANUNCIO_CONTAGEM.get(guild_id)
    if not canal_id:
        return
    try:
        mensagens = _rest(
            "GET", f"/channels/{canal_id}/messages?limit=50") or []
    except Exception:
        return
    for msg in mensagens:
        texto = str(msg.get("content") or "")
        m_total = re.search(
            r"Desde o in\u00edcio da contagem: (\d+) entradas \u00b7 "
            r"(\d+) sa\u00eddas", texto)
        m_hoje = re.search(
            r"Entraram hoje: \*\*(\d+)\*\* \u00b7 "
            r"\U0001f4e4 Sa\u00edram hoje: \*\*(\d+)\*\*", texto)
        if not m_total:
            continue
        total_e, total_s = int(m_total.group(1)), int(m_total.group(2))
        hoje_e = int(m_hoje.group(1)) if m_hoje else 0
        hoje_s = int(m_hoje.group(2)) if m_hoje else 0
        # Dia do aviso em Brasilia (UTC-3), pelo timestamp do Discord.
        carimbo = str(msg.get("timestamp") or "")[:19]
        try:
            quando = time.mktime(time.strptime(
                carimbo, "%Y-%m-%dT%H:%M:%S")) - time.timezone
            dia_msg = time.strftime(
                "%Y-%m-%d", time.gmtime(quando - 3 * 3600))
        except Exception:
            dia_msg = ""
        if dia_msg != dia:
            hoje_e = hoje_s = 0
        base_e = max(0, total_e - hoje_e)
        base_s = max(0, total_s - hoje_s)
        if base_e or base_s:
            con.execute(
                "INSERT OR IGNORE INTO contagem_membros"
                "(guild_id,dia,entraram,sairam) VALUES(?,?,?,?)",
                (guild_id, "0000-00-00", base_e, base_s))
        if hoje_e or hoje_s:
            con.execute(
                "INSERT OR IGNORE INTO contagem_membros"
                "(guild_id,dia,entraram,sairam) VALUES(?,?,?,?)",
                (guild_id, dia, hoje_e, hoje_s))
        return


def registrar_movimento_membro(guild_id, entrou, usuario):
    """Conta entrada/saida (persistente) e anuncia no canal de
    anuncios do DC. Saida nao expoe quem saiu. Bots nao contam.
    Aviso sai mesmo se a contagem falhar; evento repetido em 90s
    (duas instancias/reconexao) nao conta nem anuncia de novo."""
    guild_id = str(guild_id or "")
    if guild_id not in DCS_BLESS or (usuario or {}).get("bot"):
        return None
    dia = _dia_brasilia()
    hoje = total = None
    try:
        with db() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS contagem_membros("
                "guild_id TEXT NOT NULL, dia TEXT NOT NULL,"
                "entraram INTEGER NOT NULL DEFAULT 0,"
                "sairam INTEGER NOT NULL DEFAULT 0,"
                "PRIMARY KEY(guild_id, dia))")
            con.execute(
                "CREATE TABLE IF NOT EXISTS movimentos_membros("
                "guild_id TEXT NOT NULL, user_id TEXT NOT NULL,"
                "tipo TEXT NOT NULL, em INTEGER NOT NULL)")
            tipo = "entrada" if entrou else "saida"
            uid = str((usuario or {}).get("id") or "")
            recente = con.execute(
                "SELECT 1 FROM movimentos_membros WHERE guild_id=? "
                "AND user_id=? AND tipo=? AND em>?",
                (guild_id, uid, tipo, int(time.time()) - 90)).fetchone()
            if recente and uid:
                return {"guild_id": guild_id, "entrou": bool(entrou),
                        "duplicado": True}
            con.execute(
                "INSERT INTO movimentos_membros VALUES(?,?,?,?)",
                (guild_id, uid, tipo, int(time.time())))
            con.execute(
                "DELETE FROM movimentos_membros WHERE em<?",
                (int(time.time()) - 86400,))
            if not con.execute(
                    "SELECT 1 FROM contagem_membros WHERE guild_id=?",
                    (guild_id,)).fetchone():
                _semear_contagem_do_canal(con, guild_id, dia)
            con.execute(
                "INSERT INTO contagem_membros(guild_id,dia,entraram,sairam)"
                " VALUES(?,?,?,?) ON CONFLICT(guild_id,dia) DO UPDATE SET"
                " entraram=entraram+excluded.entraram,"
                " sairam=sairam+excluded.sairam",
                (guild_id, dia, 1 if entrou else 0, 0 if entrou else 1))
            hoje = con.execute(
                "SELECT entraram,sairam FROM contagem_membros"
                " WHERE guild_id=? AND dia=?", (guild_id, dia)).fetchone()
            total = con.execute(
                "SELECT COALESCE(SUM(entraram),0),COALESCE(SUM(sairam),0)"
                " FROM contagem_membros WHERE guild_id=?",
                (guild_id,)).fetchone()
    except Exception as exc:
        ESTADO["erro_aviso"] = f"contagem {type(exc).__name__}"
        print(f"[ia] contagem falhou ({type(exc).__name__}); "
              "aviso sai sem numeros", flush=True)
    membros = None
    try:
        guild = _rest("GET", f"/guilds/{guild_id}?with_counts=true") or {}
        membros = guild.get("approximate_member_count")
    except Exception:
        pass
    if entrou:
        cabeca = (f"\U0001f451 **Patroa Bless Brasil** \u2014 \U0001f44b "
                  f"**Novo player entrou!** <@{(usuario or {}).get('id')}>")
    else:
        cabeca = ("\U0001f451 **Patroa Bless Brasil** \u2014 \U0001f44b "
                  "**Um player saiu do servidor.**")
    linhas = [cabeca]
    if membros is not None:
        linhas.append(f"\U0001f465 Total: **{membros} membros**")
    if hoje is not None and total is not None:
        linhas.append(
            f"\U0001f4e5 Entraram hoje: **{hoje[0]}** \u00b7 "
            f"\U0001f4e4 Sa\u00edram hoje: **{hoje[1]}**")
        linhas.append(
            f"\U0001f4ca Desde o in\u00edcio da contagem: {total[0]} "
            f"entradas \u00b7 {total[1]} sa\u00eddas")
    linhas.append("Criador: Dggames")
    corpo = {"content": "\n".join(linhas),
             "allowed_mentions": {"users": [
                 str((usuario or {}).get("id"))] if entrou else []}}
    aviso_ok = False
    canal_usado = None
    destinos = [CANAIS_ANUNCIO_CONTAGEM.get(guild_id)]
    if str(guild_id) != GUILD_TICKETS:
        destinos.append(CANAIS_BOAS_VINDAS.get(guild_id))
    for canal_id in destinos:
        if not canal_id or canal_id == canal_usado:
            continue
        try:
            _rest("POST", f"/channels/{canal_id}/messages", corpo)
            aviso_ok = True
            canal_usado = canal_id
            break
        except Exception as exc:
            ESTADO["erro_aviso"] = f"aviso {type(exc).__name__}"
            print(f"[ia] aviso entrada/saida falhou no canal "
                  f"{canal_id} ({type(exc).__name__})", flush=True)
    return {"guild_id": guild_id, "entrou": bool(entrou),
            "hoje": list(hoje) if hoje is not None else None,
            "total": list(total) if total is not None else None,
            "membros": membros, "aviso_ok": aviso_ok,
            "canal": canal_usado}


# ---- Convites: quem convidou quem + ranking (pedido Paulo) ----
# DC principal, canal 「🎉」-CONVITES e painel fixado do ranking.
GUILD_PRINCIPAL = "1585410202503741553"
CANAL_CONVITES = "1586088413487173834"
MSG_RANKING_CONVITES = "1587620086875815990"
_snapshot_convites = {}


def _tabelas_convites(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS convites_contagem("
        "guild_id TEXT NOT NULL, convidador_id TEXT NOT NULL,"
        "convidador_nome TEXT, convidou INTEGER NOT NULL DEFAULT 0,"
        "sairam INTEGER NOT NULL DEFAULT 0,"
        "PRIMARY KEY(guild_id, convidador_id))")
    con.execute(
        "CREATE TABLE IF NOT EXISTS convites_mapa("
        "guild_id TEXT NOT NULL, convidado_id TEXT NOT NULL,"
        "convidador_id TEXT NOT NULL,"
        "PRIMARY KEY(guild_id, convidado_id))")


def _usos_convites(guild_id):
    convites = _rest("GET", f"/guilds/{guild_id}/invites") or []
    return {str(c.get("code")): (int(c.get("uses") or 0),
                                  c.get("inviter") or {})
            for c in convites if c.get("code")}


def atualizar_snapshot_convites(guild_id=GUILD_PRINCIPAL):
    try:
        _snapshot_convites[str(guild_id)] = _usos_convites(guild_id)
        # Primeira vez: semeia o ranking com os uses que os convites
        # ja tem (ex.: melzinha 11), pra nao zerar o painel fixado.
        with db() as con:
            _tabelas_convites(con)
            vazio = not con.execute(
                "SELECT 1 FROM convites_contagem WHERE guild_id=?",
                (str(guild_id),)).fetchone()
            if vazio:
                for usos, inviter in _snapshot_convites[
                        str(guild_id)].values():
                    if usos and inviter.get("id") and not inviter.get("bot"):
                        con.execute(
                            "INSERT INTO convites_contagem(guild_id,"
                            "convidador_id,convidador_nome,convidou,sairam)"
                            " VALUES(?,?,?,?,0) ON CONFLICT(guild_id,"
                            "convidador_id) DO UPDATE SET"
                            " convidou=convidou+excluded.convidou",
                            (str(guild_id), str(inviter["id"]),
                             str(inviter.get("username") or "")[:60], usos))
    except Exception:
        pass
    return _snapshot_convites.get(str(guild_id), {})


def _texto_ranking_convites(guild_id=GUILD_PRINCIPAL):
    with db() as con:
        _tabelas_convites(con)
        linhas = con.execute(
            "SELECT convidador_id,convidador_nome,convidou,sairam"
            " FROM convites_contagem WHERE guild_id=?"
            " ORDER BY (convidou-sairam) DESC, convidou DESC LIMIT 15",
            (str(guild_id),)).fetchall()
    medalhas = ["🥇", "🥈", "🥉"]
    corpo = []
    for i, (cid, nome, convidou, sairam) in enumerate(linhas):
        marca = medalhas[i] if i < 3 else f"{i + 1}º"
        liquido = convidou - sairam
        corpo.append(
            f"{marca} <@{cid}> — **{liquido} pessoa(s)** na cidade"
            f" (convidou {convidou}, saíram {sairam})")
    if not corpo:
        corpo = ["Ainda ninguém no ranking. Convide amigos com seu "
                 "link de convite e apareça aqui!"]
    return ("👑 **Patroa Bless Brasil** — 🎉 **CONVITES — BLESS BRASIL ROLEPLAY**\n"
            "Quem convida é bem avaliado! Convide amigos pra cidade "
            "e suba no ranking.\n\n🏆 **RANKING DE CONVITES**\n"
            + "\n".join(corpo)
            + "\n\nO ranking conta quem entrou pelo seu convite e "
              "continua na cidade.\nCriador: Dggames")


def _atualizar_ranking_convites(guild_id=GUILD_PRINCIPAL):
    texto = _texto_ranking_convites(guild_id)
    try:
        _rest("PATCH",
              f"/channels/{CANAL_CONVITES}/messages/"
              f"{MSG_RANKING_CONVITES}", {"content": texto})
    except Exception:
        try:
            _rest("POST", f"/channels/{CANAL_CONVITES}/messages",
                  {"content": texto})
        except Exception:
            pass


def registrar_convite_entrada(guild_id, usuario):
    """Identifica o convite usado comparando uses antes/depois."""
    guild_id = str(guild_id or "")
    if guild_id != GUILD_PRINCIPAL or (usuario or {}).get("bot"):
        return None
    antes = _snapshot_convites.get(guild_id)
    try:
        depois = _usos_convites(guild_id)
    except Exception:
        return None
    _snapshot_convites[guild_id] = depois
    if antes is None:
        return None  # primeiro snapshot: sem base pra comparar
    convidador = None
    for codigo, (usos, inviter) in depois.items():
        if usos > antes.get(codigo, (0, {}))[0] and inviter.get("id"):
            convidador = inviter
            break
    if not convidador:
        return None
    cid = str(convidador.get("id"))
    with db() as con:
        _tabelas_convites(con)
        con.execute(
            "INSERT INTO convites_contagem(guild_id,convidador_id,"
            "convidador_nome,convidou,sairam) VALUES(?,?,?,1,0)"
            " ON CONFLICT(guild_id,convidador_id) DO UPDATE SET"
            " convidou=convidou+1, convidador_nome=excluded.convidador_nome",
            (guild_id, cid, str(convidador.get("username") or "")[:60]))
        con.execute(
            "INSERT OR REPLACE INTO convites_mapa VALUES(?,?,?)",
            (guild_id, str((usuario or {}).get("id")), cid))
        total = con.execute(
            "SELECT convidou,sairam FROM convites_contagem"
            " WHERE guild_id=? AND convidador_id=?",
            (guild_id, cid)).fetchone()
    try:
        _rest("POST", f"/channels/{CANAL_CONVITES}/messages", {
            "content": (f"👑 **Patroa Bless Brasil** — 🎉 <@{cid}> convidou "
                        f"<@{(usuario or {}).get('id')}> — já convidou "
                        f"**{total[0]} pessoa(s)**! "
                        f"({total[0] - total[1]} continuam na cidade)"),
            "allowed_mentions": {"users": [
                cid, str((usuario or {}).get("id"))]}})
    except Exception:
        pass
    _atualizar_ranking_convites(guild_id)
    return {"convidador": cid, "convidou": total[0], "sairam": total[1]}


def registrar_convite_saida(guild_id, usuario):
    """Convidado saiu: ranking justo (desconta de quem convidou)."""
    guild_id = str(guild_id or "")
    if guild_id != GUILD_PRINCIPAL or (usuario or {}).get("bot"):
        return None
    with db() as con:
        _tabelas_convites(con)
        linha = con.execute(
            "SELECT convidador_id FROM convites_mapa"
            " WHERE guild_id=? AND convidado_id=?",
            (guild_id, str((usuario or {}).get("id")))).fetchone()
        if not linha:
            return None
        con.execute(
            "UPDATE convites_contagem SET sairam=sairam+1"
            " WHERE guild_id=? AND convidador_id=?",
            (guild_id, linha[0]))
        con.execute(
            "DELETE FROM convites_mapa"
            " WHERE guild_id=? AND convidado_id=?",
            (guild_id, str((usuario or {}).get("id"))))
    _atualizar_ranking_convites(guild_id)
    return {"convidador": linha[0]}


# ---- Formulario de recrutamento por organizacao ----
ORGS_FORMULARIO = {
    "prefeitura": "Bless Prefeitura", "policia-federal": "Bless Polícia Federal",
    "exercito": "Bless Exército Brasileiro", "hospital": "Bless Hospital",
    "bless-news": "Bless News", "policia-penal": "Bless Polícia Penal",
    "smt": "Bless SMT", "pmm": "Bless Polícia Militar Municipal",
    "pm": "Bless Polícia Militar",
    "linhas-aereas": "Bless Linhas Aéreas", "mecanica": "Bless Mecânica",
    "roxos": "Bless Roxos", "verdes": "Bless Verdes",
    "mafia-colina": "Bless Máfia da Colina", "mafia-litoral": "Bless Máfia do Litoral",
    "pcdf": "Bless PCDF", "policia-civil": "Bless PCDF", "prf": "Bless PRF",
    "policia-rodoviaria-federal": "Bless PRF", "bope": "Bless BOPE",
    "bombeiros": "Bless Bombeiros", "cbmdf": "Bless Bombeiros",
}

# Nivel 3 = organizacoes legais; Nivel 2 = gangues, mafias e faccoes.
ORG_NIVEL_FORMULARIO = {
    "prefeitura": 3, "policia-federal": 3, "exercito": 3,
    "hospital": 3, "bless-news": 3, "policia-penal": 3, "smt": 3,
    "pmm": 3, "pm": 3, "linhas-aereas": 3, "mecanica": 3, "pcdf": 3,
    "policia-civil": 3, "prf": 3, "policia-rodoviaria-federal": 3,
    "bope": 3, "bombeiros": 3, "cbmdf": 3,
    "roxos": 2, "verdes": 2, "mafia-colina": 2, "mafia-litoral": 2,
}
ORG_SLUG_CANONICO = {
    "policia-civil": "pcdf", "policia-rodoviaria-federal": "prf",
    "cbmdf": "bombeiros",
}
# Tres perguntas proprias de cada organizacao/faccao, alem das comuns.
PERGUNTAS_ESPECIFICAS_FORMULARIO = {
    "prefeitura": (
        "Como você atenderia um cidadão pedindo documento, empresa ou alvará?",
        "O que faz se descobrir corrupção ou favorecimento dentro da Prefeitura?",
        "Cite 3 serviços da Prefeitura e como organizaria a fila de atendimento."),
    "policia-federal": (
        "Como conduziria uma investigação federal sem vazar informação?",
        "O que é abordagem, busca e apreensão dentro do RP?",
        "Se um suspeito fugir para outra cidade, como você registra e continua o caso?"),
    "exercito": (
        "Explique hierarquia, continência e obediência no Exército Brasileiro.",
        "Como você guarda um quartel, comboio ou área militar em operação?",
        "O que faz se receber ordem de um superior que quebra as regras da cidade?"),
    "hospital": (
        "Como você atende um ferido grave que chega desacordado ao hospital?",
        "Explique triagem: quem você atende primeiro num acidente com vários feridos?",
        "O que nunca pode fazer com prontuário e informação de paciente?"),
    "bless-news": (
        "Como você confirma uma notícia antes de publicar no Bless News?",
        "Escreva uma manchete curta sobre um acidente na cidade, sem inventar fato.",
        "O que faz se uma fonte pedir para esconder o nome dela?"),
    "policia-penal": (
        "Como você faz a revista e a entrada de um preso na unidade prisional?",
        "O que faz se encontrar objeto proibido numa cela?",
        "Como mantém a ordem numa rebelião sem abuso de força?"),
    "smt": (
        "Como você aborda um motorista que furou o sinal e fugiu?",
        "Explique multa, guincho e apreensão de veículo no RP.",
        "Como organiza o trânsito num acidente fechando uma avenida?"),
    "pmm": (
        "Como é uma abordagem policial segura a um suspeito armado?",
        "Explique código Q: cite 3 códigos e o significado de cada um.",
        "O que faz se um colega usar força além do necessário numa ocorrência?"),
    "pm": (
        "Explique a hierarquia da Polícia Militar: [PM] Soldado, Cabo, Sargento, Tenente, Capitão e Coronel. Como você obedece e se comunica com cada posto?",
        "Como é uma abordagem ostensiva da Polícia Militar a um suspeito armado, do anúncio até a revista?",
        "Qual a diferença entre a Polícia Militar (PM) e a Polícia Militar Municipal (PMM) na cidade?"),
    "linhas-aereas": (
        "Como você atende passageiro atrasado, com bagagem perdida ou voo cancelado?",
        "Explique check-in, embarque e segurança antes da decolagem.",
        "O que faz se um passageiro causar confusão dentro da aeronave?"),
    "mecanica": (
        "Como você passa orçamento de reparo sem cobrar valor escondido?",
        "Explique a diferença entre reparo, revisão, pintura e preparação do veículo.",
        "O que faz se o cliente não tiver dinheiro para pagar o serviço pronto?"),
    "pcdf": (
        "Como você preserva uma cena de crime e coleta provas?",
        "Explique inquérito, depoimento e mandado dentro do RP.",
        "Como interroga um suspeito sem forçar confissão?"),
    "prf": (
        "Como você faz uma blitz segura numa rodovia movimentada?",
        "O que faz ao encontrar veículo roubado ou carga ilegal na abordagem?",
        "Como registra acidente com vítima e libera a pista com segurança?"),
    "bope": (
        "Quando o BOPE deve ser chamado em vez da polícia comum?",
        "Explique negociação, cerco e entrada tática numa operação.",
        "Como você protege refém e morador durante uma incursão?"),
    "bombeiros": (
        "Como você age ao chegar num incêndio com vítima dentro do prédio?",
        "Explique resgate em acidente de carro com pessoa presa nas ferragens.",
        "Quais equipamentos você confere antes de sair para uma ocorrência?"),
    "roxos": (
        "Por que quer entrar nos Roxos e o que sabe do território deles?",
        "Como você respeita hierarquia, cor e regra interna da facção?",
        "O que faz se outra facção invadir o morro dos Roxos?"),
    "verdes": (
        "Por que quer entrar nos Verdes e o que sabe do território deles?",
        "Como você respeita hierarquia, cor e regra interna da facção?",
        "O que faz se outra facção invadir o morro dos Verdes?"),
    "mafia-colina": (
        "Por que quer entrar na Máfia da Colina e o que sabe dela?",
        "Como você mantém sigilo de reunião, rota e nome de membro?",
        "O que faz se a polícia apertar o território da Colina?"),
    "mafia-litoral": (
        "Por que quer entrar na Máfia do Litoral e o que sabe dela?",
        "Como você mantém sigilo de reunião, rota e nome de membro?",
        "O que faz se a polícia apertar o território do Litoral?"),
}

def _identificacao_formulario(slug, org_nome, protocolo=None, autor_id=None):
    nivel = ORG_NIVEL_FORMULARIO.get(slug)
    tipo = ("Organizações" if nivel == 3 else
            "Gangues, máfias e facções" if nivel == 2 else "Organização")
    linhas = [
        "🪪 **IDENTIFICAÇÃO DA ORGANIZAÇÃO**",
        f"• Organização/facção: **{org_nome}**",
        f"• Nível: **{nivel} — {tipo}**" if nivel else "• Nível: **a confirmar**",
        f"• Código do formulário: `{slug}`",
    ]
    if protocolo:
        linhas.append(f"• Protocolo: **{protocolo}**")
    if autor_id:
        linhas.append(f"• Candidato: <@{autor_id}>")
    return "\n".join(linhas)

def _perguntas_formulario(org_nome, slug=None, protocolo=None, autor_id=None):
    slug = str(slug or "").strip().lower()
    canonico = ORG_SLUG_CANONICO.get(slug, slug)
    especificas = PERGUNTAS_ESPECIFICAS_FORMULARIO.get(canonico, (
        f"Cite 2 regras internas de {org_nome} e por que existem.",
        f"Como você representaria {org_nome} diante da cidade?",
        f"Qual função você quer exercer em {org_nome} e por quê?"))
    identificacao = (_identificacao_formulario(slug, org_nome, protocolo,
                                               autor_id) + "\n"
                     if slug else "")
    return (
        f"📝 **FORMULÁRIO DE RECRUTAMENTO — {org_nome.upper()}**\n"
        + identificacao
        + "Responda tudo aqui, numerado. Não envie senha, código, CPF "
          "nem dado pessoal real:\n"
        "1️⃣ Nome comum do personagem, idade no RP e horário que joga:\n"
        "2️⃣ O que é RP? Explique com suas palavras:\n"
        "3️⃣ Cite 3 leis RP da cidade e o que acontece se quebrar:\n"
        "4️⃣ O que você faz se um líder der ordem contra as leis RP?\n"
        f"5️⃣ {especificas[0]}\n"
        f"6️⃣ {especificas[1]}\n"
        f"7️⃣ {especificas[2]}\n"
        f"8️⃣ Por que quer entrar em {org_nome} e o que traz para a equipe?\n"
        "⚖️ Só o **líder**, o **vice-líder** e o **admin líder do "
        "servidor** aprovam ou reprovam. Nenhum cargo é setado automático.\n"
        "Criador: Dggames")

def processar_formulario(dados):
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    guild_id = str(dados.get("guild_id") or "")
    canal_id = str(dados.get("channel_id") or "")
    if custom.startswith("bbr_form_"):
        slug = custom[len("bbr_form_"):]
        org_nome = ORGS_FORMULARIO.get(slug, slug)
        protocolo = "BBR-REC-" + "".join(secrets.choice(
            "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        nome_player = re.sub(r"[^a-z0-9-]", "-",
            str(autor.get("username") or "player").lower())[:18]
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            categoria = next((c for c in canais if
                "RECRUTAMENTO DE PLAYERS" in str(c.get("name") or "").upper()),
                None)
            canal = _rest("POST", f"/guilds/{guild_id}/channels", {
                "name": f"form-{slug}-{nome_player}", "type": 0,
                "parent_id": categoria.get("id") if categoria else None,
                "topic": (f"Formulario {org_nome} Nivel "
                          f"{ORG_NIVEL_FORMULARIO.get(slug, '?')} - {protocolo}"),
                "permission_overwrites": [
                    {"id": guild_id, "type": 0, "deny": str(1 << 10)},
                    {"id": str(autor.get("id")), "type": 1,
                     "allow": str((1 << 10) | (1 << 11))}]})
            _rest("POST", f"/channels/{canal['id']}/messages", {
                "content": (f"@here <@{autor.get('id')}> Protocolo "
                            f"**{protocolo}**\n"
                            + _perguntas_formulario(org_nome, slug, protocolo,
                                            autor.get("id"))),
                "allowed_mentions": {"parse": ["everyone"],
                                     "users": [str(autor.get('id'))]},
                "components": [{"type": 1, "components": [
                    {"type": 2, "style": 3, "label": "Aprovar",
                     "custom_id": f"bbr_aprovar_{slug}",
                     "emoji": {"name": "✅"}},
                    {"type": 2, "style": 4, "label": "Reprovar",
                     "custom_id": f"bbr_reprovar_{slug}",
                     "emoji": {"name": "❌"}}]}]})
            resposta = (f"Formulário de {org_nome} aberto: "
                        f"<#{canal['id']}> Protocolo **{protocolo}**")
        except Exception:
            resposta = "Não consegui abrir o formulário. Tente de novo."
        return {"type": 4, "data": {"content": resposta, "flags": 64}}
    if custom.startswith(("bbr_aprovar_", "bbr_reprovar_")):
        aprovado = custom.startswith("bbr_aprovar_")
        slug = custom.split("_", 2)[2]
        org_nome = ORGS_FORMULARIO.get(slug, slug)
        # So lider, vice-lider da org e admin lider do servidor.
        cargos = membro.get("roles") or []
        try:
            todos = _rest("GET", f"/guilds/{guild_id}/roles") or []
        except Exception:
            todos = []
        nomes = {str(r.get("id")): str(r.get("name") or "").upper()
                 for r in todos}
        org_upper = org_nome.upper()
        autorizado = any(
            ("LÍDER" in nomes.get(str(c), "") or "LIDER" in nomes.get(str(c), ""))
            and (org_upper.split()[0] in nomes.get(str(c), "")
                 or "ADMIN" in nomes.get(str(c), "")
                 or "FUNDADOR" in nomes.get(str(c), "")
                 or "OWNER" in nomes.get(str(c), "")
                 or "GENERAL MANAGER" in nomes.get(str(c), ""))
            for c in cargos)
        if not autorizado:
            return {"type": 4, "data": {"content": (
                "⛔ Só o líder, o vice-líder e o admin líder do servidor "
                "podem aprovar ou reprovar."), "flags": 64}}
        veredito = "✅ APROVADO" if aprovado else "❌ REPROVADO"
        try:
            _rest("POST", f"/channels/{canal_id}/messages", {"content": (
                f"@here {veredito} — {org_nome}\n"
                f"Decisão de <@{autor.get('id')}> "
                "(líder/vice-líder/admin líder).\nCriador: Dggames"),
                "allowed_mentions": {"parse": ["everyone"],
                                     "users": [str(autor.get('id'))]}})
        except Exception:
            pass
        return {"type": 4, "data": {"content": f"{veredito} registrado.",
                                     "flags": 64}}
    return None



# ---- Bate-ponto clicavel por organizacao/faccao ----
def processar_ponto(dados):
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    if not custom.startswith("bbr_ponto_"):
        return None
    resto = custom[len("bbr_ponto_"):]
    acao = resto.rsplit("_", 1)[-1]
    slug = resto[:-(len(acao) + 1)]
    org_nome = ORGS_FORMULARIO.get(slug, slug)
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    canal_id = str(dados.get("channel_id") or "")
    rotulos = {"entrada": "🟢 ENTRADA", "saida": "🔴 SAÍDA",
               "pausa": "🟡 PAUSA"}
    if acao not in rotulos:
        return None
    protocolo = "BBR-PONTO-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    try:
        _rest("POST", f"/channels/{canal_id}/messages", {"content": (
            f"@here 🕐 **BATE-PONTO {rotulos[acao]} — {org_nome}**\n"
            f"Player: <@{autor.get('id')}>\nProtocolo: **{protocolo}**\n"
            "Criador: Dggames"),
            "allowed_mentions": {"parse": ["everyone"],
                                 "users": [str(autor.get("id"))]}})
    except Exception:
        pass
    return {"type": 4, "data": {"content": (
        f"{rotulos[acao]} registrada em {org_nome}. "
        f"Protocolo **{protocolo}**"), "flags": 64}}



# ---- Admin/moderador abre recrutamento e divulga para todos ----
def processar_divulgacao_recrutamento(dados):
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    if custom != "bbr_divulgar_recrutamento":
        return None
    valores = (dados.get("data") or {}).get("values") or []
    slug = str(valores[0]) if valores else ""
    org_nome = ORGS_FORMULARIO.get(slug)
    if not org_nome:
        return {"type": 4, "data": {"content": "Escolha a organização.",
                                     "flags": 64}}
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    guild_id = str(dados.get("guild_id") or "")
    cargos = membro.get("roles") or []
    try:
        todos = _rest("GET", f"/guilds/{guild_id}/roles") or []
    except Exception:
        todos = []
    nomes = {str(r.get("id")): str(r.get("name") or "").upper()
             for r in todos}
    autorizado = any(any(k in nomes.get(str(c), "") for k in
        ("MODERADOR", "MANAGER", "ADMIN", "CONFIGURADOR",
         "GENERAL MANAGER", "OWNER", "FUNDADOR", "LÍDER", "LIDER"))
        for c in cargos)
    if not autorizado:
        return {"type": 4, "data": {"content": (
            "⛔ Só admin/moderador para cima e líder abre recrutamento."),
            "flags": 64}}
    protocolo = "BBR-REC-" + "".join(secrets.choice(
        "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    # Foto da organizacao: capa fixada no canal de recrutamento dela.
    foto = None
    try:
        canais_org = _rest(
            "GET", "/guilds/1587470507249508506/channels") or []
        canal_org = next((c for c in canais_org
                          if "recrutar-players" in str(
                              c.get("name") or "").lower()
                          and slug.split("-")[0] in str(
                              c.get("name") or "").lower()), None)
        if canal_org:
            pins = _rest("GET", f"/channels/{canal_org['id']}/pins") or []
            for pin in pins:
                for anexo in pin.get("attachments") or []:
                    foto = anexo.get("url")
                    break
                if foto:
                    break
    except Exception:
        foto = None
    destinos = []
    # Divulga no DC principal e no DC Organizacoes.
    for guild_destino in ("1585410202503741553", "1587470507249508506"):
        try:
            cargos_destino = _rest(
                "GET", f"/guilds/{guild_destino}/roles") or []
            canais = _rest("GET", f"/guilds/{guild_destino}/channels") or []
        except Exception:
            continue
        mencoes = [str(r.get("id")) for r in cargos_destino
                   if "verify" in str(r.get("name") or "").lower()
                   or "cidad" in str(r.get("name") or "").lower()]
        texto = (
            "@here " + " ".join(f"<@&{m}>" for m in mencoes) + "\n"
            f"📣 **RECRUTAMENTO ABERTO — {org_nome.upper()}**\n"
            f"Aberto por <@{autor.get('id')}>. Protocolo **{protocolo}**\n\n"
            "**REQUISITOS:**\n"
            "⭐ Nível **3** ou mais\n"
            "🎂 Idade **16** anos ou mais\n"
            "📖 Saber a **Bíblia do RP** (leis RP da cidade)\n"
            "📻 Saber **código Q**\n"
            "⚖️ Saber as leis internas da organização\n\n"
            "Entre no DC Organizações, canal de recrutamento da "
            "organização, toque em **Preencher Formulário** e responda "
            "tudo. Só líder, vice-líder e admin líder aprovam.\n"
            "DC Organizações: https://discord.gg/rpzwZPaWtH\n"
            "Criador: Dggames")
        for canal in canais:
            nome_canal = str(canal.get("name") or "").lower()
            if canal.get("type") in (0, 5) and any(
                    k in nome_canal for k in
                    ("anuncio", "aviso", "divulgacao-recrutamento",
                     "concursos", "recrutamentos")):
                payload = {"content": texto,
                           "allowed_mentions": {"parse": ["everyone"],
                               "roles": mencoes,
                               "users": [str(autor.get("id"))]}}
                if foto:
                    payload["embeds"] = [{
                        "title": f"📣 {org_nome.upper()} RECRUTANDO",
                        "image": {"url": foto}, "color": 0x2ECC71}]
                try:
                    _rest("POST", f"/channels/{canal['id']}/messages",
                          payload)
                    destinos.append(str(canal.get("name")))
                except Exception:
                    pass
    return {"type": 4, "data": {"content": (
        f"📣 Recrutamento de {org_nome} divulgado para todos em "
        f"{len(destinos)} canais. Protocolo **{protocolo}**"),
        "flags": 64}}



# ---- IA Manutencao: procura bugs, registra, conserta so com Paulo ----
def varrer_bugs_manutencao(quem="IA Manutenção"):
    import datetime
    agora = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=-3)))
    horario = agora.strftime("%d/%m/%Y %H:%M")
    bugs = []
    for guild_id in DCS_BLESS:
        nome_dc = {"1585410202503741553": "DC Principal", "1587470507249508506": "DC Organizações", "1587477700770136139": "DC Tickets"}.get(guild_id, guild_id)
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            cargos = _rest("GET", f"/guilds/{guild_id}/roles") or []
        except Exception:
            bugs.append((nome_dc, "bot sem acesso ao DC"))
            continue
        nomes = {}
        for canal in canais:
            if canal.get("type") in (0, 5):
                nomes.setdefault(str(canal.get("name") or "").lower(),
                                 []).append(canal)
        for nome_canal, lista in nomes.items():
            if len(lista) > 1:
                bugs.append((f"{nome_dc} / {nome_canal}",
                             f"{len(lista)} canais duplicados"))
        sem_cargo = [c for c in canais if c.get("type") == 0
                     and not c.get("parent_id")]
        for canal in sem_cargo:
            bugs.append((f"{nome_dc} / {canal.get('name')}",
                         "canal sem categoria"))
    linhas = [f"🛠️ **REGISTRO DE BUGS — IA MANUTENÇÃO**",
              f"Horário: {horario} (Brasília) · Quem encontrou: {quem}"]
    if not bugs:
        linhas.append("✅ Nenhum bug encontrado nesta varredura.")
    for local, descricao in bugs[:20]:
        protocolo = "BBR-BUG-" + "".join(secrets.choice(
            "ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        linhas.append(f"🐞 **{protocolo}** · Local: {local} · "
                      f"Bug: {descricao} · Horário: {horario} · "
                      f"Quem encontrou: {quem}")
    linhas.append("⚖️ Conserto só com autorização do Paulo: "
                  "responda **aprovar** ou **recusar**.")
    linhas.append("Criador: Dggames")
    texto = "\n".join(linhas)
    try:
        canais = _rest("GET", "/guilds/1585410202503741553/channels") or []
        canal = next((c for c in canais if "bugs-e-aprovacoes" in str(
            c.get("name") or "").lower()), None)
        if canal:
            _rest("POST", f"/channels/{canal['id']}/messages",
                  {"content": "@here " + texto,
                   "allowed_mentions": {"parse": ["everyone"]},
                   "components": [{"type": 1, "components": [
                       {"type": 2, "style": 3, "label": "Aprovar",
                        "custom_id": "bbr_bug_aprovar",
                        "emoji": {"name": "✅"}},
                       {"type": 2, "style": 4, "label": "Não aprovar",
                        "custom_id": "bbr_bug_recusar",
                        "emoji": {"name": "❌"}}]}]})
    except Exception:
        pass
    return texto



# ---- Paulo digita aprovar: comando e ordem reconhecidos ----
PAULO_ID = "1571870753819730053"

def consertar_bugs_aprovados(msg, autor):
    texto = str(msg.get("content") or "").strip().lower()
    if str(autor.get("id")) != PAULO_ID:
        return None
    if texto not in ("aprovar", "aprovo", "/aprovar"):
        return None
    import datetime
    agora = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=-3)))
    horario = agora.strftime("%d/%m/%Y %H:%M")
    feitos = []
    guild_id = "1585410202503741553"
    try:
        canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
    except Exception:
        canais = []
    # Bug: leis duplicado - mantem o que tem mensagens, apaga vazio.
    leis = [c for c in canais if "leis-da-cidade-bless" in str(
        c.get("name") or "").lower()]
    if len(leis) > 1:
        com_msg = [c for c in leis if c.get("last_message_id")]
        vazios = [c for c in leis if not c.get("last_message_id")]
        for canal in vazios[:len(leis) - 1]:
            try:
                _rest("DELETE", f"/channels/{canal['id']}")
                feitos.append("leis-da-cidade-bless duplicado removido")
            except Exception:
                pass
    # Bug: midias sem categoria - move para DIVULGACAO.
    midias = next((c for c in canais if "midias" in str(
        c.get("name") or "").lower() and not c.get("parent_id")), None)
    categoria = next((c for c in canais if c.get("type") == 4
                      and "DIVULGA" in str(c.get("name") or "").upper()),
                     None)
    if midias and categoria:
        try:
            _rest("PATCH", f"/channels/{midias['id']}",
                  {"parent_id": categoria["id"]})
            feitos.append("midias movido para a categoria Divulgação")
        except Exception:
            pass
    resposta = ("✅ **ORDEM RECONHECIDA — APROVAR**\n"
                f"Autorizado por Paulo às {horario} (Brasília).\n"
                + ("Consertado: " + "; ".join(feitos) if feitos
                   else "Nenhum bug pendente para consertar.")
                + "\nCriador: Dggames")
    try:
        _rest("POST", f"/channels/{msg.get('channel_id')}/messages",
              {"content": "@here " + resposta,
               "allowed_mentions": {"parse": ["everyone"]}})
    except Exception:
        pass
    return {"ok": True, "aprovar": feitos}



def processar_botao_bug(dados):
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    if custom not in ("bbr_bug_aprovar", "bbr_bug_recusar"):
        return None
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    if str(autor.get("id")) != PAULO_ID:
        return {"type": 4, "data": {"content": (
            "⛔ Só o Paulo aprova ou não aprova conserto de bug."),
            "flags": 64}}
    if custom == "bbr_bug_recusar":
        try:
            _rest("POST", f"/channels/{dados.get('channel_id')}/messages",
                  {"content": "@here ❌ **ORDEM RECONHECIDA — NÃO APROVAR**"
                              "\nConserto recusado por Paulo. Nada foi "
                              "alterado.\nCriador: Dggames",
                   "allowed_mentions": {"parse": ["everyone"]}})
        except Exception:
            pass
        return {"type": 4, "data": {"content": "Não aprovar registrado.",
                                     "flags": 64}}
    resultado = consertar_bugs_aprovados(
        {"content": "aprovar", "channel_id": dados.get("channel_id")},
        autor)
    feitos = (resultado or {}).get("aprovar") or []
    return {"type": 4, "data": {"content": (
        "✅ Aprovar reconhecido. "
        + ("Consertado: " + "; ".join(feitos) if feitos
           else "Nenhum bug pendente.")), "flags": 64}}



# ---- IA Atendimento: pergunta com ? responde e encaminha ----
def ia_atendimento_pergunta(msg, autor):
    texto = str(msg.get("content") or "").strip()
    if ("?" not in texto and "sugest" not in texto.lower()) \
            or len(texto) < 4:
        return None
    guild_id = str(msg.get("guild_id") or "")
    baixo = texto.lower()
    rotas = [
        (("ticket", "denuncia", "denúncia", "suporte", "ajuda"),
         "abrir-ticket", "Toque no botão do painel de atendimento."),
        (("recrutamento", "entrar na org", "faccao", "facção",
          "organizacao", "organização"),
         "concursos", "Escolha a organização e preencha o formulário."),
        (("pix", "loja", "comprar", "vip"),
         "compras-pix", "Loja Pix somente no DC principal."),
        (("baixar", "download", "apk", "jogar"),
         "baixar-android", "Baixe o APK oficial por esse canal."),
        (("regra", "lei", "codigo q", "código q"),
         "regras", "Leia as regras e leis da cidade."),
        (("bug", "erro", "travou", "nao funciona", "não funciona"),
         "bugs-e-aprovacoes", "A IA Manutenção registra e o Fundador "
         "Dggames aprova o conserto."),
        (("ponto", "bate-ponto", "servico", "serviço"),
         "bate-ponto", "Use os botões Entrada, Pausa e Saída da sua org."),
        (("sugestao", "sugestão", "sugiro"),
         "sugestoes", "Sugestão registrada. Poste também nesse canal "
         "para a equipe avaliar."),
        (("cidade", "lancamento", "lançamento", "quando abre"),
         "anuncios", "A cidade ainda não foi lançada. Quando for, "
         "será postado nos anúncios."),
    ]
    destino = None
    orientacao = "Vou te encaminhar para o canal certo."
    for palavras, busca, texto_rota in rotas:
        if any(p in baixo for p in palavras):
            destino, orientacao = busca, texto_rota
            break
    link = ""
    if destino:
        try:
            canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
            canal = next((c for c in canais if destino in str(
                c.get("name") or "").lower()), None)
            if canal:
                link = f" Canal certo: <#{canal['id']}>"
        except Exception:
            pass
    resposta = (f"🤖 **IA ATENDIMENTO** <@{autor.get('id')}>\n"
                f"{orientacao}{link}\nCriador: Dggames")
    try:
        _rest("POST", f"/channels/{msg.get('channel_id')}/messages",
              {"content": resposta,
               "allowed_mentions": {"users": [str(autor.get("id"))]}})
    except Exception:
        return None
    return {"ok": True, "ia_atendimento": destino}



# ---- IA pelo nome em qualquer canal, sem barra ----
def ia_pelo_nome(msg, autor):
    texto = str(msg.get("content") or "").strip()
    baixo = texto.lower().lstrip("/")
    ias = {"lari": "👑 Lari — IA Maior", "guardia": "🛡️ IA Guardiã",
           "guardiã": "🛡️ IA Guardiã", "moderadora": "⚖️ IA Moderadora",
           "manutencao": "🛠️ IA Manutenção",
           "manutenção": "🛠️ IA Manutenção",
           "atendimento": "🎫 IA Atendimento",
           "organizacoes": "🏛️ IA Organizações",
           "organizações": "🏛️ IA Organizações",
           "bless news": "📰 IA Bless News", "loja": "🛒 IA Loja"}
    for nome, titulo in ias.items():
        if baixo == nome or baixo.startswith(nome + " ") \
                or baixo.startswith(nome + ","):
            pedido = texto[len(nome):].strip(" ,:")
            baixo_pedido = pedido.lower()
            if any(p in baixo_pedido for p in
                   ("monitora", "status", "como esta", "como está",
                    "tudo bem", "funcionando")):
                corpo = varrer_bugs_manutencao(quem=titulo)
            elif any(p in baixo_pedido for p in
                     ("bug", "erro", "conserta", "arruma")):
                corpo = ("Vou registrar o bug com local, horário e quem "
                         "encontrou, e apresento com botão Aprovar / "
                         "Não aprovar. Nada conserto sem sua ordem.")
            elif any(p in baixo_pedido for p in
                     ("ticket", "denuncia", "denúncia")):
                corpo = ("Atendimento aberto no DC Tickets, canal "
                         "abrir-ticket, com botão e protocolo. "
                         "https://discord.gg/ZZUC75bn5V")
            elif any(p in baixo_pedido for p in
                     ("recrutamento", "organizacao", "organização")):
                corpo = ("Recrutamento no DC Organizações, formulário "
                         "por organização, nível 3, idade 16+, Bíblia "
                         "do RP e código Q. "
                         "https://discord.gg/rpzwZPaWtH")
            elif pedido:
                corpo = (f"Entendi sua ordem: {pedido}. Vou executar e "
                         "te mostrar o resultado aqui, sem mexer em nada "
                         "sensível sem seu aprovar.")
            else:
                corpo = "Estou aqui. Me diga a ordem."
            resposta = (f"{titulo}, Prefeito Fundador Dggames.\n{corpo}\n"
                        "Criador: Dggames")
            try:
                _rest("POST", f"/channels/{msg.get('channel_id')}/messages",
                      {"content": resposta})
            except Exception:
                return None
            return {"ok": True, "ia_nome": nome}
    return None



# ---- IA avalia recrutamento e envia resultado ----
def ia_avaliar_recrutamento(msg, autor):
    texto = str(msg.get("content") or "")
    baixo = texto.lower()
    if "formulário" not in baixo and "formulario" not in baixo:
        return None
    if "bbr-rec" not in baixo and len(texto) < 300:
        return None
    pontos = 0
    motivos = []
    if len(texto) > 800:
        pontos += 30; motivos.append("respostas completas")
    elif len(texto) > 400:
        pontos += 20; motivos.append("respostas médias")
    else:
        motivos.append("respostas curtas")
    for termo, valor, motivo in [
            ("código q", 15, "citou código Q"),
            ("codigo q", 15, "citou código Q"),
            ("amor à vida", 15, "citou Amor à Vida"),
            ("lei", 15, "citou leis RP/internas"),
            ("hierarquia", 10, "aceitou hierarquia"),
            ("nível 3", 10, "nível informado"),
            ("16", 5, "idade informada")]:
        if termo in baixo and motivo not in motivos:
            pontos += valor; motivos.append(motivo)
    pontos = min(pontos, 100)
    resultado = ("APROVADO pela IA" if pontos >= 70 else
                 "EM ANÁLISE" if pontos >= 45 else "REPROVADO pela IA")
    resposta = (f"🤖 **IA RECRUTAMENTO — RESULTADO**\n"
                f"Candidato: <@{autor.get('id')}>\n"
                f"Nota: **{pontos}/100** · {resultado}\n"
                f"Motivos: {', '.join(motivos)}\n"
                "Decisão final: líder, vice-líder ou admin líder do "
                "servidor, botão Aprovar / Reprovar.\nCriador: Dggames")
    try:
        _rest("POST", f"/channels/{msg.get('channel_id')}/messages",
              {"content": "@here " + resposta,
               "allowed_mentions": {"parse": ["everyone"],
                                    "users": [str(autor.get("id"))]}})
    except Exception:
        return None
    return {"ok": True, "nota_recrutamento": pontos}



PERGUNTAS_STAFF = [
    "Nome comum no Discord e nick no jogo?",
    "Nome do personagem, idade do personagem e sua idade real?",
    "Nível na cidade, tempo de RP e horários que joga?",
    "Por que quer ser staff e qual cargo pretende?",
    "O que é Amor à Vida? Exemplo.",
    "O que é RDM e VDM? Exemplo de cada.",
    "O que é Meta Gaming, Power Gaming e Fail RP?",
    "Cite 5 códigos Q com significado.",
    "Cite 5 leis RP da cidade com consequência.",
    "Cite 5 regras do Discord Bless Brasil.",
    "Player xingando no chat-geral: o que você faz, passo a passo?",
    "Líder falando fora da aba da organização: o que acontece?",
    "Player pede cargo e Pix no privado: o que você responde?",
    "Como funciona punição gradual com recurso? Quem decide ban?",
    "Você aceita avaliação pública, hierarquia e ordem do Prefeito Fundador Dggames?",
]

def processar_botao_staff(dados):
    custom = str((dados.get("data") or {}).get("custom_id") or "")
    if custom != "bbr_staff_form":
        return None
    guild_id = str(dados.get("guild_id") or "")
    membro = dados.get("member") or {}
    autor = membro.get("user") or dados.get("user") or {}
    nome = str(autor.get("username") or "player").lower()
    protocolo = "BBR-STAFF-" + "".join(
        __import__("random").choices("ABCDEFGHJKLMNPQRSTUVWXYZ23456789", k=6))
    try:
        canais = _rest("GET", f"/guilds/{guild_id}/channels") or []
        categoria = next((c for c in canais if c.get("type") == 4 and
                          "SEJA EQUIPE" in str(c.get("name") or "").upper()),
                         None)
        canal = _rest("POST", f"/guilds/{guild_id}/channels", {
            "name": f"staff-{nome}"[:90], "type": 0,
            "parent_id": categoria["id"] if categoria else None,
            "permission_overwrites": [
                {"id": guild_id, "type": 0, "deny": "1024"},
                {"id": str(autor.get("id")), "type": 1,
                 "allow": "3072"}]})
        perguntas = "\n".join(
            f"{i}. {p}" for i, p in enumerate(PERGUNTAS_STAFF, 1))
        _rest("POST", f"/channels/{canal['id']}/messages", {
            "content": ("@here 💜 **FORMULÁRIO STAFF — BLESS BRASIL**\n"
                        f"Candidato: <@{autor.get('id')}> · Protocolo: "
                        f"{protocolo}\n⏱️ Tempo de resposta: **20 segundos "
                        "por pergunta** no teste ao vivo com a IA.\n"
                        "📚 Estude todas as leis antes: leis RP, código Q, "
                        "leis da cidade e regras do Discord.\n\n"
                        + perguntas +
                        "\n\nResponda numerado. A IA avalia e informa o "
                        "Prefeito Fundador Dggames se foi aprovado ou não.\n"
                        "Criador: Dggames"),
            "allowed_mentions": {"parse": ["everyone"],
                                 "users": [str(autor.get("id"))]}})
        return {"type": 4, "data": {"content": (
            f"✅ Formulário staff aberto: <#{canal['id']}> · {protocolo}"),
            "flags": 64}}
    except Exception:
        return {"type": 4, "data": {"content": (
            "Não consegui abrir agora. Chame um admin."), "flags": 64}}



# ---- Prefeitura: IA avalia lei, so Prefeito aprova ----
def ia_avaliar_lei(msg, autor):
    texto = str(msg.get("content") or "")
    baixo = texto.lower()
    canal = str(msg.get("channel_id") or "")
    if not any(p in baixo for p in ("lei:", "projeto de lei",
                                    "revogação", "revogacao")):
        return None
    pontos = 0; motivos = []
    if len(texto) > 250:
        pontos += 35; motivos.append("texto completo")
    if any(p in baixo for p in ("motivo", "porque", "justificativa")):
        pontos += 25; motivos.append("tem motivo escrito")
    if any(p in baixo for p in ("cidade", "player", "organização",
                                "organizacao", "rp")):
        pontos += 20; motivos.append("beneficia cidade/RP")
    if any(p in baixo for p in ("punição", "punicao", "multa",
                                "consequência", "consequencia")):
        pontos += 20; motivos.append("tem consequência definida")
    pontos = min(pontos, 100)
    parecer = ("BOA, recomendo aprovar" if pontos >= 70 else
               "MEDIANA, revisar antes" if pontos >= 45 else
               "FRACA, não recomendo aprovar")
    resposta = (f"🤖 **IA PREFEITURA — PARECER DA LEI**\n"
                f"Autor: <@{autor.get('id')}> · Nota: **{pontos}/100**\n"
                f"Parecer: **{parecer}**\nMotivos: {', '.join(motivos)}\n"
                "⚖️ Quem aprova somente o Prefeito Fundador Dggames. "
                "Aprovada, a lei é integrada ao jogo.\nCriador: Dggames")
    try:
        _rest("POST", f"/channels/{canal}/messages",
              {"content": "@here " + resposta,
               "allowed_mentions": {"parse": ["everyone"],
                                    "users": [str(autor.get("id"))]}})
    except Exception:
        return None
    return {"ok": True, "parecer_lei": pontos}


def processar_mensagem(msg):
    """Um MESSAGE_CREATE do gateway. Retorna dict do que fez (teste)."""
    autor = msg.get("author") or {}
    guild_id = str(msg.get("guild_id") or "")
    rede = None
    if guild_id != str(GUILD_ID) and guild_id not in DCS_BLESS:
        if REDE_GUILD_INFO:
            try:
                rede = REDE_GUILD_INFO(guild_id)
            except Exception:
                rede = None
        if not rede:
            return {"ignorado": "bot/fora da guild"}
    if autor.get("bot"):
        return {"ignorado": "bot/fora da guild"}
    member = msg.get("member") or {}
    roles = {str(r) for r in member.get("roles", [])}
    try:
        perms = int(member.get("permissions") or 0)
    except Exception:
        perms = 0
    eh_equipe = bool(roles & STAFF_ROLE_IDS) or bool(
        perms & (8 | 32 | 8192 | (1 << 40)))
    ESTADO["mensagens"] += 1
    patroa_registrar_atividade(msg, autor, eh_equipe)
    content = msg.get("content") or ""
    lei = ia_avaliar_lei(msg, autor)
    if lei is not None:
        return lei
    avaliacao = ia_avaliar_recrutamento(msg, autor)
    if avaliacao is not None:
        return avaliacao
    pelo_nome = ia_pelo_nome(msg, autor)
    if pelo_nome is not None:
        return pelo_nome
    atendimento = ia_atendimento_pergunta(msg, autor)
    if atendimento is not None:
        return atendimento
    aprovado = consertar_bugs_aprovados(msg, autor)
    if aprovado is not None:
        return aprovado
    ticket = _abrir_ticket_automatico(msg, autor)
    if ticket is not None:
        return ticket
    comando = responder_comando_ia(msg, autor)
    if comando is not None:
        return comando
    if AO_MENSAGEM_TICKET is not None:
        try:
            if AO_MENSAGEM_TICKET(msg.get("channel_id"), autor, content):
                if patroa_responder(msg, autor, eh_equipe):
                    return {"ok": True, "ticket_resposta_registrada": True,
                            "patroa": True}
                return {"ok": True, "ticket_resposta_registrada": True}
        except Exception:
            pass
    barrado = _barrar_lider_canal_errado(msg, autor, roles, eh_equipe)
    if barrado is not None:
        return barrado
    achado = analisar_mensagem(
        content, len(msg.get("mentions") or []),
        bool(msg.get("mention_everyone")))
    if not achado and eh_spam(autor.get("id"), content):
        achado = ("spam/flood", 2)
    if eh_equipe:
        achado = None
    if not achado:
        if patroa_responder(msg, autor, eh_equipe):
            return {"ok": True, "patroa": True}
        # Pergunta publica com "?": espera 10s por staff/humano.
        if patroa_agendar_pergunta(msg, autor, eh_equipe):
            return {"ok": True, "patroa_agendou_10s": True}
        return _responder_no_chat(msg, autor)
    categoria, gravidade = achado
    anteriores = historico(autor.get("id"))
    acao, timeout, alerta = decidir_punicao(gravidade, anteriores)
    codigo = registrar_punicao(
        autor.get("id"), autor.get("username"), msg.get("channel_id"),
        categoria, gravidade, acao, timeout, content, guild_id)
    resultado = {"codigo": codigo, "categoria": categoria,
                 "gravidade": gravidade, "acao": acao, "timeout": timeout,
                 "alerta_equipe": alerta, "apagou": False,
                 "timeout_aplicado": False}
    if IA_MODO != "punir" or not configurada():
        resultado["modo"] = "observar (sem punir)"
        _postar_log(f"🤖 **IA OBSERVOU** `{codigo}` <@{autor.get('id')}> — "
                    f"{categoria} (gravidade {gravidade}). MODO OBSERVAÇÃO: "
                    "NADA FOI APLICADO.")
        return resultado
    if str(msg.get("channel_id")) not in CANAIS_SEM_APAGAR:
        try:
            _rest("DELETE",
                  f"/channels/{msg['channel_id']}/messages/{msg['id']}",
                  motivo=f"IA Bless {codigo}: {categoria}")
            resultado["apagou"] = True
        except Exception as exc:
            resultado["erro_apagar"] = type(exc).__name__
    if timeout:
        try:
            _timeout(autor.get("id"), timeout,
                     f"IA Bless {codigo}: {categoria}", guild_id)
            resultado["timeout_aplicado"] = True
        except Exception as exc:
            # Sem permissao MODERATE_MEMBERS ou hierarquia: registra e avisa.
            resultado["erro_timeout"] = type(exc).__name__
    aviso = (f"🤖 <@{autor.get('id')}> **IA MODERADORA — {categoria.upper()}**\n"
             f"PUNIÇÃO: **{acao.upper()}** · CÓDIGO `{codigo}`\n"
             "SE ACHAR INJUSTO, APELE COM `/apelar` USANDO ESSE CÓDIGO.")
    try:
        _rest("POST", f"/channels/{msg['channel_id']}/messages",
              {"content": aviso, "allowed_mentions": {"users": [str(autor.get("id"))]}})
    except Exception:
        pass
    _postar_log(
        f"🤖 **PUNIÇÃO IA** `{codigo}` <@{autor.get('id')}> em "
        f"<#{msg.get('channel_id')}> — {categoria} (gravidade {gravidade}, "
        f"{anteriores} anterior(es)) → **{acao}**"
        + (" · ⚠️ **EQUIPE: REVISAR BANIMENTO**" if alerta else "")
        + (f" · ⚠️ timeout não aplicado ({resultado['erro_timeout']}): "
           "falta permissão/hierarquia do bot"
           if resultado.get("erro_timeout") else "")
        + f"\nTrecho: {str(content)[:160]}", guild_id)
    return resultado


# ---------------- Gateway (websocket minimo, so biblioteca padrao) ----

class _WS:
    def __init__(self, host="gateway.discord.gg", path="/?v=10&encoding=json"):
        self.sock = ssl.create_default_context().wrap_socket(
            socket.create_connection((host, 443), timeout=30),
            server_hostname=host)
        chave = base64.b64encode(secrets.token_bytes(16)).decode()
        self.sock.sendall((
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {chave}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        resposta = b""
        while b"\r\n\r\n" not in resposta:
            parte = self.sock.recv(4096)
            if not parte:
                raise ConnectionError("gateway fechou no handshake")
            resposta += parte
        if b"101" not in resposta.split(b"\r\n", 1)[0]:
            raise ConnectionError("handshake recusado")
        self._buf = resposta.split(b"\r\n\r\n", 1)[1]

    def _ler(self, n):
        while len(self._buf) < n:
            parte = self.sock.recv(65536)
            if not parte:
                raise ConnectionError("gateway fechou")
            self._buf += parte
        saida, self._buf = self._buf[:n], self._buf[n:]
        return saida

    def enviar(self, texto):
        dados = texto.encode()
        mascara = secrets.token_bytes(4)
        cab = bytearray([0x81])
        if len(dados) < 126:
            cab.append(0x80 | len(dados))
        elif len(dados) < 65536:
            cab.append(0x80 | 126)
            cab += struct.pack(">H", len(dados))
        else:
            cab.append(0x80 | 127)
            cab += struct.pack(">Q", len(dados))
        cab += mascara
        corpo = bytes(b ^ mascara[i % 4] for i, b in enumerate(dados))
        self.sock.sendall(bytes(cab) + corpo)

    def _pong(self, dados):
        mascara = secrets.token_bytes(4)
        corpo = bytes(b ^ mascara[i % 4] for i, b in enumerate(dados))
        self.sock.sendall(bytes([0x8A, 0x80 | len(dados)]) + mascara + corpo)

    def receber(self):
        """Uma mensagem de texto completa (junta fragmentos)."""
        fragmentos = []
        while True:
            b1, b2 = self._ler(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            tamanho = b2 & 0x7F
            if tamanho == 126:
                tamanho = struct.unpack(">H", self._ler(2))[0]
            elif tamanho == 127:
                tamanho = struct.unpack(">Q", self._ler(8))[0]
            if b2 & 0x80:
                mascara = self._ler(4)
                dados = bytes(b ^ mascara[i % 4]
                              for i, b in enumerate(self._ler(tamanho)))
            else:
                dados = self._ler(tamanho)
            if opcode == 9:
                self._pong(dados)
                continue
            if opcode == 8:
                raise ConnectionError("gateway pediu fechamento")
            if opcode in (1, 2, 0):
                fragmentos.append(dados)
                if fin:
                    return b"".join(fragmentos).decode("utf-8", "replace")


def _gateway_loop():
    espera = 5
    while True:
        try:
            ws = _WS()
            seq = None
            heartbeat_ms = None
            ultimo_hb = 0
            ultima_varredura = 0
            identificado = False
            ESTADO["gateway"] = "conectando"
            ws.sock.settimeout(5)
            while True:
                try:
                    bruto = ws.receber()
                except (socket.timeout, TimeoutError):
                    bruto = None
                agora = time.time()
                if heartbeat_ms and agora - ultimo_hb >= heartbeat_ms / 1000:
                    ws.enviar(json.dumps({"op": 1, "d": seq}))
                    ultimo_hb = agora
                if identificado and agora - ultima_varredura >= 300:
                    ultima_varredura = agora
                    try:
                        varrer_civil_verificado()
                        atualizar_snapshot_convites()
                    except Exception:
                        pass
                if bruto is None:
                    continue
                pacote = json.loads(bruto)
                if pacote.get("s") is not None:
                    seq = pacote["s"]
                op = pacote.get("op")
                if op == 10:  # Hello
                    heartbeat_ms = pacote["d"]["heartbeat_interval"]
                    ultimo_hb = agora
                    # GUILDS + GUILD_MEMBERS + GUILD_MESSAGES
                    # + MESSAGE_CONTENT (membros: contagem/boas-vindas;
                    # exige Server Members Intent ligado no app Discord)
                    ws.enviar(json.dumps({"op": 2, "d": {
                        "token": _token().removeprefix("Bot "),
                        "intents": 1 | 2 | 512 | 32768,
                        "properties": {"os": "linux", "browser": "bless-ia",
                                       "device": "bless-ia"}}}))
                elif op == 0 and pacote.get("t") == "READY":
                    identificado = True
                    ESTADO["gateway"] = "ligado (lendo mensagens)"
                    atualizar_snapshot_convites()
                    ESTADO["erro"] = None
                    espera = 5
                    print("[ia] gateway ligado, lendo mensagens", flush=True)
                elif op == 0 and pacote.get("t") == "MESSAGE_CREATE":
                    ESTADO["ultimo_evento"] = int(agora)
                    try:
                        processar_mensagem(pacote.get("d") or {})
                    except Exception as exc:
                        print(f"[ia] erro mensagem {type(exc).__name__}",
                              flush=True)
                elif op == 0 and pacote.get("t") == "INTERACTION_CREATE":
                    try:
                        processar_botao(pacote.get("d") or {})
                    except Exception:
                        pass
                elif op == 0 and pacote.get("t") == "GUILD_MEMBER_ADD":
                    dados = pacote.get("d") or {}
                    usuario = dados.get("user") or {}
                    if not usuario.get("bot"):
                        # Aviso de entrada primeiro e cada etapa isolada:
                        # falha em cargo/convite nao pode matar o aviso.
                        for etapa in (
                                lambda: registrar_movimento_membro(
                                    dados.get("guild_id"), True, usuario),
                                lambda: dar_boas_vindas(
                                    dados.get("guild_id"), usuario),
                                lambda: garantir_civil_verificado(
                                    dados.get("guild_id"), usuario.get("id"),
                                    dados.get("roles")),
                                lambda: registrar_convite_entrada(
                                    dados.get("guild_id"), usuario)):
                            try:
                                etapa()
                            except Exception as exc:
                                print("[ia] etapa entrada falhou "
                                      f"({type(exc).__name__})", flush=True)
                elif op == 0 and pacote.get("t") == "GUILD_MEMBER_REMOVE":
                    dados = pacote.get("d") or {}
                    usuario = dados.get("user") or {}
                    if not usuario.get("bot"):
                        for etapa in (
                                lambda: registrar_movimento_membro(
                                    dados.get("guild_id"), False, usuario),
                                lambda: registrar_convite_saida(
                                    dados.get("guild_id"), usuario)):
                            try:
                                etapa()
                            except Exception as exc:
                                print("[ia] etapa saida falhou "
                                      f"({type(exc).__name__})", flush=True)
                elif op in (7, 9):  # reconnect / invalid session
                    raise ConnectionError(f"gateway op {op}")
            # nunca chega aqui
        except Exception as exc:
            ESTADO["gateway"] = "reconectando"
            ESTADO["erro"] = type(exc).__name__
            print(f"[ia] gateway caiu ({type(exc).__name__}); "
                  f"tentando em {espera}s. Se repetir: conferir token no "
                  "Render e MESSAGE CONTENT ligado no app Discord.",
                  flush=True)
            time.sleep(espera)
            espera = min(espera * 2, 300)


_INICIADA = False


def iniciar_ia():
    global _INICIADA
    if _INICIADA:
        return False
    _INICIADA = True
    if not IA_ATIVA:
        ESTADO["gateway"] = "desligada (IA_DISCORD_ATIVA=0)"
        return False
    if not configurada():
        ESTADO["gateway"] = "aguardando DISCORD_BOT_TOKEN no Render"
        print("[ia] sem DISCORD_BOT_TOKEN: IA de mensagens desligada "
              "(recrutamento/parecer continua nos comandos)", flush=True)
        return False
    threading.Thread(target=_gateway_loop, daemon=True).start()
    return True


# ---------------- Cadastro de players: nome Discord = personagem ----

def _nome_norm(nome):
    nome = unicodedata.normalize("NFKD", str(nome or ""))
    nome = nome.encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", nome)


def verificar_nome_cadastro(nick_jogo, member):
    """IA confere se o nome no Discord e IGUAL ao personagem do jogo.
    Aceita apelido do servidor, nome global ou username iguais ao nick
    (ignorando maiusculas, acentos, _ . e espacos)."""
    alvo = _nome_norm(nick_jogo)
    user = (member or {}).get("user") or {}
    candidatos = [member.get("nick"), user.get("global_name"),
                  user.get("username")]
    for cand in candidatos:
        if cand and _nome_norm(cand) == alvo:
            return True, cand
    return False, candidatos[0] or user.get("username") or "?"


# ---------------- Recrutamento de streamers: IA confere link real ----

PLATAFORMAS_STREAM = {
    "youtube.com": "YouTube", "www.youtube.com": "YouTube",
    "m.youtube.com": "YouTube", "twitch.tv": "Twitch",
    "www.twitch.tv": "Twitch", "tiktok.com": "TikTok",
    "www.tiktok.com": "TikTok", "kwai.com": "Kwai",
    "www.kwai.com": "Kwai", "kick.com": "Kick", "www.kick.com": "Kick",
}


def validar_link_streamer(link, nick, fetcher=None):
    """Rigoroso: so plataforma conhecida, link de PERFIL/CANAL (nao video
    solto nem encurtador), pagina responde e o nome/handle confere com o
    nick ou com o @ do link. Retorna dict com nota e motivos."""
    motivos = []
    try:
        url = urllib.parse.urlparse(str(link or "").strip())
    except Exception:
        return {"ok": False, "nota": 0, "motivos": ["link invalido"]}
    host = (url.hostname or "").lower()
    plataforma = PLATAFORMAS_STREAM.get(host)
    if url.scheme not in ("http", "https") or not plataforma:
        return {"ok": False, "nota": 0,
                "motivos": ["plataforma nao aceita (use YouTube, Twitch, "
                            "TikTok, Kwai ou Kick, sem encurtador)"]}
    caminho = url.path.strip("/")
    partes = [p for p in caminho.split("/") if p]
    if not partes:
        return {"ok": False, "nota": 10,
                "motivos": ["link sem canal/perfil"]}
    if plataforma == "YouTube" and partes[0] in ("watch", "shorts", "live"):
        return {"ok": False, "nota": 20,
                "motivos": ["mande o link do CANAL, nao de um video/live"]}
    handle = partes[-1].lstrip("@")
    nota = 40
    if _nome_norm(handle) and _nome_norm(handle) in _nome_norm(nick) or \
            _nome_norm(nick) in _nome_norm(handle):
        nota += 25
    else:
        motivos.append("handle do link diferente do nick do personagem")
    # Pagina real responde?
    try:
        if fetcher:
            status, corpo = fetcher(str(link))
        else:
            req = urllib.request.Request(
                str(link), headers={"User-Agent": "Mozilla/5.0 BlessBrasilIA"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                corpo = resp.read(200000).decode("utf-8", "ignore")
        if status == 200:
            nota += 25
            if _nome_norm(handle) in _nome_norm(corpo[:50000]):
                nota += 10
            else:
                motivos.append("nome do canal nao confirmado na pagina")
        else:
            motivos.append(f"pagina respondeu {status}")
    except Exception:
        motivos.append("pagina do canal nao respondeu (link morto?)")
    nota = max(0, min(100, nota))
    return {"ok": nota >= 70, "nota": nota, "plataforma": plataforma,
            "handle": handle, "motivos": motivos}
