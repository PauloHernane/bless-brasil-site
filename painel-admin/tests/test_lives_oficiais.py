import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from lives_oficiais import EspacoLives, LiveError

class TestLives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.aprovados = {"111111111111111111"}
        self.e = EspacoLives(os.path.join(self.tmp, "t.db"),
                             streamer_aprovado=lambda d: d in self.aprovados)

    def _reg(self, discord_id="111111111111111111", **kw):
        base = dict(nick="Live_Do_Ze", discord_id=discord_id,
                    url="https://www.youtube.com/watch?v=abc",
                    titulo="Patrulha na cidade Bless")
        base.update(kw); return self.e.registrar(**base)

    def test_protocolo_e_feed_site(self):
        l = self._reg()
        self.assertEqual(l["codigo"], "BBR-LIVE-000001")
        feed = self.e.feed_site()
        self.assertEqual(len(feed["proximas"]), 1)
        self.e.entrar_ao_vivo(l["codigo"])
        feed = self.e.feed_site()
        self.assertEqual(len(feed["ao_vivo"]), 1)
        self.assertEqual(feed["ip_cidade"], "144.217.64.5:6797")

    def test_so_streamer_oficial(self):
        with self.assertRaises(LiveError) as e:
            self._reg("999999999999999999")
        self.assertEqual(e.exception.status, 403)

    def test_link_e_dado_pessoal(self):
        with self.assertRaises(LiveError):
            self._reg(url="https://site-qualquer.com/live")
        with self.assertRaises(LiveError):
            self._reg(titulo="chama no ze@email.com")

    def test_duplicada_e_transicoes(self):
        l = self._reg()
        with self.assertRaises(LiveError):
            self._reg()
        with self.assertRaises(LiveError):  # anúncio antes de ao vivo
            self.e.payloads_anuncio(l["codigo"])
        self.e.entrar_ao_vivo(l["codigo"])
        self.e.encerrar(l["codigo"])
        with self.assertRaises(LiveError):
            self.e.entrar_ao_vivo(l["codigo"])

    def test_payloads_discord_jogo_e_antispam(self):
        l = self._reg()
        self.e.entrar_ao_vivo(l["codigo"])
        p = self.e.payloads_anuncio(l["codigo"])
        self.assertEqual(p["discord"]["channel_id"], "1586947694646001734")
        self.assertEqual(p["discord"]["allowed_mentions"], {"parse": []})
        botoes = p["discord"]["components"][0]["components"]
        self.assertEqual(botoes[0]["label"], "▶️ Assistir à live")
        self.assertIn("AO VIVO", p["jogo"]["texto"])
        self.assertEqual(len(p["site"]["ao_vivo"]), 1)
        with self.assertRaises(LiveError) as e:  # anti-spam
            self.e.payloads_anuncio(l["codigo"])
        self.assertEqual(e.exception.status, 429)

if __name__ == "__main__":
    unittest.main()
