"""Monitor de impressoras (rede_impressoras.py): leitura das páginas da HP, ronda (offline x sem caminho), consumo,
alertas, tela, rota de serviço do sistema de chamados. Os XMLs têm a estrutura do LEDM da HP, com valores fictícios.

Rodar da raiz do repositório:  python -m unittest tests.test_rede_impressoras
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent / 'painel'))
_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(AQUI))
from apoio import logar  # noqa: E402
import rede  # noqa: E402
import rede_impressoras as ri  # noqa: E402
import rede_inventario as inv  # noqa: E402
from test_rede_inventario import IP, zerar_banco  # noqa: E402

XML = json.loads((AQUI / 'dados' / 'impressoras_hp.json').read_text('utf-8'))
PONTE = '00:53:03:aa:0c:03'
SEG = datetime(2026, 12, 21, 10, 0)  # segunda-feira
TOKEN = 't' * 40


def paginas(nome):
    return [XML[f'{nome}-{p}'] for p in ('ProductStatusDyn', 'ConsumableConfigDyn', 'ProductUsageDyn', 'ProductConfigDyn')]


def estado(categoria, texto='', alertas=''):
    return (f'<a:ProductStatusDyn><a:Status><p:StatusCategory>{categoria}</p:StatusCategory><a:LocString lang="pt">{texto}'
            f'</a:LocString></a:Status><a:AlertTable>{alertas}</a:AlertTable></a:ProductStatusDyn>')


class Leitura(unittest.TestCase):
    def test_leitura_completa(self):
        d = ri.interpretar(*paginas('FINANCEIRO'))
        self.assertEqual((d['situacao'], d['problema'], d['toner'], d['restantes']), ('Em repouso', None, 30, 2800))
        self.assertEqual((d['modelo'], d['serie']), ('HP LaserJet MFP', 'SERIE001'))
        self.assertGreater(d['paginas'], 119000)
        self.assertEqual(d['toners'], [{'cor': 'K', 'pct': 30, 'cartucho': '100X', 'original': False, 'instalado': '2026-09-01'}])

    def test_aviso_de_suprimento_nao_e_problema(self):
        d = ri.interpretar(*paginas('OPERACIONAL'))  # tem o alerta "genuineHP", só informativo
        self.assertEqual((d['situacao'], d['problema'], d['toner'], d['paginas']), ('Pronta', None, 100, 40000))
        self.assertTrue(d['toners'][0]['original'])

    def test_problemas(self):
        self.assertEqual(ri.interpretar(estado('jamInPrinter', 'Atolamento'))['problema'], 'Papel atolado')
        self.assertEqual(ri.interpretar(estado('trayEmpty', 'Bandeja 2 vazia'))['problema'], 'Sem papel')
        self.assertEqual(ri.interpretar(estado('estadoNovo', 'Chame o técnico'))['problema'], 'Chame o técnico')
        alerta = '<a:Alert><d:ProductStatusAlertID>doorOpen</d:ProductStatusAlertID><d:Severity>Error</d:Severity></a:Alert>'
        self.assertEqual(ri.interpretar(estado('ready', 'Pronta', alerta))['problema'], 'Tampa aberta')
        self.assertIsNone(ri.interpretar(estado('cartridgeVeryLow', 'Toner baixo'))['problema'])

    def test_pagina_que_falhou_nao_derruba_a_leitura(self):
        def get(url, timeout):
            if 'ProductStatusDyn' in url:
                return paginas('FINANCEIRO')[0]
            raise OSError
        with mock.patch.object(rede, '_get', get):
            d = ri.ler('203.0.113.43')
        self.assertEqual((d['situacao'], d['toner'], d['paginas']), ('Em repouso', None, None))

    def test_outra_marca_so_diz_se_responde(self):
        with mock.patch.object(rede, '_get', return_value='<html>roteador</html>'):
            with mock.patch.object(rede, 'porta_aberta', return_value=True):
                self.assertEqual(ri.ler('203.0.113.43'), {'situacao': 'Ligada', 'problema': None, 'parcial': True})
            with mock.patch.object(rede, 'porta_aberta', return_value=False):
                self.assertIsNone(ri.ler('203.0.113.43'))


class Base(unittest.TestCase):
    def setUp(self):
        zerar_banco()
        self.addCleanup(zerar_banco)
        ri._criados.clear()
        with inv._banco() as conn:
            ri._garantir(conn)
            conn.execute('DELETE FROM rede_impressoras_leitura')
            conn.execute('DELETE FROM rede_impressoras_dia')
        for alvo, valor in (('ESPERAS', ()),):
            p = mock.patch.object(ri, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        self.c = painel.app.test_client()
        ri.situacao()  # traz as impressoras da migração para o inventário

    def imp(self, nome, agora=None):
        return next(i for i in ri.situacao(agora)['impressoras'] if i['nome'] == nome)

    def rodar(self, respostas, arp=None, testemunha=False, quando=None):
        """Uma ronda: `respostas` {nome: leitura}; quem não está nela não responde. `arp`: {último octeto: mac}."""
        nomes = {rede.ip_txt(i['ip']): i['nome'] for i in ri.situacao()['impressoras'] if i['ip'] is not None}
        saida = ''.join(f"  {rede.ip_txt(IP(o))}   {m.replace(':', '-')}   x\n" for o, m in (arp or {}).items())
        ps = [mock.patch.object(ri, 'ler', lambda ip: respostas.get(nomes[ip])),
              mock.patch.object(rede, '_rodar', return_value=saida),
              mock.patch.object(ri, '_caminho_de_pe', return_value=testemunha)]
        if quando:
            ps.append(mock.patch.object(ri, '_agora', return_value=quando.isoformat(timespec='seconds')))
        for p in ps:
            p.start()
        try:
            self.assertTrue(ri.ronda())
        finally:
            for p in ps:
                p.stop()

    def pela_ponte(self, *octetos):
        rede.registrar_varredura({'aparelhos': [], 'proxies': [{'mac': PONTE, 'ip_proprio': IP(106), 'ips': [IP(o) for o in octetos]}]}, 't', 1)


def lida(paginas=1000, serie='S1', **extra):
    return {'situacao': 'Pronta', 'problema': None, 'toner': 60, 'toners': [{'cor': 'K', 'pct': 60, 'cartucho': '100X'}],
            'restantes': 3000, 'paginas': paginas, 'serie': serie, 'modelo': 'LaserJet', **extra}


class Ronda(Base):
    def test_ok_e_offline_no_caminho_direto(self):
        self.rodar({'FINANCEIRO': lida()})
        self.assertEqual(self.imp('FINANCEIRO')['estado'], 'ok')
        self.assertEqual(self.imp('RH')['estado'], 'offline')  # fora da ponte de rede: não respondeu, está fora

    def test_todas_de_tras_da_ont_mudas_e_falta_de_caminho(self):
        self.pela_ponte(134, 140, 239)
        self.rodar({})
        self.assertEqual({self.imp(n)['estado'] for n in ('FINANCEIRO', 'OPERACIONAL', 'RH')}, {'sem_caminho'})

    def test_varredura_no_meio_da_queda_nao_acusa_as_impressoras(self):
        self.pela_ponte(134, 140, 239)
        arp = {134: PONTE, 140: PONTE, 239: PONTE}
        self.rodar({}, arp=arp)
        rede.registrar_varredura({'aparelhos': [], 'proxies': []}, 't', 1)  # ninguém de trás da ponte de rede respondeu
        for tabela in (arp, {}):
            self.rodar({}, arp=tabela)
            self.assertEqual(self.imp('RH')['estado'], 'sem_caminho')

    def test_cabo_fora_da_ont_volta_a_ser_caminho_direto(self):
        self.pela_ponte(134, 239)
        self.rodar({'RH': lida()}, arp={239: '30:8d:99:aa:0b:02'})
        self.rodar({}, arp={})
        self.assertEqual(self.imp('RH')['estado'], 'offline')

    def test_so_a_porta_de_impressao_mantem_o_problema(self):
        self.rodar({'RH': lida(problema='Sem papel')}, quando=SEG)
        self.rodar({'RH': {'situacao': 'Ligada', 'problema': None, 'parcial': True}}, quando=SEG + timedelta(minutes=5))
        i = self.imp('RH')
        self.assertEqual((i['estado'], i['texto'], i['problema_desde']), ('problema', 'Sem papel', '2026-12-21T10:00:00'))

    def test_leitura_incompleta_nao_mistura_impressoras(self):
        self.rodar({'RH': lida(paginas=1000)}, quando=SEG)
        self.rodar({'RH': lida(paginas=81000, serie=None, restantes=None, toner=100)}, quando=SEG)
        i = self.imp('RH', SEG)
        self.assertEqual((i['consumo']['hoje'], i['restantes'], i['toner']), (0, None, 100))

    def test_uma_de_tras_da_ont_responde_entao_a_outra_esta_fora(self):
        self.pela_ponte(134, 239)
        self.rodar({'FINANCEIRO': lida()}, arp={134: PONTE, 239: PONTE})
        self.assertEqual(self.imp('RH')['estado'], 'offline')

    def test_outro_aparelho_atras_da_ont_serve_de_testemunha(self):
        self.pela_ponte(134, 140, 239, 141)
        self.rodar({}, testemunha=True)
        self.assertEqual(self.imp('RH')['estado'], 'offline')

    def test_falha_guarda_a_ultima_leitura_e_desde_quando(self):
        self.rodar({'FINANCEIRO': lida()}, quando=SEG)
        self.rodar({}, quando=SEG + timedelta(minutes=5))
        self.rodar({}, quando=SEG + timedelta(minutes=10))
        i = self.imp('FINANCEIRO')
        self.assertEqual((i['estado'], i['toner'], i['paginas']), ('offline', 60, 1000))
        self.assertEqual((i['desde'], i['lido_em']), ('2026-12-21T10:05:00', '2026-12-21T10:00:00'))

    def test_tenta_de_novo_quem_nao_respondeu(self):
        vezes = []

        def ler(ip):
            vezes.append(ip)
            return lida() if vezes.count(ip) > 1 else None
        with mock.patch.object(ri, 'ESPERAS', (0,)), mock.patch.object(ri, 'ler', ler), mock.patch.object(rede, '_rodar', return_value=''):
            ri.ronda()
        self.assertEqual({i['estado'] for i in ri.situacao()['impressoras'] if i['ip']}, {'ok'})

    def test_uma_ronda_por_vez(self):
        with ri._ronda:
            self.assertFalse(ri.ronda())
        self.rodar({})
        self.assertFalse(ri.lendo())


class Consumo(unittest.TestCase):
    def linha(self, dia, inicio, fim, serie='S1'):
        return {'dia': dia, 'inicio': inicio, 'fim': fim, 'serie': serie}

    def test_diferenca_entre_dias(self):
        c = ri.consumo([self.linha('2026-12-18', 100, 150), self.linha('2026-12-21', 160, 200), self.linha('2026-12-22', 200, 230)],
                       date(2026, 12, 22))
        self.assertEqual((c['hoje'], c['d7'], c['mes']), (30, 130, 130))  # 50 + (200-150) + 30
        self.assertEqual(c['media_dia'], 26.0)  # 130 em 5 dias corridos
        self.assertIsNone(c['mes_anterior'])
        self.assertIsNone(c['serie'][0]['n'])  # antes do primeiro dia não é zero, é "sem leitura"
        self.assertEqual(c['serie'][-2]['n'], 50)

    def test_troca_de_impressora_nao_vira_consumo(self):
        c = ri.consumo([self.linha('2026-12-20', 100, 150), self.linha('2026-12-21', 90000, 90010, 'S2')], date(2026, 12, 21))
        self.assertEqual((c['hoje'], c['d30']), (10, 60))

    def test_pouco_historico_nao_da_previsao(self):
        self.assertIsNone(ri.consumo([self.linha('2026-12-21', 1, 50)], date(2026, 12, 21))['media_dia'])

    def test_expediente(self):
        c = ri.PADROES
        m = ri.minutos_de_expediente
        self.assertEqual(m(datetime(2026, 12, 21, 18, 50), datetime(2026, 12, 21, 23, 0), c), 10)
        self.assertEqual(m(datetime(2026, 12, 18, 18, 50), datetime(2026, 12, 21, 7, 5), c), 15)  # sexta -> segunda
        self.assertEqual(m(datetime(2026, 12, 19, 8, 0), datetime(2026, 12, 20, 20, 0), c), 0)    # fim de semana


class Alertas(Base):
    def conds(self, agora):
        return dict(ri.condicoes(agora))

    def id(self, nome):
        return self.imp(nome)['id']

    def test_offline_so_depois_do_prazo_e_com_quem_e_afetado(self):
        with inv._banco() as conn:
            conn.execute("INSERT INTO rede_dispositivos (tipo, nome, sala, origem) VALUES ('pc', 'RH_01', NULL, 'manual')")
            pc = conn.execute("SELECT id FROM rede_dispositivos WHERE nome = 'RH_01'").fetchone()['id']
            conn.execute('INSERT INTO rede_impressoras_uso (pc, impressora) VALUES (?, ?)', (pc, self.id('RH')))
        todas = {'FINANCEIRO': lida(), 'OPERACIONAL': lida(serie='S2'), 'RH': lida(serie='S3')}
        self.rodar(todas, quando=SEG)
        del todas['RH']
        self.rodar(todas, quando=SEG)
        chave = f"impressora-offline:{self.id('RH')}"
        self.assertNotIn(chave, self.conds(SEG + timedelta(minutes=14)))
        a = self.conds(SEG + timedelta(minutes=15))[chave]
        self.assertEqual(a['titulo'], 'Impressora RH não responde')
        self.assertIn('1 PC imprime nela: RH_01.', a['texto'])
        self.assertIn('Enquanto isso: OPERACIONAL', a['texto'])  # mesmo andar do RH

    def test_desligada_a_noite_nao_alerta_antes_do_expediente(self):
        noite = datetime(2026, 12, 21, 19, 30)
        self.rodar({'FINANCEIRO': lida()}, quando=noite)
        chave = f"impressora-offline:{self.id('RH')}"
        self.assertNotIn(chave, self.conds(noite + timedelta(hours=8)))
        self.assertIn(chave, self.conds(datetime(2026, 12, 22, 7, 20)))

    def test_sem_caminho_e_um_aviso_so_e_nao_acusa_a_impressora(self):
        self.pela_ponte(134, 140, 239)
        self.rodar({}, quando=SEG)
        r = self.conds(SEG + timedelta(minutes=40))
        self.assertEqual([k for k in r if k.startswith('impressora')], ['impressora-caminho'])
        self.assertIn('3 impressoras', r['impressora-caminho']['titulo'])

    def test_toner(self):
        self.rodar({'FINANCEIRO': lida(toner=15), 'RH': lida(toner=4, serie='S2'), 'OPERACIONAL': lida(toner=16, serie='S3')}, quando=SEG)
        r = self.conds(SEG)
        self.assertEqual(r[f"impressora-toner:{self.id('FINANCEIRO')}"]['nivel'], 'alerta')
        self.assertEqual(r[f"impressora-toner:{self.id('RH')}"]['nivel'], 'erro')
        self.assertNotIn(f"impressora-toner:{self.id('OPERACIONAL')}", r)

    def test_toner_pela_previsao(self):
        with inv._banco() as conn:
            for k, (a, b) in enumerate(((0, 500), (500, 1000), (1000, 1500))):
                conn.execute('INSERT INTO rede_impressoras_dia VALUES (?, ?, ?, ?, ?, ?)',
                             (self.id('RH'), 'S1', f'2026-12-{18 + k}', a, b, 60))
        self.rodar({'RH': lida(paginas=2000)}, quando=SEG)
        r = self.conds(SEG)[f"impressora-toner:{self.id('RH')}"]  # 60%, mas 3000 páginas a 500 por dia
        self.assertIn('acaba em 6 dias', r['texto'])

    def test_problema_na_impressora(self):
        self.rodar({'RH': lida(problema='Papel atolado')}, quando=SEG)
        self.rodar({'RH': lida(problema='Papel atolado')}, quando=SEG + timedelta(minutes=5))
        chave = f"impressora-problema:{self.id('RH')}"
        self.assertNotIn(chave, self.conds(SEG + timedelta(minutes=9)))
        self.assertEqual(self.conds(SEG + timedelta(minutes=10))[chave]['titulo'], 'Impressora RH: Papel atolado')

    def test_leitura_desligada_nao_alerta(self):
        self.rodar({'RH': lida(toner=1)}, quando=SEG)
        with mock.patch.object(ri, 'cfg', return_value={**ri.PADROES, 'ler_a_cada_min': 0}):
            self.assertEqual(ri.condicoes(SEG + timedelta(hours=2)), [])

    def test_falha_no_monitor_nao_cala_os_outros_alertas(self):
        with mock.patch.object(ri, 'condicoes', side_effect=RuntimeError):
            self.assertIsNotNone(painel.agenda.condicoes(SEG, snap={'atualizado': 'x', 'servicos': {}, 'externos': {}, 'maquina': {}}))


class Rotas(Base):
    def test_perfis(self):
        self.assertEqual(self.c.get('/api/rede/impressoras').status_code, 401)
        with self.c.session_transaction() as s:
            s['csrf'] = 'x'
            logar(s, 'leitura')
        r = self.c.get('/api/rede/impressoras')
        self.assertEqual(r.status_code, 200)
        self.assertIn('FINANCEIRO', [i['nome'] for i in r.get_json()['impressoras']])
        self.assertEqual(self.c.post('/api/rede/impressoras/ler', json={}, headers={'X-CSRF-Token': 'x'}).status_code, 403)

    def servico(self, token=TOKEN, origem='127.0.0.1', **h):
        return self.c.get('/api/servico/impressoras', headers={'X-Painel-Token': token, **h}, environ_base={'REMOTE_ADDR': origem})

    def test_ip_velho_nao_identifica_o_pc(self):
        with inv._banco() as conn:
            conn.execute("INSERT INTO rede_dispositivos (tipo, nome, mac, ip_atual, ip_planejado, origem) VALUES "
                         "('pc', 'RH_01', 'aa:bb:cc:00:00:01', ?, ?, 'manual')", (IP(182), IP(63)))
        ips = lambda: next(p for p in ri.para_servico()['pcs'] if p['nome'] == 'RH_01')['ips']  # noqa: E731
        self.assertEqual(ips(), ['203.0.113.63'])
        rede.registrar_varredura({'aparelhos': [{'ip': IP(182), 'mac': 'aa:bb:cc:00:00:01', 'ttls': [128]}], 'proxies': []}, 't', 1)
        self.assertEqual(ips(), ['203.0.113.182', '203.0.113.63'])

    def test_ler_agora_reserva_na_hora(self):
        with mock.patch.object(ri, '_ler_todas', lambda: None):  # não libera: como uma ronda em andamento
            self.assertTrue(ri.ler_em_segundo_plano())
            self.assertTrue(ri.lendo())
            self.assertFalse(ri.ler_em_segundo_plano())
            ri._ronda.release()
        self.assertFalse(ri.lendo())

    def test_rota_de_servico_so_local_e_com_o_token(self):
        with mock.patch.dict(os.environ, {'PAINEL_CHAMADOS_TOKEN': TOKEN}):
            r = self.servico()
            self.assertEqual(r.status_code, 200)
            self.assertEqual(set(r.get_json()), {'agora', 'impressoras', 'pcs'})
            with inv._banco() as conn:
                conn.execute("UPDATE rede_dispositivos SET ip_atual = ? WHERE nome = 'FINANCEIRO'", (IP(43),))
            fin = next(i for i in self.servico().get_json()['impressoras'] if i['nome'] == 'FINANCEIRO')
            self.assertEqual((fin['ip'], fin['ip_antigo']), ('203.0.113.43', '203.0.113.134'))
            self.assertEqual(self.servico(token='errado').status_code, 401)
            self.assertEqual(self.servico(token='é' * 40).status_code, 401)
            self.assertEqual(self.servico(origem='203.0.113.155').status_code, 401)
        for ruim in ('', 'curto'):
            with mock.patch.dict(os.environ, {'PAINEL_CHAMADOS_TOKEN': ruim}):
                self.assertEqual(self.servico(token=ruim).status_code, 401)


class Varredura(unittest.TestCase):
    """rede.py: roteador no meio com poucos aparelhos, passadas extras e IP visto sem MAC."""
    def setUp(self):
        zerar_banco()
        self.addCleanup(zerar_banco)

    def test_dois_ips_no_mac_da_ont_com_salto_ja_e_roteador_no_meio(self):
        r = rede.analisar_varredura([{'ip': IP(106), 'ttls': [64], 'mac_arp': PONTE}, {'ip': IP(57), 'ttls': [127], 'mac_arp': PONTE}])
        self.assertEqual(r['proxies'][0]['ips'], [IP(57)])
        self.assertIsNone(next(e for e in r['aparelhos'] if e['ip'] == IP(57))['mac'])  # o MAC é da ponte de rede, não do PC

    def test_roteador_com_dois_enderecos_nao_e_proxy(self):
        roteador = '00:53:01:aa:0d:04'
        r = rede.analisar_varredura([{'ip': IP(1), 'ttls': [255], 'mac_arp': roteador}, {'ip': IP(107), 'ttls': [255], 'mac_arp': roteador}])
        self.assertEqual(r['proxies'], [])

    def varrer(self, pings, arp=''):
        """`pings`: {octeto: [resposta por passada]} (a última se repete)."""
        vezes, dormiu = {}, []

        def pingar(ip, n=1, espera=0):
            o = int(ip.rsplit('.', 1)[1])
            lista = pings.get(o, [[]])
            vezes[o] = vezes.get(o, 0) + 1
            return lista[min(vezes[o], len(lista)) - 1]
        with mock.patch.object(rede, 'pingar', pingar), mock.patch.object(rede, '_rodar', return_value=arp), \
                mock.patch.object(rede, 'nbstat', return_value=None), mock.patch.object(rede, 'porta_aberta', return_value=False), \
                mock.patch.object(rede, '_ips_locais', return_value=set()), mock.patch.object(rede.time, 'sleep', dormiu.append):
            r = rede.varrer(conhecidos={IP(44)})
        self.vezes = vezes
        return {e['ip'] - IP(0) for e in r['aparelhos']}, dormiu

    def test_com_a_ont_no_meio_repete_e_soma(self):
        vistos, dormiu = self.varrer({106: [[64]], 57: [[127]], 44: [[], [], [], [254]]})
        self.assertEqual(vistos, {106, 57, 44})
        self.assertEqual(dormiu, list(rede.PASSADAS_EXTRAS))
        self.assertEqual(self.vezes[182], 2)  # IP nunca visto: só as duas passadas de sempre, sem carga a mais na ponte de rede

    def test_rede_sem_roteador_no_meio_nao_espera(self):
        self.assertEqual(self.varrer({1: [[255]], 213: [[128]]}), ({1, 213}, []))

    def test_ip_visto_sem_mac_nao_volta_como_livre(self):
        faixa = next(f for f in rede.situacao()['faixas'] if f['inicio'] == IP(53))
        livre = faixa['proximo_livre']
        rede.registrar_varredura({'aparelhos': [{'ip': livre, 'mac': None, 'ttls': [127]}], 'proxies': []}, 't', 1)
        rede.registrar_varredura({'aparelhos': [], 'proxies': []}, 't', 1)  # a seguinte não o alcançou
        d = rede.situacao()
        self.assertNotEqual(next(f for f in d['faixas'] if f['inicio'] == IP(53))['proximo_livre'], livre)
        self.assertEqual(d['vistos_24h'], 1)
        with inv._banco() as conn:
            self.assertIn(livre, inv._ocupados(conn))


if __name__ == '__main__':
    unittest.main()
