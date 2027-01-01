#!/usr/bin/env python3
"""REGRA PERMANENTE DO PAULO — vale para TODOS os sistemas e IAs.

Determinado por Paulo em 2027-01-01 (WhatsApp, áudio e escrito):
em todos os sistemas, antes de instalar, publicar ou alterar
qualquer coisa nos assuntos dele, a IA deve perguntar se ele
aprova, com botão funcionando. Antes do botão: relato da
situação e ideia de melhoria, em português claro, com o impacto
de aprovar e de não aprovar. Nada executa sem o clique dele.

As IAs respondem mesmo se ele usar áudio ou escrito: áudio do
Discord/WhatsApp é transcrito, a resposta vem em português
claro e curta, fácil de entender sem ler muito.

Vale para: Tila, Lari, Guardiã, manutenção dos APKs, IA dos
players, aprovações por cargo, painel, site, servidor do jogo
e Discord. Este módulo é a fonte única do texto da regra e do
formato do relato; os outros sistemas importam daqui.
"""
import os
import re

OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
CANAL_BUGS = os.environ.get("APROVACOES_CANAL_ID",
                            "1587450720288903290")

SISTEMAS = (
    "Tila", "Lari", "Guardiã", "manutenção dos APKs",
    "IA dos players", "aprovações por cargo", "painel",
    "site", "servidor do jogo", "Discord",
)

REGRA_PERMANENTE = (
    "📜 **REGRA PERMANENTE DO PAULO — todos os sistemas e IAs**\n"
    "Antes de instalar, publicar ou alterar qualquer coisa nos "
    "assuntos do Paulo, a IA pergunta se ele aprova, com botão "
    "funcionando: **✅ Aprovar / ❌ Não aprovar**, um clique, "
    "sem formulário, sem código e sem digitar CONFIRMAR.\n"
    "Antes do botão, sempre em português claro:\n"
    "📍 **Relato da situação** — como está hoje, com prova.\n"
    "💡 **Ideia de melhoria** — o que a IA propõe fazer.\n"
    "✅ **Se aprovar** — o que acontece.\n"
    "❌ **Se não aprovar** — o que acontece (nada muda).\n"
    "Nada executa sem o clique do Paulo nos assuntos dele. "
    "Publicação, pagamento, exclusão e cargo alto/líder são "
    "sempre decisão dele.\n"
    "🎙️ **Áudio ou escrito, tanto faz:** as IAs transcrevem o "
    "áudio do Paulo (Discord/WhatsApp) e respondem em português "
    "claro e curto, fácil de entender sem ler muito. Se ele "
    "mandar áudio, a resposta vem resumida e direta."
)

# Palavras que indicam ação que exige aprovação prévia do Paulo.
_ACAO_SENSIVEL = re.compile(
    r"\b(instalar|publicar|alterar|atualizar|deploy|reiniciar|"
    r"excluir|apagar|pagar|comprar|vender|setar|promover|"
    r"rebaixar|banir|desbanir|liberar|ativar|desativar)\b",
    re.IGNORECASE)

_EXT_AUDIO = (".ogg", ".mp3", ".wav", ".m4a", ".opus", ".webm")


def exige_aprovacao(texto):
    """True se o texto propõe instalar/publicar/alterar algo."""
    return bool(_ACAO_SENSIVEL.search(str(texto or "")))


def relato_padrao(situacao, ideia, impacto_aprovar,
                  impacto_nao_aprovar):
    """Relato em português no formato que o Paulo pediu."""
    return (
        f"📍 **Situação:** {situacao}\n"
        f"💡 **Ideia de melhoria:** {ideia}\n"
        f"✅ **Se aprovar:** {impacto_aprovar}\n"
        f"❌ **Se não aprovar:** {impacto_nao_aprovar}\n"
        "É só tocar em **Aprovar** ou **Não aprovar**.")


def pedir_aprovacao_paulo(titulo, situacao, ideia,
                          impacto_aprovar, impacto_nao_aprovar,
                          tipo="regra_paulo", canal_id=None,
                          solicitante_nome="IA Bless Brasil",
                          rest=None):
    """Cria e publica o assunto com botões, marcando o Paulo.

    Nada executa aqui: só cria o assunto explicado. A execução
    só acontece depois do clique dele, pelo efeito registrado
    do tipo (aprovacoes.registrar_efeito) ou manual.
    """
    import aprovacoes
    assunto = aprovacoes.criar_assunto(
        tipo=tipo,
        titulo=titulo,
        canal_id=str(canal_id or CANAL_BUGS),
        descricao=(f"{situacao} Ideia de melhoria: {ideia}"),
        contexto=situacao,
        impacto_aprovar=impacto_aprovar,
        impacto_reprovar=impacto_nao_aprovar,
        solicitante_nome=solicitante_nome,
        cargos_decisores=[],
        cargos_nomes="somente o Paulo (fundador)",
        ideia_melhoria=ideia)
    return aprovacoes.publicar(assunto["codigo"], rest=rest)


