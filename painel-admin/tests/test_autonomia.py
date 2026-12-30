import os, sys, tempfile, unittest
from pathlib import Path

os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import autonomia as a


class T(unittest.TestCase):
    def setUp(self):
        a.ESTADO_PATH = Path(tempfile.mkdtemp()) / "estado.json"

    def test_classifica_erros_conhecidos(self):
        causa, _ = a.resumo_erro_apk({"erro": "libGTASA.so nao encontrado"})
        self.assertIn("nativo", causa)
        causa, _ = a.resumo_erro_apk({"log": "NoSuchFieldError button_gear"})
        self.assertIn("compilacao", causa)
        causa, _ = a.resumo_erro_apk(
            {"android": "7.1", "erro": "fecha ao abrir"})
        self.assertIn("Android antigo", causa)
        causa, _ = a.resumo_erro_apk(
            {"espaco_livre_gb": "1.5", "erro": "download parou"})
        self.assertIn("espaco", causa)

    def test_agrupa_padrao_por_android(self):
        ultimo = None
        for i in range(3):
            ultimo = a.registrar_erro_apk(
                {"aparelho": "Modelo X", "android": "12",
                 "erro": "libGTASA.so faltando"}, agora=100000 + i)
        self.assertEqual(
            ultimo["ultimas_24h"]["mesmo_android_e_causa"], 3)
        self.assertTrue(ultimo["padrao_repetido"])
        self.assertTrue(ultimo["conhecida"])

    def test_restart_respeita_espera_e_teto(self):
        chamadas = []
        a.OPTIK = lambda m, p, b: chamadas.append((m, p, b)) or {}
        estado = {"jogo_offline_desde": 1000}
        # Ainda dentro da espera: nada.
        self.assertEqual(a.tentar_restart_jogo(estado, agora=1100), "")
        # Offline ha tempo: reinicia 1x.
        acao = a.tentar_restart_jogo(
            estado, agora=1000 + a.JOGO_OFFLINE_SEG + 1)
        self.assertIn("reinicio automatico", acao)
        self.assertEqual(len(chamadas), 1)
        # Intervalo minimo entre tentativas.
        self.assertEqual(a.tentar_restart_jogo(
            estado, agora=1000 + a.JOGO_OFFLINE_SEG + 60), "")
        # Teto da janela: avisa uma vez e para.
        estado["restart_tentativas"] = [99000, 99500]
        acao = a.tentar_restart_jogo(estado, agora=100000)
        self.assertIn("teto", acao)
        self.assertEqual(a.tentar_restart_jogo(estado, agora=100100), "")

    def test_ciclo_alerta_so_na_transicao(self):
        alertas = []
        original_coletar, original_alertar = a.coletar, a.alertar
        a.alertar = lambda texto: alertas.append(texto) or True
        try:
            a.coletar = lambda: {"site": (False, "site caiu"),
                                 "_estado_jogo": ""}
            a.ciclo(agora=200000)          # 1a falha: confirma
            a.ciclo(agora=200300)          # 2a falha: alerta
            a.ciclo(agora=200600)          # continua caido: sem spam
            self.assertEqual(len(alertas), 1)
            a.coletar = lambda: {"site": (True, "site ok"),
                                 "_estado_jogo": ""}
            a.ciclo(agora=200900)          # voltou: avisa
            self.assertEqual(len(alertas), 2)
            self.assertIn("voltou", alertas[1])
        finally:
            a.coletar, a.alertar = original_coletar, original_alertar


if __name__ == "__main__":
    unittest.main()
