"""Aba Operação: estrutura da página, busca da auditoria pelo nome da ação e o resumo de cada rotina
(painel-operacao.js), rodado no Node."""
import json
import os
import re
import shutil
import subprocess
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
import contas  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402

PASTA = Path(__file__).resolve().parent.parent / 'painel'


def ler(*partes):
    return PASTA.joinpath(*partes).read_text(encoding='utf-8')


class TestPagina(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = ler('templates', 'index.html')
        cls.js = ler('static', 'painel-operacao.js')
        cls.css = ler('static', 'painel-operacao.css')

    def test_ids_usados_no_js_existem_na_pagina(self):
        usados = set(re.findall(r"""\$\(['"`]#([a-z][\w-]*)""", self.js))
        self.assertGreater(len(usados), 20)
        self.assertEqual(sorted(i for i in usados if f'id="{i}"' not in self.html), [])

    def test_classes_da_aba_tem_estilo(self):
        aba = self.html.split('id="aba-operacao"')[1].split('</section>')[0]
        usadas = set(re.findall(r'\bopr-[a-z]+(?:-[a-z]+)*\b', aba + self.js))
        ids = set(re.findall(r'id="(opr-[\w-]+)"', self.html))
        self.assertGreater(len(usadas), 15)
        self.assertEqual(sorted(c for c in usadas - ids if f'.{c}' not in self.css), [])

    def test_auditoria_so_para_admin(self):
        self.assertIn('<div class="so-admin" id="op-auditoria">', self.html)

    def test_gaveta_e_dialogo_fora_do_conteudo_inerte(self):
        self.assertRegex(self.html, r'id="opr-gaveta"[^>]*role="dialog" aria-modal="true" aria-labelledby="opr-gaveta-titulo"')
        self.assertGreater(self.html.index('id="opr-gaveta"'), self.html.index('</main>'))


class TestBuscaDaAuditoria(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp.name})
        p.start()
        self.addCleanup(p.stop)
        contas.registrar('ana', '1.2.3.4', 'login', status=200)
        contas.registrar('ana', '1.2.3.4', 'api_atualizar', '/api/repos/x/atualizar', 'repo=x', 202)
        contas.registrar('bia', '1.2.3.5', 'negado:api_terminal', '/api/comandos/terminal', status=403)

    def test_texto_ou_codigo_da_acao(self):
        def acoes(**kw):
            return [r['acao'] for r in contas.auditoria(**kw)]
        self.assertEqual(acoes(texto='Entrou'), [])
        self.assertEqual(acoes(texto='Entrou', acoes=['login']), ['login'])
        self.assertEqual(acoes(texto='repo=x', acoes=['login']), ['api_atualizar', 'login'])
        self.assertEqual(acoes(texto='Entrou', login='bia', acoes=['login']), [])  # o usuário vale para os dois

    def test_rota_aceita_so_codigos_validos(self):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess)
        r = c.get('/api/auditoria', query_string=[('texto', 'zzz'), ('acao', 'login'), ('acao', "x') OR 1=1 --")])
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x['acao'] for x in r.get_json()['registros']], ['login'])


BASE = {
    'agora': '2026-12-23T09:00:00',
    'email': {'configurado': True, 'faltando': [], 'invalidos': []},
    'alertas': {'ativos': [], 'historico': [], 'pendentes': 0, 'proxima_tentativa': None},
    'config_alertas': {'enviar_email': True},
    'backup': {'config': {'ativo': True, 'destino': '', 'horario': '02:00'}, 'drive': 'https://x', 'tarefa': None,
               'historico': [{'criado': '2026-12-23T02:04:00', 'ok': True, 'tamanho': 1048576, 'teste': {'ok': True}}]},
    'relatorio': {'config': {'ativo': True, 'dia_semana': 1, 'horario': '07:30'}, 'enviado': '2026-12-21T07:30:00'},
    'conferencia': {'tarefa': None, 'ultima': {'status': 'ok', 'criada': '2026-12-20T06:00:00', 'resultado': 'ok'}},
}


