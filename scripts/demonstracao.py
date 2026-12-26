"""Demonstração do painel com dados fictícios, sem tocar em nada da máquina.

    .venv\\Scripts\\python scripts\\demonstracao.py [porta]        (padrão 8199, só em 127.0.0.1)

Entre com o usuário "carla" e a senha "demonstracao". Os dados ficam numa pasta temporária, apagada ao sair (Ctrl+C).
Não lê .env nem config-comum.env, não consulta serviços do Windows, rede, GitHub, banco, WhatsApp nem e-mail, e não liga o
monitor, a agenda nem a fila: os estados são inventados aqui. Toda ação que mudaria algo responde 403.
"""
import json
import logging
import math
import os
import random
import secrets
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / 'painel'))
PASTA = tempfile.TemporaryDirectory(prefix='painel-servidor-demo-', ignore_cleanup_errors=True)
for chave in [k for k in os.environ if k.startswith(('DB_', 'SMTP_', 'GITHUB_', 'WPP_', 'BACKUP_', 'PAINEL_', 'GOOGLE_', 'GEMINI_', 'CONFIG_COMUM'))]:
    del os.environ[chave]
os.environ.update(PAINEL_RAIZ=PASTA.name, SECRET_KEY=secrets.token_hex(32))

import configuracao  # noqa: E402

configuracao.carregar = lambda *_: []  # nenhum .env desta máquina entra na demonstração

import app as painel  # noqa: E402
import backup  # noqa: E402
import ci  # noqa: E402
import comandos  # noqa: E402
import config  # noqa: E402
import contas  # noqa: E402
import historico  # noqa: E402
import rede  # noqa: E402
import rede_impressoras  # noqa: E402
import rede_inventario  # noqa: E402
import whatsapp_gateway  # noqa: E402

LOGIN, SENHA = 'carla', 'demonstracao'
DESTINO = '\\\\servidor-de-arquivos\\backup'
sorte = random.Random(7)  # os mesmos números a cada execução
AGORA = datetime.now()


def iso(**atras):
    return (AGORA - timedelta(**atras)).isoformat(timespec='seconds')


# ---------- sistemas ----------
BOOT = AGORA.replace(hour=5, minute=0, second=12, microsecond=0)
if BOOT > AGORA:
    BOOT -= timedelta(days=1)
SHA = {'cadastro-nf': 'a1b2c3d', 'rota': 'b2c3d4e', 'aviso-chegada': 'c3d4e5f', 'wpp-gateway': 'd4e5f6a', 'painel-servidor': 'e5f6a7b'}
CARGA = {'cadastro-nf': (1.4, 182), 'rota-backend': (2.1, 146), 'rota-frontend': (0.4, 88), 'aviso-chegada': (0.7, 121),
         'wpp-gateway': (0.9, 97), 'painel': (1.8, 134)}


def _status(s):
    cpu, ram = CARGA[s['id']]
    st = {'estado': 'running', 'modo': 'producao', 'porta': s['porta'], 'porta_ok': True, 'cpu': cpu, 'ram_mb': ram,
          'desde': (BOOT + timedelta(seconds=40)).isoformat(timespec='seconds'), 'pid': 4000 + s['porta'] % 100,
          'http': {'status': 200, 'ok': True, 'erro': None, 'ms': 18, 'quando': datetime.now().isoformat(timespec='seconds'),
                   'caminho': s['health']['caminho']},
          'erros_novos': None, 'reinicios_24h': 0, 'ultimo_reinicio': None}
    if s['id'] == 'aviso-chegada':
        st.update(erros_novos={'n': 3, 'desde': iso(minutes=12), 'arquivo': 'empresa-aviso-chegada.err.log', 'ultima': 'ERROR: tempo esgotado ao consultar o banco'})
    if s['id'] == 'rota-frontend':
        st.update(estado='stopped', porta_ok=None, http=None, cpu=None, ram_mb=None, pid=None, desde=None)
    return st


def _versao(repo):
    curto = SHA[repo]
    v = {'existe': True, 'erro': None, 'branch': 'main', 'sha': curto + '0' * 33, 'curto': curto, 'assunto': 'Melhora as mensagens de erro',
         'data': iso(days=2), 'alterado': False, 'remoto': 'origin/main', 'atras': 0, 'frente': 0, 'remoto_sha': curto + '0' * 33,
         'remoto_curto': curto, 'novos': [], 'ultima_busca': time.time() - 240, 'erro_busca': None}
    if repo == 'rota':
        v.update(atras=2, remoto_sha='f6a7b8c' + '0' * 33, remoto_curto='f6a7b8c', novos=[
            {'curto': 'f6a7b8c', 'assunto': 'Mostra o tempo de cada parada', 'autor': 'Carla', 'data': iso(hours=3)},
            {'curto': 'a7b8c9d', 'assunto': 'Corrige o filtro por data', 'autor': 'Bruno', 'data': iso(hours=20)}])
    return v


