"""O que cada tarefa executa. Tudo chama os mesmos scripts/ferramentas usados à mão no servidor."""
import hashlib
import json
import os
import subprocess
import time
import traceback
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import psutil
from dotenv import dotenv_values

import config
import git_ops
from monitor import checar_http, config_health, porta_aberta
from tarefas import Falha

TIMEOUT_PREPARAR = 45 * 60
TIMEOUT_BUILD = 60 * 60


def powershell(script, *args):
    """Linha para rodar um .ps1 com a saída em UTF-8.

    No PS 5.1 com saída redirecionada, os acentos saem na página de código OEM; por isso o
    [Console]::OutputEncoding. Os argumentos já vêm validados (ids do servicos.json).
    """
    partes = []
    for a in args:
        a = str(a)
        partes.append(a if a.startswith('-') else "'" + a.replace("'", "''") + "'")
    script = str(script).replace("'", "''")
    comando = ("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
               f"& '{script}' {' '.join(partes)}; exit $LASTEXITCODE")
    return ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', comando]


def estado_servico(s):
    try:
        return psutil.win_service_get(config.nome_servico(s)).status()
    except psutil.NoSuchProcess:
        return None


def modo_atual(s):
    try:
        nome = psutil.win_service_get(config.nome_servico(s)).display_name() or ''
    except psutil.NoSuchProcess:
        return None
    return 'teste' if 'TESTE' in nome else 'producao'


def _esperar(ctx, s, esperado, segundos=90):
    for _ in range(segundos):
        if estado_servico(s) == esperado:
            return True
        time.sleep(1)
    ctx.falhar(f"{config.nome_servico(s)} não ficou '{esperado}' em {segundos}s (está '{estado_servico(s)}').")


def _esperar_porta(ctx, s, segundos=90):
    porta = s.get('porta_teste') if modo_atual(s) == 'teste' else s.get('porta')
    if not porta:
        return
    ctx.passo(f'Aguardando a porta {porta} responder')
    for _ in range(segundos):
        if porta_aberta(porta):
            ctx.log(f'Porta {porta} respondendo.')
            return
        time.sleep(1)
    ctx.falhar(f'O serviço está rodando, mas a porta {porta} não respondeu em {segundos}s. Veja os logs.')


def _git(ctx, d, *args, env=None, timeout=300):
    return ctx.rodar(git_ops.comando(d, *args), env=env or git_ops.ambiente(), timeout=timeout,
                     mostrar=git_ops.mostrar(*args))


# --- iniciar / parar / reiniciar ---
ACOES_WINSW = {'iniciar': 'start', 'parar': 'stop', 'reiniciar': 'restart'}


def acao_servico(s, acao):
    def executar(ctx):
        exe = config.wrapper_exe(s)
        if not exe.exists() or estado_servico(s) is None:
            ctx.falhar(f'{config.nome_servico(s)} não está instalado.')
        ctx.passo(f'{acao.capitalize()} {config.nome_servico(s)}')
        codigo = ctx.rodar([exe, ACOES_WINSW[acao]], timeout=5 * 60)
        if acao == 'parar':
            _esperar(ctx, s, 'stopped')
            return f'{s["nome"]} parado.'
        if codigo != 0:
            ctx.falhar(f'O WinSW devolveu o código {codigo}.')
        _esperar(ctx, s, 'running')
        _esperar_porta(ctx, s)
        return f'{s["nome"]} rodando.'
    return executar


# --- atualizar do GitHub ---
HTTP_ESPERA = 60  # segundos tentando o health depois do preparar (o app pode abrir a porta antes de servir)


def _porta_do_modo(s, modo):
    return s.get('porta_teste') if modo == 'teste' else s.get('porta')


def _conferir_http(ctx, s, modo, espera=HTTP_ESPERA, pausa=3):
    """Com "health" no servicos.json: GET local até dar < 500. Sem o campo, só a porta conta (como antes)."""
    h = config_health(s)
    porta = _porta_do_modo(s, modo)
    if not h or not porta:
        return
    ctx.passo(f"Conferindo http://127.0.0.1:{porta}{h['caminho']}")
    limite = time.monotonic() + espera
    while True:
        r = checar_http(porta, h['caminho'])
        if r['ok']:
            ctx.log(f"HTTP {r['status']} em {r['ms']} ms.")
            return
        if time.monotonic() >= limite:
            motivo = f"devolveu {r['status']}" if r['status'] else r['erro']
            ctx.falhar(f"{s['nome']}: a porta {porta} abre, mas {h['caminho']} {motivo} (tentou por {espera} s).")
        time.sleep(pausa)


