<#
.SYNOPSIS
  Prepara um sistema de servicos.json e o instala como serviço do Windows (WinSW).

.DESCRIPTION
  1. Usa o clone em C:\Servicos\apps\<repo> (clona do GitHub se não existir).
  2. Copia do legado (Desktop\Programas) os arquivos listados em "copiar" (.env, bancos .db,
     uploads...), sem sobrescrever o que já existe, a não ser com -AtualizarDados. Sistemas com
     "config_comum" não recebem .env nem credenciais.json se C:\Servicos\apps\config-comum.env existir.
  3. Instala dependências: venv + pip (Python) ou npm (Node).
  4. Gera o XML do WinSW, (re)instala o serviço "empresa-<id>", inicia e confere se subiu.

  Modo "teste" usa porta_teste e env_teste (ex.: DRY_RUN=1 nos bots), para rodar em paralelo
  com o .bat atual. Modo "producao" usa a porta oficial.

  -Instancia homologacao (usado pelo painel, "Testar versão nova"): instala um SEGUNDO serviço,
  empresa-<id>-teste, a partir da cópia C:\Servicos\apps-teste\<repo> (git worktree criado pelo
  painel, com os dados já copiados da produção), na porta_teste com env_teste, início Manual e logs em
  C:\Servicos\logs\<id>-teste. Não mexe no serviço de produção nem copia nada do legado.

  -NaoIniciar (usado pelo painel ao atualizar/voltar um sistema que estava parado de propósito):
  reinstala o serviço, mas não o inicia nem confere a porta.

.EXAMPLE
  .\preparar-servico.ps1 -Id cadastro-nf -Modo teste
.EXAMPLE
  .\preparar-servico.ps1 -Id cadastro-nf -Modo producao -SemDependencias
.EXAMPLE
  .\preparar-servico.ps1 -Id rota-frontend -Modo producao -SomenteDependencias   # só build, não mexe no serviço
.EXAMPLE
  .\preparar-servico.ps1 -Id cadastro-nf -Instancia homologacao   # versão nova em paralelo (pelo painel)
