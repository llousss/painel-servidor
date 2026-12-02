"""Relatório semanal: disponibilidade de cada sistema, quedas, erros, deploys, backups e alertas.

Gerado a partir do que o painel já guarda (historico.db, boots.json, tarefas, backup, alertas,
auditoria). Sai por e-mail toda semana (seção "relatorio" do servicos.json: dia_semana 1 = segunda,
horario) e pode ser visto na aba Operação a qualquer momento.
"""
from datetime import datetime, timedelta
from html import escape

import alertas as alertas_mod
import backup
import boots
import config
import contas
import historico

PADROES = {'ativo': True, 'dia_semana': 1, 'horario': '07:30'}
TIPOS_DEPLOY = ('atualizar', 'voltar', 'homologar', 'publicar')


def cfg():
    return config.secao('relatorio', PADROES)


def _pct(ok, minutos):
    return round(100 * ok / minutos, 2) if minutos else None


def gerar(fim=None, dias=7, mon=None, fila=None, alertas=None):
    fim = (fim or datetime.now()).replace(second=0, microsecond=0)
    inicio = fim - timedelta(days=dias)
    anterior = historico.disponibilidade(inicio - timedelta(days=dias), inicio)
    atual = historico.disponibilidade(inicio, fim)
    minutos_periodo = dias * 1440
    reinicios = {}
    if mon:
        for s in config.servicos():
            reinicios[s['id']] = sum(1 for t in mon.reinicios(s['id']) if inicio <= t < fim)
    tarefas = [t for t in (fila.listar(limite=300) if fila else []) if inicio.isoformat() <= (t.get('criada') or '') < fim.isoformat()]
    deploys = [t for t in tarefas if t['tipo'] in TIPOS_DEPLOY]
    sistemas = []
    for s in config.servicos():
        if s.get('painel'):
            continue
        a = atual.get(s['id'])
        if not a:
            continue
        p = anterior.get(s['id'])
        fora_min = round(a['minutos'] - a['ok'])
        sistemas.append({
            'id': s['id'], 'nome': s['nome'], 'critico': bool(s.get('critico')),
            'disponibilidade': _pct(a['ok'], a['minutos']),
            'anterior': _pct(p['ok'], p['minutos']) if p else None,
            'fora_min': fora_min, 'cobertura': round(100 * a['minutos'] / minutos_periodo, 1),
            'erros': a['erros'], 'reinicios': reinicios.get(s['id'], 0),
            'deploys': sum(1 for t in deploys if f"repo:{s['repo']}" in t['alvos']),
        })
    sistemas.sort(key=lambda x: (x['disponibilidade'] if x['disponibilidade'] is not None else 101, x['nome']))
    boots_periodo = []
    for b in boots.carregar():
        if inicio.isoformat() <= b['boot'] < fim.isoformat():
            r = boots.resumir(b)
            if not r['total']:
                continue
            boots_periodo.append({'boot': b['boot'], 'no_horario': r['no_horario'], 'total': r['total'],
                                  'voltaram': r['voltaram'], 'maior_segundos': r['maior_segundos'],
                                  'nao_voltaram': r['nao_voltaram']})
    bk = [h for h in backup.historico() if inicio.isoformat() <= (h.get('criado') or '') < fim.isoformat()]
    avisos = alertas.do_periodo(inicio.isoformat(), fim.isoformat()) if alertas else []
    problemas = [a for a in avisos if a['aviso'] in ('problema', 'evento')]
    acoes = contas.auditoria(limite=2000, desde=inicio.isoformat())
    por_usuario = {}
    for a in acoes:
        if a['acao'] not in ('login', 'login_falhou') and a['quando'] < fim.isoformat():
            por_usuario[a['login'] or '?'] = por_usuario.get(a['login'] or '?', 0) + 1
    snap = mon.instantaneo() if mon else {}
    return {
        'inicio': inicio.isoformat(timespec='minutes'), 'fim': fim.isoformat(timespec='minutes'), 'dias': dias,
        'gerado': datetime.now().isoformat(timespec='seconds'),
        'sistemas': sistemas,
        'maquina': historico.resumo_maquina(inicio, fim),
        'disco_livre_gb': (snap.get('maquina') or {}).get('disco_livre_gb'),
        'boots': boots_periodo,
        'deploys': [{'titulo': t['titulo'], 'status': t['status'], 'quando': t['criada'], 'resultado': t.get('resultado'),
                     'por': (t.get('meta') or {}).get('por'), 'voltou': bool((t.get('meta') or {}).get('voltou_para'))}
                    for t in deploys],
        'backups': {'total': len(bk), 'ok': sum(1 for h in bk if h.get('ok')),
                    'falhas': [{'quando': h['criado'], 'erro': h.get('erro')} for h in bk if not h.get('ok')],
                    'ultimo': bk[0] if bk else (backup.historico() or [None])[0]},
        'alertas': {'total': len(problemas), 'lista': [{'quando': a['quando'], 'nivel': a['nivel'], 'titulo': a['titulo']}
                                                       for a in problemas[-30:]]},
        'acoes_por_usuario': por_usuario,
    }


def _fmt_pct(v):
    return '—' if v is None else f'{v:.2f}%'.replace('.', ',')


def _fmt_min(m):
    return f'{m // 60}h{m % 60:02d}' if m >= 60 else f'{m} min'


def _dt(iso):
    try:
        return datetime.fromisoformat(iso).strftime('%d/%m %H:%M')
    except (TypeError, ValueError):
        return iso or ''


