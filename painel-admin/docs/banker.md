# Banker Bless Brasil — banco dentro do jogo

Banker e sistema **in-game**: NPC bancario + caixa eletronico no
gamemode, com dialogs/comandos de saldo, deposito, saque,
transferencia, extrato, emprestimo e pagamento. O painel
(`backend/banker.py`) e o cofre/fila que o gamemode consulta e
confirma. O APK **so espelha** saldo/extrato (`GET /apk/banker`,
somente leitura) — nao transfere, nao saca, nao deposita pelo app.

> Sem colar e compilar `banker-gamemode.pwn` no gamemode, nao existe
> banco dentro do jogo. O painel sozinho guarda contas/fila; quem
> entrega/debita dinheiro na mao e o gamemode.

## Como funciona (quem mexe em que)

- Conta por `nick + servidor`, criada na primeira consulta/operacao.
- Dinheiro do jogo: ledger append-only `banker_ledger` (saldo = soma,
  com `saldo_apos` por lancamento).
- Diamantes: **mesma carteira de `diamantes.py`** (`diamantes_ledger`
  no mesmo SQLite). Nao ha segundo saldo; transferencia de diamantes
  grava `-valor`/`+valor` nesse ledger, na mesma transacao.
- Toda operacao tem protocolo `BBR-BAN-XXXXXX` e exige
  `idempotency_key`: repetir a chave com os mesmos dados devolve a
  mesma operacao sem debitar de novo; chave reusada com dados
  diferentes e erro.

| Operacao | Painel | Gamemode | Estado |
|---|---|---|---|
| Deposito | registra, **nao credita** | debita a mao e confirma `aplicado` | `PENDENTE_JOGO` -> `CONCLUIDO` (credita 1x); `falhou` -> `CANCELADO` |
| Saque | **debita/reserva** a conta na hora | entrega na mao e confirma `aplicado` | `PENDENTE_JOGO` -> `CONCLUIDO`; `falhou` -> `ESTORNADO` (estorna 1x) |
| Transferencia | debita valor+taxa, credita destino | so pede | `CONCLUIDO` na hora |
| Emprestimo | credita a conta, abre divida | so pede | `CONCLUIDO`; 1 ativo por conta |
| Pagamento emprestimo | debita a conta, abate a divida | so pede | `CONCLUIDO` |
| Ajuste staff | credita/debita com token | — | `CONCLUIDO`, nunca saldo negativo |

Anti-fraude: valor inteiro positivo; teto por operacao
(`BANKER_LIMITE_OPERACAO`, padrao 500.000; diamantes
`BANKER_LIMITE_DIAMANTES`, padrao 10.000); teto diario de saidas
(`BANKER_LIMITE_DIARIO`, padrao 1.000.000/24h); saldo conferido
dentro da transacao (`BEGIN IMMEDIATE` + trava); nunca saldo
negativo, nem por ajuste de staff; sem autotransferencia; taxa de
transferencia `BANKER_TAXA_TRANSFERENCIA_PCT` (padrao 1%, debitada
de quem envia); emprestimo com teto `BANKER_EMPRESTIMO_MAX`
(50.000), juros `BANKER_EMPRESTIMO_JUROS_PCT` (10%), prazo
`BANKER_EMPRESTIMO_PRAZO_DIAS` (7) e liga/desliga
`BANKER_EMPRESTIMO_ATIVO`. No Pawn: operacao so perto do NPC/caixa,
1 operacao por jogador por vez, cooldown de 3s, jogador congelado
durante deposito/saque, dinheiro na mao so mexe depois do OK do
painel e uma unica vez (confirmacao que falha e reconfirmada em
30s, nunca entrega/debita de novo).

Deposito pendente com mais de 24h expira (`CANCELADO`, sem
creditar). Saque pendente **nunca** estorna sozinho — o dinheiro
pode ja ter sido entregue; staff resolve pelo protocolo.

## Endpoints

