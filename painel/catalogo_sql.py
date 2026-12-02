"""Aba SQL do painel: catálogo dos "programas SQL" (repositório sql-empresa) e situação ao vivo.

Contrato: Programas\\PROMPTS-ABA-SQL\\00-contexto-comum.md e o CLAUDE.md do sql-empresa.

- Repositório: lê programas/*/programa.json e config.json, valida o formato e devolve os erros de
  cadastro de forma amigável, sem derrubar a aba (um programa inválido aparece com o erro).
- Banco: situação ao vivo pelo sql_banco.py (só SELECT fixo em sys.*), com cache curto por objeto.
- Jobs: só pelo script do repositório (job_do_repositorio); o msdb não é lido.
- Descoberta: objetos do banco que parecem nossos e ainda não estão em nenhum programa.json.
- "Precisa de atenção": o que a aba mostra no topo.

Gravação no repositório (cadastro, anexos, commit/push): sql_escrita.py. Versões, comparação banco ×
repositório e os alertas delas: sql_historico.py (chamado por catalogo() e atencao()). A etapa de
alteração/chamado entra como outro módulo ao lado, usando ler_programas(), situacao_ao_vivo() e
sql_scripts.lote_do_objeto().
"""
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

import config
import sql_banco
import sql_scripts
from sql_banco import ErroBanco

REPO_PADRAO = r'C:\Servicos\sql-empresa'
SITUACOES = ('producao', 'teste', 'desativado')
TIPOS = ('procedure', 'funcao', 'view', 'trigger', 'tabela', 'job')
TIPOS_BANCO = TIPOS[:-1]
RE_ID = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
TAM_ID = 60
RE_NOME_OBJETO = re.compile(r'^[A-Za-z_][\w$#@]{0,127}\.[A-Za-z_][\w$#@]{0,127}$')
RE_NOME_LIVRE = re.compile(r'^[^\x00-\x1f\[\]]{1,128}\.[^\x00-\x1f\[\]]{1,128}$')
RE_NOME_JOB = re.compile(r'^[^\x00-\x1f\'"]{1,128}$')
RE_REPO = re.compile(r'^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$')

# Anexos: o que a aba sabe mostrar. SVG nunca (pode ter script); HTML e drawio só para baixar.
VISUAL_ANEXO = {'png': 'imagem', 'jpg': 'imagem', 'jpeg': 'imagem', 'webp': 'imagem', 'gif': 'imagem',
                'pdf': 'pdf', 'txt': 'texto', 'md': 'texto', 'sql': 'texto', 'html': 'baixar', 'drawio': 'baixar'}
EXT_TEXTO = ('sql', 'md', 'txt')
MAX_TEXTO = 3 * 1024 * 1024

TTL_OBJETO = 60        # situação de cada objeto no banco
TTL_LISTA = 300        # lista de todos os objetos (descoberta e busca)
TTL_VARREDURA = 300    # CREATE/ALTER nos .sql dos repositórios
ESPERA_APOS_FALHA = 30  # depois de uma falha de conexão, não tentar a cada requisição
PASTAS_IGNORADAS = {'.git', '.venv', 'venv', 'env', 'node_modules', '__pycache__', 'build', 'dist',
                    'site-packages', '.idea', '.vscode', '.pytest_cache', '.mypy_cache', '.claude'}


class ErroCadastro(Exception):
    """Erro para mostrar ao usuário (status HTTP junto)."""

    def __init__(self, mensagem, status=400, **extra):
        super().__init__(mensagem)
        self.status = status
        self.extra = extra


# ---------- caminhos ----------

def repo_dir():
    return Path(os.environ.get('SQL_REPO_DIR') or REPO_PADRAO)


def programas_dir():
    return repo_dir() / 'programas'


def raizes_sistemas():
    """Pastas que contêm os clones dos sistemas (servidor: C:\\Servicos\\apps; em desenvolvimento,
    SQL_DESCOBERTA_DIRS=...\\Programas). Várias separadas por ';'."""
    bruto = os.environ.get('SQL_DESCOBERTA_DIRS')
    if bruto:
        return [Path(p.strip()) for p in bruto.split(';') if p.strip()]
    try:
        return [config.raiz() / 'apps']
    except (OSError, KeyError, ValueError):
        return []


def caminho_seguro(base, relativo):
    """base / relativo, só se o resultado ficar dentro de base (nada de '..', C:\\, \\\\servidor)."""
    if not isinstance(relativo, str) or not relativo.strip() or '\x00' in relativo:
        return None
    rel = relativo.replace('\\', '/').strip()
    p = PurePosixPath(rel)
    if p.is_absolute() or ':' in rel or rel.startswith('/') or any(parte in ('..', '') for parte in p.parts):
        return None
    try:
        base_r = Path(base).resolve()
        final = (base_r / Path(*p.parts)).resolve()
    except (OSError, ValueError):
        return None
    return final if final.is_relative_to(base_r) and final != base_r else None


