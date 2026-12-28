import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "backend"))
os.environ.setdefault("PAINEL_STATE_DIR",
                      tempfile.mkdtemp(prefix="apk-manut-"))

import apk_manutencao as am  # noqa: E402
import discord_painel as dp  # noqa: E402
import manutencao_ia as guardia  # noqa: E402


class ApkManutencaoTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        am.DB_PATH = base / "apk.db"
        guardia.DB_PATH = base / "guardia.db"
        am.GUARDIA = guardia
        am.BOT_MANUTENCAO = None
        am.CONECTE = lambda: "conecte ok"
        am.AUDITAR = lambda *a: None
        am.LOG_ADMIN = lambda *a: None

    def test_status_tem_oficial_e_teste(self):
        texto = am.texto_status()
        self.assertIn("120 / build_1.1.5", texto)
        self.assertIn("149 / build_1.4.4", texto)
        self.assertIn("SOMENTE O FUNDADOR", texto)

    def test_registrar_bug_varios_sistemas(self):
        r = am.registrar_bug("discord", "Bot nao responde",
                             "menu travado", "alta", "fundador")
        self.assertIn("BUG-", r)
        self.assertIn("TAREFA-", r)
        with self.assertRaises(ValueError):
            am.registrar_bug("inexistente", "Bug qualquer",
                             "", "media", "fundador")

    def test_log_gera_relatorio_e_tarefa(self):
        log = ("BLESS BRASIL - LOG DE ENTRADA\n"
               "app: build_1.4.4 (149)\n"
               "aparelho: Xiaomi | Android 17\n"
               "sinal: 11\nendereco: 0x4d\n"
               "pc: 0x0 (libGTASA+0x489444)\n"
               "ultimo arquivo: TEXT/AMERICAN.GXT\n"
               "marco: showDialog 2\n")
        r = am.relatorio_log(log, "fundador")
        self.assertIn("REL-", r)
        self.assertIn("COR-", r)
        self.assertIn("TAREFA-", r)

    def test_promover_so_apos_teste_confirmado(self):
        am.registrar_versao_teste(
            150, "build_1.4.5",
            "https://github.com/PauloHernane/bless-brasil-site/"
            "releases/download/1.4.5/bless.apk",
            "a" * 64, "correcao entrada", "fundador")
        with self.assertRaises(ValueError):
            am.promover("APK-150", "fundador")
        am.confirmar_teste("150", "SIM", "fundador")
        r = am.promover("APK-150", "fundador")
        self.assertIn('"versionCode": 150', r)
        self.assertIn("update.json", r)

    def test_url_fora_do_github_oficial_recusada(self):
        with self.assertRaises(ValueError):
            am.registrar_versao_teste(
                151, "build_1.4.6", "https://exemplo.com/bless.apk",
                "", "", "fundador")

    def test_pedir_atualizacao_e_rollback(self):
        r = am.pedir_atualizacao("apk", "corrigir entrada",
                                 "fundador")
        self.assertIn("aguardando build teste", r)
        r = am.rollback("APK-149", "travou apos senha", "fundador")
        self.assertIn("Rollback pedido", r)
        self.assertIn("rollback", am.texto_historico().lower())

    def test_categoria_so_fundador(self):
        cats = {c[0] for c in dp.CATEGORIAS_ADMIN}
        self.assertIn("apk_manutencao", cats)
        for acao, (cat, _r, _e, so_fund, _c) in \
                dp.ACOES_ADMIN.items():
            if cat == "apk_manutencao":
                self.assertTrue(so_fund, acao)

    def test_botao_bloqueia_nao_fundador(self):
        interacao = {"member": {"user": {"id": "123"},
                                "roles": []},
                     "data": {"custom_id": "apkmanut:status"}}
        r = dp.tratar_componente(interacao)
        self.assertIn("SOMENTE DO FUNDADOR",
                      r["data"]["content"])


if __name__ == "__main__":
    unittest.main()
