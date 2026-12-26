"""DevOps do painel: usuários/perfis/auditoria, alertas por e-mail, backup, disponibilidade e relatório
semanal, CI do GitHub e homologação (deploy em duas etapas).

Nada sai da máquina: o SMTP é sempre simulado (nenhum e-mail de verdade) e a API do GitHub também.
Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import acoes  # noqa: E402
import alertas  # noqa: E402
import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import garantir_usuario, logar  # noqa: E402
import backup  # noqa: E402
import ci  # noqa: E402
import config  # noqa: E402
import contas  # noqa: E402
import historico  # noqa: E402
import homologacao  # noqa: E402
import monitor  # noqa: E402
import notificacoes  # noqa: E402
import relatorio  # noqa: E402
import tarefas  # noqa: E402

SMTP_OK = {'SMTP_HOST': 'smtp.exemplo', 'SMTP_PORTA': '587', 'SMTP_USUARIO': 'alertas@exemplo.com',
           'SMTP_SENHA': 'segredo', 'ALERTA_PARA': 'ti@exemplo.com, outro@exemplo.com'}
SEM_SMTP = {k: '' for k in SMTP_OK}


def git(d, *args):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(d), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def ctx_teste(arq):
    t = {'id': 'tarefa-teste', 'titulo': 'Teste', 'meta': {}}
    return tarefas.Contexto(t, arq), t


class Raiz(unittest.TestCase):
    """Cada teste com uma raiz própria (C:\\Servicos de mentira)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': str(self.raiz)})
        p.start()
        self.addCleanup(p.stop)


# --- usuários, perfis e auditoria ---
class TestContas(Raiz):
    def test_admin_inicial_com_a_senha_antiga(self):
        from werkzeug.security import generate_password_hash
        self.assertTrue(contas.garantir_inicial(generate_password_hash('senha-antiga-123')))
        self.assertFalse(contas.garantir_inicial(generate_password_hash('outra')))  # só sem nenhum usuário
        u = contas.autenticar('ADMIN ', 'senha-antiga-123')
        self.assertEqual((u['login'], u['perfil']), ('admin', 'admin'))
        self.assertIsNone(contas.autenticar('admin', 'errada'))
        self.assertIsNone(contas.autenticar('ninguem', 'senha-antiga-123'))

    def test_validacoes(self):
        for login, nome, perfil, senha in (('A', 'x', 'admin', 's' * 10), ('ok', '', 'admin', 's' * 10),
                                           ('ok', 'x', 'chefe', 's' * 10), ('ok', 'x', 'admin', 'curta')):
            with self.assertRaises(contas.Erro):
                contas.criar(login, nome, perfil, senha)
        contas.criar('maria', 'Maria', 'operador', 's' * 10)
        with self.assertRaises(contas.Erro):
            contas.criar('maria', 'Outra', 'leitura', 's' * 10)

    def test_sempre_sobra_um_admin(self):
        contas.criar('ana', 'Ana', 'admin', 's' * 10)
        with self.assertRaises(contas.Erro):
            contas.alterar('ana', perfil='operador')
        with self.assertRaises(contas.Erro):
            contas.alterar('ana', ativo=False)
        with self.assertRaises(contas.Erro):
            contas.remover('ana')
        contas.criar('bia', 'Bia', 'admin', 's' * 10)
        contas.alterar('ana', perfil='leitura')
        self.assertEqual(contas.obter('ana')['perfil'], 'leitura')

    def test_trocar_senha_muda_versao(self):
        u = contas.criar('ana', 'Ana', 'admin', 's' * 10)
        v = contas.alterar('ana', nome='Ana Paula')['versao']
        self.assertEqual(v, u['versao'])  # nome não derruba sessão
        self.assertGreater(contas.alterar('ana', senha='t' * 10)['versao'], v)
        with self.assertRaises(contas.Erro):
            contas.trocar_propria_senha('ana', 'errada', 'n' * 10)

    def test_auditoria_filtra_e_limpa(self):
        contas.registrar('ana', '1.2.3.4', 'api_atualizar', '/api/repos/x/atualizar', 'repo=x', 202)
        contas.registrar('bia', '1.2.3.5', 'login', status=200)
        self.assertEqual([r['login'] for r in contas.auditoria(login='ana')], ['ana'])
        self.assertEqual(len(contas.auditoria(texto='repo=x')), 1)
        self.assertEqual(len(contas.auditoria(texto='100%_')), 0)
        self.assertEqual(contas.limpar_auditoria(datetime.now() + timedelta(days=contas.DIAS_AUDITORIA + 1)), 2)


