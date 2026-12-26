"""Monitor de impressoras (card "Impressoras" da aba Rede): toner, situação, páginas e quem é afetado.

A cada `ler_a_cada_min` o servidor lê as páginas XML (LEDM) do servidor web de cada impressora do inventário
(rede_dispositivos, tipo impressora, com IP). Só leitura e sem login; nada é alterado na impressora. Impressora sem
essas páginas (outra marca) mostra só se responde na porta 9100.

"Não respondeu" não é o mesmo que "desligada": com o servidor atrás da ponte de rede, o caminho cai e leva junto todas as
impressoras de trás dela. Por isso `alcance`:
- ok: respondeu;
- offline: não respondeu e o caminho está de pé (a impressora não passa pela ponte de rede, ou outro aparelho de trás dela
  respondeu na mesma ronda);
- sem_caminho: não respondeu e nada mais de trás da ponte de rede respondeu. Não acusa a impressora.

Tabelas (painel.db): rede_impressoras_leitura (última leitura) e rede_impressoras_dia (contador de páginas por dia; a
diferença entre dias é o consumo). O contador é por número de série: trocar a impressora do lugar não vira consumo.

servicos.json (opcional): "impressoras": {"ler_a_cada_min": 5, "toner_alerta_pct": 15, "toner_erro_pct": 5,
"toner_alerta_dias": 7, "offline_min": 15, "problema_min": 10, "hora_inicio": 7, "hora_fim": 19, "dias": [1,2,3,4,5]}
(horas e dias, 1 = segunda: o tempo parada só conta no expediente, para impressora desligada à noite não alertar).
"""
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import alertas
import config
import rede
import rede_inventario

log = logging.getLogger(__name__)

PADROES = {'ler_a_cada_min': 5, 'toner_alerta_pct': 15, 'toner_erro_pct': 5, 'toner_alerta_dias': 7, 'offline_min': 15,
           'problema_min': 10, 'hora_inicio': 7, 'hora_fim': 19, 'dias': [1, 2, 3, 4, 5]}
CAMINHO_MIN = 30    # minutos de expediente sem caminho até virar aviso
DIAS_CONTADOR = 400
DIAS_GRAFICO = 30
DIAS_MEDIA_MIN = 3  # menos que isso de histórico não dá previsão de toner
ESPERAS = (8, 15)   # s antes de cada nova tentativa com quem não respondeu (o caminho pela ponte de rede cai e volta)
MAX_TESTEMUNHAS = 6
DIAS_IP_ATUAL = 4   # cobre o fim de semana
# Situações da HP em que ela trabalha normalmente; qualquer outra é mostrada como problema, com o texto dela.
NORMAIS = {'ready': 'Pronta', 'inPowerSave': 'Em repouso', 'processing': 'Imprimindo', 'printing': 'Imprimindo',
           'copying': 'Copiando', 'scanning': 'Digitalizando', 'scannerProcessing': 'Digitalizando', 'faxing': 'Enviando fax',
           'initializing': 'Iniciando', 'warmingUp': 'Aquecendo', 'coolingDown': 'Resfriando', 'calibrating': 'Calibrando',
           'cancelJob': 'Cancelando trabalho', 'shuttingDown': 'Desligando'}
RE_SUPRIMENTO = re.compile(r'genuine|cartridge|toner|supply|consumable|marker', re.IGNORECASE)
PROBLEMAS = ((re.compile(r'jam', re.IGNORECASE), 'Papel atolado'),
             (re.compile(r'tray.*empty|empty.*tray|outofpaper|loadpaper|loadtray', re.IGNORECASE), 'Sem papel'),
             (re.compile(r'door|cover', re.IGNORECASE), 'Tampa aberta'))

_ronda = threading.Lock()   # uma ronda por vez
_criados = set()


