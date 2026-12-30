import os, sys, tempfile, unittest
from pathlib import Path

os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ.pop("DISCORD_BOT_TOKEN", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import ia_juiza as j


class T(unittest.TestCase):
    def setUp(self):
        j.DB_PATH = Path(tempfile.mkdtemp()) / "teste.db"
        os.environ["IA_JUIZA_AUTO"] = "0"
        os.environ.pop("IA_JUIZA_TOKEN", None)
        os.environ["BLESS_IA_HUB_TOKEN"] = "token-teste"

    def abrir(self, descricao="ele fez rdm na praca"):
        return j.abrir_processo(
            "BBR-PROVA-TESTE1",
            {"quem_enviou": "Vitima_1", "acusado": "Acusado_1",
             "vitima": "Vitima_1", "testemunhas": "Test_1",
             "descricao": descricao, "versao": "1.4.5"},
            arquivo="clipe.mp4", postar=False)

    def test_processo_numero_e_sugestao_sem_punir(self):
        p = self.abrir()
        self.assertRegex(p["processo"], r"^BBR-PROC-\d{4}-[A-Z0-9]{6}$")
        self.assertEqual(p["status"], "AGUARDANDO_STAFF")
        self.assertEqual(p["sugestao_pena_min"], 60)
        self.assertEqual(j.sentencas_pendentes(), [])  # nao pune sozinha

    def test_veredito_culpado_enfileira_e_aplica(self):
        p = self.abrir()
        v = j.registrar_veredito(p["processo"], "culpado", juiz="Paulo",
                                 postar=False)
        self.assertEqual((v["status"], v["pena_min"]), ("CONDENADO", 60))
        fila = j.sentencas_pendentes("acusado_1")
        self.assertEqual(len(fila), 1)
        self.assertTrue(j.marcar_aplicada(fila[0]["id"]))
        self.assertEqual(j.sentencas_pendentes(), [])
        with self.assertRaises(ValueError):
            j.registrar_veredito(p["processo"], "inocente", postar=False)

    def test_inocente_e_consulta_publica_sem_sensiveis(self):
        p = self.abrir("discussao no chat")
        j.registrar_veredito(p["processo"], "inocente", postar=False)
        pub = j.consultar(p["processo"], publico=True)
        self.assertEqual(pub["status"], "ABSOLVIDO")
        for chave in ("quem_enviou", "testemunhas", "descricao"):
            self.assertNotIn(chave, pub)

    def test_auto_so_com_env_e_regra_conhecida(self):
        os.environ["IA_JUIZA_AUTO"] = "1"
        p = self.abrir()
        self.assertEqual(p["status"], "CONDENADO")
        self.assertEqual(len(j.sentencas_pendentes()), 1)

    def test_auth_reusa_token_do_hub(self):
        self.assertTrue(j.autorizar("Bearer token-teste")[0])
        self.assertTrue(j.autorizar("", "token-teste")[0])
        self.assertFalse(j.autorizar("Bearer errado")[0])
        self.assertFalse(j.autorizar("", "", "token-teste")[0])  # query off
        os.environ["IA_JUIZA_TOKEN_QUERY"] = "1"
        self.assertTrue(j.autorizar("", "", "token-teste")[0])
        os.environ.pop("IA_JUIZA_TOKEN_QUERY", None)


if __name__ == "__main__":
    unittest.main()
