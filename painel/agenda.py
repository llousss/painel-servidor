"""Rotinas do painel: alertas (30 s), backup diário, relatório semanal, conferência semanal do servidor e
limpeza da auditoria. Uma thread só; o que demora (backup, conferência) vai para a fila de tarefas.

Estado em <raiz>\\painel\\agenda.json (o que já rodou), para o reinício diário das 05:00 não repetir nem
pular nada.
"""
import logging
import threading
import time
from datetime import datetime, timedelta

import acoes
import alertas as alertas_mod
import backup
import config
import contas
import notificacoes
import rede_impressoras
import relatorio
import tarefas

log = logging.getLogger(__name__)
INTERVALO = 30
CONFERENCIA_DIAS = 7
RELATORIO_RETENTAR = timedelta(hours=1)


def caminho():
    return config.dados_dir() / 'agenda.json'


class Agenda:
    def __init__(self, mon, fila, alertas):
        self.mon = mon
        self.fila = fila
        self.alertas = alertas
        self.desde = datetime.now()
        self._ultimo_relatorio_erro = None

    def iniciar(self):
        threading.Thread(target=self._loop, name='agenda', daemon=True).start()

    def _loop(self):
        time.sleep(60)  # deixa o monitor fazer as primeiras coletas (e o health checar) antes de julgar
        while True:
            try:
                self.ciclo()
            except Exception:
                log.exception('Falha na agenda do painel')
            time.sleep(INTERVALO)

    def _ocupado(self, s):
        """Tarefa rodando agora que mexe na produção do sistema (homologar/descartar só mexem na cópia de
        teste). Só "na fila" não conta: o sistema pode estar fora do ar esperando um deploy de 45 min."""
        alvos = (f"servico:{s['id']}", f"repo:{s['repo']}")
        return self.fila.rodando_para(alvos, ignorar_tipos=tarefas.SO_TESTE) is not None

    def condicoes(self, agora, snap=None, tela=False):
        """Condições dos alertas (e-mail) e, com `tela`, a base do "Precisa de atenção" (atencao.py)."""
        snap = snap or self.mon.instantaneo()
        if not snap.get('atualizado'):
            return None
        c = alertas_mod.cfg()
        extras = list(backup.condicoes(agora, self.desde))
        tok = alertas_mod.token_github(c, agora.date())
        if tok:
            extras.append(tok)
        try:
            extras += rede_impressoras.condicoes(agora)
        except Exception:  # noqa: BLE001 (falha aqui não pode calar os outros alertas)
            log.exception('Falha ao avaliar as impressoras')
        return alertas_mod.condicoes(snap, config.servicos(), config.externos(), self._ocupado, c, agora, extras, tela=tela)

    def ciclo(self, agora=None):
        agora = agora or datetime.now()
        conds = self.condicoes(agora)
        if conds is not None:
            self.alertas.ciclo(conds, agora)
        estado = config.ler_json(caminho(), {})
        antes = dict(estado)
        self._backup(agora, estado)
        self._relatorio(agora, estado)
        self._conferencia(agora, estado)
        if estado.get('auditoria_limpa') != agora.date().isoformat():
            n = contas.limpar_auditoria(agora)
            if n:
                log.info('Auditoria: %d registro(s) com mais de %d dias apagado(s)', n, contas.DIAS_AUDITORIA)
            estado['auditoria_limpa'] = agora.date().isoformat()
        if estado != antes:
            config.gravar_json(caminho(), estado)

    def _enfileirar(self, tipo, titulo, alvo, executar):
        try:
            self.fila.enfileirar(tipo, titulo, [alvo], executar, meta={'por': 'agenda'}, fila='manutencao')
        except tarefas.Ocupado:
            pass  # o mesmo já está rodando (pedido à mão): vale como o de hoje

    def _backup(self, agora, estado):
        if backup.devido(agora, estado.get('backup_dia')):
            self._enfileirar('backup', 'Backup diário', 'backup', backup.tarefa_backup(automatico=True))
            estado['backup_dia'] = agora.date().isoformat()

    def _relatorio(self, agora, estado):
        semana = '%d-%02d' % agora.isocalendar()[:2]
        if 'relatorio_semana' not in estado:
            estado['relatorio_semana'] = semana  # primeira subida: o primeiro relatório sai na semana seguinte
            return
        if not relatorio.devido(agora, estado['relatorio_semana']):
            return
        if self._ultimo_relatorio_erro and agora - self._ultimo_relatorio_erro < RELATORIO_RETENTAR:
            return
        if not notificacoes.configuracao()['configurado']:
            estado['relatorio_semana'] = semana  # sem e-mail: fica só na tela
            return
        r = relatorio.gerar(agora, mon=self.mon, fila=self.fila, alertas=self.alertas)
        try:
            notificacoes.enviar(relatorio.assunto(r), relatorio.texto(r), relatorio.html(r))
        except notificacoes.ErroEnvio as e:
            log.warning('Relatório semanal não enviado: %s', e)
            self._ultimo_relatorio_erro = agora
            return
        self._ultimo_relatorio_erro = None
        estado['relatorio_semana'] = semana
        estado['relatorio_enviado'] = agora.isoformat(timespec='seconds')

    def _conferencia(self, agora, estado):
        try:
            ultima = datetime.fromisoformat(estado.get('conferencia', ''))
        except ValueError:
            ultima = None
        if ultima and agora - ultima < timedelta(days=CONFERENCIA_DIAS):
            return
        if not ultima:  # primeira subida: começa a contar agora (a primeira sai daqui a 7 dias)
            estado['conferencia'] = agora.isoformat(timespec='seconds')
            return
        self._enfileirar('conferir', 'Conferir configuração do servidor', 'servidor', acoes.conferir_servidor())
        estado['conferencia'] = agora.isoformat(timespec='seconds')
