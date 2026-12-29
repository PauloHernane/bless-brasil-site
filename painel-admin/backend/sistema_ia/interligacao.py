#!/usr/bin/env python3
"""INTERLIGACAO entre os Discords Bless Brasil.

Ordem do Paulo (2026-12-29): conforme os Discords separados forem
criados, cada sistema especifico mora no seu Discord para desafogar
o principal, mas tudo interligado: quando alguem for setado em cargo
ou um ticket for aberto num Discord satelite, o Discord principal e
avisado pelo mesmo processo de protocolo. E todos os Discords
recebem imagens, videos e audios.

Como funciona:
- Registro de Discords por nome/finalidade (principal, organizacoes,
  tickets). Discord novo que o bot entrar e detectado pelo nome:
  "ticket" -> tickets, "organiza" -> organizacoes, resto -> satelite.
- Cada sistema aponta para o seu Discord: organizacoes/recrutamento
  de lider no Discord Organizações; tickets no Discord Tickets
  (quando o bot entrar); anuncios/chat/cadastro ficam no principal.
- Protocolo unico em todos os sistemas: BBR-<TIPO>-XXXXXX
  (CAR cargo, TKT ticket, REC recrutamento, AVA avaliacao,
  MID midia, EV evento). Mesmo formato em qualquer Discord.
- Evento (cargo setado, ticket aberto/fechado, recrutamento,
  avaliacao, midia) gera aviso no canal 🔗・interligacao do Discord
  principal, com @here, protocolo, quem/onde/o que e Criador:
  Dggames. So nome, sem ID mostrado ao Paulo.
- Midias: canal 📎・midias em cada Discord (e canais de ticket)
  recebe imagem, video e audio. O registro guarda so metadados e
  link do anexo (tipo, autor pelo nome, canal, protocolo), nunca
  baixa conteudo privado de canal nao designado.

Segredo somente em variavel do host, nunca aqui.
"""
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DB_PATH = Path(os.environ.get("SISTEMA_IA_DB", STATE / "sistema-ia.db"))

# Canal 🔗・interligacao do Discord principal (privado, equipe).
CANAL_INTERLIGACAO = os.environ.get(
    "DISCORD_CANAL_INTERLIGACAO", "1587476439979135148")
FALAR_COM_MUSE = "1587183911266426910"

# Registro inicial; tickets entra sozinho quando o bot for adicionado
# (detectar_finalidade pelo nome) ou pela variavel do host.
DISCORDS = {
    "principal": {
        "nome": "Bless Brasil Roleplay",
        "guild_id": os.environ.get("DISCORD_GUILD_PRINCIPAL",
                                   "1585410202503741553"),
        "sistema": "anuncios, chat geral, cadastro e avisos",
        "canal_midias": "1587476447159648377",
    },
    "organizacoes": {
        "nome": "Bless Brasil Organizações",
        "guild_id": os.environ.get("DISCORD_GUILD_ORGANIZACOES",
                                   "1587470507249508506"),
        "sistema": "organizacoes, faccoes e recrutamento de lider",
        "canal_midias": "1587476449693139015",
    },
    "tickets": {
        "nome": "Bless Brasil Tickets",
        "guild_id": os.environ.get("DISCORD_GUILD_TICKETS", ""),
        "sistema": "tickets de atendimento, denuncia e bug",
        "canal_midias": os.environ.get("DISCORD_CANAL_MIDIAS_TICKETS", ""),
    },
}

# Qual Discord cuida de cada sistema (desafoga o principal).
SISTEMA_NO_DISCORD = {
    "organizacoes": "organizacoes", "recrutamento": "organizacoes",
    "lider": "organizacoes", "faccoes": "organizacoes",
    "tickets": "tickets", "atendimento": "tickets",
    "denuncia": "tickets", "anuncios": "principal",
    "chat": "principal", "cadastro": "principal",
    "loja": "principal", "jornal": "principal",
}

PREFIXOS = {
    "cargo_setado": "CAR", "cargo_removido": "CAR",
    "ticket_aberto": "TKT", "ticket_fechado": "TKT",
    "recrutamento": "REC", "avaliacao": "AVA",
    "midia": "MID", "evento": "EV",
}
ROTULOS = {
    "cargo_setado": "🏷️ Cargo setado",
    "cargo_removido": "🏷️ Cargo removido",
    "ticket_aberto": "🎫 Ticket aberto",
    "ticket_fechado": "🔒 Ticket fechado",
    "recrutamento": "📣 Recrutamento",
    "avaliacao": "⭐ Avaliação",
    "midia": "📎 Mídia recebida",
    "evento": "🔗 Evento",
}
_ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem 0/O/1/I/L


