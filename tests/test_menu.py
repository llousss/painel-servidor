"""Menu lateral: ordem dos itens por conta (menu.py, POST /api/eu/menu) e desenho no index.html.

    python -m unittest discover -s tests
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import garantir_usuario, logar  # noqa: E402
import contas  # noqa: E402
import menu  # noqa: E402

INVERTIDA = menu.PADRAO[::-1]


class Completar(unittest.TestCase):
    def test_item_novo_entra_depois_do_vizinho_padrao(self):
        salva = [i for i in INVERTIDA if i != 'rede']  # salva numa versão que ainda não tinha a aba Rede
        ordem = menu.completar(salva)
        self.assertEqual(sorted(ordem), sorted(menu.PADRAO))
        self.assertEqual(ordem.index('rede'), ordem.index('operacao') + 1)

    def test_item_que_saiu_e_repetido_sao_ignorados(self):
        self.assertEqual(menu.completar(['rede', 'aba-antiga', 'rede'])[0], 'sistemas')
        self.assertEqual(sorted(menu.completar(['rede', 'aba-antiga', 'rede'])), sorted(menu.PADRAO))

    def test_vazia_e_a_padrao(self):
        self.assertEqual(menu.completar([]), menu.PADRAO)


class OrdemPorConta(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        self.addCleanup(lambda: [menu.salvar(l, None) for l in ('teste-leitura', 'teste-admin')])

    def como(self, perfil):
        with self.c.session_transaction() as sess:
            logar(sess, perfil)
            sess['csrf'] = 'tok'

    def salvar(self, corpo, csrf='tok'):
        return self.c.post('/api/eu/menu', json=corpo, headers={'X-CSRF-Token': csrf})

    def na_tela(self):
        return re.findall(r'data-aba="(\w+)"', self.c.get('/').get_data(as_text=True))

    def test_leitura_salva_a_propria_ordem_sem_mudar_a_dos_outros(self):
        self.como('leitura')
        self.assertEqual(self.na_tela(), menu.PADRAO)
        r = self.salvar({'ordem': INVERTIDA})
        self.assertEqual((r.status_code, r.get_json()['ordem']), (200, INVERTIDA))
        self.assertEqual(self.na_tela(), INVERTIDA)
        self.como('admin')
        self.assertEqual(self.na_tela(), menu.PADRAO)

    def test_null_volta_a_padrao(self):
        self.como('admin')
        self.salvar({'ordem': INVERTIDA})
        self.assertEqual(self.salvar({'ordem': None}).get_json()['ordem'], menu.PADRAO)
        self.assertEqual(self.na_tela(), menu.PADRAO)

    def test_pedido_invalido_nao_grava(self):
        self.como('admin')
        self.salvar({'ordem': INVERTIDA})
        for ordem in (['nao-existe'], ['rede', 'rede'], [1], 'rede', {'a': 1}, [['rede']]):
            self.assertEqual(self.salvar({'ordem': ordem}).status_code, 422, ordem)
        self.assertEqual(self.salvar({}).status_code, 400)
        self.assertEqual(self.salvar({'ordem': menu.PADRAO}, csrf='outro').status_code, 403)
        self.assertEqual(self.na_tela(), INVERTIDA)

    def test_preferencia_ilegivel_abre_com_a_padrao(self):
        self.como('admin')
        contas.guardar_preferencia('teste-admin', menu.PREFERENCIA, '{quebrado')
        with self.assertLogs(menu.log, 'ERROR'):
            self.assertEqual(self.na_tela(), menu.PADRAO)

    def test_remover_o_usuario_apaga_a_ordem(self):
        garantir_usuario('saiu', 'leitura')
        menu.salvar('saiu', INVERTIDA)
        contas.remover('saiu')
        self.assertIsNone(contas.preferencia('saiu', menu.PREFERENCIA))

    def test_toda_aba_do_menu_tem_a_sua_secao_e_o_seu_icone(self):
        self.como('admin')
        html = self.c.get('/').get_data(as_text=True)
        self.assertEqual(sorted(re.findall(r'<section id="aba-(\w+)"', html)), sorted(menu.PADRAO))
        self.assertNotRegex(html, r'<svg class="aba-icone"[^>]*></svg>')

    def test_menu_fechado_ja_vem_fechado_do_servidor(self):
        self.como('admin')
        self.assertNotIn('menu-fechado', self.c.get('/').get_data(as_text=True))
        self.c.set_cookie('painel_menu', 'fechado')
        self.assertIn('class="perfil-admin menu-fechado"', self.c.get('/').get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