class TestPerfisNasRotas(Raiz):
    def cliente(self, perfil):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess, perfil)
            sess['csrf'] = 'tok'
        return c

    def test_leitura_ve_mas_nao_muda(self):
        c = self.cliente('leitura')
        self.assertEqual(c.get('/api/eu').get_json()['perfil'], 'leitura')
        r = c.post('/api/repos/*/verificar', headers={'X-CSRF-Token': 'tok'}, json={})
        self.assertEqual(r.status_code, 403)
        self.assertIn('Operador', r.get_json()['erro'])
        self.assertEqual(c.get('/api/auditoria').status_code, 403)
        neg = contas.auditoria(login='teste-leitura')[0]
        self.assertEqual((neg['acao'], neg['status']), ('api_verificar', 403))

    def test_operador_reinicia_mas_nao_atualiza(self):
        c = self.cliente('operador')
        with mock.patch.object(painel.mon, 'verificar_github'):
            self.assertEqual(c.post('/api/repos/*/verificar', headers={'X-CSRF-Token': 'tok'}, json={}).status_code, 202)
        r = c.post('/api/repos/cadastro-nf/atualizar', headers={'X-CSRF-Token': 'tok'}, json={})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(c.post('/api/contas', headers={'X-CSRF-Token': 'tok'}, json={'acao': 'criar'}).status_code, 403)

    def test_sessao_cai_quando_desativa(self):
        c = self.cliente('operador')
        garantir_usuario('teste-admin', 'admin')
        contas.alterar('teste-operador', ativo=False)
        self.assertEqual(c.get('/api/eu').status_code, 401)

    def test_admin_gerencia_usuarios_e_auditoria_sem_senha(self):
        c = self.cliente('admin')
        r = c.post('/api/contas', headers={'X-CSRF-Token': 'tok'},
                   json={'acao': 'criar', 'login': 'joao', 'nome': 'João', 'perfil': 'leitura', 'senha': 'senha-do-joao'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn('joao', [u['login'] for u in r.get_json()['usuarios']])
        reg = contas.auditoria(login='teste-admin', texto='api_contas_acao')[0]
        self.assertIn('login=joao', reg['detalhe'])
        self.assertNotIn('senha-do-joao', reg['detalhe'])
        r = c.post('/api/contas', headers={'X-CSRF-Token': 'tok'}, json={'acao': 'desativar', 'login': 'teste-admin'})
        self.assertEqual(r.status_code, 400)  # nunca o próprio usuário

    def test_tarefa_guarda_quem_pediu(self):
        c = self.cliente('operador')
        with mock.patch.object(painel.fila, 'enfileirar', return_value={'id': 'x'}) as enf:
            c.post('/api/operacao/backup', headers={'X-CSRF-Token': 'tok'}, json={})
        self.assertEqual(enf.call_args.kwargs['meta']['por'], 'teste-operador')
        self.assertEqual(enf.call_args.kwargs['fila'], 'manutencao')


# --- e-mail e alertas ---
class TestNotificacoes(unittest.TestCase):
    def test_configuracao_aponta_o_que_falta(self):
        with mock.patch.dict(os.environ, SEM_SMTP):
            c = notificacoes.configuracao()
        self.assertFalse(c['configurado'])
        self.assertIn('SMTP_HOST', c['faltando'])
        with mock.patch.dict(os.environ, {**SMTP_OK, 'ALERTA_PARA': 'ti@exemplo.com; sem-arroba'}):
            c = notificacoes.configuracao()
        self.assertEqual(c['invalidos'], ['sem-arroba'])
        self.assertFalse(c['configurado'])

    def test_envia_por_smtp_simulado(self):
        with mock.patch.dict(os.environ, SMTP_OK), mock.patch.object(notificacoes.smtplib, 'SMTP') as smtp:
            notificacoes.enviar('Assunto\r\nBcc: x@y.z', 'texto', '<p>html</p>')
        s = smtp.return_value  # SMTP.__enter__ devolve o próprio objeto
        s.starttls.assert_called_once()
        s.login.assert_called_once_with('alertas@exemplo.com', 'segredo')
        msg = s.send_message.call_args.args[0]
        self.assertEqual(msg['To'], 'ti@exemplo.com, outro@exemplo.com')
        self.assertNotIn('\n', msg['Subject'])
        self.assertIsNone(msg['Bcc'])

    def test_sem_configuracao_nao_tenta(self):
        with mock.patch.dict(os.environ, SEM_SMTP), mock.patch.object(notificacoes.smtplib, 'SMTP') as smtp:
            with self.assertRaises(notificacoes.ErroEnvio):
                notificacoes.enviar('a', 'b')
        smtp.assert_not_called()


def snap(servicos=None, boot=None, **maquina):
    return {'atualizado': 'x', 'servicos': servicos or {}, 'externos': {},
            'maquina': {'boot': (boot or datetime(2026, 10, 1, 5, 0)).isoformat(), 'disco_livre_gb': 50, 'ram': 40, **maquina},
            'boot_resumo': None}


SVC = [{'id': 'a', 'nome': 'Sistema A', 'repo': 'ra'}, {'id': 'b', 'nome': 'Sistema B', 'repo': 'rb', 'critico': True}]


class TestAlertas(Raiz):
    agora = datetime(2026, 10, 14, 10, 0)

    def setUp(self):
        super().setUp()
        # Independe do servicos.json (hoje com "enviar_email": false): envio ligado, salvo onde o teste muda.
        p = mock.patch.object(alertas, 'cfg', lambda: dict(alertas.PADROES))
        p.start()
        self.addCleanup(p.stop)

    def conds(self, servicos, ocupado=lambda s: False, **kw):
        return alertas.condicoes(snap(servicos, **kw), SVC, [], ocupado, alertas.PADROES, self.agora)

    def test_condicoes(self):
        c = self.conds({'a': {'estado': 'stopped'}, 'b': {'estado': 'running', 'porta': 5, 'porta_ok': False}})
        self.assertEqual(set(c), {'fora:a', 'fora:b'})
        self.assertIn('porta 5', c['fora:b']['titulo'])
        self.assertEqual(c['fora:a']['carencia_s'], 180)
        # tarefa rodando no sistema = parada planejada
        self.assertEqual(set(self.conds({'a': {'estado': 'stopped'}}, ocupado=lambda s: s['id'] == 'a')), set())
        # logo depois do boot, quem está fora é assunto do resumo do boot
        self.assertEqual(self.conds({'a': {'estado': 'stopped'}}, boot=self.agora - timedelta(minutes=5)), {})
        c = self.conds({'a': {'estado': 'running', 'porta': 5, 'porta_ok': True, 'http': {'ok': False, 'status': 500, 'caminho': '/'},
                              'erros_novos': {'n': 2, 'desde': 'd1', 'ultima': 'Traceback'}, 'reinicios_24h': 3}}, disco_livre_gb=4, ram=97)
        self.assertEqual(set(c), {'fora:a', 'erros:a:d1', 'instavel:a', 'disco', 'ram'})
        self.assertEqual(c['disco']['nivel'], 'erro')

    def ciclo(self, a, conds, minutos, enviar=None):
        return a.ciclo(conds, self.agora + timedelta(minutes=minutos))

    def test_carencia_lembrete_e_resolvido(self):
        enviados = []
        a = alertas.Alertas(self.raiz / 'alertas.json', enviar=lambda *m: enviados.append(m))
        fora = {'fora:a': alertas.condicao('fora', 'erro', 'Sistema A está parado', '', 180, 6)}
        with mock.patch.dict(os.environ, SMTP_OK):
            self.ciclo(a, fora, 0)
            self.ciclo(a, fora, 2)
            self.assertEqual(enviados, [])  # ainda na carência
            self.ciclo(a, fora, 3)
            self.assertEqual(len(enviados), 1)
            self.assertEqual(enviados[0][0], 'Sistema A está parado')
            self.ciclo(a, fora, 60)
            self.assertEqual(len(enviados), 1)  # sem repetir
            self.ciclo(a, fora, 3 + 6 * 60)
            self.assertTrue(enviados[1][0].startswith('Ainda com problema'))
            self.ciclo(a, {}, 400)
            self.assertTrue(enviados[2][0].startswith('Resolvido: Sistema A'))
            self.assertIn('durou', enviados[2][1])
        # Estado gravado: um painel reiniciado não repete o aviso.
        b = alertas.Alertas(self.raiz / 'alertas.json')
        self.assertEqual(b.ativos, {})
        self.assertEqual([h['aviso'] for h in b.historico], ['problema', 'lembrete', 'resolvido'])

    def test_falha_de_envio_tenta_de_novo_sem_perder(self):
        chamadas = []

        def falha(*m):
            chamadas.append(m)
            if len(chamadas) == 1:
                raise notificacoes.ErroEnvio('sem rede')
        a = alertas.Alertas(self.raiz / 'alertas.json', enviar=falha)
        fora = {'fora:a': alertas.condicao('fora', 'erro', 'Sistema A está parado', resolvido=True)}
        a.evento('erro', 'Backup falhou')
        with mock.patch.dict(os.environ, SMTP_OK):
            self.assertEqual(self.ciclo(a, fora, 0), 'sem rede')
            self.ciclo(a, fora, 5)  # dentro dos 10 min: nem tenta
            self.assertEqual(len(chamadas), 1)
            self.assertIsNone(self.ciclo(a, fora, 11))
        self.assertEqual(len(chamadas), 2)
        self.assertIn('Backup falhou', chamadas[1][1])
        self.assertIn('Sistema A está parado', chamadas[1][1])

    def test_sem_email_configurado_fica_so_no_historico(self):
        a = alertas.Alertas(self.raiz / 'alertas.json', enviar=mock.Mock())
        with mock.patch.dict(os.environ, SEM_SMTP):
            self.assertEqual(a.ciclo({'disco': alertas.condicao('disco', 'alerta', 'Pouco disco')}, self.agora), 'e-mail não configurado')
            self.assertIsNone(a.ciclo({'disco': alertas.condicao('disco', 'alerta', 'Pouco disco')}, self.agora))
        self.assertFalse(a.historico[0]['enviado'])
        self.assertEqual(len(a.historico), 1)

    def test_envio_desligado_no_servicos_json(self):
        enviar = mock.Mock()
        a = alertas.Alertas(self.raiz / 'alertas.json', enviar=enviar)
        with mock.patch.dict(os.environ, SMTP_OK), \
                mock.patch.object(alertas, 'cfg', lambda: dict(alertas.PADROES, enviar_email=False)):
            self.assertEqual(a.ciclo({'disco': alertas.condicao('disco', 'alerta', 'Pouco disco')}, self.agora),
                             'envio por e-mail desligado')
        enviar.assert_not_called()
        self.assertFalse(a.historico[0]['enviado'])

    def test_token_github(self):
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'x', 'GITHUB_TOKEN_EXPIRA': '2026-10-20'}):
            chave, c = alertas.token_github(alertas.PADROES, datetime(2026, 10, 14).date())
            self.assertIn('6 dia', c['titulo'])
            self.assertIsNone(alertas.token_github(alertas.PADROES, datetime(2026, 9, 1).date()))

    def test_tarefa_que_falha_vira_aviso(self):
        with mock.patch.object(painel.alertas, 'evento') as ev, mock.patch.object(painel.mon, 'atualizar_agora'):
            painel._apos_tarefa({'tipo': 'backup', 'status': 'erro', 'titulo': 'Backup diário', 'alvos': ['backup'],
                                 'resultado': 'disco cheio', 'meta': {'por': 'agenda'}})
            painel._apos_tarefa({'tipo': 'reiniciar', 'status': 'erro', 'titulo': 'x', 'alvos': [], 'meta': {}})
        ev.assert_called_once()
        self.assertIn('Backup falhou', ev.call_args.args[1])


