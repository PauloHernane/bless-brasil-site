import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "backend"))
os.environ.setdefault("PAINEL_STATE_DIR",
                      tempfile.mkdtemp(prefix="apk-log-"))

import apk_log  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
FRONTEIRA = "----TesteBlessLog"


def multipart(campos, arquivo=None):
    partes = []
    for nome, valor in campos.items():
        partes.append(
            f"--{FRONTEIRA}\r\nContent-Disposition: form-data; "
            f'name="{nome}"\r\n\r\n'.encode()
            + (valor if isinstance(valor, bytes)
               else valor.encode()) + b"\r\n")
    if arquivo:
        nome, tipo, dados = arquivo
        partes.append(
            f"--{FRONTEIRA}\r\nContent-Disposition: form-data; "
            f'name="arquivo"; filename="{nome}"\r\n'
            f"Content-Type: {tipo}\r\n\r\n".encode() + dados + b"\r\n")
    partes.append(f"--{FRONTEIRA}--\r\n".encode())
    return b"".join(partes), f"multipart/form-data; boundary={FRONTEIRA}"


class ApkLogTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        apk_log.REGISTRO_PATH = base / "apk-logs.json"
        apk_log._janela.clear()
        self.postados = []
        self.anexos = []
        apk_log._token = lambda: "Bot teste"
        apk_log._postar_texto = lambda texto: (
            self.postados.append(texto) or {"id": "111"})
        apk_log._postar_com_anexo = (
            lambda texto, nome, tipo, dados:
            self.anexos.append((texto, nome, tipo, dados))
            or {"id": "222"})

    def enviar(self, campos=None, arquivo=None, ip="1.2.3.4"):
        base = {"nick": "Paulo", "versao": "1.4.5",
                "aparelho": "Xiaomi", "android": "14",
                "ultima_acao": "entrar na cidade",
                "descricao": "fechou sozinho",
                "log": "linha1\ncrash libGTASA"}
        base.update(campos or {})
        corpo, tipo = multipart(base, arquivo)
        return apk_log.tratar(corpo, tipo, ip)

    def test_sem_print_gera_protocolo_e_posta_resumo(self):
        codigo, resp = self.enviar()
        self.assertEqual(codigo, 200)
        self.assertRegex(resp["protocolo"], r"^BBR-LOG-[A-Z0-9]{6}$")
        self.assertFalse(resp["anexo"])
        self.assertEqual(len(self.postados), 1)
        self.assertIn(resp["protocolo"], self.postados[0])
        self.assertIn("crash libGTASA", self.postados[0])
        self.assertLessEqual(len(self.postados[0]), 1990)

    def test_com_print_png_anexa_com_nome_do_protocolo(self):
        codigo, resp = self.enviar(arquivo=("print.png", "image/png",
                                            PNG))
        self.assertEqual(codigo, 200)
        self.assertTrue(resp["anexo"])
        texto, nome, tipo, dados = self.anexos[0]
        self.assertEqual(nome, resp["protocolo"] + ".png")
        self.assertEqual(tipo, "image/png")
        self.assertEqual(dados, PNG)

    def test_com_print_jpg(self):
        codigo, resp = self.enviar(arquivo=("foto.jpg", "image/jpeg",
                                            JPG))
        self.assertEqual(codigo, 200)
        self.assertEqual(self.anexos[0][1], resp["protocolo"] + ".jpg")

    def test_assinatura_invalida_recusada(self):
        codigo, _ = self.enviar(
            arquivo=("print.png", "image/png", b"nao e png"))
        self.assertEqual(codigo, 415)
        codigo, _ = self.enviar(
            arquivo=("print.jpg", "image/jpeg", PNG))
        self.assertEqual(codigo, 415)
        self.assertEqual(self.anexos, [])
        self.assertEqual(self.postados, [])

    def test_extensao_e_tipo_nao_aceitos(self):
        codigo, _ = self.enviar(
            arquivo=("print.gif", "image/gif", PNG))
        self.assertEqual(codigo, 415)
        codigo, _ = self.enviar(
            arquivo=("print.png", "text/html", PNG))
        self.assertEqual(codigo, 415)

    def test_print_maior_que_5mb(self):
        grande = PNG + b"\x00" * (apk_log.MAX_PRINT)
        codigo, _ = self.enviar(
            arquivo=("print.png", "image/png", grande))
        self.assertEqual(codigo, 413)
        self.assertEqual(self.anexos, [])

    def test_log_maior_que_16kb_cortado_e_resumo_truncado(self):
        codigo, resp = self.enviar(
            campos={"log": "x" * 20000 + "\nFIM_DO_CRASH"})
        self.assertEqual(codigo, 200)
        self.assertTrue(resp["log_cortado"])
        self.assertLessEqual(len(self.postados[0]), 1990)

    def test_mencoes_neutralizadas(self):
        codigo, _ = self.enviar(campos={
            "nick": "@everyone <@123456> <#999>",
            "descricao": "@here olha isso",
            "log": "@everyone <@&777> crash"})
        self.assertEqual(codigo, 200)
        texto = self.postados[0]
        self.assertNotIn("@everyone", texto.replace("@\u200b", "@X"))
        self.assertNotIn("<@123456>", texto)
        self.assertNotIn("<@&777>", texto)
        self.assertNotIn("<#999>", texto)

    def test_sem_log_e_sem_descricao_recusado(self):
        codigo, _ = self.enviar(campos={"log": "", "descricao": ""})
        self.assertEqual(codigo, 400)

    def test_nao_multipart_recusado(self):
        codigo, _ = apk_log.tratar(b"{}", "application/json", "9.9.9.9")
        self.assertEqual(codigo, 400)

    def test_rate_limit_10_por_hora(self):
        for i in range(10):
            codigo, _ = self.enviar(ip="5.5.5.5")
            self.assertEqual(codigo, 200)
        codigo, _ = self.enviar(ip="5.5.5.5")
        self.assertEqual(codigo, 429)
        codigo, _ = self.enviar(ip="6.6.6.6")
        self.assertEqual(codigo, 200)

    def test_protocolos_unicos(self):
        protocolos = set()
        for i in range(5):
            _, resp = self.enviar(ip=f"7.7.7.{i}")
            protocolos.add(resp["protocolo"])
        self.assertEqual(len(protocolos), 5)

    def test_falha_do_anexo_posta_texto_com_aviso(self):
        def explode(*a):
            raise RuntimeError("discord recusou")
        apk_log._postar_com_anexo = explode
        codigo, resp = self.enviar(arquivo=("print.png", "image/png",
                                            PNG))
        self.assertEqual(codigo, 200)
        self.assertFalse(resp["anexo"])
        self.assertIn("print nao foi anexado", self.postados[0])

    def test_rota_registrada_no_painel(self):
        painel = (Path(__file__).resolve().parent.parent
                  / "backend" / "painel.py").read_text(encoding="utf-8")
        self.assertIn('rota == "/apk/log"', painel)
        self.assertIn('"apk_log_discord": True', painel)
        self.assertTrue(re.search(r"1586131476238569523",
                                  Path(apk_log.__file__).read_text(
                                      encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
