"""Sessão do painel: limite de 12 h, tempo ocioso que ignora as consultas automáticas e
"Sair" que vale no servidor (contas.abrir_sessao / conferir_sessao / fechar_sessao).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import SENHA, garantir_usuario, logar  # noqa: E402
import contas  # noqa: E402

T0 = datetime(2026, 12, 21, 8, 0, 0)


class Nonce(unittest.TestCase):
    def setUp(self):
        garantir_usuario('bia', 'leitura')

    def test_vale_ate_o_limite_mesmo_em_uso(self):
        n = contas.abrir_sessao('bia', agora=T0)
        for h in range(1, 12):  # usada a cada hora
            self.assertTrue(contas.conferir_sessao(n, 'bia', True, agora=T0 + timedelta(hours=h)))
        self.assertFalse(contas.conferir_sessao(n, 'bia', True, agora=T0 + timedelta(hours=12, minutes=1)))
        self.assertFalse(contas.conferir_sessao(n, 'bia', True, agora=T0 + timedelta(hours=1)))  # já apagada

    def test_consulta_automatica_nao_segura_a_sessao(self):
        n = contas.abrir_sessao('bia', agora=T0)
        for m in range(5, 4 * 60, 5):  # a tela consultando a cada 5 min, sem ninguém mexer
            self.assertTrue(contas.conferir_sessao(n, 'bia', False, agora=T0 + timedelta(minutes=m)))
        self.assertFalse(contas.conferir_sessao(n, 'bia', False, agora=T0 + timedelta(hours=4, minutes=1)))

    def test_uso_de_verdade_renova_o_ocioso(self):
        n = contas.abrir_sessao('bia', agora=T0)
        self.assertTrue(contas.conferir_sessao(n, 'bia', True, agora=T0 + timedelta(hours=3)))
        self.assertTrue(contas.conferir_sessao(n, 'bia', False, agora=T0 + timedelta(hours=6, minutes=50)))

    def test_nonce_de_outro_usuario_ou_estranho_nao_vale(self):
        n = contas.abrir_sessao('bia', agora=T0)
        self.assertFalse(contas.conferir_sessao(n, 'outro', True, agora=T0))
        for ruim in (None, '', 'x', 123):
            self.assertFalse(contas.conferir_sessao(ruim, 'bia', True, agora=T0))

    def test_fechar_apaga(self):
        n = contas.abrir_sessao('bia')
        contas.fechar_sessao(n)
        self.assertFalse(contas.conferir_sessao(n, 'bia', True))
        contas.fechar_sessao(None)  # sem erro


class PeloApp(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()

    def test_sair_derruba_o_cookie_copiado(self):
        with self.c.session_transaction() as sess:
            logar(sess, 'leitura')
            sess['csrf'] = 'tok'
        copia = painel.app.test_client()
        cookie = self.c.get_cookie(painel.app.config['SESSION_COOKIE_NAME'])
        copia.set_cookie(cookie.key, cookie.value)
        self.assertEqual(copia.get('/api/eu').status_code, 200)
        self.assertEqual(self.c.post('/logout', headers={'X-CSRF-Token': 'tok'}).status_code, 302)
        self.assertEqual(copia.get('/api/eu').status_code, 401)

    def test_sessao_antiga_sem_nonce_pede_login(self):
        u = garantir_usuario('teste-leitura', 'leitura')
        with self.c.session_transaction() as sess:
            sess['login'], sess['versao'] = u['login'], u['versao']
        self.assertEqual(self.c.get('/api/eu').status_code, 401)

    def test_login_abre_sessao_que_funciona(self):
        garantir_usuario('caio', 'leitura')
        self.c.get('/login')
        with self.c.session_transaction() as sess:
            sess['csrf'] = 'tok'
        painel._falhas.clear()
        r = self.c.post('/login', data={'csrf': 'tok', 'login': 'caio', 'senha': SENHA})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.get('/api/eu').get_json()['login'], 'caio')

    def test_login_de_novo_encerra_a_sessao_anterior(self):
        with self.c.session_transaction() as sess:
            logar(sess, 'leitura')
            antigo = sess['nonce']
        self.test_login_abre_sessao_que_funciona()
        self.assertFalse(contas.conferir_sessao(antigo, 'teste-leitura', False))

    def test_so_uso_de_verdade_conta_como_interativo(self):
        casos = [('GET', 'api_estado', {}, False), ('GET', 'api_estado', {'X-Painel-Ativo': '1'}, True),
                 ('POST', 'api_acao_servico', {}, True), ('GET', 'index', {}, True)]
        for metodo, endpoint, cab, esperado in casos:
            with painel.app.test_request_context('/', method=metodo, headers=cab):
                from flask import request
                request.url_rule = type('R', (), {'endpoint': endpoint})()
                self.assertEqual(painel._interativo(), esperado, (metodo, endpoint, cab))


if __name__ == '__main__':
    unittest.main()
