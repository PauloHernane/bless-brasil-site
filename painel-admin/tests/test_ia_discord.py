import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ.setdefault("DISCORD_PAINEL_DB",
                      str(Path(tempfile.mkdtemp()) / "ia.db"))
os.environ.setdefault("PAINEL_STATE_DIR", tempfile.mkdtemp())
import ia_discord as ia  # noqa: E402


class TestIA(unittest.TestCase):
    def test_mensagem_normal_passa(self):
        self.assertIsNone(ia.analisar_mensagem(
            "Boa noite familia, alguem vai entrar na cidade hoje?"))
        self.assertIsNone(ia.analisar_mensagem(
            "RECRUTAMENTO ABERTO PARA LIDER DA PREFEITURA"))

    def test_golpe_e_grave(self):
        cat, grav = ia.analisar_mensagem(
            "manda pix que eu dobro, coins gratis pra todo mundo")
        self.assertEqual(grav, 4)

    def test_convite_outro_servidor(self):
        cat, grav = ia.analisar_mensagem("entra no meu discord.gg/abc123")
        self.assertEqual(cat, "divulgação de outro servidor")

    def test_escada_gradual(self):
        self.assertEqual(ia.decidir_punicao(2, 0)[1], 0)       # aviso
        self.assertEqual(ia.decidir_punicao(2, 1)[1], 600)     # 10min
        self.assertEqual(ia.decidir_punicao(2, 2)[1], 3600)    # 1h
        self.assertEqual(ia.decidir_punicao(2, 3)[1], 86400)   # 24h
        self.assertEqual(ia.decidir_punicao(2, 9)[1], 604800)  # 7 dias
        acao, timeout, alerta = ia.decidir_punicao(4, 0)        # golpe
        self.assertGreaterEqual(timeout, 3600)
        self.assertTrue(alerta)

    def test_equipe_e_bot_nao_pune(self):
        base = {"guild_id": ia.GUILD_ID, "channel_id": "1", "id": "9",
                "content": "discord.gg/abc123"}
        bot = dict(base, author={"id": "1", "bot": True}, member={})
        self.assertIn("ignorado", ia.processar_mensagem(bot))
        staff = dict(base, author={"id": "2"},
                     member={"roles": ["1586169380738441406"]})
        self.assertNotIn("codigo", ia.processar_mensagem(staff))

    def test_punicao_registra_e_apelo(self):
        ia.IA_MODO = "observar"
        ia._postar_log = lambda texto: None
        msg = {"guild_id": ia.GUILD_ID, "channel_id": "123", "id": "55",
               "content": "entra discord.gg/xyz789 agora",
               "author": {"id": "777", "username": "Teste"},
               "member": {"roles": []}, "mentions": []}
        r = ia.processar_mensagem(msg)
        self.assertTrue(r["codigo"].startswith("IA-"))
        row = ia.registrar_apelo(r["codigo"], "777", "foi engano")
        self.assertEqual(row["id"], r["codigo"])
        with self.assertRaises(ValueError):
            ia.registrar_apelo(r["codigo"], "888", "nao e meu")

    def test_parecer_recrutamento(self):
        forte = ia.avaliar_respostas(
            "smt",
            {"dados": "Nick Teste, 20 anos, level 15, jogo ha 6 meses",
             "experiencia": "Ja liderei equipe de transito, online a noite, "
                            "tenho microfone e horario fixo todo dia",
             "historico": "Nunca punido, conheco as regras da cidade e do "
                          "transito, consigo manter a equipe ativa"},
            {"a": "A SMT fiscaliza o transito, aplica multa justa, cuida "
                  "dos semaforos e organiza as ruas da cidade",
             "b": "Vou recrutar com formulario, treinar cada agente, fazer "
                  "reuniao semanal, escala de horario e meta de atividade"})
        fraco = ia.avaliar_respostas(
            "smt", {"dados": "eu", "proposta": "quero muito, confia"}, {})
        self.assertGreater(forte["nota"], fraco["nota"])
        self.assertGreaterEqual(forte["nota"], 50)
        self.assertLess(fraco["nota"], 50)


if __name__ == "__main__":
    unittest.main()


class TestPerguntas(unittest.TestCase):
    def test_direciona_canal_certo(self):
        topico, canal, resp = ia.responder_pergunta(
            "como faco para ser lider de uma organizacao?")
        self.assertEqual(canal, ia.CANAIS["formularios"])
        self.assertIn("90%", resp)
        topico, canal, resp = ia.responder_pergunta(
            "quanto custa vip e como compro no pix?")
        self.assertEqual(canal, ia.CANAIS["loja"])
        topico, canal, resp = ia.responder_pergunta(
            "onde baixo o apk do jogo?")
        self.assertEqual(canal, ia.CANAIS["baixar"])

    def test_conversa_normal_nao_responde(self):
        self.assertIsNone(ia.responder_pergunta("boa noite familia"))
        self.assertIsNone(ia.responder_pergunta("vou entrar na cidade agora"))


class TestComandoIA(unittest.TestCase):
    def _msg(self, content, autor=None):
        return {"guild_id": ia.GUILD_ID,
                "channel_id": "1587183911266426910", "id": "99",
                "content": content,
                "author": autor or {"id": ia.OWNER_ID, "username": "Paulo"},
                "member": {"roles": []}, "mentions": []}

    def test_lari_responde_pelo_nome(self):
        r = ia.processar_mensagem(self._msg("/lari"))
        self.assertEqual(r["comando"], "lari")

    def test_sensivel_vira_proposta_e_aprova(self):
        r = ia.processar_mensagem(self._msg("/guardia atualiza a cidade"))
        self.assertTrue(r["proposta"].startswith("APR-"))
        r2 = ia.processar_mensagem(
            self._msg(f"/aprovar {r['proposta']}"))
        self.assertTrue(r2["encontrada"])

    def test_outra_pessoa_nao_manda(self):
        r = ia.processar_mensagem(
            self._msg("/lari desliga tudo", {"id": "123", "username": "X"}))
        self.assertIn("comando_recusado", r)
