import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import recrutamento as rec


class RecrutamentoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rec.DB_PATH = Path(self.tmp.name) / "recrutamento.db"
        rec.BOT_TOKEN = ""
        rec.CANAL_STAFF = ""

    def tearDown(self):
        self.tmp.cleanup()

    def criar(self, nick="Dg_Games"):
        return rec.criar_candidatura(
            "BOPE", nick, {"p1": "Quero servir e seguir hierarquia."},
            discord_user_id="123456789", discord_nick="dg",
            avisar_staff=False)

    def test_codigo_sequencial(self):
        a = self.criar("Um")
        b = self.criar("Dois")
        self.assertEqual(a["codigo"], "BBR-REC-000001")
        self.assertEqual(b["codigo"], "BBR-REC-000002")

    def test_policia_militar_pm_e_pmm_distintas(self):
        pm = rec.criar_candidatura(
            "PM", "Soldado_Teste", {"p1": "Quero servir na PM."},
            avisar_staff=False)
        self.assertEqual(pm["organizacao"], "PM")
        self.assertEqual(
            rec.HIERARQUIAS["PM"],
            ["[PM] Soldado", "[PM] Cabo", "[PM] Sargento",
             "[PM] Tenente", "[PM] Capitão", "[PM] Coronel"])
        pmm = rec.criar_candidatura(
            "PMM", "Municipal_Teste", {"p1": "Quero servir na PMM."},
            avisar_staff=False)
        self.assertEqual(pmm["organizacao"], "PMM")

    def test_decisao_registra_quem_quando_e_historico(self):
        c = self.criar()
        d = rec.decidir_candidatura(
            c["codigo"], True, "999", "StaffTeste", "boa ficha",
            avisar_candidato=False)
        self.assertEqual(d["status"], "aprovado")
        self.assertEqual(d["decidido_por_id"], "999")
        self.assertEqual(d["decidido_por_nome"], "StaffTeste")
        self.assertIsInstance(d["decidido_em"], int)
        hist = rec.historico_codigo(c["codigo"])["historico"]
        self.assertEqual([h["evento"] for h in hist], ["criada", "aprovado"])
        with self.assertRaises(rec.ErroRecrutamento):
            rec.decidir_candidatura(
                c["codigo"], False, "888", "OutraStaff",
                avisar_candidato=False)

    def test_sem_dados_pessoais(self):
        for respostas in (
                {"email": "a@b.com"},
                {"p1": "meu email a@b.com"},
                {"p1": "123.456.789-00"},
                {"senha": "123456"}):
            with self.assertRaises(rec.ErroRecrutamento):
                rec.criar_candidatura(
                    "HOSP", "Nick", respostas, avisar_staff=False)

    def test_botoes_discord_e_permissao_staff(self):
        c = self.criar()
        payload = rec.payload_staff(c)
        ids = [b["custom_id"] for b in payload["components"][0]["components"]]
        self.assertIn(f"bbr_recrutamento_aprovar:{c['codigo']}", ids)
        self.assertIn(f"bbr_recrutamento_recusar:{c['codigo']}", ids)

        sem_staff = {"type": 3,
                     "data": {"custom_id":
                              f"bbr_recrutamento_aprovar:{c['codigo']}"},
                     "member": {"user": {"id": "111", "username": "x"},
                                "roles": [], "permissions": "0"}}
        self.assertIn("Só a staff",
                      rec.tratar_interacao(sem_staff)["data"]["content"])

        staff = {"type": 3,
                 "data": {"custom_id":
                          f"bbr_recrutamento_recusar:{c['codigo']}"},
                 "member": {"user": {"id": "222", "username": "staff"},
                            "roles": ["1586021561431892039"],
                            "permissions": "0"}}
        resp = rec.tratar_interacao(staff)
        self.assertIn("Recusada", resp["data"]["content"])
        self.assertEqual(rec.historico_codigo(c["codigo"])
                         ["candidatura"]["decidido_por_nome"], "staff")



if __name__ == "__main__":
    unittest.main()


