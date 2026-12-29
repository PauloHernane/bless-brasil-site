#!/usr/bin/env python3
"""SISTEMA DA IA — separado do bot Bless Brasil.

Ordem do Paulo (2026-12-29): "Cria o sistema da ia separado do bot
assim fica melhor".

Este pacote e independente de ``discord_painel.py`` (o bot) e de
``ia_discord.py`` (moderacao): tem roteador proprio de comandos,
permissoes proprias, banco proprio de propostas APR e respostas
proprias. O endpoint de interacoes chama este sistema primeiro e,
se ele devolver ``None`` (comando nao e da IA), cai para o codigo
antigo do bot — nada quebra.

Regras do Paulo embutidas:
- Chamar cada IA so pelo nome: /lari, /guardia, /manutencao etc.,
  sem precisar explicar tudo de novo e sem ID/codigo interno.
- Paulo sempre e respondido, em qualquer canal.
- Mudanca de verdade vira proposta APR-XXXX (bug ou melhoria
  identificado e nomeado pela IA) e so anda com /aprovar do Paulo;
  /recusar cancela. Nada sobe sozinho.
- Permissao por nome de cargo (Fundador, Administrador, Moderador,
  Staff, Helper, Lari...) e permissao Administrador do Discord
  sempre aceita. Ordens sensiveis so do Paulo.

Um bot Discord de verdade separado (outra aplicacao) so o Paulo pode
criar no Portal do Desenvolvedor — bot nao cria aplicacao. Este
sistema ja roda separado no codigo e funciona com o bot atual ate
ele criar a aplicacao nova; o passo a passo esta no README.md
deste pacote. Segredo somente em variavel do host, nunca aqui.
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
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
DB_PATH = Path(os.environ.get("SISTEMA_IA_DB", STATE / "sistema-ia.db"))

# nome -> (titulo, funcao, nivel, comando nativo com dados ao vivo)
# nivel: "dono" (so Paulo/admin), "equipe" (equipe ou Paulo),
#        "publico" (informacao para todos; ordem sensivel so Paulo)
PERSONAS = {
    "lari": ("👑 Lari — IA maior",
             "comanda as outras IAs e monitora cidade, APK, site, "
             "Discord e paineis. So obedece ao Paulo",
             "dono", "/conecte"),
    "guardia": ("🛡️ Bless Guardiã",
                "bugs e atualizacao segura. Cidade so atualiza vazia, "
                "com aviso de 30s e aprovacao do Paulo",
                "dono", "/guardia-bugs"),
    "manutencao": ("🛠️ IA de Manutenção",
                   "APK, site, cidade, Discord, painel, loja, jornal, "
                   "tickets e recrutamento",
                   "dono", "/conecte"),
    "moderadora": ("🛡️ IA Moderadora",
                   "moderacao gradual com apelo, tickets, cadastros e "
                   "candidaturas",
                   "equipe", "/ia-status"),
    "cadastro": ("📋 IA do Cadastro",
                 "cadastro de player, personagem, leis RP e cargo da "
                 "organizacao",
                 "publico", "/cadastro"),
    "organizacao": ("🏛️ IA da Organização",
                    "organizacoes e faccoes, recrutamento de lider em "
                    "3 fases com prova 90%+",
                    "equipe", "/recrutamento"),
    "atendimento": ("🎫 IA do Atendimento",
                    "tickets de denuncia, bug e geral, por prioridade",
                    "publico", "/ticket"),
    "loja": ("🛒 IA da Loja",
             "loja Pix, coins e VIP. Pix e manual: comprovante "
             "sozinho nao libera nada",
             "publico", "/loja"),
    "cartorio": ("⚖️ IA do Cartório",
                 "documentos, audiencias, julgamentos e processos",
                 "equipe", "/menu"),
    "news": ("📰 Bless News",
             "jornal, redacao e materias da cidade",
             "publico", "/jornal"),
    "streamers": ("📺 IA dos Streamers",
                  "cadastro de streamer, codigo promocional, lives e "
                  "niveis",
                  "publico", "/streamers"),
    "musica": ("🎵 IA da Música",
               "salas Spotify e radio da cidade",
               "publico", "/agora"),
    "bateponto": ("🕐 IA do Bate-Ponto",
                  "entrada, pausa, saida e horas de servico",
                  "publico", "/ponto"),
    "cidade": ("🏙️ Bless IA da Cidade",
               "ajuda ao jogador: entrar, baixar, regras, comandos e "
               "empregos",
               "publico", "/menu"),
    "isac": ("🤖 Isac",
             "assistente pessoal do Paulo e coordenacao dos projetos "
             "Bless Brasil",
             "dono", "/ajuda"),
}
ALIASES = {
    "blessguardia": "guardia", "jornal": "news", "ponto": "bateponto",
    "muse": "isac", "conecte": "lari", "organizacoes": "organizacao",
    "atendimentos": "atendimento", "streamer": "streamers",
}
# Comandos slash que este sistema responde direto. Os demais nomes de
# IA (cadastro, loja, jornal, streamers, musica, bateponto, ponto)
# ja tem tratador com dados ao vivo no bot antigo: o slash cai para
# ele (fallback) e o nome por texto responde aqui.
COMANDOS_SLASH = {
    "lari", "conecte", "guardia", "manutencao", "moderadora",
    "organizacao", "atendimento", "cartorio", "news", "cidade",
    "isac", "muse", "aprovar", "recusar", "sistema-ia", "ias",
}
CARGOS_EQUIPE = ("fundador", "administrador", "admin", "moderador",
                 "staff", "helper", "sub ceo", "manager",
                 "configurador", "lari", "bot bless")
_VERBOS_SENSIVEIS = (
    "atualiz", "deslig", "apaga", "deleta", "bane", "banir", "expuls",
    "libera", "anuncia", "reinici", "dissolv", "remove", "revoga",
    "publica", "sobe", "promove", "dar cargo", "da cargo", "liga o",
    "desliga", "corrige", "conserta", "instala", "troca")


def _norm(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.lower().strip()


def _nome_canonico(nome):
    nome = _norm(nome).replace(" ", "").replace("-", "").replace("_", "")
    nome = ALIASES.get(nome, nome)
    return nome if nome in PERSONAS else None


# ---------------- Banco proprio de propostas APR ----------------

def _db():
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS sistema_ia_aprovacoes(
        id TEXT PRIMARY KEY, persona TEXT, tipo TEXT, nome TEXT,
        pedido TEXT, status TEXT, criado_em INTEGER,
        decidido_em INTEGER, decidido_por TEXT)""")
    return con


