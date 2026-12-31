# Bless Brasil — Chaves pelo Discord (somente Paulo)

Sistema para criar chaves **internas** do Bless Brasil pelo Discord, sem guardar o valor da chave no banco, em log ou em mensagem pública.

## Como Paulo usa

1. No Discord: `/chave listar`
2. `/chave criar tipo:ia_hub`
3. Conferir o aviso e tocar **✅ Criar chave**
4. Copiar o valor da resposta privada (só ele vê; apaga em até 60 segundos)
5. Colar no Render → serviço do painel → **Environment** → variável indicada
6. **Save and deploy** → esperar **Live**
7. Voltar ao Discord e tocar **✅ Já salvei no Render**
8. `/chave status` mostra protocolo e estado, nunca o valor

## O que pode criar aqui

- `BLESS_IA_HUB_TOKEN` — IA Hub + IA juíza
- `BLESS_BACKUP_CHAVE` — backup criptografado
- `BLESS_INTERNAL_API_KEY` — API interna
- `BLESS_WEBHOOK_SECRET` — webhooks internos
- `BLESS_SESSION_SECRET` — sessões do backend

## O que não pode criar aqui

Chave de outro serviço só nasce no serviço dono dela:

- `OPTIKLINK_API_KEY` — painel da OptikLink
- `DISCORD_BOT_TOKEN` — Discord Developer Portal
- `GITHUB_TOKEN` — GitHub
- `STONE_SECRET_KEY` — Stone

Para essas, o sistema mostra o roteiro. **Nunca cole o valor no Discord.**

## Segurança

- Trava pelo **ID exato do Paulo** (`BLESS_OWNER_DISCORD_ID`); sem essa variável, ninguém cria chave.
- Resposta sempre **efêmera** (só Paulo vê), com confirmação antes de gerar.
- Segredo gerado com `secrets.token_urlsafe` e mostrado **uma única vez**.
- Banco guarda só protocolo, tipo, estado, datas e impressão digital SHA-256.
- Auditoria registra criação/ativação/revogação **sem o valor**.
- Limite de criação por hora e rotação revogando o metadado anterior.
- Site público/GitHub Pages **não guarda segredo**; chave fica só no backend/Render.

## Limites honestos

- Criar no Discord não cola sozinho no Render: Paulo ainda precisa colar e fazer deploy, porque não entregamos acesso de escrita do Render ao bot.
- Ao rotacionar, a chave antiga no Render continua valendo até a nova ser salva e o deploy terminar.
- Se a resposta privada expirar antes de copiar, crie outra; a antiga não pode ser recuperada por desenho.

## Integração

`chaves_discord.py` traz `SLASH_COMMAND`, `DiscordKeyCommands.handle_command()` e `handle_button()`. O backend do bot deve:

1. registrar `/chave` (global, pois o Discord principal está no teto de comandos);
2. responder com o payload retornado;
3. quando vier `delete_after_seconds`, apagar a resposta original nesse prazo;
4. nunca registrar `content` da resposta de criação em log.

Publicação ao vivo depende de aprovação do Paulo.
