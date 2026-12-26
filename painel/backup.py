"""Backup diário dos dados que não estão no git (bancos .db, uploads, caches, .env) e do próprio painel.

O que entra:
- de cada clone em <raiz>\\apps\\<repo>: tudo o que o git não versiona (git ls-files --others), menos
  dependências e lixo de build (.venv, node_modules, dist, __pycache__, *.log...), mais o que estiver em
  "copiar"/"copiar_na_troca"/"backup" do servicos.json (ex.: logs que os dashboards leem);
- <raiz>\\apps\\config-comum.env e credenciais*.json ao lado (configuração comum);
- o .env do painel e os dados dele (painel.db, historico.db, boots.json, alertas.json, tarefas.jsonl...).

Bancos SQLite são copiados pela API de backup do SQLite (cópia consistente com o sistema rodando).
Cada zip leva um manifest.json com o SHA-256 de cada arquivo; depois de gerar e de copiar para o destino
(pasta de rede), o zip é conferido de novo (CRC, SHA-256 e PRAGMA integrity_check dos bancos).

Configuração em servicos.json, seção "backup": destino (\\\\maquina\\pasta), horario, manter (diários no
destino), manter_semanais (além dos diários, o mais novo de cada semana), manter_local,
max_mb_arquivo, ignorar. Credencial da pasta de rede (se precisar) no .env: BACKUP_USUARIO e BACKUP_SENHA.
Google Drive (no lugar da pasta de rede ou junto com ela): BACKUP_DRIVE_PASTA no .env (ver drive.py).

ATENÇÃO: o zip contém .env (senhas). A pasta de destino precisa ser restrita ao TI.
"""
import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

import config
import drive
import git_ops

log = logging.getLogger(__name__)
PADROES = {'ativo': True, 'destino': '', 'horario': '02:00', 'manter': 7, 'manter_semanais': 4, 'manter_local': 3,
           'max_mb_arquivo': 500, 'ignorar': []}
IGNORAR_SEMPRE = ['.git', '.venv', 'venv', '.venv-build', 'node_modules', '__pycache__', '.pytest_cache', '.mypy_cache',
                  '.ruff_cache', 'dist', 'build', '*.pyc', '*.log', '*.tmp', '*.parcial', 'Thumbs.db', 'desktop.ini']
RE_ARQUIVO = re.compile(r'^backup-\d{8}-\d{6}\.zip$')
SQLITE_CABECALHO = b'SQLite format 3\x00'
DADOS_PAINEL = ['painel.db', 'historico.db', 'boots.json', 'alertas.json', 'agenda.json', 'homologacao.json',
                'tarefas/tarefas.jsonl', 'backup/historico.json']
MAX_HISTORICO = 200
ATRASO_ALERTA = timedelta(hours=26)


class Erro(Exception):
    pass


def cfg():
    return config.secao('backup', PADROES)


def pasta_local():
    return config.raiz() / 'backup'


def arquivo_historico():
    return config.dados_dir() / 'backup' / 'historico.json'


def historico():
    return config.ler_json(arquivo_historico(), [])


def _registrar(item):
    lista = [h for h in historico() if h.get('arquivo') != item['arquivo']]
    lista.insert(0, item)
    config.gravar_json(arquivo_historico(), lista[:MAX_HISTORICO])


def _atualizar_registro(arquivo, **campos):
    lista = historico()
    for h in lista:
        if h.get('arquivo') == arquivo:
            h.update(campos)
    config.gravar_json(arquivo_historico(), lista)


# --- o que entra ---
def _ignorado(rel, padroes):
    partes = PureWindowsPath(rel).parts
    return any(fnmatch.fnmatch(p.lower(), pad.lower()) for p in partes for pad in padroes)


def _expandir(base, rel, padroes, saida):
    p = base / rel
    if p.is_dir():
        for raiz, dirs, arquivos in os.walk(p):
            dirs[:] = [d for d in dirs if not _ignorado(d, padroes)]
            for a in arquivos:
                f = Path(raiz) / a
                r = f.relative_to(base)
                if not _ignorado(r, padroes):
                    saida.add(r)
    elif p.is_file() and not _ignorado(rel, padroes):
        saida.add(Path(rel))


