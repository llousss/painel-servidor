"""Aba SQL, etapa 03: normalização, comparação banco × repositório, versões (snapshots), diff e
mudanças de job em linguagem simples.

Rodar da raiz do repositório:
    python -m unittest tests.test_sql_historico

Teste real (login do PAINEL-SQL-PASS no painel/.env, só SELECT em sys.*; SQL_REPO_DIR = clone do
sql-empresa):
    set SQL_TESTE_REAL=1 && python -m unittest tests.test_sql_historico.TestHistoricoReal
"""
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import test_catalogo_sql as base  # noqa: E402  (prepara o ambiente: banco e repositório falsos)

cat = base.cat
import sql_banco  # noqa: E402
import sql_comparar as cmp  # noqa: E402
import sql_historico as h  # noqa: E402
import sql_scripts  # noqa: E402

SP_REPO = """-- Exportado do banco (baseline)
GO

-- SP de teste
CREATE OR ALTER PROCEDURE dbo.SP_X
AS
BEGIN
    SELECT 1;
END
GO
"""
SP_BANCO = '\r\n-- SP de teste\r\nCREATE   PROCEDURE dbo.SP_X\r\nAS\r\nBEGIN\r\n    SELECT 1;\r\nEND\r\n'

TABELA_SCRIPT = """IF OBJECT_ID(N'[dbo].[CTRL]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[CTRL] (
        [ID]     INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_CTRL PRIMARY KEY,
        [STATUS] CHAR(1) CONSTRAINT DF_CTRL DEFAULT 'P',  -- comentário, com vírgula
        valor    decimal(10),
        [NOME]   VARCHAR(50) NULL
    );
    CREATE NONCLUSTERED INDEX IX_CTRL_STATUS ON [dbo].[CTRL] (STATUS DESC) INCLUDE (ID);
END
GO
IF COL_LENGTH('dbo.CTRL', 'EXTRA') IS NULL
    ALTER TABLE [dbo].[CTRL] ADD [EXTRA] VARCHAR(MAX) NULL, [QTD] INTEGER NULL;
GO
"""

JOB = """EXEC msdb.dbo.sp_add_job @job_name = N'JOB_T', @enabled = 1;
EXEC msdb.dbo.sp_add_jobstep @job_name = N'JOB_T', @step_name = N'Roda', @step_id = 1,
    @subsystem = N'TSQL', @database_name = N'db_erp', @command = N'EXEC dbo.SP_X;';
EXEC msdb.dbo.sp_add_jobschedule @job_name = N'JOB_T', @name = N'A cada 5 min', @freq_type = 4, @freq_interval = 1,
    @freq_subday_type = 4, @freq_subday_interval = 5, @active_start_time = 60000, @active_end_time = 220000;
EXEC msdb.dbo.sp_add_jobserver @job_name = N'JOB_T';
"""


def det_tabela(tipo_nome='VARCHAR(50)', com_extra=True):
    col = lambda nome, tipo, nulo=True, ident=None: {'nome': nome, 'tipo': tipo, 'nulo': nulo, 'identity': ident,  # noqa: E731
                                                    'padrao': None, 'calculada': None}
    colunas = [col('ID', 'INT', False, [1, 1]), col('STATUS', 'CHAR(1)'), col('valor', 'DECIMAL(10,0)'), col('NOME', tipo_nome)]
    if com_extra:
        colunas += [col('EXTRA', 'VARCHAR(MAX)'), col('QTD', 'INT')]
    return {'usa': [], 'usado_por': [], 'colunas': colunas, 'indices': [
        {'nome': 'PK_CTRL', 'tipo': 'CLUSTERED', 'unico': True, 'pk': True, 'restricao_unica': False, 'nome_do_sistema': False,
         'colunas': ['ID'], 'incluidas': []},
        {'nome': 'IX_CTRL_STATUS', 'tipo': 'NONCLUSTERED', 'unico': False, 'pk': False, 'restricao_unica': False,
         'nome_do_sistema': False, 'colunas': ['STATUS DESC'], 'incluidas': ['ID']}]}


