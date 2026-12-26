"""Backup local: o zip gerado pelo painel restaura de verdade.

O test_devops já confere a geração e o testar_zip (CRC, SHA-256, integrity_check). Aqui o zip é
extraído numa pasta temporária, como numa restauração à mão, e cada arquivo é comparado com o original;
o banco SQLite restaurado abre e tem as mesmas linhas, mesmo tendo sido copiado com outra conexão aberta.

Não liga envio de e-mail nem destino fora do servidor (o teste só usa a pasta temporária).
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'painel'))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault('PAINEL_RAIZ', _TMP.name)
os.environ.setdefault('SECRET_KEY', 'teste')

import backup  # noqa: E402


class TestRestauracao(unittest.TestCase):
    def test_gera_confere_e_restaura_numa_pasta_temporaria(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            app = d / 'apps' / 'app1'
            (app / 'uploads').mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', str(app)], check=True)  # backup = o que está fora do git
            (app / '.env').write_text('CHAVE=valor\n', encoding='utf-8')
            (app / 'uploads' / 'nota fiscal.pdf').write_bytes(bytes(range(256)) * 400)  # binário, nome com espaço
            (app / 'cache.json').write_text('{"ação": "é"}', encoding='utf-8')
            banco = app / 'dados.db'
            aberto = sqlite3.connect(banco)  # o sistema continua com o banco aberto durante o backup
            aberto.execute('create table chamados (id integer primary key, texto text)')
            aberto.executemany('insert into chamados (texto) values (?)', [(f'chamado {i}',) for i in range(500)])
            aberto.commit()

            lista = [(app / r, f'apps/app1/{r.as_posix()}') for r in backup.dados_fora_do_git(app)]
            self.assertEqual(len(lista), 4)
            zip_ = d / 'backup.zip'
            m = backup.gerar_zip(zip_, lista, log=lambda *_: None)
            self.assertEqual(m['avisos'], [])
            self.assertTrue(backup.testar_zip(zip_, log=lambda *_: None)['ok'])

            restaurado = d / 'restaurado'
            with zipfile.ZipFile(zip_) as z:
                z.extractall(restaurado)
            for origem, nome in lista:
                copia = restaurado / nome
                self.assertTrue(copia.is_file(), nome)
                if origem != banco:
                    self.assertEqual(copia.read_bytes(), origem.read_bytes(), nome)
            conn = sqlite3.connect(restaurado / 'apps/app1/dados.db')
            try:
                self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0], 'ok')
                self.assertEqual(conn.execute('select count(*), max(texto) from chamados').fetchone(),
                                 aberto.execute('select count(*), max(texto) from chamados').fetchone())
            finally:
                conn.close()
                aberto.close()
            self.assertTrue((restaurado / 'manifest.json').is_file())


if __name__ == '__main__':
    unittest.main()