def pasta_programa(pid):
    if not isinstance(pid, str) or not RE_ID.match(pid) or len(pid) > TAM_ID:
        raise ErroCadastro('Programa inválido.', 404)
    pasta = programas_dir() / pid
    if not (pasta / 'programa.json').is_file():
        raise ErroCadastro('Programa não encontrado no repositório.', 404)
    return pasta


def ext(nome):
    return nome.rsplit('.', 1)[-1].lower() if '.' in nome else ''


# ---------- repositórios dos sistemas ----------

_repos = {'ts': 0, 'mapa': {}}
_repos_lock = threading.Lock()


def _chave_repo(nome):
    return re.sub(r'[^a-z0-9]', '', nome.lower())


def remoto_de(pasta):
    """'empresa/sm-envia' pelo .git/config do clone (sem rodar git), ou None."""
    try:
        texto = (Path(pasta) / '.git' / 'config').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    m = re.search(r'url\s*=\s*\S*?github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?\s*$', texto, re.M)
    return m.group(1) if m else None


def _pastas_de_sistemas():
    """[(rotulo, pasta)] dos clones nas raízes (um nível), sem o próprio sql-empresa."""
    proprio = repo_dir().resolve() if repo_dir().exists() else None
    lista = []
    for raiz in raizes_sistemas():
        try:
            filhos = sorted(p for p in raiz.iterdir() if p.is_dir() and not p.name.startswith(('.', '_')))
        except OSError:
            continue
        for p in filhos:
            if proprio and p.resolve() == proprio:
                continue
            lista.append((remoto_de(p) or p.name, p))
    return lista


def localizar_repo(repo):
    """Clone local do repositório 'empresa/x' (pelo remoto ou, sem git, pelo nome da pasta)."""
    with _repos_lock:
        if time.time() - _repos['ts'] > TTL_VARREDURA:
            mapa = {}
            for rotulo, pasta in _pastas_de_sistemas():
                mapa.setdefault(_chave_repo(rotulo.split('/')[-1]), pasta)
                mapa.setdefault(_chave_repo(pasta.name), pasta)
            _repos.update(ts=time.time(), mapa=mapa)
        return _repos['mapa'].get(_chave_repo(repo.split('/')[-1]))


# ---------- leitura e validação do repositório ----------

def ler_json(caminho):
    with open(caminho, encoding='utf-8-sig') as f:
        return json.load(f)


def ler_config():
    """config.json do sql-empresa (padrões de descoberta e ignorar), com padrões se faltar."""
    cfg = {'banco': sql_banco.banco_configurado(), 'padroes_descoberta': [], 'ignorar': [], 'erro': None}
    arq = repo_dir() / 'config.json'
    try:
        dados = ler_json(arq)
        if not isinstance(dados, dict):
            raise ValueError('não é um objeto JSON')
        for chave in ('padroes_descoberta', 'ignorar'):
            valor = dados.get(chave, [])
            if not isinstance(valor, list) or not all(isinstance(v, str) for v in valor):
                raise ValueError(f'"{chave}" precisa ser uma lista de textos')
            cfg[chave] = valor
        if isinstance(dados.get('banco'), str) and dados['banco']:
            cfg['banco'] = dados['banco']
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        cfg['erro'] = f'config.json inválido: {e}'
    return cfg


def _texto(dados, chave, erros, obrigatorio=False, maximo=4000):
    v = dados.get(chave)
    if v is None and not obrigatorio:
        return ''
    if not isinstance(v, str):
        erros.append(f'"{chave}" precisa ser um texto.')
        return ''
    if obrigatorio and not v.strip():
        erros.append(f'"{chave}" está vazio.')
    if len(v) > maximo:
        erros.append(f'"{chave}" passou de {maximo} caracteres.')
    return v


