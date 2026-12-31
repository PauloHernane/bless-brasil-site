# 🪪 Puxar documentos / ficha do líder — administração

Admin puxa pelo nick e recebe a **ficha completa** do player ou líder:
documentos fictícios do cartório, vínculos (conta do site, servidores,
Discord), organização/cargo de liderança, processos e histórico.
Também existe a **lista de vinculados** com todos os players ligados.

## Regra do fundador (exceção)
Vale só para quem está **abaixo do cargo de fundador**. O fundador é
exceção: nenhum administrador puxa a ficha dele — só o próprio
fundador. Na lista de vinculados ele aparece só como "protegido" para
os demais admins. Tentativa barrada fica registrada na auditoria.

## Rotas (painel, login + permissão `contas.ver`)
- `GET /api/cartorio/puxar?nick=Murillo_Russo` — ficha completa.
  Papel vem da sessão (fundador/administrador); nunca do cliente.
- `GET /api/cartorio/vinculados?busca=` — lista de vinculados +
  auditoria recente das consultas.

## Proteções
- Toda consulta gera protocolo sequencial **`BBR-DOC-000001`** e fica
  auditada: quem puxou, papel, alvo, resultado e quando.
- Documentos são **fictícios do personagem**; e-mail sai mascarado;
  senha/hash nunca sai. Número completo só no painel; o texto pronto
  para Discord (`texto_ficha`) vai com número mascarado e deve ser
  usado em resposta privada (ephemeral) ou canal de staff.
- Leitura somente (`mode=ro`) nos bancos de cartório, contas,
  cadastro Discord, recrutamento e Discord; banco ausente não quebra.
- Nick não encontrado devolve sugestões de nicks parecidos.

## Fontes da ficha
`cartorio-justica.db` (cidadão/documentos/processos/histórico),
`contas-jogador.db` (conta do site + servidores),
`cadastro-discord.db` (vínculo Discord), `recrutamento.db`
(candidatura/setagem de líder) e `discord-painel.db`
(cadastro de organização aprovado).

## Arquivos
- `backend/documentos_admin.py` — sistema (puxar, lista, texto, auditoria)
- `backend/painel.py` — rotas + flags no `/health`
  (`cartorio_puxar_admin`, `cartorio_ficha_lider`,
  `cartorio_lista_vinculados`, `cartorio_fundador_excecao`)
- `tests/test_documentos_admin.py` — 14/14

## Discord — `/documentos` (administração)
Comando global, `default_member_permissions` ManageGuild (jogador comum
nem vê), resposta sempre privada/ephemeral, números mascarados:
- `/documentos acao:ajuda`
- `/documentos acao:puxar nick:Nome_Sobrenome` — ficha completa
- `/documentos acao:vinculados busca:trecho` — lista vinculados 3 sistemas
- `/documentos acao:auditoria` — últimas consultas com protocolo
Handler confere Paulo (fundador) ou Administrator/ManageGuild
(administrador); fundador exceção vale igual ao painel.

## Pendente (aprovação do Paulo, um lugar por vez)
1. Botão/tela no painel admin (buscar nick → ficha + lista).
2. Comando no jogo para admin puxar a ficha dentro da cidade.