# Quem foi parado de propósito pelo painel (a última ação no serviço foi um "Parar" que deu certo). O app.py
# liga isto à fila; sem ele, ninguém conta como parado de propósito (um serviço que caiu sozinho é iniciado).
foi_parado_pelo_painel = lambda sid: False  # noqa: E731


def _parado_de_proposito(ctx, s):
    return s['id'] in (ctx.meta.get('parados') or [])


def _anotar_parados(ctx, alvos):
    """Quem estava parado antes da tarefa continua parado (só reinstala). Numa tarefa refeita, vale a lista
    da original: o serviço pode estar parado só porque a original caiu no meio."""
    if 'parados' not in ctx.meta:
        ctx.meta['parados'] = [s['id'] for s, _ in alvos
                               if estado_servico(s) == 'stopped' and foi_parado_pelo_painel(s['id'])]
    if ctx.meta['parados']:
        ctx.log('Parados antes desta tarefa (continuam parados): ' + ', '.join(ctx.meta['parados']))


def _reinstalar(ctx, s, modo, dica=True):
    """preparar-servico.ps1 no modo em que o serviço já está (não muda porta teste/produção)."""
    if _parado_de_proposito(ctx, s):
        ctx.passo(f'preparar-servico.ps1 -Id {s["id"]} -Modo {modo} -NaoIniciar (estava parado: continua parado)')
        codigo = ctx.rodar(powershell(config.SCRIPTS_DIR / 'preparar-servico.ps1', '-Id', s['id'], '-Modo', modo,
                                      '-NaoIniciar'), timeout=TIMEOUT_PREPARAR)
        if codigo != 0:
            ctx.falhar(f'preparar-servico.ps1 falhou para {s["id"]} (código {codigo}).')
        return
    parei = False
    if s['tipo'] == 'node' and s.get('npm') and estado_servico(s) == 'running':
        # npm ci apaga node_modules, que o processo em execução mantém travado no Windows.
        ctx.passo(f'Parando {config.nome_servico(s)} para reinstalar as dependências Node')
        ctx.rodar([config.wrapper_exe(s), 'stop'], timeout=5 * 60)
        _esperar(ctx, s, 'stopped')
        parei = True
    ctx.passo(f'preparar-servico.ps1 -Id {s["id"]} -Modo {modo}')
    codigo = ctx.rodar(powershell(config.SCRIPTS_DIR / 'preparar-servico.ps1', '-Id', s['id'], '-Modo', modo),
                       timeout=TIMEOUT_PREPARAR)
    if codigo != 0:
        situacao = ''
        if parei and estado_servico(s) != 'running':
            # Não deixar um sistema (às vezes crítico) parado por causa de um npm ci/build que falhou.
            ctx.passo(f'Tentando iniciar {config.nome_servico(s)} de novo')
            ctx.rodar([config.wrapper_exe(s), 'start'], timeout=5 * 60)
            situacao = f" O serviço ficou '{estado_servico(s)}'."
        ctx.falhar(f'preparar-servico.ps1 falhou para {s["id"]} (código {codigo}).{situacao}'
                   + (' O código novo já está na pasta: use "Voltar versão" se o sistema não estiver bom.'
                      if dica else ''))
    _conferir_http(ctx, s, modo)


def _servicos_instalados(repo):
    alvos = []
    for s in config.repos().get(repo, []):
        if s.get('painel'):  # reinstalar o próprio painel mataria esta tarefa no meio
            continue
        modo = modo_atual(s)
        if modo:
            alvos.append((s, modo))
    return alvos


def _checar_repo(ctx, d):
    info = git_ops.info(d)
    if info.get('erro'):
        ctx.falhar(info['erro'])
    if info['alterado']:
        ctx.falhar('Há arquivos versionados alterados direto no servidor. Nada foi feito; confira com git status.')
    return info


@contextmanager
def _clone_travado(ctx, d):
    """A tarefa inteira segura o clone: a busca periódica do monitor pula este repositório enquanto isso."""
    trava = git_ops.trava(d)
    if not trava.acquire(timeout=180):
        ctx.falhar('O painel está buscando este repositório no GitHub há mais de 3 min. Tente de novo.')
    try:
        yield
    finally:
        trava.release()


def atualizar_repo(repo, token, alvo_sha=None, refazer_antes=None):
    def executar(ctx):
        d = config.repo_dir(repo)
        with _clone_travado(ctx, d):
            return _atualizar(ctx, d, repo, token, alvo_sha, refazer_antes)
    return executar