Token staff/gamemode: `BANKER_TOKEN` no Render (ou os ja existentes
`IA_JUIZA_TOKEN`/`BLESS_IA_HUB_TOKEN`). Header `Authorization:
Bearer` ou `X-Bless-Token`; token no body so com
`BANKER_TOKEN_BODY=1` ou `IA_JUIZA_TOKEN_QUERY=1` (o `a_http` do
Pawn nao manda header — risco de token em log, rotacione se vazar).
Hoje o `/health` mostra token de IA juiza/hub **nao configurado** no
Render: sem definir um token, as rotas de gamemode/staff respondem
503 e o banco in-game nao opera.

| Rota | Quem | Corpo/query | Resposta |
|---|---|---|---|
| `GET /apk/banker?nick=X&servidor=brasilia` | APK (leitura) | — | saldo dinheiro+diamantes, emprestimo, extrato, pendentes |
| `POST /gamemode/banker/saldo` | gamemode (token) | `{nick, servidor, formato}` | saldo |
| `POST /gamemode/banker/extrato` | gamemode (token) | `{nick, servidor, formato}` | saldo + ultimos lancamentos |
| `POST /gamemode/banker/operacao` | gamemode (token) | `{tipo, nick, destino?, valor, moeda?, servidor, idempotency_key, formato}` | protocolo/status/saldos |
| `POST /gamemode/banker/pendentes` | gamemode (token) | `{servidor, formato}` | fila `PENDENTE_JOGO` |
| `POST /gamemode/banker/confirmar` | gamemode (token) | `{protocolo, resultado: aplicado\|falhou, formato}` | estado final (idempotente) |
| `POST /staff/banker/ajuste` | staff (token) | `{nick, moeda, delta, motivo, idempotency_key}` | protocolo/saldos |
| `GET /staff/banker/conta?nick=X` | staff (token) | — | saldo da conta |
| `GET /apk/tablet?nick=X&servidor=brasilia` | APK (leitura) | — | guias/leis/empregos/orgs/noticias/territorios/diamantes/banker/processos |

`formato: "texto"` (Pawn): `OK|protocolo|status|dinheiro|diamantes|valor|taxa|tipo`,
saldo `OK|SALDO|dinheiro|diamantes|emprestimo_restante|nick`,
extrato com linhas `EXT|quando|moeda|delta|tipo|protocolo`,
pendentes `PEN|protocolo|tipo|nick|valor|moeda`, erro `ERRO|motivo`.

## Ligar no painel (painel.py)

`banker.tratar_rota(rota, dados, qs)` ja despacha tudo; no
`painel.py` entram so os ganchos (GET de leitura + POST com token):

```python
# do_GET, antes do login:
if rota in ("/apk/banker", "/apk/tablet"):
    import banker
    qs = parse_qs(urlparse(self.path).query)
    if rota == "/apk/banker":
        status, corpo, _ = banker.tratar_rota(rota, {}, qs)
        return self.responder(status, corpo, extras={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-store"})
    # /apk/tablet: montar com as fontes existentes (ver
    # ticket-tablet-integracao.md)
# do_POST, antes do login:
if rota in banker.ROTAS_GAMEMODE + banker.ROTAS_STAFF:
    import banker
    dados = self.corpo_json()
    ok, codigo, msg = banker.autorizar(
        self.headers.get("Authorization", ""),
        self.headers.get("X-Bless-Token", ""), dados.get("token", ""))
    if not ok:
        return self.responder(codigo, {"erro": msg})
    status, corpo, texto = banker.tratar_rota(rota, dados)
    auditoria("banker", rota)
    if texto:
        return self.responder(status, corpo.encode(),
                              "text/plain; charset=utf-8")
    return self.responder(status, corpo)
```

E no `/health`: `"banker": True, "banker_token_configurado": bool(
os.environ.get("BANKER_TOKEN") or os.environ.get("IA_JUIZA_TOKEN")
or os.environ.get("BLESS_IA_HUB_TOKEN"))`.

