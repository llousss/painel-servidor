<#
.SYNOPSIS
  Configuração do servidor como código: confere (padrão) ou aplica (-Aplicar) o que hoje foi feito à mão.

.DESCRIPTION
  Sem parâmetros só CONFERE e não muda nada (é o que o painel roda toda semana e no botão "Conferir").
  Itens:
    1. Ferramentas: pastas de C:\Servicos, Python, Node/npm, WinSW (caminhos do servicos.json).
    2. Permissões: C:\Servicos sem herança, só Administradores (total), SISTEMA (total) e Usuários
       (leitura); config-comum.env, credenciais*.json e o .env do painel só Administradores e SISTEMA.
    3. Tarefa agendada "Reinicio05AM" (reinício diário no horário de servidor.reinicio_diario).
       A definição atual é exportada para C:\Servicos\painel\estado\Reinicio05AM.xml a cada conferência.
    4. Serviços empresa-<id> de todos os sistemas do servicos.json (instalados e automáticos) e
       serviços de homologação (empresa-<id>-teste) esquecidos.
    5. Regras do Firewall do Windows (grupo "Empresa") para as portas do servicos.json e as extras de
       servidor.firewall_portas_extras. O script NUNCA liga nem desliga o firewall (Fase 3 é decisão do
       Carla); com o firewall desligado, regra faltando é só aviso.
    6. Espaço em disco.

  Resultado de cada item: OK, AVISO, DIFERENTE (precisa de -Aplicar) ou APLICADO.
  Código de saída: 0 = tudo conforme (ou aplicado), 2 = há DIFERENTE, 1 = erro.

.EXAMPLE
  .\configurar-servidor.ps1                       # só confere
.EXAMPLE
  .\configurar-servidor.ps1 -Aplicar              # corrige permissões, cria a tarefa e as regras que faltam
.EXAMPLE
  .\configurar-servidor.ps1 -Aplicar -Recriar     # também recria a tarefa Reinicio05AM se estiver diferente
#>
param(
    [switch]$Aplicar,
    [switch]$Recriar
)

