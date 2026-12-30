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
        self.assertEqual(p["sugestao_pena_min"], 45)
        self.assertEqual(j.sentencas_pendentes(), [])  # nao pune sozinha

    def test_veredito_culpado_enfileira_e_aplica(self):
        p = self.abrir()
        v = j.registrar_veredito(p["processo"], "culpado", juiz="Paulo",
                                 postar=False)
        self.assertEqual((v["status"], v["pena_min"]), ("CONDENADO", 45))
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

    def test_auto_nao_sentencia_lei_ambigua(self):
        os.environ["IA_JUIZA_AUTO"] = "1"
        p = self.abrir("ele fez anti-rp e ofensa no chat")
        self.assertEqual(p["status"], "AGUARDANDO_STAFF")
        self.assertFalse(p["lei_clara"])
        self.assertEqual(j.sentencas_pendentes(), [])

    def test_evento_gamemode_lei_clara_explicita_sentencia(self):
        os.environ["IA_JUIZA_AUTO"] = "1"
        p = j.abrir_processo_evento(
            {"acusado": "Acusado_1", "vitima": "Vitima_1",
             "tipo_crime": "rdm", "descricao": "matou sem motivo RP",
             "evento_id": "evt-1", "servidor": "brasilia"}, postar=False)
        self.assertEqual(p["status"], "CONDENADO")
        self.assertEqual(p["origem"], "gamemode")
        self.assertTrue(p["automatico"])
        fila = j.sentencas_pendentes("acusado_1")
        self.assertEqual((len(fila), fila[0]["pena_min"]), (1, 45))
        # Retry do gamemode com mesmo evento_id nao duplica processo.
        p2 = j.abrir_processo_evento(
            {"acusado": "Acusado_1", "tipo_crime": "rdm",
             "evento_id": "evt-1"}, postar=False)
        self.assertEqual(p2["processo"], p["processo"])
        self.assertTrue(p2["duplicado"])
        self.assertEqual(len(j.sentencas_pendentes()), 1)

    def test_evento_sem_codigo_ou_lei_ambigua_aguarda_staff(self):
        os.environ["IA_JUIZA_AUTO"] = "1"
        p = j.abrir_processo_evento(
            {"acusado": "Acusado_1", "descricao": "fez rdm na praca"},
            postar=False)
        self.assertEqual(p["status"], "AGUARDANDO_STAFF")  # sem codigo
        p = j.abrir_processo_evento(
            {"acusado": "Outro_1", "tipo_crime": "anti_rp",
             "evento_id": "evt-2"}, postar=False)
        self.assertEqual(p["status"], "AGUARDANDO_STAFF")  # lei ambigua
        self.assertEqual(j.sentencas_pendentes(), [])
        with self.assertRaises(ValueError):
            j.abrir_processo_evento({"acusado": "!!"}, postar=False)

    def test_apelo_so_acusado_e_staff_reverte_pendente(self):
        p = self.abrir()
        j.registrar_veredito(p["processo"], "culpado", juiz="Paulo",
                             postar=False)
        with self.assertRaises(ValueError):
            j.registrar_apelo(p["processo"], "Vitima_1",
                              "eu nao fiz nada disso", postar=False)
        a = j.registrar_apelo(p["processo"], "acusado_1",
                              "foi legitima defesa, tenho clipe",
                              ticket="ticket-123", postar=False)
        self.assertEqual(a["apelo_status"], "ABERTO")
        with self.assertRaises(ValueError):  # um apelo por processo
            j.registrar_apelo(p["processo"], "Acusado_1",
                              "outra defesa qualquer aqui", postar=False)
        r = j.decidir_apelo(p["processo"], "reverter", staff="Paulo",
                            motivo="clipe comprova defesa", postar=False)
        self.assertEqual(r["status"], "REVERTIDO")
        self.assertEqual(r["apelo_status"], "FECHADO_REVERTIDO")
        self.assertEqual(j.sentencas_pendentes(), [])  # cancelada
        self.assertEqual(j.reversoes_pendentes(), [])

    def test_reverter_aplicada_gera_fila_reversao_gamemode(self):
        p = self.abrir()
        j.registrar_veredito(p["processo"], "culpado", juiz="Paulo",
                             postar=False)
        fila = j.sentencas_pendentes()
        self.assertTrue(j.marcar_aplicada(fila[0]["id"]))
        r = j.reverter_sentenca(p["processo"], staff="Paulo",
                                motivo="erro de identificacao",
                                postar=False)
        self.assertEqual(r["status"], "REVERTIDO")
        rev = j.reversoes_pendentes("acusado_1")
        self.assertEqual(len(rev), 1)
        self.assertEqual(rev[0]["multa_devolver"], 5000)
        self.assertTrue(j.marcar_reversao_aplicada(rev[0]["id"]))
        self.assertEqual(j.reversoes_pendentes(), [])
        with self.assertRaises(ValueError):
            j.reverter_sentenca(p["processo"], postar=False)

    def test_apelo_manter_fecha_sem_reverter(self):
        p = self.abrir()
        j.registrar_veredito(p["processo"], "culpado", postar=False)
        j.registrar_apelo(p["processo"], "Acusado_1",
                          "nao concordo com a pena aplicada",
                          postar=False)
        r = j.decidir_apelo(p["processo"], "manter", staff="Paulo",
                            postar=False)
        self.assertEqual((r["status"], r["apelo_status"]),
                         ("CONDENADO", "FECHADO_MANTIDO"))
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
