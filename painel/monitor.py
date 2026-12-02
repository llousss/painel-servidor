"""Coleta em segundo plano: estado dos serviços, CPU/RAM, portas, reinícios e versões git.

A tela lê só o último retrato (instantaneo), então abrir o painel não pesa na máquina, que é lenta.
"""
import http.client
import logging
import os
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import psutil

import boots
import config
import git_ops
import historico

log = logging.getLogger(__name__)
NCPU = psutil.cpu_count() or 1
RE_WRAPPER = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+\s+\w+\s+-\s+(.*)$')
# Mesmas palavras que a tela destaca em vermelho (painel.js, RE_LOG_ERRO).
RE_ERRO = re.compile(r'\b(?:ERROR|CRITICAL|FATAL|ERRO)\b|Traceback|Exception|\b\w*Error:|\b[Ee]rro\b')
HEALTH_INTERVALO_PADRAO, HEALTH_INTERVALO_MIN, HEALTH_TIMEOUT = 30, 10, 3
RE_HEALTH_CAMINHO = re.compile(r'^/[A-Za-z0-9._~/?=&%+-]*$')
ERR_MAX_LEITURA = 2 * 1024 * 1024  # por coleta; se o .err.log crescer mais que isso, só o fim conta
_HEALTH_AVISADOS = set()
# Buscas no GitHub em paralelo: é quase só espera de rede, mas a máquina é lenta, então poucas.
GIT_PARALELO = 3


def porta_aberta(porta, timeout=0.5):
    try:
        with socket.create_connection(('127.0.0.1', int(porta)), timeout=timeout):
            return True
    except OSError:
        return False


def config_health(s):
    """{"caminho", "intervalo"} do servicos.json, ou None (sem o campo: só a porta, como antes)."""
    h = s.get('health')
    if not isinstance(h, dict):
        return None
    caminho = h.get('caminho', '/')
    if not isinstance(caminho, str) or not RE_HEALTH_CAMINHO.match(caminho) or caminho.startswith('//'):
        aviso = (s.get('id'), repr(caminho))
        if aviso not in _HEALTH_AVISADOS:  # chamado a cada segundo: avisar uma vez só
            _HEALTH_AVISADOS.add(aviso)
            log.warning('health.caminho inválido em %s: %s', *aviso)
        return None
    intervalo = h.get('intervalo', HEALTH_INTERVALO_PADRAO)
    if not isinstance(intervalo, (int, float)) or isinstance(intervalo, bool) or intervalo < HEALTH_INTERVALO_MIN:
        intervalo = HEALTH_INTERVALO_PADRAO
    return {'caminho': caminho, 'intervalo': intervalo}


def checar_http(porta, caminho, timeout=HEALTH_TIMEOUT):
    """GET local sem seguir redirecionamento. Saudável = status < 500 (302 para o login é normal)."""
    inicio = time.perf_counter()
    conn = http.client.HTTPConnection('127.0.0.1', int(porta), timeout=timeout)
    try:
        conn.request('GET', caminho, headers={'User-Agent': 'painel-empresa-health', 'Connection': 'close'})
        status = conn.getresponse().status
        r = {'status': status, 'ok': status < 500, 'erro': None}
    except (socket.timeout, TimeoutError):
        r = {'status': None, 'ok': False, 'erro': f'não respondeu em {timeout} s'}
    except ConnectionRefusedError:
        r = {'status': None, 'ok': None, 'erro': 'conexão recusada'}  # porta fechou: a coleta de porta cuida
    except (OSError, http.client.HTTPException) as e:
        r = {'status': None, 'ok': False, 'erro': f'resposta inválida ({type(e).__name__})'}
    finally:
        conn.close()
    r['ms'] = round((time.perf_counter() - inicio) * 1000)
    return r


