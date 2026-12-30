# Painel de Monitoração Geral + Administração

## Onde fica

- Site oficial: menu com **Minha conta**, **Monitoração** e
  **Administração** (visível também no celular, rolando o menu).
- Monitoração pública (sem senha, só leitura):
  `https://paulohernane.github.io/bless-brasil-site/painel.html`
- Administração (com login):
  `https://bless-brasil-painel-admin.onrender.com/`
  (atalhos `/admin` e `/monitor` abrem o mesmo painel)
- Conta do jogador: `.../conta.html`

## Primeiro acesso do Paulo (criar login e senha)

1. Abra o painel de administração.
2. Como ainda não existe administrador, aparece a tela
   **“Criar meu acesso de administração”**.
3. O código de instalação é postado automaticamente no canal privado
   **🔐 acessos-do-paulo** do Discord principal (só Paulo e o bot veem),
   válido por 24 horas e de uso único. Alternativa: definir
   `ADMIN_SETUP_CODIGO` nas variáveis do Render (nunca no chat/git).
4. Escolha nome, login e senha (mínimo de 6 caracteres), digite o
   código e toque em **CRIAR MEU ACESSO**. Você entra como **fundador**
   e o código deixa de valer.
5. Nunca mande senha ou código no chat/Discord público.

O login antigo por variável de ambiente (`PAINEL_USUARIO` /
`PAINEL_SENHA_HASH`) continua aceito como reserva de fundador.

## Papéis e permissões

| Papel | Pode |
|---|---|
| Fundador | tudo: gerenciar administradores, reiniciar, pagar comissão |
| Administrador | monitorar, ações da cidade, punições, economia, recrutamento, auditoria, aprovar IA |
| Moderador | monitorar, ações leves da cidade, recrutamento, aprovar IA |
| Observador | só monitorar |

Ações perigosas pedem confirmação, ficam na auditoria e são conferidas
no servidor — esconder botão não é a trava, a permissão é.

Na aba **Administração** (só fundador): criar administrador com senha
temporária, trocar papel, ativar/desativar, resetar senha, revogar
sessões, ver sessões ativas e auditoria, e trocar a própria senha.
O único fundador ativo não pode ser rebaixado/desativado.

Sessões: cookie HttpOnly/Secure/SameSite=Strict, 8 horas
(`ADMIN_SESSAO_HORAS`), token guardado só como hash, CSRF por sessão e
limite de tentativas de login.

## O que a monitoração mostra

- Servidores **Brasília** (SA-MP/open.mp: online, jogadores, recursos)
  e **RJ** (jogo próprio/Render: configuração publicada e status;
  enquanto não hospedar, mostra “ainda não ligado”, sem inventar).
- Jogadores online, cidade (SQLite, eventos, achados da IA).
- APK: versão oficial do `update.json`, cache/dados e erros recentes.
- Discord: membros/online aproximado dos 3 servidores, tickets
  (abertos, parados +24h, recentes) e Patroa (ligada/desligada).
- Sites e serviços: site, conta, monitoração, fórum, `update.json`,
  config do RJ, painel Render e jornal, com tempo de resposta.
- Doações (confirmadas/pendentes/meta), diamantes (saldo/pedidos),
  processos e contas site ↔ APK (Brasília/RJ, APKs conectados).
- Alertas por nível e ações seguras com aprovação (anúncio, respawn,
  aprovar correção da IA, reiniciar só fundador).

Fonte sem confirmação aparece como “—”/indisponível, nunca número
inventado. Nenhuma senha, token, email ou CPF é exibido.

## Limite conhecido (Render free)

O disco do Render free é efêmero: contas de administração, contas de
jogador, doações e diamantes podem apagar em deploy/restart. Se a
conta de fundador apagar, o primeiro acesso volta a ser pedido — mas
só com código novo no canal privado ou `ADMIN_SETUP_CODIGO`, então
ninguém toma o painel. Para lançamento oficial, disco/banco
persistente precisa de aprovação do Paulo antes de contratar.
