"""Aba Comandos: comandos prontos (catálogo fixo deste arquivo) e o terminal livre do administrador.

- Comandos prontos: cada um com parâmetros validados aqui (número, escolha, repositório, host...). Os que
  geram algo na hora (senha, token, hash) respondem direto na tela e não vão para disco nem para a
  auditoria; os demais viram tarefa (fila "comandos") com a saída gravada como as outras.
- Terminal: PowerShell livre, como LocalSystem, só administrador, redigitando a própria senha a cada
  execução e só de um IP da rede local sem proxy no caminho (túnel/proxy não passam). Sem entrada
  (stdin fechado): o que pede digitação (Read-Host, getpass) falha em vez de travar.

Tarefas de comando guardam em meta["perfil"] o perfil mínimo para ver título e saída (app.py filtra).
"""
import base64
import ipaddress
import re
import secrets
import string

from werkzeug.security import generate_password_hash

import config
import git_ops
from acoes import powershell
from tarefas import Falha

TERMINAL_MAX = 4000
TERMINAL_TIMEOUTS = (1, 2, 5, 10)  # minutos
TIMEOUT_PADRAO = 2 * 60
# Cabeçalhos que denunciam um proxy/túnel no caminho (o remote_addr seria o do proxy, não o de quem pediu).
CABECALHOS_PROXY = ('X-Forwarded-For', 'Forwarded', 'X-Real-Ip', 'Cf-Connecting-Ip', 'True-Client-Ip')
RE_HOST = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')
SEM_AMBIGUOS = str.maketrans('', '', '0O1lI')
SIMBOLOS = '!@#$%&*-_=+?'
PREFIXO_PS = ("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n"
              "$ProgressPreference = 'SilentlyContinue'\n")


class Erro(Exception):
    pass


def secao():
    return config.secao('comandos', {'terminal': True})


# --- origem do pedido (terminal) ---
def origem_local(remote_addr, headers):
    """None se o pedido veio direto de um IP da rede local (ou da própria máquina); senão o motivo."""
    if any(headers.get(h) for h in CABECALHOS_PROXY):
        return 'O pedido passou por um proxy ou túnel. O terminal só abre direto da rede local.'
    try:
        ip = ipaddress.ip_address((remote_addr or '').split('%')[0])
    except ValueError:
        return 'Endereço de origem desconhecido.'
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    if not (ip.is_private or ip.is_loopback):
        return f'O terminal só abre da rede local (seu endereço: {ip}).'
    return None


# --- geradores (respondem na hora) ---
def gerar_senha(p):
    tamanho, simbolos = p['tamanho'], p['simbolos'] == 'sim'
    grupos = [string.ascii_uppercase.translate(SEM_AMBIGUOS), string.ascii_lowercase.translate(SEM_AMBIGUOS),
              string.digits.translate(SEM_AMBIGUOS)] + ([SIMBOLOS] if simbolos else [])
    todos = ''.join(grupos)
    while True:
        senha = ''.join(secrets.choice(todos) for _ in range(tamanho))
        if all(any(c in g for c in senha) for g in grupos):  # pelo menos um de cada grupo
            return {'valor': senha}


def gerar_token(p):
    n = int(p['bytes'])
    valor = secrets.token_hex(n) if p['formato'] == 'hex' else secrets.token_urlsafe(n)
    return {'valor': valor, 'texto': f'{n} bytes aleatórios ({len(valor)} caracteres).'}


def gerar_hash(p):
    return {'valor': generate_password_hash(p['senha']),
            'texto': "No .env, entre aspas simples (o hash tem $): CHAVE='hash'."}


