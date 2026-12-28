import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["LARI_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "lari.db")
import lari  # noqa: E402

PAULO = lari.OWNER_ID


class FakeManutencao:
    def __init__(self):
        self.sistemas = {}
        self.orgs = {}

    def sistema_definir(self, sistema, ativar, ator):
        self.sistemas[sistema] = ativar
        return f"sistema {sistema} {'ligado' if ativar else 'desligado'}"

    def org_ativar(self, org, ativar, ator):
        self.orgs[org] = ativar
        return f"org {org} {'ativa' if ativar else 'desativada'}"

    def org_dissolver(self, org, ator):
        return f"org {org} dissolvida"

    def varredura_e_relatorio(self, ator):
        return "bugs varridos"


class TestLari(unittest.TestCase):
    def setUp(self):
        lari.BOT_MANUTENCAO = FakeManutencao()
        lari.CONECTE_TEXTO = lambda: "conecte ok"
        lari.CONECTE_DADOS = lambda: {
            "resumo": {"conectado": 10, "parcial": 2,
                       "aguardando": 1, "offline": 0},
            "sistemas": [{"id": "cidade", "estado": "conectado"}]}
        lari.BUSCA_WEB = lambda q: [{"titulo": "Fonte", "url":
                                     "https://exemplo.com", "resumo": ""}]
        lari.EXECUTAR_JOGO = lambda *a: {"ok": True}

    def ordem(self, texto, identidade=PAULO, origem="discord"):
        return lari.executar_ordem(texto, origem=origem,
                                   identidade=identidade)

    def test_so_paulo_manda(self):
        self.assertIn("só obedeço ao Paulo",
                      self.ordem("Lari status", identidade="999"))
        self.assertIn("LARI PRESENTE", self.ordem("Lari"))

    def test_status_e_monitoramento(self):
        self.assertIn("conecte ok", self.ordem("Lari status"))
        self.assertIn("MONITORANDO", self.ordem("Lari monitora tudo"))

    def test_pesquisa_internet(self):
        r = self.ordem("Lari pesquisa na internet samp open.mp")
        self.assertIn("https://exemplo.com", r)

    def test_anuncio_e_jogadores(self):
        self.assertIn("anúncio mandado",
                      self.ordem("Lari anuncia na cidade evento hoje"))
        lari.RESUMO_CIDADE = lambda tipo: "3 online"
        self.assertIn("3 online", self.ordem("Lari quem está online"))

    def test_desativar_sistema_pede_confirmacao(self):
        r = self.ordem("Lari desativa o sistema tickets")
        self.assertIn("Lari confirma LARI-", r)
        self.assertEqual(lari.BOT_MANUTENCAO.sistemas, {})
        codigo = r.split("Lari confirma ")[1].split("`")[0]
        r2 = self.ordem(f"Lari confirma {codigo}")
        self.assertIn("desligado", r2)
        self.assertFalse(lari.BOT_MANUTENCAO.sistemas["tickets"])

    def test_ativar_org_direto_e_dissolver_confirma(self):
        self.assertIn("ativa", self.ordem("Lari ativa a org roxos"))
        r = self.ordem("Lari dissolve a org roxos")
        self.assertIn("confirma", r)

    def test_tarefa_e_sugestao(self):
        self.assertIn("TAREFA-", self.ordem("Lari anota tarefa testar"))
        self.assertIn("fila das IAs",
                      self.ordem("Lari cria um sistema novo de pesca"))
        self.assertIn("TAREFAS", self.ordem("Lari tarefas"))

    def test_voz_exige_nome_e_paulo(self):
        self.assertIn("Me chama pelo nome",
                      lari.executar_voz("status", "voz-discord", PAULO))
        self.assertIn("conecte ok",
                      lari.executar_voz("Lari status", "voz-discord",
                                        PAULO))
        self.assertIn("só obedeço",
                      lari.executar_voz("Lari status", "voz-discord",
                                        "999"))
        self.assertIn("conecte ok",
                      lari.executar_voz("Lari status", "voz-cidade",
                                        "Dg_Games"))

    def test_botoes_e_modal(self):
        ids = [b["custom_id"] for linha in lari.componentes()
               for b in linha["components"]]
        self.assertIn("lari:falar", ids)
        self.assertEqual(lari.modal("pesquisar")["custom_id"],
                         "lari_modal:pesquisar")


if __name__ == "__main__":
    unittest.main()
