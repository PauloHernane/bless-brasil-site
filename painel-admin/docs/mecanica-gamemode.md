# Sistema de Mecânica — integração gamemode

Painel já registra pedidos (`POST /apk/mecanica/pedido`, protocolo
`BBR-MEC-XXXXXX`), catálogo/preços/estoque (`GET /apk/mecanica`) e fila
pro gamemode (`POST /gamemode/mecanica/fila`, token staff/IA juíza).
Aplicar no veículo dentro do jogo depende de colar este fluxo no
gamemode — servidor não foi alterado.

## Fluxo no jogo
1. Jogador na oficina ou `/mecanico` (guincho): dialog de serviços com
   preço e tempo da tabela; confirma e debita dinheiro do jogo.
2. Cria pedido no painel; mecânico de plantão recebe aviso e aceita
   (`EM_SERVICO`), patente mínima por serviço conferida.
3. Tempo de serviço com barra de progresso; veículo travado na baia.
4. Aplica efeito: `RepairVehicle`, `ChangeVehicleColor`,
   `AddVehicleComponent` (rodas/neon via objeto), altura/cambagem via
   variáveis do veículo + suspensão, adesivo via objeto/textdraw.
5. `ENTREGUE`: comissão do mecânico por patente (10–30%), restante vai
   pro caixa da oficina/dono. Estoque de peças baixa 1 por serviço;
   sem estoque, serviço indisponível até reposição (emprego de entrega
   de peças repõe).

## Guincho
`/guincho` cobra R$350, marca localização, mecânico com Tow Truck
aceita, reboca até a oficina; cancelamento devolve metade.

## Patentes
Aprendiz 10% · Mecânico 15% · Sênior 20% · Chefe 25% · Dono 30%.
Promoção por serviços entregues + bate-ponto; dono compra/aluga oficina
e recebe o caixa, define reposição de estoque.
