"""Migração de IPs (aba Rede e "modo em campo" no celular): trocar o IP de cada aparelho com passo a passo,
checagem do IP de destino antes e verificação rápida depois.

O painel não altera nada no aparelho: quem troca o IP é a pessoa, no próprio aparelho (painel touch ou página
web). O servidor só lê, num IP só e na hora: ping, ARP, NetBIOS e as páginas XML da HP (as mesmas da varredura
de rede.py). Nenhuma senha de aparelho passa pelo painel.

Tabelas (painel.db; criadas aqui, sem mexer nas de rede.py):
- rede_migracoes: um item por aparelho (IP antigo -> IP novo), com estado, quem está mexendo e os resultados;
- rede_migracao_eventos: o histórico de cada item (checagem, verificação, marcações, desfazer).
Carga inicial: o bloco "migracoes" do rede-inicial.json, uma vez só (rede_meta 'migracoes_iniciais').
"Antes de ir a campo" (faixa do DHCP no roteador, cabos da ponte de rede): rede_meta 'campo_preparo'.

Limite conhecido: com uma ponte de rede no caminho (um equipamento que roteia entre dois trechos), o servidor nem
sempre alcança quem está do outro lado. Sem resposta é "inconclusivo", nunca "falhou": a pessoa confere no
local, com motivo e os 4 últimos dígitos do MAC. A varredura automática que depois achar o MAC no IP novo
promove o item para "verificado".

Concorrência: cada item tem "versao"; ação feita sobre uma versão velha volta 409 (outra pessoa mexeu). A sonda
de rede roda fora do lock do banco e uma por item (toque duplo vira 409, sem segunda sonda).
"""
import json
import logging
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta

import config
import rede

log = logging.getLogger(__name__)

ESTADOS = {'pendente': 'Pendente', 'andamento': 'Em andamento', 'verificado': 'Verificado',
           'local': 'Conferido no local', 'problema': 'Com problema'}
CONCLUIDOS = ('verificado', 'local')
COMO_LOCAL = {'pagina': 'A página do aparelho abriu no IP novo (no celular)',
              'visor': 'O visor do aparelho mostra o IP novo',
              'relatorio': 'Imprimi a página de configuração com o IP novo',
              'outro': 'Outro (explico no motivo)'}
COMO_CONCLUIU = {'servidor': 'confirmado pelo servidor', 'local': 'conferido no local', 'varredura': 'confirmado pela varredura'}
INTERVALO_SONDA_S = 3
DIAS_RECENTE = 7
DIAS_HISTORICO = 30
MINUTOS_MAC_NOVO = 15
PROXY_PREFIXOS = ('00:53:03',)  # Ponte de rede (exemplo): responde ARP por outros aparelhos
EVENTOS_POR_ITEM = 30

_C = {'ip_novo': '{ip_novo}', 'mascara': '{mascara}', 'gateway': '{gateway}', 'dns': '{dns}'}
MODELOS = {
    'hp_laserjet': {
        'nome': 'HP LaserJet Pro MFP (painel touch)',
        'categoria': 'Impressora',
        'passos': {
            'painel': [
                'Na tela inicial do aparelho, toque em Configuração (engrenagem).',
                'Configuração da rede → Configuração de IPv4 (Método de configuração IPv4) → Manual.',
                'Digite o IP {ip_novo}, a máscara {mascara} e o gateway {gateway}. Confirme com OK.',
                'Se pedir DNS, use {dns}. A rede do aparelho reinicia: espere uns 30 segundos.',
            ],
            'web': [
                'Toque em "Abrir a página atual". O celular avisa que o certificado não é confiável: é o da própria '
                'impressora. Toque em Avançado → Continuar.',
                'Aba Rede → Configuração de IPv4 (Networking → IPv4 Configuration). Se pedir senha, é a de '
                'administrador da impressora (o painel não guarda senha de aparelho).',
                'Método: Manual. IP {ip_novo}, máscara {mascara}, gateway {gateway} e DNS {dns}. Aplicar.',
                'Ao aplicar, a página cai: é normal. Toque em "Abrir a página nova" para ver o aparelho no IP novo.',
            ],
        },
        'extras': {
            'wifi': 'Desligar o Wi-Fi: Configuração → Configuração da rede → Menu sem fio → Wi-Fi desligado.',
            'wifi_direct': 'Desligar o Wi-Fi Direct: ícone Wi-Fi Direct na tela inicial (ou Configuração → Wi-Fi '
                           'Direct) → Desligado.',
            'relatorio': 'Imprimir o resumo da rede (Configuração → Relatórios → Resumo da rede) e conferir o IP e o '
                         'MAC no papel.',
        },
        'mac_onde': 'No aparelho: Configuração → Relatórios → Resumo da rede (sai impresso com o MAC), ou o ícone de '
                    'rede com fio na tela inicial.',
        'desfazer': 'No painel touch: Configuração → Configuração da rede → Configuração de IPv4 → {volta}.',
        'pcs': 'Nos PCs que imprimem nela, trocar a porta da fila para TCP/IP no IP novo (o script faz isso).',
        'nota': 'Os nomes dos menus podem variar um pouco conforme o idioma do visor.',
    },
    'generico': {
        'nome': 'Outro aparelho (passos gerais)',
        'categoria': None,
        'passos': {
            'painel': [
                'No menu do aparelho, procure Rede / TCP-IP / IPv4.',
                'Mude de DHCP (Automático) para Manual (Estático).',
                'Preencha IP {ip_novo}, máscara {mascara}, gateway {gateway} e DNS {dns}. Salve.',
            ],
            'web': [
                'Abra a página atual do aparelho e entre com o usuário de administrador dele (o painel não guarda '
                'senha de aparelho).',
                'Em Rede / TCP-IP / IPv4, troque para Manual (Estático): IP {ip_novo}, máscara {mascara}, '
                'gateway {gateway} e DNS {dns}.',
                'Salve. A página antiga cai: é normal. Abra a página nova.',
            ],
        },
        'extras': {},
        'mac_onde': 'Na etiqueta do aparelho ou na página de status/rede dele.',
        'desfazer': 'No aparelho, em Rede / IPv4: {volta}.',
        'pcs': 'Atualizar nos PCs ou sistemas que usam o aparelho pelo IP antigo.',
        'nota': '',
    },
}
PREPARO = {
    'dhcp': {'titulo': 'Faixa do DHCP limitada no roteador',
             'texto': 'Sem isso o DHCP pode entregar o IP novo a um celular depois da troca e o conflito volta. '
                      'Limite no roteador a faixa que ele entrega a {dhcp}.'},
    'ponte': {'titulo': 'Cabos da ponte de rede conferidos no rack',
            'texto': 'Enquanto parte dos aparelhos fica atrás da ponte de rede, o servidor não lê o MAC deles. Confira para '
                     'onde vai cada cabo: com todos no mesmo switch, a verificação funciona sem "conferir no local".'},
}

