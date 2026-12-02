"""Histórico de CPU/memória: um ponto por minuto (média das coletas de 5 s), guardado por 7 dias.

Tabela `estados` (para o relatório semanal): por minuto e por serviço, a fração das coletas em que ele
estava no ar (0 a 1) e quantas linhas de erro novas o .err.log ganhou; guardada por 15 dias (semana
atual e a anterior, para comparar). Minuto sem linha = painel fora (não conta como queda).

SQLite da biblioteca padrão em <raiz>\\painel\\historico.db. Máquina: cpu e ram em %. Serviço: cpu em %
(da máquina toda, como na tela) e ram em MB. A gravação roda numa thread própria (um insert em lote
por minuto), fora do lock do monitor.
"""
import logging
import queue
import sqlite3
import threading
import time

import config

log = logging.getLogger(__name__)
MAQUINA = 'maquina'
DIAS = 7
HORAS_MAX = DIAS * 24
DIAS_ESTADOS = 15
MAX_PONTOS = 720  # por consulta: 24 h saem em pontos de 2 min, 7 dias em pontos de 14 min


def caminho():
    return config.dados_dir() / 'historico.db'


def conectar(arq=None):
    arq = arq or caminho()
    arq.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(arq), timeout=10)
    conn.execute('PRAGMA journal_mode=WAL')  # a consulta da tela não espera a gravação
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('CREATE TABLE IF NOT EXISTS pontos (alvo TEXT NOT NULL, minuto INTEGER NOT NULL, '
                 'cpu REAL, ram REAL, PRIMARY KEY (alvo, minuto)) WITHOUT ROWID')
    conn.execute('CREATE TABLE IF NOT EXISTS estados (alvo TEXT NOT NULL, minuto INTEGER NOT NULL, '
                 'ok REAL, erros INTEGER, PRIMARY KEY (alvo, minuto)) WITHOUT ROWID')
    return conn


def gravar(conn, linhas, tabela='pontos'):
    sql = {'pontos': 'INSERT OR REPLACE INTO pontos (alvo, minuto, cpu, ram) VALUES (?, ?, ?, ?)',
           'estados': 'INSERT OR REPLACE INTO estados (alvo, minuto, ok, erros) VALUES (?, ?, ?, ?)'}[tabela]
    with conn:
        conn.executemany(sql, linhas)


