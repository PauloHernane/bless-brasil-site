import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
_tmp = Path(tempfile.mkdtemp())
os.environ["TILA_DB_PATH"] = str(_tmp / "tila.db")
os.environ["TILA_QUARENTENA"] = str(_tmp / "quarentena")
import tila  # noqa: E402

PAULO = tila.OWNER_ID


class TestTila(unittest.TestCase):
    def setUp(self):
        tila.BUSCA_WEB = lambda q: [{
            "titulo": "OpenRP MIT license",
            "url": "https://exemplo.com/openrp",
            "resumo": "MIT license"}]
        tila.CONSTRUIR = None

        def fake_baixar(url, destino, limite):
            destino.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(destino, "w") as z:
                z.writestr("gamemode.pwn", "// teste")
                z.writestr("../fora.txt", "perigoso")
            return destino.stat().st_size
        tila.BAIXAR = fake_baixar

    def cmd(self, acao, texto="", protocolo="", identidade=PAULO):
        return tila.executar(acao, texto, protocolo, identidade)

    def test_so_admin_alto(self):
        self.assertIn("ADMINISTRAÇÃO ALTA",
                      self.cmd("status", identidade="999"))
        self.assertIn("TILA", self.cmd("ajuda"))

    def test_pesquisar_protocolo_e_direitos(self):
        r = self.cmd("pesquisar", "openrp samp")
        self.assertIn("BBR-TILA-", r)
        self.assertIn("liberado", r)
        self.assertIn("https://exemplo.com/openrp", r)

    def test_direitos_bloqueado_e_copyleft(self):
        self.assertIn("bloqueado",
                      self.cmd("direitos", "source vazado sem licenca"))
        self.assertIn("copyleft", self.cmd("direitos", "GPL v3"))

    def test_baixar_sem_licenca_exige_aprovacao(self):
        r = self.cmd("baixar", "https://exemplo.com/pacote.zip")
        self.assertIn("AGUARDANDO APROVAÇÃO", r)
        codigo = r.split("`")[1]
        self.assertIn("aprovado", self.cmd("aprovar", "confere", codigo))
        r2 = self.cmd("baixar", "https://exemplo.com/pacote.zip", codigo)
        self.assertIn("QUARENTENA", r2)

    def test_baixar_recusa_http_e_executavel(self):
        self.assertIn("https", self.cmd("baixar", "http://x.com/a.zip"))
        self.assertIn("extensão", self.cmd("baixar", "https://x.com/a.exe"))

    def test_montar_inventario_seguro(self):
        r = self.cmd("pesquisar", "openrp")
        codigo = r.split("`")[1]
        self.cmd("baixar", "https://exemplo.com/pacote.zip", codigo)
        r2 = self.cmd("montar", protocolo=codigo)
        self.assertIn("MONTADO", r2)
        self.assertIn("1 perigosos", r2)

    def test_construir_so_aprovado(self):
        r = self.cmd("pesquisar", "openrp")
        codigo = r.split("`")[1]
        self.assertIn("bloqueada", self.cmd("construir", protocolo=codigo))
        self.cmd("aprovar", protocolo=codigo)
        self.assertIn("PLANO PRONTO", self.cmd("construir", protocolo=codigo))
        tila.CONSTRUIR = lambda reg: "build ok"
        r2 = self.cmd("pesquisar", "openrp 2")
        c2 = r2.split("`")[1]
        self.cmd("aprovar", protocolo=c2)
        self.assertIn("CONSTRUÍDO", self.cmd("construir", protocolo=c2))

    def test_recusar_trava(self):
        r = self.cmd("pesquisar", "algo")
        codigo = r.split("`")[1]
        self.assertIn("recusado", self.cmd("recusar", "não", codigo))
        self.assertIn("já está", self.cmd("aprovar", protocolo=codigo))

    def test_status_historico_comando(self):
        self.assertIn("Protocolos", self.cmd("status"))
        self.assertIn("HISTÓRICO", self.cmd("historico"))
        d = tila.definicao_comando()
        self.assertEqual(d["name"], "tila")
        self.assertNotIn("default_member_permissions", d)  # trava so pelo ID do Paulo


if __name__ == "__main__":
    unittest.main()
