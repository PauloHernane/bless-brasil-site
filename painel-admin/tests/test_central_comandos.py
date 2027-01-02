import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("LOJA_PIX_CHAVE", "chave-teste@example.com")
import central_comandos as cc


class CentralComandosTest(unittest.TestCase):
    def test_catalogo_e_categorias(self):
        comandos = cc.carregar()
        self.assertGreater(len(comandos), 500)
        self.assertEqual(sum(c["total"] for c in cc.categorias(comandos)),
                         len(comandos))
        self.assertTrue(all(c["risco"] in ("baixo", "medio", "alto")
                            for c in comandos))
        self.assertTrue(all(c["permissao"] and c["copiar"]
                            for c in comandos))

    def test_busca_sem_acento_e_filtros(self):
        comandos = cc.carregar()
        achados = cc.filtrar(comandos, busca="organizacoes")
        self.assertTrue(achados)
        altos = cc.filtrar(comandos, risco="alto")
        self.assertTrue(altos)
        self.assertTrue(all(c["risco"] == "alto" for c in altos))

    def test_risco_e_aprovacao_sem_segredo(self):
        self.assertEqual(cc.risco_de({"nome": "/ban", "admin_min": 0}),
                         "alto")
        publico = cc.aprovacao_publica(
            {"codigo": "APR-TESTE", "titulo": "Teste",
             "canal_id": "123", "token": "segredo"})
        self.assertNotIn("canal_id", publico)
        self.assertNotIn("token", publico)

    def test_atalhos_ias(self):
        self.assertEqual([a["comando"] for a in cc.ATALHOS_IA],
                         ["/lari", "/patroa", "/muse"])


if __name__ == "__main__":
    unittest.main()
