"""Aba SQL: catálogo (programa.json), banco simulado, jobs pelo script, descoberta, anexos e git.

Rodar da raiz do repositório:
    python -m unittest tests.test_catalogo_sql

Teste real de leitura no banco (login do PAINEL-SQL-PASS no painel/.env, só SELECT em sys.*):
    set SQL_TESTE_REAL=1 && python -m unittest tests.test_catalogo_sql.TestBancoReal
"""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ_REPO = Path(__file__).resolve().parent.parent
PAINEL = RAIZ_REPO / 'painel'
sys.path.insert(0, str(PAINEL))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')
REAL = os.environ.get('SQL_TESTE_REAL') == '1'
if not REAL:
    # Nada destes testes pode ir ao banco nem ao sql-empresa de verdade.
    os.environ['SQL_REPO_DIR'] = str(Path(_TMP.name) / 'sql-empresa')
    os.environ['SQL_DESCOBERTA_DIRS'] = str(Path(_TMP.name) / 'apps')
    os.environ['DB_SERVER'] = 'servidor-ficticio,1433'
    os.environ['DB_DATABASE'] = 'db_erp'

import catalogo_sql as cat  # noqa: E402
import sql_banco  # noqa: E402
import sql_comparar  # noqa: E402
import sql_escrita  # noqa: E402
import sql_scripts  # noqa: E402
from werkzeug.datastructures import FileStorage  # noqa: E402

SQL_EMPRESA = RAIZ_REPO.parent / 'sql-empresa'
JOB_V2 = SQL_EMPRESA / 'programas' / 'aviso-chegada-v2' / 'sql' / '03_job_aviso_chegada_v2.sql'
JOB_V1 = SQL_EMPRESA / 'programas' / 'aviso-chegada-v1' / 'sql' / '03_job_aviso_chegada.sql'

# Formato do SSMS ("Script Job as > CREATE To"), com transação, @ReturnCode e aspas dobradas.
JOB_SSMS = """USE [msdb]
GO
BEGIN TRANSACTION
DECLARE @ReturnCode INT
SELECT @ReturnCode = 0
IF NOT EXISTS (SELECT name FROM msdb.dbo.syscategories WHERE name=N'[Uncategorized (Local)]' AND category_class=1)
BEGIN
EXEC @ReturnCode = msdb.dbo.sp_add_category @class=N'JOB', @type=N'LOCAL', @name=N'[Uncategorized (Local)]'
END
DECLARE @jobId BINARY(16)
EXEC @ReturnCode =  msdb.dbo.sp_add_job @job_name=N'JOB_SSMS',
\t\t@enabled=0,
\t\t@description=N'Job do d''Ávila',
\t\t@owner_login_name=N'sa', @job_id = @jobId OUTPUT
IF (@@ERROR <> 0 OR @ReturnCode <> 0) GOTO QuitWithRollback
EXEC @ReturnCode = msdb.dbo.sp_add_jobstep @job_id=@jobId, @step_name=N'Passo 1',
\t\t@step_id=1, @on_success_action=3, @on_fail_action=2,
\t\t@subsystem=N'TSQL',
\t\t@command=N'EXEC dbo.SP_UM; -- comentário com EXEC dbo.SP_FALSO
EXEC [db_erp].[dbo].[SP_DOIS] @x = N''a''',
\t\t@database_name=N'db_erp'
EXEC @ReturnCode = msdb.dbo.sp_add_jobstep @job_id=@jobId, @step_name=N'Passo 2',
\t\t@step_id=2, @on_success_action=1, @on_fail_action=4, @on_fail_step_id=1,
\t\t@command=N'SELECT 1', @database_name=N'master'
EXEC @ReturnCode = msdb.dbo.sp_update_job @job_id = @jobId, @start_step_id = 1
EXEC @ReturnCode = msdb.dbo.sp_add_jobschedule @job_id=@jobId, @name=N'Seg a sex',
\t\t@enabled=1, @freq_type=8, @freq_interval=62, @freq_subday_type=8, @freq_subday_interval=2,
\t\t@freq_relative_interval=0, @freq_recurrence_factor=1, @active_start_date=20260101,
\t\t@active_end_date=99991231, @active_start_time=60000, @active_end_time=220000,
\t\t@schedule_uid=N'1b2c3d4e-0000-0000-0000-000000000000'
EXEC @ReturnCode = msdb.dbo.sp_add_jobserver @job_id = @jobId, @server_name = N'(local)'
COMMIT TRANSACTION
GOTO EndSave
QuitWithRollback:
    IF (@@TRANCOUNT > 0) ROLLBACK TRANSACTION
EndSave:
GO
"""


def programa_valido(**extra):
    p = {'id': 'meu-programa', 'nome': 'Meu programa', 'descricao': 'Faz algo.', 'situacao': 'producao',
         'banco': 'db_erp', 'sistema_relacionado': None,
         'objetos': [{'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': {'caminho': 'sql/01_SP_X.sql'}, 'observacao': ''}],
         'anexos': [{'arquivo': 'docs/fluxo.png', 'titulo': 'Fluxo', 'descricao': ''}],
         'observacoes': '', 'atualizado_em': '2026-10-02T10:00:00-03:00'}
    p.update(extra)
    return p


class Repo:
    """sql-empresa falso numa pasta temporária (um clone git com remoto local, quando pedido)."""

    def __init__(self, git=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / 'sql-empresa'
        (self.dir / 'programas').mkdir(parents=True)
        (self.dir / 'config.json').write_text(json.dumps({'banco': 'db_erp', 'padroes_descoberta': ['%RAIO%', '%_WPP'],
                                                          'ignorar': ['SP_DBA%', 'F_RAIO_VEICULO_PARCEIRO']}), encoding='utf-8')
        self.env = mock.patch.dict(os.environ, {'SQL_REPO_DIR': str(self.dir), 'SQL_DESCOBERTA_DIRS': str(Path(self.tmp.name) / 'apps')})
        self.env.start()
        cat._repos['ts'] = 0
        cat._varredura['ts'] = 0
        if git:
            remoto = Path(self.tmp.name) / 'remoto.git'
            subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(remoto)], check=True)
            self.git('init', '-q', '-b', 'main')
            self.git('add', '-A')
            self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'inicial')
            self.git('remote', 'add', 'origin', str(remoto))
            self.git('push', '-q', '-u', 'origin', 'main')
            self.remoto = remoto

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.dir), *args], check=True, capture_output=True, text=True).stdout

    def programa(self, pid, dados, arquivos=()):
        pasta = self.dir / 'programas' / pid
        pasta.mkdir(parents=True, exist_ok=True)
        (pasta / 'programa.json').write_text(dados if isinstance(dados, str) else json.dumps(dados, ensure_ascii=False), encoding='utf-8')
        for rel, conteudo in arquivos:
            alvo = pasta / rel
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_bytes(conteudo) if isinstance(conteudo, bytes) else alvo.write_text(conteudo, encoding='utf-8')
        return pasta

    def fechar(self):
        self.env.stop()
        self.tmp.cleanup()


