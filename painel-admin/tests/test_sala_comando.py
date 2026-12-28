#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="sala-")
os.environ["PAINEL_STATE_DIR"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import sala_comando as sala

VERIFICADO = "1586958827268608203"
HELPER = "1586918079760306341"
ADMIN = "1586021556180492299"
ROXOS = "1586948815217238096"


def inter(custom, user="999", roles=()):
    return {"member": {"user": {"id": user, "username": "teste"},
                       "roles": list(roles)},
            "data": {"custom_id": custom}}


def resposta(texto, ephemeral=True, components=None, embeds=None):
    return {"type": 4, "data": {"content": texto,
                                "components": components or []}}


class TestSalaComando(unittest.TestCase):
    def test_catalogo_completo(self):
        self.assertGreaterEqual(len(sala.catalogo()), 600)
        nomes = {c["nome"] for c in sala.catalogo()}
        for nome in ("/ban", "/configcidade", "/cidadorio", "/criador",
                     "/cartorio", "/avisosadmin", "/lari"):
            self.assertIn(nome, nomes)

    def test_paulo_ve_todos_admin_lista_por_nivel(self):
        paulo = sala.comandos_para(["paulo"])
        self.assertEqual(len(paulo), len(sala.catalogo()))
        helper = sala.comandos_para(["equipe"])
        self.assertTrue(all(c["admin_min"] <= 2 for c in helper))
        self.assertLess(len(helper), len(paulo))
        alto = sala.comandos_para(["admin_alto"])
        self.assertTrue(all(c["admin_min"] <= 6 for c in alto))
        texto = sala.texto_por_cargo()
        for nivel in range(1, 8):
            self.assertIn(f"Admin {nivel}+", texto)

    def test_sem_cargo_nao_solicita(self):
        r = sala.tratar_modal(
            {"member": {"user": {"id": "999"}, "roles": []},
             "data": {"custom_id": "sala_modal:solicitar",
                      "components": [{"components": [
                          {"custom_id": "nick", "value": "Teste_Silva"},
                          {"custom_id": "item_tipo", "value": "beneficio"},
                          {"custom_id": "item", "value": "vip_ouro"}]}]}},
            resposta, False)
        self.assertIn("CADASTRO", r["data"]["content"])

    def test_fluxo_solicitar_aprovar_revogar(self):
        codigo = sala.solicitar({"id": "999"}, "Teste_Silva",
                                "beneficio", "vip_ouro", "teste")
        self.assertEqual(len(sala.solicitacoes_pendentes()), 1)
        r = sala.decidir_solicitacao(codigo, True, "discord:paulo")
        self.assertTrue(r["aprovada"])
        aut = r["autorizacao"]["codigo"]
        self.assertIn(aut, sala.texto_autorizacoes())
        sala.revogar(aut, "discord:paulo")
        self.assertNotIn(aut, sala.texto_autorizacoes())
        self.assertIn("revogar", sala.texto_historico())

    def test_beneficio_entrega_pela_ponte(self):
        sala.EXECUTAR_JOGO = lambda a, alvo, valor, motivo, autor: {
            "ok": True, "msg": "entregue"}
        try:
            r = sala.autorizar("nick", "Teste_Silva", "beneficio",
                               "diamantes", valor="50", ator="paulo")
            self.assertIn("entregue", r["entrega"])
        finally:
            sala.EXECUTAR_JOGO = None

    def test_painel_so_paulo(self):
        for custom in ("sala:autorizar", "sala:revogar",
                       "sala:autorizacoes", "sala:solicitacoes"):
            r = sala.tratar_componente(
                inter(custom, roles=[ADMIN, VERIFICADO]), resposta, False)
            self.assertIn("SOMENTE", r["data"]["content"], custom)
        r = sala.tratar_componente(
            inter("sala:meus", roles=[ROXOS, VERIFICADO]), resposta, False)
        self.assertIn("SEUS COMANDOS", r["data"]["content"])

    def test_item_invalido(self):
        with self.assertRaises(ValueError):
            sala.autorizar("nick", "Teste_Silva", "comando", "/naoexiste")
        with self.assertRaises(ValueError):
            sala.solicitar({"id": "1"}, "Teste_Silva", "beneficio",
                           "ouro_infinito")


if __name__ == "__main__":
    unittest.main()