def _norm(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.lower().strip()


def detectar_finalidade(nome_guild):
    """Discord novo detectado pelo nome, sem pedir ID ao Paulo."""
    nome = _norm(nome_guild)
    if "ticket" in nome or "atendimento" in nome:
        return "tickets"
    if "organiza" in nome or "facco" in nome:
        return "organizacoes"
    if "roleplay" in nome or "principal" in nome:
        return "principal"
    return "satelite"


def registrar_discord(nome_guild, guild_id, canal_midias=""):
    """Registra/atualiza um Discord pelo nome. Devolve a finalidade."""
    finalidade = detectar_finalidade(nome_guild)
    if finalidade == "satelite":
        finalidade = _norm(nome_guild).replace(" ", "-")[:40] or "satelite"
        DISCORDS.setdefault(finalidade, {
            "nome": str(nome_guild), "guild_id": str(guild_id),
            "sistema": "satelite interligado", "canal_midias": ""})
    DISCORDS[finalidade]["guild_id"] = str(guild_id)
    if canal_midias:
        DISCORDS[finalidade]["canal_midias"] = str(canal_midias)
    return finalidade


def discord_do_sistema(sistema):
    """Onde cada sistema mora agora (nome, sem ID para o Paulo)."""
    chave = SISTEMA_NO_DISCORD.get(_norm(sistema), "principal")
    info = DISCORDS[chave]
    return {"finalidade": chave, "nome": info["nome"],
            "sistema": info["sistema"],
            "conectado": bool(info["guild_id"])}


def _db():
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS interligacao_eventos(
        protocolo TEXT PRIMARY KEY, tipo TEXT, quem TEXT,
        origem TEXT, detalhe TEXT, criado_em INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS interligacao_midias(
        protocolo TEXT PRIMARY KEY, tipo TEXT, autor TEXT,
        origem TEXT, canal TEXT, arquivo TEXT, link TEXT,
        criado_em INTEGER)""")
    return con


def novo_protocolo(tipo="evento"):
    """Protocolo unico BBR-<TIPO>-XXXXXX, igual em todos os sistemas."""
    prefixo = PREFIXOS.get(_norm(tipo).replace(" ", "_"), "EV")
    with _db() as con:
        for _ in range(50):
            codigo = (f"BBR-{prefixo}-" + "".join(
                secrets.choice(_ALFABETO) for _ in range(6)))
            existe = con.execute(
                "SELECT 1 FROM interligacao_eventos WHERE protocolo=? "
                "UNION SELECT 1 FROM interligacao_midias WHERE "
                "protocolo=?", (codigo, codigo)).fetchone()
            if not existe:
                return codigo
    raise RuntimeError("sem protocolo livre")


def _nome_origem(origem):
    chave = _norm(origem)
    if chave in DISCORDS:
        return DISCORDS[chave]["nome"]
    finalidade = detectar_finalidade(origem)
    if finalidade in DISCORDS:
        return DISCORDS[finalidade]["nome"]
    return str(origem or "Discord Bless Brasil")


def texto_aviso(tipo, protocolo, quem, origem, detalhe):
    rotulo = ROTULOS.get(_norm(tipo).replace(" ", "_"), ROTULOS["evento"])
    return ("@here\n"
            f"🔗 **INTERLIGAÇÃO — {rotulo}**\n"
            f"**Protocolo:** {protocolo}\n"
            f"**Quem:** {quem}\n"
            f"**Onde:** {_nome_origem(origem)}\n"
            f"**O que:** {detalhe}\n"
            "Criador: Dggames")


def registrar_evento(tipo, quem, origem, detalhe, protocolo=None,
                     enviar=None):
    """Registra o evento e avisa o Discord principal.

    ``enviar(canal_id, texto)`` e injetado por quem tem o bot; sem
    ele, devolve o aviso pronto para postar no canal interligacao.
    """
    tipo = _norm(tipo).replace(" ", "_")
    protocolo = protocolo or novo_protocolo(tipo)
    aviso = texto_aviso(tipo, protocolo, quem, origem, detalhe)
    with _db() as con:
        con.execute(
            "INSERT OR REPLACE INTO interligacao_eventos VALUES"
            "(?,?,?,?,?,?)",
            (protocolo, tipo, str(quem)[:120], _nome_origem(origem),
             str(detalhe)[:600], int(time.time())))
    enviado = False
    if enviar is not None:
        try:
            enviar(CANAL_INTERLIGACAO, aviso)
            enviado = True
        except Exception:
            enviado = False
    return {"protocolo": protocolo, "tipo": tipo, "aviso": aviso,
            "canal_aviso": CANAL_INTERLIGACAO, "enviado": enviado}


def avisar_cargo_setado(jogador, cargo, origem, quem_setou="",
                        enviar=None):
    detalhe = f"{jogador} foi setado no cargo {cargo}"
    if quem_setou:
        detalhe += f" por {quem_setou}"
    return registrar_evento("cargo_setado", jogador, origem,
                            detalhe + ".", enviar=enviar)


def avisar_ticket(jogador, assunto, origem, aberto=True,
                  protocolo=None, enviar=None):
    tipo = "ticket_aberto" if aberto else "ticket_fechado"
    detalhe = (f"Ticket de {jogador}: {assunto}" if aberto
               else f"Ticket de {jogador} fechado: {assunto}")
    return registrar_evento(tipo, jogador, origem, detalhe,
                            protocolo=protocolo, enviar=enviar)


# ---------------- Midias: imagem, video e audio -------------------

_EXTENSOES = {
    "imagem": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"),
    "video": (".mp4", ".mov", ".webm", ".mkv", ".avi"),
    "audio": (".mp3", ".ogg", ".wav", ".m4a", ".opus", ".flac"),
}
EMOJIS_MIDIA = {"imagem": "🖼️", "video": "🎬", "audio": "🎧",
                "arquivo": "📎"}


def classificar_midia(anexo):
    """imagem/video/audio/arquivo pelo tipo ou extensao; None se vazio."""
    if not anexo:
        return None
    tipo = _norm(anexo.get("content_type") or anexo.get("tipo"))
    if tipo.startswith("image/"):
        return "imagem"
    if tipo.startswith("video/"):
        return "video"
    if tipo.startswith("audio/"):
        return "audio"
    nome = _norm(anexo.get("filename") or anexo.get("nome") or
                 anexo.get("url") or "")
    nome = nome.split("?")[0]
    for classe, exts in _EXTENSOES.items():
        if nome.endswith(exts):
            return classe
    return "arquivo" if nome else None


def canal_designado_midia(nome_canal):
    """So canal de midias ou de ticket entra no registro (privacidade)."""
    nome = _norm(nome_canal)
    return ("midia" in nome or "ticket" in nome
            or "atendimento" in nome or "prova" in nome)


def registrar_midias(autor, origem, canal, anexos, enviar=None):
    """Registra anexos de canal designado e avisa o principal.

    Guarda so metadados e link. Canal nao designado: ignora tudo.
    """
    if not canal_designado_midia(canal):
        return []
    registros = []
    for anexo in anexos or []:
        classe = classificar_midia(anexo)
        if classe is None:
            continue
        protocolo = novo_protocolo("midia")
        arquivo = str(anexo.get("filename") or anexo.get("nome")
                      or "arquivo")[:120]
        link = str(anexo.get("url") or "")[:500]
        with _db() as con:
            con.execute(
                "INSERT OR REPLACE INTO interligacao_midias VALUES"
                "(?,?,?,?,?,?,?,?)",
                (protocolo, classe, str(autor)[:120],
                 _nome_origem(origem), str(canal)[:120], arquivo,
                 link, int(time.time())))
        detalhe = (f"{EMOJIS_MIDIA[classe]} {classe} de {autor} no "
                   f"canal {canal}: {arquivo}"
                   + (f"\n{link}" if link else ""))
        aviso = texto_aviso("midia", protocolo, autor, origem, detalhe)
        enviado = False
        if enviar is not None:
            try:
                enviar(CANAL_INTERLIGACAO, aviso)
                enviado = True
            except Exception:
                enviado = False
        registros.append({"protocolo": protocolo, "tipo": classe,
                          "arquivo": arquivo, "link": link,
                          "aviso": aviso, "enviado": enviado})
    return registros


def tratar_mensagem_midia(mensagem, enviar=None):
    """Mensagem do Discord (gateway/REST) com anexos -> registros."""
    autor = (mensagem.get("author") or {})
    nome_autor = (autor.get("global_name") or autor.get("username")
                  or "jogador")
    if autor.get("bot"):
        return []
    return registrar_midias(
        nome_autor, mensagem.get("guild_nome") or "principal",
        mensagem.get("channel_nome") or "",
        mensagem.get("attachments") or [], enviar=enviar)


def estado_interligacao():
    """Resumo pelo nome para o Paulo (sem ID)."""
    linhas = []
    for chave, info in DISCORDS.items():
        estado = "conectado" if info["guild_id"] else \
            "aguardando o bot entrar"
        linhas.append(f"• {info['nome']}: {info['sistema']} "
                      f"({estado}); canal 📎・midias "
                      + ("pronto" if info["canal_midias"]
                         else "cria quando o bot entrar"))
    return ("🔗 **INTERLIGAÇÃO DOS DISCORDS**\n" + "\n".join(linhas)
            + "\nCargo setado ou ticket aberto em qualquer Discord "
              "avisa o principal no 🔗・interligacao, com o mesmo "
              "protocolo BBR. Imagem, video e audio no 📎・midias "
              "de cada Discord ganham protocolo e aviso.\n"
              "Criador: Dggames")