class Fase2SetagemTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rec.DB_PATH = Path(self.tmp.name) / "recrutamento.db"
        rec.BOT_TOKEN = "teste"
        rec.CANAL_STAFF = "555"
        rec.CANAL_PAULO = "666"
        rec.GUILD_ID = "111"
        rec.GUILDS_SETAGEM = ["111", "222"]
        rec.OWNER_ID = "999"
        self.chamadas = []
        self._rest_original = rec._rest
        contador = {"canal": 700}

        def fake_rest(metodo, caminho, corpo=None):
            self.chamadas.append((metodo, caminho, corpo))
            if caminho.endswith("/channels") and metodo == "POST" \
                    and "/guilds/" in caminho:
                contador["canal"] += 1
                return {"id": str(contador["canal"])}
            if caminho == "/users/@me/channels":
                return {"id": "777"}
            return {}

        rec._rest = fake_rest
        self._trava_original = rec._trava_cidade
        rec._trava_cidade = lambda nick: []
        self._ordem_original = rec._ordem_jogo_setagem
        rec._ordem_jogo_setagem = lambda row, codigo, cargo="": "ok"

    def tearDown(self):
        rec._rest = self._rest_original
        rec._trava_cidade = self._trava_original
        rec._ordem_jogo_setagem = self._ordem_original
        self.tmp.cleanup()

    def criar(self):
        return rec.criar_candidatura(
            "BOPE", "Dg_Games", {"p1": "Quero servir."},
            discord_user_id="123456789", discord_nick="dg",
            avisar_staff=False)

    def test_fase2_call_fechada_avisos_e_resultado_mesmo_codigo(self):
        c = self.criar()
        f = rec.convocar_fase2(
            c["codigo"], "222", "Staff", cargo_nome="Comandante BOPE",
            cargo_role_id="4242", agendado_para="hoje 20h")
        self.assertEqual(f["codigo"], c["codigo"])
        self.assertEqual(f["fase2"]["status"], "aguardando_call")
        self.assertIn("/111/701", f["fase2"]["link_texto"])
        self.assertIn("/111/702", f["fase2"]["link_voz"])
        criacoes = [x for x in self.chamadas if "/guilds/111/channels" in x[1]]
        self.assertEqual([x[2]["type"] for x in criacoes], [0, 2])
        for _, _, corpo in criacoes:
            ow = {o["id"]: o for o in corpo["permission_overwrites"]}
            self.assertEqual(ow["111"]["deny"], "1024")  # @everyone fora
            self.assertIn("123456789", ow)  # candidato dentro
            self.assertIn("4242", ow)  # cargo especifico dentro
        admin = [x for x in self.chamadas if x[1] == "/channels/555/messages"]
        self.assertTrue(admin)
        self.assertIn("Dg_Games", admin[0][2]["content"])
        self.assertIn(c["codigo"], admin[0][2]["content"])
        self.assertIn(f["fase2"]["link_voz"], admin[0][2]["content"])
        self.assertIn("<@&4242>", admin[0][2]["content"])
        # Decisao direta bloqueada durante a call.
        with self.assertRaises(rec.ErroRecrutamento):
            rec.decidir_candidatura(c["codigo"], True, "222", "Staff",
                                    avisar_candidato=False)
        d = rec.decidir_fase2(c["codigo"], True, "333", "Comandante")
        self.assertEqual(d["codigo"], c["codigo"])
        self.assertEqual(d["status"], "aprovado")
        self.assertEqual(d["fase2"]["status"], "aprovado")
        eventos = [h["evento"] for h in
                   rec.historico_codigo(c["codigo"])["historico"]]
        self.assertEqual(eventos, ["criada", "fase2_convocado",
                                   "fase2_aprovado"])
        # Nenhum cargo setado automaticamente na aprovacao.
        self.assertFalse(any(m == "PUT" and "/roles/" in p
                             for m, p, _ in self.chamadas))

    def test_setagem_so_com_aprovacao_paulo_e_registro(self):
        c = self.criar()
        rec.convocar_fase2(c["codigo"], "222", "Staff",
                           cargo_nome="Operador BOPE", cargo_role_id="4242")
        # Antes de aprovar: protecao, nao prepara.
        with self.assertRaises(rec.ErroRecrutamento):
            rec.preparar_setagem_cargo(c["codigo"], "222", "Staff")
        rec.decidir_fase2(c["codigo"], True, "333", "Comandante")
        p = rec.preparar_setagem_cargo(c["codigo"], "222", "Staff")
        self.assertEqual(p["setagem_cargo"]["status"],
                         "aguardando_aprovacao_paulo")
        self.assertIn("/setar-cargo", p["setagem_cargo"]["comando"])
        self.assertIn(c["codigo"], p["setagem_cargo"]["comando"])
        paulo = [x for x in self.chamadas if x[1] == "/channels/666/messages"]
        self.assertTrue(paulo)
        self.assertIn("Nada foi setado ainda", paulo[0][2]["content"])
        # Staff nao aprova; so Paulo.
        with self.assertRaises(rec.ErroRecrutamento):
            rec.aprovar_setagem_cargo(c["codigo"], "222", "Staff")
        self.assertFalse(any(m == "PUT" for m, _, _ in self.chamadas))
        a = rec.aprovar_setagem_cargo(c["codigo"], "999", "Paulo")
        self.assertEqual(a["setagem_cargo"]["status"], "executado")
        self.assertEqual(a["setagem_cargo"]["aprovado_por_id"], "999")
        self.assertIsInstance(a["setagem_cargo"]["executado_em"], int)
        self.assertTrue(any(
            m == "PUT" and pth == "/guilds/111/members/123456789/roles/4242"
            for m, pth, _ in self.chamadas))
        eventos = [h["evento"] for h in
                   rec.historico_codigo(c["codigo"])["historico"]]
        self.assertIn("setagem_preparada", eventos)
        self.assertIn("setagem_aprovada_paulo", eventos)
        self.assertIn("setagem_executada", eventos)

    def test_protecao_recusado_e_recusa_setagem(self):
        c = self.criar()
        rec.decidir_candidatura(c["codigo"], False, "222", "Staff",
                                avisar_candidato=False)
        with self.assertRaises(rec.ErroRecrutamento):
            rec.preparar_setagem_cargo(
                c["codigo"], "222", "Staff", cargo_role_id="4242")
        c2 = rec.criar_candidatura(
            "PCDF", "Outro", {"p1": "ok"}, discord_user_id="987",
            avisar_staff=False)
        rec.decidir_candidatura(c2["codigo"], True, "222", "Staff",
                                avisar_candidato=False)
        rec.preparar_setagem_cargo(c2["codigo"], "222", "Staff",
                                   cargo_nome="Agente PCDF",
                                   cargo_role_id="5151")
        r = rec.recusar_setagem_cargo(c2["codigo"], "999", "Paulo", "conferir")
        self.assertEqual(r["setagem_cargo"]["status"], "recusado")
        with self.assertRaises(rec.ErroRecrutamento):
            rec.aprovar_setagem_cargo(c2["codigo"], "999", "Paulo")
        self.assertFalse(any(m == "PUT" for m, _, _ in self.chamadas))


    def test_mapa_cidade_cobre_25_orgs_rota_empresas(self):
        self.assertEqual(len(rec.ORG_ID_CIDADE), 25)
        self.assertEqual(rec.ORG_ID_CIDADE["ROTA"], 65)
        self.assertEqual(rec.ORG_ID_CIDADE["UBER"], 60)
        self.assertEqual(rec.ORG_ID_CIDADE["99FOOD"], 64)
        self.assertEqual(set(rec.ORG_ID_CIDADE), set(rec.ORGANIZACOES))

    def test_trava_exige_logou_e_chave_recusada_distinta(self):
        import urllib.error
        rec._trava_cidade = self._trava_original
        rec._optik_arquivo = lambda m, f, c=None: (
            "Senha=x\nLevel=1\nDinheiro=0\n")
        pend = rec._trava_cidade("Teste_Um")
        self.assertTrue(any("logou" in x for x in pend))
        def recusada(m, f, c=None):
            raise urllib.error.HTTPError("u", 403, "forbidden", {}, None)
        rec._optik_arquivo = recusada
        with self.assertRaises(rec.ErroRecrutamento) as ctx:
            rec._trava_cidade("Teste_Um")
        self.assertIn("OPTIKLINK_API_KEY", str(ctx.exception))

    def test_cargo_discord_cai_para_organizacoes(self):
        import urllib.error
        tentativas = []
        def fake(metodo, caminho, corpo=None):
            tentativas.append(caminho)
            if "/guilds/111/" in caminho:
                raise urllib.error.HTTPError("u", 404, "nf", {}, None)
            return {}
        rec._rest = fake
        guild = rec._executar_setagem_discord(
            {"discord_user_id": "123", "cargo_role_id": "4242"})
        self.assertEqual(guild, "222")
        self.assertEqual(len(tentativas), 2)


