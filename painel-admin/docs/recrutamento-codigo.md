# Recrutamento com código BBR-REC (site + painel + Discord)

Integrado e aprovado pelo Paulo em 2026-12-30.

## Fluxo
1. **Fase 1** — player envia em `formularios.html`; backend gera código
   sequencial `BBR-REC-000001`, salva em `recrutamento.db` (backup
   criptografado da persistência; contador não volta em restart) e
   avisa a staff no canal privado cadastros-recebidos com botões
   ✅ Aprovar / ❌ Recusar / 🎙️ Fase 2 / 📋 Histórico.
2. **Painel** — aba Recrutamento lista candidaturas com os mesmos
   botões (permissão `recrutamento.gerenciar`), respostas, histórico,
   vincular Discord conferido, fase 2 e preparar setagem.
3. **Fase 2** — call de áudio fechada do cargo específico; admin/cargo
   e candidato avisados com nome, código e links; resultado gravado
   no mesmo código.
4. **Setagem** — nada automático: staff prepara, comando pronto vai
   ao Paulo conferir; só ele aprova e só então o bot seta o cargo.
   Candidatura recusada/pendente nunca recebe cargo.

## Rotas
- `POST /conta/recrutamento/candidaturas` (pública, rate limit;
  Discord vinculado da conta do site é usado para aviso no privado;
  `discord_user_id` do navegador nunca é aceito sem prova)
- `GET /api/recrutamento/candidaturas?status=&organizacao=&codigo=`
- `POST /api/recrutamento/candidaturas/{decidir,fase2,fase2-decidir,setagem,vincular}`
- Botões Discord `bbr_recrutamento_*` roteados em `/discord/interactions`

## Variáveis (Render)
- `DISCORD_RECRUTAMENTO_STAFF_CHANNEL_ID` (padrão cadastros-recebidos)
- `DISCORD_RECRUTAMENTO_CARGOS_JSON` ex.
  `{"BOPE":{"nome":"Comandante BOPE","role_id":"..."}}` — sem ele,
  staff informa nome/ID do cargo no painel ao convocar/preparar.
- `DISCORD_RECRUTAMENTO_FASE2_CATEGORY_ID` (opcional)
- `DISCORD_PAULO_CHANNEL_ID` (opcional; padrão DM do Paulo)

Sem senha/dados pessoais: formulário rejeita email/CPF/telefone/senha.
