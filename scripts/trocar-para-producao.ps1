<#
.SYNOPSIS
  Troca um sistema do .bat antigo para o serviço WinSW na porta oficial.

.DESCRIPTION
  Pré-requisito: o serviço já validado em modo teste (preparar-servico.ps1 -Modo teste).
  1. Se o sistema tem build que muda por ambiente (ex.: Rota frontend), faz o build de
     produção antes de parar o antigo, para a parada ser só de segundos.
  2. Tira o .bat da pasta Inicializar (vai para C:\Servicos\legado-startup) e encerra o
     processo antigo (cmd do .bat e filhos).
  3. Copia do legado os arquivos de "copiar_na_troca" (estado mais recente: bancos .db,
     cache JSON dos bots), sobrescrevendo a cópia de teste.
  4. Reinstala o serviço na porta oficial e sem env_teste (bots saem do DRY_RUN).
  5. Se o serviço não subir, devolve o .bat para a Inicializar e o executa de novo.

.EXAMPLE
  .\trocar-para-producao.ps1 -Id cadastro-nf
#>
param(
    [Parameter(Mandatory = $true)][string]$Id,
    # Troca mesmo sem achar o .bat antigo rodando (sistemas críticos abortam sem isso,
    # para não ficar com dois bots enviando a mesma mensagem).
    [switch]$Forcar
)

$ErrorActionPreference = 'Stop'
$infra = Split-Path $PSScriptRoot -Parent
$cfg = Get-Content (Join-Path $infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$srv = $cfg.servidor
$s = $cfg.servicos | Where-Object { $_.id -eq $Id }
if (-not $s) { throw "Serviço '$Id' não existe em servicos.json" }

function Passo([string]$texto) { Write-Host "==> $texto" -ForegroundColor Cyan }
$preparar = Join-Path $PSScriptRoot 'preparar-servico.ps1'
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
$batStartup = Join-Path $startup $s.bat
$guardados = Join-Path $srv.raiz 'legado-startup'
$batGuardado = Join-Path $guardados $s.bat

function PortaAberta([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $c.Connect('127.0.0.1', $p); return $true } catch { return $false } finally { $c.Close() }
}
function ProcessosDoBat {
    # cmd.exe do .bat + todos os descendentes (python/node/conhost...).
    $todos = @(Get-CimInstance Win32_Process)
    $fila = New-Object System.Collections.Queue
    $todos | Where-Object { $_.Name -eq 'cmd.exe' -and $_.CommandLine -like "*\$($s.bat)*" } | ForEach-Object { $fila.Enqueue($_) }
    $achados = New-Object System.Collections.ArrayList
    while ($fila.Count -gt 0) {
        $p = $fila.Dequeue()
        [void]$achados.Add($p)
        $todos | Where-Object { $_.ParentProcessId -eq $p.ProcessId } | ForEach-Object { $fila.Enqueue($_) }
    }
    return $achados.ToArray()
}

$svc = Get-Service "empresa-$($s.id)" -ErrorAction SilentlyContinue
if (-not $svc -or $svc.Status -ne 'Running') { throw "empresa-$($s.id) não está rodando em teste. Rode preparar-servico.ps1 -Modo teste antes." }

$antigos = @(ProcessosDoBat)
if ($antigos.Count -eq 0 -and $s.critico -and -not $Forcar) {
    throw "Não achei o $($s.bat) rodando. Se o sistema foi iniciado de outro jeito (à mão, outro .bat), encerre-o antes e use -Forcar. Nada foi trocado."
}

# 1. Build de produção antes da parada
if ($s.build_env_teste) {
    Passo 'Build de produção (antes de parar o antigo)'
    # A instância de teste usa node_modules; para liberar os arquivos para o npm ci.
    Stop-Service "empresa-$($s.id)"
    & $preparar -Id $s.id -Modo producao -SomenteDependencias
    if ($LASTEXITCODE -ne 0) { throw 'Build de produção falhou; nada foi trocado.' }
}

# 2. Desliga o .bat antigo
New-Item -ItemType Directory -Force $guardados | Out-Null
if (Test-Path $batStartup) {
    Passo "Tirando $($s.bat) da Inicializar"
    Move-Item $batStartup $batGuardado -Force
}
foreach ($p in $antigos) {
    Passo "Encerrando processo antigo PID $($p.ProcessId) ($($p.Name))"
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue  # filho pode já ter morrido com o pai
}
if ($antigos.Count -eq 0) { Write-Warning "Nenhum processo do $($s.bat) encontrado rodando (-Forcar)." }
Start-Sleep -Seconds 2
$restantes = @($antigos | Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue })
$portaOcupada = $s.porta -and (PortaAberta $s.porta)
if ($restantes.Count -gt 0 -or $portaOcupada) {
    if (Test-Path $batGuardado) { Move-Item $batGuardado $batStartup -Force }
    throw "O sistema antigo não parou (processos: $($restantes.ProcessId -join ', '); porta $($s.porta) ocupada: $portaOcupada). .bat devolvido à Inicializar; o serviço segue em teste."
}

