"""Alertas por e-mail: o que hoje só aparece em "Precisa de atenção" passa a chegar na caixa da TI.

A cada ciclo (agenda.py, 30 s) as condições são recalculadas a partir do retrato do monitor. Cada
problema tem uma chave estável; o e-mail sai quando ele dura mais que a carência, um lembrete a cada
`lembrete_horas` enquanto continuar e um "resolvido" quando some (para os tipos em que faz sentido).
Tudo o que sai num ciclo vai num e-mail só. Estado e histórico em <raiz>\\painel\\alertas.json, para um
reinício do painel não repetir os avisos.

Configuração (servicos.json, seção "alertas", opcional): carencia_min, lembrete_horas, disco_min_gb,
ram_max_pct, ram_carencia_min, reinicios_24h, erros_no_log, token_dias.
"""
import logging
import os
import threading
from datetime import date, datetime, timedelta
from html import escape

import boots
import config
import monitor
import notificacoes

log = logging.getLogger(__name__)
PADROES = {'enviar_email': True, 'carencia_min': 3, 'lembrete_horas': 6, 'disco_min_gb': 10, 'ram_max_pct': 95, 'ram_carencia_min': 10,
           'reinicios_24h': 3, 'erros_no_log': True, 'token_dias': 15}
MAX_HISTORICO = 500
RETENTAR = timedelta(minutes=10)
JANELA_BOOT = boots.JANELA  # logo depois do boot, quem está fora é assunto do resumo do boot


def cfg():
    return config.secao('alertas', PADROES)


def caminho():
    return config.dados_dir() / 'alertas.json'


def _iso(d):
    return d.isoformat(timespec='seconds')


def condicao(tipo, nivel, titulo, texto='', carencia_s=0, lembrete_h=0, resolvido=True):
    return {'tipo': tipo, 'nivel': nivel, 'titulo': titulo, 'texto': texto, 'carencia_s': carencia_s,
            'lembrete_h': lembrete_h, 'resolvido': resolvido}


def condicoes(snap, servicos, externos, ocupado, c, agora, extras=(), tela=False):
    """Problemas de agora: {chave: condição}. `ocupado(s)` diz se há tarefa rodando no sistema/repositório
    (parada planejada: não alerta). `extras`: condições prontas de outros módulos (backup, token).

    É a mesma lista do "Precisa de atenção" da tela (atencao.py). Com `tela`, quem está fora logo depois do
    boot também entra: o e-mail espera o resumo do boot, a tela mostra na hora."""
    r = {}
    maquina = snap.get('maquina') or {}
    try:
        boot = datetime.fromisoformat(maquina['boot'])
    except (KeyError, TypeError, ValueError):
        boot = None
    perto_do_boot = not tela and boot is not None and agora - boot < JANELA_BOOT
    carencia = max(0, c['carencia_min']) * 60
    for s in servicos:
        st = (snap.get('servicos') or {}).get(s['id']) or {}
        sid, nome = s['id'], s['nome']
        problema = None if s.get('painel') else monitor.problema(st)
        if problema and not perto_do_boot and not ocupado(s):
            r[f'fora:{sid}'] = condicao('fora', 'erro', f'{nome} {problema}',
                                     'Sistema crítico.' if s.get('critico') else '', carencia, c['lembrete_horas'])
        n = st.get('reinicios_24h') or 0
        if c['reinicios_24h'] and n >= c['reinicios_24h']:
            r[f'instavel:{sid}'] = condicao('instavel', 'alerta', f'{nome} reiniciou sozinho {n} vezes em 24h',
                                         'Pode estar caindo e voltando.', resolvido=False)
        en = st.get('erros_novos') or {}
        if c['erros_no_log'] and st.get('estado') == 'running' and (en.get('n') or 0) > 0:
            r[f"erros:{sid}:{en.get('desde')}"] = condicao(
                'erros', 'alerta', f"{nome} escreveu {en['n']} {'linha' if en['n'] == 1 else 'linhas'} de erro no log",
                f"Última: {en['ultima']}" if en.get('ultima') else '', resolvido=False)
    for e in externos:
        st = (snap.get('externos') or {}).get(e['id']) or {}
        if st.get('estado') == 'stopped' and not perto_do_boot:
            r[f"externo:{e['id']}"] = condicao('externo', 'alerta', f"{e.get('nome') or e['id']} (fora do gerenciador) está parado",
                                            'Verificar com o fornecedor.', carencia, c['lembrete_horas'])
    b = snap.get('boot_resumo') or {}
    if b.get('concluido'):
        nomes = {s['id']: s['nome'] for s in servicos}
        if b.get('nao_voltaram'):
            lista = ', '.join(nomes.get(i, i) for i in b['nao_voltaram'])
            r[f"boot:{b['boot']}"] = condicao('boot', 'erro', f'Depois do reinício do servidor, não voltaram: {lista}',
                                          f"Boot {b['boot'][:16].replace('T', ' ')}.", resolvido=False)
        if b.get('no_horario') is False:
            r[f"boot-fora-hora:{b['boot']}"] = condicao('boot', 'alerta', f"O servidor reiniciou fora de hora ({b['boot'][:16].replace('T', ' ')})",
                                                    'Queda de energia ou reinício manual?', resolvido=False)
    livre = maquina.get('disco_livre_gb')
    if livre is not None and livre < c['disco_min_gb']:
        r['disco'] = condicao('disco', 'erro' if livre < c['disco_min_gb'] / 2 else 'alerta',
                           f'Pouco espaço em disco no servidor: {livre:.1f} GB livres',
                           'Builds, logs, backups e atualizações podem falhar.', lembrete_h=24)
    ram = maquina.get('ram')
    if ram is not None and ram >= c['ram_max_pct']:
        r['ram'] = condicao('ram', 'alerta', f'Memória do servidor em {ram:.0f}%', 'Veja no painel quem está usando mais.',
                         max(0, c['ram_carencia_min']) * 60, c['lembrete_horas'])
    for chave, cond in extras:
        r[chave] = cond
    return r


