"""Gravação no repositório sql-empresa pela aba SQL: programa.json, anexos e config.json (ignorar).

Nada aqui toca o banco. Cada gravação, sob um lock único (dois commits nunca se cruzam):
  1. tenta trazer o que há de novo no GitHub (pull --rebase), sem bloquear se estiver sem rede;
  2. grava o arquivo (validado antes) e faz commit "painel: <ação> em <programa>" com o autor do painel;
  3. pull --rebase e push.
Se o push falhar (token só leitura, rede, conflito), o commit fica no clone e a aba mostra
"Alterações não enviadas ao GitHub" com "Tentar de novo": nada se perde.

Token: SQL_REPO_TOKEN (fine-grained, só empresa/sql-empresa, Contents: Read and write), separado do
GITHUB_TOKEN (só leitura). Vai ao git só pelo ambiente do processo (git_ops.ambiente), nunca na linha
de comando nem no log. Gravar/renovar: scripts\\configurar-token-sql.ps1.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from werkzeug.utils import secure_filename

import catalogo_sql as cat
import git_ops
import sql_comparar as cmp
import sql_scripts
from catalogo_sql import ErroCadastro

log = logging.getLogger('painel.sql')

MAX_ANEXO = 25 * 1024 * 1024
EXT_UPLOAD = ('png', 'jpg', 'jpeg', 'webp', 'gif', 'pdf', 'txt', 'md', 'sql', 'html', 'drawio')
FUSO = timezone(timedelta(hours=-3))
AUTOR_PADRAO = ('Painel do servidor', 'painel@transportadora.exemplo')
SINCRONIZAR_A_CADA = 600   # busca automática no GitHub (s), disparada pela própria aba
ESPERA_REDE = 120          # depois de uma falha de rede, a gravação não espera o pull de novo

_lock = threading.Lock()
_git = {'erro': None, 'erro_em': None, 'sincronizado_em': None, 'tentou_em': 0.0, 'falhou_rede_em': 0.0,
        'cache': None, 'cache_ts': 0.0}

ASSINATURAS = {'png': (b'\x89PNG\r\n\x1a\n',), 'jpg': (b'\xff\xd8\xff',), 'jpeg': (b'\xff\xd8\xff',),
               'gif': (b'GIF87a', b'GIF89a'), 'pdf': (b'%PDF-',)}


# ---------- git ----------

def _repo():
    return cat.repo_dir()


def _g(*args, token=None, timeout=60):
    return git_ops.git(_repo(), *args, token=token, timeout=timeout)


def _token_escrita():
    return os.environ.get('SQL_REPO_TOKEN') or None


def _token_leitura():
    return _token_escrita() or os.environ.get('GITHUB_TOKEN') or None


def _autor():
    return (os.environ.get('SQL_REPO_AUTOR_NOME') or AUTOR_PADRAO[0],
            os.environ.get('SQL_REPO_AUTOR_EMAIL') or AUTOR_PADRAO[1])


def eh_clone():
    return (_repo() / '.git').exists()


def _no_github():
    return cat.remoto_de(_repo()) is not None


def _branch():
    return _g('rev-parse', '--abbrev-ref', 'HEAD')


def _amigavel(erro):
    texto = str(erro)
    baixo = texto.lower()
    if 'could not read username' in baixo or 'authentication failed' in baixo or ' 401' in baixo:
        return 'O GitHub não aceitou o token (SQL_REPO_TOKEN ausente, errado ou vencido).'
    if '403' in baixo or 'permission' in baixo or 'denied' in baixo:
        return 'O GitHub recusou o envio: o token não tem escrita (SQL_REPO_TOKEN com Contents: Read and write).'
    if 'could not resolve host' in baixo or 'unable to access' in baixo or 'timed out' in baixo:
        return 'Sem acesso ao GitHub agora (rede).'
    if 'conflict' in baixo or 'could not apply' in baixo:
        return 'Conflito com o que está no GitHub (o mesmo arquivo mudou lá). Resolva no servidor com git pull.'
    if 'rejected' in baixo or 'non-fast-forward' in baixo:
        return 'O GitHub tem commits novos; clique em "Tentar de novo".'
    if 'repository not found' in baixo or 'could not read from remote' in baixo or 'not appear to be a git repository' in baixo:
        return 'Não consegui acessar o repositório remoto (endereço, permissão do token ou rede).'
    linhas = [l.strip() for l in texto.strip().splitlines() if l.strip()]
    principal = next((l for l in linhas if l.lower().startswith(('fatal:', 'error:'))), linhas[0] if linhas else 'erro no git')
    return principal[:300]


def _erro_rede(erro):
    return 'rede' in _amigavel(erro)


def _abortar_rebase():
    git_dir = _repo() / '.git'
    if (git_dir / 'rebase-merge').exists() or (git_dir / 'rebase-apply').exists():
        try:
            _g('rebase', '--abort')
        except (git_ops.GitErro, subprocess.TimeoutExpired):
            log.warning('Não consegui abortar o rebase em %s', _repo())


def _puxar(timeout=30):
    """pull --rebase do branch atual. Sem token de leitura no GitHub, não tenta."""
    if _no_github() and not _token_leitura():
        raise git_ops.GitErro('could not read Username (sem token)')
    try:
        _g('pull', '--rebase', '--autostash', 'origin', _branch(), token=_token_leitura(), timeout=timeout)
    except (git_ops.GitErro, subprocess.TimeoutExpired) as e:
        _abortar_rebase()
        if isinstance(e, subprocess.TimeoutExpired) or _erro_rede(e):
            _git['falhou_rede_em'] = time.time()
        raise git_ops.GitErro(str(e)) from None
    _git['sincronizado_em'] = datetime.now().isoformat(timespec='seconds')


def _registrar_erro(texto):
    _git.update(erro=texto, erro_em=datetime.now().isoformat(timespec='seconds') if texto else None, cache=None)
    if texto:
        log.warning('sql-empresa: %s', texto)


def _enviar():
    """pull --rebase + push. Devolve True se o GitHub ficou com tudo."""
    try:
        _puxar()
    except git_ops.GitErro as e:
        _registrar_erro(f'Não consegui atualizar do GitHub antes de enviar: {_amigavel(e)}')
        return False
    if _no_github() and not _token_escrita():
        _registrar_erro('SQL_REPO_TOKEN não configurado no .env do painel (o GITHUB_TOKEN é só leitura).')
        return False
    try:
        _g('push', 'origin', f'HEAD:{_branch()}', token=_token_escrita(), timeout=90)
    except (git_ops.GitErro, subprocess.TimeoutExpired) as e:
        _registrar_erro(_amigavel(e))
        return False
    _registrar_erro(None)
    return True


def pendentes():
    """Commits do clone ainda não enviados ao GitHub (None se não der para saber)."""
    try:
        return int(_g('rev-list', '--count', f'origin/{_branch()}..HEAD', timeout=15))
    except (git_ops.GitErro, subprocess.TimeoutExpired, ValueError):
        return None


def estado_git():
    if _git['cache'] and time.time() - _git['cache_ts'] < 10:
        return _git['cache']
    # Com uma gravação em andamento (commit feito, push a caminho), "pendentes" ainda não vale: não guardar.
    gravando = _lock.locked()
    estado = {'clone': eh_clone(), 'gravando': gravando, 'branch': None, 'curto': None, 'pendentes': None, 'erro': _git['erro'],
              'erro_em': _git['erro_em'], 'sincronizado_em': _git['sincronizado_em'],
              'token_escrita': bool(_token_escrita()), 'token_expira': os.environ.get('SQL_REPO_TOKEN_EXPIRA'),
              'token_dias': None}
    try:
        estado['token_dias'] = (date.fromisoformat(estado['token_expira']) - date.today()).days
    except (TypeError, ValueError):
        pass
    if estado['clone']:
        try:
            estado['branch'] = _branch()
            estado['curto'] = _g('rev-parse', '--short', 'HEAD')
        except (git_ops.GitErro, subprocess.TimeoutExpired):
            pass
        estado['pendentes'] = pendentes()
    if not gravando:
        _git.update(cache=estado, cache_ts=time.time())
    return estado


def sincronizar(bloquear=False):
    """Traz do GitHub o que mudou (ex.: um .sql editado no VS Code). Com commits pendentes, tenta
    enviá-los também. Sem bloquear: roda em segundo plano, no máximo a cada SINCRONIZAR_A_CADA."""
    if not eh_clone():
        return
    if not bloquear:
        if time.time() - _git['tentou_em'] < SINCRONIZAR_A_CADA:
            return
        _git['tentou_em'] = time.time()
        threading.Thread(target=_sincronizar, name='sql-sincronizar', daemon=True).start()
        return
    _git['tentou_em'] = time.time()
    _sincronizar(espera=60)


def _sincronizar(espera=1):
    if not _lock.acquire(timeout=espera):
        return
    try:
        try:
            _puxar()
        except git_ops.GitErro as e:
            _registrar_erro(f'Não consegui buscar o sql-empresa no GitHub: {_amigavel(e)}')
            return
        if pendentes():
            _enviar()
        elif _git['erro']:
            _registrar_erro(None)
    finally:
        _git['cache'] = None
        _lock.release()


def enviar_pendentes():
    """Botão "Tentar de novo"."""
    if not eh_clone():
        raise ErroCadastro('SQL_REPO_DIR não é um clone git.', 503)
    with _lock:
        ok = _enviar()
        _git['cache'] = None
    return {'enviado': ok, 'erro': None if ok else _git['erro']}


def _commit(caminhos, mensagem):
    _g('add', '-A', '--', *caminhos)
    try:
        _g('diff', '--cached', '--quiet', '--', *caminhos)
        return False  # nada mudou
    except git_ops.GitErro:
        pass  # saída 1: há diferença
    nome, email = _autor()
    _g('-c', f'user.name={nome}', '-c', f'user.email={email}', 'commit', '-q', '-m', mensagem, '--', *caminhos)
    return True


def _gravar(mensagem, acao):
    """acao() grava os arquivos (já validados) e devolve os caminhos relativos ao repositório."""
    if not eh_clone():
        raise ErroCadastro(f'{_repo()} não é um clone git do sql-empresa.', 503)
    with _lock:
        if time.time() - _git['falhou_rede_em'] > ESPERA_REDE:
            try:
                _puxar(timeout=20)
            except git_ops.GitErro as e:
                log.info('sql-empresa: gravando sem atualizar do GitHub (%s)', _amigavel(e))
        caminhos = acao()
        try:
            novo = _commit(caminhos, mensagem)
        except (git_ops.GitErro, subprocess.TimeoutExpired) as e:
            _registrar_erro(f'Arquivo gravado, mas o commit falhou: {_amigavel(e)}')
            raise ErroCadastro(f'Arquivo gravado, mas o commit falhou: {_amigavel(e)}', 500) from None
        enviado = _enviar() if novo else True
        _git['cache'] = None
        log.info('sql-empresa: %s (%s)', mensagem, 'enviado' if enviado else 'pendente')
        return {'commit': novo, 'enviado': enviado, 'erro_envio': None if enviado else _git['erro']}


# ---------- arquivos ----------

def agora():
    return datetime.now(FUSO).isoformat(timespec='seconds')


def json_programa(dados):
    """JSON com indentação 2, mantendo "script" numa linha como nos arquivos escritos à mão."""
    copia = json.loads(json.dumps(dados))
    marcas = {}
    for i, o in enumerate(copia.get('objetos') or []):
        if isinstance(o, dict) and isinstance(o.get('script'), dict) and o['script']:
            chave = f'@@script-{i}@@'
            marcas[chave] = '{ ' + json.dumps(o['script'], ensure_ascii=False)[1:-1] + ' }'
            o['script'] = chave
    texto = json.dumps(copia, ensure_ascii=False, indent=2)
    for chave, valor in marcas.items():
        texto = texto.replace(json.dumps(chave), valor)
    return texto + '\n'


def _escrever(caminho, conteudo):
    caminho = Path(caminho)
    tmp = caminho.with_name(caminho.name + '.tmp')
    if isinstance(conteudo, bytes):
        tmp.write_bytes(conteudo)
    else:
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            f.write(conteudo)
    os.replace(tmp, caminho)


def _rel(caminho):
    return Path(caminho).resolve().relative_to(_repo().resolve()).as_posix()


def _bruto(pasta):
    try:
        dados = cat.ler_json(pasta / 'programa.json')
    except (OSError, ValueError) as e:
        raise ErroCadastro(f'programa.json ilegível ({e}): corrija no repositório.', 409) from None
    if not isinstance(dados, dict):
        raise ErroCadastro('programa.json não é um objeto JSON: corrija no repositório.', 409)
    for chave in ('objetos', 'anexos'):
        if not isinstance(dados.get(chave, []), list):
            raise ErroCadastro(f'"{chave}" do programa.json não é uma lista: corrija no repositório.', 409)
        dados.setdefault(chave, [])
    return dados


def _salvar_programa(pasta, dados):
    dados['atualizado_em'] = agora()
    _escrever(pasta / 'programa.json', json_programa(dados))
    return _rel(pasta / 'programa.json')


# ---------- cadastro ----------

RE_SISTEMA = re.compile(r'^[A-Za-z0-9._-]{1,80}$')


def _limpo(campos, chave, maximo, obrigatorio=False):
    v = campos.get(chave)
    if v is None:
        v = ''
    if not isinstance(v, str):
        raise ErroCadastro(f'"{chave}" precisa ser texto.')
    v = v.strip().replace('\r\n', '\n')
    if obrigatorio and not v:
        raise ErroCadastro(f'Preencha "{chave}".')
    if len(v) > maximo:
        raise ErroCadastro(f'"{chave}" passou de {maximo} caracteres.')
    return v


def _campos_cadastro(campos):
    situacao = campos.get('situacao')
    if situacao not in cat.SITUACOES:
        raise ErroCadastro('Situação inválida.')
    rel = (campos.get('sistema_relacionado') or '').strip() or None
    if rel and not RE_SISTEMA.match(rel):
        raise ErroCadastro('Sistema relacionado inválido.')
    return {'nome': _limpo(campos, 'nome', 200, True), 'descricao': _limpo(campos, 'descricao', 4000),
            'situacao': situacao, 'sistema_relacionado': rel, 'observacoes': _limpo(campos, 'observacoes', 8000)}


def criar_programa(campos):
    pid = (campos.get('id') or '').strip() if isinstance(campos.get('id'), str) else ''
    if not cat.RE_ID.match(pid) or len(pid) > cat.TAM_ID:
        raise ErroCadastro('Identificador inválido: use letras minúsculas, números e hífens (ex.: aviso-chegada-v3).')
    pasta = cat.programas_dir() / pid
    if pasta.exists():
        raise ErroCadastro(f'Já existe o programa {pid}.', 409)
    c = _campos_cadastro(campos)
    dados = {'id': pid, 'nome': c['nome'], 'descricao': c['descricao'], 'situacao': c['situacao'],
             'banco': cat.ler_config()['banco'], 'sistema_relacionado': c['sistema_relacionado'],
             'objetos': [], 'anexos': [], 'observacoes': c['observacoes'], 'atualizado_em': agora()}

    def acao():
        pasta.mkdir(parents=True)
        return [_salvar_programa(pasta, dados)]
    return {'id': pid, **_gravar(f'painel: novo programa em {pid}', acao)}


def editar_programa(pid, campos):
    pasta = cat.pasta_programa(pid)
    c = _campos_cadastro(campos)

    def acao():
        dados = _bruto(pasta)
        dados.update(c)
        return [_salvar_programa(pasta, dados)]
    return _gravar(f'painel: edita cadastro em {pid}', acao)


def remover_programa(pid, confirmacao):
    pasta = cat.pasta_programa(pid)
    if (confirmacao or '').strip() != pid:
        raise ErroCadastro(f'Digite "{pid}" para confirmar.')
    if not cat._removivel(pasta):
        raise ErroCadastro('Este programa tem scripts ou outras pastas além de docs/: remova pelo repositório.', 409)

    def acao():
        rel = _rel(pasta)
        shutil.rmtree(pasta)
        return [rel]
    return _gravar(f'painel: remove programa em {pid}', acao)


def _ja_catalogado(tipo, nome):
    for p in cat.ler_programas():
        for o in p['objetos']:
            if (o['tipo'] == 'job') == (tipo == 'job') and o['nome'].lower() == nome.lower():
                return p['id']
    return None


def _proximo_numero(pasta):
    numeros = [int(m.group(1)) for f in (pasta / 'sql').glob('*.sql') if (m := re.match(r'^(\d+)_', f.name))]
    return max(numeros, default=0) + 1


def adicionar_objeto(pid, campos):
    pasta = cat.pasta_programa(pid)
    tipo, nome = campos.get('tipo'), (campos.get('nome') or '').strip()
    erros = []
    modo = campos.get('script_modo') or 'arquivo'
    if modo not in ('arquivo', 'repo', 'exportar', 'nenhum'):
        raise ErroCadastro('Opção de script inválida.')
    script = None
    if modo == 'arquivo':
        script = {'caminho': (campos.get('caminho') or '').strip()}
    elif modo == 'repo':
        script = {'repo': (campos.get('repo') or '').strip(), 'caminho': (campos.get('caminho') or '').strip()}
    obj = {'tipo': tipo, 'nome': nome, 'script': script, 'observacao': _limpo(campos, 'observacao', 1000)}
    item = cat.validar_objeto(obj, pasta, erros)
    if erros:
        raise ErroCadastro(erros[0])
    if tipo == 'job' and modo not in ('arquivo', 'repo'):
        raise ErroCadastro('Job precisa do script completo de criação no repositório (o painel não lê o msdb).')
    if modo == 'arquivo' and item['script_status'] != 'ok':
        raise ErroCadastro(f'Não achei {script["caminho"]} na pasta do programa.')
    outro = _ja_catalogado(tipo, nome)
    if outro:
        raise ErroCadastro(f'{nome} já está catalogado em {outro}.', 409)
    texto_baseline, arquivo_baseline = None, None
    if modo == 'exportar':
        if tipo == 'job':
            raise ErroCadastro('Job não tem exportação: gere o script no SSMS.')
        info, texto_baseline = cat.baseline(nome)
        if info['tipo'] != tipo:
            raise ErroCadastro(f'No banco, {nome} é {cat.ROTULO_TIPO.get(info["tipo"], info["tipo"])}, não {cat.ROTULO_TIPO[tipo]}.')
        arquivo_baseline = f"sql/{_proximo_numero(pasta):02d}_{nome.split('.', 1)[1]}.sql"
        if (pasta / arquivo_baseline).exists():
            raise ErroCadastro(f'{arquivo_baseline} já existe.', 409)
        obj['script'] = {'caminho': arquivo_baseline}

    def acao():
        caminhos = []
        if texto_baseline:
            (pasta / 'sql').mkdir(exist_ok=True)
            _escrever(pasta / arquivo_baseline, texto_baseline)
            caminhos.append(_rel(pasta / arquivo_baseline))
        dados = _bruto(pasta)
        dados['objetos'].append(obj)
        caminhos.append(_salvar_programa(pasta, dados))
        return caminhos
    rot = cat.ROTULO_TIPO[tipo]
    return {'script': obj['script'], **_gravar(f'painel: adiciona {rot} {nome} em {pid}', acao)}


def remover_objeto(pid, tipo, nome):
    pasta = cat.pasta_programa(pid)
    if tipo not in cat.TIPOS or not isinstance(nome, str):
        raise ErroCadastro('Objeto inválido.')

    def acao():
        dados = _bruto(pasta)
        antes = len(dados['objetos'])
        dados['objetos'] = [o for o in dados['objetos'] if not (isinstance(o, dict) and o.get('tipo') == tipo
                                                                and str(o.get('nome', '')).lower() == nome.lower())]
        if len(dados['objetos']) == antes:
            raise ErroCadastro('Objeto não está neste programa.', 404)
        return [_salvar_programa(pasta, dados)]
    return _gravar(f'painel: remove {cat.ROTULO_TIPO[tipo]} {nome} em {pid}', acao)


# ---------- script com a definição atual do banco ----------
# "Atualizar repositório com o banco": o banco foi alterado direto (ou o objeto não tem script) e o
# repositório precisa refletir o banco. Só grava no sql-empresa: script em outro repositório
# (script.repo) se atualiza lá. Jobs não (o painel não lê o msdb).

def _definicao_limpa(texto):
    """Definição do banco com fim de linha LF e sem linhas em branco nas pontas. As linhas ficam como
    estão (sem rstrip): espaço no fim de uma linha pode estar dentro de uma string."""
    linhas = texto.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    while linhas and not linhas[0].strip():
        linhas.pop(0)
    while linhas and not linhas[-1].strip():
        linhas.pop()
    return '\n'.join(linhas)


def trocar_lote(texto, nome, definicao):
    """Script com o lote do CREATE/ALTER de `nome` trocado pela definição do banco. O resto do arquivo
    (outros objetos, GO, cabeçalho em outro lote) fica como está; fim de linha: LF."""
    texto = texto.replace('\r\n', '\n')
    achado = next((x for x in sql_scripts.objetos_criados(texto)
                   if x['nome'].lower() == nome.lower() and x['lote'] is not None), None)
    if not achado:
        raise ErroCadastro(f'O script não tem o CREATE/ALTER de {nome}: atualize à mão.', 409)
    a, b = sql_scripts.lotes(texto)[achado['lote']]
    trecho = texto[a:b]
    ini, fim = len(trecho) - len(trecho.lstrip()), len(trecho.rstrip())
    novo = cmp.cabecalho_como(_definicao_limpa(definicao), achado['comando'])
    return texto[:a] + trecho[:ini] + novo + trecho[fim:] + texto[b:]


_RE_CARGA = re.compile(r'\b(?:INSERT|MERGE|EXEC(?:UTE)?)\b', re.I)


def _so_esta_tabela(texto, nome):
    """Script que só cria a tabela (e índices/ALTER dela): pode ser trocado inteiro pelo reconstruído.
    Com outro objeto ou carga de dados (INSERT, MERGE, EXEC), não: perderia o que não vem do banco."""
    criados = sql_scripts.objetos_criados(texto)
    return (bool(criados) and all(x['nome'].lower() == nome.lower() for x in criados)
            and not _RE_CARGA.search(sql_scripts.mascarar(texto)))


def _tabela_igual(texto, nome, ddl):
    try:
        return cmp.assinatura_tabela(texto, nome) == cmp.assinatura_tabela(ddl, nome)
    except cmp.NaoComparavel:
        return False


BOMS = ((b'\xef\xbb\xbf', 'utf-8'), (b'\xff\xfe', 'utf-16-le'), (b'\xfe\xff', 'utf-16-be'))


def _bytes_como(original, texto_original, novo):
    """Texto novo na mesma codificação (UTF-8, com ou sem BOM, ou UTF-16 com BOM) e no mesmo fim de
    linha (CRLF/LF) do arquivo original: o diff do commit mostra só a mudança do objeto. Arquivo antigo
    em cp1252 vira UTF-8 (sem BOM)."""
    if '\r\n' in texto_original:
        novo = novo.replace('\n', '\r\n')
    for bom, cod in BOMS:
        if original.startswith(bom):
            return bom + novo.encode(cod)
    return novo.encode('utf-8')


def atualizar_script_do_banco(pid, tipo, nome):
    """Grava no script do objeto a definição atual do banco (ou cria o script, se o objeto não tem)."""
    pasta = cat.pasta_programa(pid)
    if tipo not in cat.TIPOS or not isinstance(nome, str):
        raise ErroCadastro('Objeto inválido.')
    if tipo == 'job':
        raise ErroCadastro('Job não tem definição no banco para o painel ler (sem msdb): gere o script no SSMS.')
    catalogado = cat.objeto_do_programa(cat.ler_programa(pasta), nome, tipo)
    if not catalogado:
        raise ErroCadastro('Objeto não está neste programa.', 404)
    nome = catalogado['nome']  # como está no catálogo (nome do arquivo exportado e mensagem do commit)
    # Leitura do banco antes do lock de gravação (pode demorar); o arquivo é lido depois do pull.
    info, texto_baseline = cat.baseline(nome)
    if info['tipo'] != tipo:
        raise ErroCadastro(f'No banco, {nome} é {cat.ROTULO_TIPO.get(info["tipo"], info["tipo"])}, não {cat.ROTULO_TIPO[tipo]}.', 409)
    ddl = cat.ddl_tabela(info['nome'], cat.objeto_vivo(nome, detalhes=True)[1]) if tipo == 'tabela' else None
    rot = cat.ROTULO_TIPO[tipo]
    resultado = {}

    def acao():
        o = cat.objeto_do_programa(cat.ler_programa(pasta), nome, tipo)
        if not o:
            raise ErroCadastro('Objeto não está mais neste programa (mudou no GitHub).', 409)
        # Pelo programa.json cru: um "script" inválido some do objeto validado e não pode virar "sem script".
        bruto = next((i for i in _bruto(pasta)['objetos'] if isinstance(i, dict) and i.get('tipo') == tipo
                      and str(i.get('nome', '')).lower() == nome.lower()), {})
        s_bruto = bruto.get('script')
        if isinstance(s_bruto, dict) and s_bruto.get('repo'):
            raise ErroCadastro(f"O script de {nome} fica no repositório {s_bruto['repo']}: atualize lá (o painel só grava no sql-empresa).", 409)
        s = o.get('script')
        if s_bruto and not s:
            raise ErroCadastro(f'O "script" de {nome} no programa.json é inválido: corrija o cadastro antes.', 409)
        if not s:  # sem script: exporta como baseline, igual ao "Adicionar objeto"
            arquivo = f"sql/{_proximo_numero(pasta):02d}_{nome.split('.', 1)[1]}.sql"
            if (pasta / arquivo).exists():
                raise ErroCadastro(f'{arquivo} já existe.', 409)
            (pasta / 'sql').mkdir(exist_ok=True)
            _escrever(pasta / arquivo, texto_baseline)
            dados = _bruto(pasta)
            for item in dados['objetos']:
                if isinstance(item, dict) and item.get('tipo') == tipo and str(item.get('nome', '')).lower() == nome.lower():
                    item['script'] = {'caminho': arquivo}
            resultado.update(acao='exportado', caminho=arquivo)
            return [_rel(pasta / arquivo), _salvar_programa(pasta, dados)]
        if o['script_status'] != 'ok' or not o['script_local']:
            raise ErroCadastro(f"Não achei o script {s.get('caminho')} na pasta do programa.", 409)
        arq = Path(o['script_local']).resolve()
        if not arq.is_relative_to(_repo().resolve()) or cat.ext(arq.name) != 'sql':
            raise ErroCadastro('Script fora do sql-empresa ou sem extensão .sql.', 400)
        original = arq.read_bytes()
        texto = sql_scripts.decodificar(original)
        if tipo == 'tabela':
            # Mesma estrutura: nada a fazer (o reconstruído traz a data no cabeçalho e geraria commit à toa).
            igual = _tabela_igual(texto, nome, ddl)
            if not igual and not _so_esta_tabela(texto, nome):
                raise ErroCadastro('O script da tabela tem outros objetos ou carga de dados: atualize à mão (o painel '
                                   'só troca o arquivo inteiro quando ele é só desta tabela).', 409)
            novo = texto_baseline
        else:
            novo = trocar_lote(texto, nome, info['definicao'])
            # Confere pela mesma regra da comparação da aba antes de gravar.
            lote = sql_scripts.lote_do_objeto(novo, nome)
            if lote is None or cmp.hash_definicao(lote) != cmp.hash_definicao(info['definicao']):
                raise ErroCadastro('O script montado não ficou igual ao banco; nada foi gravado. Atualize à mão.', 500)
            igual = novo == texto.replace('\r\n', '\n')
        if igual:
            resultado.update(acao='igual', caminho=s['caminho'])
            return [_rel(arq)]
        _escrever(arq, _bytes_como(original, texto, novo))
        resultado.update(acao='atualizado', caminho=s['caminho'])
        return [_rel(arq)]

    r = _gravar(f'painel: atualiza script de {rot} {nome} com o banco em {pid}', acao)
    return {**resultado, 'alterado_no_banco': info['alterado'], **r}


# ---------- anexos ----------

def _confere_conteudo(e, cabeca):
    if e in ASSINATURAS:
        if not cabeca.startswith(ASSINATURAS[e]):
            raise ErroCadastro(f'O conteúdo não é de um arquivo .{e} de verdade.')
    elif e == 'webp':
        if not (cabeca[:4] == b'RIFF' and cabeca[8:12] == b'WEBP'):
            raise ErroCadastro('O conteúdo não é de um arquivo .webp de verdade.')
    elif b'\x00' in cabeca and not cabeca.startswith((b'\xff\xfe', b'\xfe\xff')):
        raise ErroCadastro(f'O conteúdo não parece texto (.{e}).')


def nome_anexo(original):
    nome = secure_filename(original or '')
    if not nome or '.' not in nome:
        raise ErroCadastro('Nome de arquivo inválido.')
    e = cat.ext(nome)
    if e not in EXT_UPLOAD:
        raise ErroCadastro(f'Tipo .{e} não permitido. Use: {", ".join(EXT_UPLOAD)} (SVG não, por segurança).')
    return nome[-120:]


def adicionar_anexo(pid, arquivo, titulo, descricao, substituir=False):
    pasta = cat.pasta_programa(pid)
    if arquivo is None:
        raise ErroCadastro('Escolha um arquivo.')
    nome = nome_anexo(arquivo.filename)
    rel = f'docs/{nome}'
    destino = cat.caminho_seguro(pasta, rel)
    if not destino or destino.parent != (pasta / 'docs').resolve():
        raise ErroCadastro('Nome de arquivo inválido.')
    conteudo = arquivo.stream.read(MAX_ANEXO + 1)
    if len(conteudo) > MAX_ANEXO:
        raise ErroCadastro('O arquivo passa de 25 MB.', 413)
    if not conteudo:
        raise ErroCadastro('O arquivo está vazio.')
    _confere_conteudo(cat.ext(nome), conteudo[:8192])
    titulo = (titulo or '').strip()[:200] or Path(nome).stem.replace('_', ' ')
    descricao = (descricao or '').strip()[:1000]
    existe = destino.exists()
    if existe and not substituir:
        raise ErroCadastro(f'Já existe {rel} neste programa. Substituir?', 409, existe=True, arquivo=rel)

    def acao():
        destino.parent.mkdir(exist_ok=True)
        _escrever(destino, conteudo)
        dados = _bruto(pasta)
        item = next((a for a in dados['anexos'] if isinstance(a, dict) and a.get('arquivo') == rel), None)
        if item:
            item.update(titulo=titulo, descricao=descricao)
        else:
            dados['anexos'].append({'arquivo': rel, 'titulo': titulo, 'descricao': descricao})
        return [_rel(destino), _salvar_programa(pasta, dados)]
    return {'arquivo': rel, **_gravar(f'painel: {"substitui" if existe else "adiciona"} anexo {rel} em {pid}', acao)}


def remover_anexo(pid, arquivo, apagar_arquivo=False):
    pasta = cat.pasta_programa(pid)
    alvo = cat.caminho_seguro(pasta, arquivo) if isinstance(arquivo, str) else None
    if not alvo:
        raise ErroCadastro('Anexo inválido.')
    # Só apaga o arquivo se ele estiver em docs/ (CONTEXTO.md, sql/LOG.md... só saem da lista).
    apagar = apagar_arquivo and alvo.parent == (pasta / 'docs').resolve() and alvo.is_file()

    def acao():
        dados = _bruto(pasta)
        antes = len(dados['anexos'])
        dados['anexos'] = [a for a in dados['anexos'] if not (isinstance(a, dict) and a.get('arquivo') == arquivo)]
        if len(dados['anexos']) == antes:
            raise ErroCadastro('Anexo não está na lista deste programa.', 404)
        caminhos = [_salvar_programa(pasta, dados)]
        if apagar:
            caminhos.append(_rel(alvo))
            alvo.unlink()
        return caminhos
    return _gravar(f'painel: remove anexo {arquivo} em {pid}', acao)


# ---------- config.json ----------

def ignorar(nome):
    """Põe o nome (sem esquema) em config.json > ignorar: deixa de aparecer nas sugestões."""
    nome = cat.validar_nome_livre(nome)
    curto = nome.split('.', 1)[1]
    arq = cat.repo_dir() / 'config.json'

    def acao():
        # Lido aqui dentro, depois do pull do _gravar: não sobrescreve o que mudou no GitHub.
        try:
            dados = cat.ler_json(arq) if arq.exists() else {}
        except (OSError, ValueError) as e:
            raise ErroCadastro(f'config.json ilegível ({e}): corrija no repositório.', 409) from None
        if not isinstance(dados, dict) or not isinstance(dados.setdefault('ignorar', []), list):
            raise ErroCadastro('config.json fora do formato: corrija no repositório.', 409)
        if any(isinstance(p, str) and cat.like_para_regex(p).match(curto) for p in dados['ignorar']):
            raise ErroCadastro(f'{curto} já é ignorado.', 409)
        dados['ignorar'].append(curto)
        _escrever(arq, json.dumps(dados, ensure_ascii=False, indent=2) + '\n')
        return [_rel(arq)]
    return _gravar(f'painel: ignora {curto} em config.json', acao)
