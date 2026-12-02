"""Resultado dos testes do GitHub Actions (CI) para um commit.

O painel consulta a API do GitHub com o mesmo token de leitura do .env (GITHUB_TOKEN). O token precisa,
além de "Contents: Read-only", de "Actions: Read-only"; sem isso a resposta é 403/404 e a tela mostra
"sem permissão". Resultado final (sucesso/falha) fica em cache pelo commit; "rodando" é reconsultado.

Estados: sucesso | falha | rodando | sem_ci (repositório sem workflow ou commit sem execução) |
sem_permissao | erro.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict

import config

log = logging.getLogger(__name__)
API = 'https://api.github.com'
TIMEOUT = 15
FINAIS = ('sucesso', 'falha')
REPETIR_S = 90  # "rodando"/"erro": no máximo uma consulta por commit a cada 90 s (limite da API: 5000/h)
MAX_CACHE = 300
FALHAS = ('failure', 'timed_out', 'startup_failure', 'action_required')
_cache = OrderedDict()  # (repo, sha) -> resultado
_lock = threading.Lock()


def _get(caminho, token):
    req = urllib.request.Request(API + caminho, headers={
        'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'painel-empresa'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (URL fixa do GitHub)
        return json.loads(r.read().decode('utf-8'))


def resumir(runs):
    """Junta as execuções de um commit: vale a mais recente de cada workflow."""
    ultimas = {}
    for run in sorted(runs, key=lambda r: r.get('run_started_at') or r.get('created_at') or ''):
        ultimas[run.get('workflow_id') or run.get('name')] = run
    if not ultimas:
        return {'estado': 'sem_ci'}
    lista = list(ultimas.values())
    rodando = [r for r in lista if r.get('status') != 'completed']
    falhas = [r for r in lista if r.get('status') == 'completed' and r.get('conclusion') in FALHAS]
    principal = (falhas or rodando or lista)[0]
    estado = 'falha' if falhas else 'rodando' if rodando else (
        'sucesso' if all(r.get('conclusion') in ('success', 'skipped', 'neutral') for r in lista) else 'falha')
    if not falhas and estado == 'falha':  # ex.: cancelled
        principal = next(r for r in lista if r.get('conclusion') not in ('success', 'skipped', 'neutral'))
    return {'estado': estado, 'nome': principal.get('name'), 'url': principal.get('html_url'),
            'conclusao': principal.get('conclusion'), 'quando': principal.get('updated_at'),
            'execucoes': len(lista)}


def consultar(repo, sha, token):
    if not token:
        return {'estado': 'erro', 'erro': 'GITHUB_TOKEN não configurado'}
    dono = config.github_dono()
    try:
        dados = _get(f'/repos/{dono}/{repo}/actions/runs?head_sha={sha}&per_page=30', token)
        r = resumir(dados.get('workflow_runs') or [])
        if r['estado'] == 'sem_ci':
            wf = _get(f'/repos/{dono}/{repo}/actions/workflows?per_page=1', token)
            r['sem_workflow'] = not wf.get('total_count')
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return {'estado': 'sem_permissao', 'erro': 'o token do painel precisa de "Actions: Read-only" no GitHub'}
        return {'estado': 'erro', 'erro': f'GitHub respondeu {e.code}'}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {'estado': 'erro', 'erro': f'sem resposta do GitHub ({type(e).__name__})'}
    return r


def status(repo, sha, token, forcar=False):
    """Do cache quando dá; consulta o GitHub quando não há resultado final ou passou o intervalo."""
    if not sha:
        return None
    chave = (repo, sha)
    with _lock:
        c = _cache.get(chave)
    # Sem CI ou sem permissão quase nunca muda para o mesmo commit: reconsulta a cada 15 min.
    intervalo = 900 if c and c['estado'] in ('sem_ci', 'sem_permissao') else REPETIR_S
    if c and not forcar and (c['estado'] in FINAIS or time.time() - c['_em'] < intervalo):
        return {k: v for k, v in c.items() if k != '_em'}
    r = consultar(repo, sha, token)
    r['_em'] = time.time()
    with _lock:
        _cache[chave] = r
        _cache.move_to_end(chave)
        while len(_cache) > MAX_CACHE:
            _cache.popitem(last=False)
    return {k: v for k, v in r.items() if k != '_em'}


def em_cache(repo, sha):
    with _lock:
        c = _cache.get((repo, sha))
    return {k: v for k, v in c.items() if k != '_em'} if c else None
