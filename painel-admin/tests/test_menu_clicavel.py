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

FUNDADOR = d.FOUNDER_ROLE_ID
ADMIN = '1586918077742714980'
STAFF = '1586021561431892039'


def inter(tipo, data, roles=(), channel=None, nick='Teste_Silva'):
    return {'type': tipo, 'guild_id': d.GUILD_ID,
            'channel_id': channel or '1586958733064278176',
            'member': {'nick': nick, 'user': {'id': d.OWNER_ID if FUNDADOR in roles else '333',
                       'username': 'teste'}, 'roles': list(roles)},
            'data': data}


def comp(custom, roles=(), values=None, **kw):
    data = {'custom_id': custom}
    if values:
        data['values'] = values
    return inter(3, data, roles, **kw)


def modal(custom, campos, roles=(), **kw):
    return inter(5, {'custom_id': custom, 'components': [
        {'components': [{'custom_id': k, 'value': v}]}
        for k, v in campos.items()]}, roles, **kw)


def ids(resposta):
    return [c.get('custom_id') for row in
            resposta['data'].get('components', [])
            for c in row['components']]


class T(unittest.TestCase):
    def test_menu_principal_sem_slash(self):
        r = d.tratar_interacao(inter(2, {'name': 'menu', 'options': []}))
        self.assertIn('TUDO CLICÁVEL', r['data']['content'])
        opcoes = r['data']['components'][0]['components'][0]['options']
        self.assertEqual(len(opcoes), len(d.MENU_CATEGORIAS))
        self.assertLessEqual(len(r['data']['components']), 5)

    def test_todas_categorias_abrem_e_respeitam_limite(self):
        for categoria, _rotulo, _desc in d.MENU_CATEGORIAS:
            r = d.tratar_interacao(comp('menu_cat', [FUNDADOR], [categoria],
                                        channel=d.PANEL_CHANNEL_ID))
            self.assertIn('content', r['data'], categoria)
            linhas = r['data'].get('components', [])
            self.assertLessEqual(len(linhas), 5, categoria)
            for row in linhas:
                self.assertLessEqual(len(row['components']), 5, categoria)
                for c in row['components']:
                    if c['type'] == 2 and c.get('style') != 5:
                        self.assertLessEqual(len(c['custom_id']), 100)
                    if c['type'] == 3:
                        self.assertLessEqual(len(c['options']), 25)

    def test_categorias_privadas_travadas_para_comum(self):
        for categoria in ('equipe', 'admin', 'fundador'):
            r = d.tratar_interacao(comp('menu_cat', [], [categoria]))
            self.assertIn('SOMENTE', r['data']['content'], categoria)
        r = d.tratar_interacao(comp('menu_cat', [STAFF], ['equipe']))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])
        r = d.tratar_interacao(comp('menu_cat', [ADMIN], ['admin']))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])

    def test_cadastro_pelo_menu(self):
        r = d.tratar_interacao(comp('menu_org_cadastro', [], ['roxos']))
        self.assertEqual(r['type'], 9)
        self.assertEqual(r['data']['custom_id'], 'menu_modal:cadastro:roxos')
        r = d.tratar_interacao(modal(
            'menu_modal:cadastro:roxos',
            {'nick': 'Teste_Silva', 'leis_rp': 'SIM'}))
        self.assertIn('CADASTRO ENVIADO', r['data']['content'])
        r = d.tratar_interacao(comp('menu:meu-cadastro'))
        self.assertIn('SEU CADASTRO', r['data']['content'])
        # sem aceitar leis RP nao cadastra
        r = d.tratar_interacao(modal(
            'menu_modal:cadastro:verdes',
            {'nick': 'Teste_Silva', 'leis_rp': 'NAO'}))
        self.assertIn('LEIS RP', r['data']['content'])

    def test_recrutamento_e_loja_pelo_menu(self):
        r = d.tratar_interacao(comp('menu_org_lider', [], ['smt']))
        self.assertIn('IA DA ORGANIZAÇÃO', r['data']['content'])
        self.assertIn('lider:smt', ids(r))
        r = d.tratar_interacao(comp('menu_cat', [], ['loja']))
        comprar = [i for i in ids(r) if i and i.startswith('comprar:')]
        self.assertGreaterEqual(len(comprar), 9)
        r = d.tratar_interacao(comp('menu:meu-pedido'))
        self.assertEqual(r['data']['custom_id'], 'menu_modal:meu-pedido')

    def test_tickets_ponto_musica_streamer_botoes(self):
        r = d.tratar_interacao(comp('menu_cat', [], ['tickets']))
        for esperado in ('ticket:denuncia', 'ticket:bug', 'ticket:geral',
                         'menu:meu-ticket', 'menu:apelar'):
            self.assertIn(esperado, ids(r))
        r = d.tratar_interacao(comp('menu_cat', [], ['ponto']))
        self.assertIn('ponto_org', ids(r))
        r = d.tratar_interacao(comp('menu_cat', [], ['musica']))
        self.assertIn('menu_estacao', ids(r))
        r = d.tratar_interacao(comp('menu:musica-volume'))
        self.assertEqual(r['data']['custom_id'], 'menu_modal:musica-volume')
        r = d.tratar_interacao(modal('menu_modal:musica-volume',
                                     {'volume': 'abc'}))
        self.assertIn('VOLUME INVÁLIDO', r['data']['content'])
        r = d.tratar_interacao(comp('menu:streamer-nivel'))
        self.assertIn('CÓDIGO', r['data']['content'])

    def test_equipe_e_fundador_executam_pelo_menu(self):
        r = d.tratar_interacao(comp('menu:equipe-tickets', []))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])
        r = d.tratar_interacao(comp('menu:equipe-ia', [STAFF]))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])
        # fundador fora do canal do criador continua barrado
        r = d.tratar_interacao(comp('menu:fund-pedidos', [FUNDADOR]))
        self.assertIn('canal privado', r['data']['content'])
        r = d.tratar_interacao(comp('menu:fund-pedidos', [FUNDADOR],
                                    channel=d.PANEL_CHANNEL_ID))
        self.assertIn('pedido', r['data']['content'].lower())
        # confirmar pix sem conferir no banco nao libera
        r = d.tratar_interacao(modal(
            'menu_modal:confirmar-pix',
            {'codigo': 'BB-XXXXXXXXXXXX', 'conferi': 'NAO'}, [FUNDADOR],
            channel=d.PANEL_CHANNEL_ID))
        self.assertIn('conferir o Pix no banco', r['data']['content'])


if __name__ == '__main__':
    unittest.main()
