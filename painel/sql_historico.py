"""Aba SQL, etapa 03: versões dos objetos (snapshots), comparação banco × repositório e alertas.

Versões (tabela sql_versoes no historico.db, o mesmo SQLite do histórico de CPU/memória):
- Uma linha por (objeto, modify_date): só grava quando a data de alteração do banco muda. A primeira
  captura de um objeto é a linha de base. hash = sha256 da definição normalizada (sql_comparar):
  dá para saber se o repositório é igual a alguma versão que o banco já teve.
- Tabela não tem OBJECT_DEFINITION: guarda o CREATE TABLE reconstruído (catalogo_sql.ddl_tabela) e
  o hash da estrutura (colunas, tipos, nulo, índices).
- Jobs ficam de fora (o painel não lê o msdb): o histórico deles é o git log do script.
- Quando captura: no monitor do painel, a cada 15 min, só os objetos catalogados (uma consulta leve
  com as datas de alteração; a definição só dos que mudaram); e ao carregar a aba ou abrir um
  programa, com a definição que já veio do banco (catalogo_sql.situacao_ao_vivo).
- Retenção: guarda todas as versões (são poucas: só quando alguém altera um objeto nosso). Se as
  definições guardadas passarem de LIMITE_MB, a aba avisa em "Precisa de atenção"; aí dá para
  apagar as mais antigas direto no historico.db (DELETE FROM sql_versoes WHERE ...).
- O banco informa QUANDO o objeto mudou, não QUEM mudou.

Banco × repositório: igual, diferente (repositório à frente ou alterado direto no banco), só no
repositório, só no banco ou não comparável (com o motivo). "Repositório à frente" × "alterado
direto no banco": se o repositório é igual a uma versão antiga do banco, o banco mudou depois; se
não, vale a data do último commit do script contra a data de alteração no banco.

Nada aqui escreve no banco do ERP: as leituras são as consultas fixas do sql_banco.py.
"""
import logging
import re
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import catalogo_sql as cat
import git_ops
import historico
import sql_banco
import sql_comparar as cmp
import sql_scripts
from catalogo_sql import ErroCadastro
from sql_banco import ErroBanco

log = logging.getLogger('painel.sql')

INTERVALO_MONITOR = 15 * 60
LIMITE_MB = 50
TTL_HEAD = 30
MAX_COMMITS = 200
MAX_MUDANCAS_JOB = 15
RE_REF = re.compile(r'^(banco|repo|v:\d{1,9}|c:[0-9a-f]{7,40})$')
AVISO_QUEM = 'O banco informa quando o objeto mudou, não quem mudou.'

_lock = threading.Lock()
_estado = {'monitor_em': None, 'monitor_erro': None, 'monitor_novos': 0, 'tamanho': None, 'tamanho_ts': 0.0}


# ---------- SQLite ----------

def conectar(arq=None):
    conn = historico.conectar(arq)
    conn.execute('CREATE TABLE IF NOT EXISTS sql_versoes (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                 'objeto TEXT NOT NULL, tipo TEXT NOT NULL, modify_date TEXT NOT NULL, hash TEXT NOT NULL, '
                 'definicao TEXT NOT NULL, capturada_em TEXT NOT NULL)')
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS ux_sql_versoes ON sql_versoes (objeto COLLATE NOCASE, modify_date)')
    return conn


@contextmanager
def _db():
    with _lock:
        conn = conectar()
        try:
            yield conn
        finally:
            conn.close()


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def _definicao_e_hash(info, det):
    if info['tipo'] == 'tabela':
        if not det or 'colunas' not in det:
            return None
        ddl = cat.ddl_tabela(info['nome'], det)
        try:
            return ddl, cmp.hash_texto(cmp.texto_assinatura(cmp.assinatura_tabela(ddl, info['nome'])))
        except cmp.NaoComparavel:
            return None
    if not info.get('definicao'):
        return None  # criptografado ou sem VIEW DEFINITION
    return info['definicao'], cmp.hash_definicao(info['definicao'])


def registrar(info, det=None):
    """Grava a versão se a data de alteração for nova. True se gravou."""
    if not info or not info.get('alterado') or info.get('tipo') not in cat.TIPOS_BANCO:
        return False
    dh = _definicao_e_hash(info, det)
    if not dh:
        return False
    with _db() as conn, conn:
        cur = conn.execute('INSERT OR IGNORE INTO sql_versoes (objeto, tipo, modify_date, hash, definicao, capturada_em) '
                           'VALUES (?, ?, ?, ?, ?, ?)', (info['nome'], info['tipo'], info['alterado'], dh[1], dh[0], _agora()))
        novo = cur.rowcount > 0
    if novo:
        _estado['tamanho_ts'] = 0.0
    return novo