@unittest.skipUnless(shutil.which('node'), 'precisa do Node')
class TestResumoDasRotinas(unittest.TestCase):
    def ler(self, rotina, muda=None):
        o = json.loads(json.dumps(BASE))
        if muda:
            muda(o)
        js = ler('static', 'painel-operacao.js')
        util = js[js.index('const tamanhoArq'):js.index('function abrirAbaOperacao')]
        rotinas = js[js.index('const HORAS_BACKUP_ATRASADO'):js.index('// "ver:<rotina>" abre')]
        palco = ("const operacao = JSON.parse(process.argv[1]); const data = (i) => new Date(i); const dataHora = (i) => i.replace('T', ' ');"
                 "const numero = (v) => String(v); const plural = (n, a, b) => `${n} ${n === 1 ? a : b}`;")
        fim = f"\nconsole.log(JSON.stringify(ROTINAS['{rotina}'].ler(operacao)));"
        r = subprocess.run(['node', '-e', palco + util + rotinas + fim, '--', json.dumps(o)], capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_tudo_normal_fica_sem_nivel(self):
        for rotina in ('alertas', 'backup', 'relatorio', 'servidor'):
            self.assertEqual(self.ler(rotina)['nivel'], '', rotina)

    def test_backup_que_falhou_diz_qual_foi_o_ultimo_bom(self):
        r = self.ler('backup', lambda o: o['backup']['historico'].insert(0, {'criado': '2026-12-23T08:00:00', 'ok': False, 'erro': 'sem cota'}))
        self.assertEqual(r['nivel'], 'erro')
        self.assertIn('último bom é de 2026-12-23 às 02:04', r['detalhe'])
        self.assertIn('sem cota', r['detalhe'])

    def test_backup_parado_ha_dias_nao_passa_por_normal(self):
        r = self.ler('backup', lambda o: o['backup']['historico'][0].update(criado='2026-12-20T02:04:00'))
        self.assertEqual(r['nivel'], 'alerta')
        self.assertIn('Atrasado', r['situacao'])

    def test_limite_do_atraso_e_o_mesmo_do_alerta(self):
        import backup
        js = ler('static', 'painel-operacao.js')
        self.assertEqual(int(re.search(r'HORAS_BACKUP_ATRASADO = (\d+)', js).group(1)) * 3600, backup.ATRASO_ALERTA.total_seconds())

    def test_backup_sem_copia_fora_ou_desligado_avisa(self):
        self.assertEqual(self.ler('backup', lambda o: o['backup'].update(drive=None))['nivel'], 'alerta')
        r = self.ler('backup', lambda o: o['backup']['config'].update(ativo=False))
        self.assertEqual(r['nivel'], 'alerta')
        self.assertIn('desligado', r['detalhe'])

    def test_relatorio_que_nao_saiu(self):
        r = self.ler('relatorio', lambda o: o['relatorio'].update(enviado='2026-12-07T07:30:00'))
        self.assertEqual(r['nivel'], 'alerta')

    def test_conferencia_diferente_e_conferencia_que_falhou(self):
        def com(status, resultado):
            return self.ler('servidor', lambda o: o['conferencia']['ultima'].update(status=status, resultado=resultado))
        texto = re.search(r"'(O servidor está diferente do esperado)", ler('acoes.py')).group(1)
        self.assertEqual(com('erro', texto + ' (veja a saída).')['situacao'], 'Diferente do esperado')
        self.assertEqual(com('erro', 'configurar-servidor.ps1 devolveu o código 1.')['situacao'], 'A conferência não terminou')
        self.assertEqual(com('interrompida', '')['nivel'], 'alerta')

    def test_alertas_usam_o_maior_nivel(self):
        def muda(o):
            o['alertas']['ativos'] = [{'nivel': 'alerta', 'titulo': 'Disco'}, {'nivel': 'erro', 'titulo': 'Rota fora do ar'}]
        r = self.ler('alertas', muda)
        self.assertEqual((r['nivel'], r['situacao']), ('erro', '2 problemas agora'))


if __name__ == '__main__':
    unittest.main()
