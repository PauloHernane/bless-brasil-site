# Sistema de gamemode no site/painel (BBR-GM)

Publicado com aprovação do Paulo em 2026-12-31. Página:
`https://bless-brasil-painel-admin.onrender.com/gamemode`

## Fluxo
1. **Subir** — cidade (Brasília/Rio/Goiás/Teste), autor, o que mudou e
   arquivo `.pwn`/`.amx`/`.zip`/`.inc` até 200 MB. Salva na quarentena
   pelo SHA-256; arquivo repetido não duplica. Protocolo `BBR-GM-000001`.
2. **Validação automática** — extensão, zip corrompido/perigoso e segredo
   detectado (token Discord, `rcon_password`, chave privada, senha em
   código) reprovam antes de qualquer aprovação.
3. **Ler** — detalhe + auditoria completa pelo protocolo.
4. **Autorizar/reprovar, distribuir, rollback, baixar** — só fundador
   logado no painel ou token `BLESS_GAMEMODE_ADMIN_TOKEN` (criado pelo
   `/chave` no Discord e colado direto no Environment do Render, nunca
   no chat). É esse token que permite à Pipa ler e baixar com a
   autorização do Paulo; todo download entra na auditoria.
5. **Distribuir** gera pacote `<cidade>-v<versão>-BBR-GM-000001.zip` com
   `MANIFESTO.json`. **Não troca a gamemode no servidor do jogo** — essa
   etapa segue separada, com aprovação do Paulo e rollback preservado.

## Acesso
- Fundador (sessão do painel): tudo.
- Administrador (sessão): subir, listar e ler.
- Token: tudo (Pipa/Paulo).
- Sem login e sem token: nada.

## Limites honestos
- Disco do Render free é efêmero: o banco de protocolos/auditoria entra
  no backup privado existente, mas os arquivos grandes da quarentena
  podem sumir num redeploy — nesse caso, subir de novo (o hash reconhece).
- Testar primeiro com gamemode de teste antes de qualquer oficial.
