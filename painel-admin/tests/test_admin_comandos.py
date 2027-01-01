import os, sys, tempfile, unittest
from pathlib import Path
os.environ['PAINEL_STATE_DIR'] = tempfile.mkdtemp()
os.environ['DISCORD_PAINEL_DB'] = os.path.join(
    os.environ['PAINEL_STATE_DIR'], 't.db')
os.environ['LOJA_PIX_CHAVE'] = 'chave-teste@example.com'
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import discord_painel as d

ADMIN = '1586918077742714980'      # ADMINISTRADOR
MODERADOR = '1586021557568929875'
HELPER = '1586918079760306341'


def inter(tipo, data, roles, paulo=False):
    return {'type': tipo, 'guild_id': d.GUILD_ID,
            'channel_id': d.ADMIN_COMANDOS_CHANNEL_ID,
            'member': {'user': {'id': d.OWNER_ID if paulo else '222'},
                       'roles': roles, 'permissions': '8'},
            'data': data}


def slash(roles, paulo=False):
    return inter(2, {'name': 'admin-comandos', 'options': []}, roles, paulo)


def componente(custom, roles, values=None, paulo=False):
    data = {'custom_id': custom}
    if values:
        data['values'] = values
    return inter(3, data, roles, paulo)


def modal(acao, campos, roles, paulo=False):
    return inter(5, {'custom_id': f'adm_modal:{acao}', 'components': [
        {'components': [{'custom_id': k, 'value': v}]}
        for k, v in campos.items()]}, roles, paulo)


class T(unittest.TestCase):
    def test_so_admin_alto(self):
        for roles in ([], [MODERADOR], [HELPER]):
            r = d.tratar_interacao(slash(roles))
            self.assertIn('SOMENTE O PAULO', r['data']['content'])
            r = d.tratar_interacao(componente('adm_cat', roles, ['cidade']))
            self.assertIn('SOMENTE O PAULO', r['data']['content'])
        for cargo in d.ADMIN_ALTO_ROLE_IDS:
            r = d.tratar_interacao(slash([cargo]))
            self.assertIn('SOMENTE O PAULO', r['data']['content'])
        r = d.tratar_interacao(slash([], paulo=True))
        self.assertIn('COMANDOS DA ADMINISTRAÇÃO', r['data']['content'])
        opcoes = r['data']['components'][0]['components'][0]['options']
        self.assertGreaterEqual(len(opcoes), 12)

    def test_categoria_botoes_e_modal(self):
        r = d.tratar_interacao(componente('adm_cat', [ADMIN], ['punicoes'], paulo=True))
        ids = [c['custom_id'] for row in r['data']['components'][1:]
               for c in row['components']]
        self.assertIn('adm_act:banir', ids)
        self.assertIn('adm_act:cadeia', ids)
        r = d.tratar_interacao(componente('adm_act:banir', [ADMIN], paulo=True))
        self.assertEqual(r['type'], 9)
        self.assertEqual(r['data']['custom_id'], 'adm_modal:banir')

    def test_executar_punicao_admin(self):
        chamadas = []
        original = d.painel.executar_acao
        d.painel.executar_acao = lambda *a: chamadas.append(a) or {
            'ok': True, 'msg': 'banido'}
        try:
            r = d.tratar_interacao(modal(
                'banir', {'nick': 'Teste_Silva', 'motivo': 'RDM'}, [ADMIN], paulo=True))
        finally:
            d.painel.executar_acao = original
        self.assertIn('banido', r['data']['content'])
        self.assertEqual(chamadas[0][0], 'ban')
        self.assertEqual(chamadas[0][1], 'Teste_Silva')
        # jogador comum nao executa nem pelo modal
        r = d.tratar_interacao(modal('banir', {'nick': 'Teste_Silva'}, []))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])

    def test_sensivel_so_fundador_e_confirmacao(self):
        campos = {'nick': 'Teste_Silva', 'quantidade': '100',
                  'confirmar': 'CONFIRMAR'}
        r = d.tratar_interacao(modal('eco-coins', campos, [ADMIN]))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])
        chamadas = []
        original = d.painel.executar_acao
        d.painel.executar_acao = lambda *a: chamadas.append(a) or {
            'ok': True, 'msg': 'coins entregues'}
        try:
            sem = dict(campos, confirmar='sim')
            r = d.tratar_interacao(modal('eco-coins', sem,
                                         [d.FOUNDER_ROLE_ID], paulo=True))
            self.assertIn('NÃO EXECUTADO', r['data']['content'])
            self.assertEqual(chamadas, [])
            r = d.tratar_interacao(modal('eco-coins', campos,
                                         [d.FOUNDER_ROLE_ID], paulo=True))
            self.assertIn('coins entregues', r['data']['content'])
            self.assertEqual(chamadas[0][0], 'dar_coins')
        finally:
            d.painel.executar_acao = original

    def test_corrigir_bug_um_clique_sem_formulario(self):
        # Pedido do Paulo: somente aprovo ou nao, sem codigo/CONFIRMAR.
        import time as _time
        with d.manutencao_ia.db() as con:
            for codigo in ("COR-TESTE1", "COR-TESTE2"):
                con.execute(
                    "INSERT OR REPLACE INTO correcoes_fila VALUES "
                    "(?,?,?,?,?,?,'aguardando_aprovacao_fundador',?,?,'')",
                    (codigo, "REL-T", "BUG-T", "codigo_apk",
                     "Corrigir fechamento do APK ao entrar na cidade",
                     "medio", int(_time.time()), int(_time.time())))
            con.commit()
        r = d.tratar_interacao(componente(
            'adm_act:apk-corrigir', [], paulo=True))
        self.assertEqual(r['type'], 4)  # nao abre formulario (type 9)
        self.assertIn('Se aprovar', r['data']['content'])
        self.assertIn('Se não aprovar', r['data']['content'])
        ids = [c['custom_id'] for row in r['data']['components']
               for c in row['components']]
        self.assertIn('cor_decisao:aprovar:COR-TESTE1', ids)
        self.assertIn('cor_decisao:nao:COR-TESTE1', ids)
        # nao aprovar: um clique cancela
        r = d.tratar_interacao(componente(
            'cor_decisao:nao:COR-TESTE1', [], paulo=True))
        self.assertIn('Não aprovada em um clique', r['data']['content'])
        self.assertEqual(
            d.manutencao_ia.buscar_correcao('COR-TESTE1')['status'],
            'cancelada')
        # aprovar: um clique libera (efeito mockado)
        original = d.apk_manutencao.corrigir_bug
        d.apk_manutencao.corrigir_bug = lambda c, a: f'correcao {c} ok'
        try:
            r = d.tratar_interacao(componente(
                'cor_decisao:aprovar:COR-TESTE2', [], paulo=True))
        finally:
            d.apk_manutencao.corrigir_bug = original
        self.assertIn('Aprovada em um clique', r['data']['content'])
        # outra pessoa nao decide
        r = d.tratar_interacao(componente(
            'cor_decisao:aprovar:COR-TESTE2', [ADMIN]))
        self.assertIn('SOMENTE O PAULO', r['data']['content'])


if __name__ == '__main__':
    unittest.main()
