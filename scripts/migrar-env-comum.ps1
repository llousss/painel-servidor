<#
.SYNOPSIS
  Move as chaves comuns (GOOGLE_*, GEMINI_*, DB_*) dos .env dos serviços para <raiz>\apps\config-comum.env.

.DESCRIPTION
  Roda em SIMULAÇÃO por padrão: mostra o que faria e não grava nada. Com -Aplicar:
  1. grava (ou completa) <raiz>\apps\config-comum.env com as chaves que existem em TODOS os serviços
     escolhidos com o mesmo valor, e copia o credenciais.json para o lado dele se for o mesmo
     arquivo em todos;
  2. faz backup de cada .env (.env.bak-AAAAMMDD-HHMM) e tira dele as chaves que foram para o comum
     (senão o .env local continua ganhando e uma troca no config-comum.env não pega);
  3. deixa o config-comum.env e o credenciais.json só para Administradores + SYSTEM (como o .env do painel);
  4. confere que a configuração efetiva de cada serviço ficou igual à de antes;
  5. reinicia os serviços instalados como o painel faz (restart do WinSW) e confere porta e health.
     Se um não voltar, o .env dele é restaurado do backup e o serviço é reiniciado de novo.

  Chaves com valor diferente entre os serviços, que não existem em todos ou que o script não sabe
  comparar ficam no .env local; o script lista só os NOMES, nunca os valores.

  Só aceita serviços com "config_comum": true no servicos.json (código com configuracao.py) e, com
  -Aplicar, exige que o código publicado já tenha o configuracao.py.

  Voltar atrás: copiar o .env.bak-AAAAMMDD-HHMM de volta para .env e reiniciar pelo painel.

.EXAMPLE
  .\migrar-env-comum.ps1                              # simulação: cadastro-nf e aviso-chegada
.EXAMPLE
  .\migrar-env-comum.ps1 -Aplicar
.EXAMPLE
  .\migrar-env-comum.ps1 -Ids cadastro-nf,aviso-chegada -Aplicar -SemReiniciar
#>
param(
    [string[]]$Ids = @('cadastro-nf', 'aviso-chegada'),
    [switch]$Aplicar,
    [switch]$SemReiniciar,
    [switch]$SemAcl,   # só para teste fora do servidor: não restringe as permissões
    [string]$Raiz      # padrão: servidor.raiz do servicos.json (C:\Servicos); outro valor só para teste
)

$ErrorActionPreference = 'Stop'
$infra = Split-Path $PSScriptRoot -Parent
$cfg = Get-Content (Join-Path $infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $Raiz) { $Raiz = $cfg.servidor.raiz }
$apps = Join-Path $Raiz 'apps'
$comumArq = Join-Path $apps 'config-comum.env'
$CRED = 'GOOGLE_APPLICATION_CREDENTIALS'
$PREFIXOS = '^(GOOGLE_|GEMINI_|DB_)'
$RE_LINHA = '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=(.*)$'
$utf8Estrito = New-Object System.Text.UTF8Encoding($false, $true)
$utf8 = New-Object System.Text.UTF8Encoding($false)
$carimbo = Get-Date -Format 'yyyyMMdd-HHmm'
$hoje = Get-Date -Format 'dd/MM/yyyy HH:mm'

function Passo([string]$texto) { Write-Host "==> $texto" -ForegroundColor Cyan }

