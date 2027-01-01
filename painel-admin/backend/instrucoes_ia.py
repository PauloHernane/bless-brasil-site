#!/usr/bin/env python3
"""INSTRUCOES POR CARGO + FALAR COM A IA DE CADA AREA.

Pedido do Paulo (2026-12-28): no Discord, sistema de instrucao para
todos os cargos, com os comandos de cada cargo, e uma forma da
pessoa conversar com a IA responsavel pela area dela.

Como funciona:
- Cada cargo do Discord (58, incluindo @everyone/novo player e os
  cargos de IA/bot) tem instrucao propria: o que faz, primeiros
  passos, comandos do Discord, comandos da cidade ao alcance e
  qual IA responde por aquela area.
- AREAS: cada area tem IA responsavel nomeada (Lari, Bless Guardia,
  IA do Cadastro, IA de cada organizacao, IA do Atendimento, IA da
  Loja Pix, IA do Cartorio/Justica, Bless News/Jornal/Redacao, IA
  dos Streamers, IA da Musica, IA do Bate-Ponto, IA Moderadora e
  Bless IA da cidade).
- Conversar: botao FALAR COM A IA abre formulario (modal) e a IA da
  area responde na hora, usando as instrucoes, o catalogo de
  comandos da cidade e os topicos gerais da IA do Discord. Isso
  funciona por interacao (botao/formulario), sem depender do token
  do gateway nem do MESSAGE CONTENT INTENT. Texto comum no chat
  continua dependendo dessas duas ligacoes no Render/Discord.
- Pergunta sem resposta conhecida vira registro INS-... na fila da
  equipe (sem fingir resposta) e a pessoa e direcionada ao ticket.
- Trava que nao muda: ordem sensivel ao bot somente do Paulo.
  Conversar com a IA nao autoriza comando, beneficio, cargo, Pix
  nem punicao. Lari so obedece o Paulo; para os outros ela so
  explica onde pedir.
"""
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

import sala_comando as sala

NOME = "📚 INSTRUÇÕES E IA POR CARGO"
BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("INSTRUCOES_IA_DB",
                              STATE / "instrucoes_ia.db"))
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")

# Ganchos ligados pelo discord_painel.
AUDITAR = None          # (ator, acao, detalhe)
LOG_ADMIN = None        # (texto)
RESPONDER_GERAL = None  # ia_discord.responder_pergunta
IA_ORG_TEXTO = None     # discord_painel.texto_ia_org(org_id)
RECRUTAMENTO_ABERTO = None  # discord_painel.recrutamento_aberto

ORGS = {
    "prefeitura": "🏛️ PREFEITURA",
    "policia-federal": "🚔 POLÍCIA FEDERAL",
    "exercito-brasileiro": "🪖 EXÉRCITO BRASILEIRO",
    "hospital": "🏥 HOSPITAL",
    "bless-news": "📰 BLESS NEWS",
    "policia-penal": "⛓️ POLÍCIA PENAL",
    "smt": "🚦 SMT",
    "policia-militar-municipal": "🚓 POLÍCIA MILITAR MUNICIPAL",
    "bless-linhas-aereas": "✈️ BLESS LINHAS AÉREAS",
    "roxos": "🟣 ROXOS",
    "verdes": "🟢 VERDES",
    "mafia-da-colina": "⚫ MÁFIA DA COLINA",
    "mafia-do-litoral": "🔵 MÁFIA DO LITORAL",
}

