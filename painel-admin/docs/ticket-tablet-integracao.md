# Ticket + tablet — auditoria e integracao (sem duplicar)

## Ticket: o que ja existe

- `discord_painel.py`: `TIPOS_TICKET = denuncia/bug/geral`, botoes
  `ticket:<tipo>`, modal nick+descricao, tabela `tickets_players`
  com protocolo numerico unico + codigo `TKT-XXXXXXXX`
  (`protocolo_texto`), canal privado, claim (`ticket_claim:`),
  fechar/arquivar (`ticket_close:`), perguntas/respostas, log p/
  superiores e sincronizacao com o jogo (`origem_id` idempotente).
- `ia_discord.py`: botoes legados `bbr_ticket`, `bbr_denuncia`,
  `bbr_suporte`, `bbr_duvida` (+ recrutamento) criam canal direto
  com protocolo `BBR-TKT-XXXXXX` **fora** da tabela — sem claim,
  sem fechar, sem historico unificado. E esse o furo a fechar, sem
  quebrar os botoes ja publicados nos Discords.

## Completar (mudanca minima, compativel)

1. Categorias pedidas: `denuncia`, `doacao`, `influenciador`,
   `suporte`. Manter `bug` (ja usado) e tratar `geral` como alias
   legado de `suporte` (tickets antigos continuam legiveis; botoes
   novos nao mostram `geral`). Uma fileira de 5 botoes:
   denuncia/doacao/influenciador/suporte/bug.
   - `TIPOS_TICKET` ganha `doacao` ("💎 DOACAO — Pix/diamantes nao
     caiu, com comprovante") e `influenciador` ("🎥 INFLUENCIADOR —
     parceria/codigo/divulgacao"), `geral` vira `suporte`
     ("🛟 SUPORTE — conta, apelo e outros assuntos").
   - `criar_ticket`: normalizar `geral -> suporte` na entrada;
     rotulo de ticket antigo `geral` cai no rotulo de suporte.
   - Texto do painel e prioridade: `doacao` com "pix/paguei" ja cai
     em ALTA pela triagem atual; `influenciador` NORMAL.
2. Botoes legados `bbr_*`: mapear p/ o mesmo fluxo, sem duplicar:
   `bbr_denuncia -> denuncia`, `bbr_ticket/bbr_suporte/bbr_duvida
   -> suporte`. Em vez de criar canal solto em `ia_discord.py`,
   responder com o modal/painel de categorias de `discord_painel`
   (ou criar via `criar_ticket` apos o modal). Protocolo passa a
   ser o unico da tabela; nao gerar mais `BBR-TKT-` avulso.
3. Protocolo: ja existe e e unico — manter `PROTOCOLO Nº XXXX ·
   TKT-XXXXXXXX` em canal, fila, log e jogo. Nada de segundo numero.
4. Avaliacao ao fechar (novo):
   - Colunas em `tickets_players` (migracao no `db()`, padrao
     atual): `avaliacao_nota INTEGER`, `avaliacao_comentario TEXT`,
     `avaliacao_em INTEGER`, `avaliacao_por TEXT`.
   - Ao fechar, postar no canal/DM do dono botoes
     `ticket_rate:<codigo>:1` ... `:5` ("Avalie o atendimento").
     So o dono do ticket (`discord_user_id`) avalia, uma vez
     (`UPDATE ... WHERE avaliacao_nota IS NULL`), nota 1-5 validada.
     Ticket aberto no jogo: avaliacao pelo mesmo protocolo no jogo
     (`/avaliar <protocolo> <1-5>`) gravando nas mesmas colunas.
   - Staff avaliado = `reivindicado_por` (fallback `fechado_por`).
   - Media da staff: consulta agregada
     `SELECT COALESCE(reivindicado_por, fechado_por) staff,
     COUNT(*) qtd, AVG(avaliacao_nota) media FROM tickets_players
     WHERE avaliacao_nota IS NOT NULL GROUP BY staff`, exposta em
     texto no Discord (equipe) e/ou `GET /staff/tickets/avaliacoes`
     com o mesmo token do banker/IA juiza. Log de fechamento passa
     a incluir a nota quando ela chegar.
5. Testes: categoria nova abre, alias `geral`/`bbr_suporte` cai em
   suporte, avaliar 1x (segunda vez recusa), nota fora de 1-5
   recusa, media por staff confere.

## Tablet backend

`backend/tablet.py` (agregador puro) + `GET /apk/tablet?nick=X&
servidor=brasilia` no `painel.py`, montando com as fontes que ja
existem — sem dado inventado:

- guias: `tablet.GUIAS` (instrucoes de como jogar/banker/ticket);
- leis: `ia_juiza.leis()` (crime/pena/multa conhecidos);
- empregos: itens de `comandos_catalogo.json` da categoria
  "Empregos / Rotas / Coletas" (nome/uso/descricao);
- organizacoes: `discord_painel.ORGANIZACOES_LIDER` (id/nome/tipo);
- noticias Bless News: `bless_news.feed_publico()` +
  `jornal_bless.feed_publico()`;
- territorios: **lista vazia com aviso** ate o gamemode/staff
  alimentar a fonte — nunca territorio falso no tablet;
- diamantes: `diamantes.saldo(nick, servidor)`;
- banker: `banker.extrato(nick, servidor)` (espelho leitura);
- processos: processos do nick em `ia_juiza` (consulta publica por
  numero ja existe em `/apk/processo/<numero>`; listar por nick
  exige consulta nova na tabela `processos_prova` filtrando
  acusado/quem_enviou, so campos publicos).

Resposta com `Access-Control-Allow-Origin: *` e `Cache-Control:
no-store` quando houver nick (saldo/processo sao do jogador).
