"""Usuários ativos agora em cada sistema do servidor (aba "Usuários ativos" e cartão da visão geral).

Duas fontes, juntadas por sistema:
- conexões TCP abertas na porta do sistema (psutil): vale para todos, sem mexer neles, mas só diz qual
  máquina (IP e nome na rede) está conectada. Streamlit mantém a conexão enquanto a aba do navegador está
  aberta; Flask/Waitress fecha a conexão parada depois de ~2 min, por isso a máquina continua na lista
  por JANELA_LISTA depois do último sinal.
- "sessoes": false no servicos.json tira o sistema da contagem (ex.: dashboards que ficam abertos numa TV).
- quem está logado: o próprio painel (registrar_painel, a cada requisição) e os sistemas com
  "sessoes": {"caminho": "/_painel/sessoes"} no servicos.json, que respondem essa rota só para a própria
  máquina (sessoes_ativas.py de cada sistema). Nada disso vai para disco: é só o retrato do momento.

A coleta roda numa thread própria a cada INTERVALO; a tela lê só o último retrato (instantaneo).
"""
import http.client
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import psutil

import config

log = logging.getLogger(__name__)
INTERVALO = 10
JANELA_ATIVO = 5 * 60  # último sinal até aqui: "ativo agora" (é o que o contador conta)
JANELA_LISTA = 15 * 60  # depois disso some da lista (entre as duas: "parado há X min")
HTTP_TIMEOUT = 3
NOME_TTL, NOME_TTL_FALHA = 3600, 600
RE_CAMINHO = re.compile(r'^/[A-Za-z0-9._~/-]*$')
CAMPOS_APP = {'login': 60, 'nome': 120, 'ip': 64, 'navegador': 300, 'pagina': 200}


def config_sessoes(s):
    """Caminho da rota de sessões do sistema (servicos.json "sessoes.caminho"), ou None."""
    c = s.get('sessoes')
    caminho = c.get('caminho') if isinstance(c, dict) else None
    if isinstance(caminho, str) and RE_CAMINHO.match(caminho) and not caminho.startswith('//'):
        return caminho
    return None


def ip_limpo(ip):
    ip = (ip or '').strip()
    if ip.lower().startswith('::ffff:') and '.' in ip:  # IPv4 dentro de IPv6 (socket dual-stack)
        ip = ip[7:]
    return ip.split('%')[0]


def eh_local(ip):
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def navegador(ua):
    """'Edge · Windows' a partir do User-Agent (só o que ajuda a reconhecer a pessoa)."""
    ua = ua or ''
    if not ua:
        return ''
    for marca, nome in (('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Firefox/', 'Firefox'), ('Chrome/', 'Chrome'),
                        ('Safari/', 'Safari')):
        if marca in ua:
            break
    else:
        nome = 'Script' if re.search(r'python|curl|powershell|wget', ua, re.I) else 'Outro'
    for marca, so in (('Windows', 'Windows'), ('Android', 'Android'), ('iPhone', 'iPhone'), ('iPad', 'iPad'),
                      ('Mac OS', 'Mac'), ('Linux', 'Linux')):
        if marca in ua:
            return f'{nome} · {so}'
    return nome


def _iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec='seconds')


def _ts(iso):
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return None


def ler_sessoes_app(porta, caminho, timeout=HTTP_TIMEOUT):
    """GET local na rota de sessões do sistema. Devolve (lista, erro)."""
    conn = http.client.HTTPConnection('127.0.0.1', int(porta), timeout=timeout)
    try:
        conn.request('GET', caminho, headers={'User-Agent': 'painel-empresa-sessoes', 'Connection': 'close'})
        r = conn.getresponse()
        corpo = r.read(512 * 1024)
        if r.status != 200:
            # 302 (manda para o login) ou 404: a versão publicada ainda não tem a rota.
            return None, 'a versão publicada ainda não informa quem está logado'
        dados = json.loads(corpo.decode('utf-8'))
    except (OSError, http.client.HTTPException) as e:
        return None, f'não respondeu ({type(e).__name__})'
    except ValueError:
        return None, 'resposta inválida'
    finally:
        conn.close()
    if not isinstance(dados, dict) or not isinstance(dados.get('sessoes'), list):
        return None, 'resposta inválida'
    lista = []
    for item in dados['sessoes'][:500]:
        if not isinstance(item, dict) or not item.get('login'):
            continue
        s = {k: str(item.get(k) or '')[:n] for k, n in CAMPOS_APP.items()}
        s['ip'] = ip_limpo(s['ip'])
        s['inicio'], s['ultimo'] = _ts(item.get('inicio')), _ts(item.get('ultimo'))
        if s['ultimo'] is None:
            continue
        lista.append(s)
    return lista, None