def _novo_codigo(con):
    for _ in range(50):
        codigo = "APR-" + "".join(secrets.choice("0123456789")
                                   for _ in range(4))
        if not con.execute(
                "SELECT 1 FROM sistema_ia_aprovacoes WHERE id=?",
                (codigo,)).fetchone():
            return codigo
    raise RuntimeError("sem codigo APR livre")


def criar_proposta(persona, pedido, tipo="melhoria", nome=""):
    """Registra proposta pendente e devolve (codigo, texto)."""
    titulo = PERSONAS.get(_nome_canonico(persona) or "lari",
                          PERSONAS["lari"])[0]
    with _db() as con:
        codigo = _novo_codigo(con)
        con.execute(
            "INSERT INTO sistema_ia_aprovacoes(id,persona,tipo,nome,"
            "pedido,status,criado_em) VALUES(?,?,?,?,?,'pendente',?)",
            (codigo, _nome_canonico(persona) or "lari", tipo,
             str(nome)[:120], str(pedido)[:600], int(time.time())))
    texto = (f"**PROPOSTA {codigo}** — {titulo}\n"
             f"{str(pedido)[:600]}\n"
             "Nada foi executado ainda.\n"
             f"Paulo, responda `/aprovar {codigo}` ou "
             f"`/recusar {codigo}`\nCriador: Dggames")
    return codigo, texto


