# Lojas e postos — integração gamemode (Pawn/open.mp)

Painel guarda negócios, donos, caixa, estoque, preços, promoções,
vendas e entregas. O gamemode entrega o item/veículo/combustível.
**Nada aqui altera o servidor sozinho** — colar/adaptar no gamemode
com aprovação do Paulo.

Base: `https://bless-brasil-painel-admin.onrender.com`
Token: header `X-Bless-Token` (mesmo da IA juíza) ou campo `token`.

## Consultar (público)
- `GET /apk/lojas` · `GET /apk/postos` — negócios, donos, itens,
  preço final, estoque, promoções, tanque e preço do litro.

## Vender na loja
`POST /gamemode/lojas/venda` `{negocio, comprador, item, quantidade, chave}`
- `chave` única por compra (ex.: `nick-tick`) = anti-duplicação.
- Resposta: `total` a debitar do jogador, `parte_dono` (70%),
  `imposto_prefeitura` (30%). Sem estoque → erro 400, não entregar.
- Armas legais: conferir licença do jogador ANTES de chamar.

## Abastecer / lavar
`POST /gamemode/postos/abastecer` `{posto, comprador, litros, chave}`
- Preço dinâmico: tanque cheio R$4,50/L, metade R$6,00, vazio R$7,50
  (dono ajusta ±20%, teto R$9,00). Lavagem R$100 (venda item `lavagem`
  via conveniência ou débito direto + registro).
- Sem combustível → erro; abrir entrega (abaixo).

## Emprego caminhoneiro
1. Tanque < 40% → `POST /gamemode/postos/entrega-abrir` `{posto}`
   gera protocolo BBR-ENTREGA (5.000L, paga R$1.200).
2. Caminhoneiro pega carga na refinaria, dirige ao posto, checkpoint.
3. `POST /gamemode/postos/entrega-concluir` `{protocolo, caminhoneiro}`
   → creditar `pagamento` ao caminhoneiro. Idempotente.

## Dono jogador
- Comprar negócio: staff registra `POST /staff/lojas/dono`
  `{negocio, dono}` após pagamento no jogo (preço em `preco_compra`).
- Dono ajusta preço/promoção/estoque: `POST /staff/lojas/preco`
  (preço limitado a 50%–200% do base, promoção até 70%: anti-fraude).
- Sacar caixa: `POST /staff/lojas/sacar-caixa` `{negocio, dono}`
  → creditar `sacado` ao dono no jogo.

## Exemplo Pawn (adaptar HTTP do gamemode)
```pawn
// Ao confirmar compra no dialog da loja:
format(body, sizeof(body),
  "{\"negocio\":\"loja-247-centro\",\"comprador\":\"%s\","
  "\"item\":\"lanche\",\"quantidade\":1,\"chave\":\"%s-%d\"}",
  nome, nome, GetTickCount());
HTTP(playerid, HTTP_POST, "bless-brasil-painel-admin.onrender.com/gamemode/lojas/venda",
     body, "OnLojaVenda");
// OnLojaVenda: se 200, debitar total e entregar item; senao avisar erro.
```

## Preços (economia auditada: payday civil ~R$350/20min)
Ver tabela em `lojas_postos.py` (CATALOGO) e comandos `/lojas` e
`/postos` no Discord. Resumo: 24/7 R$15–800 · roupas R$250–2.500 ·
armas legais R$400–8.000 + licença R$3.000 · mecânica R$180–15.000 ·
concessionária R$8.000–120.000 · celular/tablet R$80–2.500 ·
combustível R$4,50–9,00/L · lavagem R$100 · entrega caminhoneiro R$1.200.