_criados = set()
_sonda_lock = threading.Lock()
_sondando = set()
_ultima_sonda = {}


class Conflito(rede.Erro):
    """Outra pessoa mexeu no item, ou já há uma verificação dele rodando (409)."""


class PrecisaConfirmar(rede.Erro):
    """A ação precisa de confirmação explícita (IP ocupado, item com outra pessoa): 409 com os dados."""

    def __init__(self, texto, dados):
        super().__init__(texto)
        self.dados = dados


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def _hora(iso):
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return '?'
    return d.strftime('%H:%M') if d.date() == datetime.now().date() else d.strftime('%d/%m %H:%M')


def _oct(n):
    return '.' + rede.ip_txt(n).rsplit('.', 1)[1]


# ---------- banco ----------
def _garantir(conn):
    if str(rede.contas.caminho()) in _criados:
        return
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS rede_migracoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, local TEXT, modelo TEXT NOT NULL,
            ip_antigo INTEGER, antigo_dhcp INTEGER NOT NULL DEFAULT 0, ip_novo INTEGER NOT NULL UNIQUE, mac TEXT,
            extras_ativos TEXT, estado TEXT NOT NULL DEFAULT 'pendente', versao INTEGER NOT NULL DEFAULT 1,
            responsavel TEXT, iniciado_em TEXT, concluido_em TEXT, concluido_por TEXT, concluido_como TEXT,
            motivo TEXT, problema TEXT, checagem TEXT, verificacao TEXT, extras TEXT, pcs TEXT, antigo_cadastro TEXT,
            ordem INTEGER, criado_em TEXT, criado_por TEXT, alterado_em TEXT, alterado_por TEXT);
        CREATE TABLE IF NOT EXISTS rede_migracao_eventos (
            id INTEGER PRIMARY KEY AUTOINCREMENT, migracao INTEGER NOT NULL, quando TEXT NOT NULL, por TEXT,
            evento TEXT NOT NULL, texto TEXT);
        CREATE INDEX IF NOT EXISTS rede_migracao_eventos_item ON rede_migracao_eventos (migracao, id);
    ''')
    with conn:
        if conn.execute("SELECT 1 FROM rede_meta WHERE chave = 'migracoes_iniciais'").fetchone() is None:
            _carregar_iniciais(conn)
            conn.execute("INSERT INTO rede_meta VALUES ('migracoes_iniciais', ?)", (_agora(),))
    _criados.add(str(rede.contas.caminho()))


@contextmanager
def _banco():
    conn = rede.conectar()  # cria as tabelas de rede.py (e rede_meta) antes das daqui
    try:
        _garantir(conn)
        with conn:
            yield conn
    finally:
        conn.close()


def _carregar_iniciais(conn):
    """Bloco "migracoes" do rede-inicial.json, uma vez só e só com a tabela vazia (a produção já tem dados)."""
    if conn.execute('SELECT 1 FROM rede_migracoes LIMIT 1').fetchone():
        return
    dados = config.ler_json(config.INFRA_DIR / 'rede-inicial.json', {})
    base = int(rede.sub_rede().network_address)
    agora = _agora()
    for ordem, m in enumerate(dados.get('migracoes') or []):
        try:
            novo = base + int(m['ip_novo'])
            antigo = base + int(m['ip_antigo']) if m.get('ip_antigo') not in (None, '') else None
            modelo = m.get('modelo') if m.get('modelo') in MODELOS else 'generico'
            cad = conn.execute('SELECT * FROM rede_ips WHERE ip = ?', (novo,)).fetchone()
            mac = rede.normalizar_mac(m.get('mac') or (cad['mac'] if cad else None))
        except (KeyError, TypeError, ValueError, rede.Erro):
            continue
        nome = str(m.get('nome') or (cad['nome'] if cad else rede.ip_txt(novo)))[:60]
        extras = [e for e in (m.get('extras') or []) if e in MODELOS[modelo]['extras']]
        conn.execute('INSERT OR IGNORE INTO rede_migracoes (nome, local, modelo, ip_antigo, antigo_dhcp, ip_novo, mac, '
                     'extras_ativos, ordem, criado_em, criado_por, alterado_em, alterado_por) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (nome, m.get('local') or (cad['local'] if cad else None), modelo, antigo, 1 if m.get('antigo_dhcp') else 0,
                      novo, mac, json.dumps(extras), ordem, agora, 'plano inicial', agora, 'plano inicial'))


def _json_col(valor, padrao):
    try:
        v = json.loads(valor) if valor else padrao
    except ValueError:
        return padrao
    return v if isinstance(v, type(padrao)) else padrao


def _evento(conn, mid, por, evento, texto=None):
    conn.execute('INSERT INTO rede_migracao_eventos (migracao, quando, por, evento, texto) VALUES (?, ?, ?, ?, ?)',
                 (mid, _agora(), por, evento, (texto or '')[:500] or None))


def _valores():
    c = rede.cfg()
    rd = rede.sub_rede()
    return {'mascara': str(rd.netmask), 'gateway': str(c['gateway']), 'dns': str(c['dns']), 'sub_rede': str(rd)}


def _textos(r, valores):
    m = MODELOS.get(r['modelo']) or MODELOS['generico']
    campos = {**valores, 'ip_novo': rede.ip_txt(r['ip_novo'])}
    if r['ip_antigo'] is not None and not r['antigo_dhcp']:
        volta = f"Manual, com o IP {rede.ip_txt(r['ip_antigo'])}, máscara {valores['mascara']} e gateway {valores['gateway']}"
    else:
        volta = 'Automático (DHCP), como era antes'
    ativos = _json_col(r['extras_ativos'], [])
    return {
        'modelo_nome': m['nome'],
        'passos': {k: [p.format(**campos) for p in v] for k, v in m['passos'].items()},
        'extras_lista': [{'id': k, 'texto': t} for k, t in m['extras'].items() if k in ativos],
        'mac_onde': m['mac_onde'], 'nota': m['nota'], 'pcs_texto': m['pcs'],
        'desfazer': m['desfazer'].format(volta=volta),
        'aviso': (f"Ao salvar o IP novo, a página antiga ({rede.ip_txt(r['ip_antigo'])}) para de responder: é normal."
                  if r['ip_antigo'] is not None else 'Ao salvar o IP novo, a conexão antiga cai: é normal.'),
    }


def _ultima_vez(conn, r):
    """Última vez que a varredura viu o aparelho (pelo MAC, em qualquer IP) ou, sem MAC, o IP antigo."""
    if r['mac']:
        v = conn.execute('SELECT ip, ultimo FROM rede_vistos WHERE mac = ? ORDER BY ultimo DESC LIMIT 1', (r['mac'],)).fetchone()
        return {'ip': v['ip'], 'quando': v['ultimo'], 'pelo': 'mac'} if v else None
    if r['ip_antigo'] is not None:
        v = conn.execute('SELECT ip, mac, ultimo FROM rede_vistos WHERE ip = ? ORDER BY ultimo DESC LIMIT 1',
                         (r['ip_antigo'],)).fetchone()
        if v:
            return {'ip': v['ip'], 'quando': v['ultimo'], 'mac': v['mac'], 'pelo': 'ip'}
        # sem MAC legível (atrás da ponte de rede) não entra em rede_vistos: vale ter respondido na última varredura
        u = rede._ultima_varredura(conn) or {}
        if any(e['ip'] == r['ip_antigo'] for e in u.get('aparelhos', [])):
            return {'ip': r['ip_antigo'], 'quando': u['quando'], 'pelo': 'varredura'}
    return None


def _item(conn, r, valores):
    eventos = [dict(e) for e in conn.execute(
        'SELECT quando, por, evento, texto FROM rede_migracao_eventos WHERE migracao = ? ORDER BY id DESC LIMIT ?',
        (r['id'], EVENTOS_POR_ITEM))]
    return {
        'id': r['id'], 'nome': r['nome'], 'local': r['local'] or '', 'modelo': r['modelo'],
        'ip_antigo': r['ip_antigo'], 'antigo_dhcp': bool(r['antigo_dhcp']), 'ip_novo': r['ip_novo'], 'mac': r['mac'] or '',
        'extras_ativos': _json_col(r['extras_ativos'], []),
        'estado': r['estado'], 'versao': r['versao'], 'responsavel': r['responsavel'], 'iniciado_em': r['iniciado_em'],
        'concluido_em': r['concluido_em'], 'concluido_por': r['concluido_por'], 'concluido_como': r['concluido_como'],
        'motivo': r['motivo'] or '', 'problema': r['problema'] or '',
        'checagem': _json_col(r['checagem'], {}) or None, 'verificacao': _json_col(r['verificacao'], {}) or None,
        'extras': _json_col(r['extras'], {}), 'pcs': _json_col(r['pcs'], []),
        'visto': _ultima_vez(conn, r), 'eventos': eventos,
        'alterado_em': r['alterado_em'], 'alterado_por': r['alterado_por'],
        **_textos(r, valores),
    }


def _preparo(conn):
    estado = _json_col((conn.execute("SELECT valor FROM rede_meta WHERE chave = 'campo_preparo'").fetchone() or {'valor': None})['valor'], {})
    lf = rede.faixas(conn)
    dhcp = ', '.join(f"{_oct(f['inicio'])}–{_oct(f['fim'])}" for f in lf if f['tipo'] == 'dhcp') or 'do plano'
    varredura = rede._ultima_varredura(conn)
    sinais = {'dhcp': None, 'ponte': None}
    if varredura:
        cad = {i['ip'] for i in rede.ips(conn)}
        fora = [e['ip'] for e in varredura.get('aparelhos', [])
                if e['ip'] not in cad and not e.get('servidor')
                and (rede.faixa_de(e['ip'], lf) or {}).get('tipo') == 'fixo']
        sinais['dhcp'] = {'n': len(fora), 'ips': fora[:12], 'quando': varredura['quando'],
                          'texto': (f"Na varredura das {_hora(varredura['quando'])}, {len(fora)} aparelho(s) sem cadastro em "
                                    f"faixas fixas ({', '.join(_oct(n) for n in fora[:8])}{'…' if len(fora) > 8 else ''}): "
                                    'pode ser o DHCP entregando IPs fora da faixa.') if fora else
                                   f"Na varredura das {_hora(varredura['quando'])}, nenhum aparelho sem cadastro em faixas fixas."}
        ponte = [p for p in varredura.get('proxies', []) if (p.get('mac') or '')[:8] in PROXY_PREFIXOS]
        n = sum(len(p['ips']) for p in ponte)
        sinais['ponte'] = {'n': n, 'quando': varredura['quando'],
                         'texto': (f"Na varredura das {_hora(varredura['quando'])}, a ponte de rede ainda respondia por {n} IP(s): "
                                   'continua roteando dentro da rede.') if n else
                                  f"Na varredura das {_hora(varredura['quando'])}, a ponte de rede não respondeu por nenhum outro IP."}
    return [{'id': k, 'titulo': p['titulo'], 'texto': p['texto'].format(dhcp=dhcp), 'sinal': sinais[k],
             **{c: (estado.get(k) or {}).get(c) for c in ('feito', 'por', 'em', 'obs')}} for k, p in PREPARO.items()]


def situacao():
    valores = _valores()
    with _banco() as conn:
        itens = [_item(conn, r, valores) for r in conn.execute('SELECT * FROM rede_migracoes ORDER BY ordem IS NULL, ordem, id')]
        preparo = _preparo(conn)
    concl = sum(1 for i in itens if i['estado'] in CONCLUIDOS)
    return {
        'itens': itens, 'preparo': preparo, 'valores': valores, 'agora': _agora(),
        'progresso': {'total': len(itens), 'concluidos': concl,
                      'problemas': sum(1 for i in itens if i['estado'] == 'problema'),
                      'andamento': sum(1 for i in itens if i['estado'] == 'andamento')},
        'estados': ESTADOS, 'como_concluiu': COMO_CONCLUIU,
        'como_local': [{'id': k, 'texto': t} for k, t in COMO_LOCAL.items()],  # lista: o JSON ordena as chaves
        'modelos': {k: {'nome': m['nome'], 'extras': m['extras']} for k, m in MODELOS.items()},
    }


# ---------- sonda de um IP (só leitura) ----------
def _macs_proxy(conn):
    v = rede._ultima_varredura(conn) or {}
    return {p['mac'] for p in v.get('proxies', []) if p.get('mac')}


def _atras_da_ponte(conn, ips):
    """Pela última varredura: algum destes IPs só foi alcançado através do proxy (ponte de rede)?"""
    v = rede._ultima_varredura(conn) or {}
    achou = [e for e in v.get('aparelhos', []) if e['ip'] in ips and (e.get('mac_proxy') or (e.get('saltos') or 0) > 0)]
    return {'quando': v.get('quando')} if achou else None


def sondar(n, macs_proxy=()):
    """Consulta um IP agora: ping (3x), ARP, NetBIOS e as páginas da HP, em paralelo. Só leitura."""
    ip = rede.ip_txt(n)
    with ThreadPoolExecutor(3) as ex:
        f_ping = ex.submit(rede.pingar, ip, 3, 700)
        f_nb = ex.submit(rede.nbstat, ip)
        f_hp = ex.submit(rede.consultar_hp, ip)
        ttls, nb, hp = f_ping.result(), f_nb.result(), f_hp.result()
    arp = rede.ler_arp(rede._rodar(['arp', '-a', ip], timeout=10), rede.sub_rede()).get(n)
    hp = hp if hp and (hp.get('modelo') or hp.get('mac_cabo')) else None
    nb = nb or {}
    via_proxy = bool(arp and (arp in macs_proxy or arp[:8] in PROXY_PREFIXOS))
    macs = [m for m in ((hp or {}).get('mac_cabo'), (hp or {}).get('mac_wifi'), nb.get('mac'),
                        None if via_proxy else arp) if m]
    mac = macs[0] if macs else None
    fonte = ('a própria impressora (página da HP)' if hp and hp.get('mac_cabo') == mac else
             'o nome Windows (NetBIOS)' if nb.get('mac') == mac and mac else 'a tabela ARP do servidor' if mac else None)
    return {'ip': n, 'quando': _agora(), 'responde': bool(ttls), 'ttls': sorted(set(ttls)), 'mac_arp': arp,
            'via_proxy': via_proxy, 'mac': mac, 'macs': sorted(set(macs)), 'fonte': fonte,
            'nome': (hp or {}).get('nome') or nb.get('nome'), 'modelo': (hp or {}).get('modelo'),
            'fabricante': rede.fabricante(mac)}


@contextmanager
def _reservar_sonda(mid):
    with _sonda_lock:
        if mid in _sondando:
            raise Conflito('Já há uma consulta deste item em andamento. Espere o resultado.')
        if time.monotonic() - _ultima_sonda.get(mid, -1e9) < INTERVALO_SONDA_S:
            raise Conflito('Acabou de consultar este item. Espere alguns segundos.')
        _sondando.add(mid)
    try:
        yield
    finally:
        with _sonda_lock:
            _sondando.discard(mid)
            _ultima_sonda[mid] = time.monotonic()


def _quem(s):
    partes = [s['mac'] or (f"MAC {s['mac_arp']} (da ponte de rede, não do aparelho)" if s.get('via_proxy') else None),
              s.get('nome') and f'"{s["nome"]}"', s.get('modelo'), s.get('fabricante')]
    return ' · '.join(p for p in partes if p) or 'um aparelho sem MAC legível daqui'


def _classificar_destino(r, s, historico):
    esperado = r['mac']
    ip = rede.ip_txt(r['ip_novo'])
    if esperado and esperado in s['macs']:
        return 'proprio', f'O próprio aparelho ({esperado}) já responde em {ip}: a troca pode já ter sido feita. Use "Verificar".'
    if s['mac'] or s['responde']:
        if not esperado and s['nome'] and s['nome'].strip().lower() == (r['nome'] or '').strip().lower():
            # sem MAC anotado não dá para afirmar, mas o nome bate: talvez a troca já tenha sido feita
            return 'ocupado', (f'{ip} está em uso agora por {_quem(s)}. O nome bate com este item: pode ser o próprio '
                               'aparelho, já trocado. Confira no visor; se for ele, siga e depois use "Verificar" para gravar o MAC.')
        return 'ocupado', f'{ip} está em uso agora por {_quem(s)}. Se seguir, os dois aparelhos vão brigar pelo IP.'
    recentes = [h for h in historico if h['recente']]
    if recentes:
        quem = ', '.join(f"{h['mac']}{' (' + h['nome'] + ')' if h.get('nome') else ''} às {_hora(h['ultimo'])}" for h in recentes[:3])
        return 'recente', (f'Ninguém respondeu em {ip} agora, mas outro aparelho usou este IP nos últimos {DIAS_RECENTE} dias: '
                           f'{quem}. Pode ser um celular que o DHCP pôs aí e que volta.')
    return 'livre', (f'Ninguém respondeu em {ip} agora e ninguém usou este IP nos últimos {DIAS_HISTORICO} dias, pelo que o '
                     'servidor vê. Como parte da rede fica atrás da ponte de rede, abra o IP novo no celular: se aparecer alguma '
                     'página, há algo nele.')


def _historico(conn, r):
    limite = (datetime.now() - timedelta(days=DIAS_HISTORICO)).isoformat(timespec='seconds')
    recente = (datetime.now() - timedelta(days=DIAS_RECENTE)).isoformat(timespec='seconds')
    proxies = _macs_proxy(conn)
    return [{'mac': v['mac'], 'nome': v['nome'], 'ultimo': v['ultimo'], 'recente': v['ultimo'] >= recente}
            for v in conn.execute('SELECT mac, nome, ultimo FROM rede_vistos WHERE ip = ? AND ultimo >= ? ORDER BY ultimo DESC',
                                  (r['ip_novo'], limite))
            if v['mac'] != r['mac'] and v['mac'] not in proxies and v['mac'][:8] not in PROXY_PREFIXOS]


def _checar(mid):
    """Checagem do IP de destino (rede, fora do lock do banco). Devolve o dicionário gravado no item."""
    with _banco() as conn:
        r = _carregar(conn, mid)
        proxies = _macs_proxy(conn)
        historico = _historico(conn, r)
    s = sondar(r['ip_novo'], proxies)
    situacao_, texto = _classificar_destino(r, s, historico)
    return {'situacao': situacao_, 'texto': texto, 'sonda': s, 'historico': historico[:5], 'quando': s['quando']}


def _classificar_verificacao(conn, r, novo, antigo):
    esperado = r['mac']
    ip = rede.ip_txt(r['ip_novo'])
    if novo['mac'] and esperado and esperado in novo['macs']:
        classe = 'confirmado'
        texto = f"Confirmado: o aparelho ({esperado}) respondeu em {ip}, lido por {novo['fonte']}."
    elif novo['mac'] and esperado:
        classe = 'outro'
        texto = f'Outro aparelho está em {ip}: {_quem(novo)}. O esperado é {esperado}.'
    elif novo['mac']:
        classe = 'mac_novo'
        texto = (f"Respondeu em {ip}: {_quem(novo)}. O MAC deste item ainda não estava anotado: confira no aparelho "
                 '(resumo da rede) se é ele e grave o MAC.')
    else:
        classe = 'sem_mac' if (novo['responde'] or novo['via_proxy']) else 'sem_resposta'
        ponte = _atras_da_ponte(conn, {x for x in (r['ip_antigo'], r['ip_novo']) if x is not None})
        porque = (f"este aparelho fica atrás da ponte de rede (visto através dela na varredura das {_hora(ponte['quando'])})"
                  if ponte else 'parte da rede fica atrás da ponte de rede e o servidor nem sempre chega lá')
        texto = (f'Algo respondeu em {ip}, mas através da ponte de rede: o servidor não consegue ler o MAC daqui. ' if classe == 'sem_mac'
                 else f'O servidor não alcançou {ip}. ') + f'Inconclusivo, não é falha: {porque}. Abra o IP novo no celular ou confira no local.'
    if antigo is not None and r['ip_antigo'] != r['ip_novo']:
        ip_a = rede.ip_txt(r['ip_antigo'])
        if esperado and esperado in antigo['macs']:
            texto += f' O aparelho ainda responde no IP antigo ({ip_a}): o IP novo foi salvo?'
        elif antigo['responde'] or antigo['mac']:
            texto += f' No IP antigo ({ip_a}) responde {_quem(antigo)}.'
        else:
            texto += f' O IP antigo ({ip_a}) não responde mais.'
    return classe, texto


# ---------- ações ----------
def _carregar(conn, mid):
    r = conn.execute('SELECT * FROM rede_migracoes WHERE id = ?', (mid,)).fetchone()
    if not r:
        raise rede.Erro('Item não encontrado (alguém pode ter removido). Recarregue a tela.')
    return r


def _conferir_versao(r, d):
    try:
        v = int(d.get('versao'))
    except (TypeError, ValueError):
        raise rede.Erro('Falta a versão do item. Recarregue a tela.') from None
    if v != r['versao']:
        quem = r['alterado_por'] or 'outra pessoa'
        raise Conflito(f'{quem} alterou este item às {_hora(r["alterado_em"])}. A tela foi atualizada: confira antes de repetir.')


def _sim(valor):
    return valor is True or str(valor).lower() in ('1', 'true', 'sim')


def _mexer(conn, r, por, **campos):
    """UPDATE com versao + 1 (toda mudança de estado ou de dados feita por alguém)."""
    campos.update(alterado_em=_agora(), alterado_por=por)
    sets = ', '.join(f'{k} = ?' for k in campos)
    conn.execute(f'UPDATE rede_migracoes SET {sets}, versao = versao + 1 WHERE id = ?', (*campos.values(), r['id']))  # noqa: S608 (nomes fixos)


def _validar_destino(conn, r):
    """O IP novo tem de estar numa faixa fixa do plano e não pode estar cadastrado para outro aparelho em uso."""
    f = rede.faixa_de(r['ip_novo'], rede.faixas(conn))
    if not f or f['tipo'] != 'fixo':
        raise rede.Erro(f"{rede.ip_txt(r['ip_novo'])} não fica numa faixa de IP fixo do plano"
                        f"{' (está na faixa ' + f['nome'] + ')' if f else ''}. Ajuste o item (admin) antes.")
    cad = conn.execute('SELECT * FROM rede_ips WHERE ip = ?', (r['ip_novo'],)).fetchone()
    if cad and cad['situacao'] == 'ativo' and cad['nome'] != r['nome'] and not (r['mac'] and cad['mac'] == r['mac']):
        raise rede.Erro(f"{rede.ip_txt(r['ip_novo'])} está cadastrado como em uso por \"{cad['nome']}\". Ajuste o plano antes.")


def _concluir(conn, r, por, como, mac=None, motivo=None):
    mac = mac or r['mac']
    if mac:
        dono = conn.execute('SELECT ip, nome FROM rede_ips WHERE mac = ? AND ip NOT IN (?, ?)',
                            (mac, r['ip_novo'], r['ip_antigo'] if r['ip_antigo'] is not None else -1)).fetchone()
        if dono:
            raise rede.Erro(f"O MAC {mac} está cadastrado em {rede.ip_txt(dono['ip'])} (\"{dono['nome']}\"). "
                            'Acerte o cadastro na aba Rede antes de concluir.')
    antigo_cad = None
    if r['ip_antigo'] is not None and r['ip_antigo'] != r['ip_novo']:
        a = conn.execute('SELECT * FROM rede_ips WHERE ip = ?', (r['ip_antigo'],)).fetchone()
        if a and ((mac and a['mac'] == mac) or (not a['mac'] and a['nome'] == r['nome'])):
            antigo_cad = json.dumps(dict(a), ensure_ascii=False)
            conn.execute('DELETE FROM rede_ips WHERE ip = ?', (r['ip_antigo'],))
    agora = _agora()
    if conn.execute('SELECT 1 FROM rede_ips WHERE ip = ?', (r['ip_novo'],)).fetchone():
        conn.execute("UPDATE rede_ips SET situacao = 'ativo', mac = COALESCE(?, mac), alterado_em = ?, alterado_por = ? WHERE ip = ?",
                     (mac, agora, por, r['ip_novo']))
    else:
        conn.execute('INSERT INTO rede_ips (ip, nome, categoria, mac, metodo, situacao, local, obs, alterado_em, alterado_por) '
                     "VALUES (?, ?, ?, ?, 'aparelho', 'ativo', ?, ?, ?, ?)",
                     (r['ip_novo'], r['nome'], (MODELOS.get(r['modelo']) or {}).get('categoria'), mac, r['local'],
                      'Migração de IP pelo painel.', agora, por))
    estado = 'local' if como == 'local' else 'verificado'
    _mexer(conn, r, por, estado=estado, mac=mac, concluido_em=agora, concluido_por=por, concluido_como=como,
           motivo=motivo if motivo is not None else r['motivo'], problema=None, responsavel=None,
           antigo_cadastro=antigo_cad if antigo_cad is not None else r['antigo_cadastro'])
    _evento(conn, r['id'], por, estado, f'{COMO_CONCLUIU[como]}{": " + motivo if motivo else ""}')


def checar(mid, d, por):
    with _reservar_sonda(mid):
        ch = _checar(mid)
    with rede._lock, _banco() as conn:
        _carregar(conn, mid)
        conn.execute('UPDATE rede_migracoes SET checagem = ? WHERE id = ?', (json.dumps(ch, ensure_ascii=False), mid))
        _evento(conn, mid, por, 'checagem', ch['texto'])
    return ch['texto']


def comecar(mid, d, por):
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        if r['estado'] in CONCLUIDOS:
            raise rede.Erro('Este item já foi concluído. Para refazer, use "Desfazer".')
        if r['estado'] == 'andamento' and r['responsavel'] not in (None, por) and not _sim(d.get('assumir')):
            raise PrecisaConfirmar(f"{r['responsavel']} está com este item desde {_hora(r['iniciado_em'])}. Assumir mesmo assim?",
                                   {'tipo': 'assumir', 'responsavel': r['responsavel']})
        _validar_destino(conn, r)
    with _reservar_sonda(mid):
        ch = _checar(mid)
    precisa = None
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        conn.execute('UPDATE rede_migracoes SET checagem = ? WHERE id = ?', (json.dumps(ch, ensure_ascii=False), mid))
        _evento(conn, mid, por, 'checagem', ch['texto'])
        forcar = ch['situacao'] in ('ocupado', 'recente')
        if forcar:
            motivo = rede._texto(d, 'motivo', 300, rotulo='o motivo')
            confirmacao = str(d.get('confirmacao') or '').strip()
            if not (_sim(d.get('forcar')) and motivo and len(motivo) >= 5 and confirmacao == rede.ip_txt(r['ip_novo'])):
                precisa = PrecisaConfirmar(ch['texto'], {'tipo': 'ocupado', 'checagem': ch, 'ip': rede.ip_txt(r['ip_novo'])})
            else:
                _evento(conn, mid, por, 'seguiu_ocupado', f"{ch['texto']} Motivo: {motivo}")
        if precisa is None:
            _mexer(conn, r, por, estado='andamento', responsavel=por, iniciado_em=_agora(), problema=None)
            _evento(conn, mid, por, 'andamento', 'Começou a troca no aparelho.')
    if precisa is not None:  # a checagem fica gravada; só a mudança de estado espera a confirmação
        raise precisa
    return ch['texto']


def verificar(mid, d, por):
    with _reservar_sonda(mid):
        with _banco() as conn:
            r = _carregar(conn, mid)
            proxies = _macs_proxy(conn)
        with ThreadPoolExecutor(2) as ex:
            f_novo = ex.submit(sondar, r['ip_novo'], proxies)
            f_antigo = ex.submit(sondar, r['ip_antigo'], proxies) if r['ip_antigo'] not in (None, r['ip_novo']) else None
            novo, antigo = f_novo.result(), (f_antigo.result() if f_antigo else None)
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        classe, texto = _classificar_verificacao(conn, r, novo, antigo)
        v = {'classe': classe, 'texto': texto, 'novo': novo, 'antigo': antigo, 'quando': novo['quando'], 'por': por,
             'ainda_antigo': bool(r['mac'] and antigo and r['mac'] in antigo['macs'])}
        conn.execute('UPDATE rede_migracoes SET verificacao = ? WHERE id = ?', (json.dumps(v, ensure_ascii=False), mid))
        _evento(conn, mid, por, 'verificacao', texto)
        if classe == 'confirmado' and r['estado'] != 'verificado':
            _validar_destino(conn, r)
            _concluir(conn, r, por, 'servidor')
        elif classe == 'outro' and r['estado'] == 'andamento':  # pendente/concluído: fica só a verificação gravada
            _mexer(conn, r, por, estado='problema', problema=texto, responsavel=r['responsavel'])
    return classe, texto


def gravar_mac(mid, d, por):
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        v = _json_col(r['verificacao'], {})
        mac = (v.get('novo') or {}).get('mac')
        try:
            recente = datetime.now() - datetime.fromisoformat(v.get('quando')) <= timedelta(minutes=MINUTOS_MAC_NOVO)
        except (TypeError, ValueError):
            recente = False
        if v.get('classe') != 'mac_novo' or not mac or not recente:
            raise rede.Erro('Verifique de novo: só dá para gravar o MAC lido numa verificação dos últimos '
                            f'{MINUTOS_MAC_NOVO} minutos.')
        if r['mac']:
            raise rede.Erro('Este item já tem MAC anotado.')
        if r['estado'] in CONCLUIDOS:
            raise rede.Erro('Este item já foi concluído.')
        _concluir(conn, r, por, 'servidor', mac=mac, motivo='MAC lido pelo servidor e confirmado por quem estava no local')
    return f'MAC {mac} gravado.'


def conferir_local(mid, d, por):
    como = d.get('como') if d.get('como') in COMO_LOCAL else None
    if not como:
        raise rede.Erro('Escolha como você conferiu.')
    motivo = rede._texto(d, 'motivo', 300, True, 'o motivo')
    if len(motivo) < 5:
        raise rede.Erro('Explique o motivo em poucas palavras (ex.: "servidor não alcança por causa da ponte de rede").')
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        if r['estado'] in CONCLUIDOS:
            raise rede.Erro('Este item já foi concluído.')
        mac = None
        if r['mac']:
            final = re.sub(r'[^0-9a-f]', '', str(d.get('mac4') or '').lower())
            if len(final) != 4:
                raise rede.Erro('Digite os 4 últimos dígitos do MAC que aparecem no aparelho (ex.: 0a01).')
            if not r['mac'].replace(':', '').endswith(final):
                raise rede.Erro('Os 4 últimos dígitos não batem com o MAC cadastrado. Confira se é o aparelho certo.')
        else:
            mac = rede.normalizar_mac(d.get('mac'))
        _concluir(conn, r, por, 'local', mac=mac, motivo=f"{COMO_LOCAL[como]}. {motivo}")
    return 'Marcado como conferido no local.'


def marcar_problema(mid, d, por):
    texto = rede._texto(d, 'texto', 300, True, 'o que aconteceu')
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        if r['estado'] in CONCLUIDOS:
            raise rede.Erro('Este item já foi concluído. Se o IP voltou a dar problema, use "Desfazer".')
        _mexer(conn, r, por, estado='problema', problema=texto)
        _evento(conn, mid, por, 'problema', texto)
    return 'Problema anotado.'


def desfazer(mid, d, por):
    motivo = rede._texto(d, 'motivo', 300, rotulo='o motivo')
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        if r['estado'] == 'pendente':
            raise rede.Erro('O item já está pendente.')
        if r['concluido_em']:  # pelo concluido_em (não pelo estado): vale também se depois virou "problema"
            # o MAC sai do IP novo, senão o cadastro antigo (mesmo MAC) não teria como voltar
            conn.execute("UPDATE rede_ips SET situacao = 'planejado', mac = NULL, alterado_em = ?, alterado_por = ? WHERE ip = ?",
                         (_agora(), por, r['ip_novo']))
            antigo = _json_col(r['antigo_cadastro'], {})
            if antigo.get('ip') is not None and not conn.execute('SELECT 1 FROM rede_ips WHERE ip = ?', (antigo['ip'],)).fetchone():
                colunas = [c for c in ('ip', 'nome', 'categoria', 'mac', 'metodo', 'situacao', 'local', 'obs', 'alterado_em', 'alterado_por')
                           if c in antigo]
                if not antigo.get('mac') or not conn.execute('SELECT 1 FROM rede_ips WHERE mac = ?', (antigo['mac'],)).fetchone():
                    conn.execute(f"INSERT INTO rede_ips ({', '.join(colunas)}) VALUES ({', '.join('?' * len(colunas))})",  # noqa: S608
                                 [antigo[c] for c in colunas])
        _mexer(conn, r, por, estado='pendente', responsavel=None, iniciado_em=None, concluido_em=None, concluido_por=None,
               concluido_como=None, motivo=None, problema=None, antigo_cadastro=None)
        _evento(conn, mid, por, 'desfeito', motivo or 'Voltou para pendente.')
    return 'O item voltou para pendente.'


def marcar_extra(mid, d, por):
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        chave = str(d.get('extra') or '')
        if chave not in _json_col(r['extras_ativos'], []):
            raise rede.Erro('Item da lista não encontrado. Recarregue a tela.')
        extras = _json_col(r['extras'], {})
        feito = _sim(d.get('feito'))
        extras[chave] = {'feito': feito, 'por': por, 'em': _agora()}
        conn.execute('UPDATE rede_migracoes SET extras = ? WHERE id = ?', (json.dumps(extras), mid))
        _evento(conn, mid, por, 'extra', f"{'Feito' if feito else 'Desmarcado'}: {(MODELOS.get(r['modelo']) or {}).get('extras', {}).get(chave, chave)}")
    return None


def marcar_pc(mid, d, por):
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        pcs = _json_col(r['pcs'], [])
        oper = d.get('pc')
        if oper == 'adicionar':
            nome = rede._texto(d, 'nome', 60, True, 'o nome do PC')
            if len(pcs) >= 60:
                raise rede.Erro('Lista de PCs cheia (60).')
            if any(p['nome'].lower() == nome.lower() for p in pcs):
                raise rede.Erro(f'{nome} já está na lista.')
            pcs.append({'id': secrets.token_hex(4), 'nome': nome, 'feito': False, 'por': por, 'em': _agora()})
            texto = f'PC adicionado: {nome}'
        else:
            p = next((p for p in pcs if p['id'] == str(d.get('id') or '')), None)
            if not p:
                raise rede.Erro('PC não encontrado na lista (alguém pode ter removido). Recarregue a tela.')
            if oper == 'remover':
                pcs.remove(p)
                texto = f"PC removido: {p['nome']}"
            elif oper == 'feito':
                p.update(feito=_sim(d.get('feito')), por=por, em=_agora())
                texto = f"{p['nome']}: {'reinstalado' if p['feito'] else 'desmarcado'}"
            else:
                raise rede.Erro('Ação inválida.')
        conn.execute('UPDATE rede_migracoes SET pcs = ? WHERE id = ?', (json.dumps(pcs, ensure_ascii=False), mid))
        _evento(conn, mid, por, 'pc', texto)
    return None


ACOES = {'checar': checar, 'comecar': comecar, 'verificar': verificar, 'gravar_mac': gravar_mac,
         'conferir_local': conferir_local, 'problema': marcar_problema, 'desfazer': desfazer,
         'extra': marcar_extra, 'pc': marcar_pc}


def acao(mid, d, por):
    """Ações do modo em campo (operador). Devolve o texto para o aviso da tela (ou None)."""
    f = ACOES.get(d.get('acao'))
    if not f:
        raise rede.Erro('Ação inválida.')
    r = f(mid, d, por)
    return r[1] if isinstance(r, tuple) else r


def marcar_preparo(d, por):
    chave = d.get('item')
    if chave not in PREPARO:
        raise rede.Erro('Item inválido.')
    obs = rede._texto(d, 'obs', 300, rotulo='a observação', linhas=True)
    with rede._lock, _banco() as conn:
        linha = conn.execute("SELECT valor FROM rede_meta WHERE chave = 'campo_preparo'").fetchone()
        estado = _json_col(linha['valor'] if linha else None, {})
        estado[chave] = {'feito': _sim(d.get('feito')), 'por': por, 'em': _agora(), 'obs': obs}
        conn.execute("INSERT OR REPLACE INTO rede_meta VALUES ('campo_preparo', ?)", (json.dumps(estado, ensure_ascii=False),))


# ---------- cadastro (admin) ----------
def salvar(d, por):
    rd = rede.sub_rede()
    nome = rede._texto(d, 'nome', 60, True, 'o nome')
    local = rede._texto(d, 'local', 60, rotulo='o local')
    modelo = d.get('modelo') if d.get('modelo') in MODELOS else None
    if not modelo:
        raise rede.Erro('Escolha o modelo (ou "Outro aparelho").')
    novo = rede.normalizar_ip(d.get('ip_novo'), rd)
    antigo = rede.normalizar_ip(d['ip_antigo'], rd) if d.get('ip_antigo') not in (None, '') else None
    antigo_dhcp = _sim(d.get('antigo_dhcp'))
    if antigo is None and not antigo_dhcp:
        raise rede.Erro('Informe o IP atual do aparelho (ou marque que ele pega IP pelo DHCP).')
    if antigo == novo:
        raise rede.Erro('O IP novo é igual ao atual.')
    mac = rede.normalizar_mac(d.get('mac'))
    extras = [e for e in (d.get('extras_ativos') or []) if e in MODELOS[modelo]['extras']]
    mid = None
    if d.get('id') not in (None, ''):
        try:
            mid = int(d['id'])
        except (TypeError, ValueError):
            raise rede.Erro('Item inválido.') from None
    with rede._lock, _banco() as conn:
        f = rede.faixa_de(novo, rede.faixas(conn))
        if not f or f['tipo'] != 'fixo':
            raise rede.Erro(f"O IP novo ({rede.ip_txt(novo)}) precisa ficar numa faixa de IP fixo do plano.")
        outra = conn.execute('SELECT nome FROM rede_migracoes WHERE ip_novo = ? AND id IS NOT ?', (novo, mid)).fetchone()
        if outra:
            raise rede.Erro(f"{rede.ip_txt(novo)} já é o IP novo de \"{outra['nome']}\".")
        r = None
        if mid is not None:
            r = _carregar(conn, mid)
            _conferir_versao(r, d)
            if r['estado'] in CONCLUIDOS and r['ip_novo'] != novo:
                raise rede.Erro('Este item já foi concluído: desfaça antes de mudar o IP novo.')
        cad = conn.execute('SELECT * FROM rede_ips WHERE ip = ?', (novo,)).fetchone()
        if cad and cad['situacao'] == 'ativo' and cad['nome'] != nome and not (mac and cad['mac'] == mac):
            raise rede.Erro(f"{rede.ip_txt(novo)} está cadastrado como em uso por \"{cad['nome']}\".")
        if mac:
            dono = conn.execute('SELECT ip, nome FROM rede_ips WHERE mac = ? AND ip NOT IN (?, ?)',
                                (mac, novo, antigo if antigo is not None else -1)).fetchone()
            if dono:
                raise rede.Erro(f"O MAC {mac} já está em {rede.ip_txt(dono['ip'])} (\"{dono['nome']}\"). Um aparelho, um IP.")
        agora = _agora()
        valores = dict(nome=nome, local=local, modelo=modelo, ip_antigo=antigo, antigo_dhcp=1 if antigo_dhcp else 0,
                       ip_novo=novo, mac=mac, extras_ativos=json.dumps(extras))
        if r is None:
            cur = conn.execute('INSERT INTO rede_migracoes (nome, local, modelo, ip_antigo, antigo_dhcp, ip_novo, mac, extras_ativos, '
                               'criado_em, criado_por, alterado_em, alterado_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                               (*valores.values(), agora, por, agora, por))
            mid = cur.lastrowid
            _evento(conn, mid, por, 'criado', f'{nome}: {rede.ip_txt(antigo) if antigo is not None else "DHCP"} → {rede.ip_txt(novo)}')
        else:
            _mexer(conn, r, por, **valores)
            _evento(conn, mid, por, 'editado', f'{nome}: {rede.ip_txt(antigo) if antigo is not None else "DHCP"} → {rede.ip_txt(novo)}')
            if r['ip_novo'] != novo:  # o "a configurar" do IP antigo do plano sai junto
                conn.execute("DELETE FROM rede_ips WHERE ip = ? AND situacao = 'planejado' AND nome = ?", (r['ip_novo'], r['nome']))
        concluido = r is not None and r['estado'] in CONCLUIDOS
        if not concluido:  # o plano (rede_ips) mostra o IP novo como "a configurar"
            if cad:
                conn.execute("UPDATE rede_ips SET nome = ?, mac = COALESCE(?, mac), local = COALESCE(?, local), alterado_em = ?, "
                             'alterado_por = ? WHERE ip = ?', (nome, mac, local, agora, por, novo))
            else:
                conn.execute('INSERT INTO rede_ips (ip, nome, categoria, mac, metodo, situacao, local, obs, alterado_em, alterado_por) '
                             "VALUES (?, ?, ?, ?, 'aparelho', 'planejado', ?, ?, ?, ?)",
                             (novo, nome, MODELOS[modelo]['categoria'], mac, local, 'Migração de IP pelo painel.', agora, por))
    return mid


def remover(d, por):
    try:
        mid = int(d.get('id'))
    except (TypeError, ValueError):
        raise rede.Erro('Item inválido.') from None
    with rede._lock, _banco() as conn:
        r = _carregar(conn, mid)
        _conferir_versao(r, d)
        if r['estado'] not in CONCLUIDOS:
            conn.execute("DELETE FROM rede_ips WHERE ip = ? AND situacao = 'planejado' AND nome = ?", (r['ip_novo'], r['nome']))
        conn.execute('DELETE FROM rede_migracoes WHERE id = ?', (mid,))
        conn.execute('DELETE FROM rede_migracao_eventos WHERE migracao = ?', (mid,))


# ---------- PCs: script PowerShell ----------
def _ps(texto):
    return "'" + str(texto).replace("'", "''") + "'"


def powershell(mid):
    """Script para rodar no PC (PowerShell como administrador): troca a porta das filas da impressora para TCP/IP
    no IP novo. Mostra o que vai trocar e só troca depois do "S". Nada é executado pelo painel."""
    with _banco() as conn:
        r = _carregar(conn, mid)
    novo = rede.ip_txt(r['ip_novo'])
    antigo = rede.ip_txt(r['ip_antigo']) if r['ip_antigo'] is not None else ''
    nome = re.sub(r'[\x00-\x1f\x7f`]', '', r['nome'])
    linhas = [
        f'# {nome}: trocar a porta da impressora nos PCs para TCP/IP em {novo}.',
        '# Rodar no PC, no PowerShell aberto como administrador. Ele mostra as filas e só troca depois do "S".',
        '# Acha a fila pela porta antiga (IP ' + (antigo or 'desconhecido') + ') ou por porta WSD com o nome da impressora.',
        f'$IpNovo   = {_ps(novo)}',
        f'$IpAntigo = {_ps(antigo)}',
        f'$Nome     = {_ps(nome)}',
        '$Porta    = "IP_$IpNovo"',
        '$padraoIp = if ($IpAntigo) { "(^|[^0-9])$([regex]::Escape($IpAntigo))($|[^0-9])" } else { $null }',
        '$padraoNome = "*$([WildcardPattern]::Escape($Nome))*"',
        '$filas = @(Get-Printer | Where-Object {',
        '    ($padraoIp -and $_.PortName -match $padraoIp) -or ($_.PortName -like "WSD*" -and $_.Name -like $padraoNome)',
        '})',
        'if (-not $filas) {',
        '    Write-Host "Nenhuma fila desta impressora neste PC. Instale pela porta TCP/IP no IP $IpNovo." -ForegroundColor Yellow',
        '    Get-Printer | Format-Table Name, PortName, DriverName -AutoSize',
        '    return',
        '}',
        '$filas | Format-Table Name, PortName, DriverName -AutoSize',
        '$r = Read-Host "Trocar a porta destas filas para $Porta? (S/N)"',
        "if ($r -notmatch '^[sS]') { Write-Host 'Nada foi alterado.'; return }",
        'if (-not (Get-PrinterPort -Name $Porta -ErrorAction SilentlyContinue)) {',
        '    Add-PrinterPort -Name $Porta -PrinterHostAddress $IpNovo',
        '}',
        'foreach ($f in $filas) {',
        '    Set-Printer -Name $f.Name -PortName $Porta',
        '    Write-Host "OK: $($f.Name) -> $Porta" -ForegroundColor Green',
        '}',
        '# Para voltar: Set-Printer -Name "<fila>" -PortName "<porta antiga mostrada acima>"',
    ]
    return '\n'.join(linhas) + '\n'


# ---------- varredura automática ----------
def apos_varredura(resultado):
    """A varredura achou o MAC do item no IP novo: promove para "verificado" (inclusive o conferido no local)."""
    aparelhos = {e['ip']: e for e in resultado.get('aparelhos', [])}
    try:
        with rede._lock, _banco() as conn:
            for r in conn.execute("SELECT * FROM rede_migracoes WHERE estado != 'verificado' AND mac IS NOT NULL").fetchall():
                e = aparelhos.get(r['ip_novo']) or {}
                hp = e.get('hp') or {}
                if r['mac'] in (e.get('mac'), hp.get('mac_wifi')):
                    try:
                        _concluir(conn, r, 'varredura automática', 'varredura')
                    except rede.Erro as erro:  # ex.: MAC em outro cadastro; a tela mostra ao verificar
                        log.warning('Migração de IPs: %s não promovido: %s', r['nome'], erro)
    except Exception:  # noqa: BLE001 (nunca derruba a varredura)
        log.exception('Migração de IPs: falha ao conferir a varredura')


rede.AO_REGISTRAR.append(apos_varredura)
