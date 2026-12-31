import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ["DISCORD_PAINEL_DB"] = str(
    Path(os.environ["PAINEL_STATE_DIR"]) / "teste.db")

import jornal_materias as jm  # noqa: E402


class JornalMateriasTest(unittest.TestCase):
    def criar(self, n=1, **kw):
        base = dict(
            manchete=f"Atualizacao real numero {n} chega a cidade",
            texto="A atualizacao foi publicada e conferida pela equipe. "
                  "Jogadores ja podem usar o sistema novo na cidade.",
            categoria="atualizacao", fonte_tipo="release",
            fonte_ref=f"v{n}.0.0")
        base.update(kw)
        return jm.criar_rascunho(**base)

    def test_sem_fonte_real_nao_entra(self):
        with self.assertRaises(ValueError):
            self.criar(90, fonte_tipo="", fonte_ref="")
        with self.assertRaises(ValueError):
            self.criar(91, fonte_ref="")

    def test_sem_aprovacao_nao_publica(self):
        m = self.criar(1)
        self.assertEqual(m["status"], "aguardando_aprovacao")
        with self.assertRaises(ValueError):
            jm.publicar(m["id"], poster=lambda p: True)

    def test_protocolo_sequencial_e_numero_do_dia(self):
        m1 = jm.aprovar(self.criar(2)["id"], "Paulo")
        m2 = jm.aprovar(self.criar(3)["id"], "Paulo")
        self.assertRegex(m1["protocolo"], r"^BBR-NEWS-\d{4}$")
        n1 = int(m1["protocolo"].split("-")[-1])
        n2 = int(m2["protocolo"].split("-")[-1])
        self.assertEqual(n2, n1 + 1)
        self.assertGreater(n1, 2)  # BBR-NEWS-0001/0002 ja registradas
        self.assertGreater(m1["edicao"], 3)  # edicoes 1-3 registradas
        self.assertEqual(m2["edicao"], m1["edicao"] + 1)
        self.assertEqual(m2["numero_dia"], m1["numero_dia"] + 1)

    def test_rodizio_reporteres_assinatura(self):
        nomes = {self.criar(10 + i)["reporter"] for i in range(6)}
        self.assertEqual(len(nomes), 6)

    def test_publicar_formato_jornal_e_arquivo(self):
        m = self.criar(20, foto_url="https://exemplo.com/foto.jpg",
                       legenda_foto="Foto da cidade")
        m = jm.aprovar(m["id"], "Paulo")
        payloads = []
        m = jm.publicar(m["id"],
                        poster=lambda p: payloads.append(p) or True)
        self.assertEqual(m["status"], "publicada")
        embed = payloads[0]["embeds"][0]
        self.assertEqual(embed["image"]["url"],
                         "https://exemplo.com/foto.jpg")
        self.assertIn(m["protocolo"], str(payloads[0]))
        self.assertIn(m["reporter_handle"], embed["author"]["name"])
        achadas = jm.buscar(q="Atualizacao real numero 20")
        self.assertEqual(achadas[0]["protocolo"], m["protocolo"])
        self.assertEqual(
            jm.buscar(categoria="atualizacao")[0]["categoria"],
            "atualizacao")
        feed = jm.feed_publico()
        self.assertTrue(any(x["protocolo"] == m["protocolo"]
                            for x in feed["materias"]))

    def test_duplicada_e_recusada(self):
        self.criar(30)
        with self.assertRaises(ValueError):
            self.criar(30)
        m = jm.recusar(self.criar(31)["id"], "sem confirmacao")
        self.assertEqual(m["status"], "recusada")
        with self.assertRaises(ValueError):
            jm.publicar(m["id"], poster=lambda p: True)


if __name__ == "__main__":
    unittest.main()