def validar_objeto(o, pasta, erros, rotulo='objeto'):
    """Objeto do programa.json -> forma normalizada (ou None, com o motivo em erros)."""
    if not isinstance(o, dict):
        erros.append(f'Um {rotulo} não é um objeto JSON.')
        return None
    tipo, nome = o.get('tipo'), o.get('nome')
    if tipo not in TIPOS:
        erros.append(f'Tipo inválido em {nome or rotulo}: {tipo!r} (use {", ".join(TIPOS)}).')
        return None
    if not isinstance(nome, str) or not (RE_NOME_JOB if tipo == 'job' else RE_NOME_OBJETO).match(nome):
        erros.append(f'Nome inválido: {nome!r}' + ('' if tipo == 'job' else ' (use esquema.nome, ex.: dbo.SP_X).'))
        return None
    obs = o.get('observacao') or ''
    if not isinstance(obs, str):
        erros.append(f'"observacao" de {nome} precisa ser um texto.')
        obs = ''
    item = {'tipo': tipo, 'nome': nome, 'script': None, 'observacao': obs, 'script_status': 'sem_script',
            'script_local': None}
    s = o.get('script')
    if s is None:
        if tipo == 'job':
            erros.append(f'O job {nome} precisa de "script" (o painel só conhece o job pelo script).')
        return item
    if not isinstance(s, dict) or not isinstance(s.get('caminho'), str) or not s['caminho'].strip():
        erros.append(f'"script" de {nome} precisa de "caminho".')
        return item
    # Só .sql e nada em pasta/arquivo oculto: o caminho aponta para dentro dos clones dos sistemas
    # (C:\Servicos\apps\*), onde também ficam .env e credenciais, que a aba nunca pode ler.
    partes = s['caminho'].replace('\\', '/').split('/')
    if ext(partes[-1]) != 'sql' or any(p.startswith('.') for p in partes):
        erros.append(f'"script.caminho" de {nome} precisa ser um arquivo .sql.')
        return item
    repo = s.get('repo')
    if repo is not None and (not isinstance(repo, str) or not RE_REPO.match(repo)):
        erros.append(f'"script.repo" de {nome} precisa ser "org/repositorio".')
        return item
    item['script'] = {'caminho': s['caminho'], **({'repo': repo} if repo else {})}
    if repo:
        clone = localizar_repo(repo)
        alvo = caminho_seguro(clone, s['caminho']) if clone else None
        item['script_status'] = 'ok' if alvo and alvo.is_file() else ('nao_encontrado' if clone else 'outro_repo')
        item['script_local'] = str(alvo) if alvo and alvo.is_file() else None
    else:
        alvo = caminho_seguro(pasta, s['caminho'])
        if not alvo:
            erros.append(f'"script.caminho" de {nome} precisa ser relativo à pasta do programa.')
            return item
        item['script_status'] = 'ok' if alvo.is_file() else 'nao_encontrado'
        item['script_local'] = str(alvo) if alvo.is_file() else None
    return item


def validar_anexo(a, pasta, erros):
    if not isinstance(a, dict) or not isinstance(a.get('arquivo'), str):
        erros.append('Um anexo não tem "arquivo".')
        return None
    alvo = caminho_seguro(pasta, a['arquivo'])
    if not alvo:
        erros.append(f'Anexo fora da pasta do programa: {a["arquivo"]}')
        return None
    existe = alvo.is_file()
    titulo = a.get('titulo') if isinstance(a.get('titulo'), str) and a.get('titulo').strip() else Path(a['arquivo']).name
    return {'arquivo': a['arquivo'], 'titulo': titulo,
            'descricao': a.get('descricao') if isinstance(a.get('descricao'), str) else '',
            'existe': existe, 'tamanho': alvo.stat().st_size if existe else None,
            'ext': ext(alvo.name), 'visual': VISUAL_ANEXO.get(ext(alvo.name), 'baixar'),
            'em_docs': alvo.parent == (pasta / 'docs').resolve()}


def validar_programa(dados, pasta):
    """(programa normalizado, erros). Sempre devolve algo mostrável."""
    pasta = Path(pasta)
    pid = pasta.name
    erros = []
    if not isinstance(dados, dict):
        dados = {}
        erros.append('programa.json não é um objeto JSON.')
    if not RE_ID.match(pid) or len(pid) > TAM_ID:
        erros.append(f'A pasta "{pid}" não está em kebab-case (ex.: aviso-chegada-v2).')
    if dados and dados.get('id') != pid:
        erros.append(f'"id" ({dados.get("id")!r}) é diferente do nome da pasta ({pid}).')
    p = {'id': pid,
         'nome': _texto(dados, 'nome', erros, obrigatorio=True, maximo=200) or pid,
         'descricao': _texto(dados, 'descricao', erros),
         'observacoes': _texto(dados, 'observacoes', erros, maximo=8000),
         'banco': _texto(dados, 'banco', erros, obrigatorio=True, maximo=128)}
    sit = dados.get('situacao')
    if sit not in SITUACOES:
        erros.append(f'"situacao" inválida: {sit!r} (use producao, teste ou desativado).')
    p['situacao'] = sit if sit in SITUACOES else None
    rel = dados.get('sistema_relacionado')
    if rel is not None and not isinstance(rel, str):
        erros.append('"sistema_relacionado" precisa ser texto ou null.')
        rel = None
    p['sistema_relacionado'] = rel or None
    at = dados.get('atualizado_em')
    try:
        datetime.fromisoformat(at)
    except (TypeError, ValueError):
        if dados:
            erros.append(f'"atualizado_em" não é uma data ISO: {at!r}.')
        at = None
    p['atualizado_em'] = at
    objetos, vistos = [], set()
    lista = dados.get('objetos', [])
    if not isinstance(lista, list):
        erros.append('"objetos" precisa ser uma lista.')
        lista = []
    for o in lista:
        item = validar_objeto(o, pasta, erros)
        if not item:
            continue
        chave = (item['tipo'] == 'job', item['nome'].lower())
        if chave in vistos:
            erros.append(f'{item["nome"]} aparece duas vezes em "objetos".')
            continue
        vistos.add(chave)
        objetos.append(item)
    p['objetos'] = objetos
    anexos = []
    lista = dados.get('anexos', [])
    if not isinstance(lista, list):
        erros.append('"anexos" precisa ser uma lista.')
        lista = []
    for a in lista:
        item = validar_anexo(a, pasta, erros)
        if item:
            anexos.append(item)
    p['anexos'] = anexos
    p['erros'] = erros
    return p


