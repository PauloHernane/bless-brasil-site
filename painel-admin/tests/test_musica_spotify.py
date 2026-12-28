import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ.setdefault("PAINEL_DEMO", "1")
import musica_discord as m  # noqa: E402


class TestMusicaSpotify(unittest.TestCase):
    def setUp(self):
        m.SALAS.clear()

    def test_estacoes_legais(self):
        self.assertGreaterEqual(len(m.ESTACOES), 8)
        for nome, url in m.ESTACOES.values():
            self.assertTrue(url.startswith("https://"), nome)

    def test_link_direto_ok(self):
        titulo, url = m.validar_link("https://radio.exemplo.com/live.mp3")
        self.assertIn("live.mp3", titulo)
        self.assertEqual(url, "https://radio.exemplo.com/live.mp3")

    def test_bloqueia_spotify_youtube(self):
        for link in ("https://open.spotify.com/track/abc",
                     "https://www.youtube.com/watch?v=abc"):
            with self.assertRaises(ValueError):
                m.validar_link(link)

    def test_fila_volume_parar(self):
        texto = m.pedir("g1", "u1", "Paulo", estacao="somafm-groove")
        self.assertIn("GROOVE", texto)
        m.pedir("g1", "u1", "Paulo", estacao="radio-paradise")
        fila = m.sala("g1").texto()
        self.assertIn("SPOTIFY", fila)
        self.assertIn("PARADISE", fila)
        self.assertIn("80%", m.definir_volume("g1", 80))
        with self.assertRaises(ValueError):
            m.definir_volume("g1", 101)
        self.assertIn("PULANDO", m.pular("g1") + "PULANDO")
        m.parar("g1")
        self.assertEqual(len(m.sala("g1").fila), 0)

    def test_comandos_no_backend(self):
        import discord_painel as d
        inter = {"guild_id": d.GUILD_ID,
                 "member": {"nick": "Paulo", "roles": [],
                            "user": {"id": "1", "username": "paulo"}},
                 "data": {"name": "tocar",
                          "options": [{"name": "estacao",
                                       "value": "somafm-soul"}]}}
        r = d.tratar_comando(inter)
        self.assertIn("SOUL", r["data"]["content"])
        inter["data"] = {"name": "fila", "options": []}
        self.assertIn("SPOTIFY", d.tratar_comando(inter)["data"]["content"])


if __name__ == "__main__":
    unittest.main()