def apresentar_bug(nome_bug, onde, o_que, conserto, risco,
                   persona="guardia"):
    """IA identifica e nomeia o bug; Paulo so aprova ou recusa."""
    pedido = (f"🐞 **Bug identificado: {nome_bug}**\n"
              f"**Onde:** {onde}\n**O que acontece:** {o_que}\n"
              f"**Conserto proposto:** {conserto}\n"
              f"**Risco/impacto:** {risco}")
    return criar_proposta(persona, pedido, tipo="bug", nome=nome_bug)


def apresentar_melhoria(nome_melhoria, onde, o_que, como, risco,
                        persona="lari"):
    pedido = (f"✨ **Melhoria: {nome_melhoria}**\n"
              f"**Onde entra:** {onde}\n**O que melhora:** {o_que}\n"
              f"**Como seria feita:** {como}\n"
              f"**Risco/impacto:** {risco}")
    return criar_proposta(persona, pedido, tipo="melhoria",
                          nome=nome_melhoria)


def listar_pendentes():
    with _db() as con:
        rows = con.execute(
            "SELECT * FROM sistema_ia_aprovacoes WHERE "
            "status='pendente' ORDER BY criado_em").fetchall()
    return [dict(r) for r in rows]


def decidir(codigo, aprovar, ator_id):
    """So o Paulo decide. Devolve dict com encontrada e texto."""
    codigo = str(codigo or "").strip().upper()
    if str(ator_id) != str(OWNER_ID):
        return {"encontrada": False, "comando_recusado": "aprovar",
                "texto": "🔒 So o Paulo aprova ou recusa proposta."}
    with _db() as con:
        row = con.execute(
            "SELECT * FROM sistema_ia_aprovacoes WHERE id=? AND "
            "status='pendente'", (codigo,)).fetchone()
        if row:
            con.execute(
                "UPDATE sistema_ia_aprovacoes SET status=?, "
                "decidido_em=?, decidido_por=? WHERE id=?",
                ("aprovada" if aprovar else "recusada",
                 int(time.time()), str(ator_id), codigo))
    if not row:
        pendentes = listar_pendentes()
        lista = (", ".join(p["id"] for p in pendentes)
                 if pendentes else "nenhuma")
        return {"encontrada": False, "codigo": codigo,
                "texto": (f"⚠️ Nao achei proposta pendente "
                          f"`{codigo}` no sistema da IA. "
                          f"Pendentes: {lista}.")}
    if not aprovar:
        return {"encontrada": True, "codigo": codigo,
                "texto": f"🚫 **{codigo} recusada.** Nada foi executado."}
    return {"encontrada": True, "codigo": codigo,
            "texto": (f"✅ **{codigo} aprovada, Paulo.** Registrei sua "
                      f"decisao sobre: {row['pedido'][:300]}\n"
                      "Execucao registrada para a IA responsavel "
                      "seguir exatamente o que foi proposto.")}


# ---------------- Permissoes por nome de cargo ----------------

def _nomes_cargos(member):
    nomes = []
    for campo in ("role_names", "roles_nomes", "cargos"):
        for item in (member or {}).get(campo, []) or []:
            nomes.append(_norm(item.get("name") if isinstance(item, dict)
                                else item))
    for item in (member or {}).get("roles", []) or []:
        if isinstance(item, dict):
            nomes.append(_norm(item.get("name")))
    return [n for n in nomes if n]


def eh_paulo(user_id):
    return str(user_id or "") == str(OWNER_ID)


def eh_equipe(member):
    try:
        perms = int((member or {}).get("permissions") or 0)
    except (TypeError, ValueError):
        perms = 0
    if perms & 8:  # Administrador do Discord sempre aceito
        return True
    nomes = _nomes_cargos(member)
    return any(any(cargo in nome for cargo in CARGOS_EQUIPE)
               for nome in nomes)


def pode_usar(persona, user_id, member=None):
    """Paulo sempre. Dono: so Paulo/equipe admin. Equipe: equipe.
    Publico: informacao para todos."""
    if eh_paulo(user_id):
        return True
    nivel = PERSONAS[persona][2]
    if nivel == "publico":
        return True
    if nivel == "dono":
        # Lari/Guardia/Manutencao/Isac: cargo e Administrador de
        # outra pessoa nao autorizam. So o Paulo.
        return False
    return eh_equipe(member)