class BancoFalso:
    """Substitui sql_banco.Conexao: objetos por nome, sem rede."""
    objetos = {}
    lista = []
    falhar = False
    nomes_pedidos = []

    def __enter__(self):
        if BancoFalso.falhar:
            raise sql_banco.ErroBanco('Não consegui falar com o banco (servidor fora do ar, rede ou porta bloqueada).')
        return self

    def __exit__(self, *exc):
        return False

    def objeto(self, nome):
        BancoFalso.nomes_pedidos.append(nome)
        chave = nome.replace('[', '').replace(']', '').lower()
        return BancoFalso.objetos.get(chave)

    def detalhes(self, object_id, tipo):
        return {'usa': [], 'usado_por': [], **({'colunas': [{'nome': 'ID', 'tipo': 'INT', 'nulo': False, 'identity': [1, 1], 'padrao': None, 'calculada': None},
                                                            {'nome': 'STATUS', 'tipo': 'CHAR(1)', 'nulo': True, 'identity': None, 'padrao': "('P')", 'calculada': None}],
                                                'indices': [{'nome': 'PK__X', 'tipo': 'CLUSTERED', 'unico': True, 'pk': True, 'restricao_unica': False,
                                                             'nome_do_sistema': True, 'colunas': ['ID'], 'incluidas': []},
                                                            {'nome': 'IX_STATUS', 'tipo': 'NONCLUSTERED', 'unico': False, 'pk': False, 'restricao_unica': False,
                                                             'nome_do_sistema': False, 'colunas': ['STATUS DESC'], 'incluidas': ['ID']}]}
                                               if tipo == 'tabela' else {})}

    def listar(self):
        return BancoFalso.lista


def info(nome, tipo, **extra):
    return {'object_id': 1, 'nome': nome, 'tipo': tipo, 'tipo_sql': 'P', 'criado': '2026-01-01T10:00:00',
            'alterado': '2026-10-01T16:32:51', 'definicao': f'CREATE PROCEDURE {nome} AS SELECT 1', **extra}


def limpar_cache():
    cat._vivo.update(objetos={}, detalhes={}, lista=None)
    cat._banco.update(ok=None, erro=None, lido_em=None, falhou_em=0.0)


# ---------- leitura de scripts ----------

class TestScripts(unittest.TestCase):
    def test_criados_ignora_comentarios_strings_temporarias_e_alter_table(self):
        texto = """-- CREATE PROCEDURE dbo.NO_COMENTARIO
/* CREATE TABLE dbo.NO_BLOCO /* aninhado */ CREATE VIEW dbo.AINDA_NO_BLOCO */
CREATE OR ALTER PROCEDURE [dbo].[SP_UM] AS
BEGIN
  EXEC('CREATE TABLE dbo.EM_STRING (x int)');
  CREATE TABLE #temp (x int);
END
GO
create   function dbo.FN_DOIS() returns int as begin return 1 end
GO
ALTER TABLE dbo.MANIFESTOS ADD X INT
GO
ALTER VIEW VW_TRES AS SELECT 1 AS a
GO
CREATE TRIGGER dbo.TR_QUATRO ON dbo.MANIFESTOS AFTER INSERT AS SELECT 1
"""
        achados = [(a['tipo'], a['nome'], a['comando'], a['lote']) for a in sql_scripts.objetos_criados(texto)]
        self.assertEqual(achados, [('procedure', 'dbo.SP_UM', 'create_or_alter', 0), ('funcao', 'dbo.FN_DOIS', 'create', 1),
                                   ('view', 'dbo.VW_TRES', 'alter', 3), ('trigger', 'dbo.TR_QUATRO', 'create', 4)])

    def test_lote_do_objeto(self):
        texto = 'CREATE FUNCTION dbo.FN_A() RETURNS INT AS BEGIN RETURN 1 END\nGO\nCREATE OR ALTER PROCEDURE dbo.SP_B AS SELECT dbo.FN_A()\nGO\n'
        self.assertIn('SP_B', sql_scripts.lote_do_objeto(texto, 'dbo.sp_b'))
        self.assertNotIn('SP_B', sql_scripts.lote_do_objeto(texto, 'dbo.FN_A'))
        self.assertIsNone(sql_scripts.lote_do_objeto(texto, 'dbo.NAO'))

    def test_lotes_com_crlf(self):
        texto = 'CREATE FUNCTION dbo.A() RETURNS INT AS BEGIN RETURN 1 END\r\nGO\r\nCREATE PROCEDURE dbo.B AS SELECT 1\r\nGO\r\n'
        self.assertEqual([o['lote'] for o in sql_scripts.objetos_criados(texto)], [0, 1])

    def test_go_dentro_de_string_nao_separa(self):
        texto = "SELECT 'linha\nGO\nainda string'\nGO\nSELECT 2"
        self.assertEqual(len(sql_scripts.lotes(texto)), 2)

    def test_ler_texto_utf16_utf8_cp1252(self):
        with tempfile.TemporaryDirectory() as d:
            for nome, dados in (('a.sql', 'ação'.encode('utf-16')), ('b.sql', 'ação'.encode('utf-8-sig')), ('c.sql', 'ação'.encode('cp1252'))):
                Path(d, nome).write_bytes(dados)
                self.assertEqual(sql_scripts.ler_texto(Path(d, nome)), 'ação', nome)


