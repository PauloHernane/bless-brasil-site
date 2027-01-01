import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp()
os.environ["PAINEL_STATE_DIR"] = TMP
os.environ["DISCORD_PAINEL_DB"] = str(Path(TMP) / "teste.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import bless_news as bn  # noqa: E402


class BlessNewsTest(unittest.TestCase):
    def setUp(self):
        with bn.db() as con:
            con.execute("DELETE FROM bless_news_fila")
            con.execute("DELETE FROM bless_news_estado")
            con.execute("DELETE FROM bless_news_entregas")
            con.execute("DELETE FROM bless_news_publicacoes")

    def test_limpa_ip_e_dados(self):
        self.assertNotIn("144.217", bn.limpar("entra 144.217.64.5:6797 agora"))
        self.assertNotIn("@", bn.limpar("fala @everyone <@123>"))
        self.assertNotIn("123.456", bn.limpar("cpf 123.456.789-00"))

    def test_dedupe_e_boletim_com_here_sem_ip(self):
        self.assertTrue(bn.registrar_evento(
            "live", "Dg_Games ao vivo 144.217.64.5", chave="a", agora=1000))
        self.assertFalse(bn.registrar_evento(
            "live", "Dg_Games ao vivo", chave="a", agora=1001))
        enviados = []
        r = bn.processar(agora=2000, poster=lambda p: enviados.append(p) or True)
        self.assertTrue(r["publicado"])
        self.assertIn("@here", enviados[0]["content"])
        self.assertNotIn("144.217", str(enviados[0]))

    def test_anti_spam_intervalo(self):
        bn.registrar_evento("anuncio", "Um", chave="1", agora=0)
        bn.processar(agora=100, poster=lambda p: True)
        bn.registrar_evento("anuncio", "Dois", chave="2", agora=200)
        r = bn.processar(agora=300, poster=lambda p: True)
        self.assertFalse(r["publicado"])
        self.assertEqual(r["motivo"], "anti-spam")

    def test_urgente_fura_fila_respeitando_minimo(self):
        bn.registrar_evento("anuncio", "Um", chave="1", agora=0)
        bn.processar(agora=100, poster=lambda p: True)
        bn.registrar_evento("cidade_evento", "Réveillon na Praia",
                            chave="2", agora=200)
        self.assertFalse(bn.processar(agora=200, poster=lambda p: True)["publicado"])
        self.assertTrue(bn.processar(
            agora=100 + bn.URGENTE_SEG + 1, poster=lambda p: True)["publicado"])

    def test_coletor_cidade_agrega_e_marco(self):
        self.assertEqual(bn.coletar_cidade(["1|entrou A[0]"], 3, agora=100), 0)
        n = bn.coletar_cidade(
            ["1|entrou A[0]", "2|entrou B[1]", "3|entrou C[2]",
             "4|saiu A[0]"], 6, agora=200)
        self.assertGreaterEqual(n, 2)  # movimento + marco 5 online

    def test_coletor_discord_sem_passado(self):
        with bn.db() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS cadastros_players(
                id TEXT, nick TEXT, organizacao_nome TEXT, status TEXT,
                aprovado_em INTEGER)""")
            con.execute("INSERT INTO cadastros_players VALUES"
                        "('x','Velho','SMT','APROVADO',50)")
        self.assertEqual(bn.coletar_discord(agora=100), 0)
        with bn.db() as con:
            con.execute("INSERT INTO cadastros_players VALUES"
                        "('y','Novo_Cidadao','SMT','APROVADO',150)")
        self.assertEqual(bn.coletar_discord(agora=200), 1)

    def test_fila_cidade_dedupe_privado_e_teste_manual(self):
        fila = "\n".join([
            "NOT-0001|01/01/2027 22:47|teste|Teste manual|Ja entregue|"
            "Brasilia|Bless Brasil|Dg_Games|95",
            "NOT-0002|01/01/2027 23:00|fundador|Cidade conectada|"
            "Novidade publica|Brasilia|Prefeitura Bless|Dg_Games|95",
            "NOT-0003|01/01/2027 23:01|novidade|Denuncia privada|"
            "Nao publicar|Brasilia|Bless Brasil|Alguem|95",
        ])
        self.assertEqual(bn.coletar_fila_cidade(fila, agora=1000), 1)
        self.assertEqual(bn.coletar_fila_cidade(fila, agora=1001), 0)
        enviados = []
        r = bn.processar(agora=2000,
                         poster=lambda p: enviados.append(p) or True)
        self.assertTrue(r["publicado"])
        texto = str(enviados[0])
        self.assertIn("# 📰 BLESS NEWS", texto)
        self.assertIn("## 👑 NOVIDADE DO FUNDADOR", texto)
        self.assertIn("144.217.64.5:6797", texto)
        self.assertNotIn("Denuncia privada", texto)

    def test_entrega_registrada_nos_11_canais(self):
        bn.registrar_evento("fundador", "Prova do coletor",
                            chave="cidade-NOT-TESTE", agora=1000)
        original = bn._postar_detalhe
        chamadas = []
        bn._postar_detalhe = lambda payload, canal: (
            chamadas.append(canal) or f"msg-{canal}")
        try:
            r = bn.processar(agora=2000)
        finally:
            bn._postar_detalhe = original
        self.assertTrue(r["publicado"])
        self.assertEqual(len(chamadas), 11)
        self.assertEqual(set(chamadas),
                         {c for c, _n in bn.CANAIS_NOTICIAS})
        with bn.db() as con:
            entregas = con.execute(
                "SELECT COUNT(*) c, SUM(ok) ok FROM bless_news_entregas"
            ).fetchone()
        self.assertEqual(entregas["c"], 11)
        self.assertEqual(entregas["ok"], 11)


if __name__ == "__main__":
    unittest.main()
