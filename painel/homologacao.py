"""Deploy em duas etapas: a versão nova sobe primeiro numa cópia separada, na porta de teste, e só vai
para produção depois de conferida.

- Cópia: `git worktree` do clone de produção em <raiz>\\apps-teste\\<repo> (mesmo histórico, pasta e
  .venv/node_modules próprios). Os dados que não estão no git (.env, .db, uploads...) são copiados da
  produção a cada homologação (bancos SQLite pela API de backup): o teste nunca escreve nos dados reais.
- Serviço: empresa-<id>-teste (WinSW), gerado pelo preparar-servico.ps1 -Instancia homologacao, na
  porta_teste e com env_teste (bots em DRY_RUN=1: não enviam nada), início Manual (não volta no boot).
- Só sistemas com "env_teste" no servicos.json (ou "seguro_em_teste": true) entram: o teste usa uma cópia
  do .env da produção, então sem env_teste ele fala com o mesmo banco/gateway/e-mail de verdade.
- Publicar: o mesmo "Atualizar" de sempre (com volta automática), mas para o commit homologado, e depois
  remove os serviços de teste. Descartar só remove os serviços de teste.

Estado em <raiz>\\painel\\homologacao.json: {repo: {sha, curto, assunto, criado, por, servicos, situacao}}.
"""
import logging
import shutil
import time
from datetime import datetime

import psutil

import acoes
import backup
import config
import git_ops
from monitor import porta_aberta

log = logging.getLogger(__name__)
PADROES = {'observar_s': 60, 'max_mb_arquivo': 200}


def cfg():
    return config.secao('homologacao', PADROES)


def caminho():
    return config.dados_dir() / 'homologacao.json'


def carregar():
    return config.ler_json(caminho(), {})


def _salvar(repo, dados):
    tudo = carregar()
    if dados is None:
        tudo.pop(repo, None)
    else:
        tudo[repo] = dados
    config.gravar_json(caminho(), tudo)


def teste_dir(repo):
    return config.raiz() / 'apps-teste' / repo


def nome_servico(s):
    return f"empresa-{s['id']}-teste"


def wrapper_exe(s):
    return config.raiz() / 'servicos' / f"{s['id']}-teste" / f'{nome_servico(s)}.exe'


def estado_servico(s):
    try:
        return psutil.win_service_get(nome_servico(s)).status()
    except psutil.NoSuchProcess:
        return None
    except Exception:  # noqa: BLE001 (fora do Windows / sem permissão)
        return 'desconhecido'


def motivo_sem_teste(s):
    """Por que o sistema não entra no "Testar versão nova" (pela configuração), ou None se entra."""
    if s.get('painel'):
        return 'o painel não tem homologação em paralelo'
    if s.get('porta') and not s.get('porta_teste'):
        return 'não tem porta de teste no servicos.json'
    if 'env_teste' not in s and not s.get('seguro_em_teste'):
        # A cópia de teste leva o .env da produção: sem env_teste, falaria com os mesmos banco, gateway e e-mail.
        return ('não tem "env_teste" no servicos.json: a cópia de teste usaria o mesmo banco, gateway e e-mail '
                'da produção')
    return None


def elegiveis(repo):
    """Serviços do repositório que dá para homologar: instalados (em produção) e sem motivo_sem_teste."""
    return [s for s in config.repos().get(repo, []) if not motivo_sem_teste(s) and acoes.modo_atual(s) is not None]


def bloqueados(repo):
    """[(serviço, motivo)] dos instalados que ficam fora do teste (para a tela e a mensagem de erro)."""
    return [(s, m) for s in config.repos().get(repo, []) if not s.get('painel')
            for m in [motivo_sem_teste(s)] if m and acoes.modo_atual(s) is not None]


def reconciliar(ativa):
    """Na subida do painel: teste que ficou "preparando" sem tarefa rodando vira "falhou" (o painel caiu no meio).

    `ativa(tid)` diz se a tarefa ainda está na fila ou rodando. Devolve os repositórios corrigidos.
    """
    corrigidos = []
    for repo, h in carregar().items():
        if h.get('situacao') == 'preparando' and not ativa(h.get('tarefa')):
            _salvar(repo, {**h, 'situacao': 'falhou',
                           'erro': 'O painel foi reiniciado durante o teste. Use "Testar de novo" ou "Descartar teste".'})
            corrigidos.append(repo)
    return corrigidos


