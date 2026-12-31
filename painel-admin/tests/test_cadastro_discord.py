import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
_tmp = tempfile.mkdtemp()
os.environ["CONTAS_JOGADOR_DB_PATH"] = str(Path(_tmp) / "contas.db")
os.environ["CADASTRO_DISCORD_DB"] = str(Path(_tmp) / "cadastro.db")

import cadastro_discord as cd  # noqa: E402
import contas_jogador as cj  # noqa: E402


class CadastroDiscordTest(unittest.TestCase):
    def setUp(self):
        self.dms = []
        cd._dm_codigo = lambda uid, pedido, codigo: self.dms.append(
            (uid, pedido, codigo))
        cd._avisar_staff = lambda pedido, com_botoes=False: None

    def test_player_codigo_dm_e_vinculo_site(self):
        pedido = cd.criar_pedido(
            "player", {"id": "111", "username": "paulo_dc"}, "1585410202503741553",
            "Dg_Teste", "teste@exemplo.com", "brasilia")
        self.assertEqual(pedido["status"], "codigo_enviado")
        self.assertEqual(len(self.dms), 1)
        codigo = self.dms[0][2]
        # codigo nao fica cru no banco
        with cd._con() as con:
            row = con.execute("SELECT codigo_hash FROM cadastro_discord_pedidos "
                              "WHERE id=?", (pedido["id"],)).fetchone()
        self.assertNotIn(codigo.replace("-", ""), row["codigo_hash"])
        conta = cj.registrar("Dg_Teste", "teste@exemplo.com", "123456",
                             "brasilia")
        conta_id = conta["perfil"]["conta"]["id"]
        vinculo = cd.vincular_codigo(conta_id, codigo, "Dg_Teste",
                                     "teste@exemplo.com")
        self.assertTrue(vinculo["vinculado"])
        self.assertTrue(cd.status_conta(conta_id)["vinculado"])
        with self.assertRaises(cj.ErroConta):  # uso unico
            cd.conferir_codigo(codigo)

    def test_admin_so_apos_aprovacao_staff(self):
        pedido = cd.criar_pedido(
            "admin", {"id": "222", "username": "candidato"}, "1585410202503741553",
            "Admin_Teste", "admin@exemplo.com", "rj", "moderador", "Teste")
        self.assertEqual(pedido["status"], "aguardando_aprovacao")
        self.assertEqual(self.dms, [])
        # nao-staff nao aprova
        resp = cd.tratar_interacao({
            "type": 3, "member": {"user": {"id": "999"}, "roles": []},
            "data": {"custom_id": f"bbr_cadastro_aprovar:{pedido['id']}"}})
        self.assertIn("administração alta", resp["data"]["content"])
        self.assertEqual(self.dms, [])
        resp = cd.tratar_interacao({
            "type": 3,
            "member": {"user": {"id": "333"},
                       "roles": ["1586169380738441406"]},
            "data": {"custom_id": f"bbr_cadastro_aprovar:{pedido['id']}"}})
        self.assertIn("Aprovado", resp["data"]["content"])
        self.assertEqual(len(self.dms), 1)

    def test_modal_sem_senha_e_papel_parede(self):
        modal = cd.tratar_interacao({
            "type": 3, "data": {"custom_id": "bbr_cadastro_player"}})
        campos = [c["components"][0]["custom_id"]
                  for c in modal["data"]["components"]]
        self.assertEqual(campos, ["nick", "email", "servidor", "regras"])
        self.assertNotIn("senha", campos)
        embed = cd._embed("t", "d")
        self.assertIn("capa-servidor-1.jpg", embed["image"]["url"])

    def test_codigo_nick_divergente_recusa(self):
        cd.criar_pedido("player", {"id": "444", "username": "x"}, "1",
                        "Nick_Certo", "certo@exemplo.com", "brasilia")
        codigo = self.dms[0][2]
        with self.assertRaises(cj.ErroConta):
            cd.conferir_codigo(codigo, "Outro_Nick", "certo@exemplo.com")