# --- tarefas ---
def _script(codigo):
    """Script completo. O código vai em base64 e vira scriptblock na hora: erro de sintaxe sai como falha
    (código 1) com a mensagem, em vez de o script inteiro não abrir. Out-String -Width 250: redirecionado,
    o PowerShell formata tabelas em 120 colunas e corta com "..."."""
    b64 = base64.b64encode(codigo.encode('utf-8')).decode()
    return (PREFIXO_PS
            + f"$codigo = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}'))\n"
            + 'try { $bloco = [scriptblock]::Create($codigo) } catch {\n'
              '  $e = $_.Exception; if ($e.InnerException) { $e = $e.InnerException }; Write-Output $e.Message; exit 1 }\n'
              '& $bloco *>&1 | Out-String -Stream -Width 250\n'
              'if ($LASTEXITCODE) { exit $LASTEXITCODE }\n')


def _pasta_temp():
    return config.dados_dir() / 'comandos'


def limpar_temporarios():
    """Na subida do painel: .ps1 que ficou de uma tarefa interrompida (reinício no meio do comando)."""
    for arq in _pasta_temp().glob('*.ps1'):
        arq.unlink(missing_ok=True)


def _rodar_ps(codigo, timeout=TIMEOUT_PADRAO, mostrar=None):
    """Roda o código de um .ps1 temporário, como os scripts da pasta scripts (saída em UTF-8): com
    -EncodedCommand e saída redirecionada, o PowerShell 5.1 manda erros e progresso em CLIXML. O arquivo fica
    nos dados do painel e sai no fim."""
    def executar(ctx):
        pasta = _pasta_temp()
        pasta.mkdir(parents=True, exist_ok=True)
        arq = pasta / f'{secrets.token_hex(8)}.ps1'
        arq.write_text(_script(codigo), encoding='utf-8-sig')  # sem BOM, o PS 5.1 lê como ANSI
        try:
            codigo_saida = ctx.rodar(powershell(arq), cwd=str(config.raiz()), timeout=timeout, mostrar=mostrar or codigo)
        finally:
            arq.unlink(missing_ok=True)
        if codigo_saida != 0:
            raise Falha(f'Terminou com o código {codigo_saida}.' if codigo_saida > 0 else 'Passou do tempo limite.')
        return 'Concluído.'
    return executar


def _status(p):
    def executar(ctx):
        if ctx.rodar(powershell(config.SCRIPTS_DIR / 'status.ps1'), timeout=TIMEOUT_PADRAO) != 0:
            raise Falha('status.ps1 terminou com erro.')
        return 'Concluído.'
    return executar


def _git_status(p):
    d = config.repo_dir(p['repo'])

    def executar(ctx):
        if not d.exists():
            raise Falha(f'Pasta {d} não existe.')
        for args in (('status', '-sb'), ('log', '--oneline', '--decorate', '-8'), ('stash', 'list')):
            ctx.passo('git ' + ' '.join(args))
            if ctx.rodar(git_ops.comando(d, *args), env=git_ops.ambiente(), timeout=60,
                         mostrar=git_ops.mostrar(*args)) != 0:
                raise Falha(f"git {args[0]} falhou.")
        return 'Concluído.'
    return executar


def _testar_conexao(p):
    return _rodar_ps(f"Test-NetConnection -ComputerName '{p['host']}' -Port {p['porta']} -InformationLevel Detailed"
                     " | Format-List | Out-String -Width 200")