def limpar(conn, agora=None):
    """Apaga pontos com mais de 7 dias e estados com mais de 15. Devolve quantas linhas saíram."""
    minuto = int((agora or time.time()) // 60)
    with conn:
        n = conn.execute('DELETE FROM pontos WHERE minuto < ?', (minuto - DIAS * 1440,)).rowcount
        return n + conn.execute('DELETE FROM estados WHERE minuto < ?', (minuto - DIAS_ESTADOS * 1440,)).rowcount


def disponibilidade(inicio, fim, arq=None):
    """{alvo: {'minutos', 'ok', 'erros'}} entre dois datetimes (minutos com dado, soma do "no ar", erros)."""
    arq = arq or caminho()
    if not arq.exists():
        return {}
    conn = conectar(arq)
    try:
        linhas = conn.execute('SELECT alvo, COUNT(*), SUM(ok), SUM(erros) FROM estados WHERE minuto >= ? AND minuto < ? '
                              'GROUP BY alvo', (int(inicio.timestamp() // 60), int(fim.timestamp() // 60))).fetchall()
    finally:
        conn.close()
    return {a: {'minutos': n, 'ok': ok or 0.0, 'erros': int(e or 0)} for a, n, ok, e in linhas}


def resumo_maquina(inicio, fim, arq=None):
    """Média e pico de CPU e RAM da máquina no período (None sem dados)."""
    arq = arq or caminho()
    if not arq.exists():
        return None
    conn = conectar(arq)
    try:
        r = conn.execute('SELECT COUNT(*), AVG(cpu), MAX(cpu), AVG(ram), MAX(ram) FROM pontos WHERE alvo = ? '
                         'AND minuto >= ? AND minuto < ?', (MAQUINA, int(inicio.timestamp() // 60), int(fim.timestamp() // 60))).fetchone()
    finally:
        conn.close()
    if not r or not r[0]:
        return None
    return {'minutos': r[0], 'cpu_media': round(r[1], 1), 'cpu_pico': round(r[2], 1),
            'ram_media': round(r[3], 1), 'ram_pico': round(r[4], 1)}


def consultar(alvo, horas, agora=None, arq=None):
    """Pontos das últimas `horas`, agrupados para no máximo MAX_PONTOS.

    Cada ponto: [início em ms (epoch), cpu média, cpu máxima, ram média, ram máxima].
    """
    horas = min(max(int(horas), 1), HORAS_MAX)
    fim = int((agora or time.time()) // 60)
    passo = max(1, -(-horas * 60 // MAX_PONTOS))  # minutos por ponto (arredonda para cima)
    arq = arq or caminho()
    if not arq.exists():
        return {'passo_min': passo, 'pontos': []}
    conn = conectar(arq)
    try:
        linhas = conn.execute(
            'SELECT (minuto / ?) * ? AS b, AVG(cpu), MAX(cpu), AVG(ram), MAX(ram) FROM pontos '
            'WHERE alvo = ? AND minuto > ? GROUP BY b ORDER BY b',
            (passo, passo, alvo, fim - horas * 60)).fetchall()
    finally:
        conn.close()
    return {'passo_min': passo,
            'pontos': [[b * 60000, round(c, 1), round(cm, 1), round(r, 1), round(rm, 1)] for b, c, cm, r, rm in linhas]}


class Acumulador:
    """Soma as coletas de cada minuto; o minuto fecha quando chega uma coleta do minuto seguinte."""

    def __init__(self):
        self.minuto = None
        self.somas = {}

    def adicionar(self, ts, valores):
        """valores: {alvo: (cpu, ram)}. Devolve as linhas do minuto que fechou (ou None)."""
        minuto = int(ts // 60)
        fechado = None
        if self.minuto is not None and minuto != self.minuto:
            fechado = [(alvo, self.minuto, round(c / n, 2), round(r / n, 2)) for alvo, (c, r, n) in self.somas.items()]
            self.somas = {}
        self.minuto = minuto
        for alvo, (cpu, ram) in valores.items():
            if cpu is None or ram is None:
                continue
            s = self.somas.setdefault(alvo, [0.0, 0.0, 0])
            s[0] += cpu
            s[1] += ram
            s[2] += 1
        return fechado or None


class AcumuladorEstados:
    """Por minuto: fração das coletas com o serviço no ar e soma das linhas de erro novas."""

    def __init__(self):
        self.minuto = None
        self.somas = {}

    def adicionar(self, ts, valores):
        """valores: {alvo: (no_ar: bool, erros novos: int)}. Devolve as linhas do minuto que fechou."""
        minuto = int(ts // 60)
        fechado = None
        if self.minuto is not None and minuto != self.minuto:
            fechado = [(alvo, self.minuto, round(ok / n, 3), erros) for alvo, (ok, erros, n) in self.somas.items()]
            self.somas = {}
        self.minuto = minuto
        for alvo, (no_ar, erros) in valores.items():
            s = self.somas.setdefault(alvo, [0, 0, 0])
            s[0] += 1 if no_ar else 0
            s[1] += erros or 0
            s[2] += 1
        return fechado or None


class Gravador:
    """Thread que grava os minutos fechados e limpa o que passou de 7 dias uma vez por dia."""

    def __init__(self, arq=None):
        self.arq = arq
        self.fila = queue.Queue(maxsize=240)
        self._ultima_limpeza = 0.0

    def iniciar(self):
        threading.Thread(target=self._loop, name='monitor-historico', daemon=True).start()

    def enviar(self, linhas, tabela='pontos'):
        try:
            self.fila.put_nowait((tabela, linhas))
        except queue.Full:  # disco travado há horas: melhor perder pontos que acumular memória
            log.warning('Histórico: fila cheia, %d ponto(s) descartado(s)', len(linhas))

    def _loop(self):
        conn = None
        while True:
            tabela, linhas = self.fila.get()
            try:
                if conn is None:
                    conn = conectar(self.arq)
                gravar(conn, linhas, tabela)
                if time.time() - self._ultima_limpeza > 86400:
                    n = limpar(conn)
                    self._ultima_limpeza = time.time()
                    if n:
                        log.info('Histórico: %d linha(s) antiga(s) apagada(s)', n)
            except Exception:
                log.exception('Falha ao gravar o histórico de CPU/memória')
                if conn is not None:
                    conn.close()
                conn = None
