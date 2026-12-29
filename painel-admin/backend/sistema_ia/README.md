# Sistema da IA — separado do bot

Criado em 2026-12-29 por ordem do Paulo: "Cria o sistema da ia
separado do bot assim fica melhor".

## O que ja esta separado

- Pacote proprio `backend/sistema_ia/`, independente de
  `discord_painel.py` (bot) e de `ia_discord.py` (moderacao).
- Roteador proprio: cada IA pelo nome (`/lari`, `/guardia`,
  `/manutencao`, `/moderadora`, `/cadastro`, `/organizacao`,
  `/atendimento`, `/loja`, `/cartorio`, `/news`, `/streamers`,
  `/musica`, `/bateponto`, `/cidade`, `/isac`), so nome, sem ID.
- Banco proprio de propostas `sistema-ia.db`: bug/melhoria
  identificado e nomeado pela IA vira `APR-XXXX`; Paulo so
  `/aprovar APR-XXXX` ou `/recusar APR-XXXX`. Nada sobe sozinho.
- Permissao propria: Paulo sempre respondido; Lari, Guardia,
  Manutencao e Isac so obedecem ao Paulo; equipe por nome de cargo
  (Fundador, Administrador, Moderador, Staff, Helper) e permissao
  Administrador do Discord aceita nas IAs de equipe.
- O endpoint `/discord/interactions` chama este sistema primeiro;
  comando que nao e da IA cai para o bot antigo (fallback), sem
  quebrar loja, tickets, cadastro, jornal, musica e bate-ponto.

## Bot de verdade separado (passo do Paulo)

Bot nao cria aplicacao no Discord. Para a IA virar um bot separado
de verdade, o Paulo cria a aplicacao uma vez:

1. Abrir discord.com/developers/applications e entrar com a conta
   dona do servidor.
2. **New Application** → nome: `Bless Brasil IA` → criar.
3. Menu **Bot** → **Add Bot** → confirmar. Nome do bot:
   `Bless Brasil IA`.
4. Ainda em **Bot**, em **Privileged Gateway Intents**, ligar
   **Message Content Intent** (Intenção de conteúdo de mensagem),
   **Server Members Intent** e salvar.
5. **Reset Token** → copiar o token e colar direto no Render, no
   servico `bless-brasil-painel-admin`, em Environment, variavel
   nova `DISCORD_IA_BOT_TOKEN`. Nunca colar token no chat/Discord.
6. Em **General Information**, copiar a **Public Key** e colar no
   Render em `DISCORD_IA_PUBLIC_KEY`; copiar o **Application ID**
   para `DISCORD_IA_APP_ID`.
7. **OAuth2 → URL Generator**: marcar scopes `bot` e
   `applications.commands`; permissoes: Administrador (como o
   Paulo mandou para as IAs) ou, no minimo, Ver canal, Enviar
   mensagens, Ler historico, Usar comandos de barra, Gerenciar
   mensagens, Gerenciar cargos, Gerenciar canais, Expulsar,
   Banir, Silenciar membros, Conectar e falar em voz.
8. Abrir o link gerado, escolher o servidor Bless Brasil Roleplay
   e autorizar.
9. No servidor: Configurações → Cargos → cargo do novo bot
   `Bless Brasil IA` → ligar **Administrador** e arrastar o cargo
   para perto do topo, abaixo so do Fundador.
10. Avisar aqui: o sistema registra os comandos slash da IA
    (`sistema_ia.comandos_slash()`) na aplicacao nova e aponta o
    endpoint de interacoes dela para o painel. Ate la, o sistema
    separado ja responde pelo bot atual.

Criador: Dggames
