"""Comparação de SQL para a aba SQL: normalização, estrutura de tabela, diff e mudanças de job.

Só texto: nada aqui conecta no banco, roda git ou grava arquivo (sql_historico.py faz isso).

- normalizar(): o que a comparação banco × repositório ignora — fim de linha, espaços no fim da
  linha, linhas em branco no início e no fim e o cabeçalho "CREATE OR ALTER" × "CREATE" × "ALTER"
  (o SQL Server grava "CREATE OR ALTER" como "CREATE   " em OBJECT_DEFINITION).
- Tabela não tem OBJECT_DEFINITION: comparar colunas, tipos, nulo e índices. assinatura_tabela() lê
  o CREATE TABLE, os ALTER TABLE ... ADD/ALTER COLUMN/DROP COLUMN e os CREATE INDEX do script e
  devolve uma linha por coluna/índice, em ordem alfabética (a ordem das colunas no banco depende de
  quando cada ALTER rodou). O lado do banco passa pelo mesmo código, a partir do CREATE TABLE
  reconstruído (catalogo_sql.ddl_tabela): os dois lados sempre batem no mesmo formato.
- diff(): difflib, com os trechos iguais inteiros (o front colapsa) e realce dentro da linha.
- mudancas_job(): o que mudou entre duas leituras do script de um job, em linguagem simples.
"""
import difflib
import hashlib
import re

import sql_scripts

MAX_LINHAS_DIFF = 20000
MAX_REALCE = 1000  # caracteres por linha para o realce dentro da linha

# ---------- normalização ----------

_RE_CABECALHO = re.compile(r'\b(?:CREATE(?:\s+OR\s+ALTER)?|ALTER)\s+(PROCEDURE|PROC|FUNCTION|VIEW|TRIGGER)\b', re.I)


