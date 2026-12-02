"""Fila de tarefas em segundo plano (iniciar/parar, atualizar, builds), com saída gravada em arquivo.

Três filas independentes: "servicos", "builds" e "manutencao" (backup, conferência do servidor): um
build ou backup demorado não trava um reinício.
Dentro de cada fila, uma tarefa por vez; e nunca duas tarefas ativas sobre o mesmo alvo.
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
from datetime import datetime
from pathlib import Path

import psutil

import config

log = logging.getLogger(__name__)
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_HISTORICO = 300
DIAS_LOG_ORFAO = 30  # .log sem tarefa no histórico (ex.: tarefas.jsonl perdido) só sai depois disso
ATIVAS = ('fila', 'rodando')
ID_TAREFA = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{4}$')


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
            try:
                pai = psutil.Process(p.pid)
                for filho in pai.children(recursive=True):
                    filho.kill()
                pai.kill()
            except psutil.NoSuchProcess:
                pass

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
        self._filas = {'servicos': queue.Queue(), 'builds': queue.Queue(), 'manutencao': queue.Queue()}
        self._ao_terminar = ao_terminar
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

    def enfileirar(self, tipo, titulo, alvos, executar, meta=None, fila='servicos'):
        with self._lock:
            for t in self._tarefas.values():
                if t['status'] in ('fila', 'rodando') and set(t['alvos']) & set(alvos):
                    raise Ocupado(t)
            tid = datetime.now().strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(2)
            t = {'id': tid, 'tipo': tipo, 'titulo': titulo, 'alvos': list(alvos), 'status': 'fila',
                 'criada': _agora(), 'inicio': None, 'fim': None, 'resultado': None, 'meta': meta or {}}
            self._tarefas[tid] = t
            descartadas = self._aparar()
            self._salvar(t)
        self._apagar_logs(descartadas)
        self._filas[fila].put((tid, executar))
        return dict(t)

    def _trabalhar(self, q):
        while True:
            tid, executar = q.get()
            with self._lock:
                t = self._tarefas[tid]
                t.update(status='rodando', inicio=_agora())
                self._salvar(t)
            ctx = Contexto(t, self.arquivo_log(tid))
            ctx.log(f"{t['titulo']} — início {t['inicio']}")
            try:
                resultado = executar(ctx)
                status = 'ok'
            except Falha as e:
                status, resultado = 'erro', str(e)
                ctx.log(f'ERRO: {e}')
            except Exception as e:
                status, resultado = 'erro', f'Erro inesperado: {e}'
                ctx.log(traceback.format_exc())
                log.exception('Tarefa %s falhou', tid)
            with self._lock:
                t.update(status=status, fim=_agora(), resultado=resultado)
                self._salvar(t)
            ctx.log(f"Fim {t['fim']}: {status}{' — ' + resultado if resultado else ''}")
            if self._ao_terminar:
                try:
                    self._ao_terminar(dict(t))
                except Exception:
                    log.exception('ao_terminar falhou')
