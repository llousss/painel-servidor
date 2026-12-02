"""Checagem HTTP, erros novos no .err.log, download de logs e filtro de tarefas
(tarefas 4, 5 e 6 de docs/melhorias-painel.md).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

# O app cria a fila de tarefas na importação: a raiz falsa precisa existir antes.
_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import config  # noqa: E402
import monitor  # noqa: E402

RAIZ = Path(_TMP.name)


# --- servidor HTTP falso ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/lento':
            time.sleep(2)
        codigo = {'/ok': 200, '/login': 302, '/quebrado': 500, '/lento': 200}.get(self.path, 404)
        self.send_response(codigo)
        if codigo == 302:
            self.send_header('Location', '/outra')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *a):
        pass


class ServidorFalso(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.srv.daemon_threads = True
        cls.porta = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()


class TestChecarHttp(ServidorFalso):
    def test_quatro_estados(self):
        ok = monitor.checar_http(self.porta, '/ok')
        self.assertEqual((ok['status'], ok['ok']), (200, True))
        redir = monitor.checar_http(self.porta, '/login')
        self.assertEqual((redir['status'], redir['ok']), (302, True))  # não segue o redirecionamento
        erro = monitor.checar_http(self.porta, '/quebrado')
        self.assertEqual((erro['status'], erro['ok']), (500, False))
        lento = monitor.checar_http(self.porta, '/lento', timeout=0.5)
        self.assertEqual((lento['status'], lento['ok']), (None, False))
        self.assertIn('não respondeu', lento['erro'])
        self.assertLess(lento['ms'], 1500)

    def test_porta_fechada_nao_vira_erro(self):
        with socket_livre() as porta:
            pass
        r = monitor.checar_http(porta, '/')
        self.assertIsNone(r['ok'])


class socket_livre:
    def __enter__(self):
        import socket
        self.s = socket.socket()
        self.s.bind(('127.0.0.1', 0))
        return self.s.getsockname()[1]

    def __exit__(self, *a):
        self.s.close()


class TestConfigHealth(unittest.TestCase):
    def test_validacao(self):
        self.assertIsNone(monitor.config_health({'id': 'x'}))
        self.assertEqual(monitor.config_health({'health': {}}), {'caminho': '/', 'intervalo': 30})
        self.assertEqual(monitor.config_health({'health': {'caminho': '/a?b=1', 'intervalo': 60}})['intervalo'], 60)
        self.assertEqual(monitor.config_health({'health': {'intervalo': 2}})['intervalo'], 30)  # mínimo 10
        for ruim in ('sem-barra', '//outro-host/', '/a b', '/x\r\nHost: y', 5):
            self.assertIsNone(monitor.config_health({'id': 'x', 'health': {'caminho': ruim}}), ruim)


class TestMonitorHealth(ServidorFalso):
    def servicos(self, caminho):
        return [{'id': 'web', 'nome': 'Web', 'repo': 'web', 'porta': self.porta, 'health': {'caminho': caminho}},
                {'id': 'semhealth', 'nome': 'Sem', 'repo': 'sem', 'porta': self.porta}]

    def rodar(self, caminho, pid=10):
        m = monitor.Monitor()
        st = {'estado': 'running', 'porta_ok': True, 'pid': pid, 'porta': self.porta}
        m._servicos = {'web': dict(st), 'semhealth': dict(st)}
        with mock.patch.object(config, 'servicos', return_value=self.servicos(caminho)):
            m._checar_health()
        return m

    def servico_real(self, m, s, pid=10):
        """Monitor._servico com o serviço do Windows e o processo falsos."""
        class Ws:
            def status(self): return 'running'
            def display_name(self): return 'Empresa - Web'
            def pid(self): return pid

        class Proc:
            pid = 10
            def children(self, recursive=False): return []
            def cpu_percent(self, _): return 0.0
            def memory_info(self): return mock.Mock(rss=0)
            def create_time(self): return 1_780_000_000

        with mock.patch.object(monitor.psutil, 'win_service_get', return_value=Ws()), \
                mock.patch.object(m, '_processo', return_value=Proc()), \
                mock.patch.object(monitor, 'porta_aberta', return_value=True):
            from datetime import datetime
            with self.health_lock(m):
                health = dict(m._health)
            return m._servico(s, set(), datetime(2026, 9, 24, 5), health)

    @staticmethod
    def health_lock(m):
        return m._lock

    def test_resultado_vai_para_o_estado(self):
        for caminho, status, ok in (('/ok', 200, True), ('/login', 302, True), ('/quebrado', 500, False)):
            m = self.rodar(caminho)
            web, sem = self.servicos(caminho)
            r = self.servico_real(m, web)
            self.assertEqual((r['http']['status'], r['http']['ok'], r['http']['caminho']), (status, ok, caminho))
            self.assertIsNone(self.servico_real(m, sem)['http'])  # sem "health": nada muda
            self.assertIsNone(self.servico_real(m, web, pid=99)['http'])  # outro processo: descarta

    def test_respeita_intervalo_e_reinicio(self):
        m = self.rodar('/ok')
        with mock.patch.object(config, 'servicos', return_value=self.servicos('/ok')), \
                mock.patch.object(monitor, 'checar_http', wraps=monitor.checar_http) as chk:
            m._checar_health()
            self.assertEqual(chk.call_count, 0)  # dentro dos 30 s
            m._servicos['web']['pid'] = 11  # processo reiniciou: checa na hora
            m._checar_health()
            self.assertEqual(chk.call_count, 1)

    def test_servico_parado_limpa(self):
        m = self.rodar('/quebrado')
        m._servicos['web']['porta_ok'] = False
        with mock.patch.object(config, 'servicos', return_value=self.servicos('/ok')):
            m._checar_health()
        self.assertNotIn('web', m._health)

    def test_coleta_nao_faz_http(self):
        """A coleta de 5 s só lê o último resultado; o GET roda na thread própria."""
        m = monitor.Monitor()
        with mock.patch.object(monitor, 'checar_http') as chk, \
                mock.patch.object(config, 'servicos', return_value=self.servicos('/lento')), \
                mock.patch.object(monitor.psutil, 'win_service_get', side_effect=monitor.psutil.NoSuchProcess(1)):
            inicio = time.perf_counter()
            m._coletar()
            self.assertLess(time.perf_counter() - inicio, 1)
        chk.assert_not_called()


# --- erros novos no .err.log ---
class TestErrosNovos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.s = {'id': 'bot', 'nome': 'Bot', 'repo': 'bot', 'erros_ignorar': ['DeprecationWarning ERROR']}
        self.arq = monitor.caminho_err_log(self.s)
        self.arq.parent.mkdir(parents=True)
        self.arq.write_text('Traceback antigo (antes do painel ver o processo)\n', encoding='utf-8')
        self.m = monitor.Monitor()
        self.r = {'estado': 'running', 'pid': 10, 'desde': '2026-09-24T05:00:00'}

    def escrever(self, texto):
        with open(self.arq, 'a', encoding='utf-8', newline='\n') as f:
            f.write(texto)
        st = self.arq.stat()
        os.utime(self.arq, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # mtime muda mesmo no mesmo tick

    def ver(self, zerar=False):
        return self.m._erros_novos(self.s, self.r, zerar)

    def test_conta_so_linhas_de_erro_novas(self):
        self.assertEqual(self.ver()['n'], 0)  # o que já estava no arquivo não conta
        self.escrever('INFO:waitress:Serving on http://0.0.0.0:5000\nWARNING: aviso\n')
        self.assertEqual(self.ver()['n'], 0)
        self.escrever('Traceback (most recent call last):\n  File "x.py"\nValueError: ruim\n'
                      'ERROR:root:falhou <script>\nerro ao enviar mensagem\nDeprecationWarning ERROR ignorada\n')
        r = self.ver()
        self.assertEqual(r['n'], 4)  # Traceback, ValueError:, ERROR, erro — a da lista de exceções não
        self.assertEqual(r['ultima'], 'erro ao enviar mensagem')
        self.assertEqual(r['arquivo'], 'empresa-bot.err.log')

    def test_linha_incompleta_conta_depois(self):
        self.ver()
        self.escrever('ERROR sem fim de linha')
        self.assertEqual(self.ver()['n'], 0)
        self.escrever(' ainda\n')
        self.assertEqual(self.ver()['n'], 1)

    def test_sem_mudanca_nao_abre_o_arquivo(self):
        self.ver()
        self.escrever('ERROR x\n')
        self.ver()
        with mock.patch('builtins.open', side_effect=AssertionError('abriu')):
            self.assertEqual(self.ver()['n'], 1)

    def test_ja_vi_e_reinicio_zeram(self):
        self.ver()
        self.escrever('ERROR x\n')
        self.assertEqual(self.ver()['n'], 1)
        self.assertEqual(self.ver(zerar=True)['n'], 0)
        self.escrever('ERROR y\n')
        self.assertEqual(self.ver()['n'], 1)
        self.r = dict(self.r, pid=11)
        self.assertEqual(self.ver()['n'], 0)

    def test_arquivo_rolado(self):
        self.ver()
        self.escrever('x' * 500 + '\n')
        self.ver()
        self.arq.write_text('ERROR no arquivo novo\n', encoding='utf-8')  # WinSW começou outro arquivo
        self.assertEqual(self.ver()['n'], 1)

    def test_parado_ou_sem_arquivo(self):
        self.assertIsNone(self.m._erros_novos(self.s, dict(self.r, estado='stopped')))
        self.arq.unlink()
        self.assertIsNone(self.ver())


# --- rotas ---
class RotasBase(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess)
            sess['csrf'] = 'tok'


class TestBaixarLog(RotasBase):
    def setUp(self):
        super().setUp()
        for sid in ('cadastro-nf', 'rota-backend'):
            d = config.log_dir(config.servico(sid))
            d.mkdir(parents=True, exist_ok=True)
            (d / f'empresa-{sid}.err.log').write_bytes(f'log de {sid}\n'.encode())

    def test_nome_valido_baixa(self):
        r = self.c.get('/api/servicos/cadastro-nf/baixar-log/empresa-cadastro-nf.err.log')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r.headers['Content-Disposition'])
        self.assertIn('cadastro-nf-empresa-cadastro-nf.err.log', r.headers['Content-Disposition'])
        self.assertEqual(r.data, b'log de cadastro-nf\n')
        r.close()

    def test_nomes_invalidos_dao_404(self):
        for nome in ('inventado.log', '..\\..\\painel\\.env', '../../painel/.env', '%2e%2e/%2e%2e/servicos.json',
                     'empresa-rota-backend.err.log', 'C:\\Windows\\win.ini'):
            r = self.c.get(f'/api/servicos/cadastro-nf/baixar-log/{nome}')
            self.assertEqual(r.status_code, 404, nome)
        self.assertEqual(self.c.get('/api/servicos/nao-existe/baixar-log/x.log').status_code, 404)

    def test_exige_login(self):
        with self.c.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.c.get('/api/servicos/cadastro-nf/baixar-log/empresa-cadastro-nf.err.log').status_code, 401)

    def test_erros_visto_exige_csrf(self):
        self.assertEqual(self.c.post('/api/servicos/cadastro-nf/erros/visto').status_code, 403)
        r = self.c.post('/api/servicos/cadastro-nf/erros/visto', headers={'X-CSRF-Token': 'tok'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('cadastro-nf', painel.mon._err_vistos)


class TestFiltroTarefas(RotasBase):
    def setUp(self):
        super().setUp()
        fila = painel.fila
        antigas = dict(fila._tarefas)
        self.addCleanup(lambda: (fila._tarefas.clear(), fila._tarefas.update(antigas)))
        fila._tarefas.clear()
        for i, alvos in enumerate([['servico:cadastro-nf'], ['repo:cadastro-nf'], ['servico:rota-backend'],
                                   ['repo:rota'], ['servico:rota-frontend'], ['build:cadastro-nf-erpweb']]):
            tid = f'20260924-0000{i:02d}-abcd'
            fila._tarefas[tid] = {'id': tid, 'tipo': 'reiniciar', 'titulo': f't{i}', 'alvos': alvos,
                                  'status': 'ok', 'meta': {}}

    def titulos(self, alvo):
        r = self.c.get('/api/tarefas', query_string={'alvo': alvo})
        self.assertEqual(r.status_code, 200)
        return [t['titulo'] for t in r.get_json()['tarefas']]

    def test_filtra_por_sistema_e_repositorio(self):
        self.assertEqual(self.titulos('servico:cadastro-nf,repo:cadastro-nf'), ['t1', 't0'])
        # rota-backend e rota-frontend dividem o repositório "rota": a atualização aparece nos dois.
        self.assertEqual(self.titulos('servico:rota-backend,repo:rota'), ['t3', 't2'])
        self.assertEqual(self.titulos('servico:rota-frontend,repo:rota'), ['t4', 't3'])
        self.assertEqual(len(self.c.get('/api/tarefas').get_json()['tarefas']), 6)  # sem parâmetro: igual

    def test_alvo_invalido(self):
        for alvo in ('', 'cadastro-nf', 'maquina:x', 'servico:../x', 'servico:cadastro-nf,', 'servico:a b'):
            self.assertEqual(self.c.get('/api/tarefas', query_string={'alvo': alvo}).status_code, 400, alvo)
        for alvo in ('servico:nao-existe', 'repo:nao-existe', 'servico:cadastro-nf,repo:nao-existe'):
            self.assertEqual(self.c.get('/api/tarefas', query_string={'alvo': alvo}).status_code, 404, alvo)


if __name__ == '__main__':
    unittest.main()