def dados_fora_do_git(repo_dir, extras=(), ignorar=()):
    """Arquivos do clone que o git não versiona (relativos ao clone), sem dependências nem lixo de build.

    `extras` (relativos ao clone) entram mesmo que casem com a lista de ignorados (ex.: um .log que um
    dashboard lê)."""
    repo_dir = Path(repo_dir)
    padroes = IGNORAR_SEMPRE + list(ignorar)
    saida = set()
    if (repo_dir / '.git').exists():
        bruto = git_ops.git(repo_dir, 'ls-files', '--others', '--directory', '-z', timeout=120)
        for rel in filter(None, bruto.split('\0')):
            rel = rel.rstrip('/')
            if not _ignorado(rel, padroes):
                _expandir(repo_dir, rel, padroes, saida)
    for item in extras:
        p = repo_dir / item
        if p.is_dir():
            _expandir(repo_dir, item, [], saida)
        elif p.is_file():
            saida.add(Path(item))
    return sorted(saida)


def _extras_do_repo(repo):
    extras = []
    for s in config.repos().get(repo, []):
        base = Path(s['subdir']) if s.get('subdir') else Path()
        for item in list(s.get('copiar', [])) + list(s.get('copiar_na_troca', [])) + list(s.get('backup', [])):
            extras.append(str(base / item))
    return extras


def itens():
    """[(caminho de origem, nome dentro do zip)]."""
    c = cfg()
    raiz = config.raiz()
    lista = []
    chave_drive = drive.credencial().name.lower()  # a chave do próprio backup não vai para onde ela dá acesso
    for repo in config.repos():
        if repo == config.INFRA_REPO:
            continue
        d = config.repo_dir(repo)
        if not d.is_dir():
            continue
        for rel in dados_fora_do_git(d, _extras_do_repo(repo), c['ignorar']):
            lista.append((d / rel, f'apps/{repo}/{rel.as_posix()}'))
    apps = raiz / 'apps'
    for f in sorted(apps.glob('*')) if apps.is_dir() else []:
        n = f.name.lower()
        if f.is_file() and n != chave_drive and (n.endswith('.env') or (n.startswith('credenciais') and n.endswith('.json'))):
            lista.append((f, f'apps/{f.name}'))
    env_painel = config.PAINEL_DIR / '.env'
    if env_painel.is_file():
        lista.append((env_painel, 'infra/painel/.env'))
    dados = config.dados_dir()
    for rel in DADOS_PAINEL:
        f = dados / rel
        if f.is_file():
            lista.append((f, f'painel/{rel}'))
    return lista


# --- gerar ---
def _eh_sqlite(caminho):
    try:
        with open(caminho, 'rb') as f:
            return f.read(16) == SQLITE_CABECALHO
    except OSError:
        return False


def _copia_sqlite(origem, destino):
    """Cópia consistente de um banco SQLite aberto por outro processo."""
    src = sqlite3.connect(f'file:{quote(Path(origem).as_posix(), safe="/:")}?mode=ro', uri=True, timeout=30)
    try:
        dst = sqlite3.connect(str(destino))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _gravar_no_zip(z, origem, nome):
    h = hashlib.sha256()
    tamanho = 0
    with open(origem, 'rb') as f, z.open(nome, 'w', force_zip64=True) as dst:
        for bloco in iter(lambda: f.read(1 << 20), b''):
            h.update(bloco)
            dst.write(bloco)
            tamanho += len(bloco)
    return h.hexdigest(), tamanho