def _atualizar(ctx, d, repo, token, alvo_sha=None, refazer_antes=None):
    """Fast-forward para `alvo_sha` (o commit que a tela mostrou / que foi homologado) ou, sem ele, para o
    último do GitHub. Assim não entra na produção um commit que chegou entre a tela e o clique.

    `refazer_antes`: refaz uma atualização interrompida. Se o código já estiver no alvo (o painel caiu
    depois do merge), reinstala mesmo assim, com a volta automática indo para a versão de antes da original.
    """
    ctx.passo(f'Buscando {repo} no GitHub')
    if _git(ctx, d, 'fetch', '--prune', 'origin', env=git_ops.ambiente(token), timeout=300):
        ctx.falhar('Não foi possível buscar no GitHub (token, rede?).')
    info = _checar_repo(ctx, d)
    if info.get('frente'):
        ctx.falhar(f"O servidor tem {info['frente']} commit(s) que não estão no GitHub. Nada foi feito.")
    alvo = alvo_sha or info.get('remoto')
    try:
        novos = int(git_ops.git(d, 'rev-list', '--count', f'HEAD..{alvo}')) if alvo else 0
        if alvo_sha and novos:
            git_ops.git(d, 'merge-base', '--is-ancestor', 'HEAD', alvo_sha)
    except git_ops.GitErro:
        ctx.falhar(f'O commit {str(alvo)[:7]} não existe neste clone ou não é continuação da versão atual. Nada foi feito.')
    if not novos and refazer_antes and refazer_antes != info['sha']:
        _anotar_parados(ctx, _servicos_instalados(repo))
        ctx.meta['antes'] = refazer_antes
        ctx.meta['depois'] = info['sha']
        ctx.passo(f"O código já está em {info['sha'][:7]} (a tarefa original caiu depois de baixar): reinstalando")
    elif not novos:
        return 'Já estava na última versão; nada foi reiniciado.' if not alvo_sha else \
            f'Já estava em {alvo_sha[:7]}; nada foi reiniciado.'
    else:
        _anotar_parados(ctx, _servicos_instalados(repo))
        ctx.meta['antes'] = refazer_antes or info['sha']
        ctx.passo(f"Aplicando {novos} commit(s) novo(s)")
        if _git(ctx, d, 'merge', '--ff-only', alvo, env=git_ops.ambiente()):
            ctx.falhar('git merge --ff-only falhou.')
        ctx.meta['depois'] = git_ops.git(d, 'rev-parse', 'HEAD')
        _git(ctx, d, 'log', '--oneline', f"{info['sha']}..HEAD", env=git_ops.ambiente())
    alvos = _servicos_instalados(repo)  # depois do merge: na infra, o servicos.json pode ter mudado
    if repo == config.INFRA_REPO:
        # Infra e o próprio painel seguem o fluxo de sempre, sem volta automática.
        for s, modo in alvos:
            _reinstalar(ctx, s, modo)
        return 'Infra atualizada. Reinicie o painel para carregar mudanças no próprio painel.'
    for s, modo in alvos:
        erro = _tentar(ctx, s, modo)
        if erro:
            _voltar_automatico(ctx, d, repo, alvos, s, erro)
    nomes = ', '.join(s['id'] for s, _ in alvos) or 'nenhum serviço instalado'
    return f"{repo} em {ctx.meta['depois'][:7]}; reinstalados: {nomes}." + _nota_parados(ctx)


def _nota_parados(ctx):
    parados = ctx.meta.get('parados') or []
    if not parados:
        return ''
    return f" Continua{'m' if len(parados) > 1 else ''} parado{'s' if len(parados) > 1 else ''}, como estava{'m' if len(parados) > 1 else ''}: {', '.join(parados)}."


def _tentar(ctx, s, modo):
    """_reinstalar sem interromper a tarefa: devolve a mensagem de erro, ou None se deu certo."""
    try:
        _reinstalar(ctx, s, modo, dica=False)
    except Falha as e:
        return str(e)
    except Exception as e:  # bug ou erro do sistema: a volta automática vale do mesmo jeito
        ctx.log(traceback.format_exc())
        return f'Erro inesperado: {e}'
    return None


def _situacao(s):
    est = estado_servico(s)
    if est == 'running':
        porta = _porta_do_modo(s, modo_atual(s))
        return 'rodando' if not porta or porta_aberta(porta) else f'rodando, mas a porta {porta} não responde'
    return {'stopped': 'parado', None: 'não instalado'}.get(est, est)


