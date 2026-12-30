import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp(prefix="bless-cartorio-")
os.environ["CARTORIO_DB"] = str(Path(os.environ["PAINEL_STATE_DIR"]) / "cartorio.db")

import cartorio_justica as cj  # noqa: E402
import tablet  # noqa: E402


class TestCartorioDocumentacao(unittest.TestCase):
    def test_documentacao_completa_prefeito_idempotente(self):
        doc = cj.emitir_documentacao_completa("Dg_Games", prefeito=True)
        tipos = {d["tipo"] for d in doc["documentos"]}
        self.assertTrue(doc["completa"])
        self.assertTrue({"CPF", "RG", "CNH", "CTPS", "RESIDENCIA",
                         "CERTIDAO", "DIPLOMA", "TERMO_POSSE"} <= tipos)
        self.assertTrue(doc["protocolo_prefeito"].startswith("BBR-CART-"))
        de_novo = cj.emitir_documentacao_completa("Dg_Games", prefeito=True)
        self.assertEqual(doc["total_documentos"], de_novo["total_documentos"])
        self.assertEqual(
            {d["numero"] for d in doc["documentos"]},
            {d["numero"] for d in de_novo["documentos"]})

    def test_publico_mascara_e_lista_privada(self):
        cj.emitir_documentacao_completa("Dg_Games", prefeito=True)
        publico = cj.documentacao("Dg_Games")
        self.assertTrue(all(d["numero"].startswith("***")
                            for d in publico["documentos"]))
        lista = cj.lista_privada()
        self.assertTrue(lista["privada"])
        self.assertEqual(lista["cidadaos"][0]["nick"], "Dg_Games")
        texto = cj.texto_apresentacao_prefeito("Dg_Games")
        self.assertIn(publico["protocolo_prefeito"], texto)
        self.assertIn("mascarados", texto)

    def test_tablet_phone_recebe_cartorio(self):
        cj.emitir_documentacao_completa("Dg_Games", prefeito=True)
        payload = tablet.montar(
            nick="Dg_Games", cartorio=cj.documentacao("Dg_Games"))
        self.assertTrue(payload["cartorio"]["completa"])
        self.assertTrue(any(g["id"] == "cartorio" for g in payload["guias"]))


if __name__ == "__main__":
    unittest.main()