def _arquivos_sql(pasta):
    sql = pasta / 'sql'
    if not sql.is_dir():
        return []
    return sorted(f'sql/{f.name}' for f in sql.iterdir() if f.is_file() and f.suffix.lower() == '.sql')


def _removivel(pasta):
    """Pelo painel, só se remove programa que tem apenas programa.json e anexos em docs/ (o resto,
    como scripts, se remove pelo repositório)."""
    for item in pasta.iterdir():
        if item.name == 'programa.json':
            continue
        if item.name == 'docs' and item.is_dir() and all(f.is_file() for f in item.iterdir()):
            continue
        return False
    return True


def ler_programa(pasta):
    pasta = Path(pasta)
    try:
        dados = ler_json(pasta / 'programa.json')
    except FileNotFoundError:
        dados, erro = {}, 'Pasta sem programa.json.'
    except (OSError, ValueError) as e:
        dados, erro = {}, f'programa.json ilegível: {e}'
    else:
        erro = None
    p = validar_programa(dados, pasta)
    if erro:
        p['erros'] = [erro]
    p['arquivos_sql'] = _arquivos_sql(pasta)
    p['removivel'] = _removivel(pasta)
    return p


def ler_programas():
    base = programas_dir()
    if not base.is_dir():
        raise ErroCadastro(f'Repositório sql-empresa não encontrado em {repo_dir()} (chave SQL_REPO_DIR do .env do painel).', 503)
    return [ler_programa(p) for p in sorted(base.iterdir(), key=lambda x: x.name) if p.is_dir() and not p.name.startswith('.')]


def objeto_do_programa(programa, nome, tipo=None):
    alvo = (nome or '').lower()
    return next((o for o in programa['objetos'] if o['nome'].lower() == alvo and (tipo is None or o['tipo'] == tipo)), None)


def texto_script(objeto):
    """Texto do script de um objeto do catálogo (pasta do programa ou repositório do sistema)."""
    if objeto['script_status'] != 'ok' or not objeto['script_local']:
        motivo = {'sem_script': 'Este objeto não tem script cadastrado.',
                  'outro_repo': f"O repositório {objeto['script'] and objeto['script'].get('repo')} não está neste servidor.",
                  'nao_encontrado': 'O arquivo do script não foi encontrado.'}.get(objeto['script_status'], 'Script indisponível.')
        raise ErroCadastro(motivo, 404)
    if ext(objeto['script_local']) != 'sql':
        raise ErroCadastro('O script precisa ser um arquivo .sql.', 400)
    return sql_scripts.ler_texto(objeto['script_local'], MAX_TEXTO)


# ---------- jobs: só pelo repositório ----------

def job_do_repositorio(objeto):
    """Job lido do script do repositório. É a ÚNICA fonte hoje: o login não acessa o msdb.
    Se um dia houver acesso, acrescentar uma job_do_banco() e escolher a fonte em job_info()."""
    info = {'fonte': 'repositorio', 'nome': objeto['nome'], 'habilitado': None, 'descricao': '', 'passos': [],
            'agendas': [], 'faltando': [], 'completo': False, 'erro': None}
    try:
        texto = texto_script(objeto)
    except ErroCadastro as e:
        info.update(erro=str(e), faltando=['script de criação'])
        return info
    lido = sql_scripts.ler_job(texto, objeto['nome'])
    info.update({k: lido[k] for k in ('habilitado', 'descricao', 'passos', 'agendas', 'faltando', 'completo')})
    if lido['nome'] and lido['nome'].lower() != objeto['nome'].lower():
        info['erro'] = f"O script cria o job \"{lido['nome']}\", não \"{objeto['nome']}\"."
    elif lido['varios_jobs'] and not lido['nome']:
        info['erro'] = 'O script tem mais de um job.'
    return info


def job_info(objeto):
    return job_do_repositorio(objeto)


# ---------- banco: situação ao vivo, com cache ----------

_SEM_LEITURA = object()
_vivo = {'objetos': {}, 'detalhes': {}, 'lista': None}
_banco = {'ok': None, 'erro': None, 'lido_em': None, 'falhou_em': 0.0}
_banco_lock = threading.Lock()


def _agora_iso():
    return datetime.now().isoformat(timespec='seconds')


def nome_para_object_id(nome):
    """'dbo.X' -> '[dbo].[X]' (valor do parâmetro de OBJECT_ID; aceita nomes com espaço)."""
    esquema, _, obj = nome.partition('.')
    return '[' + esquema.replace(']', ']]') + '].[' + obj.replace(']', ']]') + ']'


def validar_nome_livre(nome):
    nome = (nome or '').strip()
    if not RE_NOME_LIVRE.match(nome):
        raise ErroCadastro('Nome de objeto inválido (use esquema.nome).')
    return nome


