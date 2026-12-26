"""Envio do backup ao Google Drive (painel/drive.py e backup.py), com um Drive de mentira no lugar da rede."""
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'painel'))
import backup  # noqa: E402
import config  # noqa: E402
import drive  # noqa: E402

PASTA = 'pasta_de_teste_123'


def resp(status, corpo=None, **cabecalhos):
    r = requests.Response()
    r.status_code = status
    r._content = corpo if isinstance(corpo, bytes) else json.dumps(corpo or {}).encode()
    r.headers.update(cabecalhos)
    return r


class DriveFalso:
    """Guarda os arquivos na memória. `falhas`: respostas (ou exceções) devolvidas antes, na ordem, para PUT."""

    def __init__(self, nomes=(), falhas=()):
        self.arquivos = {f'id{i}': {'name': n, 'trashed': False, 'dados': b''} for i, n in enumerate(nomes)}
        self.falhas = list(falhas)
        self.estragar = False
        self.status_lista = 200
        self.envio = None

    def request(self, metodo, url, params=None, data=None, headers=None, json=None, **_):
        assert params is None or params['supportsAllDrives'] == 'true'
        if metodo == 'POST':
            assert json['parents'] == [PASTA]
            self.envio = {'name': json['name'], 'dados': b'', 'total': int(headers['X-Upload-Content-Length'])}
            return resp(200, Location='https://envio/1')
        if metodo == 'PUT':
            return self._put(data, headers['Content-Range'])
        if metodo == 'PATCH':
            self.arquivos[url.rsplit('/', 1)[1]]['trashed'] = json['trashed']
            return resp(200)
        if params.get('alt') == 'media':
            r = resp(200)
            r._content, r.raw = False, io.BytesIO(self.arquivos[url.rsplit('/', 1)[1]]['dados'])
            return r
        return resp(self.status_lista, {'files': [{'id': k, 'name': a['name']} for k, a in self.arquivos.items() if not a['trashed']]})

    def _put(self, dados, faixa):
        falha = self.falhas.pop(0) if self.falhas else None
        e = self.envio
        if faixa.startswith('bytes */'):
            assert dados == b''
        else:
            inicio = int(re.match(r'bytes (\d+)-', faixa).group(1))
            assert inicio == len(e['dados']), 'bloco fora de ordem'
            if falha != 'perdeu':  # 'perdeu': o bloco nem chegou; outra falha: chegou, mas a resposta não voltou
                e['dados'] += dados
        if falha == 'perdeu' or isinstance(falha, Exception):
            raise falha if isinstance(falha, Exception) else requests.ConnectionError('caiu')
        if falha:
            return resp(falha)
        if len(e['dados']) == e['total']:
            corpo = e['dados'][:-1] if self.estragar else e['dados']
            self.arquivos['novo'] = {'name': e['name'], 'trashed': False, 'dados': corpo}
            return resp(200, {'id': 'novo', 'size': str(len(corpo)), 'md5Checksum': hashlib.md5(corpo).hexdigest()})
        return resp(308, **({'Range': f"bytes=0-{len(e['dados']) - 1}"} if e['dados'] else {}))

    def visiveis(self):
        return sorted(a['name'] for a in self.arquivos.values() if not a['trashed'])


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        for p in (mock.patch.dict(os.environ, {'PAINEL_RAIZ': str(self.raiz), 'BACKUP_DRIVE_PASTA': PASTA,
                                              'BACKUP_DRIVE_CREDENCIAL': ''}),
                  mock.patch.object(drive, 'BLOCO', 1000), mock.patch.object(config, 'servicos', lambda: []),
                  mock.patch.object(config, 'PAINEL_DIR', self.raiz / 'codigo')):
            p.start()
            self.addCleanup(p.stop)
        self.esperas = []

    def cliente(self, falso):
        return drive.Cliente(sessao=falso, dormir=self.esperas.append)


