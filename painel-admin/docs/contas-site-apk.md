# Conta única Bless Brasil — site ↔ APK

## Fluxo do jogador

1. No site oficial, abrir **Minha conta** (`conta.html`) e criar a conta
   com nick, email, senha e servidor principal (**Brasília** ou **RJ**).
2. Guardar os 6 códigos de recuperação mostrados uma única vez.
3. Na conta, escolher o servidor e tocar **Gerar código para o APK**.
4. No APK Bless Brasil RPG, tocar **CONECTAR CONTA DO SITE** e digitar
   o código `XXXX-XXXX` (válido por 10 minutos, uso único).
5. O APK guarda somente um token próprio no arquivo de sessão
   criptografado do aparelho. A senha nunca vai para o APK.
6. Nas próximas aberturas, o APK valida/renova o token em segundo
   plano. Sem internet, o modo offline continua funcionando.

A mesma conta pode vincular um nick no servidor **Brasília** (SA-MP) e
outro no servidor **RJ** (jogo próprio/Render). O perfil mostra, por
servidor, diamantes, processos em que o nick é acusado e tickets
abertos pelo nick.

## Banco de dados

SQLite `contas-jogador.db` no estado do painel
(`CONTAS_JOGADOR_DB_PATH` sobrescreve o caminho):

- `contas_jogador` — conta, email, hash PBKDF2 da senha;
- `conta_servidores` — nick por servidor (Brasília/RJ);
- `conta_sessoes` — sessões web/APK, só hash do token;
- `conta_codigos_apk` — pareamento, só hash, 10 min, uso único;
- `conta_codigos_recuperacao` — recuperação/reset staff, só hash;
- `conta_recuperacao_pedidos` e `conta_tentativas` — pedidos e
  rate limit (IP somente como hash).

### Limite importante: Render free

O disco do Render free é **efêmero**: deploy/restart pode apagar o
SQLite, como já acontece com diamantes/processos/tickets. Eventos de
conta (criação, vínculo, APK conectado/desconectado, recuperação) são
registrados no canal de logs/staff do Discord **sem email, senha,
código ou token**, como rastro durável — mas o Discord não substitui
um banco de contas. Para contas permanentes, o próximo passo é disco
persistente no Render ou banco externo; aí basta apontar
`CONTAS_JOGADOR_DB_PATH` para o volume persistente.

## Segurança

- Senha: PBKDF2-HMAC-SHA256, 310 mil iterações, salt aleatório,
  mínimo de 10 caracteres. Nunca em texto puro.
- Site: cookie `conta_sessao` HttpOnly + Secure + SameSite=None
  (o site fica no GitHub Pages e a API no Render), CSRF obrigatório
  nas ações, CORS somente para a origem oficial e localhost de teste.
- APK: token Bearer de 30 dias, rotativo na renovação, revogável ao
  desconectar, trocar a senha ou recuperar a conta.
- Rate limit em cadastro, login, pareamento e recuperação.
- Perfil não expõe email completo (mascarado), senha, token, IP nem
  dados de outros jogadores.

## Rotas

Site (cookie + CSRF nas ações):

- `POST /conta/cadastro`
- `POST /conta/login`
- `GET /conta/sessao`
- `GET /conta/perfil`
- `POST /conta/logout`
- `POST /conta/perfil/servidor`
- `POST /conta/senha`
- `POST /conta/apk/codigo`
- `POST /conta/recuperacao/codigos`

APK (Bearer, exceto parear):

- `POST /conta/apk/parear`
- `GET /conta/apk/sessao`
- `POST /conta/apk/renovar`
- `POST /conta/apk/desconectar`

Recuperação:

- `POST /conta/recuperar/codigo` — email + código guardado + nova senha;
- `POST /conta/recuperar/solicitar` — resposta genérica, registra o
  pedido e avisa a staff no Discord sem dado sensível;
- `POST /staff/conta/recuperacao/codigo` — staff autenticada pelo
  token já existente (`IA_JUIZA_TOKEN`/`BLESS_IA_HUB_TOKEN`) gera um
  código de reset de 30 minutos para entregar ao dono confirmado fora
  de canal público.

## Variáveis

- `CONTAS_JOGADOR_DB_PATH` — caminho do SQLite (opcional);
- `CONTAS_ALLOWED_ORIGINS` — origens CORS do site (opcional);
- `DISCORD_CONTAS_LOG_CHANNEL_ID` — canal do rastro durável
  (padrão: canal de logs/staff já usado);
- `CONTAS_DISCORD_LOG=0` — desliga o rastro no Discord (testes).
