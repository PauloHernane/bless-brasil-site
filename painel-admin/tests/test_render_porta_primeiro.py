import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("PORT", "10000")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import painel  # noqa: E402


class TestRenderPortaPrimeiro(unittest.TestCase):
    def tearDown(self):
        painel.RESTAURACAO_PRONTA.set()

    def test_health_livre_e_rotas_bloqueadas_durante_restauracao(self):
        painel.RESTAURACAO_PRONTA.clear()
        handler = object.__new__(painel.Handler)
        self.assertFalse(handler._restauracao_bloqueia("/health"))
        self.assertFalse(handler._restauracao_bloqueia(
            "/artwork/models/skin.dff"))
        self.assertTrue(handler._restauracao_bloqueia("/api/login"))
        self.assertTrue(handler._restauracao_bloqueia("/conta/login"))

    def test_tudo_libera_apos_restauracao(self):
        painel.RESTAURACAO_PRONTA.set()
        handler = object.__new__(painel.Handler)
        self.assertFalse(handler._restauracao_bloqueia("/api/login"))

    def test_boot_abre_porta_antes_de_restaurar(self):
        fonte = Path(painel.__file__).read_text(encoding="utf-8")
        main = fonte.split('if __name__ == "__main__":', 1)[1]
        self.assertLess(main.index('ThreadingHTTPServer(("0.0.0.0", PORT)'),
                        main.index("persistencia.restaurar_se_preciso()"))
        self.assertIn("RESTAURACAO_PRONTA.wait()", main)


if __name__ == "__main__":
    unittest.main()
