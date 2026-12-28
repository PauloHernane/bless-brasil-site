# Bless Brasil — IA Hub e comando `/conecte`

Atualizado em 2026-12-28. Nenhum segredo fica neste arquivo.

## Comando exato no Discord

No Discord geral, administração de nível alto digita:

```text
/conecte
```

Ele testa/conecta e mostra o status de cada sistema: cidade
SA-MP/open.mp, OptikLink, Discord, site, GitHub, APK/update, Render,
hub da IA, loja Pix direta, Bless Guardiã, BOT MANUTENÇÃO, avisos dos
admins, Bless News, Jornal, redação, música, IA do Discord, tickets,
recrutamento, streamers, bate-ponto, rede das orgs, arquivo privado e
jogo próprio. Também existe o botão clicável
**🔌 /conecte — TODOS OS SISTEMAS** em `/admin-comandos` → Servidor.

O Discord estava no limite de 100 comandos. Para registrar `/conecte`
sem apagar sistema, o alias duplicado `/inicio` sai do registro;
`/menu` e `/ajuda` continuam fazendo a mesma coisa.

## Uma porta para outra IA

- Descoberta pública, sem segredo:
  `https://bless-brasil-painel-admin.onrender.com/.well-known/bless-ia.json`
- OpenAPI:
  `https://bless-brasil-painel-admin.onrender.com/ia/openapi.json`
- REST status completo:
  `GET https://bless-brasil-painel-admin.onrender.com/ia/v1/conecte`
- MCP HTTPS:
  `POST https://bless-brasil-painel-admin.onrender.com/ia/mcp`
  com `initialize`, `tools/list` e `tools/call`.
- Ferramentas MCP: `conecte`, `sistemas`, `cidade_acao`.

## Token do hub — passo do Paulo

1. Render → serviço `bless-brasil-painel-admin` → Environment.
2. Criar `BLESS_IA_HUB_TOKEN` com uma senha longa inventada por ele,
   colando direto no Render, nunca no chat/Discord/GitHub.
3. `BLESS_IA_HUB_SCOPES=read,write` já fica no `render.yaml`.
4. Entregar esse token só para a IA escolhida, no cofre/ambiente secreto
   dela. Para revogar, trocar o valor no Render.

Sem esse token, `/conecte` no Discord funciona, mas a porta externa da
outra IA fica aguardando. Os segredos de Discord, OptikLink, Pix e painel
continuam só nas variáveis do Render e nunca são devolvidos pelo hub.

## MCP local (stdio)

Outra IA que só aceita MCP local pode rodar `mcp_bridge.py`, com o token
no ambiente secreto dela:

```json
{
  "mcpServers": {
    "bless-brasil": {
      "command": "python3",
      "args": ["/caminho/ia-hub/mcp_bridge.py"],
      "env": {
        "BLESS_IA_HUB_URL": "https://bless-brasil-painel-admin.onrender.com",
        "BLESS_IA_HUB_TOKEN": "COLOCAR_NO_COFRE_DA_IA"
      }
    }
  }
}
```

## Segurança das ações

- Leitura: escopo `read`.
- Ação na cidade: escopo `write`, `confirmar=true` e lista fechada do
  painel. Fundador continua protegido pela ponte do jogo.
- Saída sanitizada: senha, token, chave, cookie, webhook e IP não voltam.
- Toda leitura completa/ação pelo hub entra na auditoria do painel.
