#!/usr/bin/env python3
"""Testes do executor da Tila: pacote aprovado, texturas e dialogos."""
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="tila-executor-")
os.environ["PAINEL_STATE_DIR"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import tila  # noqa: E402
import tila_executor  # noqa: E402

PAULO = tila.OWNER_ID


class TestExecutor(unittest.TestCase):
    def setUp(self):
        tila.CONSTRUIR = tila_executor.construir
        tila.LOG_CANAL = None

    def _protocolo_aprovado(self, pedido):
        codigo = tila._criar("pesquisar", pedido, "", "liberado",
                             "pesquisado", "fonte teste", "teste")
        tila.executar("aprovar", protocolo=codigo, identidade=PAULO)
        return codigo

    def test_constroi_especificacao_textura_dialogo(self):
        codigo = self._protocolo_aprovado(
            "corrigir textura preta e criar dialogo da sede")
        resp = tila.executar("construir", protocolo=codigo,
                             identidade=PAULO)
        self.assertIn("CONSTRUÍDO", resp)
        self.assertIn("Nada publicado", resp)
        pacote = tila_executor.CONSTRUCOES / f"{codigo}-construcao.zip"
        self.assertTrue(pacote.exists())
        with zipfile.ZipFile(pacote) as z:
            nomes = z.namelist()
            manifesto = json.loads(z.read("MANIFESTO.json"))
            dialogo = z.read("dialogos/dialogo_bless.inc").decode()
        self.assertIn("TEXTURAS.md", nomes)
        self.assertIn("PLANO-INSTALACAO.md", nomes)
        self.assertFalse(manifesto["publicado"])
        self.assertIn("ShowPlayerDialog", dialogo)
        self.assertIn(codigo, dialogo)

    def test_pacote_quarentena_pares_textura_e_seguranca(self):
        tila_executor.QUARENTENA.mkdir(parents=True, exist_ok=True)
        origem = tila_executor.QUARENTENA / "skin-teste.zip"
        with zipfile.ZipFile(origem, "w") as z:
            z.writestr("skin_bless.dff", b"dff")
            z.writestr("skin_bless.txd", b"txd")
            z.writestr("carro_sem_textura.dff", b"dff")
            z.writestr("../fora.txt", b"x")
            z.writestr("virus.exe", b"x")
        codigo = tila._criar(
            "baixar", "skin bless", "", "liberado", "baixado",
            f"quarentena {origem.name} 10 bytes", "teste")
        tila.executar("aprovar", protocolo=codigo, identidade=PAULO)
        resp = tila.executar("construir", protocolo=codigo,
                             identidade=PAULO)
        self.assertIn("CONSTRUÍDO", resp)
        self.assertIn("1 problema(s) de par", resp)
        pacote = tila_executor.CONSTRUCOES / f"{codigo}-construcao.zip"
        with zipfile.ZipFile(pacote) as z:
            nomes = z.namelist()
            manifesto = json.loads(z.read("MANIFESTO.json"))
        self.assertIn("arquivos/skin_bless.dff", nomes)
        self.assertNotIn("arquivos/virus.exe", nomes)
        self.assertEqual(manifesto["categorias"]["texturas"], 1)
        self.assertEqual(manifesto["problemas_textura"], 1)
        self.assertTrue(manifesto["arquivos"][0]["sha256"])

    def test_sem_aprovacao_nao_constroi(self):
        codigo = tila._criar("pesquisar", "mapa novo", "", "liberado",
                             "pesquisado", "fonte", "teste")
        resp = tila.executar("construir", protocolo=codigo,
                             identidade=PAULO)
        self.assertIn("bloqueada", resp)

    def test_so_paulo(self):
        resp = tila.executar("status", identidade="123")
        self.assertIn("SÓ OBEDECE", resp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
