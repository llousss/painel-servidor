"""Resumo de como os serviços voltaram depois de cada boot (reinício diário das 05:00).

O painel também sobe no boot, então o resumo sai do que dá para ler depois: boot_time, o início do
processo de cada serviço ("desde") e a primeira coleta com a porta respondendo. O registro do boot
atual vai sendo gravado em boots.json, para um reinício do painel no meio da janela não perder o que
já foi visto.
"""
import json
import logging
import os
from datetime import datetime, timedelta

import config

log = logging.getLogger(__name__)
JANELA = timedelta(minutes=20)  # depois disso, quem não voltou "não voltou"
# Mínimo de observação antes de concluir (a primeira coleta pode pegar um serviço abrindo a porta).
TOLERANCIA = timedelta(seconds=60)
MAX_BOOTS = 30
HORA_PADRAO = '05:00'
_AVISADO = ['']


def caminho():
    return config.dados_dir() / 'boots.json'


def _iso(d):
    return d.isoformat(timespec='seconds')


def mesmo_boot(a, b):
    # boot_time do psutil oscila alguns segundos no Windows.
    return abs((a - b).total_seconds()) < 60


def carregar(arq=None):
    """Lista de boots (mais novo primeiro). Arquivo ausente ou corrompido vira lista vazia."""
    arq = arq or caminho()
    try:
        with open(arq, encoding='utf-8') as f:
            dados = json.load(f)
        if not isinstance(dados, list):
            raise ValueError('não é uma lista')
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        if str(e) != _AVISADO[0]:  # lido a cada minuto pela tela: avisar uma vez por erro
            _AVISADO[0] = str(e)
            log.warning('boots.json ilegível (%s): começando do zero', e)
        return []
    validos = []
    for b in dados:
        try:
            datetime.fromisoformat(b['boot'])
            if isinstance(b.get('servicos'), dict):
                validos.append(b)
        except (TypeError, KeyError, ValueError):
            pass
    return validos


def gravar(lista, arq=None):
    arq = arq or caminho()
    arq.parent.mkdir(parents=True, exist_ok=True)
    tmp = arq.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(lista[:MAX_BOOTS], f, ensure_ascii=False, indent=1)
    os.replace(tmp, arq)


def guardar(registro, arq=None):
    """Troca (ou insere) o registro do mesmo boot e mantém os últimos 30, mais novo primeiro."""
    boot = datetime.fromisoformat(registro['boot'])
    lista = [b for b in carregar(arq) if not mesmo_boot(datetime.fromisoformat(b['boot']), boot)]
    lista.append(registro)
    lista.sort(key=lambda b: b['boot'], reverse=True)
    gravar(lista, arq)


def no_horario(boot, hora=HORA_PADRAO):
    """Boot perto do reinício agendado (de 2 min antes a 30 min depois: a máquina é lenta)."""
    try:
        h, m = (int(x) for x in str(hora).split(':'))
        alvo = boot.replace(hour=h, minute=m, second=0, microsecond=0)
    except ValueError:
        return False
    return alvo - timedelta(minutes=2) <= boot < alvo + timedelta(minutes=30)


def pronto(st, painel=False):
    """Running e, se tem porta, respondendo.

    O próprio painel não se avalia pela porta: a primeira coleta roda antes do serve() abrir a 8099,
    e se a tela carregou ele está de pé.
    """
    if st.get('estado') != 'running' or not st.get('desde'):
        return False
    return bool(painel) or not st.get('porta') or st.get('porta_ok') is True


def _marcar_pronto(e, boot, quando):
    limite = boot + JANELA
    e['voltou'], e['segundos'] = _iso(quando), round((quando - boot).total_seconds())
    # Depois da janela (painel fora nesse meio tempo, ou registro reconstruído): não dá para saber
    # quando voltou de fato; na tela, "subiu às HH:MM".
    e['estado'] = 'incerto' if quando > limite else 'ok'


def novo(boot, agora, hora=HORA_PADRAO):
    return {'boot': _iso(boot), 'no_horario': no_horario(boot, hora), 'primeira_coleta': _iso(agora),
            # Painel subiu depois da janela: só dá para usar o início dos processos (sem o "visto fora").
            'reconstruido': agora >= boot + JANELA, 'concluido': None, 'servicos': {}}


