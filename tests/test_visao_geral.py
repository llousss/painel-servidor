"""Visão geral: a estrutura da página e a regra do "Precisa de atenção" recolhido (painel.js), rodada no Node."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

PAINEL = Path(__file__).resolve().parent.parent / 'painel'


def ler(*partes):
    return PAINEL.joinpath(*partes).read_text(encoding='utf-8')


class TestPagina(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = ler('templates', 'index.html')
        cls.js = ler('static', 'painel.js')
        cls.css = ler('static', 'painel.css')
        cls.visao = ler('static', 'painel-visao.css')
        cls.aba = cls.html.split('id="aba-sistemas"')[1].split('</section>')[0]

    def test_numeros_ficam_so_na_visao_geral(self):
        self.assertIn('id="vg-numeros"', self.aba)
        for antigo in ('id="medidores"', 'id="resumo"'):
            self.assertNotIn(antigo, self.html)

    def test_cabecalho_da_atencao_e_botao_que_controla_a_lista(self):
        self.assertRegex(self.aba, r'<button type="button" id="atencao-topo"[^>]*aria-expanded="true" aria-controls="atencao-lista"')
        self.assertIn('id="atencao-lista"', self.aba)

    def test_aviso_de_erro_novo_fica_fora_do_conteudo_inerte(self):
        self.assertRegex(self.html, r'id="atencao-fala"[^>]*role="status"')
        self.assertGreater(self.html.index('id="atencao-fala"'), self.html.index('</main>'))

    def test_classes_da_visao_geral_usadas_no_js_e_no_html_tem_estilo(self):
        usadas = set(re.findall(r'\bvg-[a-z]+(?:-[a-z]+)*\b', self.aba + self.js)) - {'vg-numeros'}
        self.assertGreater(len(usadas), 20)
        self.assertEqual(sorted(c for c in usadas if f'.{c}' not in self.visao), [])

    def test_margem_do_texto_de_erro_nao_vaza_para_cartoes(self):
        regra = re.search(r'^\.erro \{([^}]*)\}', self.css, re.M).group(1)
        self.assertNotIn('margin', regra)
        self.assertIn(':where(p).erro { margin: 8px 0 0; }', self.css)

    def test_sem_style_embutido(self):
        self.assertNotIn('style="', self.aba)
        self.assertNotRegex(self.js, r'<[a-z]+[^>`]* style="')


PALCO = """
const itens = JSON.parse(process.argv[1]);
const local = {};
const guardar = (k, v) => { local[k] = v; };
const lembrar = (k, d) => local[k] ?? d;
const fala = { textContent: '' };
const $ = () => fala;
let estado = { atualizado: 'x', repos: {} };
let sql = null;
let lista = [];
let fora = false;
const semConexao = () => fora;
const monitorParado = () => false;
const todosProblemas = () => lista;
const desenharAtencao = () => conferirNovidades(lista);
"""
FIM = """
const novos = () => (atencaoAberta ? 0 : lista.filter((p) => novidade(p, atencaoVistos)).length);
const saida = itens.map((passo) => {
  if ('lista' in passo) lista = passo.lista;
  if ('sql' in passo) sql = passo.sql;
  if ('fora' in passo) fora = passo.fora;
  if ('repos' in passo) estado.repos = passo.repos;
  if (passo.clicar) alternarAtencao();
  else desenharAtencao();
  return [atencaoAberta, novos()];
});
console.log(JSON.stringify(saida));
"""


@unittest.skipUnless(shutil.which('node'), 'sem Node nesta máquina')
class TestNovidades(unittest.TestCase):
    """Cada passo é uma leitura do estado (ou um clique no cabeçalho); o resultado é [aberto, quantos novos]."""

    def rodar(self, *passos):
        js = ler('static', 'painel.js')
        trecho = js[js.index('let atencaoAberta = '):js.index('function desenharAtencao() {')]
        r = subprocess.run(['node', '-e', PALCO + trecho + FIM, json.dumps(passos)], capture_output=True, text=True,
                           encoding='utf-8', timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    @staticmethod
    def item(chave, nivel='alerta', **extra):
        return {'chave': chave, 'nivel': nivel, 'titulo': chave, **extra}

    def test_primeira_visita_aberto_e_recolher_marca_como_visto(self):
        a = self.item('fora:x', 'erro')
        self.assertEqual(self.rodar({'lista': [a]}, {'clicar': True}, {}), [[True, 0], [False, 0], [False, 0]])

    def test_erro_novo_abre_e_alerta_novo_so_conta(self):
        a, b, c = self.item('a'), self.item('b'), self.item('c', 'erro')
        self.assertEqual(self.rodar({'lista': [a]}, {'clicar': True}, {'lista': [a, b]}, {}, {'lista': [a, b, c]})[1:],
                         [[False, 0], [False, 1], [False, 1], [True, 0]])

    def test_alerta_que_vira_erro_abre_e_erro_que_melhora_nao(self):
        a, pior = self.item('a'), self.item('a', 'erro')
        self.assertEqual(self.rodar({'lista': [a]}, {'clicar': True}, {'lista': [pior]})[2], [True, 0])
        self.assertEqual(self.rodar({'lista': [pior]}, {'clicar': True}, {'lista': [a]}, {'lista': [pior]})[2:],
                         [[False, 0], [True, 0]])

    def test_item_que_sumiu_e_voltou_conta_como_novo(self):
        a, b = self.item('a'), self.item('b', 'erro')
        self.assertEqual(self.rodar({'lista': [a, b]}, {'clicar': True}, {'lista': []}, {'lista': [a]}, {'lista': [a, b]})[2:],
                         [[False, 0], [False, 1], [True, 0]])

    def test_item_da_aba_sql_visto_nao_reabre_ao_recarregar(self):
        s = self.item('sql', 'erro', n=1)
        passos = [{'lista': [s], 'sql': {}}, {'clicar': True}, {'lista': [], 'sql': None}, {'lista': [s], 'sql': {}}]
        self.assertEqual(self.rodar(*passos)[1:], [[False, 0]] * 3)
        mais = self.item('sql', 'erro', n=2)
        self.assertEqual(self.rodar(*passos, {'lista': [mais]})[-1], [True, 0])

    def test_sem_conexao_nao_compara_nem_esquece(self):
        a, b = self.item('a', 'erro'), self.item('b', 'erro')
        self.assertEqual(self.rodar({'lista': [a]}, {'clicar': True}, {'fora': True, 'lista': [b]}, {'fora': False, 'lista': [a]})[2:],
                         [[False, 1], [False, 0]])

    def test_versoes_ainda_carregando_nao_apagam_o_visto(self):
        a = self.item('alterado:rota')
        self.assertEqual(self.rodar({'lista': [a]}, {'clicar': True}, {'lista': [], 'repos': {'rota': {'versao': None}}},
                                    {'lista': [a], 'repos': {'rota': {'versao': {}}}})[-1], [False, 0])


if __name__ == '__main__':
    unittest.main()
