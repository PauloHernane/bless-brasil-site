import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))


class TestAvisosAdmin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["AVISOS_ADMIN_ESTADO"] = str(
            Path(self.tmp.name) / "avisos.json")
        import avisos_admin
        self.mod = importlib.reload(avisos_admin)

    def tearDown(self):
        self.tmp.cleanup()

    def fila(self, *eventos):
        linhas = [f"Total={len(eventos)}"]
        for i, (eid, nivel, cat, texto) in enumerate(eventos, 1):
            linhas.append(f"evento_{i}={eid}|1700000000|{nivel}|{cat}|{texto}")
        return "\n".join(linhas)

    def test_parse_e_dedupe(self):
        texto = self.fila(("1-1", 2, "MORTE", "A matou B. (x1)"))
        eventos = self.mod.parse_fila(texto)
        self.assertEqual(len(eventos), 1)
        msgs = self.mod.registrar(eventos, agora=1700000000)
        self.assertEqual(len(msgs), 1)
        self.assertIn("A matou B", msgs[0])
        # mesma fila de novo: nada duplica
        self.assertEqual(self.mod.registrar(eventos, agora=1700000060), [])
        self.assertEqual(len(self.mod.pendentes()), 1)
        self.mod.confirmar_envio(msgs)
        self.assertEqual(self.mod.pendentes(), [])

    def test_info_agrupada_sem_spam(self):
        eventos = self.mod.parse_fila(self.fila(
            ("1-1", 1, "ENTRADA", "A conectou. (x1)"),
            ("1-2", 1, "SAIDA", "B saiu. (x1)")))
        # primeira vez: ultimo_resumo=0, resumo sai agrupado numa so
        msgs = self.mod.registrar(eventos, agora=1700000000)
        self.assertEqual(len(msgs), 1)
        self.assertIn("RESUMO DA CIDADE", msgs[0])
        # info nova logo depois fica segurada (sem spam)
        eventos2 = self.mod.parse_fila(self.fila(
            ("1-3", 1, "ENTRADA", "C conectou. (x1)")))
        self.assertEqual(self.mod.registrar(eventos2, agora=1700000060), [])
        self.assertEqual(self.mod.status()["infos_agrupadas"], 1)

    def test_urgente_e_anti_spam(self):
        eventos = self.mod.parse_fila(self.fila(
            ("1-1", 3, "BAN", "X foi banido. (x1)"),
            ("1-2", 2, "MORTE", "A matou B. (x1)"),
            ("1-3", 2, "MORTE", "A matou B. (x2)")))
        msgs = self.mod.registrar(eventos, agora=1700000000)
        self.assertEqual(len(msgs), 2)  # urgente + importante (1x)
        self.assertIn("URGENTES", msgs[0])
        self.assertEqual(msgs[1].count("A matou B"), 1)
        self.assertIn("X foi banido", self.mod.texto_ultimos())


if __name__ == "__main__":
    unittest.main()
