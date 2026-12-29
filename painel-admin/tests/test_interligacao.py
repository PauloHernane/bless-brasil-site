import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ["SISTEMA_IA_DB"] = str(
    Path(os.environ["PAINEL_STATE_DIR"]) / "sistema-ia.db")
from sistema_ia import interligacao as inter  # noqa: E402
import sistema_ia as sia  # noqa: E402


class TestInterligacao(unittest.TestCase):
    def test_protocolo_unico_por_tipo(self):
        for tipo, prefixo in (("cargo_setado", "CAR"),
                              ("ticket_aberto", "TKT"),
                              ("midia", "MID"), ("avaliacao", "AVA")):
            codigo = inter.novo_protocolo(tipo)
            self.assertRegex(codigo, rf"^BBR-{prefixo}-[A-Z2-9]{{6}}$")
        self.assertNotEqual(inter.novo_protocolo("evento"),
                            inter.novo_protocolo("evento"))

    def test_detecta_discord_pelo_nome(self):
        self.assertEqual(inter.detectar_finalidade(
            "Bless Brasil Tickets"), "tickets")
        self.assertEqual(inter.detectar_finalidade(
            "Bless Brasil Organizações"), "organizacoes")
        self.assertEqual(inter.detectar_finalidade(
            "Bless Brasil Roleplay"), "principal")
        # Tickets ainda sem bot: sistema pronto, nao conectado.
        info = inter.discord_do_sistema("tickets")
        self.assertEqual(info["nome"], "Bless Brasil Tickets")
        self.assertFalse(info["conectado"])
        # Organizacoes mora no Discord proprio, desafogando o principal.
        self.assertEqual(inter.discord_do_sistema(
            "recrutamento")["finalidade"], "organizacoes")

    def test_cargo_e_ticket_avisam_principal(self):
        enviados = []
        r = inter.avisar_cargo_setado(
            "João Silva", "Polícia Federal", "organizacoes",
            quem_setou="Paulo",
            enviar=lambda canal, texto: enviados.append((canal, texto)))
        self.assertTrue(r["enviado"])
        canal, texto = enviados[0]
        self.assertEqual(canal, inter.CANAL_INTERLIGACAO)
        self.assertIn("@here", texto)
        self.assertIn(r["protocolo"], texto)
        self.assertIn("João Silva", texto)
        self.assertIn("Bless Brasil Organizações", texto)
        self.assertIn("Criador: Dggames", texto)
        self.assertNotIn("1587470507249508506", texto)  # sem ID
        r2 = inter.avisar_ticket("Maria", "denuncia de roubo", "tickets")
        self.assertRegex(r2["protocolo"], r"^BBR-TKT-")
        self.assertIn("Ticket aberto", r2["aviso"])

    def test_classifica_midia(self):
        self.assertEqual(inter.classificar_midia(
            {"content_type": "image/png", "filename": "x"}), "imagem")
        self.assertEqual(inter.classificar_midia(
            {"filename": "clipe.MP4"}), "video")
        self.assertEqual(inter.classificar_midia(
            {"filename": "audio.ogg"}), "audio")
        self.assertEqual(inter.classificar_midia(
            {"filename": "doc.pdf"}), "arquivo")
        self.assertIsNone(inter.classificar_midia({}))

    def test_midia_so_canal_designado(self):
        anexos = [{"filename": "foto.png", "url": "https://x/foto.png",
                   "content_type": "image/png"},
                  {"filename": "voz.mp3", "url": "https://x/voz.mp3"}]
        enviados = []
        regs = inter.registrar_midias(
            "João", "organizacoes", "📎・midias", anexos,
            enviar=lambda canal, texto: enviados.append(texto))
        self.assertEqual([r["tipo"] for r in regs], ["imagem", "audio"])
        self.assertTrue(all(r["protocolo"].startswith("BBR-MID-")
                            for r in regs))
        self.assertEqual(len(enviados), 2)
        # Canal comum/privado nao designado: nada registrado.
        self.assertEqual(inter.registrar_midias(
            "João", "principal", "chat-geral", anexos), [])
        # Mensagem de bot ignorada.
        self.assertEqual(inter.tratar_mensagem_midia({
            "author": {"username": "bot", "bot": True},
            "channel_nome": "midias", "attachments": anexos}), [])

    def test_comando_interligacao_pelo_nome(self):
        r = sia.tratar_texto("interligacao", "1571870753819730053")
        self.assertIn("INTERLIGAÇÃO DOS DISCORDS", r["texto"])
        self.assertIn("Bless Brasil Tickets", r["texto"])


if __name__ == "__main__":
    unittest.main()
