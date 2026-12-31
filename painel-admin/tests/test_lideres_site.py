import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]


class LideresSiteTest(unittest.TestCase):
    def test_19_orgs_lideres_e_vagas(self):
        html = (RAIZ / "organizacoes.html").read_text(encoding="utf-8")
        entradas = re.findall(
            r'\{sigla:"([A-Z]+)",icone:"[^"]*",nome:"([^"]*)",'
            r'lider:"([^"]*)",status:"(\w+)"', html)
        self.assertEqual(len(entradas), 19)
        self.assertEqual(len({e[0] for e in entradas}), 19)
        por_sigla = {e[0]: e for e in entradas}
        # PM convencional e PMM sao orgs distintas, ambas sem lider.
        self.assertEqual(por_sigla["PM"][1], "Bless Polícia Militar")
        self.assertEqual(por_sigla["PMM"][1], "Bless Polícia Militar Municipal")
        # Padrao Bless + nome, sem duplicar quem ja tem Bless.
        for _sigla, nome, _lider, _status in entradas:
            self.assertTrue(nome.startswith("Bless "), nome)
            self.assertNotIn("Bless Bless", nome)
        # Liderancas indicadas (aguardando setagem), ninguem novo nomeado.
        indicados = {e[0]: e[2] for e in entradas if e[3] == "indicado"}
        self.assertEqual(indicados, {
            "PREF": "Paulo", "PF": "Naiara_Klug",
            "EB": "Murillo_Russo", "VERDES": "Sr_dyluxo"})
        vagas = [e for e in entradas if e[3] == "vaga"]
        self.assertEqual(len(vagas), 15)
        for _sigla, _nome, lider, _status in vagas:
            self.assertEqual(lider, "")
        # Espelho jogo/Discord/site: sede, veiculos, farda e itens.
        self.assertEqual(html.count('sede:"'), 19)
        self.assertEqual(html.count('veiculos:"'), 19)
        self.assertEqual(html.count('farda:"'), 19)
        self.assertEqual(html.count('itens:"'), 19)
        self.assertIn("Los Santos Tower", html)
        self.assertIn("R$ 5.000 (Soldado) a R$ 12.000 (Coronel)", html)
        # Vaga linka o formulario de recrutamento da propria org.
        self.assertIn("formularios.html?org=${o.sigla}#form", html)
        # Siglas batem com o formulario oficial.
        formularios = (RAIZ / "formularios.html").read_text(encoding="utf-8")
        for sigla, nome, *_ in entradas:
            self.assertIn(f'["{sigla}",', formularios)
            self.assertIn(nome, formularios)


if __name__ == "__main__":
    unittest.main()
