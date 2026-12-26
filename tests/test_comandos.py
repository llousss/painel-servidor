"""Aba Comandos (comandos.py + rotas /api/comandos*): perfis, validação dos parâmetros, terminal só de admin
da rede local com a senha redigitada, tarefas de comando escondidas de quem não pode ver e nada secreto na
auditoria. Rodar da raiz do repositório:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import SENHA, logar  # noqa: E402
import comandos  # noqa: E402
import contas  # noqa: E402
import tarefas  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp.name})
        p.start()
        self.addCleanup(p.stop)
        # Fila nova sem threads: enfileirar só registra (nada é executado nos testes de rota).
        self.fila = tarefas.Fila(Path(tmp.name) / 'tarefas')
        p = mock.patch.object(painel, 'fila', self.fila)
        p.start()
        self.addCleanup(p.stop)
        painel._falhas.clear()
        self.cliente = painel.app.test_client()

    def entrar(self, perfil='admin'):
        with self.cliente.session_transaction() as s:
            self.usuario = logar(s, perfil)
            s['csrf'] = 'x'

    def post(self, caminho, corpo, ip='203.0.113.50', headers=None):
        return self.cliente.post(caminho, json=corpo, headers={'X-CSRF-Token': 'x', **(headers or {})},
                                 environ_base={'REMOTE_ADDR': ip})

    def auditoria(self):
        return ' '.join(f"{r.get('acao')} {r.get('detalhe') or ''} {r.get('alvo') or ''}"
                        for r in contas.auditoria(50, None, None))


class Catalogo(Base):
    def test_leitura_nao_ve_a_aba(self):
        self.entrar('leitura')
        self.assertEqual(self.cliente.get('/api/comandos').status_code, 403)
        self.assertEqual(self.post('/api/comandos/senha', {'parametros': {}}).status_code, 403)

    def test_operador_ve_catalogo_e_terminal_bloqueado(self):
        self.entrar('operador')
        d = self.cliente.get('/api/comandos').get_json()
        ids = {c['id'] for c in d['comandos']}
        self.assertTrue({'senha', 'token', 'git-status', 'testar-conexao'} <= ids)
        self.assertIn('administrador', d['terminal']['bloqueado'])
        git = next(c for c in d['comandos'] if c['id'] == 'git-status')
        self.assertIn('painel-servidor', [o['valor'] for o in git['parametros'][0]['opcoes']])

    def test_gerar_senha_responde_na_hora_sem_auditoria_do_valor(self):
        self.entrar('operador')
        r = self.post('/api/comandos/senha', {'parametros': {'tamanho': '24', 'simbolos': 'nao'}})
        self.assertEqual(r.status_code, 200)
        valor = r.get_json()['resultado']['valor']
        self.assertEqual(len(valor), 24)
        self.assertTrue(valor.isalnum())
        self.assertFalse(set(valor) & set('0O1lI'))
        self.assertEqual(self.fila.listar(), [])
        aud = self.auditoria()
        self.assertIn('comando=senha', aud)
        self.assertNotIn(valor, aud)

    def test_token_e_hash(self):
        self.entrar('operador')
        v = self.post('/api/comandos/token', {'parametros': {'bytes': '16', 'formato': 'hex'}}).get_json()['resultado']['valor']
        self.assertRegex(v, r'^[0-9a-f]{32}$')
        r = self.post('/api/comandos/hash-senha', {'parametros': {'senha': 'segredo-do-teste'}})
        from werkzeug.security import check_password_hash
        self.assertTrue(check_password_hash(r.get_json()['resultado']['valor'], 'segredo-do-teste'))
        self.assertNotIn('segredo-do-teste', self.auditoria())

    def test_parametros_invalidos(self):
        self.entrar('operador')
        casos = [('senha', {'tamanho': '5'}), ('senha', {'tamanho': 'abc'}), ('token', {'bytes': '999'}),
                 ('testar-conexao', {'host': "x'; Remove-Item C:\\ -Recurse #", 'porta': '1433'}),
                 ('testar-conexao', {'host': 'srv01', 'porta': '70000'}), ('git-status', {'repo': '..\\..\\Windows'})]
        for cid, pars in casos:
            with self.subTest(cid=cid, pars=pars):
                self.assertEqual(self.post(f'/api/comandos/{cid}', {'parametros': pars}).status_code, 422)
        self.assertEqual(self.fila.listar(), [])
        self.assertEqual(self.post('/api/comandos/nao-existe', {}).status_code, 404)

    def test_comando_de_tarefa_vai_para_a_fila_comandos(self):
        self.entrar('operador')
        r = self.post('/api/comandos/testar-conexao', {'parametros': {'host': '203.0.113.10', 'porta': '1433'}})
        self.assertEqual(r.status_code, 202)
        t = r.get_json()['tarefa']
        self.assertEqual((t['tipo'], t['alvos'], t['meta']['perfil']), ('comando', ['comando:testar-conexao'], 'operador'))
        self.assertIn('203.0.113.10, 1433', t['titulo'])


class Terminal(Base):
    def test_operador_nao_usa(self):
        self.entrar('operador')
        r = self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': SENHA})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.fila.listar(), [])

    def test_admin_com_senha_certa_da_rede_local(self):
        self.entrar('admin')
        r = self.post('/api/comandos/terminal', {'comando': 'Get-Service empresa-*', 'senha': SENHA, 'timeout': 5})
        self.assertEqual(r.status_code, 202, r.get_json())
        t = r.get_json()['tarefa']
        self.assertEqual((t['tipo'], t['meta']['perfil']), ('terminal', 'admin'))
        aud = self.auditoria()
        self.assertIn('Get-Service empresa-*', aud)
        self.assertNotIn(SENHA, aud)

    def test_senha_errada_e_bloqueio(self):
        self.entrar('admin')
        with mock.patch.object(painel.time, 'sleep'):
            for _ in range(painel.MAX_FALHAS):
                self.assertEqual(self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': 'errada'}).status_code, 403)
            r = self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': SENHA})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.fila.listar(), [])

    def test_fora_da_rede_local_ou_por_proxy(self):
        self.entrar('admin')
        for ip, headers in (('8.8.8.8', None), ('127.0.0.1', {'Cf-Connecting-Ip': '200.1.2.3'}),
                            ('203.0.113.50', {'X-Forwarded-For': '200.1.2.3'})):
            with self.subTest(ip=ip, headers=headers):
                r = self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': SENHA}, ip=ip, headers=headers)
                self.assertEqual(r.status_code, 403)
        self.assertEqual(self.fila.listar(), [])
        d = self.cliente.get('/api/comandos', environ_base={'REMOTE_ADDR': '8.8.8.8'}).get_json()
        self.assertIn('rede local', d['terminal']['bloqueado'])

    def test_desligado_no_servicos_json(self):
        self.entrar('admin')
        with mock.patch.object(comandos, 'secao', lambda: {'terminal': False}):
            r = self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': SENHA})
        self.assertEqual(r.status_code, 403)

    def test_comando_vazio_ou_grande(self):
        self.entrar('admin')
        self.assertEqual(self.post('/api/comandos/terminal', {'comando': '  ', 'senha': SENHA}).status_code, 422)
        grande = 'x' * (comandos.TERMINAL_MAX + 1)
        self.assertEqual(self.post('/api/comandos/terminal', {'comando': grande, 'senha': SENHA}).status_code, 422)

    def test_tarefa_do_terminal_escondida_de_quem_nao_e_admin(self):
        self.entrar('admin')
        tid = self.post('/api/comandos/terminal', {'comando': 'whoami', 'senha': SENHA}).get_json()['tarefa']['id']
        self.assertIn(tid, [t['id'] for t in self.cliente.get('/api/tarefas').get_json()['tarefas']])
        self.entrar('operador')
        self.assertNotIn(tid, [t['id'] for t in self.cliente.get('/api/tarefas').get_json()['tarefas']])
        self.assertEqual(self.cliente.get(f'/api/tarefas/{tid}/log').status_code, 404)


class Origem(unittest.TestCase):
    def test_origem_local(self):
        self.assertIsNone(comandos.origem_local('203.0.113.50', {}))
        self.assertIsNone(comandos.origem_local('127.0.0.1', {}))
        self.assertIsNone(comandos.origem_local('::ffff:203.0.113.5', {}))
        self.assertIsNotNone(comandos.origem_local('177.10.20.30', {}))
        self.assertIsNotNone(comandos.origem_local('lixo', {}))
        self.assertIsNotNone(comandos.origem_local('203.0.113.50', {'Forwarded': 'for=1.2.3.4'}))


@unittest.skipUnless(sys.platform == 'win32', 'PowerShell só no Windows')
class PowerShellDeVerdade(unittest.TestCase):
    @staticmethod
    def rodar(codigo, ctx):
        """Estouro de tempo aqui é o runner do GitHub, não o comando: o primeiro powershell.exe
        do job passou de 1 min num Write-Output (no PR, minutos antes, levou menos de 8 s). Tenta de novo uma
        vez; um comando que trava de verdade estoura nas duas."""
        for tentativa in (1, 2):
            try:
                return comandos.terminal(codigo, 2)(ctx)
            except tarefas.Falha as e:
                if tentativa == 2 or 'tempo limite' not in str(e):
                    raise

    def test_acentos_aspas_e_codigo_de_saida(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / 'saida.log'
            ctx = tarefas.Contexto({'meta': {}}, arq)
            with mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp}):
                self.assertEqual(self.rodar("Write-Output \"ação 'ok'\"", ctx), 'Concluído.')
                with self.assertRaisesRegex(tarefas.Falha, 'código 3'):
                    self.rodar('cmd /c exit 3', ctx)
                with self.assertRaisesRegex(tarefas.Falha, 'código 1'):  # erro de sintaxe é falha, não "Concluído"
                    self.rodar('Write-Output (1..3', ctx)
                sobrou = list((Path(tmp) / 'painel' / 'comandos').iterdir())
            texto = arq.read_text(encoding='utf-8')
        self.assertIn("ação 'ok'", texto)
        self.assertIn('código de saída 3', texto)
        self.assertRegex(texto, r'(caractere|char):19')  # erro de sintaxe na saída (Windows em pt ou en)
        self.assertNotIn('CLIXML', texto)
        self.assertEqual(sobrou, [])  # o .ps1 temporário sai no fim


if __name__ == '__main__':
    unittest.main()
