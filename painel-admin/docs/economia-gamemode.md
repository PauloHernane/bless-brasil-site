# Economia / moeda Bless Brasil — guia do gamemode

Moeda: **Real Bless (R$ do jogo, código BBR)**. O painel guarda o
livro-caixa (ledger) da cidade em `backend/economia.py`: cada emissão
(fonte) e retirada (ralo) vira uma linha append-only **idempotente
pela `chave`**. A carteira do jogador continua no gamemode; o ledger
serve para relatório econômico (emitido, retirado, saldo circulante,
indicador fontes × ralos 24h/7d) e para auditar de onde o dinheiro
nasce e onde ele morre.

## Escala auditada (metas configuráveis)

| Item | Padrão |
|---|---|
| Payday civil | ~R$350 a cada 20 min |
| Atividades/empregos | R$1.500–4.000 |
| Multas | R$500–10.000 |
| Diamantes | R$1 real = 10 💎; 10 💎 = R$5.000 do jogo (1 💎 = R$500) |
| Razão fontes/ralos alvo | 1,0 (±20% = equilibrado) |

Ajustar: `POST /staff/economia/metas` com `{"metas": {"payday_civil": 400}}`
(token) ou env `ECONOMIA_<CHAVE>` no Render. O valor salvo vence o env.

## Categorias

- **Fontes** (entra R$): `payday`, `salario`, `emprego`, `missao`,
  `venda` (parte do dono de negócio), `premio`, `diamante_troca`,
  `ajuste_staff`.
- **Ralos** (sai R$): `multa`, `loja`, `posto`, `mecanica`, `imposto`,
  `taxa`, `compra_negocio`, `aluguel`, `ajuste_staff_retirada`.

Transferência entre jogadores não é fonte nem ralo. Hooks automáticos
já registram: venda/abastecimento (ralo do comprador + fonte `venda`
do dono; líquido = imposto), entrega de combustível (fonte
`emprego`), mecânica entregue (ralo + comissão), troca de diamantes
(fonte `diamante_troca`) e multa aplicada (ralo `multa`).

## Endpoints

Token: o compartilhado existente (`IA_JUIZA_TOKEN` ou
`BLESS_IA_HUB_TOKEN`), via `Authorization: Bearer <token>`,
`X-Bless-Token: <token>` ou campo `token` no JSON.

- `GET /apk/economia` — resumo público (moeda, emitido/retirado/
  circulante, janelas 24h/7d, indicador de inflação, câmbio, metas).
  `?nick=X` inclui o agregado registrado do jogador.
- `POST /gamemode/economia/movimento` — um movimento:
  `{"categoria":"payday","valor":350,"nick":"Fulano","chave":"payday:Fulano:1735600000","motivo":"payday civil"}`
- `POST /gamemode/economia/lote` — até 500 movimentos de uma vez
  (ex.: payday de todos online): `{"movimentos":[...]}`.
- `POST /staff/economia/movimento` — idem, origem staff.
- `POST /staff/economia/metas` — ajustar metas (acima).
- `POST /staff/economia/relatorio` — relatório completo com
  `{"ultimos":20}` (últimos movimentos).

**Chave de idempotência:** sempre mande `chave` estável por evento
(ex.: `payday:<nick>:<timestamp>`, protocolo da venda/multa). Repetir
a mesma chave devolve o registro original com `"duplicado": true` e
não grava de novo — pode repetir a chamada sem medo em caso de timeout.

## Discord

`/economia-cidade` mostra o resumo público. (`/economia` continua
sendo o comando do fundador para dar dinheiro/coins/diamantes; sem
`tipo`, ele também mostra o resumo.)

## Observações

- Render free tem disco efêmero: o SQLite do ledger some em
  deploy/restart. O relatório reflete o período desde a última subida
  até existir banco persistente.
- Indicador: razão fontes/ralos acima do alvo+tolerância =
  `inflacionario` (emitindo mais do que retira); abaixo =
  `deflacionario`; dentro = `equilibrado`; sem movimento = `sem_dados`.
