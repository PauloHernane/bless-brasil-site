# Diamantes — integração gamemode

Taxa: R$ 1 = 10 diamantes (`DIAMANTES_POR_REAL`). Doação confirmada
credita automático na carteira do nick (servidor brasilia).
Troca: 10 diamantes = R$ 10.000 do jogo.

Loja (diamantes): VIP Bronze 30d 100 · VIP Ouro 30d 200 · Skin 80 ·
Carro esportivo 300 · Moto 150 · Kit arma 120 · Troca dinheiro 10.

## Fluxo
1. Jogador compra no APK: saldo debita, pedido `BBR-DIA-XXXXXX`
   fica `PENDENTE_ENTREGA`.
2. Gamemode consulta (token staff): `POST /gamemode/diamantes/pedidos`
   e entrega VIP/skin/veículo/arma/dinheiro ao nick online.
3. Gamemode confirma: `POST /staff/diamantes/entregue {protocolo}`.
4. HUD: gamemode consulta `GET /apk/diamantes?nick=X&servidor=brasilia`
   no login e mostra 💎 saldo; atualizar após entrega.

Sem esse código no gamemode, entrega é manual pela staff com o
protocolo. Saldo/histórico já funcionam no painel/APK.
