<#
.SYNOPSIS
  Grava o token de leitura do GitHub (empresa) para o painel e testa o acesso aos repositórios.

.DESCRIPTION
  Rodar no servidor, num PowerShell como Administrador aberto na própria máquina ou por acesso remoto (não por SSH).

  1. Pede o token sem mostrá-lo na tela (fine-grained, "Contents: Read-only").
  2. Testa "git ls-remote" em todos os repositórios de servicos.json (serviços e ERP web).
  3. Se todos responderem, grava GITHUB_TOKEN (e a data de expiração) em
     C:\Servicos\infra\painel\.env, com acesso só para Administradores e SYSTEM.

  O token NÃO é gravado na configuração do git nem no Gerenciador de Credenciais: o painel roda
  como LocalSystem e passa o token ao git só durante cada comando.

.EXAMPLE
  .\configurar-token-github.ps1
#>
param(
    [string]$Infra = 'C:\Servicos\infra',
    [string]$Destino = 'C:\Servicos\infra\painel\.env'
)

$ErrorActionPreference = 'Stop'
$cfg = Get-Content (Join-Path $Infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
# Inclui este repositório (infra), que o painel também atualiza.
$repos = @($cfg.servicos.repo) + @($cfg.erp_web.repo) + @('painel-servidor') | Sort-Object -Unique

$seguro = Read-Host 'Cole o token (github_pat_...) e tecle Enter' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro)
try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if (-not $token) { throw 'Nenhum token informado.' }
if ($token -notlike 'github_pat_*') { Write-Warning 'O token não começa com github_pat_ (não parece fine-grained). Continuando mesmo assim.' }

$expira = Read-Host 'Data de expiração do token (AAAA-MM-DD, como aparece no GitHub)'
if ($expira -notmatch '^\d{4}-\d{2}-\d{2}$') { throw "Data inválida: $expira" }

# Token no cabeçalho, só para este processo (variável de ambiente, fora da linha de comando).
# O credential.helper é zerado com "-c credential.helper=" em cada git: no PS 5.1, atribuir ''
# a uma variável de ambiente a apaga, então não dá para zerá-lo por GIT_CONFIG_VALUE_n.
$basic = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("x-access-token:$token"))
$env:GIT_TERMINAL_PROMPT = '0'
$env:GIT_CONFIG_COUNT = '1'
$env:GIT_CONFIG_KEY_0 = 'http.https://github.com/.extraheader'
$env:GIT_CONFIG_VALUE_0 = "Authorization: Basic $basic"

$falhas = @()
try {
    foreach ($r in $repos) {
        $url = "$($cfg.servidor.github)/$r.git"
        $anterior = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $saida = & git -c credential.helper= ls-remote $url HEAD 2>&1
        $codigo = $LASTEXITCODE
        $ErrorActionPreference = $anterior
        if ($codigo -eq 0) {
            Write-Host ("OK     {0,-35} {1}" -f $r, ("$saida" -split '\s')[0].Substring(0, 7)) -ForegroundColor Green
        } else {
            Write-Host ("FALHOU {0,-35} {1}" -f $r, (($saida | Select-Object -Last 1) -as [string])) -ForegroundColor Red
            $falhas += $r
        }
    }
} finally {
    'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0' |
        ForEach-Object { Remove-Item "env:$_" -ErrorAction SilentlyContinue }
}

if ($falhas.Count -gt 0) {
    Write-Host "`nNada foi gravado. Sem acesso a: $($falhas -join ', ')." -ForegroundColor Red
    Write-Host 'Confira no GitHub: Resource owner = empresa, Repository access inclui esses repositórios, Contents = Read-only.'
    Write-Host 'Erro 403 = token válido sem permissão (falta "Contents" em Repository permissions); 401 = token errado ou expirado.'
    exit 1
}

# Grava no .env do painel (substitui as linhas antigas, mantém o resto).
New-Item -ItemType Directory -Force (Split-Path $Destino) | Out-Null
$linhas = @()
if (Test-Path $Destino) { $linhas = @(Get-Content $Destino -Encoding UTF8 | Where-Object { $_ -notmatch '^\s*GITHUB_TOKEN(_EXPIRA)?\s*=' }) }
$linhas += "GITHUB_TOKEN=$token"
$linhas += "GITHUB_TOKEN_EXPIRA=$expira"
[System.IO.File]::WriteAllLines($Destino, [string[]]$linhas, (New-Object System.Text.UTF8Encoding $false))
$token = $null

# Só Administradores (S-1-5-32-544) e SYSTEM (S-1-5-18); por SID para não depender do idioma do Windows.
& icacls $Destino /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Token gravado, mas não consegui restringir as permissões de $Destino." }

Write-Host "`nToken válido para os $($repos.Count) repositórios e gravado em $Destino (expira em $expira)." -ForegroundColor Green
