#!/usr/bin/env python3
"""Tablet Bless Brasil — agregador somente leitura p/ APK/jogo.

GET /apk/tablet?nick=X&servidor=brasilia devolve num JSON so:
guias, leis, empregos, organizacoes, noticias (Bless News/Bless News),
territorios, diamantes, banker (espelho) e processos do jogador.

Nada aqui inventa dado da cidade: guias sao instrucoes genericas de
como jogar; leis/empregos/orgs/noticias/processos vem das fontes que
o painel ja tem (ia_juiza, comandos_catalogo, ORGANIZACOES_LIDER,
bless_news/jornal) passadas por quem chama; territorios so aparecem
se o gamemode/staff alimentar a fonte (sem fonte = lista vazia com
aviso, nunca territorio falso).
"""

GUIAS = [
    {"id": "comecando", "titulo": "Comecando na cidade",
     "texto": "Crie seu personagem no cartorio, leia as leis do tablet "
              "e escolha um emprego inicial para juntar dinheiro."},
    {"id": "banker", "titulo": "Banker (banco do jogador)",
     "texto": "Deposito, saque, transferencia, extrato e emprestimo "
              "sao no NPC/caixa do banco dentro do jogo (/banco perto "
              "do caixa). O aplicativo so mostra saldo e extrato."},
    {"id": "diamantes", "titulo": "Diamantes",
     "texto": "Doacao confirmada credita diamantes na carteira do "
              "nick; a loja de diamantes fica no aplicativo e a "
              "entrega e dentro do jogo com o protocolo."},
    {"id": "ticket", "titulo": "Ticket de atendimento",
     "texto": "Denuncia, doacao, influenciador ou suporte: abra pelo "
              "botao de ticket no Discord ou no jogo e guarde o "
              "protocolo. Ao fechar, avalie o atendimento de 1 a 5."},
    {"id": "processo", "titulo": "Processos e justica",
     "texto": "Prova enviada gera numero de processo BBR-PROC; "
              "acompanhe pelo tablet/aplicativo e recorra no ticket "
              "com o numero."},
    {"id": "cartorio", "titulo": "Cartorio e documentos",
     "texto": "Documentos ficticios do personagem (CPF/RG/CNH/carteira/"
              "residencia/certidao) ficam no cartorio, com protocolo "
              "apresentado ao prefeito. Veja os seus no Bless Phone, "
              "em Minha conta e no Discord do cartorio."},
    {"id": "organizacoes", "titulo": "Organizacoes",
     "texto": "Policia, hospital, prefeitura, Bless News, empresas e "
              "faccoes recrutam pelo Discord; veja os requisitos "
              "antes de se candidatar."},
]


def montar(nick="", servidor="brasilia", banker=None, diamantes=None,
           noticias=None, organizacoes=None, empregos=None, leis=None,
           territorios=None, processos=None, cartorio=None):
    """Monta o payload do tablet a partir das fontes existentes."""
    return {
        "nick": nick or None,
        "servidor": servidor or "brasilia",
        "guias": GUIAS,
        "leis": leis or [],
        "empregos": empregos or [],
        "organizacoes": organizacoes or [],
        "noticias": noticias or [],
        "territorios": territorios or [],
        "territorios_aviso": (None if territorios else
                              "sem fonte do gamemode ainda; "
                              "territorio so aparece quando a cidade "
                              "alimentar este dado"),
        "diamantes": diamantes,
        "banker": banker,
        "processos": processos or [],
        "cartorio": cartorio or {"registrado": False, "documentos": []},
    }
