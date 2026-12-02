"""Leitura do servicos.json e caminhos do servidor (C:\\Servicos\\...)."""
import json
import os
import re
import threading
from pathlib import Path

PAINEL_DIR = Path(__file__).resolve().parent
INFRA_DIR = PAINEL_DIR.parent
SERVICOS_JSON = INFRA_DIR / 'servicos.json'
SCRIPTS_DIR = INFRA_DIR / 'scripts'
INFRA_REPO = 'painel-servidor'

_cache = {'mtime': None, 'dados': None}
_lock = threading.Lock()


def carregar():
    """servicos.json, relido sozinho quando o arquivo muda (ex.: depois de atualizar a infra)."""
    mtime = SERVICOS_JSON.stat().st_mtime
    with _lock:
        if _cache['mtime'] != mtime:
            with open(SERVICOS_JSON, encoding='utf-8-sig') as f:
                _cache['dados'] = json.load(f)
            _cache['mtime'] = mtime
        return _cache['dados']


def servicos():
    return carregar()['servicos']


def servico(sid):
    return next((s for s in servicos() if s['id'] == sid), None)


def externos():
    """Sistemas fora do gerenciador (só leitura): identificados por serviço do Windows OU processo.

    Entradas sem id válido, sem forma de identificar ou com id de um serviço gerenciado são
    ignoradas (um id repetido faria as rotas de ação aceitarem um externo).
    """
    ids = {s['id'] for s in servicos()}
    lista = []
    for e in carregar().get('externos', []):
        if not isinstance(e, dict) or not re.match(r'^[A-Za-z0-9._-]{1,80}$', str(e.get('id', ''))) or e['id'] in ids:
            continue
        if bool(e.get('servico_windows')) == bool(e.get('processo')):  # exatamente um dos dois
            continue
        lista.append(e)
    return lista


def reinicio_diario():
    """Horário do reinício agendado do servidor (tarefa Reinicio05AM)."""
    return carregar()['servidor'].get('reinicio_diario', '05:00')


def erp_web():
    return carregar().get('erp_web', [])


def build_erp_web(bid):
    return next((r for r in erp_web() if r['id'] == bid), None)


MANTER_BUILDS_PADRAO = 10


def manter_builds():
    """Quantos zips guardar por build ERP web (servidor.manter_builds; os mais antigos são apagados)."""
    n = carregar()['servidor'].get('manter_builds', MANTER_BUILDS_PADRAO)
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else MANTER_BUILDS_PADRAO


def secao(nome, padroes):
    """Seção opcional do servicos.json ("alertas", "backup", "relatorio", "homologacao") com os padrões
    preenchidos. Valor de tipo errado vale o padrão (um erro de digitação não derruba o painel)."""
    dados = carregar().get(nome)
    r = dict(padroes)
    if isinstance(dados, dict):
        for k, v in dados.items():
            p = padroes.get(k)
            if p is None:
                r[k] = v
            elif isinstance(p, bool):
                if isinstance(v, bool):
                    r[k] = v
            elif isinstance(p, (int, float)):
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    r[k] = v
            elif isinstance(v, type(p)):
                r[k] = v
    return r


def github_dono():
    """Organização do GitHub (última parte de servidor.github, ex.: empresa)."""
    return carregar()['servidor']['github'].rstrip('/').rsplit('/', 1)[-1]


def raiz():
    # PAINEL_RAIZ só para desenvolvimento fora do servidor.
    return Path(os.environ.get('PAINEL_RAIZ') or carregar()['servidor']['raiz'])


def dados_dir():
    return raiz() / 'painel'


def python_exe():
    return os.environ.get('PAINEL_PYTHON') or carregar()['servidor']['python']


def github_url(repo):
    return f"{carregar()['servidor']['github']}/{repo}.git"


def repos():
    """{repo: [serviços que rodam desse repositório]}, na ordem do servicos.json, mais a infra."""
    mapa = {}
    for s in servicos():
        mapa.setdefault(s['repo'], []).append(s)
    mapa.setdefault(INFRA_REPO, [])
    return mapa


def repo_dir(repo):
    # O painel roda de dentro da própria infra; os demais ficam em <raiz>\apps\<repo>.
    if repo == INFRA_REPO:
        return INFRA_DIR
    return raiz() / 'apps' / repo


def work_dir(s):
    d = repo_dir(s['repo'])
    return d / s['subdir'] if s.get('subdir') else d


def nome_servico(s):
    return f"empresa-{s['id']}"


def wrapper_exe(s):
    return raiz() / 'servicos' / s['id'] / f"{nome_servico(s)}.exe"


def log_dir(s):
    return raiz() / 'logs' / s['id']


def ler_json(arq, padrao):
    """JSON de estado do painel; ausente ou corrompido vira `padrao` (sem derrubar nada)."""
    try:
        with open(arq, encoding='utf-8') as f:
            dados = json.load(f)
        return dados if isinstance(dados, type(padrao)) else padrao
    except (OSError, ValueError):
        return padrao


def gravar_json(arq, dados):
    """Grava num .tmp e troca (um desligamento no meio não deixa arquivo pela metade)."""
    arq = Path(arq)
    arq.parent.mkdir(parents=True, exist_ok=True)
    tmp = arq.with_name(arq.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, arq)


def dentro_de(pasta, caminho):
    """True se o caminho resolvido fica diretamente dentro da pasta (conferir antes de apagar algo)."""
    try:
        return Path(caminho).resolve().parent == Path(pasta).resolve()
    except OSError:
        return False
