# IA juíza Bless Brasil

Prova do APK **ou evento explícito do gamemode** vira processo; staff
decide (ou a IA sentencia sozinha só em lei clara com
`IA_JUIZA_AUTO=1`); gamemode executa a sentença. Sem vigilância
oculta: as únicas fontes são a prova autorizada do jogador e o evento
autenticado que o próprio gamemode manda.
Código: `backend/ia_juiza.py` (+ gancho em `backend/apk_provas.py` e
rotas em `backend/painel.py`). Exemplo Pawn: `docs/gamemode-ia-juiza.pwn`.
Suporte anti-bug: `docs/suporte-ia-antibug.md`.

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
3. A IA por regras **sugere** crime/pena/multa (tabela em
   `ia_juiza.LEIS_PADRAO`: RDM 45min/R$5k, assalto 30/R$3k, furto
   15/R$1k, anti-RP 20/R$1.500, VDM 30/R$2.500, cheat 180/R$10k,
   abuso de bug 60/R$5k, ofensa 10/R$500).
   **Por padrão ela não pune sozinha**: status `AGUARDANDO_STAFF`.
   Com `IA_JUIZA_AUTO=1`, sentencia sozinha **só em lei clara/aprovada**
   (`LEIS_CLARAS_PADRAO`: rdm, assalto, roubo, furto, vdm, cheat,
   bug abuse). Lei ambígua (ofensa, anti-RP genérico, homicídio solto)
   nunca sentencia sozinha. Evento do gamemode ainda exige código de
   lei explícito (`tipo_crime`); descrição solta vira sugestão.
4. Staff registra o veredito (abaixo). Culpado → sentença entra na fila.
   Acusado pode registrar defesa/apelo (um por processo, segue no
   ticket do Discord); staff mantém ou reverte — sentença pendente é
   cancelada, já aplicada entra na fila de reversão do gamemode
   (soltar + devolver multa).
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
| POST | `/gamemode/evento-crime` | token | `{acusado, vitima, tipo_crime:"rdm"\|"vdm"\|"assalto"\|"roubo"\|"furto"\|"cheat"\|"bug_abuse"\|..., descricao, testemunhas, servidor, evento_id}` — `evento_id` repetido devolve o mesmo processo (idempotente) |
| POST | `/apk/processo/apelo` | pública (só o acusado) | `{processo, nick, defesa, ticket}` — um apelo por processo; embed em julgamentos |
| POST | `/staff/processo/apelo/decisao` | token | `{processo, decisao:"reverter"\|"manter", staff, motivo}` |
| POST | `/staff/processo/reverter` | token | `{processo, staff, motivo}` — reverte direto, sem apelo |
| GET | `/gamemode/reversoes?nick=Nome` | token | Reversões pendentes (soltar + `multa_devolver`); `&formato=texto` pro Pawn |
| POST | `/gamemode/reversoes/aplicada` | token | `{id}` ou `{processo}` |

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
| `IA_JUIZA_AUTO` | `0` | `1` = regra aprovada pelo dono: lei **clara** (prova ou evento do gamemode com código explícito) sentencia sozinha e enfileira prisão/multa. Lei ambígua ou sem código continua aguardando staff. |
| `IA_JUIZA_LEIS_CLARAS` | lista padrão | Chaves de lei aprovadas pro automático, separadas por vírgula (ex.: `rdm,vdm,assalto`). |
| `IA_JUIZA_TOKEN` | — | Token próprio da juíza; sem ele usa `BLESS_IA_HUB_TOKEN`. |
| `IA_JUIZA_LEIS_JSON` | tabela padrão | `{"rdm":["RDM",60,50000], ...}` sobrescreve as leis. |
| `IA_JUIZA_TOKEN_QUERY` | `0` | `1` aceita token na query/body (a_http do Pawn não manda header; risco de token em log). Preferir pawn-requests com header e deixar `0`. |
| `DISCORD_JULGAMENTOS_CHANNEL_ID` | canal do `cartorio_config.json` | Troca o canal do embed. |

## Limites honestos

- Render free tem disco efêmero: deploy/restart apaga o SQLite
  (processos e fila). O registro durável é o embed no Discord com o
  número do processo + o vídeo no logs/staff. Sentença pendente pode
  se perder num restart antes do gamemode buscar — confira o canal.
- A sugestão é por palavra-chave na descrição/código do evento, não
  análise do vídeo. Quem decide é a staff (salvo `IA_JUIZA_AUTO=1`
  em lei clara). Apelo/reversão existem justamente pra corrigir erro.
- Se o Discord recusar o vídeo, o processo já aberto continua no
  canal de julgamentos (peça o clipe de novo citando o número).
- Prisão/multa de verdade só acontecem quando o gamemode rodar o
  código de `docs/gamemode-ia-juiza.pwn` (adaptar `PrenderJogador`/
  `AplicarMulta` às funções reais da GM).