def assunto(r):
    piores = [s for s in r['sistemas'] if s['disponibilidade'] is not None and s['disponibilidade'] < 99]
    base = f"Relatório semanal {_dt(r['inicio'])[:5]} a {_dt(r['fim'])[:5]}"
    return base + (f' · {len(piores)} sistema(s) abaixo de 99%' if piores else ' · todos acima de 99%')


def texto(r):
    l = [f"Relatório semanal do servidor ({_dt(r['inicio'])} a {_dt(r['fim'])})", '']
    l.append('Disponibilidade (semana anterior entre parênteses):')
    for s in r['sistemas']:
        extra = []
        if s['fora_min']:
            extra.append(f"fora {_fmt_min(s['fora_min'])}")
        if s['reinicios']:
            extra.append(f"{s['reinicios']} queda(s)")
        if s['erros']:
            extra.append(f"{s['erros']} linha(s) de erro")
        if s['deploys']:
            extra.append(f"{s['deploys']} deploy(s)")
        l.append(f"- {s['nome']}: {_fmt_pct(s['disponibilidade'])} ({_fmt_pct(s['anterior'])})" + (f" · {', '.join(extra)}" if extra else ''))
    m = r['maquina']
    if m:
        l += ['', f"Servidor: CPU média {m['cpu_media']}% (pico {m['cpu_pico']}%), memória média {m['ram_media']}% (pico {m['ram_pico']}%)"
              + (f", disco livre {r['disco_livre_gb']} GB" if r['disco_livre_gb'] is not None else '')]
    if r['boots']:
        l += ['', 'Reinícios do servidor:']
        for b in r['boots']:
            l.append(f"- {_dt(b['boot'])}{'' if b['no_horario'] else ' (fora de hora)'}: {b['voltaram']}/{b['total']} voltaram"
                     + (f"; não voltaram: {', '.join(b['nao_voltaram'])}" if b['nao_voltaram'] else ''))
    l += ['', f"Deploys: {len(r['deploys'])}"]
    for d in r['deploys']:
        l.append(f"- {_dt(d['quando'])} {d['titulo']}: {d['status']}{' (voltou sozinho)' if d['voltou'] else ''}"
                 + (f" · por {d['por']}" if d['por'] else ''))
    b = r['backups']
    l += ['', f"Backups: {b['ok']} de {b['total']} ok" + (f"; falhas: {', '.join(_dt(f['quando']) for f in b['falhas'])}" if b['falhas'] else '')]
    l += ['', f"Alertas enviados: {r['alertas']['total']}"]
    for a in r['alertas']['lista'][-10:]:
        l.append(f"- {_dt(a['quando'])} {a['titulo']}")
    if r['acoes_por_usuario']:
        l += ['', 'Ações no painel por usuário: ' + ', '.join(f'{u} ({n})' for u, n in sorted(r['acoes_por_usuario'].items()))]
    l += ['', f'Painel: {alertas_mod.url_painel()}']
    return '\n'.join(l)


def html(r):
    cor = lambda v: '#b42318' if v is not None and v < 99 else '#b54708' if v is not None and v < 99.9 else '#067647'  # noqa: E731
    td = 'style="padding:4px 10px;border-bottom:1px solid #eaecf0"'
    linhas = ''.join(
        f'<tr><td {td}>{escape(s["nome"])}{" <small>(crítico)</small>" if s["critico"] else ""}</td>'
        f'<td {td} align="right"><strong style="color:{cor(s["disponibilidade"])}">{_fmt_pct(s["disponibilidade"])}</strong></td>'
        f'<td {td} align="right" style="color:#667085">{_fmt_pct(s["anterior"])}</td>'
        f'<td {td} align="right">{_fmt_min(s["fora_min"]) if s["fora_min"] else "—"}</td>'
        f'<td {td} align="right">{s["reinicios"] or "—"}</td><td {td} align="right">{s["erros"] or "—"}</td>'
        f'<td {td} align="right">{s["deploys"] or "—"}</td></tr>' for s in r['sistemas'])
    th = 'style="padding:4px 10px;text-align:right;color:#475467;font-weight:600;border-bottom:2px solid #d0d5dd"'
    tabela = (f'<table style="border-collapse:collapse;font-size:13px"><tr><th {th} align="left">Sistema</th><th {th}>No ar</th>'
              f'<th {th}>Semana anterior</th><th {th}>Fora</th><th {th}>Quedas</th><th {th}>Erros no log</th><th {th}>Deploys</th></tr>'
              f'{linhas}</table>')
    resto = escape(texto(r).split('\n\n', 2)[-1]) if r['sistemas'] else escape(texto(r))
    return (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#101828">'
            f'<h2 style="font-size:18px;margin:0 0 4px">Relatório semanal do servidor</h2>'
            f'<p style="color:#475467;margin:0 0 14px">{_dt(r["inicio"])} a {_dt(r["fim"])}</p>{tabela}'
            f'<pre style="font-family:Segoe UI,Arial,sans-serif;white-space:pre-wrap;margin-top:16px">{resto}</pre></div>')


def devido(agora, ultima_semana):
    """True se já passou do dia/horário do relatório nesta semana e ele ainda não foi enviado (com o painel
    fora no dia certo, sai no dia seguinte)."""
    c = cfg()
    if not c['ativo']:
        return False
    try:
        h, m = (int(x) for x in c['horario'].split(':'))
    except ValueError:
        h, m = 7, 30
    semana = '%d-%02d' % agora.isocalendar()[:2]
    if semana == ultima_semana or agora.isoweekday() < c['dia_semana']:
        return False
    return agora.isoweekday() > c['dia_semana'] or agora >= agora.replace(hour=h, minute=m, second=0, microsecond=0)