function Valor-Canonico([string]$bruto) {
    # Forma comparável do valor (tipo de aspas + conteúdo), como o python-dotenv lê.
    # $null = o script não sabe comparar (${VAR}, texto depois das aspas): a chave fica no local.
    $v = $bruto.TrimStart()
    if ($v.Contains('${')) { return $null }
    if ($v.Length -gt 0 -and ($v[0] -eq [char]"'" -or $v[0] -eq [char]'"')) {
        $q = $v[0]
        $i = 1
        while ($i -lt $v.Length) {
            if ($v[$i] -eq [char]'\') { $i += 2; continue }
            if ($v[$i] -eq $q) { break }
            $i++
        }
        if ($i -ge $v.Length) { throw 'aspas sem fechar (valor em várias linhas)' }
        if ($v.Substring($i + 1) -notmatch '^\s*(#.*)?$') { return $null }
        return "$q" + $v.Substring(1, $i - 1)
    }
    return 'u' + ($v -replace '\s+#.*$', '').TrimEnd()
}

function Analisar([string]$arquivo, [string[]]$linhas) {
    # { Arquivo, Pasta, Linhas, Chaves: chave -> { Indices, Linha, Canonico } }; a última ocorrência vale.
    $r = [pscustomobject]@{ Arquivo = $arquivo; Pasta = (Split-Path $arquivo -Parent); Linhas = $linhas; Chaves = [ordered]@{} }
    for ($i = 0; $i -lt $linhas.Count; $i++) {
        if ($linhas[$i] -notmatch $RE_LINHA) { continue }
        $k = $Matches[1]
        try { $can = Valor-Canonico $Matches[2] }
        catch { throw "${arquivo}, linha $($i + 1) ($k): $($_.Exception.Message). Migre à mão." }
        if (-not $r.Chaves.Contains($k)) {
            $r.Chaves[$k] = [pscustomobject]@{ Indices = New-Object System.Collections.ArrayList; Linha = $null; Canonico = $null }
        }
        [void]$r.Chaves[$k].Indices.Add($i)
        $r.Chaves[$k].Linha = $linhas[$i]
        $r.Chaves[$k].Canonico = $can
    }
    return $r
}

function Ler-Env([string]$arquivo) {
    if (-not (Test-Path -LiteralPath $arquivo -PathType Leaf)) { return Analisar $arquivo @() }
    try { $texto = [System.IO.File]::ReadAllText($arquivo, $utf8Estrito) }
    catch { throw "$arquivo não está em UTF-8 (o python-dotenv também não leria): migre à mão." }
    return Analisar $arquivo @($texto -split "`r?`n")
}

$planejados = @{}  # caminho -> hash dos arquivos que o script vai criar (credenciais copiadas)
function Hash-De([string]$caminho, [bool]$depois) {
    if ($depois -and $planejados.ContainsKey($caminho)) { return $planejados[$caminho] }
    if (Test-Path -LiteralPath $caminho -PathType Leaf) { return (Get-FileHash -LiteralPath $caminho -Algorithm SHA256).Hash }
    return $null
}

function Caminho-Credencial([string]$canonico, [string]$pasta) {
    $v = $canonico.Substring(1)
    if (-not [System.IO.Path]::IsPathRooted($v)) { $v = Join-Path $pasta $v }
    return [System.IO.Path]::GetFullPath($v)
}

function Efetivo($local, $comum, [string]$pastaSistema, [bool]$depois) {
    # O que configuracao.carregar() entrega ao sistema: local > comum; credenciais comparadas pelo conteúdo.
    $mapa = @{}
    foreach ($fonte in @($comum, $local)) {
        foreach ($k in $fonte.Chaves.Keys) { $mapa[$k] = [pscustomobject]@{ Canonico = $fonte.Chaves[$k].Canonico; Pasta = $fonte.Pasta } }
    }
    $saida = @{}
    foreach ($k in $mapa.Keys) { if ($k -ne $CRED) { $saida[$k] = $mapa[$k].Canonico } }
    $c = $mapa[$CRED]
    if ($c -and $null -ne $c.Canonico -and $c.Canonico.Length -gt 1) {
        $p = Caminho-Credencial $c.Canonico $c.Pasta
    } else {
        $p = Join-Path $pastaSistema 'credenciais.json'
        # Como no configuracao.py: o credenciais.json ao lado do comum só vale se o config-comum.env existir
        # (Linhas vazio = arquivo que não existe nem vai ser criado).
        if ($null -eq (Hash-De $p $depois) -and $comum.Linhas.Count -gt 0) { $p = Join-Path $apps 'credenciais.json' }
    }
    $h = Hash-De $p $depois
    $saida[$CRED] = if ($h) { "arquivo:$h" } else { 'sem credenciais' }
    return $saida
}

function Iguais($a, $b) {
    if ($a.Count -ne $b.Count) { return $false }
    foreach ($k in $a.Keys) { if (-not $b.ContainsKey($k) -or $a[$k] -cne $b[$k]) { return $false } }
    return $true
}

function Restringir([string]$arquivo) {
    if ($SemAcl) { return }
    # Só Administradores (S-1-5-32-544) e SYSTEM (S-1-5-18); por SID para não depender do idioma do Windows.
    & icacls $arquivo /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Não consegui restringir as permissões de $arquivo." }
}

function Gravar-Restrito([string]$arquivo, [byte[]]$bytes) {
    # Restringe antes de escrever: o conteúdo nunca fica com a permissão herdada de C:\Servicos.
    if (-not (Test-Path -LiteralPath $arquivo)) { [System.IO.File]::WriteAllBytes($arquivo, [byte[]]@()) }
    Restringir $arquivo
    [System.IO.File]::WriteAllBytes($arquivo, $bytes)
}

function Texto([string[]]$linhas) { return $utf8.GetBytes($linhas -join "`r`n") }

# --- Serviços ---
$Ids = @($Ids | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($Ids.Count -eq 0) { throw 'Informe ao menos um serviço em -Ids.' }
function Pasta-Servico($s) {
    $repoDir = Join-Path $apps $s.repo
    if ($s.subdir) { return Join-Path $repoDir $s.subdir }
    return $repoDir
}
$alvos = @()
foreach ($id in $Ids) {
    $s = $cfg.servicos | Where-Object { $_.id -eq $id }
    if (-not $s) { throw "Serviço '$id' não existe em servicos.json." }
    if (-not $s.config_comum) { throw "'$id' não tem ""config_comum"": true no servicos.json (o código dele não lê o config-comum.env)." }
    $dir = Pasta-Servico $s
    $arq = Join-Path $dir '.env'
    if (-not (Test-Path -LiteralPath $arq -PathType Leaf)) { throw "$id não tem .env em $dir; nada a migrar." }
    $codigoNovo = (Test-Path (Join-Path $dir 'configuracao.py')) -and
        [bool](Select-String -Path (Join-Path $dir '*.py') -Pattern 'configuracao\.carregar' -Quiet)
    $alvos += [pscustomobject]@{ S = $s; Dir = $dir; Antes = (Ler-Env $arq); CodigoNovo = $codigoNovo }
}
# Outros sistemas que também leem o config-comum.env: uma chave nova no comum também chegaria a eles.
$outros = @()
foreach ($s in @($cfg.servicos | Where-Object { $_.config_comum -and $Ids -notcontains $_.id })) {
    $dir = Pasta-Servico $s
    if (Test-Path $dir) { $outros += [pscustomobject]@{ S = $s; Dir = $dir; Antes = (Ler-Env (Join-Path $dir '.env')) } }
}
$comumAntes = Ler-Env $comumArq

Write-Host "Arquivo comum: $comumArq ($(if (Test-Path $comumArq) { 'já existe' } else { 'novo' }))"
foreach ($a in $alvos) { Write-Host "  $($a.S.id): $($a.Antes.Arquivo)" }
foreach ($a in $alvos | Where-Object { -not $_.CodigoNovo }) {
    Write-Host "ATENÇÃO: $($a.S.id) ainda não tem o código com configuracao.py em $($a.Dir). Publique antes de aplicar." -ForegroundColor Yellow
}

# --- Quais chaves vão para o comum ---
$candidatas = New-Object System.Collections.ArrayList
foreach ($a in $alvos) { foreach ($k in $a.Antes.Chaves.Keys) { if ($k -match $PREFIXOS -and -not $candidatas.Contains($k)) { [void]$candidatas.Add($k) } } }

$mover = New-Object System.Collections.ArrayList       # saem do .env local
$adicionar = New-Object System.Collections.ArrayList   # entram no config-comum.env (as outras já estão lá iguais)
$ficam = @{}                                           # id -> "CHAVE (motivo)"
$copiarCred = $null
foreach ($k in $candidatas) {
    $motivo = $null
    $com = @($alvos | Where-Object { $_.Antes.Chaves.Contains($k) })
    $vals = @($com | ForEach-Object { $_.Antes.Chaves[$k].Canonico })
    if ($com.Count -lt $alvos.Count) { $motivo = 'só em alguns dos serviços' }
    elseif (@($vals | Where-Object { $null -eq $_ }).Count -gt 0) { $motivo = 'formato que o script não compara (ex.: ${VAR})' }
    elseif (@($vals | Where-Object { $_ -cne $vals[0] }).Count -gt 0) { $motivo = 'valor diferente entre os serviços' }
    $hashCred = $null
    if (-not $motivo -and $k -eq $CRED) {
        $hashes = @($com | ForEach-Object { Hash-De (Caminho-Credencial $_.Antes.Chaves[$k].Canonico $_.Dir) $false })
        if (@($hashes | Where-Object { $null -eq $_ }).Count -gt 0) { $motivo = 'arquivo de credenciais não encontrado' }
        elseif (@($hashes | Where-Object { $_ -ne $hashes[0] }).Count -gt 0) { $motivo = 'credenciais.json diferente entre os serviços' }
        else { $hashCred = $hashes[0] }
    }
    if (-not $motivo -and $comumAntes.Chaves.Contains($k)) {
        $noComum = $comumAntes.Chaves[$k].Canonico
        if ($k -eq $CRED) {
            if ($null -eq $noComum -or (Hash-De (Caminho-Credencial $noComum $apps) $false) -ne $hashCred) { $motivo = 'diferente do que já está no config-comum.env' }
        } elseif ($noComum -cne $vals[0]) { $motivo = 'diferente do que já está no config-comum.env' }
        if (-not $motivo) { [void]$mover.Add($k); continue }
    }
    if (-not $motivo) {
        $semChave = @($outros | Where-Object { -not $_.Antes.Chaves.Contains($k) } | ForEach-Object { $_.S.id })
        if ($semChave.Count -gt 0) { $motivo = "$($semChave -join ', ') também lê o config-comum.env e não tem essa chave" }
    }
    if (-not $motivo -and $k -eq $CRED) {
        $destinoCred = Caminho-Credencial $vals[0] $apps
        $hDestino = Hash-De $destinoCred $false
        if ($null -eq $hDestino) {
            $copiarCred = [pscustomobject]@{ De = (Caminho-Credencial $vals[0] $alvos[0].Dir); Para = $destinoCred }
            $planejados[$destinoCred] = $hashCred
        } elseif ($hDestino -ne $hashCred) { $motivo = "já existe outro arquivo em $destinoCred" }
    }
    if ($motivo) {
        foreach ($a in $com) { if (-not $ficam.ContainsKey($a.S.id)) { $ficam[$a.S.id] = @() }; $ficam[$a.S.id] += "$k ($motivo)" }
        continue
    }
    [void]$mover.Add($k)
    [void]$adicionar.Add($k)
}

# --- Como os arquivos ficam depois ---
$bak = ".env.bak-$carimbo"
$linhasComum = @($comumAntes.Linhas)
if ($adicionar.Count -gt 0) {
    if ($linhasComum.Count -eq 0) {
        $linhasComum = @(
            '# Configuração comum dos sistemas da empresa, lida pelo configuracao.py de cada sistema.',
            '# Ordem: variável do processo > .env do sistema > este arquivo. NUNCA vai para o git nem para zip.',
            '# Permissão só para Administradores e SYSTEM. Modelo: painel-servidor\config-comum.env.example.',
            '')
    } elseif ($linhasComum[-1] -ne '') { $linhasComum += '' }
    $linhasComum += "# $hoje - migrar-env-comum.ps1 (de: $($Ids -join ', '))"
    foreach ($k in $adicionar) { $linhasComum += $alvos[0].Antes.Chaves[$k].Linha }
    $linhasComum += ''
}
$comumDepois = Analisar $comumArq $linhasComum
foreach ($a in $alvos) {
    $remover = @{}
    foreach ($k in $mover) { foreach ($i in $a.Antes.Chaves[$k].Indices) { $remover[$i] = $true } }
    $novas = @("# $hoje - chaves comuns ($($mover -join ', ')) movidas para $comumArq por migrar-env-comum.ps1. Backup: $bak")
    for ($i = 0; $i -lt $a.Antes.Linhas.Count; $i++) { if (-not $remover.ContainsKey($i)) { $novas += $a.Antes.Linhas[$i] } }
    $a | Add-Member -NotePropertyName Depois -NotePropertyValue (Analisar $a.Antes.Arquivo $novas)
}

# --- Relatório (só nomes de chaves) ---
Write-Host ''
if ($mover.Count -eq 0) { Write-Host 'Nenhuma chave comum para mover.' -ForegroundColor Yellow }
else {
    Write-Host "Vão para o config-comum.env: $(if ($adicionar.Count) { $adicionar -join ', ' } else { '(nenhuma nova)' })" -ForegroundColor Green
    $jaNoComum = @($mover | Where-Object { $adicionar -notcontains $_ })
    if ($jaNoComum.Count) { Write-Host "Já estavam iguais no config-comum.env (saem só do local): $($jaNoComum -join ', ')" }
    if ($copiarCred) { Write-Host "Credenciais: mesmo arquivo nos serviços; cópia para $($copiarCred.Para)" }
}
foreach ($a in $alvos) {
    $lista = $ficam[$a.S.id]
    Write-Host "Ficam no .env de $($a.S.id): $(if ($lista) { $lista -join '; ' } else { 'nenhuma chave GOOGLE_/GEMINI_/DB_' })"
}

# Conferência: a configuração efetiva de todo sistema que lê o config-comum.env não pode mudar.
$problemas = @()
foreach ($a in @($alvos) + @($outros)) {
    $a | Add-Member -NotePropertyName EfetivoAntes -NotePropertyValue (Efetivo $a.Antes $comumAntes $a.Dir $false)
    $depoisLocal = if ($a.PSObject.Properties['Depois']) { $a.Depois } else { $a.Antes }
    if (-not (Iguais $a.EfetivoAntes (Efetivo $depoisLocal $comumDepois $a.Dir $true))) { $problemas += $a.S.id }
}
if ($problemas.Count) { throw "A configuração efetiva mudaria em: $($problemas -join ', '). Nada foi gravado." }
Write-Host 'Conferência: configuração efetiva de cada sistema igual antes e depois.' -ForegroundColor Green

if (-not $Aplicar) {
    Write-Host "`nSIMULAÇÃO: nada foi gravado. Para aplicar: .\migrar-env-comum.ps1 -Ids $($Ids -join ',') -Aplicar" -ForegroundColor Yellow
    exit 0
}
if ($mover.Count -eq 0) { exit 0 }

# --- Aplicar ---
$semCodigo = @($alvos | Where-Object { -not $_.CodigoNovo } | ForEach-Object { $_.S.id })
if ($semCodigo.Count) { throw "Publique antes o código com configuracao.py em: $($semCodigo -join ', '). Nada foi gravado." }
if (-not $SemAcl) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { throw 'Rode como Administrador (grava em C:\Servicos e restringe permissões). Nada foi gravado.' }
}

$backups = @()
foreach ($a in $alvos) {
    $destino = Join-Path $a.Dir $bak
    if (Test-Path $destino) { $destino = Join-Path $a.Dir ".env.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')" }
    Copy-Item -LiteralPath $a.Antes.Arquivo $destino
    $a | Add-Member -NotePropertyName Backup -NotePropertyValue $destino
    $backups += $destino
}
$comumBackup = $null
if ($adicionar.Count -gt 0) {
    New-Item -ItemType Directory -Force $apps | Out-Null
    if (Test-Path $comumArq) {
        $comumBackup = Join-Path $apps "config-comum.env.bak-$carimbo"
        Gravar-Restrito $comumBackup ([System.IO.File]::ReadAllBytes($comumArq))
        $backups += $comumBackup
    }
    if ($copiarCred) { Gravar-Restrito $copiarCred.Para ([System.IO.File]::ReadAllBytes($copiarCred.De)) }
    Gravar-Restrito $comumArq (Texto $linhasComum)
}
foreach ($a in $alvos) { [System.IO.File]::WriteAllBytes($a.Antes.Arquivo, (Texto $a.Depois.Linhas)) }
Passo "Backups: $($backups -join ', ')"

# Relê o que foi gravado e confere de novo com os arquivos reais.
$comumGravado = Ler-Env $comumArq
$falhou = @($alvos | Where-Object { -not (Iguais $_.EfetivoAntes (Efetivo (Ler-Env $_.Antes.Arquivo) $comumGravado $_.Dir $false)) } | ForEach-Object { $_.S.id })
if ($falhou.Count) {
    foreach ($a in $alvos) { Copy-Item -LiteralPath $a.Backup $a.Antes.Arquivo -Force }
    if ($comumBackup) { [System.IO.File]::WriteAllBytes($comumArq, [System.IO.File]::ReadAllBytes($comumBackup)) }
    elseif ($adicionar.Count) { Remove-Item -LiteralPath $comumArq -Force }
    throw "A releitura não bateu em $($falhou -join ', '); os .env e o config-comum.env foram restaurados."
}
Write-Host "Gravado: $comumArq e os .env de $($Ids -join ', ')." -ForegroundColor Green

if ($SemReiniciar) { Write-Host 'Serviços não reiniciados (-SemReiniciar): reinicie pelo painel para valer.'; exit 0 }

# --- Reiniciar e conferir (mesmo caminho do painel: restart do WinSW, porta e health) ---
function Status-Http([int]$porta, [string]$caminho) {
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$porta$caminho")
        $req.AllowAutoRedirect = $false; $req.Timeout = 3000; $req.Proxy = $null; $req.UserAgent = 'migrar-env-comum'
        $resp = $req.GetResponse(); $st = [int]$resp.StatusCode; $resp.Close(); return $st
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { $st = [int]$_.Exception.Response.StatusCode; $_.Exception.Response.Close(); return $st }
        return $null
    }
}
function PortaAberta([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $c.Connect('127.0.0.1', $p); return $true } catch { return $false } finally { $c.Close() }
}
function Reiniciar-Conferir($s) {
    $svcId = "empresa-$($s.id)"
    $svc = Get-Service $svcId -ErrorAction SilentlyContinue
    if (-not $svc) { Write-Host "  $($s.id): serviço não instalado; nada a reiniciar."; return $true }
    $porta = if ($svc.DisplayName -like '*TESTE*') { $s.porta_teste } else { $s.porta }
    $wrapper = Join-Path $Raiz "servicos\$($s.id)\$svcId.exe"
    Passo "Reiniciando $svcId"
    & $wrapper restart | Out-Null
    $limite = (Get-Date).AddSeconds(90)
    while ((Get-Service $svcId).Status -ne 'Running') {
        if ((Get-Date) -gt $limite) { Write-Host "  $svcId não voltou a rodar em 90 s." -ForegroundColor Red; return $false }
        Start-Sleep -Seconds 1
    }
    if (-not $porta) { return $true }
    while (-not (PortaAberta $porta)) {
        if ((Get-Date) -gt $limite) { Write-Host "  porta $porta não respondeu." -ForegroundColor Red; return $false }
        Start-Sleep -Seconds 1
    }
    $caminho = if ($s.health -and $s.health.caminho) { $s.health.caminho } else { '/' }
    $limite = (Get-Date).AddSeconds(60)
    do {
        $st = Status-Http $porta $caminho
        if ($st -and $st -lt 500) { break }
        if ((Get-Date) -gt $limite) { Write-Host "  http://127.0.0.1:$porta$caminho devolveu $(if ($st) { $st } else { 'nada' })." -ForegroundColor Red; return $false }
        Start-Sleep -Seconds 3
    } while ($true)
    Write-Host "  OK: porta $porta, $caminho devolveu $st." -ForegroundColor Green
    # O app imprime na inicialização quais arquivos de configuração usou (só caminhos).
    $out = Join-Path $Raiz "logs\$($s.id)\$svcId.out.log"
    $linha = if (Test-Path $out) { Get-Content $out -Tail 400 -Encoding UTF8 | Where-Object { $_ -match '^Configura' } | Select-Object -Last 1 }
    if ($linha) { Write-Host "  $linha" }
    if (-not $linha -or $linha -notmatch 'config-comum.env') {
        Write-Host "  ATENÇÃO: o log de $svcId não mostra o config-comum.env na inicialização; confira $out." -ForegroundColor Yellow
    }
    return $true
}

$erros = @()
foreach ($a in $alvos) {
    if (Reiniciar-Conferir $a.S) { continue }
    Write-Host "  Voltando o .env de $($a.S.id) do backup e reiniciando de novo." -ForegroundColor Yellow
    Copy-Item -LiteralPath $a.Backup $a.Antes.Arquivo -Force
    $voltou = Reiniciar-Conferir $a.S
    $erros += "$($a.S.id) (.env restaurado de $($a.Backup); $(if ($voltou) { 'voltou a responder' } else { 'continua sem responder' }))"
}
if ($erros.Count) { Write-Host "FALHOU: $($erros -join '; ')" -ForegroundColor Red; exit 1 }
Write-Host "`nMigração concluída. Voltar atrás: copiar cada .env.bak-$carimbo de volta para .env e reiniciar." -ForegroundColor Green
exit 0
