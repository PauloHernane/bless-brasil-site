import os, sys, tempfile, unittest
from pathlib import Path
os.environ['PAINEL_STATE_DIR'] = tempfile.mkdtemp()
os.environ['DISCORD_PAINEL_DB'] = os.path.join(
    os.environ['PAINEL_STATE_DIR'], 't.db')
os.environ['LOJA_PIX_CHAVE'] = 'chave-teste@example.com'
os.environ['LOJA_CATALOGO_PATH'] = str(
    Path(__file__).resolve().parents[1] / 'backend' / 'catalogo-loja.json')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import discord_painel as d


def inter(tipo, data):
    return {'type': tipo, 'guild_id': d.GUILD_ID, 'token': 'token-teste',
            'application_id': '123',
            'member': {'nick': 'Teste_Silva',
                       'user': {'id': '333', 'username': 'teste'},
                       'roles': []},
            'data': data}


class T(unittest.TestCase):
    def setUp(self):
        self.original = d._responder_depois
        d._responder_depois = lambda interacao, funcao=None: {
            'type': 5, 'data': {'flags': 64}}

    def tearDown(self):
        d._responder_depois = self.original

    def test_openssl_com_assinaturas_de_ponteiro(self):
        # Sem argtypes o ctypes trunca ponteiros e pode dar segfault,
        # derrubando o backend no meio da interacao.
        if d._CRYPTO is not None:
            self.assertTrue(d._CRYPTO.EVP_DigestVerify.argtypes)
            self.assertTrue(d._CRYPTO.EVP_DigestVerifyInit.argtypes)
            self.assertTrue(
                d._CRYPTO.EVP_PKEY_new_raw_public_key_ex.argtypes)

    def test_comandos_com_rede_sao_deferidos(self):
        for nome in ('cadastro-aprovar', 'streamer-cadastro',
                     'live-avisar', 'ticket-fechar', 'tocar',
                     'jornal-publicar', 'recrutamento-abrir'):
            r = d.tratar_interacao(inter(2, {'name': nome, 'options': []}))
            self.assertEqual(r['type'], 5, nome)

    def test_formulario_lider_abre_modal_na_hora(self):
        r = d.tratar_interacao(inter(2, {
            'name': 'formulario-lider',
            'options': [{'name': 'organizacao', 'value': 'roxos'}]}))
        self.assertEqual(r['type'], 9)

    def test_todo_modal_enviado_e_deferido(self):
        for custom in ('ticket_modal:bug', 'adm_modal:banir',
                       'menu_modal:cadastro:roxos', 'lider_modal:roxos',
                       'comprar_modal:coins_10'):
            r = d.tratar_interacao(inter(5, {
                'custom_id': custom, 'components': []}))
            self.assertEqual(r['type'], 5, custom)

    def test_botoes_lentos_deferidos_e_modal_imediato(self):
        for custom in ('ticket_claim:TKT-1', 'ticket_close:TKT-1',
                       'menu_estacao', 'menu:musica-pular',
                       'adm_act:jogadores'):
            r = d.tratar_interacao(inter(3, {'custom_id': custom}))
            self.assertEqual(r['type'], 5, custom)
        # Botao que abre formulario nao pode ser deferido.
        r = d.tratar_interacao(inter(3, {'custom_id': 'ticket:bug'}))
        self.assertEqual(r['type'], 9)
        r = d.tratar_interacao(inter(3, {'custom_id': 'adm_act:banir'}))
        self.assertIn(r['type'], (4, 9))


if __name__ == '__main__':
    unittest.main()
