# Painel do servidor

[![testes](https://github.com/llousss/painel-servidor/actions/workflows/testes.yml/badge.svg)](https://github.com/llousss/painel-servidor/actions/workflows/testes.yml)

Painel web e scripts PowerShell que transformam os sistemas internos cadastrados num `servicos.json` em serviços do Windows (WinSW) e os ligam, desligam, testam numa cópia isolada, publicam, copiam para backup e vigiam.

> Cópia anonimizada de um sistema em produção numa transportadora: nomes, dados e endereços foram trocados; a lógica é a original.

## O problema

Os sistemas internos (sites, APIs, painéis e bots) rodavam como atalhos na pasta de inicialização do servidor: só funcionavam com alguém logado na máquina, e um sistema que caía de madrugada ficava fora até alguém perceber. Atualizar era copiar arquivos por cima da versão no ar, sem teste prévio, sem caminho de volta, sem backup conferido e sem alerta.

## Como funciona

```mermaid
flowchart LR
    A[servicos.json] --> B[preparar-servico.ps1<br/>serviço WinSW]
    G[GitHub<br/>commit + CI] --> C[Homologação<br/>git worktree + dados copiados]
    C --> D[Serviço de teste<br/>porta_teste, bots em DRY_RUN]
    D --> E[Publicar o commit testado<br/>ou voltar versão]
    B --> F[Painel Flask<br/>monitor, alertas, backup, auditoria]
    E --> F
```

- Cada entrada do `servicos.json` diz repositório, tipo (`python` ou `node`), comando, porta, porta de teste, caminho de health check, dependências e quais dados copiar. O `scripts/preparar-servico.ps1` clona, instala as dependências, gera o XML do WinSW e instala o serviço `empresa-<id>`, que sobe com a máquina e reinicia se o processo cair.
- O painel (`painel/app.py`) coleta a cada ciclo o estado de cada serviço com `psutil` (CPU, memória, tempo no ar, porta aberta, health HTTP, erros novos no log, conexões ativas) e compara o commit em produção com o do GitHub e o resultado do GitHub Actions (`ci.py`).
- "Testar versão nova" (`homologacao.py`) cria um `git worktree` do commit escolhido em `apps-teste\<repo>`, copia os dados de produção que não estão no git (bancos SQLite pela API de backup, uploads, `.env`) e sobe um serviço `empresa-<id>-teste` na `porta_teste`, com as variáveis de `env_teste` (bots com `DRY_RUN=1`).
- "Publicar" só aceita uma homologação em situação `pronto` e publica exatamente o commit testado; se o serviço não voltar depois da troca, a versão anterior é restaurada (`acoes.py`, `trocar-para-producao.ps1`).
- Em volta disso: backup diário com conferência arquivo por arquivo (`backup.py`), alertas centralizados com carência de 3 minutos e e-mail opcional (`alertas.py`), relatório semanal de disponibilidade (`relatorio.py`), histórico de reinícios do servidor (`boots.py`), catálogo versionado dos objetos SQL do ERP (`catalogo_sql.py`, `sql_*.py`) e uma aba de WhatsApp que lê a API interna do gateway de mensagens (`whatsapp_gateway.py`).

## Telas

Capturas do painel rodando localmente com o `servicos.json` fictício deste repositório. Fora de um servidor Windows com os serviços WinSW instalados, o estado dos serviços e os números da máquina (CPU, memória, disco, boot) foram simulados no script de captura; git, CI, SQL e sessões ficaram desligados.

![Visão geral](docs/telas/visao-geral.png)
*Visão geral: máquina, contadores, itens que precisam de atenção e sistemas separados entre críticos e demais.*

![Operação](docs/telas/operacao.png)
*Aba Operação: alertas, backup, relatório semanal e conferência da configuração do servidor.*

## Decisões técnicas

- Testar numa cópia, nunca na produção — a versão nova roda num `git worktree` separado, com cópia consistente dos bancos e bots em simulação; dá para usar o sistema novo com dados reais sem tocar no que está no ar.
- CI vermelho exige confirmação por escrito — o painel não bloqueia, mas exige que a pessoa confirme que quer instalar mesmo assim; nos serviços marcados como `critico`, publicar exige digitar o nome do repositório. A ação fica registrada.
- Token do GitHub nunca vai para o disco do clone — ele é passado a cada comando `git` por variáveis `GIT_CONFIG_*` (`http.extraheader`) e descartado; o `.git/config` dos clones não guarda credencial (`git_ops.py`).
- Perfis conferidos no servidor e auditoria de 400 dias — leitura, operador e administrador são verificados em cada rota, não só na tela; toda ação fica gravada com usuário e resultado por 400 dias (`contas.py`).
- O servidor descrito como código — permissões de pasta, serviços, tarefa de reinício diário e regras de firewall ficam em scripts que conferem a máquina e só corrigem com `-Aplicar` (`configurar-servidor.ps1`).
- Configuração em camadas — variável do processo, depois `.env` da pasta do sistema, depois um `config-comum.env` compartilhado; o log registra só os caminhos usados, nunca os valores (`configuracao.py`, `docs/config-comum.md`).

## Stack

Python 3.13, Flask, Waitress, psutil, SQLite, pyodbc (só leitura do catálogo do SQL Server), JavaScript sem framework com CSP restrita, PowerShell 5.1, WinSW, git e API do GitHub (versões e Actions).

## Como rodar

O uso real depende de um servidor Windows com a estrutura `C:\Servicos`, o WinSW em `C:\Servicos\bin`, os repositórios dos sistemas no GitHub e, para a aba SQL, o SQL Server do ERP. Sem isso, dá para rodar os testes e abrir o painel apontado para uma pasta vazia (os serviços aparecem como não instalados).

Requisitos: Windows, Python 3.13, git.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r painel\requirements.txt -c constraints.txt

# configuração: copie e preencha com valores seus (todos os do exemplo são fictícios)
copy painel\.env.example painel\.env

# pasta que imita C:\Servicos, para não mexer em nada da máquina
$env:PAINEL_RAIZ = "$env:TEMP\painel-raiz"
.venv\Scripts\python painel\app.py definir-senha
.venv\Scripts\python painel\app.py
```

O painel escuta em `0.0.0.0` na porta `PORT` (padrão 8099 neste exemplo). O `servicos.json` deste repositório é fictício: quatro sistemas (`cadastro-nf`, `rota` com API e site, `aviso-chegada` e `wpp-gateway`) mais o próprio painel. O `config-comum.env.example` e o `docs/config-comum-erp-web.env.example` mostram as chaves comuns aos sistemas.

No servidor, a instalação de um serviço é:

```powershell
.\scripts\preparar-servico.ps1 -Id cadastro-nf -Modo producao
.\scripts\configurar-servidor.ps1            # só confere; -Aplicar corrige (como Administrador)
```

## Testes

```powershell
$env:PYTHONUTF8 = '1'
.venv\Scripts\python -m unittest discover -s tests
```

Rodam sem rede e sem banco: cada teste usa uma raiz temporária (`PAINEL_RAIZ`), e git, serviços e HTTP são simulados ou locais. Cobrem login, CSRF e perfis, fila de tarefas, homologação e volta automática, conferência de CI, health check e leitura de logs, histórico de reinícios, backup e limpeza, alertas e relatório, catálogo e histórico de objetos SQL (com um teste que lê todas as consultas e recusa comando de escrita), usuários dos sistemas, sessões ativas, WhatsApp e o script `migrar-env-comum.ps1` (este só no Windows, pelo `powershell.exe`). Os testes contra o banco real ficam desligados, a não ser com `SQL_TESTE_REAL=1`. O GitHub Actions (`.github/workflows/testes.yml`) roda a suíte em `windows-latest` a cada push e pull request, e o painel lê esse resultado antes de publicar.

## Estrutura

```
painel/            app Flask (app.py), monitor, homologação, backup, alertas, catálogo SQL
painel/static/     JavaScript e CSS das abas (sem framework, sem script inline)
painel/templates/  HTML (login e tela principal)
scripts/           PowerShell: preparar, remover e trocar serviço, conferir o servidor, tokens
tests/             unittest
docs/              configuração comum (config-comum.env)
servicos.json      cadastro dos sistemas (exemplo fictício)
```

---

Código publicado para avaliação técnica. Sem licença de uso.
Portfólio: https://matheusggl.pages.dev