def _voltar_automatico(ctx, d, repo, alvos, falhou, erro):
    """A versão nova não subiu: volta o repositório para meta.antes e reinstala todos os serviços dele.

    Uma passada só (nunca em laço). Sempre termina a tarefa com Falha: a atualização não aconteceu.
    """
    antes, nova = ctx.meta['antes'], ctx.meta['depois']
    ctx.meta['falha_atualizacao'] = {'servico': falhou['id'], 'erro': erro}
    ctx.log(f'ERRO: {erro}')
    ctx.passo(f"A versão nova falhou em {falhou['id']}: voltando {repo} para {antes[:7]} automaticamente")
    if _git(ctx, d, 'reset', '--keep', antes, env=git_ops.ambiente()):
        ctx.meta['voltou_automatico'] = False
        ctx.falhar(f"Atualização falhou em {falhou['nome']} ({erro}) e a volta também: git reset --keep "
                   f"para {antes[:7]} não funcionou. O código novo ({nova[:7]}) continua na pasta.")
    ctx.meta.update(depois=antes, versao_nova=nova, voltou_para=antes)
    falhas = []
    for s, modo in alvos:  # todos, inclusive os que já tinham subido na versão nova
        e = _tentar(ctx, s, modo)
        if e:
            falhas.append((s, e))
    if falhas:
        ctx.meta['voltou_automatico'] = False
        ctx.meta['falha_volta'] = [{'servico': s['id'], 'erro': e} for s, e in falhas]
        detalhes = '; '.join(f"{s['nome']} está {_situacao(s)} ({e})" for s, e in falhas)
        ctx.falhar(f'Atualização falhou e a volta para {antes[:7]} também — {detalhes}')
    ctx.meta['voltou_automatico'] = True
    ctx.falhar(f"Falhou e voltou para {antes[:7]}: {erro}")


def voltar_versao(repo, sha):
    def executar(ctx):
        d = config.repo_dir(repo)
        with _clone_travado(ctx, d):
            return _voltar(ctx, d, repo, sha)
    return executar


def chaves_so_no_comum(s):
    """Chaves do config-comum.env que o .env local de `s` não tem (só nomes; vazio se `s` não usa o comum)."""
    comum = config.raiz() / 'apps' / 'config-comum.env'
    if not s.get('config_comum') or not comum.is_file():
        return []
    local = config.work_dir(s) / '.env'
    tem = set(dotenv_values(local)) if local.is_file() else set()
    return sorted(set(dotenv_values(comum)) - tem)


def _conferir_config_comum(ctx, d, repo, sha):
    """Código anterior ao configuracao.py só lê o .env local: depois da migração ficaria sem as chaves comuns."""
    for s in config.repos().get(repo, []):
        faltam = chaves_so_no_comum(s)
        if not faltam:
            continue
        arquivo = f"{s['subdir']}/configuracao.py" if s.get('subdir') else 'configuracao.py'
        try:
            git_ops.git(d, 'cat-file', '-e', f'{sha}:{arquivo}')
        except git_ops.GitErro:
            ctx.falhar(f"{sha[:7]} é anterior ao config-comum.env: {s['nome']} ficaria sem {', '.join(faltam)}. "
                       f"Restaure antes o .env.bak-* em {config.work_dir(s)} (docs/config-comum.md).")


def _voltar(ctx, d, repo, sha):
    _checar_repo(ctx, d)
    try:
        git_ops.git(d, 'cat-file', '-e', f'{sha}^{{commit}}')
    except git_ops.GitErro:
        ctx.falhar(f'Commit {sha[:7]} não existe mais neste clone.')
    _conferir_config_comum(ctx, d, repo, sha)
    ctx.meta['antes'] = git_ops.git(d, 'rev-parse', 'HEAD')
    ctx.passo(f'Voltando {repo} para {sha[:7]}')
    if _git(ctx, d, 'reset', '--keep', sha, env=git_ops.ambiente()):
        ctx.falhar('git reset --keep falhou.')
    ctx.meta['depois'] = sha
    alvos = _servicos_instalados(repo)
    _anotar_parados(ctx, alvos)
    for s, modo in alvos:
        _reinstalar(ctx, s, modo, dica=False)
    return (f'{repo} de volta em {sha[:7]}. Atenção: o próximo "Atualizar" traz de novo a versão nova.'
            + _nota_parados(ctx))