def gerar_zip(destino_zip, lista, log=print, max_mb=500):
    """Monta o zip com manifest.json. Devolve o manifesto (arquivos, avisos)."""
    manifesto = {'gerado': datetime.now().isoformat(timespec='seconds'), 'servidor': socket.gethostname(),
                 'arquivos': [], 'avisos': []}
    destino_zip = Path(destino_zip)
    destino_zip.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='backup-') as tmp, \
            zipfile.ZipFile(destino_zip, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for i, (origem, nome) in enumerate(lista):
            try:
                tamanho = origem.stat().st_size
                if tamanho > max_mb * 2**20:
                    manifesto['avisos'].append(f'{nome}: {tamanho / 2**20:.0f} MB, acima do limite de {max_mb} MB (fora do backup)')
                    continue
                sqlite = _eh_sqlite(origem)
                fonte = origem
                if sqlite:
                    fonte = Path(tmp) / f'{i}.db'
                    try:
                        _copia_sqlite(origem, fonte)
                    except sqlite3.Error as e:
                        manifesto['avisos'].append(f'{nome}: cópia SQLite falhou ({e}); copiado como arquivo')
                        fonte, sqlite = origem, False
                sha, tam = _gravar_no_zip(z, fonte, nome)
                manifesto['arquivos'].append({'nome': nome, 'tamanho': tam, 'sha256': sha, 'sqlite': sqlite})
            except OSError as e:
                manifesto['avisos'].append(f'{nome}: não foi possível ler ({e.strerror or e})')
        z.writestr('manifest.json', json.dumps(manifesto, ensure_ascii=False, indent=1))
    for a in manifesto['avisos']:
        log(f'Aviso: {a}')
    return manifesto


def testar_zip(caminho, log=print):
    """Confere o zip inteiro: CRC de cada arquivo, SHA-256 do manifesto e integrity_check dos SQLite."""
    inicio = time.monotonic()
    erros = []
    n = sqlite_ok = 0
    try:
        with zipfile.ZipFile(caminho) as z, tempfile.TemporaryDirectory(prefix='teste-backup-') as tmp:
            manifesto = json.loads(z.read('manifest.json').decode('utf-8'))
            nomes = set(z.namelist())
            for a in manifesto['arquivos']:
                if a['nome'] not in nomes:
                    erros.append(f"{a['nome']}: não está no zip")
                    continue
                h = hashlib.sha256()
                destino = Path(tmp) / 'banco.db' if a.get('sqlite') else None
                with z.open(a['nome']) as f, (open(destino, 'wb') if destino else _Nada()) as out:
                    for bloco in iter(lambda: f.read(1 << 20), b''):  # o zipfile confere o CRC no fim
                        h.update(bloco)
                        out.write(bloco)
                if h.hexdigest() != a['sha256']:
                    erros.append(f"{a['nome']}: SHA-256 diferente do manifesto")
                n += 1
                if destino:
                    conn = sqlite3.connect(str(destino))
                    try:
                        r = conn.execute('PRAGMA integrity_check').fetchone()[0]
                    finally:
                        conn.close()
                    if r == 'ok':
                        sqlite_ok += 1
                    else:
                        erros.append(f"{a['nome']}: integrity_check = {r[:200]}")
                    destino.unlink()
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, sqlite3.Error) as e:
        erros.append(f'{type(e).__name__}: {e}')
    r = {'ok': not erros, 'quando': datetime.now().isoformat(timespec='seconds'), 'arquivos': n,
         'sqlite_ok': sqlite_ok, 'erros': erros[:20], 'segundos': round(time.monotonic() - inicio, 1)}
    log(f"Conferência: {n} arquivo(s), {sqlite_ok} banco(s) SQLite íntegro(s), "
        f"{'sem erros' if not erros else str(len(erros)) + ' erro(s)'} em {r['segundos']} s")
    for e in erros[:20]:
        log(f'  ERRO: {e}')
    return r


class _Nada:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, _):
        pass


# --- pasta de rede ---
def _raiz_unc(destino):
    p = PureWindowsPath(destino)
    return p.anchor.rstrip('\\') if p.anchor.startswith('\\\\') else None


def conectar_rede(destino):
    """Com BACKUP_USUARIO/BACKUP_SENHA: abre a conexão com o compartilhamento pela API do Windows
    (a senha não aparece em linha de comando). Sem eles, usa a conta do serviço (LocalSystem = conta
    do computador na rede)."""
    usuario = os.environ.get('BACKUP_USUARIO')
    unc = _raiz_unc(destino)
    if not usuario or not unc or os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes

    class NETRESOURCE(ctypes.Structure):
        _fields_ = [('dwScope', wintypes.DWORD), ('dwType', wintypes.DWORD), ('dwDisplayType', wintypes.DWORD),
                    ('dwUsage', wintypes.DWORD), ('lpLocalName', wintypes.LPWSTR), ('lpRemoteName', wintypes.LPWSTR),
                    ('lpComment', wintypes.LPWSTR), ('lpProvider', wintypes.LPWSTR)]

    nr = NETRESOURCE()
    nr.dwType = 1  # RESOURCETYPE_DISK
    nr.lpRemoteName = unc
    codigo = ctypes.windll.mpr.WNetAddConnection2W(ctypes.byref(nr), os.environ.get('BACKUP_SENHA', ''), usuario, 0)
    if codigo not in (0, 1219):  # 1219: já existe conexão com esse servidor (vale a que está aberta)
        raise Erro(f'Não consegui conectar em {unc} como {usuario}: {ctypes.FormatError(codigo).strip()} (código {codigo})')
    return unc


