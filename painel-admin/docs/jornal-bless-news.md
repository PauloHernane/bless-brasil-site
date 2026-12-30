# Jornal Bless News — matérias com aprovação

Sistema de jornal pedido pelo Paulo. Nada de matéria inventada e nada
publica sem aprovação.

## Regras

- **Só atualização real**: toda matéria exige `fonte_tipo` + `fonte_ref`
  verificável (commit, release/APK, servidor, site, painel, Discord,
  evento, ticket, processo, doação). Sem fonte, nem rascunho entra.
- **Sem duplicar**: mesma manchete + mesma fonte não vira matéria de novo.
- **Formato jornal**: manchete, subtítulo, foto (URL https) com legenda,
  texto e categoria (atualização, cidade, governo, polícia, economia,
  organizações, eventos, grau, comunidade, serviços).
- **Protocolo sequencial** `BBR-NEWS-0001`, `0002`... atribuído na
  aprovação, junto com o **número da notícia do dia** (Nº 1, 2...).
- **IA repórter** com persona/@ usando o **bot atual** (sem conta nova):
  rodízio entre Marina Duarte, Rafael Costa, Camila Rocha, Thiago
  Almeida, Juliana Prado e Felipe Santos, cada um com `@...BlessNews`
  e assinatura na matéria.
- **Aprovação obrigatória**: `aguardando_aprovacao → aprovada →
  publicada` (ou `recusada`). Publicar sem aprovar é recusado pelo
  sistema. Ao criar rascunho, a staff é avisada no canal de logs.

## Fluxo (painel, com token staff)

- `POST /staff/jornal/materia` — cria rascunho aguardando aprovação
  (`manchete, texto, categoria, fonte_tipo, fonte_ref, subtitulo,
  foto_url, legenda_foto, criado_por`)
- `POST /staff/jornal/pendentes` — lista aguardando aprovação
- `POST /staff/jornal/aprovar` — aprova (`id`, `aprovado_por`;
  `publicar: true` aprova e já publica no Discord)
- `POST /staff/jornal/publicar` — publica matéria aprovada
- `POST /staff/jornal/recusar` — recusa com motivo

## Onde sai

- **Discord**: canal Jornal News (`1587654161531539588`, trocável por
  `DISCORD_JORNAL_NEWS_CHANNEL_ID`), embed formato jornal com foto,
  categoria, protocolo, notícia do dia, fonte e assinatura do repórter.
- **Site**: seção Notícias com arquivo consultável (busca + categoria)
  lendo `GET /jornal/materias.json?q=&categoria=&data=`.
- **Arquivo**: `GET /jornal/materias.html` (busca) e
  `GET /jornal/materia/BBR-NEWS-0001` (matéria completa).
- **Painel**: rotas acima + flag `bless_news_materias` no `/health`.

Banco SQLite do painel (Render free é efêmero: o registro durável da
matéria publicada é a postagem no Discord com o protocolo).
