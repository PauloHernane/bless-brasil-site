import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from ia_bless import IABless


class TestIABless(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ia = IABless(db_path=Path(self.tmp.name) / "ia.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_patroa_responde_apk(self):
        s = self.ia.responder("como baixar o apk?")
        self.assertEqual(s["persona"], "patroa")
        self.assertIn("ATUALIZAR", s["resposta"])
        self.assertEqual(s["custo"], 0)

    def test_rota_muse_protocolo(self):
        s = self.ia.responder("muse, qual meu protocolo?")
        self.assertEqual(s["persona"], "muse")
        self.assertIn("/muse", s["resposta"])

    def test_tila_so_paulo(self):
        negado = self.ia.responder("tila, construir uma casa",
                                   papel="jogador")
        self.assertIn("só trabalho por ordem do Paulo", negado["resposta"])
        ok = self.ia.responder("tila, construir uma casa", papel="paulo")
        self.assertTrue(ok["precisa_aprovacao"])
        self.assertEqual(ok["acao_proposta"], "abrir_protocolo_tila")

    def test_desconhecido_gera_protocolo_sem_inventar(self):
        s = self.ia.responder("qual a cor do cavalo branco do prefeito?")
        self.assertIsNotNone(s["protocolo"])
        self.assertTrue(s["protocolo"].startswith("BBR-IA-"))
        self.assertEqual(len(self.ia.fila()), 1)

    def test_segredo_mascarado_e_nao_guardado(self):
        s = self.ia.responder("minha senha: abc123 como entro?")
        self.assertIn("Não compartilhe", s["resposta"])
        self.assertNotIn("abc123", s["resposta"])
        self.assertEqual(self.ia.fila(), [])

    def test_aprendizado_so_com_aprovacao_do_paulo(self):
        r = self.ia.ensinar("horario do evento", "Evento sábado 20h.",
                            aprovado_por="staff")
        self.assertFalse(r["ok"])
        r = self.ia.ensinar("horario do evento de sabado",
                            "Evento sábado às 20h na praça.",
                            aprovado_por="paulo")
        self.assertTrue(r["ok"])
        s = self.ia.responder("qual o horario do evento de sabado?")
        self.assertIn("20h", s["resposta"])

    def test_acentos_e_caixa(self):
        s = self.ia.responder("QUERO SABER DAS ORGANIZAÇÕES")
        self.assertIn("19 organizações", s["resposta"])

    def test_nao_promete_pagamento(self):
        s = self.ia.responder("quero doar no pix e receber vip")
        self.assertIn("não prometo pagamento", s["resposta"])


if __name__ == "__main__":
    unittest.main()
