import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from streamer_discord import SistemaStreamer, StreamerError, REQUISITOS_PAULO

ACEITES = ["divulgar_ip", "respeitar_regras", "discord_microfone", "lives_frequentes"]
STAFF = ["admin"]

class TestStreamer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = SistemaStreamer(os.path.join(self.tmp, "t.db"))

    def _reg(self, discord_id="111111111111111111", **kw):
        base = dict(nick="Live_Do_Ze", discord_id=discord_id,
                    canal_url="https://www.youtube.com/@livedoze",
                    lives_semana=3, horarios="seg/qua/sex 20h", aceites=ACEITES)
        base.update(kw); return self.s.registrar(**base)

    def test_protocolo_sequencial_e_requisitos(self):
        a = self._reg(); b = self._reg("222222222222222222", nick="Outra_Live")
        self.assertEqual(a["codigo"], "BBR-STREAM-000001")
        self.assertEqual(b["codigo"], "BBR-STREAM-000002")
        self.assertEqual(a["plataforma"], "YouTube")
        self.assertIn("1586021564405780520", a["comando_setagem"])
        self.assertIsNone(REQUISITOS_PAULO["minimo_lives_semana"])

    def test_rejeita_sem_aceite_link_ruim_e_dado_pessoal(self):
        with self.assertRaises(StreamerError):
            self._reg(aceites=["divulgar_ip"])
        with self.assertRaises(StreamerError):
            self._reg(canal_url="https://site-qualquer.com/canal")
        with self.assertRaises(StreamerError):
            self._reg(horarios="me chama ze@email.com 20h")
        with self.assertRaises(StreamerError):
            self._reg(extras={"senha": "x"})

    def test_duplicada_aberta_409(self):
        self._reg()
        with self.assertRaises(StreamerError) as e:
            self._reg()
        self.assertEqual(e.exception.status, 409)

    def test_minimo_configuravel_quando_paulo_definir(self):
        s = SistemaStreamer(os.path.join(self.tmp, "m.db"), minimo_lives_semana=2)
        with self.assertRaises(StreamerError):
            s.registrar("Pouca_Live", "333333333333333333",
                        "https://twitch.tv/poucalive", 1, "dom 15h", ACEITES)

    def test_decisao_so_staff_e_uma_vez(self):
        c = self._reg()
        with self.assertRaises(StreamerError) as e:
            self.s.decidir(c["codigo"], True, "9", "Ze", ["jogador"])
        self.assertEqual(e.exception.status, 403)
        d = self.s.decidir(c["codigo"], True, "9", "Paulo", ["fundador"])
        self.assertEqual(d["status"], "aprovado")
        with self.assertRaises(StreamerError):
            self.s.decidir(c["codigo"], True, "9", "Paulo", STAFF)

    def test_setagem_dois_passos_nada_automatico(self):
        c = self._reg()
        with self.assertRaises(StreamerError):  # pendente não seta
            self.s.confirmar_setagem(c["codigo"], "9", "Paulo", STAFF,
                                     executar=lambda m, p: 204)
        self.s.decidir(c["codigo"], True, "9", "Paulo", STAFF)
        conf = self.s.confirmar_setagem(c["codigo"], "9", "Paulo", STAFF)
        self.assertFalse(conf["setado"])  # sem executar = só conferência
        chamadas = []
        r = self.s.confirmar_setagem(
            c["codigo"], "9", "Paulo", STAFF,
            executar=lambda m, p: chamadas.append((m, p)) or 204)
        self.assertTrue(r["setado"])
        self.assertEqual(chamadas[0][0], "PUT")
        self.assertIn("/roles/1586021564405780520", chamadas[0][1])
        self.assertIn("BBR-STREAM-000001", r["anuncio_sugerido"]["content"])

    def test_revogar_e_historico(self):
        c = self._reg()
        self.s.decidir(c["codigo"], True, "9", "Paulo", STAFF)
        self.s.confirmar_setagem(c["codigo"], "9", "Paulo", STAFF,
                                 executar=lambda m, p: 204)
        r = self.s.revogar(c["codigo"], "9", "Paulo", STAFF,
                           motivo="parou as lives", executar=lambda m, p: 204)
        self.assertEqual(r["status"], "revogado")
        eventos = [h["evento"] for h in self.s.historico(c["codigo"])]
        self.assertEqual(eventos, ["criada", "aprovado", "setado", "revogado"])

    def test_botoes_payload_e_interacao(self):
        c = self._reg()
        p = self.s.payload_staff(c)
        ids = [b["custom_id"] for b in p["components"][0]["components"]]
        self.assertIn("bbr_stream_aprovar:BBR-STREAM-000001", ids)
        r = self.s.tratar_interacao(ids[0], "9", "Paulo", STAFF)
        self.assertEqual(r["status"], "aprovado")
        self.assertEqual(r["botao_setar"], "bbr_stream_setar:BBR-STREAM-000001")
        r2 = self.s.tratar_interacao(r["botao_setar"], "9", "Paulo", STAFF,
                                     executar=lambda m, pth: 204)
        self.assertTrue(r2["setado"])

if __name__ == "__main__":
    unittest.main()