# area -> dados. grupos = grupos da sala_comando que usam a area;
# "todos" = qualquer cargo ativado; "paulo" = somente o dono.
AREAS = {
    "lari": {
        "nome": "👑 LARI — IA MAIOR", "ia": "👑 LARI",
        "grupos": ["paulo"],
        "faz": "Comanda o bot e as outras IAs, monitora cidade, site, "
               "APK e painéis e pesquisa na internet. Só obedece o Paulo.",
        "passos": ["Paulo: /lari status ou botão no escritório da Lari.",
                   "Ordens: “Lari, monitora tudo”, “Lari, procura bugs”, "
                   "“Lari, pesquisa …”.",
                   "Desligar sistema/dissolver pede confirmação com código."],
        "discord": ["/lari", "/conecte", "/admin-comandos"],
        "jogo": ["/lari"],
        "chaves": ["lari", "monitora", "conecte", "ordem"],
    },
    "guardia": {
        "nome": "🛡️ BLESS GUARDIÃ — BUGS E ATUALIZAÇÃO",
        "ia": "@BLESSGUARDIA",
        "grupos": ["todos"],
        "faz": "Cuida dos bugs da cidade/APK, relatório automático do "
               "log de entrada e atualização segura (cidade vazia, "
               "aviso de 30s). Correção só com aprovação do Paulo.",
        "passos": ["Achou bug: abra ticket de BUG ou use /muse no jogo.",
                   "APK fechou: copie o LOG DE ENTRADA e cole no ticket.",
                   "Nunca baixe APK/cache de outro servidor."],
        "discord": ["/ticket", "/meu-ticket", "/menu"],
        "jogo": ["/muse", "/ticket", "/ticketbug", "/relatorio"],
        "chaves": ["bug", "erro", "travou", "fechou", "apk", "atualizacao",
                   "log", "cache"],
    },
    "cadastro": {
        "nome": "📋 CADASTRO DE PLAYER", "ia": "🤖 IA DO CADASTRO",
        "grupos": ["todos"],
        "faz": "Confere nick igual ao personagem, aceite das leis RP e "
               "libera ✅ VERIFICADO + cargo da org/facção aprovada.",
        "passos": ["Player novo só vê o canal de cadastro.",
                   "Escolha a org/facção, preencha o nick exato do jogo "
                   "e aceite as leis RP.",
                   "Aprovado: canais gerais + privado da sua org abrem."],
        "discord": ["/cadastro", "/menu"],
        "jogo": ["/menu", "/celular"],
        "chaves": ["cadastro", "verificado", "nick", "entrar", "cargo",
                   "leis rp", "aprovado"],
    },
    "organizacoes": {
        "nome": "🏛️ ORGANIZAÇÕES, FACÇÕES E MÁFIAS",
        "ia": "🤖 IA DA SUA ORGANIZAÇÃO",
        "grupos": ["org", "lider", "equipe", "admin_alto", "jogador",
                   "streamer", "vip"],
        "faz": "Cada org/facção tem IA própria: missão, recrutamento "
               "de líder em 3 fases (prova 90%+) e entrevista.",
        "passos": ["Escolha sua org no menu de recrutamento.",
                   "Líder: formulário → prova → perguntas da org → call.",
                   "Membro: bate-ponto, rádio da org e canal privado."],
        "discord": ["/formulario-lider", "/ponto", "/menu"],
        "jogo": ["/ponto", "/radio", "/f", "/ga", "/tablet"],
        "chaves": ["organizacao", "faccao", "mafia", "lider",
                   "recrutamento", "formulario", "entrevista"],
    },
    "atendimento": {
        "nome": "🎫 ATENDIMENTO E TICKETS",
        "ia": "🤖 IA DO ATENDIMENTO",
        "grupos": ["todos"],
        "faz": "Denúncia, bug e geral com protocolo único jogo↔Discord. "
               "Atendimento privado: só você e a equipe veem.",
        "passos": ["Abra o ticket na categoria certa e guarde o protocolo.",
                   "Responda as perguntas do atendimento no canal privado.",
                   "Conta/senha: nunca passe sua senha para ninguém."],
        "discord": ["/ticket", "/meu-ticket", "/apelar"],
        "jogo": ["/ticket", "/denuncia", "/meuticket", "/responderticket"],
        "chaves": ["ticket", "denuncia", "suporte", "ajuda", "apelo",
                   "conta", "senha", "protocolo"],
    },
    "loja": {
        "nome": "🛒 LOJA PIX — COINS E VIP", "ia": "🤖 IA DA LOJA",
        "grupos": ["todos"],
        "faz": "Pedido com QR Pix direto e código. O Paulo confere no "
               "banco e libera; comprovante sozinho não libera.",
        "passos": ["Escolha o produto e preencha seu nick exato.",
                   "Pague o QR com o valor exato e o código do pedido.",
                   "Aguarde a confirmação do Paulo; guarde o código."],
        "discord": ["/loja", "/comprar", "/pedido"],
        "jogo": ["/blesscoins", "/lojabless", "/celular"],
        "chaves": ["loja", "pix", "comprar", "coins", "vip", "diamante",
                   "pedido", "preco", "pagamento"],
    },
    "cartorio": {
        "nome": "🏛️ CARTÓRIO E JUSTIÇA", "ia": "⚖️ IA DO CARTÓRIO",
        "grupos": ["todos"],
        "faz": "CPF, RG, CNH, documento de veículo, alvará, diploma com "
               "validade e assinatura; audiências e julgamentos com "
               "protocolo no Discord e na cidade.",
        "passos": ["Cadastro aprovado emite CPF/RG/diploma e CIDADÃO.",
                   "Veículo/loja/posto: registre no cartório do Fórum.",
                   "Preso preventivo: audiência decide; solto volta a "
                   "CIDADÃO e o histórico fica nos documentos."],
        "discord": ["/menu", "/ticket"],
        "jogo": ["/cartorio", "/documentos", "/diploma", "/ficha"],
        "chaves": ["cartorio", "cpf", "rg", "cnh", "documento", "diploma",
                   "justica", "juiz", "promotor", "advogado", "audiencia",
                   "preso", "processo", "veiculo", "alvara"],
    },
    "midia": {
        "nome": "📰 BLESS NEWS, JORNAL E REDAÇÃO",
        "ia": "@BLESSNEWS · @JORNALBLESSBRASIL · @REDACAOBLESS",
        "grupos": ["todos"],
        "faz": "Notícias da cidade com @here, jornal impresso diário e "
               "redação com matérias e participantes creditados.",
        "passos": ["Leia a edição do dia no canal do jornal ou na banca.",
                   "Matéria: envie pela redação com quem participou.",
                   "Anúncio oficial sempre @here e sem IP."],
        "discord": ["/jornal", "/menu"],
        "jogo": ["/jornal", "/comprarjornal", "/blessnews"],
        "chaves": ["noticia", "jornal", "materia", "redacao", "bless news",
                   "anuncio", "midia"],
    },
    "streamers": {
        "nome": "📺 STREAMERS E CÓDIGO PROMOCIONAL",
        "ia": "🤖 IA DOS STREAMERS",
        "grupos": ["todos"],
        "faz": "Cadastro rigoroso com link real, aviso de live, código "
               "promocional, prêmios de 5 horas e nível até 20%.",
        "passos": ["Cadastre seu canal com link real para conferência.",
                   "Aprovado: avise a live e escolha seu código.",
                   "Novo jogador usa o código e libera prêmio por hora."],
        "discord": ["/menu"],
        "jogo": ["/live", "/usarcodigo", "/premio", "/streamerinfo"],
        "chaves": ["streamer", "live", "codigo promocional", "premio",
                   "transmissao", "canal"],
    },
    "musica": {
        "nome": "🎵 MÚSICA — SALAS SPOTIFY", "ia": "🤖 IA DA MÚSICA",
        "grupos": ["todos"],
        "faz": "Salas SPOTIFY 1, 2 e 3 com estações legais e link "
               "direto de áudio, fila e controles clicáveis.",
        "passos": ["Entre numa sala SPOTIFY de voz.",
                   "Escolha a estação no menu ou mande link direto.",
                   "Fila, pular, pausar e volume pelos botões."],
        "discord": ["/tocar", "/fila", "/sair-spotify"],
        "jogo": ["/ouvirmusica", "/volumemusica", "/pararmusica"],
        "chaves": ["musica", "spotify", "tocar", "fila", "radio", "som"],
    },
    "ponto": {
        "nome": "🕐 BATE-PONTO", "ia": "🤖 IA DO BATE-PONTO",
        "grupos": ["org", "lider", "equipe", "admin_alto", "justica"],
        "faz": "Entrada, pausa, saída e horas de serviço de orgs e "
               "admins, no Discord, no painel e na cidade.",
        "passos": ["Entre de serviço ao começar o turno.",
                   "Pause sem contar hora; saia ao terminar.",
                   "Confira suas horas no botão do bate-ponto."],
        "discord": ["/ponto"],
        "jogo": ["/ponto", "/pontoentrar", "/pontopausa", "/pontosair",
                 "/pontohoras"],
        "chaves": ["ponto", "bate-ponto", "turno", "servico", "horas",
                   "pausa"],
    },
    "equipe": {
        "nome": "🛡️ EQUIPE E MODERAÇÃO", "ia": "🤖 IA MODERADORA",
        "grupos": ["equipe", "admin_alto"],
        "faz": "Moderação gradual com apelo, tickets, cadastros, "
               "candidaturas e avisos da cidade para admins.",
        "passos": ["Avisos da cidade: /avisosadmin e menu /staff no jogo.",
                   "Punição da IA tem código e apelo; ban é da equipe.",
                   "Ordens sensíveis ao bot: somente o Paulo."],
        "discord": ["/admin-comandos", "/menu"],
        "jogo": ["/staff", "/avisosadmin", "/comandos"],
        "chaves": ["moderacao", "punicao", "ban", "timeout", "equipe",
                   "admin", "staff", "avisos"],
    },
    "cidade": {
        "nome": "🏙️ CIDADE E JOGADOR", "ia": "🤖 BLESS IA DA CIDADE",
        "grupos": ["todos"],
        "faz": "Menu e celular clicáveis, GPS, garagem, criador de "
               "personagem, Cidade Rio, Uber, banco/Pix interno e "
               "comandos do seu cargo na Sala de Comando.",
        "passos": ["Tudo clicável: MENU e CELULAR na tela do jogo.",
                   "Seus comandos: Sala de Comando → MEUS COMANDOS.",
                   "Voz/rádio a partir do level 3; abaixo ouve e digita."],
        "discord": ["/menu", "/cadastro", "/ticket"],
        "jogo": ["/menu", "/celular", "/gps", "/criador",
                 "/puxarveiculo", "/cidadorio", "/ia", "/ajuda"],
        "chaves": ["cidade", "comando", "menu", "celular", "gps",
                   "garagem", "carro", "skin", "casa", "emprego", "uber",
                   "banco"],
    },
}

