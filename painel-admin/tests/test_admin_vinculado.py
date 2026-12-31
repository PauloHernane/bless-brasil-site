#!/usr/bin/env python3
"""Admin entra no painel com o mesmo login do site/jogo."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="bless-admin-vinculado-")
os.environ["PAINEL_STATE_DIR"] = _tmp
os.environ["CONTAS_JOGADOR_DB_PATH"] = str(Path(_tmp) / "contas.db")
os.environ["ADMIN_CONTAS_DB_PATH"] = str(Path(_tmp) / "admin.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import admin_vinculado  # noqa: E402
import contas_jogador  # noqa: E402


class TestAdminVinculado(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        contas_jogador.registrar(
            "Admin_Teste", "admin.teste@example.com", "senha-teste-1",
            "brasilia", "127.0.0.1")
        contas_jogador.staff_trocar_papel("Admin_Teste", "administrador")
        contas_jogador.registrar(
            "Jogador_Teste", "jogador.teste@example.com", "senha-teste-2",
            "brasilia", "127.0.0.1")

    def test_admin_entra_com_login_do_site_jogo(self):
        vinc = admin_vinculado.autenticar(
            "Admin_Teste", "senha-teste-1", "127.0.0.1")
        self.assertEqual(vinc["papel"], "administrador")
        self.assertEqual(vinc["nick"], "Admin_Teste")
        self.assertTrue(vinc["vinculado_site_jogo"])
        self.assertIn("brasilia", vinc["servidores"])
        self.assertIn("contas.ver", vinc["permissoes"])
        self.assertTrue(vinc["_conta_token"])

    def test_jogador_comum_nao_entra(self):
        with self.assertRaises(admin_vinculado.ErroVinculo) as ctx:
            admin_vinculado.autenticar(
                "Jogador_Teste", "senha-teste-2", "127.0.0.1")
        self.assertEqual(ctx.exception.status, 403)

    def test_senha_errada_401_generico(self):
        with self.assertRaises(admin_vinculado.ErroVinculo) as ctx:
            admin_vinculado.autenticar(
                "Admin_Teste", "senha-errada", "127.0.0.1")
        self.assertEqual(ctx.exception.status, 401)


if __name__ == "__main__":
    unittest.main()
