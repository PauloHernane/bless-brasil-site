import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("OPTIKLINK_API_KEY", "chave-teste")
import painel


class PonteOptikLinkTest(unittest.TestCase):
    def test_403_mostra_causa_e_passo_render(self):
        exc = urllib.error.HTTPError("https://host", 403, "Forbidden", {}, None)
        msg = painel.mensagem_erro_ponte(exc)
        self.assertIn("chave OptikLink do Render recusada (403)", msg)
        self.assertIn("OPTIKLINK_API_KEY", msg)
        self.assertIn("nunca no chat", msg)
        self.assertIn("acao nao foi executada", msg)

    def test_anuncio_seguro_escreve_e_le_resultado(self):
        gravado = {}

        def escrever(arquivo, conteudo):
            gravado[arquivo] = conteudo.decode()
            return {}

        def baixar(arquivo):
            seq = [l.split("=", 1)[1] for l in
                   gravado["/scriptfiles/PainelAdmin/comandos.ini"].splitlines()
                   if l.startswith("seq=")][0]
            return f"seq={seq}\nok=1\nmsg=anuncio enviado\n".encode()

        with mock.patch.object(painel, "OPT_KEY", "chave-teste"), \
                mock.patch.object(painel, "optik_write", escrever), \
                mock.patch.object(painel, "optik_download", baixar), \
                mock.patch.object(painel, "auditoria", lambda *a: None), \
                mock.patch.object(painel.time, "sleep", lambda *_: None):
            r = painel.executar_acao(
                "anuncio", "", "Teste seguro", "", "Painel:Paulo")
        self.assertTrue(r["ok"])
        self.assertIn("acao=anuncio", gravado[
            "/scriptfiles/PainelAdmin/comandos.ini"])


if __name__ == "__main__":
    unittest.main()