# Todos os cargos do Discord: id -> (nome, grupo, area responsavel).
# Grupo segue a sala_comando; "novo" = sem cadastro; "ia" = bot/IA.
CARGOS_EXTRA = {
    "1585410202503741553": ("@everyone (player novo)", "novo", "cadastro"),
    "1587168946040209581": ("👑 LARI — IA MAIOR", "ia", "lari"),
    "1585410203107590144": ("BOT BLESS BRASIL", "ia", "lari"),
    "1586914180294901873": ("Bless Brasil roleplay (bot)", "ia", "lari"),
    "1586967046611144774": ("🤖 BLESSGUARDIA", "ia", "guardia"),
    "1586965215826939946": ("🗞️ JORNAL BLESS BRASIL", "org", "midia"),
    "1586965222005018744": ("📸 MÍDIAS BLESS", "org", "midia"),
    "1586965226895581306": ("🎙️ REDAÇÃO BLESS", "org", "midia"),
    "1586027442038898789": ("👑 LÍDER PF 👮", "lider", "organizacoes"),
    "1586029048880959638": ("👑 LÍDER ROXOS", "lider", "organizacoes"),
    "1586029167583961212": ("👑 LÍDER VERDES", "lider", "organizacoes"),
    "1586029328284786808": ("👑 LÍDER MÁFIA", "lider", "organizacoes"),
    "1586029447990222948": ("👑 LÍDER EB", "lider", "organizacoes"),
    "1586029565254438963": ("👑 LÍDER FAMÍLIA", "lider", "organizacoes"),
    "1586021581870858412": ("[👑 🚑] LÍDER (Hospital)", "lider",
                            "organizacoes"),
    "1586021591979008061": ("[🔧] LÍDER MECÂNICA", "lider", "cidade"),
    "1586066763219599454": ("[🚑] VICE LÍDER", "lider", "organizacoes"),
    "1586021569765965864": ("[👮] MEMBRO PF", "org", "organizacoes"),
    "1586021579534376960": ("[👮] AGENTE", "org", "organizacoes"),
    "1586021580767629476": ("[👮] RECRUTA", "org", "organizacoes"),
    "1586918096952631467": ("🥇 VIP OURO", "vip", "loja"),
    "1586918099112698058": ("🥈 VIP PRATA", "vip", "loja"),
    "1586918100710854828": ("🥉 VIP BRONZE", "vip", "loja"),
}
AREA_POR_GRUPO = {
    "paulo": "lari", "admin_alto": "equipe", "equipe": "equipe",
    "lider": "organizacoes", "justica": "cartorio", "org": "organizacoes",
    "streamer": "streamers", "vip": "loja", "jogador": "cidade",
    "preso": "cartorio", "novo": "cadastro", "ia": "lari",
}
GRUPO_INSTRUCAO = {
    "paulo": "Você manda em tudo: bot, Lari, manutenção, APK, cidade, "
             "autorizações e Pix. Veja 👑 INSTRUÇÕES DO PAULO.",
    "admin_alto": "Administração alta: avisos da cidade, tickets, "
                  "cadastros e comandos Admin 1-6 na lista. Ordens "
                  "sensíveis ao bot continuam somente do Paulo.",
    "equipe": "Equipe: atendimento, moderação gradual, cadastros e "
              "comandos Admin 1-2 na lista. Ban é decisão da equipe; "
              "a IA não bane sozinha.",
    "lider": "Líder: comande sua org/facção, recrutamento, bate-ponto "
             "da equipe e canal privado. SMT não usa armas.",
    "justica": "Justiça/cartório: documentos, audiências, processos e "
               "decisões com protocolo. Juiz 15+, Promotor 12+, "
               "Advogado 8+, nomeados pelo prefeito.",
    "org": "Membro de org/facção: serviço com bate-ponto, rádio da org, "
           "canal privado da sua org e área safe da sede.",
    "streamer": "Streamer: avise a live, use seu código promocional e "
                "acompanhe nível/comissão até 20%.",
    "vip": "VIP: benefícios do seu nível e comandos VIP da cidade. "
           "Compra/renovação só pela loja Pix oficial.",
    "jogador": "Jogador verificado/cidadão: cidade clicável, documentos "
               "do cartório, garagem, celular e comandos do seu cargo.",
    "preso": "Preso: acompanhe seu processo e audiência. Se o juiz "
             "soltar/absolver, você volta a CIDADÃO; o histórico fica "
             "nos documentos.",
    "novo": "Player novo: faça o cadastro primeiro. Sem aprovação você "
            "só vê o canal de cadastro.",
    "ia": "Cargo de IA/bot: executa somente ordens do Paulo nas ações "
          "sensíveis e atende os players nas áreas dela.",
}


