#!/usr/bin/env python3
"""Administrador entra com o mesmo login do site/jogo (vinculado).

Antes existiam dois logins separados: a conta unica do site/jogo/APK
(contas_jogador, nick Nome_Sobrenome) e a conta de administracao do
painel (admin_contas). Quem ja era administrador no site/jogo nao
entrava no painel com o mesmo nick e senha.

Agora o painel aceita tambem a conta unica: se o papel da conta for
moderador, administrador ou fundador, a mesma senha abre o painel com
as permissoes daquele papel e a sessao carrega o nick do jogo e os
servidores vinculados. Jogador comum continua barrado (403) e senha
errada continua 401 generico, sem revelar se a conta existe.

A senha nunca e guardada nem registrada; quem confere e o
contas_jogador.login (hash PBKDF2 + limite de tentativas). A sessao
web criada por esse login e devolvida para o painel gravar tambem o
cookie da Minha conta: entrar no painel ja deixa o site logado.
"""
import admin_contas
import contas_jogador

PAPEIS_ADMIN = ("moderador", "administrador", "fundador")


class ErroVinculo(Exception):
    def __init__(self, mensagem, status=401):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


def autenticar(usuario, senha, ip=""):
    """Login unico site/jogo -> sessao de administracao do painel.

    Devolve dict com usuario/nome/papel/permissoes/nick/conta_id/
    servidores e _conta_token (cookie da Minha conta). Levanta
    ErroVinculo 401 (senha/conta) ou 403 (jogador comum).
    """
    usuario = str(usuario or "").strip()
    if not usuario or not senha:
        raise ErroVinculo("login ou senha incorretos", 401)
    try:
        # Sem backup sincrono aqui: o painel faz um unico backup
        # sincrono depois de criar tambem a sessao do painel, cobrindo
        # as duas sessoes de uma vez.
        resultado = contas_jogador.login(usuario, senha, ip,
                                         backup_sincrono=False)
    except contas_jogador.ErroConta as exc:
        # Nao vaza se a conta existe/esta bloqueada para quem so
        # tentou entrar no painel: resposta generica.
        raise ErroVinculo("login ou senha incorretos",
                          429 if exc.status == 429 else 401)
    conta = (resultado.get("perfil") or {}).get("conta") or {}
    papel = str(conta.get("papel") or "jogador").strip().lower()
    token_conta = resultado.get("_sessao_token") or ""
    if papel not in PAPEIS_ADMIN:
        # Jogador comum nao entra no painel; encerra a sessao web
        # criada so para esta conferencia.
        if token_conta:
            try:
                # Token interno, nunca entregue ao navegador: nao
                # precisa de backup sincrono da revogacao.
                contas_jogador.logout(token_conta, backup_sincrono=False)
            except Exception:
                pass
        raise ErroVinculo(
            "esta conta e de jogador; o painel e so para a "
            "administracao", 403)
    perfis = (resultado.get("perfil") or {}).get("perfis") or []
    servidores = sorted({str(p.get("servidor") or "")
                         for p in perfis if p.get("servidor")})
    if conta.get("servidor_principal"):
        servidores = sorted(set(servidores)
                            | {str(conta["servidor_principal"])})
    return {
        "usuario": conta.get("nick") or usuario,
        "nome": conta.get("nick") or usuario,
        "papel": papel,
        "permissoes": admin_contas.permissoes_do_papel(papel),
        "nick": conta.get("nick") or usuario,
        "conta_id": conta.get("id"),
        "servidores": servidores,
        "vinculado_site_jogo": True,
        "senha_temporaria": bool(resultado.get("senha_temporaria")),
        "_conta_token": token_conta,
        "_conta_csrf": resultado.get("csrf"),
    }