def problema(st):
    """Por que um serviço instalado não está no ar (texto), ou None se está bem / não instalado / sem leitura."""
    est = st.get('estado')
    if est in (None, 'nao_instalado', 'start_pending', 'desconhecido'):
        return None
    if est == 'stopped':
        return 'está parado'
    if est != 'running':
        return f'está "{est}"'
    if st.get('porta_ok') is False:
        return f"não responde na porta {st.get('porta')}"
    h = st.get('http') or {}
    if st.get('porta_ok') and h.get('ok') is False:
        return f"está com erro ({'HTTP ' + str(h['status']) if h.get('status') else h.get('erro') or 'sem resposta'} em {h.get('caminho')})"
    return None


def caminho_err_log(s):
    return config.log_dir(s) / f'{config.nome_servico(s)}.err.log'


def linha_de_erro(linha, ignorar=()):
    return bool(RE_ERRO.search(linha)) and not any(i in linha for i in ignorar)


def ler_fim(caminho, max_bytes=256 * 1024):
    """Últimos bytes de um arquivo como texto, descartando a primeira linha se veio cortada."""
    with open(caminho, 'rb') as f:
        f.seek(0, os.SEEK_END)
        tamanho = f.tell()
        f.seek(max(0, tamanho - max_bytes))
        dados = f.read()
    texto = dados.decode('utf-8', 'replace')
    if tamanho > max_bytes:
        texto = texto.split('\n', 1)[-1]
    return texto


def caminho_wrapper_log(s):
    return config.log_dir(s) / f'{config.nome_servico(s)}.wrapper.log'


def reinicios_automaticos(caminho, boot):
    """Lê o log do WinSW e devolve os horários dos inícios automáticos (lista em ordem).

    Separa os inícios manuais (pelo .exe do WinSW, "console mode") dos automáticos.
    Automático = o serviço subiu sem ninguém mandar: queda com reinício pelo Windows, ou
    Start-Service fora do painel. Os primeiros 15 min após o boot não contam (reinício das 05:00).
    """
    fim_boot = boot + timedelta(minutes=15)
    ultimo_console = None
    reinicios = []
    for linha in ler_fim(caminho, 512 * 1024).splitlines():
        m = RE_WRAPPER.match(linha)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
        msg = m.group(2).strip()
        if msg == 'Starting WinSW in console mode':
            ultimo_console = ts
        elif msg == 'Starting WinSW in service mode':
            manual = ultimo_console is not None and (ts - ultimo_console).total_seconds() < 60
            no_boot = boot <= ts < fim_boot
            if not manual and not no_boot:
                reinicios.append(ts)
    return reinicios


def resumo_reinicios(reinicios, agora=None):
    """Formato que a tela usa. Barato: a janela de 24h anda com o relógio sem reler o arquivo."""
    if reinicios is None:
        return {'reinicios_24h': None, 'ultimo_reinicio': None}
    limite = (agora or datetime.now()) - timedelta(hours=24)
    return {'reinicios_24h': sum(1 for t in reinicios if t >= limite),
            'ultimo_reinicio': reinicios[-1].isoformat(timespec='seconds') if reinicios else None}


def arquivos_log(s):
    """Logs permitidos para um serviço: os do WinSW e os logs próprios do app (bots)."""
    lista = []
    d = config.log_dir(s)
    if d.is_dir():
        for f in sorted(d.glob('*.log')):
            lista.append({'nome': f.name, 'caminho': f})
    wd = config.work_dir(s)
    for item in list(s.get('copiar_na_troca', [])) + list(s.get('logs', [])):
        f = wd / item
        if item.endswith('.log') and f.is_file() and all(a['caminho'] != f for a in lista):
            lista.append({'nome': f'app/{item}', 'caminho': f})
    existentes = []
    for a in lista:
        try:
            st = a['caminho'].stat()
        except OSError:  # o WinSW (roll-by-size) renomeou o arquivo entre o glob e o stat
            continue
        a['tamanho'] = st.st_size
        a['modificado'] = datetime.fromtimestamp(st.st_mtime).isoformat(timespec='seconds')
        existentes.append(a)
    return existentes


