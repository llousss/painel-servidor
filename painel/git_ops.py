"""Git sem credencial gravada no servidor.

O painel roda como LocalSystem e os clones são do Administrador, então:
- "-c safe.directory=*" em cada comando (sem mexer na configuração global);
- "-c credential.helper=" para o Git Credential Manager nunca abrir janela;
- o token vai só no ambiente do processo (GIT_CONFIG_*), fora da linha de comando e dos logs.
"""
import base64
import os
import subprocess
import threading
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_BASE = ['git', '-c', 'credential.helper=', '-c', 'safe.directory=*']
_travas = {}
_travas_lock = threading.Lock()


class GitErro(Exception):
    pass


def trava(repo_dir):
    """Lock por clone: o fetch do monitor e uma tarefa (fetch/merge/reset) nunca rodam juntos no
    mesmo repositório (dois fetch ao mesmo tempo dão "cannot lock ref")."""
    chave = os.path.normcase(str(Path(repo_dir).resolve()))
    with _travas_lock:
        return _travas.setdefault(chave, threading.Lock())


def ambiente(token=None):
    segredos = ('GITHUB_TOKEN', 'SECRET_KEY', 'PAINEL_SENHA_HASH', 'SQL_REPO_TOKEN', 'DB_USERNAME', 'DB_PASSWORD',
                'SMTP_SENHA', 'BACKUP_USUARIO', 'BACKUP_SENHA')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_CONFIG_') and k not in segredos}
    # GIT_OPTIONAL_LOCKS=0: o "git status" da coleta não segura o index.lock (um merge/reset de uma
    # tarefa no mesmo instante falharia com "index.lock: File exists").
    env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GIT_OPTIONAL_LOCKS='0')
    if token:
        basic = base64.b64encode(f'x-access-token:{token}'.encode()).decode()
        env.update(GIT_CONFIG_COUNT='1',
                   GIT_CONFIG_KEY_0='http.https://github.com/.extraheader',
                   GIT_CONFIG_VALUE_0=f'Authorization: Basic {basic}')
    return env


def comando(repo_dir, *args):
    return _BASE + ['-C', str(repo_dir), *args]


def mostrar(*args):
    """Versão curta do comando para o log da tarefa."""
    return 'git ' + subprocess.list2cmdline([str(a) for a in args])


def comando_clone(url, destino):
    return _BASE + ['clone', '--no-checkout', url, str(destino)]


def _rodar(cmd, nome, token, timeout):
    p = subprocess.run(cmd, capture_output=True, env=ambiente(token),
                       timeout=timeout, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise GitErro(p.stderr.decode('utf-8', 'replace').strip() or f'git {nome} falhou ({p.returncode})')
    return p.stdout.decode('utf-8', 'replace').strip()


def git(repo_dir, *args, token=None, timeout=60):
    return _rodar(comando(repo_dir, *args), args[0], token, timeout)


def git_bytes(repo_dir, *args, timeout=60):
    """Saída crua (sem decodificar), para "git show <commit>:<arquivo>" de scripts em UTF-16/cp1252."""
    p = subprocess.run(comando(repo_dir, *args), capture_output=True, env=ambiente(None),
                       timeout=timeout, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise GitErro(p.stderr.decode('utf-8', 'replace').strip() or f'git {args[0]} falhou ({p.returncode})')
    return p.stdout


def ls_remote(url, branch, token, timeout=60):
    """SHA do branch no GitHub sem precisar de clone (builds de repositórios que não rodam no servidor)."""
    saida = _rodar(_BASE + ['ls-remote', url, f'refs/heads/{branch}'], 'ls-remote', token, timeout)
    if not saida:
        raise GitErro(f'o branch {branch} não existe no GitHub')
    return saida.split()[0]


def fetch(repo_dir, token, timeout=120):
    git(repo_dir, 'fetch', '--prune', 'origin', token=token, timeout=timeout)


def info(repo_dir):
    """Versão local x origin/<branch> (do último fetch). Não acessa a rede."""
    repo_dir = Path(repo_dir)
    if not (repo_dir / '.git').exists():
        return {'existe': False}
    r = {'existe': True, 'erro': None}
    try:
        r['branch'] = git(repo_dir, 'rev-parse', '--abbrev-ref', 'HEAD')
        sha, curto, assunto, data = git(repo_dir, 'log', '-1', '--format=%H%x1f%h%x1f%s%x1f%cI').split('\x1f')
        r.update(sha=sha, curto=curto, assunto=assunto, data=data)
        r['alterado'] = bool(git(repo_dir, 'status', '--porcelain', '--untracked-files=no'))
        remoto = f"origin/{r['branch']}"
        r['remoto'] = remoto
        try:
            atras, frente = git(repo_dir, 'rev-list', '--left-right', '--count', f'{remoto}...HEAD').split()
            r['atras'], r['frente'] = int(atras), int(frente)
            r['remoto_sha'] = git(repo_dir, 'rev-parse', remoto)
            r['remoto_curto'] = r['remoto_sha'][:7]
        except GitErro:
            r['atras'] = r['frente'] = None
        r['novos'] = []
        if r.get('atras'):
            saida = git(repo_dir, 'log', '-n', '30', '--format=%h%x1f%s%x1f%an%x1f%cI', f'HEAD..{remoto}')
            r['novos'] = [dict(zip(('curto', 'assunto', 'autor', 'data'), l.split('\x1f'))) for l in saida.splitlines()]
        fetch_head = repo_dir / '.git' / 'FETCH_HEAD'
        r['ultima_busca'] = fetch_head.stat().st_mtime if fetch_head.exists() else None
    except (GitErro, subprocess.TimeoutExpired, ValueError) as e:
        r['erro'] = str(e)
    return r