class Sessoes:
    def __init__(self, monitor, intervalo=INTERVALO):
        self.monitor = monitor
        self.intervalo = intervalo
        self._lock = threading.Lock()
        self._painel = {}  # (login, ip) -> sessão do próprio painel (escrito pelas requisições)
        self._conexoes = {}  # (sid, ip) -> {'inicio', 'ultimo', 'n'} (só a thread de coleta)
        self._apps = {}  # sid -> {'sessoes': [...], 'erro'} (só a thread de coleta)
        self._nomes = {}  # ip -> (nome na rede ou None, expira em monotonic)
        self._resolvendo = set()
        self._dns = ThreadPoolExecutor(max_workers=4, thread_name_prefix='sessoes-dns')
        self._retrato = {'atualizado': None, 'pessoas_ativas': 0, 'sistemas_com_uso': 0, 'sistemas': {},
                         'janela_ativo': JANELA_ATIVO, 'janela_lista': JANELA_LISTA}

    def iniciar(self):
        threading.Thread(target=self._loop, name='sessoes', daemon=True).start()

    # --- painel (chamado em toda requisição autenticada) ---
    def registrar_painel(self, usuario, ip, ua, pagina):
        agora = time.time()
        chave = (usuario['login'], ip)
        with self._lock:
            s = self._painel.get(chave)
            if not s or agora - s['ultimo'] > JANELA_LISTA:
                s = self._painel[chave] = {'login': usuario['login'], 'ip': ip, 'inicio': agora}
            s.update(nome=usuario.get('nome') or '', perfil=usuario.get('perfil') or '',
                     navegador=(ua or '')[:300], ultimo=agora)
            # As chamadas periódicas da tela (/api/estado etc.) não dizem onde a pessoa está.
            if not pagina.startswith('/api/'):
                s['pagina'] = pagina[:200]

    def sair_painel(self, login, ip):
        with self._lock:
            self._painel.pop((login, ip), None)

    def instantaneo(self):
        with self._lock:
            return self._retrato

    # --- coleta ---
    def _loop(self):
        while True:
            try:
                self._coletar()
            except Exception:
                log.exception('Falha ao coletar usuários ativos')
            time.sleep(self.intervalo)

    def _coletar(self):
        agora = time.time()
        servicos = [s for s in config.servicos() if s.get('sessoes') is not False]
        status = self.monitor.instantaneo()['servicos']
        # A porta em uso (status), que no modo teste é a porta_teste; sem status, a do servicos.json.
        portas = {}
        for s in servicos:
            porta = (status.get(s['id']) or {}).get('porta') or s.get('porta')
            if isinstance(porta, int):
                portas[porta] = s['id']
        abertas = {}
        try:
            conexoes = psutil.net_connections('tcp')
        except (psutil.Error, OSError) as e:
            log.warning('Sem acesso às conexões TCP: %s', e)
            conexoes = []
        for c in conexoes:
            if c.status != psutil.CONN_ESTABLISHED or not c.laddr or not c.raddr:
                continue
            sid = portas.get(c.laddr.port)
            ip = ip_limpo(c.raddr.ip)
            # Local = o próprio painel checando a porta ou um sistema chamando outro (proxy do Rota).
            if sid and not eh_local(ip):
                abertas[(sid, ip)] = abertas.get((sid, ip), 0) + 1
        for chave, n in abertas.items():
            c = self._conexoes.get(chave)
            if not c or agora - c['ultimo'] > JANELA_LISTA:
                c = self._conexoes[chave] = {'inicio': agora}
            c.update(ultimo=agora, n=n)
        for chave in [k for k, c in self._conexoes.items() if k not in abertas]:
            self._conexoes[chave]['n'] = 0
            if agora - self._conexoes[chave]['ultimo'] > JANELA_LISTA:
                del self._conexoes[chave]

        for s in servicos:
            caminho, st = config_sessoes(s), status.get(s['id']) or {}
            if not caminho or s.get('painel'):
                self._apps.pop(s['id'], None)
            elif st.get('estado') != 'running' or not st.get('porta_ok') or not st.get('porta'):
                self._apps[s['id']] = {'sessoes': [], 'erro': None}
            else:
                lista, erro = ler_sessoes_app(st['porta'], caminho)
                self._apps[s['id']] = {'sessoes': lista or [], 'erro': erro}

        retrato = self._montar(agora, servicos)
        with self._lock:
            self._retrato = retrato

    def _nome_maquina(self, ip):
        """Nome na rede em cache; a primeira busca roda em segundo plano (leva de 2 a 5 s).

        gethostbyaddr usa o resolvedor do Windows (DNS, LLMNR e NetBIOS): na rede da empresa acha o
        nome de todos os PCs; impressoras e celulares ficam sem. Testado em 10/2026: a consulta NetBIOS
        direta não achou nenhum a mais e corta o nome em 15 letras.
        """
        n = self._nomes.get(ip)
        if n and time.monotonic() < n[1]:
            return n[0]
        if ip not in self._resolvendo:
            self._resolvendo.add(ip)
            self._dns.submit(self._resolver, ip)
        return n[0] if n else None

    def _resolver(self, ip):
        try:
            nome = socket.gethostbyaddr(ip)[0].split('.')[0].upper() or None
            ttl = NOME_TTL
        except (OSError, UnicodeError):
            nome, ttl = None, NOME_TTL_FALHA
        self._nomes[ip] = (nome, time.monotonic() + ttl)
        self._resolvendo.discard(ip)

    def _montar(self, agora, servicos):
        limite = time.monotonic()
        for ip in [ip for ip, n in list(self._nomes.items()) if n[1] < limite and ip not in self._resolvendo]:
            self._nomes.pop(ip, None)
        with self._lock:
            painel = [dict(s) for s in self._painel.values() if agora - s['ultimo'] <= JANELA_LISTA]
            for k in [k for k, s in self._painel.items() if agora - s['ultimo'] > JANELA_LISTA]:
                del self._painel[k]
        sistemas = {}
        ativos_por_ip = {}  # ip -> logins ativos (estimativa de pessoas: uma por máquina, ou uma por login)
        for s in servicos:
            sid = s['id']
            identifica = bool(s.get('painel') or sid in self._apps)
            logados = painel if s.get('painel') else (self._apps.get(sid) or {}).get('sessoes', [])
            pessoas, ips_logados = [], set()
            for u in logados:
                ips_logados.add(u['ip'])
                con = self._conexoes.get((sid, u['ip'])) or {}
                pessoas.append({'login': u['login'], 'nome': u.get('nome') or '', 'perfil': u.get('perfil') or '',
                                'ip': u['ip'], 'maquina': self._nome_maquina(u['ip']),
                                'navegador': navegador(u.get('navegador')), 'pagina': u.get('pagina') or '',
                                'inicio': u.get('inicio') or u['ultimo'], 'ultimo': u['ultimo'],
                                'sinal': max(u['ultimo'], con.get('ultimo', 0)), 'conexoes': con.get('n', 0)})
            for (csid, ip), con in self._conexoes.items():
                if csid == sid and ip not in ips_logados:
                    pessoas.append({'login': None, 'nome': '', 'perfil': '', 'ip': ip,
                                    'maquina': self._nome_maquina(ip), 'navegador': '', 'pagina': '',
                                    'inicio': con['inicio'], 'ultimo': con['ultimo'], 'sinal': con['ultimo'],
                                    'conexoes': con['n']})
            if not pessoas and not identifica:
                continue
            for p in pessoas:
                p['ativo'] = agora - p['sinal'] <= JANELA_ATIVO
                if p['ativo']:
                    logins = ativos_por_ip.setdefault(p['ip'], set())
                    if p['login']:
                        logins.add(p['login'].lower())
                for k in ('inicio', 'ultimo', 'sinal'):
                    p[k] = _iso(p[k])
            pessoas.sort(key=lambda p: (not p['ativo'], p['login'] is None, (p['nome'] or p['login'] or p['maquina'] or p['ip']).lower()))
            sistemas[sid] = {'ativos': sum(p['ativo'] for p in pessoas), 'parados': sum(not p['ativo'] for p in pessoas),
                             'identifica': identifica, 'erro': (self._apps.get(sid) or {}).get('erro'),
                             'pessoas': pessoas}
        return {'atualizado': _iso(agora), 'janela_ativo': JANELA_ATIVO, 'janela_lista': JANELA_LISTA,
                'pessoas_ativas': sum(max(1, len(v)) for v in ativos_por_ip.values()),
                'sistemas_com_uso': sum(1 for v in sistemas.values() if v['ativos']),
                'sistemas': sistemas}