def instantaneo():
    servicos = config.servicos()
    voltou = {s['id']: {'nome': s['nome'], 'estado': 'ok', 'voltou': (BOOT + timedelta(seconds=38 + 6 * i)).isoformat(timespec='seconds'),
                        'segundos': 38 + 6 * i} for i, s in enumerate(servicos)}
    onda = math.sin(time.time() / 40)
    return {'servicos': {s['id']: _status(s) for s in servicos}, 'atualizado': datetime.now().isoformat(timespec='seconds'),
            'maquina': {'nome': 'SERVIDOR', 'cpu': round(14 + 4 * onda, 1), 'ram': round(46 + onda, 1), 'ram_total_gb': 32.0,
                        'disco_livre_gb': 212.4, 'disco_total_gb': 476.3, 'boot': BOOT.isoformat(timespec='seconds')},
            'versoes': {r: _versao(r) for r in config.repos()},
            'externos': {'servidor-externo': {'estado': 'running', 'pid': 2210, 'cpu': 0.3, 'ram_mb': 64, 'desde': BOOT.isoformat(timespec='seconds'),
                                              'portas': []}},
            'boot_resumo': {'boot': BOOT.isoformat(timespec='seconds'), 'no_horario': True, 'concluido': True, 'reconstruido': False,
                            'primeira_coleta': None, 'total': len(voltou), 'voltaram': len(voltou),
                            'maior_segundos': max(v['segundos'] for v in voltou.values()), 'nao_voltaram': [], 'incertos': [],
                            'esperando': [], 'servicos': voltou},
            'remotos': {}, 'busca': {'rodando': False, 'feitos': 5, 'total': 5, 'inicio': iso(minutes=4), 'fim': iso(minutes=4)}}


