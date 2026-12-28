# Painel Admin — backend (Render)

Backend do painel admin web, dos comandos do Discord
(`POST /discord/interactions`) e da Loja Pix do Bless Brasil Roleplay.
Somente biblioteca padrão do Python; sem `pip install`.

- Sobe pelo **Render Blueprint** usando o `render.yaml` na raiz deste
  repositório (serviço `bless-brasil-painel-admin`, plano free).
- O site oficial (`index.html` / `update.json`) continua no GitHub Pages
  e não é afetado por esta pasta.
- **Nenhum segredo fica no git.** Preencher só nas variáveis do Render:
  `PAINEL_SENHA_HASH`, `OPTIKLINK_API_KEY`, `DISCORD_PUBLIC_KEY` e
  `LOJA_PIX_CHAVE`. Em `PAINEL_SENHA_HASH` pode colar a senha escolhida
  em texto mesmo: na subida o backend transforma em hash PBKDF2 com
  salt aleatório e só confere contra o hash (hash já gerado também é
  aceito).
- Saúde do serviço: `GET /health` → `{"ok": true, ...}`.
- Depois de hospedar, apontar o **Interactions Endpoint URL** do app
  Discord para `https://SEU-ENDERECO.onrender.com/discord/interactions`.

Plano grátis dorme sem uso e não tem disco permanente: pedidos Pix e
auditoria podem sumir num reinício do serviço.
