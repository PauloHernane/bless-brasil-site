import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
import cadastro_rg as cl


class TestCadastroRG(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "t.db")
        cl.FOTOS_DIR = os.path.join(self.tmp, "fotos")

    def test_fluxo_completo_libera_geral(self):
        st = cl.iniciar_cadastro("Joao_Silva", "123", True, db=self.db)
        self.assertEqual(st["estado"], "aguardando_foto")
        self.assertFalse(cl.liberacao_geral("Joao_Silva", "jogo", db=self.db)["permitido"])
        self.assertTrue(cl.liberacao_geral("Joao_Silva", "cadastro", db=self.db)["permitido"])
        st = cl.registrar_foto("Joao_Silva", "avatar", db=self.db)
        self.assertEqual(st["estado"], "aguardando_aprovacao")
        st = cl.decidir("Joao_Silva", True, "Morena", nivel_quem=5, db=self.db)
        self.assertTrue(st["liberado"])
        for sistema in ("jogo", "discord", "site", "recrutamento", "banco"):
            self.assertTrue(
                cl.liberacao_geral("Joao_Silva", sistema, db=self.db)["permitido"],
                sistema)
        self.assertTrue(st["rg"].startswith("BBR"))
        self.assertTrue(st["protocolo"].startswith("BBR-RG-"))

    def test_sem_vinculo_nao_aprova(self):
        cl.iniciar_cadastro("Maria_Souza", "", False, db=self.db)
        cl.registrar_foto("Maria_Souza", "avatar", db=self.db)
        with self.assertRaises(cl.ErroCadastro):
            cl.decidir("Maria_Souza", True, "Staff", nivel_quem=5, db=self.db)

    def test_nick_invalido_e_recusa_com_motivo(self):
        with self.assertRaises(cl.ErroCadastro):
            cl.iniciar_cadastro("joao", "1", True, db=self.db)
        cl.iniciar_cadastro("Pedro_Lima", "9", True, db=self.db)
        cl.registrar_foto("Pedro_Lima", "avatar", db=self.db)
        st = cl.decidir("Pedro_Lima", False, "Staff", nivel_quem=5,
                        motivo="Foto não é do personagem", db=self.db)
        self.assertEqual(st["estado"], "recusado")
        st = cl.registrar_foto("Pedro_Lima", "skin", db=self.db)
        self.assertEqual(st["estado"], "aguardando_aprovacao")

    def test_foto_enviada_sem_exif_e_cartao(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), (10, 120, 200)).save(buf, "JPEG")
        cl.iniciar_cadastro("Ana_Costa", "7", True, db=self.db)
        st = cl.registrar_foto("Ana_Costa", "enviada", buf.getvalue(), db=self.db)
        self.assertEqual(st["foto_tipo"], "enviada")
        cl.decidir("Ana_Costa", True, "Paulo", nivel_quem=6, db=self.db)
        destino = os.path.join(self.tmp, "rg.png")
        caminho = cl.gerar_cartao_rg("Ana_Costa", destino, db=self.db)
        self.assertTrue(os.path.getsize(caminho) > 10000)

    def test_abaixo_do_cargo_nao_aprova_e_suspensao(self):
        cl.iniciar_cadastro("Lucas_Reis", "5", True, db=self.db)
        cl.registrar_foto("Lucas_Reis", "avatar", db=self.db)
        with self.assertRaises(cl.ErroCadastro):
            cl.decidir("Lucas_Reis", True, "Outro", nivel_quem=2,
                       nivel_alvo=3, db=self.db)
        cl.decidir("Lucas_Reis", True, "Paulo", nivel_quem=6, db=self.db)
        st = cl.suspender("Lucas_Reis", "Paulo", "Quebrou regra", db=self.db)
        self.assertFalse(st["liberado"])
        self.assertFalse(
            cl.liberacao_geral("Lucas_Reis", "discord", db=self.db)["permitido"])


if __name__ == "__main__":
    unittest.main()


class TestPainelRG(unittest.TestCase):
    def test_listar_e_cartao_bytes(self):
        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "t.db")
        cl.FOTOS_DIR = os.path.join(tmp, "fotos")
        cl.iniciar_cadastro("Ana_Lima", "999", True, db=db)
        cl.registrar_foto("Ana_Lima", "avatar", db=db)
        fila = cl.listar(db=db)
        self.assertEqual(fila["contagens"].get("aguardando_aprovacao"), 1)
        self.assertEqual(fila["cadastros"][0]["nick"], "Ana_Lima")
        self.assertNotIn("foto_caminho", fila["cadastros"][0])
        png = cl.cartao_bytes("Ana_Lima", db=db)
        self.assertTrue(png.startswith(b"\x89PNG"))