class TestJobs(unittest.TestCase):
    @unittest.skipUnless(JOB_V2.exists(), 'sql-empresa não está ao lado do painel-servidor')
    def test_job_v2_real(self):
        j = sql_scripts.ler_job(sql_scripts.ler_texto(JOB_V2), 'JOB_AVISO_CHEGADA_V2')
        self.assertTrue(j['completo'])
        self.assertTrue(j['habilitado'])
        self.assertEqual(j['nome'], 'JOB_AVISO_CHEGADA_V2')
        self.assertEqual([a['texto'] for a in j['agendas']], ['Todo dia, a cada 5 min, das 00:02:30 às 23:59:59'])
        self.assertEqual(len(j['passos']), 1)
        p = j['passos'][0]
        self.assertEqual((p['nome'], p['banco'], p['chama']), ('Executa_SP_Aviso_V2', 'db_erp', ['dbo.SP_AVISO_CHEGADA_V2']))
        self.assertEqual((p['se_ok'], p['se_falha']), ('termina com sucesso', 'termina com falha'))

    @unittest.skipUnless(JOB_V1.exists(), 'sql-empresa não está ao lado do painel-servidor')
    def test_job_v1_real_com_comentarios_no_fim_da_linha(self):
        j = sql_scripts.ler_job(sql_scripts.ler_texto(JOB_V1), 'JOB_AVISO_CHEGADA')
        self.assertTrue(j['completo'])
        self.assertEqual([a['texto'] for a in j['agendas']], ['Todo dia, a cada 5 min, o dia todo'])
        self.assertEqual(j['passos'][0]['chama'], ['dbo.SP_AVISO_CHEGADA'])

    def test_job_formato_ssms(self):
        j = sql_scripts.ler_job(JOB_SSMS)
        self.assertEqual(j['nome'], 'JOB_SSMS')
        self.assertFalse(j['habilitado'])
        self.assertEqual(j['descricao'], "Job do d'Ávila")
        self.assertTrue(j['completo'])
        self.assertEqual(j['agendas'][0]['texto'], 'De segunda a sexta, a cada 2 h, das 06:00 às 22:00')
        um, dois = j['passos']
        self.assertEqual(um['chama'], ['dbo.SP_UM', 'dbo.SP_DOIS'])  # o EXEC do comentário não conta
        self.assertEqual(um['se_ok'], 'vai para o próximo passo')
        self.assertEqual(dois['se_falha'], 'vai para o passo 1')
        self.assertEqual(dois['chama'], [])

    def test_job_incompleto(self):
        texto = "EXEC msdb.dbo.sp_add_job @job_name = N'X', @enabled = 1;\nEXEC msdb.dbo.sp_add_jobstep @job_name = N'X', @step_name = N'a', @command = N'EXEC dbo.SP_A'"
        j = sql_scripts.ler_job(texto, 'X')
        self.assertFalse(j['completo'])
        self.assertEqual(j['faltando'], ['agenda (sp_add_jobschedule)', 'servidor (sp_add_jobserver)'])
        self.assertEqual(sql_scripts.ler_job('SELECT 1')['faltando'][0], 'criação do job (sp_add_job)')
        fantasma = "EXEC msdb.dbo.sp_add_job @job_name=N'J'\nEXEC msdb.dbo.sp_update_jobstep @job_name=N'J', @step_id=3, @command=N'x'"
        self.assertEqual(sql_scripts.ler_job(fantasma)['passos'], [])

    def test_traducao_da_agenda(self):
        t = sql_scripts.traduzir_agenda
        casos = [
            ({'@freq_type': 4, '@freq_interval': 1, '@freq_subday_type': 1, '@active_start_time': 30000}, 'Todo dia, às 03:00'),
            ({'@freq_type': 4, '@freq_interval': 2, '@freq_subday_type': 4, '@freq_subday_interval': 10,
              '@active_start_time': 60000, '@active_end_time': 220000}, 'A cada 2 dias, a cada 10 min, das 06:00 às 22:00'),
            ({'@freq_type': 4, '@freq_interval': 1, '@freq_subday_type': 8, '@freq_subday_interval': 1}, 'Todo dia, a cada hora, o dia todo'),
            ({'@freq_type': 8, '@freq_interval': 2 | 8 | 32, '@freq_recurrence_factor': 1, '@active_start_time': 80000},
             'Toda semana (segunda, quarta e sexta), às 08:00'),
            ({'@freq_type': 8, '@freq_interval': 1 | 64, '@freq_recurrence_factor': 2, '@active_start_time': 0},
             'A cada 2 semanas (domingo e sábado), às 00:00'),
            ({'@freq_type': 16, '@freq_interval': 5, '@freq_recurrence_factor': 1, '@active_start_time': 23000}, 'Todo mês, no dia 5, às 02:30'),
            ({'@freq_type': 32, '@freq_interval': 2, '@freq_relative_interval': 1, '@freq_recurrence_factor': 1, '@active_start_time': 70000},
             'Todo mês, na primeira segunda-feira, às 07:00'),
            ({'@freq_type': 32, '@freq_interval': 8, '@freq_relative_interval': 16, '@freq_recurrence_factor': 3},
             'A cada 3 meses, no último dia, às 00:00'),
            ({'@freq_type': 1, '@active_start_date': 20261005, '@active_start_time': 101500}, 'Uma vez, em 05/10/2026, às 10:15'),
            ({'@freq_type': 64}, 'Quando o SQL Server Agent inicia'),
            ({'@freq_type': 4, '@freq_interval': 1, '@freq_subday_type': 4, '@freq_subday_interval': 5, '@active_end_date': 20261231},
             'Todo dia, a cada 5 min, o dia todo, até 31/12/2026'),
        ]
        for params, esperado in casos:
            self.assertEqual(t(params), esperado, params)


# ---------- repositório: validação ----------

