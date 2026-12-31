import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["DISCORD_PAINEL_DB"] = str(Path(tempfile.mkdtemp()) / "ia.db")
os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
import ia_discord as ia  # noqa: E402

PRINCIPAL = "1585410202503741553"


class TestAvisosEntradaSaida(unittest.TestCase):
    def setUp(self):
        self.posts = []
        self.historico = []

        def fake_rest(metodo, caminho, corpo=None, **kw):
            if metodo == "GET" and "with_counts" in caminho:
                return {"approximate_member_count": 40}
            if metodo == "GET" and caminho.endswith("messages?limit=50"):
                return self.historico
            if metodo == "POST":
                self.posts.append((caminho, corpo))
                return {"id": "1"}
            return {}

        ia._rest = fake_rest
        with ia.db() as con:
            con.execute("DROP TABLE IF EXISTS contagem_membros")
            con.execute("DROP TABLE IF EXISTS movimentos_membros")

    def test_entrada_avisa_e_conta(self):
        r = ia.registrar_movimento_membro(
            PRINCIPAL, True, {"id": "111", "username": "Novo"})
        self.assertTrue(r["aviso_ok"])
        self.assertEqual(r["hoje"], [1, 0])
        self.assertIn("Novo player entrou", self.posts[0][1]["content"])

    def test_saida_avisa_sem_expor_nome(self):
        ia.registrar_movimento_membro(
            PRINCIPAL, True, {"id": "111", "username": "Novo"})
        r = ia.registrar_movimento_membro(
            PRINCIPAL, False, {"id": "111", "username": "Novo"})
        self.assertTrue(r["aviso_ok"])
        self.assertEqual(r["hoje"], [1, 1])
        texto = self.posts[-1][1]["content"]
        self.assertIn("Um player saiu", texto)
        self.assertNotIn("111", texto)

    def test_duplicado_nao_conta_nem_avisa_de_novo(self):
        ia.registrar_movimento_membro(PRINCIPAL, True, {"id": "222"})
        r = ia.registrar_movimento_membro(PRINCIPAL, True, {"id": "222"})
        self.assertTrue(r["duplicado"])
        self.assertEqual(len(self.posts), 1)

    def test_contagem_recupera_do_ultimo_aviso(self):
        hoje = ia._dia_brasilia()
        carimbo = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time()))
        self.historico = [{
            "timestamp": carimbo + "+00:00",
            "content": ("👑 **Patroa Bless Brasil** — 👋 **Novo player "
                        "entrou!** <@999>\n👥 Total: **40 membros**\n"
                        "📥 Entraram hoje: **3** · 📤 Saíram hoje: **1**\n"
                        "📊 Desde o início da contagem: 10 entradas · "
                        "2 saídas\nCriador: Dggames")}]
        r = ia.registrar_movimento_membro(PRINCIPAL, True, {"id": "333"})
        self.assertEqual(r["hoje"], [4, 1])
        self.assertEqual(r["total"], [11, 2])
        self.assertEqual(hoje, ia._dia_brasilia())

    def test_bot_nao_conta(self):
        self.assertIsNone(ia.registrar_movimento_membro(
            PRINCIPAL, True, {"id": "444", "bot": True}))
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
