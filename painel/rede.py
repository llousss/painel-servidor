"""Rede local (aba "Rede"): faixas de IP, IPs cadastrados e varredura feita pelo próprio servidor.

SQLite no painel.db (o mesmo de contas.py, que já entra no backup): tabelas
- rede_faixas: o plano de endereços (início/fim, para que serve, se é a faixa do DHCP);
- rede_ips: o que tem IP conhecido (nome, MAC, se o IP é fixo no aparelho ou reserva no DHCP);
- rede_vistos: quem respondeu em cada IP nas varreduras (para pegar dois aparelhos no mesmo IP);
- rede_ips_vistos: última vez que cada IP respondeu, mesmo sem MAC legível (atrás da ponte de rede), para o IP não voltar a
  ser oferecido como livre só porque uma varredura não o alcançou;
- rede_varreduras: o resultado das últimas varreduras.
Faixa com para_pcs = 1: de onde sai o IP fixo recomendado aos PCs no inventário (rede_inventario.py).

Banco vazio: carrega o plano inicial de <infra>\\rede-inicial.json (faixas e IPs já conhecidos).

servicos.json (opcional):
    "rede": {"sub_rede": "203.0.113.0/24", "gateway": "203.0.113.1", "dns": "203.0.113.1",
             "varrer_a_cada_min": 30}

Varredura (só leitura, nada é alterado nos aparelhos): ping em todos os IPs, tabela ARP do servidor, nome
NetBIOS (UDP 137, que também traz o MAC real de PCs Windows) e, nas impressoras (porta 9100), as páginas XML
da HP (modelo, nome, MAC e se o IP é fixo). Com um roteador no meio (a ponte de rede), o caminho cai e volta em segundos e leva
junto todos os aparelhos de trás dele: a varredura então tenta de novo, em passadas espaçadas (PASSADAS_EXTRAS), os IPs já
conhecidos que não responderam. Só os conhecidos: repetir a sub-rede inteira sobrecarrega a ponte de rede.
Sinais de problema:
- respostas com TTL diferentes no mesmo IP: dois aparelhos respondendo (conflito de IP);
- o mesmo MAC na ARP para vários IPs: um roteador no meio responde por eles (proxy ARP, ex.: uma ponte de rede);
- IP fixo dentro da faixa do DHCP, IP em uso sem cadastro numa faixa fixa, MAC diferente do cadastrado.
"""
import ipaddress
import json
import logging
import re
import secrets
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta

import config
import contas

log = logging.getLogger(__name__)

PADROES = {'sub_rede': '203.0.113.0/24', 'gateway': '203.0.113.1', 'dns': '203.0.113.1', 'varrer_a_cada_min': 30}
TIPOS_FAIXA = {'fixo': 'IP fixo', 'dhcp': 'DHCP', 'reservado': 'Reservado'}
# Laranja, vermelho e amarelo existem, mas o plano evita: no mapa eles se confundem com alerta e erro.
CORES = ('cinza', 'azul', 'verde', 'roxo', 'teal', 'rosa', 'indigo', 'oliva', 'laranja', 'vermelho', 'amarelo')
METODOS = {'aparelho': 'Fixo no aparelho', 'reserva': 'Reserva no DHCP'}
SITUACOES = {'ativo': 'Em uso', 'planejado': 'A configurar'}
CATEGORIAS = ('Impressora', 'Servidor', 'Rede', 'PC', 'Notebook', 'Câmera', 'Relógio de ponto', 'TV', 'Celular', 'Outro')
MANTER_VARREDURAS_MIN = 5  # além das dos últimos DIAS_CONFLITO dias (histórico do conflito que vai e volta)
DIAS_VISTOS = 90
DIAS_CONFLITO = 7
DIAS_SEM_MAC = 7  # IP visto sem MAC legível: por quantos dias não é oferecido como livre
PROXY_MIN_IPS = 3  # mesmo MAC na ARP para 3+ IPs = alguém responde por eles
PASSADAS_EXTRAS = (10, 15)  # s antes de cada nova tentativa nos IPs conhecidos calados, só com roteador no meio
# Prefixos de MAC conferidos (api.macvendors.com) nos aparelhos desta rede; o resto aparece sem fabricante.
FABRICANTES = {'30:8d:99': 'HP', '74:40:bb': 'Hon Hai (Wi-Fi de impressora HP)', '00:53:01': 'Roteador (exemplo)',
               '00:53:02': 'Access point (exemplo)', '00:53:03': 'Ponte de rede (exemplo)'}
RE_MAC = re.compile(r'^[0-9a-f]{12}$')
RE_TTL = re.compile(r'(\d{1,3}(?:\.\d{1,3}){3})\D[^\n]*?TTL=(\d+)', re.IGNORECASE)
RE_ARP = re.compile(r'(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})')

_lock = threading.Lock()
_varrendo = threading.Event()
_ultimo_erro = {'quando': None, 'erro': None}
_criados = set()
AO_REGISTRAR = []  # chamadas com o resultado depois de gravar cada varredura (ex.: rede_migracao)
# Outros módulos que reservam IPs fora de rede_ips (ex.: o IP planejado dos PCs em rede_inventario):
OCUPADOS = []      # f(conn) -> {ip: 'quem'}; entram no "próximo livre" das faixas
CONHECIDOS = []     # f(conn) -> [{'nome', 'mac', 'atual', 'planejado'}]: aparelhos cadastrados fora de rede_ips
AO_SALVAR_IP = []  # f(conn, ip, mac, nome): levanta Erro se o IP está reservado para outro aparelho
APOS_SALVAR_IP = []  # f(conn, antes, depois, por): leva nome e MAC novos às outras tabelas (antes = None se é novo)
FAIXAS_PCS_INICIAIS = ((53, 92), (98, 102))  # marcadas uma vez, quando a coluna para_pcs é criada


class Erro(Exception):
    """Erro de validação: a mensagem vai para a tela."""


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def cfg():
    return config.secao('rede', PADROES)


def sub_rede():
    try:
        rede = ipaddress.IPv4Network(str(cfg()['sub_rede']), strict=False)
    except ValueError:
        rede = ipaddress.IPv4Network(PADROES['sub_rede'])
    if rede.prefixlen < 24 or rede.prefixlen > 30:  # a tela desenha no máximo 256 endereços
        rede = ipaddress.IPv4Network(PADROES['sub_rede'])
    return rede


def hosts(rede=None):
    rede = rede or sub_rede()
    return [int(h) for h in rede.hosts()]


def ip_txt(n):
    return str(ipaddress.IPv4Address(n))


