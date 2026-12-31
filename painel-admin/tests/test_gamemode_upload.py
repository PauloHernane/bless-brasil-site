import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ["BLESS_GM_DATA"] = tempfile.mkdtemp(prefix="bless-gm-teste-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import gamemode_upload as g  # noqa: E402


def zip_com(nome, conteudo):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(nome, conteudo)
    return buf.getvalue()


class TestoFluxo(unittest.TestCase):
    def test_fluxo_completo_protocolo_autorizacao_distribuicao_rollback(self):
        v1 = g.salvar_upload("brasilia", "bless.pwn", "Dg_Games", "v1", b"main(){} // v1")
        self.assertEqual(v1["protocolo"], "BBR-GM-000001")
        self.assertEqual(v1["estado"], "aguardando_aprovacao")
        # duplicada pelo hash não cria versão nova
        dup = g.salvar_upload("brasilia", "bless.pwn", "Dg_Games", "v1", b"main(){} // v1")
        self.assertTrue(dup["duplicada"])
        # distribuir sem autorizar é proibido
        with self.assertRaises(ValueError):
            g.distribuir(v1["protocolo"], "Paulo")
        g.autorizar(v1["protocolo"], "Paulo", True)
        g.distribuir(v1["protocolo"], "Paulo")
        nome, dados = g.baixar(v1["protocolo"])
        self.assertTrue(nome.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(dados)) as z:
            self.assertIn("MANIFESTO.json", z.namelist())
        v2 = g.salvar_upload("brasilia", "bless.pwn", "Dg_Games", "v2", b"main(){} // v2")
        g.autorizar(v2["protocolo"], "Paulo", True)
        g.distribuir(v2["protocolo"], "Paulo")
        self.assertEqual(g.ler(v1["protocolo"])["estado"], "substituida")
        voltou = g.rollback("brasilia", "Paulo")
        self.assertEqual(voltou["protocolo"], v1["protocolo"])
        self.assertEqual(g.ler(v2["protocolo"])["estado"], "rollback")
        acoes = [a["acao"] for a in g.ler(v1["protocolo"])["auditoria"]]
        self.assertIn("aprovou", acoes)
        self.assertIn("baixou", acoes)
        self.assertIn("rollback_voltou", acoes)

    def test_segredo_bloqueia_e_reprovada_nao_distribui(self):
        pacote = zip_com("server.cfg", "rcon_password segredo-real-123\n")
        item = g.salvar_upload("teste", "cidade.zip", "alguem", "", pacote)
        self.assertEqual(item["estado"], "reprovada_validacao")
        with self.assertRaises(ValueError):
            g.autorizar(item["protocolo"], "Paulo", True)

    def test_zip_slip_e_extensao(self):
        item = g.salvar_upload("teste", "x.zip", "a", "", zip_com("../fora.pwn", "x"))
        self.assertEqual(item["estado"], "reprovada_validacao")
        item2 = g.salvar_upload("teste", "virus.exe", "a", "", b"MZ")
        self.assertEqual(item2["estado"], "reprovada_validacao")


if __name__ == "__main__":
    unittest.main()


class TestToken(unittest.TestCase):
    def test_token_dinamico_do_ambiente(self):
        os.environ["BLESS_GAMEMODE_ADMIN_TOKEN"] = "token-de-teste"
        try:
            self.assertTrue(g.token_configurado())
            self.assertTrue(g.token_valido("token-de-teste"))
            self.assertFalse(g.token_valido("errado"))
            self.assertFalse(g.token_valido(""))
        finally:
            del os.environ["BLESS_GAMEMODE_ADMIN_TOKEN"]
        self.assertFalse(g.token_configurado())
        self.assertFalse(g.token_valido("token-de-teste"))
