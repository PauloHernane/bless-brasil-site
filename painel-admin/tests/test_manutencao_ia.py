import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["MANUTENCAO_DB"] = str(Path(tempfile.mkdtemp()) / "m.db")
import manutencao_ia as g

class GuardiaTest(unittest.TestCase):
    def test_bug_dedupe_e_resolver(self):
        b1, novo1 = g.registrar_bug("jogo", "Carro voando", local="Praca")
        b2, novo2 = g.registrar_bug("jogo", "Carro voando", local="Praca")
        self.assertTrue(novo1); self.assertFalse(novo2)
        self.assertEqual(b1["codigo"], b2["codigo"])
        self.assertEqual(b2["ocorrencias"], 2)
        self.assertTrue(g.resolver_bug(b1["codigo"]))
    def test_analises(self):
        self.assertTrue(g.analisar_log("array index out of bounds"))
        self.assertTrue(g.analisar_update({"versionCode": 1}))
        self.assertTrue(g.analisar_comandos(["menu", "menu"]))
        self.assertEqual(g.analisar_update(
            {"versionCode": 1, "versionName": "x",
             "apkUrl": "https://github.com/PauloHernane/a/b.apk"}), [])
    def test_atualizacao_so_vazia_aviso_30s(self):
        anuncios = []
        g.ANUNCIAR_DISCORD = lambda c, t: anuncios.append(t) or True
        g.ANUNCIAR_CIDADE = lambda t: {"ok": True}
        g.REINICIAR = lambda ator: {"ok": True, "msg": "restart ok"}
        g.JOGADORES_ONLINE = lambda: 3
        codigo = g.enfileirar_atualizacao("Correcao teste", "fundador")
        r = g.processar_fila(dormir=lambda s: None)
        self.assertEqual(r["estado"], "aguardando_cidade_vazia")
        g.JOGADORES_ONLINE = lambda: 0
        esperas = []
        r = g.processar_fila(dormir=esperas.append)
        self.assertEqual(r["estado"], "aplicada")
        self.assertEqual(esperas, [30])
        self.assertTrue(any("@here" in a and "30 SEGUNDOS" in a
                            for a in anuncios))
    def test_adia_se_jogador_entra(self):
        g.ANUNCIAR_DISCORD = lambda c, t: True
        g.ANUNCIAR_CIDADE = lambda t: {"ok": True}
        g.REINICIAR = lambda ator: {"ok": True, "msg": "x"}
        leituras = iter([0, 1])
        g.JOGADORES_ONLINE = lambda: next(leituras)
        g.enfileirar_atualizacao("Outra", "fundador")
        r = g.processar_fila(dormir=lambda s: None)
        self.assertEqual(r["estado"], "adiada_jogador_entrou")
        for item in g.fila():
            g.cancelar_atualizacao(item["codigo"])
    def test_varredura_sem_http(self):
        g.LOG_SERVIDOR = lambda: "Error: algo falhou"
        g.RELATORIOS = lambda: [{"Status": "Pendente", "Texto": "travado",
                                 "Numero": 9, "Nome": "Dg", "Zona": "Praca"}]
        g.TICKETS_BUG = lambda: []
        g.COMANDOS_DISCORD = lambda: ["menu", "admin-comandos",
                                     "ticket", "comprar"]
        r = g.varredura(buscar_http=False)
        self.assertGreaterEqual(r["achados"], 2)
if __name__ == "__main__":
    unittest.main()
