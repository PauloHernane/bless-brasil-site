# Manual de operação automática — Bless Brasil

Este manual é para a staff. Ele explica o que os bots fazem sozinhos,
o que eles **não** fazem, e como agir em cada alerta.

> Verdade importante: os bots **não substituem uma pessoa programando**.
> Eles vigiam, avisam, reiniciam o servidor de jogo com trava, refixam
> anúncio e lembram ticket parado. Correção nova de código, APK novo e
> decisão de punição/pagamento continuam precisando de humano (Paulo,
> staff ou a Muse quando houver crédito).

## Onde os alertas chegam

- Canal de logs/staff do Discord (logs-admin). O mesmo canal recebe os
  relatórios automáticos de erro do APK.
- Ticket do jogador: quando o erro do APK tem causa conhecida e o app
  informa o canal do ticket, a Patroa responde lá com o passo de
  correção. Sem canal informado, fica só no log da staff.

## O que é checado sozinho (a cada 5 minutos)

1. Painel público (`/health`).
2. Site oficial.
3. `update.json`: lê, confere campos essenciais e testa os links de
   APK, cache (cidade) e dados pedindo só o primeiro byte.
4. Servidor de jogo: estado na OptikLink + resposta do jogo.

Alerta só sai quando a falha se confirma em 2 checagens seguidas, e
sai outro aviso quando volta. Não é spam a cada 5 minutos.

**Limite honesto:** o monitor mora dentro do painel. Se o painel
inteiro cair (Render fora do ar), ele não consegue avisar — nesse caso
quem percebe é a staff/jogador, e o caminho é olhar o Render.

## O que ele corrige sozinho (somente o seguro)

### Servidor de jogo offline
- Espera 10 minutos offline confirmado.
- Envia reinício pela OptikLink.
- Trava anti-loop: no máximo 2 reinícios em 6 horas, com pelo menos
  30 minutos entre tentativas. Cada tentativa é anunciada no log.
- Se atingir o teto, ele para e pede staff. Não fica reiniciando sem
  parar.

**Staff:** se vier “teto de reinícios atingido”, olhar o servidor na
OptikLink (log do gamemode) antes de reiniciar de novo na mão.

### Guia de instalação nos anúncios
- Confere a cada 6 horas se o guia “COMO BAIXAR E ENTRAR” continua
  fixado nos anúncios do Principal, Organizações e Tickets.
- Se só desafixou, refixa. Se a mensagem sumiu, reposta e fixa.
- No máximo 1 ação por canal por dia.

### Ticket parado
- Ticket aberto sem atualização há 72 horas recebe um lembrete da
  Patroa no próprio canal, no máximo 1 vez por dia por ticket.
- Ele **não fecha** ticket sozinho. Quem fecha é a staff, com
  protocolo.

### Erro do APK / compatibilidade do celular
O app envia somente dados técnicos: versão, modelo, Android,
arquitetura, RAM, espaço livre, etapa e trecho do erro. Nada de conta,
senha ou conversa.

O bot classifica por regras conhecidas, por exemplo:
- arquivo do jogo não extraído (`libGTASA.so`);
- defeito de compilação do APK (`NoSuchFieldError` etc.);
- cidade/cache não baixado, download corrompido/hash;
- sem internet, permissão negada, assinatura diferente;
- Android antigo, arquitetura sem biblioteca, pouco espaço, pouca RAM.

No log da staff ele mostra causa provável, ação recomendada e
contagem das últimas 24 horas: mesmo aparelho, mesmo Android+causa e
mesma causa. Se repetir muito (3+ no mesmo Android+causa ou 5+ na
mesma causa), marca **“Padrão repetido”**.

**Staff:** padrão repetido no mesmo Android/modelo geralmente é
compatibilidade ou defeito da versão do APK, não erro do jogador.
Juntar os relatos, anotar modelo/Android/versão e escalar para
correção. Não mandar todo mundo desinstalar sem saber a causa.

## O que continua precisando de humano/Muse

- Programar correção nova (APK, gamemode, painel, bot).
- Publicar APK/release e mudar `update.json` com versão nova.
- Trocar senha, token, chave ou permissão de cargo/canal.
- Banir, punir, reembolsar, entregar item/dinheiro.
- Apagar canal, mensagem em massa ou qualquer coisa destrutiva.
- Decidir anúncio oficial e regra nova da cidade.

## Como agir em cada alerta

| Alerta | Primeira ação da staff |
|---|---|
| Painel/site caiu | Abrir o endereço; se confirmar, olhar Render/GitHub Pages e avisar no Discord que está em manutenção. |
| update.json/link quebrado | Não mandar jogador baixar. Conferir o link no site/Drive/GitHub e escalar para corrigir o `update.json`. |
| Jogo offline + reinício automático | Esperar alguns minutos e testar entrar. Se voltar, só registrar. |
| Teto de reinícios | Olhar log do servidor na OptikLink; não reiniciar em loop. |
| Guia refixado/repostado | Só conferir se o texto está certo nos anúncios. |
| Ticket parado lembrado | Staff assume o ticket ou fecha com protocolo se já resolveu. |
| Erro de APK conhecido | Seguir a “ação recomendada” do alerta com o jogador. |
| Padrão repetido de APK | Agrupar modelo/Android/versão e escalar para correção; avisar jogadores afetados. |

## Configuração (variáveis no Render, sem segredo no código)

- `AUTONOMIA_ATIVA=1` liga/desliga o monitor.
- `AUTONOMIA_INTERVALO_SEG=300` intervalo das checagens.
- `AUTONOMIA_JOGO_OFFLINE_SEG=600` espera antes do reinício.
- `AUTONOMIA_RESTART_MAX=2` e `AUTONOMIA_RESTART_JANELA_SEG=21600`
  teto de reinícios automáticos.
- `DISCORD_AUTONOMIA_LOG_CHANNEL_ID` canal dos alertas (padrão:
  logs-admin).

Token do bot e chave da OptikLink continuam só nas variáveis do
Render. Nunca colar segredo no Discord, no GitHub ou neste manual.
