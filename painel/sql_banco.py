"""Leitura do banco do ERP para a aba SQL. Único arquivo do painel que conecta no banco.

O login do painel é COMPARTILHADO (com outros sistemas) e PODE gravar (db_datareader +
db_datawriter + VIEW DEFINITION). A garantia de "só leitura" é deste módulo:

- Toda consulta é uma constante _SQL_* deste arquivo: SELECT fixo no catálogo do sistema (sys.*).
  tests/test_catalogo_sql.py confere que todas começam com SELECT e não têm comando de escrita.
- Nenhuma rota recebe SQL do cliente. Nomes de objeto entram como parâmetro (OBJECT_ID(?)), nunca
  concatenados no texto da consulta.
- Conexão curta (abre, lê, fecha), com autocommit (nenhuma transação fica aberta), timeout de login e
  de consulta e APP=painel-empresa (aparece no sp_who/Activity Monitor do DBA).
- O msdb NÃO é consultado: o login não tem acesso. Jobs vêm só do script no repositório.

Chaves DB_* padrão (Programas\\CLAUDE.md) no .env do painel; os valores nunca vão para log nem para
a tela (as mensagens de erro saem pelo SQLSTATE, sem o texto do driver, que pode citar o login).
"""
import logging
import os

try:
    import pyodbc
except ImportError:  # sem a dependência, a aba mostra o erro e o resto do painel funciona
    pyodbc = None

log = logging.getLogger('painel.sql')

TIMEOUT_LOGIN = 10
TIMEOUT_CONSULTA = 20
APP = 'painel-empresa'

# sys.objects.type -> tipo do catálogo
TIPOS_BANCO = {'P': 'procedure', 'PC': 'procedure', 'FN': 'funcao', 'IF': 'funcao', 'TF': 'funcao',
               'FS': 'funcao', 'FT': 'funcao', 'V': 'view', 'TR': 'trigger', 'U': 'tabela'}

_SQL_OBJETO = """
SELECT o.object_id, SCHEMA_NAME(o.schema_id) AS esquema, o.name, o.type, o.create_date, o.modify_date,
       OBJECT_DEFINITION(o.object_id) AS definicao,
       OBJECT_SCHEMA_NAME(o.parent_object_id) AS pai_esquema, OBJECT_NAME(o.parent_object_id) AS pai_nome,
       tr.is_disabled, tr.is_instead_of_trigger,
       (SELECT SUM(p.rows) FROM sys.partitions AS p WHERE p.object_id = o.object_id AND p.index_id IN (0, 1)) AS linhas,
       (SELECT COUNT(*) FROM sys.columns AS c WHERE c.object_id = o.object_id) AS n_colunas
FROM sys.objects AS o
LEFT JOIN sys.triggers AS tr ON tr.object_id = o.object_id
WHERE o.object_id = OBJECT_ID(?)
"""

_SQL_COLUNAS = """
SELECT c.column_id, c.name, TYPE_NAME(c.user_type_id) AS tipo, c.max_length, c.precision, c.scale,
       c.is_nullable, c.is_identity, c.is_computed,
       CAST(ic.seed_value AS bigint) AS semente, CAST(ic.increment_value AS bigint) AS incremento,
       dc.definition AS padrao, cc.definition AS calculada
FROM sys.columns AS c
LEFT JOIN sys.identity_columns AS ic ON ic.object_id = c.object_id AND ic.column_id = c.column_id
LEFT JOIN sys.default_constraints AS dc ON dc.parent_object_id = c.object_id AND dc.parent_column_id = c.column_id
LEFT JOIN sys.computed_columns AS cc ON cc.object_id = c.object_id AND cc.column_id = c.column_id
WHERE c.object_id = ?
ORDER BY c.column_id
"""

_SQL_INDICES = """
SELECT i.index_id, i.name, i.type_desc, i.is_unique, i.is_primary_key, i.is_unique_constraint,
       kc.is_system_named, col.name AS coluna, ixc.is_descending_key, ixc.is_included_column
FROM sys.indexes AS i
JOIN sys.index_columns AS ixc ON ixc.object_id = i.object_id AND ixc.index_id = i.index_id
JOIN sys.columns AS col ON col.object_id = ixc.object_id AND col.column_id = ixc.column_id
LEFT JOIN sys.key_constraints AS kc ON kc.parent_object_id = i.object_id AND kc.unique_index_id = i.index_id
WHERE i.object_id = ? AND i.index_id > 0
ORDER BY i.index_id, ixc.is_included_column, ixc.key_ordinal, ixc.index_column_id
"""

_SQL_USA = """
SELECT DISTINCT d.referenced_id, d.referenced_database_name, d.referenced_schema_name, d.referenced_entity_name, ro.type
FROM sys.sql_expression_dependencies AS d
LEFT JOIN sys.objects AS ro ON ro.object_id = d.referenced_id
WHERE d.referencing_id = ?
"""

