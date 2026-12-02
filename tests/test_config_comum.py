"""Configuração comum (config-comum.env): o que fica fora do zip de build e o migrar-env-comum.ps1.

O script roda de verdade (PowerShell) sobre .env fictícios numa pasta temporária (-Raiz), sem ACL
nem reinício de serviço. Rodar da raiz do repositório:
    python -m pytest tests/test_config_comum.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dotenv import dotenv_values

RAIZ_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ_REPO / 'painel'))

import acoes  # noqa: E402
import config  # noqa: E402
import tarefas  # noqa: E402

SCRIPT = RAIZ_REPO / 'scripts' / 'migrar-env-comum.ps1'


class TestVaiNoZip(unittest.TestCase):
    def test_barra_configuracao_e_credenciais(self):
        for nome in ('.env', '.ENV', '.env.bak-20260925-1400', '.env.local', 'config-comum.env', 'CONFIG-COMUM.ENV',
                     'erp-web.env', 'config-comum.env.bak-20260925-1400', 'credenciais.json',
                     'Credenciais.JSON', 'credenciais-antigo.json', 'credenciais (1).json'):
            self.assertFalse(acoes._vai_no_zip(nome), nome)

    def test_deixa_o_resto(self):
        for nome in ('.env.example', 'config-comum.env.example', 'CADASTRO-NF.exe', 'base_library.zip',
                     'python313.dll', 'environment.py', 'config.json', 'uso_ia.log', 'dotenv.py',
                     'credenciais.txt', 'minhas-credenciais.json'):
            self.assertTrue(acoes._vai_no_zip(nome), nome)


ENV_NFT = """# Cadastro de NF
GOOGLE_APPLICATION_CREDENTIALS=credenciais.json
GOOGLE_PROJECT_ID=projeto-ficticio-123
GOOGLE_LOCATION=global
GEMINI_MODEL=gemini-3.5-flash
GEMINI_TIMEOUT_S=120
DB_DRIVER={ODBC Driver 17 for SQL Server}
DB_SERVER=servidor-ficticio,1433
DB_DATABASE=banco_ficticio
DB_USERNAME=usuario_ficticio
DB_PASSWORD="senha #ficticia-nft"
DB_TRUSTED_CONNECTION=no
OUTRA_CHAVE=so-do-nft
"""

ENV_IA = """GOOGLE_APPLICATION_CREDENTIALS=credenciais.json
GOOGLE_PROJECT_ID=projeto-ficticio-123
GOOGLE_LOCATION=global
GEMINI_MODEL=gemini-3.5-flash
GEMINI_TIMEOUT_S=90
DB_DRIVER={ODBC Driver 17 for SQL Server}
DB_SERVER=servidor-ficticio,1433
DB_DATABASE=banco_ficticio
DB_USERNAME=usuario_ficticio
DB_PASSWORD="senha #ficticia-nft"
"""

VALORES_SECRETOS = ('projeto-ficticio-123', 'servidor-ficticio', 'usuario_ficticio', 'senha', 'ficticia-nft',
                    'banco_ficticio', 'so-do-nft')


def efetivo(pasta_sistema, comum):
    """O que configuracao.carregar() entregaria (local > comum), com credenciais resolvidas pelo conteúdo."""
    local = dotenv_values(pasta_sistema / '.env') if (pasta_sistema / '.env').exists() else {}
    comum_vals = dotenv_values(comum) if comum.exists() else {}
    valores = {**comum_vals, **local}
    cred = valores.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
    origem = pasta_sistema if 'GOOGLE_APPLICATION_CREDENTIALS' in local else comum.parent
    valores['__cred__'] = (origem / cred).read_bytes() if cred else None
    return valores


@unittest.skipUnless(os.name == 'nt', 'PowerShell do Windows')
class TestMigrarEnvComum(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        self.apps = self.raiz / 'apps'
        self.nft = self.apps / 'cadastro-nf' / 'app'
        self.ia = self.apps / 'aviso-chegada' / 'painel'
        for pasta, env in ((self.nft, ENV_NFT), (self.ia, ENV_IA)):
            pasta.mkdir(parents=True)
            (pasta / '.env').write_text(env, encoding='utf-8')
            (pasta / 'credenciais.json').write_text('{"type": "service_account", "ficticio": true}', encoding='utf-8')
            (pasta / 'configuracao.py').write_text('def carregar(base_dir): return []\n', encoding='utf-8')
            (pasta / 'app.py').write_text('import configuracao\nconfiguracao.carregar(".")\n', encoding='utf-8')
        self.comum = self.apps / 'config-comum.env'

    def rodar(self, *args):
        comando = ("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
                   f"try {{ & '{SCRIPT}' -Raiz '{self.raiz}' -SemAcl -SemReiniciar {' '.join(args)}; exit $LASTEXITCODE }} "
                   "catch { Write-Output \"ERRO: $($_.Exception.Message)\"; exit 1 }")
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                            '-Command', comando], capture_output=True, timeout=600)  # runner do GitHub às vezes 3x mais lento
        saida = r.stdout.decode('utf-8', 'replace') + r.stderr.decode('utf-8', 'replace')
        for segredo in VALORES_SECRETOS:
            self.assertNotIn(segredo, saida, f'valor apareceu na saída do script: {segredo}')
        return r.returncode, saida

    def fotografia(self):
        return {p: p.read_bytes() for p in sorted(self.raiz.rglob('*')) if p.is_file()}

    def test_simulacao_nao_grava_e_lista_so_nomes(self):
        antes = self.fotografia()
        codigo, saida = self.rodar()
        self.assertEqual(codigo, 0, saida)
        self.assertEqual(self.fotografia(), antes)
        self.assertIn('SIMULAÇÃO', saida)
        self.assertIn('GOOGLE_PROJECT_ID', saida)
        self.assertIn('GEMINI_TIMEOUT_S (valor diferente entre os serviços)', saida)
        self.assertIn('DB_TRUSTED_CONNECTION (só em alguns dos serviços)', saida)
        self.assertIn('credenciais.json', saida)

    def test_aplicar_move_as_comuns_e_mantem_a_configuracao_efetiva(self):
        antes = {p: efetivo(p, self.comum) for p in (self.nft, self.ia)}
        codigo, saida = self.rodar('-Aplicar')
        self.assertEqual(codigo, 0, saida)

        comum = dotenv_values(self.comum)
        self.assertEqual(set(comum), {'GOOGLE_APPLICATION_CREDENTIALS', 'GOOGLE_PROJECT_ID', 'GOOGLE_LOCATION',
                                      'GEMINI_MODEL', 'DB_DRIVER', 'DB_SERVER', 'DB_DATABASE', 'DB_USERNAME',
                                      'DB_PASSWORD'})
        self.assertEqual(comum['DB_PASSWORD'], 'senha #ficticia-nft')
        self.assertTrue((self.apps / 'credenciais.json').is_file())
        self.assertEqual(set(dotenv_values(self.nft / '.env')), {'GEMINI_TIMEOUT_S', 'DB_TRUSTED_CONNECTION', 'OUTRA_CHAVE'})
        self.assertEqual(set(dotenv_values(self.ia / '.env')), {'GEMINI_TIMEOUT_S'})
        for pasta, original in ((self.nft, ENV_NFT), (self.ia, ENV_IA)):
            backups = list(pasta.glob('.env.bak-*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding='utf-8'), original)
            self.assertEqual(efetivo(pasta, self.comum), antes[pasta])

        # De novo: nada mais a mover, nada muda.
        depois = self.fotografia()
        codigo, saida = self.rodar('-Aplicar')
        self.assertEqual(codigo, 0, saida)
        self.assertIn('Nenhuma chave comum para mover', saida)
        self.assertEqual(self.fotografia(), depois)

    def test_valor_diferente_no_comum_existente_fica_no_local(self):
        self.apps.mkdir(exist_ok=True)
        self.comum.write_text('GEMINI_MODEL=outro-modelo\nGOOGLE_LOCATION=global\n', encoding='utf-8')
        antes = {p: efetivo(p, self.comum) for p in (self.nft, self.ia)}
        codigo, saida = self.rodar('-Aplicar')
        self.assertEqual(codigo, 0, saida)
        self.assertIn('GEMINI_MODEL (diferente do que já está no config-comum.env)', saida)
        self.assertIn('GEMINI_MODEL', dotenv_values(self.nft / '.env'))
        self.assertNotIn('GOOGLE_LOCATION', dotenv_values(self.nft / '.env'))  # já estava igual no comum
        self.assertEqual(dotenv_values(self.comum)['GEMINI_MODEL'], 'outro-modelo')
        self.assertTrue(list(self.apps.glob('config-comum.env.bak-*')))
        for pasta in (self.nft, self.ia):
            self.assertEqual(efetivo(pasta, self.comum), antes[pasta])

    def test_credenciais_diferentes_ficam_no_local(self):
        (self.ia / 'credenciais.json').write_text('{"outra": true}', encoding='utf-8')
        codigo, saida = self.rodar('-Aplicar')
        self.assertEqual(codigo, 0, saida)
        self.assertIn('GOOGLE_APPLICATION_CREDENTIALS (credenciais.json diferente entre os serviços)', saida)
        self.assertFalse((self.apps / 'credenciais.json').exists())
        self.assertIn('GOOGLE_APPLICATION_CREDENTIALS', dotenv_values(self.ia / '.env'))

    def test_sem_codigo_novo_nao_aplica(self):
        (self.ia / 'configuracao.py').unlink()
        antes = self.fotografia()
        codigo, saida = self.rodar()
        self.assertEqual(codigo, 0, saida)
        self.assertIn('ainda não tem o código com configuracao.py', saida)
        codigo, saida = self.rodar('-Aplicar')
        self.assertNotEqual(codigo, 0)
        self.assertIn('Publique antes', saida)
        self.assertEqual(self.fotografia(), antes)

    def test_so_servico_com_config_comum(self):
        codigo, saida = self.rodar('-Ids', 'wpp-gateway')
        self.assertNotEqual(codigo, 0)
        self.assertIn('config_comum', saida)

    def test_credenciais_soltas_em_apps_nao_enganam_a_conferencia(self):
        # aviso-chegada sem a chave e sem credenciais.json próprio; um credenciais.json solto em apps só
        # passaria a valer para ele depois que o config-comum.env existir: a conferência tem de acusar.
        (self.ia / '.env').write_text(ENV_IA.replace('GOOGLE_APPLICATION_CREDENTIALS=credenciais.json\n', ''),
                                      encoding='utf-8')
        (self.ia / 'credenciais.json').unlink()
        (self.apps / 'credenciais.json').write_text('{"solto": true}', encoding='utf-8')
        antes = self.fotografia()
        codigo, saida = self.rodar('-Aplicar')
        self.assertNotEqual(codigo, 0, saida)
        self.assertIn('A configuração efetiva mudaria em: aviso-chegada', saida)
        self.assertEqual(self.fotografia(), antes)

    def test_aspas_em_varias_linhas_nao_mexe(self):
        (self.nft / '.env').write_text(ENV_NFT + 'DB_OBS="linha 1\nlinha 2"\n', encoding='utf-8')
        antes = self.fotografia()
        codigo, saida = self.rodar('-Aplicar')
        self.assertNotEqual(codigo, 0)
        self.assertIn('aspas sem fechar', saida)
        self.assertEqual(self.fotografia(), antes)


class Ctx:
    def falhar(self, texto):
        raise tarefas.Falha(texto)


class TestVoltarVersaoComComum(unittest.TestCase):
    """Voltar para um commit sem configuracao.py depois da migração deixaria o sistema sem as chaves comuns."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.repo = base / 'apps' / 'repo'
        (self.repo / 'app').mkdir(parents=True)

        def git(*args):
            return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(self.repo), *args],
                                  check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q')
        (self.repo / 'app' / 'app.py').write_text('load_dotenv()\n', encoding='utf-8')
        git('add', '-A'); git('commit', '-q', '-m', 'antiga')
        self.antiga = git('rev-parse', 'HEAD')
        (self.repo / 'app' / 'configuracao.py').write_text('def carregar(b): return []\n', encoding='utf-8')
        git('add', '-A'); git('commit', '-q', '-m', 'nova')
        self.nova = git('rev-parse', 'HEAD')

        (base / 'apps' / 'config-comum.env').write_text('GOOGLE_PROJECT_ID=segredo-projeto\nDB_SERVER=segredo-db\n',
                                                     encoding='utf-8')
        self.env_local = self.repo / 'app' / '.env'
        self.env_local.write_text('GEMINI_TIMEOUT_S=90\n', encoding='utf-8')
        self.servico = {'id': 'svc', 'nome': 'Sistema', 'repo': 'repo', 'subdir': 'app', 'config_comum': True}
        for p in (mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp.name}),
                  mock.patch.object(config, 'repos', lambda: {'repo': [self.servico]}),
                  mock.patch.object(config, 'repo_dir', lambda r: self.repo)):
            p.start()
            self.addCleanup(p.stop)

    def conferir(self, sha):
        acoes._conferir_config_comum(Ctx(), self.repo, 'repo', sha)

    def test_bloqueia_commit_sem_configuracao(self):
        with self.assertRaises(tarefas.Falha) as erro:
            self.conferir(self.antiga)
        self.assertIn('DB_SERVER, GOOGLE_PROJECT_ID', str(erro.exception))
        self.assertIn('.env.bak', str(erro.exception))
        self.assertNotIn('segredo', str(erro.exception))

    def test_libera_commit_com_configuracao(self):
        self.conferir(self.nova)

    def test_libera_com_env_completo_restaurado(self):
        self.env_local.write_text('GOOGLE_PROJECT_ID=x\nDB_SERVER=y\nGEMINI_TIMEOUT_S=90\n', encoding='utf-8')
        self.conferir(self.antiga)

    def test_sem_config_comum_ou_sem_config_comum_env_nao_confere(self):
        self.servico['config_comum'] = False
        self.conferir(self.antiga)
        self.servico['config_comum'] = True
        (Path(os.environ['PAINEL_RAIZ']) / 'apps' / 'config-comum.env').unlink()
        self.conferir(self.antiga)


if __name__ == '__main__':
    unittest.main()