def _linhas_limpas(texto):
    linhas = [l.rstrip() for l in (texto or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    while linhas and not linhas[0]:
        linhas.pop(0)
    while linhas and not linhas[-1]:
        linhas.pop()
    return linhas


def canonizar_cabecalho(texto):
    """Primeiro CREATE/ALTER fora de comentário e string -> 'CREATE <TIPO>' (PROC vira PROCEDURE).
    As quebras de linha do trecho trocado ficam, para as linhas continuarem batendo com o original."""
    m = _RE_CABECALHO.search(sql_scripts.mascarar(texto))
    if not m:
        return texto
    tipo = m.group(1).upper()
    tipo = 'PROCEDURE' if tipo == 'PROC' else tipo
    return texto[:m.start()] + f'CREATE {tipo}' + '\n' * texto.count('\n', m.start(), m.end()) + texto[m.end():]


PALAVRA_COMANDO = {'create_or_alter': 'CREATE OR ALTER', 'alter': 'ALTER', 'create': 'CREATE'}


def cabecalho_como(texto, comando):
    """Troca o primeiro CREATE/ALTER (fora de comentário e string) pelo comando dado ('create_or_alter',
    'alter' ou 'create', como em sql_scripts.objetos_criados): o SQL Server grava "CREATE OR ALTER" como
    "CREATE   " e o script do repositório volta a usar o comando de antes. Mesmo número de linhas."""
    m = _RE_CABECALHO.search(sql_scripts.mascarar(texto))
    if not m:
        return texto
    novo = f'{PALAVRA_COMANDO.get(comando, "CREATE")} {texto[m.start(1):m.end(1)]}'
    return texto[:m.start()] + novo + '\n' * texto.count('\n', m.start(), m.end()) + texto[m.end():]


def preparar(texto, cabecalho=True):
    """(linhas para mostrar, chaves para comparar), com o mesmo número de linhas."""
    linhas = _linhas_limpas(texto)
    if not cabecalho:
        return linhas, list(linhas)
    chaves = canonizar_cabecalho('\n'.join(linhas)).split('\n')
    return linhas, [l.rstrip() for l in chaves]


def normalizar(texto, cabecalho=True):
    return '\n'.join(preparar(texto, cabecalho)[1])


def hash_texto(texto_normalizado):
    return hashlib.sha256(texto_normalizado.encode('utf-8')).hexdigest()


def hash_definicao(texto):
    return hash_texto(normalizar(texto))


# ---------- tabelas: estrutura ----------

class NaoComparavel(Exception):
    """O script não deixa comparar a tabela (o motivo vai para a tela)."""


_NOME = sql_scripts.NOME_SQL
_RE_CREATE_TABLE = re.compile(rf'\bCREATE\s+TABLE\s+({_NOME})\s*\(', re.I)
_RE_ALTER_TABLE = re.compile(rf'\bALTER\s+TABLE\s+({_NOME})\s+(ADD|ALTER\s+COLUMN|DROP\s+COLUMN|DROP)\b', re.I)
_RE_CREATE_INDEX = re.compile(
    rf'\bCREATE\s+(UNIQUE\s+)?(?:(?:NON)?CLUSTERED\s+)?INDEX\s+({_NOME})\s+ON\s+({_NOME})\s*\(', re.I)
_RE_SP_RENAME = re.compile(r'\bsp_rename\b', re.I)
_FIM_COMANDO = re.compile(r'\n\s*(?:IF|ALTER|CREATE|EXEC|EXECUTE|END|BEGIN|PRINT|DECLARE|SELECT|INSERT|UPDATE|DELETE|'
                          r'DROP|SET|WHILE|RETURN|GO|WITH|MERGE|TRUNCATE|RAISERROR|THROW)\b', re.I)
_RESTRICOES = ('CONSTRAINT', 'PRIMARY', 'UNIQUE', 'CHECK', 'FOREIGN', 'INDEX', 'PERIOD', 'DEFAULT')
SINONIMOS = {'INTEGER': 'INT', 'DEC': 'DECIMAL', 'CHARACTER': 'CHAR', 'ROWVERSION': 'TIMESTAMP',
             'DOUBLE': 'FLOAT'}
TAM_PADRAO = {'VARCHAR': '(1)', 'CHAR': '(1)', 'NVARCHAR': '(1)', 'NCHAR': '(1)', 'VARBINARY': '(1)',
              'BINARY': '(1)', 'DECIMAL': '(18,0)', 'NUMERIC': '(18,0)', 'DATETIME2': '(7)', 'TIME': '(7)',
              'DATETIMEOFFSET': '(7)'}


def _fecha(texto, abre):
    """Índice do ')' que fecha o '(' em texto[abre] (texto já mascarado)."""
    prof = 0
    for i in range(abre, len(texto)):
        c = texto[i]
        if c == '(':
            prof += 1
        elif c == ')':
            prof -= 1
            if prof == 0:
                return i
    return -1


def _itens(trecho):
    """Separa por vírgulas fora de parênteses."""
    itens, prof, ini = [], 0, 0
    for i, c in enumerate(trecho):
        if c == '(':
            prof += 1
        elif c == ')':
            prof -= 1
        elif c == ',' and prof == 0:
            itens.append(trecho[ini:i])
            ini = i + 1
    itens.append(trecho[ini:])
    return [x.strip() for x in itens if x.strip()]


def _ident(texto):
    """Primeiro identificador do texto: (nome sem colchetes, resto)."""
    m = re.match(r'\s*(\[(?:[^\]]|\]\])+\]|"(?:[^"]|"")+"|[A-Za-z_@#][\w@$#]*)', texto)
    if not m:
        return None, texto
    return sql_scripts.partes_nome(m.group(1))[0], texto[m.end():]


def tipo_canonico(tipo):
    """'varchar (20)' -> 'VARCHAR(20)', 'INTEGER' -> 'INT', 'DECIMAL(10)' -> 'DECIMAL(10,0)'."""
    t = re.sub(r'\s+', '', tipo).upper()
    m = re.match(r'^([A-Z_][\w$#@]*)(\(.*\))?$', t)
    if not m:
        return t
    base, args = m.group(1), m.group(2) or ''
    if base == 'DOUBLE' or (base == 'DOUBLEPRECISION'):
        return 'FLOAT'
    base = SINONIMOS.get(base, base)
    if base == 'FLOAT':
        n = re.match(r'^\((\d+)\)$', args)
        return 'REAL' if n and int(n.group(1)) <= 24 else 'FLOAT'
    if base in ('DECIMAL', 'NUMERIC') and re.match(r'^\(\d+\)$', args):
        args = args[:-1] + ',0)'
    return base + (args or TAM_PADRAO.get(base, ''))


def _colunas_idx(trecho):
    """'([A] DESC, B)' -> ['A DESC', 'B']."""
    lista = []
    for item in _itens(trecho.strip()[1:-1] if trecho.strip().startswith('(') else trecho):
        nome, resto = _ident(item)
        if nome:
            lista.append(nome + (' DESC' if re.match(r'\s*DESC\b', resto, re.I) else ''))
    return lista


def _parens_apos(texto, pos):
    """Trecho '(...)' que começa no primeiro '(' a partir de pos (ou None)."""
    abre = texto.find('(', pos)
    if abre < 0:
        return None, pos
    fecha = _fecha(texto, abre)
    if fecha < 0:
        return None, pos
    return texto[abre:fecha + 1], fecha + 1


class _Tabela:
    def __init__(self):
        self.colunas = {}   # nome minúsculo -> [nome, tipo, nulo]
        self.indices = {}   # chave -> descrição
        self._sem_nome = 0

    def coluna(self, item):
        nome, resto = _ident(item)
        if not nome:
            return
        r = resto.strip()
        if re.match(r'AS\b', r, re.I):
            self.colunas[nome.lower()] = [nome, 'calculada', True]
            return
        m = re.match(r'([A-Za-z_][\w$#@]*(?:\s+PRECISION|\s+VARYING)?)\s*(\([^)]*\))?', r)
        tipo = tipo_canonico((m.group(1) + (m.group(2) or '')) if m else r.split()[0] if r else '?')
        cauda = r[m.end():] if m else ''
        pk = bool(re.search(r'\bPRIMARY\s+KEY\b', cauda, re.I))
        identity = bool(re.search(r'\bIDENTITY\b', cauda, re.I))
        if re.search(r'\bNOT\s+NULL\b', cauda, re.I):
            nulo = False
        elif re.search(r'\bNULL\b', cauda, re.I):
            nulo = True
        else:
            nulo = not (pk or identity)
        self.colunas[nome.lower()] = [nome, tipo, nulo]
        if pk:
            self.indice('pk', [nome], [])
        elif re.search(r'\bUNIQUE\b', cauda, re.I):
            self.indice('unico', [nome], [])

    def indice(self, tipo, colunas, incluidas):
        chave = (tipo, tuple(c.lower() for c in colunas), tuple(sorted(c.lower() for c in incluidas)))
        self.indices[chave] = (tipo, colunas, sorted(incluidas, key=str.lower))
        if tipo == 'pk':
            for c in colunas:
                col = self.colunas.get(c.split(' ')[0].lower())
                if col:
                    col[2] = False

    def restricao(self, item):
        r = item.strip()
        if re.match(r'CONSTRAINT\b', r, re.I):
            _, r = _ident(r[len('CONSTRAINT'):])
            r = r.strip()
        m = re.match(r'(PRIMARY\s+KEY|UNIQUE)\b(?:\s+(?:NON)?CLUSTERED\b)?', r, re.I)
        if m:
            trecho, _ = _parens_apos(r, m.end())
            if trecho:
                self.indice('pk' if m.group(1).upper().startswith('PRIMARY') else 'unico', _colunas_idx(trecho), [])
            return
        m = re.match(r'INDEX\s+\S+\s*(UNIQUE\s+)?(?:(?:NON)?CLUSTERED\s+)?', r, re.I)
        if m:
            trecho, _ = _parens_apos(r, m.end())
            if trecho:
                self.indice('unico' if m.group(1) else 'indice', _colunas_idx(trecho), [])

    def item(self, item):
        palavra = (re.match(r'\s*([A-Za-z_]\w*)', item) or [None, ''])[1].upper()
        if palavra in _RESTRICOES:
            self.restricao(item)
        else:
            self.coluna(item)

    def linhas(self):
        saida = []
        for nome, tipo, nulo in sorted(self.colunas.values(), key=lambda c: c[0].lower()):
            saida.append(f'coluna {nome} {tipo}' + ('' if tipo == 'calculada' else (' NULL' if nulo else ' NOT NULL')))
        rot = {'pk': 'chave primária', 'unico': 'índice único', 'indice': 'índice'}
        for tipo, cols, inc in sorted(self.indices.values(), key=lambda i: (i[0], [c.lower() for c in i[1]])):
            saida.append(f'{rot[tipo]} ({", ".join(cols)})' + (f' incluindo ({", ".join(inc)})' if inc else ''))
        return saida


def _fim_alter(limpo, inicio, fim_lote):
    """Fim de um ALTER TABLE ... ADD: ';' fora de parênteses, outro comando ou o fim do lote."""
    prof = 0
    for i in range(inicio, fim_lote):
        c = limpo[i]
        if c == '(':
            prof += 1
        elif c == ')':
            prof -= 1
        elif prof == 0 and c == ';':
            return i
        elif prof == 0 and c == '\n' and _FIM_COMANDO.match(limpo, i):
            return i
    return fim_lote


def assinatura_tabela(texto, nome):
    """Linhas da estrutura da tabela segundo o script (uma por coluna/índice, em ordem alfabética).
    NaoComparavel se o script não tiver o CREATE TABLE dela ou mexer na tabela de um jeito que este
    leitor não acompanha (sp_rename)."""
    alvo = nome.lower()
    limpo = sql_scripts.mascarar(texto)
    lotes = sql_scripts.lotes(texto)

    def fim_do_lote(pos):
        return next((b for a, b in lotes if a <= pos < b), len(texto))

    def eh_alvo(bruto):
        n = sql_scripts.normalizar_nome(bruto)
        return n is not None and n.lower() == alvo

    tab = _Tabela()
    criada = False
    eventos = []
    for m in _RE_CREATE_TABLE.finditer(limpo):
        if eh_alvo(m.group(1)):
            eventos.append((m.start(), 'create', m))
    for m in _RE_ALTER_TABLE.finditer(limpo):
        if eh_alvo(m.group(1)):
            eventos.append((m.start(), 'alter', m))
    for m in _RE_CREATE_INDEX.finditer(limpo):
        if eh_alvo(m.group(3)):
            eventos.append((m.start(), 'index', m))
    # sp_rename só conta se o primeiro argumento (uma string, então lido sem mascarar as strings) for
    # desta tabela: renomear outro objeto no mesmo arquivo não atrapalha a comparação.
    sem_coment = sql_scripts.mascarar(texto, strings=False)
    curto = re.escape(alvo.split('.')[-1])
    for m in _RE_SP_RENAME.finditer(limpo):
        arg = re.match(r"\s*(?:@objname\s*=\s*)?N?'([^']*)'", sem_coment[m.end():], re.I)
        if arg and re.search(rf'(?:^|[.\[]){curto}(?:$|[.\]])', arg.group(1), re.I):
            raise NaoComparavel('O script usa sp_rename na tabela: compare no SSMS.')
    for _, tipo, m in sorted(eventos, key=lambda e: e[0]):
        if tipo == 'create':
            if criada:
                continue  # dois CREATE TABLE (ex.: IF ... ELSE): vale o primeiro
            fecha = _fecha(limpo, m.end() - 1)
            if fecha < 0:
                raise NaoComparavel('O CREATE TABLE do script não fecha o parêntese.')
            for item in _itens(limpo[m.end():fecha]):
                tab.item(item)
            criada = True
        elif tipo == 'alter':
            acao = re.sub(r'\s+', ' ', m.group(2).upper())
            fim = _fim_alter(limpo, m.end(), fim_do_lote(m.start()))
            corpo = limpo[m.end():fim]
            if acao == 'ADD':
                for item in _itens(corpo):
                    tab.item(item)
            elif acao == 'ALTER COLUMN':
                tab.coluna(corpo.strip())
            elif acao == 'DROP COLUMN':
                for item in _itens(corpo):
                    nome_col, _ = _ident(re.sub(r'^\s*IF\s+EXISTS\b', '', item, flags=re.I))
                    if nome_col:
                        tab.colunas.pop(nome_col.lower(), None)
            # DROP CONSTRAINT/INDEX: o leitor não sabe qual índice o nome era; o diff mostra.
        else:
            trecho, depois = _parens_apos(limpo, m.end() - 1)
            if not trecho:
                continue
            inc = []
            mi = re.match(r'\s*INCLUDE\s*', limpo[depois:depois + 40], re.I)
            if mi:
                t_inc, _ = _parens_apos(limpo, depois + mi.end())
                inc = _colunas_idx(t_inc) if t_inc else []
            tab.indice('unico' if m.group(1) else 'indice', _colunas_idx(trecho), inc)
    if not criada:
        raise NaoComparavel(f'O script não tem o CREATE TABLE de {nome}.')
    return tab.linhas()


def texto_assinatura(linhas):
    return '\n'.join(linhas)


# ---------- diff ----------

def _realce(a, b):
    """Trechos que mudaram dentro de um par de linhas: ([[ini, fim]] em a, [[ini, fim]] em b)."""
    if len(a) > MAX_REALCE or len(b) > MAX_REALCE:
        return [], []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.4:
        return [], []
    ra, rb = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            continue
        if i2 > i1:
            ra.append([i1, i2])
        if j2 > j1:
            rb.append([j1, j2])
    return ra, rb


def diff(texto_a, texto_b, cabecalho=True):
    """Blocos na ordem do arquivo: {'tipo': 'igual', 'a', 'b', 'linhas'} ou {'tipo': 'mudou', 'a', 'b',
    'menos', 'mais', 'realce'} ('a'/'b' = número da primeira linha de cada lado). O front colapsa os
    trechos iguais longos e monta o lado a lado ou o unificado."""
    la, ka = preparar(texto_a, cabecalho)
    lb, kb = preparar(texto_b, cabecalho)
    if len(la) > MAX_LINHAS_DIFF or len(lb) > MAX_LINHAS_DIFF:
        raise ValueError(f'Texto grande demais para comparar (mais de {MAX_LINHAS_DIFF} linhas).')
    sm = difflib.SequenceMatcher(None, ka, kb, autojunk=False)
    blocos, mais, menos = [], 0, 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            blocos.append({'tipo': 'igual', 'a': i1 + 1, 'b': j1 + 1, 'linhas': la[i1:i2]})
            continue
        bloco = {'tipo': 'mudou', 'a': i1 + 1, 'b': j1 + 1, 'menos': la[i1:i2], 'mais': lb[j1:j2], 'realce': []}
        if tag == 'replace':
            for k in range(min(i2 - i1, j2 - j1)):
                ra, rb = _realce(la[i1 + k], lb[j1 + k])
                bloco['realce'].append([ra, rb])
        menos += i2 - i1
        mais += j2 - j1
        blocos.append(bloco)
    return {'blocos': blocos, 'iguais': mais == 0 and menos == 0, 'mais': mais, 'menos': menos,
            'linhas_a': len(la), 'linhas_b': len(lb)}


# ---------- jobs ----------

def texto_job_sem_comentarios(texto):
    """Para saber se o script do job mudou de verdade: sem comentários e com os espaços resumidos."""
    return re.sub(r'\s+', ' ', sql_scripts.mascarar(texto or '', strings=False)).strip()


def mudancas_job(antes, depois):
    """Diferenças entre duas leituras de sql_scripts.ler_job, em frases curtas."""
    frases = []
    if (antes.get('nome') or '') != (depois.get('nome') or ''):
        frases.append(f'nome do job passou de "{antes.get("nome") or "?"}" para "{depois.get("nome") or "?"}"')
    if antes.get('habilitado') != depois.get('habilitado') and None not in (antes.get('habilitado'), depois.get('habilitado')):
        frases.append('job passou a ser criado ' + ('habilitado' if depois['habilitado'] else 'desabilitado (@enabled = 0)'))
    if (antes.get('descricao') or '') != (depois.get('descricao') or ''):
        frases.append('descrição do job alterada')
    ag_a = {a['nome']: a for a in antes.get('agendas', [])}
    ag_d = {a['nome']: a for a in depois.get('agendas', [])}
    so_uma = len(ag_a) == 1 and len(ag_d) == 1
    for nome, a in ag_a.items():
        d = ag_d.get(nome) or (next(iter(ag_d.values())) if so_uma else None)
        if d is None:
            frases.append(f'agenda "{nome}" removida ({a["texto"]})')
            continue
        rot = 'agenda' if so_uma else f'agenda "{nome}"'
        if so_uma and d['nome'] != nome:
            frases.append(f'agenda renomeada de "{nome}" para "{d["nome"]}"')
        if a['texto'] != d['texto']:
            frases.append(f'{rot} passou de "{a["texto"]}" para "{d["texto"]}"')
        if a['habilitada'] != d['habilitada']:
            frases.append(f'{rot} ' + ('habilitada' if d['habilitada'] else 'desabilitada'))
    if not so_uma:
        for nome, d in ag_d.items():
            if nome not in ag_a:
                frases.append(f'agenda "{nome}" incluída ({d["texto"]})')
    ps_a = {p['id']: p for p in antes.get('passos', [])}
    ps_d = {p['id']: p for p in depois.get('passos', [])}
    for sid in sorted(set(ps_a) | set(ps_d)):
        a, d = ps_a.get(sid), ps_d.get(sid)
        if a is None:
            frases.append(f'passo {sid} ({d["nome"]}) incluído')
        elif d is None:
            frases.append(f'passo {sid} ({a["nome"]}) removido')
        else:
            if a['nome'] != d['nome']:
                frases.append(f'passo {sid}: nome passou de "{a["nome"]}" para "{d["nome"]}"')
            if texto_job_sem_comentarios(a['comando']) != texto_job_sem_comentarios(d['comando']):
                chama_a = [n.lower() for n in a.get('chama', [])]
                chama_d = [n.lower() for n in d.get('chama', [])]
                extra = ''
                if chama_a != chama_d:
                    extra = f' (agora chama {", ".join(d["chama"]) or "nenhum objeto"})'
                frases.append(f'passo {sid}: comando alterado{extra}')
            if (a['banco'] or '').lower() != (d['banco'] or '').lower():
                frases.append(f'passo {sid}: banco passou de {a["banco"]} para {d["banco"]}')
            if a['subsistema'].upper() != d['subsistema'].upper():
                frases.append(f'passo {sid}: tipo passou de {a["subsistema"]} para {d["subsistema"]}')
            if a['se_ok'] != d['se_ok']:
                frases.append(f'passo {sid}: se der certo, agora {d["se_ok"]}')
            if a['se_falha'] != d['se_falha']:
                frases.append(f'passo {sid}: se falhar, agora {d["se_falha"]}')
    for f in depois.get('faltando', []):
        if f not in antes.get('faltando', []):
            frases.append(f'script ficou sem {f}')
    for f in antes.get('faltando', []):
        if f not in depois.get('faltando', []):
            frases.append(f'script passou a ter {f}')
    return frases
