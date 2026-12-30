# IA juíza Bless Brasil

Prova do APK vira processo, staff decide, gamemode executa a sentença.
Código: `backend/ia_juiza.py` (+ gancho em `backend/apk_provas.py` e
rotas em `backend/painel.py`). Exemplo Pawn: `docs/gamemode-ia-juiza.pwn`.

## Fluxo

1. Jogador envia clipe pelo APK → `POST /apk/prova` (como já era).
   Resposta ganha `"processo": "BBR-PROC-2026-XXXXXX"` (copiável),
   ligado ao protocolo `BBR-PROVA-XXXXXX`. O app deve mostrar os dois.
2. O processo é gravado no SQLite do cartório
   (`estado/cartorio-justica.db`, tabelas `processos_prova`/`sentencas`)
   com acusado/vítima/testemunhas/descrição/vídeo, e um **embed** é
   postado no canal de **julgamentos**
   (`cartorio_config.json` → `canais.julgamentos` = `1587167257140797550`;
   env `DISCORD_JULGAMENTOS_CHANNEL_ID` sobrescreve; sem config, cai
   para logs/staff `1586131476238569523`). O vídeo continua no logs/staff.
3. A IA por regras **sugere** crime/pena/multa pela descrição
   (tabela de leis em `ia_juiza.LEIS_PADRAO`: RDM 60min/R$50k, assalto
   45/R$30k, furto 30/R$15k, anti-RP 30/R$20k, VDM 45/R$30k,
   cheat 180/R$100k, abuso de bug 60/R$50k, ofensa 15/R$5k).
   **Por padrão ela não pune sozinha**: status `AGUARDANDO_STAFF`.
4. Staff registra o veredito (abaixo). Culpado → sentença entra na fila.
5. Gamemode consulta a fila, prende o jogador mostrando crime +
   número do processo + "prova no Discord, copie o número", e marca
   a sentença como aplicada. **Sem o código Pawn colado no gamemode,
   ninguém é preso automaticamente** — a fila só acumula.

## Endpoints

Base: `https://bless-brasil-painel-admin.onrender.com`

| Método | Rota | Auth | Uso |
|---|---|---|---|
| GET | `/processo/BBR-PROC-2026-XXXXXX` | pública | App/jogador consulta status, veredito, crime, pena, multa (sem quem enviou/testemunhas/descrição) |
| GET | `/staff/processos` | token | Processos aguardando staff (com sugestão da IA) |
| POST | `/staff/processo/veredito` | token | `{processo, decisao:"culpado"\|"inocente", crime, pena_min, multa, juiz}` — campos omitidos usam a sugestão da IA |
| GET | `/gamemode/sentencas?nick=Nome` | token | Fila pendente (sem `nick`, todas). `&formato=texto` → linhas `id\|nick\|pena\|multa\|crime\|processo` pro Pawn |
| POST | `/gamemode/sentencas/aplicada` | token | `{id}` ou `{processo}` |

Token: header `Authorization: Bearer <token>` ou `X-Bless-Token: <token>`.
É o token compartilhado já existente: `IA_JUIZA_TOKEN` se definido,
senão `BLESS_IA_HUB_TOKEN` (o mesmo do hub da IA, já no Render).
Sem nenhum dos dois, os endpoints respondem 503. Nunca cole o token
no APK nem no chat; no gamemode ele fica no `.pwn`/config do servidor.

Exemplo (staff condenando):

```bash
curl -X POST https://bless-brasil-painel-admin.onrender.com/staff/processo/veredito \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"processo":"BBR-PROC-2026-ABC123","decisao":"culpado","juiz":"Paulo"}'
```

## Configuração (variáveis no Render)

| Variável | Padrão | Efeito |
|---|---|---|
| `IA_JUIZA_AUTO` | `0` | `1` = regra aprovada pelo dono: se a descrição casar com uma lei conhecida, a IA sentencia sozinha (culpado) e enfileira. Sem regra conhecida, continua aguardando staff. |
| `IA_JUIZA_TOKEN` | — | Token próprio da juíza; sem ele usa `BLESS_IA_HUB_TOKEN`. |
| `IA_JUIZA_LEIS_JSON` | tabela padrão | `{"rdm":["RDM",60,50000], ...}` sobrescreve as leis. |
| `IA_JUIZA_TOKEN_QUERY` | `0` | `1` aceita token na query/body (a_http do Pawn não manda header; risco de token em log). Preferir pawn-requests com header e deixar `0`. |
| `DISCORD_JULGAMENTOS_CHANNEL_ID` | canal do `cartorio_config.json` | Troca o canal do embed. |

## Limites honestos

- Render free tem disco efêmero: deploy/restart apaga o SQLite
  (processos e fila). O registro durável é o embed no Discord com o
  número do processo + o vídeo no logs/staff. Sentença pendente pode
  se perder num restart antes do gamemode buscar — confira o canal.
- A sugestão é por palavra-chave na descrição, não análise do vídeo.
  Quem decide é a staff (salvo `IA_JUIZA_AUTO=1`).
- Se o Discord recusar o vídeo, o processo já aberto continua no
  canal de julgamentos (peça o clipe de novo citando o número).
- Prisão/multa de verdade só acontecem quando o gamemode rodar o
  código de `docs/gamemode-ia-juiza.pwn` (adaptar `PrenderJogador`/
  `AplicarMulta` às funções reais da GM).