class TestValidacao(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.fechar()

    def test_programa_valido(self):
        pasta = self.repo.programa('meu-programa', programa_valido(), [('sql/01_SP_X.sql', 'CREATE PROCEDURE dbo.SP_X AS SELECT 1'),
                                                                       ('docs/fluxo.png', b'\x89PNG\r\n\x1a\n')])
        p = cat.ler_programa(pasta)
        self.assertEqual(p['erros'], [])
        self.assertEqual(p['objetos'][0]['script_status'], 'ok')
        self.assertEqual(p['anexos'][0]['visual'], 'imagem')
        self.assertEqual(p['arquivos_sql'], ['sql/01_SP_X.sql'])
        self.assertFalse(p['removivel'])  # tem sql/

    def test_erros_amigaveis(self):
        dados = programa_valido(id='outro', situacao='ativo', atualizado_em='ontem', objetos=[
            {'tipo': 'procedure', 'nome': 'SP_SEM_ESQUEMA', 'script': {'caminho': 'sql/x.sql'}},
            {'tipo': 'macro', 'nome': 'dbo.X'},
            {'tipo': 'view', 'nome': 'dbo.V', 'script': {'caminho': '../../fora.sql'}},
            {'tipo': 'job', 'nome': 'JOB_SEM_SCRIPT'},
            {'tipo': 'tabela', 'nome': 'dbo.T', 'script': {'repo': 'nao é repo', 'caminho': 'x.sql'}},
            {'tipo': 'trigger', 'nome': 'dbo.TR', 'script': {'caminho': 'sql/tr.sql'}},
            {'tipo': 'trigger', 'nome': 'dbo.tr', 'script': {'caminho': 'sql/tr.sql'}},
        ], anexos=[{'arquivo': 'C:/Windows/win.ini'}, {'arquivo': 'docs/../../../fora.txt'}, {'titulo': 'sem arquivo'}])
        p = cat.ler_programa(self.repo.programa('meu-programa', dados))
        texto = '\n'.join(p['erros'])
        for trecho in ('"id"', '"situacao" inválida', '"atualizado_em"', 'SP_SEM_ESQUEMA', "'macro'", 'dbo.V precisa ser um arquivo .sql',
                       'JOB_SEM_SCRIPT', 'org/repositorio', 'aparece duas vezes', 'win.ini', 'fora.txt', 'não tem "arquivo"'):
            self.assertIn(trecho, texto)
        self.assertEqual([o['nome'] for o in p['objetos']], ['dbo.V', 'JOB_SEM_SCRIPT', 'dbo.T', 'dbo.TR'])
        self.assertEqual(p['anexos'], [])

    def test_json_quebrado_e_pasta_fora_do_padrao(self):
        p = cat.ler_programa(self.repo.programa('Pasta_Errada', '{ isto não é json'))
        self.assertIn('ilegível', p['erros'][0])
        self.assertEqual(p['objetos'], [])

    def test_caminho_seguro(self):
        base = self.repo.dir
        (base / 'a').mkdir()
        self.assertEqual(cat.caminho_seguro(base, 'a/b.sql'), (base / 'a' / 'b.sql').resolve())
        self.assertEqual(cat.caminho_seguro(base, 'a\\b.sql'), (base / 'a' / 'b.sql').resolve())
        for ruim in ('../x', 'a/../../x', '/etc/passwd', 'C:\\Windows\\win.ini', '\\\\servidor\\c$\\x', '', '.', None, 'a/\x00b'):
            self.assertIsNone(cat.caminho_seguro(base, ruim), ruim)

    def test_script_em_outro_repositorio(self):
        apps = Path(self.repo.tmp.name) / 'apps'
        (apps / 'SM-ENVIA').mkdir(parents=True)
        (apps / 'SM-ENVIA' / 'TR.sql').write_text('CREATE TRIGGER dbo.TR ON dbo.MANIFESTOS AFTER INSERT AS SELECT 1', encoding='utf-8')
        dados = programa_valido(objetos=[{'tipo': 'trigger', 'nome': 'dbo.TR', 'script': {'repo': 'empresa/sm-envia', 'caminho': 'TR.sql'}},
                                         {'tipo': 'tabela', 'nome': 'dbo.T', 'script': {'repo': 'empresa/outro', 'caminho': 'T.sql'}}], anexos=[])
        p = cat.ler_programa(self.repo.programa('meu-programa', dados))
        self.assertEqual([o['script_status'] for o in p['objetos']], ['ok', 'outro_repo'])
        self.assertIn('CREATE TRIGGER', cat.texto_script(p['objetos'][0]))
        with self.assertRaises(cat.ErroCadastro):
            cat.texto_script(p['objetos'][1])
        # Nada fora de .sql nos clones dos sistemas (lá ficam .env e credenciais).
        (apps / 'SM-ENVIA' / '.env').write_text('DB_PASSWORD=segredo', encoding='utf-8')
        for caminho in ('.env', '.git/config', 'credenciais.json', 'sub/.oculto/x.sql'):
            erros = []
            item = cat.validar_objeto({'tipo': 'tabela', 'nome': 'dbo.T', 'script': {'repo': 'empresa/sm-envia', 'caminho': caminho}},
                                      self.repo.dir, erros)
            self.assertIsNone(item['script_local'], caminho)
            self.assertIn('.sql', erros[0])

    def test_like_do_sql_server(self):
        r = cat.like_para_regex
        self.assertTrue(r('%_WPP').match('MANIFESTOS_FILA_WPP'))
        self.assertTrue(r('%_WPP').match('XWPP'))       # "_" do LIKE é qualquer caractere
        self.assertFalse(r('%_WPP').match('WPP'))
        self.assertTrue(r('sp_dba%').match('SP_DBA_BACKUP'))
        self.assertTrue(r('TB[_]X').match('TB_X'))
        self.assertFalse(r('TB[_]X').match('TBAX'))
        self.assertTrue(r('[^A]BC').match('XBC'))
        self.assertFalse(r('A.C').match('ABC'))         # ponto é literal


# ---------- banco: só leitura ----------

class TestSoLeitura(unittest.TestCase):
    PROIBIDAS = re.compile(r'\b(INSERT|UPDATE|DELETE|MERGE|EXEC|EXECUTE|ALTER|CREATE|DROP|TRUNCATE|GRANT|DENY|REVOKE|BACKUP|RESTORE|DBCC|INTO|msdb)\b', re.I)

    def test_consultas_fixas_sao_select_em_sys(self):
        for sql in sql_banco.CONSULTAS:
            self.assertTrue(sql.strip().upper().startswith('SELECT'), sql)
            self.assertIsNone(self.PROIBIDAS.search(sql), sql)
            self.assertNotIn(';', sql)
            for tabela in re.findall(r'\b(?:FROM|JOIN)\s+([\w.]+)', sql, re.I):
                self.assertTrue(tabela.lower().startswith('sys.'), tabela)

    def test_modulo_sem_comando_de_escrita(self):
        # Mesmo teste do critério de pronto: grep por INSERT|UPDATE|DELETE|EXEC|ALTER|CREATE|DROP no módulo.
        fonte = (PAINEL / 'sql_banco.py').read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'INSERT|UPDATE|DELETE|EXEC|ALTER|CREATE|DROP', fonte), [])

    def test_ler_recusa_sql_que_nao_e_da_lista(self):
        c = sql_banco.Conexao()
        c.conn = mock.Mock()
        with self.assertRaises(ValueError):
            c._ler('SELECT 1')
        c.conn.cursor.assert_not_called()

    def test_conexao_autocommit_timeout_app_e_senha_escapada(self):
        falso = mock.Mock()
        falso.Error = Exception
        with mock.patch.object(sql_banco, 'pyodbc', falso), \
                mock.patch.dict(os.environ, {'DB_SERVER': 's,1433', 'DB_USERNAME': 'u', 'DB_PASSWORD': 'a;b}c', 'DB_TRUSTED_CONNECTION': 'no'}):
            with sql_banco.Conexao():
                pass
        args, kwargs = falso.connect.call_args
        self.assertTrue(kwargs['autocommit'])
        self.assertEqual(kwargs['timeout'], sql_banco.TIMEOUT_LOGIN)
        self.assertIn('APP=painel-empresa', args[0])
        self.assertIn('PWD={a;b}}c}', args[0])
        self.assertEqual(falso.connect.return_value.timeout, sql_banco.TIMEOUT_CONSULTA)
        falso.connect.return_value.close.assert_called_once()

    def test_erro_do_driver_nao_vaza_login(self):
        class Erro(Exception):
            pass
        falso = mock.Mock(Error=Erro)
        falso.connect.side_effect = Erro('28000', "[Microsoft][ODBC Driver 17] Login failed for user 'usuario_real'.")
        with mock.patch.object(sql_banco, 'pyodbc', falso):
            with self.assertRaises(sql_banco.ErroBanco) as ctx:
                sql_banco.Conexao().__enter__()
        self.assertNotIn('usuario_real', str(ctx.exception))
        self.assertIn('recusou o login', str(ctx.exception))

    def test_nome_vai_como_parametro(self):
        self.assertEqual(cat.nome_para_object_id('dbo.X'), '[dbo].[X]')
        self.assertEqual(cat.nome_para_object_id("dbo.a]'; DROP TABLE x--"), "[dbo].[a]]'; DROP TABLE x--]")
        with self.assertRaises(cat.ErroCadastro):
            cat.validar_nome_livre('sem_esquema')


# ---------- catálogo com banco simulado ----------

