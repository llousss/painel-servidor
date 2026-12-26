# Cópia do backup no Google Drive

Opcional. Com `BACKUP_DRIVE_PASTA` no `.env` do painel, o zip de cada noite também vai para uma pasta de um drive
compartilhado, com uma conta de serviço do Google. O painel confere tamanho e MD5 do que chegou e guarda os diários e
os semanais definidos em `backup.manter` e `backup.manter_semanais` no `servicos.json`.

O zip leva a configuração dos sistemas. Trate a pasta como trata o servidor: acesso só para quem administra.

## Configurar

1. No Google Cloud, ative a Google Drive API e crie uma conta de serviço, sem papel no projeto, com uma chave JSON.
2. No Google Drive, adicione a conta como membro de um drive compartilhado só para isso (papel Gerente de conteúdo).
   Conta de serviço não tem espaço próprio: uma pasta do "Meu Drive" não serve.
3. Guarde a chave em `C:\Servicos\apps\credenciais-backup.json`, com acesso só para Administradores e SISTEMA. Ela não
   entra no zip.
4. Preencha `BACKUP_DRIVE_PASTA=` com o link ou o ID da pasta e reinicie o painel.
5. Aba Operação › **Fazer backup agora** e confira o arquivo no Drive.

## Se falhar

O backup aparece como "falhou" na aba Operação, com o motivo, e o zip continua na pasta local.

- **404**: pasta errada em `BACKUP_DRIVE_PASTA` ou a conta não é membro do drive.
- **403**: API do Drive desativada ou papel menor que Gerente de conteúdo.
- **Chave recusada**: chave apagada no Google Cloud ou relógio do servidor errado.
