"""Confiança na tela: lista única do "Precisa de atenção" (a mesma base dos
alertas por e-mail), ordem por gravidade e auditoria com o resultado final da tarefa.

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

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import alertas  # noqa: E402
import app as painel  # noqa: E402
import atencao  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import config  # noqa: E402
import contas  # noqa: E402

AGORA = datetime(2026, 12, 21, 10, 0, 0)
SERVICOS = [
    {'id': 'crit', 'nome': 'Crítico', 'repo': 'r1', 'porta': 1, 'critico': True},
    {'id': 'comum', 'nome': 'Comum', 'repo': 'r2', 'porta': 2},
    {'id': 'bot', 'nome': 'Bot', 'repo': 'r3'},
]
C = dict(alertas.PADROES)


def snap(**status):
    return {'atualizado': AGORA.isoformat(), 'servicos': status,
            'maquina': {'boot': (AGORA - timedelta(days=2)).isoformat(), 'disco_livre_gb': 50, 'ram': 40},
            'externos': {}, 'boot_resumo': {}}


def conds(sn, extras=(), ocupado=lambda s: False):
    return alertas.condicoes(sn, SERVICOS, [], ocupado, C, AGORA, extras, tela=True)


class TestLista(unittest.TestCase):
    def test_critico_fora_do_ar_vem_antes_do_token(self):
        sn = snap(crit={'estado': 'stopped'}, comum={'estado': 'running', 'porta': 2, 'porta_ok': False})
        tok = ('token-github', alertas.condicao('token', 'erro', 'Token do GitHub não configurado no painel'))
        itens = atencao.montar(conds(sn, [tok]), sn, SERVICOS, {}, {}, [])
        self.assertEqual([i['chave'] for i in itens], ['fora:crit', 'fora:comum', 'token-github'])
        self.assertTrue(itens[0]['critico'] and itens[0]['parado'])
        self.assertFalse(itens[1]['parado'])

    def test_mesma_base_do_email(self):
        """O que a tela mostra de sistema/máquina são exatamente as condições do e-mail."""
        sn = snap(crit={'estado': 'running', 'porta': 1, 'porta_ok': True, 'reinicios_24h': 5,
                        'erros_novos': {'n': 2, 'desde': 'x', 'arquivo': 'app.err.log', 'ultima': 'Traceback'}})
        sn['maquina']['disco_livre_gb'] = 4
        email = conds(sn)
        tela = atencao.montar(email, sn, SERVICOS, {}, {}, [])
        self.assertEqual({i['chave'] for i in tela}, set(email))
        erros = next(i for i in tela if i['tipo'] == 'erros')
        self.assertEqual((erros['id'], erros['arquivo']), ('crit', 'app.err.log'))
        self.assertEqual(tela[0]['chave'], 'disco')  # 4 GB livres = erro, antes dos alertas

    def test_tela_mostra_fora_logo_depois_do_boot(self):
        sn = snap(comum={'estado': 'stopped'})
        sn['maquina']['boot'] = (AGORA - timedelta(minutes=2)).isoformat()
        self.assertNotIn('fora:comum', alertas.condicoes(sn, SERVICOS, [], lambda s: False, C, AGORA))  # e-mail espera
        self.assertIn('fora:comum', conds(sn))  # a tela mostra na hora

    def test_tarefa_rodando_nao_vira_problema(self):
        sn = snap(comum={'estado': 'stopped'})
        self.assertEqual(conds(sn, ocupado=lambda s: s['id'] == 'comum'), {})

    def test_backup_so_local_fica_so_no_email(self):
        extra = ('backup-so-local', alertas.condicao('backup', 'alerta', 'O backup está ficando só no próprio servidor'))
        sn = snap()
        self.assertEqual(atencao.montar(conds(sn, [extra]), sn, SERVICOS, {}, {}, []), [])

    def test_boot_ja_de_volta_vira_alerta(self):
        sn = snap(crit={'estado': 'running', 'porta': 1, 'porta_ok': True})
        sn['boot_resumo'] = {'concluido': True, 'boot': 'b1', 'nao_voltaram': ['crit'], 'no_horario': True}
        itens = atencao.montar(conds(sn), sn, SERVICOS, {}, {}, [])
        boot = next(i for i in itens if i['tipo'] == 'boot')
        self.assertEqual(boot['nivel'], 'alerta')
        self.assertTrue(boot['critico'])

    def test_so_da_tela(self):
        sn = snap(bot={'estado': 'running', 'modo': 'teste', 'porta': None})
        repos = {'r1': {'servicos': ['crit'], 'versao': {'alterado': True}},
                 'r2': {'servicos': ['comum'], 'versao': {'erro_busca': 'rede'}},
                 'r3': {'servicos': ['bot'], 'versao': {}}}
        homolog = {'r2': {'curto': 'abc1234', 'situacao': 'falhou', 'erro': 'caiu', 'servicos': [{'id': 'comum'}]}}
        tarefas = [{'id': 't2', 'tipo': 'atualizar', 'status': 'interrompida', 'alvos': ['repo:r1']},
                   {'id': 't1', 'tipo': 'publicar', 'status': 'interrompida', 'alvos': ['repo:r3']},
                   {'id': 't0', 'tipo': 'descartar', 'status': 'ok', 'alvos': ['repo:r3']}]
        itens = atencao.montar({}, sn, SERVICOS, repos, homolog, tarefas)
        chaves = [i['chave'] for i in itens]
        self.assertEqual(chaves[0], 'interrompida:t2')  # erro em sistema crítico: primeiro
        self.assertIn('interrompida:t1', chaves)  # a última do r3 é a publicação interrompida
        self.assertIn('teste:bot', chaves)
        self.assertIn('alterado:r1', chaves)
        self.assertIn('homologacao:r2', chaves)
        self.assertEqual(next(i for i in itens if i['chave'] == 'busca')['titulo'], 'Não consegui buscar 1 repositório no GitHub')

    def test_interrompida_seguida_de_outra_tarefa_some(self):
        tarefas = [{'id': 't3', 'tipo': 'voltar', 'status': 'ok', 'alvos': ['repo:r1']},
                   {'id': 't2', 'tipo': 'atualizar', 'status': 'interrompida', 'alvos': ['repo:r1']}]
        itens = atencao.so_da_tela(snap(), SERVICOS, {'r1': {'servicos': ['crit'], 'versao': {}}}, {}, tarefas)
        self.assertEqual(itens, [])


class TestRotas(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.c = painel.app.test_client()
        with self.c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'

    def test_estado_traz_a_lista(self):
        sn = snap(comum={'estado': 'stopped'})
        sn.update(versoes={}, busca={}, externos={})
        with mock.patch.object(painel.mon, 'instantaneo', return_value=sn), \
                mock.patch.object(config, 'servicos', lambda: SERVICOS), \
                mock.patch.object(config, 'repos', lambda: {s['repo']: [s] for s in SERVICOS}), \
                mock.patch.object(config, 'externos', lambda: []):
            d = self.c.get('/api/estado').get_json()
        self.assertIn('agora', d)
        self.assertIn('fora:comum', [i['chave'] for i in d['atencao']])

    def test_auditoria_mostra_o_fim_da_tarefa(self):
        t = {'id': '20261221-100000-abcd', 'titulo': 'Reiniciar Comum', 'status': 'erro', 'resultado': 'não subiu',
             'meta': {}}
        contas.registrar('teste-admin', '1.2.3.4', 'api_acao_servico', '/api/servicos/comum/reiniciar',
                         f"sid=comum acao=reiniciar tarefa_criada={t['id']}", 202)
        with mock.patch.object(painel.fila, 'obter', lambda tid: t if tid == t['id'] else None):
            r = self.c.get('/api/auditoria').get_json()['registros']
        reg = next(x for x in r if x['acao'] == 'api_acao_servico')
        self.assertEqual((reg['tarefa']['status'], reg['tarefa']['resultado']), ('erro', 'não subiu'))
        self.assertNotIn('tarefa_criada', reg['detalhe'])

    def test_pedido_que_vira_tarefa_grava_o_id(self):
        s = {'id': 'comum', 'nome': 'Comum', 'repo': 'r2', 'porta': 2}
        with mock.patch.object(config, 'servico', lambda sid: s if sid == 'comum' else None), \
                mock.patch.object(painel.fila, 'enfileirar', return_value={'id': '20261221-100000-beef', 'titulo': 'x'}):
            r = self.c.post('/api/servicos/comum/reiniciar', headers={'X-CSRF-Token': 'tok'}, json={})
        self.assertEqual(r.status_code, 202)
        reg = contas.auditoria(5)[0]
        self.assertIn('tarefa_criada=20261221-100000-beef', reg['detalhe'])


if __name__ == '__main__':
    unittest.main()
