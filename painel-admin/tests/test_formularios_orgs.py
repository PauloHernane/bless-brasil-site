import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("PAINEL_STATE_DIR", tempfile.mkdtemp())

import ia_discord as ia  # noqa: E402


class FormulariosOrgsTest(unittest.TestCase):
    def test_19_orgs_com_perguntas_proprias(self):
        canonicos = {
            "prefeitura", "policia-federal", "exercito", "hospital",
            "bless-news", "policia-penal", "smt", "pmm", "pm", "linhas-aereas",
            "mecanica", "pcdf", "prf", "bope", "bombeiros",
            "roxos", "verdes", "mafia-colina", "mafia-litoral",
        }
        self.assertEqual(set(ia.PERGUNTAS_ESPECIFICAS_FORMULARIO), canonicos)
        conjuntos = [tuple(v) for v in
                     ia.PERGUNTAS_ESPECIFICAS_FORMULARIO.values()]
        self.assertEqual(len(set(conjuntos)), 19)
        for perguntas in conjuntos:
            self.assertEqual(len(perguntas), 3)

    def test_identificacao_nivel_3_e_2(self):
        texto3 = ia._perguntas_formulario(
            "PCDF", "pcdf", "BBR-REC-ABC123", "111")
        self.assertIn("Organização/facção: **PCDF**", texto3)
        self.assertIn("Nível: **3 — Organizações**", texto3)
        self.assertIn("Código do formulário: `pcdf`", texto3)
        self.assertIn("Protocolo: **BBR-REC-ABC123**", texto3)
        self.assertIn("Candidato: <@111>", texto3)
        self.assertIn("cena de crime", texto3)

        texto2 = ia._perguntas_formulario(
            "Máfia da Colina", "mafia-colina", "BBR-REC-XYZ789", "222")
        self.assertIn("Nível: **2 — Gangues, máfias e facções**", texto2)
        self.assertIn("sigilo de reunião", texto2)
        self.assertNotIn("cena de crime", texto2)

    def test_alias_identifica_org_canonica(self):
        texto = ia._perguntas_formulario("Bombeiros", "cbmdf")
        self.assertIn("Nível: **3 — Organizações**", texto)
        self.assertIn("incêndio com vítima", texto)

    def test_sem_pedir_senha_nem_dado_real(self):
        for slug, nome in ia.ORGS_FORMULARIO.items():
            texto = ia._perguntas_formulario(nome, slug)
            self.assertIn("Não envie senha", texto)
            self.assertNotIn("Idade real", texto)


if __name__ == "__main__":
    unittest.main()
