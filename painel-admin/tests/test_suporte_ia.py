import os, sys, tempfile, unittest
from pathlib import Path

os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ.pop("DISCORD_BOT_TOKEN", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import suporte_ia as s


class T(unittest.TestCase):
    def setUp(self):
        s.DB_PATH = Path(tempfile.mkdtemp()) / "teste.db"
        os.environ["SUPORTE_IA_COOLDOWN_SEG"] = "300"

    def ajuda(self, tipo="bugado", nick="Jogador_1", ip="1.2.3.4", **kw):
        dados = {"nick": nick, "servidor": "brasilia", "tipo": tipo,
                 "descricao": "fiquei travado no chao da praca"}
        dados.update(kw)
        return s.criar_ajuda(dados, ip, postar=False)

    def test_protocolo_diagnostico_e_acao_enfileirada(self):
        r = self.ajuda()
        self.assertRegex(r["protocolo"], r"^BBR-AJUDA-[A-Z0-9]{6}$")
        self.assertEqual((r["acao"], r["status"]),
                         ("teleport_spawn", "PENDENTE"))
        fila = s.acoes_pendentes("jogador_1", "brasilia")
        self.assertEqual([f["protocolo"] for f in fila], [r["protocolo"]])
        self.assertTrue(s.marcar_aplicada(r["protocolo"], "teleport ok"))
        self.assertEqual(s.acoes_pendentes(), [])
        self.assertFalse(s.marcar_aplicada(r["protocolo"]))  # ja aplicada
        self.assertEqual(s.consultar(r["protocolo"])["status"], "APLICADA")

    def test_tipos_e_acoes_seguras(self):
        casos = {"preso": "teleport_spawn", "veículo": "desbug_veiculo",
                 "morto": "reviver"}
        for i, (tipo, acao) in enumerate(casos.items()):
            r = self.ajuda(tipo, nick=f"Jogador_{i}", ip=f"1.2.3.{i}")
            self.assertEqual(r["acao"], acao)

    def test_item_so_com_registro(self):
        sem = self.ajuda("item", descricao="perdi minha mochila no bug")
        self.assertEqual((sem["acao"], sem["status"]),
                         (None, "AGUARDANDO_STAFF"))
        self.assertEqual(s.acoes_pendentes(), [])  # nada criado do nada
        com = self.ajuda("item", nick="Outro_1", ip="5.6.7.8",
                         descricao="perdi a mochila registrada",
                         item="mochila", registro_item="REG-123")
        self.assertEqual((com["acao"], com["status"]),
                         ("devolver_item", "PENDENTE"))
        fila = s.acoes_pendentes("outro_1")
        self.assertEqual(fila[0]["registro_item"], "REG-123")

    def test_cooldown_por_nick_e_por_ip(self):
        self.ajuda()
        with self.assertRaises(s.Cooldown) as ctx:  # mesmo nick, outro IP
            self.ajuda(ip="9.9.9.9")
        self.assertGreater(ctx.exception.retry_after, 0)
        with self.assertRaises(s.Cooldown):  # outro nick, mesmo IP
            self.ajuda(nick="Outro_1")
        os.environ["SUPORTE_IA_COOLDOWN_SEG"] = "0"
        self.assertTrue(self.ajuda()["ok"])  # cooldown desligado

    def test_validacao(self):
        for dados in ({"nick": "!!", "tipo": "bugado",
                       "descricao": "travado aqui"},
                      {"nick": "Jogador_1", "tipo": "dinheiro",
                       "descricao": "quero dinheiro gratis"},
                      {"nick": "Jogador_1", "tipo": "bugado",
                       "descricao": "oi"}):
            with self.assertRaises(ValueError):
                s.criar_ajuda(dados, "1.1.1.1", postar=False)


if __name__ == "__main__":
    unittest.main()
