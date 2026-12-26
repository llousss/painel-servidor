# Configuração comum (`config-comum.env`)

Objetivo: parar de montar e copiar `.env` a cada publicação. As chaves iguais para vários sistemas
(Google/Gemini e banco do ERP) ficam num arquivo só, o `config-comum.env`. O `.env` de cada sistema
fica apenas com o que é dele, ou nem existe.

No exemplo do `servicos.json`, dois sistemas leem o arquivo: **Cadastro de NF** (`cadastro-nf`, usa IA e
banco) e a **Auditoria do aviso de chegada** (`aviso-chegada`, só banco).

## Regra de carregamento (`configuracao.py`)

`configuracao.carregar(base_dir)` é o mesmo arquivo em todos os sistemas.
Quem vem antes ganha, e nada é sobrescrito:

1. a variável de ambiente real do processo (ex.: `PORT` do WinSW);
2. o `.env` da pasta do sistema (`base_dir`: a pasta do `app.py` ou do `.exe`);
3. o `config-comum.env` mais próximo, procurado em `base_dir` e em até 3 pastas acima. A busca para no
   primeiro arquivo encontrado e na raiz do drive. Se a variável `CONFIG_COMUM_ENV` estiver definida,
   ela aponta o arquivo e a busca é desligada.

Outras regras:

- **Chave vazia:** `CHAVE=` vazio no `.env` local conta como definido e esconde o valor do
  `config-comum.env`. Já uma linha só com o nome, sem `=`, é ignorada.
- **Credenciais:** o `GOOGLE_APPLICATION_CREDENTIALS` relativo vale a partir da pasta do arquivo
  que definiu a chave. Se ninguém definir a chave, vale o `credenciais.json` de `base_dir` e,
  se não houver, o que estiver ao lado do `config-comum.env`.
- **Log:** o app registra na inicialização só os caminhos dos arquivos usados, nunca os valores.
  - No servidor, a linha `Configuração: ...` vai para o `*.out.log`.
  - No ERP web, os caminhos vão para o `inicializacao.log`, ao lado do exe.
- **Sem `config-comum.env`:** o comportamento é igual ao de antes.
- **Onde o arquivo nunca vai:** no git (`*.env` e `credenciais*.json` estão no `.gitignore`) e no
  zip ou `dist` do build. O `_vai_no_zip` do painel e o `build_erp_web.ps1` barram o arquivo.

## Servidor

```
C:\Servicos\apps\
  config-comum.env      Google/Gemini + banco "Ambiente 1" (ACL: Administradores + SYSTEM)
  credenciais.json      service account (mesma ACL)
  cadastro-nf\app\      .env só com o que é do sistema (2 níveis abaixo)
  aviso-chegada\painel\  idem
```

Modelo do arquivo: `config-comum.env.example`, na raiz deste repositório.

### `scripts\migrar-env-comum.ps1`

O script roda em **simulação** por padrão e só grava com `-Aplicar`. O que ele faz:

1. Lê os `.env` dos serviços escolhidos. O padrão é `cadastro-nf` e `aviso-chegada`, que precisam
   ter `"config_comum": true` no `servicos.json`.
2. Leva para o `config-comum.env` as chaves `GOOGLE_*`, `GEMINI_*` e `DB_*` que existem em **todos**
   eles com o **mesmo valor**. Se o `credenciais.json` for o mesmo arquivo em todos, ele vai para o
   lado do `config-comum.env`.
3. Mantém no `.env` local a chave que tiver valor diferente, que não existir em todos os serviços
   ou que já estiver diferente no `config-comum.env`. A lista mostra só o nome da chave e o motivo.
4. Confere se a configuração efetiva de cada sistema fica igual à de antes. Se algo mudaria, não
   grava nada.
5. Com `-Aplicar`, antes de gravar:
   - exige o código novo publicado (`configuracao.py`) e PowerShell como Administrador;
   - faz o backup `.env.bak-AAAAMMDD-HHMM` de cada `.env` e remove do local as chaves que foram
     para o comum. Sem essa remoção, o local continuaria ganhando.
6. Reinicia os serviços instalados pelo restart do WinSW, como o painel, e confere a porta, o
   health e a linha `Configuração:` do log. Se um serviço não voltar, o script restaura o `.env`
   dele do backup e reinicia de novo.

### `preparar-servico.ps1`

Se o serviço tem `config_comum` e o `C:\Servicos\apps\config-comum.env` existe, o script não copia o
`.env` nem o `credenciais.json` do legado. Se o `config-comum.env` não existe, a cópia continua como
antes.