# --- conferência do servidor (scripts/configurar-servidor.ps1) ---
def conferir_servidor():
    """Só confere (sem -Aplicar): o que mudar no servidor, o administrador aplica à mão, como Administrador."""
    def executar(ctx):
        ctx.passo('configurar-servidor.ps1 (só confere; nada é alterado)')
        codigo = ctx.rodar(powershell(config.SCRIPTS_DIR / 'configurar-servidor.ps1'), timeout=10 * 60)
        if codigo == 2:
            ctx.falhar('O servidor está diferente do esperado (veja a saída). Para corrigir, rode no servidor, como '
                       'Administrador: configurar-servidor.ps1 -Aplicar.')
        if codigo != 0:
            ctx.falhar(f'configurar-servidor.ps1 devolveu o código {codigo}.')
        return 'Servidor conforme o esperado.'
    return executar


# --- painel ---
def servico_painel():
    return next((s for s in config.servicos() if s.get('painel')), None)


def rodando_como_servico():
    # O python.exe da venv é um lançador que abre o Python real como filho: olhar todos os ancestrais.
    try:
        return any(p.name().lower().startswith('empresa-') for p in psutil.Process().parents())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def reiniciar_painel():
    """Reinicia o próprio serviço a partir de um processo órfão.

    O WinSW mata a árvore de processos do painel ao parar; o "start" do cmd cria o PowerShell e
    o cmd sai na hora, então o PowerShell não fica mais pendurado na árvore e sobrevive.
    """
    s = servico_painel()
    exe = config.wrapper_exe(s)
    comando = (f'cmd.exe /c start "" /b powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden '
               f'-Command "Start-Sleep -Seconds 3; & \'{exe}\' restart"')
    subprocess.Popen(comando, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --- builds ERP web ---
def pasta_builds(r):
    return config.raiz() / 'builds' / r['id']


def historico_builds(r):
    arq = pasta_builds(r) / 'historico.json'
    if not arq.exists():
        return []
    with open(arq, encoding='utf-8') as f:
        return json.load(f)


def _gravar_historico(r, lista):
    arq = pasta_builds(r) / 'historico.json'
    tmp = arq.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(lista, f, ensure_ascii=False, indent=1)
    os.replace(tmp, arq)


def _registrar_build(r, item):
    lista = historico_builds(r)
    lista.insert(0, item)
    _gravar_historico(r, lista)


def limpar_builds(r, manter, novo, log=print):
    """Deixa só os `manter` zips mais novos do build, sem nunca apagar `novo` (o que acabou de sair).

    O historico.json fica igual aos arquivos: sai o que foi apagado e o que já não existia. Zips
    <id>-*.zip soltos na pasta (sem entrada no histórico) também saem. Devolve os nomes apagados.
    """
    pasta = pasta_builds(r)
    lista = historico_builds(r)
    existentes = [h for h in lista if (pasta / h['arquivo']).is_file()]
    guardar = [h for h in existentes if h['arquivo'] == novo]
    for h in existentes:
        if len(guardar) >= manter:
            break
        if h not in guardar:
            guardar.append(h)
    nomes_guardar = {h['arquivo'] for h in guardar}
    apagados = []
    for f in sorted(pasta.glob(f"{r['id']}-*.zip")):
        if f.name in nomes_guardar or not config.dentro_de(pasta, f):
            continue
        try:
            f.unlink()
            apagados.append(f.name)
        except OSError as e:
            # Ex.: alguém baixando esse zip agora (Windows não apaga arquivo aberto). Fica para a próxima.
            log(f'Não foi possível apagar {f.name}: {e}')
            if any(h['arquivo'] == f.name for h in existentes):
                nomes_guardar.add(f.name)
    novo_hist = [h for h in lista if h['arquivo'] in nomes_guardar]
    if len(novo_hist) != len(lista):
        _gravar_historico(r, novo_hist)
    return apagados


def _vai_no_zip(nome):
    """Nunca levar configuração nem a chave da service account do Google.

    Fora: .env e cópias (.env.bak-*), qualquer *.env (config-comum.env, erp-web.env...) e cópias
    (*.env.*), credenciais*.json. Os exemplos (.env.example, config-comum.env.example) podem ir.
    """
    nome = nome.lower()
    if nome.endswith('.env.example'):
        return True
    if nome.startswith('.env') or nome.endswith('.env') or '.env.' in nome:
        return False
    return not (nome.startswith('credenciais') and nome.endswith('.json'))


def gerar_build(r, token):
    def executar(ctx):
        src = config.raiz() / 'builds' / 'src' / r['id']
        venv = r['venv']
        amb = git_ops.ambiente(token)
        if not (src / '.git').exists():
            ctx.passo(f"Clonando {r['repo']} (cópia só para builds; produção não é tocada)")
            src.parent.mkdir(parents=True, exist_ok=True)
            if ctx.rodar(git_ops.comando_clone(config.github_url(r['repo']), src), env=amb, timeout=600):
                ctx.falhar('Falha ao clonar do GitHub.')
        ctx.passo('Buscando a última versão')
        if _git(ctx, src, 'fetch', '--prune', 'origin', env=amb, timeout=300):
            ctx.falhar('Falha ao buscar no GitHub.')
        branch = r.get('branch', 'main')
        if _git(ctx, src, 'checkout', '--force', '--detach', f'origin/{branch}', env=git_ops.ambiente()):
            ctx.falhar('Falha no checkout.')
        # Limpa build/dist anteriores, mantendo a venv de build (demora para recriar).
        _git(ctx, src, 'clean', '-ffdx', '-e', f'/{venv}', env=git_ops.ambiente())
        sha, assunto, data = git_ops.git(src, 'log', '-1', '--format=%H%x1f%s%x1f%ci').split('\x1f')
        ctx.meta.update(commit=sha, assunto=assunto)
        ctx.log(f'Versão: {sha[:7]} {assunto} ({data})')

        py = src / venv / 'Scripts' / 'python.exe'
        if not py.exists():
            ctx.passo(f'Criando {venv}')
            if ctx.rodar([config.python_exe(), '-m', 'venv', src / venv], timeout=600):
                ctx.falhar('Falha ao criar a venv de build.')
        ctx.passo('Instalando dependências de build')
        pacotes = []
        for p in r['requisitos']:
            pacotes += p.split(' ')
        env_py = dict(os.environ, PYTHONUTF8='1')
        if ctx.rodar([py, '-m', 'pip', 'install', '--disable-pip-version-check', '-q'] + pacotes,
                     cwd=src, env=env_py, timeout=1800):
            ctx.falhar('Falha no pip install.')

        ctx.passo(f"Rodando {r['build']} (demora alguns minutos)")
        if ctx.rodar(powershell(src / r['build']), cwd=src, env=env_py, timeout=TIMEOUT_BUILD):
            ctx.falhar(f"{r['build']} falhou.")
        saida = src / r['saida']
        if not saida.is_dir():
            ctx.falhar(f"Pasta de saída não encontrada: {r['saida']}")

        destino = pasta_builds(r)
        destino.mkdir(parents=True, exist_ok=True)
        base = f"{r['id']}-{datetime.now():%Y%m%d-%H%M}-{sha[:7]}"
        arquivo = destino / f'{base}.zip'
        ctx.passo(f'Gerando {arquivo.name} (sem .env, config-comum.env nem credenciais)')
        ignorados = []
        with zipfile.ZipFile(arquivo, 'w', zipfile.ZIP_DEFLATED) as z:
            for f in sorted(saida.rglob('*')):
                if not f.is_file():
                    continue
                if not _vai_no_zip(f.name):
                    ignorados.append(str(f.relative_to(saida)))
                    continue
                z.write(f, Path(base) / f.relative_to(saida))
        if ignorados:
            ctx.log(f"Fora do zip (credenciais): {', '.join(ignorados)}")
        h = hashlib.sha256()
        with open(arquivo, 'rb') as f:
            for bloco in iter(lambda: f.read(1 << 20), b''):
                h.update(bloco)
        item = {'arquivo': arquivo.name, 'criado': datetime.now().isoformat(timespec='seconds'),
                'commit': sha, 'assunto': assunto, 'data_commit': data,
                'tamanho': arquivo.stat().st_size, 'sha256': h.hexdigest(), 'tarefa': ctx.tarefa['id']}
        _registrar_build(r, item)
        ctx.log(f"SHA-256: {item['sha256']}")
        manter = config.manter_builds()
        ctx.passo(f'Limpando builds antigos (guarda os últimos {manter})')
        try:
            apagados = limpar_builds(r, manter, arquivo.name, log=ctx.log)
            ctx.log(f"Apagados: {', '.join(apagados)}" if apagados else 'Nada a apagar.')
        except Exception as e:  # o build novo já está pronto; a limpeza não pode derrubá-lo
            ctx.log(f'Limpeza falhou (o build novo não foi afetado): {e}')
        return f"{arquivo.name} ({item['tamanho'] / 2**20:.1f} MB)"
    return executar
