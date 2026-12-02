"""Botão "Verificar GitHub": progresso da busca, falhas que não travam o botão e builds ERP web
de repositórios que não rodam no servidor (ls-remote).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import subprocess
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
from apoio import logar  # noqa: E402
import config  # noqa: E402
import git_ops  # noqa: E402
import monitor  # noqa: E402

BUILDS = [
    {'id': 'a-erpweb', 'repo': 'cadastro-nf'},  # tem clone de produção: não precisa de ls-remote
    {'id': 'b-erpweb', 'repo': 'SoBuild', 'branch': 'master'},
    {'id': 'c-erpweb', 'repo': 'SoBuild'},  # mesmo repositório: uma consulta só
    {'id': 'd-erpweb', 'repo': 'Pendente', 'pendente': 'ainda não'},
]


class TestBusca(unittest.TestCase):
    def test_progresso_e_fim(self):
        m = monitor.Monitor()
        vistos = []
        with mock.patch.object(m, '_verificar', side_effect=lambda r, t: vistos.append(r)), \
                mock.patch.object(m, '_verificar_remoto', side_effect=lambda r, t: vistos.append(r['repo'])):
            m._buscar(['x', 'y'], [{'repo': 'z'}])
        b = m.instantaneo()['busca']
        self.assertFalse(b['rodando'])
        self.assertEqual((b['feitos'], b['total']), (3, 3))
        self.assertIsNotNone(b['fim'])
        self.assertCountEqual(vistos, ['x', 'y', 'z'])

    def test_excecao_nao_trava(self):
        m = monitor.Monitor()
        with mock.patch.object(m, '_verificar', side_effect=FileNotFoundError('git')), \
                self.assertLogs(monitor.log, 'ERROR'):
            m._buscar(['x', 'y'], [])
        b = m.instantaneo()['busca']
        self.assertFalse(b['rodando'])
        self.assertEqual(b['feitos'], 2)

    def test_timeout_mensagem_curta(self):
        m = monitor.Monitor()
        d = config.repo_dir('cadastro-nf')
        (d / '.git').mkdir(parents=True, exist_ok=True)
        erro = subprocess.TimeoutExpired(['git', '-c', 'x', 'fetch'], 120)
        with mock.patch.object(git_ops, 'fetch', side_effect=erro), \
                mock.patch.object(git_ops, 'info', return_value={'existe': True}), mock.patch.object(monitor.time, 'sleep'):
            m._verificar('cadastro-nf', 'token')
        self.assertEqual(m._versoes['cadastro-nf']['erro_busca'], 'o GitHub não respondeu em 120 s')


class TestBuildsSemClone(unittest.TestCase):
    def test_lista(self):
        with mock.patch.object(config, 'erp_web', return_value=BUILDS):
            lista = monitor.Monitor._builds_sem_clone()
        self.assertEqual([r['id'] for r in lista], ['b-erpweb'])

    def test_remoto_ok_e_falha_mantem_ultimo(self):
        m = monitor.Monitor()
        r = BUILDS[1]
        with mock.patch.object(git_ops, 'ls_remote', return_value='a' * 40) as ls:
            m._verificar_remoto(r, 'token')
        self.assertEqual(ls.call_args.args[1], 'master')
        self.assertEqual(m._remotos['SoBuild']['remoto_curto'], 'aaaaaaa')
        with mock.patch.object(git_ops, 'ls_remote', side_effect=git_ops.GitErro('Repository not found')):
            m._verificar_remoto(r, 'token')
        self.assertEqual(m._remotos['SoBuild']['remoto_sha'], 'a' * 40)
        self.assertEqual(m._remotos['SoBuild']['erro_busca'], 'Repository not found')

    def test_sem_token(self):
        m = monitor.Monitor()
        with mock.patch.object(git_ops, 'ls_remote') as ls:
            m._verificar_remoto(BUILDS[1], None)
        ls.assert_not_called()
        self.assertIn('GITHUB_TOKEN', m._remotos['SoBuild']['erro_busca'])

    def test_ls_remote_branch_inexistente(self):
        with mock.patch.object(git_ops, '_rodar', return_value=''):
            with self.assertRaises(git_ops.GitErro):
                git_ops.ls_remote('https://github.com/x/y.git', 'main', 'token')
        with mock.patch.object(git_ops, '_rodar', return_value='b' * 40 + '\trefs/heads/main'):
            self.assertEqual(git_ops.ls_remote('https://github.com/x/y.git', 'main', 'token'), 'b' * 40)


class TestApi(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as s:
            logar(s)
            s['csrf'] = 'tok'

    def test_builds_usa_remoto(self):
        snap = {'versoes': {}, 'remotos': {'SoBuild': {'remoto_sha': 'c' * 40, 'remoto_curto': 'ccccccc',
                                                     'ultima_busca': 1.0, 'erro_busca': None}}}
        with mock.patch.object(config, 'erp_web', return_value=[dict(BUILDS[1], nome='B')]), \
                mock.patch.object(painel.mon, 'instantaneo', return_value=snap), \
                mock.patch.object(painel.acoes, 'historico_builds', return_value=[]):
            r = self.c.get('/api/builds', headers={'X-CSRF-Token': 'tok'})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()['builds'][0]['github']['remoto_curto'], 'ccccccc')

    def test_verificar_devolve_busca(self):
        with mock.patch.object(painel.mon, 'verificar_github') as v:
            r = self.c.post('/api/repos/*/verificar', json={}, headers={'X-CSRF-Token': 'tok'})
        self.assertEqual(r.status_code, 202, r.get_data(as_text=True))
        v.assert_called_once_with(None)
        self.assertIn('busca', r.get_json())


if __name__ == '__main__':
    unittest.main()