class TestCatalogo(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        limpar_cache()
        BancoFalso.falhar = False
        BancoFalso.nomes_pedidos = []
        BancoFalso.objetos = {
            'dbo.sp_x': info('dbo.SP_X', 'procedure'),
            'dbo.tr_y': info('dbo.TR_Y', 'trigger', tabela='dbo.MANIFESTOS', desabilitada=True, instead_of=False),
            'dbo.v_errada': info('dbo.V_ERRADA', 'procedure'),
        }
        self.p = mock.patch.object(sql_banco, 'Conexao', BancoFalso)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.repo.fechar()
        limpar_cache()

    def montar(self):
        job_ok = JOB_SSMS.replace("@enabled=0,", "@enabled=1,")
        self.repo.programa('prog-a', programa_valido(id='prog-a', objetos=[
            {'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': {'caminho': 'sql/x.sql'}},
            {'tipo': 'trigger', 'nome': 'dbo.TR_Y', 'script': {'caminho': 'sql/y.sql'}},
            {'tipo': 'tabela', 'nome': 'dbo.SUMIU', 'script': {'caminho': 'sql/sumiu.sql'}},
            {'tipo': 'view', 'nome': 'dbo.V_ERRADA'},
            {'tipo': 'job', 'nome': 'JOB_SSMS', 'script': {'caminho': 'sql/job.sql'}},
            {'tipo': 'job', 'nome': 'JOB_INCOMPLETO', 'script': {'caminho': 'sql/job2.sql'}},
        ], anexos=[]), [('sql/x.sql', 'CREATE PROCEDURE dbo.SP_X AS SELECT 1'), ('sql/y.sql', '-'), ('sql/job.sql', JOB_SSMS),
                        ('sql/job2.sql', "EXEC msdb.dbo.sp_add_job @job_name = N'JOB_INCOMPLETO'")])
        self.repo.programa('prog-b', '{"id": "prog-b", "situacao": "x"}')
        (self.repo.dir / 'programas' / 'prog-a' / 'sql' / 'job.sql').write_text(job_ok, encoding='utf-8')

    def test_catalogo_e_atencao(self):
        self.montar()
        c = cat.catalogo()
        a, b = c['programas']
        vivos = {o['nome']: o.get('ao_vivo', {}).get('estado') for o in a['objetos']}
        self.assertEqual(vivos['dbo.SP_X'], 'existe')
        self.assertEqual(vivos['dbo.SUMIU'], 'nao_existe')
        self.assertEqual(a['ultima_alteracao'], '2026-10-01T16:32:51')
        self.assertNotIn('definicao', a['objetos'][0]['ao_vivo'])
        job = next(o for o in a['objetos'] if o['nome'] == 'JOB_SSMS')['job']
        self.assertEqual(job['fonte'], 'repositorio')
        self.assertEqual(job['passos'][0]['chama'][0], {'nome': 'dbo.SP_UM', 'programa': None, 'existe': False})
        titulos = [i['titulo'] for i in c['atencao']]
        self.assertIn('dbo.SUMIU não existe no banco', titulos)
        self.assertIn('Trigger desabilitada: dbo.TR_Y', titulos)
        self.assertIn('dbo.V_ERRADA é SP no banco', titulos)
        self.assertIn('dbo.V_ERRADA sem script no repositório', titulos)
        self.assertIn('Job sem script completo no repositório: JOB_INCOMPLETO', titulos)
        self.assertIn('Cadastro inválido: prog-b', titulos)
        self.assertEqual(c['atencao'][0]['nivel'], 'erro')
        self.assertIn('"situacao" inválida', ' '.join(b['erros']))
        # O msdb nunca é consultado: só nomes de objetos do banco (e os chamados pelos passos) vão ao OBJECT_ID.
        self.assertFalse(any('msdb' in n.lower() or 'job' in n.lower() for n in BancoFalso.nomes_pedidos))

    def test_job_desabilitado_no_script(self):
        self.repo.programa('prog-c', programa_valido(id='prog-c', objetos=[{'tipo': 'job', 'nome': 'JOB_SSMS', 'script': {'caminho': 'sql/j.sql'}}],
                                                     anexos=[]), [('sql/j.sql', JOB_SSMS)])
        titulos = [i['titulo'] for i in cat.catalogo()['atencao']]
        self.assertIn('Job desabilitado no script: JOB_SSMS', titulos)

    def test_cache_e_banco_fora(self):
        self.montar()
        cat.catalogo()
        n = len(BancoFalso.nomes_pedidos)
        cat.catalogo()
        self.assertEqual(len(BancoFalso.nomes_pedidos), n)  # dentro do TTL: nada vai ao banco
        cat.catalogo(forcar=True)
        self.assertGreater(len(BancoFalso.nomes_pedidos), n)
        limpar_cache()
        BancoFalso.falhar = True
        c = cat.catalogo()
        self.assertIn('Não consegui ler o banco', [i['titulo'] for i in c['atencao']])
        self.assertEqual({o['ao_vivo']['estado'] for o in c['programas'][0]['objetos'] if o['tipo'] != 'job'}, {'sem_leitura'})
        BancoFalso.falhar = False
        cat.catalogo()  # logo depois da falha não tenta de novo (espera ESPERA_APOS_FALHA)
        self.assertEqual(cat.estado_banco()['ok'], False)

    def test_descoberta(self):
        self.montar()
        apps = Path(self.repo.tmp.name) / 'apps' / 'sistema'
        (apps / 'sql').mkdir(parents=True)
        (apps / 'sql' / 'cria.sql').write_text('CREATE TABLE dbo.FILA_NOVA (x int)\nGO\nCREATE PROCEDURE dbo.SP_DBA_LIMPA AS SELECT 1\n'
                                               '-- CREATE VIEW dbo.SO_COMENTARIO\nSELECT * FROM dbo.MANIFESTOS', encoding='utf-8')
        (apps / 'node_modules').mkdir()
        (apps / 'node_modules' / 'x.sql').write_text('CREATE TABLE dbo.DE_DEPENDENCIA (x int)', encoding='utf-8')
        BancoFalso.lista = [{'nome': f'dbo.{n}', 'nome_curto': n, 'tipo': t, 'criado': None, 'alterado': f'2026-0{i + 1}-01T00:00:00'}
                            for i, (n, t) in enumerate([('FILA_NOVA', 'tabela'), ('SP_DBA_LIMPA', 'procedure'), ('SO_COMENTARIO', 'view'),
                                                        ('MANIFESTOS', 'tabela'), ('SP_X', 'procedure'), ('ALERTA_RAIO_NOVO', 'procedure'),
                                                        ('F_RAIO_VEICULO_PARCEIRO', 'funcao'), ('DE_DEPENDENCIA', 'tabela'), ('X_WPP', 'tabela')])]
        d = cat.descobrir(forcar=True)
        self.assertEqual([o['nome'] for o in d['fortes']], ['dbo.FILA_NOVA'])
        self.assertEqual(d['fortes'][0]['origens'][0]['caminho'], 'sql/cria.sql')
        self.assertEqual([o['nome'] for o in d['por_padrao']], ['dbo.X_WPP', 'dbo.ALERTA_RAIO_NOVO'])
        busca = cat.buscar('raio', 'procedure')
        self.assertEqual([o['nome'] for o in busca['itens']], ['dbo.ALERTA_RAIO_NOVO'])
        self.assertEqual(cat.buscar('SP_X')['itens'][0]['programa'], 'prog-a')
        self.assertEqual(cat.buscar('', '', '2026-08-01')['total'], 2)

    def test_baseline_de_tabela(self):
        BancoFalso.objetos['dbo.fila'] = info('dbo.FILA', 'tabela', linhas=3, n_colunas=2, definicao=None)
        _, texto = cat.baseline('dbo.FILA')
        self.assertTrue(texto.startswith('-- Exportado do banco em '))
        self.assertIn('    [ID] INT IDENTITY(1,1) NOT NULL,\n    [STATUS] CHAR(1) NULL DEFAULT (\'P\'),\n    PRIMARY KEY CLUSTERED ([ID])', texto)
        self.assertIn('CREATE NONCLUSTERED INDEX [IX_STATUS] ON [dbo].[FILA] ([STATUS] DESC) INCLUDE ([ID]);', texto)


# ---------- escrita: anexos, cadastro e git ----------

class TestEscrita(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(git=True)
        self.pasta = self.repo.programa('meu-programa', programa_valido(objetos=[], anexos=[]))
        self.repo.git('add', '-A')
        self.repo.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'programa')
        self.repo.git('push', '-q')
        sql_escrita._git.update(erro=None, cache=None, falhou_rede_em=0.0)

    def tearDown(self):
        self.repo.fechar()

    def arquivo(self, nome, conteudo):
        return FileStorage(stream=io.BytesIO(conteudo), filename=nome)

    def test_nome_do_anexo_sanitizado(self):
        self.assertEqual(sql_escrita.nome_anexo('../../Fluxo final.PNG'), 'Fluxo_final.PNG')
        self.assertEqual(sql_escrita.nome_anexo('C:\\temp\\a.pdf'), 'C_temp_a.pdf')
        for ruim in ('x.svg', 'x.SVG', 'x.exe', 'semextensao', '..', '', 'x.json', 'x.html.svg'):
            with self.assertRaises(cat.ErroCadastro, msg=ruim):
                sql_escrita.nome_anexo(ruim)

    def test_conteudo_confere_com_a_extensao(self):
        for nome, dados in (('a.png', b'GIF89a...'), ('a.pdf', b'<html>'), ('a.webp', b'RIFF0000WAVE'), ('a.txt', b'\x00\x01bin')):
            with self.assertRaises(cat.ErroCadastro, msg=nome):
                sql_escrita.adicionar_anexo('meu-programa', self.arquivo(nome, dados), '', '')

    def test_anexo_commit_push_e_substituir(self):
        r = sql_escrita.adicionar_anexo('meu-programa', self.arquivo('../fluxo.pdf', b'%PDF-1.7 ...'), 'Fluxo', 'desc')
        self.assertEqual(r, {'arquivo': 'docs/fluxo.pdf', 'commit': True, 'enviado': True, 'erro_envio': None})
        self.assertTrue((self.pasta / 'docs' / 'fluxo.pdf').is_file())
        self.assertFalse((self.repo.dir / 'programas' / 'fluxo.pdf').exists())
        dados = json.loads((self.pasta / 'programa.json').read_text(encoding='utf-8'))
        self.assertEqual(dados['anexos'], [{'arquivo': 'docs/fluxo.pdf', 'titulo': 'Fluxo', 'descricao': 'desc'}])
        log = self.repo.git('log', '-1', '--format=%an|%s')
        self.assertEqual(log.strip(), 'Painel do servidor|painel: adiciona anexo docs/fluxo.pdf em meu-programa')
        self.assertEqual(self.repo.git('rev-parse', 'HEAD'), subprocess.run(['git', '-C', str(self.repo.remoto), 'rev-parse', 'main'],
                                                                             capture_output=True, text=True).stdout)
        with self.assertRaises(cat.ErroCadastro) as ctx:
            sql_escrita.adicionar_anexo('meu-programa', self.arquivo('fluxo.pdf', b'%PDF-2'), '', '')
        self.assertEqual((ctx.exception.status, ctx.exception.extra['existe']), (409, True))
        sql_escrita.adicionar_anexo('meu-programa', self.arquivo('fluxo.pdf', b'%PDF-2'), 'Novo', '', substituir=True)
        self.assertEqual((self.pasta / 'docs' / 'fluxo.pdf').read_bytes(), b'%PDF-2')
        dados = json.loads((self.pasta / 'programa.json').read_text(encoding='utf-8'))
        self.assertEqual(len(dados['anexos']), 1)
        sql_escrita.remover_anexo('meu-programa', 'docs/fluxo.pdf', apagar_arquivo=True)
        self.assertFalse((self.pasta / 'docs' / 'fluxo.pdf').exists())

    def test_push_falhou_nao_perde_nada(self):
        fora = self.repo.remoto.with_name('fora.git')
        self.repo.remoto.rename(fora)
        r = sql_escrita.editar_programa('meu-programa', {'nome': 'Novo nome', 'situacao': 'teste'})
        self.assertEqual((r['commit'], r['enviado']), (True, False))
        self.assertIn('repositório remoto', r['erro_envio'])
        self.assertEqual(sql_escrita.estado_git()['pendentes'], 1)
        self.assertEqual(json.loads((self.pasta / 'programa.json').read_text(encoding='utf-8'))['nome'], 'Novo nome')
        fora.rename(self.repo.remoto)
        self.assertEqual(sql_escrita.enviar_pendentes(), {'enviado': True, 'erro': None})
        sql_escrita._git['cache'] = None
        self.assertEqual(sql_escrita.estado_git()['pendentes'], 0)

    def test_objeto_cadastro_e_remocao(self):
        (self.pasta / 'sql').mkdir()
        (self.pasta / 'sql' / '01_SP_A.sql').write_text('CREATE PROCEDURE dbo.SP_A AS SELECT 1', encoding='utf-8')
        sql_escrita.adicionar_objeto('meu-programa', {'tipo': 'procedure', 'nome': 'dbo.SP_A', 'script_modo': 'arquivo', 'caminho': 'sql/01_SP_A.sql'})
        texto = (self.pasta / 'programa.json').read_text(encoding='utf-8')
        self.assertIn('"script": { "caminho": "sql/01_SP_A.sql" }', texto)  # mesmo estilo dos arquivos escritos à mão
        with self.assertRaises(cat.ErroCadastro):  # duplicado
            sql_escrita.adicionar_objeto('meu-programa', {'tipo': 'procedure', 'nome': 'dbo.sp_a', 'script_modo': 'nenhum'})
        with self.assertRaises(cat.ErroCadastro):  # job sem script
            sql_escrita.adicionar_objeto('meu-programa', {'tipo': 'job', 'nome': 'J', 'script_modo': 'nenhum'})
        with self.assertRaises(cat.ErroCadastro):  # arquivo que não existe
            sql_escrita.adicionar_objeto('meu-programa', {'tipo': 'view', 'nome': 'dbo.V', 'script_modo': 'arquivo', 'caminho': 'sql/nao.sql'})
        sql_escrita.remover_objeto('meu-programa', 'procedure', 'dbo.SP_A')
        self.assertEqual(json.loads((self.pasta / 'programa.json').read_text(encoding='utf-8'))['objetos'], [])
        self.assertTrue((self.pasta / 'sql' / '01_SP_A.sql').exists())  # o script fica

    def test_criar_e_remover_programa(self):
        r = sql_escrita.criar_programa({'id': 'novo-prog', 'nome': 'Novo', 'situacao': 'teste'})
        self.assertTrue(r['enviado'])
        pasta = self.repo.dir / 'programas' / 'novo-prog'
        self.assertEqual(cat.ler_programa(pasta)['erros'], [])
        for ruim in ('Novo_Prog', '../x', 'novo-prog'):
            with self.assertRaises(cat.ErroCadastro):
                sql_escrita.criar_programa({'id': ruim, 'nome': 'X', 'situacao': 'teste'})
        with self.assertRaises(cat.ErroCadastro):
            sql_escrita.remover_programa('novo-prog', 'errado')
        (pasta / 'sql').mkdir()
        (pasta / 'sql' / 'a.sql').write_text('x', encoding='utf-8')
        with self.assertRaises(cat.ErroCadastro):  # tem script: só pelo repositório
            sql_escrita.remover_programa('novo-prog', 'novo-prog')
        (pasta / 'sql' / 'a.sql').unlink()
        (pasta / 'sql').rmdir()
        sql_escrita.remover_programa('novo-prog', 'novo-prog')
        self.assertFalse(pasta.exists())
        self.assertIn('painel: remove programa em novo-prog', self.repo.git('log', '-1', '--format=%s'))

    def test_ignorar(self):
        sql_escrita.ignorar('dbo.SP_DO_ERP')
        self.assertIn('SP_DO_ERP', json.loads((self.repo.dir / 'config.json').read_text(encoding='utf-8'))['ignorar'])
        with self.assertRaises(cat.ErroCadastro):
            sql_escrita.ignorar('dbo.SP_DBA_QUALQUER')  # já casa com SP_DBA%


# ---------- "Atualizar repositório com o banco" ----------

class TestTrocarLote(unittest.TestCase):
    def test_mantem_create_or_alter_e_o_resto_do_arquivo(self):
        texto = ('-- cabeçalho do arquivo\nGO\nCREATE OR ALTER FUNCTION dbo.FN_A() RETURNS INT AS BEGIN RETURN 1 END\nGO\n\n'
                 '-- motivo antigo\nCREATE OR ALTER PROCEDURE dbo.SP_X\nAS\nSELECT 1\nGO\nGRANT EXEC ON dbo.SP_X TO x\nGO\n')
        banco = "\r\nCREATE   PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 'a  \r\nb'\r\n\r\n"
        novo = sql_escrita.trocar_lote(texto, 'dbo.SP_X', banco)
        self.assertIn('CREATE OR ALTER FUNCTION dbo.FN_A()', novo)
        # Espaço no fim da linha dentro da string fica; só as linhas em branco das pontas saem.
        self.assertIn("GO\n\nCREATE OR ALTER PROCEDURE dbo.SP_X\nAS\nSELECT 'a  \nb'\nGO\nGRANT EXEC", novo)
        self.assertNotIn('motivo antigo', novo)
        self.assertNotIn('\r', novo)

    def test_cabecalho_segue_o_comando_do_script(self):
        self.assertEqual(sql_comparar.cabecalho_como('CREATE   PROC dbo.A AS SELECT 1', 'alter'), 'ALTER PROC dbo.A AS SELECT 1')
        self.assertEqual(sql_comparar.cabecalho_como('-- CREATE VIEW x\nCREATE VIEW dbo.V AS SELECT 1', 'create_or_alter'),
                         '-- CREATE VIEW x\nCREATE OR ALTER VIEW dbo.V AS SELECT 1')

    def test_script_sem_o_objeto(self):
        with self.assertRaises(cat.ErroCadastro):
            sql_escrita.trocar_lote('CREATE PROCEDURE dbo.OUTRA AS SELECT 1', 'dbo.SP_X', 'CREATE PROCEDURE dbo.SP_X AS SELECT 1')


class TestScriptDoBanco(unittest.TestCase):
    def setUp(self):
        self.banco = mock.patch.object(sql_banco, 'Conexao', BancoFalso)
        self.banco.start()
        BancoFalso.falhar = False
        BancoFalso.objetos = {'dbo.sp_x': info('dbo.SP_X', 'procedure', definicao='CREATE   PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 2\r\n'),
                              'dbo.fila': info('dbo.FILA', 'tabela', definicao=None),
                              'dbo.sp_novo': info('dbo.SP_NOVO', 'procedure'),
                              'dbo.sp_fora': info('dbo.SP_FORA', 'procedure')}
        limpar_cache()
        objetos = [{'tipo': 'procedure', 'nome': 'dbo.SP_X', 'script': {'caminho': 'sql/01_SP_X.sql'}, 'observacao': ''},
                   {'tipo': 'tabela', 'nome': 'dbo.FILA', 'script': {'caminho': 'sql/02_FILA.sql'}, 'observacao': ''},
                   {'tipo': 'procedure', 'nome': 'dbo.SP_NOVO', 'script': None, 'observacao': ''},
                   {'tipo': 'procedure', 'nome': 'dbo.SP_FORA', 'script': {'repo': 'empresa/sm-envia', 'caminho': 'sql/x.sql'}, 'observacao': ''},
                   {'tipo': 'job', 'nome': 'JOB_X', 'script': {'caminho': 'sql/03_JOB.sql'}, 'observacao': ''}]
        self.repo = Repo(git=True)
        self.pasta = self.repo.programa('meu-programa', programa_valido(objetos=objetos, anexos=[]), arquivos=[
            ('sql/01_SP_X.sql', b'\xef\xbb\xbf-- topo\r\nGO\r\nCREATE OR ALTER PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 1\r\nGO\r\n'),
            ('sql/02_FILA.sql', b'CREATE TABLE dbo.FILA (ID INT NOT NULL)\nGO\n'),
            ('sql/03_JOB.sql', b"EXEC msdb.dbo.sp_add_job @job_name = N'JOB_X'\n")])
        self.repo.git('add', '-A')
        self.repo.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'programa')
        self.repo.git('push', '-q')
        sql_escrita._git.update(erro=None, cache=None, falhou_rede_em=0.0)

    def tearDown(self):
        self.repo.fechar()
        self.banco.stop()

    def ultimo_commit(self):
        return self.repo.git('log', '-1', '--format=%s').strip()

    def test_atualiza_so_o_lote_mantendo_bom_e_crlf(self):
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_X')
        self.assertEqual((r['acao'], r['commit'], r['enviado']), ('atualizado', True, True))
        dados = (self.pasta / 'sql' / '01_SP_X.sql').read_bytes()
        self.assertEqual(dados, b'\xef\xbb\xbf-- topo\r\nGO\r\nCREATE OR ALTER PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 2\r\nGO\r\n')
        self.assertIn('painel: atualiza script de SP dbo.SP_X com o banco em meu-programa', self.ultimo_commit())
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_X')
        self.assertEqual((r['acao'], r['commit']), ('igual', False))

    def test_tabela_troca_o_arquivo_inteiro(self):
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'tabela', 'dbo.FILA')
        self.assertEqual(r['acao'], 'atualizado')
        texto = (self.pasta / 'sql' / '02_FILA.sql').read_text(encoding='utf-8')
        self.assertTrue(texto.startswith('-- Exportado do banco em '))
        self.assertIn('[STATUS] CHAR(1) NULL', texto)
        # Já com a mesma estrutura: nada muda (a data do cabeçalho não gera commit novo).
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'tabela', 'dbo.FILA')
        self.assertEqual((r['acao'], r['commit']), ('igual', False))

    def test_utf16_continua_utf16(self):
        (self.pasta / 'sql' / '01_SP_X.sql').write_bytes(b'\xff\xfe' + 'CREATE PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 1\r\n'.encode('utf-16-le'))
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.sp_x')  # nome em minúsculas
        self.assertEqual(r['acao'], 'atualizado')
        self.assertEqual((self.pasta / 'sql' / '01_SP_X.sql').read_bytes(),
                         b'\xff\xfe' + 'CREATE PROCEDURE dbo.SP_X\r\nAS\r\nSELECT 2\r\n'.encode('utf-16-le'))
        self.assertIn('SP dbo.SP_X com o banco', self.ultimo_commit())  # nome como no catálogo

    def test_tabela_com_carga_de_dados_recusa(self):
        (self.pasta / 'sql' / '02_FILA.sql').write_text('CREATE TABLE dbo.FILA (ID INT)\nGO\nINSERT INTO dbo.FILA VALUES (1)\n', encoding='utf-8')
        with self.assertRaisesRegex(cat.ErroCadastro, 'carga de dados'):
            sql_escrita.atualizar_script_do_banco('meu-programa', 'tabela', 'dbo.FILA')

    def test_sem_script_exporta_e_liga_no_programa(self):
        r = sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_NOVO')
        self.assertEqual((r['acao'], r['caminho']), ('exportado', 'sql/04_SP_NOVO.sql'))
        self.assertTrue((self.pasta / 'sql' / '04_SP_NOVO.sql').read_text(encoding='utf-8').startswith('-- Exportado do banco em '))
        self.assertIn('"script": { "caminho": "sql/04_SP_NOVO.sql" }', (self.pasta / 'programa.json').read_text(encoding='utf-8'))

    def test_recusas(self):
        with self.assertRaisesRegex(cat.ErroCadastro, 'sm-envia'):
            sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_FORA')
        with self.assertRaisesRegex(cat.ErroCadastro, 'msdb'):
            sql_escrita.atualizar_script_do_banco('meu-programa', 'job', 'JOB_X')
        with self.assertRaises(cat.ErroCadastro):  # não está no programa
            sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_OUTRA')
        BancoFalso.objetos['dbo.sp_x'] = info('dbo.SP_X', 'view', definicao='CREATE VIEW dbo.SP_X AS SELECT 1')
        limpar_cache()
        with self.assertRaisesRegex(cat.ErroCadastro, 'é view'):  # tipo diferente no banco
            sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_X')
        BancoFalso.falhar = True
        limpar_cache()
        with self.assertRaises(sql_banco.ErroBanco):
            sql_escrita.atualizar_script_do_banco('meu-programa', 'procedure', 'dbo.SP_X')
        self.assertEqual(self.ultimo_commit(), 'programa')  # nada foi gravado


