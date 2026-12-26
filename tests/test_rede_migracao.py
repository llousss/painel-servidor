"""Migração de IPs (rede_migracao.py + rotas /api/rede/migracoes*): estados, checagem do destino, verificação,
conferido no local, permissões, conflito de versão e toque duplo. A rede é sempre simulada (sondar com mock).

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import threading
import time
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
import rede  # noqa: E402
import rede_migracao as mig  # noqa: E402

BASE = int(rede.sub_rede().network_address)
IP = lambda o: BASE + o  # noqa: E731
FIN = '30:8d:99:aa:0a:01'
RH = '30:8d:99:aa:0b:02'
PONTE = '00:53:03:aa:0c:03'


def sonda(ip, mac=None, responde=None, via_proxy=False, modelo=None, macs=None):
    macs = macs if macs is not None else ([mac] if mac else [])
    return {'ip': ip, 'quando': mig._agora(), 'responde': bool(mac) if responde is None else responde, 'ttls': [254] if mac else [],
            'mac_arp': PONTE if via_proxy else mac, 'via_proxy': via_proxy, 'mac': mac, 'macs': macs,
            'fonte': 'a própria impressora (página da HP)' if mac else None, 'nome': None, 'modelo': modelo,
            'fabricante': rede.fabricante(mac)}


def rede_simulada(por_ip):
    """sondar(n) devolve o que estiver em por_ip[octeto] (padrão: ninguém respondeu)."""
    def f(n, proxies=()):
        return por_ip.get(n - BASE) or sonda(n)
    return f


def zerar_banco():
    conn = rede.conectar()
    try:
        with conn:
            for t in ('rede_ips', 'rede_faixas', 'rede_vistos', 'rede_varreduras'):
                conn.execute(f'DELETE FROM {t}')  # noqa: S608
            conn.execute("DELETE FROM rede_meta WHERE chave IN ('migracoes_iniciais', 'campo_preparo')")
            for t in ('rede_migracoes', 'rede_migracao_eventos'):
                try:
                    conn.execute(f'DELETE FROM {t}')  # noqa: S608
                except Exception:  # noqa: BLE001 (tabela ainda não criada)
                    pass
            rede._carregar_inicial(conn)
    finally:
        conn.close()
    mig._criados.clear()
    mig._ultima_sonda.clear()
    mig._sondando.clear()


class Base(unittest.TestCase):
    def setUp(self):
        zerar_banco()
        p = mock.patch.object(mig, 'INTERVALO_SONDA_S', 0)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(zerar_banco)
        self.c = painel.app.test_client()
        self.perfil('operador')

    def perfil(self, perfil, login=None):
        with self.c.session_transaction() as s:
            s['csrf'] = 'x'
            logar(s, perfil, login)

    def post(self, url, corpo):
        return self.c.post(url, json=corpo, headers={'X-CSRF-Token': 'x'})

    def item(self, quem):
        d = self.c.get('/api/rede/migracoes').get_json()
        return next(i for i in d['itens'] if i['nome'] == quem)

    def acao(self, quem, acao, **extra):
        i = self.item(quem)
        return self.post(f"/api/rede/migracoes/{i['id']}", {'acao': acao, 'versao': i['versao'], **extra})

    def cadastro(self, octeto):
        return next((i for i in self.c.get('/api/rede').get_json()['ips'] if i['ip'] == IP(octeto)), None)


class CargaESonda(Base):
    def test_carga_inicial(self):
        d = self.c.get('/api/rede/migracoes').get_json()
        nomes = [i['nome'] for i in d['itens']]
        self.assertEqual(nomes, ['FINANCEIRO', 'OPERACIONAL', 'RH'])
        fin, op, rh = d['itens']
        self.assertEqual((fin['ip_antigo'], fin['ip_novo'], fin['mac']), (IP(134), IP(43), FIN))  # MAC do cadastro do .43
        self.assertEqual(op['mac'], '')
        self.assertTrue(rh['antigo_dhcp'])
        self.assertEqual([e['id'] for e in fin['extras_lista']], ['wifi', 'wifi_direct', 'relatorio'])
        self.assertIn('203.0.113.43', ' '.join(fin['passos']['painel']))
        self.assertIn('Automático (DHCP)', rh['desfazer'])
        self.assertIn('203.0.113.134', fin['desfazer'])
        self.assertEqual(d['progresso'], {'total': 3, 'concluidos': 0, 'problemas': 0, 'andamento': 0})
        self.assertEqual(d['valores']['mascara'], '255.255.255.0')

    def test_carga_so_uma_vez(self):
        self.assertEqual(len(self.c.get('/api/rede/migracoes').get_json()['itens']), 3)
        conn = rede.conectar()
        with conn:
            conn.execute('DELETE FROM rede_migracoes')
        conn.close()
        mig._criados.clear()
        self.assertEqual(self.c.get('/api/rede/migracoes').get_json()['itens'], [])  # apagou: não volta sozinho

    def test_sonda_le_mac_da_hp_atras_da_ponte(self):
        with mock.patch.object(rede, 'pingar', return_value=[254]), mock.patch.object(rede, 'nbstat', return_value=None), \
                mock.patch.object(rede, 'consultar_hp', return_value={'modelo': 'HP LaserJetfdw', 'mac_cabo': FIN, 'mac_wifi': None}), \
                mock.patch.object(rede, '_rodar', return_value=f'  203.0.113.43   {PONTE.replace(":", "-")}   dinâmico\n'):
            s = mig.sondar(IP(43))
        self.assertTrue(s['via_proxy'])
        self.assertEqual(s['mac'], FIN)
        self.assertEqual(s['macs'], [FIN])  # o MAC da ponte de rede não conta como do aparelho
        with mock.patch.object(rede, 'pingar', return_value=[63]), mock.patch.object(rede, 'nbstat', return_value=None), \
                mock.patch.object(rede, 'consultar_hp', return_value=None), \
                mock.patch.object(rede, '_rodar', return_value=f'  203.0.113.44   {PONTE.replace(":", "-")}   dinâmico\n'):
            s = mig.sondar(IP(44))
        self.assertTrue(s['responde'] and s['via_proxy'])
        self.assertIsNone(s['mac'])


class Fluxo(Base):
    def test_comecar_com_ip_livre(self):
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            r = self.acao('FINANCEIRO', 'comecar')
        self.assertEqual(r.status_code, 200, r.get_json())
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['responsavel']), ('andamento', 'teste-operador'))
        self.assertEqual(i['checagem']['situacao'], 'livre')
        self.assertIn('abra o IP novo no celular', i['checagem']['texto'])

    def test_ip_ocupado_exige_confirmacao(self):
        celular = sonda(IP(43), mac='42:00:5e:aa:0f:06')
        with mock.patch.object(mig, 'sondar', rede_simulada({43: celular})):
            r = self.acao('FINANCEIRO', 'comecar')
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.get_json()['confirmar']['tipo'], 'ocupado')
            self.assertIn('42:00:5e:aa:0f:06', r.get_json()['erro'])
            self.assertEqual(self.item('FINANCEIRO')['estado'], 'pendente')
            self.assertEqual(self.item('FINANCEIRO')['checagem']['situacao'], 'ocupado')  # a checagem fica gravada
            r = self.acao('FINANCEIRO', 'comecar', forcar=True, motivo='ok', confirmacao='203.0.113.43')
            self.assertEqual(r.status_code, 409)  # motivo curto demais
            r = self.acao('FINANCEIRO', 'comecar', forcar=True, motivo='o celular sai daqui a pouco', confirmacao='203.0.113.124')
            self.assertEqual(r.status_code, 409)  # IP digitado errado
            r = self.acao('FINANCEIRO', 'comecar', forcar=True, motivo='o celular sai daqui a pouco', confirmacao='203.0.113.43')
        self.assertEqual(r.status_code, 200, r.get_json())
        i = self.item('FINANCEIRO')
        self.assertEqual(i['estado'], 'andamento')
        self.assertTrue(any(e['evento'] == 'seguiu_ocupado' for e in i['eventos']))

    def test_ip_usado_recentemente_tambem_pede_confirmacao(self):
        conn = rede.conectar()
        with conn:
            conn.execute('INSERT INTO rede_vistos (ip, mac, nome, primeiro, ultimo) VALUES (?, ?, ?, ?, ?)',
                         (IP(43), 'aa:bb:cc:00:00:01', 'CELULAR', mig._agora(), mig._agora()))
        conn.close()
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            r = self.acao('FINANCEIRO', 'comecar')
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()['confirmar']['checagem']['situacao'], 'recente')

    def test_verificacao_confirma_pelo_mac(self):
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            self.acao('FINANCEIRO', 'comecar')
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), mac=FIN, via_proxy=True)})):
            r = self.acao('FINANCEIRO', 'verificar')
        self.assertEqual(r.status_code, 200)
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['concluido_como'], i['concluido_por']), ('verificado', 'servidor', 'teste-operador'))
        self.assertIn('IP antigo (203.0.113.134) não responde mais', i['verificacao']['texto'])
        cad = self.cadastro(43)
        self.assertEqual((cad['situacao'], cad['mac']), ('ativo', FIN))
        d = self.c.get('/api/rede/migracoes').get_json()
        self.assertEqual(d['progresso']['concluidos'], 1)

    def test_outro_aparelho_no_ip_novo(self):
        outro = sonda(IP(43), mac='e4:0d:36:aa:10:07')
        with mock.patch.object(mig, 'sondar', rede_simulada({43: outro, 134: sonda(IP(134), mac=FIN)})):
            self.acao('FINANCEIRO', 'verificar')  # pendente: só grava a verificação
            self.assertEqual(self.item('FINANCEIRO')['estado'], 'pendente')
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            self.assertEqual(self.acao('FINANCEIRO', 'comecar').status_code, 200)
        with mock.patch.object(mig, 'sondar', rede_simulada({43: outro, 134: sonda(IP(134), mac=FIN)})):
            self.acao('FINANCEIRO', 'verificar')
        i = self.item('FINANCEIRO')
        self.assertEqual(i['estado'], 'problema')
        self.assertIn('e4:0d:36:aa:10:07', i['problema'])
        self.assertIn('ainda responde no IP antigo', i['verificacao']['texto'])

    def test_servidor_sem_alcance_e_inconclusivo(self):
        conn = rede.conectar()
        with conn:  # última varredura: a FINANCEIRO foi vista através da ponte de rede
            conn.execute('INSERT INTO rede_varreduras (quando, por, segundos, resultado) VALUES (?, ?, ?, ?)',
                         (mig._agora(), 'automática', 30, json.dumps({'aparelhos': [
                             {'ip': IP(134), 'mac': FIN, 'mac_arp': PONTE, 'mac_proxy': True, 'saltos': 1}],
                             'proxies': [{'mac': PONTE, 'ips': [IP(134)], 'ip_proprio': IP(106)}]})))
        conn.close()
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            self.acao('FINANCEIRO', 'comecar')
            r = self.acao('FINANCEIRO', 'verificar')
        self.assertEqual(r.status_code, 200)
        i = self.item('FINANCEIRO')
        self.assertEqual(i['estado'], 'andamento')  # nada de "falhou"
        self.assertEqual(i['verificacao']['classe'], 'sem_resposta')
        self.assertIn('Inconclusivo, não é falha', i['verificacao']['texto'])
        self.assertIn('fica atrás da ponte de rede', i['verificacao']['texto'])
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), responde=True, via_proxy=True)})):
            self.acao('FINANCEIRO', 'verificar')
        self.assertEqual(self.item('FINANCEIRO')['verificacao']['classe'], 'sem_mac')

    def test_conferido_no_local_e_varredura_promove(self):
        r = self.acao('FINANCEIRO', 'conferir_local', como='pagina', motivo='servidor não alcança (ponte de rede)', mac4='1234')
        self.assertEqual(r.status_code, 400)
        self.assertIn('não batem', r.get_json()['erro'])
        r = self.acao('FINANCEIRO', 'conferir_local', como='pagina', motivo='x', mac4='0a01')
        self.assertEqual(r.status_code, 400)  # motivo curto
        r = self.acao('FINANCEIRO', 'conferir_local', como='pagina', motivo='servidor não alcança (ponte de rede)', mac4='0A:01')
        self.assertEqual(r.status_code, 200, r.get_json())
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['concluido_como']), ('local', 'local'))
        self.assertIn('servidor não alcança', i['motivo'])
        rede.registrar_varredura({'aparelhos': [{'ip': IP(43), 'mac': FIN, 'ttls': [254]}], 'proxies': []}, 'automática', 1)
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['concluido_como']), ('verificado', 'varredura'))
        self.assertIn('servidor não alcança', i['motivo'])  # o motivo do local fica no histórico

    def test_mac_novo_e_gravado(self):
        op = sonda(IP(44), mac='30:8d:99:00:00:35', modelo='HP LaserJet MFP')
        with mock.patch.object(mig, 'sondar', rede_simulada({44: op})):
            self.acao('OPERACIONAL', 'verificar')
        i = self.item('OPERACIONAL')
        self.assertEqual((i['estado'], i['verificacao']['classe']), ('pendente', 'mac_novo'))
        r = self.acao('OPERACIONAL', 'gravar_mac')
        self.assertEqual(r.status_code, 200, r.get_json())
        i = self.item('OPERACIONAL')
        self.assertEqual((i['estado'], i['mac']), ('verificado', '30:8d:99:00:00:35'))
        self.assertEqual(self.cadastro(44)['mac'], '30:8d:99:00:00:35')

    def test_local_sem_mac_cadastrado_aceita_mac_digitado(self):
        r = self.acao('OPERACIONAL', 'conferir_local', como='relatorio', motivo='servidor sem alcance', mac='30-8D-99-00-00-35')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.item('OPERACIONAL')['mac'], '30:8d:99:00:00:35')

    def test_desfazer_volta_o_plano(self):
        conn = rede.conectar()
        with conn:  # cadastro do IP antigo, que sai na conclusão e volta no desfazer
            conn.execute("INSERT INTO rede_ips (ip, nome, mac, metodo, situacao) VALUES (?, 'FINANCEIRO', NULL, 'aparelho', 'ativo')",
                         (IP(134),))
        conn.close()
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), mac=FIN)})):
            self.acao('FINANCEIRO', 'verificar')
        self.assertIsNone(self.cadastro(134))
        r = self.acao('FINANCEIRO', 'desfazer', motivo='voltei no painel touch')
        self.assertEqual(r.status_code, 200, r.get_json())
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['concluido_como']), ('pendente', None))
        self.assertEqual(self.cadastro(43)['situacao'], 'planejado')
        self.assertEqual(self.cadastro(134)['nome'], 'FINANCEIRO')

    def test_desfazer_volta_cadastro_antigo_com_mac(self):
        conn = rede.conectar()
        with conn:  # o cadastro antigo tem o mesmo MAC que vai para o IP novo na conclusão
            conn.execute("INSERT INTO rede_ips (ip, nome, mac, metodo, situacao) VALUES (?, 'FINANCEIRO', ?, 'aparelho', 'ativo')",
                         (IP(134), FIN))
        conn.close()
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), mac=FIN)})):
            self.acao('FINANCEIRO', 'verificar')
        self.assertEqual(self.cadastro(43)['mac'], FIN)
        self.assertEqual(self.acao('FINANCEIRO', 'desfazer').status_code, 200)
        self.assertEqual((self.cadastro(134) or {}).get('mac'), FIN)
        self.assertFalse(self.cadastro(43)['mac'])

    def test_concluido_nao_vira_problema(self):
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), mac=FIN)})):
            self.acao('FINANCEIRO', 'verificar')
        with mock.patch.object(mig, 'sondar', rede_simulada({43: sonda(IP(43), mac='42:00:5e:aa:0f:06')})):
            self.acao('FINANCEIRO', 'verificar')
        i = self.item('FINANCEIRO')
        self.assertEqual((i['estado'], i['verificacao']['classe']), ('verificado', 'outro'))
        self.assertEqual(self.acao('FINANCEIRO', 'problema', texto='celular no IP').status_code, 400)
        self.assertEqual(self.acao('FINANCEIRO', 'desfazer').status_code, 200)
        self.assertEqual(self.cadastro(43)['situacao'], 'planejado')

    def test_problema_extras_e_pcs(self):
        r = self.acao('RH', 'problema', texto='visor travado')
        self.assertEqual(self.item('RH')['estado'], 'problema')
        r = self.acao('FINANCEIRO', 'extra', extra='wifi', feito=True)
        self.assertTrue(self.item('FINANCEIRO')['extras']['wifi']['feito'])
        r = self.acao('FINANCEIRO', 'extra', extra='naoexiste', feito=True)
        self.assertEqual(r.status_code, 400)
        self.acao('FINANCEIRO', 'pc', pc='adicionar', nome='MARINA-FINANCEIRO')
        r = self.acao('FINANCEIRO', 'pc', pc='adicionar', nome='marina-financeiro')
        self.assertEqual(r.status_code, 400)  # repetido
        pc = self.item('FINANCEIRO')['pcs'][0]
        self.acao('FINANCEIRO', 'pc', pc='feito', id=pc['id'], feito=True)
        self.assertTrue(self.item('FINANCEIRO')['pcs'][0]['feito'])
        self.acao('FINANCEIRO', 'pc', pc='remover', id=pc['id'])
        self.assertEqual(self.item('FINANCEIRO')['pcs'], [])


class Seguranca(Base):
    def test_versao_velha_da_conflito(self):
        i = self.item('RH')
        self.post(f"/api/rede/migracoes/{i['id']}", {'acao': 'problema', 'versao': i['versao'], 'texto': 'primeiro'})
        r = self.post(f"/api/rede/migracoes/{i['id']}", {'acao': 'problema', 'versao': i['versao'], 'texto': 'segundo'})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()['conflito'])
        self.assertIn('teste-operador alterou', r.get_json()['erro'])

    def test_toque_duplo_na_verificacao(self):
        i = self.item('FINANCEIRO')
        entrou, solta = threading.Event(), threading.Event()

        def lenta(n, proxies=()):
            entrou.set()
            solta.wait(5)
            return sonda(n)

        res = {}
        with mock.patch.object(mig, 'sondar', lenta):
            t = threading.Thread(target=lambda: res.setdefault('r', mig.acao(i['id'], {'acao': 'verificar'}, 'a')))
            t.start()
            entrou.wait(5)
            with self.assertRaises(mig.Conflito):
                mig.acao(i['id'], {'acao': 'verificar'}, 'b')
            r = self.post(f"/api/rede/migracoes/{i['id']}", {'acao': 'verificar'})
            self.assertEqual(r.status_code, 409)
            solta.set()
            t.join(5)
        self.assertIn('Inconclusivo', res['r'])
        verificacoes = [e for e in self.item('FINANCEIRO')['eventos'] if e['evento'] == 'verificacao']
        self.assertEqual(len(verificacoes), 1)

    def test_outra_pessoa_com_o_item(self):
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            self.acao('FINANCEIRO', 'comecar')
            self.perfil('operador', 'outro-operador')
            r = self.acao('FINANCEIRO', 'comecar')
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.get_json()['confirmar']['tipo'], 'assumir')
            r = self.acao('FINANCEIRO', 'comecar', assumir=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.item('FINANCEIRO')['responsavel'], 'outro-operador')

    def test_perfis(self):
        i = self.item('RH')
        self.perfil('leitura')
        self.assertEqual(self.c.get('/api/rede/migracoes').status_code, 200)
        self.assertEqual(self.post(f"/api/rede/migracoes/{i['id']}", {'acao': 'problema', 'versao': i['versao'], 'texto': 'x x'}).status_code, 403)
        self.assertEqual(self.post('/api/rede/migracoes/preparo', {'item': 'dhcp', 'feito': True}).status_code, 403)
        self.perfil('operador')
        r = self.post('/api/rede/migracoes', {'acao': 'remover', 'id': i['id'], 'versao': i['versao']})
        self.assertEqual(r.status_code, 403)  # mexer no plano: só admin
        self.perfil('admin')
        r = self.post('/api/rede/migracoes', {'acao': 'remover', 'id': i['id'], 'versao': i['versao']})
        self.assertEqual(r.status_code, 200)

    def test_destino_validado_no_servidor(self):
        self.perfil('admin')
        base = {'acao': 'salvar', 'nome': 'CAMERA', 'modelo': 'generico', 'ip_antigo': '165'}
        r = self.post('/api/rede/migracoes', {**base, 'ip_novo': '205'})
        self.assertIn('faixa de IP fixo', r.get_json()['erro'])  # .205 é DHCP
        r = self.post('/api/rede/migracoes', {**base, 'ip_novo': '43'})
        self.assertIn('já é o IP novo', r.get_json()['erro'])
        r = self.post('/api/rede/migracoes', {**base, 'ip_novo': '93'})
        self.assertIn('SERVIDOR', r.get_json()['erro'])  # em uso no cadastro
        r = self.post('/api/rede/migracoes', {**base, 'ip_novo': '28', 'mac': FIN})
        self.assertIn('Um aparelho, um IP', r.get_json()['erro'])
        r = self.post('/api/rede/migracoes', {**base, 'ip_novo': '28', 'nome': 'Câmera portão'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.cadastro(28)['situacao'], 'planejado')
        # destino que deixou de ser fixo depois de cadastrado: o "começar" recusa
        conn = rede.conectar()
        with conn:
            conn.execute("UPDATE rede_faixas SET tipo = 'dhcp' WHERE inicio <= ? AND fim >= ?", (IP(28), IP(28)))
        conn.close()
        self.perfil('operador')
        with mock.patch.object(mig, 'sondar', rede_simulada({})):
            r = self.acao('Câmera portão', 'comecar')
        self.assertEqual(r.status_code, 400)
        self.assertIn('faixa de IP fixo', r.get_json()['erro'])

    def test_preparo(self):
        rede.registrar_varredura({'aparelhos': [{'ip': IP(134), 'mac': FIN, 'mac_arp': PONTE, 'mac_proxy': True},
                                                {'ip': IP(53), 'mac': 'aa:bb:cc:00:00:09'}],
                                  'proxies': [{'mac': PONTE, 'ips': [IP(134), IP(140)], 'ip_proprio': IP(106)}]}, 'automática', 1)
        d = self.c.get('/api/rede/migracoes').get_json()
        p = {x['id']: x for x in d['preparo']}
        self.assertIn('.108–.254', p['dhcp']['texto'])
        self.assertEqual(p['ponte']['sinal']['n'], 2)
        self.assertEqual(p['dhcp']['sinal']['n'], 1)  # .53 sem cadastro em faixa fixa
        r = self.post('/api/rede/migracoes/preparo', {'item': 'ponte', 'feito': True, 'obs': 'um cabo extra pro switch 2'})
        p = {x['id']: x for x in r.get_json()['preparo']}
        self.assertTrue(p['ponte']['feito'])
        self.assertEqual(p['ponte']['por'], 'teste-operador')
        self.assertEqual(self.post('/api/rede/migracoes/preparo', {'item': 'x'}).status_code, 400)

    def test_powershell(self):
        self.perfil('admin')
        self.post('/api/rede/migracoes', {'acao': 'salvar', 'nome': "SALA D'ÁGUA", 'modelo': 'hp_laserjet', 'antigo_dhcp': True,
                                          'ip_novo': '46'})
        i = self.item("SALA D'ÁGUA")
        t = self.c.get(f"/api/rede/migracoes/{i['id']}/powershell").get_json()['texto']
        self.assertIn("$Nome     = 'SALA D''ÁGUA'", t)
        self.assertIn("$IpAntigo = ''", t)
        t = self.c.get(f"/api/rede/migracoes/{self.item('FINANCEIRO')['id']}/powershell").get_json()['texto']
        self.assertIn("$IpAntigo = '203.0.113.134'", t)
        self.assertIn('Read-Host', t)  # só troca depois do "S"
        self.assertIn('[regex]::Escape($IpAntigo)', t)  # .134 não pega .1340/.34


if __name__ == '__main__':
    unittest.main()
