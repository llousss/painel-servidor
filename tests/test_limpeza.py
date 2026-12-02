"""Limpeza de zips de build e de logs de tarefas (tarefa 2 de docs/melhorias-painel.md).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402

import acoes  # noqa: E402
import config  # noqa: E402
import tarefas  # noqa: E402

BUILD = {'id': 'teste-erpweb', 'nome': 'Teste (ERP web)', 'repo': 'teste'}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': self.tmp.name})
        p.start()
        self.addCleanup(p.stop)


class TestBuilds(Base):
    def setUp(self):
        super().setUp()
        self.pasta = acoes.pasta_builds(BUILD)
        self.pasta.mkdir(parents=True)
        inicio = datetime(2026, 9, 1, 8, 0)
        historico = []
        for i in range(15):  # 0 = mais antigo
            nome = f"{BUILD['id']}-{inicio + timedelta(days=i):%Y%m%d-%H%M}-abc{i:04d}.zip"
            (self.pasta / nome).write_bytes(b'zip')
            historico.insert(0, {'arquivo': nome, 'commit': f'{i:040d}'})
        self.nomes = [h['arquivo'] for h in historico]  # mais novo primeiro, como no historico.json
        acoes._gravar_historico(BUILD, historico)

    def zips(self):
        return sorted(f.name for f in self.pasta.glob('*.zip'))

    def test_guarda_os_10_mais_novos(self):
        apagados = acoes.limpar_builds(BUILD, 10, self.nomes[0], log=lambda _: None)
        self.assertEqual(sorted(apagados), sorted(self.nomes[10:]))
        self.assertEqual(self.zips(), sorted(self.nomes[:10]))
        hist = acoes.historico_builds(BUILD)
        self.assertEqual([h['arquivo'] for h in hist], self.nomes[:10])  # mesma ordem, bate com os arquivos

    def test_nunca_apaga_o_novo(self):
        # Mesmo que o "novo" esteja no fim do histórico (relógio errado, por exemplo), ele fica.
        novo = self.nomes[-1]
        acoes.limpar_builds(BUILD, 3, novo, log=lambda _: None)
        self.assertIn(novo, self.zips())
        self.assertEqual(len(self.zips()), 3)

    def test_orfaos_e_entradas_sem_arquivo(self):
        (self.pasta / f"{BUILD['id']}-20200101-0000-solto00.zip").write_bytes(b'zip')
        (self.pasta / 'outro-build.zip').write_bytes(b'zip')  # fora do padrão <id>-*.zip: não mexe
        (self.pasta / self.nomes[2]).unlink()                 # sumiu do disco: sai do histórico
        acoes.limpar_builds(BUILD, 10, self.nomes[0], log=lambda _: None)
        esperado = [n for n in self.nomes if n != self.nomes[2]][:10]
        self.assertEqual([h['arquivo'] for h in acoes.historico_builds(BUILD)], esperado)
        self.assertEqual(self.zips(), sorted(esperado + ['outro-build.zip']))

    def test_arquivo_travado_fica_no_historico(self):
        travado = self.nomes[12]
        original = Path.unlink

        def unlink(p, *a, **k):
            if p.name == travado:
                raise PermissionError('em uso')
            return original(p, *a, **k)
        mensagens = []
        with mock.patch.object(Path, 'unlink', unlink):
            apagados = acoes.limpar_builds(BUILD, 10, self.nomes[0], log=mensagens.append)
        self.assertNotIn(travado, apagados)
        self.assertIn(travado, [h['arquivo'] for h in acoes.historico_builds(BUILD)])
        self.assertTrue(any(travado in m for m in mensagens))

    def test_download_de_build_apagado_da_404(self):
        acoes.limpar_builds(BUILD, 10, self.nomes[0], log=lambda _: None)
        with mock.patch.dict(os.environ, {'SECRET_KEY': 'teste'}):
            import app as app_mod
        app_mod.app.config['SECRET_KEY'] = 'teste'
        cliente = app_mod.app.test_client()
        with cliente.session_transaction() as s:
            logar(s)
        with mock.patch.object(config, 'build_erp_web', return_value=BUILD):
            with cliente.get(f"/builds/{BUILD['id']}/{self.nomes[0]}") as r:
                self.assertEqual(r.status_code, 200)
            self.assertEqual(cliente.get(f"/builds/{BUILD['id']}/{self.nomes[14]}").status_code, 404)
            r = cliente.get('/api/builds')
            self.assertEqual(r.get_json()['manter'], config.manter_builds())


class TestManterBuilds(unittest.TestCase):
    def test_valores(self):
        for valor, esperado in ((5, 5), (None, 10), (0, 10), ('3', 10), (True, 10)):
            servidor = {} if valor is None else {'manter_builds': valor}
            with mock.patch.object(config, 'carregar', return_value={'servidor': servidor}):
                self.assertEqual(config.manter_builds(), esperado, valor)


class TestLogsTarefas(Base):
    def setUp(self):
        super().setUp()
        self.pasta = self.raiz / 'painel' / 'tarefas'
        self.pasta.mkdir(parents=True)
        inicio = datetime(2026, 9, 1, 8, 0)
        self.ids = [f"{inicio + timedelta(minutes=i):%Y%m%d-%H%M%S}-{i:04x}" for i in range(310)]
        with open(self.pasta / 'tarefas.jsonl', 'w', encoding='utf-8') as f:
            for i, tid in enumerate(self.ids):
                status = 'rodando' if i == 3 else 'ok'  # uma "ativa" antiga: vira interrompida
                f.write(json.dumps({'id': tid, 'tipo': 'iniciar', 'titulo': tid, 'alvos': ['servico:x'],
                                    'status': status, 'meta': {}}) + '\n')
                (self.pasta / f'{tid}.log').write_text('saída', encoding='utf-8')
        velho = time.time() - 40 * 86400
        self.orfao_velho = self.pasta / '20200101-000000-aaaa.log'
        self.orfao_novo = self.pasta / '20260920-000000-bbbb.log'
        self.outro = self.pasta / 'anotacoes.log'  # fora do padrão de id: nunca apagar
        for arq in (self.orfao_velho, self.orfao_novo, self.outro):
            arq.write_text('x', encoding='utf-8')
        os.utime(self.orfao_velho, (velho, velho))
        os.utime(self.outro, (velho, velho))

    def logs(self):
        return {f.name for f in self.pasta.glob('*.log')}

    def test_carregar(self):
        fila = tarefas.Fila(self.pasta)
        self.assertEqual(len(fila.listar(1000)), 300)
        esperado = {f'{tid}.log' for tid in self.ids[10:]} | {self.orfao_novo.name, self.outro.name}
        self.assertEqual(self.logs(), esperado)
        linhas = (self.pasta / 'tarefas.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(linhas), 300)

    def test_enfileirar_descarta_log_e_preserva_ativas(self):
        fila = tarefas.Fila(self.pasta)  # 300 tarefas, nenhuma ativa
        mais_antiga = fila.listar(1000)[-1]['id']
        # Tarefa mais antiga "rodando": não pode sair, sai a seguinte.
        fila._tarefas[mais_antiga]['status'] = 'rodando'
        segunda = list(fila._tarefas)[1]
        t = fila.enfileirar('iniciar', 'nova', ['servico:y'], lambda ctx: None)
        self.assertEqual(len(fila._tarefas), 300)
        self.assertIn(mais_antiga, fila._tarefas)
        self.assertNotIn(segunda, fila._tarefas)
        self.assertTrue((self.pasta / f'{mais_antiga}.log').exists())
        self.assertFalse((self.pasta / f'{segunda}.log').exists())
        self.assertIn(t['id'], fila._tarefas)

    def test_nao_apaga_fora_da_pasta(self):
        fila = tarefas.Fila(self.pasta)
        fora = self.raiz / 'fora.log'
        fora.write_text('x', encoding='utf-8')
        fila._apagar(self.pasta / '..' / 'fora.log')
        self.assertTrue(fora.exists())


if __name__ == '__main__':
    unittest.main()
