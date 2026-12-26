# Painel do servidor

[![testes](https://github.com/llousss/painel-servidor/actions/workflows/testes.yml/badge.svg)](https://github.com/llousss/painel-servidor/actions/workflows/testes.yml)

Painel web e scripts PowerShell que transformam os sistemas internos cadastrados num `servicos.json` em serviços do Windows (WinSW) e os ligam, desligam, testam numa cópia isolada, publicam, copiam para backup e vigiam. O mesmo painel mapeia a rede local, os PCs e as impressoras do prédio.

> Cópia anonimizada de um sistema em produção numa transportadora: nomes, dados e endereços foram trocados; a lógica é a original.

## O problema

Os sistemas internos (sites, APIs, painéis e bots) rodavam como atalhos na pasta de inicialização do servidor: só funcionavam com alguém logado na máquina, e um sistema que caía de madrugada ficava fora até alguém perceber. Atualizar era copiar arquivos por cima da versão no ar, sem teste prévio, sem caminho de volta, sem backup conferido e sem alerta.

A mesma equipe cuida da rede local: precisa saber quem usa cada IP, achar dois aparelhos no mesmo endereço e trocar o toner antes de a impressora parar.

## Como funciona

```mermaid
flowchart LR
    A[servicos.json] --> B[preparar-servico.ps1<br/>serviço WinSW]
    G[GitHub<br/>commit + CI] --> C[Homologação<br/>git worktree + dados copiados]
    C --> D[Serviço de teste<br/>porta_teste, bots em DRY_RUN]
    D --> E[Publicar o commit testado<br/>ou voltar versão]
    B --> F[Painel Flask<br/>monitor, alertas, backup, auditoria]
    E --> F
    R[Rede local<br/>PCs, impressoras, IPs] -->|só leitura| F
    F --> K[Backup conferido<br/>pasta de rede e Drive opcional]
```

- Cada entrada do `servicos.json` diz repositório, tipo (`python` ou `node`), comando, porta, porta de teste, caminho de health check, dependências e quais dados copiar. O `scripts/preparar-servico.ps1` clona, instala as dependências, gera o XML do WinSW e instala o serviço `empresa-<id>`, que sobe com a máquina e reinicia se o processo cair.
- O painel (`painel/app.py`) coleta a cada ciclo o estado de cada serviço com `psutil` (CPU, memória, tempo no ar, porta aberta, health HTTP, erros novos no log, conexões ativas) e compara o commit em produção com o do GitHub e o resultado do GitHub Actions (`ci.py`).
- "Testar versão nova" (`homologacao.py`) cria um `git worktree` do commit escolhido em `apps-teste\<repo>`, copia os dados de produção que não estão no git (bancos SQLite pela API de backup, uploads, `.env`) e sobe um serviço `empresa-<id>-teste` na `porta_teste`, com as variáveis de `env_teste` (bots com `DRY_RUN=1`).
- "Publicar" só aceita uma homologação em situação `pronto` e publica exatamente o commit testado; se o serviço não voltar depois da troca, a versão anterior é restaurada (`acoes.py`, `trocar-para-producao.ps1`).
- As ações viram tarefas em filas independentes (`tarefas.py`): um deploy ou backup demorado não trava o reinício de outro sistema, e nunca há duas tarefas sobre o mesmo alvo.
- A aba Rede varre a sub-rede a partir do servidor (ping, ARP, NetBIOS e as páginas XML das impressoras), compara com o plano de faixas e aponta conflito de IP e aparelho sem cadastro (`rede.py`). Em cima disso ficam o inventário por sala com IP recomendado (`rede_inventario.py`), a leitura de toner e páginas por dia (`rede_impressoras.py`) e a migração de IPs com passo a passo no celular (`rede_migracao.py`). Nada é alterado nos aparelhos.
- A aba Comandos tem um catálogo fixo com parâmetros validados e um terminal PowerShell só para administrador, que pede a senha a cada execução e recusa acesso vindo de proxy ou túnel (`comandos.py`).
- Em volta disso: backup diário com conferência arquivo por arquivo, retenção diária e semanal e envio opcional ao Google Drive (`backup.py`, `drive.py`), alertas centralizados com carência de 3 minutos e e-mail opcional (`alertas.py`), relatório semanal de disponibilidade (`relatorio.py`), histórico de reinícios do servidor (`boots.py`), catálogo versionado dos objetos SQL do ERP (`catalogo_sql.py`, `sql_*.py`) e uma aba de WhatsApp que lê a API interna do gateway de mensagens (`whatsapp_gateway.py`).

## Telas

Capturas do modo demonstração (`scripts/demonstracao.py`): sistemas, pessoas, aparelhos, endereços e números são fictícios.

![Visão geral](docs/telas/visao-geral.png)
*Visão geral: máquina, contadores, o que precisa de atenção e os sistemas separados entre críticos e demais.*

![Operação](docs/telas/operacao.png)
*Operação: alertas, backup, relatório semanal, conferência do servidor e auditoria.*

![Rede: aparelhos](docs/telas/rede-aparelhos.png)
*Rede: busca por IP, nome, pessoa, sala ou MAC, com o que respondeu na última varredura.*

![Rede: mapa](docs/telas/rede-mapa.png)
*Mapa da sub-rede por faixa, com o próximo IP livre de cada uma.*

![Rede: impressoras](docs/telas/rede-impressoras.png)
*Impressoras: toner, previsão de término, páginas por dia e qual usar quando uma para.*

![WhatsApp](docs/telas/whatsapp.png)
*WhatsApp: perguntas que esperam resposta, conversas e entregas que falharam.*

<img src="docs/telas/campo.png" alt="Modo em campo" width="300">

*Modo em campo, no celular: a fila de aparelhos para trocar de IP.*

## Decisões técnicas

- Testar numa cópia, nunca na produção — a versão nova roda num `git worktree` separado, com cópia consistente dos bancos e bots em simulação; dá para usar o sistema novo com dados reais sem tocar no que está no ar.
- CI vermelho exige confirmação por escrito — o painel não bloqueia, mas exige que a pessoa confirme que quer instalar mesmo assim; nos serviços marcados como `critico`, publicar exige digitar o nome do repositório. A ação fica registrada.
- Token do GitHub nunca vai para o disco do clone — ele é passado a cada comando `git` por variáveis `GIT_CONFIG_*` (`http.extraheader`) e descartado; o `.git/config` dos clones não guarda credencial (`git_ops.py`).
- Perfis conferidos no servidor e auditoria de 400 dias — leitura, operador e administrador são verificados em cada rota, não só na tela; toda ação fica gravada com usuário e resultado por 400 dias (`contas.py`).
- Sessão guardada no servidor — o login do painel vale no máximo 12 horas e cai depois de 4 horas parado; como a sessão fica no banco, encerrar vale na hora (`contas.py`).
- "Sem resposta" não é "desligado" — quando um trecho da rede cai, tudo que está atrás dele some junto; o painel separa aparelho fora do ar de caminho indisponível antes de acusar a impressora (`rede_impressoras.py`).
- Uma lista só de problemas — a tela e os alertas por e-mail partem das mesmas condições e dos mesmos limites (`atencao.py`, `alertas.py`).
- O servidor descrito como código — permissões de pasta, serviços, tarefa de reinício diário e regras de firewall ficam em scripts que conferem a máquina e só corrigem com `-Aplicar` (`configurar-servidor.ps1`).
- Configuração em camadas — variável do processo, depois `.env` da pasta do sistema, depois um `config-comum.env` compartilhado; o log registra só os caminhos usados, nunca os valores (`configuracao.py`, `docs/config-comum.md`).

## Stack

Python 3.13, Flask, Waitress, psutil, SQLite, pyodbc (só leitura do catálogo do SQL Server), google-auth e requests (envio do backup), JavaScript sem framework com CSP restrita, PowerShell 5.1, WinSW, git e API do GitHub (versões e Actions).

## Como rodar

Requisitos: Windows, Python 3.13 e git.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r painel\requirements.txt -c constraints.txt
```

### Demonstração

```powershell
.venv\Scripts\python scripts\demonstracao.py
```

Abra http://127.0.0.1:8199 e entre com `carla` / `demonstracao`. Os dados são fictícios e ficam numa pasta temporária. A demonstração não lê `.env`, não consulta serviços, rede, GitHub, banco, WhatsApp nem e-mail, e recusa toda ação que mudaria algo na máquina. A aba SQL mostra só um aviso, porque depende do repositório de objetos SQL.

### Uso real

Depende de um servidor Windows com a estrutura `C:\Servicos`, o WinSW em `C:\Servicos\bin`, os repositórios dos sistemas no GitHub e, para a aba SQL, o SQL Server do ERP.

```powershell
# configuração: copie e preencha com valores seus (todos os do exemplo são fictícios)
copy painel\.env.example painel\.env
.venv\Scripts\python painel\app.py definir-senha
.venv\Scripts\python painel\app.py
```

O painel escuta em `0.0.0.0` na porta `PORT` (padrão 8099 neste exemplo) e, ao subir, começa a varrer a sub-rede configurada em `servicos.json`. `PAINEL_RAIZ` troca a pasta `C:\Servicos` por outra. O `servicos.json` e o `rede-inicial.json` deste repositório são fictícios: quatro sistemas (`cadastro-nf`, `rota` com API e site, `aviso-chegada` e `wpp-gateway`), o próprio painel e uma sub-rede da faixa reservada para documentação. O `config-comum.env.example` e o `docs/config-comum-erp-web.env.example` mostram as chaves comuns aos sistemas.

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

Rodam sem rede e sem banco: cada teste usa uma raiz temporária (`PAINEL_RAIZ`), e git, serviços e HTTP são simulados ou locais. Cobrem login, CSRF e perfis, fila de tarefas, homologação e volta automática, conferência de CI, health check e leitura de logs, histórico de reinícios, backup e limpeza, alertas e relatório, catálogo e histórico de objetos SQL (com um teste que lê todas as consultas e recusa comando de escrita), usuários dos sistemas, sessões ativas, WhatsApp, rede (varredura, inventário, impressoras e migração de IPs), comandos, envio ao Drive e o script `migrar-env-comum.ps1` (este só no Windows, pelo `powershell.exe`). Os testes contra o banco real ficam desligados, a não ser com `SQL_TESTE_REAL=1`. O GitHub Actions (`.github/workflows/testes.yml`) roda a suíte em `windows-latest` a cada push e pull request, e o painel lê esse resultado antes de publicar.

## Estrutura

```
painel/            app Flask (app.py), monitor, homologação, backup, alertas, rede, comandos, catálogo SQL
painel/static/     JavaScript e CSS das abas (sem framework, sem script inline)
painel/templates/  HTML (login e tela principal)
scripts/           PowerShell: preparar, remover e trocar serviço, conferir o servidor, tokens; demonstracao.py
tests/             unittest
docs/              configuração comum, backup no Google Drive, telas
servicos.json      cadastro dos sistemas (exemplo fictício)
rede-inicial.json  plano de IPs carregado no primeiro uso (exemplo fictício)
```

---

Código publicado para avaliação técnica. Sem licença de uso.
Portfólio: https://matheusggl.pages.dev