class TestEnvio(Base):
    def setUp(self):
        super().setUp()
        self.zip = self.raiz / 'backup-20261222-020000.zip'
        self.zip.write_bytes(os.urandom(3500))

    def test_envia_em_blocos_e_retoma(self):
        for falhas in ([], [None, 'perdeu'], [None, 503], [None, None, None, requests.ReadTimeout('x')], ['perdeu', 503, 'perdeu']):
            d = DriveFalso(falhas=falhas)
            self.assertEqual(self.cliente(d).enviar(self.zip, log=lambda *_: None), 'novo')
            self.assertEqual(d.arquivos['novo']['dados'], self.zip.read_bytes(), falhas)

    def test_desiste_sem_avanco(self):
        with self.assertRaisesRegex(drive.Erro, 'parou em 0%'):
            self.cliente(DriveFalso(falhas=['perdeu'] * 50)).enviar(self.zip, log=lambda *_: None)
        self.assertEqual(self.esperas, [2, 4, 8, 16, 32])

    def test_diferente_vai_para_a_lixeira(self):
        d = DriveFalso()
        d.estragar = True
        with self.assertRaisesRegex(drive.Erro, 'diferente do original'):
            self.cliente(d).enviar(self.zip, log=lambda *_: None)
        self.assertEqual(d.visiveis(), [])

    def test_pasta_por_link_e_chave_ruim(self):
        with mock.patch.dict(os.environ, {'BACKUP_DRIVE_PASTA': f'https://drive.google.com/drive/folders/{PASTA}?usp=sharing'}):
            self.assertEqual(drive.pasta(), PASTA)
        with mock.patch.dict(os.environ, {'BACKUP_DRIVE_PASTA': "x' or 1"}), self.assertRaises(drive.Erro):
            drive.pasta()
        with self.assertRaisesRegex(drive.Erro, 'Não consegui ler a chave'):
            drive.Cliente()
        chave = self.raiz / 'apps' / 'credenciais-backup.json'
        chave.parent.mkdir()
        chave.write_text('{"private_key": "SEGREDO", "client_email": "a@b", "token_uri": "x"}', encoding='utf-8')
        with self.assertRaises(drive.Erro) as cm:
            drive.Cliente()
        self.assertNotIn('SEGREDO', str(cm.exception))


class Ctx:
    def __init__(self):
        self.tarefa, self.meta, self.linhas = {'id': 't'}, {}, []

    def log(self, t=''):
        self.linhas.append(t)

    passo = log

    def falhar(self, t):
        raise RuntimeError(t)


class TestBackupComDrive(Base):
    def setUp(self):
        super().setUp()
        (self.raiz / 'apps').mkdir()
        for n in ('config-comum.env', 'credenciais.json', 'credenciais-backup.json'):
            (self.raiz / 'apps' / n).write_text('x', encoding='utf-8')

    def rodar(self, falso):
        ctx = Ctx()
        real = drive.Cliente
        with mock.patch.object(drive, 'Cliente', lambda: real(sessao=falso, dormir=lambda _: None)):
            return backup.tarefa_backup()(ctx), ctx

    def test_envia_limpa_e_confere_baixando(self):
        antigos = [f'backup-202601{d:02d}-020000.zip' for d in range(1, 29)]
        d = DriveFalso(antigos + ['planilha.xlsx', 'backup-antigo.zip'])
        r, ctx = self.rodar(d)
        self.assertIn('copiado para Google Drive', r)
        h = backup.historico()[0]
        self.assertTrue(h['ok'] and h['copiado'])
        # 7 diários (hoje + 22 a 28/01) e as semanas anteriores; nada que não seja backup-DATA.zip é tocado
        self.assertEqual(d.visiveis(), sorted(['backup-20260104-020000.zip', 'backup-20260111-020000.zip',
                                               'backup-20260118-020000.zip'] + antigos[22:]
                                              + [h['arquivo'], 'planilha.xlsx', 'backup-antigo.zip']))
        # a chave do Drive não vai no zip que ela protege
        import zipfile
        local = self.raiz / 'backup' / h['arquivo']
        with zipfile.ZipFile(local) as z:
            self.assertIn('apps/credenciais.json', z.namelist())
            self.assertNotIn('apps/credenciais-backup.json', z.namelist())
        local.unlink()  # já saiu da pasta local: "Conferir" baixa do Drive
        ctx, real = Ctx(), drive.Cliente
        with mock.patch.object(drive, 'Cliente', lambda: real(sessao=d)):
            self.assertIn('íntegro', backup.tarefa_testar(h['arquivo'])(ctx))
        self.assertEqual(backup.historico()[0]['teste']['onde'], 'Google Drive')
        self.assertEqual(list((self.raiz / 'backup').iterdir()), [])

    def test_falha_no_envio_reprova_e_nao_limpa(self):
        d = DriveFalso(['backup-20250101-020000.zip'], falhas=[403])
        with self.assertRaisesRegex(RuntimeError, 'Google Drive'):
            self.rodar(d)
        h = backup.historico()[0]
        self.assertFalse(h['ok'] or h['copiado'])
        self.assertEqual(d.visiveis(), ['backup-20250101-020000.zip'])
        self.assertTrue((self.raiz / 'backup' / h['arquivo']).is_file())

    def test_falha_na_limpeza_e_so_aviso(self):
        d = DriveFalso()
        d.status_lista = 403
        self.rodar(d)
        h = backup.historico()[0]
        self.assertTrue(h['ok'])
        self.assertIn('Limpeza do Drive falhou', h['avisos'][0])


if __name__ == '__main__':
    unittest.main()
