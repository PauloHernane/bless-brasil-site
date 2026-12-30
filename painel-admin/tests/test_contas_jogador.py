import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["CONTAS_DISCORD_LOG"] = "0"

import contas_jogador as contas  # noqa: E402


class TestContasJogador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_antigo = contas.DB_PATH
        contas.DB_PATH = Path(self.tmp.name) / "contas.db"
        os.environ["DIAMANTES_DB_PATH"] = str(Path(self.tmp.name) / "dia.db")
        os.environ["CARTORIO_DB"] = str(Path(self.tmp.name) / "cartorio.db")
        os.environ["DISCORD_PAINEL_DB"] = str(Path(self.tmp.name) / "discord.db")

    def tearDown(self):
        contas.DB_PATH = self.db_antigo
        self.tmp.cleanup()

    def cadastrar(self):
        return contas.registrar(
            "Dg_Games", "paulo@example.com", "senha-bem-segura",
            "brasilia", "10.0.0.1")

    def test_cadastro_login_e_senha_so_hash(self):
        criado = self.cadastrar()
        self.assertEqual(criado["perfil"]["conta"]["nick"], "Dg_Games")
        self.assertEqual(len(criado["codigos_recuperacao"]), 6)
        with sqlite3.connect(contas.DB_PATH) as con:
            senha_hash = con.execute(
                "SELECT senha_hash FROM contas_jogador").fetchone()[0]
            tokens = [r[0] for r in con.execute(
                "SELECT token_hash FROM conta_sessoes")]
        self.assertTrue(senha_hash.startswith("pbkdf2_sha256$310000$"))
        self.assertNotIn("senha-bem-segura", senha_hash)
        self.assertNotIn(criado["_sessao_token"], tokens)

        login = contas.login("paulo@example.com", "senha-bem-segura",
                             "10.0.0.1")
        sessao = contas.sessao_web(login["_sessao_token"])
        self.assertTrue(sessao["logado"])
        with self.assertRaises(contas.ErroConta):
            contas.login("Dg_Games", "senha-errada-123", "10.0.0.2")

    def test_senha_minimo_6_cadastro_troca_e_recuperacao(self):
        with self.assertRaises(contas.ErroConta) as erro:
            contas.registrar(
                "Curta", "curta@example.com", "12345",
                "brasilia", "10.0.1.1")
        self.assertIn("6 a 128", erro.exception.mensagem)

        criado = contas.registrar(
            "Seis", "seis@example.com", "123456",
            "brasilia", "10.0.1.2")
        conta_id = criado["perfil"]["conta"]["id"]
        contas.login("Seis", "123456", "10.0.1.2")

        with self.assertRaises(contas.ErroConta):
            contas.trocar_senha(conta_id, "123456", "12345")
        contas.trocar_senha(conta_id, "123456", "654321")
        contas.login("seis@example.com", "654321", "10.0.1.3")

        codigo = criado["codigos_recuperacao"][0]
        with self.assertRaises(contas.ErroConta):
            contas.recuperar_com_codigo(
                "seis@example.com", codigo, "12345", "10.0.1.4")
        contas.recuperar_com_codigo(
            "seis@example.com", codigo, "abcdef", "10.0.1.4")
        contas.login("Seis", "abcdef", "10.0.1.4")


    def test_sessao_web_30_dias_deslizante_e_recuperacao_fundador(self):
        criado = self.cadastrar()
        token = criado["_sessao_token"]
        self.assertGreater(
            criado["sessao_expira_em"] - contas._agora(),
            29 * 24 * 3600)
        # Simula sessao antiga de 12h quase vencendo: autenticar renova.
        with sqlite3.connect(contas.DB_PATH) as con:
            con.execute(
                "UPDATE conta_sessoes SET expira_em=? WHERE tipo='web'",
                (contas._agora() + 3600,))
            con.commit()
        sessao = contas.sessao_web(token)
        self.assertGreater(
            sessao["sessao_expira_em"] - contas._agora(),
            29 * 24 * 3600)

        capturado = {}
        original = contas._postar_codigo_recuperacao_privado
        contas._postar_codigo_recuperacao_privado = (
            lambda codigo: capturado.update(codigo=codigo) or True)
        try:
            resposta = contas.solicitar_recuperacao(
                "Dg_Games", "10.0.0.9")
        finally:
            contas._postar_codigo_recuperacao_privado = original
        self.assertTrue(resposta["ok"])
        self.assertIn("codigo", capturado)
        contas.recuperar_com_codigo(
            "paulo@example.com", capturado["codigo"],
            "senha-recuperada-6", "10.0.0.10")
        contas.login("Dg_Games", "senha-recuperada-6", "10.0.0.11")
        with self.assertRaises(contas.ErroConta):
            contas.sessao_web(token)

    def test_pareamento_apk_uso_unico_e_renovacao(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        contas.adicionar_servidor(conta_id, "rj", "Dg_Games_RJ")
        codigo = contas.gerar_codigo_apk(conta_id, "rj")
        pareado = contas.parear_apk(
            codigo["codigo"], "POCO C71", "10.0.0.3")
        self.assertEqual(pareado["perfil"]["servidor"], "rj")
        self.assertEqual(pareado["perfil"]["nick"], "Dg_Games_RJ")
        with self.assertRaises(contas.ErroConta):
            contas.parear_apk(codigo["codigo"], "outro", "10.0.0.4")

        renovado = contas.renovar_apk(pareado["token"])
        self.assertNotEqual(renovado["token"], pareado["token"])
        with self.assertRaises(contas.ErroConta):
            contas.sessao_apk(pareado["token"])
        self.assertEqual(
            contas.sessao_apk(renovado["token"])["perfil"]["servidor"],
            "rj")
        contas.desconectar_apk(renovado["token"])
        with self.assertRaises(contas.ErroConta):
            contas.sessao_apk(renovado["token"])

    def test_perfil_agrega_diamantes_processos_tickets(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        import diamantes
        diamantes.DB_PATH = Path(os.environ["DIAMANTES_DB_PATH"])
        diamantes.creditar("Dg_Games", 25, "brasilia", "teste")

        with sqlite3.connect(os.environ["CARTORIO_DB"]) as con:
            con.execute(
                "CREATE TABLE processos_prova(numero TEXT, acusado TEXT, "
                "status TEXT, veredito TEXT, crime TEXT, pena_min INTEGER, "
                "multa INTEGER, apelo_status TEXT, criado_em INTEGER, "
                "decidido_em INTEGER)")
            con.execute(
                "INSERT INTO processos_prova VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("BBR-PROC-2026-ABC123", "Dg_Games", "AGUARDANDO_STAFF",
                 "", "teste", 0, 0, "", 123, None))
        with sqlite3.connect(os.environ["DISCORD_PAINEL_DB"]) as con:
            con.execute(
                "CREATE TABLE tickets_players(id TEXT, tipo TEXT, nick TEXT, "
                "prioridade TEXT, status TEXT, protocolo INTEGER, "
                "origem TEXT, criado_em INTEGER, atualizado_em INTEGER)")
            con.execute(
                "INSERT INTO tickets_players VALUES(?,?,?,?,?,?,?,?,?)",
                ("TKT-TESTE123", "suporte", "Dg_Games", "MEDIA", "ABERTO",
                 7, "discord", 124, 124))

        perfil = contas.perfil(conta_id)["perfis"][0]
        self.assertEqual(perfil["diamantes"]["saldo"], 25)
        self.assertEqual(perfil["processos"][0]["numero"],
                         "BBR-PROC-2026-ABC123")
        self.assertEqual(perfil["tickets"][0]["protocolo_texto"],
                         "PROTOCOLO Nº 0007")
        self.assertNotIn("paulo@example.com", str(contas.perfil(conta_id)))

    def test_recuperacao_codigo_e_staff_revoga_sessoes(self):
        criado = self.cadastrar()
        codigo = criado["codigos_recuperacao"][0]
        contas.recuperar_com_codigo(
            "paulo@example.com", codigo, "nova-senha-segura", "10.0.0.5")
        with self.assertRaises(contas.ErroConta):
            contas.sessao_web(criado["_sessao_token"])
        contas.login("Dg_Games", "nova-senha-segura", "10.0.0.5")
        with self.assertRaises(contas.ErroConta):
            contas.recuperar_com_codigo(
                "paulo@example.com", codigo, "outra-senha-segura",
                "10.0.0.6")

        reset = contas.staff_gerar_codigo_reset("Dg_Games")
        contas.recuperar_com_codigo(
            "paulo@example.com", reset["codigo_reset"],
            "senha-final-segura", "10.0.0.7")
        contas.login("paulo@example.com", "senha-final-segura", "10.0.0.7")

    def cadastrar_outro(self, nick="Outro_Jogador",
                        email="outro@example.com", servidor="brasilia",
                        ip="10.0.1.10"):
        return contas.registrar(nick, email, "senha-bem-segura",
                                servidor, ip)

    def test_conexao_direta_apk_entrega_token_uma_vez(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        inicio = contas.conexao_apk_iniciar("brasilia", "POCO C71",
                                            "10.0.2.1")
        self.assertTrue(inicio["ok"])
        self.assertGreaterEqual(len(inicio["device_code"]), 32)
        self.assertRegex(inicio["codigo_usuario"], r"^[A-Z0-9]{4}-[A-Z0-9]{4}$")
        self.assertEqual(
            inicio["url_conexao"],
            "https://paulohernane.github.io/bless-brasil-site/"
            "conta.html#conectar=" + inicio["codigo_usuario"])
        self.assertEqual(inicio["intervalo_seg"], 3)
        # Segredos nunca em texto puro no banco.
        with sqlite3.connect(contas.DB_PATH) as con:
            linhas = con.execute(
                "SELECT device_code_hash,codigo_usuario_hash "
                "FROM conta_conexoes_apk").fetchall()
        self.assertNotIn(inicio["device_code"], str(linhas))
        self.assertNotIn(inicio["codigo_usuario"].replace("-", ""),
                         str(linhas))

        self.assertEqual(
            contas.conexao_apk_status(inicio["device_code"], "10.0.2.1")
            ["status"], "aguardando")
        consulta = contas.conexao_apk_consultar(
            conta_id, inicio["codigo_usuario"])
        self.assertEqual(consulta["nick"], "Dg_Games")
        self.assertEqual(consulta["servidor_nome"], "Brasília")
        aprovado = contas.conexao_apk_aprovar(
            conta_id, inicio["codigo_usuario"])
        self.assertEqual(aprovado["status"], "aprovado")

        entregue = contas.conexao_apk_status(inicio["device_code"],
                                             "10.0.2.1")
        self.assertEqual(entregue["status"], "aprovado")
        self.assertEqual(entregue["perfil"]["nick"], "Dg_Games")
        self.assertEqual(entregue["perfil"]["servidor"], "brasilia")
        self.assertEqual(entregue["conta"]["conta"]["id"], conta_id)
        self.assertEqual(
            contas.sessao_apk(entregue["token"])["perfil"]["nick"],
            "Dg_Games")
        # Segunda consulta: sem token de novo.
        segunda = contas.conexao_apk_status(inicio["device_code"],
                                            "10.0.2.1")
        self.assertEqual(segunda["status"], "entregue")
        self.assertNotIn("token", segunda)
        with sqlite3.connect(contas.DB_PATH) as con:
            tokens = [r[0] for r in con.execute(
                "SELECT token_hash FROM conta_sessoes")]
        self.assertNotIn(entregue["token"], tokens)

    def test_conexao_direta_negar_expirar_e_sem_nick(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]

        negada = contas.conexao_apk_iniciar("brasilia", "APK", "10.0.2.2")
        contas.conexao_apk_negar(conta_id, negada["codigo_usuario"])
        resultado = contas.conexao_apk_status(negada["device_code"],
                                              "10.0.2.2")
        self.assertEqual(resultado["status"], "negado")
        self.assertNotIn("token", resultado)
        with self.assertRaises(contas.ErroConta):
            contas.conexao_apk_aprovar(conta_id, negada["codigo_usuario"])

        # Sem nick no servidor pedido: erro claro na aprovacao.
        sem_nick = contas.conexao_apk_iniciar("rj", "APK", "10.0.2.3")
        consulta = contas.conexao_apk_consultar(
            conta_id, sem_nick["codigo_usuario"])
        self.assertIsNone(consulta["nick"])
        with self.assertRaises(contas.ErroConta) as erro:
            contas.conexao_apk_aprovar(conta_id, sem_nick["codigo_usuario"])
        self.assertIn("RJ", erro.exception.mensagem)
        contas.conexao_apk_negar(conta_id, sem_nick["codigo_usuario"])

        # Expirada: status expirado e aprovar falha.
        expirada = contas.conexao_apk_iniciar("brasilia", "APK", "10.0.2.4")
        with sqlite3.connect(contas.DB_PATH) as con:
            con.execute("UPDATE conta_conexoes_apk SET expira_em=1")
            con.commit()
        self.assertEqual(
            contas.conexao_apk_status(expirada["device_code"], "10.0.2.4")
            ["status"], "expirado")
        with self.assertRaises(contas.ErroConta):
            contas.conexao_apk_aprovar(conta_id,
                                       expirada["codigo_usuario"])
        # device_code desconhecido nao vaza nada.
        self.assertEqual(
            contas.conexao_apk_status("desconhecido", "10.0.2.5")["status"],
            "expirado")

    def test_site_login_automatico_uso_unico(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        codigo = contas.gerar_codigo_apk(conta_id, "brasilia")
        pareado = contas.parear_apk(codigo["codigo"], "POCO C71",
                                    "10.0.3.1")
        gerado = contas.apk_gerar_site_login(pareado["token"])
        self.assertTrue(gerado["url_login"].startswith(
            "https://paulohernane.github.io/bless-brasil-site/"
            "conta.html#entrar="))
        token = gerado["url_login"].split("#entrar=", 1)[1]
        with sqlite3.connect(contas.DB_PATH) as con:
            hashes = [r[0] for r in con.execute(
                "SELECT token_hash FROM conta_tokens_site")]
        self.assertNotIn(token, hashes)

        entrou = contas.entrar_com_token_site(token, "10.0.3.2")
        self.assertTrue(entrou["ok"])
        self.assertEqual(entrou["perfil"]["conta"]["nick"], "Dg_Games")
        self.assertTrue(
            contas.sessao_web(entrou["_sessao_token"])["logado"])
        # Uso unico e token invalido: erro claro, login normal segue.
        with self.assertRaises(contas.ErroConta):
            contas.entrar_com_token_site(token, "10.0.3.3")
        with self.assertRaises(contas.ErroConta):
            contas.entrar_com_token_site("token-invalido", "10.0.3.4")
        contas.login("Dg_Games", "senha-bem-segura", "10.0.3.5")
        # Sessao web nao gera site-login (so token do APK).
        with self.assertRaises(contas.ErroConta):
            contas.apk_gerar_site_login(criado["_sessao_token"])

    def test_forum_permissoes_e_categorias(self):
        criado = self.cadastrar()
        autor_id = criado["perfil"]["conta"]["id"]
        outro = self.cadastrar_outro()
        outro_id = outro["perfil"]["conta"]["id"]

        # Categorias seed e visitante le o publico.
        categorias = contas.forum_categorias()["categorias"]
        self.assertEqual(
            [c["slug"] for c in categorias],
            ["apresentacao", "recrutamento", "sugestoes", "duvidas",
             "novidades", "denuncias"])
        self.assertFalse(categorias[0]["pode_criar"])

        topico = contas.forum_criar_topico(
            autor_id, "apresentacao", "Ola, sou o Dg_Games",
            "Cheguei na cidade!", "10.0.4.1")["topico"]
        self.assertEqual(topico["autor"]["papel"], "jogador")
        lido = contas.forum_topico(topico["id"])  # visitante
        self.assertEqual(lido["topico"]["titulo"], "Ola, sou o Dg_Games")
        self.assertFalse(lido["topico"]["pode_responder"])
        self.assertEqual(
            len(contas.forum_topicos("apresentacao")["topicos"]), 1)

        # Outro jogador responde, mas nao edita/apaga o topico alheio.
        resposta = contas.forum_criar_resposta(
            outro_id, topico["id"], "Bem-vindo!", "10.0.4.2")["resposta"]
        with self.assertRaises(contas.ErroConta):
            contas.forum_editar(outro_id, "topico", topico["id"],
                                "Titulo roubado", "texto")
        with self.assertRaises(contas.ErroConta):
            contas.forum_apagar(outro_id, "topico", topico["id"])
        # Autor edita o proprio; autor da resposta apaga a propria.
        contas.forum_editar(autor_id, "topico", topico["id"],
                            "Ola, sou o Dg_Games!", "Cheguei, Brasilia!")
        contas.forum_apagar(outro_id, "resposta", resposta["id"])
        self.assertEqual(
            contas.forum_topico(topico["id"])["respostas"], [])

        # Limites de titulo/texto.
        with self.assertRaises(contas.ErroConta):
            contas.forum_criar_topico(autor_id, "duvidas", "oi",
                                      "texto ok", "10.0.4.3")
        with self.assertRaises(contas.ErroConta):
            contas.forum_criar_topico(autor_id, "duvidas",
                                      "Titulo valido aqui", "",
                                      "10.0.4.3")

        # Novidades: jogador nao cria; moderador cria.
        with self.assertRaises(contas.ErroConta):
            contas.forum_criar_topico(autor_id, "novidades",
                                      "Novidade falsa", "texto",
                                      "10.0.4.4")
        contas.staff_trocar_papel("Outro_Jogador", "moderador")
        novidade = contas.forum_criar_topico(
            outro_id, "novidades", "Cidade abre em breve",
            "Aviso oficial.", "10.0.4.5")["topico"]
        self.assertEqual(novidade["autor"]["papel"], "moderador")

        # Moderador fixa/tranca; trancado nao aceita resposta de jogador,
        # mas moderador responde. Jogador nao modera.
        with self.assertRaises(contas.ErroConta):
            contas.forum_moderar(autor_id, topico["id"], "fixar")
        contas.forum_moderar(outro_id, topico["id"], "fixar")
        contas.forum_moderar(outro_id, topico["id"], "trancar")
        with self.assertRaises(contas.ErroConta):
            contas.forum_criar_resposta(autor_id, topico["id"],
                                        "posso?", "10.0.4.6")
        contas.forum_criar_resposta(outro_id, topico["id"],
                                    "Trancado pela moderacao.",
                                    "10.0.4.7")
        # Moderador apaga qualquer publicacao (soft delete).
        contas.forum_apagar(outro_id, "topico", topico["id"])
        with self.assertRaises(contas.ErroConta):
            contas.forum_topico(topico["id"])

    def test_forum_denuncias_privadas(self):
        criado = self.cadastrar()
        autor_id = criado["perfil"]["conta"]["id"]
        outro = self.cadastrar_outro()
        outro_id = outro["perfil"]["conta"]["id"]
        denuncia = contas.forum_criar_topico(
            autor_id, "denuncias", "Denuncia de abuso no spawn",
            "Detalhes privados aqui.", "10.0.5.1")["topico"]

        # Visitante e outro jogador nao veem.
        with self.assertRaises(contas.ErroConta):
            contas.forum_topicos("denuncias")
        self.assertEqual(
            contas.forum_topicos("denuncias", outro_id)["topicos"], [])
        with self.assertRaises(contas.ErroConta):
            contas.forum_topico(denuncia["id"], outro_id)
        with self.assertRaises(contas.ErroConta):
            contas.forum_topico(denuncia["id"])
        # Autor ve a propria; moderador ve todas e responde.
        self.assertEqual(
            len(contas.forum_topicos("denuncias", autor_id)["topicos"]), 1)
        contas.staff_trocar_papel("Outro_Jogador", "administrador")
        self.assertEqual(
            len(contas.forum_topicos("denuncias", outro_id)["topicos"]), 1)
        contas.forum_criar_resposta(outro_id, denuncia["id"],
                                    "Recebido, estamos analisando.",
                                    "10.0.5.2")
        # Contagem publica nao vaza denuncia.
        cats = {c["slug"]: c for c in
                contas.forum_categorias()["categorias"]}
        self.assertEqual(cats["denuncias"]["topicos"], 0)

    def test_forum_perfil_publico_e_edicao(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        self.assertEqual(criado["perfil"]["conta"]["papel"], "jogador")
        self.assertIn("criar_topico",
                      criado["perfil"]["forum"]["permissoes"])

        atualizado = contas.atualizar_perfil_forum(
            conta_id, bio="Motorista de aplicativo em Brasilia.",
            assinatura="Grau e vida", organizacao="Taxistas BSB",
            discord="dg_games", cor="#F5C542")
        forum = atualizado["perfil"]["forum"]
        self.assertEqual(forum["cor_avatar"], "#f5c542")
        self.assertEqual(forum["discord"], "dg_games")

        contas.forum_criar_topico(conta_id, "sugestoes",
                                  "Mais empregos na cidade",
                                  "Sugestao detalhada.", "10.0.6.1")
        publico = contas.forum_perfil_publico("dg_games")["perfil"]
        self.assertEqual(publico["nick"], "Dg_Games")
        self.assertEqual(publico["papel"], "jogador")
        self.assertEqual(publico["servidor"], "brasilia")
        self.assertEqual(publico["bio"],
                         "Motorista de aplicativo em Brasilia.")
        self.assertEqual(publico["topicos"], 1)
        self.assertNotIn("paulo@example.com", str(publico))
        self.assertNotIn("email", str(publico))

        with self.assertRaises(contas.ErroConta):
            contas.atualizar_perfil_forum(conta_id, cor="vermelho")
        with self.assertRaises(contas.ErroConta):
            contas.atualizar_perfil_forum(conta_id, bio="x" * 501)
        with self.assertRaises(contas.ErroConta):
            contas.staff_trocar_papel("Dg_Games", "rei")
        contas.staff_trocar_papel("Dg_Games", "fundador")
        perfil = contas.perfil(conta_id)
        self.assertEqual(perfil["conta"]["papel"], "fundador")
        self.assertIn("moderar", perfil["forum"]["permissoes"])
        self.assertEqual(perfil["forum"]["topicos"], 1)

    def test_aparelho_novo_precisa_liberar_no_site(self):
        criado = self.cadastrar()
        conta_id = criado["perfil"]["conta"]["id"]
        # 1o aparelho: confiavel direto
        ini = contas.conexao_apk_iniciar(
            "brasilia", "POCO C71", "10.0.0.1", "aparelho-um-1234567890")
        contas.conexao_apk_aprovar(conta_id, ini["codigo_usuario"])
        st = contas.conexao_apk_status(ini["device_code"], "10.0.0.1")
        self.assertIn("token", st)
        # trocou de celular: pendente, sem token
        ini2 = contas.conexao_apk_iniciar(
            "brasilia", "Celular Novo", "10.0.0.1",
            "aparelho-dois-1234567890")
        ap = contas.conexao_apk_aprovar(conta_id, ini2["codigo_usuario"])
        self.assertEqual(ap["status"], "aguardando_aparelho")
        st2 = contas.conexao_apk_status(ini2["device_code"], "10.0.0.1")
        self.assertEqual(st2["status"], "aguardando_aparelho")
        self.assertNotIn("token", st2)
        lista = contas.dispositivos_listar(conta_id)
        self.assertEqual(lista["pendentes"], 1)
        pendente = [a for a in lista["aparelhos"]
                    if a["status"] == "pendente"][0]
        # libera logado no site -> polling entrega token
        contas.dispositivo_liberar(conta_id, pendente["id"])
        st3 = contas.conexao_apk_status(ini2["device_code"], "10.0.0.1")
        self.assertIn("token", st3)
        # revogar desconecta a sessao desse aparelho
        contas.dispositivo_revogar(conta_id, pendente["id"])
        with self.assertRaises(contas.ErroConta):
            contas.sessao_apk(st3["token"])
        # pareamento manual em aparelho novo tambem barra
        codigo = contas.gerar_codigo_apk(conta_id, "brasilia")["codigo"]
        with self.assertRaises(contas.ErroConta) as erro:
            contas.parear_apk(codigo, "Outro Celular", "10.0.0.1",
                              "aparelho-tres-1234567890")
        self.assertEqual(erro.exception.status, 403)
        self.assertIn("Meus aparelhos", erro.exception.mensagem)


    def test_csrf_e_duplicidade(self):
        criado = self.cadastrar()
        auth = contas.autenticar(criado["_sessao_token"], "web")
        with self.assertRaises(contas.ErroConta):
            contas.conferir_csrf(auth, "errado")
        contas.conferir_csrf(auth, criado["csrf"])
        with self.assertRaises(contas.ErroConta):
            contas.registrar(
                "Outro_Nick", "paulo@example.com", "senha-bem-segura",
                "rj", "10.0.0.8")


if __name__ == "__main__":
    unittest.main()