def estado_banco():
    return {'ok': _banco['ok'], 'erro': _banco['erro'], 'lido_em': _banco['lido_em'],
            'banco': sql_banco.banco_configurado(), 'configurado': sql_banco.configurado()}


def _pode_tentar(forcar):
    return forcar or time.time() - _banco['falhou_em'] > ESPERA_APOS_FALHA


def _registrar(ok, erro=None):
    _banco.update(ok=ok, erro=erro)
    if ok:
        _banco['lido_em'] = _agora_iso()
    else:
        _banco['falhou_em'] = time.time()


def situacao_ao_vivo(nomes, forcar=False):
    """{nome minúsculo: info do banco | None (não existe) | ausente (sem leitura)}."""
    agora = time.time()
    with _banco_lock:
        cache = _vivo['objetos']
        faltam = [n for n in dict.fromkeys(nomes) if forcar or n.lower() not in cache or agora - cache[n.lower()][0] > TTL_OBJETO]
        if faltam and _pode_tentar(forcar):
            try:
                with sql_banco.Conexao() as c:
                    for n in faltam:
                        cache[n.lower()] = (time.time(), c.objeto(nome_para_object_id(n)))
                _registrar(True)
            except ErroBanco as e:
                _registrar(False, str(e))
        return {n.lower(): cache[n.lower()][1] for n in nomes if n.lower() in cache}


def objeto_vivo(nome, forcar=False, detalhes=False):
    """Um objeto qualquer do banco (catálogo ou descoberta). ErroBanco se não houver leitura."""
    nome = validar_nome_livre(nome)
    vivo = situacao_ao_vivo([nome], forcar)
    if nome.lower() not in vivo:
        raise ErroBanco(_banco['erro'] or 'Sem leitura do banco agora.')
    info = vivo[nome.lower()]
    if info is None or not detalhes:
        return info, None
    with _banco_lock:
        cache = _vivo['detalhes']
        item = cache.get(nome.lower())
        if forcar or not item or time.time() - item[0] > TTL_OBJETO or item[2] != info['alterado']:
            with sql_banco.Conexao() as c:
                cache[nome.lower()] = item = (time.time(), c.detalhes(info['object_id'], info['tipo']), info['alterado'])
    return info, item[1]


def lista_banco(forcar=False):
    with _banco_lock:
        item = _vivo['lista']
        if forcar or not item or time.time() - item[0] > TTL_LISTA:
            if _pode_tentar(forcar):
                try:
                    with sql_banco.Conexao() as c:
                        _vivo['lista'] = item = (time.time(), c.listar())
                    _registrar(True)
                except ErroBanco as e:
                    _registrar(False, str(e))
                    if not item or forcar:
                        raise
            elif not item:
                raise ErroBanco(_banco['erro'] or 'Sem leitura do banco agora.')
        return item[1]


def publico(info):
    """Situação de um objeto para a tela (sem a definição, que vem por outra rota)."""
    if info is None:
        return {'estado': 'nao_existe'}
    return {'estado': 'existe', **{k: v for k, v in info.items() if k not in ('definicao', 'object_id')}}


# ---------- catálogo completo para a aba ----------

ROTULO_TIPO = {'procedure': 'SP', 'funcao': 'função', 'view': 'view', 'trigger': 'trigger', 'tabela': 'tabela', 'job': 'job'}


def catalogo(forcar=False):
    programas = ler_programas()
    cfg = ler_config()
    indice = {o['nome'].lower(): p['id'] for p in programas for o in p['objetos'] if o['tipo'] != 'job'}
    nomes = [o['nome'] for p in programas for o in p['objetos'] if o['tipo'] != 'job']
    for p in programas:
        for o in p['objetos']:
            if o['tipo'] == 'job':
                o['job'] = job_info(o)
                nomes += [n for passo in o['job']['passos'] for n in passo['chama']]
    vivos = situacao_ao_vivo(nomes, forcar)
    banco = estado_banco()
    for p in programas:
        datas = []
        for o in p['objetos']:
            if o['tipo'] == 'job':
                for passo in o['job']['passos']:
                    passo['chama'] = [{'nome': n, 'programa': indice.get(n.lower()),
                                       'existe': None if n.lower() not in vivos else vivos[n.lower()] is not None}
                                      for n in passo['chama']]
                continue
            if p['banco'] and p['banco'].lower() != banco['banco'].lower():
                o['ao_vivo'] = {'estado': 'outro_banco'}
            elif o['nome'].lower() in vivos:
                o['ao_vivo'] = publico(vivos[o['nome'].lower()])
                if o['ao_vivo'].get('alterado'):
                    datas.append(o['ao_vivo']['alterado'])
            else:
                o['ao_vivo'] = {'estado': 'sem_leitura'}
        p['ultima_alteracao'] = max(datas) if datas else None
    import sql_historico  # aqui dentro: sql_historico importa este módulo
    hist_erro = sql_historico.enriquecer(programas, {k: v for k, v in vivos.items() if v})
    itens = atencao(programas, banco, cfg, hist_erro)
    return {'programas': programas, 'atencao': itens, 'banco': banco, 'config_erro': cfg['erro'],
            'repo': str(repo_dir()), 'agora': _agora_iso(), 'historico': sql_historico.estado()}