# ---------------- Status e respostas ----------------

def texto_status(status_provider=None):
    """Status rapido (sem rede) ou do provedor injetado pelo painel."""
    if status_provider is not None:
        try:
            dados = status_provider()
            if isinstance(dados, str) and dados.strip():
                return dados.strip()[:900]
            if isinstance(dados, dict) and dados:
                return "\n".join(f"• {k}: {v}" for k, v in
                                 list(dados.items())[:8])[:900]
        except Exception:
            pass
    pendentes = len(listar_pendentes())
    return ("• APK: 1.4.4 publicado (atualizacao obrigatoria); "
            "teste de entrada depende da cidade ligada.\n"
            "• Servidor Cidade 2 Brasilia: ultimo estado conhecido "
            "caiu ao ligar; conserto compilado aguardando subir no "
            "painel e testar. Cidade 1 e 3 em manutencao.\n"
            "• Site oficial e painel: no ar na ultima verificacao; "
            "site novo aguardando DNS.\n"
            f"• Propostas aguardando sua decisao: {pendentes}.")


def _texto_ajuda():
    lista = " · ".join(f"`/{n}`" for n in PERSONAS)
    return ("🤖 **SISTEMA DA IA — separado do bot**\n"
            f"Chame cada IA so pelo nome: {lista}\n"
            "So nome, sem ID. Informacao e status eu respondo na "
            "hora. Bug ou melhoria eu identifico, nomeio e apresento "
            "para o Paulo so `/aprovar APR-XXXX` ou "
            "`/recusar APR-XXXX`.\nCriador: Dggames")


def _responder_persona(persona, pedido, user_id, member,
                       status_provider=None):
    titulo, funcao, nivel, nativo = PERSONAS[persona]
    if not pode_usar(persona, user_id, member):
        return {"comando": persona, "comando_recusado": persona,
                "texto": (f"🔒 {titulo} SÓ OBEDECE AO PAULO"
                          + (" e a equipe." if nivel == "equipe"
                             else "."))}
    pedido_norm = _norm(pedido)
    if pedido and any(v in pedido_norm for v in _VERBOS_SENSIVEIS):
        if not eh_paulo(user_id):
            return {"comando": persona, "comando_recusado": persona,
                    "texto": ("🔒 Ordem sensivel so do Paulo. "
                              "Informacao e status eu respondo.")}
        codigo, texto = criar_proposta(
            persona, f"{titulo}: {str(pedido)[:400]}",
            tipo="ordem", nome=str(pedido)[:80])
        return {"comando": persona, "proposta": codigo, "texto": texto}
    linhas = [f"{titulo} presente"
              + (", Paulo. ✅" if eh_paulo(user_id) else ". ✅"),
              f"Funcao: {funcao}."]
    if pedido:
        linhas.append(f"Pedido recebido: {str(pedido)[:300]}")
    if persona in ("lari", "guardia", "manutencao", "isac") or any(
            p in pedido_norm for p in
            ("apk", "servidor", "cidade", "site", "status", "situacao")):
        linhas.append("**Situacao:**\n" + texto_status(status_provider))
    linhas.append(f"Dados ao vivo e botoes: `{nativo}`. Mudanca de "
                  "verdade so com proposta e `/aprovar` do Paulo.")
    return {"comando": persona, "texto": "\n".join(linhas)}


# ---------------- Roteador por texto (nome, sem barra tambem) ------