def normalizar_ip(valor, rede=None):
    """'29', '.134' ou '203.0.113.134' -> inteiro do IP, conferido dentro da sub-rede (sem rede/broadcast)."""
    rede = rede or sub_rede()
    texto = str(valor if valor is not None else '').strip().lstrip('.')
    if not texto:
        raise Erro('Informe o IP.')
    try:
        if re.fullmatch(r'\d{1,3}', texto):
            n = int(rede.network_address) + int(texto)
        else:
            n = int(ipaddress.IPv4Address(texto))
    except ValueError:
        raise Erro(f'IP inválido: {valor}') from None
    if n not in set(hosts(rede)):
        raise Erro(f'{ip_txt(n) if 0 <= n < 2 ** 32 else valor} fica fora da rede {rede} (ou é o endereço da rede/broadcast).')
    return n


def normalizar_mac(valor):
    """Aceita aa:bb:..., aa-bb-..., aabb.ccdd.eeff ou sem separador. Vazio -> None."""
    limpo = re.sub(r'[^0-9a-f]', '', str(valor or '').lower())
    if not limpo:
        return None
    if not RE_MAC.match(limpo):
        raise Erro(f'MAC inválido: {valor} (são 12 dígitos hexadecimais, ex.: 30:8d:99:aa:0a:01).')
    return ':'.join(limpo[i:i + 2] for i in range(0, 12, 2))


def fabricante(mac):
    if not mac:
        return None
    if int(mac[1], 16) & 2:  # bit "administrado localmente": MAC aleatório (privacidade do celular/notebook)
        return 'MAC aleatório (celular ou notebook)'
    return FABRICANTES.get(mac[:8])