def versoes(nomes):
    """{nome minúsculo: [versões da mais antiga para a mais nova]} (sem a definição)."""
    nomes = list(dict.fromkeys(n.lower() for n in nomes))
    if not nomes:
        return {}
    marcas = ','.join('?' * len(nomes))
    with _db() as conn:
        linhas = conn.execute(f'SELECT id, objeto, tipo, modify_date, hash, capturada_em FROM sql_versoes '
                              f'WHERE lower(objeto) IN ({marcas}) ORDER BY modify_date, id', nomes).fetchall()
    saida = {}
    for i, objeto, tipo, modify, h, capt in linhas:
        saida.setdefault(objeto.lower(), []).append({'id': i, 'objeto': objeto, 'tipo': tipo, 'modify_date': modify,
                                                     'hash': h, 'capturada_em': capt})
    return saida


def versao(vid, nome):
    with _db() as conn:
        r = conn.execute('SELECT id, objeto, tipo, modify_date, hash, definicao, capturada_em FROM sql_versoes '
                         'WHERE id = ? AND objeto = ? COLLATE NOCASE', (vid, nome)).fetchone()
    if not r:
        raise ErroCadastro('Versão não encontrada no histórico deste objeto.', 404)
    return dict(zip(('id', 'objeto', 'tipo', 'modify_date', 'hash', 'definicao', 'capturada_em'), r))


def tamanho():
    """{'versoes', 'bytes'} das definições guardadas (lido no máximo a cada 10 min)."""
    if _estado['tamanho'] is None or time.time() - _estado['tamanho_ts'] > 600:
        try:
            with _db() as conn:
                n, b = conn.execute('SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(definicao AS BLOB))), 0) FROM sql_versoes').fetchone()
            _estado['tamanho'] = {'versoes': n, 'bytes': b}
        except sqlite3.Error:
            log.exception('Histórico SQL: não consegui medir o tamanho')
            _estado['tamanho'] = {'versoes': None, 'bytes': None}
        _estado['tamanho_ts'] = time.time()
    return _estado['tamanho']