# ---------- rotas ----------

class TestRotas(unittest.TestCase):
    def setUp(self):
        import app as painel
        self.painel = painel
        self.repo = Repo()
        self.pasta = self.repo.programa('meu-programa', programa_valido(objetos=[], anexos=[
            {'arquivo': 'docs/f.png', 'titulo': 'f'}, {'arquivo': 'docs/p.pdf', 'titulo': 'p'}, {'arquivo': 'docs/x.html', 'titulo': 'x'}]),
            [('docs/f.png', b'\x89PNG\r\n\x1a\n'), ('docs/p.pdf', b'%PDF-1'), ('docs/x.html', '<script>alert(1)</script>'),
             ('docs/fora.png', b'\x89PNG\r\n\x1a\n')])
        self.cli = painel.app.test_client()
        with self.cli.session_transaction() as s:
            logar(s)
            s['csrf'] = 'tok'

    def tearDown(self):
        self.repo.fechar()

    def anexo(self, arquivo, **extra):
        return self.cli.get('/api/sql/programas/meu-programa/anexo', query_string={'arquivo': arquivo, **extra})

    def test_cabecalhos_dos_anexos(self):
        r = self.anexo('docs/f.png')
        self.assertEqual((r.status_code, r.mimetype), (200, 'image/png'))
        self.assertEqual(r.headers['X-Frame-Options'], 'DENY')
        self.assertIn('sandbox', r.headers['Content-Security-Policy'])
        r = self.anexo('docs/p.pdf')
        self.assertEqual((r.mimetype, r.headers['X-Frame-Options']), ('application/pdf', 'SAMEORIGIN'))
        self.assertIn("frame-ancestors 'self'", r.headers['Content-Security-Policy'])
        self.assertTrue(r.headers['Content-Disposition'].startswith('inline'))
        r = self.anexo('docs/x.html')
        self.assertEqual(r.mimetype, 'application/octet-stream')
        self.assertTrue(r.headers['Content-Disposition'].startswith('attachment'))
        self.assertEqual(r.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.anexo('docs/fora.png').status_code, 404)  # só o que está na lista
        self.assertEqual(self.anexo('../meu-programa/docs/f.png').status_code, 404)
        # As outras páginas continuam com DENY e frame-ancestors 'none'.
        r = self.cli.get('/api/sql/programas/nao-existe/anexo?arquivo=x')
        self.assertEqual(r.headers['X-Frame-Options'], 'DENY')
        self.assertIn("frame-ancestors 'none'", r.headers['Content-Security-Policy'])

    def test_limite_de_upload_so_na_rota_de_anexo(self):
        grande = io.BytesIO(b'%PDF-' + b'0' * (26 * 1024 * 1024))
        r = self.cli.post('/api/sql/programas/meu-programa/anexos', headers={'X-CSRF-Token': 'tok'},
                          data={'arquivo': (grande, 'g.pdf')}, content_type='multipart/form-data')
        self.assertEqual(r.status_code, 413)
        self.assertIn('25 MB', r.get_json()['erro'])
        self.assertIn('64 KB', self.cli.post('/api/sql/programas', headers={'X-CSRF-Token': 'tok'}, json={'x': 'y' * 70000}).get_json()['erro'])
        r = self.cli.post('/api/sql/programas', headers={'X-CSRF-Token': 'tok'}, json={'x': 'y' * 70000})
        self.assertEqual(r.status_code, 413)  # o resto continua com 64 KB
        r = self.cli.post('/api/sql/programas/meu-programa/anexos', data={'arquivo': (io.BytesIO(b'%PDF-1'), 'a.pdf')},
                          content_type='multipart/form-data')
        self.assertEqual(r.status_code, 403)  # sem CSRF

    def test_texto_e_script_sem_sair_da_pasta(self):
        (self.pasta / 'LEIAME.md').write_text('oi', encoding='utf-8')
        self.assertEqual(self.cli.get('/api/sql/programas/meu-programa/texto?caminho=LEIAME.md').get_json()['texto'], 'oi')
        for ruim in ('../../config.json', 'programa.json', 'docs/f.png', 'C:/Windows/win.ini'):
            self.assertEqual(self.cli.get('/api/sql/programas/meu-programa/texto', query_string={'caminho': ruim}).status_code, 404, ruim)
        self.assertEqual(self.cli.get('/api/sql/programas/..%2F..%2Fx/texto?caminho=a.md').status_code, 404)


