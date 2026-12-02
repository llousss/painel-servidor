"""Volta automática quando a atualização falha (tarefa 7 de docs/melhorias-painel.md).

Nada toca serviço real: repositório git local como "origin", preparar-servico.ps1 trocado por um
script de teste que falha conforme a versão (arquivo VERSAO) e o id do serviço.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import acoes  # noqa: E402
import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import config  # noqa: E402
import tarefas  # noqa: E402

REPO = 'repo-teste'
# Registra cada chamada (id + versão na pasta) e falha quando "<id>:<versão>" está em TESTE_FALHA.
# Com TESTE_SUJAR, altera um arquivo versionado (faz o git reset --keep da volta falhar).
PREPARAR = r"""param([string]$Id, [string]$Modo)
$v = (Get-Content (Join-Path $env:TESTE_REPO 'VERSAO') -Raw).Trim()
Add-Content -Path $env:TESTE_CHAMADAS -Value "$Id $v"
if ($env:TESTE_SUJAR) { Set-Content -Path (Join-Path $env:TESTE_REPO 'VERSAO') -Value 'sujo' }
if (($env:TESTE_FALHA -split ',') -contains "${Id}:$v") { Write-Host "falhou de proposito"; exit 1 }
exit 0
"""


def git(d, *args):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(d), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(d, versao):
    (Path(d) / 'VERSAO').write_text(versao + '\n', encoding='utf-8')
    git(d, 'add', 'VERSAO')
    git(d, 'commit', '-m', versao)
    git(d, 'push', 'origin', 'main')
    return git(d, 'rev-parse', 'HEAD')


class TestVoltarAutomatico(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        origin, autor, self.d = base / 'origin.git', base / 'autor', base / 'servidor'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(origin)], check=True)
        subprocess.run(['git', 'clone', '-q', str(origin), str(autor)], check=True, capture_output=True)
        git(autor, 'checkout', '-q', '-b', 'main')
        self.antiga = commit(autor, 'antiga')
        subprocess.run(['git', 'clone', '-q', str(origin), str(self.d)], check=True, capture_output=True)
        self.nova = commit(autor, 'nova')

        scripts = base / 'scripts'
        scripts.mkdir()
        (scripts / 'preparar-servico.ps1').write_text(PREPARAR, encoding='utf-8')
        self.chamadas = base / 'chamadas.txt'
        self.servicos = [{'id': 'svc-a', 'nome': 'Sistema A', 'repo': REPO, 'tipo': 'python', 'porta': 1},
                         {'id': 'svc-b', 'nome': 'Sistema B', 'repo': REPO, 'tipo': 'python', 'porta': 2}]
        self.log = base / 'tarefa.log'
        env = {'TESTE_REPO': str(self.d), 'TESTE_CHAMADAS': str(self.chamadas), 'TESTE_FALHA': ''}
        for p in (mock.patch.dict(os.environ, env),
                  mock.patch.object(config, 'SCRIPTS_DIR', scripts),
                  mock.patch.object(config, 'repo_dir', lambda r: self.d),
                  mock.patch.object(config, 'repos', lambda: {REPO: self.servicos}),
                  mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'),
                  mock.patch.object(acoes, 'estado_servico', lambda s: 'running'),
                  mock.patch.object(acoes, 'porta_aberta', lambda porta: True)):
            p.start()
            self.addCleanup(p.stop)

    def rodar(self, falha='', sujar=False):
        os.environ['TESTE_FALHA'] = falha
        if sujar:
            os.environ['TESTE_SUJAR'] = '1'
        t = {'id': 't', 'titulo': 'Atualizar', 'meta': {}}
        ctx = tarefas.Contexto(t, self.log)
        try:
            resultado, erro = acoes.atualizar_repo(REPO, 'token')(ctx), None
        except tarefas.Falha as e:
            resultado, erro = None, str(e)
        chamadas = self.chamadas.read_text(encoding='utf-8').split('\n') if self.chamadas.exists() else []
        return resultado, erro, t['meta'], [c for c in chamadas if c]

    def head(self):
        return git(self.d, 'rev-parse', 'HEAD')

    def test_sucesso_nada_muda(self):
        resultado, erro, meta, chamadas = self.rodar()
        self.assertIsNone(erro)
        self.assertEqual(resultado, f'{REPO} em {self.nova[:7]}; reinstalados: svc-a, svc-b.')
        self.assertEqual(chamadas, ['svc-a nova', 'svc-b nova'])
        self.assertEqual(self.head(), self.nova)
        self.assertEqual((meta['antes'], meta['depois']), (self.antiga, self.nova))
        self.assertNotIn('voltou_automatico', meta)
        self.assertNotIn('voltou_para', meta)

    def test_falha_na_versao_nova_volta_e_reinstala_todos(self):
        _, erro, meta, chamadas = self.rodar(falha='svc-b:nova')
        self.assertEqual(self.head(), self.antiga)
        # svc-a já tinha subido na nova, mas é reinstalado na antiga também.
        self.assertEqual(chamadas, ['svc-a nova', 'svc-b nova', 'svc-a antiga', 'svc-b antiga'])
        self.assertTrue(erro.startswith(f'Falhou e voltou para {self.antiga[:7]}: '), erro)
        self.assertIn('svc-b', erro)
        self.assertNotIn('Voltar versão', erro)  # a dica de voltar à mão não faz sentido aqui
        self.assertIs(meta['voltou_automatico'], True)
        self.assertEqual(meta['voltou_para'], self.antiga)
        self.assertEqual(meta['versao_nova'], self.nova)
        self.assertEqual(meta['depois'], self.antiga)  # o código ficou na versão anterior
        self.assertEqual(meta['falha_atualizacao']['servico'], 'svc-b')

    def test_falha_tambem_na_volta_sem_laco(self):
        _, erro, meta, chamadas = self.rodar(falha='svc-a:nova,svc-a:antiga')
        # svc-a falha na nova (svc-b nem chega a rodar nela), volta, e as duas reinstalações rodam uma vez só.
        self.assertEqual(chamadas, ['svc-a nova', 'svc-a antiga', 'svc-b antiga'])
        self.assertEqual(self.head(), self.antiga)
        self.assertTrue(erro.startswith(f'Atualização falhou e a volta para {self.antiga[:7]} também — '
                                        'Sistema A está rodando'), erro)
        self.assertIs(meta['voltou_automatico'], False)
        self.assertEqual([f['servico'] for f in meta['falha_volta']], ['svc-a'])

    def test_git_reset_falha_mantem_codigo_novo(self):
        _, erro, meta, chamadas = self.rodar(falha='svc-a:nova', sujar=True)
        self.assertEqual(chamadas, ['svc-a nova'])
        self.assertEqual(self.head(), self.nova)
        self.assertIn('e a volta também: git reset --keep', erro)
        self.assertIs(meta['voltou_automatico'], False)
        self.assertNotIn('voltou_para', meta)  # "Voltar versão" à mão continua oferecido

    def test_infra_sem_volta_automatica(self):
        with mock.patch.object(config, 'INFRA_REPO', REPO):
            _, erro, meta, chamadas = self.rodar(falha='svc-a:nova')
        self.assertEqual(chamadas, ['svc-a nova'])
        self.assertEqual(self.head(), self.nova)
        self.assertIn('Voltar versão', erro)
        self.assertNotIn('voltou_automatico', meta)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response({'/ok': 200, '/quebrado': 500}.get(self.path, 404))
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *a):
        pass


class TestConferirHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def ctx(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tarefas.Contexto({'id': 't', 'titulo': 'x', 'meta': {}}, Path(tmp.name) / 't.log')

    def s(self, caminho):
        return {'id': 'x', 'nome': 'X', 'porta': self.srv.server_address[1], 'health': {'caminho': caminho}}

    def test_ok(self):
        acoes._conferir_http(self.ctx(), self.s('/ok'), 'producao', espera=0)

    def test_500_falha(self):
        with self.assertRaises(tarefas.Falha) as cm:
            acoes._conferir_http(self.ctx(), self.s('/quebrado'), 'producao', espera=0.2, pausa=0.1)
        self.assertIn('devolveu 500', str(cm.exception))

    def test_sem_health_nao_confere(self):
        with mock.patch.object(acoes, 'checar_http', side_effect=AssertionError('checou')):
            acoes._conferir_http(self.ctx(), {'id': 'x', 'nome': 'X', 'porta': 1}, 'producao')


class TestRotaVoltar(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess)
            sess['csrf'] = 'tok'
        fila = painel.fila
        antigas = dict(fila._tarefas)
        self.addCleanup(lambda: (fila._tarefas.clear(), fila._tarefas.update(antigas)))

    def pedir(self, meta):
        tid = '20260924-000000-beef'
        painel.fila._tarefas[tid] = {'id': tid, 'tipo': 'atualizar', 'titulo': 't', 'alvos': ['repo:cadastro-nf'],
                                     'status': 'erro', 'meta': meta}
        with mock.patch.object(painel, '_enfileirar', return_value=({'ok': True}, 202)):
            return self.c.post('/api/repos/cadastro-nf/voltar', json={'tarefa': tid}, headers={'X-CSRF-Token': 'tok'})

    def test_ja_voltou_sozinha_da_400(self):
        r = self.pedir({'antes': 'a' * 40, 'depois': 'a' * 40, 'voltou_para': 'a' * 40, 'voltou_automatico': True})
        self.assertEqual(r.status_code, 400)

    def test_volta_falhou_no_git_continua_oferecida(self):
        self.assertEqual(self.pedir({'antes': 'a' * 40, 'depois': 'b' * 40, 'voltou_automatico': False}).status_code, 202)


if __name__ == '__main__':
    unittest.main()