def estado():
    t = tamanho()
    return {'monitor_em': _estado['monitor_em'], 'monitor_erro': _estado['monitor_erro'],
            'intervalo_min': INTERVALO_MONITOR // 60, 'versoes': t['versoes'], 'bytes': t['bytes'], 'limite_mb': LIMITE_MB}


# ---------- captura ----------

def _nomes_catalogados(programas):
    banco = sql_banco.banco_configurado().lower()
    return sorted({o['nome'] for p in programas if not p['banco'] or p['banco'].lower() == banco
                   for o in p['objetos'] if o['tipo'] != 'job'}, key=str.lower)


def capturar_monitor():
    """Ciclo do monitor: uma consulta com as datas de alteração dos objetos catalogados e a
    definição só dos que mudaram desde a última versão guardada. Devolve quantas versões gravou."""
    if not sql_banco.configurado():
        return 0
    try:
        programas = cat.ler_programas()
    except ErroCadastro:
        return 0
    nomes = _nomes_catalogados(programas)
    if not nomes:
        return 0
    ultimas = {k: v[-1] for k, v in versoes(nomes).items()}
    novos = 0
    try:
        with sql_banco.Conexao() as c:
            for chave, d in c.datas(nomes).items():
                u = ultimas.get(chave)
                if u and u['modify_date'] == d['alterado']:
                    continue
                info = c.objeto(cat.nome_para_object_id(d['nome']))
                if not info:
                    continue
                det = c.detalhes(info['object_id'], 'tabela', dependencias=False) if info['tipo'] == 'tabela' else None
                if registrar(info, det):
                    novos += 1
                    log.info('Histórico SQL: versão nova de %s (alterado no banco em %s)', info['nome'], info['alterado'])
        _estado.update(monitor_em=_agora(), monitor_erro=None, monitor_novos=novos)
    except ErroBanco as e:
        _estado.update(monitor_erro=str(e))
        raise
    t = tamanho()
    if t['bytes'] and t['bytes'] > LIMITE_MB * 2**20:
        log.warning('Histórico SQL: %d versões ocupam %.1f MB (limite de aviso: %d MB)', t['versoes'], t['bytes'] / 2**20, LIMITE_MB)
    return novos


def _capturar_vivos(objetos, vivos, ultimas):
    """Grava as versões novas com a definição que já veio do banco. True se gravou alguma."""
    gravou = False
    for o in objetos:
        info = vivos.get(o['nome'].lower())
        if not info:
            continue
        u = ultimas.get(o['nome'].lower())
        if u and u['modify_date'] == info['alterado']:
            continue
        det = None
        if info['tipo'] == 'tabela':
            try:
                _, det = cat.objeto_vivo(o['nome'], detalhes=True)
            except ErroBanco:
                continue
        try:
            gravou = registrar(info, det) or gravou
        except sqlite3.Error:
            log.exception('Histórico SQL: não consegui gravar a versão de %s', o['nome'])
    return gravou


# ---------- git do script ----------

_heads = {}
_commits = {}
_textos = {}
_git_lock = threading.Lock()


def local_do_script(programa, o):
    """(clone, caminho relativo à raiz do clone) do script do objeto."""
    if o['script_status'] != 'ok' or not o['script_local']:
        cat.texto_script(o)  # levanta ErroCadastro com o motivo certo
    s = o['script']
    clone = cat.localizar_repo(s['repo']) if s.get('repo') else cat.repo_dir()
    if not clone:
        raise ErroCadastro(f"O repositório {s.get('repo')} não está neste servidor.", 404)
    base = Path(clone).resolve()
    alvo = Path(o['script_local']).resolve()
    if not alvo.is_relative_to(base):
        raise ErroCadastro('Script fora do repositório.', 400)
    return base, alvo.relative_to(base).as_posix()


def _head(clone):
    item = _heads.get(str(clone))
    if item and time.time() - item[0] < TTL_HEAD:
        return item[1]
    sha = git_ops.git(clone, 'rev-parse', 'HEAD', timeout=15)
    _heads[str(clone)] = (time.time(), sha)
    return sha


def _dt(iso):
    """ISO (com ou sem fuso) -> datetime local sem fuso, para comparar com o modify_date do banco."""
    d = datetime.fromisoformat(iso)
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def _log(clone, rel, *rev, follow=True):
    args = ['log'] + (['--follow'] if follow else ['--full-history']) + [
        f'-n{MAX_COMMITS}', '--name-only', '--format=@@commit@@%H%x00%h%x00%cI%x00%an%x00%s', *rev, '--', rel]
    lista = []
    for bloco in git_ops.git(clone, *args, timeout=30).split('@@commit@@'):
        cab, _, resto = bloco.partition('\n')
        partes = cab.split('\x00')
        if len(partes) < 5:
            continue
        caminho = next((l.strip() for l in resto.splitlines() if l.strip()), rel)
        lista.append({'commit': partes[0], 'curto': partes[1], 'data': partes[2], 'autor': partes[3],
                      'mensagem': partes[4], 'caminho': caminho})
    return lista


_RE_SUBTREE_DIR = re.compile(r'^git-subtree-dir:\s*(\S+)\s*$', re.M)
_RE_SUBTREE_SPLIT = re.compile(r'^git-subtree-split:\s*([0-9a-f]{40})\s*$', re.M)


def commits_do_script(clone, rel):
    """git log do arquivo, do mais novo para o mais antigo: [{commit, curto, data, autor, mensagem,
    caminho}] (caminho = onde o arquivo estava naquele commit). None se não for clone git.

    --follow acompanha renomeações, mas não atravessa merges; --full-history pega o merge. Se o
    arquivo entrou por "git subtree add" (ex.: CHE-CLI-EMAIL-V2 -> programas/aviso-chegada-v2), o
    histórico continua no repositório de origem, pelo commit de git-subtree-split."""
    if not (Path(clone) / '.git').exists():
        return None
    with _git_lock:
        head = _head(clone)
        chave = (str(clone), rel)
        item = _commits.get(chave)
        if item and item[0] == head:
            return item[1]
        vistos, lista = set(), []
        for c in _log(clone, rel) + _log(clone, rel, follow=False):
            if c['commit'] not in vistos:
                vistos.add(c['commit'])
                lista.append(c)
        lista.sort(key=lambda c: _dt(c['data']), reverse=True)
        if lista and len(lista) < MAX_COMMITS:
            corpo = git_ops.git(clone, 'log', '-1', '--format=%B', lista[-1]['commit'], timeout=15)
            pasta, split = _RE_SUBTREE_DIR.search(corpo), _RE_SUBTREE_SPLIT.search(corpo)
            if pasta and split and rel.startswith(pasta.group(1).rstrip('/') + '/'):
                lista[-1]['caminho'] = rel
                sub = rel[len(pasta.group(1).rstrip('/')) + 1:]
                for c in _log(clone, sub, split.group(1)):
                    if c['commit'] not in vistos:
                        vistos.add(c['commit'])
                        c['origem_subtree'] = True
                        lista.append(c)
        _commits[chave] = (head, lista)
        return lista


def texto_no_commit(clone, sha, caminho):
    chave = (str(clone), sha, caminho)
    with _git_lock:
        if chave in _textos:
            return _textos[chave]
    dados = git_ops.git_bytes(clone, 'show', f'{sha}:{caminho}', timeout=30)
    if len(dados) > cat.MAX_TEXTO:
        raise ErroCadastro('Arquivo grande demais para comparar.', 413)
    texto = sql_scripts.decodificar(dados)
    with _git_lock:
        if len(_textos) > 128:
            _textos.clear()
        _textos[chave] = texto
    return texto


def _commits_ou_vazio(programa, o):
    try:
        clone, rel = local_do_script(programa, o)
        return clone, rel, commits_do_script(clone, rel) or []
    except (ErroCadastro, git_ops.GitErro, OSError) as e:
        log.info('Histórico SQL: sem git log de %s (%s)', o['nome'], e)
        return None, None, []
    except Exception:  # git sumiu do PATH, timeout...
        log.exception('Histórico SQL: falha no git log de %s', o['nome'])
        return None, None, []


# ---------- banco × repositório ----------

_repo_cache = {}


def lado_repo(o, texto=None):
    """(texto para comparar, hash, motivo). Tabela: a estrutura lida do script; demais: o lote do
    CREATE/ALTER do objeto. motivo != None = não comparável."""
    if texto is None:
        arq = Path(o['script_local'])
        st = arq.stat()
        chave = (str(arq), st.st_mtime_ns, st.st_size, o['nome'].lower(), o['tipo'])
        if chave in _repo_cache:
            return _repo_cache[chave]
        r = lado_repo(o, cat.texto_script(o))
        if len(_repo_cache) > 256:
            _repo_cache.clear()
        _repo_cache[chave] = r
        return r
    if o['tipo'] == 'tabela':
        try:
            t = cmp.texto_assinatura(cmp.assinatura_tabela(texto, o['nome']))
        except cmp.NaoComparavel as e:
            return None, None, str(e)
        return t, cmp.hash_texto(t), None
    lote = sql_scripts.lote_do_objeto(texto, o['nome'])
    if lote is None:
        return None, None, f'O script não tem CREATE/ALTER de {o["nome"]}.'
    return lote, cmp.hash_definicao(lote), None


def _fmt(iso):
    try:
        return f'{_dt(iso):%d/%m/%Y %H:%M}'
    except (TypeError, ValueError):
        return iso or '?'


def comparar(programa, o, info, lista_versoes):
    """Situação do objeto banco × repositório, para a tela e os alertas."""
    estado_vivo = (o.get('ao_vivo') or {}).get('estado')
    if estado_vivo in (None, 'sem_leitura', 'outro_banco'):
        return {'estado': estado_vivo or 'sem_leitura'}
    if o['script_status'] == 'outro_repo':
        return {'estado': 'nao_comparavel', 'motivo': f"O repositório {o['script'].get('repo')} não está neste servidor."}
    if o['script_status'] != 'ok':
        return {'estado': 'so_banco' if estado_vivo == 'existe' else 'ausente'}
    try:
        _, h_repo, motivo = lado_repo(o)
    except (ErroCadastro, OSError) as e:
        return {'estado': 'nao_comparavel', 'motivo': str(e)}
    if motivo:
        return {'estado': 'nao_comparavel', 'motivo': motivo}
    if estado_vivo == 'nao_existe':
        r = {'estado': 'so_repositorio'}
        if lista_versoes:
            r['sumiu'] = True
            r['ultima_versao'] = lista_versoes[-1]['modify_date']
        return r
    ultima = lista_versoes[-1] if lista_versoes else None
    if ultima and ultima['modify_date'] == info['alterado']:
        h_banco = ultima['hash']
    elif info['tipo'] != 'tabela' and info.get('definicao'):
        h_banco = cmp.hash_definicao(info['definicao'])
    elif info['tipo'] == 'tabela':
        return {'estado': 'nao_comparavel', 'motivo': 'Sem leitura da estrutura da tabela agora.'}
    else:
        return {'estado': 'nao_comparavel', 'motivo': 'O banco não devolveu a definição (objeto criptografado ou sem VIEW DEFINITION).'}
    if h_banco == h_repo:
        return {'estado': 'igual'}
    r = {'estado': 'diferente', 'alterado': info['alterado']}
    # O repositório já foi igual a uma versão antiga do banco? Então o banco mudou depois dela.
    iguais = [k for k, v in enumerate(lista_versoes) if v['hash'] == h_repo]
    if iguais and iguais[-1] + 1 < len(lista_versoes):
        r.update(caso='banco_alterado', desde=lista_versoes[iguais[-1] + 1]['modify_date'], base='historico')
        return r
    clone, _, commits = _commits_ou_vazio(programa, o)
    data_repo = _data_da_ultima_mudanca(clone, commits, o) if commits else None
    if data_repo is None:
        try:
            data_repo = datetime.fromtimestamp(Path(o['script_local']).stat().st_mtime).isoformat(timespec='seconds')
        except OSError:
            data_repo = None
    try:
        repo_depois = data_repo is not None and _dt(data_repo) > _dt(info['alterado'])
    except (TypeError, ValueError):
        repo_depois = False
    if repo_depois:
        r.update(caso='repo_a_frente', desde=data_repo, base='commit' if commits else 'arquivo')
    else:
        r.update(caso='banco_alterado', desde=info['alterado'], base='data')
    return r


def _data_da_ultima_mudanca(clone, commits, o, limite=10):
    """Data do commit mais novo que mudou o objeto de verdade. Commit que só move o arquivo (ex.: a
    migração para o sql-empresa) não conta: "o script mudou em" tem de ser a data da mudança."""
    def chave(texto):
        if o['tipo'] in ('tabela', 'job'):
            return cmp.texto_job_sem_comentarios(texto)
        lote = sql_scripts.lote_do_objeto(texto, o['nome'])
        return cmp.hash_definicao(lote if lote is not None else texto)
    try:
        for k, c in enumerate(commits[:limite]):
            if k + 1 >= len(commits):
                return c['data']
            atual = chave(texto_no_commit(clone, c['commit'], c['caminho']))
            anterior = chave(texto_no_commit(clone, commits[k + 1]['commit'], commits[k + 1]['caminho']))
            if atual != anterior:
                return c['data']
    except (ErroCadastro, git_ops.GitErro, OSError):
        pass
    return commits[0]['data']


# ---------- jobs: o script mudou depois da última aplicação? ----------

def _aplicacoes_do_job(pasta, nome):
    """Datas (ISO) das alterações "aplicada" do job em alteracoes/*/alteracao.json (etapa 04)."""
    datas = []
    base = Path(pasta) / 'alteracoes'
    if not base.is_dir():
        return datas
    for arq in base.glob('*/alteracao.json'):
        try:
            a = cat.ler_json(arq)
        except (OSError, ValueError):
            continue
        if not isinstance(a, dict) or a.get('situacao') != 'aplicada' or not isinstance(a.get('aplicada_em'), str):
            continue
        objs = a.get('objetos') if isinstance(a.get('objetos'), list) else []
        if any(isinstance(x, dict) and x.get('tipo') == 'job' and str(x.get('nome', '')).lower() == nome.lower() for x in objs):
            datas.append(a['aplicada_em'])
    return datas


def job_script_mudou(programa, o):
    """None, ou {desde, commit, referencia, mudancas} quando o script do job mudou (de verdade, sem
    contar comentários) depois da última alteração aplicada do job ou, sem nenhuma, desde que o
    arquivo entrou no repositório no caminho atual."""
    clone, rel, commits = _commits_ou_vazio(programa, o)
    if not commits:
        return None
    ref, origem = None, 'repositorio'
    try:
        aplicadas = sorted((_dt(d) for d in _aplicacoes_do_job(cat.programas_dir() / programa['id'], o['nome'])), reverse=True)
    except (TypeError, ValueError):
        aplicadas = []
    if aplicadas:
        ref = next((c for c in commits if _dt(c['data']) <= aplicadas[0]), None)
        origem = 'aplicada'
    if ref is None:  # sem aplicação (ou nenhuma antes do primeiro commit): desde que entrou no caminho atual
        no_caminho = [c for c in commits if c['caminho'] == rel]
        ref = (no_caminho or commits)[-1]
    if ref is commits[0] and origem == 'repositorio':
        return None  # um commit só: o script é o mesmo desde que entrou
    try:
        antes = texto_no_commit(clone, ref['commit'], ref['caminho'])
        atual = cat.texto_script(o)
    except (ErroCadastro, git_ops.GitErro, OSError):
        return None
    if cmp.texto_job_sem_comentarios(antes) == cmp.texto_job_sem_comentarios(atual):
        return None
    mud = cmp.mudancas_job(sql_scripts.ler_job(antes, o['nome']), sql_scripts.ler_job(atual, o['nome']))
    return {'desde': ref['data'], 'commit': ref['curto'], 'referencia': origem,
            'mudancas': mud or ['mudou fora dos parâmetros do job (veja a diferença)']}


# ---------- catálogo: comparação e resumo do histórico de cada objeto ----------

def enriquecer(programas, vivos):
    """Acrescenta a cada objeto 'comparacao' e 'historico' (resumo das versões) e, aos jobs,
    'script_mudou'. Grava as versões novas que vieram do banco nesta leitura."""
    nomes = _nomes_catalogados(programas)
    erro = None
    try:
        hist = versoes(nomes)
        objetos = [o for p in programas for o in p['objetos']
                   if o['tipo'] != 'job' and (o.get('ao_vivo') or {}).get('estado') == 'existe']
        if _capturar_vivos(objetos, vivos, {k: v[-1] for k, v in hist.items()}):
            hist = versoes(nomes)
    except sqlite3.Error as e:
        log.exception('Histórico SQL: falha no historico.db')
        hist, erro = {}, f'Histórico de versões indisponível ({e}).'
    for p in programas:
        for o in p['objetos']:
            if o['tipo'] == 'job':
                try:
                    o['script_mudou'] = job_script_mudou(p, o) if o['script_status'] == 'ok' else None
                except Exception:
                    log.exception('Histórico SQL: falha ao conferir o script do job %s', o['nome'])
                    o['script_mudou'] = None
                continue
            lista = hist.get(o['nome'].lower(), [])
            o['historico'] = {'n': len(lista), 'primeira': lista[0]['capturada_em'] if lista else None,
                              'ultima': lista[-1]['modify_date'] if lista else None}
            try:
                o['comparacao'] = comparar(p, o, vivos.get(o['nome'].lower()), lista)
            except Exception:
                log.exception('Histórico SQL: falha ao comparar %s', o['nome'])
                o['comparacao'] = {'estado': 'nao_comparavel', 'motivo': 'Erro ao comparar (veja o log do painel).'}
    return erro


def alertas(programas, add):
    """Itens de "Precisa de atenção" desta etapa (chamado por catalogo_sql.atencao)."""
    for p in programas:
        desativado = p['situacao'] == 'desativado'
        for o in p['objetos']:
            if o['tipo'] == 'job':
                m = o.get('script_mudou')
                if m:
                    ref = 'da última alteração aplicada' if m['referencia'] == 'aplicada' else 'que entrou no repositório'
                    add('alerta', f'Script do job mudou — falta pedir a execução ao datacenter? ({o["nome"]})',
                        f"Desde {ref} ({_fmt(m['desde'])}, commit {m['commit']}): {'; '.join(m['mudancas'][:3])}"
                        + (f' e mais {len(m["mudancas"]) - 3}' if len(m['mudancas']) > 3 else '') + '.',
                        p['id'], 'historico-script', o['nome'])
                for passo in (o.get('job') or {}).get('passos', []):
                    for x in passo['chama']:
                        if isinstance(x, dict) and x.get('existe') is False:
                            add('alerta' if desativado else 'erro', f'Job {o["nome"]} chama {x["nome"]}, que não existe no banco',
                                f'Passo {passo["id"]} ({passo["nome"]}): o job vai falhar nesse passo.', p['id'], 'abrir', o['nome'])
                continue
            c = o.get('comparacao') or {}
            if c.get('estado') != 'diferente':
                continue
            if c.get('caso') == 'repo_a_frente':
                add('alerta', f'Repositório à frente: {o["nome"]}',
                    f'O script mudou em {_fmt(c["desde"])} e o banco ainda está na versão de {_fmt(c["alterado"])}. '
                    'Falta pedir a execução ao datacenter?', p['id'], 'diff', o['nome'])
            else:
                add('alerta' if desativado else 'erro', f'{o["nome"]} alterado direto no banco',
                    f'Diferente do repositório desde {_fmt(c["desde"])}. Traga a mudança para o script '
                    '(ou peça ao datacenter para voltar a versão do repositório).', p['id'], 'diff', o['nome'])
    t = tamanho()
    if t['bytes'] and t['bytes'] > LIMITE_MB * 2**20:
        add('alerta', f'Histórico de versões SQL com {t["bytes"] / 2**20:.0f} MB',
            f'Passou do limite de aviso ({LIMITE_MB} MB, {t["versoes"]} versões) no historico.db do painel. '
            'Apague as versões mais antigas da tabela sql_versoes se precisar de espaço.')


# ---------- linha do tempo e comparações escolhidas na tela ----------

def linha_do_tempo(programa):
    """Versões no banco e commits do script de cada objeto do programa. Captura antes (abrir o
    programa conta como captura)."""
    objetos = [o for o in programa['objetos'] if o['tipo'] != 'job']
    banco = sql_banco.banco_configurado().lower()
    vivos = {}
    if objetos and (not programa['banco'] or programa['banco'].lower() == banco):
        vivos = {k: v for k, v in cat.situacao_ao_vivo([o['nome'] for o in objetos]).items() if v}
    hist = versoes([o['nome'] for o in objetos])
    if _capturar_vivos(objetos, vivos, {k: v[-1] for k, v in hist.items()}):
        hist = versoes([o['nome'] for o in objetos])
    saida = {}
    for o in programa['objetos']:
        item = {'nome': o['nome'], 'tipo': o['tipo']}
        h_repo = None
        if o['tipo'] != 'job':
            if o['script_status'] == 'ok':
                try:
                    _, h_repo, _ = lado_repo(o)
                except (ErroCadastro, OSError):
                    h_repo = None
            lista = hist.get(o['nome'].lower(), [])
            item['versoes'] = [{'id': v['id'], 'modify_date': v['modify_date'], 'capturada_em': v['capturada_em'],
                                'inicial': k == 0, 'igual_repo': h_repo is not None and v['hash'] == h_repo,
                                'atual': k == len(lista) - 1 and (vivos.get(o['nome'].lower()) or {}).get('alterado') == v['modify_date']}
                               for k, v in enumerate(lista)][::-1]
        clone, rel, commits = _commits_ou_vazio(programa, o) if o['script_status'] == 'ok' else (None, None, [])
        item['script'] = {'disponivel': bool(commits), 'caminho': o['script'] and o['script'].get('caminho'),
                          'repo': o['script'] and o['script'].get('repo'), 'git': clone is not None}
        lista_c = [{k: c[k] for k in ('commit', 'curto', 'data', 'autor', 'mensagem', 'caminho')} for c in commits[:50]]
        if o['tipo'] == 'job':
            for k, c in enumerate(lista_c[:MAX_MUDANCAS_JOB]):
                if k + 1 >= len(commits):
                    c['mudancas'] = ['versão inicial do script']
                    continue
                try:
                    novo = texto_no_commit(clone, c['commit'], c['caminho'])
                    velho = texto_no_commit(clone, commits[k + 1]['commit'], commits[k + 1]['caminho'])
                    if cmp.normalizar(velho, cabecalho=False) == cmp.normalizar(novo, cabecalho=False):
                        movido = c['caminho'] != commits[k + 1]['caminho']
                        c['mudancas'] = ['arquivo igual ao anterior' + (' (só mudou de lugar)' if movido else '')]
                    else:
                        c['mudancas'] = cmp.mudancas_job(sql_scripts.ler_job(velho, o['nome']), sql_scripts.ler_job(novo, o['nome'])) \
                            or (['só comentários ou formatação'] if cmp.texto_job_sem_comentarios(velho) == cmp.texto_job_sem_comentarios(novo)
                                else ['mudou fora dos parâmetros do job'])
                except (ErroCadastro, git_ops.GitErro, OSError):
                    c['mudancas'] = None
        item['script']['commits'] = lista_c
        item['script']['total'] = len(commits)
        saida[o['nome'].lower()] = item
    return {'objetos': saida, 'aviso': AVISO_QUEM, 'estado': estado()}


def _rotulo_commit(c):
    return f"Commit {c['curto']} de {_fmt(c['data'])}"


def _commits_para_tela(programa, o):
    """(clone, commits) para "ver esta versão"/"comparar": falha do git vira mensagem, não erro 500."""
    clone, rel = local_do_script(programa, o)
    try:
        return clone, commits_do_script(clone, rel) or []
    except (git_ops.GitErro, subprocess.TimeoutExpired) as e:
        log.info('Histórico SQL: git log de %s falhou (%s)', o['nome'], e)
        raise ErroCadastro('Não consegui ler o histórico do script no git agora.', 503) from None


def resolver(programa, o, ref):
    """Texto de um lado da comparação. ref: banco | repo | v:<id> | c:<commit>."""
    if not isinstance(ref, str) or not RE_REF.match(ref):
        raise ErroCadastro('Versão inválida.')
    nome_curto = o['nome'].split('.')[-1] if o['tipo'] != 'job' else re.sub(r'[^\w.-]+', '_', o['nome'])
    if ref == 'banco':
        if o['tipo'] == 'job':
            raise ErroCadastro('O painel não lê jobs no banco (msdb).')
        info, det = cat.objeto_vivo(o['nome'], detalhes=o['tipo'] == 'tabela')
        if info is None:
            raise ErroCadastro(f'{o["nome"]} não existe no banco.', 404)
        texto = cat.ddl_tabela(info['nome'], det) if info['tipo'] == 'tabela' else (info['definicao'] or '')
        return {'ref': ref, 'titulo': 'Banco agora', 'sub': f"alterado em {_fmt(info['alterado'])}", 'texto': texto,
                'arquivo': f'{nome_curto}_banco.sql', 'objeto_inteiro': True}
    if ref.startswith('v:'):
        v = versao(int(ref[2:]), o['nome'])
        return {'ref': ref, 'titulo': f"Versão de {_fmt(v['modify_date'])}", 'sub': f"capturada em {_fmt(v['capturada_em'])}",
                'texto': v['definicao'], 'arquivo': f"{nome_curto}_{v['modify_date'][:16].replace(':', '').replace('T', '_')}.sql",
                'objeto_inteiro': True}
    if ref == 'repo':
        texto = cat.texto_script(o)
        r = {'ref': ref, 'titulo': 'Repositório agora', 'sub': (f"{o['script']['repo']}: " if o['script'].get('repo') else '') + o['script']['caminho'],
             'texto': texto, 'arquivo': o['script']['caminho'].split('/')[-1], 'objeto_inteiro': False}
    else:
        clone, commits = _commits_para_tela(programa, o)
        c = next((x for x in commits if x['commit'].startswith(ref[2:])), None)
        if not c:
            raise ErroCadastro('Esse commit não está no histórico do script.', 404)
        try:
            texto = texto_no_commit(clone, c['commit'], c['caminho'])
        except (git_ops.GitErro, subprocess.TimeoutExpired):
            raise ErroCadastro('Não consegui ler esta versão do script no git agora.', 503) from None
        r = {'ref': ref, 'titulo': _rotulo_commit(c), 'sub': f"{c['autor']}: {c['mensagem']}", 'texto': texto,
             'arquivo': f"{Path(c['caminho']).stem}_{c['curto']}.sql", 'objeto_inteiro': False}
    if o['tipo'] not in ('job', 'tabela'):
        lote = sql_scripts.lote_do_objeto(r['texto'], o['nome'])
        if lote is not None:
            r.update(texto=lote, objeto_inteiro=True)
        else:
            r['aviso'] = f'Sem CREATE/ALTER de {o["nome"]} neste script: mostrando o arquivo inteiro.'
    return r


def comparar_refs(programa, o, ref_a, ref_b):
    a, b = resolver(programa, o, ref_a), resolver(programa, o, ref_b)
    lados = {ref_a[:1], ref_b[:1]}
    saida = {'a': {k: v for k, v in a.items() if k != 'texto'}, 'b': {k: v for k, v in b.items() if k != 'texto'},
             'modo': 'texto', 'aviso': AVISO_QUEM if lados & {'b', 'v'} else None}
    if o['tipo'] == 'tabela' and lados & {'r', 'c'}:
        # Repositório × banco: pela estrutura (o script e o CREATE reconstruído não têm o mesmo texto).
        try:
            ta = cmp.texto_assinatura(cmp.assinatura_tabela(a['texto'], o['nome']))
            tb = cmp.texto_assinatura(cmp.assinatura_tabela(b['texto'], o['nome']))
        except cmp.NaoComparavel as e:
            return {**saida, 'nao_comparavel': str(e)}
        saida['modo'] = 'estrutura'
        saida['diff'] = cmp.diff(ta, tb, cabecalho=False)
        return saida
    try:
        saida['diff'] = cmp.diff(a['texto'], b['texto'], cabecalho=o['tipo'] != 'job')
    except ValueError as e:
        return {**saida, 'nao_comparavel': str(e)}
    if o['tipo'] == 'job':
        saida['mudancas'] = cmp.mudancas_job(sql_scripts.ler_job(a['texto'], o['nome']), sql_scripts.ler_job(b['texto'], o['nome']))
    for lado, r in (('a', a), ('b', b)):
        if r.get('aviso'):
            saida['aviso_' + lado] = r['aviso']
    return saida


def referencia_anterior(programa, o, ref):
    """Para "comparar com a anterior": a versão/commit imediatamente anterior a ref (ou None)."""
    if not isinstance(ref, str) or not RE_REF.match(ref):
        raise ErroCadastro('Versão inválida.')
    if ref.startswith('v:'):
        lista = versoes([o['nome']]).get(o['nome'].lower(), [])
        ids = [v['id'] for v in lista]
        vid = int(ref[2:])
        if vid in ids and ids.index(vid) > 0:
            return f'v:{ids[ids.index(vid) - 1]}'
        return None
    if ref.startswith('c:'):
        _, commits = _commits_para_tela(programa, o)
        idx = next((k for k, c in enumerate(commits) if c['commit'].startswith(ref[2:])), None)
        if idx is not None and idx + 1 < len(commits):
            return 'c:' + commits[idx + 1]['commit']
    return None