def publico():
    """Para o /api/estado: homologação de cada repositório, com o estado dos serviços de teste."""
    r = {}
    for repo, h in carregar().items():
        servicos = []
        for sid in h.get('servicos', []):
            s = config.servico(sid)
            if not s:
                continue
            est = estado_servico(s)
            porta = s.get('porta_teste')
            servicos.append({'id': sid, 'nome': s['nome'], 'estado': est, 'porta': porta,
                             'porta_ok': porta_aberta(porta) if porta and est == 'running' else None})
        r[repo] = {**{k: h.get(k) for k in ('sha', 'curto', 'assunto', 'criado', 'por', 'situacao', 'erro', 'tarefa')},
                   'servicos': servicos}
    return r


def _copiar_dados(ctx, origem, destino, repo):
    """Dados fora do git da produção para a cópia de teste (sobrescreve: o teste sempre parte do atual)."""
    extras = backup._extras_do_repo(repo)
    lista = backup.dados_fora_do_git(origem, extras, backup.cfg()['ignorar'])
    limite = cfg()['max_mb_arquivo'] * 2**20
    copiados = pulados = 0
    for rel in lista:
        o, d = origem / rel, destino / rel
        try:
            if o.stat().st_size > limite:
                ctx.log(f'  fora (maior que {cfg()["max_mb_arquivo"]} MB): {rel}')
                pulados += 1
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            if backup._eh_sqlite(o):
                tmp = d.with_name(d.name + '.parcial')
                backup._copia_sqlite(o, tmp)
                tmp.replace(d)
            else:
                shutil.copy2(o, d)
            copiados += 1
        except OSError as e:
            ctx.log(f'  não copiado: {rel} ({e.strerror or e})')
            pulados += 1
    ctx.log(f'{copiados} arquivo(s) de dados copiado(s) da produção' + (f', {pulados} fora' if pulados else '') + '.')


def _git(ctx, d, *args, token=None):
    return acoes._git(ctx, d, *args, env=git_ops.ambiente(token))


def _marcar_falha(repo, e):
    h = carregar().get(repo) or {}
    _salvar(repo, {**h, 'situacao': 'falhou', 'erro': str(e)})


def _preparar_copia(ctx, d, td, sha):
    if (td / '.git').exists():
        ctx.passo(f'Trocando a cópia de teste para {sha[:7]}')
        if _git(ctx, td, 'checkout', '--detach', '--force', sha):
            ctx.falhar('git checkout na cópia de teste falhou.')
    else:
        ctx.passo(f'Criando a cópia de teste em {td}')
        _git(ctx, d, 'worktree', 'prune')
        td.parent.mkdir(parents=True, exist_ok=True)
        if _git(ctx, d, 'worktree', 'add', '--detach', str(td), sha):
            ctx.falhar('git worktree add falhou.')


def _observar(ctx, servicos, segundos):
    """O teste precisa ficar de pé um tempo (um app que sobe e cai em 20 s passaria na checagem da porta)."""
    if segundos <= 0:
        return
    ctx.passo(f'Observando por {segundos} s')
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        for s in servicos:
            est = estado_servico(s)
            porta = s.get('porta_teste')
            if est != 'running':
                ctx.falhar(f"{s['nome']} (teste) caiu durante a observação (está '{est}'). Veja os logs em "
                           f"{config.raiz() / 'logs' / (s['id'] + '-teste')}.")
            if porta and not porta_aberta(porta):
                ctx.falhar(f"{s['nome']} (teste) parou de responder na porta {porta} durante a observação.")
        time.sleep(5)
    ctx.log('Continuou no ar o tempo todo.')


