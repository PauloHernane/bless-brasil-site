#!/usr/bin/env python3
"""Redação Bless News/Jornal: matéria para a cidade inteira no Discord.

- Cada bot da mídia tem nome e @ fixos (cargo mencionável próprio,
  atribuído ao bot oficial): @BLESSNEWS, @JORNALBLESSBRASIL,
  @MIDIASBLESS e @REDACAOBLESS.
- Toda matéria sai no canal público MATÉRIAS-DA-CIDADE com @here,
  o nome de quem participou da matéria e a assinatura fixa do bot.
- Sem IP, convite, e-mail, CPF ou telefone (mesma trava da Bless News).
- Sem DISCORD_BOT_TOKEN no host, a matéria fica na fila com código
  MAT-XXXXXXXX e sai sozinha quando o token entrar (thread de envio).
"""
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import bless_news

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DISCORD_PAINEL_DB", STATE / "discord-painel.db"))

MATERIAS_CHANNEL_ID = os.environ.get(
    "DISCORD_MATERIAS_CHANNEL_ID", "1586965232595767357")
REDACAO_CHANNEL_ID = os.environ.get(
    "DISCORD_REDACAO_CHANNEL_ID", "1586965235124674632")

# chave -> nome fixo, @ fixo, cargo fixo (mencionável), cor, descricao
BOTS = {
    "bless-news": {
        "nome": "📰 BLESS NEWS", "apelido": "@BLESSNEWS",
        "cargo": os.environ.get("DISCORD_CARGO_BLESS_NEWS",
                                "1586918092007538861"),
        "cor": 0xFF8F00, "descricao": "Notícias e boletins da cidade"},
    "jornal": {
        "nome": "🗞️ JORNAL BLESS BRASIL", "apelido": "@JORNALBLESSBRASIL",
        "cargo": os.environ.get("DISCORD_CARGO_JORNAL",
                                "1586965215826939946"),
        "cor": 0xFFC400,
        "descricao": "Jornal impresso e matérias da redação"},
    "midias": {
        "nome": "📸 MÍDIAS BLESS", "apelido": "@MIDIASBLESS",
        "cargo": os.environ.get("DISCORD_CARGO_MIDIAS",
                                "1586965222005018744"),
        "cor": 0xD81B60,
        "descricao": "Fotos, vídeos e mídias das organizações"},
    "redacao": {
        "nome": "🎙️ REDAÇÃO BLESS", "apelido": "@REDACAOBLESS",
        "cargo": os.environ.get("DISCORD_CARGO_REDACAO",
                                "1586965226895581306"),
        "cor": 0x00897B, "descricao": "Comunicados oficiais da redação"},
}
CARGOS_MIDIA = {b["cargo"] for b in BOTS.values()}

