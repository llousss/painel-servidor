"""Deploy seguro: homologação só com env_teste, "Voltar" depois de
"Publicar", tarefa interrompida com meta guardada e "Refazer", serviço parado de propósito continua
parado, e estados da homologação que ficavam presos.

Nada toca serviço real: repositório git local como "origin" e preparar-servico.ps1 trocado por um script
de teste que só anota a chamada.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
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
import homologacao  # noqa: E402
import tarefas  # noqa: E402

REPO = 'repo-teste'
# Anota "<id> <versão> <NaoIniciar>" e falha quando "<id>:<versão>" está em TESTE_FALHA.
PREPARAR = r"""param([string]$Id, [string]$Modo, [string]$Instancia, [switch]$NaoIniciar)
$v = (Get-Content (Join-Path $env:TESTE_REPO 'VERSAO') -Raw).Trim()
Add-Content -Path $env:TESTE_CHAMADAS -Value "$Id $v $(if ($NaoIniciar) { 'parado' } else { 'inicia' })"
if (($env:TESTE_FALHA -split ',') -contains "${Id}:$v") { Write-Host "falhou de proposito"; exit 1 }
exit 0
"""


def git(d, *args):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(d), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(d, versao):
    (Path(d) / 'VERSAO').write_text(versao + '\n', encoding='utf-8')
    git(d, 'add', 'VERSAO')
    git(d, 'commit', '-qm', versao)
    git(d, 'push', '-q', 'origin', 'main')
    return git(d, 'rev-parse', 'HEAD')


def ctx_teste(arq, meta=None):
    t = {'id': 'tarefa-teste', 'titulo': 'Teste', 'meta': dict(meta or {})}
    return tarefas.Contexto(t, arq), t


class Raiz(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': str(self.raiz)})
        p.start()
        self.addCleanup(p.stop)


class TestMetaGuardadaNaInterrupcao(Raiz):
    def test_meta_gravada_durante_a_tarefa_sobrevive_ao_reinicio(self):
        pasta = self.raiz / 'tarefas'
        fila = tarefas.Fila(pasta)
        fila.iniciar()
        anotou, segurar = threading.Event(), threading.Event()

        def executar(ctx):
            ctx.meta['antes'] = 'a' * 40
            ctx.meta.update(depois='b' * 40, parados=['svc-b'])
            anotou.set()
            segurar.wait(10)  # "o painel cai aqui"
            return 'não chega'

        t = fila.enfileirar('atualizar', 'Atualizar repo', ['repo:x'], executar, meta={'por': 'ana'})
        self.assertTrue(anotou.wait(10))
        # Outro painel lendo a mesma pasta = o painel depois do reinício.
        depois = tarefas.Fila(pasta)
        segurar.set()
        r = depois.obter(t['id'])
        self.assertEqual(r['status'], 'interrompida')
        self.assertEqual(r['meta'], {'por': 'ana', 'antes': 'a' * 40, 'depois': 'b' * 40, 'parados': ['svc-b']})
        self.assertEqual(depois.interrompidas, [t['id']])
        json.dumps(r)  # a meta continua serializável (MetaViva é um dict)
        # A primeira fila ainda termina a tarefa e grava na pasta: espera, senão a limpeza da pasta temporária
        # encontra arquivo sendo escrito ("A pasta não está vazia").
        for _ in range(100):
            if fila.obter(t['id'])['status'] not in ('fila', 'rodando'):
                break
            time.sleep(0.1)
        time.sleep(0.2)


class TestHomologacaoSoComEnvTeste(Raiz):
    def test_motivo_e_elegiveis(self):
        com = {'id': 'a', 'nome': 'A', 'repo': 'r', 'porta': 1, 'porta_teste': 2, 'env_teste': {'DRY_RUN': '1'}}
        vazio = {'id': 'b', 'nome': 'B', 'repo': 'r', 'porta': 1, 'porta_teste': 2, 'env_teste': {}}
        so_le = {'id': 'c', 'nome': 'C', 'repo': 'r', 'porta': 1, 'porta_teste': 2, 'seguro_em_teste': True}
        sem = {'id': 'd', 'nome': 'D', 'repo': 'r', 'porta': 1, 'porta_teste': 2}
        sem_porta = {'id': 'e', 'nome': 'E', 'repo': 'r', 'porta': 1, 'env_teste': {}}
        for s in (com, vazio, so_le):
            self.assertIsNone(homologacao.motivo_sem_teste(s), s['id'])
        self.assertIn('env_teste', homologacao.motivo_sem_teste(sem))
        self.assertIn('porta de teste', homologacao.motivo_sem_teste(sem_porta))
        todos = [com, vazio, so_le, sem, sem_porta]
        with mock.patch.object(config, 'repos', lambda: {'r': todos}), \
                mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'):
            self.assertEqual([s['id'] for s in homologacao.elegiveis('r')], ['a', 'b', 'c'])
            self.assertEqual([s['id'] for s, _ in homologacao.bloqueados('r')], ['d', 'e'])

    def test_servicos_json_real_bloqueia_quem_nao_tem_env_teste(self):
        """Pela configuração de produção: quem não tem env_teste não entra (antes rodava com o .env real)."""
        dados = json.loads((Path(__file__).resolve().parent.parent / 'servicos.json').read_text(encoding='utf-8'))
        for s in dados['servicos']:
            if s.get('painel'):
                continue
            motivo = homologacao.motivo_sem_teste(s)
            if 'env_teste' in s and (s.get('porta_teste') or not s.get('porta')):
                self.assertIsNone(motivo, s['id'])
            elif not s.get('seguro_em_teste'):
                self.assertIsNotNone(motivo, s['id'])

    def test_rota_recusa_antes_de_enfileirar(self):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'
        svcs = [{'id': 'x', 'nome': 'Sistema X', 'repo': 'rx', 'porta': 1, 'porta_teste': 2}]
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'tok'}), \
                mock.patch.object(config, 'repos', lambda: {'rx': svcs}), \
                mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'), \
                mock.patch.object(painel.fila, 'enfileirar') as enf:
            r = c.post('/api/repos/rx/homologar', headers={'X-CSRF-Token': 'tok'}, json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn('env_teste', r.get_json()['erro'])
        enf.assert_not_called()


class TestEstadosPresosDaHomologacao(Raiz):
    def test_preparando_sem_tarefa_vira_falhou(self):
        config.gravar_json(homologacao.caminho(), {
            'r1': {'sha': 'a' * 40, 'situacao': 'preparando', 'tarefa': 't1'},
            'r2': {'sha': 'b' * 40, 'situacao': 'preparando', 'tarefa': 't2'},
            'r3': {'sha': 'c' * 40, 'situacao': 'pronto', 'tarefa': 't3'}})
        self.assertEqual(homologacao.reconciliar(lambda tid: tid == 't2'), ['r1'])
        h = homologacao.carregar()
        self.assertEqual((h['r1']['situacao'], h['r2']['situacao'], h['r3']['situacao']), ('falhou', 'preparando', 'pronto'))
        self.assertIn('reiniciado', h['r1']['erro'])

    def test_testar_de_novo_depois_de_falhar_pega_o_commit_novo(self):
        snap = {'versoes': {'r1': {'remoto_sha': 'n' * 40}}}
        with mock.patch.object(painel.mon, 'instantaneo', return_value=snap):
            config.gravar_json(homologacao.caminho(), {'r1': {'sha': 'v' * 40, 'situacao': 'pronto'}})
            self.assertEqual(painel._sha_para_testar('r1'), 'v' * 40)  # pronto: o mesmo commit testado
            config.gravar_json(homologacao.caminho(), {'r1': {'sha': 'v' * 40, 'situacao': 'falhou'}})
            self.assertEqual(painel._sha_para_testar('r1'), 'n' * 40)  # falhou: o último do GitHub
            config.gravar_json(homologacao.caminho(), {})
            self.assertEqual(painel._sha_para_testar('r1'), 'n' * 40)

    def test_publicar_que_falha_nao_fica_pronto(self):
        config.gravar_json(homologacao.caminho(), {'r1': {'sha': 'a' * 40, 'curto': 'aaaaaaa', 'situacao': 'pronto',
                                                          'servicos': ['x']}})
        ctx, _ = ctx_teste(self.raiz / 'p.log')

        def atualizou_e_voltou(ctx, *a, **k):
            ctx.meta['depois'] = 'b' * 40
            raise tarefas.Falha('Falhou e voltou para 1234567: x')
        with mock.patch.object(config, 'repo_dir', lambda r: self.raiz), \
                mock.patch.object(acoes, '_atualizar', side_effect=atualizou_e_voltou), \
                mock.patch.object(homologacao, '_remover') as remover, \
                self.assertRaises(tarefas.Falha):
            homologacao.publicar('r1', None)(ctx)
        h = homologacao.carregar()['r1']
        self.assertEqual(h['situacao'], 'falhou')
        self.assertIn('A publicação falhou', h['erro'])
        remover.assert_not_called()  # o teste continua no ar para investigar

    def test_publicar_que_falha_antes_de_mexer_continua_pronto(self):
        config.gravar_json(homologacao.caminho(), {'r1': {'sha': 'a' * 40, 'situacao': 'pronto', 'servicos': ['x']}})
        ctx, _ = ctx_teste(self.raiz / 'p.log')
        with mock.patch.object(config, 'repo_dir', lambda r: self.raiz), \
                mock.patch.object(acoes, '_atualizar', side_effect=tarefas.Falha('Não foi possível buscar no GitHub')), \
                self.assertRaises(tarefas.Falha):
            homologacao.publicar('r1', None)(ctx)
        h = homologacao.carregar()['r1']
        self.assertEqual(h['situacao'], 'pronto')
        self.assertIn('antes de mexer', h['erro'])

    def test_parado_pelo_painel(self):
        tarefas_ = [{'tipo': 'parar', 'status': 'ok', 'alvos': ['servico:x']}]
        with mock.patch.object(painel.fila, 'listar', lambda limite=100, filtro=None: [t for t in tarefas_ if filtro(t)][:limite]):
            self.assertTrue(painel._parado_pelo_painel('x'))
            tarefas_.insert(0, {'tipo': 'iniciar', 'status': 'ok', 'alvos': ['servico:x']})
            self.assertFalse(painel._parado_pelo_painel('x'))
            self.assertFalse(painel._parado_pelo_painel('y'))


class TestDeployComRepositorio(Raiz):
    """Atualizar/voltar/publicar de verdade num clone local, com o preparar-servico.ps1 de mentira."""

    def setUp(self):
        super().setUp()
        base = self.raiz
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
        self.estados = {'svc-a': 'running', 'svc-b': 'running'}
        env = {'TESTE_REPO': str(self.d), 'TESTE_CHAMADAS': str(self.chamadas), 'TESTE_FALHA': ''}
        for p in (mock.patch.dict(os.environ, env),
                  mock.patch.object(config, 'SCRIPTS_DIR', scripts),
                  mock.patch.object(config, 'repo_dir', lambda r: self.d),
                  mock.patch.object(config, 'repos', lambda: {REPO: self.servicos}),
                  mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'),
                  mock.patch.object(acoes, 'estado_servico', lambda s: self.estados[s['id']]),
                  mock.patch.object(acoes, 'porta_aberta', lambda porta: True),
                  mock.patch.object(acoes, 'foi_parado_pelo_painel', lambda sid: self.estados[sid] == 'stopped')):
            p.start()
            self.addCleanup(p.stop)

    def chamadas_ps(self):
        return [c for c in self.chamadas.read_text(encoding='utf-8').splitlines() if c] if self.chamadas.exists() else []

    def head(self):
        return git(self.d, 'rev-parse', 'HEAD')

    def test_parado_de_proposito_continua_parado(self):
        self.estados['svc-b'] = 'stopped'
        ctx, t = ctx_teste(self.raiz / 't.log')
        r = acoes.atualizar_repo(REPO, None)(ctx)
        self.assertEqual(self.chamadas_ps(), ['svc-a nova inicia', 'svc-b nova parado'])
        self.assertEqual(t['meta']['parados'], ['svc-b'])
        self.assertIn('Continua parado, como estava: svc-b', r)

    def test_parado_que_caiu_sozinho_e_iniciado(self):
        self.estados['svc-b'] = 'stopped'
        with mock.patch.object(acoes, 'foi_parado_pelo_painel', lambda sid: False):
            acoes.atualizar_repo(REPO, None)(ctx_teste(self.raiz / 't.log')[0])
        self.assertEqual(self.chamadas_ps(), ['svc-a nova inicia', 'svc-b nova inicia'])

    def test_voltar_mantem_parado(self):
        acoes.atualizar_repo(REPO, None)(ctx_teste(self.raiz / 't.log')[0])
        self.estados['svc-a'] = 'stopped'
        ctx, t = ctx_teste(self.raiz / 'v.log')
        acoes.voltar_versao(REPO, self.antiga)(ctx)
        self.assertEqual(self.chamadas_ps()[-2:], ['svc-a antiga parado', 'svc-b antiga inicia'])

    def test_refazer_depois_do_merge_reinstala(self):
        # A original caiu depois do merge: o código já está na nova, mas nada foi reinstalado.
        git(self.d, 'fetch', '-q', 'origin')
        git(self.d, 'merge', '-q', '--ff-only', self.nova)
        ctx, t = ctx_teste(self.raiz / 'r.log', meta={'parados': []})
        r = acoes.atualizar_repo(REPO, None, self.nova, refazer_antes=self.antiga)(ctx)
        self.assertIn(self.nova[:7], r)
        self.assertEqual(self.chamadas_ps(), ['svc-a nova inicia', 'svc-b nova inicia'])
        self.assertEqual((t['meta']['antes'], t['meta']['depois']), (self.antiga, self.nova))

    def test_refazer_que_falha_volta_para_a_versao_da_original(self):
        git(self.d, 'fetch', '-q', 'origin')
        git(self.d, 'merge', '-q', '--ff-only', self.nova)
        os.environ['TESTE_FALHA'] = 'svc-b:nova'
        ctx, t = ctx_teste(self.raiz / 'r.log')
        with self.assertRaises(tarefas.Falha):
            acoes.atualizar_repo(REPO, None, self.nova, refazer_antes=self.antiga)(ctx)
        self.assertEqual(self.head(), self.antiga)
        self.assertIs(t['meta']['voltou_automatico'], True)

    def test_refazer_usa_parados_da_original(self):
        # Na original o svc-b estava rodando; depois da queda ele ficou parado só por causa dela.
        self.estados['svc-b'] = 'stopped'
        ctx, _ = ctx_teste(self.raiz / 'r.log', meta={'parados': []})
        acoes.atualizar_repo(REPO, None, self.nova, refazer_antes=self.antiga)(ctx)
        self.assertEqual(self.chamadas_ps(), ['svc-a nova inicia', 'svc-b nova inicia'])

    def test_sem_nada_novo_e_sem_refazer_nao_reinicia(self):
        git(self.d, 'fetch', '-q', 'origin')
        git(self.d, 'merge', '-q', '--ff-only', self.nova)
        r = acoes.atualizar_repo(REPO, None, self.nova)(ctx_teste(self.raiz / 't.log')[0])
        self.assertIn('nada foi reiniciado', r)
        self.assertEqual(self.chamadas_ps(), [])


class TestRotasVoltarERefazer(Raiz):
    def setUp(self):
        super().setUp()
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'
        self.svcs = [{'id': 'x', 'nome': 'Sistema X', 'repo': 'rx', 'porta': 1, 'porta_teste': 2, 'env_teste': {}}]
        self.tarefas = {}
        for p in (mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'tok'}),
                  mock.patch.object(config, 'repos', lambda: {'rx': self.svcs}),
                  mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'),
                  mock.patch.object(painel.fila, 'obter', lambda tid: self.tarefas.get(tid)),
                  mock.patch.object(painel.ci, 'em_cache', return_value=None),
                  mock.patch.object(painel.ci, 'status', return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.enf = mock.patch.object(painel.fila, 'enfileirar', return_value={'id': 'nova', 'titulo': 't', 'status': 'fila'})
        self.enfileirar = self.enf.start()
        self.addCleanup(self.enf.stop)

    def tarefa(self, tid, tipo, status='ok', **meta):
        self.tarefas[tid] = {'id': tid, 'tipo': tipo, 'titulo': tipo, 'alvos': ['repo:rx'], 'status': status, 'meta': meta}

    def post(self, url, **corpo):
        return self.c.post(url, headers={'X-CSRF-Token': 'tok'}, json=corpo)

    def test_voltar_depois_de_publicar(self):
        self.tarefa('p1', 'publicar', antes='a' * 40, depois='b' * 40, homologado='b' * 40)
        with mock.patch.object(acoes, 'voltar_versao') as voltar:
            r = self.post('/api/repos/rx/voltar', tarefa='p1')
        self.assertEqual(r.status_code, 202, r.get_json())
        voltar.assert_called_once_with('rx', 'a' * 40)

    def test_voltar_recusa_tarefa_rodando(self):
        self.tarefa('p1', 'atualizar', status='rodando', antes='a' * 40, depois='b' * 40)
        self.assertEqual(self.post('/api/repos/rx/voltar', tarefa='p1').status_code, 400)

    def test_refazer_so_interrompida(self):
        self.tarefa('t1', 'atualizar', status='erro', antes='a' * 40, depois='b' * 40)
        self.assertEqual(self.post('/api/tarefas/t1/refazer').status_code, 400)
        self.tarefa('t2', 'reiniciar', status='interrompida')
        self.assertEqual(self.post('/api/tarefas/t2/refazer').status_code, 400)
        self.enfileirar.assert_not_called()

    def test_refazer_atualizar_leva_antes_depois_e_parados(self):
        self.tarefa('t1', 'atualizar', status='interrompida', antes='a' * 40, depois='b' * 40, parados=['x'])
        with mock.patch.object(acoes, 'atualizar_repo') as atualizar:
            r = self.post('/api/tarefas/t1/refazer')
        self.assertEqual(r.status_code, 202, r.get_json())
        atualizar.assert_called_once_with('rx', 'tok', 'b' * 40, refazer_antes='a' * 40)
        meta = self.enfileirar.call_args.kwargs['meta']
        self.assertEqual((meta['refaz'], meta['parados']), ('t1', ['x']))

    def test_refazer_voltar_vai_para_a_mesma_versao(self):
        self.tarefa('a1', 'atualizar', antes='a' * 40, depois='b' * 40)
        self.tarefa('v1', 'voltar', status='interrompida', origem='a1')
        with mock.patch.object(acoes, 'voltar_versao') as voltar:
            r = self.post('/api/tarefas/v1/refazer')
        self.assertEqual(r.status_code, 202, r.get_json())
        voltar.assert_called_once_with('rx', 'a' * 40)

    def test_refazer_publicar_exige_teste_pronto_do_mesmo_commit(self):
        self.tarefa('p1', 'publicar', status='interrompida', antes='a' * 40, homologado='b' * 40)
        config.gravar_json(homologacao.caminho(), {'rx': {'sha': 'c' * 40, 'situacao': 'pronto'}})
        self.assertEqual(self.post('/api/tarefas/p1/refazer').status_code, 400)
        config.gravar_json(homologacao.caminho(), {'rx': {'sha': 'b' * 40, 'situacao': 'pronto'}})
        with mock.patch.object(homologacao, 'publicar') as publicar:
            r = self.post('/api/tarefas/p1/refazer')
        self.assertEqual(r.status_code, 202, r.get_json())
        publicar.assert_called_once_with('rx', 'tok', refazer_antes='a' * 40)

    def test_operador_nao_refaz(self):
        with self.c.session_transaction() as sess:
            logar(sess, 'operador')
        self.tarefa('t1', 'atualizar', status='interrompida', antes='a' * 40)
        self.assertEqual(self.post('/api/tarefas/t1/refazer').status_code, 403)


class TestAvisoDeInterrompida(Raiz):
    def test_reinicio_no_meio_vira_aviso(self):
        fila = mock.Mock(interrompidas=['t1', 't2'])
        fila.obter.side_effect = lambda tid: {'t1': {'tipo': 'publicar', 'titulo': 'Publicar rx'},
                                              't2': {'tipo': 'reiniciar', 'titulo': 'Reiniciar X'}}.get(tid)
        with mock.patch.object(painel, 'fila', fila), mock.patch.object(painel.alertas, 'evento') as evento:
            painel._avisar_interrompidas()
        evento.assert_called_once()
        self.assertIn('Publicação interrompida', evento.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