# ---------- banco ----------
def conectar():
    arq = contas.caminho()
    conn = contas.conectar(arq)
    if str(arq) in _criados:
        return conn
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS rede_faixas (
            id INTEGER PRIMARY KEY AUTOINCREMENT, inicio INTEGER NOT NULL, fim INTEGER NOT NULL,
            nome TEXT NOT NULL, tipo TEXT NOT NULL, cor TEXT NOT NULL, obs TEXT,
            alterado_em TEXT, alterado_por TEXT, para_pcs INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS rede_ips (
            ip INTEGER PRIMARY KEY, nome TEXT NOT NULL, categoria TEXT, mac TEXT, metodo TEXT NOT NULL,
            situacao TEXT NOT NULL DEFAULT 'ativo', local TEXT, obs TEXT, alterado_em TEXT, alterado_por TEXT);
        CREATE TABLE IF NOT EXISTS rede_vistos (
            ip INTEGER NOT NULL, mac TEXT NOT NULL, nome TEXT, primeiro TEXT NOT NULL, ultimo TEXT NOT NULL,
            vezes INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (ip, mac));
        CREATE TABLE IF NOT EXISTS rede_ips_vistos (
            ip INTEGER PRIMARY KEY, primeiro TEXT NOT NULL, ultimo TEXT NOT NULL, vezes INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS rede_varreduras (
            id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT NOT NULL, por TEXT, segundos REAL,
            resultado TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rede_meta (chave TEXT PRIMARY KEY, valor TEXT);
    ''')
    with conn:
        colunas = {c['name'] for c in conn.execute('PRAGMA table_info(rede_faixas)')}
        if 'para_pcs' not in colunas:  # banco de antes do inventário: cria e marca as faixas de PCs uma vez só
            conn.execute('ALTER TABLE rede_faixas ADD COLUMN para_pcs INTEGER NOT NULL DEFAULT 0')
            base = int(sub_rede().network_address)
            for ini, fim in FAIXAS_PCS_INICIAIS:
                conn.execute("UPDATE rede_faixas SET para_pcs = 1 WHERE inicio = ? AND fim = ? AND tipo = 'fixo'",
                             (base + ini, base + fim))
        if conn.execute("SELECT 1 FROM rede_meta WHERE chave = 'plano_inicial'").fetchone() is None:
            _carregar_inicial(conn)
            conn.execute("INSERT INTO rede_meta VALUES ('plano_inicial', ?)", (_agora(),))
    _criados.add(str(arq))
    return conn


@contextmanager
def _banco():
    """Conexão com commit no fim (rollback se der erro) e sempre fechada."""
    conn = conectar()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _carregar_inicial(conn):
    """Plano inicial (rede-inicial.json), só uma vez e só se as tabelas estão vazias."""
    if conn.execute('SELECT 1 FROM rede_faixas LIMIT 1').fetchone() or conn.execute('SELECT 1 FROM rede_ips LIMIT 1').fetchone():
        return
    dados = config.ler_json(config.INFRA_DIR / 'rede-inicial.json', {})
    rede = sub_rede()
    base = int(rede.network_address)
    agora = _agora()
    for f in dados.get('faixas') or []:
        try:
            ini, fim = base + int(f['inicio']), base + int(f['fim'])
        except (KeyError, TypeError, ValueError):
            continue
        tipo = f.get('tipo') if f.get('tipo') in TIPOS_FAIXA else 'fixo'
        conn.execute('INSERT INTO rede_faixas (inicio, fim, nome, tipo, cor, obs, alterado_em, alterado_por, para_pcs) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (ini, fim, str(f.get('nome') or 'Faixa'), tipo, f.get('cor') if f.get('cor') in CORES else 'cinza',
                      f.get('obs'), agora, 'plano inicial', 1 if f.get('para_pcs') and tipo == 'fixo' else 0))
    for i in dados.get('ips') or []:
        try:
            ip = base + int(i['ip'])
            mac = normalizar_mac(i.get('mac'))
        except (KeyError, TypeError, ValueError, Erro):
            continue
        conn.execute('INSERT OR IGNORE INTO rede_ips (ip, nome, categoria, mac, metodo, situacao, local, obs, alterado_em, '
                     'alterado_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (ip, str(i.get('nome') or ip_txt(ip)), i.get('categoria'), mac,
                      i.get('metodo') if i.get('metodo') in METODOS else 'aparelho',
                      i.get('situacao') if i.get('situacao') in SITUACOES else 'ativo', i.get('local'), i.get('obs'),
                      agora, 'plano inicial'))


def _faixa_dict(r):
    return {'id': r['id'], 'inicio': r['inicio'], 'fim': r['fim'], 'nome': r['nome'], 'tipo': r['tipo'],
            'cor': r['cor'], 'obs': r['obs'] or '', 'alterado_em': r['alterado_em'], 'alterado_por': r['alterado_por'],
            'para_pcs': bool(r['para_pcs'])}


def _ip_dict(r):
    return {'ip': r['ip'], 'nome': r['nome'], 'categoria': r['categoria'] or '', 'mac': r['mac'] or '',
            'metodo': r['metodo'], 'situacao': r['situacao'], 'local': r['local'] or '', 'obs': r['obs'] or '',
            'alterado_em': r['alterado_em'], 'alterado_por': r['alterado_por']}


def faixas(conn=None):
    if conn is None:
        with _banco() as c:
            return faixas(c)
    return [_faixa_dict(r) for r in conn.execute('SELECT * FROM rede_faixas ORDER BY inicio')]


def ips(conn=None):
    if conn is None:
        with _banco() as c:
            return ips(c)
    return [_ip_dict(r) for r in conn.execute('SELECT * FROM rede_ips ORDER BY ip')]


def _texto(d, chave, maximo, obrigatorio=False, rotulo=None, linhas=False):
    v = str(d.get(chave) or '').strip()
    if re.search(r'[\x00-\x08\x0b-\x1f\x7f]' if linhas else r'[\x00-\x1f\x7f]', v):
        raise Erro(f'{(rotulo or chave).capitalize()}: tire quebras de linha e caracteres de controle.')
    if obrigatorio and not v:
        raise Erro(f'Informe {rotulo or chave}.')
    if len(v) > maximo:
        raise Erro(f'{(rotulo or chave).capitalize()}: no máximo {maximo} caracteres.')
    return v or None


def _id_faixa(valor, opcional=False):
    if opcional and valor in (None, ''):
        return None
    try:
        return int(valor)
    except (TypeError, ValueError):
        raise Erro('Faixa inválida.') from None


def salvar_faixa(d, por):
    rede = sub_rede()
    ini, fim = normalizar_ip(d.get('inicio'), rede), normalizar_ip(d.get('fim'), rede)
    if ini > fim:
        ini, fim = fim, ini
    nome = _texto(d, 'nome', 60, True, 'o nome da faixa')
    tipo = d.get('tipo') if d.get('tipo') in TIPOS_FAIXA else None
    if not tipo:
        raise Erro('Tipo de faixa inválido.')
    cor = d.get('cor') if d.get('cor') in CORES else 'cinza'
    obs = _texto(d, 'obs', 300, rotulo='a observação')
    # sem a chave (tela antiga no cache): mantém o que a faixa já tinha
    para_pcs = None if 'para_pcs' not in d else (d.get('para_pcs') is True or
                                                  str(d.get('para_pcs')).lower() in ('1', 'true', 'sim', 'on'))
    if para_pcs and tipo != 'fixo':
        raise Erro('Só uma faixa de IP fixo pode ser faixa de PCs.')
    fid = _id_faixa(d.get('id'), opcional=True)
    with _lock, _banco() as conn:
        if fid is not None and not conn.execute('SELECT 1 FROM rede_faixas WHERE id = ?', (fid,)).fetchone():
            raise Erro('Faixa não encontrada (alguém pode ter removido). Recarregue a tela.')
        outra = conn.execute('SELECT nome, inicio, fim FROM rede_faixas WHERE inicio <= ? AND fim >= ? AND id IS NOT ?',
                             (fim, ini, fid)).fetchone()
        if outra:
            raise Erro(f"Encosta na faixa \"{outra['nome']}\" ({ip_txt(outra['inicio'])} a {ip_txt(outra['fim'])}). "
                       'Ajuste uma das duas antes.')
        if para_pcs is None:
            antes = conn.execute('SELECT para_pcs FROM rede_faixas WHERE id = ?', (fid,)).fetchone() if fid is not None else None
            para_pcs = bool(antes and antes['para_pcs']) and tipo == 'fixo'
        if fid is None:
            conn.execute('INSERT INTO rede_faixas (inicio, fim, nome, tipo, cor, obs, alterado_em, alterado_por, para_pcs) '
                         'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', (ini, fim, nome, tipo, cor, obs, _agora(), por, int(para_pcs)))
        else:
            conn.execute('UPDATE rede_faixas SET inicio = ?, fim = ?, nome = ?, tipo = ?, cor = ?, obs = ?, alterado_em = ?, '
                         'alterado_por = ?, para_pcs = ? WHERE id = ?',
                         (ini, fim, nome, tipo, cor, obs, _agora(), por, int(para_pcs), fid))


def remover_faixa(fid):
    fid = _id_faixa(fid)
    with _lock, _banco() as conn:
        if not conn.execute('DELETE FROM rede_faixas WHERE id = ?', (fid,)).rowcount:
            raise Erro('Faixa não encontrada.')


def salvar_ip(d, por):
    rede = sub_rede()
    ip = normalizar_ip(d.get('ip'), rede)
    antigo = normalizar_ip(d['ip_antigo'], rede) if d.get('ip_antigo') not in (None, '') else None
    nome = _texto(d, 'nome', 60, True, 'o nome')
    categoria = _texto(d, 'categoria', 30, rotulo='a categoria')
    mac = normalizar_mac(d.get('mac'))
    metodo = d.get('metodo') if d.get('metodo') in METODOS else None
    if not metodo:
        raise Erro('Escolha se o IP é fixo no aparelho ou reserva no DHCP.')
    if metodo == 'reserva' and not mac:
        raise Erro('Reserva no DHCP precisa do MAC do aparelho.')
    situacao = d.get('situacao') if d.get('situacao') in SITUACOES else 'ativo'
    local = _texto(d, 'local', 60, rotulo='o local')
    obs = _texto(d, 'obs', 500, rotulo='a observação', linhas=True)
    with _lock, _banco() as conn:
        if antigo is not None and antigo != ip:
            if not conn.execute('SELECT 1 FROM rede_ips WHERE ip = ?', (antigo,)).fetchone():
                raise Erro(f'{ip_txt(antigo)} não está mais cadastrado. Recarregue a tela.')
        alvo = antigo if antigo is not None else ip
        ocupado = conn.execute('SELECT nome FROM rede_ips WHERE ip = ?', (ip,)).fetchone()
        if ocupado and ip != alvo:
            raise Erro(f"{ip_txt(ip)} já está cadastrado para \"{ocupado['nome']}\".")
        if ocupado and antigo is None:
            raise Erro(f"{ip_txt(ip)} já está cadastrado para \"{ocupado['nome']}\". Use \"Editar\" nele.")
        if mac:
            dono = conn.execute('SELECT ip, nome FROM rede_ips WHERE mac = ? AND ip != ?', (mac, alvo)).fetchone()
            if dono:
                raise Erro(f"O MAC {mac} já está em {ip_txt(dono['ip'])} (\"{dono['nome']}\"). Um aparelho, um IP.")
        for f in AO_SALVAR_IP:
            f(conn, ip, mac, nome)
        antes = conn.execute('SELECT * FROM rede_ips WHERE ip = ?', (alvo,)).fetchone()
        if antigo is not None:
            conn.execute('DELETE FROM rede_ips WHERE ip = ?', (antigo,))
        conn.execute('INSERT OR REPLACE INTO rede_ips (ip, nome, categoria, mac, metodo, situacao, local, obs, alterado_em, '
                     'alterado_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (ip, nome, categoria, mac, metodo, situacao, local, obs, _agora(), por))
        for f in APOS_SALVAR_IP:
            f(conn, antes, {'ip': ip, 'nome': nome, 'mac': mac}, por)
    return ip


def remover_ip(valor):
    ip = normalizar_ip(valor)
    with _lock, _banco() as conn:
        if not conn.execute('DELETE FROM rede_ips WHERE ip = ?', (ip,)).rowcount:
            raise Erro(f'{ip_txt(ip)} não está cadastrado.')


# ---------- varredura ----------
def _rodar(args, timeout):
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0)
        return r.stdout.decode('latin-1', errors='replace')  # só números interessam (o texto vem no idioma do Windows)
    except (OSError, subprocess.TimeoutExpired):
        return ''


def ttls_do_ping(saida, ip):
    """TTLs das respostas que vieram do próprio IP (ignora "Host de destino inacessível" do gateway)."""
    return [int(t) for origem, t in RE_TTL.findall(saida) if origem == ip]


def pingar(ip, vezes=1, espera_ms=800):
    if sys.platform == 'win32':
        args = ['ping', '-n', str(vezes), '-w', str(espera_ms), ip]
    else:
        args = ['ping', '-c', str(vezes), '-W', str(max(1, espera_ms // 1000)), ip]
    return ttls_do_ping(_rodar(args, timeout=vezes * (espera_ms / 1000 + 1.5) + 3), ip)


def ler_arp(saida, rede):
    """{ip: mac} da saída do "arp -a", só da sub-rede (sem broadcast/multicast/incompletos)."""
    r = {}
    for ip, mac in RE_ARP.findall(saida):
        try:
            n = int(ipaddress.IPv4Address(ip))
        except ValueError:
            continue
        mac = normalizar_mac(mac)
        if ipaddress.IPv4Address(n) not in rede or n in (int(rede.network_address), int(rede.broadcast_address)):
            continue
        if mac in ('ff:ff:ff:ff:ff:ff', '00:00:00:00:00:00'):
            continue
        r[n] = mac
    return r


def _pacote_nbstat():
    nome = b'CK' + b'A' * 30  # "*" codificado (consulta de status do nó NetBIOS)
    return struct.pack('>HHHHHH', secrets.randbits(16), 0, 1, 0, 0, 0) + b'\x20' + nome + b'\x00' + struct.pack('>HH', 0x21, 1)


def ler_nbstat(dados):
    """Resposta NBSTAT -> {'nome', 'grupo', 'mac'} (mac None quando o aparelho manda zeros)."""
    i = 12
    while True:  # nome da pergunta repetido na resposta (rótulos ou ponteiro de compressão)
        tam = dados[i]
        if tam == 0:
            i += 1
            break
        if tam & 0xC0 == 0xC0:
            i += 2
            break
        i += tam + 1
    i += 2 + 2 + 4 + 2  # tipo, classe, TTL, tamanho
    n = dados[i]
    i += 1
    nome = grupo = None
    for _ in range(n):
        bruto = dados[i:i + 15].decode('latin-1').rstrip(' \x00')
        sufixo, flags = dados[i + 15], struct.unpack('>H', dados[i + 16:i + 18])[0]
        if sufixo == 0x00:
            if flags & 0x8000:
                grupo = grupo or bruto
            else:
                nome = nome or bruto
        i += 18
    mac_bytes = dados[i:i + 6]
    mac = ':'.join(f'{b:02x}' for b in mac_bytes) if len(mac_bytes) == 6 and any(mac_bytes) else None
    return {'nome': nome, 'grupo': grupo, 'mac': mac}


def nbstat(ip, timeout=1.0):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(_pacote_nbstat(), (ip, 137))
            dados, _ = s.recvfrom(2048)
        return ler_nbstat(dados)
    except (OSError, IndexError, struct.error):
        return None


def porta_aberta(ip, porta, timeout=1.0):
    try:
        with socket.create_connection((ip, porta), timeout=timeout):
            return True
    except OSError:
        return False


def _get(url, timeout=4):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # certificado autoassinado das impressoras
    with urllib.request.urlopen(url, timeout=timeout, context=ctx) as r:  # noqa: S310 (IP da própria rede)
        return r.read(256 * 1024).decode('utf-8', errors='replace')


def _xml(texto, tag):
    m = re.search(rf'<[\w]+:{tag}>([^<]*)<', texto or '')
    return m.group(1).strip() if m else None


def ler_hp(adapters, ioconfig, produto, protocolos):
    """Páginas XML (LEDM) das impressoras HP -> modelo, nome, MACs, IP fixo/DHCP, Wi-Fi ligado."""
    r = {'modelo': _xml(produto, 'MakeAndModel'), 'nome': _xml(ioconfig, 'Hostname'),
         'metodo_ip': _xml(protocolos, 'ConfigMethod'), 'mac_cabo': None, 'mac_wifi': None, 'wifi_conectado': False}
    for bloco in re.findall(r'<io:HardwareConfig>(.*?)</io:HardwareConfig>', adapters or '', re.S):
        nome, mac = _xml(bloco, 'Name'), _xml(bloco, 'MacAddress')
        conectado = (_xml(bloco, 'IsConnected') or '').lower() == 'true'
        try:
            mac = normalizar_mac(mac)
        except Erro:
            mac = None
        if nome == 'eth0':
            r['mac_cabo'] = mac
            r['cabo_conectado'] = conectado
        elif nome == 'wifi0':
            r['mac_wifi'] = mac
            r['wifi_conectado'] = conectado
    return r


def consultar_hp(ip):
    for base in (f'https://{ip}', f'http://{ip}'):
        try:
            produto = _get(base + '/DevMgmt/ProductConfigDyn.xml')
        except Exception:  # noqa: BLE001 (impressora de outra marca, dormindo ou sem HTTPS)
            continue
        partes = {}
        for chave, caminho in (('adapters', '/IoMgmt/Adapters'), ('ioconfig', '/IoMgmt/IoConfig.xml'),
                               ('protocolos', '/IoMgmt/Adapters/eth0/Protocols')):
            try:
                partes[chave] = _get(base + caminho)
            except Exception:  # noqa: BLE001
                partes[chave] = ''
        return ler_hp(partes['adapters'], partes['ioconfig'], produto, partes['protocolos'])
    return None


def familia_ttl(ttl):
    return 64 if ttl <= 64 else 128 if ttl <= 128 else 255


def palpite(e):
    """Tipo provável do aparelho, só para ajudar a cadastrar."""
    if e.get('hp') or e.get('impressora'):
        return 'Impressora'
    if e.get('netbios'):
        return 'PC'
    fab = fabricante(e.get('mac'))
    if fab and fab.startswith(('Roteador', 'Access point', 'Ponte de rede')):
        return 'Rede'
    if fab and fab.startswith('MAC aleatório'):
        return 'Celular'
    if e.get('ttls'):
        return {64: 'Celular/Linux', 128: 'PC', 255: 'Equipamento de rede'}[familia_ttl(e['ttls'][0])]
    return None


def _ips_locais():
    try:
        return {int(ipaddress.IPv4Address(a)) for a in socket.gethostbyname_ex(socket.gethostname())[2]}
    except (OSError, ValueError):
        return set()


def _salto(ttls):
    """A resposta passou por um roteador? (o TTL chega 1 ou 2 abaixo do valor de saída: 64, 128 ou 255)"""
    return bool(ttls) and 1 <= familia_ttl(ttls[0]) - ttls[0] <= 2


def _macs_de_proxy(arp, ttls):
    """MACs que respondem por outros: 3+ IPs com o mesmo MAC ou, com 2, um deles a um salto de distância (o roteador
    com dois endereços responde os dois sem salto). {mac: [ips]}"""
    por_mac = {}
    for ip, mac in arp.items():
        por_mac.setdefault(mac, []).append(ip)
    return {m: v for m, v in por_mac.items()
            if len(v) >= PROXY_MIN_IPS or (len(v) == 2 and any(_salto(ttls.get(n)) for n in v))}


def varrer(rede=None, trabalhadores=64, conhecidos=()):
    """Varre a sub-rede e devolve a lista de aparelhos que responderam (ou apareceram na ARP). `conhecidos`: IPs que já
    responderam ou estão cadastrados; com um roteador no meio, só eles são tentados de novo."""
    rede = rede or sub_rede()
    todos = hosts(rede)
    with ThreadPoolExecutor(trabalhadores) as ex:
        primeira = dict(zip(todos, ex.map(lambda n: pingar(ip_txt(n), 1), todos)))
    # Segunda chance, com menos de uma vez: um roteador no meio (proxy ARP) perde o primeiro pacote quando
    # chegam muitos juntos, e aparelho que acordou do repouso demora a responder.
    def repetir_calados(quais, trabalhadores):
        calados = [n for n in quais if not primeira.get(n)]
        with ThreadPoolExecutor(trabalhadores) as ex:
            primeira.update(zip(calados, ex.map(lambda n: pingar(ip_txt(n), 1, 1200), calados)))

    repetir_calados(todos, max(4, trabalhadores // 4))
    arp = ler_arp(_rodar(['arp', '-a'], timeout=20), rede)
    if any(_salto(t) for t in primeira.values()) or _macs_de_proxy(arp, primeira):
        for espera in PASSADAS_EXTRAS:
            time.sleep(espera)
            repetir_calados(sorted(set(conhecidos) & set(todos)), 8)
            arp.update(ler_arp(_rodar(['arp', '-a'], timeout=20), rede))
    locais = _ips_locais()
    vivos = sorted({n for n, t in primeira.items() if t} | set(arp) | (locais & set(todos)))

    def detalhar(n):
        ip = ip_txt(n)
        ttls = list(primeira.get(n) or [])
        if ttls:
            ttls += pingar(ip, 6, 700)  # mais respostas: um segundo aparelho no mesmo IP aparece com outro TTL
        e = {'ip': n, 'ttls': ttls, 'responde_ping': bool(ttls), 'mac_arp': arp.get(n), 'servidor': n in locais}
        nb = nbstat(ip)
        if nb:
            e['netbios'] = nb
        if any(porta_aberta(ip, p, 1.5) for p in (9100, 9100, 515, 631)):
            e['impressora'] = True
        if e.get('impressora') or (ttls and familia_ttl(ttls[0]) == 255):  # HP responde ping com TTL 255
            hp = consultar_hp(ip)
            if hp and (hp.get('modelo') or hp.get('mac_cabo')):
                e['hp'] = hp
                e['impressora'] = True
        return e

    with ThreadPoolExecutor(32) as ex:
        lista = list(ex.map(detalhar, vivos))
    return analisar_varredura(lista)


def analisar_varredura(lista):
    """Completa cada aparelho com MAC real, nome, fabricante, saltos e o aviso de proxy ARP."""
    proxies = _macs_de_proxy({e['ip']: e['mac_arp'] for e in lista if e.get('mac_arp')},
                             {e['ip']: e.get('ttls') for e in lista})
    # IP que só aparece na ARP com o MAC do proxy (sem ping, NetBIOS nem impressora): o proxy pode responder
    # ARP por endereços que nem existem; não conta como aparelho.
    lista = [e for e in lista if not (e.get('mac_arp') in proxies and not e.get('ttls') and not e.get('netbios')
                                       and not e.get('impressora'))]
    proprio = {}  # IP do próprio aparelho que faz o proxy: responde sem salto (TTL cheio: 64/128/255)
    for e in lista:
        t = e.get('ttls') or []
        if e.get('mac_arp') in proxies and t and t[0] in (64, 128, 255):
            proprio.setdefault(e['mac_arp'], e['ip'])
    proxies = {m: [n for n in v if any(e['ip'] == n for e in lista) and n != proprio.get(m)] for m, v in proxies.items()}
    for e in lista:
        nb, hp = e.get('netbios') or {}, e.get('hp') or {}
        proxy = e.get('mac_arp') in proxies and proprio.get(e['mac_arp']) != e['ip']
        e['mac_proxy'] = proxy
        # MAC de verdade: o que o próprio aparelho informa (HP/NetBIOS) vale mais que a ARP de um proxy.
        e['mac'] = hp.get('mac_cabo') or nb.get('mac') or (None if proxy else e.get('mac_arp'))
        e['nome'] = hp.get('nome') or nb.get('nome')
        e['fabricante'] = fabricante(e['mac'])
        ttls = e.get('ttls') or []
        e['ttls_distintos'] = sorted(set(ttls))
        e['saltos'] = (familia_ttl(ttls[0]) - ttls[0]) if ttls and len(set(ttls)) == 1 else None
        e['tipo'] = palpite(e)
    return {'aparelhos': lista,
            'proxies': [{'mac': m, 'fabricante': fabricante(m), 'ip_proprio': proprio.get(m), 'ips': v}
                        for m, v in sorted(proxies.items()) if v]}


def registrar_varredura(resultado, por, segundos):
    agora = _agora()
    with _lock, _banco() as conn:
        conn.execute('INSERT INTO rede_varreduras (quando, por, segundos, resultado) VALUES (?, ?, ?, ?)',
                     (agora, por, round(segundos, 1), json.dumps(resultado, ensure_ascii=False)))
        limite_v = (datetime.now() - timedelta(days=DIAS_CONFLITO)).isoformat(timespec='seconds')
        conn.execute('DELETE FROM rede_varreduras WHERE quando < ? AND id NOT IN '
                     '(SELECT id FROM rede_varreduras ORDER BY id DESC LIMIT ?)', (limite_v, MANTER_VARREDURAS_MIN))
        for e in resultado['aparelhos']:
            conn.execute('INSERT INTO rede_ips_vistos (ip, primeiro, ultimo) VALUES (?, ?, ?) '
                         'ON CONFLICT (ip) DO UPDATE SET ultimo = excluded.ultimo, vezes = vezes + 1',
                         (e['ip'], agora, agora))
            if not e.get('mac'):
                continue
            conn.execute('INSERT INTO rede_vistos (ip, mac, nome, primeiro, ultimo) VALUES (?, ?, ?, ?, ?) '
                         'ON CONFLICT (ip, mac) DO UPDATE SET ultimo = excluded.ultimo, vezes = vezes + 1, '
                         'nome = COALESCE(excluded.nome, nome)', (e['ip'], e['mac'], e.get('nome'), agora, agora))
        limite = (datetime.now() - timedelta(days=DIAS_VISTOS)).isoformat(timespec='seconds')
        conn.execute('DELETE FROM rede_vistos WHERE ultimo < ?', (limite,))
        conn.execute('DELETE FROM rede_ips_vistos WHERE ultimo < ?', (limite,))
    for f in AO_REGISTRAR:
        try:
            f(resultado)
        except Exception:  # noqa: BLE001 (quem escuta nunca derruba a varredura)
            log.exception('Falha ao processar a varredura em %s', getattr(f, '__name__', f))


def varrendo():
    return _varrendo.is_set()


def _reservar():
    with _lock:
        if _varrendo.is_set():
            return False
        _varrendo.set()
        return True


def _executar(por):
    """Roda a varredura já reservada (_reservar) e libera no fim; a falha fica para a tela."""
    try:
        inicio = time.monotonic()
        resultado = varrer(conhecidos=_conhecidos())
        registrar_varredura(resultado, por, time.monotonic() - inicio)
        _ultimo_erro.update(quando=None, erro=None)
        log.info('Varredura da rede: %d aparelho(s) em %.0fs', len(resultado['aparelhos']), time.monotonic() - inicio)
    except Exception as e:  # noqa: BLE001
        _ultimo_erro.update(quando=_agora(), erro=f'{type(e).__name__}: {e}'[:300])
        log.exception('Falha na varredura da rede')
    finally:
        _varrendo.clear()


def varrer_e_registrar(por):
    """Uma varredura por vez. Devolve False se já havia outra rodando."""
    if not _reservar():
        return False
    _executar(por)
    return True


def varrer_em_segundo_plano(por):
    if not _reservar():  # reservado antes de responder: a rota nunca diz "iniciada" sem ter iniciado
        return False
    threading.Thread(target=_executar, args=(por,), name='rede-varredura', daemon=True).start()
    return True


ESPERA_APOS_ERRO = 60  # s até a próxima volta quando o servicos.json não pôde ser lido


def _volta_da_agenda():
    """Uma volta da varredura automática: varre se estiver ligada e devolve quantos segundos dormir.
    Nunca levanta: um servicos.json meio gravado (JSONDecodeError) ou sumido por um instante na troca
    mataria a thread, e a varredura automática pararia até reiniciar o painel."""
    try:
        minutos = cfg()['varrer_a_cada_min']
    except Exception as e:  # noqa: BLE001
        log.warning('Varredura automática: não consegui ler o servicos.json (%s: %s); tento de novo em %d s',
                    type(e).__name__, e, ESPERA_APOS_ERRO)
        return ESPERA_APOS_ERRO
    if not minutos or minutos <= 0:
        return 600
    try:
        varrer_e_registrar('automática')
    except Exception:  # noqa: BLE001 (_executar já trata; isto é só a rede de segurança da thread)
        log.exception('Falha inesperada na varredura automática')
    return max(5, minutos) * 60


def iniciar():
    """Varredura automática a cada rede.varrer_a_cada_min (0 desliga)."""
    def loop():
        time.sleep(120)
        while True:
            time.sleep(_volta_da_agenda())

    threading.Thread(target=loop, name='rede-agenda', daemon=True).start()


# ---------- situação (o que a tela mostra) ----------
def _ultima_varredura(conn):
    r = conn.execute('SELECT * FROM rede_varreduras ORDER BY id DESC LIMIT 1').fetchone()
    if not r:
        return None
    return {'quando': r['quando'], 'por': r['por'], 'segundos': r['segundos'], **json.loads(r['resultado'])}


def _vistos_recentes(conn, dias):
    limite = (datetime.now() - timedelta(days=dias)).isoformat(timespec='seconds')
    r = {}
    for v in conn.execute('SELECT * FROM rede_vistos WHERE ultimo >= ? ORDER BY ultimo DESC', (limite,)):
        r.setdefault(v['ip'], []).append({'mac': v['mac'], 'nome': v['nome'], 'primeiro': v['primeiro'],
                                          'ultimo': v['ultimo'], 'vezes': v['vezes'], 'fabricante': fabricante(v['mac'])})
    return r


def ips_vistos(conn, horas):
    """{ip: última vez} de tudo o que respondeu nas últimas `horas`, com ou sem MAC legível."""
    limite = (datetime.now() - timedelta(hours=horas)).isoformat(timespec='seconds')
    return {r['ip']: r['ultimo'] for r in conn.execute('SELECT ip, ultimo FROM rede_ips_vistos WHERE ultimo >= ?', (limite,))}


def _conhecidos():
    """IPs cadastrados (aqui ou no inventário, inclusive o reservado) ou que responderam nos últimos DIAS_SEM_MAC dias."""
    with _banco() as conn:
        inventario = {ip for d in conhecidos_fora(conn) for ip in (d['atual'], d['planejado']) if ip is not None}
        return set(ips_vistos(conn, 24 * DIAS_SEM_MAC)) | {r['ip'] for r in conn.execute('SELECT ip FROM rede_ips')} | inventario


def faixa_de(ip, lista):
    return next((f for f in lista if f['inicio'] <= ip <= f['fim']), None)


def _conhecido(ip, e, conhecidos):
    """O aparelho do inventário que respondeu neste IP: pelo MAC; sem MAC, pelo nome; sem os dois, pelo endereço."""
    if e.get('mac'):
        dono = next((d for d in conhecidos if d['mac'] == e['mac']), None)
        if dono:
            return dono
    if e.get('nome'):
        nome = e['nome'].strip().casefold()
        return next((d for d in conhecidos if d['nome'].strip().casefold() == nome and not (e.get('mac') and d['mac'])), None)
    if e.get('mac'):
        return None
    return next((d for d in conhecidos if ip in (d['atual'], d['planejado'])), None)


def calcular_alertas(lista_faixas, lista_ips, varredura, vistos, ttls_hist=None, conhecidos=()):
    """Alertas por IP e gerais. Cada um: {'ip'|None, 'nivel': erro|alerta, 'tipo', 'texto', 'acao'}.
    `conhecidos`: aparelhos do inventário (CONHECIDOS), que têm cadastro mesmo sem linha em rede_ips."""
    alertas = []
    cad = {i['ip']: i for i in lista_ips}
    aparelhos = {e['ip']: e for e in (varredura or {}).get('aparelhos', [])}
    proxies_mac = {p['mac'] for p in (varredura or {}).get('proxies', [])}

    def add(ip, nivel, tipo, texto, acao='ver'):
        alertas.append({'ip': ip, 'nivel': nivel, 'tipo': tipo, 'texto': texto, 'acao': acao})

    for p in (varredura or {}).get('proxies', []):
        quem = f" ({p['fabricante']})" if p.get('fabricante') else ''
        dono = f" ({ip_txt(p['ip_proprio'])})" if p.get('ip_proprio') else ''
        add(None, 'erro', 'proxy_arp',
            f"O aparelho {p['mac']}{quem}{dono} responde na rede por {len(p['ips'])} IPs "
            f"({', '.join(ip_txt(n) for n in p['ips'][:8])}{'…' if len(p['ips']) > 8 else ''}). Há um roteador no "
            'meio da rede: os aparelhos atrás dele não são achados pela busca automática (HP Smart, WSD) e caem às vezes. '
            'O servidor só chega a eles por esse caminho, então a varredura pode vir incompleta. Para resolver: ligar o '
            'servidor e esses aparelhos no switch da LAN do roteador, e não na ponte de rede.',
            acao='nenhuma')

    for ip, ttls in (ttls_hist or {}).items():
        if len(ttls) > 1 and len(set((aparelhos.get(ip) or {}).get('ttls_distintos') or [])) <= 1:
            add(ip, 'erro', 'conflito_ttl',
                f"Nos últimos {DIAS_CONFLITO} dias este IP respondeu como aparelhos de tipos diferentes (TTL base "
                f"{' e '.join(map(str, sorted(ttls)))}): dois aparelhos "
                'diferentes usaram o endereço (conflito de IP, que vai e volta).')
    for ip, e in aparelhos.items():
        i = cad.get(ip)
        f = faixa_de(ip, lista_faixas)
        if len(e.get('ttls_distintos') or []) > 1:
            add(ip, 'erro', 'conflito_ttl',
                f"Duas respostas diferentes no mesmo IP (TTL {' e '.join(map(str, e['ttls_distintos']))}): "
                'provável conflito de IP, com outro aparelho usando este endereço.')
        if i:
            quem = f"{e['mac']}{' (' + e['nome'] + ')' if e.get('nome') else ''}" if e.get('mac') else (e.get('nome') or 'outro aparelho')
            if i['situacao'] == 'planejado':
                if not i['mac'] or e.get('mac') != i['mac']:
                    add(ip, 'alerta', 'planejado_ocupado',
                        f'Reservado para um aparelho a configurar, mas hoje em uso por {quem}. Libere o IP (tire-o da faixa do '
                        'DHCP ou mude o aparelho) antes de configurar.')
            elif i['mac'] and e.get('mac') and e['mac'] != i['mac']:
                add(ip, 'erro', 'mac_diferente', f"Quem respondeu foi outro aparelho: MAC {quem}, cadastrado {i['mac']}.")
        elif f is None or f['tipo'] != 'dhcp':
            dono = _conhecido(ip, e, conhecidos)
            reservado = next((d for d in conhecidos if d['planejado'] == ip), None)
            if dono and reservado and reservado is not dono:
                add(ip, 'alerta', 'planejado_ocupado', f"Reservado para {reservado['nome']}, mas hoje em uso por {dono['nome']}.")
            elif not dono and not e.get('servidor'):
                onde = f"na faixa \"{f['nome']}\"" if f else 'fora das faixas'
                nome = f" ({e['nome']})" if e.get('nome') else ''
                add(ip, 'alerta', 'sem_cadastro', f'Em uso {onde} sem cadastro{nome}.', acao='cadastrar')

    # Aparelho cadastrado que respondeu em outro IP (pelo MAC real: analisar_varredura já descarta o do proxy).
    onde_mac = {e['mac']: ip for ip, e in aparelhos.items() if e.get('mac')}  # e['mac'] nunca é o MAC do proxy
    for ip, i in cad.items():
        outro = onde_mac.get(i['mac']) if i['mac'] else None
        if outro is not None and outro != ip:
            if i['situacao'] == 'planejado':
                add(ip, 'alerta', 'em_outro_ip', f'A configurar: hoje o aparelho responde em {ip_txt(outro)}.')
            else:
                add(ip, 'erro', 'em_outro_ip', f'O aparelho (MAC {i["mac"]}) respondeu em {ip_txt(outro)}, não neste IP: '
                    'ele mudou de endereço (DHCP?) e quem usa o IP cadastrado não o acha.')

    for ip, i in cad.items():
        f = faixa_de(ip, lista_faixas)
        if f is None:
            add(ip, 'alerta', 'fora_de_faixa', 'Cadastrado fora de qualquer faixa do plano.')
        elif f['tipo'] == 'dhcp' and i['metodo'] == 'aparelho':
            add(ip, 'erro', 'fixo_no_dhcp',
                f"IP fixo dentro da faixa do DHCP (\"{f['nome']}\"): o DHCP pode entregar este IP a outro aparelho. "
                'Mude para uma faixa fixa ou cadastre como reserva no DHCP.')
        if i['metodo'] == 'reserva' and f and f['tipo'] == 'reservado':
            add(ip, 'alerta', 'reserva_em_reservado', 'Reserva de DHCP numa faixa marcada como "Reservado".')

    for ip, lista in vistos.items():
        f = faixa_de(ip, lista_faixas)
        if f and f['tipo'] == 'dhcp':
            continue  # na faixa do DHCP é normal o IP mudar de dono
        macs = [v for v in lista if v['mac'] not in proxies_mac]
        if len(macs) > 1:
            quem = ', '.join(f"{v['mac']}{' (' + v['nome'] + ')' if v.get('nome') else ''}" for v in macs[:4])
            add(ip, 'erro', 'varios_macs', f'{len(macs)} aparelhos diferentes usaram este IP nos últimos {DIAS_CONFLITO} dias: {quem}.')

    # um alerta por (ip, tipo); erro antes de alerta, gerais primeiro
    vistos_chave, unicos = set(), []
    for a in sorted(alertas, key=lambda a: (a['nivel'] != 'erro', a['ip'] is not None, a['ip'] or 0)):
        if (a['ip'], a['tipo']) not in vistos_chave:
            vistos_chave.add((a['ip'], a['tipo']))
            unicos.append(a)
    return unicos


def _ttls_historico(conn, dias):
    """{ip: {família do TTL (64/128/255)}} nas varreduras dos últimos dias (conflito que vai e volta). Por família, e
    não o valor exato: mudar o caminho (ex.: tirar a ponte de rede do meio) troca 254 por 255 sem ser outro aparelho."""
    limite = (datetime.now() - timedelta(days=dias)).isoformat(timespec='seconds')
    r = {}
    for v in conn.execute('SELECT resultado FROM rede_varreduras WHERE quando >= ?', (limite,)):
        try:
            for e in json.loads(v['resultado']).get('aparelhos', []):
                r.setdefault(e['ip'], set()).update(familia_ttl(t) for t in e.get('ttls_distintos') or [])
        except (ValueError, KeyError, TypeError):
            continue
    return r


def para_lista(alertas, lista_faixas, agrupar_a_partir=4):
    """"Precisa de atenção": vários "sem cadastro" na mesma faixa viram um item só (ex.: celulares que o DHCP
    pôs numa faixa fixa porque a faixa do roteador ainda cobre esses IPs)."""
    grupos = {}
    for a in alertas:
        if a['tipo'] == 'sem_cadastro':
            f = faixa_de(a['ip'], lista_faixas)
            grupos.setdefault(f['id'] if f else None, []).append(a)
    r = []
    feitos = set()
    for a in alertas:
        if a['tipo'] != 'sem_cadastro':
            r.append(a)
            continue
        f = faixa_de(a['ip'], lista_faixas)
        chave = f['id'] if f else None
        g = grupos[chave]
        if len(g) < agrupar_a_partir:
            r.append(a)
        elif chave not in feitos:
            feitos.add(chave)
            ips_g = [x['ip'] for x in g]
            onde = f"na faixa \"{f['nome']}\"" if f else 'fora das faixas'
            r.append({'ip': None, 'nivel': 'alerta', 'tipo': 'sem_cadastro_grupo', 'faixa': chave, 'ips': ips_g, 'acao': 'filtrar',
                      'texto': f"{len(g)} aparelhos em uso {onde} sem cadastro "
                               f"({', '.join('.' + ip_txt(n).rsplit('.', 1)[1] for n in ips_g[:12])}{'…' if len(g) > 12 else ''}). "
                               'Se forem celulares e PCs do DHCP, a faixa do DHCP no roteador ainda cobre estes IPs: '
                               'ajuste-a (ver "Texto para o roteador").'})
    return sorted(r, key=lambda a: (a['nivel'] != 'erro', a['ip'] is not None, a['ip'] or 0))


def proximo_livre(f, cad, aparelhos, vistos, outros=()):
    for n in range(f['inicio'], f['fim'] + 1):
        if n not in cad and n not in aparelhos and n not in vistos and n not in outros:
            return n
    return None


def ocupados_fora(conn):
    """IPs reservados por outros módulos (OCUPADOS), {ip: 'quem'}."""
    r = {}
    for f in OCUPADOS:
        try:
            r.update(f(conn))
        except Exception:  # noqa: BLE001 (tabela de outro módulo ainda não criada)
            log.exception('Falha ao ler IPs reservados em %s', getattr(f, '__name__', f))
    return r


def conhecidos_fora(conn):
    """Aparelhos cadastrados em outros módulos (CONHECIDOS)."""
    r = []
    for f in CONHECIDOS:
        try:
            r.extend(f(conn))
        except Exception:  # noqa: BLE001 (tabela de outro módulo ainda não criada)
            log.exception('Falha ao ler aparelhos cadastrados em %s', getattr(f, '__name__', f))
    return r


def situacao():
    with _banco() as conn:
        lf, li = faixas(conn), ips(conn)
        varredura = _ultima_varredura(conn)
        vistos7 = _vistos_recentes(conn, DIAS_CONFLITO)
        vistos30 = _vistos_recentes(conn, 30)
        ttls7 = _ttls_historico(conn, DIAS_CONFLITO)
        dia, sem_mac = ips_vistos(conn, 24), ips_vistos(conn, 24 * DIAS_SEM_MAC)
        outros = ocupados_fora(conn)
        conhecidos = conhecidos_fora(conn)
    cad = {i['ip'] for i in li}
    aparelhos = {e['ip'] for e in (varredura or {}).get('aparelhos', [])}
    for f in lf:
        tamanho = f['fim'] - f['inicio'] + 1
        f['tamanho'] = tamanho
        f['cadastrados'] = sum(1 for n in cad if f['inicio'] <= n <= f['fim'])
        f['em_uso'] = sum(1 for n in aparelhos | cad if f['inicio'] <= n <= f['fim'])
        f['proximo_livre'] = proximo_livre(f, cad, aparelhos, {**vistos30, **sem_mac}, outros) if f['tipo'] == 'fixo' else None
    rede = sub_rede()
    c = cfg()
    alertas = calcular_alertas(lf, li, varredura, vistos7, ttls7, conhecidos)
    return {
        'rede': {'sub_rede': str(rede), 'base': int(rede.network_address), 'primeiro': hosts(rede)[0],
                 'ultimo': hosts(rede)[-1], 'gateway': c['gateway'], 'dns': c['dns'],
                 'varrer_a_cada_min': c['varrer_a_cada_min']},
        'faixas': lf, 'ips': li, 'varredura': varredura, 'varrendo': varrendo(), 'erro_varredura': dict(_ultimo_erro),
        'vistos_24h': len(dia), 'varredura_parcial': bool((varredura or {}).get('proxies')),
        'vistos': {str(k): v for k, v in vistos30.items()},
        # Com ou sem MAC legível, só pelo prazo em que o IP não é oferecido a outro: depois, pode ter mudado de dono.
        'respostas': {str(k): v for k, v in sem_mac.items()},
        'alertas': alertas,
        'atencao': para_lista(alertas, lf),
        'tipos_faixa': TIPOS_FAIXA, 'cores': CORES, 'metodos': METODOS, 'situacoes': SITUACOES, 'categorias': CATEGORIAS,
    }
