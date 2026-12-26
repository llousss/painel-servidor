"""Aba Rede (rede.py + rotas /api/rede*): validação, leitura da varredura, alertas e texto do roteador.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import os
import struct
import sys
import tempfile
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

BASE = int(rede.sub_rede().network_address)  # 203.0.113.0
IP = lambda o: BASE + o  # noqa: E731

PING_WIN = '''
Disparando 203.0.113.134 com 32 bytes de dados:
Resposta de 203.0.113.134: bytes=32 tempo=6ms TTL=63
Resposta de 203.0.113.134: bytes=32 tempo=2ms TTL=254
Resposta de 203.0.113.63: Host de destino inacessível.
'''

ARP_WIN = '''
Interface: 203.0.113.63 --- 0x10
  Endereço IP           Endereço físico       Tipo
  203.0.113.134          00-53-03-aa-0c-03     dinâmico
  203.0.113.136          e4-0d-36-aa-10-07     dinâmico
  203.0.113.255         ff-ff-ff-ff-ff-ff     estático
  224.0.0.22            01-00-5e-00-00-16     estático
  198.51.100.5              aa-bb-cc-dd-ee-ff     dinâmico
'''


def resposta_nbstat(nomes, mac=b'\x30\x8d\x99\xaa\x0a\x01'):
    cab = struct.pack('>HHHHHH', 1, 0x8400, 0, 1, 0, 0)
    pergunta = b'\x20' + b'CK' + b'A' * 30 + b'\x00' + struct.pack('>HHIH', 0x21, 1, 0, 0)
    corpo = bytes([len(nomes)])
    for nome, sufixo, grupo in nomes:
        corpo += nome.encode().ljust(15) + bytes([sufixo]) + struct.pack('>H', 0x8400 if grupo else 0x0400)
    return cab + pergunta + corpo + mac + b'\x00' * 40


class Validacao(unittest.TestCase):
    def test_ip_curto_e_completo(self):
        self.assertEqual(rede.normalizar_ip('134'), IP(134))
        self.assertEqual(rede.normalizar_ip('.134'), IP(134))
        self.assertEqual(rede.normalizar_ip('203.0.113.134'), IP(134))
        for ruim in ('0', '255', '256', '198.51.100.1', 'abc', ''):
            with self.assertRaises(rede.Erro, msg=ruim):
                rede.normalizar_ip(ruim)

    def test_mac(self):
        self.assertEqual(rede.normalizar_mac('30-8D-99-AA-0A-01'), '30:8d:99:aa:0a:01')
        self.assertEqual(rede.normalizar_mac('308d.99aa.0a01'), '30:8d:99:aa:0a:01')
        self.assertIsNone(rede.normalizar_mac(''))
        with self.assertRaises(rede.Erro):
            rede.normalizar_mac('30:8d:99')

    def test_fabricante(self):
        self.assertEqual(rede.fabricante('30:8d:99:aa:0a:01'), 'HP')
        self.assertTrue(rede.fabricante('42:00:5e:aa:0f:06').startswith('MAC aleatório'))
        self.assertIsNone(rede.fabricante('e4:0d:36:aa:10:07'))


class Leitura(unittest.TestCase):
    def test_ttl_so_do_proprio_ip(self):
        self.assertEqual(rede.ttls_do_ping(PING_WIN, '203.0.113.134'), [63, 254])
        self.assertEqual(rede.ttls_do_ping(PING_WIN, '203.0.113.63'), [])

    def test_arp_so_da_sub_rede(self):
        arp = rede.ler_arp(ARP_WIN, rede.sub_rede())
        self.assertEqual(arp, {IP(134): '00:53:03:aa:0c:03', IP(136): 'e4:0d:36:aa:10:07'})

    def test_nbstat(self):
        r = rede.ler_nbstat(resposta_nbstat([('EMPRESA', 0x00, True), ('FATURAMENTO', 0x00, False), ('FATURAMENTO', 0x20, False)]))
        self.assertEqual(r, {'nome': 'FATURAMENTO', 'grupo': 'EMPRESA', 'mac': '30:8d:99:aa:0a:01'})
        self.assertIsNone(rede.ler_nbstat(resposta_nbstat([('X', 0, False)], mac=b'\x00' * 6))['mac'])

    def test_hp(self):
        adapters = ('<io:Adapter><io:HardwareConfig><dd:Name>eth0</dd:Name><dd:MacAddress>308d99aa0a01</dd:MacAddress>'
                    '<dd:IsConnected>true</dd:IsConnected></io:HardwareConfig></io:Adapter><io:Adapter><io:HardwareConfig>'
                    '<dd:Power>on</dd:Power><dd:Name>wifi0</dd:Name><dd:MacAddress>7440bbaa1209</dd:MacAddress>'
                    '<dd:IsConnected>true</dd:IsConnected></io:HardwareConfig></io:Adapter>')
        r = rede.ler_hp(adapters, '<dd3:Hostname>FINANCEIRO</dd3:Hostname>',
                        '<dd:MakeAndModel>HP LaserJet MFP</dd:MakeAndModel>', '<dd:ConfigMethod>manual</dd:ConfigMethod>')
        self.assertEqual((r['nome'], r['modelo'], r['metodo_ip']), ('FINANCEIRO', 'HP LaserJet MFP', 'manual'))
        self.assertEqual((r['mac_cabo'], r['mac_wifi']), ('30:8d:99:aa:0a:01', '74:40:bb:aa:12:09'))
        self.assertTrue(r['wifi_conectado'] and r['cabo_conectado'])


class Analise(unittest.TestCase):
    def _cenario_ponte(self):
        ponte = '00:53:03:aa:0c:03'
        return rede.analisar_varredura([
            {'ip': IP(134), 'ttls': [254, 63, 254], 'mac_arp': ponte, 'impressora': True,
             'hp': {'nome': 'FINANCEIRO', 'mac_cabo': '30:8d:99:aa:0a:01'}},
            {'ip': IP(140), 'ttls': [63, 63], 'mac_arp': ponte},
            {'ip': IP(239), 'ttls': [254], 'mac_arp': ponte, 'impressora': True, 'hp': {'nome': 'RH', 'mac_cabo': '30:8d:99:aa:0b:02'}},
            {'ip': IP(53), 'ttls': [], 'mac_arp': ponte},  # fantasma: só a ARP do proxy
            {'ip': IP(106), 'ttls': [64], 'mac_arp': ponte},
            {'ip': IP(213), 'ttls': [], 'mac_arp': 'e4:0d:36:aa:11:08', 'netbios': {'nome': 'FATURAMENTO', 'mac': None}},
        ])

    def test_proxy_e_mac_real(self):
        r = self._cenario_ponte()
        ap = {e['ip']: e for e in r['aparelhos']}
        self.assertNotIn(IP(53), ap)  # IP só da ARP do proxy não conta como aparelho
        self.assertEqual(r['proxies'][0]['ips'], [IP(134), IP(140), IP(239)])  # a própria ponte de rede (.106, TTL 64) não conta
        self.assertEqual(r['proxies'][0]['ip_proprio'], IP(106))
        self.assertEqual(ap[IP(106)]['mac'], '00:53:03:aa:0c:03')
        self.assertEqual(ap[IP(134)]['mac'], '30:8d:99:aa:0a:01')  # MAC da HP, não o da ponte de rede
        self.assertIsNone(ap[IP(140)]['mac'])
        self.assertEqual(ap[IP(213)]['mac'], 'e4:0d:36:aa:11:08')  # sem proxy, a ARP vale
        self.assertEqual(ap[IP(134)]['ttls_distintos'], [63, 254])
        self.assertEqual(ap[IP(239)]['saltos'], 1)
        self.assertEqual(ap[IP(134)]['tipo'], 'Impressora')

    def test_alertas(self):
        v = self._cenario_ponte()
        faixas = [{'id': 1, 'inicio': IP(125), 'fim': IP(154), 'nome': 'Impressoras', 'tipo': 'fixo'},
                  {'id': 2, 'inicio': IP(205), 'fim': IP(254), 'nome': 'DHCP', 'tipo': 'dhcp'},
                  {'id': 3, 'inicio': IP(103), 'fim': IP(107), 'nome': 'Internet', 'tipo': 'fixo'}]
        ips = [{'ip': IP(134), 'nome': 'FINANCEIRO', 'mac': '30:8d:99:aa:0a:01', 'metodo': 'aparelho', 'situacao': 'ativo'},
               {'ip': IP(140), 'nome': 'OPERACIONAL', 'mac': '', 'metodo': 'aparelho', 'situacao': 'ativo'},
               {'ip': IP(210), 'nome': 'FIXO-NO-DHCP', 'mac': '', 'metodo': 'aparelho', 'situacao': 'ativo'},
               {'ip': IP(165), 'nome': 'SEM-FAIXA', 'mac': '', 'metodo': 'aparelho', 'situacao': 'ativo'}]
        vistos = {IP(140): [{'mac': 'aa:aa:aa:aa:aa:01', 'nome': None}, {'mac': '30:8d:99:00:00:35', 'nome': 'OPERACIONAL'}],
                  IP(225): [{'mac': 'aa:aa:aa:aa:aa:02'}, {'mac': 'aa:aa:aa:aa:aa:03'}]}
        alertas = rede.calcular_alertas(faixas, ips, v, vistos)
        tipos = {(a['ip'], a['tipo']) for a in alertas}
        self.assertEqual(alertas[0]['tipo'], 'proxy_arp')  # geral primeiro
        self.assertIn((IP(134), 'conflito_ttl'), tipos)
        self.assertIn((IP(210), 'fixo_no_dhcp'), tipos)
        self.assertIn((IP(165), 'fora_de_faixa'), tipos)
        self.assertIn((IP(140), 'varios_macs'), tipos)
        self.assertNotIn((IP(225), 'varios_macs'), tipos)  # na faixa do DHCP é normal
        self.assertNotIn((IP(239), 'sem_cadastro'), tipos)  # DHCP sem cadastro: normal
        self.assertIn((IP(106), 'sem_cadastro'), tipos)
        self.assertNotIn((IP(134), 'mac_diferente'), tipos)

    def test_conflito_pelo_historico_e_agrupamento(self):
        v = rede.analisar_varredura([{'ip': IP(134), 'ttls': [254], 'mac_arp': 'aa:bb:cc:00:00:29'}]
                                    + [{'ip': IP(20 + k), 'ttls': [64], 'mac_arp': f'aa:bb:cc:00:01:{k:02x}'} for k in range(5)])
        faixas = [{'id': 7, 'inicio': IP(125), 'fim': IP(154), 'nome': 'Impressoras', 'tipo': 'fixo'}]
        ips = [{'ip': IP(134), 'nome': 'FINANCEIRO', 'mac': '', 'metodo': 'aparelho', 'situacao': 'ativo'}]
        alertas = rede.calcular_alertas(faixas, ips, v, {}, {IP(134): {64, 255}})
        self.assertIn((IP(134), 'conflito_ttl'), {(a['ip'], a['tipo']) for a in alertas})
        lista = rede.para_lista(alertas, faixas)
        grupo = [a for a in lista if a['tipo'] == 'sem_cadastro_grupo']
        self.assertEqual(len(grupo), 1)
        self.assertEqual(grupo[0]['ips'], [IP(20 + k) for k in range(5)])
        self.assertFalse(any(a['tipo'] == 'sem_cadastro' for a in lista))

    def test_aparelho_em_outro_ip(self):
        v = rede.analisar_varredura([{'ip': IP(239), 'ttls': [254], 'mac_arp': '30:8d:99:aa:0b:02'}])
        ips = [{'ip': IP(135), 'nome': 'RH', 'mac': '30:8d:99:aa:0b:02', 'metodo': 'aparelho', 'situacao': 'planejado'},
               {'ip': IP(136), 'nome': 'X', 'mac': '30:8d:99:aa:0b:02', 'metodo': 'aparelho', 'situacao': 'ativo'}]
        al = {(a['ip'], a['tipo']): a['nivel'] for a in rede.calcular_alertas([], ips, v, {})}
        self.assertEqual(al[(IP(135), 'em_outro_ip')], 'alerta')
        self.assertEqual(al[(IP(136), 'em_outro_ip')], 'erro')

    def test_em_outro_ip_atras_do_proxy(self):
        ponte = '00:53:03:aa:0c:03'
        v = rede.analisar_varredura([{'ip': IP(n), 'ttls': [63], 'mac_arp': ponte} for n in (14, 50)]
                                    + [{'ip': IP(239), 'ttls': [254], 'mac_arp': ponte, 'hp': {'mac_cabo': '30:8d:99:aa:0b:02'}}])
        ips = [{'ip': IP(135), 'nome': 'RH', 'mac': '30:8d:99:aa:0b:02', 'metodo': 'aparelho', 'situacao': 'ativo'}]
        self.assertIn((IP(135), 'em_outro_ip'), {(a['ip'], a['tipo']) for a in rede.calcular_alertas([], ips, v, {})})

    def test_nome_com_quebra_de_linha(self):
        with self.assertRaises(rede.Erro):
            rede.salvar_ip({'ip': '149', 'nome': 'X\nend', 'metodo': 'aparelho'}, 'teste')

    def test_mac_diferente(self):
        v = rede.analisar_varredura([{'ip': IP(134), 'ttls': [64], 'mac_arp': 'aa:bb:cc:00:00:01'}])
        ips = [{'ip': IP(134), 'nome': 'FINANCEIRO', 'mac': '30:8d:99:aa:0a:01', 'metodo': 'aparelho', 'situacao': 'ativo'}]
        tipos = {a['tipo'] for a in rede.calcular_alertas([], ips, v, {})}
        self.assertIn('mac_diferente', tipos)


class Rotas(unittest.TestCase):
    def setUp(self):
        self.c = painel.app.test_client()
        with self.c.session_transaction() as s:
            s['csrf'] = 'x'
            logar(s, 'admin')

    def _post(self, url, corpo, perfil=None):
        if perfil:
            with self.c.session_transaction() as s:
                logar(s, perfil)
        return self.c.post(url, json=corpo, headers={'X-CSRF-Token': 'x'})

    def test_plano_inicial_carregado(self):
        r = self.c.get('/api/rede').get_json()
        nomes = {f['nome'] for f in r['faixas']}
        self.assertIn('Impressoras', nomes)
        dhcp = [f for f in r['faixas'] if f['tipo'] == 'dhcp']
        self.assertEqual((dhcp[0]['inicio'], dhcp[0]['fim']), (IP(108), IP(254)))
        self.assertTrue(any(i['nome'] == 'FINANCEIRO' and i['ip'] == IP(43) for i in r['ips']))

    def test_ip_crud_e_validacoes(self):
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '150', 'nome': 'TESTE', 'metodo': 'aparelho'})
        self.assertEqual(r.status_code, 200, r.get_json())
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '150', 'nome': 'OUTRO', 'metodo': 'aparelho'})
        self.assertEqual(r.status_code, 400)  # já cadastrado
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '151', 'nome': 'X', 'metodo': 'reserva'})
        self.assertIn('MAC', r.get_json()['erro'])
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '152', 'nome': 'X', 'metodo': 'aparelho', 'mac': '30:8d:99:aa:0a:01'})
        self.assertIn('já está em', r.get_json()['erro'])  # MAC da FINANCEIRO
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '153', 'ip_antigo': '150', 'nome': 'TESTE', 'metodo': 'aparelho'})
        ips = {i['ip'] for i in r.get_json()['ips']}
        self.assertIn(IP(153), ips)
        self.assertNotIn(IP(150), ips)
        r = self._post('/api/rede/ips', {'acao': 'remover', 'ip': '153'})
        self.assertNotIn(IP(153), {i['ip'] for i in r.get_json()['ips']})

    def test_faixa_sem_sobreposicao(self):
        r = self._post('/api/rede/faixas', {'acao': 'salvar', 'inicio': '40', 'fim': '60', 'nome': 'X', 'tipo': 'fixo', 'cor': 'azul'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Encosta na faixa', r.get_json()['erro'])

    def test_perfis(self):
        r = self._post('/api/rede/faixas', {'acao': 'remover', 'id': 1}, perfil='operador')
        self.assertEqual(r.status_code, 403)
        r = self._post('/api/rede/ips', {'acao': 'salvar', 'ip': '149', 'nome': 'OP', 'metodo': 'aparelho'}, perfil='operador')
        self.assertEqual(r.status_code, 200)
        r = self._post('/api/rede/ips', {'acao': 'remover', 'ip': '149'}, perfil='leitura')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.get('/api/rede').status_code, 200)

    def test_varrer_em_segundo_plano(self):
        with mock.patch.object(rede, 'varrer', return_value={'aparelhos': [
                {'ip': IP(134), 'ttls': [254], 'mac': '30:8d:99:aa:0a:01', 'ttls_distintos': [254]}], 'proxies': []}):
            r = self._post('/api/rede/varrer', {}, perfil='operador')
            self.assertEqual(r.status_code, 202)
            for _ in range(50):
                if not rede.varrendo():
                    break
                import time
                time.sleep(0.05)
        d = self.c.get('/api/rede').get_json()
        self.assertEqual(d['varredura']['aparelhos'][0]['ip'], IP(134))
        self.assertIn(str(IP(134)), d['vistos'])


class AgendaDaVarredura(unittest.TestCase):
    """A thread da varredura automática não pode morrer com um servicos.json meio gravado."""

    def test_servicos_json_meio_gravado_nao_derruba(self):
        import config
        with tempfile.TemporaryDirectory() as pasta:
            arq = Path(pasta) / 'servicos.json'
            arq.write_text('{"servicos": [], "rede": {"varrer_a_cada_', encoding='utf-8')  # cortado no meio
            with mock.patch.object(config, 'SERVICOS_JSON', arq), \
                    mock.patch.dict(config._cache, {'mtime': None, 'dados': None}), \
                    mock.patch.object(rede, 'varrer_e_registrar') as varrer, \
                    self.assertLogs(rede.log, 'WARNING'):
                self.assertEqual(rede._volta_da_agenda(), rede.ESPERA_APOS_ERRO)
                varrer.assert_not_called()
                # gravação terminou: a volta seguinte já varre e dorme o intervalo configurado
                arq.write_text('{"servicos": [], "rede": {"varrer_a_cada_min": 30}}', encoding='utf-8')
                os.utime(arq, (1, 1))  # mtime diferente do anterior: o cache relê
                self.assertEqual(rede._volta_da_agenda(), 30 * 60)
                varrer.assert_called_once_with('automática')

    def test_arquivo_sumido_e_falha_inesperada(self):
        with mock.patch.object(rede, 'cfg', side_effect=FileNotFoundError('servicos.json')), \
                self.assertLogs(rede.log, 'WARNING'):
            self.assertEqual(rede._volta_da_agenda(), rede.ESPERA_APOS_ERRO)
        with mock.patch.object(rede, 'cfg', return_value={'varrer_a_cada_min': 10}), \
                mock.patch.object(rede, 'varrer_e_registrar', side_effect=RuntimeError('x')), \
                self.assertLogs(rede.log, 'ERROR'):
            self.assertEqual(rede._volta_da_agenda(), 600)

    def test_desligada(self):
        with mock.patch.object(rede, 'cfg', return_value={'varrer_a_cada_min': 0}), \
                mock.patch.object(rede, 'varrer_e_registrar') as varrer:
            self.assertEqual(rede._volta_da_agenda(), 600)
            varrer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