PS_PORTAS = r"""
$nomes = @{}; Get-Process | ForEach-Object { $nomes[$_.Id] = $_.ProcessName }
Get-NetTCPConnection -State Listen | Sort-Object LocalPort -Unique |
  Select-Object LocalAddress, LocalPort, OwningProcess, @{n='Processo'; e={ $nomes[[int]$_.OwningProcess] }} |
  Format-Table -AutoSize | Out-String -Width 200
"""
PS_PROCESSOS = r"""
Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 25 Id, ProcessName,
  @{n='Memória (MB)'; e={ [math]::Round($_.WorkingSet64 / 1MB) }}, @{n='CPU (s)'; e={ [math]::Round($_.CPU) }},
  @{n='Desde'; e={ $_.StartTime }} | Format-Table -AutoSize | Out-String -Width 200
"""
PS_VERSOES = r"""
"Windows:    " + (Get-CimInstance Win32_OperatingSystem).Caption + " " + [Environment]::OSVersion.Version
"PowerShell: " + $PSVersionTable.PSVersion
foreach ($c in 'python', 'py', 'node', 'npm', 'git') {
  $e = Get-Command $c -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($e) { ($c.PadRight(10) + ': ' + ((& $e.Source --version 2>&1) -join ' ') + '  (' + $e.Source + ')') } else { ($c.PadRight(10) + ': não encontrado no PATH') }
}
"`nDrivers ODBC (64 bits):"
Get-OdbcDriver -Platform 64-bit | Select-Object -ExpandProperty Name | ForEach-Object { "  $_" }
"""
PS_REDE = r"""
Get-NetIPConfiguration | Where-Object { $_.NetAdapter.Status -eq 'Up' } |
  Select-Object InterfaceAlias, @{n='IPv4'; e={ $_.IPv4Address.IPAddress -join ', ' }},
  @{n='Gateway'; e={ $_.IPv4DefaultGateway.NextHop -join ', ' }}, @{n='DNS'; e={ $_.DNSServer.ServerAddresses -join ', ' }} |
  Format-List | Out-String -Width 200
"""
PS_REINICIOS = r"""
$ids = 41, 1074, 6005, 6006, 6008
Get-WinEvent -FilterHashtable @{LogName='System'; Id=$ids} -MaxEvents 30 -ErrorAction SilentlyContinue |
  Select-Object TimeCreated, Id, @{n='Mensagem'; e={ ($_.Message -split "`n")[0].Trim() }} |
  Format-Table -AutoSize -Wrap | Out-String -Width 220
"41 = desligou sem aviso (queda de energia/travamento) · 1074 = reinício pedido · 6005/6006 = log iniciado/parado · 6008 = desligamento inesperado"
"""


def _ps_fixo(codigo, mostrar):
    """Script fixo do catálogo; no log aparece só o resumo (o script inteiro é ruído)."""
    return lambda p: _rodar_ps(codigo, mostrar=mostrar)


