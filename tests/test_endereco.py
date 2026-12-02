"""Campo "endereco" do servicos.json: nome usado nos links "Abrir sistema" da tela.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
import config  # noqa: E402


class Endereco(unittest.TestCase):
    def test_so_nome_de_maquina_ou_ip_vale(self):
        self.assertEqual(painel._cfg_publica({'id': 'a', 'endereco': 'Veiculos.Transportadora.Exemplo'})['endereco'], 'veiculos.transportadora.exemplo')
        self.assertEqual(painel._cfg_publica({'id': 'a', 'endereco': '203.0.113.10'})['endereco'], '203.0.113.10')
        for ruim in (None, '', 'http://x.com', 'x.com:8014', 'x.com/abc', 'a..b', '"><script>', 8014):
            self.assertIsNone(painel._cfg_publica({'id': 'a', 'endereco': ruim})['endereco'], ruim)

    def test_auditoria_abre_em_veiculos(self):
        s = config.servico('aviso-chegada')
        self.assertEqual(painel._cfg_publica(s)['endereco'], 'veiculos.transportadora.exemplo')


if __name__ == '__main__':
    unittest.main()