class RaizTemporaria(unittest.TestCase):
    """Cada teste com o seu historico.db (PAINEL_RAIZ numa pasta temporária)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {'PAINEL_RAIZ': self._tmp.name})
        self._env.start()
        h._estado.update(tamanho=None, tamanho_ts=0.0)
        h._commits.clear()
        h._heads.clear()
        h._textos.clear()
        h._repo_cache.clear()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


# ---------- normalização ----------

class TestNormalizacao(unittest.TestCase):
    def test_create_or_alter_create_com_espacos_e_alter_sao_iguais(self):
        lote = sql_scripts.lote_do_objeto(SP_REPO, 'dbo.SP_X')
        self.assertEqual(cmp.hash_definicao(lote), cmp.hash_definicao(SP_BANCO))
        alter = SP_BANCO.replace('CREATE   PROCEDURE', 'ALTER PROC')
        self.assertEqual(cmp.hash_definicao(alter), cmp.hash_definicao(SP_BANCO))
        self.assertNotEqual(cmp.hash_definicao(SP_BANCO.replace('SELECT 1', 'SELECT 2')), cmp.hash_definicao(SP_BANCO))

    def test_comentario_com_create_antes_do_cabecalho_nao_e_trocado(self):
        texto = '-- antes era CREATE OR ALTER PROCEDURE dbo.VELHA\nCREATE OR ALTER PROCEDURE dbo.SP_X AS SELECT 1'
        self.assertEqual(cmp.normalizar(texto).split('\n'),
                         ['-- antes era CREATE OR ALTER PROCEDURE dbo.VELHA', 'CREATE PROCEDURE dbo.SP_X AS SELECT 1'])

    def test_cabecalho_em_duas_linhas_mantem_o_numero_de_linhas(self):
        linhas, chaves = cmp.preparar('CREATE OR\nALTER   VIEW dbo.V AS\nSELECT 1')
        self.assertEqual(len(linhas), len(chaves))
        self.assertEqual(chaves[0], 'CREATE VIEW')
        self.assertEqual(linhas[1], 'ALTER   VIEW dbo.V AS')  # o que aparece na tela é o original


# ---------- tabelas ----------

class TestTabela(unittest.TestCase):
    def test_script_com_if_alter_add_e_indice_bate_com_o_banco(self):
        repo = cmp.assinatura_tabela(TABELA_SCRIPT, 'dbo.CTRL')
        banco = cmp.assinatura_tabela(cat.ddl_tabela('dbo.CTRL', det_tabela()), 'dbo.CTRL')
        self.assertEqual(repo, banco)
        self.assertIn('coluna QTD INT NULL', repo)
        self.assertIn('coluna valor DECIMAL(10,0) NULL', repo)
        self.assertIn('índice (STATUS DESC) incluindo (ID)', repo)
        self.assertIn('chave primária (ID)', repo)

    def test_diferenca_de_tipo_e_coluna_faltando(self):
        repo = cmp.assinatura_tabela(TABELA_SCRIPT, 'dbo.CTRL')
        banco = cmp.assinatura_tabela(cat.ddl_tabela('dbo.CTRL', det_tabela('VARCHAR(80)', com_extra=False)), 'dbo.CTRL')
        d = cmp.diff('\n'.join(banco), '\n'.join(repo), cabecalho=False)
        self.assertFalse(d['iguais'])
        mais = [l for b in d['blocos'] if b['tipo'] == 'mudou' for l in b['mais']]
        self.assertIn('coluna NOME VARCHAR(50) NULL', mais)
        self.assertIn('coluna EXTRA VARCHAR(MAX) NULL', mais)

    def test_alter_column_e_drop_column(self):
        texto = TABELA_SCRIPT + 'ALTER TABLE dbo.CTRL ALTER COLUMN NOME VARCHAR(80) NOT NULL;\nALTER TABLE dbo.CTRL DROP COLUMN QTD;\n'
        a = cmp.assinatura_tabela(texto, 'dbo.CTRL')
        self.assertIn('coluna NOME VARCHAR(80) NOT NULL', a)
        self.assertFalse(any('QTD' in l for l in a))

    def test_sem_create_table_nao_e_comparavel(self):
        with self.assertRaises(cmp.NaoComparavel):
            cmp.assinatura_tabela('ALTER TABLE dbo.CTRL ADD X INT;', 'dbo.CTRL')
        with self.assertRaises(cmp.NaoComparavel):
            cmp.assinatura_tabela(TABELA_SCRIPT + "EXEC sp_rename 'dbo.CTRL.NOME', 'NOME2', 'COLUMN';", 'dbo.CTRL')

    def test_sp_rename_de_outro_objeto_nao_atrapalha(self):
        outro = TABELA_SCRIPT + "EXEC sp_rename 'dbo.OUTRA.NOME', 'NOME2', 'COLUMN';\n"
        self.assertEqual(cmp.assinatura_tabela(outro, 'dbo.CTRL'), cmp.assinatura_tabela(TABELA_SCRIPT, 'dbo.CTRL'))
        with self.assertRaises(cmp.NaoComparavel):
            cmp.assinatura_tabela(TABELA_SCRIPT + "EXEC sp_rename @objname = N'[dbo].[CTRL].[NOME]', @newname = 'N2';", 'dbo.CTRL')

    def test_tipo_canonico(self):
        casos = {'integer': 'INT', 'DECIMAL(10)': 'DECIMAL(10,0)', 'varchar': 'VARCHAR(1)', 'FLOAT(24)': 'REAL',
                 'float': 'FLOAT', 'nvarchar ( max )': 'NVARCHAR(MAX)', 'datetime2': 'DATETIME2(7)', 'rowversion': 'TIMESTAMP'}
        for entrada, esperado in casos.items():
            self.assertEqual(cmp.tipo_canonico(entrada), esperado, entrada)


# ---------- diff ----------

class TestDiff(unittest.TestCase):
    def test_blocos_realce_e_cabecalho_ignorado(self):
        a = 'CREATE   PROCEDURE dbo.SP_X\nAS\nSELECT 1\nSELECT 2\n'
        b = 'CREATE OR ALTER PROCEDURE dbo.SP_X\nAS\nSELECT 1\nSELECT 3\nSELECT 4\n'
        d = cmp.diff(a, b)
        self.assertEqual((d['mais'], d['menos']), (2, 1))
        self.assertEqual(d['blocos'][0], {'tipo': 'igual', 'a': 1, 'b': 1, 'linhas': ['CREATE   PROCEDURE dbo.SP_X', 'AS', 'SELECT 1']})
        mudou = d['blocos'][1]
        self.assertEqual((mudou['a'], mudou['b'], mudou['menos'], mudou['mais']), (4, 4, ['SELECT 2'], ['SELECT 3', 'SELECT 4']))
        self.assertEqual(mudou['realce'], [[[[7, 8]], [[7, 8]]]])
        self.assertTrue(cmp.diff(a.replace('\n', '\r\n') + '\n\n', a.replace('CREATE   ', 'CREATE OR ALTER '))['iguais'])

    def test_texto_grande_demais(self):
        with self.assertRaises(ValueError):
            cmp.diff('x\n' * (cmp.MAX_LINHAS_DIFF + 1), '')


# ---------- job em linguagem simples ----------

class TestMudancasJob(unittest.TestCase):
    def ler(self, texto):
        return sql_scripts.ler_job(texto, 'JOB_T')

    def test_agenda_passo_e_habilitado(self):
        depois = (JOB.replace('@freq_subday_interval = 5', '@freq_subday_interval = 10')
                  .replace("N'EXEC dbo.SP_X;'", "N'EXEC dbo.SP_Y;'").replace('@enabled = 1', '@enabled = 0'))
        frases = cmp.mudancas_job(self.ler(JOB), self.ler(depois))
        self.assertIn('agenda passou de "Todo dia, a cada 5 min, das 06:00 às 22:00" para "Todo dia, a cada 10 min, das 06:00 às 22:00"', frases)
        self.assertIn('passo 1: comando alterado (agora chama dbo.SP_Y)', frases)
        self.assertIn('job passou a ser criado desabilitado (@enabled = 0)', frases)

    def test_passo_incluido_e_script_incompleto(self):
        mais = JOB.replace('EXEC msdb.dbo.sp_add_jobschedule', "EXEC msdb.dbo.sp_add_jobstep @job_name = N'JOB_T', @step_name = N'Outro', "
                                                               "@step_id = 2, @command = N'SELECT 1';\nEXEC msdb.dbo.sp_add_jobschedule")
        self.assertIn('passo 2 (Outro) incluído', cmp.mudancas_job(self.ler(JOB), self.ler(mais)))
        sem_servidor = JOB.replace("EXEC msdb.dbo.sp_add_jobserver @job_name = N'JOB_T';", '')
        self.assertIn('script ficou sem servidor (sp_add_jobserver)', cmp.mudancas_job(self.ler(JOB), self.ler(sem_servidor)))

    def test_so_comentarios_nao_e_mudanca(self):
        comentado = '-- agenda revista\n' + JOB.replace('@enabled = 1;', '@enabled = 1; /* ok */')
        self.assertEqual(cmp.mudancas_job(self.ler(JOB), self.ler(comentado)), [])
        self.assertEqual(cmp.texto_job_sem_comentarios(JOB), cmp.texto_job_sem_comentarios(comentado))


# ---------- versões (snapshots) ----------

class ConexaoFalsa:
    """sql_banco.Conexao do monitor: conta as consultas."""
    objetos = {}
    chamadas = {'datas': 0, 'objeto': 0, 'detalhes': 0}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def datas(self, nomes):
        ConexaoFalsa.chamadas['datas'] += 1
        return {n.lower(): {'nome': o['nome'], 'tipo': o['tipo'], 'alterado': o['alterado'], 'object_id': 1}
                for n in nomes if (o := ConexaoFalsa.objetos.get(n.lower()))}

    def objeto(self, nome):
        ConexaoFalsa.chamadas['objeto'] += 1
        return ConexaoFalsa.objetos.get(nome.replace('[', '').replace(']', '').lower())

    def detalhes(self, object_id, tipo, dependencias=True):
        ConexaoFalsa.chamadas['detalhes'] += 1
        return det_tabela()


class TestVersoes(RaizTemporaria):
    def test_grava_so_quando_a_data_de_alteracao_muda(self):
        i = base.info('dbo.SP_X', 'procedure', definicao=SP_BANCO)
        self.assertTrue(h.registrar(i))
        self.assertFalse(h.registrar(i))
        self.assertFalse(h.registrar({**i, 'nome': 'DBO.sp_x'}))  # mesmo objeto, outra caixa
        self.assertTrue(h.registrar({**i, 'alterado': '2026-10-02T09:00:00', 'definicao': SP_BANCO.replace('1', '2')}))
        lista = h.versoes(['dbo.SP_X'])['dbo.sp_x']
        self.assertEqual([v['modify_date'] for v in lista], ['2026-10-01T16:32:51', '2026-10-02T09:00:00'])
        self.assertEqual(lista[0]['hash'], cmp.hash_definicao(sql_scripts.lote_do_objeto(SP_REPO, 'dbo.SP_X')))
        self.assertEqual(h.versao(lista[1]['id'], 'dbo.sp_x')['definicao'], SP_BANCO.replace('1', '2'))
        with self.assertRaises(cat.ErroCadastro):
            h.versao(lista[1]['id'], 'dbo.OUTRO')  # id de outro objeto não serve
        self.assertFalse(h.registrar({**i, 'definicao': None, 'alterado': '2026-10-03T00:00:00'}))  # criptografada

    def test_tabela_guarda_o_create_reconstruido_e_o_hash_da_estrutura(self):
        i = base.info('dbo.CTRL', 'tabela', definicao=None)
        self.assertFalse(h.registrar(i))  # sem a estrutura não grava
        self.assertTrue(h.registrar(i, det_tabela()))
        v = h.versoes(['dbo.CTRL'])['dbo.ctrl'][0]
        self.assertTrue(h.versao(v['id'], 'dbo.CTRL')['definicao'].startswith('CREATE TABLE [dbo].[CTRL]'))
        self.assertEqual(v['hash'], cmp.hash_texto('\n'.join(cmp.assinatura_tabela(TABELA_SCRIPT, 'dbo.CTRL'))))

    def test_monitor_uma_consulta_por_ciclo_e_definicao_so_do_que_mudou(self):
        repo = base.Repo()
        self.addCleanup(repo.fechar)
        repo.programa('p', base.programa_valido(id='p', anexos=[], objetos=[
            {'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': None}, {'tipo': 'tabela', 'nome': 'dbo.CTRL', 'script': None},
            {'tipo': 'procedure', 'nome': 'dbo.SP_SUMIU', 'script': None}, {'tipo': 'job', 'nome': 'JOB_T', 'script': {'caminho': 'sql/j.sql'}}]),
            [('sql/j.sql', JOB)])
        ConexaoFalsa.objetos = {'dbo.sp_x': base.info('dbo.SP_X', 'procedure', definicao=SP_BANCO),
                                'dbo.ctrl': base.info('dbo.CTRL', 'tabela', definicao=None)}
        ConexaoFalsa.chamadas = {'datas': 0, 'objeto': 0, 'detalhes': 0}
        with mock.patch.object(sql_banco, 'Conexao', ConexaoFalsa):
            self.assertEqual(h.capturar_monitor(), 2)
            self.assertEqual(ConexaoFalsa.chamadas, {'datas': 1, 'objeto': 2, 'detalhes': 1})
            self.assertEqual(h.capturar_monitor(), 0)  # nada mudou: só a consulta das datas
            self.assertEqual(ConexaoFalsa.chamadas, {'datas': 2, 'objeto': 2, 'detalhes': 1})
            ConexaoFalsa.objetos['dbo.sp_x'] = {**ConexaoFalsa.objetos['dbo.sp_x'], 'alterado': '2026-10-05T08:00:00'}
            self.assertEqual(h.capturar_monitor(), 1)
            self.assertEqual(ConexaoFalsa.chamadas, {'datas': 3, 'objeto': 3, 'detalhes': 1})
        self.assertIsNotNone(h.estado()['monitor_em'])
        self.assertEqual(h.estado()['versoes'], 3)


# ---------- banco × repositório ----------

class TestComparacao(RaizTemporaria):
    def setUp(self):
        super().setUp()
        self.repo = base.Repo()
        self.addCleanup(self.repo.fechar)
        self.pasta = self.repo.programa('p', base.programa_valido(id='p', anexos=[], objetos=[
            {'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': {'caminho': 'sql/01_SP_X.sql'}},
            {'tipo': 'tabela', 'nome': 'dbo.CTRL', 'script': {'caminho': 'sql/02_CTRL.sql'}}]),
            [('sql/01_SP_X.sql', SP_REPO), ('sql/02_CTRL.sql', TABELA_SCRIPT)])
        self.p = cat.ler_programa(self.pasta)
        self.o = cat.objeto_do_programa(self.p, 'dbo.SP_X')
        self.o['ao_vivo'] = {'estado': 'existe'}
        mtime = datetime.fromtimestamp(Path(self.o['script_local']).stat().st_mtime)
        self.antes = (mtime - timedelta(days=1)).isoformat(timespec='seconds')
        self.depois = (mtime + timedelta(days=1)).isoformat(timespec='seconds')

    def comparar(self, definicao, alterado, versoes=()):
        return h.comparar(self.p, self.o, base.info('dbo.SP_X', 'procedure', definicao=definicao, alterado=alterado), list(versoes))

    def test_igual(self):
        self.assertEqual(self.comparar(SP_BANCO, self.antes), {'estado': 'igual'})

    def test_repositorio_a_frente_e_alterado_no_banco_pela_data(self):
        outro = SP_BANCO.replace('SELECT 1', 'SELECT 9')
        r = self.comparar(outro, self.antes)
        self.assertEqual((r['estado'], r['caso'], r['base']), ('diferente', 'repo_a_frente', 'arquivo'))
        r = self.comparar(outro, self.depois)
        self.assertEqual((r['caso'], r['desde']), ('banco_alterado', self.depois))

    def test_alterado_no_banco_pelo_historico(self):
        # O repositório é igual à versão antiga do banco: alguém mudou o banco depois dela.
        versoes = [{'modify_date': '2026-09-01T10:00:00', 'hash': cmp.hash_definicao(SP_BANCO)},
                   {'modify_date': self.antes, 'hash': cmp.hash_definicao(SP_BANCO.replace('SELECT 1', 'SELECT 9'))}]
        r = self.comparar(SP_BANCO.replace('SELECT 1', 'SELECT 9'), self.antes, versoes)
        self.assertEqual((r['caso'], r['desde'], r['base']), ('banco_alterado', self.antes, 'historico'))

    def test_so_no_repositorio_sumiu_so_no_banco_e_nao_comparavel(self):
        self.o['ao_vivo'] = {'estado': 'nao_existe'}
        self.assertEqual(self.comparar(None, None), {'estado': 'so_repositorio'})
        r = self.comparar(None, None, [{'modify_date': '2026-09-01T10:00:00', 'hash': 'x'}])
        self.assertEqual((r['sumiu'], r['ultima_versao']), (True, '2026-09-01T10:00:00'))
        self.o['ao_vivo'] = {'estado': 'existe'}
        self.o.update(script_status='sem_script', script=None, script_local=None)
        self.assertEqual(self.comparar(SP_BANCO, self.antes), {'estado': 'so_banco'})
        (self.pasta / 'sql' / '01_SP_X.sql').write_text('-- vazio', encoding='utf-8')
        self.p = cat.ler_programa(self.pasta)
        self.o = {**cat.objeto_do_programa(self.p, 'dbo.SP_X'), 'ao_vivo': {'estado': 'existe'}}
        self.assertEqual(self.comparar(SP_BANCO, self.antes)['estado'], 'nao_comparavel')

    def test_alertas_com_a_acao_certa(self):
        itens = []
        add = lambda nivel, titulo, texto='', programa=None, acao=None, objeto=None: itens.append((nivel, titulo, acao))  # noqa: E731
        o2 = dict(self.o, nome='dbo.SP_Y', comparacao={'estado': 'diferente', 'caso': 'banco_alterado', 'desde': self.antes, 'alterado': self.antes})
        self.o['comparacao'] = {'estado': 'diferente', 'caso': 'repo_a_frente', 'desde': self.depois, 'alterado': self.antes}
        job = {'tipo': 'job', 'nome': 'JOB_T', 'script_mudou': {'desde': self.antes, 'commit': 'abc1234', 'referencia': 'repositorio',
                                                                'mudancas': ['agenda passou de "a" para "b"']},
               'job': {'passos': [{'id': 1, 'nome': 'Roda', 'chama': [{'nome': 'dbo.SP_Z', 'existe': False}]}]}}
        h.alertas([{'id': 'p', 'situacao': 'producao', 'objetos': [self.o, o2, job]}], add)
        self.assertIn(('alerta', 'Repositório à frente: dbo.SP_X', 'diff'), itens)
        self.assertIn(('erro', 'dbo.SP_Y alterado direto no banco', 'diff'), itens)
        self.assertIn(('alerta', 'Script do job mudou — falta pedir a execução ao datacenter? (JOB_T)', 'historico-script'), itens)
        self.assertIn(('erro', 'Job JOB_T chama dbo.SP_Z, que não existe no banco', 'abrir'), itens)


# ---------- git do script ----------

class TestGitScript(RaizTemporaria):
    def setUp(self):
        super().setUp()
        self.repo = base.Repo(git=True)
        self.addCleanup(self.repo.fechar)
        self.pasta = self.repo.programa('p', base.programa_valido(id='p', anexos=[], objetos=[
            {'tipo': 'job', 'nome': 'JOB_T', 'script': {'caminho': 'sql/03_JOB.sql'}},
            {'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': {'caminho': 'sql/01_SP_X.sql'}}]),
            [('sql/03_JOB.sql', JOB), ('sql/01_SP_X.sql', SP_REPO)])
        self.commit('cadastra o programa')

    def commit(self, msg):
        self.repo.git('add', '-A')
        self.repo.git('-c', 'user.name=Fulano', '-c', 'user.email=f@f', 'commit', '-qm', msg)
        h._heads.clear()

    def objeto(self, nome):
        p = cat.ler_programa(self.pasta)
        return p, cat.objeto_do_programa(p, nome)

    def test_job_mudou_e_volta_ao_normal_quando_aplicado(self):
        p, j = self.objeto('JOB_T')
        self.assertIsNone(h.job_script_mudou(p, j))  # um commit só
        (self.pasta / 'sql' / '03_JOB.sql').write_text('-- comentário novo\n' + JOB, encoding='utf-8')
        self.commit('só comentário')
        self.assertIsNone(h.job_script_mudou(*self.objeto('JOB_T')))
        (self.pasta / 'sql' / '03_JOB.sql').write_text(JOB.replace('@freq_subday_interval = 5', '@freq_subday_interval = 10'), encoding='utf-8')
        self.commit('job a cada 10 min')
        m = h.job_script_mudou(*self.objeto('JOB_T'))
        self.assertEqual(m['referencia'], 'repositorio')
        self.assertIn('a cada 10 min', m['mudancas'][0])
        # Etapa 04: alteração do job marcada como aplicada depois do commit -> sem alerta.
        alt = self.pasta / 'alteracoes' / '2026-10-02-agenda'
        alt.mkdir(parents=True)
        (alt / 'alteracao.json').write_text(
            '{"situacao": "aplicada", "aplicada_em": "%s", "objetos": [{"tipo": "job", "nome": "JOB_T", "acao": "alteracao"}]}'
            % (datetime.now() + timedelta(minutes=1)).isoformat(timespec='seconds'), encoding='utf-8')
        self.assertIsNone(h.job_script_mudou(*self.objeto('JOB_T')))

    def test_linha_do_tempo_comparar_com_a_anterior_e_validacao_da_ref(self):
        (self.pasta / 'sql' / '03_JOB.sql').write_text(JOB.replace('@enabled = 1', '@enabled = 0'), encoding='utf-8')
        self.commit('desabilita')
        p, j = self.objeto('JOB_T')
        with mock.patch.object(cat, 'situacao_ao_vivo', return_value={}):
            t = h.linha_do_tempo(p)
        commits = t['objetos']['job_t']['script']['commits']
        self.assertEqual([c['mensagem'] for c in commits], ['desabilita', 'cadastra o programa', 'inicial'][:len(commits)])
        self.assertEqual(commits[0]['mudancas'], ['job passou a ser criado desabilitado (@enabled = 0)'])
        anterior = h.referencia_anterior(p, j, 'c:' + commits[0]['commit'])
        self.assertEqual(anterior, 'c:' + commits[1]['commit'])
        r = h.comparar_refs(p, j, anterior, 'c:' + commits[0]['commit'])
        self.assertEqual((r['diff']['mais'], r['diff']['menos']), (1, 1))
        self.assertEqual(r['mudancas'], ['job passou a ser criado desabilitado (@enabled = 0)'])
        for ruim in ('c:' + 'f' * 40, 'c:../x', 'v:abc', 'HEAD', 'repo; rm'):
            with self.assertRaises(cat.ErroCadastro, msg=ruim):
                h.resolver(p, j, ruim)
        with self.assertRaises(cat.ErroCadastro):
            h.resolver(p, j, 'banco')  # job não é lido do banco

    def test_data_da_mudanca_ignora_commit_que_so_move_o_arquivo(self):
        (self.pasta / 'sql' / '01_SP_X.sql').write_text(SP_REPO.replace('SELECT 1', 'SELECT 2'), encoding='utf-8')
        self.commit('muda a SP')
        self.repo.git('mv', 'programas/p/sql/01_SP_X.sql', 'programas/p/sql/01_SP_X_NOVO.sql')
        self.commit('renomeia')
        commits = h.commits_do_script(self.repo.dir.resolve(), 'programas/p/sql/01_SP_X_NOVO.sql')
        self.assertEqual([c['mensagem'] for c in commits][:3], ['renomeia', 'muda a SP', 'cadastra o programa'])
        self.assertEqual(commits[1]['caminho'], 'programas/p/sql/01_SP_X.sql')  # --follow
        o = {'tipo': 'procedure', 'nome': 'dbo.SP_X'}
        self.assertEqual(h._data_da_ultima_mudanca(self.repo.dir.resolve(), commits, o), commits[1]['data'])

    def test_historico_atravessa_git_subtree(self):
        # Repositório de origem com dois commits do script, trazido como "git subtree add" (mensagem padrão).
        origem = Path(self.repo.tmp.name) / 'origem'
        g = lambda *a: subprocess.run(['git', '-C', str(origem), *a], check=True, capture_output=True, text=True).stdout  # noqa: E731
        (origem / 'sql').mkdir(parents=True)
        g('init', '-q', '-b', 'main')
        for k in (1, 2):
            (origem / 'sql' / 'X.sql').write_text(f'SELECT {k}', encoding='utf-8')
            g('add', '-A')
            g('-c', 'user.name=o', '-c', 'user.email=o@o', 'commit', '-qm', f'origem {k}')
        split = g('rev-parse', 'HEAD').strip()
        self.repo.git('fetch', '-q', str(origem), 'main')
        destino = self.repo.dir / 'programas' / 'q' / 'sql'
        destino.mkdir(parents=True)
        (destino / 'X.sql').write_text('SELECT 2', encoding='utf-8')
        self.commit(f'Migra\n\ngit-subtree-dir: programas/q\ngit-subtree-split: {split}')
        commits = h.commits_do_script(self.repo.dir.resolve(), 'programas/q/sql/X.sql')
        self.assertEqual([c['mensagem'] for c in commits], ['Migra', 'origem 2', 'origem 1'])
        self.assertEqual(commits[1]['caminho'], 'sql/X.sql')
        self.assertEqual(h.texto_no_commit(self.repo.dir.resolve(), commits[2]['commit'], commits[2]['caminho']), 'SELECT 1')


# ---------- rotas ----------

class TestRotasHistorico(RaizTemporaria):
    def setUp(self):
        super().setUp()
        import app as painel
        self.repo = base.Repo()
        self.addCleanup(self.repo.fechar)
        self.repo.programa('p', base.programa_valido(id='p', anexos=[], objetos=[
            {'tipo': 'job', 'nome': 'JOB_T', 'script': {'caminho': 'sql/03_JOB.sql'}}]), [('sql/03_JOB.sql', JOB)])
        self.cli = painel.app.test_client()
        with self.cli.session_transaction() as s:
            logar(s)
            s['csrf'] = 'tok'

    def test_referencias_invalidas_e_objeto_fora_do_programa(self):
        base_q = {'nome': 'JOB_T', 'tipo': 'job'}
        r = self.cli.get('/api/sql/programas/p/comparar', query_string={**base_q, 'a': '../x', 'b': 'repo'})
        self.assertEqual(r.status_code, 400)
        r = self.cli.get('/api/sql/programas/p/versao', query_string={**base_q, 'ref': 'banco'})
        self.assertEqual(r.status_code, 400)
        r = self.cli.get('/api/sql/programas/p/versao', query_string={'nome': 'dbo.OUTRO', 'ref': 'repo'})
        self.assertEqual(r.status_code, 404)
        r = self.cli.get('/api/sql/programas/p/versao', query_string={**base_q, 'ref': 'repo'})
        self.assertEqual(r.get_json()['texto'].replace('\r\n', '\n'), JOB)
        self.assertEqual(self.cli.get('/api/sql/programas/p/comparar', query_string={**base_q, 'a': 'repo', 'b': 'repo'}).get_json()['mudancas'], [])
        self.assertEqual(self.cli.get('/api/sql/programas/p/comparar', query_string={**base_q, 'a': 'repo', 'b': 'anterior'}).status_code, 404)
        for ruim in ('v:abc', 'c:zz', '', 'v:1;x'):
            r = self.cli.get('/api/sql/programas/p/comparar', query_string={**base_q, 'a': ruim, 'b': 'anterior'})
            self.assertEqual(r.status_code, 400, ruim)
        # Repositório sem git: "ver esta versão" de um commit dá mensagem, não erro 500.
        with mock.patch.object(h, 'commits_do_script', side_effect=h.git_ops.GitErro('fatal: x')):
            r = self.cli.get('/api/sql/programas/p/versao', query_string={**base_q, 'ref': 'c:' + 'a' * 40})
        self.assertEqual(r.status_code, 503)
        self.assertIn('git', r.get_json()['erro'])


@unittest.skipUnless(base.REAL, 'defina SQL_TESTE_REAL=1 para ler o banco de verdade (só SELECT em sys.*)')
class TestHistoricoReal(RaizTemporaria):
    """SP V2: linha de base no historico.db e comparação com o repositório (PENDENCIAS.md da etapa 01:
    a SP e a função V2 diferem do banco porque o repositório já tem a P21; o resto é igual)."""

    def test_linha_de_base_e_comparacao(self):
        import configuracao
        configuracao.carregar(str(base.PAINEL))
        base.limpar_cache()
        c = cat.catalogo(forcar=True)
        self.assertTrue(c['banco']['ok'], c['banco']['erro'])
        estados = {o['nome']: o['comparacao'] for p in c['programas'] for o in p['objetos'] if o['tipo'] != 'job'}
        sp = estados['dbo.SP_AVISO_CHEGADA_V2']
        self.assertEqual(h.versoes(['dbo.SP_AVISO_CHEGADA_V2'])['dbo.sp_aviso_chegada_v2'][0]['modify_date'],
                         next(o['ao_vivo']['alterado'] for p in c['programas'] for o in p['objetos'] if o['nome'] == 'dbo.SP_AVISO_CHEGADA_V2'))
        if sp['estado'] == 'diferente':  # antes de a P21 ser aplicada
            self.assertEqual(sp['caso'], 'repo_a_frente')
            self.assertEqual(estados['dbo.FN_MINUTOS_JANELA_V2']['caso'], 'repo_a_frente')
        else:
            self.assertEqual(sp['estado'], 'igual')
        for nome in ('dbo.CONTROLE_AVISO_CHEGADA_V2', 'dbo.CONTROLE_AVISO_CHEGADA', 'dbo.SP_AVISO_CHEGADA',
                     'dbo.DESLOC_VAZIO_FILA_ENVIO_WPP', 'dbo.TR_DESLOC_VAZIO_ENVIO_WPP', 'dbo.FILA_ENVIO_BOT', 'dbo.TRG_PROG_VEICULO_ENVIO_BOT'):
            self.assertEqual(estados[nome]['estado'], 'igual', nome)


if __name__ == '__main__':
    unittest.main()
