"""Reinícios tirados do wrapper.log do WinSW e o cache do monitor (tarefa 1 de docs/melhorias-painel.md).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

import config  # noqa: E402
import monitor  # noqa: E402

SERVICO = {'id': 'teste', 'nome': 'Teste', 'repo': 'teste', 'porta': 1}


def linha(ts, msg):
    return f"{ts:%Y-%m-%d %H:%M:%S},123 INFO  - {msg}\n"


class FakeWinService:
    def status(self):
        return 'stopped'

    def display_name(self):
        return 'empresa-teste'

    def pid(self):
        return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.caminho = monitor.caminho_wrapper_log(SERVICO)
        self.caminho.parent.mkdir(parents=True)
        self.agora = datetime.now().replace(microsecond=0)
        self.boot = self.agora - timedelta(hours=30)

    def escrever(self, linhas, modo='w'):
        with open(self.caminho, modo, encoding='utf-8') as f:
            f.writelines(linhas)


class TestReinicios(Base):
    def test_manual_automatico_boot_e_janela(self):
        b, a = self.boot, self.agora
        self.escrever([
            linha(b + timedelta(minutes=2), 'Starting WinSW in service mode'),    # boot: não conta
            linha(b + timedelta(minutes=14), 'Starting WinSW in service mode'),   # ainda no boot
            linha(b + timedelta(minutes=16), 'Starting WinSW in service mode'),   # automático, > 24h
            linha(a - timedelta(hours=5), 'Starting WinSW in console mode'),
            linha(a - timedelta(hours=5) + timedelta(seconds=10), 'Starting WinSW in service mode'),  # manual
            linha(a - timedelta(hours=3), 'Starting WinSW in console mode'),
            linha(a - timedelta(hours=3) + timedelta(seconds=90), 'Starting WinSW in service mode'),  # > 60 s: automático
            'linha sem formato do WinSW\n',
            linha(a - timedelta(hours=1), 'Starting WinSW in service mode'),      # automático
        ])
        reinicios = monitor.reinicios_automaticos(self.caminho, self.boot)
        self.assertEqual(reinicios, [b + timedelta(minutes=16),
                                     a - timedelta(hours=3) + timedelta(seconds=90),
                                     a - timedelta(hours=1)])
        r = monitor.resumo_reinicios(reinicios, self.agora)
        self.assertEqual(r['reinicios_24h'], 2)
        self.assertEqual(r['ultimo_reinicio'], (a - timedelta(hours=1)).isoformat(timespec='seconds'))

    def test_janela_anda_sem_reler(self):
        reinicios = [self.agora - timedelta(hours=23)]
        self.assertEqual(monitor.resumo_reinicios(reinicios, self.agora)['reinicios_24h'], 1)
        depois = self.agora + timedelta(hours=2)
        r = monitor.resumo_reinicios(reinicios, depois)
        self.assertEqual(r['reinicios_24h'], 0)
        self.assertIsNotNone(r['ultimo_reinicio'])

    def test_sem_arquivo_e_vazio(self):
        self.assertEqual(monitor.resumo_reinicios(None),
                         {'reinicios_24h': None, 'ultimo_reinicio': None})
        self.assertEqual(monitor.resumo_reinicios([]),
                         {'reinicios_24h': 0, 'ultimo_reinicio': None})


class TestCache(Base):
    def setUp(self):
        super().setUp()
        self.mon = monitor.Monitor()
        self.leituras = 0
        original = monitor.ler_fim

        def contar(*a, **k):
            self.leituras += 1
            return original(*a, **k)
        p = mock.patch.object(monitor, 'ler_fim', side_effect=contar)
        p.start()
        self.addCleanup(p.stop)
        self.escrever([linha(self.agora - timedelta(hours=2), 'Starting WinSW in service mode')])

    def test_nao_rele_sem_mudanca(self):
        self.assertEqual(len(self.mon._inicios_wrapper(SERVICO, self.boot)), 1)
        self.mon._inicios_wrapper(SERVICO, self.boot)
        self.mon._inicios_wrapper(SERVICO, self.boot + timedelta(seconds=2))  # oscilação do boot_time
        self.assertEqual(self.leituras, 1)

    def test_linha_nova_invalida(self):
        self.mon._inicios_wrapper(SERVICO, self.boot)
        self.escrever([linha(self.agora - timedelta(minutes=5), 'Starting WinSW in service mode')], 'a')
        self.assertEqual(len(self.mon._inicios_wrapper(SERVICO, self.boot)), 2)
        self.assertEqual(self.leituras, 2)

    def test_boot_novo_invalida(self):
        self.mon._inicios_wrapper(SERVICO, self.boot)
        # Boot novo logo antes do início: vira início do boot e deixa de contar.
        novo_boot = self.agora - timedelta(hours=2, minutes=5)
        self.assertEqual(self.mon._inicios_wrapper(SERVICO, novo_boot), [])
        self.assertEqual(self.leituras, 2)

    def test_arquivo_apagado(self):
        self.mon._inicios_wrapper(SERVICO, self.boot)
        self.caminho.unlink()
        self.assertIsNone(self.mon._inicios_wrapper(SERVICO, self.boot))
        self.assertNotIn('teste', self.mon._wrapper)

    def test_coletar_duas_vezes_le_uma(self):
        with mock.patch.object(config, 'servicos', return_value=[SERVICO]), \
                mock.patch.object(monitor.psutil, 'win_service_get',
                                  return_value=FakeWinService(), create=True):
            self.mon._coletar()
            self.mon._coletar()
        self.assertEqual(self.leituras, 1)
        r = self.mon.instantaneo()['servicos']['teste']
        self.assertEqual(r['reinicios_24h'], 1)
        self.assertIsNotNone(r['ultimo_reinicio'])


if __name__ == '__main__':
    unittest.main()
