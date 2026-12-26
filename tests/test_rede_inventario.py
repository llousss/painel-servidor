"""Inventário de PCs por sala (rede_inventario.py + rotas /api/rede/inventario*): carga e importação dos dados atuais,
IP recomendado (concorrência e faixa cheia), MAC duplicado e aleatório, permissões, conflito de versão e os ganchos
em rede.py e na migração. Nada de rede de verdade: varreduras e vistos são gravados direto no banco.

Rodar da raiz do repositório, com o Python da venv do painel:
    python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ['PAINEL_RAIZ'] = _TMP.name
os.environ.setdefault('SECRET_KEY', 'teste')

import app as painel  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # apoio.py
from apoio import logar  # noqa: E402
import rede  # noqa: E402
import rede_inventario as inv  # noqa: E402
import rede_migracao as mig  # noqa: E402

BASE = int(rede.sub_rede().network_address)
IP = lambda o: BASE + o  # noqa: E731
FIN = '30:8d:99:aa:0a:01'
RH = '30:8d:99:aa:0b:02'
PC1 = '00:1a:2b:3c:4d:01'
PC2 = '00:1a:2b:3c:4d:02'
ALEATORIO = '3a:1a:2b:3c:4d:03'  # bit "administrado localmente" ligado


def zerar_banco(importar=True):
    conn = rede.conectar()
    try:
        with conn:
            for t in ('rede_ips', 'rede_faixas', 'rede_vistos', 'rede_ips_vistos', 'rede_varreduras', 'rede_migracoes', 'rede_migracao_eventos',
                      'rede_impressoras_uso', 'rede_dispositivos', 'rede_salas'):
                try:
                    conn.execute(f'DELETE FROM {t}')  # noqa: S608
                except Exception:  # noqa: BLE001 (tabela ainda não criada)
                    pass
            conn.execute("DELETE FROM rede_meta WHERE chave IN ('migracoes_iniciais', 'campo_preparo', 'inventario_importado', 'blocos_salas')")
            conn.execute("DELETE FROM rede_meta WHERE chave LIKE 'impressora_removida:%'")
            rede._carregar_inicial(conn)
    finally:
        conn.close()
    mig._criados.clear()
    inv._criados.clear()


def vistos(*linhas, dias=0):
    """Grava (octeto, mac, nome) em rede_vistos, como se a varredura tivesse visto há `dias` dias."""
    from datetime import datetime, timedelta
    quando = (datetime.now() - timedelta(days=dias)).isoformat(timespec='seconds')
    conn = rede.conectar()
    with conn:
        for o, mac, nome in linhas:
            conn.execute('INSERT OR REPLACE INTO rede_vistos (ip, mac, nome, primeiro, ultimo) VALUES (?, ?, ?, ?, ?)',
                         (IP(o), mac, nome, quando, quando))
    conn.close()


class Base(unittest.TestCase):
    def setUp(self):
        zerar_banco()
        self.addCleanup(zerar_banco)
        self.c = painel.app.test_client()
        self.perfil('operador')

    def perfil(self, perfil, login=None):
        with self.c.session_transaction() as s:
            s['csrf'] = 'x'
            logar(s, perfil, login)

    def post(self, url, corpo):
        return self.c.post(url, json=corpo, headers={'X-CSRF-Token': 'x'})

    def sit(self):
        return self.c.get('/api/rede/inventario').get_json()

    def sala(self, nome):
        return next(s for s in self.sit()['salas'] if s['nome'] == nome)

    def disp(self, nome, tipo=None):
        return next((d for d in self.sit()['dispositivos'] if d['nome'] == nome and (tipo is None or d['tipo'] == tipo)), None)

    def salvar(self, **campos):
        corpo = {'tipo': 'pc', **campos}
        return self.post('/api/rede/inventario/dispositivos', corpo)


class Carga(Base):
    def test_salas_e_importacao_dos_dados_atuais(self):
        d = self.sit()
        self.assertEqual([(s['nome'], s['andar']) for s in d['salas']],
                         [('FINANCEIRO', '1º andar'), ('DIRETORIA', '1º andar'), ('COMERCIAL', '1º andar'), ('COMPRAS', '1º andar'),
                          ('OPERACIONAL', 'Térreo'), ('RH', 'Térreo')])
        por_nome = {x['nome']: x for x in d['dispositivos']}
        # rede_ips com MAC viram aparelhos; impressoras do plano entram mesmo sem MAC (OPERACIONAL)
        self.assertEqual(por_nome['FINANCEIRO']['mac'], FIN)
        self.assertEqual(por_nome['FINANCEIRO']['tipo'], 'impressora')
        self.assertEqual(por_nome['FINANCEIRO']['ip_atual'], IP(134))  # IP antigo, vindo da migração
        self.assertEqual(por_nome['FINANCEIRO']['sala'], self.sala('FINANCEIRO')['id'])
        self.assertEqual(por_nome['OPERACIONAL']['mac'], '')
        self.assertEqual(por_nome['Ponte de rede']['tipo'], 'outro')
        self.assertNotIn('SERVIDOR', por_nome)  # sem MAC e não é impressora: fica só na aba Rede
        self.assertEqual({x['origem'] for x in d['dispositivos']}, {'importado'})
        # as duas faixas "PCs com IP fixo e TI" já vêm marcadas
        self.assertEqual([(f['inicio'], f['fim']) for f in d['faixas_pcs']], [(IP(53), IP(92)), (IP(98), IP(102))])
        self.assertEqual(sorted(d['alertas']['impressoras_sem_pc']),
                         sorted(por_nome[n]['id'] for n in ('FINANCEIRO', 'OPERACIONAL', 'RH')))

    def test_importacao_so_uma_vez_e_pcs_da_migracao_viram_vinculos(self):
        zerar_banco()
        conn = rede.conectar()
        with conn:  # produção: um PC já cadastrado na aba Rede com MAC e IP fixo, e PCs anotados na migração
            conn.execute("INSERT INTO rede_ips (ip, nome, categoria, mac, metodo, situacao, local) VALUES "
                         "(?, 'MARINA-FINANCEIRO', 'PC', ?, 'aparelho', 'ativo', 'sala do financeiro')", (IP(58), PC1))
        conn.close()
        self.sit()  # cria as tabelas da migração e importa
        conn = rede.conectar()
        with conn:
            pcs = [{'id': 'a', 'nome': 'marina-financeiro', 'feito': False}, {'id': 'b', 'nome': 'PC-INEXISTENTE', 'feito': False}]
            conn.execute("UPDATE rede_migracoes SET pcs = ? WHERE nome = 'FINANCEIRO'", (json.dumps(pcs),))
            conn.execute("DELETE FROM rede_meta WHERE chave = 'inventario_importado'")
            conn.execute('DELETE FROM rede_impressoras_uso')
            conn.execute('DELETE FROM rede_dispositivos')
        conn.close()
        inv._criados.clear()
        marina = self.disp('MARINA-FINANCEIRO')
        fin = self.disp('FINANCEIRO')
        self.assertEqual((marina['tipo'], marina['mac'], marina['ip_atual']), ('pc', PC1, IP(58)))
        self.assertEqual(marina['ip_planejado'], IP(58))  # já está fixo na faixa de PCs: o plano mantém
        self.assertEqual(marina['sala'], self.sala('FINANCEIRO')['id'])
        self.assertEqual(marina['impressoras'], [fin['id']])
        self.assertNotIn(fin['id'], self.sit()['alertas']['impressoras_sem_pc'])
        # nome anotado sem PC cadastrado: vira sugestão para quando o PC for cadastrado
        self.assertEqual(self.sit()['anotados_migracao']['pc-inexistente'], [fin['id']])
        # a segunda vez não importa de novo (nem recria o que foi apagado de propósito)
        self.perfil('admin')
        self.post('/api/rede/inventario/dispositivos/remover', {'id': marina['id'], 'versao': marina['versao']})
        inv._criados.clear()
        self.assertIsNone(self.disp('MARINA-FINANCEIRO'))

    def test_impressora_cadastrada_depois_na_aba_rede_entra_no_inventario(self):
        self.sit()  # importação feita
        self.perfil('admin')
        r = self.post('/api/rede/ips', {'acao': 'salvar', 'ip': '46', 'nome': 'COMPRAS', 'categoria': 'Impressora',
                                        'metodo': 'aparelho', 'local': 'sala de compras'})
        self.assertEqual(r.status_code, 200, r.get_json())
        comp = self.disp('COMPRAS', 'impressora')
        self.assertIsNotNone(comp)
        self.assertEqual(comp['sala'], self.sala('COMPRAS')['id'])
        # e já pode ser marcada em "Impressoras que usa"
        self.perfil('operador')
        r = self.salvar(nome='PC-COMPRAS', sala=self.sala('COMPRAS')['id'], impressoras=[comp['id']])
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.disp('PC-COMPRAS')['impressoras'], [comp['id']])
        self.assertEqual(len([d for d in self.sit()['dispositivos'] if d['nome'] == 'COMPRAS']), 1)  # sem duplicar

    def test_impressora_nova_da_migracao_entra_e_concluida_leva_o_ip_novo(self):
        self.sit()
        conn = rede.conectar()
        with conn:
            conn.execute("INSERT INTO rede_migracoes (nome, local, modelo, ip_antigo, ip_novo, mac, estado) "
                         "VALUES ('COMERCIAL', 'comercial', 'hp_laserjet', ?, ?, '30:8d:99:aa:bb:cc', 'pendente')",
                         (IP(182), IP(48)))
        conn.close()
        com = self.disp('COMERCIAL', 'impressora')
        self.assertEqual((com['mac'], com['ip_atual'], com['sala']), ('30:8d:99:aa:bb:cc', IP(182), self.sala('COMERCIAL')['id']))
        conn = rede.conectar()
        with conn:
            conn.execute("UPDATE rede_migracoes SET estado = 'verificado' WHERE nome = 'COMERCIAL'")
        conn.close()
        self.assertEqual(self.disp('COMERCIAL', 'impressora')['ip_atual'], IP(48))
        # IP atual digitado à mão na impressora (não é o antigo) fica como está
        fin = self.disp('FINANCEIRO', 'impressora')
        conn = rede.conectar()
        with conn:
            conn.execute('UPDATE rede_dispositivos SET ip_atual = ? WHERE id = ?', (IP(193), fin['id']))
            conn.execute("UPDATE rede_migracoes SET estado = 'verificado' WHERE nome = 'FINANCEIRO'")
        conn.close()
        self.assertEqual(self.disp('FINANCEIRO', 'impressora')['ip_atual'], IP(193))

    def test_impressora_removida_do_inventario_nao_volta(self):
        rh = self.disp('RH', 'impressora')
        self.perfil('admin')
        r = self.post('/api/rede/inventario/dispositivos/remover', {'id': rh['id'], 'versao': rh['versao']})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIsNone(self.disp('RH', 'impressora'))
        self.assertIsNone(self.disp('RH', 'impressora'))  # nem na leitura seguinte

    def test_banco_antigo_ganha_a_coluna_e_marca_as_faixas(self):
        conn = rede.conectar()
        with conn:  # faixas como estavam antes desta versão
            conn.execute('UPDATE rede_faixas SET para_pcs = 0')
        conn.close()
        self.assertEqual(self.sit()['faixas_pcs'], [])  # sem faixa marcada, nada a recomendar
        self.assertIsNone(self.sit()['ip_sugerido'])


def sem_blocos():
    """Tira o bloco de IPs de todas as salas: a sugestão volta a ser a faixa de PCs inteira."""
    conn = rede.conectar()
    with conn:
        conn.execute('UPDATE rede_salas SET ip_inicio = NULL, ip_fim = NULL')
    conn.close()


class IpRecomendado(Base):
    """Regras gerais do IP recomendado (ocupados, 409, concorrência, faixa cheia), sem blocos por sala."""

    def setUp(self):
        super().setUp()
        self.sit()  # cria as salas (com os blocos iniciais) e tira os blocos
        sem_blocos()

    def test_proximo_livre_pula_ocupados(self):
        vistos((53, PC2, 'OUTRO'))  # visto na rede
        conn = rede.conectar()
        with conn:
            conn.execute("INSERT INTO rede_ips (ip, nome, metodo, situacao) VALUES (?, 'X', 'aparelho', 'ativo')", (IP(54),))
        conn.close()
        self.assertEqual(self.sit()['ip_sugerido'], IP(55))
        r = self.salvar(nome='PC-A', sala=self.sala('RH')['id'], ip_planejado=IP(55), responsavel='Ana')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn('203.0.113.55 reservado', r.get_json()['mensagem'])
        self.assertEqual(r.get_json()['ip_sugerido'], IP(56))
        # a aba Rede mostra a reserva no "próximo livre" e não deixa cadastrar outro aparelho no IP reservado
        faixa = next(f for f in self.c.get('/api/rede').get_json()['faixas'] if f['inicio'] == IP(53))
        self.assertEqual(faixa['proximo_livre'], IP(56))
        r = self.post('/api/rede/ips', {'acao': 'salvar', 'ip': '55', 'nome': 'INTRUSO', 'metodo': 'aparelho'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('reservado para o PC "PC-A"', r.get_json()['erro'])
        r = self.post('/api/rede/ips', {'acao': 'salvar', 'ip': '55', 'nome': 'PC-A', 'metodo': 'aparelho', 'categoria': 'PC'})
        self.assertEqual(r.status_code, 200)  # o próprio PC pode

    def test_dois_salvando_juntos_o_segundo_recebe_409_e_nova_sugestao(self):
        sug = self.sit()['ip_sugerido']
        self.assertEqual(sug, IP(53))
        r1 = self.salvar(nome='PC-A', ip_planejado=sug)
        r2 = self.salvar(nome='PC-B', ip_planejado=sug)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 409)
        self.assertTrue(r2.get_json()['conflito'])
        self.assertEqual(r2.get_json()['ip_sugerido'], IP(54))
        self.assertIn('reservado para "PC-A"', r2.get_json()['erro'])
        self.assertIsNone(self.disp('PC-B'))
        self.assertEqual(self.salvar(nome='PC-B', ip_planejado=IP(54)).status_code, 200)

    def test_concorrencia_com_threads_nao_reserva_o_mesmo_ip(self):
        res = []

        def salvar(n):
            try:
                did, _ = inv.salvar_dispositivo({'tipo': 'pc', 'nome': f'PC-{n}', 'ip_planejado': IP(53)}, f'p{n}')
                res.append(('ok', did))
            except inv.IpTomado as e:
                res.append(('409', e.sugestao))

        ts = [threading.Thread(target=salvar, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        self.assertEqual(sorted(r[0] for r in res), ['409', '409', '409', 'ok'])
        planejados = [d['ip_planejado'] for d in self.sit()['dispositivos'] if d['tipo'] == 'pc']
        self.assertEqual(planejados, [IP(53)])

    def test_sem_pedido_pega_o_proximo_e_mantem_ao_editar(self):
        r = self.salvar(nome='PC-A')
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(53))
        a = self.disp('PC-A')
        r = self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', responsavel='Bia')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(53))
        # virou notebook: solta o IP (notebook fica para a etapa D)
        a = self.disp('PC-A')
        self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', tipo='notebook')
        self.assertIsNone(self.disp('PC-A')['ip_planejado'])
        self.assertEqual(self.sit()['ip_sugerido'], IP(53))

    def test_ip_fora_da_faixa_de_pcs(self):
        r = self.salvar(nome='PC-A', ip_planejado='3')
        self.assertEqual(r.status_code, 400)
        self.assertIn('não fica numa faixa de PCs', r.get_json()['erro'])
        r = self.salvar(nome='NOTE', tipo='notebook', ip_planejado='53')
        self.assertEqual(r.status_code, 400)

    def test_ip_atual_do_proprio_pc_na_faixa_pode_ser_mantido(self):
        vistos((60, PC1, 'PC-A'))
        self.assertEqual(self.salvar(nome='PC-A', mac=PC1, ip_atual='60', ip_planejado='60').status_code, 200)
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(60))
        r = self.salvar(nome='PC-B', mac=PC2, ip_planejado='60')
        self.assertEqual(r.status_code, 409)
        # mesmo nome do Windows com outro MAC (ex.: era o MAC aleatório do Wi-Fi): é o próprio PC, o IP dele vale
        vistos((61, ALEATORIO, 'PC-C'))
        r = self.salvar(nome='PC-C', mac=PC2, ip_planejado='61')
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_faixa_cheia(self):
        conn = rede.conectar()
        with conn:
            conn.execute('UPDATE rede_faixas SET para_pcs = 0')
            conn.execute("UPDATE rede_faixas SET para_pcs = 1 WHERE inicio = ?", (IP(98),))
        conn.close()
        for n in range(5):
            self.assertEqual(self.salvar(nome=f'PC-{n}').status_code, 200)
        self.assertIsNone(self.sit()['ip_sugerido'])
        r = self.salvar(nome='PC-SOBRA')
        self.assertEqual(r.status_code, 400)
        self.assertIn('está cheia', r.get_json()['erro'])
        self.assertIn('.98–.102', r.get_json()['erro'])
        r = self.salvar(nome='PC-SOBRA', ip_planejado='98')
        self.assertEqual(r.status_code, 400)  # tomado e sem outro livre: erro claro, não 409
        self.assertIn('está cheia', r.get_json()['erro'])


class Validacoes(Base):
    def test_mac_duplicado(self):
        self.assertEqual(self.salvar(nome='PC-A', mac=PC1, sala=self.sala('RH')['id']).status_code, 200)
        r = self.salvar(nome='PC-B', mac=PC1.upper().replace(':', '-'))
        self.assertEqual(r.status_code, 400)
        self.assertIn('já é de "PC-A" (RH)', r.get_json()['erro'])
        r = self.salvar(nome='pc-a')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Já existe um PC chamado', r.get_json()['erro'])
        self.assertEqual(self.salvar(nome='PC-C', mac='abc').status_code, 400)

    def test_mac_aleatorio_pede_confirmacao(self):
        r = self.salvar(nome='PC-A', mac=ALEATORIO, conexao='wifi')
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()['confirmar']['tipo'], 'mac_aleatorio')
        self.assertIn('Endereço de hardware aleatório', r.get_json()['erro'])
        self.assertIsNone(self.disp('PC-A'))
        r = self.salvar(nome='PC-A', mac=ALEATORIO, conexao='wifi', aceitar_mac_aleatorio=True)
        self.assertEqual(r.status_code, 200)
        a = self.disp('PC-A')
        self.assertTrue(a['mac_aleatorio'])
        r = self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', mac=ALEATORIO, responsavel='Ana')
        self.assertEqual(r.status_code, 200)  # editar o mesmo PC não pergunta de novo

    def test_sala_impressoras_e_campos(self):
        self.assertEqual(self.salvar(nome='PC-A', sala=9999).status_code, 400)
        self.assertEqual(self.salvar(nome='PC-A', conexao='bluetooth').status_code, 400)
        self.assertEqual(self.salvar(nome='PC-A', impressoras=[9999]).status_code, 400)
        self.assertEqual(self.salvar(nome='PC-A', responsavel='Ana\nSilva').status_code, 400)
        self.assertEqual(self.salvar(nome='', sala=self.sala('RH')['id']).status_code, 400)
        fin, rh = self.disp('FINANCEIRO'), self.disp('RH', 'impressora')
        r = self.salvar(nome='PC-A', sala=self.sala('RH')['id'], conexao='cabo', responsavel='Ana', impressoras=[rh['id'], fin['id']])
        self.assertEqual(r.status_code, 200)
        a = self.disp('PC-A')
        self.assertEqual(a['impressoras'], sorted([rh['id'], fin['id']]))
        self.assertEqual(self.sala('RH')['com_dono'], 1)
        self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', sala=self.sala('RH')['id'], impressoras=[rh['id']])
        self.assertEqual(self.disp('PC-A')['impressoras'], [rh['id']])
        self.assertEqual(self.sala('RH')['com_dono'], 0)  # responsável apagado
        self.assertIn(fin['id'], self.sit()['alertas']['impressoras_sem_pc'])

    def test_pcs_vistos_sem_cadastro(self):
        vistos((165, PC1, 'PC-NOVO'), (166, ALEATORIO, None), (167, PC2, 'PC-VELHO'))
        vistos((168, '00:1a:2b:3c:4d:09', 'PC-ANTIGO'), dias=10)
        alerta = [v['nome'] for v in self.sit()['alertas']['pcs_sem_cadastro']]
        self.assertEqual(sorted(alerta), ['PC-NOVO', 'PC-VELHO'])  # celular (MAC aleatório sem nome) e o de 10 dias ficam fora
        self.salvar(nome='pc-velho')  # sem MAC: casa pelo nome
        self.assertEqual([v['nome'] for v in self.sit()['alertas']['pcs_sem_cadastro']], ['PC-NOVO'])
        busca = {v['nome']: v for v in self.sit()['vistos'] if v['nome']}
        self.assertEqual(busca['PC-VELHO']['dispositivo'], self.disp('pc-velho')['id'])
        self.assertTrue(any(v['aleatorio'] for v in self.sit()['vistos']))

    def test_varredura_atualiza_o_ip_atual(self):
        self.salvar(nome='PC-A', mac=PC1)
        versao = self.disp('PC-A')['versao']
        rede.registrar_varredura({'aparelhos': [{'ip': IP(182), 'mac': PC1, 'nome': 'PC-A', 'ttls': [128]}], 'proxies': []}, 't', 1)
        a = self.disp('PC-A')
        self.assertEqual(a['ip_atual'], IP(182))
        self.assertEqual(a['versao'], versao)  # não conta como edição de ninguém
        self.assertEqual(a['visto']['ip'], IP(182))


class Seguranca(Base):
    def test_versao_velha_da_conflito(self):
        self.salvar(nome='PC-A')
        a = self.disp('PC-A')
        self.assertEqual(self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', responsavel='Ana').status_code, 200)
        self.perfil('operador', 'outro-operador')
        r = self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', responsavel='Bia')
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()['conflito'])
        self.assertIn('teste-operador alterou', r.get_json()['erro'])
        self.assertEqual(self.disp('PC-A')['responsavel'], 'Ana')

    def test_toque_duplo_no_cadastro_novo(self):
        fin = self.sala('FINANCEIRO')['id']
        self.assertEqual(self.salvar(nome='PC-A', sala=fin, ip_planejado=IP(53)).status_code, 200)
        r = self.salvar(nome='PC-A', sala=fin, ip_planejado=IP(53))
        self.assertEqual(r.status_code, 400)  # o segundo toque não cria outro nem reserva outro IP
        self.assertEqual(sum(1 for d in self.sit()['dispositivos'] if d['nome'] == 'PC-A'), 1)

    def test_perfis_e_auditoria(self):
        self.perfil('leitura')
        self.assertEqual(self.c.get('/api/rede/inventario').status_code, 200)
        self.assertEqual(self.salvar(nome='PC-A').status_code, 403)
        self.perfil('operador')
        self.assertEqual(self.salvar(nome='PC-A', responsavel='Ana').status_code, 200)
        a = self.disp('PC-A')
        self.assertEqual(self.post('/api/rede/inventario/dispositivos/remover', {'id': a['id'], 'versao': a['versao']}).status_code, 403)
        self.assertEqual(self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'nome': 'TI'}).status_code, 403)
        self.assertEqual(self.post('/api/rede/faixas', {'acao': 'salvar', 'inicio': 1, 'fim': 2, 'nome': 'x', 'tipo': 'fixo'}).status_code, 403)
        conn = rede.conectar()
        linha = conn.execute("SELECT * FROM auditoria WHERE acao = 'api_rede_inventario_dispositivo' ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        self.assertIn('PC-A salvo', linha['detalhe'])
        self.perfil('admin')
        self.assertEqual(self.post('/api/rede/inventario/dispositivos/remover', {'id': a['id'], 'versao': a['versao']}).status_code, 200)
        self.assertIsNone(self.disp('PC-A'))

    def test_salas_admin(self):
        self.perfil('admin')
        r = self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'nome': 'TI', 'andar': '1º andar'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'nome': 'ti'}).status_code, 400)
        rh = self.sala('RH')
        self.salvar(nome='PC-A', sala=rh['id'])
        r = self.post('/api/rede/inventario/salas', {'acao': 'remover', 'id': rh['id'], 'versao': rh['versao']})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Mude-os de sala', r.get_json()['erro'])
        ti = self.sala('TI')
        r = self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'id': ti['id'], 'versao': ti['versao'], 'nome': 'TI', 'andar': 'Térreo'})
        self.assertEqual(r.status_code, 200)
        r = self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'id': ti['id'], 'versao': ti['versao'], 'nome': 'TI2'})
        self.assertEqual(r.status_code, 409)
        ti = self.sala('TI')
        self.assertEqual(self.post('/api/rede/inventario/salas', {'acao': 'remover', 'id': ti['id'], 'versao': ti['versao']}).status_code, 200)

    def test_faixa_para_pcs_so_admin_e_so_fixa(self):
        self.perfil('admin')
        f = next(x for x in self.c.get('/api/rede').get_json()['faixas'] if x['inicio'] == IP(23))
        base = {'acao': 'salvar', 'id': f['id'], 'inicio': 23, 'fim': 42, 'nome': f['nome'], 'tipo': 'fixo', 'para_pcs': True}
        self.assertEqual(self.post('/api/rede/faixas', base).status_code, 200)
        self.assertIn((IP(23), IP(42)), [(x['inicio'], x['fim']) for x in self.sit()['faixas_pcs']])
        self.assertEqual(self.post('/api/rede/faixas', {**base, 'tipo': 'dhcp'}).status_code, 400)
        # tela antiga (sem a chave para_pcs): editar a faixa não desmarca
        sem = {k: v for k, v in base.items() if k != 'para_pcs'}
        self.assertEqual(self.post('/api/rede/faixas', {**sem, 'nome': 'Outro nome'}).status_code, 200)
        self.assertIn((IP(23), IP(42)), [(x['inicio'], x['fim']) for x in self.sit()['faixas_pcs']])


class BlocoPorSala(Base):
    """Cada sala tem um bloco de IPs dentro da faixa de PCs; a sobra fica para TI e para sala cujo bloco encher."""

    BLOCOS = {'FINANCEIRO': (53, 58), 'DIRETORIA': (59, 64), 'COMERCIAL': (65, 70), 'COMPRAS': (71, 76),
              'OPERACIONAL': (77, 82), 'RH': (83, 88)}

    def admin_sala(self, nome, **campos):
        s = self.sala(nome)
        self.perfil('admin')
        corpo = {'acao': 'salvar', 'id': s['id'], 'versao': s['versao'], 'nome': s['nome'], 'andar': s['andar'] or '', **campos}
        r = self.post('/api/rede/inventario/salas', corpo)
        self.perfil('operador')
        return r

    def test_blocos_iniciais_e_sugestao_por_sala(self):
        d = self.sit()
        for s in d['salas']:
            ini, fim = self.BLOCOS[s['nome']]
            self.assertEqual((s['ip_inicio'], s['ip_fim']), (IP(ini), IP(fim)), s['nome'])
            livres = 5 if s['nome'] == 'DIRETORIA' else 6  # .63: notebook do TI cadastrado na aba Rede
            self.assertEqual((s['ip_sugerido'], s['bloco_tamanho'], s['bloco_livres']), (IP(ini), 6, livres), s['nome'])
            self.assertEqual(s['bloco_texto'], f'.{ini}–.{fim}')
        self.assertEqual(d['sobra'], {'texto': '.89–.92 e .98–.102', 'tamanho': 9, 'livres': 8})  # .92: notebook do TI
        self.assertEqual(d['ip_sugerido'], IP(89))  # PC sem sala: a sobra
        rh = self.sala('RH')['id']
        r = self.salvar(nome='PC-RH', sala=rh)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.disp('PC-RH')['ip_planejado'], IP(83))
        self.assertEqual(self.sala('RH')['ip_sugerido'], IP(84))
        self.assertEqual(self.sala('RH')['bloco_livres'], 5)
        self.assertEqual(self.sala('FINANCEIRO')['ip_sugerido'], IP(53))  # as outras salas não mudam

    def test_bloco_cheio_usa_a_sobra(self):
        rh = self.sala('RH')['id']
        for n in range(6):
            self.assertEqual(self.salvar(nome=f'PC-{n}', sala=rh).status_code, 200)
        self.assertEqual(self.sala('RH')['bloco_livres'], 0)
        self.assertEqual(self.sala('RH')['ip_sugerido'], IP(89))
        self.salvar(nome='PC-7', sala=rh)
        self.assertEqual(self.disp('PC-7')['ip_planejado'], IP(89))
        self.assertEqual(self.sit()['sobra']['livres'], 7)

    def test_ip_do_bloco_de_outra_sala_nao_vale(self):
        rh = self.sala('RH')['id']
        r = self.salvar(nome='PC-A', sala=rh, ip_planejado='53')
        self.assertEqual(r.status_code, 400)
        erro = r.get_json()['erro']
        self.assertIn('é do bloco da sala FINANCEIRO (.53–.58)', erro)
        self.assertIn('do bloco de RH (.83–.88) ou da sobra (.89–.92 e .98–.102)', erro)
        self.assertEqual(self.salvar(nome='PC-A', sala=rh, ip_planejado='100').status_code, 200)  # sobra: vale
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(100))
        # o 409 de IP tomado sugere do bloco da sala
        r = self.salvar(nome='PC-B', sala=rh, ip_planejado='100')
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()['ip_sugerido'], IP(83))

    def test_mudar_de_sala_troca_o_ip_e_editar_mantem(self):
        rh, fin = self.sala('RH')['id'], self.sala('FINANCEIRO')['id']
        self.salvar(nome='PC-A', sala=rh)
        a = self.disp('PC-A')
        self.assertEqual(a['ip_planejado'], IP(83))
        # admin muda os blocos e o .83 passa a ser da OPERACIONAL: o PC já planejado mantém o IP enquanto não muda de sala
        self.assertEqual(self.admin_sala('RH', ip_inicio='89', ip_fim='92').status_code, 200)
        self.assertEqual(self.admin_sala('OPERACIONAL', ip_inicio='77', ip_fim='84').status_code, 200)
        r = self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', sala=rh, ip_planejado=IP(83), responsavel='Ana')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(83))
        # mudou para o FINANCEIRO sem pedir IP: ganha um do bloco novo
        a = self.disp('PC-A')
        r = self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', sala=fin, ip_planejado=IP(83))
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(53))
        self.assertIn('203.0.113.53 reservado', r.get_json()['mensagem'])
        # IP da sobra vai junto ao mudar de sala (vale para qualquer sala)
        a = self.disp('PC-A')
        self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', sala=fin, ip_planejado='101')
        a = self.disp('PC-A')
        self.salvar(id=a['id'], versao=a['versao'], nome='PC-A', sala=self.sala('DIRETORIA')['id'], ip_planejado=IP(101))
        self.assertEqual(self.disp('PC-A')['ip_planejado'], IP(101))

    def test_admin_edita_o_bloco(self):
        self.assertEqual(self.admin_sala('RH', ip_inicio='89', ip_fim='93').status_code, 400)  # sai da faixa de PCs
        self.assertIn('Encosta no bloco da sala OPERACIONAL', self.admin_sala('RH', ip_inicio='82', ip_fim='92').get_json()['erro'])
        self.assertEqual(self.admin_sala('RH', ip_inicio='93').status_code, 400)  # só um dos dois
        self.assertEqual(self.admin_sala('RH', ip_inicio='92', ip_fim='89').status_code, 400)  # invertido
        self.assertEqual(self.admin_sala('RH', ip_inicio='83', ip_fim='92').status_code, 200)
        self.assertEqual(self.sala('RH')['bloco_texto'], '.83–.92')
        self.assertEqual(self.sit()['sobra']['texto'], '.98–.102')
        # tela antiga (sem as chaves): mantém o bloco; com as duas vazias: sala sem bloco, sugere da sobra
        self.assertEqual(self.admin_sala('RH', andar='Térreo').status_code, 200)
        self.assertEqual(self.sala('RH')['bloco_texto'], '.83–.92')
        self.assertEqual(self.admin_sala('RH', ip_inicio='', ip_fim='').status_code, 200)
        self.assertIsNone(self.sala('RH')['ip_inicio'])
        self.assertEqual(self.sala('RH')['ip_sugerido'], IP(83))  # .83-.92 voltaram para a sobra
        # sala nova com bloco
        self.perfil('admin')
        r = self.post('/api/rede/inventario/salas', {'acao': 'salvar', 'nome': 'TI', 'ip_inicio': '98', 'ip_fim': '102'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.sala('TI')['bloco_texto'], '.98–.102')

    def test_banco_antigo_ganha_as_colunas_e_os_blocos_uma_vez(self):
        conn = rede.conectar()
        with conn:  # rede_salas como era antes desta versão (sem ip_inicio/ip_fim)
            conn.execute('DROP TABLE IF EXISTS rede_salas_velha')
            conn.execute('CREATE TABLE rede_salas_velha (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL COLLATE NOCASE '
                         'UNIQUE, andar TEXT, ordem INTEGER, versao INTEGER NOT NULL DEFAULT 1, alterado_em TEXT, alterado_por TEXT)')
            conn.execute("INSERT INTO rede_salas_velha (nome, andar, ordem) VALUES ('RH', '1º andar', 0), ('TI', NULL, 1)")
            conn.execute('DELETE FROM rede_impressoras_uso')
            conn.execute('DELETE FROM rede_dispositivos')
            conn.execute('DROP TABLE rede_salas')
            conn.execute('ALTER TABLE rede_salas_velha RENAME TO rede_salas')
            conn.execute("DELETE FROM rede_meta WHERE chave = 'blocos_salas'")
        conn.close()
        inv._criados.clear()
        salas = {s['nome']: s for s in self.sit()['salas']}
        self.assertEqual((salas['RH']['ip_inicio'], salas['RH']['ip_fim']), (IP(83), IP(88)))
        self.assertIsNone(salas['TI']['ip_inicio'])  # sala fora da lista inicial: sem bloco
        # tirado pelo admin, não volta na próxima subida
        self.assertEqual(self.admin_sala('RH', ip_inicio='', ip_fim='').status_code, 200)
        inv._criados.clear()
        self.assertIsNone(self.sala('RH')['ip_inicio'])


class QuemImprime(Base):
    def test_migracao_mostra_quem_imprime(self):
        fin = self.disp('FINANCEIRO')
        self.salvar(nome='MARINA', sala=self.sala('FINANCEIRO')['id'], responsavel='Marina', impressoras=[fin['id']])
        d = self.c.get('/api/rede/migracoes').get_json()
        item = next(i for i in d['itens'] if i['nome'] == 'FINANCEIRO')
        self.assertEqual(item['impressora_inventario'], fin['id'])
        self.assertEqual([(p['nome'], p['responsavel'], p['sala']) for p in item['quem_imprime']], [('MARINA', 'Marina', 'FINANCEIRO')])
        op = next(i for i in d['itens'] if i['nome'] == 'OPERACIONAL')
        self.assertEqual(op['quem_imprime'], [])


if __name__ == '__main__':
    unittest.main()
