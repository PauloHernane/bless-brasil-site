# Conta única Bless Brasil — site ↔ APK ↔ fórum

Uma conta estilo fórum: criada no site (`conta.html`), vale para o
fórum (`forum.html`), para as coisas do site e para o APK, nos
servidores **Brasília** e **RJ**. Senha mínima de 6 caracteres.

## Fluxos do jogador

### Conexão direta do APK (principal, sem digitar código)

1. No APK, tocar **CONECTAR CONTA DO SITE** escolhendo o servidor.
2. O APK chama `POST /conta/apk/conexao/iniciar`, recebe
   `device_code` (segredo, fica no APK), `codigo_usuario` e
   `url_conexao` (`conta.html#conectar=XXXX-XXXX`) e abre essa URL.
3. Na página da conta: se já estiver logado, aparece o cartão
   **“Conectar este APK?”** com nick/servidor e botões
   **Conectar/Negar** (1 toque). Se estiver deslogado, após
   login/cadastro a confirmação aparece automaticamente.
4. O APK consulta `POST /conta/apk/conexao/status` a cada
   `intervalo_seg` (3s). Aprovado, recebe o token do APK **uma única
   vez** (status seguinte: `entregue`, sem token). Negado/expirado
   (validade de 10 min) volta status claro, sem token.
5. Se a conta não tiver nick no servidor pedido, a aprovação falha
   com erro claro pedindo para vincular o nick primeiro.

### Login do site automático vindo do APK

1. Logado no APK, o jogador toca para abrir o site/minha conta.
2. O APK chama `POST /conta/apk/site-login` (Bearer) e abre a
   `url_login` (`conta.html#entrar=TOKEN`, uso único, 5 min).
3. `conta.html` troca o token em `POST /conta/site/entrar-token`,
   limpa o fragmento da URL e já mostra logado. Token inválido/usado
   mostra erro claro sem travar o login normal.

### Pareamento manual (reserva)

Na conta, **Gerar código para o APK** gera código `XXXX-XXXX`
(10 min, uso único) para digitar no APK, como antes.

### Fórum

`forum.html` é o app do fórum sobre a mesma conta: visitante lê as
categorias/tópicos públicos; jogador cria tópico, responde, edita e
apaga os próprios; moderador+ fixa/tranca/apaga qualquer um e cria
em **Novidades**. Categorias: 👋 Apresentação, 👥 Recrutamento,
💡 Sugestões, ❓ Dúvidas, 📰 Novidades (só equipe cria) e
🚨 Denúncias (**privada**: só autor e moderador+ veem). Perfil do
fórum (bio, assinatura, organização, Discord, cor do avatar) é
editável em `conta.html`; perfil público nunca mostra email.
Papéis: `jogador`, `moderador`, `administrador`, `fundador` — troca
somente pela staff (`POST /staff/conta/papel`, mesmo token de
`/staff/conta/recuperacao/codigo`).

A mesma conta pode vincular um nick no servidor **Brasília** (SA-MP) e
outro no servidor **RJ** (jogo próprio/Render). O perfil mostra, por
servidor, diamantes, processos em que o nick é acusado e tickets
abertos pelo nick, além de `conta.papel` e `forum:{bio, assinatura,
organizacao, discord, cor_avatar, topicos, respostas, permissoes}`.

## Banco de dados

SQLite `contas-jogador.db` no estado do painel
(`CONTAS_JOGADOR_DB_PATH` sobrescreve o caminho):

- `contas_jogador` — conta, email, hash PBKDF2 da senha, `papel` e
  perfil do fórum (bio/assinatura/organizacao/discord_nick/cor_avatar);
- `conta_servidores` — nick por servidor (Brasília/RJ);
- `conta_sessoes` — sessões web/APK, só hash do token;
- `conta_codigos_apk` — pareamento manual, só hash, 10 min, uso único;
- `conta_conexoes_apk` — device flow, só hashes de `device_code` e
  `codigo_usuario`, status aguardando/aprovado/entregue/negado/expirado;
- `conta_tokens_site` — login automático do site, só hash, 5 min,
  uso único;
- `forum_topicos` / `forum_respostas` — fórum, soft delete
  (`apagado_em`), fixado/trancado;
- `conta_codigos_recuperacao` — recuperação/reset staff, só hash;
- `conta_recuperacao_pedidos` e `conta_tentativas` — pedidos e
  rate limit (IP somente como hash).

### Limite importante: Render free

O disco do Render free é **efêmero**: deploy/restart pode apagar o
SQLite, como já acontece com diamantes/processos/tickets. Eventos de
conta (criação, vínculo, APK conectado/desconectado, recuperação,
troca de papel) são registrados no canal de logs/staff do Discord
**sem email, senha, código ou token**, como rastro durável — mas o
Discord não substitui um banco de contas. Para contas permanentes, o
próximo passo é disco persistente no Render ou banco externo; aí
basta apontar `CONTAS_JOGADOR_DB_PATH` para o volume persistente.
A página da conta avisa isso ao jogador.