def semear_historico():
    conn = historico.conectar()
    fim = int(time.time() // 60)
    pontos, estados = [], []
    for m in range(fim - 24 * 60, fim, 2):
        dia = 1 + math.sin(m / 230)
        pontos.append((historico.MAQUINA, m, 9 + 7 * dia + sorte.random() * 4, 42 + 3 * dia + sorte.random()))
        for sid, (cpu, ram) in CARGA.items():
            pontos.append((sid, m, cpu * (0.6 + dia / 2) + sorte.random() / 2, ram + 9 * dia))
            if sid != 'painel':
                estados.append((sid, m, 1.0, 0))
    historico.gravar(conn, pontos)
    historico.gravar(conn, estados, 'estados')
    conn.close()


def semear_tarefas():
    linhas = [('iniciar', 'Reiniciar Gateway de WhatsApp', 'servico:wpp-gateway', 'ok', 'Reiniciado e respondendo na porta 8016.', 200, 1),
              ('atualizar', 'Atualizar cadastro-nf', 'repo:cadastro-nf', 'ok', 'cadastro-nf em a1b2c3d; reinstalados: Cadastro de NF.', 95, 3),
              ('backup', 'Backup de todos os sistemas', 'backup', 'ok', '84.2 MB, 312 arquivos (só local)', 600, 2),
              ('atualizar', 'Atualizar aviso-chegada', 'repo:aviso-chegada', 'erro', 'A versão nova não respondeu; a anterior voltou sozinha.', 1500, 6)]
    for tipo, titulo, alvo, status, resultado, minutos, dura in reversed(linhas):
        inicio = AGORA - timedelta(minutes=minutos)
        t = {'id': f'{inicio:%Y%m%d-%H%M%S}-{sorte.randrange(16 ** 4):04x}', 'tipo': tipo, 'titulo': titulo, 'alvos': [alvo], 'status': status,
             'criada': inicio.isoformat(timespec='seconds'), 'inicio': inicio.isoformat(timespec='seconds'),
             'fim': (inicio + timedelta(minutes=dura)).isoformat(timespec='seconds'), 'resultado': resultado,
             'meta': {'por': 'carla', **({'voltou_automatico': True} if status == 'erro' else {})}, 'fila': 'geral'}
        painel.fila._tarefas[t['id']] = t
        painel.fila.arquivo_log(t['id']).write_text(f'Tarefa da demonstração\n{resultado}\n', encoding='utf-8')
    config.gravar_json(backup.arquivo_historico(), [
        {'arquivo': f'backup-{AGORA - timedelta(days=d):%Y%m%d}-020004.zip', 'criado': (AGORA - timedelta(days=d)).replace(hour=2, minute=0).isoformat(timespec='seconds'),
         'automatico': True, 'destino': DESTINO, 'copiado': True, 'ok': True, 'tamanho': 88_290_000 - d * 310_000,
         'arquivos': 312 - d, 'avisos': [], 'teste': {'ok': True, 'quando': (AGORA - timedelta(days=d)).replace(hour=2, minute=3).isoformat(timespec='seconds'),
                                                    'onde': 'destino', 'erros': []}} for d in range(0 if AGORA.hour >= 3 else 1, 5)])


# ---------- rede ----------
def ip(octeto):
    return int(rede.sub_rede().network_address) + octeto


PCS = [('FIN-01', 'FINANCEIRO', 'Marina', 53), ('FIN-02', 'FINANCEIRO', 'Paulo', 54), ('COM-01', 'COMERCIAL', 'Renata', 65), ('COM-02', 'COMERCIAL', 'Diego', 66),
       ('CPR-01', 'COMPRAS', 'Lívia', 71), ('OPE-01', 'OPERACIONAL', 'Otávio', 77), ('OPE-02', 'OPERACIONAL', 'Sônia', 78), ('OPE-03', 'OPERACIONAL', '', 79),
       ('RH-01', 'RH', 'Teresa', 83)]


def semear_rede():
    mac = lambda n: f'00:00:5e:00:53:{n:02x}'  # noqa: E731 (faixa de MAC reservada para documentação)
    situacao = rede_inventario.situacao()
    salas = {s['nome']: s['id'] for s in situacao['salas']}
    imp = {d['nome']: d['id'] for d in situacao['dispositivos'] if d['tipo'] == 'impressora'}
    for i, (nome, sala, quem, octeto) in enumerate(PCS, 1):
        rede_inventario.salvar_dispositivo({'tipo': 'pc', 'nome': nome, 'sala': salas[sala], 'responsavel': quem, 'conexao': 'cabo', 'mac': mac(i),
                                            'ip_atual': str(octeto), 'ip_planejado': str(octeto),
                                            'impressoras': [imp.get(sala) or imp['FINANCEIRO']]}, LOGIN)
    vistos = [{'ip': ip(o), 'mac': mac(i), 'nome': nome, 'ttls': [128]} for i, (nome, _, _, o) in enumerate(PCS, 1) if nome != 'OPE-03']
    vistos += [{'ip': ip(1), 'mac': '00:53:01:aa:0d:04', 'ttls': [255]}, {'ip': ip(2), 'mac': '00:53:02:aa:0e:05', 'ttls': [64]},
               {'ip': ip(93), 'mac': mac(90), 'nome': 'SERVIDOR', 'ttls': [128], 'servidor': True},
               {'ip': ip(134), 'mac': '30:8d:99:aa:0a:01', 'nome': 'FINANCEIRO', 'tipo': 'Impressora', 'ttls': [64]},
               {'ip': ip(140), 'mac': '30:8d:99:aa:0c:03', 'nome': 'OPERACIONAL', 'tipo': 'Impressora', 'ttls': [64]},
               {'ip': ip(239), 'mac': '30:8d:99:aa:0b:02', 'nome': 'RH', 'tipo': 'Impressora', 'ttls': [64]},
               {'ip': ip(30), 'mac': mac(70), 'nome': 'CAMERA-PATIO', 'ttls': [64]}]
    vistos += [{'ip': ip(o), 'mac': mac(100 + k), 'nome': None, 'ttls': [64]} for k, o in enumerate((112, 118, 121, 147, 160, 171, 188, 203))]
    for e in vistos:
        e.update(responde_ping=True, ttls_distintos=e['ttls'], saltos=0, fabricante=rede.fabricante(e['mac']), tipo=e.get('tipo'))
    rede.registrar_varredura({'aparelhos': vistos, 'proxies': []}, 'automática', 41)
    semear_impressoras()


def semear_impressoras():
    lidas = {'FINANCEIRO': (62, 48210, 5400, 'SERIE001', None), 'OPERACIONAL': (12, 91370, 900, 'SERIE002', None), 'RH': (81, 15040, 7100, 'SERIE003', 'Sem papel')}
    ids = {i['nome']: i for i in rede_impressoras.situacao()['impressoras']}
    with rede._lock, rede_inventario._banco() as conn:
        for nome, (toner, paginas, restantes, serie, problema) in lidas.items():
            i = ids[nome]
            dados = {'situacao': problema or 'Pronta', 'problema': problema, 'toner': toner, 'restantes': restantes, 'paginas': paginas, 'serie': serie,
                     'modelo': 'HP LaserJet Pro MFP', 'atolamentos': 4,
                     'toners': [{'cor': 'K', 'pct': toner, 'cartucho': '100X', 'original': True, 'instalado': iso(days=40)[:10]}]}
            conn.execute('INSERT OR REPLACE INTO rede_impressoras_leitura (dispositivo, ip, alcance, desde, lido_em, tentado_em, problema, problema_desde, '
                         'via_ponte, dados) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)',
                         (i['id'], i['ip'], 'ok', iso(hours=9), iso(minutes=2), iso(minutes=2), problema, iso(minutes=25) if problema else None,
                          json.dumps(dados, ensure_ascii=False)))
            fim = paginas
            for d in range(30):
                dia = AGORA - timedelta(days=d)
                n = 0 if dia.weekday() > 4 else sorte.randrange(60, 220)
                conn.execute('INSERT OR REPLACE INTO rede_impressoras_dia VALUES (?, ?, ?, ?, ?, ?)', (i['id'], serie, f'{dia:%Y-%m-%d}', fim - n, fim, toner))
                fim -= n


# ---------- quem está usando ----------
def semear_sessoes():
    agora = time.time()
    s = painel.sessoes
    s._resolver = lambda _ip: None
    s._nomes = {rede.ip_txt(ip(o)): (nome, time.monotonic() + 1e6) for nome, _, _, o in PCS}
    chrome = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/140.0 Safari/537.36'
    s._apps = {'aviso-chegada': {'erro': None, 'sessoes': [
        {'login': q.lower(), 'nome': q, 'ip': rede.ip_txt(ip(o)), 'navegador': chrome, 'pagina': '/veiculos', 'inicio': agora - 60 * m, 'ultimo': agora - 20}
        for q, o, m in (('Otávio', 77, 95), ('Sônia', 78, 40))]}}
    s._conexoes = {(sid, rede.ip_txt(ip(o))): {'inicio': agora - 60 * m, 'ultimo': agora, 'n': 1}
                   for sid, o, m in (('cadastro-nf', 53, 130), ('cadastro-nf', 54, 25), ('rota-backend', 65, 70), ('aviso-chegada', 77, 95), ('aviso-chegada', 78, 40))}
    s._retrato = s._montar(agora, [x for x in config.servicos() if x.get('sessoes') is not False])


# ---------- WhatsApp ----------
def _evento(i, minutos, categoria, tipo, texto, **extra):
    return {'id': i, 'quando': iso(minutes=minutos), 'categoria': categoria, 'tipo': tipo, 'origem': 'contato' if categoria == 'mensagem' else 'servico',
            'wamid': f'wamid.demo{i}', 'telefone_final': '0000', 'texto': texto, 'payload': None, 'handler': 'pergunta_raio', 'resultado': 'REGISTRADA',
            'erro': None, 'estado': 'ok', 'tentativas': 1, 'nome_perfil': None, **extra}


def eventos_whatsapp(**filtros):
    lista = [_evento(9, 6, 'mensagem', 'TEXTO', 'Já descarreguei', nome_perfil='José (exemplo)'),
             _evento(8, 14, 'envio', 'template', 'pergunta 41 (2h) · CLIENTE A · descarga', resultado='ENVIADA', nome_contato='JOSE EXEMPLO', origem='servico'),
             _evento(7, 52, 'envio', 'template', 'Programação 123', handler='prog_veic', resultado='FALHA', erro='131026 Message undeliverable',
                     nome_contato='ANTONIO EXEMPLO', telefone_final='0001'),
             _evento(6, 75, 'mensagem', 'TEXTO', 'Sim', nome_perfil='Antônio (exemplo)', telefone_final='0001')]
    lista = [e for e in lista if all(not filtros.get(k) or e.get(k) == filtros[k] for k in ('categoria', 'tipo', 'handler', 'telefone_final'))]
    return {'eventos': [] if filtros.get('antes_id') else lista, 'valores': {'handlers': ['pergunta_raio', 'prog_veic']}, 'limite': 500}


def perguntas_whatsapp(horas=24):
    def p(i, placa, cliente, nome, final, hora, minutos, **extra):
        return {'ID': i, 'CODVEI': placa, 'TIPO_OPERACAO': 'DESCARGA', 'RAZSOC_CLIENTE': cliente, 'NOME_MOTORISTA': nome, 'TELEFONE_FINAL': final, 'STATUS': 'E',
                'RESPOSTA': None, 'TEXTO_RESPOSTA': None, 'PODE_RESPONDER_PAINEL': True, 'ALERTA_3H': 'P', 'ALERTA_SAIDA': 'P', 'GRUPOS': 1, 'HORA': hora,
                'ID_VISITA': i, 'ENVIADO_EM': iso(minutes=minutos), 'CRIADO_EM': iso(minutes=minutos), 'ENTRADA': iso(minutes=minutos + 60 * hora),
                'PRAZO_RESPOSTA': (AGORA + timedelta(minutes=60 - minutos)).isoformat(timespec='seconds'), 'ALERTA_HORA': 'W', **extra}
    return {'horas': horas, 'perguntas': [
        p(41, 'ABC1D23', 'CLIENTE A', 'JOSE EXEMPLO', '0000', 2, 14),
        p(40, 'DEF4G56', 'CLIENTE B', 'ANTONIO EXEMPLO', '0001', 1, 96, STATUS='R', RESPOSTA='SIM', TEXTO_RESPOSTA='Sim', PODE_RESPONDER_PAINEL=False,
          RESPONDIDO_EM=iso(minutes=75), ALERTA_HORA='R')]}


def ligar_whatsapp():
    conversas = [{'id': 3, 'telefone_final': '0000', 'nome_perfil': 'José (exemplo)', 'nome_contato': 'JOSE EXEMPLO', 'ultima': iso(minutes=6), 'quando': iso(minutes=6),
                  'texto': 'Já descarreguei', 'janela_aberta': True, 'nao_lidas': 1}]
    whatsapp_gateway.configurado = lambda: True
    whatsapp_gateway.saude = lambda: {'ok': True, 'modo_validacao': False, 'dry_run': True, 'ultimo_evento': iso(minutes=6),
                                     'eventos_24h': {'mensagens': 2, 'envios': 2, 'falhas_entrega': 1}}
    whatsapp_gateway.eventos = eventos_whatsapp
    whatsapp_gateway.perguntas = perguntas_whatsapp
    whatsapp_gateway.templates = lambda forcar=False: {'templates': []}
    whatsapp_gateway.conversas = lambda limite=100: {'conversas': conversas}
    whatsapp_gateway.conversa = lambda cid, limite=300: {**conversas[0], 'eventos': eventos_whatsapp(telefone_final='0000')['eventos'][::-1], 'agora': iso()}


# ---------- só leitura ----------
LIBERADOS = {'login', 'logout', 'static', 'api_meu_menu'}


def so_leitura():
    """Demonstração: nada que mude a máquina. Só passam entrar, sair, a ordem do menu e os geradores (senha, token, hash)."""
    r = painel.request
    if r.method in ('GET', 'HEAD') or r.endpoint in LIBERADOS:
        return None
    if r.endpoint == 'api_comando' and 'gerar' in (comandos.obter((r.view_args or {}).get('cid')) or {}):
        return None
    return painel.jsonify(erro='Demonstração: esta ação está desligada.'), 403


def preparar():
    painel.app.before_request_funcs.setdefault(None, []).insert(0, so_leitura)
    painel.mon.instantaneo = instantaneo
    comandos.secao = lambda: {'terminal': False}
    configurado = backup.PADROES
    config.secao = lambda nome, padroes, _original=config.secao: {
        **_original(nome, padroes), **({'destino': DESTINO} if padroes is configurado else {})}
    os.environ['GITHUB_TOKEN'] = 'demonstracao'  # só para a tela não avisar que falta: nada aqui chama o GitHub
    ci.em_cache = lambda repo, sha: {'estado': 'sucesso', 'nome': 'Testes', 'url': None, 'quando': iso(hours=2)} if sha else None
    contas.criar(LOGIN, 'Carla', 'admin', SENHA)
    contas.criar('bruno', 'Bruno', 'operador', secrets.token_urlsafe(16))
    contas.registrar('carla', '203.0.113.53', 'login', status=200)
    contas.registrar('bruno', '203.0.113.77', 'login', status=200)
    semear_historico()
    semear_tarefas()
    semear_rede()
    semear_sessoes()
    ligar_whatsapp()


def main():
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s %(name)s: %(message)s')
    porta = int(sys.argv[1]) if len(sys.argv) > 1 else 8199
    preparar()
    from waitress import serve
    print(f'Demonstração em http://127.0.0.1:{porta}  (usuário {LOGIN}, senha {SENHA}). Ctrl+C encerra.', flush=True)
    try:
        serve(painel.app, host='127.0.0.1', port=porta, threads=8, ident=None)
    finally:
        PASTA.cleanup()


if __name__ == '__main__':
    main()