_SQL_USADO_POR = """
SELECT DISTINCT SCHEMA_NAME(o.schema_id) AS esquema, o.name, o.type
FROM sys.sql_expression_dependencies AS d
JOIN sys.objects AS o ON o.object_id = d.referencing_id
WHERE d.referenced_id = ?
"""

_SQL_LISTA = """
SELECT SCHEMA_NAME(o.schema_id) AS esquema, o.name, o.type, o.create_date, o.modify_date
FROM sys.objects AS o
WHERE o.is_ms_shipped = 0 AND o.type IN ('P', 'PC', 'FN', 'IF', 'TF', 'FS', 'FT', 'V', 'TR', 'U')
"""

# Monitor do histórico (sql_historico.py): só a data de alteração dos objetos catalogados, numa consulta.
# Os nomes vão num parâmetro só ('|dbo.x|dbo.y|'); o catálogo só aceita nomes sem '|' (RE_NOME_OBJETO).
_SQL_DATAS = """
SELECT o.object_id, SCHEMA_NAME(o.schema_id) AS esquema, o.name, o.type, o.modify_date
FROM sys.objects AS o
WHERE CHARINDEX('|' + LOWER(SCHEMA_NAME(o.schema_id) + '.' + o.name) + '|', ?) > 0
"""

CONSULTAS = (_SQL_OBJETO, _SQL_COLUNAS, _SQL_INDICES, _SQL_USA, _SQL_USADO_POR, _SQL_LISTA, _SQL_DATAS)


class ErroBanco(Exception):
    """Mensagem já amigável e sem dados do .env."""


def _amigavel(erro):
    estado = str(erro.args[0]) if getattr(erro, 'args', None) else ''
    if estado == 'IM002':
        return 'Driver ODBC não encontrado (confira DB_DRIVER no .env do painel).'
    if estado == '28000':
        return 'O banco recusou o login (confira DB_USERNAME e DB_PASSWORD no .env do painel).'
    if estado in ('08001', '08S01', 'HYT00', 'HYT01'):
        return 'Não consegui falar com o banco (servidor fora do ar, rede ou porta bloqueada).'
    return f'Erro do banco (SQLSTATE {estado or "?"}).'


def configurado():
    return bool(os.environ.get('DB_SERVER'))


def banco_configurado():
    return os.environ.get('DB_DATABASE', 'ERP')


def _valor_odbc(v):
    # Entre chaves, um ";" ou "}" na senha não quebra a connection string.
    return '{' + v.replace('}', '}}') + '}'


def _string_conexao():
    driver = os.environ.get('DB_DRIVER', '{ODBC Driver 17 for SQL Server}')
    partes = [f'DRIVER={driver}', f"SERVER={os.environ.get('DB_SERVER', 'localhost')}",
              f'DATABASE={banco_configurado()}', f'APP={APP}']
    if os.environ.get('DB_TRUSTED_CONNECTION', 'no').strip().lower() in ('yes', 'sim', 'true', '1'):
        partes.append('Trusted_Connection=yes')
    else:
        partes += [f"UID={_valor_odbc(os.environ.get('DB_USERNAME', 'sa'))}",
                   f"PWD={_valor_odbc(os.environ.get('DB_PASSWORD', ''))}"]
    return ';'.join(partes)