def homologar(repo, token, sha=None, por=None):
    def executar(ctx):
        d = config.repo_dir(repo)
        servicos = elegiveis(repo)
        if not servicos:
            fora = '; '.join(f"{s['nome']}: {m}" for s, m in bloqueados(repo))
            ctx.falhar('Nenhum serviço deste repositório pode ser testado em paralelo'
                       + (f' ({fora}).' if fora else ' (precisa estar instalado).'))
        for s, m in bloqueados(repo):
            ctx.log(f"Fora do teste: {s['nome']} ({m}).")
        em_teste = [s['nome'] for s in servicos if acoes.modo_atual(s) == 'teste']
        if em_teste:
            ctx.falhar(f"{', '.join(em_teste)} já roda na porta de teste (modo teste): troque para produção antes.")
        td = teste_dir(repo)
        with acoes._clone_travado(ctx, d):
            ctx.passo(f'Buscando {repo} no GitHub')
            if _git(ctx, d, 'fetch', '--prune', 'origin', token=token):
                ctx.falhar('Não foi possível buscar no GitHub (token, rede?).')
            info = git_ops.info(d)
            alvo = sha or info.get('remoto_sha')
            try:
                alvo = git_ops.git(d, 'rev-parse', '--verify', f'{alvo}^{{commit}}')
            except (git_ops.GitErro, TypeError):
                ctx.falhar(f'Commit {str(alvo)[:7]} não encontrado no clone.')
            assunto = git_ops.git(d, 'log', '-1', '--format=%s', alvo)
            ctx.meta.update(sha=alvo, antes=info.get('sha'))
            _salvar(repo, {'sha': alvo, 'curto': alvo[:7], 'assunto': assunto, 'criado': datetime.now().isoformat(timespec='seconds'),
                           'por': por, 'servicos': [s['id'] for s in servicos], 'situacao': 'preparando', 'tarefa': ctx.tarefa['id']})
            try:
                _preparar_copia(ctx, d, td, alvo)
            except Exception as e:
                _marcar_falha(repo, e)
                raise
        try:
            ctx.passo('Copiando os dados da produção (fora do git) para a cópia de teste')
            _copiar_dados(ctx, d, td, repo)
            for s in servicos:
                ctx.passo(f"preparar-servico.ps1 -Id {s['id']} -Instancia homologacao")
                codigo = ctx.rodar(acoes.powershell(config.SCRIPTS_DIR / 'preparar-servico.ps1', '-Id', s['id'], '-Modo', 'teste',
                                                    '-Instancia', 'homologacao'), timeout=acoes.TIMEOUT_PREPARAR)
                if codigo != 0:
                    ctx.falhar(f"{s['nome']} não subiu na versão {alvo[:7]} (preparar-servico.ps1 devolveu {codigo}). "
                               'A produção não foi tocada.')
                acoes._conferir_http(ctx, s, 'teste')
            _observar(ctx, servicos, cfg()['observar_s'])
        except Exception as e:
            _marcar_falha(repo, e)
            raise
        h = carregar().get(repo) or {}
        _salvar(repo, {**h, 'situacao': 'pronto', 'erro': None})
        portas = ', '.join(f":{s['porta_teste']}" for s in servicos if s.get('porta_teste'))
        return (f"Versão {alvo[:7]} no ar para teste{' em ' + portas if portas else ' (DRY_RUN)'}. "
                'Confira e use "Publicar em produção" (ou "Descartar teste").')
    return executar


def _remover(ctx, ids):
    for sid in ids:
        s = config.servico(sid)
        if not s:
            continue
        exe = wrapper_exe(s)
        if estado_servico(s) is None or not exe.exists():
            continue
        ctx.passo(f'Removendo {nome_servico(s)}')
        ctx.rodar([exe, 'stop'], timeout=5 * 60)
        ctx.rodar([exe, 'uninstall'], timeout=5 * 60)


def publicar(repo, token, refazer_antes=None):
    def executar(ctx):
        h = carregar().get(repo)
        if not h or h.get('situacao') != 'pronto':
            ctx.falhar('Não há versão homologada e pronta deste repositório.')
        d = config.repo_dir(repo)
        ctx.meta['homologado'] = h['sha']
        try:
            with acoes._clone_travado(ctx, d):
                resultado = acoes._atualizar(ctx, d, repo, token, alvo_sha=h['sha'], refazer_antes=refazer_antes)
        except Exception as e:
            if ctx.meta.get('depois'):
                # A produção chegou a mudar e não ficou boa: não fica "pronto" (Publicar repetiria a falha). Os
                # serviços de teste continuam no ar para investigar; "Testar de novo" pega a versão mais nova.
                _marcar_falha(repo, f'A publicação falhou: {e}')
            else:  # falhou antes de tocar a produção (rede, clone ocupado): dá para publicar de novo
                h2 = carregar().get(repo) or h
                _salvar(repo, {**h2, 'erro': f'A última tentativa de publicar falhou antes de mexer na produção: {e}'})
            raise
        _remover(ctx, h.get('servicos', []))
        _salvar(repo, None)
        return resultado + ' Serviços de teste removidos.'
    return executar


def descartar(repo):
    def executar(ctx):
        h = carregar().get(repo) or {}
        ids = h.get('servicos') or [s['id'] for s in config.repos().get(repo, [])]
        _remover(ctx, ids)
        _salvar(repo, None)
        return 'Teste descartado: serviços de teste removidos (a produção não foi tocada).'
    return executar