class BotaoCodigoSumidoTest(unittest.TestCase):
    """Redeploy zerou o banco: botao antigo nao pode dar nao encontrado."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rec.DB_PATH = Path(self.tmp.name) / "recrutamento.db"
        rec.BOT_TOKEN = ""
        rec.CANAL_STAFF = ""

    def tearDown(self):
        self.tmp.cleanup()

    def test_botao_reconstroi_do_embed_e_decide(self):
        interacao = {
            "type": 3,
            "data": {"custom_id": "bbr_recrutamento_aprovar:BBR-REC-7"},
            "member": {"user": {"id": "222", "username": "staff"},
                       "roles": ["1586021561431892039"],
                       "permissions": "0"},
            "message": {"embeds": [{
                "description": "Código `BBR-REC-000007` • <@123456789>",
                "fields": [
                    {"name": "Nick", "value": "Dg_Games"},
                    {"name": "Organização", "value": "BOPE"},
                    {"name": "Status", "value": "pendente"}]}]}}
        resp = rec.tratar_interacao(interacao)
        self.assertIn("Aprovada", resp["data"]["content"])
        self.assertIn("BBR-REC-000007", resp["data"]["content"])
        hist = rec.historico_codigo("BBR-REC-000007")
        self.assertEqual(hist["candidatura"]["nick"], "Dg_Games")
        self.assertEqual([h["evento"] for h in hist["historico"]],
                         ["recuperada_botao", "aprovado"])
        # Contador nao repete o codigo recuperado.
        nova = rec.criar_candidatura(
            "PCDF", "Outro", {"p1": "Quero servir."}, avisar_staff=False)
        self.assertEqual(nova["codigo"], "BBR-REC-000008")


class ProvaExigenteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rec.DB_PATH = Path(self.tmp.name) / "recrutamento.db"
        rec.BOT_TOKEN = ""
        rec.CANAL_STAFF = ""

    def tearDown(self):
        self.tmp.cleanup()

    def criar30(self, nick="Candidato_Teste", org="BOPE"):
        respostas = {f"p{i} lider-exigente-30 pergunta {i}":
                     "Resposta completa com minhas palavras e exemplo."
                     for i in range(1, 31)}
        return rec.criar_candidatura(
            org, nick, respostas, discord_user_id="123456789",
            discord_nick="candidato", avisar_staff=False)

    def test_exige_30_e_bloqueia_aprovacao_sem_correcao(self):
        with self.assertRaises(rec.ErroRecrutamento):
            rec.criar_candidatura(
                "BOPE", "Curto", {"p1 lider-exigente-30": "oi"},
                avisar_staff=False)
        c = self.criar30()
        with self.assertRaises(rec.ErroRecrutamento):
            rec.decidir_candidatura(c["codigo"], True, "222", "Staff",
                                    avisar_candidato=False)
        with self.assertRaises(rec.ErroRecrutamento):
            rec.convocar_fase2(c["codigo"], "222", "Staff",
                               criar_canais=False, avisar=False)

    def test_nota_bloco_critica_e_fase2(self):
        c = self.criar30()
        r = rec.avaliar_prova(c["codigo"], 90, 88, 92, critica_ok=True,
                              ator_id="222", ator_nome="Staff")
        self.assertTrue(r["avaliacao_prova"]["aprovado"])
        self.assertGreaterEqual(r["avaliacao_prova"]["nota_total"], 85)
        f = rec.convocar_fase2(c["codigo"], "222", "Staff",
                               criar_canais=False, avisar=False)
        self.assertEqual(f["fase2"]["status"], "aguardando_call")

    def test_reprovacao_cooldown_mesmo_trocando_org(self):
        c = self.criar30()
        r = rec.avaliar_prova(c["codigo"], 100, 100, 79, critica_ok=True,
                              ator_id="222", ator_nome="Staff")
        self.assertFalse(r["avaliacao_prova"]["aprovado"])
        self.assertIsNotNone(r["avaliacao_prova"]["cooldown_ate"])
        with self.assertRaises(rec.ErroRecrutamento):
            self.criar30(org="HOSP")

    def test_critica_e_fraude_reprovam(self):
        c = self.criar30(nick="Critica_Teste")
        r = rec.avaliar_prova(c["codigo"], 100, 100, 100,
                              critica_ok=False, ator_nome="Staff")
        self.assertFalse(r["avaliacao_prova"]["aprovado"])
