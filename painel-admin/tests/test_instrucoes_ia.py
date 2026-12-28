import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["INSTRUCOES_IA_DB"] = str(
    Path(tempfile.mkdtemp()) / "instrucoes.db")
import instrucoes_ia as ins  # noqa: E402
import sala_comando as sala  # noqa: E402

PAULO = {"id": ins.OWNER_ID}
PLAYER = {"id": "999"}
MEMBRO_ORG = {"roles": ["1586948815217238096", "1586958827268608203"]}
MEMBRO_PRESO = {"roles": ["1587167112156160070"]}


def resposta(texto, components=None):
    return {"texto": texto, "components": components or []}


class InstrucoesIaTest(unittest.TestCase):
    def test_todos_cargos_tem_instrucao_e_ia(self):
        todos = ins.todos_cargos()
        self.assertGreaterEqual(len(todos), 58)
        for nome, grupo, area in todos.values():
            self.assertIn(area, ins.AREAS, nome)
            self.assertIn(grupo, ins.GRUPO_INSTRUCAO, nome)
        texto = ins.texto_todos_cargos(0) + ins.texto_todos_cargos(2)
        self.assertIn("TODOS OS CARGOS", texto)

    def test_meu_cargo_org_e_preso_e_novo(self):
        texto = ins.texto_meu_cargo(MEMBRO_ORG, PLAYER)
        self.assertIn("ROXOS", texto)
        self.assertIn("IA DA SUA ORGANIZAÇÃO", texto)
        texto = ins.texto_meu_cargo(MEMBRO_PRESO, PLAYER)
        self.assertIn("PRESO", texto)
        self.assertIn("CIDADÃO", texto)
        texto = ins.texto_meu_cargo({"roles": []}, PLAYER)
        self.assertIn("PLAYER NOVO", texto)
        self.assertIn("cadastro", texto.lower())

    def test_areas_paulo_ve_lari_player_nao(self):
        self.assertIn("lari", ins.areas_para({}, PAULO))
        self.assertNotIn("lari", ins.areas_para(MEMBRO_ORG, PLAYER))
        self.assertIn("organizacoes", ins.areas_para(MEMBRO_ORG, PLAYER))
        self.assertIn("cartorio", ins.areas_para(MEMBRO_PRESO, PLAYER))

    def test_conversar_area_responde_instrucao(self):
        texto = ins.conversar(
            "cartorio", "como tiro cpf rg e cnh no cartorio?",
            MEMBRO_ORG, PLAYER)
        self.assertIn("CARTÓRIO", texto)
        self.assertIn("/documentos", texto)

    def test_conversar_comando_cidade(self):
        texto = ins.conversar(
            "cidade", "como uso o comando /puxarveiculo?",
            MEMBRO_ORG, PLAYER)
        self.assertIn("/puxarveiculo", texto)

    def test_ordem_sensivel_so_paulo(self):
        texto = ins.conversar(
            "equipe", "bane esse jogador e libera diamantes",
            MEMBRO_ORG, PLAYER)
        self.assertIn("só obedece o **Paulo**", texto)
        texto = ins.conversar("lari", "Lari, status", MEMBRO_ORG, PLAYER)
        self.assertIn("só obedeço o Paulo", texto)

    def test_duvida_sem_resposta_registra(self):
        texto = ins.conversar(
            "cidade", "xyzqw blorpt zzzqq", MEMBRO_ORG, PLAYER)
        self.assertIn("INS-", texto)
        self.assertTrue(ins.duvidas_pendentes())

    def test_componente_e_modal(self):
        inter = {"member": {**MEMBRO_ORG, "user": PLAYER},
                 "data": {"custom_id": "instru:area",
                          "values": ["loja"]}}
        r = ins.tratar_componente(inter, resposta)
        self.assertIn("LOJA PIX", r["texto"])
        inter = {"member": {**MEMBRO_ORG, "user": PLAYER},
                 "data": {"custom_id": "instru:falar:loja"}}
        r = ins.tratar_componente(inter, resposta)
        self.assertEqual(r["type"], 9)
        inter = {"member": {**MEMBRO_ORG, "user": PLAYER},
                 "data": {"custom_id": "instru_modal:falar:loja",
                          "components": [{"components": [{
                              "custom_id": "pergunta",
                              "value": "como compro vip no pix?"}]}]}}
        r = ins.tratar_modal(inter, resposta)
        self.assertIn("PIX", r["texto"].upper())

    def test_paulo_todos_comandos(self):
        texto = ins.texto_paulo()
        self.assertIn(str(len(sala.catalogo())), texto)
        self.assertIn("/lari", texto)


if __name__ == "__main__":
    unittest.main()
