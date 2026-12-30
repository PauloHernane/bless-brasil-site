# Senhas salvas + sistema só desliga se o Paulo apertar

## O que o Paulo pediu
- Tema/sistema que só desliga se ele apertar para desligar.
- Senhas ficam salvas.
- Se necessário, outro código de ativação.

## Por que hoje some
Render free: disco temporário (apaga em deploy/restart) e o serviço
dorme sem uso. Login/senha criados vivem nesse disco.

## Solução entregue (sem gastar, sem conta nova)
1. **Backup automático criptografado** de todas as contas (jogador,
   administração/fundador, diamantes, processos, aparelhos, fórum)
   para o canal privado 🔐 acessos-do-paulo no Discord, a cada
   5 minutos se algo mudou, e na hora pelo botão "Fazer backup agora".
   Senha nunca em texto puro: no banco só hash, e o arquivo vai
   criptografado com chave de segredo que vive nas variáveis do Render.
2. **Restauração automática ao acordar**: disco apagou → baixa o backup
   mais recente, confere e restaura antes de abrir qualquer banco.
   Login e senha continuam os mesmos depois de deploy/restart/sono.
3. **Interruptor ⏻ só do fundador**: botão LIGAR/DESLIGAR no painel.
   Desligado = manutenção para jogadores/público; Paulo continua
   entrando e religa quando quiser. Ninguém mais desliga, e o estado
   entra no backup (não religa sozinho num restart).
4. **Código de ativação novo** só se não houver admin restaurado:
   gerado novo, postado só no canal privado marcando o Paulo, uso
   único, 24h. Código antigo nunca vale de novo.

## Limite honesto
- O Render free ainda **dorme** sem uso (não dá para impedir sem
  pagar). Diferença: acorda sozinho no primeiro acesso, com contas e
  senhas no lugar. "Desligado" de verdade só pelo botão do Paulo.
- Quem tem Administrator no Discord consegue ver o canal privado;
  por isso o backup vai criptografado, não só escondido.
- Definir `BLESS_BACKUP_CHAVE` no Render (segredo longo do Paulo,
  nunca no chat) antes de trocar token do bot/senha legada.

## Ordem segura de ativação (preservar o acesso atual)
Estado conferido em 2026-12-30: `/api/admin/estado` =
`configurado: true` — o acesso do Paulo já existe no disco atual.
Publicar agora apagaria esse banco antes do primeiro backup.
Portanto:
1. Paulo confirma que entra no painel com o acesso criado.
2. Publicar este pacote num único deploy aprovado por ele.
3. Nesse boot, como ainda não há backup, sai **um último código de
   ativação novo** no canal privado marcando o Paulo; ele recria o
   acesso uma vez (mesmo login Dg_Games, senha que ele escolher).
4. O backup automático nasce em seguida; daí em diante nenhum
   deploy/restart apaga login/senha, e o interruptor passa a valer.
5. Conferir `/health` e a mensagem `BLESS-BACKUP-V1` no canal privado;
   teste final: reiniciar o serviço e entrar com a mesma senha.

Arquivos: `backend/persistencia.py`, `tests/test_persistencia.py`
(5/5 passando), `INTEGRACAO-painel.md` (encaixe exato no painel.py,
tela e render.yaml).
