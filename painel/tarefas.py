"""Fila de tarefas em segundo plano (iniciar/parar, atualizar, builds), com saída gravada em arquivo.

Filas independentes: "rapidas" (iniciar/parar/reiniciar um serviço), "servicos" (atualizar, homologar,
publicar, voltar: até 45 min por serviço), "builds", "manutencao" (backup, conferência do servidor),
"comandos" (comandos prontos) e "terminal" (aba Comandos): um deploy, build, backup ou comando demorado não
trava o reinício de outro sistema, e um terminal de 10 min não segura os comandos prontos.
Dentro de cada fila, uma tarefa por vez; e nunca duas tarefas ativas sobre o mesmo alvo. Uma ação rápida
também não convive com o deploy do repositório dela ("tambem"), menos homologar/descartar (só a cópia de
teste).
"""
import json
import logging
import os
import queue
import re
import secrets
import subprocess
import threading
import time
import traceback
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

import config
import processos

log = logging.getLogger(__name__)
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_HISTORICO = 300
DIAS_LOG_ORFAO = 30  # .log sem tarefa no histórico (ex.: tarefas.jsonl perdido) só sai depois disso
ATIVAS = ('fila', 'rodando')
ID_TAREFA = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{4}$')
FILAS = ('rapidas', 'servicos', 'builds', 'manutencao', 'comandos', 'terminal')
SO_TESTE = ('homologar', 'descartar')  # só mexem na cópia de teste, não na produção do sistema

# Tempo máximo de uma tarefa (sem a folga), somando os timeouts dos passos dela. Passou disso (mais a
# FOLGA), está travada: um admin pode forçar o "Reiniciar painel" (app.api_reiniciar_painel).
FOLGA = 15 * 60
TEMPO_TIPO = {
    'iniciar': 10 * 60, 'parar': 10 * 60, 'reiniciar': 10 * 60,  # WinSW 5 min + esperas de 90 s
    'conferir': 10 * 60, 'terminal': 10 * 60, 'comando': 30 * 60,
    'build': 2 * 3600,  # clone 10 + fetch 5 + venv 10 + pip 30 + build 60 min
    'backup': 2 * 3600, 'testar-backup': 3600,
}
# Deploys: por serviço do repositório (preparar 45 min + volta automática 45 min + parar/iniciar), mais o git.
TEMPO_POR_SERVICO = {'atualizar': 2 * 3600, 'voltar': 2 * 3600, 'publicar': 2 * 3600, 'homologar': 3600,
                     'descartar': 15 * 60}
TEMPO_GIT = 15 * 60
TEMPO_PADRAO = 2 * 3600


def tempo_maximo(t):
    """Segundos que a tarefa pode levar, com a folga."""
    tipo = t.get('tipo')
    if tipo not in TEMPO_POR_SERVICO:
        return TEMPO_TIPO.get(tipo, TEMPO_PADRAO) + FOLGA
    try:
        mapa = config.repos()
        n = sum(len(mapa.get(a[5:], [])) for a in t.get('alvos', []) if a.startswith('repo:'))
    except Exception:  # servicos.json ilegível: conta um serviço
        n = 1
    return TEMPO_GIT + TEMPO_POR_SERVICO[tipo] * max(1, n) + FOLGA


def _data(iso):
    try:
        return datetime.fromisoformat(iso) if iso else None
    except (TypeError, ValueError):
        return None


def prazo(t):
    """Até quando a tarefa ativa pode durar (rodando: desde o início; na fila: desde que entrou)."""
    desde = _data(t.get('inicio') if t.get('status') == 'rodando' else t.get('criada'))
    return desde + timedelta(seconds=tempo_maximo(t)) if desde else None


def vencida(t, agora=None):
    """Tarefa ativa que passou do tempo máximo (com a folga): está travada."""
    if t.get('status') not in ATIVAS:
        return False
    limite = prazo(t)
    return limite is None or (agora or datetime.now()) > limite