def atencao(programas, banco, cfg, hist_erro=None):
    import sql_historico
    itens = []

    def add(nivel, titulo, texto='', programa=None, acao=None, objeto=None):
        itens.append({'nivel': nivel, 'titulo': titulo, 'texto': texto, 'programa': programa, 'acao': acao, 'objeto': objeto})

    if banco['erro']:
        add('erro', 'Não consegui ler o banco', banco['erro'], acao='atualizar')
    if cfg['erro']:
        add('alerta', 'config.json do sql-empresa inválido', cfg['erro'])
    if hist_erro:
        add('alerta', 'Histórico de versões SQL indisponível', hist_erro)
    for p in programas:
        desativado = p['situacao'] == 'desativado'
        if p['erros']:
            mais = f' (e mais {len(p["erros"]) - 1})' if len(p['erros']) > 1 else ''
            add('erro', f'Cadastro inválido: {p["nome"]}', p['erros'][0] + mais, p['id'], 'abrir')
        for o in p['objetos']:
            if o['tipo'] == 'job':
                j = o['job']
                if not j['completo']:
                    add('alerta', f'Job sem script completo no repositório: {o["nome"]}',
                        f"Falta: {', '.join(j['faltando'])}. Gere no SSMS (Script Job as > CREATE To).", p['id'], 'abrir', o['nome'])
                elif j['habilitado'] is False and not desativado:
                    add('alerta', f'Job desabilitado no script: {o["nome"]}', 'O script cria o job com @enabled = 0.',
                        p['id'], 'abrir', o['nome'])
                if j['erro'] and j['completo']:
                    add('alerta', f'Script do job {o["nome"]} não confere', j['erro'], p['id'], 'abrir', o['nome'])
                continue
            v = o.get('ao_vivo', {})
            rot = ROTULO_TIPO[o['tipo']]
            if v.get('estado') == 'nao_existe':
                comp = o.get('comparacao') or {}
                if comp.get('sumiu'):
                    add('alerta' if desativado else 'erro', f'{o["nome"]} sumiu do banco',
                        f'{rot.capitalize()} de {p["nome"]}: existia em {banco["banco"]} até a versão de '
                        f'{sql_historico._fmt(comp["ultima_versao"])} (última capturada pelo painel).', p['id'], 'abrir', o['nome'])
                elif comp.get('estado') == 'so_repositorio':
                    add('alerta' if desativado else 'erro', f'{o["nome"]} não existe no banco',
                        f'Só no repositório: o script existe, mas o objeto ainda não foi criado em {banco["banco"]}. '
                        'Falta pedir a criação ao datacenter?', p['id'], 'abrir', o['nome'])
                else:
                    add('alerta' if desativado else 'erro', f'{o["nome"]} não existe no banco',
                        f'{rot.capitalize()} catalogada em {p["nome"]}, mas não encontrada em {banco["banco"]}.', p['id'], 'abrir', o['nome'])
            elif v.get('estado') == 'existe':
                if v.get('tipo') and v['tipo'] != o['tipo']:
                    add('alerta', f'{o["nome"]} é {ROTULO_TIPO.get(v["tipo"], v["tipo"])} no banco',
                        f'No catálogo está como {rot}.', p['id'], 'abrir', o['nome'])
                if v.get('desabilitada') and not desativado:
                    add('alerta', f'Trigger desabilitada: {o["nome"]}', f'Na tabela {v.get("tabela")}: não dispara.',
                        p['id'], 'abrir', o['nome'])
            if o['script_status'] == 'nao_encontrado':
                add('alerta', f'Script não encontrado: {o["nome"]}', f'{o["script"]["caminho"]} não existe no repositório.',
                    p['id'], 'abrir', o['nome'])
            elif o['script_status'] == 'sem_script':
                add('alerta', f'{o["nome"]} sem script no repositório',
                    'O repositório precisa refletir o banco: exporte a definição (baseline).', p['id'], 'abrir', o['nome'])
    sql_historico.alertas(programas, add)
    itens.sort(key=lambda i: 0 if i['nivel'] == 'erro' else 1)
    return itens


# ---------- descoberta ----------

def like_para_regex(padrao):
    """Padrão do LIKE do SQL Server (%, _, [abc], [^a-z]) -> regex sem diferenciar maiúsculas."""
    partes, i = [], 0
    while i < len(padrao):
        c = padrao[i]
        if c == '%':
            partes.append('.*')
        elif c == '_':
            partes.append('.')
        elif c == '[':
            j = padrao.find(']', i + 1)
            if j < 0:
                partes.append(re.escape(c))
            else:
                corpo = padrao[i + 1:j]
                neg = corpo.startswith('^')
                corpo = corpo[1:] if neg else corpo
                partes.append('[' + ('^' if neg else '') + re.sub(r'([\\\]])', r'\\\1', corpo) + ']')
                i = j
        else:
            partes.append(re.escape(c))
        i += 1
    return re.compile('^' + ''.join(partes) + '$', re.I | re.S)


