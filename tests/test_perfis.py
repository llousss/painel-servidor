"""Perfis por rota (app.py: GET_LEITURA / GET_OPERADOR / GET_ADMIN) e login errado sem o texto tentado no log.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import SENHA, garantir_usuario, logar  # noqa: E402
import contas  # noqa: E402

FORA = {'login', 'static'} | painel.SERVICO  # sem login (o before_request libera, ou confere o token de serviço)


def rotas_get():
    return {r.endpoint for r in painel.app.url_map.iter_rules() if 'GET' in r.methods and r.endpoint not in FORA}


class MatrizDeRotas(unittest.TestCase):
    def test_toda_rota_get_tem_perfil_escolhido(self):
        listas = [painel.GET_LEITURA, painel.GET_OPERADOR, painel.GET_ADMIN]
        sem_lista = sorted(e for e in rotas_get() if not any(e in l for l in listas))
        self.assertEqual(sem_lista, [], 'Rota GET nova: ponha em GET_LEITURA, GET_OPERADOR ou GET_ADMIN (app.py).')
        for i, a in enumerate(listas):
            for b in listas[i + 1:]:
                self.assertEqual(a & b, set(), 'rota em duas listas de perfil')

    def test_listas_so_tem_rotas_que_existem(self):
        todas = {r.endpoint for r in painel.app.url_map.iter_rules()}
        for lista in (painel.GET_LEITURA, painel.GET_OPERADOR, painel.GET_ADMIN, painel.POST_QUALQUER,
                      painel.POST_OPERADOR):
            self.assertEqual(sorted(lista - todas), [])

    def test_rota_get_esquecida_fica_so_para_admin(self):
        with mock.patch.object(painel, 'request', mock.Mock(method='GET', endpoint='rota_nova_sem_lista')):
            self.assertEqual(painel._perfil_minimo(), 'admin')
        with mock.patch.object(painel, 'request', mock.Mock(method='GET', endpoint='api_estado')):
            self.assertEqual(painel._perfil_minimo(), 'leitura')


class PerfilLeitura(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()

    def como(self, perfil):
        with self.c.session_transaction() as sess:
            logar(sess, perfil)

    def test_leitura_nao_le_logs_saida_sql_nem_usuarios(self):
        self.como('leitura')
        for url in ('/api/servicos/x/logs', '/api/servicos/x/logs/a.log', '/api/servicos/x/baixar-log/a.log',
                    '/api/tarefas/20261221-000000-abcd/log', '/api/sql/catalogo', '/api/sql/buscar?q=a',
                    '/api/servicos/x/usuarios', '/builds/b/a.zip'):
            self.assertEqual(self.c.get(url).status_code, 403, url)
        self.assertEqual(self.c.get('/api/eu').status_code, 200)

    def test_operador_le_logs_mas_nao_a_aba_sql(self):
        self.como('operador')
        self.assertNotEqual(self.c.get('/api/servicos/nao-existe/logs').status_code, 403)
        self.assertEqual(self.c.get('/api/sql/catalogo').status_code, 403)


class CatalogoSql(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'
        self.sinc = mock.patch.object(painel.sql_escrita, 'sincronizar').start()
        mock.patch.object(painel.sql_escrita, 'estado_git', return_value={
            'pendentes': 0, 'gravando': False, 'erro': None, 'token_dias': None, 'token_escrita': False}).start()
        self.cat = mock.patch.object(painel.catalogo_sql, 'catalogo', return_value={'atencao': []}).start()
        self.addCleanup(mock.patch.stopall)

    def test_get_com_forcar_nao_sincroniza_com_o_github(self):
        self.assertEqual(self.c.get('/api/sql/catalogo?forcar=1').status_code, 200)
        self.sinc.assert_called_once_with()
        self.cat.assert_called_once_with(False)

    def test_atualizar_e_post_de_admin(self):
        r = self.c.post('/api/sql/catalogo/atualizar', json={}, headers={'X-CSRF-Token': 'tok'})
        self.assertEqual(r.status_code, 200)
        self.sinc.assert_called_once_with(bloquear=True)
        self.cat.assert_called_once_with(True)
        with self.c.session_transaction() as sess:
            logar(sess, 'operador')
        r = self.c.post('/api/sql/catalogo/atualizar', json={}, headers={'X-CSRF-Token': 'tok'})
        self.assertEqual(r.status_code, 403)


class LoginErrado(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        painel._falhas.clear()
        self.addCleanup(painel._falhas.clear)
        garantir_usuario('ana', 'leitura')
        mock.patch.object(painel.time, 'sleep').start()
        self.addCleanup(mock.patch.stopall)

    def tentar(self, login, senha):
        self.c.get('/login')
        with self.c.session_transaction() as sess:
            sess['csrf'] = 'tok'
        with self.assertLogs(painel.log, 'WARNING') as logs, \
                mock.patch.object(contas, 'registrar') as registrar:
            self.c.post('/login', data={'csrf': 'tok', 'login': login, 'senha': senha})
        return '\n'.join(logs.output), registrar.call_args

    def test_senha_digitada_no_usuario_nao_vai_para_log_nem_auditoria(self):
        texto, chamada = self.tentar('minhasenha.secreta9', 'x')
        self.assertNotIn('minhasenha', texto)
        self.assertIn('não existe', texto)
        self.assertIsNone(chamada.args[0])

    def test_usuario_que_existe_continua_identificado(self):
        texto, chamada = self.tentar('ana', SENHA + 'errada')
        self.assertIn('usuário ana', texto)
        self.assertEqual(chamada.args[0], 'ana')


if __name__ == '__main__':
    unittest.main()
