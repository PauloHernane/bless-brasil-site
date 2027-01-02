"""Testes das contas de administracao e do monitor geral.

Rodam sem rede e sem Discord: codigo de instalacao via variavel de
ambiente e bancos temporarios.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))


class AdminContasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PAINEL_STATE_DIR"] = self.tmp.name
        os.environ["ADMIN_CONTAS_DB_PATH"] = str(
            Path(self.tmp.name) / "admin.db")
        os.environ["ADMIN_SETUP_CODIGO"] = "BBR-ADMIN-TESTE-1234"
        for nome in ("admin_contas", "monitor_geral"):
            sys.modules.pop(nome, None)
        import admin_contas
        self.admin = admin_contas

    def tearDown(self):
        self.tmp.cleanup()

    def test_primeiro_acesso_exige_codigo_e_cria_fundador(self):
        estado = self.admin.estado_setup()
        self.assertFalse(estado["configurado"])
        self.assertEqual(estado["metodo"], "render")
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.criar_fundador(
                "paulo", "Paulo", "senha6", "CODIGO-ERRADO", "1.2.3.4")
        sessao = self.admin.criar_fundador(
            "paulo", "Paulo", "senha6", "BBR-ADMIN-TESTE-1234",
            "1.2.3.4")
        self.assertEqual(sessao["usuario"]["papel"], "fundador")
        self.assertTrue(self.admin.estado_setup()["configurado"])
        # Segundo setup nao cria outra conta.
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.criar_fundador(
                "outro", "Outro", "senha6", "BBR-ADMIN-TESTE-1234",
                "1.2.3.5")

    def test_recuperacao_fundador_nick_fixo_sem_outro_perfil(self):
        estado = self.admin.estado_setup()
        self.assertEqual(estado["fundador_login"], "Dg_Games")
        self.assertTrue(estado["recuperacao_disponivel"])
        pedido = self.admin.solicitar_codigo_recuperacao("1.2.3.4")
        self.assertEqual(pedido["fundador_login"], "Dg_Games")
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.recuperar_fundador(
                "nova-senha", "CODIGO-ERRADO", "1.2.3.4")
        sessao = self.admin.recuperar_fundador(
            "nova-senha", "BBR-ADMIN-TESTE-1234", "1.2.3.4")
        self.assertEqual(sessao["usuario"]["login"], "Dg_Games")
        self.assertEqual(sessao["usuario"]["papel"], "fundador")
        self.assertIsNotNone(
            self.admin.autenticar(sessao["_sessao_token"]))
        # Codigo de uso unico: nao vale de novo.
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.recuperar_fundador(
                "outra-senha", "BBR-ADMIN-TESTE-1234", "1.2.3.4")
        # Entra direto com a nova senha; continua uma conta so.
        entrada = self.admin.login("Dg_Games", "nova-senha", "1.2.3.4")
        self.assertEqual(entrada["usuario"]["login"], "Dg_Games")
        self.assertEqual(len(self.admin.listar_usuarios()), 1)

    def test_recuperacao_troca_senha_e_revoga_sessoes(self):
        self.admin.criar_fundador(
            "Dg_Games", "Paulo", "senha6", "BBR-ADMIN-TESTE-1234",
            "1.2.3.4")
        antiga = self.admin.login("Dg_Games", "senha6", "1.2.3.4")
        # Codigo novo (o do setup ja foi usado na criacao nao bloqueia
        # a recuperacao com codigo do canal privado).
        os.environ["ADMIN_SETUP_CODIGO"] = "BBR-ADMIN-NOVO-5678"
        sessao = self.admin.recuperar_fundador(
            "senha-nova", "BBR-ADMIN-NOVO-5678", "1.2.3.4")
        self.assertEqual(sessao["usuario"]["login"], "Dg_Games")
        self.assertIsNone(
            self.admin.autenticar(antiga["_sessao_token"]))
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.login("Dg_Games", "senha6", "1.2.3.4")
        self.admin.login("Dg_Games", "senha-nova", "1.2.3.4")
        self.assertEqual(len(self.admin.listar_usuarios()), 1)

    def test_senha_minima_seis(self):
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.criar_fundador(
                "paulo", "Paulo", "12345", "BBR-ADMIN-TESTE-1234",
                "1.2.3.4")

    def test_login_sessao_csrf_e_permissoes(self):
        self.admin.criar_fundador(
            "paulo", "Paulo", "senha6", "BBR-ADMIN-TESTE-1234",
            "1.2.3.4")
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.login("paulo", "errada", "1.2.3.4")
        sessao = self.admin.login("paulo", "senha6", "1.2.3.4")
        token = sessao["_sessao_token"]
        auth = self.admin.autenticar(token, rotacionar_csrf=True)
        self.assertEqual(auth["papel"], "fundador")
        self.assertTrue(self.admin.tem_permissao(
            auth["papel"], "admin.gerenciar"))
        self.assertTrue(self.admin.conferir_csrf(token, auth["csrf"]))
        self.assertFalse(self.admin.conferir_csrf(token, "csrf-falso"))
        self.assertFalse(self.admin.tem_permissao(
            "observador", "cidade.acoes"))
        self.assertTrue(self.admin.tem_permissao(
            "moderador", "cidade.acoes"))
        self.assertFalse(self.admin.tem_permissao(
            "moderador", "cidade.perigosas"))
        self.admin.logout(token)
        self.assertIsNone(self.admin.autenticar(token))

    def test_gestao_usuarios_e_ultimo_fundador(self):
        fundador = self.admin.criar_fundador(
            "paulo", "Paulo", "senha6", "BBR-ADMIN-TESTE-1234",
            "1.2.3.4")["usuario"]
        mod = self.admin.criar_usuario(
            "paulo", "staff1", "Staff", "senha6", "moderador")
        self.assertTrue(mod["senha_temporaria"])
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.alterar_usuario(
                "paulo", fundador["id"], papel="observador")
        self.admin.alterar_usuario("paulo", mod["id"], ativo=False)
        with self.assertRaises(self.admin.ErroAdmin):
            self.admin.login("staff1", "senha6", "1.2.3.4")
        usuarios = self.admin.listar_usuarios()
        self.assertEqual(len(usuarios), 2)
        self.assertNotIn("senha_hash", str(usuarios))


class MonitorGeralTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PAINEL_STATE_DIR"] = self.tmp.name
        for nome in ("admin_contas", "monitor_geral"):
            sys.modules.pop(nome, None)
        import monitor_geral
        self.monitor = monitor_geral
        # Sem rede nos testes.
        self.monitor._http = lambda url, timeout=4: {
            "ok": False, "status": None, "ms": 1, "corpo": b""}
        self.monitor._cache.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_coletar_sem_fontes_nao_inventa(self):
        dados = self.monitor.coletar({
            "servidor": {"online": True, "players": 2, "max": 50,
                         "hostname": "Bless Brasil Roleplay",
                         "gamemode": "Bless Brasil RP | Servidor "
                                     "Brasília",
                         "lista_query": [{"nome": "Dg_Games",
                                          "score": 10}]},
            "ponte": None, "recursos": None, "sqlite": {},
            "eventos": [], "ia": [], "ponte_ligada": True})
        bsb = dados["servidores"]["brasilia"]
        self.assertTrue(bsb["online"])
        self.assertEqual(bsb["jogadores_online"], 2)
        self.assertFalse(dados["servidores"]["rj"]["online"])
        self.assertIsNone(dados["economia"]["contas"]["total"])
        niveis = [a["nivel"] for a in dados["alertas"]]
        self.assertIn("media", niveis)  # RJ nao ligado
        self.assertNotIn("senha", str(dados).lower().replace(
            "com_senha", ""))


if __name__ == "__main__":
    unittest.main()