def _casa(regexes, obj):
    return next((padrao for padrao, r in regexes if r.match(obj['nome_curto']) or r.match(obj['nome'])), None)


_varredura = {'ts': 0, 'citados': {}, 'arquivos': {}, 'pastas': []}
_varredura_lock = threading.Lock()


def _arquivos_sql_em(base, limite=20000, profundidade=8):
    base = Path(base)
    raiz_partes = len(base.parts)
    for atual, pastas, arquivos in os.walk(base):
        pastas[:] = [d for d in pastas if d.lower() not in PASTAS_IGNORADAS and not d.startswith('.')]
        if len(Path(atual).parts) - raiz_partes >= profundidade:
            pastas[:] = []
        for nome in arquivos:
            if nome.lower().endswith('.sql'):
                limite -= 1
                if limite < 0:
                    return
                yield Path(atual) / nome


def _criados(arq, cache):
    try:
        st = arq.stat()
    except OSError:
        return []
    chave = str(arq)
    marca = (st.st_mtime, st.st_size)
    if chave in cache and cache[chave][0] == marca:
        return cache[chave][1]
    achados = []
    if st.st_size <= 5 * 1024 * 1024:
        try:
            achados = sql_scripts.objetos_criados(sql_scripts.ler_texto(arq))
        except OSError:
            achados = []
    cache[chave] = (marca, achados)
    return achados


def scripts_citados(forcar=False):
    """{nome minúsculo: [origens]} dos objetos com CREATE/ALTER nos .sql do sql-empresa e dos
    repositórios dos sistemas. Só citar o nome não conta (traria centenas de tabelas do ERP)."""
    with _varredura_lock:
        if not forcar and time.time() - _varredura['ts'] < TTL_VARREDURA:
            return _varredura['citados']
        citados, vistos, cache = {}, set(), _varredura['arquivos']
        pastas = [('sql-empresa', repo_dir())] + _pastas_de_sistemas()
        progs = programas_dir()
        for rotulo, pasta in pastas:
            for arq in _arquivos_sql_em(pasta):
                vistos.add(str(arq))
                for a in _criados(arq, cache):
                    origem = {'repo': rotulo, 'caminho': arq.relative_to(pasta).as_posix(), 'tipo': a['tipo']}
                    if rotulo == 'sql-empresa' and arq.is_relative_to(progs):
                        rel = arq.relative_to(progs)
                        origem.update(programa=rel.parts[0], caminho_programa=Path(*rel.parts[1:]).as_posix())
                    lista = citados.setdefault(a['nome'].lower(), [])
                    if origem not in lista:
                        lista.append(origem)
        for chave in [k for k in cache if k not in vistos]:
            del cache[chave]
        _varredura.update(ts=time.time(), citados=citados, pastas=[str(p) for _, p in pastas])
        return citados


def descobrir(forcar=False):
    lista = lista_banco(forcar)
    programas = ler_programas()
    cfg = ler_config()
    catalogados = {o['nome'].lower() for p in programas for o in p['objetos'] if o['tipo'] != 'job'}
    ignorar = [(p, like_para_regex(p)) for p in cfg['ignorar']]
    padroes = [(p, like_para_regex(p)) for p in cfg['padroes_descoberta']]
    citados = scripts_citados(forcar)
    fortes, por_padrao = [], []
    for o in lista:
        chave = o['nome'].lower()
        if chave in catalogados or not o['tipo'] or _casa(ignorar, o):
            continue
        if chave in citados:
            fortes.append({**o, 'origens': citados[chave]})
            continue
        padrao = _casa(padroes, o)
        if padrao:
            por_padrao.append({**o, 'padrao': padrao})
    for lst in (fortes, por_padrao):
        lst.sort(key=lambda x: x['alterado'] or '', reverse=True)
    return {'fortes': fortes, 'por_padrao': por_padrao, 'padroes': cfg['padroes_descoberta'],
            'pastas': _varredura['pastas'], 'lido_em': _banco['lido_em'], 'config_erro': cfg['erro']}


def buscar(texto='', tipo='', desde='', limite=200):
    """Busca livre na lista de objetos do banco: nome (com % e _ do LIKE, se quiser), tipo e
    'alterado desde' (AAAA-MM-DD)."""
    lista = lista_banco()
    texto = (texto or '').strip()
    if tipo and tipo not in TIPOS_BANCO:
        raise ErroCadastro('Tipo inválido.')
    if desde and not re.match(r'^\d{4}-\d{2}-\d{2}$', desde):
        raise ErroCadastro('Data inválida (use AAAA-MM-DD).')
    regex = like_para_regex(texto if ('%' in texto or '_' in texto) else f'%{texto}%') if texto else None
    indice = {}
    for p in ler_programas():
        for o in p['objetos']:
            indice.setdefault(o['nome'].lower(), p['id'])
    achados = [o for o in lista if (not regex or regex.match(o['nome_curto']) or regex.match(o['nome']))
               and (not tipo or o['tipo'] == tipo) and (not desde or (o['alterado'] or '') >= desde)]
    achados.sort(key=lambda x: x['alterado'] or '', reverse=True)
    return {'total': len(achados), 'itens': [{**o, 'programa': indice.get(o['nome'].lower())} for o in achados[:limite]]}


