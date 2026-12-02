<#
.SYNOPSIS
  Mostra o estado de todos os sistemas de servicos.json: serviço WinSW, porta de teste e porta oficial.
#>
$infra = Split-Path $PSScriptRoot -Parent
$cfg = Get-Content (Join-Path $infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json

function PortaAberta($p) {
    if (-not $p) { return '-' }
    $c = New-Object System.Net.Sockets.TcpClient
    try { $c.Connect('127.0.0.1', [int]$p); return "$p ok" } catch { return "$p FECHADA" } finally { $c.Close() }
}

$cfg.servicos | ForEach-Object {
    $svc = Get-Service "empresa-$($_.id)" -ErrorAction SilentlyContinue
    $modo = ''
    if ($svc) { $modo = if ($svc.DisplayName -match 'TESTE') { 'teste' } else { 'producao' } }
    [pscustomobject]@{
        Sistema        = $_.id
        Servico        = if ($svc) { "$($svc.Status)" } else { '(não instalado)' }
        Modo           = $modo
        'Porta oficial' = PortaAberta $_.porta
        'Porta teste'   = PortaAberta $_.porta_teste
    }
} | Format-Table -AutoSize
