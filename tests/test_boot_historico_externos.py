"""Resumo do reinício (boots.py), histórico de CPU/memória (historico.py) e sistemas fora do
gerenciador.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import boots  # noqa: E402
import config  # noqa: E402
import historico  # noqa: E402
import monitor  # noqa: E402
import psutil  # noqa: E402

SERVICOS = [{'id': 'web', 'nome': 'Web'}, {'id': 'bot', 'nome': 'Bot'}, {'id': 'rota', 'nome': 'Rota'},
            {'id': 'fora', 'nome': 'Não instalado'}]


def st(estado='running', desde=None, porta=None, porta_ok=None):
    return {'estado': estado, 'desde': desde.isoformat(timespec='seconds') if desde else None,
            'porta': porta, 'porta_ok': porta_ok}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': self.tmp.name})
        p.start()
        self.addCleanup(p.stop)


# --- tarefa 8: reinício das 05:00 ---
class TestBoots(Tmp):
    boot = datetime(2026, 9, 24, 5, 1, 30)

    def estados(self, agora_web_ok=True, rota='stopped'):
        b = self.boot
        return {'web': st(desde=b + timedelta(seconds=40), porta=80, porta_ok=agora_web_ok),
                'bot': st(desde=b + timedelta(seconds=50)),
                'rota': st(rota, desde=b + timedelta(seconds=60) if rota == 'running' else None, porta=8012,
                           porta_ok=True if rota == 'running' else None),
                'fora': {'estado': 'nao_instalado'}}

    def test_todos_voltaram(self):
        b = self.boot
        r = boots.novo(b, b + timedelta(minutes=2))
        self.assertTrue(r['no_horario'])
        # 1ª coleta (2 min depois do boot): bot de pé; web com a porta ainda fechada; rota parada.
        self.assertTrue(boots.atualizar(r, SERVICOS, self.estados(agora_web_ok=False), b + timedelta(minutes=2)))
        self.assertIsNone(r['concluido'])
        self.assertNotIn('fora', r['servicos'])
        self.assertEqual(r['servicos']['bot']['segundos'], 50)  # já de pé: vale o início do processo
        # 3 min: web responde (visto fora antes: vale a hora da coleta); rota sobe.
        boots.atualizar(r, SERVICOS, self.estados(rota='running'), b + timedelta(minutes=3))
        self.assertIsNotNone(r['concluido'])
        res = boots.resumir(r)
        self.assertEqual((res['voltaram'], res['total'], res['maior_segundos']), (3, 3, 180))
        self.assertEqual(res['nao_voltaram'], [])
        self.assertFalse(boots.atualizar(r, SERVICOS, self.estados(), b + timedelta(minutes=4)))  # concluído não muda

    def test_um_nao_voltou(self):
        b = self.boot
        r = boots.novo(b, b + timedelta(minutes=2))
        boots.atualizar(r, SERVICOS, self.estados(), b + timedelta(minutes=2))
        boots.atualizar(r, SERVICOS, self.estados(), b + timedelta(minutes=10))
        self.assertIsNone(r['concluido'])
        boots.atualizar(r, SERVICOS, self.estados(), b + timedelta(minutes=20))
        res = boots.resumir(r)
        self.assertEqual((res['voltaram'], res['total'], res['nao_voltaram']), (2, 3, ['rota']))
        self.assertIsNotNone(res['concluido'])

    def test_visto_fora_e_pronto_depois_da_janela_fica_incerto(self):
        b = self.boot
        r = boots.novo(b, b + timedelta(minutes=2))
        boots.atualizar(r, SERVICOS, self.estados(), b + timedelta(minutes=2))  # rota parada: visto fora
        # Painel ficou fora e só volta a coletar aos 25 min, com a rota já de pé.
        boots.atualizar(r, SERVICOS, self.estados(rota='running'), b + timedelta(minutes=25))
        res = boots.resumir(r)
        self.assertEqual((res['incertos'], res['nao_voltaram'], res['voltaram']), (['rota'], [], 2))

    def test_fora_de_hora_e_reconstruido(self):
        b = datetime(2026, 9, 24, 14, 12)
        self.assertFalse(boots.no_horario(b))
        self.assertTrue(boots.no_horario(datetime(2026, 9, 24, 4, 59)))
        self.assertFalse(boots.no_horario(datetime(2026, 9, 24, 5, 31)))
        self.assertTrue(boots.no_horario(datetime(2026, 9, 24, 7, 5), '07:00'))
        # Painel subiu 3 h depois do boot: usa o início dos processos e conclui depois da tolerância.
        r = boots.novo(b, b + timedelta(hours=3))
        self.assertTrue(r['reconstruido'])
        estados = {'web': st(desde=b + timedelta(minutes=1), porta=80, porta_ok=True),
                   'bot': st(desde=b + timedelta(hours=2)),  # processo de depois da janela
                   'rota': st('stopped', porta=8012)}
        boots.atualizar(r, SERVICOS, estados, b + timedelta(hours=3))
        self.assertIsNone(r['concluido'])  # rota ainda pode estar subindo
        boots.atualizar(r, SERVICOS, estados, b + timedelta(hours=3, seconds=61))
        res = boots.resumir(r)
        self.assertEqual((res['voltaram'], res['incertos'], res['nao_voltaram']), (1, ['bot'], ['rota']))
        self.assertIsNotNone(res['concluido'])
        self.assertEqual(res['primeira_coleta'], (b + timedelta(hours=3)).isoformat())
        self.assertEqual(res['servicos']['bot']['voltou'], (b + timedelta(hours=2)).isoformat())  # "subiu às"

    def servicos_com_painel(self):
        return SERVICOS[:3] + [{'id': 'painel', 'nome': 'Painel gerenciador', 'painel': True}]

    def test_painel_com_porta_fechada_na_primeira_coleta_nao_vira_nao(self):
        # O caso do selo "0/17 — Painel gerenciador não voltou": painel sobe às 08:24 (reconstruído) e
        # a primeira coleta roda antes do serve() abrir a 8099.
        b = self.boot
        agora = b + timedelta(hours=3, minutes=23)
        r = boots.novo(b, agora)
        estados = self.estados(rota='running')
        estados['painel'] = st(desde=agora - timedelta(seconds=2), porta=8099, porta_ok=False)
        boots.atualizar(r, self.servicos_com_painel(), estados, agora)
        boots.atualizar(r, self.servicos_com_painel(), estados, agora + timedelta(seconds=61))
        res = boots.resumir(r)
        self.assertEqual(res['nao_voltaram'], [])
        self.assertEqual(res['servicos']['painel']['estado'], 'incerto')
        self.assertEqual(res['servicos']['painel']['voltou'], estados['painel']['desde'])
        # Boot normal: painel sobe junto (porta fechada na primeira coleta) e conta como voltou.
        r = boots.novo(b, b + timedelta(minutes=1))
        estados['painel'] = st(desde=b + timedelta(seconds=55), porta=8099, porta_ok=False)
        boots.atualizar(r, self.servicos_com_painel(), estados, b + timedelta(minutes=1))
        self.assertEqual(r['servicos']['painel']['estado'], 'ok')
        self.assertEqual(r['servicos']['painel']['segundos'], 55)

    def test_reconstruido_porta_abre_na_segunda_coleta(self):
        b = self.boot
        agora = b + timedelta(hours=2)
        r = boots.novo(b, agora)
        estados = self.estados(agora_web_ok=False, rota='running')
        estados['rota']['desde'] = (agora - timedelta(seconds=3)).isoformat(timespec='seconds')
        estados['rota']['porta_ok'] = False
        boots.atualizar(r, SERVICOS, estados, agora)
        self.assertIsNone(r['concluido'])
        self.assertEqual(r['servicos']['web']['estado'], 'esperando')
        estados['web']['porta_ok'] = estados['rota']['porta_ok'] = True
        boots.atualizar(r, SERVICOS, estados, agora + timedelta(seconds=5))
        res = boots.resumir(r)
        self.assertIsNotNone(res['concluido'])  # ninguém mais esperando
        # web de pé desde o boot (o "visto fora" não conta no reconstruído); rota subiu depois.
        self.assertEqual(res['servicos']['web']['estado'], 'ok')
        self.assertEqual(res['servicos']['web']['segundos'], 40)
        self.assertEqual((res['incertos'], res['nao_voltaram']), (['rota'], []))

    def test_resumir_separa_incertos_de_falhas(self):
        b = self.boot
        r = boots.novo(b, b + timedelta(hours=1))
        estados = {'web': st(desde=b + timedelta(seconds=40), porta=80, porta_ok=True),
                   'bot': st(desde=b + timedelta(minutes=50)), 'rota': st('stopped', porta=8012)}
        boots.atualizar(r, SERVICOS, estados, b + timedelta(hours=1))
        boots.atualizar(r, SERVICOS, estados, b + timedelta(hours=1, minutes=2))
        res = boots.resumir(r)
        self.assertEqual((res['voltaram'], res['total'], res['incertos'], res['nao_voltaram']), (1, 3, ['bot'], ['rota']))
        self.assertEqual(res['esperando'], [])

    def test_reclassifica_registro_antigo_com_painel_nao(self):
        b = self.boot
        servicos = self.servicos_com_painel()
        r = boots.novo(b, b + timedelta(hours=3))
        r['concluido'] = (b + timedelta(hours=3)).isoformat()
        r['servicos'] = {'painel': {'nome': 'Painel gerenciador', 'estado': 'nao', 'voltou': None, 'segundos': None, 'visto_fora': True},
                         'rota': {'nome': 'Rota', 'estado': 'nao', 'voltou': None, 'segundos': None, 'visto_fora': True}}
        estados = {'painel': st(desde=b + timedelta(hours=3), porta=8099, porta_ok=True), 'rota': st('stopped', porta=8012)}
        self.assertTrue(boots.reclassificar(r, servicos, estados))
        res = boots.resumir(r)
        self.assertEqual((res['nao_voltaram'], res['incertos']), (['rota'], ['painel']))  # só o painel muda
        self.assertFalse(boots.reclassificar(r, servicos, estados))
        # Pelo monitor: corrige ao carregar o boots.json e grava.
        agora = datetime.now().replace(microsecond=0)
        boot = agora - timedelta(hours=3)
        r = boots.novo(boot, agora - timedelta(minutes=5))
        r['concluido'] = r['primeira_coleta']
        r['servicos'] = {'painel': {'nome': 'Painel gerenciador', 'estado': 'nao', 'voltou': None, 'segundos': None, 'visto_fora': True}}
        boots.guardar(r)
        with mock.patch.object(config, 'servicos', return_value=servicos[3:]):
            res = monitor.Monitor()._atualizar_boot(boot, {'painel': st(desde=agora - timedelta(minutes=5), porta=8099, porta_ok=True)})
        self.assertEqual(res['nao_voltaram'], [])
        self.assertEqual(boots.carregar()[0]['servicos']['painel']['estado'], 'incerto')

    def test_arquivo_ausente_corrompido_e_limite(self):
        arq = config.dados_dir() / 'boots.json'
        self.assertEqual(boots.carregar(), [])
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text('{isso não é json', encoding='utf-8')
        self.assertEqual(boots.carregar(), [])
        arq.write_text(json.dumps({'boot': 'x'}), encoding='utf-8')
        self.assertEqual(boots.carregar(), [])
        arq.write_text(json.dumps([{'boot': 'lixo', 'servicos': {}}, 3]), encoding='utf-8')
        self.assertEqual(boots.carregar(), [])
        for i in range(35):
            boots.guardar(boots.novo(self.boot - timedelta(days=i), self.boot))
        lista = boots.carregar()
        self.assertEqual(len(lista), 30)
        self.assertEqual(lista[0]['boot'], self.boot.isoformat())
        # Mesmo boot (oscilação de segundos): troca, não duplica.
        r = boots.novo(self.boot + timedelta(seconds=3), self.boot)
        r['concluido'] = 'x'
        boots.guardar(r)
        lista = boots.carregar()
        self.assertEqual(len(lista), 30)
        self.assertEqual(lista[0]['concluido'], 'x')
        self.assertFalse(arq.with_suffix('.tmp').exists())

    def test_monitor_grava_e_sobrevive_a_reinicio_do_painel(self):
        agora = datetime.now().replace(microsecond=0)
        boot = agora - timedelta(minutes=3)
        estados = {'web': st(desde=boot + timedelta(minutes=1), porta=80, porta_ok=False)}
        with mock.patch.object(config, 'servicos', return_value=SERVICOS[:1]):
            mon = monitor.Monitor()
            res = mon._atualizar_boot(boot, estados)
            self.assertEqual(res['esperando'], ['web'])
            self.assertTrue(boots.caminho().exists())
            # Painel reiniciado no meio da janela: retoma o registro (web já tinha sido visto fora).
            mon2 = monitor.Monitor()
            estados['web']['porta_ok'] = True
            res = mon2._atualizar_boot(boot + timedelta(seconds=2), estados)
            self.assertEqual(res['voltaram'], 1)
            self.assertGreater(res['maior_segundos'], 120)  # hora da coleta, não o início do processo
            # boots.json corrompido não derruba a coleta.
            boots.caminho().write_text('lixo', encoding='utf-8')
            self.assertIsNotNone(monitor.Monitor()._atualizar_boot(boot, estados))


# --- tarefa 9: histórico ---
class TestHistorico(Tmp):
    def test_acumulador_media_por_minuto(self):
        a = historico.Acumulador()
        t = 60 * 1000
        self.assertIsNone(a.adicionar(t, {'maquina': (10, 50), 'x': (None, None)}))
        self.assertIsNone(a.adicionar(t + 30, {'maquina': (30, 70)}))
        fechado = a.adicionar(t + 60, {'maquina': (99, 99)})
        self.assertEqual(fechado, [('maquina', 1000, 20.0, 60.0)])

    def test_sete_dias_tamanho_tempo_e_limpeza(self):
        agora = time.time()
        fim = int(agora // 60)
        alvos = ['maquina'] + [f'servico-{i:02d}' for i in range(17)]
        conn = historico.conectar()
        linhas = [(alvo, m, (m % 97) / 1.3, 100 + m % 50) for alvo in alvos for m in range(fim - 7 * 1440 - 30, fim + 1)]
        historico.gravar(conn, linhas)
        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')  # o WAL volta a ser aproveitado; conta só o .db
        tamanho = historico.caminho().stat().st_size / 2**20
        self.assertEqual(historico.limpar(conn, agora), len(alvos) * 30)
        conn.close()
        inicio = time.perf_counter()
        r = historico.consultar('servico-05', 168, agora)
        ms = (time.perf_counter() - inicio) * 1000
        print(f'\n  historico.db com {len(alvos)} alvos x 7 dias: {tamanho:.1f} MB; consulta de 7 dias: {ms:.0f} ms')
        self.assertLess(tamanho, 10)
        self.assertLess(ms, 1000)
        self.assertEqual(r['passo_min'], 14)
        self.assertLessEqual(len(r['pontos']), historico.MAX_PONTOS + 1)
        t, cpu, cpu_max, ram, ram_max = r['pontos'][-1]
        self.assertLessEqual(cpu, cpu_max)
        r24 = historico.consultar('maquina', 24, agora)
        self.assertEqual(r24['passo_min'], 2)
        self.assertEqual(historico.consultar('maquina', 9999, agora)['passo_min'], 14)  # limitado a 168 h
        self.assertEqual(historico.consultar('nao-existe', 24, agora)['pontos'], [])

    def test_sem_arquivo(self):
        self.assertEqual(historico.consultar('maquina', 24)['pontos'], [])
        self.assertFalse(historico.caminho().exists())

    def test_coleta_manda_minuto_para_o_gravador(self):
        mon = monitor.Monitor()
        enviados = []
        mon._gravador.enviar = enviados.append
        resultado = {'a': {'estado': 'running', 'cpu': 2.0, 'ram_mb': 300}, 'b': {'estado': 'stopped', 'cpu': None, 'ram_mb': None}}
        with mock.patch.object(monitor.time, 'time', side_effect=[120.0, 130.0, 185.0]):
            for _ in range(3):
                mon._guardar_historico({'cpu': 10.0, 'ram': 40.0}, resultado)
        self.assertEqual(len(enviados), 1)
        self.assertEqual(sorted(enviados[0]), [('a', 2, 2.0, 300.0), ('maquina', 2, 10.0, 40.0)])


# --- tarefa 10: fora do gerenciador ---
class TestExternos(unittest.TestCase):
    def test_config_ignora_invalidos(self):
        dados = {'servicos': [{'id': 'cadastro-nf'}], 'externos': [
            {'id': 'externo', 'servico_windows': 'ServidorExterno'},
            {'id': 'agenda', 'processo': 'Agenda Updater'},
            {'id': 'cadastro-nf', 'processo': 'x'},             # id de serviço gerenciado
            {'id': 'dois', 'servico_windows': 'a', 'processo': 'b'},
            {'id': 'nenhum'},
            {'id': '../x', 'processo': 'x'},
            'lixo']}
        with mock.patch.object(config, 'carregar', return_value=dados):
            self.assertEqual([e['id'] for e in config.externos()], ['externo', 'agenda'])

    @unittest.skipUnless(sys.platform == 'win32', 'serviços do Windows')
    def test_por_servico_do_windows(self):
        mon = monitor.Monitor()
        r = mon._externo({'id': 'wmi', 'servico_windows': 'Winmgmt'}, set())
        self.assertEqual(r['estado'], 'running')
        self.assertEqual(mon._externo({'id': 'x', 'servico_windows': 'nao-existe-xyz'}, set())['estado'], 'nao_encontrado')

    @unittest.skipUnless(sys.platform == 'win32', 'ping.exe do Windows')
    def test_por_processo_rodando_e_parado(self):
        mon = monitor.Monitor()
        e = {'id': 'ping', 'processo': 'ping', 'portas': [1]}
        antes = mon._externo(e, set())
        self.assertEqual(antes['estado'], 'stopped')
        self.assertEqual(antes['portas'], [])
        proc = subprocess.Popen(['ping', '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL)
        try:
            # Parado há pouco: a busca só roda de novo depois de 30 s.
            self.assertEqual(mon._externo(e, set())['estado'], 'stopped')
            mon._ext_pids['ping'] = ([], 0)
            r = mon._externo(e, set())
            self.assertEqual(r['estado'], 'running')
            self.assertIn(proc.pid, mon._ext_pids['ping'][0])
            self.assertIsNotNone(r['desde'])
            self.assertIsNotNone(r['ram_mb'])
            self.assertEqual(r['portas'], [{'porta': 1, 'ok': False}])
        finally:
            proc.kill()
            proc.wait()
        # Enquanto o Popen segura o handle, o Windows pode manter o ping encerrado na lista de processos (caiu assim no
        # CI em 23/11 e 18/12). Solta o handle e espera o próprio sistema deixar de listá-lo antes de cobrar o monitor.
        pid = proc.pid
        del proc
        fim = time.monotonic() + 10
        while time.monotonic() < fim and any(p.pid == pid for p in psutil.process_iter()):
            time.sleep(0.2)
        # Processo sumiu: busca de novo na hora e não o encontra mais. Outro ping.exe da máquina (o runner do GitHub
        # às vezes tem um rodando) pode aparecer na busca: o estado só tem de ser "parado" se não houver nenhum.
        estado = mon._externo(e, set())['estado']
        achados = mon._ext_pids['ping'][0]
        self.assertNotIn(pid, achados, f'o ping encerrado continua na lista: {achados}')
        outros = [p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower() == 'ping.exe']
        self.assertEqual(estado, 'running' if outros else 'stopped', f'pids achados {achados}, outros ping.exe {outros}')


class TestRotas(Tmp):
    def setUp(self):
        super().setUp()
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess)
            sess['csrf'] = 'tok'
        externos = [{'id': 'servidor-externo', 'nome': 'ServidorExterno', 'servico_windows': 'ServidorExterno', 'observacao': 'Outro fornecedor'}]
        p = mock.patch.object(config, 'externos', return_value=externos)
        p.start()
        self.addCleanup(p.stop)

    def test_historico_valida_alvo_e_horas(self):
        self.assertEqual(self.c.get('/api/historico?alvo=nao-existe').status_code, 404)
        self.assertEqual(self.c.get('/api/historico?alvo=..%2F..%2Fx').status_code, 404)
        self.assertEqual(self.c.get('/api/historico?alvo=servidor-externo').status_code, 404)
        r = self.c.get('/api/historico?alvo=maquina&horas=99999').get_json()
        self.assertEqual((r['horas'], r['pontos']), (168, []))
        self.assertEqual(self.c.get('/api/historico?alvo=cadastro-nf&horas=0').get_json()['horas'], 1)
        self.assertEqual(self.c.get('/api/historico?alvo=cadastro-nf&horas=abc').get_json()['horas'], 24)

    def test_historico_marca_boots(self):
        agora = datetime.now().replace(microsecond=0)
        boots.guardar(boots.novo(agora - timedelta(hours=5), agora))
        boots.guardar(boots.novo(agora - timedelta(hours=50), agora))
        r = self.c.get('/api/historico?alvo=maquina&horas=24').get_json()
        self.assertEqual([m['tipo'] for m in r['marcas']], ['boot'])

    def test_nenhuma_acao_aceita_externo(self):
        h = {'X-CSRF-Token': 'tok'}
        for acao in ('parar', 'iniciar', 'reiniciar'):
            self.assertEqual(self.c.post(f'/api/servicos/servidor-externo/{acao}', headers=h).status_code, 404)
        self.assertEqual(self.c.get('/api/servicos/servidor-externo/logs').status_code, 404)
        self.assertEqual(self.c.post('/api/servicos/servidor-externo/erros/visto', headers=h).status_code, 404)
        self.assertEqual(self.c.get('/api/tarefas?alvo=servico:servidor-externo').status_code, 404)

    def test_estado_lista_externos(self):
        r = self.c.get('/api/estado').get_json()
        self.assertEqual(r['externos'][0]['id'], 'servidor-externo')
        self.assertEqual(r['externos'][0]['observacao'], 'Outro fornecedor')
        self.assertIn('boot_resumo', r)
        self.assertEqual(r['reinicio_diario'], '05:00')


if __name__ == '__main__':
    unittest.main()