# --- catálogo ---
# Parâmetro: {nome, rotulo, tipo: numero|escolha|repo|host|senha, min/max/padrao | opcoes [(valor, rótulo)]}.
# "gerar": responde na hora (nada em disco); "tarefa": função(parametros) -> executar(ctx).
CATALOGO = [
    {'id': 'senha', 'grupo': 'Gerar', 'nome': 'Gerar senha forte', 'perfil': 'operador',
     'descricao': 'Senha aleatória sem caracteres ambíguos (0/O, 1/l/I), com maiúscula, minúscula e número.',
     'parametros': [{'nome': 'tamanho', 'rotulo': 'Tamanho', 'tipo': 'numero', 'min': 12, 'max': 64, 'padrao': 20},
                    {'nome': 'simbolos', 'rotulo': 'Símbolos', 'tipo': 'escolha', 'padrao': 'sim',
                     'opcoes': [('sim', 'Com símbolos'), ('nao', 'Só letras e números')]}],
     'gerar': gerar_senha},
    {'id': 'token', 'grupo': 'Gerar', 'nome': 'Gerar token / chave secreta', 'perfil': 'operador',
     'descricao': 'Para SECRET_KEY, WPP_PAINEL_TOKEN, WPP_BOTS_TOKEN e afins (o mesmo que secrets.token_hex(32)).',
     'parametros': [{'nome': 'bytes', 'rotulo': 'Tamanho', 'tipo': 'escolha', 'padrao': '32',
                     'opcoes': [('16', '16 bytes'), ('32', '32 bytes'), ('48', '48 bytes'), ('64', '64 bytes')]},
                    {'nome': 'formato', 'rotulo': 'Formato', 'tipo': 'escolha', 'padrao': 'hex',
                     'opcoes': [('hex', 'Hexadecimal'), ('urlsafe', 'Base64 (URL)')]}],
     'gerar': gerar_token},
    {'id': 'hash-senha', 'grupo': 'Gerar', 'nome': 'Hash de uma senha', 'perfil': 'operador',
     'descricao': 'Hash do werkzeug (o mesmo do painel e dos sistemas Flask) para gravar no .env no lugar da senha.',
     'parametros': [{'nome': 'senha', 'rotulo': 'Senha', 'tipo': 'senha'}],
     'gerar': gerar_hash},
    {'id': 'status', 'grupo': 'Diagnóstico', 'nome': 'Estado dos serviços (status.ps1)', 'perfil': 'operador',
     'descricao': 'O mesmo status.ps1 da pasta scripts: serviço, modo, porta e PID de cada sistema.',
     'parametros': [], 'tarefa': _status},
    {'id': 'git-status', 'grupo': 'Diagnóstico', 'nome': 'Git: estado de um repositório', 'perfil': 'operador',
     'descricao': 'git status, últimos 8 commits e stash do clone no servidor (alterações feitas à mão aparecem aqui).',
     'parametros': [{'nome': 'repo', 'rotulo': 'Repositório', 'tipo': 'repo'}], 'tarefa': _git_status},
    {'id': 'testar-conexao', 'grupo': 'Diagnóstico', 'nome': 'Testar conexão (host e porta)', 'perfil': 'operador',
     'descricao': 'Test-NetConnection: confere se o servidor alcança um host:porta (ex.: SQL Server na 1433).',
     'parametros': [{'nome': 'host', 'rotulo': 'Host ou IP', 'tipo': 'host'},
                    {'nome': 'porta', 'rotulo': 'Porta', 'tipo': 'numero', 'min': 1, 'max': 65535, 'padrao': 1433}],
     'tarefa': _testar_conexao},
    {'id': 'portas', 'grupo': 'Diagnóstico', 'nome': 'Portas abertas', 'perfil': 'operador',
     'descricao': 'Quem está escutando em cada porta TCP (útil para "porta já em uso").',
     'parametros': [], 'tarefa': _ps_fixo(PS_PORTAS, 'Get-NetTCPConnection -State Listen')},
    {'id': 'processos', 'grupo': 'Diagnóstico', 'nome': 'Processos que mais usam memória', 'perfil': 'operador',
     'descricao': 'Os 25 processos com mais memória, com CPU acumulada e desde quando rodam.',
     'parametros': [], 'tarefa': _ps_fixo(PS_PROCESSOS, 'Get-Process | Sort-Object WorkingSet64 -Descending')},
    {'id': 'reinicios', 'grupo': 'Diagnóstico', 'nome': 'Últimos reinícios e quedas do Windows', 'perfil': 'operador',
     'descricao': 'Eventos 41/1074/6005/6006/6008 do log System: reinício pedido x queda de energia/travamento.',
     'parametros': [], 'tarefa': _ps_fixo(PS_REINICIOS, 'Get-WinEvent System 41/1074/6005/6006/6008')},
    {'id': 'versoes', 'grupo': 'Diagnóstico', 'nome': 'Versões instaladas', 'perfil': 'operador',
     'descricao': 'Windows, PowerShell, Python, Node, Git e drivers ODBC (para conferir o DB_DRIVER).',
     'parametros': [], 'tarefa': _ps_fixo(PS_VERSOES, 'versões de Windows, PowerShell, Python, Node, Git e drivers ODBC')},
    {'id': 'rede', 'grupo': 'Diagnóstico', 'nome': 'Rede do servidor', 'perfil': 'operador',
     'descricao': 'IP, gateway e DNS de cada placa de rede ligada.',
     'parametros': [], 'tarefa': _ps_fixo(PS_REDE, 'Get-NetIPConfiguration')},
]
_POR_ID = {c['id']: c for c in CATALOGO}