# ---------- baseline: definição atual do banco como script do repositório ----------

ROTULO_BASELINE = {'procedure': ('Procedure', 'a'), 'funcao': ('Função', 'a'), 'view': ('View', 'a'),
                   'trigger': ('Trigger', 'a'), 'tabela': ('Tabela', 'a')}


def ddl_tabela(nome, det):
    """CREATE TABLE reconstruído de sys.columns/sys.indexes (como o baseline da etapa 01)."""
    esquema, _, tabela = nome.partition('.')
    alvo = f'[{esquema}].[{tabela}]'
    linhas = []
    for c in det['colunas']:
        if c['calculada']:
            linhas.append(f"    [{c['nome']}] AS {c['calculada']}")
            continue
        partes = [f"    [{c['nome']}] {c['tipo']}"]
        if c['identity']:
            partes.append(f"IDENTITY({c['identity'][0]},{c['identity'][1]})")
        partes.append('NULL' if c['nulo'] else 'NOT NULL')
        if c['padrao']:
            partes.append(f"DEFAULT {c['padrao']}")
        linhas.append(' '.join(partes))
    depois = []
    for i in det['indices']:
        cols = ', '.join(f'[{x}]' if not x.endswith(' DESC') else f'[{x[:-5]}] DESC' for x in i['colunas'])
        tipo = 'CLUSTERED' if i['tipo'].startswith('CLUSTERED') else 'NONCLUSTERED'
        if i['pk'] or i['restricao_unica']:
            nome_c = '' if i['nome_do_sistema'] else f"CONSTRAINT [{i['nome']}] "
            linhas.append(f"    {nome_c}{'PRIMARY KEY' if i['pk'] else 'UNIQUE'} {tipo} ({cols})")
        else:
            inc = f" INCLUDE ({', '.join(f'[{x}]' for x in i['incluidas'])})" if i['incluidas'] else ''
            depois.append(f"CREATE {'UNIQUE ' if i['unico'] else ''}{tipo} INDEX [{i['nome']}] ON {alvo} ({cols}){inc};\nGO\n")
    texto = f'CREATE TABLE {alvo} (\n' + ',\n'.join(linhas) + '\n);\nGO\n'
    return texto + ''.join('\n' + d for d in depois)


def texto_baseline(info, det, banco, quando=None):
    quando = quando or datetime.now()
    rotulo, _ = ROTULO_BASELINE[info['tipo']]
    em = f" (em {info['tabela'].split('.')[-1]})" if info['tipo'] == 'trigger' and info.get('tabela') else ''
    criado = (info['criado'] or '').replace('T', ' ')
    alterado = (info['alterado'] or '').replace('T', ' ')
    cab = [f"-- Exportado do banco em {quando:%d/%m/%Y} (baseline)",
           f"-- {rotulo}{em} {info['nome']} — banco {banco}. Exportado pela aba SQL do painel.",
           f"-- Criada em {criado}; última alteração {alterado}."]
    if info['tipo'] == 'tabela':
        cab += ['-- Reconstruído de sys.columns/sys.indexes (colunas, tipos, identity, defaults, PK e índices);',
                '-- nomes de constraint gerados pelo sistema foram omitidos. Conferir no SSMS (Script Table as > CREATE To).']
        corpo = '\n' + ddl_tabela(info['nome'], det)
    else:
        cab.append('-- Definição copiada de OBJECT_DEFINITION, sem mudanças.')
        corpo = (info['definicao'] or '').rstrip() + '\nGO\n'
    cab.append('-- NÃO executar sem chamado: mudança no banco vai para o datacenter pelo fluxo da aba SQL.')
    return '\n'.join(cab) + '\nGO\n' + corpo


def baseline(nome):
    """(info, texto) da definição atual no banco, lida agora (sem cache)."""
    nome = validar_nome_livre(nome)
    info, det = objeto_vivo(nome, forcar=True, detalhes=True)
    if info is None:
        raise ErroCadastro(f'{nome} não existe no banco.')
    if info['tipo'] not in ROTULO_BASELINE:
        raise ErroCadastro(f'Tipo sem exportação: {info["tipo_sql"]}.')
    if info['tipo'] != 'tabela' and not info['definicao']:
        raise ErroCadastro('O banco não devolveu a definição (objeto criptografado ou sem VIEW DEFINITION).')
    return info, texto_baseline(info, det, sql_banco.banco_configurado())