def cfg():
    return config.secao('impressoras', PADROES)


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def _garantir(conn):
    arq = str(rede.contas.caminho())
    if arq in _criados:
        return
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS rede_impressoras_leitura (
            dispositivo INTEGER PRIMARY KEY, ip INTEGER, alcance TEXT NOT NULL, desde TEXT NOT NULL, lido_em TEXT,
            tentado_em TEXT, problema TEXT, problema_desde TEXT, via_ponte INTEGER NOT NULL DEFAULT 0, dados TEXT);
        CREATE TABLE IF NOT EXISTS rede_impressoras_dia (
            dispositivo INTEGER NOT NULL, serie TEXT NOT NULL, dia TEXT NOT NULL, inicio INTEGER NOT NULL,
            fim INTEGER NOT NULL, toner INTEGER, PRIMARY KEY (dispositivo, serie, dia));
    ''')
    _criados.add(arq)


# ---------- leitura da impressora ----------
def _num(texto):
    try:
        return int(texto)
    except (TypeError, ValueError):
        return None


def _blocos(texto, tag):
    return re.findall(rf'<\w+:{tag}>(.*?)</\w+:{tag}>', texto or '', re.S)


def _texto_local(bloco):
    m = re.search(r'<\w+:LocString[^>]*>([^<]*)<', bloco or '')
    return m.group(1).strip() if m else None


def _problema(estado):
    """Texto do problema, ou None. Aviso de suprimento fica de fora: o nível do toner já cuida disso."""
    situacao = (_blocos(estado, 'Status') or [''])[0]
    categoria = rede._xml(situacao, 'StatusCategory')
    if categoria and categoria not in NORMAIS and not RE_SUPRIMENTO.search(categoria):
        return next((t for r, t in PROBLEMAS if r.search(categoria)), None) or _texto_local(situacao) or categoria
    for a in _blocos(estado, 'Alert'):
        ident = rede._xml(a, 'ProductStatusAlertID') or ''
        if (rede._xml(a, 'Severity') or 'Info').lower() == 'info' or RE_SUPRIMENTO.search(ident):
            continue
        return next((t for r, t in PROBLEMAS if r.search(ident)), None) or _texto_local(a) or ident
    return None


def interpretar(estado, consumo='', uso='', produto=''):
    """Páginas LEDM -> o que o painel guarda. Página que faltou deixa os campos dela em None."""
    categoria = rede._xml((_blocos(estado, 'Status') or [''])[0], 'StatusCategory')
    toners = []
    for b in _blocos(consumo, 'ConsumableInfo'):
        b = re.sub(r'<(\w+):PreviousCartridgeData>.*?</\1:PreviousCartridgeData>', '', b, flags=re.S)
        pct = _num(rede._xml(b, 'ConsumablePercentageLevelRemaining'))
        if (rede._xml(b, 'ConsumableTypeEnum') or '').lower().startswith('toner') and pct is not None:
            instalado, marca = (_blocos(b, 'Installation') or [''])[0], rede._xml(b, 'Brand')
            toners.append({'cor': rede._xml(b, 'ConsumableLabelCode') or '', 'pct': max(0, min(100, pct)),
                           'cartucho': rede._xml(b, 'ConsumableSelectibilityNumber') or rede._xml(b, 'ProductNumber'),
                           'original': marca.upper() == 'HP' if marca else None,
                           'instalado': rede._xml(instalado, 'Date')})
    motor = (_blocos(uso, 'PrinterSubunit') or [''])[0]
    restantes = [n for n in (_num(rede._xml(b, 'EstimatedPagesRemaining')) for b in _blocos(uso, 'Consumable')) if n is not None]
    return {'situacao': NORMAIS.get(categoria) or _problema(estado) or 'Ligada', 'problema': _problema(estado),
            'toners': toners or None, 'toner': min(t['pct'] for t in toners) if toners else None,
            'restantes': min(restantes) if restantes else None,
            'paginas': _num(rede._xml(motor, 'TotalImpressions')), 'atolamentos': _num(rede._xml(motor, 'JamEvents')),
            'modelo': rede._xml(produto, 'MakeAndModel'), 'serie': rede._xml(produto, 'SerialNumber')}


def ler(ip):
    """Lê uma impressora. None = não respondeu nem na web nem na porta de impressão."""
    for base in (f'http://{ip}', f'https://{ip}'):
        try:
            estado = rede._get(base + '/DevMgmt/ProductStatusDyn.xml', timeout=5)
        except Exception:  # noqa: BLE001 (fora do ar, outra marca, só HTTPS)
            continue
        if 'ProductStatusDyn' not in estado:
            continue
        paginas = []
        for nome in ('ConsumableConfigDyn', 'ProductUsageDyn', 'ProductConfigDyn'):
            try:
                paginas.append(rede._get(f'{base}/DevMgmt/{nome}.xml', timeout=5))
            except Exception:  # noqa: BLE001 (fica o valor da leitura anterior)
                paginas.append('')
        return interpretar(estado, *paginas)
    if rede.porta_aberta(ip, 9100, 2):
        return {'situacao': 'Ligada', 'problema': None, 'parcial': True}
    return None


# ---------- ronda ----------
def _proxies(conn):
    """({MAC que responde pelos outros}, [IPs atrás dele]) das varreduras guardadas (7 dias): a que roda no meio de uma
    queda não vê ninguém atrás da ponte de rede, e sem esta memória a queda pareceria impressora desligada."""
    macs, ips = set(), {}
    for r in conn.execute('SELECT resultado FROM rede_varreduras ORDER BY id DESC'):
        for p in json.loads(r['resultado']).get('proxies') or []:
            if p.get('mac'):
                macs.add(p['mac'])
            ips.update(dict.fromkeys(p.get('ips') or []))
    return macs, list(ips)


def _caminho_de_pe(ips):
    with ThreadPoolExecutor(MAX_TESTEMUNHAS) as ex:
        return any(ex.map(lambda n: bool(rede.pingar(rede.ip_txt(n), 2, 1000)), ips[:MAX_TESTEMUNHAS]))


def ronda():
    """Lê todas as impressoras com IP e grava. Devolve False se já havia uma ronda rodando."""
    if not _ronda.acquire(blocking=False):
        return False
    _ler_todas()
    return True


def _ler_todas():
    """A ronda, com o _ronda já reservado (libera no fim)."""
    try:
        with rede._lock, rede_inventario._banco() as conn:
            _garantir(conn)
            rede_inventario._sincronizar_impressoras(conn)
            conn.execute("DELETE FROM rede_impressoras_leitura WHERE dispositivo NOT IN "
                         "(SELECT id FROM rede_dispositivos WHERE tipo = 'impressora' AND ip_atual IS NOT NULL)")
            alvos = {r['id']: r['ip_atual'] for r in conn.execute(
                "SELECT id, ip_atual FROM rede_dispositivos WHERE tipo = 'impressora' AND ip_atual IS NOT NULL")}
            macs_proxy, atras = _proxies(conn)
            antes = {r['dispositivo']: dict(r) for r in conn.execute('SELECT * FROM rede_impressoras_leitura')}
        if not alvos:
            return
        lidas = {}
        with ThreadPoolExecutor(8) as ex:
            for espera in (0, *ESPERAS):
                faltam = [d for d in alvos if not lidas.get(d)]
                if not faltam:
                    break
                time.sleep(espera)
                lidas.update(zip(faltam, ex.map(lambda d: ler(rede.ip_txt(alvos[d])), faltam)))
        arp = rede.ler_arp(rede._rodar(['arp', '-a'], timeout=20), rede.sub_rede())
        macs_proxy |= set(rede._macs_de_proxy(arp, {}))

        def via_ponte(d):
            mac = arp.get(alvos[d])
            if mac:
                return mac in macs_proxy
            return bool(antes[d]['via_ponte']) if d in antes else alvos[d] in atras

        via = {d: via_ponte(d) for d in alvos}
        falhas_via = [d for d in alvos if via[d] and not lidas[d]]
        caminho = not falhas_via or any(via[d] and lidas[d] for d in alvos) or _caminho_de_pe(
            [n for n in atras if n not in alvos.values()])
        with rede._lock, rede_inventario._banco() as conn:
            for d, ip in alvos.items():
                alcance = 'ok' if lidas[d] else 'offline' if not via[d] or caminho else 'sem_caminho'
                _gravar(conn, d, ip, alcance, via[d], lidas[d], antes.get(d))
            limite = (date.today() - timedelta(days=DIAS_CONTADOR)).isoformat()
            conn.execute('DELETE FROM rede_impressoras_dia WHERE dia < ?', (limite,))
    finally:
        _ronda.release()


def _gravar(conn, d, ip, alcance, via, lida, antes):
    agora = _agora()
    antes = antes if antes and antes['ip'] == ip else None  # mudou de IP: começa a contar o estado de novo
    desde = antes['desde'] if antes and antes['alcance'] == alcance else agora
    dados = json.loads(antes['dados']) if antes and antes['dados'] else {}
    problema, problema_desde = (antes['problema'], antes['problema_desde']) if antes else (None, None)
    if lida and lida.get('parcial') and dados.get('serie'):
        pass  # HP que só respondeu na porta de impressão: está ligada; o resto fica como na última leitura
    elif lida:
        if lida.get('serie') and dados.get('serie') and lida['serie'] != dados['serie']:
            dados = {}  # outra impressora no mesmo cadastro
        dados.update({k: v for k, v in lida.items() if v is not None or k == 'problema'})
        if lida.get('toner') is not None and lida.get('restantes') is None:
            dados.pop('restantes', None)  # as páginas restantes guardadas podem ser do cartucho anterior
        novo = lida.get('problema')
        problema_desde = (problema_desde if novo == problema else agora) if novo else None
        problema = novo
        if lida.get('paginas') is not None and lida.get('serie'):  # sem a série desta leitura, o contador pode ser de outra
            conn.execute('INSERT INTO rede_impressoras_dia (dispositivo, serie, dia, inicio, fim, toner) VALUES (?, ?, ?, ?, ?, ?) '
                         'ON CONFLICT (dispositivo, serie, dia) DO UPDATE SET fim = MAX(fim, excluded.fim), toner = excluded.toner',
                         (d, lida['serie'], agora[:10], lida['paginas'], lida['paginas'], lida.get('toner')))
    conn.execute('INSERT OR REPLACE INTO rede_impressoras_leitura (dispositivo, ip, alcance, desde, lido_em, tentado_em, problema, '
                 'problema_desde, via_ponte, dados) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                 (d, ip, alcance, desde, agora if lida else (antes or {}).get('lido_em'), agora, problema, problema_desde,
                  int(via), json.dumps(dados, ensure_ascii=False)))


def lendo():
    return _ronda.locked()


def ler_em_segundo_plano():
    if not _ronda.acquire(blocking=False):  # reservado já aqui: a tela vê "lendo" na resposta
        return False

    def rodar():
        try:
            _ler_todas()
        except Exception:  # noqa: BLE001
            log.exception('Falha na leitura das impressoras')
    threading.Thread(target=rodar, name='rede-impressoras-agora', daemon=True).start()
    return True


def iniciar():
    def loop():
        time.sleep(45)
        while True:
            espera = 60
            try:
                minutos = cfg()['ler_a_cada_min']
                espera = max(2, minutos) * 60 if minutos > 0 else 600
                if minutos > 0:
                    ronda()
            except Exception:  # noqa: BLE001 (nunca mata a thread)
                log.exception('Falha na leitura das impressoras')
            time.sleep(espera)
    threading.Thread(target=loop, name='rede-impressoras', daemon=True).start()


# ---------- consumo ----------
def consumo(linhas, hoje):
    """Contadores de uma impressora (linhas de rede_impressoras_dia) -> páginas por dia e totais. A diferença entre dois
    dias seguidos com leitura vai para o mais novo; troca de série (outra impressora) recomeça a conta."""
    por_dia, anterior = {}, {}
    for r in sorted(linhas, key=lambda r: r['dia']):
        base = anterior.get(r['serie'], r['inicio'])
        por_dia[r['dia']] = por_dia.get(r['dia'], 0) + max(0, r['fim'] - base)
        anterior[r['serie']] = r['fim']
    if not por_dia:
        return None
    primeiro = date.fromisoformat(min(por_dia))

    def soma(dias):
        ini = (hoje - timedelta(days=dias - 1)).isoformat()
        return sum(n for d, n in por_dia.items() if d >= ini)

    mes = hoje.isoformat()[:7]
    mes_ant = (hoje.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    dias_hist = min((hoje - primeiro).days + 1, DIAS_GRAFICO)
    serie = []
    for i in range(DIAS_GRAFICO - 1, -1, -1):
        dia = hoje - timedelta(days=i)
        serie.append({'dia': dia.isoformat(), 'n': por_dia.get(dia.isoformat(), 0) if dia >= primeiro else None})
    return {'hoje': por_dia.get(hoje.isoformat(), 0), 'd7': soma(7), 'd30': soma(30),
            'mes': sum(n for d, n in por_dia.items() if d[:7] == mes),
            'mes_anterior': sum(n for d, n in por_dia.items() if d[:7] == mes_ant) if min(por_dia)[:7] <= mes_ant else None,
            'desde': primeiro.isoformat(), 'media_dia': round(soma(30) / dias_hist, 1) if dias_hist >= DIAS_MEDIA_MIN else None,
            'serie': serie}


def minutos_de_expediente(desde, agora, c):
    """Minutos de trabalho entre dois instantes (dias e horas do servicos.json)."""
    total, dia = 0, desde.date()
    while dia <= agora.date():
        if dia.isoweekday() in c['dias']:
            meia_noite = datetime.combine(dia, datetime.min.time())
            ini = max(desde, meia_noite + timedelta(hours=c['hora_inicio']))
            fim = min(agora, meia_noite + timedelta(hours=c['hora_fim']))
            total += max(0, (fim - ini).total_seconds())
        dia += timedelta(days=1)
    return total / 60


# ---------- situação ----------
def _estado(leitura, c, agora):
    """(estado, texto) da impressora para a tela: ok, problema, offline, sem_caminho ou sem_leitura."""
    if not leitura:
        return 'sem_leitura', 'Ainda sem leitura'
    if leitura['alcance'] == 'offline':
        return 'offline', 'Não responde'
    if leitura['alcance'] == 'sem_caminho':
        return 'sem_caminho', 'Servidor sem caminho até ela'
    if leitura['problema']:
        return 'problema', leitura['problema']
    return 'ok', json.loads(leitura['dados'] or '{}').get('situacao') or 'Ligada'


def _reserva(imp, todas):
    """Impressora que pode cobrir: ligada, sem problema e com toner; a da mesma sala, depois do mesmo andar, depois outra."""
    boas = [o for o in todas if o['id'] != imp['id'] and o['estado'] == 'ok' and (o['toner'] is None or o['toner'] > 0)]
    if not boas:
        return None
    melhor = min(boas, key=lambda o: (o['sala'] != imp['sala'] or imp['sala'] is None,
                                      o['andar'] != imp['andar'] or not imp['andar'], -(o['toner'] or 0), o['nome']))
    outro_andar = bool(melhor['andar'] and imp['andar'] and melhor['andar'] != imp['andar'])
    return {'id': melhor['id'], 'nome': melhor['nome'], 'ip': melhor['ip'], 'outro_andar': outro_andar}


def situacao(agora=None):
    agora = agora or datetime.now()
    c = cfg()
    with rede._lock, rede_inventario._banco() as conn:
        _garantir(conn)
        rede_inventario._sincronizar_impressoras(conn)
    with rede_inventario._banco() as conn:
        salas = {r['id']: dict(r) for r in conn.execute('SELECT id, nome, andar FROM rede_salas')}
        disp = conn.execute("SELECT * FROM rede_dispositivos WHERE tipo = 'impressora' ORDER BY nome COLLATE NOCASE").fetchall()
        leituras = {r['dispositivo']: dict(r) for r in conn.execute('SELECT * FROM rede_impressoras_leitura')}
        limite = (agora.date() - timedelta(days=62)).isoformat()
        dias = {}
        for r in conn.execute('SELECT * FROM rede_impressoras_dia WHERE dia >= ?', (limite,)):
            dias.setdefault(r['dispositivo'], []).append(dict(r))
        pcs = {}
        for r in conn.execute('SELECT u.impressora, d.id, d.nome, d.responsavel FROM rede_impressoras_uso u '
                              'JOIN rede_dispositivos d ON d.id = u.pc ORDER BY d.nome COLLATE NOCASE'):
            pcs.setdefault(r['impressora'], []).append({'id': r['id'], 'nome': r['nome'], 'responsavel': r['responsavel'] or ''})
    lista = []
    for d in disp:
        le = leituras.get(d['id'])
        dados = json.loads(le['dados'] or '{}') if le else {}
        estado, texto = _estado(le, c, agora) if d['ip_atual'] is not None else ('sem_ip', 'Sem IP cadastrado')
        uso = consumo(dias.get(d['id'], []), agora.date())
        media = (uso or {}).get('media_dia')
        sala = salas.get(d['sala']) or {}
        previsao = int(dados['restantes'] / media) if media and dados.get('restantes') is not None else None
        lista.append({'id': d['id'], 'nome': d['nome'], 'sala': d['sala'], 'sala_nome': sala.get('nome'), 'andar': sala.get('andar'),
                      'ip': d['ip_atual'], 'estado': estado, 'texto': texto, 'desde': (le or {}).get('desde'),
                      'problema_desde': (le or {}).get('problema_desde'), 'lido_em': (le or {}).get('lido_em'),
                      'toner': dados.get('toner'), 'toners': dados.get('toners') or [], 'restantes': dados.get('restantes'),
                      'previsao_dias': previsao, 'paginas': dados.get('paginas'), 'atolamentos': dados.get('atolamentos'),
                      'modelo': dados.get('modelo'), 'serie': dados.get('serie'), 'consumo': uso, 'pcs': pcs.get(d['id'], [])})
    for i in lista:
        i['toner_nivel'] = _nivel_toner(i, c)
        i['reserva'] = _reserva(i, lista) if i['estado'] in ('offline', 'problema') else None
    por_sala = {}
    for i in lista:
        if i['consumo']:
            s = por_sala.setdefault(i['sala'], {'nome': i['sala_nome'] or 'Sem sala', 'impressoras': 0,
                                                **dict.fromkeys(('hoje', 'd7', 'd30', 'mes'), 0)})
            s['impressoras'] += 1
            for k in ('hoje', 'd7', 'd30', 'mes'):
                s[k] += i['consumo'][k]
    return {'impressoras': lista, 'salas': sorted(por_sala.values(), key=lambda s: -s['d30']), 'lendo': lendo(),
            'ler_a_cada_min': c['ler_a_cada_min'], 'agora': agora.isoformat(timespec='seconds')}


def _nivel_toner(i, c):
    if i['toner'] is None:
        return None
    if i['toner'] <= c['toner_erro_pct']:
        return 'erro'
    if i['toner'] <= c['toner_alerta_pct'] or (i['previsao_dias'] is not None and i['previsao_dias'] <= c['toner_alerta_dias']):
        return 'alerta'
    return 'ok'


# ---------- alertas ----------
def _quem(i):
    """"4 PCs imprimem nela: RH_01, RH_02…. Enquanto isso: FINANCEIRO (.43)." """
    n = len(i['pcs'])
    t = []
    if n:
        nomes = ', '.join(p['nome'] for p in i['pcs'][:6]) + ('…' if n > 6 else '')
        t.append(f"{n} {'PC imprime' if n == 1 else 'PCs imprimem'} nela: {nomes}.")
    if i.get('reserva'):
        r = i['reserva']
        t.append(f"Enquanto isso: {r['nome']} ({rede.ip_txt(r['ip'])}).")
    return ' '.join(t)


def condicoes(agora=None):
    """Condições para o alertas.py: [(chave, condição)]. Entram no "Precisa de atenção" e, com o e-mail ligado, nele."""
    agora = agora or datetime.now()
    c = cfg()
    r, sem_caminho = [], []
    if c['ler_a_cada_min'] <= 0:  # leitura desligada: o estado guardado pode ser antigo
        return r

    def parada(desde):
        return minutos_de_expediente(datetime.fromisoformat(desde), agora, c) if desde else 0

    for i in situacao(agora)['impressoras']:
        nome = f"Impressora {i['nome']}"
        if i['estado'] == 'offline' and parada(i['desde']) >= c['offline_min']:
            r.append((f"impressora-offline:{i['id']}", alertas.condicao(
                'impressora', 'alerta', f'{nome} não responde', _quem(i), lembrete_h=24)))
        elif i['estado'] == 'sem_caminho' and parada(i['desde']) >= CAMINHO_MIN:
            sem_caminho.append(i['nome'])
        elif i['estado'] == 'problema' and parada(i['problema_desde']) >= c['problema_min']:
            r.append((f"impressora-problema:{i['id']}", alertas.condicao(
                'impressora', 'alerta', f"{nome}: {i['texto']}", _quem(i), lembrete_h=24)))
        if i['toner_nivel'] in ('erro', 'alerta'):
            dias = i['previsao_dias']
            fim = '' if dias is None else 'No ritmo atual acaba hoje.' if dias == 0 else f"No ritmo atual acaba em {dias} dia{'s' if dias > 1 else ''}."
            cartucho = next((t['cartucho'] for t in i['toners'] if t.get('cartucho')), None)
            r.append((f"impressora-toner:{i['id']}", alertas.condicao(
                'toner', i['toner_nivel'], f"{nome}: toner em {i['toner']}%",
                ' '.join(x for x in (fim, f'Cartucho {cartucho}.' if cartucho else '') if x), lembrete_h=24 * 3)))
    if sem_caminho:
        r.append(('impressora-caminho', alertas.condicao(
            'impressora', 'alerta', f"O servidor está sem caminho até {len(sem_caminho)} impressora{'s' if len(sem_caminho) > 1 else ''}",
            f"{', '.join(sem_caminho)}: ficam atrás da ponte de rede, e nada de trás dela respondeu. Elas podem estar imprimindo normalmente.",
            lembrete_h=24)))
    return r


# ---------- para o sistema de chamados ----------
def para_servico():
    """O que o sistema de chamados usa no chamado: as impressoras (com a situação de agora) e os PCs de cada uma."""
    d = situacao()
    campos = ('id', 'nome', 'sala_nome', 'ip', 'estado', 'texto', 'desde', 'lido_em', 'toner', 'previsao_dias', 'modelo', 'serie', 'reserva')
    with rede_inventario._banco() as conn:
        uso = {}
        for v in conn.execute('SELECT pc, impressora FROM rede_impressoras_uso ORDER BY impressora'):
            uso.setdefault(v['pc'], []).append(v['impressora'])
        # IP atual só vale para achar a pessoa se o aparelho foi visto nele há pouco (o DHCP entrega IP velho a outro).
        limite = (datetime.now() - timedelta(days=DIAS_IP_ATUAL)).isoformat(timespec='seconds')
        vistos = {(r['ip'], r['mac']) for r in conn.execute('SELECT ip, mac FROM rede_vistos WHERE ultimo >= ?', (limite,))}
        pcs = [{'nome': r['nome'], 'mac': r['mac'] or '', 'responsavel': r['responsavel'] or '', 'impressoras': uso.get(r['id'], []),
                'ips': [rede.ip_txt(n) for n in dict.fromkeys((r['ip_atual'], r['ip_planejado']))
                        if n is not None and (n == r['ip_planejado'] or (n, r['mac']) in vistos)]}
               for r in conn.execute("SELECT * FROM rede_dispositivos WHERE tipo IN ('pc', 'notebook')")]
        # IP de antes da migração: o Windows de quem não refez a porta ainda manda para ele.
        antigos = {r['ip_novo']: r['ip_antigo'] for r in conn.execute(
            'SELECT ip_novo, ip_antigo FROM rede_migracoes WHERE ip_antigo IS NOT NULL AND ip_antigo <> ip_novo')}
    imps = []
    for i in d['impressoras']:
        x = {k: i[k] for k in campos}
        x['ip'] = rede.ip_txt(i['ip']) if i['ip'] is not None else None
        x['ip_antigo'] = rede.ip_txt(antigos[i['ip']]) if i['ip'] in antigos else None
        if x['reserva']:
            x['reserva'] = {'nome': i['reserva']['nome'], 'ip': rede.ip_txt(i['reserva']['ip'])}
        imps.append(x)
    return {'agora': d['agora'], 'impressoras': imps, 'pcs': pcs}