def garantir_assunto_regra(rest=None):
    """Assunto de teste da regra permanente, uma única vez.

    Marca o Paulo no canal privado com relato, ideia de
    melhoria, impactos e botões. Sem efeito real: aprovar só
    registra que a regra ficou valendo; não aprovar registra
    que ele quer ajustar a regra. Idempotente entre deploys.
    """
    if os.environ.get("APROVACOES_PILOTO", "1") == "0":
        return None, False
    import aprovacoes
    with aprovacoes._con() as con:
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE "
            "tipo='regra_permanente_teste' ORDER BY criado_em "
            "LIMIT 1").fetchone()
    if row:
        assunto = aprovacoes._publico(row)
        if assunto["status"] == "pendente" and \
                not assunto["mensagem_id"]:
            return aprovacoes.publicar(assunto["codigo"],
                                       rest=rest), False
        if assunto["status"] == "pendente" and \
                assunto["mensagem_id"]:
            try:
                (rest or aprovacoes._rest_padrao)(
                    "PATCH",
                    f"/channels/{assunto['canal_id']}/messages/"
                    f"{assunto['mensagem_id']}",
                    aprovacoes.payload_mensagem(assunto))
            except Exception:
                pass
        return assunto, False
    assunto = pedir_aprovacao_paulo(
        titulo="Regra permanente: aprovar antes, com relato e ideia",
        situacao=(
            "Hoje cada IA/sistema pede aprovação de um jeito. "
            "Você determinou uma regra única para todos: Tila, "
            "Lari, Guardiã, manutenção dos APKs, IA dos players, "
            "aprovações, painel, site, servidor e Discord."),
        ideia=(
            "Antes de instalar, publicar ou alterar, a IA manda "
            "relato da situação e ideia de melhoria em português, "
            "com impacto de aprovar e de não aprovar, e botões "
            "Aprovar/Não aprovar funcionando. Áudio ou escrito, "
            "a IA transcreve e responde curto e claro."),
        impacto_aprovar=(
            "A regra passa a valer em todos os sistemas. Nada "
            "instala, publica ou altera nos seus assuntos sem o "
            "seu clique em Aprovar."),
        impacto_nao_aprovar=(
            "Nada muda agora. A regra não entra e você me diz o "
            "que ajustar no formato."),
        tipo="regra_permanente_teste",
        solicitante_nome="Muse — regra do Paulo",
        rest=rest)
    return assunto, True


# ---------------- Áudio ou escrito, tanto faz ----------------

def anexo_audio(mensagem):
    """Primeiro anexo de áudio da mensagem do Discord, ou None."""
    for anexo in (mensagem or {}).get("attachments") or []:
        nome = str(anexo.get("filename") or "").lower()
        tipo = str(anexo.get("content_type") or "").lower()
        if tipo.startswith("audio/") or nome.endswith(_EXT_AUDIO):
            return anexo
    return None


def texto_da_mensagem(mensagem, transcrever=None):
    """Texto da mensagem; se for áudio, transcreve.

    Retorna (texto, veio_de_audio). Sem transcrição disponível,
    devolve o texto que o aparelho/Discord já entregou (se
    houver) e marca veio_de_audio para a IA responder curto.
    """
    mensagem = mensagem or {}
    texto = str(mensagem.get("content") or "").strip()
    anexo = anexo_audio(mensagem)
    if not anexo:
        return texto, False
    if not texto:
        transcrever = transcrever or _transcrever_padrao
        try:
            texto = (transcrever(anexo.get("url") or "") or "").strip()
        except Exception:
            texto = ""
    return texto, True


def _transcrever_padrao(url):
    import lari
    return lari.transcrever_audio(url)


def resposta_curta(texto, limite=600):
    """Resposta curta e clara para quem mandou áudio.

    Corta em frase completa perto do limite, sem cortar no
    meio da palavra, para o Paulo entender sem ler muito.
    """
    texto = re.sub(r"\s+", " ", str(texto or "")).strip()
    if len(texto) <= limite:
        return texto
    corte = texto[:limite]
    for sep in (". ", "! ", "? ", "; "):
        pos = corte.rfind(sep)
        if pos > limite * 0.5:
            return corte[:pos + 1].strip()
    return corte.rsplit(" ", 1)[0].strip() + "…"
