"""Lista única de aparelhos (rede_aparelhos.py + GET /api/rede/aparelhos) e a sincronização de nome e MAC entre
inventário, endereços e migração. Nada de rede de verdade: varreduras e vistos são gravados direto no banco.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_rede_inventario import ALEATORIO, Base, IP, PC1, PC2, inv, mig, painel, rede, vistos  # noqa: E402
import rede_aparelhos as ap  # noqa: E402  (a pasta do painel entra no caminho pelo import acima)


def varredura(*aparelhos, proxies=()):
    lista = [{'ip': IP(o), 'mac': mac, 'nome': nome, 'tipo': None, 'responde_ping': True, 'ttls_distintos': [128]}
             for o, mac, nome in aparelhos]
    rede.registrar_varredura({'aparelhos': lista, 'proxies': list(proxies)}, 'teste', 1)


class ComAparelhos(Base):
    def setUp(self):
        super().setUp()
        self.sala = inv.situacao()['salas'][0]['id']

    def pc(self, nome, mac=None, atual=None, responsavel='', **extra):
        d = {'tipo': 'pc', 'nome': nome, 'mac': mac, 'ip_atual': IP(atual) if atual else None, 'sala': self.sala,
             'responsavel': responsavel, 'conexao': 'cabo', 'impressoras': [], **extra}
        inv.salvar_dispositivo(d, 'teste')
        return self.disp(nome)

    def disp(self, nome):
        return next(d for d in inv.situacao()['dispositivos'] if d['nome'] == nome)

    def endereco(self, o, nome, mac=None, categoria='PC', **extra):
        rede.salvar_ip({'ip': rede.ip_txt(IP(o)), 'nome': nome, 'mac': mac or '', 'categoria': categoria,
                        'metodo': 'aparelho', 'situacao': 'ativo', **extra}, 'teste')

    def aparelhos(self, nome=None):
        lista = ap.situacao()['aparelhos']
        return lista if nome is None else [a for a in lista if a['nome'] == nome]

    def um(self, nome):
        achados = self.aparelhos(nome)
        self.assertEqual(len(achados), 1, achados)
        return achados[0]


class Juncao(ComAparelhos):
    def test_mesmo_mac_vira_um_aparelho_com_ip_de_agora_e_historico(self):
        d = self.pc('PC-A', PC1, atual=136, responsavel='Marina')
        vistos((213, PC1, 'PC-A'), dias=3)
        varredura((145, PC1, 'PC-A'))
        a = self.um('PC-A')
        self.assertEqual((a['dispositivo'], a['ip'], a['agora'], a['responsavel']), (d['id'], IP(145), True, 'Marina'))
        self.assertEqual({h['ip'] for h in a['historico']}, {IP(145), IP(213)})

    def test_nome_casa_quando_falta_o_mac_de_um_lado(self):
        self.pc('PC-A')
        self.endereco(58, 'pc-a', PC1)
        a = self.um('PC-A')
        self.assertEqual((a['cadastros'], a['mac']), ([IP(58)], PC1))

    def test_mesmo_nome_com_macs_diferentes_nao_junta_e_avisa(self):
        self.pc('PC-A', PC1)
        self.endereco(58, 'PC-A', PC2)
        dois = self.aparelhos('PC-A')
        self.assertEqual(len(dois), 2)
        self.assertEqual([a['mesmo_nome'] for a in dois if a['dispositivo'] is None],
                         [a['chave'] for a in dois if a['dispositivo'] is not None])

    def test_impressora_e_sala_de_mesmo_nome_que_o_pc_nao_se_misturam(self):
        self.pc('OPERACIONAL')
        self.assertEqual({a['tipo'] for a in self.aparelhos('OPERACIONAL')}, {'pc', 'impressora'})

    def test_visto_sem_cadastro_antigo_so_na_busca(self):
        vistos((3, PC1, 'NOVO'), dias=1)
        vistos((4, PC2, 'ANTIGO'), dias=20)
        self.assertEqual([(a['cadastrado'], a['recente']) for a in (self.um('NOVO'), self.um('ANTIGO'))],
                         [(False, True), (False, False)])

    def test_sem_mac_nem_nome_identifica_pelo_endereco_cadastrado(self):
        self.endereco(58, 'CAMERA', PC1, categoria='Outro')
        varredura((58, None, None))
        a = self.um('CAMERA')
        self.assertTrue(a['agora'] and a['pelo_ip'])

    def reservado(self, nome='PC-A', mac=PC1):
        return self.pc(nome, mac)['ip_planejado'] - IP(0)

    def test_sem_mac_nem_nome_identifica_pelo_ip_reservado(self):
        o = self.reservado()
        varredura((o, None, None))
        a = self.um('PC-A')
        self.assertEqual((a['agora'], a['pelo_ip'], a['ip']), (True, True, IP(o)))
        self.assertEqual(self.aparelhos(''), [])  # não sobra uma linha "sem cadastro" para a mesma resposta

    def test_resposta_anterior_sem_mac_continua_contando(self):
        o = self.reservado()
        varredura((o, None, None), (3, None, None))
        with mock.patch.object(rede, '_agora', return_value='2999-01-01T00:00:00'):
            varredura((58, PC2, 'OUTRO'))
        a = self.um('PC-A')
        self.assertEqual((a['agora'], a['pelo_ip'], a['ip']), (False, True, IP(o)))
        self.assertIsNotNone(a['visto_em'])
        self.assertEqual(self.aparelhos(''), [])  # o .3 antigo e sem dono não vira aparelho

    def test_ip_reservado_nao_vale_se_o_pc_se_identificou_em_outro(self):
        o = self.reservado()
        varredura((o, None, None), (3, PC1, 'PC-A'))
        a = self.um('PC-A')
        self.assertEqual((a['na_rede'], a['pelo_ip']), ([IP(3)], False))
        self.assertEqual(len(self.aparelhos('')), 1)

    def test_outro_aparelho_no_ip_reservado_nao_vira_o_dono(self):
        o = self.reservado()
        varredura((o, PC2, 'INTRUSO'))
        self.assertIsNone(self.um('PC-A')['visto_em'])

    def test_impressora_no_ip_reservado_nao_vira_o_pc(self):
        o = self.reservado()
        rede.registrar_varredura({'aparelhos': [{'ip': IP(o), 'mac': None, 'nome': None, 'impressora': True}], 'proxies': []}, 'teste', 1)
        self.assertFalse(self.um('PC-A')['agora'])
        self.assertEqual([a['tipo'] for a in self.aparelhos('')], ['impressora'])

    def resposta_antiga(self, o, dias):
        quando = (datetime.now() - timedelta(days=dias)).isoformat(timespec='seconds')
        conn = rede.conectar()
        with conn:
            conn.execute('INSERT INTO rede_ips_vistos (ip, primeiro, ultimo) VALUES (?, ?, ?)', (IP(o), quando, quando))
        conn.close()

    def test_resposta_de_antes_do_prazo_nao_e_de_quem_reservou_depois(self):
        self.resposta_antiga(self.reservado(), rede.DIAS_SEM_MAC + 3)
        self.assertIsNone(self.um('PC-A')['visto_em'])

    def test_resposta_antiga_no_dhcp_nao_e_do_ultimo_dono(self):
        f = next(f for f in rede.situacao()['faixas'] if f['tipo'] == 'dhcp')
        o = f['inicio'] + 5 - IP(0)
        self.pc('PC-A', PC1, atual=o)
        self.resposta_antiga(o, 1)
        self.assertIsNone(self.um('PC-A')['visto_em'])

    def test_ip_reservado_ganha_as_tentativas_extras_da_varredura(self):
        self.assertIn(IP(self.reservado()), rede._conhecidos())

    def test_outro_aparelho_no_ip_cadastrado_nao_vira_o_dono(self):
        self.endereco(58, 'CAMERA', PC1, categoria='Outro')
        varredura((58, PC2, 'INTRUSO'))
        self.assertFalse(self.um('CAMERA')['agora'])
        self.assertEqual(self.um('INTRUSO')['ip'], IP(58))

    def test_mac_do_roteador_no_historico_nao_e_aparelho(self):
        vistos((165, ALEATORIO, None), dias=1)
        varredura((58, PC1, 'PC-A'), proxies=[{'mac': ALEATORIO, 'ips': [IP(165)], 'ip_proprio': None}])
        self.assertEqual([a for a in self.aparelhos() if a['mac'] == ALEATORIO], [])


class Alertas(ComAparelhos):
    def tipos(self, o):
        return [a['tipo'] for a in rede.situacao()['alertas'] if a['ip'] == IP(o)]

    def test_pc_do_inventario_em_faixa_fixa_nao_e_sem_cadastro(self):
        self.pc('PC-A', PC1, atual=55)
        varredura((55, PC1, 'PC-A'), (56, PC2, 'OUTRO'))
        self.assertNotIn('sem_cadastro', self.tipos(55))
        self.assertIn('sem_cadastro', self.tipos(56))

    def test_ip_reservado_em_uso_por_outro_pc_do_inventario(self):
        a = self.pc('PC-A', PC1)
        self.assertIsNotNone(a['ip_planejado'])
        self.pc('PC-B', PC2)
        o = a['ip_planejado'] - IP(0)
        varredura((o, PC2, 'PC-B'))
        self.assertIn('planejado_ocupado', self.tipos(o))


class Sincronizacao(ComAparelhos):
    def test_inventario_leva_nome_e_mac_ao_endereco(self):
        d = self.pc('PC-A')
        self.endereco(58, 'PC-A')
        inv.salvar_dispositivo({**d, 'nome': 'PC-NOVO', 'mac': PC1}, 'teste')
        i = next(i for i in rede.situacao()['ips'] if i['ip'] == IP(58))
        self.assertEqual((i['nome'], i['mac']), ('PC-NOVO', PC1))

    def test_endereco_leva_nome_e_mac_ao_inventario_e_sobe_a_versao(self):
        d = self.pc('PC-A')
        self.endereco(58, 'PC-A')
        self.endereco(58, 'PC-NOVO', PC1, ip_antigo=rede.ip_txt(IP(58)))
        n = self.disp('PC-NOVO')
        self.assertEqual((n['id'], n['mac'], n['versao']), (d['id'], PC1, d['versao'] + 1))

    def test_endereco_que_troca_de_dono_nao_mexe_no_pc_antigo(self):
        d = self.pc('PC-A', PC1, responsavel='Marina')
        self.endereco(58, 'PC-A', PC1)
        self.endereco(58, 'PC-B', PC2, ip_antigo=rede.ip_txt(IP(58)))
        n = self.disp('PC-A')
        self.assertEqual((n['mac'], n['versao']), (PC1, d['versao']))
        self.pc('PC-C', ALEATORIO, aceitar_mac_aleatorio=True)
        self.endereco(58, 'PC-A', PC1, ip_antigo=rede.ip_txt(IP(58)))
        self.endereco(58, 'PC-C', ip_antigo=rede.ip_txt(IP(58)))  # sem MAC, nome já cadastrado
        self.assertEqual(self.disp('PC-A')['id'], d['id'])

    def test_nome_repetido_recusa_e_nao_grava_nada(self):
        self.pc('PC-A', PC1)
        self.pc('PC-B', PC2)
        self.endereco(58, 'PC-A', PC1)
        with self.assertRaises(rede.Erro):
            self.endereco(58, 'PC-B', PC1, ip_antigo=rede.ip_txt(IP(58)))
        self.assertEqual(next(i for i in rede.situacao()['ips'] if i['ip'] == IP(58))['nome'], 'PC-A')

    def test_renomear_impressora_acompanha_na_migracao(self):
        m = next(i for i in mig.situacao()['itens'] if i['mac'])
        d = next(d for d in inv.situacao()['dispositivos'] if d['mac'] == m['mac'])
        inv.salvar_dispositivo({**d, 'nome': 'IMPRESSORA-X'}, 'teste')
        self.assertEqual(next(i for i in mig.situacao()['itens'] if i['id'] == m['id'])['nome'], 'IMPRESSORA-X')


class Rota(ComAparelhos):
    def test_quem_esta_usando_so_para_operador(self):
        self.pc('PC-A', PC1, atual=58)
        varredura((58, PC1, 'PC-A'))
        retrato = {'sistemas': {'x': {'pessoas': [
            {'ip': rede.ip_txt(IP(58)), 'nome': 'Marina', 'login': 'marina', 'ativo': True},
            {'ip': rede.ip_txt(IP(58)), 'nome': '', 'login': '', 'ativo': True}]}}}
        usando = {}
        with mock.patch.object(painel.sessoes, 'instantaneo', return_value=retrato):
            for perfil in ('leitura', 'operador'):
                self.perfil(perfil)
                r = self.c.get('/api/rede/aparelhos')
                self.assertEqual(r.status_code, 200)
                usando[perfil] = [u['nome'] for a in r.get_json()['aparelhos'] if a['nome'] == 'PC-A' for u in a['usando']]
        self.assertEqual(usando, {'leitura': [], 'operador': ['Marina']})


del Base  # senão o unittest roda a classe importada de novo aqui

if __name__ == '__main__':
    unittest.main()