class Conexao:
    """with Conexao() as c: c.objeto('dbo.X') ... (fecha sozinha)."""

    def __enter__(self):
        if pyodbc is None:
            raise ErroBanco('pyodbc não está instalado no painel (rode preparar-servico.ps1 -Id painel).')
        if not configurado():
            raise ErroBanco('Banco não configurado: faltam as chaves DB_* no .env do painel.')
        try:
            self.conn = pyodbc.connect(_string_conexao(), timeout=TIMEOUT_LOGIN, autocommit=True)
            self.conn.timeout = TIMEOUT_CONSULTA
        except pyodbc.Error as e:
            log.warning('Falha ao conectar no banco (SQLSTATE %s)', e.args[0] if e.args else '?')
            raise ErroBanco(_amigavel(e)) from None
        return self

    def __exit__(self, *exc):
        try:
            self.conn.close()
        except pyodbc.Error:
            pass

    def _ler(self, sql, *params):
        if sql not in CONSULTAS:
            raise ValueError('Só as consultas fixas deste módulo podem ir ao banco.')
        cur = self.conn.cursor()
        try:
            cur.execute(sql, *params)
            colunas = [d[0] for d in cur.description]
            return [dict(zip(colunas, linha)) for linha in cur.fetchall()]
        except pyodbc.Error as e:
            log.warning('Falha numa consulta da aba SQL (SQLSTATE %s)', e.args[0] if e.args else '?')
            raise ErroBanco(_amigavel(e)) from None
        finally:
            cur.close()

    def objeto(self, nome):
        """Situação de um objeto ('dbo.X'): None se não existe no banco."""
        linhas = self._ler(_SQL_OBJETO, nome)
        if not linhas:
            return None
        r = linhas[0]
        tipo_sql = (r['type'] or '').strip()
        tipo = TIPOS_BANCO.get(tipo_sql)
        info = {'object_id': r['object_id'], 'nome': f"{r['esquema']}.{r['name']}", 'tipo': tipo, 'tipo_sql': tipo_sql,
                'criado': _iso(r['create_date']), 'alterado': _iso(r['modify_date']), 'definicao': r['definicao']}
        if tipo == 'trigger':
            info.update(tabela=f"{r['pai_esquema']}.{r['pai_nome']}" if r['pai_nome'] else None,
                        desabilitada=bool(r['is_disabled']), instead_of=bool(r['is_instead_of_trigger']))
        if tipo == 'tabela':
            info.update(linhas=int(r['linhas'] or 0), n_colunas=int(r['n_colunas'] or 0))
        return info

    def detalhes(self, object_id, tipo, dependencias=True):
        """Colunas e índices (tabela) e dependências (todos; dependencias=False pula essa parte)."""
        det = {'usa': [], 'usado_por': []}
        if tipo == 'tabela':
            det['colunas'] = [_coluna(c) for c in self._ler(_SQL_COLUNAS, object_id)]
            det['indices'] = _indices(self._ler(_SQL_INDICES, object_id))
        if not dependencias:
            return det
        for d in self._ler(_SQL_USA, object_id):
            # Sem referenced_id e sem outro banco: nome não resolvido (apelido de tabela num comando, tabela temporária).
            if not d['referenced_entity_name'] or (d['referenced_id'] is None and not d['referenced_database_name']):
                continue
            det['usa'].append({'nome': f"{d['referenced_schema_name'] or 'dbo'}.{d['referenced_entity_name']}",
                               'banco': d['referenced_database_name'],
                               'tipo': TIPOS_BANCO.get((d['type'] or '').strip())})
        for d in self._ler(_SQL_USADO_POR, object_id):
            det['usado_por'].append({'nome': f"{d['esquema']}.{d['name']}", 'tipo': TIPOS_BANCO.get((d['type'] or '').strip())})
        det['usa'].sort(key=lambda x: x['nome'].lower())
        det['usado_por'].sort(key=lambda x: x['nome'].lower())
        return det

    def datas(self, nomes):
        """{nome minúsculo: {nome, tipo, alterado, object_id}} dos nomes ('dbo.X') que existem no banco."""
        nomes = [n for n in nomes if n and '|' not in n]
        if not nomes:
            return {}
        filtro = '|' + '|'.join(n.lower() for n in nomes) + '|'
        saida = {}
        for r in self._ler(_SQL_DATAS, filtro):
            nome = f"{r['esquema']}.{r['name']}"
            saida[nome.lower()] = {'nome': nome, 'tipo': TIPOS_BANCO.get((r['type'] or '').strip()),
                                   'alterado': _iso(r['modify_date']), 'object_id': r['object_id']}
        return saida

    def listar(self):
        """Todos os objetos de usuário (procedures, funções, views, triggers e tabelas), sem definição."""
        return [{'nome': f"{r['esquema']}.{r['name']}", 'nome_curto': r['name'],
                 'tipo': TIPOS_BANCO.get((r['type'] or '').strip()), 'criado': _iso(r['create_date']),
                 'alterado': _iso(r['modify_date'])} for r in self._ler(_SQL_LISTA)]


def _iso(d):
    return d.isoformat(timespec='seconds') if d else None


def tipo_coluna(c):
    """'varchar' + max_length 20 -> 'VARCHAR(20)' (nvarchar/nchar contam 2 bytes por caractere)."""
    tipo = (c['tipo'] or '').lower()
    if tipo in ('varchar', 'char', 'varbinary', 'binary', 'nvarchar', 'nchar'):
        if c['max_length'] == -1:
            tam = 'MAX'
        else:
            tam = c['max_length'] // 2 if tipo in ('nvarchar', 'nchar') else c['max_length']
        return f'{tipo.upper()}({tam})'
    if tipo in ('decimal', 'numeric'):
        return f"{tipo.upper()}({c['precision']},{c['scale']})"
    if tipo in ('datetime2', 'time', 'datetimeoffset'):
        return f"{tipo.upper()}({c['scale']})"
    return tipo.upper()


def _coluna(c):
    return {'nome': c['name'], 'tipo': tipo_coluna(c), 'nulo': bool(c['is_nullable']),
            'identity': [int(c['semente']), int(c['incremento'])] if c['is_identity'] and c['semente'] is not None else None,
            'padrao': c['padrao'], 'calculada': c['calculada']}


def _indices(linhas):
    lista = {}
    for r in linhas:
        i = lista.setdefault(r['index_id'], {
            'nome': r['name'], 'tipo': (r['type_desc'] or '').replace('_', ' ').upper(), 'unico': bool(r['is_unique']),
            'pk': bool(r['is_primary_key']), 'restricao_unica': bool(r['is_unique_constraint']),
            'nome_do_sistema': bool(r['is_system_named']), 'colunas': [], 'incluidas': []})
        if r['is_included_column']:
            i['incluidas'].append(r['coluna'])
        else:
            i['colunas'].append(r['coluna'] + (' DESC' if r['is_descending_key'] else ''))
    return list(lista.values())
