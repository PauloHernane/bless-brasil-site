#!/usr/bin/env python3
"""Liberacao de contas: player direto, admin alto aprova, sem senha atual."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))


class LiberacaoContasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PAINEL_STATE_DIR"] = self.tmp.name
        os.environ["CONTAS_JOGADOR_DB_PATH"] = str(
            Path(self.tmp.name) / "contas.db")
        os.environ["ADMIN_CONTAS_DB_PATH"] = str(
            Path(self.tmp.name) / "admin.db")
        os.environ["CADASTRO_DISCORD_DB"] = str(
            Path(self.tmp.name) / "cadastro.db")
        os.environ.pop("DISCORD_BOT_TOKEN", None)
        import admin_contas
        import cadastro_discord
        import contas_jogador
        self.admin = importlib.reload(admin_contas)
        self.cj = importlib.reload(contas_jogador)
        self.cd = importlib.reload(cadastro_discord)
        self.cj._registrar_discord = lambda *a, **k: None

    def tearDown(self):
        self.tmp.cleanup()

    def test_player_conta_site_libera_direto_e_painel_gerencia(self):
        criado = self.cj.registrar("Player_Um", "um@exemplo.com",
                                   "senha123", "brasilia", "10.0.0.1")
        self.assertTrue(criado["acesso_liberado"])
        conta_id = criado["perfil"]["conta"]["id"]
        lista = self.cj.admin_listar_contas(ver_email=True)
        self.assertEqual(lista["contagens"]["aprovadas"], 1)
        self.assertEqual(lista["contagens"]["pendentes"], 0)
        texto = json.dumps(lista)
        self.assertNotIn("senha_hash", texto)
        self.assertNotIn("senha123", texto)
        # bloquear revoga sessao e login avisa; liberar volta
        self.cj.admin_alterar_status("paulo", "fundador", conta_id,
                                     "BLOQUEADA", "teste")
        with self.assertRaises(self.cj.ErroConta) as ctx:
            self.cj.login("Player_Um", "senha123", "10.0.0.2")
        self.assertIn("bloqueada", ctx.exception.mensagem)
        lista = self.cj.admin_listar_contas(status="BLOQUEADA")
        self.assertEqual(lista["contagens"]["bloqueadas"], 1)
        self.cj.admin_alterar_status("paulo", "fundador", conta_id,
                                     "ATIVA")
        login = self.cj.login("Player_Um", "senha123", "10.0.0.3")
        self.assertTrue(login["ok"])

    def test_reset_temporario_sem_mostrar_senha_atual(self):
        criado = self.cj.registrar("Player_Dois", "dois@exemplo.com",
                                   "minha-senha", "rj", "10.0.1.1")
        conta_id = criado["perfil"]["conta"]["id"]
        reset = self.cj.admin_reset_senha_temporaria(
            "admin1", "administrador", conta_id)
        self.assertTrue(reset["senha_temporaria"].startswith("Bless-"))
        with self.assertRaises(self.cj.ErroConta):
            self.cj.login("Player_Dois", "minha-senha", "10.0.1.2")
        login = self.cj.login("Player_Dois", reset["senha_temporaria"],
                              "10.0.1.3")
        self.assertTrue(login["senha_temporaria"])
        self.cj.trocar_senha(conta_id, reset["senha_temporaria"],
                             "nova-senha-6")
        login = self.cj.login("Player_Dois", "nova-senha-6", "10.0.1.4")
        self.assertFalse(login["senha_temporaria"])
        aud = self.cj.admin_auditoria_contas()
        self.assertTrue(any(
            a["evento"] == "conta_senha_temporaria_gerada" for a in aud))
        self.assertNotIn(reset["senha_temporaria"], json.dumps(aud))

    def test_revogar_sessoes_e_aparelhos(self):
        criado = self.cj.registrar("Player_Tres", "tres@exemplo.com",
                                   "senha123", "brasilia", "10.0.2.1")
        conta_id = criado["perfil"]["conta"]["id"]
        codigo = self.cj.gerar_codigo_apk(conta_id, "brasilia")
        pareado = self.cj.parear_apk(codigo["codigo"], "POCO",
                                     "10.0.2.2", aparelho_id="aparelho-um-1234567890")
        self.assertTrue(pareado["token"])
        rev = self.cj.admin_revogar_dispositivos("paulo", conta_id)
        self.assertEqual(rev["aparelhos_revogados"], 1)
        with self.assertRaises(self.cj.ErroConta):
            self.cj.sessao_apk(pareado["token"])

    def test_papel_admin_so_administracao_alta(self):
        criado = self.cj.registrar("Player_Quatro", "q@exemplo.com",
                                   "senha123", "brasilia", "10.0.3.1")
        conta_id = criado["perfil"]["conta"]["id"]
        with self.assertRaises(self.cj.ErroConta):
            self.cj.admin_trocar_papel("mod", "moderador", conta_id,
                                       "administrador")
        self.cj.admin_trocar_papel("admin1", "administrador", conta_id,
                                   "administrador")
        with self.assertRaises(self.cj.ErroConta):
            self.cj.admin_trocar_papel("admin1", "administrador",
                                       conta_id, "fundador")
        self.cj.admin_trocar_papel("paulo", "fundador", conta_id,
                                   "fundador")
        with self.assertRaises(self.cj.ErroConta):
            self.cj.admin_alterar_status("admin1", "administrador",
                                         conta_id, "BLOQUEADA")

    def test_pedido_novo_admin_aprovacao_alta_sem_auto(self):
        self.admin.criar_fundador("paulo", "Paulo", "senha6",
                                  os.environ.get("ADMIN_SETUP_CODIGO", "")
                                  or self._codigo_setup(), "10.0.4.1")
        self.admin.criar_usuario("paulo", "admin1", "Admin Um",
                                 "senha6", "administrador",
                                 ator_papel="fundador")
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.solicitar_usuario("mod", "moderador", "novo1",
                                         "Novo", "senha6", "moderador")
        pedido = self.admin.solicitar_usuario(
            "admin1", "administrador", "novo1", "Novo Um", "temp123",
            "moderador")
        self.assertEqual(pedido["status"], "pendente")
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.login("novo1", "temp123", "10.0.4.2")
        with self.assertRaises(self.admin.ErroAdmin):  # auto-aprovacao
            self.admin.decidir_pedido("admin1", "administrador",
                                      pedido["id"], True)
        with self.assertRaises(self.admin.ErroAdmin):  # moderador nao
            self.admin.decidir_pedido("mod", "moderador",
                                      pedido["id"], True)
        decidido = self.admin.decidir_pedido("paulo", "fundador",
                                             pedido["id"], True)
        self.assertEqual(decidido["usuario"]["papel"], "moderador")
        sessao = self.admin.login("novo1", "temp123", "10.0.4.3")
        self.assertTrue(sessao["usuario"]["senha_temporaria"])
        # permissoes: administrador gerencia contas, moderador so ve
        self.assertIn("contas.gerenciar",
                      self.admin.permissoes_do_papel("administrador"))
        self.assertIn("admin.aprovar",
                      self.admin.permissoes_do_papel("administrador"))
        self.assertIn("contas.ver",
                      self.admin.permissoes_do_papel("moderador"))
        self.assertNotIn("contas.gerenciar",
                         self.admin.permissoes_do_papel("moderador"))

    def _codigo_setup(self):
        # Sem token do Discord o codigo nao e postado; usa env de teste.
        os.environ["ADMIN_SETUP_CODIGO"] = "BBR-TESTE-1234"
        return "BBR-TESTE-1234"

    def test_cadastro_discord_admin_so_admin_alto(self):
        mod = {"member": {"user": {"id": "111"},
                          "roles": ["1586021557568929875"],
                          "permissions": "0"}}
        adm = {"member": {"user": {"id": "222"},
                          "roles": ["1586918077742714980"],
                          "permissions": "0"}}
        self.assertFalse(self.cd._eh_admin_alto(mod))
        self.assertTrue(self.cd._eh_admin_alto(adm))
        lista = self.cd.listar_pedidos_painel()
        self.assertEqual(lista["pedidos"], [])


if __name__ == "__main__":
    unittest.main()
