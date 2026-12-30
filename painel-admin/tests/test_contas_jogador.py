import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["CONTAS_DISCORD_LOG"] = "0"

import contas_jogador as contas  # noqa: E402


class TestContasJogador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_antigo = contas.DB_PATH
        contas.DB_PATH = Path(self.tmp.name) / "contas.db"
        os.environ["DIAMANTES_DB_PATH"] = str(Path(self.tmp.name) / "dia.db")
        os.environ["CARTORIO_DB"] = str(Path(self.tmp.name) / "cartorio.db")
        os.environ["DISCORD_PAINEL_DB"] = str(Path(self.tmp.name) / "discord.db")

    def tearDown(self):
        contas.DB_PATH = self.db_antigo
        self.tmp.cleanup()

    def cadastrar(self):
        return contas.registrar(
            "Dg_Games", "paulo@example.com", "senha-bem-segura",
            "brasilia", "10.0.0.1")

    def test_cadastro_login_e_senha_so_hash(self):
        criado = self.cadastrar()
        self.assertEqual(criado["perfil"]["conta"]["nick"], "Dg_Games")
        self.assertEqual(len(criado["codigos_recuperacao"]), 6)
        with sqlite3.connect(contas.DB_PATH) as con:
            senha_hash = con.execute(
                "SELECT senha_hash FROM contas_jogador").fetchone()[0]
            tokens = [r[0] for r in con.execute(
                "SELECT token_hash FROM conta_sessoes")]
        self.assertTrue(senha_hash.startswith("pbkdf2_sha256$310000$"))
        self.assertNotIn("senha-bem-segura", senha_hash)
        self.assertNotIn(criado["_sessao_token"], tokens)

        login = contas.login("paulo@example.com", "senha-bem-segura",
                             "10.0.0.1")
        sessao = contas.sessao_web(login["_sessao_token"])
        self.assertTrue(sessao["logado"])
        with self.assertRaises(contas.ErroConta):
            contas.login("Dg_Games", "senha-errada-123", "10.0.0.2")

    def test_senha_minimo_6_cadastro_troca_e_recuperacao(self):
        with self.assertRaises(contas.ErroConta) as erro:
            contas.registrar(
                "Curta", "curta@example.com", "12345",
                "brasilia", "10.0.1.1")
        self.assertIn("6 a 128", erro.exception.mensagem)

        criado = contas.registrar(
            "Seis", "seis@example.com", "123456",
            "brasilia", "10.0.1.2")
        conta_id = criado["perfil"]["conta"]["id"]
        contas.login("Seis", "123456", "10.0.1.2")

        with self.assertRaises(contas.ErroConta):
            contas.trocar_senha(conta_id, "123456", "12345")
        contas.trocar_senha(conta_id, "123456", "654321")
        contas.login("seis@example.com", "654321", "10.0.1.3")

        codigo = criado["codigos_recuperacao"][0]
        with self.assertRaises(contas.ErroConta):
            contas.recuperar_com_codigo(
                "seis@example.com", codigo, "12345", "10.0.1.4")
        contas.recuperar_com_codigo(
            "seis@example.com", codigo, "abcdef", "10.0.1.4")
        contas.login("Seis", "abcdef", "10.0.1.4")

    def test_pareamento_apk_uso_unico_e_renovacao(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        contas.adicionar_servidor(conta_id, "rj", "Dg_Games_RJ")
        codigo = contas.gerar_codigo_apk(conta_id, "rj")
        pareado = contas.parear_apk(
            codigo["codigo"], "POCO C71", "10.0.0.3")
        self.assertEqual(pareado["perfil"]["servidor"], "rj")
        self.assertEqual(pareado["perfil"]["nick"], "Dg_Games_RJ")
        with self.assertRaises(contas.ErroConta):
            contas.parear_apk(codigo["codigo"], "outro", "10.0.0.4")

        renovado = contas.renovar_apk(pareado["token"])
        self.assertNotEqual(renovado["token"], pareado["token"])
        with self.assertRaises(contas.ErroConta):
            contas.sessao_apk(pareado["token"])
        self.assertEqual(
            contas.sessao_apk(renovado["token"])["perfil"]["servidor"],
            "rj")
        contas.desconectar_apk(renovado["token"])
        with self.assertRaises(contas.ErroConta):
            contas.sessao_apk(renovado["token"])

    def test_perfil_agrega_diamantes_processos_tickets(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        import diamantes
        diamantes.DB_PATH = Path(os.environ["DIAMANTES_DB_PATH"])
        diamantes.creditar("Dg_Games", 25, "brasilia", "teste")

        with sqlite3.connect(os.environ["CARTORIO_DB"]) as con:
            con.execute(
                "CREATE TABLE processos_prova(numero TEXT, acusado TEXT, "
                "status TEXT, veredito TEXT, crime TEXT, pena_min INTEGER, "
                "multa INTEGER, apelo_status TEXT, criado_em INTEGER, "
                "decidido_em INTEGER)")
            con.execute(
                "INSERT INTO processos_prova VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("BBR-PROC-2026-ABC123", "Dg_Games", "AGUARDANDO_STAFF",
                 "", "teste", 0, 0, "", 123, None))
        with sqlite3.connect(os.environ["DISCORD_PAINEL_DB"]) as con:
            con.execute(
                "CREATE TABLE tickets_players(id TEXT, tipo TEXT, nick TEXT, "
                "prioridade TEXT, status TEXT, protocolo INTEGER, "
                "origem TEXT, criado_em INTEGER, atualizado_em INTEGER)")
            con.execute(
                "INSERT INTO tickets_players VALUES(?,?,?,?,?,?,?,?,?)",
                ("TKT-TESTE123", "suporte", "Dg_Games", "MEDIA", "ABERTO",
                 7, "discord", 124, 124))

        perfil = contas.perfil(conta_id)["perfis"][0]
        self.assertEqual(perfil["diamantes"]["saldo"], 25)
        self.assertEqual(perfil["processos"][0]["numero"],
                         "BBR-PROC-2026-ABC123")
        self.assertEqual(perfil["tickets"][0]["protocolo_texto"],
                         "PROTOCOLO Nº 0007")
        self.assertNotIn("paulo@example.com", str(contas.perfil(conta_id)))

    def test_recuperacao_codigo_e_staff_revoga_sessoes(self):
        criado = self.cadastrar()
        codigo = criado["codigos_recuperacao"][0]
        contas.recuperar_com_codigo(
            "paulo@example.com", codigo, "nova-senha-segura", "10.0.0.5")
        with self.assertRaises(contas.ErroConta):
            contas.sessao_web(criado["_sessao_token"])
        contas.login("Dg_Games", "nova-senha-segura", "10.0.0.5")
        with self.assertRaises(contas.ErroConta):
            contas.recuperar_com_codigo(
                "paulo@example.com", codigo, "outra-senha-segura",
                "10.0.0.6")

        reset = contas.staff_gerar_codigo_reset("Dg_Games")
        contas.recuperar_com_codigo(
            "paulo@example.com", reset["codigo_reset"],
            "senha-final-segura", "10.0.0.7")
        contas.login("paulo@example.com", "senha-final-segura", "10.0.0.7")

    def test_csrf_e_duplicidade(self):
        criado = self.cadastrar()
        auth = contas.autenticar(criado["_sessao_token"], "web")
        with self.assertRaises(contas.ErroConta):
            contas.conferir_csrf(auth, "errado")
        contas.conferir_csrf(auth, criado["csrf"])
        with self.assertRaises(contas.ErroConta):
            contas.registrar(
                "Outro_Nick", "paulo@example.com", "senha-bem-segura",
                "rj", "10.0.0.8")


if __name__ == "__main__":
    unittest.main()