## Segurança

- Senha: PBKDF2-HMAC-SHA256, 310 mil iterações, salt aleatório,
  mínimo de 6 caracteres. Nunca em texto puro, nunca vai para o APK.
- Site: cookie `conta_sessao` HttpOnly + Secure + SameSite=None
  `Path=/conta` (site no GitHub Pages, API no Render), CSRF
  obrigatório em todo POST autenticado, CORS somente para a origem
  oficial e localhost de teste.
- Conexão direta/site-login: segredos só como hash no banco; token
  do APK nasce na entrega e é devolvido uma vez; token de login do
  site é de uso único (5 min); fragmentos `#conectar=`/`#entrar=` são
  limpos da URL ao abrir a página.
- APK: token Bearer de 30 dias, rotativo na renovação, revogável ao
  desconectar, trocar a senha ou recuperar a conta.
- Fórum: texto do usuário sempre escapado nas páginas (sem HTML do
  usuário), limites título 5–120 / texto 1–5000, rate limit de
  postagem, tópico trancado só aceita resposta de moderador+.
- Rate limit em cadastro, login, pareamento, conexão direta,
  site-login, postagem e recuperação.
- Perfil não expõe email completo (mascarado), senha, token, IP nem
  dados de outros jogadores; perfil público do fórum nunca tem email.

## Rotas

Site (cookie + CSRF nas ações):

- `POST /conta/cadastro` · `POST /conta/login`
- `GET /conta/sessao` · `GET /conta/perfil`
- `POST /conta/logout`
- `POST /conta/perfil/servidor`
- `POST /conta/perfil/forum` — `{bio, assinatura, organizacao, discord, cor}`
- `POST /conta/senha`
- `POST /conta/apk/codigo` — pareamento manual (reserva)
- `POST /conta/apk/conexao/consultar` — dados do cartão “Conectar este APK?”
- `POST /conta/apk/conexao/aprovar` · `POST /conta/apk/conexao/negar`
  — `{codigo_usuario}`
- `POST /conta/site/entrar-token` — `{token}` do login automático
- `POST /conta/recuperacao/codigos`

Fórum (GET com auth opcional; POST web + CSRF):

- `GET /conta/forum/categorias`
- `GET /conta/forum/topicos?categoria=slug`
- `GET /conta/forum/topico?id=`
- `GET /conta/forum/perfil?nick=` — público, sem email
- `POST /conta/forum/topicos` — `{categoria, titulo, texto}`
- `POST /conta/forum/respostas` — `{topico_id, texto}`
- `POST /conta/forum/editar` — `{tipo, id, titulo?, texto}`
- `POST /conta/forum/apagar` — `{tipo, id}`
- `POST /conta/forum/moderar` — `{topico_id, acao: fixar|desfixar|trancar|destrancar}`

APK (Bearer, exceto parear/iniciar/status):

- `POST /conta/apk/conexao/iniciar` — `{servidor, dispositivo}` →
  `{device_code, codigo_usuario, url_conexao, expira_em, intervalo_seg}`
- `POST /conta/apk/conexao/status` — `{device_code}` →
  `aguardando` | `aprovado` (+`token`, `perfil`, `conta`, 1 vez) |
  `entregue` | `negado` | `expirado`
- `POST /conta/apk/site-login` — Bearer → `{url_login, expira_em}`
- `POST /conta/apk/parear` — código manual (reserva)
- `GET /conta/apk/sessao`
- `POST /conta/apk/renovar`
- `POST /conta/apk/desconectar`

Recuperação e staff:

- `POST /conta/recuperar/codigo` — email + código guardado + nova senha;
- `POST /conta/recuperar/solicitar` — resposta genérica, registra o
  pedido e avisa a staff no Discord sem dado sensível;
- `POST /staff/conta/recuperacao/codigo` — staff autenticada pelo
  token já existente (`IA_JUIZA_TOKEN`/`BLESS_IA_HUB_TOKEN`) gera um
  código de reset de 30 minutos para entregar ao dono confirmado fora
  de canal público;
- `POST /staff/conta/papel` — mesmo token staff, `{identificador, papel}`
  troca o papel do fórum da conta.

Health: `/health` expõe `forum_conta`, `conexao_direta_apk` e
`login_site_automatico`.

## Variáveis

- `CONTAS_JOGADOR_DB_PATH` — caminho do SQLite (opcional);
- `CONTAS_ALLOWED_ORIGINS` — origens CORS do site (opcional);
- `DISCORD_CONTAS_LOG_CHANNEL_ID` — canal do rastro durável
  (padrão: canal de logs/staff já usado);
- `CONTAS_DISCORD_LOG=0` — desliga o rastro no Discord (testes).