def obter(cid):
    return _POR_ID.get(cid)


def _opcoes(par):
    if par['tipo'] == 'repo':
        return [(r, r) for r in config.repos()]
    return par.get('opcoes') or []


def publico():
    """Catálogo para a tela (sem as funções)."""
    lista = []
    for c in CATALOGO:
        pars = []
        for par in c['parametros']:
            item = {k: par[k] for k in ('nome', 'rotulo', 'tipo', 'min', 'max', 'padrao') if k in par}
            if par['tipo'] in ('escolha', 'repo'):
                item['opcoes'] = [{'valor': v, 'rotulo': r} for v, r in _opcoes(par)]
            pars.append(item)
        lista.append({'id': c['id'], 'grupo': c['grupo'], 'nome': c['nome'], 'descricao': c['descricao'],
                      'perfil': c['perfil'], 'instantaneo': 'gerar' in c, 'parametros': pars})
    return lista


def validar(c, recebidos):
    """Parâmetros limpos do comando, ou Erro com a mensagem para a tela."""
    recebidos = recebidos if isinstance(recebidos, dict) else {}
    limpos = {}
    for par in c['parametros']:
        nome, rotulo, v = par['nome'], par['rotulo'], recebidos.get(par['nome'])
        if v in (None, '') and 'padrao' in par:
            v = par['padrao']
        if par['tipo'] == 'numero':
            try:
                v = int(str(v).strip())
            except ValueError:
                raise Erro(f'{rotulo}: informe um número.') from None
            if not par['min'] <= v <= par['max']:
                raise Erro(f"{rotulo}: entre {par['min']} e {par['max']}.")
        elif par['tipo'] in ('escolha', 'repo'):
            v = str(v or '')
            if v not in {o for o, _ in _opcoes(par)}:
                raise Erro(f'{rotulo}: escolha uma opção da lista.')
        elif par['tipo'] == 'host':
            v = str(v or '').strip()
            if not RE_HOST.match(v):
                raise Erro(f'{rotulo}: nome ou IP inválido (só letras, números, ponto e hífen).')
        elif par['tipo'] == 'senha':
            v = str(v or '')
            if not 1 <= len(v) <= 200:
                raise Erro(f'{rotulo}: de 1 a 200 caracteres.')
        limpos[nome] = v
    return limpos


def resumo_auditoria(c, limpos):
    """Parâmetros para a auditoria, sem os secretos."""
    partes = [f'comando={c["id"]}']
    partes += [f'{p["nome"]}={limpos[p["nome"]]}' for p in c['parametros'] if p['tipo'] != 'senha']
    return ' '.join(partes)


def titulo(c, limpos):
    extra = ', '.join(str(limpos[p['nome']]) for p in c['parametros'] if p['tipo'] != 'senha')
    return f"Comando: {c['nome']}" + (f' ({extra})' if extra else '')


# --- terminal ---
def validar_terminal(texto, minutos):
    texto = (texto or '').replace('\r\n', '\n').strip()
    if not texto:
        raise Erro('Escreva o comando.')
    if len(texto) > TERMINAL_MAX:
        raise Erro(f'Comando grande demais (até {TERMINAL_MAX} caracteres).')
    try:
        minutos = int(minutos)
    except (TypeError, ValueError):
        minutos = TERMINAL_TIMEOUTS[1]
    if minutos not in TERMINAL_TIMEOUTS:
        raise Erro('Tempo limite inválido.')
    return texto, minutos


def terminal(texto, minutos):
    return _rodar_ps(texto, timeout=minutos * 60)


def titulo_terminal(texto):
    linha = texto.split('\n', 1)[0]
    return 'Terminal: ' + (linha[:70] + '…' if len(linha) > 70 or '\n' in texto else linha)