#>
param(
    [Parameter(Mandatory = $true)][string]$Id,
    [ValidateSet('teste', 'producao')][string]$Modo = 'teste',
    [switch]$AtualizarDados,
    [switch]$SemDependencias,
    [switch]$SomenteDependencias,
    [ValidateSet('producao', 'homologacao')][string]$Instancia = 'producao',
    [switch]$NaoIniciar
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$infra = Split-Path $PSScriptRoot -Parent
$cfg = Get-Content (Join-Path $infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$srv = $cfg.servidor
$s = $cfg.servicos | Where-Object { $_.id -eq $Id }
if (-not $s) { throw "Serviço '$Id' não existe em servicos.json" }

function Passo([string]$texto) { Write-Host "==> $texto" -ForegroundColor Cyan }

function Nativo([string]$exe, [string[]]$argumentos) {
    # Executa um programa externo e falha se o código de saída não for 0.
    $anterior = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $exe @argumentos
    $codigo = $LASTEXITCODE
    $ErrorActionPreference = $anterior
    if ($codigo -ne 0) { throw "Falhou ($codigo): $exe $($argumentos -join ' ')" }
}

function Propriedades($objeto) {
    if ($null -eq $objeto) { return @() }
    return $objeto.PSObject.Properties
}

$homolog = $Instancia -eq 'homologacao'
if ($homolog) {
    if ($s.painel -or $s.caminho) { throw "$Id não pode ser homologado em paralelo (é o próprio painel)." }
    $Modo = 'teste'  # porta_teste, env_teste e build_env_teste
}
# "caminho" = código fora de apps\ (o painel roda de dentro da própria infra).
$repoDir = if ($homolog) { Join-Path $srv.raiz "apps-teste\$($s.repo)" } elseif ($s.caminho) { $s.caminho } else { Join-Path $srv.raiz "apps\$($s.repo)" }
$workDir = if ($s.subdir) { Join-Path $repoDir $s.subdir } else { $repoDir }
$porta = if ($Modo -eq 'teste') { $s.porta_teste } else { $s.porta }
$sufixo = if ($homolog) { '-teste' } else { '' }
$svcId = "empresa-$($s.id)$sufixo"
$svcDir = Join-Path $srv.raiz "servicos\$($s.id)$sufixo"
$logDir = Join-Path $srv.raiz "logs\$($s.id)$sufixo"
if ($homolog -and $s.porta -and -not $porta) { throw "$Id não tem porta_teste no servicos.json." }

# --- 1. Código ---
if ($homolog -and -not (Test-Path (Join-Path $repoDir '.git'))) {
    throw "Cópia de teste não encontrada em $repoDir (ela é criada pelo painel: Testar versão nova)."
}
if (-not (Test-Path $repoDir)) {
    Passo "Clonando $($s.repo)"
    Nativo 'git' @('clone', "$($srv.github)/$($s.repo).git", $repoDir)
}
if (-not (Test-Path $workDir)) { throw "Pasta de trabalho não encontrada: $workDir" }

# --- 2. Dados do legado ---
$legado = if ($s.legado -and -not $homolog) { Join-Path $srv.legado $s.legado } else { $null }
# Sistema com "config_comum" e C:\Servicos\apps\config-comum.env já criado: o .env e o credenciais.json do
# legado NÃO são copiados. O .env completo do legado ganharia do config-comum.env (precedência do
# configuracao.py) e uma troca central deixaria de pegar. Sem o config-comum.env, copia como antes.
$comum = Join-Path $srv.raiz 'apps\config-comum.env'
$usaComum = $s.config_comum -and (Test-Path $comum)
foreach ($item in $(if ($legado) { $s.copiar } else { @() })) {
    if ($usaComum -and @('.env', 'credenciais.json') -contains $item) {
        Write-Host "    $item do legado não copiado: $($s.id) usa $comum" -ForegroundColor DarkGray
        continue
    }
    $origem = Join-Path $legado $item
    $destino = Join-Path $workDir $item
    if (-not (Test-Path $origem)) { Write-Warning "Não existe no legado: $origem"; continue }
    if ((Test-Path $destino) -and -not $AtualizarDados) { continue }
    Passo "Copiando $item do legado"
    if ((Get-Item $origem).PSIsContainer) {
        New-Item -ItemType Directory -Force $destino | Out-Null
        Copy-Item (Join-Path $origem '*') $destino -Recurse -Force
    } else {
        Copy-Item $origem $destino -Force
    }
}

# --- 3. Dependências ---
if ($s.tipo -eq 'python') {
    $venv = Join-Path $repoDir '.venv'
    $exe = Join-Path $venv 'Scripts\python.exe'
    if (-not $SemDependencias) {
        if (-not (Test-Path $exe)) {
            Passo "Criando venv em $venv"
            Nativo $srv.python @('-m', 'venv', $venv)
        }
        Passo 'Instalando pacotes Python'
        $pacotes = @()
        foreach ($p in $s.pip) { $pacotes += ($p -split ' ') }
        Push-Location $workDir
        try {
            Nativo $exe (@('-m', 'pip', 'install', '--disable-pip-version-check', '-q') + $pacotes + @('-c', (Join-Path $infra 'constraints.txt')))
        } finally { Pop-Location }
    }
} elseif ($s.tipo -eq 'node') {
    $exe = $srv.node
    if (-not $SemDependencias) {
        $buildEnv = if ($Modo -eq 'teste') { $s.build_env_teste } else { $s.build_env }
        Push-Location $workDir
        try {
            foreach ($p in (Propriedades $buildEnv)) { Set-Item "env:$($p.Name)" $p.Value }
            foreach ($cmd in $s.npm) {
                Passo "npm $cmd"
                Nativo $srv.npm ($cmd -split ' ')
            }
        } finally {
            foreach ($p in (Propriedades $buildEnv)) { Remove-Item "env:$($p.Name)" -ErrorAction SilentlyContinue }
            Pop-Location
        }
    }
} else {
    throw "Tipo desconhecido: $($s.tipo)"
}
if ($SomenteDependencias) { Passo 'Dependências prontas (serviço não alterado).'; exit 0 }

# --- 4. Serviço (WinSW) ---
$variaveis = [ordered]@{ PYTHONUTF8 = '1'; PYTHONUNBUFFERED = '1'; PYTHONIOENCODING = 'utf-8' }
if ($porta) { $variaveis['PORT'] = "$porta" }
foreach ($p in (Propriedades $s.env)) { $variaveis[$p.Name] = $p.Value }
if ($Modo -eq 'teste') { foreach ($p in (Propriedades $s.env_teste)) { $variaveis[$p.Name] = $p.Value } }
# A cópia de teste fica fora de apps\: o configuracao.py não acharia o config-comum.env subindo as pastas.
if ($homolog -and $s.config_comum -and (Test-Path $comum)) { $variaveis['CONFIG_COMUM_ENV'] = $comum }

$esc = { param($v) [System.Security.SecurityElement]::Escape([string]$v) }
$envXml = ($variaveis.Keys | ForEach-Object { "  <env name=`"$_`" value=`"$(& $esc $variaveis[$_])`"/>" }) -join "`r`n"
$argumentos = $s.comando -replace '\{PORTA\}', "$porta"
$rotulo = if ($homolog) { " [HOMOLOGAÇÃO$(if ($porta) { " porta $porta" } else { ' DRY_RUN' })]" } elseif ($Modo -eq 'teste') { " [TESTE porta $porta]" } else { '' }
# Homologação não volta sozinha no boot das 05:00 (é um teste; o painel mostra que ficou parada).
$inicio = if ($homolog) { 'Manual' } else { 'Automatic' }

$xml = @"
<service>
  <id>$svcId</id>
  <name>Empresa - $(& $esc $s.nome)$rotulo</name>
  <description>Gerado por painel-servidor/scripts/preparar-servico.ps1 ($Modo$(if ($homolog) { ', homologação' })). Não editar à mão.</description>
  <executable>$(& $esc $exe)</executable>
  <arguments>$(& $esc $argumentos)</arguments>
  <workingdirectory>$(& $esc $workDir)</workingdirectory>
$envXml
  <startmode>$inicio</startmode>
  <onfailure action="restart" delay="10 sec"/>
  <onfailure action="restart" delay="30 sec"/>
  <onfailure action="restart" delay="60 sec"/>
  <resetfailure>1 hour</resetfailure>
  <stoptimeout>15 sec</stoptimeout>
  <logpath>$(& $esc $logDir)</logpath>
  <log mode="roll-by-size">
    <sizeThreshold>10240</sizeThreshold>
    <keepFiles>8</keepFiles>
  </log>
</service>
"@

New-Item -ItemType Directory -Force $svcDir, $logDir | Out-Null
$wrapper = Join-Path $svcDir "$svcId.exe"

# O .exe do WinSW é o próprio processo do serviço: parar e desinstalar antes de sobrescrevê-lo.
if (Get-Service $svcId -ErrorAction SilentlyContinue) {
    Passo "Removendo instalação anterior de $svcId"
    & $wrapper stop | Out-Null
    & $wrapper uninstall | Out-Null
    for ($i = 0; $i -lt 15 -and (Get-Service $svcId -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Seconds 1 }
}
# Mesmo com o serviço removido, o processo do WinSW pode levar alguns segundos para sair.
for ($i = 0; $i -lt 30; $i++) {
    $vivos = @(Get-CimInstance Win32_Process -Filter "Name='$svcId.exe'")
    if ($vivos.Count -eq 0) { break }
    if ($i -eq 20) { $vivos | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }
    Start-Sleep -Seconds 1
}
$winsw = Join-Path $srv.raiz 'bin\WinSW-x64.exe'
# O .exe só é copiado se faltar ou mudar: logo após parar o serviço, o antivírus pode segurá-lo por alguns segundos.
if (-not (Test-Path $wrapper) -or (Get-FileHash $wrapper).Hash -ne (Get-FileHash $winsw).Hash) {
    for ($i = 1; ; $i++) {
        try { Copy-Item $winsw $wrapper -Force; break }
        catch { if ($i -ge 10) { throw }; Start-Sleep -Seconds 3 }
    }
}
[System.IO.File]::WriteAllText((Join-Path $svcDir "$svcId.xml"), $xml, (New-Object System.Text.UTF8Encoding $false))

if ($NaoIniciar) {
    Passo "Instalando $svcId ($(if ($homolog) { 'homologação' } else { $Modo })), sem iniciar"
    Nativo $wrapper @('install')
    Write-Host "OK: $svcId instalado e mantido parado (-NaoIniciar)" -ForegroundColor Green
    exit 0
}
Passo "Instalando e iniciando $svcId ($(if ($homolog) { 'homologação' } else { $Modo }))"
Nativo $wrapper @('install')
Nativo $wrapper @('start')

# --- 5. Conferência ---
function PortaAberta([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $c.Connect('127.0.0.1', $p); return $true } catch { return $false } finally { $c.Close() }
}
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 2
    $estado = (Get-Service $svcId).Status
    if ($estado -ne 'Running') { continue }
    if (-not $porta) { if ($i -ge 7) { $ok = $true; break } else { continue } }
    if (PortaAberta $porta) { $ok = $true; break }
}
if ($ok) {
    Write-Host "OK: $svcId rodando$(if ($porta) { " na porta $porta" })" -ForegroundColor Green
    exit 0
} else {
    Write-Host "ATENÇÃO: $svcId não respondeu. Últimas linhas do log:" -ForegroundColor Red
    Get-ChildItem $logDir -Filter '*.log' | Sort-Object LastWriteTime -Descending | Select-Object -First 2 |
        ForEach-Object { Write-Host "--- $($_.Name)"; Get-Content $_.FullName -Tail 25 }
    exit 1
}
