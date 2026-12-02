"""Usuários de um sistema (criar, renomear, trocar senha, ativar/desativar, remover) pelo painel.

O painel não conhece o banco de cada sistema: ele chama o script que o próprio sistema expõe,
declarado no servicos.json:

    "usuarios": {"comando": "usuarios.py", "texto": "...", "login_rotulo": "...", "senha_min": 10}

`texto` (explicação no topo do diálogo), `login_rotulo` e `senha_min` são opcionais; servem só para a
tela (quem valida de verdade é o script do sistema).

Contrato (ver o usuarios.py do aviso-chegada): `<.venv>\\Scripts\\python.exe <comando> json`, na pasta
do sistema, com um pedido JSON na entrada e a resposta JSON na última linha da saída:
    entrada: {"acao": "listar|criar|alterar|senha|ativar|desativar|remover", "login", "nome", "senha"}
    saída:   {"ok": true, "usuarios": [{"login", "nome", "ativo", "criado_em"}]} | {"ok": false, "erro"}
A senha vai pela entrada (não aparece na lista de processos nem no log) e nunca volta.
"""
import json
import subprocess
import sys
from pathlib import Path

import config
import tarefas

ACOES = ('listar', 'criar', 'alterar', 'senha', 'ativar', 'desativar', 'remover')
TIMEOUT = 30


class Falha(Exception):
    pass


def config_de(s):
    """Configuração de usuários do serviço, ou None se ele não declarou."""
    u = s.get('usuarios')
    if not isinstance(u, dict) or not isinstance(u.get('comando'), str):
        return None
    comando = Path(u['comando'])
    if comando.is_absolute() or '..' in comando.parts or comando.suffix != '.py':
        return None  # só um script .py dentro da pasta do sistema
    return u


def publica(s):
    """O que a tela precisa saber (sem o comando), ou False se o sistema não tem usuários pelo painel."""
    u = config_de(s)
    if not u:
        return False
    senha_min = u.get('senha_min')
    return {'texto': u.get('texto') if isinstance(u.get('texto'), str) else None,
            'login_rotulo': u.get('login_rotulo') if isinstance(u.get('login_rotulo'), str) else None,
            'senha_min': senha_min if isinstance(senha_min, int) and 1 <= senha_min <= 64 else 8}


def _python(s):
    # Mesma venv que o preparar-servico.ps1 cria: na raiz do repositório do sistema.
    return config.repo_dir(s['repo']) / '.venv' / 'Scripts' / 'python.exe'


def executar(s, pedido):
    cfg = config_de(s)
    if not cfg:
        raise Falha('Este sistema não tem gestão de usuários pelo painel.')
    if pedido.get('acao') not in ACOES:
        raise Falha('Ação inválida.')
    pasta = config.work_dir(s)
    python = _python(s)
    script = pasta / cfg['comando']
    if not python.exists() or not script.exists():
        raise Falha(f'Sistema não instalado neste servidor (falta {python.name if not python.exists() else cfg["comando"]}).')
    try:
        r = subprocess.run([str(python), str(script), 'json'], cwd=str(pasta), input=json.dumps(pedido),
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=TIMEOUT,
                           env=tarefas.ambiente_limpo(PYTHONIOENCODING='utf-8'),
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0)
    except subprocess.TimeoutExpired:
        raise Falha(f'O sistema não respondeu em {TIMEOUT}s.') from None
    linhas = [l for l in (r.stdout or '').splitlines() if l.strip()]
    try:
        resposta = json.loads(linhas[-1])
    except (IndexError, ValueError):
        detalhe = (r.stderr or '').strip().splitlines()[-1:] or ['sem resposta']
        raise Falha(f'Resposta inválida do sistema: {detalhe[0][:200]}') from None
    if not resposta.get('ok'):
        raise Falha(resposta.get('erro') or 'O sistema recusou o pedido.')
    return [{k: u.get(k) for k in ('login', 'nome', 'ativo', 'criado_em')} for u in resposta.get('usuarios') or []]
