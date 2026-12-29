import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ["SISTEMA_IA_DB"] = str(
    Path(os.environ["PAINEL_STATE_DIR"]) / "sistema-ia.db")
import sistema_ia as sia  # noqa: E402

PAULO = "1571870753819730053"


def interacao(nome, user=PAULO, ordem="", permissions="0", roles=()):
    return {"type": 2, "guild_id": "1585410202503741553",
            "channel_id": "1586919208317620224",
            "member": {"user": {"id": user}, "roles": list(roles),
                       "permissions": permissions},
            "data": {"name": nome, "options": [
                {"name": "ordem", "value": ordem}]}}


class TestSistemaIA(unittest.TestCase):
    def test_lari_responde_paulo_status_apk_servidor(self):
        r = sia.tratar_interacao(
            interacao("lari", ordem="verifica a situacao do apk"))
        texto = r["data"]["content"]
        self.assertIn("Lari — IA maior presente, Paulo", texto)
        self.assertIn("APK: 1.4.4", texto)
        self.assertIn("Brasilia", texto)

    def test_lari_so_paulo_mesmo_com_administrador(self):
        r = sia.tratar_interacao(interacao(
            "lari", user="999", permissions="8",
            roles=[{"name": "Administrador"}]))
        self.assertIn("SÓ OBEDECE AO PAULO", r["data"]["content"])

    def test_equipe_por_nome_de_cargo_e_administrador(self):
        r = sia.tratar_interacao(interacao(
            "moderadora", user="999",
            roles=[{"name": "🛡️ Moderador"}]))
        self.assertIn("IA Moderadora presente", r["data"]["content"])
        r = sia.tratar_interacao(interacao(
            "cartorio", user="999", permissions="8"))
        self.assertIn("IA do Cartório presente", r["data"]["content"])
        r = sia.tratar_interacao(interacao("moderadora", user="999"))
        self.assertIn("SÓ OBEDECE AO PAULO", r["data"]["content"])

    def test_todas_as_ias_pelo_nome_texto(self):
        for nome in ("lari", "guardia", "manutencao", "moderadora",
                     "cadastro", "organizacao", "atendimento", "loja",
                     "cartorio", "news", "streamers", "musica",
                     "bateponto", "cidade", "isac", "muse"):
            r = sia.tratar_texto(f"/{nome}", PAULO)
            self.assertIsNotNone(r, nome)
            self.assertIn("presente, Paulo", r["texto"], nome)

    def test_aprovar_e_recusar(self):
        codigo, texto = sia.apresentar_bug(
            "Nascimento no oceano", "Cidade 2 Brasilia",
            "jogador nasce congelado", "spawn seguro", "baixo")
        self.assertIn(codigo, texto)
        r = sia.tratar_texto(f"/aprovar {codigo}", PAULO)
        self.assertTrue(r["encontrada"])
        self.assertIn("aprovada, Paulo", r["texto"])
        codigo2, _ = sia.apresentar_melhoria(
            "Graficos leves", "APK", "menos peso", "otimizar",
            "baixo")
        r = sia.tratar_texto(f"/recusar {codigo2}", PAULO)
        self.assertTrue(r["encontrada"])
        self.assertIn("recusada", r["texto"])
        # Outra pessoa nao decide.
        codigo3, _ = sia.criar_proposta("lari", "teste")
        r = sia.tratar_texto(f"/aprovar {codigo3}", "999")
        self.assertIn("So o Paulo", r["texto"])

    def test_ordem_sensivel_vira_proposta(self):
        r = sia.tratar_texto("/guardia atualiza a cidade", PAULO)
        self.assertTrue(r["proposta"].startswith("APR-"))
        self.assertIn("Nada foi executado", r["texto"])

    def test_comando_desconhecido_cai_para_bot_antigo(self):
        self.assertIsNone(sia.tratar_interacao(interacao("loja")))
        self.assertIsNone(sia.tratar_interacao(interacao("menu")))
        self.assertIsNone(sia.tratar_texto("/xyzabc", PAULO))
        r = sia.tratar_interacao(interacao("sistema-ia"))
        self.assertIn("SISTEMA DA IA", r["data"]["content"])

    def test_comandos_slash_sem_trava(self):
        comandos = sia.comandos_slash()
        nomes = {c["name"] for c in comandos}
        self.assertTrue({"lari", "guardia", "isac", "aprovar",
                         "recusar", "sistema-ia"} <= nomes)
        for c in comandos:
            self.assertNotIn("default_member_permissions", c)


if __name__ == "__main__":
    unittest.main()