O motivo: o `.env` do legado (`pasta antiga de cada sistema`) é o completo. Copiado para um clone novo,
ou com `-AtualizarDados`, ele voltaria a ganhar do `config-comum.env` e uma troca central deixaria de
pegar. Tirar os dois itens do `copiar` resolveria o mesmo problema, mas quebraria um servidor novo
ou a volta atrás, quando ainda não há `config-comum.env`. Com a condição, os dois casos funcionam.

Se sobrou alguma chave só do sistema no `.env` local e o clone for recriado, recrie o `.env` só com
ela. O backup `.env.bak-*` tem tudo.

### Passo a passo no servidor (PowerShell como Administrador, na própria máquina ou por acesso remoto)

1. Publique o código novo pelo painel:
   - **Atualizar infra**, depois **Reiniciar painel**;
   - **Atualizar** o `cadastro-nf` e o `aviso-chegada`, primeiro em teste e depois em produção.
   - Sem `config-comum.env`, nada muda. No log (`C:\Servicos\logs\<id>\empresa-<id>.out.log`) deve
     aparecer `Configuração: C:\Servicos\apps\...\.env`.
2. Rode a simulação e confira a lista:
   ```powershell
   cd C:\Servicos\infra\scripts
   .\migrar-env-comum.ps1
   ```
3. Aplique:
   ```powershell
   .\migrar-env-comum.ps1 -Aplicar
   ```
   - O resultado esperado é `OK` nos dois serviços, com a linha
     `Configuração: ...\.env, C:\Servicos\apps\config-comum.env`.
   - Se o `.env` local ficou sem nenhuma chave, a linha mostra só o `config-comum.env`.
4. Valide cada sistema com uma operação real: uma NF-e em PDF no Cadastro de NF e a tela do dia
   na auditoria do aviso de chegada.
5. Para voltar atrás, restaure os backups e reinicie pelo painel:
   ```powershell
   Copy-Item <pasta>\.env.bak-AAAAMMDD-HHMM <pasta>\.env -Force
   ```
   O `config-comum.env` pode ficar onde está, porque o `.env` completo vence ele.
   - O **Voltar versão** do painel para um commit anterior ao `configuracao.py` é recusado
     enquanto o `.env` local não tiver todas as chaves do `config-comum.env`. O código antigo só lê o
     `.env` local, e o sistema subiria "verde" mas sem banco e sem IA. Restaure o `.env.bak-*`
     primeiro e depois volte a versão.
6. Depois de validar, apague os `.env.bak-*`, que têm segredos, e o `credenciais.json` das pastas
   dos sistemas, que deixou de ser usado.

Para trocar uma chave (ex.: `GEMINI_MODEL`), edite o `C:\Servicos\apps\config-comum.env` e reinicie
os dois serviços pelo painel.

## ERP web (fluxo A: pasta comum acima das versões)

```
...\empresa\
  config-comum.env                              "Ambiente 2" + Google/Gemini
  credenciais.json
  cadastro-nf-erpweb-20260925-1400-abc1234\     extraído do zip do painel
```

O zip do painel já vem com a pasta versionada na raiz. O exe fica 1 nível abaixo do
`config-comum.env`, dentro do limite de 3.

**Uma vez só:**

1. Crie `...\empresa\` no ERP web.
2. Coloque lá o `config-comum.env`, copiado de `docs\config-comum-erp-web.env.example` com os valores reais
   no lugar dos `<...>`.
3. Coloque lá também o `credenciais.json`.
4. Confirme que o usuário final da sessão ERP web tem permissão de leitura nessa pasta.

**Cada versão nova:**

1. No painel, gere o build e baixe o zip.
2. Extraia o zip dentro de `...\empresa\`. Não se copia mais nenhum arquivo.
3. Aponte o atalho do ERP web para o `.exe` novo.
4. Abra o sistema uma vez e confira o `inicializacao.log` da pasta nova. A linha `Configuração:`
   deve mostrar `...\empresa\config-comum.env`, e a linha `Credenciais:`, `...\empresa\credenciais.json`.

**Voltar atrás:** reaponte o atalho para a pasta anterior, que continua intacta.

**Testar uma versão com um valor diferente:** crie um `.env` só com essa chave dentro da pasta
daquela versão. Ele vale só para ela.

## Próximos sistemas

Para outro sistema passar a ler o `config-comum.env`:

1. Copie o `configuracao.py` para ele e troque o `load_dotenv(...)` por
   `configuracao.carregar(base_dir)`, sem `override`.
2. Marque `"config_comum": true` no `servicos.json`.
3. Rode a migração com `-Ids <id>`. Uma chave nova só entra no comum se todos os sistemas que já
   leem o arquivo tiverem essa chave, porque senão ela mudaria a configuração deles.

