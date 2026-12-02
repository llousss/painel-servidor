<#
.SYNOPSIS
  Para e desinstala o serviço "empresa-<id>". Não apaga código, dados nem logs.
#>
param([Parameter(Mandatory = $true)][string]$Id)

$raiz = 'C:\Servicos'
$svcId = "empresa-$Id"
$wrapper = Join-Path $raiz "servicos\$Id\$svcId.exe"
if (-not (Test-Path $wrapper)) { throw "Serviço não encontrado: $wrapper" }
& $wrapper stop
& $wrapper uninstall
Write-Host "$svcId removido. Código em $raiz\apps e logs em $raiz\logs\$Id foram mantidos."