@unittest.skipUnless(REAL, 'defina SQL_TESTE_REAL=1 para ler o banco de verdade (só SELECT em sys.*)')
class TestBancoReal(unittest.TestCase):
    """Leitura real com o login do painel/.env, contra o sql-empresa de SQL_REPO_DIR."""

    @classmethod
    def setUpClass(cls):
        import configuracao
        configuracao.carregar(str(PAINEL))
        limpar_cache()

    def test_objetos_catalogados_existem_e_jobs_chamam_objetos_existentes(self):
        c = cat.catalogo(forcar=True)
        self.assertTrue(c['banco']['ok'], c['banco']['erro'])
        for p in c['programas']:
            self.assertEqual(p['erros'], [], p['id'])
            for o in p['objetos']:
                if o['tipo'] == 'job':
                    self.assertTrue(o['job']['completo'], o['nome'])
                    for passo in o['job']['passos']:
                        self.assertTrue(all(x['existe'] for x in passo['chama']), passo)
                else:
                    self.assertEqual(o['ao_vivo']['estado'], 'existe', o['nome'])
                    self.assertEqual(o['ao_vivo']['tipo'], o['tipo'], o['nome'])

    def test_definicao_e_detalhes(self):
        info, det = cat.objeto_vivo('dbo.SP_AVISO_CHEGADA_V2', detalhes=True)
        self.assertIn('SP_AVISO_CHEGADA_V2', info['definicao'])
        self.assertIn('dbo.VW_PAINEL_ENTREGAS_V4', [d['nome'] for d in det['usa']])
        info, det = cat.objeto_vivo('dbo.FILA_ENVIO_BOT', detalhes=True)
        self.assertEqual(det['colunas'][0]['nome'], 'ID_FILA')
        self.assertGreater(len(cat.lista_banco()), 1000)


if __name__ == '__main__':
    unittest.main()