# --- backup ---
class TestBackup(Raiz):
    def setUp(self):
        super().setUp()
        self.repo = self.raiz / 'apps' / 'app1'
        self.repo.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        (self.repo / '.gitignore').write_text('.env\n*.db\nuploads/\n.venv/\n*.log\n', encoding='utf-8')
        (self.repo / 'app.py').write_text('print(1)\n', encoding='utf-8')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', 'x')
        (self.repo / '.env').write_text('SENHA=1\n', encoding='utf-8')
        (self.repo / 'uploads').mkdir()
        (self.repo / 'uploads' / 'f.pdf').write_bytes(b'%PDF')
        (self.repo / '.venv' / 'Lib').mkdir(parents=True)
        (self.repo / '.venv' / 'Lib' / 'x.py').write_text('', encoding='utf-8')
        (self.repo / 'saida.log').write_text('log\n', encoding='utf-8')
        (self.repo / 'cache.json').write_text('{}', encoding='utf-8')  # não ignorado e não versionado
        conn = sqlite3.connect(str(self.repo / 'dados.db'))
        conn.execute('CREATE TABLE t (x)')
        conn.execute("INSERT INTO t VALUES ('ok')")
        conn.commit()
        conn.close()
        p = mock.patch.object(config, 'PAINEL_DIR', self.raiz / 'painel-codigo')  # nunca o .env real desta máquina
        p.start()
        self.addCleanup(p.stop)

    def test_o_que_entra(self):
        lista = [p.as_posix() for p in backup.dados_fora_do_git(self.repo, extras=['saida.log'])]
        self.assertEqual(lista, ['.env', 'cache.json', 'dados.db', 'saida.log', 'uploads/f.pdf'])
        self.assertNotIn('saida.log', [p.as_posix() for p in backup.dados_fora_do_git(self.repo)])

    def test_gera_confere_e_acusa_corrupcao(self):
        lista = [(self.repo / r, f'apps/app1/{r.as_posix()}') for r in backup.dados_fora_do_git(self.repo)]
        z = self.raiz / 'b.zip'
        m = backup.gerar_zip(z, lista, log=lambda *_: None)
        self.assertEqual([a['sqlite'] for a in m['arquivos'] if a['nome'].endswith('dados.db')], [True])
        r = backup.testar_zip(z, log=lambda *_: None)
        self.assertTrue(r['ok'], r)
        self.assertEqual((r['arquivos'], r['sqlite_ok']), (4, 1))
        # um arquivo com conteúdo trocado (mesmo nome) é pego pelo SHA-256 do manifesto
        z2 = self.raiz / 'b2.zip'
        with zipfile.ZipFile(z) as a, zipfile.ZipFile(z2, 'w') as b:
            for n in a.namelist():
                b.writestr(n, b'SENHA=2\n' if n.endswith('/.env') else a.read(n))
        r = backup.testar_zip(z2, log=lambda *_: None)
        self.assertFalse(r['ok'])
        self.assertIn('SHA-256', r['erros'][0])

    def test_tarefa_sem_destino_e_retencao(self):
        servicos = [{'id': 'app1', 'nome': 'App 1', 'repo': 'app1', 'copiar_na_troca': ['saida.log']}]
        cfg = dict(backup.PADROES, manter_local=2)
        with mock.patch.object(config, 'servicos', lambda: servicos), mock.patch.object(backup, 'cfg', lambda: cfg):
            nomes = []
            for i in range(3):
                ctx, t = ctx_teste(self.raiz / f't{i}.log')
                with mock.patch.object(backup, 'datetime', wraps=datetime) as dt:
                    dt.now.return_value = datetime(2026, 10, 14, 2, 0, i)
                    self.assertIn('só local', backup.tarefa_backup(automatico=True)(ctx))
                nomes.append(t['meta']['arquivo'])
        restantes = sorted(f.name for f in (self.raiz / 'backup').glob('backup-*.zip'))
        self.assertEqual(restantes, nomes[1:])
        h = backup.historico()
        self.assertEqual(len(h), 3)
        self.assertTrue(h[0]['ok'] and h[0]['teste_local']['ok'])
        with zipfile.ZipFile(self.raiz / 'backup' / nomes[-1]) as z:
            self.assertIn('apps/app1/saida.log', z.namelist())  # extra do servicos.json entra mesmo sendo .log
            self.assertIn('painel/backup/historico.json', z.namelist())

    def test_copia_para_destino_e_confere(self):
        destino = self.raiz / 'nas'
        cfg = dict(backup.PADROES, destino=str(destino))
        destino.mkdir()
        for n in ('backup-20251230-020000.zip', 'backup-20260101-020000.zip', 'LEIA.txt'):  # a mesma semana
            (destino / n).write_bytes(b'x')
        cfg.update(manter=1, manter_semanais=1)
        servicos = [{'id': 'app1', 'nome': 'App 1', 'repo': 'app1'}]
        with mock.patch.object(config, 'servicos', lambda: servicos), mock.patch.object(backup, 'cfg', lambda: cfg):
            ctx, t = ctx_teste(self.raiz / 't.log')
            r = backup.tarefa_backup()(ctx)
            self.assertIn('copiado para', r)
            self.assertEqual(sorted(f.name for f in destino.iterdir()),
                             ['LEIA.txt', 'backup-20260101-020000.zip', t['meta']['arquivo']])
            self.assertTrue((destino / t['meta']['arquivo']).is_file())
            self.assertTrue(backup.historico()[0]['teste']['ok'])
            ctx, _ = ctx_teste(self.raiz / 't2.log')
            self.assertIn('íntegro', backup.tarefa_testar(t['meta']['arquivo'])(ctx))
            self.assertIsNone(backup.localizar('../x.zip'))

    def test_retencao_diaria_e_semanal(self):
        # 60 dias seguidos, limpando a cada dia como em produção (o de hoje acabou de ser copiado)
        nomes, inicio = [], datetime(2026, 10, 1, 2, 0)
        for i in range(60):
            nomes.append(f'backup-{inicio + timedelta(days=i):%Y%m%d-%H%M%S}.zip')
            nomes = sorted(backup._a_guardar(nomes, 7, 4))
        dias = [n[7:15] for n in nomes]
        # último dia: domingo 29/11. Diárias 23 a 29/11; semanais: os quatro domingos anteriores
        self.assertEqual(dias, ['20261101', '20261108', '20261115', '20261122'] + [f'202611{d}' for d in range(23, 30)])
        # dois no mesmo dia contam como um dia: fica o mais novo; sem semanais, só as diárias
        nomes.append('backup-20261129-150000.zip')
        ficam = backup._a_guardar(nomes, 7, 4)
        self.assertEqual(len(ficam), 11)
        self.assertIn('backup-20261129-150000.zip', ficam)
        self.assertNotIn('backup-20261129-020000.zip', ficam)
        self.assertEqual(len(backup._a_guardar(nomes, 7, 0)), 7)

    def test_agenda_e_alertas(self):
        self.assertTrue(backup.devido(datetime(2026, 10, 14, 2, 1), '2026-10-13'))
        self.assertFalse(backup.devido(datetime(2026, 10, 14, 1, 59), '2026-10-13'))
        self.assertFalse(backup.devido(datetime(2026, 10, 14, 3, 0), '2026-10-14'))
        agora = datetime(2026, 10, 14, 12, 0)
        chaves = [c for c, _ in backup.condicoes(agora, agora - timedelta(hours=30))]
        self.assertEqual(chaves, ['backup-atrasado', 'backup-so-local'])
        self.assertNotIn('backup-atrasado', [c for c, _ in backup.condicoes(agora, agora - timedelta(hours=1))])


