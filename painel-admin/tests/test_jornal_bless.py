#!/usr/bin/env python3
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
tmp = tempfile.mkdtemp()
os.environ["PAINEL_STATE_DIR"] = tmp
os.environ["DISCORD_PAINEL_DB"] = str(Path(tmp) / "teste.db")

import bless_news
import jornal_bless

agora = int(time.time())
# Noticias reais na fila da Bless News (com IP para testar a trava).
bless_news.registrar_evento(
    "cidade_evento", "Réveillon na Praia do Rio confirmado",
    "Fogos e sorteio na virada", agora=agora - 3600)
bless_news.registrar_evento(
    "recrutamento", "Recrutamento de líder aberto: SMT",
    "conecte em 144.217.64.5:6797", agora=agora - 1800)
bless_news.registrar_evento(
    "cadastro_aprovado", "Maria_Silva entrou para o Hospital", "",
    agora=agora - 900)

edicao = jornal_bless.gerar_edicao(agora)
assert edicao["numero"] == 1, edicao
assert "Réveillon" in edicao["manchete"], edicao["manchete"]
assert "governo" in edicao["secoes"] and "cidadaos" in edicao["secoes"]
# Idempotente no mesmo dia.
assert jornal_bless.gerar_edicao(agora)["numero"] == 1

payload = jornal_bless.payload_discord(edicao)
texto = json.dumps(payload, ensure_ascii=False)
assert "@here" in payload["content"]
assert "144.217" not in texto, "IP vazou no jornal"
assert "JORNAL BLESS BRASIL" in texto

ini = jornal_bless.ini_jogo(edicao)
assert "Manchete=" in ini and "Secoes=" in ini and "144.217" not in ini

html = jornal_bless.html_jornal(edicao)
assert "JORNAL BLESS BRASIL" in html and "Réveillon" in html

posts, escritos = [], {}
resultado = jornal_bless.publicar(
    agora, poster=lambda p: posts.append(p) or True,
    escritor_jogo=lambda caminho, conteudo: escritos.update(
        {caminho: conteudo.decode()}))
assert resultado["discord"] and resultado["jogo"] and resultado["site"]
assert len(posts) == 1
assert "/scriptfiles/JornalBless/edicao.ini" in escritos
# Republicar nao duplica post no Discord.
jornal_bless.publicar(agora, poster=lambda p: posts.append(p) or True)
assert len(posts) == 1

feed = jornal_bless.feed_publico()
assert feed["numero"] == 1 and feed["secoes"]

# Dia sem noticia: edicao de servicos, sem inventar fato.
amanha = agora + 2 * 86400
edicao2 = jornal_bless.gerar_edicao(amanha)
assert edicao2["numero"] == 2
assert "tranquila" in edicao2["manchete"]
assert "agenda" in edicao2["secoes"]

print("test_jornal_bless: OK")