def atualizar(r, servicos, estados, agora):
    """Aplica uma coleta ao registro do boot. Devolve True se algo mudou (para gravar).

    servicos: lista do servicos.json; estados: {id: status do monitor}.
    Estado de cada serviço: 'esperando' (ainda na janela), 'ok' (voltou), 'nao' (não voltou até o
    fim da janela) ou 'incerto' (registro reconstruído e o processo atual é de depois da janela:
    pode ter voltado e reiniciado mais tarde).
    """
    if r.get('concluido'):
        return False
    boot = datetime.fromisoformat(r['boot'])
    reconstruido = bool(r.get('reconstruido'))
    mudou = False
    for s in servicos:
        sid, st = s['id'], estados.get(s['id']) or {}
        if st.get('estado') in (None, 'nao_instalado'):
            if sid in r['servicos']:
                del r['servicos'][sid]
                mudou = True
            continue
        e = r['servicos'].get(sid)
        if e is None:
            e = r['servicos'][sid] = {'nome': s['nome'], 'estado': 'esperando', 'voltou': None,
                                      'segundos': None, 'visto_fora': False}
            mudou = True
        if e['estado'] != 'esperando':
            continue
        if pronto(st, s.get('painel')):
            desde = datetime.fromisoformat(st['desde'])
            # Visto fora do ar numa coleta anterior: voltou agora. Já de pé na primeira vez: vale o
            # início do processo (não dá para saber quando a porta abriu). No registro reconstruído o
            # "visto fora" não diz nada (a janela já tinha passado): vale sempre o início do processo.
            quando = agora if e['visto_fora'] and not reconstruido else max(desde, boot)
            _marcar_pronto(e, boot, quando)
            mudou = True
        elif not e['visto_fora']:
            e['visto_fora'] = True
            mudou = True
    esperando = [e for e in r['servicos'].values() if e['estado'] == 'esperando']
    # Nunca conclui antes de TOLERANCIA de observação: com o painel subindo no fim da janela (ou depois
    # dela, no reconstruído), um serviço que só estava abrindo a porta viraria "não voltou" para sempre.
    fim = max(boot + JANELA, datetime.fromisoformat(r.get('primeira_coleta') or r['boot']) + TOLERANCIA)
    if agora >= fim or (r['servicos'] and not esperando):
        for e in esperando:
            e['estado'] = 'nao'
        r['concluido'] = _iso(agora)
        mudou = True
    return mudou


def reclassificar(r, servicos, estados):
    """Corrige registro gravado por versão antiga, que marcava o próprio painel como "não voltou" (a
    primeira coleta rodava com a porta dele ainda fechada). Chamado ao carregar o registro do boot
    atual; devolve True se mudou (para gravar)."""
    boot = datetime.fromisoformat(r['boot'])
    mudou = False
    for s in servicos:
        e, st = r['servicos'].get(s['id']), estados.get(s['id']) or {}
        if s.get('painel') and e and e['estado'] == 'nao' and pronto(st, painel=True):
            _marcar_pronto(e, boot, max(datetime.fromisoformat(st['desde']), boot))
            mudou = True
    return mudou


def resumir(r):
    """O que a tela mostra: contagem, maior tempo e quem não voltou."""
    if not r:
        return None
    ss = r['servicos']
    ok = [e for e in ss.values() if e['estado'] == 'ok']
    return {'boot': r['boot'], 'no_horario': r['no_horario'], 'concluido': r['concluido'],
            'reconstruido': r.get('reconstruido', False), 'primeira_coleta': r.get('primeira_coleta'),
            'total': len(ss), 'voltaram': len(ok),
            'maior_segundos': max((e['segundos'] for e in ok), default=None),
            'nao_voltaram': [sid for sid, e in ss.items() if e['estado'] == 'nao'],
            'incertos': [sid for sid, e in ss.items() if e['estado'] == 'incerto'],
            'esperando': [sid for sid, e in ss.items() if e['estado'] == 'esperando'],
            'servicos': {sid: {k: e[k] for k in ('nome', 'estado', 'voltou', 'segundos')} for sid, e in ss.items()}}
