# Liberação de Contas (nick e senha) — painel

Aba **🔓 Liberação de Contas** no painel de administração.

## Players
- Player cria a conta no site e o acesso é **liberado direto**
  (status `ATIVA` = aprovada), sem esperar aprovação.
- O painel lista **pendentes / aprovadas / bloqueadas**, com busca por
  nick, email ou código da conta, contadores de aparelhos pendentes e
  pedidos de recuperação abertos.
- Administração alta abre a **conta do player**: perfis Brasília/RJ,
  diamantes, processos, tickets, sessões, aparelhos e auditoria.
- Ações: liberar, deixar pendente, bloquear (com motivo), trocar
  papel, gerar **senha temporária**, gerar código de reset, revogar
  sessões, revogar/liberar aparelhos.
- **A senha atual nunca aparece**: ela só existe como hash
  (PBKDF2). A senha temporária aparece uma única vez para entregar no
  privado do dono; sessões são revogadas e o player troca ao entrar
  (`senha_temporaria`). Bloquear/pendente também revoga sessões,
  códigos de pareamento e conexões do APK.
- Tudo fica em auditoria (`conta_auditoria`), sem senha/código/token.

## Novos administradores
- Moderador/observador **não** cria nem aprova administrador.
- **Administrador** (administração alta) solicita novo admin; o pedido
  fica **pendente** e outro da administração alta aprova/recusa —
  quem solicitou não aprova o próprio pedido.
- **Fundador** cria direto e é o único que concede/aprova papel de
  fundador ou altera outro fundador.
- Cadastro de administração pelo Discord: só fundador/administrador
  aprova (botões no Discord ou aba Administração do painel); o código
  vai no privado e a senha é criada só no site.

## Permissões
- `contas.ver`: fundador, administrador, moderador (email mascarado).
- `contas.gerenciar`: fundador e administrador (email completo e ações).
- `admin.aprovar`: fundador e administrador.
- `admin.gerenciar`: só fundador (criar admin direto).

## Rotas
- `GET /api/contas?status=&busca=`, `GET /api/contas/detalhe?id=`
- `POST /api/contas/status|papel|reset-senha|codigo-reset|`
  `revogar-sessoes|revogar-aparelhos|liberar-aparelho`
- `POST /api/admin/pedidos/criar|decidir`,
  `POST /api/admin/pedidos-discord/decidir`
- `GET /api/admin/usuarios` agora também traz pedidos pendentes e
  cadastros do Discord aguardando.

Limite conhecido: banco SQLite no Render free é efêmero (deploy/restart
pode apagar contas); banco persistente aguarda aprovação do Paulo.
