"""Correções da revisão de 25/09: login (CSRF vazio e contador em paralelo), erros da API em JSON,
trava de git por clone e log que some durante a rotação do WinSW.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import garantir_usuario, logar  # noqa: E402
import config  # noqa: E402
import git_ops  # noqa: E402
import monitor  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

HASH = generate_password_hash('senha-certa-123')


class TestLogin(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        painel._falhas.clear()
        self.addCleanup(painel._falhas.clear)
        p = mock.patch.dict(os.environ, {'PAINEL_SENHA_HASH': HASH})
        p.start()
        self.addCleanup(p.stop)
        s = mock.patch.object(painel.time, 'sleep')  # sem o 1 s de espera por senha errada
        s.start()
        self.addCleanup(s.stop)
        garantir_usuario('carla', 'admin', 'senha-certa-123')

    def com_csrf(self):
        with self.c.session_transaction() as sess:
            sess['csrf'] = 'tok'

    def test_sem_sessao_nao_chega_na_senha(self):
        # Antes: compare_digest('', '') dava True e a senha era conferida (contando tentativa).
        r = self.c.post('/login', data={'login': 'carla', 'senha': 'senha-certa-123'})
        self.assertIn('Página expirada', r.get_data(as_text=True))
        self.assertFalse(painel._falhas)
        with self.c.session_transaction() as sess:
            self.assertFalse(sess.get('login'))

    def test_login_certo(self):
        self.com_csrf()
        r = self.c.post('/login', data={'login': 'carla', 'senha': 'senha-certa-123', 'csrf': 'tok'})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(painel._falhas)

    def test_bloqueia_depois_de_5(self):
        self.com_csrf()
        for _ in range(painel.MAX_FALHAS):
            self.assertIn('Usuário ou senha incorretos', self.c.post('/login', data={'login': 'carla', 'senha': 'x', 'csrf': 'tok'}).get_data(as_text=True))
        r = self.c.post('/login', data={'login': 'carla', 'senha': 'senha-certa-123', 'csrf': 'tok'})
        self.assertIn('Muitas tentativas', r.get_data(as_text=True))

    def test_paralelo_nao_passa_do_limite(self):
        """Com o check_password_hash lento, 20 tentativas simultâneas só conferem a senha 5 vezes."""
        conferidas = []
        barreira = threading.Barrier(20)

        def lento(_hash, _senha):
            conferidas.append(1)
            return False

        def tentar():
            c = painel.app.test_client()
            with c.session_transaction() as sess:
                sess['csrf'] = 'tok'
            barreira.wait()
            c.post('/login', data={'login': 'carla', 'senha': 'x', 'csrf': 'tok'})

        with mock.patch.object(painel.contas, 'check_password_hash', lento):
            ts = [threading.Thread(target=tentar) for _ in range(20)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(conferidas), painel.MAX_FALHAS)


class TestErrosJson(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess)
            sess['csrf'] = 'tok'

    def test_405_em_json(self):
        r = self.c.get('/api/painel/reiniciar')
        self.assertEqual(r.status_code, 405)
        self.assertIn('erro', r.get_json())

    def test_500_em_json(self):
        with mock.patch.object(painel.historico, 'consultar', side_effect=RuntimeError('banco travado')), \
                mock.patch.object(painel.app.logger, 'error'):
            r = self.c.get('/api/historico', query_string={'alvo': 'maquina'})
        self.assertEqual(r.status_code, 500)
        self.assertIn('Erro interno', r.get_json()['erro'])
        self.assertNotIn('banco travado', r.get_json()['erro'])  # detalhe só no log do servidor

    def test_fora_da_api_continua_html(self):
        r = self.c.get('/nao-existe')
        self.assertEqual(r.status_code, 404)
        self.assertNotEqual(r.content_type, 'application/json')


class TestTravaGit(unittest.TestCase):
    def test_mesmo_clone_mesma_trava(self):
        d = Path(_TMP.name) / 'apps' / 'x'
        self.assertIs(git_ops.trava(d), git_ops.trava(str(d) + os.sep))
        self.assertIsNot(git_ops.trava(d), git_ops.trava(d.parent / 'y'))

    def test_monitor_pula_clone_ocupado(self):
        m = monitor.Monitor()
        d = config.repo_dir('cadastro-nf')
        with git_ops.trava(d), mock.patch.object(git_ops, 'fetch') as fetch, \
                mock.patch.object(git_ops, 'info') as info, mock.patch.object(monitor.time, 'sleep'):
            m._verificar('cadastro-nf', 'token')
        fetch.assert_not_called()
        info.assert_not_called()
        self.assertNotIn('cadastro-nf', m._versoes)

    def test_status_sem_lock_opcional(self):
        self.assertEqual(git_ops.ambiente()['GIT_OPTIONAL_LOCKS'], '0')


class TestLogRolado(unittest.TestCase):
    def test_arquivo_some_entre_glob_e_stat(self):
        s = config.servico('cadastro-nf')
        d = config.log_dir(s)
        d.mkdir(parents=True, exist_ok=True)
        (d / 'a.log').write_text('a', encoding='utf-8')
        (d / 'b.log').write_text('b', encoding='utf-8')
        original = Path.stat

        def stat(self, *a, **k):
            if self.name == 'b.log':
                raise FileNotFoundError(self)
            return original(self, *a, **k)

        with mock.patch.object(Path, 'stat', stat):
            nomes = [a['nome'] for a in monitor.arquivos_log(s)]
        self.assertIn('a.log', nomes)
        self.assertNotIn('b.log', nomes)


if __name__ == '__main__':
    unittest.main()