def ler_log(s, nome, linhas=400):
    arq = next((a for a in arquivos_log(s) if a['nome'] == nome), None)
    if arq is None:
        raise KeyError(nome)
    # ~400 bytes por linha (mínimo 256 KB, máximo 2 MB) para "últimas 5000" trazer 5000 mesmo com linhas longas.
    texto = ler_fim(arq['caminho'], min(max(256 * 1024, linhas * 400), 2 * 1024 * 1024))
    return '\n'.join(texto.splitlines()[-linhas:])


class Monitor:
    def __init__(self, intervalo=5, intervalo_git=15 * 60):
        self.intervalo = intervalo
        self.intervalo_git = intervalo_git
        self._procs = {}
        self._wrapper = {}  # id -> cache do wrapper.log (só a thread do monitor mexe)
        self._err = {}  # id -> leitura incremental do .err.log (só a thread do monitor mexe)
        self._err_vistos = set()  # ids com "já vi" pendente (pedido pela tela, aplicado na coleta)
        self._health = {}  # id -> última checagem HTTP (escrito pela thread de health, com o lock)
        self._health_prox = {}  # id -> ((pid, porta), próxima checagem em monotonic) — só a thread de health
        self._servicos = {}
        self._externos = {}
        self._ext_pids = {}  # id do externo por processo -> ([pids], próxima busca em monotonic)
        self._boot_reg = None  # registro do boot atual (boots.py) — só a thread do monitor mexe
        self._boot_resumo = None
        self._boot_falhou = False
        self._acum = historico.Acumulador()
        self._acum_estados = historico.AcumuladorEstados()
        self._erros_coleta = {}  # id -> linhas de erro novas desde a última coleta (só a thread do monitor)
        self._gravador = historico.Gravador()
        self._maquina = {}
        self._versoes = {}
        self._remotos = {}  # repo só de build ERP web (sem clone no servidor) -> último commit no GitHub
        self._busca = {'rodando': False, 'feitos': 0, 'total': 0, 'inicio': None, 'fim': None}
        self._atualizado = None
        self._lock = threading.Lock()
        self._acordar = threading.Event()
        self._acordar_git = threading.Event()
        self._repos_pedidos = set()

    def iniciar(self):
        threading.Thread(target=self._loop, name='monitor', daemon=True).start()
        threading.Thread(target=self._loop_git, name='monitor-git', daemon=True).start()
        threading.Thread(target=self._loop_health, name='monitor-health', daemon=True).start()
        threading.Thread(target=self._loop_sql, name='monitor-sql', daemon=True).start()
        threading.Thread(target=self._loop_ci, name='monitor-ci', daemon=True).start()
        self._gravador.iniciar()

    def atualizar_agora(self):
        self._acordar.set()

    def marcar_erros_vistos(self, sid):
        """Zera o aviso de erros novos do serviço (as linhas seguintes voltam a contar)."""
        with self._lock:
            self._err_vistos.add(sid)
        self._acordar.set()

    def verificar_github(self, repo=None):
        """Pede um fetch (de um repositório ou de todos) sem esperar."""
        with self._lock:
            self._repos_pedidos.add(repo or '*')
        self._acordar_git.set()

    def atualizar_versao_local(self, repo):
        info = git_ops.info(config.repo_dir(repo))
        with self._lock:
            anterior = self._versoes.get(repo, {})
            info['erro_busca'] = anterior.get('erro_busca')
            self._versoes[repo] = info

    def instantaneo(self):
        with self._lock:
            return {'servicos': dict(self._servicos), 'maquina': dict(self._maquina),
                    'versoes': dict(self._versoes), 'atualizado': self._atualizado,
                    'externos': dict(self._externos), 'boot_resumo': self._boot_resumo,
                    'remotos': dict(self._remotos), 'busca': dict(self._busca)}

    def reinicios(self, sid):
        """Horários dos reinícios automáticos do serviço (do cache do wrapper.log), para o gráfico."""
        c = self._wrapper.get(sid)
        return list(c['reinicios']) if c else []

    # --- serviços ---
    def _loop(self):
        psutil.cpu_percent(None)
        while True:
            try:
                self._coletar()
            except Exception:
                log.exception('Falha ao coletar estado dos serviços')
            self._acordar.wait(self.intervalo)
            self._acordar.clear()

    def _processo(self, pid):
        p = self._procs.get(pid)
        if p is None or not p.is_running():
            p = psutil.Process(pid)
            p.cpu_percent(None)
            self._procs[pid] = p
        return p

    def _coletar(self):
        boot = datetime.fromtimestamp(psutil.boot_time())
        vistos = set()
        with self._lock:
            health = dict(self._health)
            zerar, self._err_vistos = self._err_vistos, set()
        resultado = {s['id']: self._servico(s, vistos, boot, health, zerar) for s in config.servicos()}
        externos = {e['id']: self._externo(e, vistos) for e in config.externos()}
        for sid in list(self._ext_pids):
            if sid not in externos:
                del self._ext_pids[sid]
        for pid in list(self._procs):
            if pid not in vistos:
                del self._procs[pid]
        for cache in (self._wrapper, self._err):
            for sid in list(cache):
                if sid not in resultado:
                    del cache[sid]
        mem = psutil.virtual_memory()
        try:
            disco = psutil.disk_usage(str(config.raiz().anchor or config.raiz()))
            disco_livre, disco_total = round(disco.free / 2**30, 1), round(disco.total / 2**30, 1)
        except OSError:
            disco_livre = disco_total = None
        maquina = {'nome': socket.gethostname(), 'cpu': psutil.cpu_percent(None),
                   'ram': mem.percent, 'ram_total_gb': round(mem.total / 2**30, 1),
                   'disco_livre_gb': disco_livre, 'disco_total_gb': disco_total,
                   'boot': boot.isoformat(timespec='seconds')}
        boot_resumo = self._atualizar_boot(boot, resultado)
        with self._lock:
            self._servicos = resultado
            self._externos = externos
            self._maquina = maquina
            self._boot_resumo = boot_resumo
            self._atualizado = datetime.now().isoformat(timespec='seconds')
        self._guardar_historico(maquina, resultado)

    def _guardar_historico(self, maquina, resultado):
        valores = {historico.MAQUINA: (maquina['cpu'], maquina['ram'])}
        for sid, r in resultado.items():
            if r['estado'] == 'running' and r['cpu'] is not None:
                valores[sid] = (r['cpu'], r['ram_mb'])
        agora = time.time()
        fechado = self._acum.adicionar(agora, valores)
        if fechado:
            self._gravador.enviar(fechado)
        estados = {}
        for s in config.servicos():
            r = resultado.get(s['id']) or {}
            if s.get('painel') or r.get('estado') in (None, 'nao_instalado', 'desconhecido'):
                continue
            estados[s['id']] = (problema(r) is None, self._erros_coleta.pop(s['id'], 0))
        self._erros_coleta.clear()
        fechado = self._acum_estados.adicionar(agora, estados)
        if fechado:
            self._gravador.enviar(fechado, 'estados')

    def _atualizar_boot(self, boot, resultado):
        """Resumo do boot atual (boots.py); grava boots.json só quando algo muda."""
        agora = datetime.now()
        r = self._boot_reg
        try:
            corrigido = False
            if r is None or not boots.mesmo_boot(datetime.fromisoformat(r['boot']), boot):
                r = next((b for b in boots.carregar() if boots.mesmo_boot(datetime.fromisoformat(b['boot']), boot)), None)
                # Registro gravado por versão antiga, com o próprio painel como "não voltou".
                corrigido = r is not None and boots.reclassificar(r, config.servicos(), resultado)
                r = r or boots.novo(boot, agora, config.reinicio_diario())
                self._boot_reg = r
            if boots.atualizar(r, config.servicos(), resultado, agora) or corrigido:
                boots.guardar(r)
            self._boot_falhou = False
        except Exception:
            if not self._boot_falhou:  # a cada 5 s: registrar uma vez só
                log.exception('Falha ao atualizar o resumo do boot')
            self._boot_falhou = True
        return boots.resumir(r)

    def _pids_externo(self, e):
        """Pids do processo pelo nome. Com o processo parado, a busca em todos os processos roda no
        máximo a cada 30 s (a máquina é lenta)."""
        nome = e['processo'].lower()
        nomes = {nome, nome + '.exe'}
        pids, prox = self._ext_pids.get(e['id'], ([], 0))
        vivos = []
        for pid in pids:
            try:
                if self._processo(pid).name().lower() in nomes:
                    vivos.append(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if pids and len(vivos) == len(pids):
            return vivos
        if not pids and time.monotonic() < prox:
            return []
        vivos = [p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower() in nomes]
        self._ext_pids[e['id']] = (vivos, time.monotonic() + 30)
        return vivos

    def _externo(self, e, vistos):
        """Sistema fora do gerenciador: estado, desde quando e CPU/RAM (só leitura)."""
        r = {'estado': 'nao_encontrado', 'pid': None, 'cpu': None, 'ram_mb': None, 'desde': None, 'portas': []}
        if e.get('servico_windows'):
            try:
                ws = psutil.win_service_get(e['servico_windows'])
                r['estado'] = ws.status()
                pid = ws.pid()
            except psutil.NoSuchProcess:
                return r
            except Exception as ex:  # sem permissão ou fora do Windows
                r['estado'], r['erro'] = 'desconhecido', str(ex)
                return r
            pids = [pid] if pid else []
        else:
            pids = self._pids_externo(e)
            r['estado'] = 'running' if pids else 'stopped'
        cpu = ram = 0.0
        contados, inicios = set(), []
        for pid in pids:
            try:
                raiz = self._processo(pid)
                inicios.append(raiz.create_time())
                for q in [raiz] + raiz.children(recursive=True):
                    if q.pid in contados:  # várias instâncias do mesmo nome: não contar um filho duas vezes
                        continue
                    try:
                        q = self._processo(q.pid)
                        cpu += q.cpu_percent(None)
                        ram += q.memory_info().rss
                        contados.add(q.pid)
                        vistos.add(q.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if contados:
            r.update(pid=pids[0], cpu=round(cpu / NCPU, 1), ram_mb=round(ram / 2**20),
                     desde=datetime.fromtimestamp(min(inicios)).isoformat(timespec='seconds'))
        if r['estado'] == 'running':
            r['portas'] = [{'porta': p, 'ok': porta_aberta(p)} for p in e.get('portas') or []
                           if isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536]
        return r

    def _servico(self, s, vistos, boot, health=None, zerar=()):
        r = {'estado': 'nao_instalado', 'modo': None, 'porta': None, 'porta_ok': None,
             'cpu': None, 'ram_mb': None, 'desde': None, 'pid': None, 'http': None, 'erros_novos': None}
        try:
            ws = psutil.win_service_get(config.nome_servico(s))
            r['estado'] = ws.status()
            nome = ws.display_name() or ''
            pid = ws.pid()
        except psutil.NoSuchProcess:
            return r
        except Exception as e:  # sem permissão ou fora do Windows
            r['estado'] = 'desconhecido'
            r['erro'] = str(e)
            return r
        r['modo'] = 'teste' if 'TESTE' in nome else 'producao'
        r['porta'] = s.get('porta_teste') if r['modo'] == 'teste' else s.get('porta')
        if pid:
            try:
                raiz = self._processo(pid)
                cpu = ram = 0.0
                for q in [raiz] + raiz.children(recursive=True):
                    try:
                        q = self._processo(q.pid)
                        cpu += q.cpu_percent(None)
                        ram += q.memory_info().rss
                        vistos.add(q.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                r.update(pid=pid, cpu=round(cpu / NCPU, 1), ram_mb=round(ram / 2**20),
                         desde=datetime.fromtimestamp(raiz.create_time()).isoformat(timespec='seconds'))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if r['porta'] and r['estado'] == 'running':
            r['porta_ok'] = porta_aberta(r['porta'])
        h = (health or {}).get(s['id'])
        # Só vale a checagem feita neste mesmo processo e porta (um reinício descarta a anterior).
        if r['porta_ok'] and h and h['pid'] == r['pid'] and h['porta'] == r['porta'] and config_health(s):
            r['http'] = {k: h[k] for k in ('status', 'ok', 'erro', 'ms', 'quando', 'caminho')}
        r.update(resumo_reinicios(self._inicios_wrapper(s, boot)))
        r['erros_novos'] = self._erros_novos(s, r, s['id'] in zerar)
        return r

    def _erros_novos(self, s, r, zerar=False):
        """Linhas de erro no .err.log desde o início do processo atual (leitura incremental).

        A marca é o tamanho do arquivo quando o painel viu o processo pela primeira vez: se o painel
        subiu depois do serviço, só contam os erros a partir daí (não dá para saber o que veio antes).
        """
        sid = s['id']
        if r['estado'] != 'running' or not r['pid']:
            self._err.pop(sid, None)
            return None
        arq = caminho_err_log(s)
        try:
            st = arq.stat()
        except OSError:
            self._err.pop(sid, None)
            return None
        chave = (st.st_size, st.st_mtime_ns)
        c = self._err.get(sid)
        if c is None or c['pid'] != r['pid']:
            c = {'pid': r['pid'], 'desde': r['desde'], 'lido': st.st_size, 'resto': b'', 'chave': chave,
                 'n': 0, 'ultima': None, 'total': 0}
            self._err[sid] = c
        elif c['chave'] != chave:
            antes = c['total']
            self._ler_err(c, arq, st.st_size, s.get('erros_ignorar') or [])
            self._erros_coleta[sid] = self._erros_coleta.get(sid, 0) + c['total'] - antes
            c['chave'] = chave
        if zerar:
            c['n'], c['ultima'] = 0, None
        return {'n': c['n'], 'desde': c['desde'], 'arquivo': arq.name, 'ultima': c['ultima']}

    @staticmethod
    def _ler_err(c, arq, tamanho, ignorar):
        if tamanho < c['lido']:  # WinSW (roll-by-size) começou um arquivo novo
            c['lido'], c['resto'] = 0, b''
        inicio = c['lido']
        if tamanho - inicio > ERR_MAX_LEITURA:
            inicio, c['resto'] = tamanho - ERR_MAX_LEITURA, b''
        try:
            with open(arq, 'rb') as f:
                f.seek(inicio)
                dados = f.read(tamanho - inicio)
        except OSError:
            return
        linhas = (c['resto'] + dados).split(b'\n')
        c['resto'] = linhas.pop()[-64 * 1024:]  # linha ainda sem \n: conta na próxima leitura
        if inicio != c['lido'] and linhas:
            linhas.pop(0)  # primeira linha cortada pelo limite de leitura
        c['lido'] = inicio + len(dados)
        for b in linhas:
            linha = b.decode('utf-8', 'replace').rstrip('\r')
            if linha_de_erro(linha, ignorar):
                c['n'] += 1
                c['total'] = c.get('total', 0) + 1
                c['ultima'] = linha.strip()[:200]

    # --- checagem HTTP (health) ---
    def _loop_health(self):
        while True:
            try:
                self._checar_health()
            except Exception:
                log.exception('Falha na checagem HTTP')
            time.sleep(1)

    def _checar_health(self):
        """Roda na thread própria: uma checagem lenta (até 3 s) nunca atrasa a coleta de 5 s."""
        with self._lock:
            servicos = dict(self._servicos)
        for s in config.servicos():
            sid, h, st = s['id'], config_health(s), servicos.get(s['id']) or {}
            if not h or st.get('estado') != 'running' or not st.get('porta_ok') or not st.get('pid'):
                self._health_prox.pop(sid, None)
                with self._lock:
                    self._health.pop(sid, None)
                continue
            alvo = (st['pid'], st['porta'])
            prox = self._health_prox.get(sid)
            if prox and prox[0] == alvo and time.monotonic() < prox[1]:
                continue
            r = checar_http(st['porta'], h['caminho'])
            if r['ok'] is None:  # porta fechou no meio: tenta de novo no próximo ciclo
                continue
            r.update(pid=st['pid'], porta=st['porta'], caminho=h['caminho'],
                     quando=datetime.now().isoformat(timespec='seconds'))
            with self._lock:
                self._health[sid] = r
            self._health_prox[sid] = (alvo, time.monotonic() + h['intervalo'])

    def _inicios_wrapper(self, s, boot):
        """reinicios_automaticos com cache: o wrapper.log só é relido quando tamanho/mtime mudam.

        O arquivo só muda quando o serviço sobe ou para; sem o cache eram até 512 KB lidos por
        serviço a cada coleta de 5 s.
        """
        caminho = caminho_wrapper_log(s)
        try:
            st = caminho.stat()
        except OSError:
            self._wrapper.pop(s['id'], None)
            return None
        chave = (st.st_size, st.st_mtime_ns)
        c = self._wrapper.get(s['id'])
        # boot_time do psutil pode oscilar alguns segundos no Windows; só um boot novo invalida.
        if c and c['chave'] == chave and abs((c['boot'] - boot).total_seconds()) < 60:
            return c['reinicios']
        reinicios = reinicios_automaticos(caminho, boot)
        self._wrapper[s['id']] = {'chave': chave, 'boot': boot, 'reinicios': reinicios}
        return reinicios

    # --- versões dos objetos SQL catalogados (aba SQL) ---
    def _loop_sql(self):
        """A cada 15 min: uma consulta com as datas de alteração dos objetos catalogados e a definição
        só dos que mudaram (sql_historico.capturar_monitor). Começa 2 min depois de o painel subir."""
        import sql_historico
        from sql_banco import ErroBanco
        time.sleep(120)
        ultimo_erro = None
        while True:
            try:
                sql_historico.capturar_monitor()
                ultimo_erro = None
            except ErroBanco as e:
                if str(e) != ultimo_erro:  # banco fora: avisar uma vez, não a cada ciclo
                    log.warning('Histórico SQL: sem leitura do banco (%s)', e)
                ultimo_erro = str(e)
            except Exception:
                log.exception('Falha ao capturar as versões dos objetos SQL')
            time.sleep(sql_historico.INTERVALO_MONITOR)

    # --- testes do GitHub Actions (ci.py) ---
    def _loop_ci(self):
        """A cada minuto, o CI da versão em produção e da última do GitHub de cada repositório (o ci.py
        guarda em cache e só reconsulta o que ainda está rodando)."""
        import ci
        time.sleep(30)
        while True:
            try:
                token = os.environ.get('GITHUB_TOKEN')
                if token:
                    for repo, sha in self.commits_para_ci():
                        ci.status(repo, sha, token)
            except Exception:
                log.exception('Falha ao consultar o CI no GitHub')
            time.sleep(60)

    def commits_para_ci(self):
        with self._lock:
            versoes, remotos = dict(self._versoes), dict(self._remotos)
        alvos = []
        for repo, v in list(versoes.items()) + list(remotos.items()):
            for sha in (v.get('remoto_sha'), v.get('sha')):
                if sha and (repo, sha) not in alvos:
                    alvos.append((repo, sha))
        return alvos

    # --- versões (git) ---
    def _loop_git(self):
        todos = True
        while True:
            with self._lock:
                pedidos, self._repos_pedidos = self._repos_pedidos, set()
            if '*' in pedidos:
                todos = True
            try:
                self._buscar(list(config.repos()) if todos else sorted(pedidos), self._builds_sem_clone() if todos else [])
            except Exception:
                log.exception('Falha ao buscar versões no GitHub')
            todos = False
            if not self._acordar_git.wait(self.intervalo_git):
                todos = True
            self._acordar_git.clear()

    @staticmethod
    def _builds_sem_clone():
        """Builds ERP web cujo repositório não roda no servidor (ex.: um app que só existe como build): sem isso a aba Builds
        nunca sabia se o GitHub tinha versão nova. Os pendentes ficam de fora (nem dá para gerar)."""
        repos = config.repos()
        vistos, lista = set(), []
        for r in config.erp_web():
            if r['repo'] not in repos and r['repo'] not in vistos and not r.get('pendente'):
                vistos.add(r['repo'])
                lista.append(r)
        return lista

    def _buscar(self, repos, builds):
        """Uma rodada de busca, com o progresso visível na tela (botão "Verificar GitHub")."""
        token = os.environ.get('GITHUB_TOKEN')
        with self._lock:
            self._busca = {'rodando': True, 'feitos': 0, 'total': len(repos) + len(builds),
                           'inicio': datetime.now().isoformat(timespec='seconds'), 'fim': None}

        def um(funcao, alvo):
            try:
                funcao(alvo, token)
            except Exception:  # ex.: git sumiu do PATH — não pode derrubar a thread nem travar o botão
                log.exception('Falha ao verificar %s no GitHub', alvo if isinstance(alvo, str) else alvo['repo'])
            with self._lock:
                self._busca['feitos'] += 1

        try:
            with ThreadPoolExecutor(GIT_PARALELO, thread_name_prefix='monitor-git') as ex:
                for f in [ex.submit(um, self._verificar, r) for r in repos] + [ex.submit(um, self._verificar_remoto, b) for b in builds]:
                    f.result()
        finally:
            with self._lock:
                self._busca.update(rodando=False, fim=datetime.now().isoformat(timespec='seconds'))

    def _verificar_remoto(self, r, token):
        erro, sha = None, None
        if not token:
            erro = 'GITHUB_TOKEN não configurado no .env do painel'
        else:
            try:
                sha = git_ops.ls_remote(config.github_url(r['repo']), r.get('branch', 'main'), token)
            except subprocess.TimeoutExpired as e:
                erro = f'o GitHub não respondeu em {int(e.timeout)} s'
            except Exception as e:
                erro = str(e)
        with self._lock:
            info = dict(self._remotos.get(r['repo'], {}))  # numa falha, mantém o último commit conhecido
            if sha:
                info.update(remoto_sha=sha, remoto_curto=sha[:7], ultima_busca=time.time())
            info['erro_busca'] = erro
            self._remotos[r['repo']] = info

    def _verificar(self, repo, token):
        d = config.repo_dir(repo)
        trava = git_ops.trava(d)
        if not trava.acquire(blocking=False):
            return  # uma tarefa está mexendo neste clone; ao terminar ela atualiza a versão
        try:
            erro = None
            if (d / '.git').exists():
                if not token:
                    erro = 'GITHUB_TOKEN não configurado no .env do painel'
                else:
                    try:
                        git_ops.fetch(d, token)
                    except subprocess.TimeoutExpired as e:
                        # str(e) traria a linha de comando inteira do git
                        erro = f'o GitHub não respondeu em {int(e.timeout)} s'
                    except Exception as e:
                        erro = str(e)
            info = git_ops.info(d)
            info['erro_busca'] = erro
            with self._lock:
                self._versoes[repo] = info
        finally:
            trava.release()
        time.sleep(0.2)  # não disputar disco com os sistemas
