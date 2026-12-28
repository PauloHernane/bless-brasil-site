#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="testador-")
os.environ["PAINEL_STATE_DIR"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import discord_painel
import lari
import manutencao_ia
import personagem_testador as testador


def estados(cidade="conectado"):
    ids = ["cidade", "apk", "discord", "optiklink", "render",
           "cartorio_justica", "tickets", "loja_pix", "recrutamento",
           "bate_ponto", "jornal", "bless_news", "musica", "site",
           "github"]
    return {"sistemas": [{"id": i, "estado": cidade if i == "cidade"
                          else "conectado", "detalhe": "ok"}
                         for i in ids]}


class TestTestador(unittest.TestCase):
    def setUp(self):
        testador.GUARDIA = manutencao_ia
        self.relatorios = []
        testador.LARI_LOG = self.relatorios.append
        testador.LOG_ADMIN = self.relatorios.append

    def test_personagem_ficticio_sem_senha(self):
        self.assertFalse(testador.PERSONAGEM["conta_real"])
        self.assertIsNone(testador.PERSONAGEM["senha"])
        locais = [l for _e, l, _s, _p in testador.ROTA]
        self.assertTrue(any("Entrada" in l for l in locais))
        self.assertTrue(any("Saida" in l for l in locais))

    def test_rota_ok_relata_lari(self):
        testador.CONECTE_DADOS = lambda: estados()
        texto = testador.executar_rota("discord:1", varredura=False)
        self.assertIn("ROTA-", texto)
        self.assertIn("Resumo", texto)
        self.assertTrue(any("TESTADOR" in r for r in self.relatorios))

    def test_falha_vira_bug_e_correcao_segura(self):
        testador.CONECTE_DADOS = lambda: estados(cidade="offline")
        texto = testador.executar_rota("discord:1", varredura=False)
        self.assertIn("Bug `BUG-", texto)
        self.assertIn("COR-", texto)
        cors = manutencao_ia.correcoes_abertas(100)
        self.assertTrue(any(c["status"].startswith("aguardando")
                            for c in cors))

    def test_lari_manda_testador(self):
        testador.CONECTE_DADOS = lambda: estados()
        lari.TESTADOR = testador
        texto = lari.executar_ordem(
            "Lari, roda o testador", origem="discord",
            identidade=lari.OWNER_ID, ator="discord:owner")
        self.assertIn("TESTADOR_BLESS", texto)

    def test_acoes_admin(self):
        for acao in ("uni-testador-rodar", "uni-testador-status",
                     "uni-testador-historico"):
            self.assertIn(acao, discord_painel.ACOES_ADMIN)
            self.assertTrue(discord_painel.ACOES_ADMIN[acao][3])


if __name__ == "__main__":
    unittest.main()
