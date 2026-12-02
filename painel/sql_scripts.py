"""Leitura de scripts .sql, sem banco: lotes (GO), CREATE/ALTER de objetos e scripts de job.

Usado pela aba SQL (catalogo_sql.py). Nada aqui conecta no banco nem executa SQL: só lê texto.

- Comentários (-- e /* */, que no T-SQL podem ser aninhados) e strings não contam: um CREATE dentro
  de um comentário ou de SQL dinâmico ('...') não é objeto do script.
- Jobs: o painel não acessa o msdb (o login não tem acesso), então tudo o que se sabe de um job sai
  do script de criação no repositório (sp_add_job, sp_add_jobstep, sp_add_jobschedule e
  sp_add_jobserver), no formato escrito à mão ou gerado pelo SSMS ("Script Job as > CREATE To").
"""
import re
from datetime import date

# ---------- texto ----------

def ler_texto(caminho, limite=None):
    """Conteúdo de um .sql/.txt/.md: UTF-8 (com ou sem BOM), UTF-16 com BOM (o SSMS às vezes salva
    assim) ou, se não for UTF-8, cp1252 (arquivos antigos do Windows)."""
    with open(caminho, 'rb') as f:
        dados = f.read() if limite is None else f.read(limite)
    return decodificar(dados)


def decodificar(dados):
    """Bytes de um script (arquivo ou "git show") -> texto, com as mesmas regras de ler_texto."""
    if dados.startswith((b'\xff\xfe', b'\xfe\xff')):
        return dados.decode('utf-16', 'replace')
    try:
        return dados.decode('utf-8-sig')
    except UnicodeDecodeError:
        return dados.decode('cp1252', 'replace')


def _apagar(trecho):
    """Mesmo tamanho, só com espaços (as quebras de linha ficam, para os índices e linhas baterem)."""
    return re.sub(r'[^\n]', ' ', trecho)


