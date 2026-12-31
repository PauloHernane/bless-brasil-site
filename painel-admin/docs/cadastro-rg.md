# Cadastro + RG com foto Bless Brasil (painel/site)

Publicado com aprovação do Paulo em 2026-12-31 (item 1: painel/site).

- Player logado em Minha conta (`conta.html`) vê o checklist da
  liberação geral, envia foto do personagem (avatar gerado ou imagem
  até 3 MB, EXIF removido) e o cartão RG fictício Bless.
- Rotas: `GET /conta/rg`, `POST /conta/rg/foto` (sessão web + CSRF),
  `GET /conta/rg/cartao` (PNG privado do dono).
- Staff no painel: `GET /api/cadastro-rg` (fila, `contas.ver`) e
  `POST /api/cadastro-rg/decidir` (`contas.gerenciar`, CSRF) —
  aprovar/recusar com motivo, só acima do cargo; fundador decide.
- Protocolo `BBR-RG-000001`; RG/CPF fictícios do personagem.
  Nunca foto/número de documento real, senha ou código.
- Estado em `PAINEL_STATE_DIR/cadastro-rg.db` + fotos; backup privado
  agendado a cada foto/decisão.
- Próximos itens (aprovação separada): Discord botão Aprovar/Recusar,
  jogo só liberado/`/rg`, recrutamento/banco/loja consultando a porta.