class NomeAdminTest(unittest.TestCase):
    def setUp(self):
        self.dms = []
        self.apelidos = []
        cd._dm_codigo = lambda uid, pedido, codigo: self.dms.append(
            (uid, pedido, codigo))
        cd._avisar_staff = lambda pedido, com_botoes=False: None
        cd._aplicar_apelido = lambda g, u, t: self.apelidos.append(t) or True

    def test_admin_nome_aprovacao_botao_e_senha_segura(self):
        modal = cd.tratar_interacao({
            "type": 3, "data": {"custom_id": "bbr_cadastro_admin"}})
        campos = [c["components"][0]["custom_id"]
                  for c in modal["data"]["components"]]
        self.assertEqual(campos, ["nick", "email", "nome_admin",
                                  "cargo", "regras"])
        self.assertNotIn("senha", campos)
        pedido = cd.criar_pedido(
            "admin", {"id": "555", "username": "morena"}, "1585410202503741553",
            "Morena_Teste", "morena@exemplo.com", "brasilia",
            "ADMIN MASTER", "Morena")
        self.assertEqual(pedido["nome_admin"], "Morena")
        resp = cd.tratar_interacao({
            "type": 3, "member": {"user": {"id": "1"},
                                  "roles": ["1586169380738441406"]},
            "data": {"custom_id": f"bbr_cadastro_historico:{pedido['id']}"}})
        self.assertIn("[ADMIN MASTER] Morena", resp["data"]["content"])
        resp = cd.tratar_interacao({
            "type": 3, "member": {"user": {"id": "1"},
                                  "roles": ["1586169380738441406"]},
            "data": {"custom_id": f"bbr_cadastro_aprovar:{pedido['id']}"}})
        self.assertIn("Aprovado", resp["data"]["content"])
        self.assertEqual(self.apelidos, ["[ADMIN MASTER] Morena"])
        self.assertEqual(cd.nome_admin_de("555")["titulo"],
                         "[ADMIN MASTER] Morena")

    def test_nome_reservado_e_comando(self):
        with self.assertRaises(cj.ErroConta):
            cd.validar_nome_admin("Fundador")
        resp = cd.tratar_interacao({
            "type": 2, "guild_id": "1585410202503741553",
            "member": {"user": {"id": "777"},
                       "roles": ["1586021557568929875"]},
            "data": {"name": "nomeadmin", "options": [
                {"name": "acao", "value": "definir"},
                {"name": "nome", "value": "Melzinha"},
                {"name": "cargo", "value": "ADMIN MASTER"}]}})
        self.assertIn("[ADMIN MASTER] Melzinha", resp["data"]["content"])
        self.assertEqual(cd.definicao_comando()["name"], "nomeadmin")

class SetagemAutomaticaTest(unittest.TestCase):
    def setUp(self):
        self.dms = []
        cd._dm_codigo = lambda uid, pedido, codigo: self.dms.append(
            (uid, pedido, codigo))
        cd._avisar_staff = lambda pedido, com_botoes=False: None
        cd._aplicar_apelido = lambda g, u, t: True

    def _concluir(self, pedido, nick, email, senha="senha-teste-6"):
        codigo = self.dms[-1][2]
        conta = cj.registrar(nick, email, senha, "brasilia")
        conta_id = conta["perfil"]["conta"]["id"]
        vinculo = cd.vincular_codigo(conta_id, codigo, nick, email)
        return conta_id, vinculo

    def test_morena_pre_aprovada_seta_automatico_hash(self):
        # Morena: pre-aprovada pelo Paulo (BBR-LOGIN-000001).
        pedido = cd.criar_pedido(
            "admin", {"id": "1583891507486920776",
                      "username": "cristiane03834"},
            "1585410202503741553", "Morena_Bless",
            "morena.setagem@exemplo.com", "brasilia",
            "ADMIN MASTER", "MORENA")
        cd.decidir(pedido["id"], True, "fundador")
        conta_id, vinculo = self._concluir(
            pedido, "Morena_Bless", "morena.setagem@exemplo.com")
        setagem = vinculo["setagem_automatica"]
        self.assertEqual(setagem["protocolo"], "BBR-LOGIN-000001")
        self.assertEqual(setagem["titulo"], "[ADMIN MASTER] MORENA")
        self.assertEqual(setagem["papel_site"], "administrador")
        self.assertEqual(setagem["nivel_jogo"], 5)
        self.assertEqual(setagem["status_jogo"],
                         "aguardando_entrada_jogo")
        # papel aplicado na conta do site
        self.assertEqual(cj.perfil(conta_id)["conta"]["papel"],
                         "administrador")
        # senha guardada SO como hash PBKDF2, nunca texto puro
        with cj._con() as con:
            row = con.execute(
                "SELECT senha_hash FROM contas_jogador WHERE id=?",
                (conta_id,)).fetchone()
        self.assertTrue(row["senha_hash"].startswith("pbkdf2_sha256$"))
        self.assertNotIn("senha-teste-6", row["senha_hash"])
        # fila do jogo registrada com protocolo
        fila = cd.setagem_automatica_de("1583891507486920776")
        self.assertEqual(fila["nivel_jogo"], 5)
        self.assertEqual(fila["nick"], "Morena_Bless")

    def test_moderador_mapeia_e_fundador_nunca_automatico(self):
        self.assertEqual(cd._mapear_cargo("moderador"),
                         ("moderador", 2))
        self.assertEqual(cd._mapear_cargo("ADMIN MASTER"),
                         ("administrador", 5))
        self.assertEqual(cd._mapear_cargo("fundador"), ("", 0))
        with self.assertRaises(cj.ErroConta):
            cj.aplicar_papel_automatico("qualquer", "fundador")


if __name__ == "__main__":
    unittest.main()
