# Cadastro Discord <-> site

Categoria **📝 CADASTRO BLESS BRASIL** no Discord principal:

- `📝・cadastro-player` (1587818274014499008): botão abre formulário com
  as mesmas perguntas do site — nick, email, servidor (Brasília/RJ) e
  confirmação das regras. **Senha nunca é pedida no Discord.**
- `👑・cadastro-administracao` (1587818279987191828): mesmo formulário +
  cargo pretendido. Fica aguardando aprovação da staff.
- `📋・cadastros-recebidos` (1587818287629213756, só staff): chegam os
  cadastros (email mascarado) e os botões Aprovar/Recusar da
  administração.

Fluxo: player recebe código de uso único (30 min, só hash no banco) na
**DM privada** na hora; administração só após aprovação. No site
(Minha conta), o candidato cria a conta com o mesmo nick/email, cola o
código no campo "Código do Discord" e cria a senha (mínimo 6) só no
site. A conta fica vinculada ao Discord automaticamente
(`conta_discord_vinculo`) e o perfil mostra "Discord conectado". Quem
já tem conta vincula pelo cartão Discord no perfil logado.

Papéis de parede: todos os painéis/embeds usam a arte oficial
`fotos/capa-servidor-1.jpg`. Aprovar cadastro de administração não
entrega cargo/acesso admin automaticamente. Banco no Render free é
efêmero, igual às contas do site.