def _conflita(alvos, tambem, tipo, t):
    """Duas tarefas não podem ficar ativas ao mesmo tempo: mesmo alvo, ou uma ação rápida e o deploy do
    repositório dela (homologar/descartar convivem: só mexem na cópia de teste)."""
    if set(alvos) & set(t['alvos']):
        return True
    if set(tambem) & set(t['alvos']) and t['tipo'] not in SO_TESTE:
        return True
    return bool(set(t.get('tambem') or ()) & set(alvos)) and tipo not in SO_TESTE


class Falha(Exception):
    """Erro esperado de uma tarefa: a mensagem vai para o usuário."""


class Ocupado(Exception):
    def __init__(self, tarefa):
        super().__init__(f"Já existe uma tarefa em andamento para este alvo: {tarefa['titulo']}")
        self.tarefa = tarefa


def _agora():
    return datetime.now().isoformat(timespec='seconds')


# Nada disso pode chegar aos processos filhos: pip, npm (postinstall), PyInstaller e scripts de
# build executam código de terceiros. O token vai ao git só via GIT_CONFIG_* (git_ops.ambiente).
_VARIAVEIS_SECRETAS = ('GITHUB_TOKEN', 'SECRET_KEY', 'PAINEL_SENHA_HASH', 'SQL_REPO_TOKEN', 'DB_USERNAME', 'DB_PASSWORD',
                       'SMTP_SENHA', 'BACKUP_USUARIO', 'BACKUP_SENHA', 'WPP_PAINEL_TOKEN')
# Variáveis de venv/Python do próprio painel não devem vazar para os outros Pythons que ele chama.
_VARIAVEIS_PYTHON = ('__PYVENV_LAUNCHER__', 'VIRTUAL_ENV', 'PYTHONHOME', 'PYTHONPATH', 'PYTHONEXECUTABLE')


def ambiente_limpo(base=None, **extra):
    env = dict(os.environ if base is None else base)
    for nome in _VARIAVEIS_SECRETAS + _VARIAVEIS_PYTHON:
        env.pop(nome, None)
    env.update(extra)
    return env


class MetaViva(dict):
    """Meta de uma tarefa rodando: cada mudança é gravada na hora no histórico.

    Se o painel cair no meio (reinício, queda de energia), a tarefa "interrompida" ainda sabe a versão de
    antes (meta.antes), para onde ia (meta.depois) e quem estava parado: dá para voltar ou refazer.
    """

    def __init__(self, dados, ao_mudar):
        super().__init__(dados)
        self._ao_mudar = ao_mudar

    def _mudou(self):
        try:
            self._ao_mudar()
        except Exception:  # gravar o histórico não pode derrubar a tarefa
            log.exception('Falha ao gravar a meta da tarefa')

    def __setitem__(self, chave, valor):
        super().__setitem__(chave, valor)
        self._mudou()

    def __delitem__(self, chave):
        super().__delitem__(chave)
        self._mudou()

    def update(self, *args, **kwargs):
        super().update(*args, **kwargs)
        self._mudou()

    def pop(self, *args):
        r = super().pop(*args)
        self._mudou()
        return r

    def setdefault(self, chave, padrao=None):
        if chave in self:
            return self[chave]
        self[chave] = padrao
        return padrao


