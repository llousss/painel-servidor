"""Usuários ativos agora (sessoes.py + /api/sessoes + resumo no /api/estado).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import psutil  # noqa: E402
import sessoes  # noqa: E402

End = namedtuple('End', 'ip port')
Con = namedtuple('Con', 'laddr raddr status')


def con(porta, ip, status=psutil.CONN_ESTABLISHED, porta_remota=50000):
    return Con(End('0.0.0.0', porta), End(ip, porta_remota), status)


class MonitorFalso:
    def __init__(self, servicos):
        self.servicos = servicos

    def instantaneo(self):
        return {'servicos': self.servicos}


class AppFalso(BaseHTTPRequestHandler):
    """Sistema com a rota /_painel/sessoes do sessoes_ativas.py."""
    resposta = (200, {'ok': True, 'sessoes': []})

    def do_GET(self):
        status, corpo = AppFalso.resposta
        dados = json.dumps(corpo).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def log_message(self, *a):
        pass


class Funcoes(unittest.TestCase):
    def test_ip_e_local(self):
        self.assertEqual(sessoes.ip_limpo('::ffff:203.0.113.5'), '203.0.113.5')
        self.assertEqual(sessoes.ip_limpo('fe80::1%12'), 'fe80::1')
        self.assertTrue(sessoes.eh_local('127.0.0.1'))
        self.assertTrue(sessoes.eh_local('::1'))
        self.assertFalse(sessoes.eh_local('203.0.113.5'))
        self.assertFalse(sessoes.eh_local('lixo'))

    def test_navegador(self):
        edge = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36 Edg/130.0'
        self.assertEqual(sessoes.navegador(edge), 'Edge · Windows')
        android = 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
        self.assertEqual(sessoes.navegador(android), 'Chrome · Android')
        self.assertEqual(sessoes.navegador('python-requests/2.32'), 'Script')
        self.assertEqual(sessoes.navegador(''), '')

    def test_config_sessoes(self):
        self.assertEqual(sessoes.config_sessoes({'sessoes': {'caminho': '/_painel/sessoes'}}), '/_painel/sessoes')
        for ruim in ({}, {'sessoes': True}, {'sessoes': {'caminho': '//outro/x'}}, {'sessoes': {'caminho': 'http://x/'}},
                     {'sessoes': {'caminho': '/a?b=1'}}):
            self.assertIsNone(sessoes.config_sessoes(ruim), ruim)


class Coleta(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), AppFalso)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.porta_app = porta_app = self.srv.server_address[1]  # porta em uso (status), não a do JSON
        self.servicos = [
            {'id': 'tv', 'nome': 'TV', 'porta': 8000},
            {'id': 'prog', 'nome': 'Prog', 'porta': 8015, 'sessoes': {'caminho': '/_painel/sessoes'}},
            {'id': 'painel', 'nome': 'Painel', 'porta': 8099, 'painel': True},
            {'id': 'bot', 'nome': 'Bot', 'porta': None},
            {'id': 'dash', 'nome': 'Dashboard', 'porta': 8008, 'sessoes': False},
        ]
        status = {'prog': {'estado': 'running', 'porta_ok': True, 'porta': porta_app}}
        self.s = sessoes.Sessoes(MonitorFalso(status))
        self.s._nome_maquina = lambda ip: {'203.0.113.5': 'PC-05'}.get(ip)
        self.conexoes = []
        self.patches = [mock.patch.object(sessoes.config, 'servicos', return_value=self.servicos),
                        mock.patch.object(sessoes.psutil, 'net_connections', side_effect=lambda kind: self.conexoes)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.srv.shutdown()
        self.srv.server_close()

    def test_conexoes_por_porta_sem_locais(self):
        self.conexoes = [con(8000, '203.0.113.5'), con(8000, '203.0.113.5', porta_remota=50001), con(8000, '::ffff:203.0.113.6'),
                         con(8000, '127.0.0.1'), con(8000, '203.0.113.7', status=psutil.CONN_TIME_WAIT),
                         con(6000, '203.0.113.8'), con(8008, '203.0.113.10'), con(8015, '203.0.113.9')]  # 8015: porta do JSON, mas o prog roda em outra
        self.s._coletar()
        r = self.s.instantaneo()
        tv = r['sistemas']['tv']
        self.assertEqual(tv['ativos'], 2)
        self.assertFalse(tv['identifica'])
        por_ip = {p['ip']: p for p in tv['pessoas']}
        self.assertEqual(set(por_ip), {'203.0.113.5', '203.0.113.6'})
        self.assertEqual(por_ip['203.0.113.5']['conexoes'], 2)
        self.assertEqual(por_ip['203.0.113.5']['maquina'], 'PC-05')
        self.assertNotIn('bot', r['sistemas'])
        self.assertNotIn('dash', r['sistemas'])  # "sessoes": false fica fora da contagem
        self.assertEqual(r['sistemas']['prog']['pessoas'], [])  # o prog roda em outra porta, não na 8015 do JSON
        self.assertEqual(r['pessoas_ativas'], 2)
        self.assertEqual(r['sistemas_com_uso'], 1)

    def test_logados_do_sistema_e_do_painel(self):
        agora = time.time()
        iso = lambda ts: time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(ts))  # noqa: E731
        AppFalso.resposta = (200, {'ok': True, 'sessoes': [
            {'login': 'CARLA', 'nome': 'Carla', 'ip': '203.0.113.5', 'navegador': 'Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537',
             'pagina': '/veiculos', 'inicio': iso(agora - 3600), 'ultimo': iso(agora - 30)},
            {'login': 'BRUNO', 'nome': 'Bruno', 'ip': '203.0.113.9', 'inicio': iso(agora - 900), 'ultimo': iso(agora - 600)},
            {'nome': 'sem login: ignorado'},
        ]})
        self.conexoes = [con(self.porta_app, '203.0.113.5'), con(self.porta_app, '203.0.113.6')]
        self.s.registrar_painel({'login': 'carla', 'nome': 'Carla', 'perfil': 'admin'}, '203.0.113.5', '', '/')
        self.s._coletar()
        r = self.s.instantaneo()
        prog = r['sistemas']['prog']
        self.assertTrue(prog['identifica'])
        self.assertIsNone(prog['erro'])
        por = {p['login']: p for p in prog['pessoas']}
        self.assertEqual(set(por), {'CARLA', 'BRUNO', None})
        self.assertTrue(por['CARLA']['ativo'])
        self.assertEqual(por['CARLA']['navegador'], 'Chrome · Windows')
        self.assertEqual(por['CARLA']['pagina'], '/veiculos')
        self.assertEqual(por['CARLA']['conexoes'], 1)
        self.assertFalse(por['BRUNO']['ativo'])  # 10 min sem sinal: parado
        self.assertEqual(por[None]['ip'], '203.0.113.6')  # conectado na tela de login
        self.assertEqual((prog['ativos'], prog['parados']), (2, 1))
        self.assertEqual(r['sistemas']['painel']['pessoas'][0]['perfil'], 'admin')
        # 203.0.113.5 (carla no painel e CARLA no prog) conta uma pessoa; 203.0.113.6 outra.
        self.assertEqual(r['pessoas_ativas'], 2)

    def test_versao_sem_rota_mostra_so_conexoes(self):
        AppFalso.resposta = (404, {'erro': 'nao achei'})
        self.conexoes = [con(self.porta_app, '203.0.113.5')]
        self.s._coletar()
        prog = self.s.instantaneo()['sistemas']['prog']
        self.assertIn('ainda não informa', prog['erro'])
        self.assertEqual([p['ip'] for p in prog['pessoas']], ['203.0.113.5'])

    def test_quem_sai_some_e_parado_expira(self):
        self.conexoes = [con(8000, '203.0.113.5')]
        self.s._coletar()
        self.conexoes = []
        self.s._coletar()
        tv = self.s.instantaneo()['sistemas']['tv']
        self.assertEqual(tv['pessoas'][0]['conexoes'], 0)
        self.assertTrue(tv['pessoas'][0]['ativo'])  # acabou de sair: ainda dentro dos 5 min
        self.s._conexoes[('tv', '203.0.113.5')]['ultimo'] -= sessoes.JANELA_LISTA + 1
        self.s._coletar()
        self.assertNotIn('tv', self.s.instantaneo()['sistemas'])

    def test_painel_ignora_chamadas_de_fundo_e_logout(self):
        u = {'login': 'ana', 'nome': 'Ana', 'perfil': 'leitura'}
        self.s.registrar_painel(u, '203.0.113.5', '', '/')
        self.s.registrar_painel(u, '203.0.113.5', '', '/api/estado')
        self.assertEqual(self.s._painel[('ana', '203.0.113.5')]['pagina'], '/')
        self.s.sair_painel('ana', '203.0.113.5')
        self.assertEqual(self.s._painel, {})


class Rotas(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()

    def test_detalhes_pedem_operador(self):
        with self.c.session_transaction() as sess:
            logar(sess, 'leitura')
        self.assertEqual(self.c.get('/api/sessoes').status_code, 403)
        estado = self.c.get('/api/estado').get_json()
        self.assertEqual(set(estado['usuarios_ativos']), {'pessoas', 'sistemas_com_uso', 'atualizado', 'por_sistema'})
        with self.c.session_transaction() as sess:
            logar(sess, 'operador')
        r = self.c.get('/api/sessoes')
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.get_json()['sistemas'], list)

    def test_requisicao_registra_quem_esta_no_painel(self):
        with self.c.session_transaction() as sess:
            logar(sess, 'operador', login='quem-usa')
        self.c.get('/', headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0) Firefox/130.0'})
        chave = ('quem-usa', '127.0.0.1')
        self.assertIn(chave, painel.sessoes._painel)
        self.assertEqual(painel.sessoes._painel[chave]['pagina'], '/')
        self.c.post('/logout', headers={'X-CSRF-Token': 'x'})  # CSRF errado: 403, continua logado
        self.assertIn(chave, painel.sessoes._painel)


if __name__ == '__main__':
    unittest.main()