## Instalar no gamemode (passo a passo)

1. No Render, defina `BANKER_TOKEN` (valor secreto, so no Render e
   na GM) e, se usar `a_http`, `BANKER_TOKEN_BODY=1`. Redeploy e
   confira `/health` com `banker: true`.
2. Abra `docs/banker-gamemode.pwn` e troque:
   - `BLESS_BANKER_TOKEN` pelo mesmo token (nunca no APK/chat);
   - coordenadas/skin/interior/mundo do NPC e do caixa pelas do
     banco real da cidade (as do arquivo sao exemplo);
   - `BLESS_BANKER_VALOR_MAX` se mudar `BANKER_LIMITE_OPERACAO`.
3. Confira os dialogids `24100-24107`: se a GM ja usa, mude a base.
4. Se a GM guarda dinheiro em variavel propria (anti-cheat), troque
   o corpo de `BlessBanker_DinheiroMao/Dar/TirarDinheiroMao`. Nao
   misture variavel com `GivePlayerMoney`.
5. Cole o conteudo do `.pwn` na GM (ou `#include` dele) e chame os
   hooks nos callbacks que a GM ja tem:
   - `OnGameModeInit` -> `BlessBanker_OnGameModeInit();`
   - `OnPlayerConnect` -> `BlessBanker_OnPlayerConnect(playerid);`
   - `OnPlayerPickUpPickup` -> se
     `BlessBanker_OnPlayerPickUpPickup(playerid, pickupid)` retornar
     1, pare ali;
   - `OnDialogResponse` -> idem com
     `BlessBanker_OnDialogResponse(playerid, dialogid, response,
     listitem, inputtext)`;
   - `OnPlayerCommandText` -> idem com
     `BlessBanker_OnPlayerCommandText(playerid, cmdtext)` (se a GM
     usa zcmd/y_commands, crie os comandos chamando as mesmas
     funcoes: menu/saldo/extrato/dialogs).
   Se a GM nao tiver esses callbacks, defina
   `BLESS_BANKER_CALLBACKS_PROPRIOS` antes do include.
6. Compile a GM, suba no servidor de teste e valide nesta ordem:
   `/banco` longe do banco (recusa), perto do NPC (menu), deposito
   pequeno (mao debita, conta credita, protocolo `BBR-BAN-`),
   saque pequeno, transferencia p/ outro nick, extrato, emprestimo
   e pagamento, repetir clique (nao duplica), painel fora do ar
   (nada mexe na mao).
7. So depois anuncie aos jogadores. Antes disso, nada de divulgar
   banco funcionando.

Comandos no jogo: `/banco` (menu no NPC/caixa), `/saldo` e
`/extrato` (em qualquer lugar), `/depositar`, `/sacar`,
`/transferir`, `/emprestimo`, `/pagaremprestimo` (dialogs; operacao
so perto do banco).

## Limites honestos

- **So funciona apos colar/compilar na GM** e definir o token no
  Render. Painel/APK sozinhos nao movimentam dinheiro no jogo.
- `a_http` antigo pode nao fazer TLS e nao manda header: se a
  resposta do Render (HTTPS) nao chegar na GM, use o plugin
  `pawn-requests` com `Authorization: Bearer` e desligue o token no
  body. Teste no servidor de teste antes de anunciar.
- Render free tem disco efemero: o SQLite (contas, ledger, fila)
  some em deploy/restart, igual diamantes/IA juiza. Protocolo e
  extrato sao o registro p/ staff reconstruir; banco persistente e
  o proximo passo p/ dinheiro de verdade dos jogadores.
- Saldo do APK e espelho por nick (sem login do jogador): quem sabe
  o nick ve saldo/extrato. Por isso o APK nao movimenta nada.
- Emprestimo e simples (1 ativo, juros fixos, sem cobranca
  automatica de vencido): vencido aparece no saldo/extrato p/ staff
  cobrar; nao bloqueia o jogador sozinho.