class Contexto:
    def __init__(self, tarefa, arquivo):
        self.tarefa = tarefa
        self.meta = tarefa['meta']
        self._arquivo = arquivo

    def _escrever(self, texto):
        with open(self._arquivo, 'a', encoding='utf-8', newline='\n') as f:
            f.write(texto + '\n')

    def log(self, texto=''):
        self._escrever(texto)

    def passo(self, texto):
        self._escrever(f'==> {texto}')

    def falhar(self, texto):
        raise Falha(texto)

    def rodar(self, cmd, cwd=None, env=None, timeout=None, mostrar=None):
        """Executa um programa, copiando a saída para o log. Devolve o código de saída."""
        self._escrever(f"$ {mostrar or subprocess.list2cmdline([str(c) for c in cmd])}")
        p = subprocess.Popen([str(c) for c in cmd], cwd=cwd, env=ambiente_limpo(env), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        estourou = threading.Event()

        def matar():
            estourou.set()
            processos.matar_arvore(p.pid)

        timer = threading.Timer(timeout, matar) if timeout else None
        if timer:
            timer.start()
        try:
            with open(self._arquivo, 'a', encoding='utf-8', newline='\n') as f:
                for linha in iter(p.stdout.readline, b''):
                    f.write(linha.decode('utf-8', 'replace').rstrip('\r\n') + '\n')
                    f.flush()
            codigo = p.wait()
        finally:
            if timer:
                timer.cancel()
            p.stdout.close()
        if estourou.is_set():
            self._escrever(f'(interrompido: passou de {timeout // 60} min)')
            return -1
        if codigo != 0:
            self._escrever(f'(código de saída {codigo})')
        return codigo


class Fila:
    def __init__(self, pasta, ao_terminar=None):
        self.pasta = Path(pasta)
        self.pasta.mkdir(parents=True, exist_ok=True)
        self._historico = self.pasta / 'tarefas.jsonl'
        self._tarefas = OrderedDict()
        self._lock = threading.Lock()
        self._filas = {nome: queue.Queue() for nome in FILAS}
        self._ao_terminar = ao_terminar
        self.interrompidas = []  # ids das tarefas que o último reinício do painel deixou pela metade
        self._carregar()

    def iniciar(self):
        for nome, q in self._filas.items():
            threading.Thread(target=self._trabalhar, args=(q,), name=f'fila-{nome}', daemon=True).start()

    def _carregar(self):
        if not self._historico.exists():
            return
        with open(self._historico, encoding='utf-8') as f:
            for linha in f:
                try:
                    t = json.loads(linha)
                except ValueError:
                    continue
                self._tarefas[t['id']] = t
                self._tarefas.move_to_end(t['id'])
        for t in self._tarefas.values():
            if t['status'] in ATIVAS:
                t.update(status='interrompida', fim=t.get('fim') or _agora(),
                         resultado='O painel foi reiniciado durante a tarefa.')
                self.interrompidas.append(t['id'])
        descartadas = self._aparar()
        # Compacta o histórico (uma linha por tarefa).
        with open(self._historico, 'w', encoding='utf-8') as f:
            for t in self._tarefas.values():
                f.write(json.dumps(t, ensure_ascii=False) + '\n')
        self._apagar_logs(descartadas)
        self._apagar_orfaos()

    def _aparar(self):
        """Tira as tarefas mais antigas além de MAX_HISTORICO (nunca uma na fila ou rodando).

        Chamar com o lock (ou antes das filas começarem). Devolve os ids que saíram.
        """
        excesso = len(self._tarefas) - MAX_HISTORICO
        saem = []
        for tid, t in self._tarefas.items():
            if len(saem) >= excesso:
                break
            if t['status'] not in ATIVAS:
                saem.append(tid)
        for tid in saem:
            del self._tarefas[tid]
        return saem

    def _apagar(self, arq):
        if not config.dentro_de(self.pasta, arq):
            return
        try:
            arq.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:  # ex.: log aberto por uma leitura da tela; sai na próxima limpeza
            log.warning('Não foi possível apagar %s: %s', arq, e)

    def _apagar_logs(self, tids):
        for tid in tids:
            self._apagar(self.arquivo_log(tid))

    def _apagar_orfaos(self):
        limite = time.time() - DIAS_LOG_ORFAO * 86400
        for arq in self.pasta.glob('*.log'):
            if not ID_TAREFA.match(arq.stem) or arq.stem in self._tarefas:
                continue
            try:
                velho = arq.stat().st_mtime < limite
            except OSError:
                continue
            if velho:
                self._apagar(arq)

    def _salvar(self, t):
        with open(self._historico, 'a', encoding='utf-8') as f:
            f.write(json.dumps(t, ensure_ascii=False) + '\n')

    def _salvar_travado(self, t):
        with self._lock:
            self._salvar(t)

    def arquivo_log(self, tid):
        return self.pasta / f'{tid}.log'

    def listar(self, limite=100, filtro=None):
        with self._lock:
            lista = [t for t in self._tarefas.values() if filtro is None or filtro(t)]
            return [dict(t) for t in reversed(lista[-limite:])]

    def obter(self, tid):
        with self._lock:
            t = self._tarefas.get(tid)
            return dict(t) if t else None

    def ativa_para(self, alvo):
        with self._lock:
            return next((dict(t) for t in self._tarefas.values()
                         if t['status'] in ('fila', 'rodando') and alvo in t['alvos']), None)

    def rodando_para(self, alvos, ignorar_tipos=()):
        """Tarefa rodando agora (não só na fila) sobre algum dos alvos."""
        alvos = set(alvos)
        with self._lock:
            return next((dict(t) for t in self._tarefas.values()
                         if t['status'] == 'rodando' and alvos & set(t['alvos']) and t['tipo'] not in ignorar_tipos),
                        None)

    def enfileirar(self, tipo, titulo, alvos, executar, meta=None, fila='servicos', tambem=()):
        """tambem: alvos que a tarefa toca de passagem (ação rápida: o repositório do serviço)."""
        if fila not in self._filas:
            raise ValueError(f'Fila desconhecida: {fila}')
        with self._lock:
            for t in self._tarefas.values():
                if t['status'] in ATIVAS and _conflita(alvos, tambem, tipo, t):
                    raise Ocupado(t)
            tid = datetime.now().strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(2)
            t = {'id': tid, 'tipo': tipo, 'titulo': titulo, 'alvos': list(alvos), 'status': 'fila',
                 'criada': _agora(), 'inicio': None, 'fim': None, 'resultado': None, 'meta': meta or {}}
            if tambem:
                t['tambem'] = list(tambem)
            self._tarefas[tid] = t
            descartadas = self._aparar()
            self._salvar(t)
        self._apagar_logs(descartadas)
        self._filas[fila].put((tid, executar))
        return dict(t)

    def _trabalhar(self, q):
        """Laço da thread de uma fila: nunca pode morrer (senão a fila trava com a tarefa "rodando")."""
        while True:
            try:
                tid, executar = q.get()
                self._executar(tid, executar)
            except BaseException:
                log.exception('Falha na fila de tarefas')

    @staticmethod
    def _anotar(ctx, texto):
        """Linha no log da tarefa; disco cheio ou arquivo preso não interrompem a tarefa."""
        try:
            ctx.log(texto)
        except Exception:
            log.exception('Falha ao escrever no log da tarefa %s', ctx.tarefa.get('id'))

    def _executar(self, tid, executar):
        with self._lock:
            t = self._tarefas.get(tid)
            if t is None:  # não deveria acontecer: só sai do histórico quem não está ativo
                log.error('Tarefa %s sumiu antes de rodar', tid)
                return
        with self._lock:
            t.update(status='rodando', inicio=_agora())
            t['meta'] = MetaViva(t['meta'], lambda t=t: self._salvar_travado(t))
        ctx = Contexto(t, self.arquivo_log(tid))  # depois da MetaViva: ctx.meta é ela
        status, resultado = 'erro', None
        try:
            self._salvar_travado(t)  # sem gravar o "rodando", melhor nem começar (ex.: disco cheio)
            self._anotar(ctx, f"{t['titulo']} — início {t['inicio']}")
            resultado = executar(ctx)
            status = 'ok'
        except Falha as e:
            resultado = str(e)
            self._anotar(ctx, f'ERRO: {e}')
        except BaseException as e:  # até um SystemExit dentro da tarefa termina como erro, sem matar a fila
            resultado = f'Erro inesperado: {e!r}' if not str(e) else f'Erro inesperado: {e}'
            self._anotar(ctx, traceback.format_exc())
            log.exception('Tarefa %s falhou', tid)
        with self._lock:
            t.update(status=status, fim=_agora(), resultado=resultado)
            try:
                self._salvar(t)
            except Exception:  # fica certo na memória; no próximo reinício, "interrompida"
                log.exception('Falha ao gravar o fim da tarefa %s', tid)
        self._anotar(ctx, f"Fim {t['fim']}: {status}{' — ' + resultado if resultado else ''}")
        if self._ao_terminar:
            try:
                self._ao_terminar(dict(t))
            except Exception:
                log.exception('ao_terminar falhou')
