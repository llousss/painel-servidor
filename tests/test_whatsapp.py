"""Aba WhatsApp (whatsapp_gateway.py + rotas /api/whatsapp/*): permissões por perfil, dados pessoais só para
operador/admin, resposta manual na auditoria e o cliente HTTP da API interna do wpp-gateway.

Nada fala com o serviço de verdade: as rotas usam funções falsas e o cliente HTTP, um servidor local de mentira.
Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import contas  # noqa: E402
import tarefas  # noqa: E402
import whatsapp_gateway  # noqa: E402

TOKEN = 't' * 40
EVENTO = {'id': 9, 'quando': '2026-10-20T03:10:00', 'categoria': 'mensagem', 'tipo': 'TEXTO', 'origem': 'contato',
          'wamid': 'wamid.X', 'contexto': 'wamid.CTX', 'telefone_final': '0000', 'payload': None,
          'texto': 'já descarreguei', 'nome_perfil': 'Zé da Silva', 'handler': 'pergunta_raio', 'resultado': 'REGISTRADA', 'erro': None,
          'estado': 'ok', 'tentativas': 1}
PERGUNTA = {'ID': 5, 'CODVEI': 'ABC1D23', 'TIPO_OPERACAO': 'DESCARGA', 'RAZSOC_CLIENTE': 'RHODIA',
            'NOME_MOTORISTA': 'JOSE DA SILVA', 'TELEFONE_FINAL': '0000', 'STATUS': 'E', 'RESPOSTA': None,
            'TEXTO_RESPOSTA': None, 'PODE_RESPONDER_PAINEL': True, 'ALERTA_3H': 'W', 'ALERTA_SAIDA': 'P', 'GRUPOS': 1}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {'PAINEL_RAIZ': tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.chamadas = {'eventos': [], 'responder': [], 'enviar': []}
        self.resultado = 'REGISTRADA'
        self.midia = (b'OggS...', 'audio/ogg')

        def enviar(cid, texto, usuario):
            self.chamadas['enviar'].append((cid, texto, usuario))
            return {'ok': True, 'id': 12}

        def eventos(**filtros):
            self.chamadas['eventos'].append(filtros)
            return {'eventos': [dict(EVENTO)], 'valores': {'handlers': ['pergunta_raio']}, 'limite': 500}

        def responder(pid, resposta, usuario):
            self.chamadas['responder'].append((pid, resposta, usuario))
            return {'RESULTADO': self.resultado, 'ID': pid, 'CODVEI': 'ABC1D23', 'RESPOSTA': resposta}
        for nome, f in (('eventos', eventos), ('responder', responder),
                        ('perguntas', lambda horas=24: {'perguntas': [dict(PERGUNTA)], 'horas': horas}),
                        ('saude', lambda: {'modo_validacao': True, 'eventos_24h': {'falhas_entrega': 1}}),
                        ('templates', lambda forcar=False: {'templates': [{'nome': 'alerta_tempo_cliente'}]}),
                        ('conversas', lambda limite=100: {'conversas': [{'id': 3, 'telefone_final': '0000'}]}),
                        ('conversa', lambda cid: {'id': cid, 'eventos': [dict(EVENTO)], 'janela_aberta': True}),
                        ('enviar', enviar), ('midia', lambda eid: self.midia)):
            p = mock.patch.object(whatsapp_gateway, nome, f)
            p.start()
            self.addCleanup(p.stop)

    def cliente(self, perfil):
        c = painel.app.test_client()
        with c.session_transaction() as sess:
            logar(sess, perfil)
            sess['csrf'] = 'tok'
        return c

    def responder(self, c, pid=5, resposta='SIM', csrf='tok'):
        return c.post(f'/api/whatsapp/perguntas/{pid}/resposta', json={'resposta': resposta},
                      headers={'X-CSRF-Token': csrf} if csrf else {})


class TestPerfis(Base):
    def test_todos_os_perfis_veem_a_aba(self):
        for perfil in ('leitura', 'operador', 'admin'):
            c = self.cliente(perfil)
            self.assertIn(b'data-aba="whatsapp"', c.get('/').data)
            for rota in ('/api/whatsapp/resumo', '/api/whatsapp/eventos', '/api/whatsapp/perguntas',
                         '/api/whatsapp/templates'):
                self.assertEqual(c.get(rota).status_code, 200, (perfil, rota))

    def test_sem_login_nao_ve_nada(self):
        c = painel.app.test_client()
        self.assertEqual(c.get('/api/whatsapp/eventos').status_code, 401)
        self.assertEqual(c.post('/api/whatsapp/perguntas/5/resposta', json={'resposta': 'SIM'}).status_code, 401)

    def test_leitura_nao_recebe_telefone_nem_texto(self):
        c = self.cliente('leitura')
        d = c.get('/api/whatsapp/eventos?telefone=11999990000').get_json()
        ev = d['eventos'][0]
        for campo in ('telefone_final', 'texto', 'contexto', 'nome_perfil'):
            self.assertNotIn(campo, ev)
        self.assertEqual((ev['handler'], ev['resultado']), ('pergunta_raio', 'REGISTRADA'))
        self.assertFalse(d['ve_pessoal'])
        self.assertIsNone(self.chamadas['eventos'][0].get('telefone_final'))  # filtro por telefone ignorado
        p = c.get('/api/whatsapp/perguntas').get_json()
        for campo in ('NOME_MOTORISTA', 'TEXTO_RESPOSTA', 'TELEFONE_FINAL'):
            self.assertNotIn(campo, p['perguntas'][0])
        self.assertFalse(p['pode_responder'])
        self.assertNotIn('0000', json.dumps(p) + json.dumps(d))
        self.assertNotIn('Zé', json.dumps(d, ensure_ascii=False))

    def test_operador_ve_final_do_telefone_e_filtra_por_ele(self):
        c = self.cliente('operador')
        d = c.get('/api/whatsapp/eventos?telefone=(11) 99999-0000&handler=caixa').get_json()
        self.assertEqual((d['eventos'][0]['telefone_final'], d['eventos'][0]['texto']), ('0000', 'já descarreguei'))
        self.assertEqual(d['eventos'][0]['nome_perfil'], 'Zé da Silva')
        self.assertEqual(self.chamadas['eventos'][0]['telefone_final'], '0000')
        self.assertEqual(self.chamadas['eventos'][0]['handler'], 'caixa')
        p = c.get('/api/whatsapp/perguntas').get_json()
        self.assertEqual(p['perguntas'][0]['NOME_MOTORISTA'], 'JOSE DA SILVA')
        self.assertTrue(p['pode_responder'])

    def test_filtros_invalidos(self):
        c = self.cliente('admin')
        self.assertEqual(c.get("/api/whatsapp/eventos?handler=x' OR 1=1").status_code, 400)
        self.assertEqual(c.get('/api/whatsapp/eventos?desde=20/10/2026').status_code, 400)
        self.assertEqual(self.chamadas['eventos'], [])


class TestRespostaManual(Base):
    def test_leitura_nao_registra(self):
        r = self.responder(self.cliente('leitura'))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.chamadas['responder'], [])
        self.assertEqual(contas.auditoria(texto='/api/whatsapp')[0]['status'], 403)  # tentativa negada também fica

    def test_operador_registra_e_fica_na_auditoria(self):
        r = self.responder(self.cliente('operador'), resposta='nao')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.chamadas['responder'], [(5, 'NAO', 'teste-operador')])  # usuário vem da sessão
        a = contas.auditoria(login='teste-operador')[0]
        self.assertEqual((a['acao'], a['status']), ('api_whatsapp_resposta', 200))
        self.assertIn('resultado=REGISTRADA', a['detalhe'])
        self.assertIn('resposta=nao', a['detalhe'])

    def test_admin_tambem_registra(self):
        self.assertEqual(self.responder(self.cliente('admin')).status_code, 200)

    def test_sem_csrf_recusa(self):
        self.assertEqual(self.responder(self.cliente('admin'), csrf=None).status_code, 403)
        self.assertEqual(self.responder(self.cliente('admin'), csrf='outro').status_code, 403)
        self.assertEqual(self.chamadas['responder'], [])

    def test_resposta_invalida(self):
        c = self.cliente('admin')
        self.assertEqual(self.responder(c, resposta='TALVEZ').status_code, 400)
        self.assertEqual(self.responder(c, pid=0).status_code, 400)
        self.assertEqual(self.chamadas['responder'], [])

    def test_banco_recusou_vira_409_com_o_motivo(self):
        self.resultado = 'JA_RESPONDIDA'
        r = self.responder(self.cliente('operador'))
        self.assertEqual(r.status_code, 409)
        self.assertIn('já tinha resposta', r.get_json()['erro'])
        self.assertIn('resultado=JA_RESPONDIDA', contas.auditoria(login='teste-operador')[0]['detalhe'])

    def test_servico_fora_do_ar_vira_503_em_json(self):
        def fora(*a, **k):
            raise whatsapp_gateway.ErroGateway('Serviço WPP-GATEWAY não respondeu na porta 8016 (ConnectionRefusedError).')
        with mock.patch.object(whatsapp_gateway, 'responder', fora), mock.patch.object(whatsapp_gateway, 'eventos', fora):
            c = self.cliente('operador')
            r = self.responder(c)
            self.assertEqual(r.status_code, 503)
            self.assertIn('não respondeu', r.get_json()['erro'])
            self.assertEqual(c.get('/api/whatsapp/eventos').status_code, 503)

    def test_resumo_com_servico_fora_do_ar_ainda_responde(self):
        def fora():
            raise whatsapp_gateway.ErroGateway('sem resposta')
        with mock.patch.object(whatsapp_gateway, 'saude', fora):
            d = self.cliente('leitura').get('/api/whatsapp/resumo').get_json()
        self.assertEqual(d['erro'], 'sem resposta')
        self.assertIsNone(d['gateway'])
        self.assertTrue(d['cadastrado'])


class TestConversas(Base):
    def enviar(self, c, cid=3, texto='Bom dia, já estamos vendo', csrf='tok'):
        return c.post(f'/api/whatsapp/conversas/{cid}/mensagens', json={'texto': texto},
                      headers={'X-CSRF-Token': csrf} if csrf else {})

    def test_leitura_nao_abre_conversas_nem_arquivos_nem_responde(self):
        c = self.cliente('leitura')
        for rota in ('/api/whatsapp/conversas', '/api/whatsapp/conversas/3', '/api/whatsapp/midia/9'):
            self.assertEqual(c.get(rota).status_code, 403, rota)
        self.assertEqual(self.enviar(c).status_code, 403)
        self.assertEqual(self.chamadas['enviar'], [])

    def test_operador_ve_conversas(self):
        c = self.cliente('operador')
        self.assertEqual(c.get('/api/whatsapp/conversas').get_json()['conversas'][0]['id'], 3)
        self.assertEqual(c.get('/api/whatsapp/conversas/3').get_json()['eventos'][0]['texto'], 'já descarreguei')

    def test_operador_responde_com_o_usuario_da_sessao_e_fica_na_auditoria(self):
        r = self.enviar(self.cliente('operador'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.chamadas['enviar'], [(3, 'Bom dia, já estamos vendo', 'teste-operador')])
        a = contas.auditoria(login='teste-operador')[0]
        self.assertEqual((a['acao'], a['status']), ('api_whatsapp_enviar', 200))
        self.assertIn('texto=Bom dia', a['detalhe'])

    def test_texto_invalido_e_sem_csrf(self):
        c = self.cliente('admin')
        self.assertEqual(self.enviar(c, texto='   ').status_code, 400)
        self.assertEqual(self.enviar(c, texto='x' * 1001).status_code, 400)
        self.assertEqual(self.enviar(c, csrf=None).status_code, 403)
        self.assertEqual(self.chamadas['enviar'], [])

    def test_fora_da_janela_repassa_o_409_do_servico(self):
        def fora(*a):
            raise whatsapp_gateway.ErroGateway('Fora da janela de 24 h', 409)
        with mock.patch.object(whatsapp_gateway, 'enviar', fora):
            r = self.enviar(self.cliente('operador'))
        self.assertEqual(r.status_code, 409)
        self.assertIn('24 h', r.get_json()['erro'])

    def test_audio_e_servido_na_tela(self):
        r = self.cliente('operador').get('/api/whatsapp/midia/9')
        self.assertEqual((r.status_code, r.mimetype, r.data), (200, 'audio/ogg', b'OggS...'))
        self.assertNotIn('attachment', r.headers.get('Content-Disposition', ''))
        self.assertEqual(r.headers['X-Content-Type-Options'], 'nosniff')
        r.close()

    def test_tipo_desconhecido_vira_download(self):
        self.midia = (b'<svg onload=alert(1)>', None)
        r = self.cliente('operador').get('/api/whatsapp/midia/9')
        self.assertEqual(r.mimetype, 'application/octet-stream')
        self.assertIn('attachment', r.headers['Content-Disposition'])
        r.close()


class _Falso(BaseHTTPRequestHandler):
    recebidos = []
    status = 200
    corpo = None
    tipo = 'application/json'

    def _responder(self):
        tam = int(self.headers.get('Content-Length') or 0)
        corpo = self.rfile.read(tam) if tam else b''
        _Falso.recebidos.append({'caminho': self.path, 'metodo': self.command, 'token': self.headers.get('X-Painel-Token'),
                                 'corpo': corpo})
        dados = _Falso.corpo or json.dumps({'ok': True} if _Falso.status == 200 else {'erro': 'token inválido'}).encode()
        self.send_response(_Falso.status)
        self.send_header('Content-Type', _Falso.tipo)
        self.send_header('Content-Length', str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    do_GET = do_POST = _responder

    def log_message(self, *a):
        pass


class TestClienteHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), _Falso)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.srv.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        _Falso.recebidos, _Falso.status, _Falso.corpo, _Falso.tipo = [], 200, None, 'application/json'

    def test_conversa_manda_texto_e_usuario(self):
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': self.url}):
            whatsapp_gateway.enviar(3, 'oi', 'carla')
        post, = _Falso.recebidos
        self.assertEqual((post['metodo'], post['caminho']), ('POST', '/interno/conversas/3/mensagens'))
        self.assertEqual(json.loads(post['corpo']), {'texto': 'oi', 'usuario': 'carla'})

    def test_recusa_com_motivo_mantem_o_status(self):
        _Falso.status, _Falso.corpo = 409, json.dumps({'erro': 'Fora da janela de 24 h'}).encode()
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': self.url}):
            with self.assertRaises(whatsapp_gateway.ErroGateway) as e:
                whatsapp_gateway.enviar(3, 'oi', 'carla')
        self.assertEqual((e.exception.status, str(e.exception)), (409, 'Fora da janela de 24 h'))

    def test_midia_devolve_bytes_e_so_tipos_da_lista(self):
        _Falso.corpo, _Falso.tipo = b'OggS-audio', 'audio/ogg'
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': self.url}):
            self.assertEqual(whatsapp_gateway.midia(9), (b'OggS-audio', 'audio/ogg'))
            _Falso.tipo = 'text/html; charset=utf-8'
            self.assertEqual(whatsapp_gateway.midia(9), (b'OggS-audio', None))
        self.assertEqual(_Falso.recebidos[0]['caminho'], '/interno/midia/9')

    def test_manda_o_token_e_o_usuario(self):
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': self.url}):
            whatsapp_gateway.eventos(categoria='status', handler=None, limite=50)
            whatsapp_gateway.responder(7, 'SIM', 'carla')
        get, post = _Falso.recebidos
        self.assertEqual(get['token'], TOKEN)
        self.assertEqual(get['caminho'], '/interno/eventos?categoria=status&limite=50')
        self.assertEqual((post['metodo'], post['caminho']), ('POST', '/interno/perguntas/7/resposta'))
        self.assertEqual(json.loads(post['corpo']), {'resposta': 'SIM', 'usuario': 'carla'})

    def test_sem_token_nem_tenta(self):
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': 'curto', 'WPP_GATEWAY_URL': self.url}):
            with self.assertRaises(whatsapp_gateway.ErroGateway):
                whatsapp_gateway.saude()
        self.assertEqual(_Falso.recebidos, [])

    def test_token_recusado_explica(self):
        _Falso.status = 401
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': self.url}):
            with self.assertRaises(whatsapp_gateway.ErroGateway) as e:
                whatsapp_gateway.saude()
        self.assertIn('WPP_PAINEL_TOKEN', str(e.exception))

    def test_so_aceita_endereco_local(self):
        for url in ('http://203.0.113.10:8016', 'https://wpp.transportadora.exemplo', 'http://127.0.0.1:8016/x'):
            with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': url}):
                with self.assertRaises(whatsapp_gateway.ErroGateway):
                    whatsapp_gateway.saude()
        self.assertEqual(_Falso.recebidos, [])

    def test_porta_do_servicos_json(self):
        with mock.patch.dict(os.environ, {'WPP_GATEWAY_URL': ''}):
            self.assertEqual(whatsapp_gateway._destino(), ('127.0.0.1', 8016))

    def test_servico_parado(self):
        import socket
        with socket.socket() as s:  # porta livre: ninguém escutando
            s.bind(('127.0.0.1', 0))
            porta = s.getsockname()[1]
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN, 'WPP_GATEWAY_URL': f'http://127.0.0.1:{porta}'}):
            with self.assertRaises(whatsapp_gateway.ErroGateway) as e:
                whatsapp_gateway.saude()
        self.assertIn('não respondeu', str(e.exception))

    def test_token_nao_vai_para_processos_filhos(self):
        with mock.patch.dict(os.environ, {'WPP_PAINEL_TOKEN': TOKEN}):
            self.assertNotIn('WPP_PAINEL_TOKEN', tarefas.ambiente_limpo())


if __name__ == '__main__':
    unittest.main()
