"""Envio do backup para uma pasta do Google Drive (drive compartilhado) com uma conta de serviço.

O serviço do painel roda como LocalSystem e não enxerga o G:\\ do Drive para computador, por isso vai pela API.
No .env do painel: BACKUP_DRIVE_PASTA (ID ou link da pasta; sem ela o envio fica desligado) e, se a chave não estiver
em <raiz>\\apps\\credenciais-backup.json, BACKUP_DRIVE_CREDENCIAL com o caminho.

A conta de serviço precisa ser "Gerente de conteúdo": envia e manda para a lixeira. Não exclui de vez, então quem
tomar o servidor não destrói as cópias (a lixeira do drive compartilhado guarda 30 dias).
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

import config

API = 'https://www.googleapis.com/drive/v3/files'
ENVIO = 'https://www.googleapis.com/upload/drive/v3/files'
ESCOPO = 'https://www.googleapis.com/auth/drive'  # drive.file não enxerga uma pasta criada por outra pessoa
BLOCO = 8 * 2**20  # múltiplo de 256 KB (exigência do envio retomável)
TIMEOUT = 120
TENTATIVAS = 6  # seguidas sem avançar; a espera dobra: 2, 4, 8, 16, 32 s
RE_ID = re.compile(r'^[A-Za-z0-9_-]{10,}$')
RE_LINK = re.compile(r'/folders/([A-Za-z0-9_-]{10,})')


class Erro(Exception):
    pass


def ligado():
    return bool(os.environ.get('BACKUP_DRIVE_PASTA', '').strip())


def pasta():
    valor = os.environ.get('BACKUP_DRIVE_PASTA', '').strip()
    m = RE_LINK.search(valor)
    valor = m.group(1) if m else valor
    if not RE_ID.match(valor):
        raise Erro('BACKUP_DRIVE_PASTA no .env do painel não é o ID nem o link de uma pasta do Drive.')
    return valor


def link():
    try:
        return f'https://drive.google.com/drive/folders/{pasta()}'
    except Erro:
        return None


def credencial():
    return Path(os.environ.get('BACKUP_DRIVE_CREDENCIAL', '').strip() or config.raiz() / 'apps' / 'credenciais-backup.json')


def _transitorio(resp):
    if resp.status_code == 429 or resp.status_code >= 500:
        return True
    return resp.status_code == 403 and 'ateLimitExceeded' in resp.text  # rateLimitExceeded / userRateLimitExceeded


class Cliente:
    def __init__(self, sessao=None, dormir=time.sleep):
        self.pasta = pasta()
        self.dormir = dormir
        self.conta = ''
        self.sessao = sessao or self._entrar()

    def _entrar(self):
        try:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2.service_account import Credentials
        except ImportError:
            raise Erro('Falta a dependência google-auth no painel: rode o pip install do requirements.txt.') from None
        caminho = credencial()
        try:
            info = json.loads(caminho.read_text(encoding='utf-8-sig'))
            cred = Credentials.from_service_account_info(info, scopes=[ESCOPO])
        except OSError as e:
            raise Erro(f'Não consegui ler a chave da conta de serviço em {caminho}: {e.strerror or e}') from None
        except (ValueError, KeyError, TypeError, AttributeError):  # sem o detalhe: poderia trazer pedaço da chave
            raise Erro(f'{caminho} não é uma chave JSON de conta de serviço.') from None
        self.conta = cred.service_account_email
        return AuthorizedSession(cred)

    def _uma(self, metodo, url, **kw):
        """Uma chamada. None = falha passageira (rede, 429, 5xx)."""
        import requests
        from google.auth import exceptions as gexc
        try:
            r = self.sessao.request(metodo, url, timeout=TIMEOUT, allow_redirects=False, **kw)
        except gexc.RefreshError as e:
            if getattr(e, 'retryable', False):
                return None
            raise Erro('O Google recusou a chave da conta de serviço (apagada, desativada ou relógio do servidor errado).') from e
        except (requests.RequestException, gexc.TransportError):
            return None
        return None if _transitorio(r) else r

    def _pedir(self, metodo, url, ok=(200,), **kw):
        for i in range(TENTATIVAS):
            if i:
                self.dormir(2 ** i)
            r = self._uma(metodo, url, **kw)
            if r is not None:
                if r.status_code not in ok:
                    raise self._erro(r)
                return r
        raise Erro('O Google Drive não respondeu depois de várias tentativas.')

    def _erro(self, r):
        try:
            detalhe = r.json()['error']['message']
        except (ValueError, KeyError, TypeError):
            detalhe = r.text[:200]
        dica = ''
        if r.status_code == 404:
            dica = f' Confira o BACKUP_DRIVE_PASTA e se a conta {self.conta} tem acesso à pasta.'
        elif r.status_code == 403:
            dica = f' Confira se a API do Drive está ativada e se {self.conta} é Gerente de conteúdo.'
        return Erro(f'Google Drive respondeu {r.status_code}: {detalhe}{dica}')

    def enviar(self, caminho, log=print):
        """Envio retomável, em blocos. Confere tamanho e MD5 calculados pelo Google. Devolve o ID do arquivo."""
        caminho = Path(caminho)
        total = caminho.stat().st_size
        r = self._pedir('POST', ENVIO, params={'uploadType': 'resumable', 'supportsAllDrives': 'true',
                                               'fields': 'id,size,md5Checksum'},
                        headers={'X-Upload-Content-Type': 'application/zip', 'X-Upload-Content-Length': str(total)},
                        json={'name': caminho.name, 'parents': [self.pasta], 'mimeType': 'application/zip'})
        sessao_envio = r.headers['Location']
        feito = self._enviar_blocos(sessao_envio, caminho, total, log)
        md5 = hashlib.md5(usedforsecurity=False)  # é o que a API do Drive informa; não é proteção, é conferência
        with open(caminho, 'rb') as f:
            for bloco in iter(lambda: f.read(1 << 20), b''):
                md5.update(bloco)
        if feito.get('md5Checksum') != md5.hexdigest() or int(feito.get('size') or -1) != total:
            self.lixeira(feito['id'])
            raise Erro('O arquivo que chegou ao Drive é diferente do original (MD5 ou tamanho). Foi para a lixeira.')
        return feito['id']

    def _enviar_blocos(self, url, caminho, total, log):
        pos, falhas, avisado = 0, 0, 0
        perguntar = False
        with open(caminho, 'rb') as f:
            while True:
                if perguntar:  # depois de uma falha: até onde o Google recebeu?
                    r = self._uma('PUT', url, headers={'Content-Range': f'bytes */{total}'}, data=b'')
                else:
                    f.seek(pos)
                    dados = f.read(BLOCO)
                    r = self._uma('PUT', url, data=dados,
                                  headers={'Content-Range': f'bytes {pos}-{pos + len(dados) - 1}/{total}'})
                if r is not None and r.status_code in (200, 201):
                    return r.json()
                if r is not None and r.status_code != 308:
                    raise self._erro(r)
                antes = pos
                if r is not None:
                    faixa = r.headers.get('Range')  # "bytes=0-8388607"; sem Range: nada recebido
                    pos = int(faixa.rsplit('-', 1)[1]) + 1 if faixa else 0
                perguntar = r is None
                if pos > antes:
                    falhas = 0
                    if pos * 4 // total > avisado:
                        avisado = pos * 4 // total
                        log(f'Enviado: {avisado * 25}%')
                    continue
                falhas += 1
                if falhas >= TENTATIVAS:
                    raise Erro(f'O envio ao Google Drive parou em {pos * 100 // total}% depois de várias tentativas.')
                self.dormir(2 ** falhas)

    def listar(self):
        """[{'id', 'name'}] dos arquivos da pasta (fora da lixeira)."""
        saida, pagina = [], None
        while True:
            params = {'q': f"'{self.pasta}' in parents and trashed = false", 'fields': 'nextPageToken,files(id,name)',
                      'pageSize': '1000', 'supportsAllDrives': 'true', 'includeItemsFromAllDrives': 'true'}
            if pagina:
                params['pageToken'] = pagina
            d = self._pedir('GET', API, params=params).json()
            saida += d.get('files', [])
            pagina = d.get('nextPageToken')
            if not pagina:
                return saida

    def lixeira(self, arquivo_id):
        self._pedir('PATCH', f'{API}/{arquivo_id}', params={'supportsAllDrives': 'true', 'fields': 'id'},
                    json={'trashed': True})

    def baixar(self, arquivo_id, destino):
        import requests
        r = self._pedir('GET', f'{API}/{arquivo_id}', params={'alt': 'media', 'supportsAllDrives': 'true'}, stream=True)
        try:
            with r, open(destino, 'wb') as f:
                for bloco in r.iter_content(1 << 20):
                    f.write(bloco)
        except requests.RequestException as e:
            raise Erro(f'O download do Google Drive caiu: {type(e).__name__}') from e
