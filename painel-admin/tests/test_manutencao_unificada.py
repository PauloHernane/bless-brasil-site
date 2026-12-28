#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="unif-")
os.environ["PAINEL_STATE_DIR"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import apk_manutencao
import bot_manutencao
import discord_painel
import manutencao_ia
import manutencao_unificada as uni


class TestUnificada(unittest.TestCase):
    def test_mapa_todos_servicos(self):
        texto = uni.texto_mapa()
        for sid in ("apk", "site", "cidade", "discord", "render",
                    "github", "optiklink", "loja_pix", "lari"):
            self.assertIn(sid, uni.SERVICOS)
        self.assertIn("MAPA", texto)
        self.assertNotIn("144.217", texto)

    def test_componentes(self):
        ids = [c["custom_id"] for row in uni.componentes()
               for c in row["components"]]
        self.assertIn("unif:status", ids)
        self.assertIn("unif:conecte", ids)
        self.assertIn("apkmanut:status", ids)
        self.assertIn("lari:status", ids)

    def test_status_agrega(self):
        uni.CONECTE_DADOS = lambda: {
            "resumo": {"conectado": 10, "parcial": 2,
                       "aguardando": 1, "offline": 0},
            "sistemas": [{"nome": "Discord", "estado": "aguardando",
                          "acao_necessaria": "token no Render"}]}
        texto = uni.texto_status("discord:1")
        self.assertIn("SOMENTE O PAULO", texto)
        self.assertIn("token no Render", texto)
        self.assertIn("UNI-", uni.texto_historico())

    def test_bug_e_atualizacao_roteiam(self):
        apk_manutencao.GUARDIA = manutencao_ia
        uni.APK = apk_manutencao
        texto = uni.registrar_bug("site", "Pagina inicial quebrada",
                                  "teste", "alta", "discord:1")
        self.assertIn("Bug", texto)
        texto = uni.pedir_atualizacao("github", "Atualizar backend",
                                      "discord:1")
        self.assertIn("Atualização pedida", texto)

    def test_sistema_sem_interruptor_nao_finge(self):
        uni.BOT = bot_manutencao
        texto = uni.sistema_definir("github", False, "discord:1")
        self.assertIn("sem fingir", texto)

    def test_acoes_admin_fundador(self):
        for acao in ("uni-status", "uni-conecte", "uni-mapa",
                     "uni-registrar-bug", "uni-atualizacao"):
            self.assertIn(acao, discord_painel.ACOES_ADMIN)
            self.assertTrue(discord_painel.ACOES_ADMIN[acao][3])
        cats = [c[0] for c in discord_painel.CATEGORIAS_ADMIN]
        self.assertIn("manutencao_unificada", cats)

    def test_botao_so_paulo(self):
        inter = {"member": {"user": {"id": "999"}, "roles": []},
                 "data": {"custom_id": "unif:status"}}
        r = discord_painel.tratar_componente(inter)
        self.assertIn("SOMENTE DO PAULO", r["data"]["content"])


if __name__ == "__main__":
    unittest.main()
