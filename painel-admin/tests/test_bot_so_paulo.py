import os, sys, tempfile, unittest
from pathlib import Path
os.environ['PAINEL_STATE_DIR'] = tempfile.mkdtemp()
os.environ['DISCORD_PAINEL_DB'] = os.path.join(os.environ['PAINEL_STATE_DIR'], 't.db')
os.environ['LOJA_PIX_CHAVE'] = 'chave-teste@example.com'
os.environ['LOJA_CATALOGO_PATH'] = str(Path(__file__).resolve().parents[1] / 'backend' / 'catalogo-loja.json')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import discord_painel as d

TODOS_CARGOS = list(d.ADMIN_ALTO_ROLE_IDS | d.STAFF_ROLE_IDS)

def inter(nome, user='999', roles=(), channel='123', opts=None):
    return {'type': 2, 'guild_id': d.GUILD_ID, 'channel_id': channel,
            'member': {'nick': 'Teste_Silva', 'permissions': '8',
                       'user': {'id': user, 'username': 'teste'},
                       'roles': list(roles)},
            'data': {'name': nome, 'options': [
                {'name': k, 'value': v} for k, v in (opts or {}).items()]}}

class T(unittest.TestCase):
    def test_cargo_e_permissao_nao_autorizam(self):
        for nome in ('conecte', 'admin-comandos', 'guardia', 'tickets',
                     'cadastros', 'cadastro-aprovar', 'streamers',
                     'streamer-aprovar', 'ia-status', 'ia-punicoes',
                     'candidaturas-lider', 'jornal-publicar', 'redacao',
                     'publicar-materia', 'pedidos', 'confirmar-pagamento'):
            r = d.tratar_interacao(inter(nome, roles=TODOS_CARGOS,
                                         channel=d.PANEL_CHANNEL_ID))
            self.assertRegex(r['data']['content'], r'(SOMENTE|SÓ OBEDECE AO) (O |DO )?PAULO', nome)
        self.assertFalse(d.eh_paulo(inter('menu', roles=TODOS_CARGOS)))
        self.assertTrue(d.eh_paulo(inter('menu', user=d.OWNER_ID)))

    def test_publico_continua(self):
        for nome in ('menu', 'loja', 'jornal', 'ticket'):
            r = d.tratar_interacao(inter(nome))
            self.assertNotIn('SOMENTE O PAULO', r['data'].get('content', ''), nome)
        r = d.tratar_interacao(inter('cadastro', opts={
            'nick': 'Teste_Silva', 'organizacao': 'roxos', 'leis_rp': True}))
        self.assertIn('CADASTRO ENVIADO', r['data']['content'])
        r = d.tratar_interacao(inter('meu-ticket', opts={'codigo': 'TKT-000000'}))
        self.assertIn('NÃO ENCONTRADO', r['data']['content'])

    def test_ticket_privado_so_jogador_e_paulo(self):
        ow = d._overwrites_ticket('999')
        ids = {x['id'] for x in ow}
        self.assertIn('999', ids); self.assertIn(d.OWNER_ID, ids)
        self.assertFalse(ids & set(TODOS_CARGOS))

if __name__ == '__main__':
    unittest.main()