def desconectar_rede(unc):
    if unc and os.name == 'nt':
        import ctypes
        ctypes.windll.mpr.WNetCancelConnection2W(unc, 0, True)


def _a_guardar(nomes, diarios, semanais):
    """Nomes que ficam: o zip mais novo de cada um dos `diarios` dias mais recentes que têm backup e, antes deles, o
    mais novo de cada uma das `semanais` semanas (segunda a domingo) seguintes. Conta dias e semanas com backup, não
    o calendário: com o servidor parado, nada some por idade."""
    dias = {}
    for n in sorted(nomes, reverse=True):
        dias.setdefault(n[7:15], n)  # backup-AAAAMMDD-HHMMSS.zip
    chaves = list(dias)
    ficam = {dias[d] for d in chaves[:max(diarios, 1)]}

    def semana(d):
        return datetime.strptime(d, '%Y%m%d').isocalendar()[:2]

    # semana que já tem cópia entre as diárias não gasta uma vaga semanal
    cobertas = {semana(d) for d in chaves[:max(diarios, 1)]}
    novas = {}
    for d in chaves[max(diarios, 1):]:
        if semana(d) not in cobertas:
            novas.setdefault(semana(d), dias[d])
    return ficam | set(list(novas.values())[:max(semanais, 0)])


def _limpar(pasta, manter, log, protegido=None, semanais=None):
    """Apaga zips antigos (pelo nome, que tem data e hora). Sem `semanais`: ficam os `manter` mais novos. Com
    `semanais`: ficam os de _a_guardar."""
    if not pasta.is_dir():
        return []
    zips = sorted((f for f in pasta.iterdir() if RE_ARQUIVO.match(f.name)), key=lambda f: f.name, reverse=True)
    nomes = [f.name for f in zips]
    ficam = set(nomes[:max(manter, 1)]) if semanais is None else _a_guardar(nomes, manter, semanais)
    apagados = []
    for f in zips:
        if f.name in ficam or f.name == protegido or not config.dentro_de(pasta, f):
            continue
        try:
            f.unlink()
            apagados.append(f.name)
        except OSError as e:
            log(f'Não foi possível apagar {f.name}: {e}')
    return apagados


# --- tarefas ---
def tarefa_backup(automatico=False):
    def executar(ctx):
        c = cfg()
        inicio = time.monotonic()
        nome = f'backup-{datetime.now():%Y%m%d-%H%M%S}.zip'
        local = pasta_local() / nome
        item = {'arquivo': nome, 'criado': datetime.now().isoformat(timespec='seconds'), 'automatico': automatico,
                'tarefa': ctx.tarefa['id'], 'destino': c['destino'] or None, 'copiado': False, 'ok': False}
        ctx.meta['arquivo'] = nome
        try:
            ctx.passo('Listando o que entra no backup')
            lista = itens()
            ctx.log(f'{len(lista)} arquivo(s) de {len({n.split("/")[1] for _, n in lista if n.startswith("apps/")})} pasta(s) de sistemas, mais o painel.')
            ctx.passo(f'Gerando {local}')
            manifesto = gerar_zip(local, lista, ctx.log, c['max_mb_arquivo'])
            item.update(tamanho=local.stat().st_size, arquivos=len(manifesto['arquivos']), avisos=manifesto['avisos'][:20],
                        sha256=_sha256(local))
            ctx.log(f"Zip: {item['tamanho'] / 2**20:.1f} MB, SHA-256 {item['sha256']}")
            ctx.passo('Conferindo o zip gerado')
            item['teste_local'] = testar_zip(local, ctx.log)
            if not item['teste_local']['ok']:
                ctx.falhar('O zip gerado não passou na conferência.')
            envios = []
            if c['destino']:
                envios.append(_copiar_destino(ctx, local, c, item))
            if drive.ligado():
                envios.append(_enviar_drive(ctx, local, c, item))
            if not envios:
                ctx.log('Sem Google Drive (BACKUP_DRIVE_PASTA no .env) nem "destino" no servicos.json: o zip ficou só neste servidor.')
            item['copiado'] = bool(envios) and all(envios)
            ctx.passo(f"Limpando backups locais (guarda os últimos {c['manter_local']})")
            apagados = _limpar(pasta_local(), c['manter_local'], ctx.log, protegido=nome)
            ctx.log(f"Apagados: {', '.join(apagados)}" if apagados else 'Nada a apagar.')
            item['ok'] = all(envios)
            if not item['ok']:
                ctx.falhar(item.get('erro') or 'Backup gerado, mas não foi copiado para o destino.')
            return (f"{nome}: {item['arquivos']} arquivo(s), {item['tamanho'] / 2**20:.1f} MB"
                    + (f", copiado para {' e '.join(_destinos(c))}" if item['copiado'] else ' (só local)')
                    + (f", {len(manifesto['avisos'])} aviso(s)" if manifesto['avisos'] else ''))
        except Exception as e:
            item['erro'] = item.get('erro') or str(e)
            raise
        finally:
            item['segundos'] = round(time.monotonic() - inicio)
            _registrar(item)
    return executar


