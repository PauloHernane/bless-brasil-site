# 🧠 TILA — IA de pesquisa e construção do Bless Brasil

Comando Discord **`/tila`**, somente **administração alta (Paulo)** —
conferido pelo ID imutável da conta dona; cargo de outra pessoa não
autoriza. Registrado com permissão padrão Administrator e resposta
efêmera pelo endpoint de interações existente.

## Comandos

| Comando | O que faz |
|---|---|
| `/tila acao:pesquisar texto:<...>` | Pesquisa na web, cria protocolo `BBR-TILA-000001`, mostra fontes e veredito de direitos |
| `/tila acao:direitos texto:<...>` | Confere licença/direitos (liberado, copyleft, bloqueado, desconhecido) |
| `/tila acao:baixar texto:<url https> protocolo:<...>` | Baixa para quarentena com SHA-256; nunca executa; sem licença clara exige aprovação antes |
| `/tila acao:montar protocolo:<...>` | Inventário seguro do pacote; ignora caminho perigoso; nada executado |
| `/tila acao:aprovar protocolo:<...> texto:<motivo>` | Só Paulo aprova; registrado quem/quando/motivo |
| `/tila acao:recusar protocolo:<...> texto:<motivo>` | Recusa trava o protocolo |
| `/tila acao:construir protocolo:<...>` | Só constrói protocolo aprovado; sem executor ligado entrega o plano; nunca publica sozinha |
| `/tila acao:status` / `historico` / `ajuda` | Estado, auditoria e ajuda |

## Direitos

- **Liberado**: MIT/BSD/Apache/WTFPL/CC0 e afins — usar com crédito e
  texto da licença.
- **Copyleft**: GPL/AGPL/LGPL — só cumprindo a licença.
- **Bloqueado**: sem licença, direitos reservados, vazado/pirata —
  não baixar nem copiar código/arte/marca; adaptar a ideia ou pedir
  autorização do autor.
- **Desconhecido**: tratado como sem direito até conferir; baixar,
  montar e construir só com aprovação do Paulo.

## Segurança

- Só HTTPS, extensões em lista segura (sem `.exe`/script solto),
  limite de 200 MB (`TILA_MAX_DOWNLOAD`), quarentena separada.
- Download nunca é executado; montar é só inventário.
- Construir exige protocolo aprovado; publicação continua item a
  item com aprovação do Paulo.
- Auditoria completa em `tila_auditoria` + auditoria do painel.

## Arquivos

- `tila.py` — módulo (também copiado para
  `painel-admin/backend/tila.py` no repo do site/painel).
- Integração em `discord_painel.py`: `import tila`, handler
  `/tila` com `eh_admin_alto`, registro em
  `registrar_comandos_doacoes()` e `tila.AUDITAR = auditar`.
- `tests/test_tila.py` — 9 testes passando.

## Ao vivo

Publicado com aprovação do Paulo: o backend no Render registra o
`/tila` ao subir (guild principal ou global se a guild estiver no
teto de 100 comandos). O `/health` anuncia `tila_ia_construtora`.

Ainda opcional: ligar o executor de construção (`tila.CONSTRUIR`)
ao fluxo de build aprovado e um canal privado de log
(`tila.LOG_CANAL`). Construir/publicar continua só com protocolo
aprovado pelo Paulo; cidade oficial e APK intactos.