def mascarar(texto, strings=True):
    """Cópia do texto do mesmo tamanho, com comentários trocados por espaços e (com strings=True) o
    conteúdo das strings também. Identificadores entre [ ] e " " ficam como estão."""
    saida = []
    i, n = 0, len(texto)
    while i < n:
        c = texto[i]
        if c == '-' and texto.startswith('--', i):
            j = texto.find('\n', i)
            j = n if j < 0 else j
            saida.append(' ' * (j - i))
            i = j
        elif c == '/' and texto.startswith('/*', i):
            prof, j = 1, i + 2
            while j < n and prof:
                if texto.startswith('/*', j):
                    prof, j = prof + 1, j + 2
                elif texto.startswith('*/', j):
                    prof, j = prof - 1, j + 2
                else:
                    j += 1
            saida.append(_apagar(texto[i:j]))
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if texto[j] == "'":
                    if j + 1 < n and texto[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            trecho = texto[i:j]
            saida.append("'" + _apagar(trecho[1:-1]) + "'" if strings and len(trecho) >= 2 and trecho.endswith("'")
                         else (_apagar(trecho) if strings else trecho))
            i = j
        elif c in '["':
            fecha = ']' if c == '[' else '"'
            j = i + 1
            while j < n:
                if texto[j] == fecha:
                    if j + 1 < n and texto[j + 1] == fecha:  # ]] ou "" escapados
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            saida.append(texto[i:j])
            i = j
        else:
            saida.append(c)
            i += 1
    return ''.join(saida)


_RE_GO = re.compile(r'^[ \t]*GO(?:[ \t]+\d+)?[ \t]*;?[ \t]*\r?$', re.I | re.M)  # \r: clone com CRLF (autocrlf)


def lotes(texto):
    """Lotes separados por GO: [(inicio, fim)] em índices do texto original."""
    limpo = mascarar(texto)
    partes, inicio = [], 0
    for m in _RE_GO.finditer(limpo):
        partes.append((inicio, m.start()))
        inicio = m.end()
    partes.append((inicio, len(texto)))
    return partes


# ---------- nomes de objeto ----------

_PARTE = r'(?:\[(?:[^\]]|\]\])+\]|"(?:[^"]|"")+"|[A-Za-z_@#][\w@$#]*)'
NOME_SQL = rf'{_PARTE}(?:\s*\.\s*{_PARTE}){{0,3}}'
_RE_PARTE = re.compile(_PARTE)


def partes_nome(bruto):
    """'[db].dbo.[X]' -> ['db', 'dbo', 'X'] (sem colchetes/aspas)."""
    lista = []
    for p in _RE_PARTE.findall(bruto):
        if p.startswith('['):
            p = p[1:-1].replace(']]', ']')
        elif p.startswith('"'):
            p = p[1:-1].replace('""', '"')
        lista.append(p)
    return lista


def normalizar_nome(bruto, esquema_padrao='dbo'):
    """'X', '[dbo].[X]', 'db.dbo.X' -> 'dbo.X'. None para temporários (#x) e variáveis (@x)."""
    p = partes_nome(bruto)
    if not p or p[-1].startswith(('#', '@')):
        return None
    if len(p) == 1:
        return f'{esquema_padrao}.{p[0]}'
    return f'{p[-2] or esquema_padrao}.{p[-1]}'


TIPO_DO_COMANDO = {'PROC': 'procedure', 'PROCEDURE': 'procedure', 'FUNCTION': 'funcao', 'VIEW': 'view',
                   'TRIGGER': 'trigger', 'TABLE': 'tabela'}
_RE_CRIA = re.compile(
    rf'\b(?:(CREATE)(?:\s+OR\s+(ALTER))?|(ALTER))\s+(PROCEDURE|PROC|FUNCTION|VIEW|TRIGGER|TABLE)\s+({NOME_SQL})', re.I)


def objetos_criados(texto):
    """CREATE/ALTER de procedure, função, view, trigger e tabela no script (fora de comentários e
    strings): [{tipo, nome, comando, lote}]. comando: 'create', 'create_or_alter' ou 'alter'.
    ALTER TABLE fica de fora: quase sempre é uma coluna nova numa tabela do ERP, não um objeto nosso."""
    limpo = mascarar(texto)
    limites = lotes(texto)
    achados = []
    for m in _RE_CRIA.finditer(limpo):
        tipo = TIPO_DO_COMANDO[m.group(4).upper()]
        comando = 'alter' if m.group(3) else ('create_or_alter' if m.group(2) else 'create')
        if tipo == 'tabela' and comando == 'alter':
            continue
        nome = normalizar_nome(m.group(5))
        if not nome:
            continue
        lote = next((k for k, (a, b) in enumerate(limites) if a <= m.start() < b), None)
        achados.append({'tipo': tipo, 'nome': nome, 'comando': comando, 'lote': lote})
    return achados


def lote_do_objeto(texto, nome):
    """Texto do lote que tem o CREATE/ALTER do objeto (para comparar com o banco), ou None."""
    alvo = nome.lower()
    for obj in objetos_criados(texto):
        if obj['nome'].lower() == alvo and obj['lote'] is not None:
            a, b = lotes(texto)[obj['lote']]
            return texto[a:b]
    return None


# ---------- jobs ----------

PROCS_JOB = ('sp_add_job', 'sp_add_jobstep', 'sp_add_jobschedule', 'sp_add_schedule', 'sp_attach_schedule',
             'sp_add_jobserver', 'sp_update_job', 'sp_update_jobstep', 'sp_update_jobschedule')
_RE_EXEC_PROC = re.compile(rf'\bEXEC(?:UTE)?\s+(?:@\w+\s*=\s*)?({NOME_SQL})', re.I)
_RE_PARAM = re.compile(r'\s*(@\w+)\s*=\s*', re.A)
_RE_NUMERO = re.compile(r'\s*([-+]?\d+)\b')
_RE_VARIAVEL = re.compile(r'\s*(@\w+)(?:\s+(?:OUTPUT|OUT)\b)?', re.I)
_RE_NULL = re.compile(r'\s*NULL\b', re.I)
_RE_HEX = re.compile(r'\s*(0x[0-9A-Fa-f]*)')
_RE_VIRGULA = re.compile(r'\s*,')
_INVALIDO = object()


class Variavel(str):
    """Valor de parâmetro que é uma variável (@jobId), não um literal."""


def _string(t, pos):
    m = re.compile(r"\s*N?'", re.I).match(t, pos)
    if not m:
        return _INVALIDO, pos
    j, partes = m.end(), []
    while j < len(t):
        if t[j] == "'":
            if j + 1 < len(t) and t[j + 1] == "'":
                partes.append("'")
                j += 2
                continue
            return ''.join(partes), j + 1
        partes.append(t[j])
        j += 1
    return _INVALIDO, pos


def _valor(t, pos):
    valor, fim = _string(t, pos)
    if valor is not _INVALIDO:
        return valor, fim
    for regex, conv in ((_RE_HEX, str), (_RE_NUMERO, int), (_RE_VARIAVEL, Variavel)):
        m = regex.match(t, pos)
        if m:
            return conv(m.group(1)), m.end()
    m = _RE_NULL.match(t, pos)
    if m:
        return None, m.end()
    return _INVALIDO, pos


def _parametros(t, pos):
    params = {}
    while True:
        m = _RE_PARAM.match(t, pos)
        if not m:
            break
        valor, fim = _valor(t, m.end())
        if valor is _INVALIDO:
            break
        params[m.group(1).lower()] = valor
        pos = fim
        v = _RE_VIRGULA.match(t, pos)
        if not v:
            break
        pos = v.end()
    return params


def chamadas_procs(texto, procs):
    """Chamadas EXEC às procedures pedidas (sem esquema/banco, minúsculas): [(proc, {param: valor})]."""
    sem_coment = mascarar(texto, strings=False)
    limpo = mascarar(texto)
    lista = []
    for m in _RE_EXEC_PROC.finditer(limpo):
        proc = (partes_nome(m.group(1)) or [''])[-1].lower()
        if proc in procs:
            lista.append((proc, _parametros(sem_coment, m.end())))
    return lista


def chamados_por_comando(comando):
    """Objetos chamados com EXEC num comando de passo T-SQL ('dbo.X'), na ordem, sem repetir."""
    vistos = []
    for m in _RE_EXEC_PROC.finditer(mascarar(comando or '')):
        p = partes_nome(m.group(1))
        if not p or p[-1].lower() in ('sp_executesql',) or p[-1].startswith(('@', '#')):
            continue
        nome = normalizar_nome(m.group(1))
        if nome and nome.lower() not in [v.lower() for v in vistos]:
            vistos.append(nome)
    return vistos


ACOES_PASSO = {1: 'termina com sucesso', 2: 'termina com falha', 3: 'vai para o próximo passo'}


def _acao_passo(acao, passo_destino):
    if acao == 4:
        return f'vai para o passo {passo_destino}' if passo_destino else 'vai para outro passo'
    return ACOES_PASSO.get(acao, f'ação {acao}')


def _int(v, padrao):
    try:
        return int(v)
    except (TypeError, ValueError):
        return padrao


def ler_job(texto, nome_esperado=None):
    """Job descrito pelo script de criação: nome, habilitado, passos, agendas e o que falta.

    Com mais de um sp_add_job no arquivo, fica o que tem o nome esperado (ou o primeiro). Cada
    passo/agenda/servidor pertence ao sp_add_job anterior a ele no arquivo (é a ordem do SSMS)."""
    jobs = []
    for proc, p in chamadas_procs(texto, PROCS_JOB):
        if proc == 'sp_add_job':
            jobs.append({'job': p, 'passos': [], 'agendas': [], 'servidor': False, 'updates': []})
        elif not jobs:
            continue
        elif proc in ('sp_add_jobstep', 'sp_update_jobstep'):
            jobs[-1]['passos'].append((proc, p))
        elif proc in ('sp_add_jobschedule', 'sp_add_schedule', 'sp_update_jobschedule'):
            jobs[-1]['agendas'].append((proc, p))
        elif proc == 'sp_attach_schedule':
            pass
        elif proc == 'sp_add_jobserver':
            jobs[-1]['servidor'] = True
        elif proc == 'sp_update_job':
            jobs[-1]['updates'].append(p)
    escolhido = None
    if nome_esperado:
        escolhido = next((j for j in jobs if str(j['job'].get('@job_name', '')).lower() == nome_esperado.lower()), None)
    escolhido = escolhido or (jobs[0] if jobs else None)
    if not escolhido:
        return {'nome': None, 'habilitado': None, 'descricao': '', 'passos': [], 'agendas': [],
                'faltando': ['criação do job (sp_add_job)', 'passos (sp_add_jobstep)', 'agenda (sp_add_jobschedule)',
                             'servidor (sp_add_jobserver)'], 'completo': False, 'varios_jobs': False}
    p = escolhido['job']
    habilitado = _int(p.get('@enabled'), 1) != 0
    for u in escolhido['updates']:
        if '@enabled' in u:
            habilitado = _int(u['@enabled'], 1) != 0
    passos = {}
    for proc, sp in escolhido['passos']:
        sid = _int(sp.get('@step_id'), len(passos) + 1)
        if proc == 'sp_add_jobstep':
            passos.setdefault(sid, {}).update({k: v for k, v in sp.items() if v is not None})
        elif sid in passos:  # sp_update_jobstep só vale para passo criado no script
            passos[sid].update({k: v for k, v in sp.items() if v is not None})
    lista_passos = []
    for sid in sorted(passos):
        sp = passos[sid]
        subsistema = str(sp.get('@subsystem') or 'TSQL')
        comando = sp.get('@command') or ''
        lista_passos.append({
            'id': sid,
            'nome': sp.get('@step_name') or f'Passo {sid}',
            'subsistema': subsistema,
            'banco': sp.get('@database_name') or 'master',
            'comando': comando if isinstance(comando, str) else '',
            'se_ok': _acao_passo(_int(sp.get('@on_success_action'), 1), sp.get('@on_success_step_id')),
            'se_falha': _acao_passo(_int(sp.get('@on_fail_action'), 2), sp.get('@on_fail_step_id')),
            'chama': chamados_por_comando(comando) if subsistema.upper() == 'TSQL' and isinstance(comando, str) else [],
        })
    agendas = []
    for proc, sp in escolhido['agendas']:
        if proc == 'sp_update_jobschedule':
            continue
        agendas.append({'nome': sp.get('@name') or sp.get('@schedule_name') or 'Agenda',
                        'habilitada': _int(sp.get('@enabled'), 1) != 0, 'texto': traduzir_agenda(sp)})
    faltando = []
    if not lista_passos:
        faltando.append('passos (sp_add_jobstep)')
    if not agendas:
        faltando.append('agenda (sp_add_jobschedule)')
    if not escolhido['servidor']:
        faltando.append('servidor (sp_add_jobserver)')
    return {'nome': p.get('@job_name'), 'habilitado': habilitado, 'descricao': p.get('@description') or '',
            'passos': lista_passos, 'agendas': agendas, 'faltando': faltando, 'completo': not faltando,
            'varios_jobs': len(jobs) > 1}


# ---------- agenda em português ----------

DIAS_SEMANA = ('domingo', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado')  # bits 1, 2, 4 ... 64


def _hora(v):
    v = _int(v, 0)
    h, m, s = v // 10000, v // 100 % 100, v % 100
    return f'{h:02d}:{m:02d}' + (f':{s:02d}' if s else '')


def _data(v):
    v = _int(v, 0)
    try:
        return date(v // 10000, v // 100 % 100, v % 100).strftime('%d/%m/%Y')
    except ValueError:
        return str(v)


def _lista(itens):
    return itens[0] if len(itens) == 1 else ', '.join(itens[:-1]) + ' e ' + itens[-1]


def _quando(p):
    tipo = _int(p.get('@freq_type'), 4)
    intervalo = _int(p.get('@freq_interval'), 1)
    recorrencia = _int(p.get('@freq_recurrence_factor'), 1)
    if tipo == 1:
        return f"Uma vez, em {_data(p.get('@active_start_date'))}"
    if tipo == 4:
        return 'Todo dia' if intervalo <= 1 else f'A cada {intervalo} dias'
    if tipo == 8:
        dias = [d for k, d in enumerate(DIAS_SEMANA) if intervalo & (1 << k)]
        if len(dias) == 7:
            texto = 'todos os dias'
        elif dias == list(DIAS_SEMANA[1:6]):
            texto = 'de segunda a sexta'
        else:
            texto = _lista(dias) if dias else 'nenhum dia marcado'
        if recorrencia <= 1:
            return 'Todo dia' if len(dias) == 7 else ('De segunda a sexta' if texto == 'de segunda a sexta' else f'Toda semana ({texto})')
        return f'A cada {recorrencia} semanas ({texto})'
    if tipo == 16:
        base = 'Todo mês' if recorrencia <= 1 else f'A cada {recorrencia} meses'
        return f'{base}, no dia {intervalo}'
    if tipo == 32:
        relativo = _int(p.get('@freq_relative_interval'), 1)
        alvos = {1: ('domingo', 'm'), 2: ('segunda-feira', 'f'), 3: ('terça-feira', 'f'), 4: ('quarta-feira', 'f'),
                 5: ('quinta-feira', 'f'), 6: ('sexta-feira', 'f'), 7: ('sábado', 'm'), 8: ('dia', 'm'),
                 9: ('dia útil', 'm'), 10: ('dia de fim de semana', 'm')}
        alvo, genero = alvos.get(intervalo, (f'dia {intervalo}', 'm'))
        ordinais = {1: ('primeiro', 'primeira'), 2: ('segundo', 'segunda'), 4: ('terceiro', 'terceira'),
                    8: ('quarto', 'quarta'), 16: ('último', 'última')}
        ordinal = ordinais.get(relativo, ('?', '?'))[genero == 'f']
        base = 'Todo mês' if recorrencia <= 1 else f'A cada {recorrencia} meses'
        return f"{base}, {'na' if genero == 'f' else 'no'} {ordinal} {alvo}"
    if tipo == 64:
        return 'Quando o SQL Server Agent inicia'
    if tipo == 128:
        return 'Quando o servidor fica ocioso'
    return f'Frequência desconhecida (@freq_type = {tipo})'


def traduzir_agenda(p):
    """Parâmetros de sp_add_jobschedule -> 'Todo dia, a cada 5 min, das 06:00 às 22:00'."""
    tipo = _int(p.get('@freq_type'), 4)
    quando = _quando(p)
    if tipo in (64, 128):
        return quando
    inicio = _int(p.get('@active_start_time'), 0)
    fim = _int(p.get('@active_end_time'), 235959)
    sub = _int(p.get('@freq_subday_type'), 1)
    n = _int(p.get('@freq_subday_interval'), 0)
    if tipo == 1 or sub in (0, 1) or n <= 0:
        horario = f'às {_hora(inicio)}'
    else:
        unidade = {2: ('segundo', 's'), 4: ('minuto', 'min'), 8: ('hora', 'h')}.get(sub, ('?', '?'))
        cada = f'a cada {unidade[0]}' if n == 1 else f'a cada {n} {unidade[1]}'
        janela = 'o dia todo' if inicio == 0 and fim >= 235959 else f'das {_hora(inicio)} às {_hora(fim)}'
        horario = f'{cada}, {janela}'
    texto = f'{quando}, {horario}'
    fim_data = _int(p.get('@active_end_date'), 99991231)
    if tipo != 1 and fim_data and fim_data < 99991231:
        texto += f', até {_data(fim_data)}'
    return texto