def _destinos(c):
    return ([c['destino']] if c['destino'] else []) + (['Google Drive'] if drive.ligado() else [])


def _enviar_drive(ctx, local, c, item):
    try:
        ctx.passo('Enviando para o Google Drive')
        cliente = drive.Cliente()
        item['drive_id'] = cliente.enviar(local, ctx.log)
        ctx.log('Enviado e conferido (tamanho e MD5 iguais aos do arquivo daqui).')
    except (OSError, drive.Erro) as e:
        erro = f'Falha ao enviar para o Google Drive: {e}'
        item['erro'] = f"{item['erro']} | {erro}" if item.get('erro') else erro
        ctx.log(f'ERRO: {erro}')
        return False
    # a cópia de hoje já está lá: falha na limpeza vira aviso, não backup com falha
    try:
        ctx.passo(f"Limpando backups antigos no Drive (guarda {c['manter']} diários e {c['manter_semanais']} semanais)")
        arquivos = [a for a in cliente.listar() if RE_ARQUIVO.match(a['name'])]
        if item['drive_id'] not in {a['id'] for a in arquivos}:
            ctx.log('Aviso: a lista do Drive ainda não mostra o arquivo de hoje. Nada foi apagado.')
            return True
        ficam = _a_guardar([a['name'] for a in arquivos], c['manter'], c['manter_semanais']) | {local.name}
        velhos = [a for a in arquivos if a['name'] not in ficam]
        for a in velhos:
            cliente.lixeira(a['id'])
        ctx.log(f"Na lixeira do Drive: {', '.join(a['name'] for a in velhos)}" if velhos else 'Nada a apagar.')
    except (ValueError, drive.Erro) as e:
        ctx.log(f'Aviso: não consegui limpar os backups antigos do Drive: {e}')
        item['avisos'] = (item.get('avisos') or []) + [f'Limpeza do Drive falhou: {e}']
    return True


def _copiar_destino(ctx, local, c, item):
    destino = Path(c['destino'])
    unc = None
    try:
        ctx.passo(f'Copiando para {destino}')
        unc = conectar_rede(c['destino'])
        destino.mkdir(parents=True, exist_ok=True)
        parcial = destino / (local.name + '.parcial')
        shutil.copyfile(local, parcial)
        os.replace(parcial, destino / local.name)
        ctx.passo('Conferindo a cópia no destino')
        item['teste'] = testar_zip(destino / local.name, ctx.log)
        if not item['teste']['ok']:
            item['erro'] = 'A cópia no destino não passou na conferência.'
            return False
        ctx.passo(f"Limpando backups antigos no destino (guarda {c['manter']} diários e {c['manter_semanais']} semanais)")
        apagados = _limpar(destino, c['manter'], ctx.log, protegido=local.name, semanais=c['manter_semanais'])
        ctx.log(f"Apagados: {', '.join(apagados)}" if apagados else 'Nada a apagar.')
        return True
    except (OSError, Erro) as e:
        item['erro'] = f'Falha ao copiar para {destino}: {e}'
        ctx.log(f"ERRO: {item['erro']}")
        return False
    finally:
        desconectar_rede(unc)


