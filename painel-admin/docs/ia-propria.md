# IA própria Bless no painel (custo zero)

Autorizado pelo Paulo em 31/12/2026: ligar um lugar por vez, começando
pelo painel. Sem API paga, sem conta nova.

- `POST /ia/responder` — Patroa (jogador), Muse e Tila.
  Corpo: `{"mensagem": "...", "persona": "auto|patroa|tila|muse"}`.
  O papel NUNCA vem do cliente: sessão do fundador = Paulo (único que
  a Tila obedece), sessão da equipe = staff, sem sessão = jogador.
  Limite de 30 perguntas/hora por IP; mensagem até 500 caracteres.
- `GET /ia/fila` — só fundador logado: perguntas sem resposta
  (protocolo BBR-IA-XXXX) aguardando o Paulo.
- `POST /ia/ensinar` — só fundador logado + CSRF: ensina a resposta
  aprovada; passa a valer para todos.
- `/health`: `ia_propria`, `ia_propria_rota`, `ia_propria_custo: 0`.

Segurança: segredo na mensagem é mascarado e não guardado; nenhuma
ação executa sozinha (publicar/punir/pagar/setar cargo exige aprovação
do Paulo); auditoria guarda só persona/protocolo, nunca a mensagem.
Banco em `PAINEL_STATE_DIR/ia-bless.db` (entra no backup privado).
Próximos lugares, um por vez e com aprovação: Patroa no Discord,
resposta do /muse no jogo.