MENCAO_USUARIO_RE = re.compile(r"<@!?(\d{5,25})>")


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS materias_midia(
        codigo TEXT PRIMARY KEY, bot TEXT NOT NULL, titulo TEXT NOT NULL,
        texto TEXT NOT NULL, participantes TEXT NOT NULL,
        autor_id TEXT, autor_nome TEXT, criado_em INTEGER NOT NULL,
        publicado_em INTEGER, canal_id TEXT)""")
    return con


def _limpar_texto(texto, limite):
    """Limpa dado pessoal/IP mas preserva quebras de linha do texto."""
    partes = [bless_news.limpar(p, limite)
              for p in str(texto or "").split("\n")]
    return "\n".join(p for p in partes if p)[:limite].strip()


def normalizar_participantes(bruto):
    """Nomes ou @ de quem participou: lista limpa, sem duplicar.

    Aceita texto separado por vírgula/;/quebra de linha ou lista.
    Menção <@id> é preservada (e entra no allowed_mentions).
    """
    if isinstance(bruto, (list, tuple)):
        itens = [str(x) for x in bruto]
    else:
        itens = re.split(r"[,;\n]+", str(bruto or ""))
    vistos, saida = set(), []
    for item in itens:
        item = item.strip()
        if not item:
            continue
        mencao = MENCAO_USUARIO_RE.fullmatch(item)
        if mencao:
            limpo = f"<@{mencao.group(1)}>"
        else:
            limpo = bless_news.limpar(item.lstrip("@"), 60)
            if limpo:
                limpo = "@" + limpo.replace(" ", "_")
        chave = limpo.lower()
        if limpo and chave not in vistos:
            vistos.add(chave)
            saida.append(limpo)
        if len(saida) >= 12:
            break
    return saida


def montar_payload(materia):
    bot = BOTS[materia["bot"]]
    participantes = materia["participantes"]
    if isinstance(participantes, str):
        participantes = json.loads(participantes)
    usuarios = [m.group(1) for p in participantes
                for m in [MENCAO_USUARIO_RE.fullmatch(p)] if m]
    payload = {
        "content": (f"@here\n{bot['nome']} — **{materia['titulo']}**\n"
                    f"<@&{bot['cargo']}>"),
        "embeds": [{
            "author": {"name": f"{bot['nome']} • {bot['apelido']}"},
            "title": materia["titulo"][:256],
            "description": materia["texto"][:4000],
            "color": bot["cor"],
            "fields": [
                {"name": "👥 PARTICIPARAM DA MATÉRIA",
                 "value": "\n".join("• " + p for p in participantes)[:1024],
                 "inline": False},
                {"name": "✍️ PUBLICADO POR",
                 "value": (f"{materia.get('autor_nome') or 'Redação'} "
                           f"via {bot['nome']} ({bot['apelido']})")[:1024],
                 "inline": False},
            ],
            "footer": {"text": f"{bot['nome']} • {bot['apelido']} • "
                               f"Bless Brasil Roleplay • {materia['codigo']}"},
        }],
        "allowed_mentions": {"parse": ["everyone"],
                             "roles": [bot["cargo"]],
                             "users": usuarios},
    }
    texto = json.dumps(payload, ensure_ascii=False)
    assert not bless_news.IP_RE.search(texto.replace("@here", "")), \
        "IP na matéria"
    return payload


def criar_materia(bot_chave, titulo, texto, participantes,
                  autor_id=None, autor_nome=None, agora=None):
    if bot_chave not in BOTS:
        raise ValueError("Escolha o bot da mídia: Bless News, Jornal, "
                         "Mídias ou Redação.")
    titulo = bless_news.limpar(titulo, 140)
    texto = _limpar_texto(texto, 1800)
    participantes = normalizar_participantes(participantes)
    if len(titulo) < 4:
        raise ValueError("Dê um título para a matéria.")
    if len(texto) < 10:
        raise ValueError("Escreva o texto da matéria.")
    if not participantes:
        raise ValueError("Informe quem participou da matéria "
                         "(nomes ou @, separados por vírgula).")
    agora = int(agora or time.time())
    codigo = "MAT-" + secrets.token_hex(4).upper()
    materia = {"codigo": codigo, "bot": bot_chave, "titulo": titulo,
               "texto": texto, "participantes": participantes,
               "autor_id": str(autor_id or ""),
               "autor_nome": bless_news.limpar(autor_nome or "Redação", 60),
               "criado_em": agora}
    with db() as con:
        con.execute(
            "INSERT INTO materias_midia(codigo,bot,titulo,texto,"
            "participantes,autor_id,autor_nome,criado_em,canal_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (codigo, bot_chave, titulo, texto,
             json.dumps(participantes, ensure_ascii=False),
             materia["autor_id"], materia["autor_nome"], agora,
             MATERIAS_CHANNEL_ID))
    return materia


def publicar_materia(bot_chave, titulo, texto, participantes,
                     autor_id=None, autor_nome=None, poster=None,
                     agora=None):
    """Cria e tenta publicar já; sem token, fica na fila (código MAT-)."""
    materia = criar_materia(bot_chave, titulo, texto, participantes,
                            autor_id, autor_nome, agora)
    publicado = _enviar(materia, poster=poster, agora=agora)
    materia["publicado"] = publicado
    materia["canal_id"] = MATERIAS_CHANNEL_ID
    return materia


def _enviar(materia, poster=None, agora=None):
    poster = poster or (lambda p: bless_news._postar(p, MATERIAS_CHANNEL_ID))
    try:
        ok = bool(poster(montar_payload(materia)))
    except Exception:
        ok = False
    if ok:
        with db() as con:
            con.execute(
                "UPDATE materias_midia SET publicado_em=? WHERE codigo=?",
                (int(agora or time.time()), materia["codigo"]))
    return ok


def processar_fila(poster=None, agora=None):
    """Publica matérias pendentes (quando o token do bot estiver ativo)."""
    if poster is None and not bless_news._token():
        return {"publicadas": 0, "pendentes": _pendentes()}
    with db() as con:
        rows = con.execute(
            "SELECT * FROM materias_midia WHERE publicado_em IS NULL "
            "ORDER BY criado_em ASC LIMIT 10").fetchall()
    publicadas = 0
    for row in rows:
        materia = dict(row)
        if _enviar(materia, poster=poster, agora=agora):
            publicadas += 1
        else:
            break
    return {"publicadas": publicadas, "pendentes": _pendentes()}


def _pendentes():
    with db() as con:
        return con.execute(
            "SELECT COUNT(*) c FROM materias_midia "
            "WHERE publicado_em IS NULL").fetchone()["c"]


def texto_redacao():
    linhas = ["✍️ **REDAÇÃO BLESS NEWS — PUBLICAR PARA A CIDADE INTEIRA**",
              "",
              "TOQUE NO BOT QUE VAI ASSINAR E PREENCHA TÍTULO, TEXTO E "
              "**QUEM PARTICIPOU DA MATÉRIA**. SAI EM "
              f"<#{MATERIAS_CHANNEL_ID}> COM **@here**, PARTICIPANTES E "
              "ASSINATURA FIXA DO BOT.",
              "", "**BOTS DA MÍDIA (NOME E @ FIXOS):**"]
    for bot in BOTS.values():
        linhas.append(f"• <@&{bot['cargo']}> — **{bot['apelido']}** · "
                      f"{bot['descricao']}")
    linhas += ["", "TAMBÉM: `/publicar-materia` (só jornal/mídia e equipe)."]
    return "\n".join(linhas)


def componentes_redacao():
    return [{"type": 1, "components": [
        {"type": 2, "style": 3, "label": "📰 BLESS NEWS",
         "custom_id": "menu:midia-publicar:bless-news"},
        {"type": 2, "style": 1, "label": "🗞️ JORNAL",
         "custom_id": "menu:midia-publicar:jornal"},
        {"type": 2, "style": 1, "label": "📸 MÍDIAS",
         "custom_id": "menu:midia-publicar:midias"},
        {"type": 2, "style": 2, "label": "🎙️ REDAÇÃO",
         "custom_id": "menu:midia-publicar:redacao"},
    ]}]


def status():
    return {"redacao_midia": True, "canal_materias": MATERIAS_CHANNEL_ID,
            "canal_redacao": REDACAO_CHANNEL_ID,
            "bots": {k: {"nome": v["nome"], "apelido": v["apelido"],
                         "cargo": v["cargo"]} for k, v in BOTS.items()},
            "pendentes": _pendentes(),
            "token_configurado": bool(bless_news._token())}


_iniciado = False


def iniciar():
    """Thread: esvazia a fila de matérias quando o token estiver ativo."""
    global _iniciado
    if _iniciado:
        return
    _iniciado = True

    def loop():
        while True:
            try:
                processar_fila()
            except Exception:
                pass
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="redacao-midia").start()