def _sha256(caminho):
    h = hashlib.sha256()
    with open(caminho, 'rb') as f:
        for bloco in iter(lambda: f.read(1 << 20), b''):
            h.update(bloco)
    return h.hexdigest()


def localizar(arquivo):
    """Onde está um backup do histórico: no destino (preferido) ou na pasta local."""
    if not RE_ARQUIVO.match(arquivo or ''):
        return None
    c = cfg()
    for pasta in ([Path(c['destino'])] if c['destino'] else []) + [pasta_local()]:
        try:
            if (pasta / arquivo).is_file():
                return pasta / arquivo
        except OSError:
            continue
    return None


def tarefa_testar(arquivo):
    def executar(ctx):
        c = cfg()
        unc = conectar_rede(c['destino']) if c['destino'] else None
        baixado = None
        try:
            caminho = localizar(arquivo)
            drive_id = next((h.get('drive_id') for h in historico() if h.get('arquivo') == arquivo), None)
            if not caminho and drive_id and drive.ligado():
                ctx.passo('Baixando do Google Drive para conferir')
                caminho = baixado = pasta_local() / f'conferir-{arquivo}.parcial'
                try:
                    baixado.parent.mkdir(parents=True, exist_ok=True)
                    drive.Cliente().baixar(drive_id, baixado)
                except (OSError, drive.Erro) as e:
                    ctx.falhar(f'Não consegui baixar {arquivo} do Google Drive: {e}')
            if not caminho:
                ctx.falhar(f'{arquivo} não foi encontrado no destino, no Google Drive nem na pasta local.')
            ctx.passo(f'Conferindo {caminho}')
            r = testar_zip(caminho, ctx.log)
            r['onde'] = 'Google Drive' if baixado else str(caminho)
            _atualizar_registro(arquivo, teste=r)
            if not r['ok']:
                ctx.falhar(f"{arquivo} tem {len(r['erros'])} erro(s): {r['erros'][0]}")
            return f"{arquivo} íntegro: {r['arquivos']} arquivo(s), {r['sqlite_ok']} banco(s) SQLite ok."
        finally:
            if baixado:
                baixado.unlink(missing_ok=True)
            desconectar_rede(unc)
    return executar


# --- agenda e alertas ---
def devido(agora, ultimo_dia):
    """True se já passou do horário de hoje e o backup automático de hoje ainda não rodou."""
    c = cfg()
    if not c['ativo']:
        return False
    try:
        h, m = (int(x) for x in c['horario'].split(':'))
    except ValueError:
        h, m = 2, 0
    return agora.date().isoformat() != ultimo_dia and agora >= agora.replace(hour=h, minute=m, second=0, microsecond=0)


def condicoes(agora, painel_desde):
    """Alertas do backup: [(chave, condição)] no formato do alertas.py."""
    from alertas import condicao
    c = cfg()
    if not c['ativo']:
        return []
    lista = historico()
    r = []
    if lista and not lista[0].get('ok') and lista[0].get('erro'):
        r.append(('backup-falhou', condicao('backup', 'erro', 'O último backup falhou', lista[0]['erro'], lembrete_h=24)))
    ok = next((h for h in lista if h.get('ok')), None)
    referencia = datetime.fromisoformat(ok['criado']) if ok else painel_desde
    if agora - referencia > ATRASO_ALERTA:
        r.append(('backup-atrasado', condicao('backup', 'alerta', 'Sem backup bem-sucedido há mais de 26 horas' if ok else 'Ainda não há nenhum backup',
                                           'Veja a aba Operação do painel.', lembrete_h=24)))
    if not c['destino'] and not drive.ligado():
        r.append(('backup-so-local', condicao('backup', 'alerta', 'O backup está ficando só no próprio servidor',
                                           'Configure o Google Drive (BACKUP_DRIVE_PASTA no .env do painel) ou uma pasta de rede.',
                                           lembrete_h=24 * 7, resolvido=False)))
    return r