$ErrorActionPreference = 'Stop'
$infra = Split-Path $PSScriptRoot -Parent
$cfg = Get-Content (Join-Path $infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$srv = $cfg.servidor
$raiz = $srv.raiz
$script:diferentes = 0
$script:falhas = 0

function Linha([string]$estado, [string]$texto) {
    $cor = @{ 'OK' = 'Green'; 'AVISO' = 'Yellow'; 'DIFERENTE' = 'Red'; 'APLICADO' = 'Cyan'; 'ERRO' = 'Red' }[$estado]
    Write-Host ("[{0,-9}] {1}" -f $estado, $texto) -ForegroundColor $cor
    if ($estado -eq 'DIFERENTE') { $script:diferentes++ }
    if ($estado -eq 'ERRO') { $script:falhas++ }
}
function Secao([string]$titulo) { Write-Host ''; Write-Host "==> $titulo" -ForegroundColor Cyan }

if ($Aplicar) {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $admin = (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin -and $id.User.Value -ne 'S-1-5-18') { throw 'Para -Aplicar, rode o PowerShell como Administrador.' }
}

# SIDs (nomes mudam com o idioma do Windows): Administradores, SISTEMA, Usuários.
$SID_ADMIN = 'S-1-5-32-544'; $SID_SISTEMA = 'S-1-5-18'; $SID_USUARIOS = 'S-1-5-32-545'

# --- 1. Ferramentas ---
Secao 'Ferramentas e pastas'
foreach ($p in @($raiz, (Join-Path $raiz 'apps'), (Join-Path $raiz 'servicos'), (Join-Path $raiz 'logs'), (Join-Path $raiz 'bin\WinSW-x64.exe'), $srv.python, $srv.node, $srv.npm)) {
    if (-not $p) { continue }
    if (Test-Path $p) { Linha 'OK' $p } else { Linha 'AVISO' "não encontrado: $p" }
}
$politica = Get-ExecutionPolicy -Scope LocalMachine
Linha 'OK' "ExecutionPolicy (máquina): $politica (o painel sempre chama os scripts com -ExecutionPolicy Bypass)"

# --- 2. Permissões ---
function Regras($caminho) {
    $acl = Get-Acl $caminho
    $regras = @()
    foreach ($r in $acl.Access) {
        try { $sid = $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { $sid = $r.IdentityReference.Value }
        $regras += [pscustomobject]@{ Sid = $sid; Nome = $r.IdentityReference.Value; Direitos = $r.FileSystemRights; Tipo = $r.AccessControlType }
    }
    return [pscustomobject]@{ Protegido = $acl.AreAccessRulesProtected; Regras = $regras }
}

function TemDireito($regras, [string]$sid, [string]$direito) {
    foreach ($r in $regras) {
        if ($r.Sid -eq $sid -and $r.Tipo -eq 'Allow' -and (($r.Direitos -band [Security.AccessControl.FileSystemRights]$direito) -eq [Security.AccessControl.FileSystemRights]$direito)) { return $true }
    }
    return $false
}

function ConferirAcl([string]$caminho, [string[]]$permitidos, [string]$descricao, [string[]]$icaclsArgs) {
    if (-not (Test-Path $caminho)) { Linha 'AVISO' "$descricao não existe: $caminho"; return }
    $a = Regras $caminho
    $extras = @($a.Regras | Where-Object { $permitidos -notcontains $_.Sid -and $_.Tipo -eq 'Allow' } | ForEach-Object { $_.Nome } | Select-Object -Unique)
    $faltaAdmin = -not (TemDireito $a.Regras $SID_ADMIN 'FullControl')
    $faltaSistema = -not (TemDireito $a.Regras $SID_SISTEMA 'FullControl')
    $problemas = @()
    if (-not $a.Protegido) { $problemas += 'herda permissões da pasta de cima' }
    if ($faltaAdmin) { $problemas += 'Administradores sem controle total' }
    if ($faltaSistema) { $problemas += 'SISTEMA sem controle total' }
    if ($extras.Count) { $problemas += "acesso também para: $($extras -join ', ')" }
    if (-not $problemas.Count) { Linha 'OK' "$descricao ($caminho)"; return }
    if ($Aplicar) {
        & icacls.exe $caminho @icaclsArgs | Out-Null
        if ($LASTEXITCODE -ne 0) { Linha 'ERRO' "icacls falhou em $caminho ($LASTEXITCODE)"; return }
        foreach ($sid in @($a.Regras | Where-Object { $permitidos -notcontains $_.Sid } | ForEach-Object { $_.Sid } | Select-Object -Unique)) {
            if ($sid -like 'S-1-*') { & icacls.exe $caminho /remove:g "*$sid" | Out-Null }
        }
        Linha 'APLICADO' "$descricao ($caminho): $($problemas -join '; ')"
    } else {
        Linha 'DIFERENTE' "$descricao ($caminho): $($problemas -join '; ')"
    }
}

Secao 'Permissões'
ConferirAcl $raiz @($SID_ADMIN, $SID_SISTEMA, $SID_USUARIOS) 'C:\Servicos: Administradores e SISTEMA total, Usuários leitura' `
    @('/inheritance:r', '/grant:r', "*${SID_ADMIN}:(OI)(CI)F", "*${SID_SISTEMA}:(OI)(CI)F", "*${SID_USUARIOS}:(OI)(CI)RX")
$sensiveis = @((Join-Path $raiz 'apps\config-comum.env'), (Join-Path $infra 'painel\.env'))
$sensiveis += @(Get-ChildItem (Join-Path $raiz 'apps') -Filter 'credenciais*.json' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
foreach ($f in $sensiveis) {
    ConferirAcl $f @($SID_ADMIN, $SID_SISTEMA) 'Arquivo de senhas só para Administradores e SISTEMA' `
        @('/inheritance:r', '/grant:r', "*${SID_ADMIN}:F", "*${SID_SISTEMA}:F")
}

# --- 3. Reinício diário ---
Secao "Tarefa agendada Reinicio05AM ($($srv.reinicio_diario))"
$hora = if ($srv.reinicio_diario) { $srv.reinicio_diario } else { '05:00' }
$tarefa = Get-ScheduledTask -TaskName 'Reinicio05AM' -ErrorAction SilentlyContinue
function NovaTarefa {
    $acao = New-ScheduledTaskAction -Execute 'shutdown.exe' -Argument '/r /f /t 60 /c "Reinicio diario agendado (painel-servidor)"'
    $gatilho = New-ScheduledTaskTrigger -Daily -At $hora
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $ajustes = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
    $ajustes.StartWhenAvailable = $false  # se a hora passou com a máquina desligada, não reinicia depois
    Register-ScheduledTask -TaskName 'Reinicio05AM' -Action $acao -Trigger $gatilho -Principal $principal -Settings $ajustes `
        -Description "Reinício diário do servidor às $hora. Gerado por painel-servidor/scripts/configurar-servidor.ps1." -Force | Out-Null
}
if (-not $tarefa) {
    if ($Aplicar) { NovaTarefa; Linha 'APLICADO' "tarefa Reinicio05AM criada (todo dia às $hora, shutdown /r como SISTEMA)" }
    else { Linha 'DIFERENTE' 'tarefa Reinicio05AM não existe' }
} else {
    $estado = Join-Path $raiz 'painel\estado'
    New-Item -ItemType Directory -Force $estado | Out-Null
    try { Export-ScheduledTask -TaskName 'Reinicio05AM' | Set-Content (Join-Path $estado 'Reinicio05AM.xml') -Encoding UTF8 } catch { }
    $dif = @()
    $diario = @($tarefa.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' -and $_.Enabled })
    if (-not $diario.Count) { $dif += 'sem gatilho diário ativo' }
    elseif (-not ($diario | Where-Object { $_.StartBoundary -match "T$($hora):00" })) { $dif += "gatilho não é às $hora ($($diario[0].StartBoundary))" }
    $acoes = @($tarefa.Actions | Where-Object { $_.Execute -match 'shutdown' -and $_.Arguments -match '/r' })
    if (-not $acoes.Count) { $dif += "ação não é 'shutdown /r' ($(($tarefa.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join '; '))" }
    if ($tarefa.State -eq 'Disabled') { $dif += 'tarefa desativada' }
    if (-not $dif.Count) { Linha 'OK' "Reinicio05AM: todo dia às $hora, $($acoes[0].Execute) $($acoes[0].Arguments) (como $($tarefa.Principal.UserId))" }
    elseif ($Aplicar -and $Recriar) { NovaTarefa; Linha 'APLICADO' "Reinicio05AM recriada (estava: $($dif -join '; '))" }
    else { Linha 'DIFERENTE' "Reinicio05AM: $($dif -join '; ')$(if ($Aplicar) { ' — use -Recriar para substituir' })" }
}

# --- 4. Serviços ---
Secao 'Serviços empresa-*'
foreach ($s in $cfg.servicos) {
    $nome = "empresa-$($s.id)"
    $svc = Get-Service $nome -ErrorAction SilentlyContinue
    if (-not $svc) { Linha 'AVISO' "$nome não está instalado (preparar-servico.ps1 -Id $($s.id))"; continue }
    if ($svc.StartType -ne 'Automatic') { Linha 'AVISO' "$nome com início '$($svc.StartType)' (esperado: Automatic)"; continue }
    Linha 'OK' "$nome ($($svc.Status))"
}
foreach ($svc in @(Get-Service 'empresa-*-teste' -ErrorAction SilentlyContinue)) {
    Linha 'AVISO' "$($svc.Name) (homologação) ainda instalado ($($svc.Status)): publique ou descarte pelo painel"
}

# --- 5. Firewall ---
Secao 'Firewall do Windows (regras do grupo Empresa)'
$perfis = @(Get-NetFirewallProfile)
$ligado = @($perfis | Where-Object { $_.Enabled })
Linha 'OK' ("perfis: " + (($perfis | ForEach-Object { "$($_.Name) $(if ($_.Enabled) { 'ligado' } else { 'desligado' })" }) -join ', ') + ' (o script não muda isso)')
$portas = New-Object System.Collections.ArrayList
foreach ($s in $cfg.servicos) {
    foreach ($p in @($s.porta, $s.porta_teste)) { if ($p -and -not $portas.Contains([int]$p)) { [void]$portas.Add([int]$p) } }
}
foreach ($p in @($srv.firewall_portas_extras)) { if ($p -and -not $portas.Contains([int]$p)) { [void]$portas.Add([int]$p) } }
$existentes = @{}
foreach ($r in @(Get-NetFirewallRule -Group 'Empresa' -ErrorAction SilentlyContinue)) {
    foreach ($f in @($r | Get-NetFirewallPortFilter)) { $existentes["$($f.LocalPort)"] = $r.Enabled }
}
$faltam = @($portas | Sort-Object | Where-Object { -not $existentes.ContainsKey("$_") })
if (-not $faltam.Count) { Linha 'OK' "regras de entrada para $($portas.Count) porta(s)" }
elseif ($Aplicar) {
    foreach ($p in $faltam) {
        New-NetFirewallRule -DisplayName "Empresa TCP $p" -Group 'Empresa' -Direction Inbound -Protocol TCP -LocalPort $p `
            -Action Allow -Profile Any -Description 'painel-servidor/scripts/configurar-servidor.ps1' | Out-Null
    }
    Linha 'APLICADO' "regras criadas para: $($faltam -join ', ')"
} elseif ($ligado.Count) {
    Linha 'DIFERENTE' "firewall ligado e faltam regras para: $($faltam -join ', ') (essas portas estão bloqueadas)"
} else {
    Linha 'AVISO' "faltam regras para: $($faltam -join ', ') (firewall desligado: preparar antes da Fase 3 com -Aplicar)"
}

# --- 6. Disco ---
Secao 'Disco'
$letra = (Split-Path $raiz -Qualifier).TrimEnd(':')
$d = Get-PSDrive $letra
$livre = [math]::Round($d.Free / 1GB, 1)
$minimo = 10
if ($cfg.alertas -and $cfg.alertas.disco_min_gb) { $minimo = $cfg.alertas.disco_min_gb }
if ($livre -lt $minimo) { Linha 'AVISO' "$($letra): $livre GB livres (mínimo $minimo GB)" } else { Linha 'OK' "$($letra): $livre GB livres" }

Write-Host ''
if ($script:falhas) { Write-Host "$($script:falhas) erro(s)." -ForegroundColor Red; exit 1 }
if ($script:diferentes) {
    Write-Host "$($script:diferentes) item(ns) diferente(s) do esperado. Para corrigir: .\configurar-servidor.ps1 -Aplicar (como Administrador)." -ForegroundColor Red
    exit 2
}
Write-Host 'Servidor conforme o esperado.' -ForegroundColor Green
exit 0