def todos_cargos():
    """id -> (nome, grupo, area) para todos os cargos conhecidos."""
    out = {}
    for rid, (nome, grupo) in sala.CARGOS.items():
        out[rid] = (nome, grupo, AREA_POR_GRUPO.get(grupo, "cidade"))
    out.update(CARGOS_EXTRA)
    return out


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS instrucoes_conversas(
      id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT,
      discord_user_id TEXT, area TEXT, pergunta TEXT, resposta TEXT,
      resolvida INTEGER, criado_em INTEGER);
    """)
    return con


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", t.lower()).strip()


def _limpar(texto, limite=300):
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]",
                   str(texto or ""))
    return texto.strip()[:limite]


def eh_paulo(user):
    return str((user or {}).get("id")) == str(OWNER_ID)


def grupos(member, user):
    if eh_paulo(user):
        return ["paulo"]
    return sala.grupos_do_membro(member, user)


def areas_para(member, user):
    gs = grupos(member, user)
    out = []
    for aid, area in AREAS.items():
        if "paulo" in gs or "todos" in area["grupos"] or \
                set(gs) & set(area["grupos"]):
            out.append(aid)
    return out


def comandos_jogo(area_id, limite=8):
    area = AREAS[area_id]
    catalogo = {c["nome"]: c for c in sala.catalogo()}
    return [catalogo[n] for n in area["jogo"] if n in catalogo][:limite]


def texto_area(area_id, member=None, user=None):
    area = AREAS[area_id]
    linhas = [f"{area['nome']}",
              f"🤖 **IA responsável:** {area['ia']}",
              f"**O que ela faz:** {area['faz']}",
              "**Primeiros passos:**"]
    linhas += [f"{i}. {p}" for i, p in enumerate(area["passos"], 1)]
    linhas.append("**No Discord:** " + " · ".join(
        f"`{c}`" for c in area["discord"]))
    jogo = comandos_jogo(area_id)
    if jogo:
        linhas.append("**Na cidade:** " + " · ".join(
            f"`{c['uso']}`" for c in jogo))
    linhas.append(f"💬 Toque **FALAR COM A IA** e pergunte para "
                  f"{area['ia']}.")
    if area_id == "lari" and not eh_paulo(user):
        linhas.append("🔒 A Lari só obedece o Paulo; para você ela só "
                      "explica onde pedir (ticket/menu).")
    return "\n".join(linhas)[:1950]


def texto_meu_cargo(member, user):
    gs = grupos(member, user)
    cargos = []
    todos = todos_cargos()
    for rid in (member or {}).get("roles", []) or []:
        if str(rid) in todos:
            cargos.append(todos[str(rid)])
    if eh_paulo(user):
        cargos = [("👑 PAULO — DONO/FUNDADOR", "paulo", "lari")] + cargos
    if not cargos and not gs:
        return ("📚 **SEU CARGO: PLAYER NOVO**\n"
                + GRUPO_INSTRUCAO["novo"] + "\n\n"
                + texto_area("cadastro", member, user))
    linhas = [f"{NOME} — 🎖️ INSTRUÇÕES DO SEU CARGO"]
    for nome, grupo, area_id in cargos[:8]:
        linhas.append(f"**{nome}** — {GRUPO_INSTRUCAO.get(grupo, '')}")
        linhas.append(f"🤖 IA da sua área: **{AREAS[area_id]['ia']}** "
                      f"({AREAS[area_id]['nome']})")
    total = len(sala.comandos_para(gs)) if gs else 0
    linhas.append(f"📋 Comandos da cidade ao seu alcance: **{total}** "
                  "(Sala de Comando → MEUS COMANDOS).")
    linhas.append("💬 Toque **FALAR COM A IA** para conversar com a IA "
                  "responsável pela sua área.")
    return "\n".join(linhas)[:1950]


def texto_todos_cargos(pagina=0):
    todos = sorted(todos_cargos().values(),
                   key=lambda x: (sala.GRUPOS_ORDEM.index(x[1])
                                  if x[1] in sala.GRUPOS_ORDEM else 90,
                                  x[0]))
    por_pagina = 22
    paginas = max(1, (len(todos) + por_pagina - 1) // por_pagina)
    pagina = max(0, min(int(pagina or 0), paginas - 1))
    parte = todos[pagina * por_pagina:(pagina + 1) * por_pagina]
    linhas = [f"{NOME} — 📋 TODOS OS CARGOS ({len(todos)}) · "
              f"página {pagina + 1}/{paginas}"]
    atual = None
    for nome, grupo, area_id in parte:
        rotulo = sala.GRUPO_ROTULO.get(grupo, grupo.upper())
        if rotulo != atual:
            linhas.append(f"**{rotulo}**")
            atual = rotulo
        linhas.append(f"• {nome} → 🤖 {AREAS[area_id]['ia']}")
    linhas.append("Arquivo completo fixado: INSTRUCOES-POR-CARGO.md")
    return "\n".join(linhas)[:1950]


def texto_areas(member=None, user=None):
    permitidas = areas_para(member, user) if user else list(AREAS)
    linhas = [f"{NOME} — 🤖 IA RESPONSÁVEL DE CADA ÁREA",
              "Escolha a área no menu ou toque FALAR COM A IA."]
    for aid in permitidas:
        area = AREAS[aid]
        linhas.append(f"**{area['nome']}** — {area['ia']}")
    return "\n".join(linhas)[:1950]


def texto_paulo():
    linhas = ["👑 **INSTRUÇÕES DO PAULO — TODOS OS COMANDOS**",
              "Você é o único que manda no bot e na Lari.",
              "**Discord:** " + " · ".join(sala.DISCORD_PAULO),
              "**Cidade:** todos os "
              f"{len(sala.catalogo())} comandos do catálogo "
              "(Admin 1-7, líder, org, VIP e jogador).",
              "**Áreas suas:** Lari, BOT MANUTENÇÃO, manutenção do APK, "
              "manutenção unificada, Guardiã, Sala de Comando/"
              "autorizações, painel do criador, loja Pix, arquivo e "
              "acessos privados.",
              "💬 Fale com a Lari: /lari ou botão no escritório dela."]
    return "\n".join(linhas)[:1950]


_SENSIVEL = re.compile(
    r"\b(banir|bane|expulsar|apagar|deletar|desligar|desativar|"
    r"dissolver|autorizar|liberar|dar dinheiro|dar coins|"
    r"dar diamantes|confirmar pix|promover|rebaixar|tirar cargo|"
    r"dar cargo|reiniciar|atualizar o servidor)\b")


def _buscar_comando(pergunta):
    texto = _norm(pergunta)
    pergunta_norm = str(pergunta or "").lower()
    achados = []
    for c in sala.catalogo():
        nome = _norm(c["nome"].lstrip("/"))
        if nome and ("/" + nome) in pergunta_norm or \
                (len(nome) >= 5 and re.search(
                    rf"\b{re.escape(nome)}\b", texto)):
            achados.append(c)
    if achados:
        return achados[:4]
    palavras = [p for p in texto.split() if len(p) >= 5]
    for c in sala.catalogo():
        alvo = _norm(c["descricao"] + " " + c["categoria"])
        if palavras and sum(1 for p in palavras if p in alvo) >= 2:
            achados.append(c)
        if len(achados) >= 4:
            break
    return achados


def responder(area_id, pergunta, member=None, user=None):
    """Resposta da IA da area. (texto, resolvida)"""
    area = AREAS.get(area_id) or AREAS["cidade"]
    pergunta = _limpar(pergunta, 500)
    # Regra permanente do Paulo: instalar/publicar/alterar so
    # com relato, ideia de melhoria e botoes Aprovar/Nao aprovar.
    if eh_paulo(user):
        try:
            import regra_paulo
            if regra_paulo.exige_aprovacao(pergunta):
                return (f"{area['ia']} responde:\nPaulo, pela sua "
                        "regra eu não executo direto: monto o "
                        "relato da situação e a ideia de melhoria "
                        "em português, com impacto de aprovar e "
                        "de não aprovar, e te marco com os botões "
                        "**✅ Aprovar / ❌ Não aprovar**. Nada "
                        "instala, publica ou altera sem o seu "
                        "clique.", True)
        except Exception:
            pass
    texto_norm = _norm(pergunta)
    if _SENSIVEL.search(texto_norm) and not eh_paulo(user):
        return (f"{area['ia']} responde:\n🔒 Isso é ordem sensível e o "
                "bot só obedece o **Paulo**. Eu posso te explicar o "
                "caminho: abra um ticket ou solicite liberação na "
                "Sala de Comando; o Paulo decide.", True)
    if area_id == "lari" and not eh_paulo(user):
        return ("👑 LARI responde:\n🔒 Eu só obedeço o Paulo. Para o "
                "seu caso, fale com a IA da sua área aqui nas "
                "instruções ou abra um ticket.", True)
    # Comando explicito da cidade tem prioridade sobre topico geral.
    cmds = _buscar_comando(pergunta)
    if any(("/" + _norm(c["nome"].lstrip("/"))) in pergunta.lower()
           for c in cmds):
        linhas = [f"{area['ia']} responde:"]
        for c in cmds[:4]:
            linhas.append(f"`{c['uso']}` — {c['descricao']} "
                          f"({c['quem']})")
        linhas.append("Lista do seu cargo: Sala de Comando → "
                      "MEUS COMANDOS.")
        return "\n".join(linhas)[:1900], True
    # Topico geral conhecido da IA do Discord.
    if RESPONDER_GERAL:
        try:
            geral = RESPONDER_GERAL(pergunta)
        except Exception:
            geral = None
        if geral:
            _topico, canal_id, resposta = geral
            return (f"{area['ia']} responde:\n{resposta}\n"
                    f"➡️ Canal certo: <#{canal_id}>", True)
    # Comando da cidade citado ou descrito.
    cmds = _buscar_comando(pergunta)
    explicito = any(("/" + _norm(c["nome"].lstrip("/")))
                    in pergunta.lower() for c in cmds)
    if cmds and explicito:
        linhas = [f"{area['ia']} responde:"]
        for c in cmds:
            linhas.append(f"`{c['uso']}` — {c['descricao']} "
                          f"({c['quem']})")
        linhas.append("Lista do seu cargo: Sala de Comando → "
                      "MEUS COMANDOS.")
        return "\n".join(linhas)[:1900], True
    # Palavra-chave da propria area ou de outra area.
    melhor, pontos_melhor = None, 0
    for aid, outra in AREAS.items():
        pontos = sum(1 for k in outra["chaves"]
                     if _norm(k) in texto_norm)
        if aid == area_id:
            pontos += 1
        if pontos > pontos_melhor:
            melhor, pontos_melhor = aid, pontos
    if melhor and pontos_melhor >= 2:
        destino = AREAS[melhor]
        prefixo = (f"{area['ia']} responde:\n" if melhor == area_id
                   else f"{area['ia']} chamou a IA certa:\n")
        return prefixo + texto_area(melhor, member, user), True
    if area_id == "organizacoes" and IA_ORG_TEXTO:
        for org_id, nome in ORGS.items():
            if _norm(nome.split(" ", 1)[-1]) in texto_norm or \
                    _norm(org_id.replace("-", " ")) in texto_norm:
                try:
                    return (f"🤖 IA DA ORGANIZAÇÃO responde:\n"
                            + IA_ORG_TEXTO(org_id))[:1900], True
                except Exception:
                    break
    return (f"{area['ia']} responde:\nAinda não sei responder isso "
            "com certeza, então registrei sua dúvida para a equipe "
            "em vez de inventar. Enquanto isso:\n"
            + texto_area(area_id, member, user)), False


def conversar(area_id, pergunta, member=None, user=None):
    if area_id not in AREAS:
        area_id = "cidade"
    texto, resolvida = responder(area_id, pergunta, member, user)
    codigo = None
    if not resolvida:
        codigo = "INS-" + secrets.token_hex(3).upper()
        texto += (f"\n📥 Dúvida registrada `{codigo}` — abra também um "
                  "ticket se for urgente.")
    with db() as con:
        con.execute(
            "INSERT INTO instrucoes_conversas(codigo,discord_user_id,"
            "area,pergunta,resposta,resolvida,criado_em) "
            "VALUES(?,?,?,?,?,?,?)",
            (codigo, str((user or {}).get("id", "")), area_id,
             _limpar(pergunta, 500), texto[:1500], int(resolvida),
             int(time.time())))
    if AUDITAR:
        AUDITAR(f"discord:{(user or {}).get('id')}",
                "instrucoes_ia:conversa",
                f"{area_id} resolvida={resolvida} {codigo or ''}")
    if codigo and LOG_ADMIN:
        LOG_ADMIN(f"📚 **DÚVIDA SEM RESPOSTA** `{codigo}` na área "
                  f"**{AREAS[area_id]['nome']}**: "
                  f"{_limpar(pergunta, 180)}")
    return texto[:1950]


def duvidas_pendentes(limite=20):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM instrucoes_conversas WHERE resolvida=0 "
            "ORDER BY id DESC LIMIT ?", (limite,))]


def texto_duvidas():
    rows = duvidas_pendentes()
    if not rows:
        return f"{NOME} — 📥 NENHUMA DÚVIDA PENDENTE."
    linhas = [f"{NOME} — 📥 DÚVIDAS PARA A EQUIPE ({len(rows)})"]
    for r in rows:
        linhas.append(f"`{r['codigo']}` **{AREAS[r['area']]['nome']}** "
                      f"— {r['pergunta'][:120]}")
    return "\n".join(linhas)[:1950]


def componentes(member=None, user=None, area_id=None, pagina=0):
    def btn(rotulo, cid, estilo=1):
        return {"type": 2, "style": estilo, "label": rotulo[:80],
                "custom_id": cid}
    permitidas = areas_para(member, user) if user else list(AREAS)
    opcoes = [{"label": AREAS[a]["nome"][:100], "value": a,
               "description": ("IA: " + AREAS[a]["ia"])[:100],
               "default": a == area_id} for a in permitidas[:25]]
    linhas = [
        {"type": 1, "components": [{
            "type": 3, "custom_id": "instru:area",
            "placeholder": "📚 ESCOLHA SUA ÁREA / IA RESPONSÁVEL",
            "options": opcoes}]},
        {"type": 1, "components": [
            btn("🎖️ MEU CARGO", "instru:meu-cargo", 3),
            btn("💬 FALAR COM A IA",
                f"instru:falar:{area_id or 'cidade'}", 3),
            btn("📋 TODOS OS CARGOS", "instru:todos:0"),
            btn("🤖 IA DE CADA ÁREA", "instru:areas", 2)]},
        {"type": 1, "components": [
            btn("◀️ CARGOS ANTERIOR",
                f"instru:todos:{pagina - 1}", 2),
            btn("▶️ PRÓXIMOS CARGOS", f"instru:todos:{pagina + 1}", 2),
            btn("🎛️ SALA DE COMANDO", "instru:sala", 2)]},
    ]
    if eh_paulo(user):
        linhas.append({"type": 1, "components": [
            btn("👑 TODOS OS MEUS COMANDOS", "instru:paulo", 3),
            btn("📥 DÚVIDAS DA EQUIPE", "instru:duvidas", 2)]})
    return linhas


def modal_falar(area_id):
    area = AREAS.get(area_id) or AREAS["cidade"]
    return {"title": f"FALAR COM {area['ia']}"[:45],
            "custom_id": f"instru_modal:falar:{area_id}",
            "components": [{"type": 1, "components": [{
                "type": 4, "custom_id": "pergunta",
                "label": f"Pergunte para {area['ia']}"[:45],
                "style": 2, "required": True, "max_length": 500,
                "placeholder": "Ex.: como uso os comandos do meu cargo?"}]}]}


def tratar_componente(interacao, resposta):
    custom = interacao.get("data", {}).get("custom_id", "")
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    if custom == "instru:area":
        valores = interacao.get("data", {}).get("values") or ["cidade"]
        area_id = valores[0] if valores[0] in AREAS else "cidade"
        if area_id not in areas_para(member, user):
            return resposta("🔒 Essa área é somente do Paulo. Escolha "
                            "a IA da sua área no menu.",
                            components=componentes(member, user))
        return resposta(texto_area(area_id, member, user),
                        components=componentes(member, user, area_id))
    acao = custom.split(":", 1)[1] if ":" in custom else ""
    if acao.startswith("falar:"):
        area_id = acao.split(":", 1)[1]
        if area_id not in AREAS:
            area_id = "cidade"
        return {"type": 9, "data": modal_falar(area_id)}
    if acao == "meu-cargo":
        return resposta(texto_meu_cargo(member, user),
                        components=componentes(member, user))
    if acao.startswith("todos:"):
        try:
            pagina = int(acao.split(":", 1)[1])
        except ValueError:
            pagina = 0
        return resposta(texto_todos_cargos(pagina),
                        components=componentes(member, user,
                                               pagina=pagina))
    if acao == "areas":
        return resposta(texto_areas(member, user),
                        components=componentes(member, user))
    if acao == "sala":
        return resposta(sala.texto_status(member, user),
                        components=sala.componentes(
                            paulo=eh_paulo(user)))
    if acao in ("paulo", "duvidas"):
        if not eh_paulo(user):
            return resposta("🔒 Somente o Paulo.",
                            components=componentes(member, user))
        texto = texto_paulo() if acao == "paulo" else texto_duvidas()
        return resposta(texto, components=componentes(member, user))
    return resposta(texto_areas(member, user),
                    components=componentes(member, user))


def tratar_modal(interacao, resposta):
    custom = interacao.get("data", {}).get("custom_id", "")
    area_id = custom.rsplit(":", 1)[-1] if ":" in custom else "cidade"
    campos = {}
    for row in interacao.get("data", {}).get("components", []):
        for comp in row.get("components", []):
            campos[comp.get("custom_id", "")] = str(
                comp.get("value", "")).strip()
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    pergunta = campos.get("pergunta", "")
    if not pergunta:
        return resposta("Escreva sua pergunta para a IA.",
                        components=componentes(member, user, area_id))
    texto = conversar(area_id, pergunta, member, user)
    return resposta(texto,
                    components=componentes(member, user, area_id))
