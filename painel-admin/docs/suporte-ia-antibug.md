# Suporte IA anti-bug Bless Brasil

Jogador bugado pede ajuda pelo APK, ganha protocolo, e uma **ação
segura da lista fechada** entra na fila pro gamemode executar.
Código: `backend/suporte_ia.py` + rotas em `backend/painel.py`.
Quem mexe no jogador é o gamemode; o painel só diagnostica/enfileira.

## Fluxo

1. APK → `POST /apk/suporte-ajuda`
   `{nick, servidor, tipo, descricao, item?, registro_item?}`.
   Tipos: `bugado` | `preso` | `veiculo` | `morto` | `item`
   (acentos/aliases aceitos: `veículo`, `carro`, `travado`...).
2. Resposta: `{protocolo:"BBR-AJUDA-XXXXXX", diagnostico, acao,
   status, orientacao, mensagem}` — o app mostra protocolo + orientação.
3. Embed no Discord **logs/staff** (`DISCORD_SUPORTE_IA_CHANNEL_ID`,
   padrão `1586131476238569523`) com protocolo/nick/tipo/diagnóstico/ação.
4. Gamemode busca a fila com token, executa e marca aplicada.

## Ações seguras (lista fechada)

| Tipo | Ação enfileirada | Observação |
|---|---|---|
| `bugado` | `teleport_spawn` | tira do bug, volta pro spawn |
| `preso` | `teleport_spawn` | preso em objeto/interior |
| `veiculo` | `desbug_veiculo` | destrava/respawna o veículo do nick |
| `morto` | `reviver` | revive no hospital/spawn |
| `item` | `devolver_item` | **só** com `item` + `registro_item` (item registrado). Sem registro: `status=AGUARDANDO_STAFF`, nenhuma ação — nada é criado do nada; jogador abre ticket com o protocolo e a prova |

## Anti-abuso

- Cooldown por **nick ou IP**: `SUPORTE_IA_COOLDOWN_SEG` (padrão 300s).
  Dentro do cooldown → HTTP 429 com `retry_after_seg`/`Retry-After`.
- Nick validado, descrição 5–500 caracteres, menções neutralizadas,
  IP guardado só como hash.

## Endpoints do gamemode (token compartilhado)

Token: `Authorization: Bearer <token>` ou `X-Bless-Token: <token>`
(`IA_JUIZA_TOKEN` ou `BLESS_IA_HUB_TOKEN`; nunca no APK).

| Método | Rota | Uso |
|---|---|---|
| GET | `/gamemode/suporte-acoes?nick=Nome&servidor=brasilia` | Fila pendente (`&formato=texto` → `id\|nick\|acao\|item\|protocolo`) |
| POST | `/gamemode/suporte-acoes` | Buscar via POST `{nick, servidor}` (Pawn `a_http`) |
| POST | `/gamemode/suporte-acoes/aplicada` | `{id}` ou `{protocolo}`, `resultado`, `sucesso:false` marca `FALHOU` |
| GET | `/apk/suporte-ajuda/BBR-AJUDA-XXXXXX` | Pública: status do protocolo |

Exemplo Pawn (adaptar às funções reais da GM — teleport spawn,
desbug de veículo, reviver, devolver item registrado):

```pawn
// Timer: GET /gamemode/suporte-acoes?formato=texto com header
// X-Bless-Token; para cada linha id|nick|acao|item|protocolo:
//   if (!strcmp(acao, "teleport_spawn")) TeleportSpawn(playerid);
//   else if (!strcmp(acao, "desbug_veiculo")) DesbugVeiculo(playerid);
//   else if (!strcmp(acao, "reviver")) Reviver(playerid);
//   else if (!strcmp(acao, "devolver_item")) DevolverItemRegistrado(playerid, item);
// Depois: POST /gamemode/suporte-acoes/aplicada {protocolo}
```

## Limites honestos

- Render free tem disco efêmero: deploy/restart apaga a fila SQLite;
  o registro durável é o embed no logs/staff com o protocolo.
- Diagnóstico é por regras (tipo + palavras-chave), não telemetria
  oculta do jogador. Sem o código no gamemode, a ação só fica na fila.