def token_github(c, hoje=None):
    """Condição do token de leitura do GitHub (vence em 2027-09-23 hoje), ou None."""
    exp = os.environ.get('GITHUB_TOKEN_EXPIRA')
    if not os.environ.get('GITHUB_TOKEN'):
        return ('token-github', condicao('token', 'erro', 'Token do GitHub não configurado no painel',
                                      'Rode scripts\\configurar-token-github.ps1 no servidor.', lembrete_h=24 * 7, resolvido=False))
    try:
        dias = (date.fromisoformat(exp) - (hoje or date.today())).days
    except (TypeError, ValueError):
        return None
    if dias > c['token_dias']:
        return None
    titulo = 'Token do GitHub do painel vencido' if dias < 0 else f'Token do GitHub do painel vence em {dias} dia(s)'
    return ('token-github', condicao('token', 'erro' if dias <= 3 else 'alerta', titulo,
                                  'Gere outro no GitHub e rode scripts\\configurar-token-github.ps1 no servidor.',
                                  lembrete_h=24 * 7, resolvido=False))


class Alertas:
    def __init__(self, arq=None, enviar=None):
        self.arq = arq
        self._enviar = enviar or notificacoes.enviar
        dados = config.ler_json(arq or caminho(), {})
        self.ativos = dados.get('ativos') if isinstance(dados.get('ativos'), dict) else {}
        self.historico = dados.get('historico') if isinstance(dados.get('historico'), list) else []
        self._eventos = []  # avisos de uma vez só (ex.: atualização que falhou), saem no próximo ciclo
        self._pendentes = []  # itens de um envio que falhou, reenviados com o próximo lote
        self._proxima_tentativa = None
        self._lock = threading.Lock()

    def _gravar(self):
        try:
            config.gravar_json(self.arq or caminho(), {'ativos': self.ativos, 'historico': self.historico[-MAX_HISTORICO:]})
        except OSError:
            log.exception('Falha ao gravar alertas.json')

    def evento(self, nivel, titulo, texto=''):
        """Aviso pontual (não tem "resolvido"): sai no próximo ciclo."""
        with self._lock:
            self._eventos.append({'tipo': 'evento', 'nivel': nivel, 'titulo': titulo, 'texto': texto})

    def processar(self, conds, agora):
        """Aplica as condições ao estado e devolve os itens a enviar: [(tipo do aviso, item)]."""
        saida = []
        with self._lock:
            for chave, cnd in conds.items():
                e = self.ativos.get(chave)
                if e is None:
                    e = self.ativos[chave] = {'inicio': _iso(agora), 'notificado': None, 'ultimo_envio': None}
                e.update({k: cnd[k] for k in ('tipo', 'nivel', 'titulo', 'texto', 'resolvido', 'lembrete_h')})
                inicio = datetime.fromisoformat(e['inicio'])
                if not e['notificado']:
                    if (agora - inicio).total_seconds() >= cnd['carencia_s']:
                        saida.append(('problema', chave, e))
                elif cnd['lembrete_h'] and agora - datetime.fromisoformat(e['ultimo_envio']) >= timedelta(hours=cnd['lembrete_h']):
                    saida.append(('lembrete', chave, e))
            for chave in [k for k in self.ativos if k not in conds]:
                e = self.ativos.pop(chave)
                if e.get('notificado') and e.get('resolvido'):
                    saida.append(('resolvido', chave, dict(e, fim=_iso(agora))))
            saida += [('evento', None, ev) for ev in self._eventos]
            self._eventos = []
        return saida

    def ciclo(self, conds, agora=None):
        agora = agora or datetime.now()
        itens = self.processar(conds, agora)
        with self._lock:
            itens = self._pendentes + itens
            self._pendentes = []
            if not itens:
                return None
            if self._proxima_tentativa and agora < self._proxima_tentativa:
                # Problemas e lembretes voltam sozinhos no próximo ciclo (não foram marcados como avisados).
                self._pendentes = [i for i in itens if i[0] in ('resolvido', 'evento')]
                return None
        ligado = cfg()['enviar_email']
        configurado = ligado and notificacoes.configuracao()['configurado']
        erro = None
        if not ligado:
            erro = 'envio por e-mail desligado'
        elif configurado:
            assunto, texto, html = montar_email(itens, agora)
            try:
                self._enviar(assunto, texto, html)
            except notificacoes.ErroEnvio as e:
                erro = str(e)
                log.warning('Alerta por e-mail não enviado: %s', erro)
        else:
            erro = 'e-mail não configurado'
        with self._lock:
            if configurado and erro:
                # Reenvia com o próximo lote (sem marcar como avisado), no máximo a cada 10 min.
                self._pendentes = [i for i in itens if i[0] in ('resolvido', 'evento')]
                self._proxima_tentativa = agora + RETENTAR
            else:
                self._proxima_tentativa = None
                for tipo, chave, e in itens:
                    if chave and chave in self.ativos and tipo in ('problema', 'lembrete'):
                        self.ativos[chave]['notificado'] = self.ativos[chave]['notificado'] or _iso(agora)
                        self.ativos[chave]['ultimo_envio'] = _iso(agora)
            for tipo, chave, e in itens:
                self.historico.append({'quando': _iso(agora), 'aviso': tipo, 'chave': chave, 'tipo': e.get('tipo'),
                                       'nivel': e.get('nivel'), 'titulo': e.get('titulo'), 'texto': e.get('texto'),
                                       'inicio': e.get('inicio'), 'fim': e.get('fim'),
                                       'enviado': erro is None, 'erro': erro})
            self.historico = self.historico[-MAX_HISTORICO:]
            self._gravar()
        return erro

    def publico(self):
        with self._lock:
            ativos = [{'chave': k, **{c: v.get(c) for c in ('tipo', 'nivel', 'titulo', 'texto', 'inicio', 'notificado')}}
                      for k, v in self.ativos.items()]
            return {'ativos': sorted(ativos, key=lambda a: a['inicio']), 'historico': list(reversed(self.historico[-100:])),
                    'pendentes': len(self._pendentes),
                    'proxima_tentativa': _iso(self._proxima_tentativa) if self._proxima_tentativa else None}

    def do_periodo(self, inicio, fim):
        with self._lock:
            return [h for h in self.historico if inicio <= h['quando'] < fim]


