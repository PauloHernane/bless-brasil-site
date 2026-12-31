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
        self.assertEqual(por_sigla["PM"][1], "Polícia Militar Bless")
        self.assertEqual(por_sigla["PMM"][1], "Polícia Militar Municipal Bless")
        # Padrao nome + Bless no fim, sem duplicar Bless.
        for _sigla, nome, _lider, _status in entradas:
            self.assertFalse(nome.startswith("Bless "), nome)
            self.assertTrue(nome.endswith(" Bless")
                            or nome.endswith(" Bless (CBMDF)"), nome)
            self.assertNotIn("Bless Bless", nome)
        # 4 lideres setados (autorizado pelo Paulo), nenhum indicado.
        setados = {e[0]: e[2] for e in entradas if e[3] == "lider"}
        self.assertEqual(setados, {
            "PREF": "Paulo", "PF": "Naiara_Klug",
            "EB": "Murillo_Russo", "VERDES": "Sr_dyluxo"})
        self.assertEqual(
            [e for e in entradas if e[3] == "indicado"], [])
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
        # Regra nova: minimo de 10 pessoas, ordem Discord/site/jogo,
        # em toda pagina onde recrutamento de lider aparece.
        for pagina in ("organizacoes.html", "formularios.html",
                       "index.html", "novos-sistemas.html", "patroa.js"):
            texto = (RAIZ / pagina).read_text(encoding="utf-8")
            self.assertIn("10 pessoas entrando com ele", texto, pagina)
            self.assertIn("Discord → site → jogo", texto, pagina)
            self.assertNotIn("Bless Prefeitura", texto, pagina)
            self.assertNotIn("Bless Polícia Militar", texto, pagina)
            self.assertNotIn("Bless News", texto, pagina)
        # Plano da organizacao paga divulgado em organizacoes.html.
        for trecho in ("líder + 10 pessoas entrando com ele = 11",
                       "Validade de 30 dias", "dia 29",
                       "dia 30, nas", "7 dias",
                       "administração/fundador",
                       "Polícia Penal Bless R$ 34,90",
                       "Prefeitura Bless (prefeito) R$ 79,90"):
            self.assertIn(trecho, html)
        # Siglas batem com o formulario oficial.
        formularios = (RAIZ / "formularios.html").read_text(encoding="utf-8")
        for sigla, nome, *_ in entradas:
            self.assertIn(f'["{sigla}",', formularios)
            self.assertIn(nome, formularios)
        # Chave interna do formulario/backend nao muda com o nome novo.
        self.assertIn("organizacao:org[0]", formularios)


if __name__ == "__main__":
    unittest.main()