# 3. Estado mais recente do legado
$legado = Join-Path $srv.legado $s.legado
$workDir = Join-Path $srv.raiz "apps\$($s.repo)"
if ($s.subdir) { $workDir = Join-Path $workDir $s.subdir }
# Para a instância de teste antes de copiar (ela mantém log/banco abertos). Ela é reinstalada no passo 4.
Stop-Service "empresa-$($s.id)" -ErrorAction SilentlyContinue
foreach ($item in $s.copiar_na_troca) {
    $origem = Join-Path $legado $item
    if (-not (Test-Path $origem)) { Write-Warning "Não existe no legado: $origem"; continue }
    Passo "Copiando estado atual: $item"
    $destino = Join-Path $workDir $item
    if ($item -like '*.log' -and (Test-Path $destino)) {
        # Guarda o log do período de teste (DRY_RUN) e assume o histórico de produção.
        Move-Item $destino ($destino -replace '\.log$', '.teste.log') -Force
    }
    if ((Get-Item $origem).PSIsContainer) {
        New-Item -ItemType Directory -Force $destino | Out-Null
        Copy-Item (Join-Path $origem '*') $destino -Recurse -Force
    } else {
        Copy-Item $origem $destino -Force
    }
}

# 4. Serviço na porta oficial
$subiu = $false
try {
    & $preparar -Id $s.id -Modo producao -SemDependencias
    $subiu = ($LASTEXITCODE -eq 0)
} catch {
    Write-Host "Erro ao instalar em produção: $_" -ForegroundColor Red
}
if ($subiu) {
    Write-Host "TROCA CONCLUÍDA: $($s.nome) agora roda como serviço. .bat guardado em $batGuardado" -ForegroundColor Green
    exit 0
}

# 5. Volta ao .bat antigo
Write-Host 'Serviço não subiu na porta oficial. Voltando para o .bat antigo...' -ForegroundColor Red
& (Join-Path $PSScriptRoot 'remover-servico.ps1') -Id $s.id
if (Test-Path $batGuardado) { Move-Item $batGuardado $batStartup -Force }
if (-not (Test-Path $batStartup)) {
    Write-Host "ERRO: $batStartup não existe; inicie o sistema manualmente. NADA ESTÁ RODANDO para $($s.nome)." -ForegroundColor Red
    exit 2
}
# Executa o .bat na sessão interativa do Administrador (como acontece no login), não nesta sessão remota.
$tarefa = "Empresa-Rollback-$($s.id)"
$acao = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"`"$batStartup`"`""
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
$config = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $tarefa -Action $acao -Principal $principal -Settings $config -Force | Out-Null
Start-ScheduledTask -TaskName $tarefa
$voltou = $false
for ($i = 0; $i -lt 15 -and -not $voltou; $i++) {
    Start-Sleep -Seconds 1
    $voltou = @(ProcessosDoBat).Count -gt 1   # cmd + ao menos um filho
}
Unregister-ScheduledTask -TaskName $tarefa -Confirm:$false
if ($voltou) {
    Write-Host "Rollback feito: $($s.bat) de volta na Inicializar e em execução. O serviço de teste foi removido." -ForegroundColor Yellow
    exit 1
}
Write-Host "ERRO: o $($s.bat) não voltou a rodar (a sessão do Administrador está logada?). NADA ESTÁ RODANDO para $($s.nome): inicie-o manualmente." -ForegroundColor Red
exit 2