# --- disponibilidade e relatório ---
class TestDisponibilidade(Raiz):
    def test_acumula_por_minuto_e_consulta(self):
        a = historico.AcumuladorEstados()
        base = datetime(2026, 10, 13, 10, 0).timestamp()
        self.assertIsNone(a.adicionar(base, {'x': (True, 0)}))
        a.adicionar(base + 5, {'x': (False, 2)})
        linhas = a.adicionar(base + 60, {'x': (True, 0)})
        self.assertEqual(linhas, [('x', int(base // 60), 0.5, 2)])
        conn = historico.conectar()
        historico.gravar(conn, linhas, 'estados')
        historico.gravar(conn, [('x', int(base // 60) + 1, 1.0, 0)], 'estados')
        conn.close()
        d = historico.disponibilidade(datetime(2026, 10, 13), datetime(2026, 10, 14))
        self.assertEqual(d['x'], {'minutos': 2, 'ok': 1.5, 'erros': 2})

    def test_monitor_conta_problema(self):
        self.assertEqual(monitor.problema({'estado': 'stopped'}), 'está parado')
        self.assertIsNone(monitor.problema({'estado': 'running', 'porta_ok': True, 'http': {'ok': True}}))
        self.assertIsNone(monitor.problema({'estado': 'nao_instalado'}))

    def test_relatorio(self):
        fim = datetime(2026, 10, 19, 7, 30)
        conn = historico.conectar()
        inicio = int((fim - timedelta(days=7)).timestamp() // 60)
        historico.gravar(conn, [('cadastro-nf', inicio + i, 0.0 if i < 30 else 1.0, 1 if i == 0 else 0) for i in range(600)], 'estados')
        conn.close()
        r = relatorio.gerar(fim)
        hd = next(s for s in r['sistemas'] if s['id'] == 'cadastro-nf')
        self.assertEqual(hd['fora_min'], 30)
        self.assertEqual(hd['erros'], 1)
        self.assertAlmostEqual(hd['disponibilidade'], 95.0)
        self.assertIn('Cadastro de NF: 95,00%', relatorio.texto(r))
        self.assertIn('abaixo de 99%', relatorio.assunto(r))
        self.assertIn('<table', relatorio.html(r))

    def test_relatorio_devido(self):
        seg = datetime(2026, 10, 19, 7, 31)  # segunda
        semana = '%d-%02d' % seg.isocalendar()[:2]
        self.assertTrue(relatorio.devido(seg, '2026-41'))
        self.assertFalse(relatorio.devido(seg, semana))
        self.assertFalse(relatorio.devido(seg.replace(hour=7, minute=0), '2026-41'))
        self.assertTrue(relatorio.devido(seg + timedelta(days=1, hours=-5), '2026-41'))  # painel fora na segunda


# --- CI ---
def run(status='completed', conclusao='success', wf=1, quando='2026-10-14T10:00:00Z'):
    return {'status': status, 'conclusion': conclusao, 'workflow_id': wf, 'name': f'wf{wf}',
            'html_url': f'https://github.com/x/{wf}', 'run_started_at': quando, 'updated_at': quando}


class TestCi(unittest.TestCase):
    def setUp(self):
        ci._cache.clear()

    def test_resumir(self):
        self.assertEqual(ci.resumir([])['estado'], 'sem_ci')
        self.assertEqual(ci.resumir([run()])['estado'], 'sucesso')
        self.assertEqual(ci.resumir([run(), run('in_progress', None, 2)])['estado'], 'rodando')
        r = ci.resumir([run(conclusao='failure', quando='2026-10-14T09:00:00Z'), run(quando='2026-10-14T10:00:00Z')])
        self.assertEqual(r['estado'], 'sucesso')  # rodou de novo e passou: vale a mais recente
        self.assertEqual(ci.resumir([run(), run(conclusao='failure', wf=2)])['estado'], 'falha')
        self.assertEqual(ci.resumir([run(conclusao='cancelled')])['estado'], 'falha')

    def test_cache_e_permissao(self):
        with mock.patch.object(ci, '_get', return_value={'workflow_runs': [run()]}) as get:
            self.assertEqual(ci.status('r', 'abc', 'tok')['estado'], 'sucesso')
            self.assertEqual(ci.status('r', 'abc', 'tok')['estado'], 'sucesso')
        self.assertEqual(get.call_count, 1)  # resultado final fica em cache
        erro = urllib.error.HTTPError('u', 403, 'proibido', {}, None)
        with mock.patch.object(ci, '_get', side_effect=erro):
            self.assertEqual(ci.status('r', 'def', 'tok')['estado'], 'sem_permissao')

    def test_atualizar_bloqueia_ci_vermelho(self):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess, 'admin')
            sess['csrf'] = 'tok'
        snapshot = {'versoes': {'cadastro-nf': {'remoto_sha': 'f' * 40}}}
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'tok'}), \
                mock.patch.object(painel.mon, 'instantaneo', return_value=snapshot), \
                mock.patch.object(ci, 'status', return_value={'estado': 'falha', 'nome': 'testes'}), \
                mock.patch.object(painel.fila, 'enfileirar', return_value={'id': 'x'}) as enf, \
                mock.patch.object(painel.acoes, 'atualizar_repo') as atualizar:
            r = c.post('/api/repos/cadastro-nf/atualizar', headers={'X-CSRF-Token': 'tok'}, json={})
            self.assertEqual(r.status_code, 409)
            self.assertIn('falharam', r.get_json()['erro'])
            enf.assert_not_called()
            r = c.post('/api/repos/cadastro-nf/atualizar', headers={'X-CSRF-Token': 'tok'}, json={'ignorar_ci': True})
            self.assertEqual(r.status_code, 202)
        atualizar.assert_called_once_with('cadastro-nf', 'tok', 'f' * 40)
        self.assertTrue(enf.call_args.kwargs['meta']['ignorou_ci'])


# --- atualizar para o commit exato e homologação ---
PREPARAR_FALSO = r"""param([string]$Id, [string]$Modo, [string]$Instancia)
Add-Content -Path $env:TESTE_CHAMADAS -Value "$Id $Modo $Instancia"
exit 0
"""


class TestCommitExatoEHomologacao(Raiz):
    def setUp(self):
        super().setUp()
        base = self.raiz
        origin, autor = base / 'origin.git', base / 'autor'
        self.d = base / 'apps' / 'app1'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(origin)], check=True)
        subprocess.run(['git', 'clone', '-q', str(origin), str(autor)], check=True, capture_output=True)
        git(autor, 'checkout', '-q', '-b', 'main')
        (autor / '.gitignore').write_text('.env\n*.db\n.venv/\n', encoding='utf-8')
        self.commits = []
        for v in ('v1', 'v2', 'v3'):
            (autor / 'VERSAO').write_text(v, encoding='utf-8')
            git(autor, 'add', '.')
            git(autor, 'commit', '-qm', v)
            git(autor, 'push', '-q', 'origin', 'main')
            self.commits.append(git(autor, 'rev-parse', 'HEAD'))
            if v == 'v1':
                subprocess.run(['git', 'clone', '-q', str(origin), str(self.d)], check=True, capture_output=True)
        (self.d / '.env').write_text('X=1\n', encoding='utf-8')
        (self.d / '.venv').mkdir()
        conn = sqlite3.connect(str(self.d / 'dados.db'))
        conn.execute('CREATE TABLE t (x)')
        conn.commit()
        conn.close()
        scripts = base / 'scripts'
        scripts.mkdir()
        (scripts / 'preparar-servico.ps1').write_text(PREPARAR_FALSO, encoding='utf-8')
        self.chamadas = base / 'chamadas.txt'
        self.servicos = [{'id': 'app1', 'nome': 'App 1', 'repo': 'app1', 'tipo': 'python', 'porta': 5, 'porta_teste': 15,
                          'env_teste': {'DRY_RUN': '1'}}]
        self.estado_teste = {}
        for p in (mock.patch.dict(os.environ, {'TESTE_CHAMADAS': str(self.chamadas)}),
                  mock.patch.object(config, 'SCRIPTS_DIR', scripts),
                  mock.patch.object(config, 'repos', lambda: {'app1': self.servicos}),
                  mock.patch.object(config, 'servicos', lambda: self.servicos),
                  mock.patch.object(config, 'servico', lambda sid: next((s for s in self.servicos if s['id'] == sid), None)),
                  mock.patch.object(acoes, 'modo_atual', lambda s: 'producao'),
                  mock.patch.object(acoes, 'estado_servico', lambda s: 'running'),
                  mock.patch.object(acoes, 'porta_aberta', lambda porta: True),
                  mock.patch.object(homologacao, 'estado_servico', lambda s: self.estado_teste.get(s['id'], 'running')),
                  mock.patch.object(homologacao, 'porta_aberta', lambda porta: True),
                  mock.patch.object(homologacao, 'cfg', lambda: dict(homologacao.PADROES, observar_s=0))):
            p.start()
            self.addCleanup(p.stop)

    def chamadas_ps(self):
        return [c for c in self.chamadas.read_text(encoding='utf-8').splitlines() if c] if self.chamadas.exists() else []

    def test_atualizar_vai_so_ate_o_commit_visto(self):
        ctx, t = ctx_teste(self.raiz / 't.log')
        r = acoes.atualizar_repo('app1', None, self.commits[1])(ctx)
        self.assertIn(self.commits[1][:7], r)
        self.assertEqual(git(self.d, 'rev-parse', 'HEAD'), self.commits[1])  # não pulou para a v3
        ctx, _ = ctx_teste(self.raiz / 't2.log')
        with self.assertRaises(tarefas.Falha):
            acoes.atualizar_repo('app1', None, 'a' * 40)(ctx)

    def test_homologar_publicar(self):
        ctx, t = ctx_teste(self.raiz / 'h.log')
        r = homologacao.homologar('app1', None, self.commits[1], por='ana')(ctx)
        self.assertIn('em :15', r)
        td = self.raiz / 'apps-teste' / 'app1'
        self.assertEqual(git(td, 'rev-parse', 'HEAD'), self.commits[1])
        self.assertEqual(git(self.d, 'rev-parse', 'HEAD'), self.commits[0])  # produção não foi tocada
        self.assertTrue((td / '.env').is_file() and (td / 'dados.db').is_file())
        self.assertFalse((td / '.venv').exists())  # dependência não é copiada
        self.assertEqual(self.chamadas_ps(), ['app1 teste homologacao'])
        h = homologacao.carregar()['app1']
        self.assertEqual((h['situacao'], h['por'], h['sha']), ('pronto', 'ana', self.commits[1]))

        ctx, _ = ctx_teste(self.raiz / 'p.log')
        with mock.patch.object(homologacao, '_remover') as remover:
            homologacao.publicar('app1', None)(ctx)
        self.assertEqual(git(self.d, 'rev-parse', 'HEAD'), self.commits[1])
        remover.assert_called_once()
        self.assertEqual(homologacao.carregar(), {})
        self.assertEqual(self.chamadas_ps()[-1], 'app1 producao ')

    def test_teste_que_cai_marca_falhou(self):
        self.estado_teste['app1'] = 'stopped'
        ctx, _ = ctx_teste(self.raiz / 'h.log')
        with mock.patch.object(homologacao, 'cfg', lambda: dict(homologacao.PADROES, observar_s=1)), \
                self.assertRaises(tarefas.Falha):
            homologacao.homologar('app1', None, self.commits[2])(ctx)
        self.assertEqual(homologacao.carregar()['app1']['situacao'], 'falhou')
        ctx, _ = ctx_teste(self.raiz / 'p.log')
        with self.assertRaises(tarefas.Falha):
            homologacao.publicar('app1', None)(ctx)  # só publica o que ficou "pronto"


if __name__ == '__main__':
    unittest.main()