def _duracao(e):
    try:
        s = (datetime.fromisoformat(e['fim']) - datetime.fromisoformat(e['inicio'])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return ''
    m = round(s / 60)
    return f' (durou {m // 60}h{m % 60:02d})' if m >= 60 else f' (durou {max(m, 1)} min)'


def url_painel():
    return os.environ.get('PAINEL_URL') or 'http://localhost:8099'


def montar_email(itens, agora):
    secoes = (('problema', 'Problemas novos'), ('evento', 'Avisos'), ('lembrete', 'Continuam com problema'),
              ('resolvido', 'Resolvidos'))
    grupos = {k: [e for t, _, e in itens if t == k] for k, _ in secoes}
    novos = grupos['problema'] + grupos['evento']
    if novos:
        assunto = f'{len(novos)} problema(s): {novos[0]["titulo"]}' if len(novos) > 1 else novos[0]['titulo']
    elif grupos['lembrete']:
        assunto = f"Ainda com problema: {grupos['lembrete'][0]['titulo']}"
    else:
        assunto = f"Resolvido: {grupos['resolvido'][0]['titulo']}"
    linhas, html = [], []
    for k, titulo in secoes:
        if not grupos[k]:
            continue
        linhas.append(f'{titulo}:')
        html.append(f'<h3 style="margin:16px 0 6px;font-size:15px">{escape(titulo)}</h3><ul style="margin:0;padding-left:20px">')
        for e in grupos[k]:
            extra = _duracao(e) if k == 'resolvido' else (f" (desde {e['inicio'][11:16]})" if k == 'lembrete' and e.get('inicio') else '')
            linhas.append(f"- {e['titulo']}{extra}" + (f"\n  {e['texto']}" if e.get('texto') else ''))
            cor = {'erro': '#b42318', 'alerta': '#b54708'}.get(e.get('nivel'), '#344054')
            html.append(f'<li style="margin-bottom:6px"><strong style="color:{cor}">{escape(e["titulo"])}</strong>{escape(extra)}'
                        + (f'<br><span style="color:#475467">{escape(e["texto"])}</span>' if e.get('texto') else '') + '</li>')
        html.append('</ul>')
        linhas.append('')
    rodape = f'Painel: {url_painel()} · {agora:%d/%m/%Y %H:%M}'
    texto = '\n'.join(linhas) + rodape
    corpo = (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#101828">{"".join(html)}'
             f'<p style="color:#667085;font-size:12px;margin-top:18px">{escape(rodape)}</p></div>')
    return assunto, texto, corpo
