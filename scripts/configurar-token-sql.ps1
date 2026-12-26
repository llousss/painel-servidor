<#
.SYNOPSIS
  Grava o token de ESCRITA do empresa/sql-empresa para a aba SQL do painel (clona o repositório se faltar).

.DESCRIPTION
  Rodar no servidor, num PowerShell como Administrador aberto na própria máquina ou por acesso remoto (não por SSH).

  Antes, no GitHub (conta com acesso à organização empresa):
    Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token
      - Resource owner: empresa
      - Repository access: Only select repositories > sql-empresa (só ele)
      - Repository permissions > Contents: Read and write (o resto fica "No access")
      - Expiration: até 1 ano; anote a data

  O script:
  1. Pede o token sem mostrá-lo na tela e a data de expiração.
  2. Se C:\Servicos\sql-empresa não existir, clona o repositório com esse token.
  3. Testa leitura (git ls-remote) e escrita (git push --dry-run, que não envia nada).
  4. Se tudo der certo, grava SQL_REPO_TOKEN e SQL_REPO_TOKEN_EXPIRA em C:\Servicos\infra\painel\.env,
     com acesso só para Administradores e SYSTEM.

  O token NÃO vai para a configuração do git nem para o Gerenciador de Credenciais: o painel passa o
  token ao git só durante cada comando (variáveis GIT_CONFIG_* do processo). Reinicie o painel depois.

.EXAMPLE
  .\configurar-token-sql.ps1
#>
param(
    [string]$Infra = 'C:\Servicos\infra',
    [string]$Destino = 'C:\Servicos\infra\painel\.env',
    [string]$Clone = 'C:\Servicos\sql-empresa',
    [string]$Repo = 'sql-empresa'
)

$ErrorActionPreference = 'Stop'
$cfg = Get-Content (Join-Path $Infra 'servicos.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$url = "$($cfg.servidor.github)/$Repo.git"

$seguro = Read-Host "Cole o token do $Repo (github_pat_...) e tecle Enter" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro)
try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if (-not $token) { throw 'Nenhum token informado.' }
if ($token -notlike 'github_pat_*') { Write-Warning 'O token não começa com github_pat_ (não parece fine-grained). Continuando mesmo assim.' }

$expira = Read-Host 'Data de expiração do token (AAAA-MM-DD, como aparece no GitHub)'
if ($expira -notmatch '^\d{4}-\d{2}-\d{2}$') { throw "Data inválida: $expira" }

# Token no cabeçalho, só para este processo (variável de ambiente, fora da linha de comando).
$basic = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("x-access-token:$token"))
$env:GIT_TERMINAL_PROMPT = '0'
$env:GIT_CONFIG_COUNT = '1'
$env:GIT_CONFIG_KEY_0 = 'http.https://github.com/.extraheader'
$env:GIT_CONFIG_VALUE_0 = "Authorization: Basic $basic"

function Git-Teste([string[]]$GitArgs) {
    $anterior = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $saida = & git -c credential.helper= -c safe.directory=* @GitArgs 2>&1
    $codigo = $LASTEXITCODE
    $ErrorActionPreference = $anterior
    return @{ Ok = ($codigo -eq 0); Saida = (($saida | Select-Object -Last 1) -as [string]) }
}

$falhou = $null
try {
    if (-not (Test-Path (Join-Path $Clone '.git'))) {
        Write-Host "Clonando $url em $Clone..."
        $r = Git-Teste @('clone', '-q', $url, $Clone)
        if (-not $r.Ok) { $falhou = "clone: $($r.Saida)" }
    }
    if (-not $falhou) {
        $r = Git-Teste @('ls-remote', $url, 'HEAD')
        if ($r.Ok) { Write-Host "OK     leitura" -ForegroundColor Green } else { $falhou = "leitura: $($r.Saida)" }
    }
    if (-not $falhou) {
        $branch = (& git -c safe.directory=* -C $Clone rev-parse --abbrev-ref HEAD).Trim()
        $r = Git-Teste @('-C', $Clone, 'push', '--dry-run', '-q', 'origin', "HEAD:refs/heads/$branch")
        if ($r.Ok) { Write-Host "OK     escrita (push --dry-run, nada foi enviado)" -ForegroundColor Green } else { $falhou = "escrita: $($r.Saida)" }
    }
} finally {
    'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0' |
        ForEach-Object { Remove-Item "env:$_" -ErrorAction SilentlyContinue }
}

if ($falhou) {
    Write-Host "`nNada foi gravado. Falhou $falhou" -ForegroundColor Red
    Write-Host "Confira no GitHub: Resource owner = empresa, Repository access = só $Repo, Contents = Read and write."
    Write-Host 'Erro 403 = token sem escrita; 401 = token errado ou expirado; 404 = token sem acesso ao repositório.'
    exit 1
}

# Grava no .env do painel (substitui as linhas antigas, mantém o resto).
New-Item -ItemType Directory -Force (Split-Path $Destino) | Out-Null
$linhas = @()
if (Test-Path $Destino) { $linhas = @(Get-Content $Destino -Encoding UTF8 | Where-Object { $_ -notmatch '^\s*SQL_REPO_TOKEN(_EXPIRA)?\s*=' }) }
$linhas += "SQL_REPO_TOKEN=$token"
$linhas += "SQL_REPO_TOKEN_EXPIRA=$expira"
[System.IO.File]::WriteAllLines($Destino, [string[]]$linhas, (New-Object System.Text.UTF8Encoding $false))
$token = $null

# Só Administradores (S-1-5-32-544) e SYSTEM (S-1-5-18); por SID para não depender do idioma do Windows.
& icacls $Destino /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Token gravado, mas não consegui restringir as permissões de $Destino." }

Write-Host "`nToken de escrita do $Repo gravado em $Destino (expira em $expira). Clone: $Clone." -ForegroundColor Green
Write-Host 'Reinicie o painel (botão "Reiniciar painel" ou .\preparar-servico.ps1 -Id painel -Modo producao).'
