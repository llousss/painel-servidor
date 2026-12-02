"""Usuários de um sistema pelo painel (usuarios_app.py + rotas /api/servicos/<id>/usuarios).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import usuarios_app  # noqa: E402

# Sistema falso que cumpre o contrato do "usuarios.py json" (guarda num JSON e registra o que recebeu).
SCRIPT = textwrap.dedent('''
    import json, sys
    pedido = json.loads(sys.stdin.read())
    banco = 'usuarios.json'
    try:
        lista = json.load(open(banco))
    except OSError:
        lista = []
    open('recebido.json', 'w').write(json.dumps({'argv': sys.argv[1:], 'pedido': pedido}))
    if pedido['acao'] == 'criar':
        if len(pedido.get('senha') or '') < 8:
            print(json.dumps({'ok': False, 'erro': 'senha curta'})); sys.exit(2)
        lista.append({'login': pedido['login'].upper(), 'nome': pedido.get('nome'), 'ativo': 1, 'criado_em': '2026-10-07', 'senha_hash': 'x'})
    json.dump(lista, open(banco, 'w'))
    print('log qualquer antes')
    print(json.dumps({'ok': True, 'usuarios': lista}))
''')


class UsuariosPeloPainel(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(tempfile.mkdtemp())
        (self.pasta / 'usuarios.py').write_text(SCRIPT, encoding='utf-8')
        self.s = {'id': 'prog', 'nome': 'Prog', 'repo': 'prog', 'usuarios': {'comando': 'usuarios.py'}}
        self.patches = [mock.patch.object(usuarios_app.config, 'work_dir', return_value=self.pasta),
                        mock.patch.object(usuarios_app, '_python', return_value=Path(sys.executable))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_config_so_aceita_script_py_na_pasta_do_sistema(self):
        self.assertTrue(usuarios_app.config_de(self.s))
        for ruim in ({'comando': '../outro/x.py'}, {'comando': 'C:/x.py'}, {'comando': 'apaga.bat'}, 'usuarios.py', None):
            self.assertIsNone(usuarios_app.config_de({**self.s, 'usuarios': ruim}), ruim)

    def test_tela_recebe_textos_mas_nao_o_comando(self):
        cfg = {'comando': 'usuarios.py', 'texto': 'Login em minúsculas.', 'senha_min': 10}
        self.assertEqual(usuarios_app.publica({**self.s, 'usuarios': cfg}),
                         {'texto': 'Login em minúsculas.', 'login_rotulo': None, 'senha_min': 10})
        self.assertEqual(usuarios_app.publica(self.s)['senha_min'], 8)
        self.assertEqual(usuarios_app.publica({**self.s, 'usuarios': {**cfg, 'senha_min': 'x'}})['senha_min'], 8)
        self.assertIs(usuarios_app.publica({**self.s, 'usuarios': None}), False)
        self.assertNotIn('comando', painel._cfg_publica(self.s)['usuarios'])

    def test_servicos_json_declara_usuarios_do_sistema(self):
        dados = json.loads((Path(__file__).resolve().parent.parent / 'servicos.json').read_text(encoding='utf-8'))
        com = {s['id']: usuarios_app.publica(s) for s in dados['servicos'] if usuarios_app.config_de(s)}
        self.assertEqual(set(com), {'aviso-chegada'})
        self.assertEqual(com['aviso-chegada']['senha_min'], 10)

    def test_cria_pela_entrada_e_nunca_devolve_senha(self):
        lista = usuarios_app.executar(self.s, {'acao': 'criar', 'login': 'maria', 'nome': 'Maria', 'senha': 'segredo123'})
        self.assertEqual(lista, [{'login': 'MARIA', 'nome': 'Maria', 'ativo': 1, 'criado_em': '2026-10-07'}])
        recebido = json.loads((self.pasta / 'recebido.json').read_text())
        self.assertEqual(recebido['argv'], ['json'])  # senha não vai na linha de comando
        self.assertEqual(recebido['pedido']['senha'], 'segredo123')

    def test_recusa_do_sistema_vira_falha_com_a_mensagem(self):
        with self.assertRaisesRegex(usuarios_app.Falha, 'senha curta'):
            usuarios_app.executar(self.s, {'acao': 'criar', 'login': 'x', 'senha': '1'})
        with self.assertRaisesRegex(usuarios_app.Falha, 'não tem gestão'):
            usuarios_app.executar({**self.s, 'usuarios': None}, {'acao': 'listar'})

    def test_rotas_com_csrf(self):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess)
            sess['csrf'] = 'tok'
        with mock.patch.object(painel, '_servico_ou_404', return_value=self.s):
            self.assertEqual(c.get('/api/servicos/prog/usuarios').get_json(), {'usuarios': []})
            self.assertEqual(c.post('/api/servicos/prog/usuarios', json={'acao': 'criar', 'login': 'joao', 'senha': 'segredo123'}).status_code, 403)
            r = c.post('/api/servicos/prog/usuarios', json={'acao': 'criar', 'login': 'joao', 'senha': 'segredo123'},
                       headers={'X-CSRF-Token': 'tok'})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()['usuarios'][0]['login'], 'JOAO')
            self.assertNotIn('senha', json.dumps(r.get_json()))
            r = c.post('/api/servicos/prog/usuarios', json={'acao': 'apagar_tudo'}, headers={'X-CSRF-Token': 'tok'})
            self.assertEqual(r.status_code, 400)
            r = c.post('/api/servicos/prog/usuarios', json={'acao': 'criar', 'login': 'z', 'senha': '1'}, headers={'X-CSRF-Token': 'tok'})
            self.assertEqual((r.status_code, r.get_json()['erro']), (422, 'senha curta'))


if __name__ == '__main__':
    unittest.main()
