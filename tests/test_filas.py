"""Filas de tarefas: fila própria para iniciar/parar/reiniciar, fila que
não morre com erro de disco, git que não fica pendurado no timeout e "Reiniciar painel" forçado quando uma
tarefa passou do tempo máximo.

Nada toca serviço real, GitHub, banco ou gateway: as tarefas são funções de teste e o reinício do painel é
um mock.

Rodar da raiz do repositório:
    python -m pytest tests -q
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import acoes  # noqa: E402
import agenda as agenda_mod  # noqa: E402
import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import config  # noqa: E402
import git_ops  # noqa: E402
import tarefas  # noqa: E402

H = {'X-CSRF-Token': 'tok'}


class ComFila(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name) / 'tarefas'
        self.fila = tarefas.Fila(self.pasta)
        self.soltar = threading.Event()
        self.addCleanup(self._soltar_e_esperar)  # roda antes de apagar a pasta (addCleanup é LIFO)

    def _soltar_e_esperar(self):
        """Nenhuma thread de teste fica presa nem escrevendo na pasta quando ela é apagada."""
        self.soltar.set()
        limite = time.monotonic() + 10
        for _ in range(2):  # de novo: uma tarefa da fila pode ter começado nesse meio-tempo
            while any(t['status'] == 'rodando' for t in self.fila.listar()) and time.monotonic() < limite:
                time.sleep(0.05)
            time.sleep(0.3)  # o "Fim ..." no log vem depois do status

    def longa(self, comecou=None):
        def executar(ctx):
            if comecou:
                comecou.set()
            self.soltar.wait(30)
            return 'longa terminou'
        return executar

    def esperar(self, tid, status=('ok', 'erro'), segundos=10):
        limite = time.monotonic() + segundos
        while time.monotonic() < limite:
            t = self.fila.obter(tid)
            if t and t['status'] in status:
                return t
            time.sleep(0.05)
        self.fail(f'tarefa {tid} ficou em {self.fila.obter(tid)["status"]}')


class TestFilaRapida(ComFila):
    def test_reiniciar_nao_espera_deploy_longo_de_outro_sistema(self):
        self.fila.iniciar()
        comecou = threading.Event()
        longa = self.fila.enfileirar('atualizar', 'Atualizar repo-a', ['repo:repo-a'], self.longa(comecou))
        self.assertTrue(comecou.wait(10))
        rapida = self.fila.enfileirar('reiniciar', 'Reiniciar B', ['servico:b'], lambda ctx: 'B rodando.',
                                      fila='rapidas', tambem=['repo:repo-b'])
        t = self.esperar(rapida['id'], segundos=5)
        self.assertEqual((t['status'], t['resultado']), ('ok', 'B rodando.'))
        self.assertEqual(self.fila.obter(longa['id'])['status'], 'rodando')

    def test_acao_rapida_nao_convive_com_deploy_do_proprio_repositorio(self):
        # Sem threads: as tarefas ficam "na fila", que também conta como ativa.
        self.fila.enfileirar('atualizar', 'Atualizar repo-a', ['repo:repo-a'], self.longa())
        with self.assertRaises(tarefas.Ocupado):
            self.fila.enfileirar('reiniciar', 'Reiniciar A', ['servico:a'], self.longa(), fila='rapidas',
                                 tambem=['repo:repo-a'])
        # E o contrário: com o reinício ativo, o deploy do repositório espera.
        self.fila.enfileirar('parar', 'Parar B', ['servico:b'], self.longa(), fila='rapidas', tambem=['repo:repo-b'])
        with self.assertRaises(tarefas.Ocupado):
            self.fila.enfileirar('voltar', 'Voltar repo-b', ['repo:repo-b'], self.longa())
        # Homologar/descartar só mexem na cópia de teste: convivem com o reinício da produção.
        self.fila.enfileirar('homologar', 'Testar repo-c', ['repo:repo-c'], self.longa())
        self.fila.enfileirar('reiniciar', 'Reiniciar C', ['servico:c'], self.longa(), fila='rapidas',
                             tambem=['repo:repo-c'])
        # Mesmo alvo continua barrado.
        with self.assertRaises(tarefas.Ocupado):
            self.fila.enfileirar('iniciar', 'Iniciar C', ['servico:c'], self.longa(), fila='rapidas')

    def test_fila_desconhecida_recusa(self):
        with self.assertRaises(ValueError):
            self.fila.enfileirar('x', 'X', ['x'], self.longa(), fila='nao-existe')

    def test_rota_de_servico_usa_a_fila_rapida(self):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess, 'operador')
            sess['csrf'] = 'tok'
        with mock.patch.object(painel.fila, 'enfileirar', return_value={'id': 'x'}) as enf, \
                mock.patch.object(acoes, 'acao_servico', return_value=lambda ctx: None):
            r = c.post('/api/servicos/cadastro-nf/reiniciar', headers=H, json={})
        self.assertEqual(r.status_code, 202, r.get_json())
        kw = enf.call_args.kwargs
        self.assertEqual(kw['fila'], 'rapidas')
        self.assertEqual(kw['tambem'], [f"repo:{config.servico('cadastro-nf')['repo']}"])
        self.assertEqual(enf.call_args.args[2], ['servico:cadastro-nf'])


class TestAlertaSoComTarefaRodando(ComFila):
    def test_na_fila_nao_suprime_rodando_suprime(self):
        ag = agenda_mod.Agenda(mon=None, fila=self.fila, alertas=None)
        s = {'id': 'a', 'repo': 'repo-a'}
        self.fila.enfileirar('reiniciar', 'Reiniciar A', ['servico:a'], self.longa(), fila='rapidas',
                             tambem=['repo:repo-a'])
        self.assertFalse(ag._ocupado(s))  # só na fila: o alerta de fora do ar continua valendo
        self.fila.iniciar()
        self.assertTrue(self.esperar_rodando())
        self.assertTrue(ag._ocupado(s))

    def test_homologar_rodando_nao_suprime(self):
        ag = agenda_mod.Agenda(mon=None, fila=self.fila, alertas=None)
        self.fila.iniciar()
        comecou = threading.Event()
        self.fila.enfileirar('homologar', 'Testar repo-a', ['repo:repo-a'], self.longa(comecou))
        self.assertTrue(comecou.wait(10))
        self.assertFalse(ag._ocupado({'id': 'a', 'repo': 'repo-a'}))

    def esperar_rodando(self):
        limite = time.monotonic() + 10
        while time.monotonic() < limite:
            if any(t['status'] == 'rodando' for t in self.fila.listar()):
                return True
            time.sleep(0.05)
        return False


class TestFilaNaoMorre(ComFila):
    def test_erro_de_disco_ao_gravar_rodando_termina_como_erro_e_a_fila_segue(self):
        original = self.fila._salvar
        falhas = {'n': 0}

        def salvar(t):
            if t['status'] == 'rodando' and not falhas['n']:
                falhas['n'] += 1
                raise OSError(28, 'No space left on device')
            original(t)

        executou = threading.Event()
        with mock.patch.object(self.fila, '_salvar', side_effect=salvar):
            self.fila.iniciar()
            t1 = self.fila.enfileirar('backup', 'Backup', ['backup'], lambda ctx: executou.set(), fila='manutencao')
            r1 = self.esperar(t1['id'])
            self.assertEqual(r1['status'], 'erro')
            self.assertIn('No space left', r1['resultado'])
            self.assertFalse(executou.is_set())  # sem gravar o "rodando", nem começa
            # A thread continua viva: a próxima tarefa da mesma fila roda.
            t2 = self.fila.enfileirar('backup', 'Backup 2', ['backup'], lambda ctx: 'feito', fila='manutencao')
            self.assertEqual(self.esperar(t2['id'])['status'], 'ok')

    def test_erro_de_disco_no_log_e_no_fim_nao_trava_a_tarefa(self):
        original = self.fila._salvar

        def salvar(t):
            if t['status'] in ('ok', 'erro'):
                raise OSError(28, 'No space left on device')
            original(t)

        with mock.patch.object(tarefas.Contexto, 'log', side_effect=OSError(28, 'No space left on device')), \
                mock.patch.object(self.fila, '_salvar', side_effect=salvar):
            self.fila.iniciar()
            t1 = self.fila.enfileirar('conferir', 'Conferir', ['servidor'], lambda ctx: 'ok', fila='manutencao')
            self.assertEqual(self.esperar(t1['id'])['status'], 'ok')
            t2 = self.fila.enfileirar('conferir', 'Conferir 2', ['servidor'], lambda ctx: ctx.falhar('deu ruim'),
                                      fila='manutencao')
            r2 = self.esperar(t2['id'])
            self.assertEqual((r2['status'], r2['resultado']), ('erro', 'deu ruim'))
        self.assertTrue(all(th.is_alive() for th in threading.enumerate() if th.name == 'fila-manutencao'))

    def test_system_exit_dentro_da_tarefa_nao_mata_a_fila(self):
        self.fila.iniciar()
        t1 = self.fila.enfileirar('comando', 'Sai', ['comando:x'], lambda ctx: sys.exit(3), fila='comandos')
        self.assertEqual(self.esperar(t1['id'])['status'], 'erro')
        t2 = self.fila.enfileirar('comando', 'Depois', ['comando:x'], lambda ctx: 'ok', fila='comandos')
        self.assertEqual(self.esperar(t2['id'])['status'], 'ok')


@unittest.skipUnless(os.name == 'nt', 'o problema (e o teste) é do Windows')
class TestGitTimeoutMataArvore(unittest.TestCase):
    """Um neto (como o git-remote-https) que herda o pipe da saída deixava o subprocess.run pendurado."""

    def test_timeout_mata_filho_e_neto(self):
        with tempfile.TemporaryDirectory() as d:
            arq = Path(d) / 'neto.pid'
            script = ('import subprocess, sys, time\n'
                      "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
                      'stdout=sys.stdout, stderr=sys.stderr)\n'
                      f'open({str(arq)!r}, "w").write(str(p.pid))\n'
                      'time.sleep(120)\n')
            inicio = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                git_ops._executar([sys.executable, '-c', script], dict(os.environ), timeout=3)
            self.assertLess(time.monotonic() - inicio, 25)
            neto = int(arq.read_text())
            limite = time.monotonic() + 5
            while psutil.pid_exists(neto) and time.monotonic() < limite:
                time.sleep(0.1)
            vivo = psutil.pid_exists(neto) and psutil.Process(neto).status() != psutil.STATUS_ZOMBIE
            self.assertFalse(vivo, 'o neto continuou vivo')

    def test_git_continua_devolvendo_saida_e_erro(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(git_ops.git(d, '--version').startswith('git version'))
            with self.assertRaises(git_ops.GitErro):
                git_ops.git(d, 'rev-parse', 'HEAD')  # não é repositório


class TestTempoMaximo(unittest.TestCase):
    def test_deploy_conta_por_servico_do_repositorio(self):
        um = {'tipo': 'atualizar', 'alvos': ['repo:r1'], 'status': 'rodando'}
        tres = {'tipo': 'atualizar', 'alvos': ['repo:r3'], 'status': 'rodando'}
        with mock.patch.object(config, 'repos', lambda: {'r1': [{}], 'r3': [{}, {}, {}]}):
            self.assertEqual(tarefas.tempo_maximo(tres) - tarefas.tempo_maximo(um),
                             2 * tarefas.TEMPO_POR_SERVICO['atualizar'])
        self.assertEqual(tarefas.tempo_maximo({'tipo': 'reiniciar', 'alvos': []}), 25 * 60)
        self.assertEqual(tarefas.tempo_maximo({'tipo': 'inventado', 'alvos': []}),
                         tarefas.TEMPO_PADRAO + tarefas.FOLGA)

    def test_vencida(self):
        agora = datetime(2026, 12, 21, 12, 0, 0)
        t = {'tipo': 'reiniciar', 'alvos': ['servico:a'], 'status': 'rodando',
             'inicio': (agora - timedelta(minutes=24)).isoformat(), 'criada': (agora - timedelta(hours=5)).isoformat()}
        self.assertFalse(tarefas.vencida(t, agora))  # rodando conta do início, não de quando entrou
        self.assertTrue(tarefas.vencida(t, agora + timedelta(minutes=2)))
        self.assertFalse(tarefas.vencida({**t, 'status': 'ok'}, agora + timedelta(days=1)))
        na_fila = {**t, 'status': 'fila', 'inicio': None}
        self.assertTrue(tarefas.vencida(na_fila, agora))


class TestReiniciarPainelForcado(ComFila):
    def setUp(self):
        super().setUp()
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'
        patches = [mock.patch.object(painel, 'fila', self.fila),
                   mock.patch.object(acoes, 'rodando_como_servico', return_value=True),
                   mock.patch.object(acoes, 'servico_painel', return_value={'id': 'painel', 'painel': True}),
                   mock.patch.object(acoes, 'reiniciar_painel')]
        for p in patches:
            self.addCleanup(p.stop)
        self.reiniciar = [p.start() for p in patches][-1]

    def rodando(self, tipo='reiniciar', alvo='servico:a', minutos_atras=0):
        comecou = threading.Event()
        t = self.fila.enfileirar(tipo, f'{tipo} {alvo}', [alvo], self.longa(comecou), fila='rapidas'
                                 if tipo == 'reiniciar' else 'servicos')
        self.assertTrue(comecou.wait(10))
        with self.fila._lock:  # "começou há N minutos"
            self.fila._tarefas[t['id']]['inicio'] = (datetime.now() - timedelta(minutes=minutos_atras)).isoformat(
                timespec='seconds')
        return t

    def post(self, corpo):
        return self.c.post('/api/painel/reiniciar', headers=H, json=corpo)

    def test_sem_tarefa_reinicia_direto(self):
        r = self.post({})
        self.assertEqual(r.status_code, 202)
        self.reiniciar.assert_called_once()

    def test_no_prazo_nao_deixa_forcar(self):
        self.fila.iniciar()
        self.rodando(minutos_atras=10)  # reiniciar: máximo 25 min
        r = self.post({})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.get_json()['pode_forcar'])
        r = self.post({'forcar': True, 'confirmacao': 'forçar'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('no prazo', r.get_json()['erro'])
        self.reiniciar.assert_not_called()

    def test_passou_do_tempo_maximo_deixa_forcar_com_confirmacao(self):
        self.fila.iniciar()
        self.rodando(minutos_atras=26)
        r = self.post({})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()['pode_forcar'])
        self.assertTrue(r.get_json()['tarefas'][0]['travada'])
        self.assertEqual(self.post({'forcar': True}).status_code, 400)  # sem digitar
        self.assertEqual(self.post({'forcar': True, 'confirmacao': 'sim'}).status_code, 400)
        self.reiniciar.assert_not_called()
        r = self.post({'forcar': True, 'confirmacao': 'forçar'})
        self.assertEqual(r.status_code, 202)
        self.reiniciar.assert_called_once()

    def test_uma_travada_e_outra_no_prazo_nao_deixa(self):
        self.fila.iniciar()
        self.rodando(minutos_atras=60)
        self.rodando(tipo='atualizar', alvo='repo:repo-x', minutos_atras=5)
        r = self.post({})
        self.assertFalse(r.get_json()['pode_forcar'])
        self.assertEqual(self.post({'forcar': True, 'confirmacao': 'forçar'}).status_code, 409)
        self.reiniciar.assert_not_called()

    def test_so_admin(self):
        self.fila.iniciar()
        self.rodando(minutos_atras=60)
        with self.c.session_transaction() as sess:
            logar(sess, 'operador')
        self.assertEqual(self.post({'forcar': True, 'confirmacao': 'forçar'}).status_code, 403)
        self.reiniciar.assert_not_called()


if __name__ == '__main__':
    unittest.main()