def tratar_texto(texto_bruto, autor_id, member=None,
                 status_provider=None):
    """Comando por mensagem. None se nao for comando da IA."""
    bruto = str(texto_bruto or "").strip()
    texto = _norm(bruto)
    m = re.match(r"^/?([a-z][a-z0-9-]*)\b[,:]?\s*(.*)$", texto, re.S)
    if not m:
        return None
    nome, resto = m.group(1), (m.group(2) or "").strip()
    # Pedido original (com acentos) depois do nome chamado.
    pedido = re.sub(r"^/?\S+[,:]?\s*", "", bruto, count=1).strip()
    if nome in ("ajuda", "comandos", "ias", "sistema-ia"):
        return {"comando": "ajuda", "texto": _texto_ajuda()}
    if nome in ("interligacao", "discords", "midias"):
        from . import interligacao
        return {"comando": "interligacao",
                "texto": interligacao.estado_interligacao()}
    if nome in ("aprovar", "recusar"):
        codigo = resto.upper().split()[0] if resto else ""
        r = decidir(codigo, nome == "aprovar", autor_id)
        r["comando"] = nome
        return r
    persona = _nome_canonico(nome)
    if persona is None:
        return None
    return _responder_persona(persona, pedido, autor_id, member,
                              status_provider)


# ---------------- Roteador de interacoes slash --------------------

def _opcoes(interacao):
    out = {}
    for opt in (interacao.get("data") or {}).get("options", []) or []:
        if "value" in opt:
            out[opt["name"]] = opt["value"]
        for sub in opt.get("options", []) or []:
            out[sub["name"]] = sub.get("value")
    return out


def _resposta(texto):
    return {"type": 4, "data": {"content": str(texto)[:2000],
                                 "flags": 64}}


def tratar_interacao(interacao, status_provider=None):
    """Slash da IA. None = nao e da IA, cair para o bot antigo."""
    if interacao.get("type") != 2:
        return None
    nome = _norm((interacao.get("data") or {}).get("name", ""))
    if nome not in COMANDOS_SLASH:
        return None
    member = interacao.get("member") or {}
    user = member.get("user") or interacao.get("user") or {}
    opts = _opcoes(interacao)
    if nome in ("sistema-ia", "ias"):
        return _resposta(_texto_ajuda())
    if nome in ("aprovar", "recusar"):
        codigo = str(opts.get("codigo") or opts.get("ordem") or "")
        r = decidir(codigo, nome == "aprovar", user.get("id"))
        return _resposta(r["texto"])
    persona = _nome_canonico(nome)
    if persona is None:
        return _resposta(_texto_ajuda())
    pedido = str(opts.get("ordem") or opts.get("pedido") or
                 opts.get("texto") or "").strip()
    r = _responder_persona(persona, pedido, user.get("id"), member,
                           status_provider)
    return _resposta(r["texto"])


def comandos_slash():
    """Definicoes para registrar na aplicacao separada da IA.

    Sem default_member_permissions: nenhuma trava esconde o comando
    do Paulo; a permissao e conferida aqui dentro, por nome de
    cargo e Administrador.
    """
    comandos = []
    for nome, (titulo, funcao, _nivel, _nativo) in PERSONAS.items():
        comandos.append({
            "name": nome, "type": 1, "dm_permission": False,
            "description": f"{titulo}: {funcao}"[:100],
            "options": [{"name": "ordem", "type": 3, "required": False,
                         "description": "Pedido so pelo nome, sem ID"}]})
    for nome in ("aprovar", "recusar"):
        comandos.append({
            "name": nome, "type": 1, "dm_permission": False,
            "description": f"{nome.capitalize()} proposta APR da IA",
            "options": [{"name": "codigo", "type": 3, "required": True,
                         "description": "Codigo APR-XXXX"}]})
    comandos.append({
        "name": "sistema-ia", "type": 1, "dm_permission": False,
        "description": "Lista as IAs do sistema separado do bot"})
    return comandos


# Permissoes do convite da aplicacao separada (OAuth2 > URL
# Generator: scopes bot + applications.commands).
PERMISSOES_CONVITE = (
    "Ver canal", "Enviar mensagens", "Ler historico de mensagens",
    "Usar comandos de barra", "Gerenciar mensagens",
    "Gerenciar cargos", "Gerenciar canais", "Expulsar membros",
    "Banir membros", "Silenciar membros (timeout)",
    "Conectar e falar em voz", "Administrador (recomendado pelo "
    "Paulo para as IAs)")
