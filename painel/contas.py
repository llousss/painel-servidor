"""Usuários do próprio painel (perfis) e auditoria de quem fez o quê.

SQLite em <raiz>\\painel\\painel.db: tabelas `usuarios`, `auditoria`, `sessoes_painel` e `preferencias` (o que cada
pessoa ajustou na tela, ex.: a ordem do menu lateral, menu.py).

Perfis (cada um inclui o anterior):
- leitura: vê tudo, não muda nada (só a própria senha e a ordem do próprio menu);
- operador: iniciar/parar/reiniciar, "Já vi", verificar GitHub, gerar build, backup e e-mail de teste;
- admin: tudo (atualizar/voltar versão, homologação, aba SQL, usuários dos sistemas, reiniciar painel,
  usuários do painel e auditoria).

Primeira subida: sem nenhum usuário cadastrado, a senha antiga (PAINEL_SENHA_HASH do .env) vira o
usuário "admin". Trocar a senha, o perfil ou desativar encerra as sessões abertas daquele usuário
(campo `versao`, conferido a cada requisição).
"""
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta

from werkzeug.security import check_password_hash, generate_password_hash

import config

PERFIS = ('leitura', 'operador', 'admin')
NIVEL = {p: i for i, p in enumerate(PERFIS)}
NOMES_PERFIL = {'leitura': 'Leitura', 'operador': 'Operador', 'admin': 'Administrador'}
RE_LOGIN = re.compile(r'^[a-z][a-z0-9._-]{1,29}$')
SENHA_MIN = 10
LOGIN_INICIAL = 'admin'
DIAS_AUDITORIA = 400
# Hash qualquer para gastar o mesmo tempo quando o login não existe (não revelar quem existe).
_HASH_FALSO = generate_password_hash('nao-existe-' + 'x' * 16)
_lock = threading.Lock()
_criados = set()  # bancos com o schema já conferido neste processo (a sessão é conferida a cada requisição)


class Erro(Exception):
    """Erro de validação: a mensagem vai para a tela."""


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def caminho():
    return config.dados_dir() / 'painel.db'


def conectar(arq=None):
    arq = arq or caminho()
    arq.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(arq), timeout=10)
    conn.row_factory = sqlite3.Row
    if str(arq) in _criados:
        return conn
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS usuarios (
            login TEXT PRIMARY KEY, nome TEXT NOT NULL, hash TEXT NOT NULL, perfil TEXT NOT NULL,
            ativo INTEGER NOT NULL DEFAULT 1, versao INTEGER NOT NULL DEFAULT 1,
            criado_em TEXT NOT NULL, alterado_em TEXT, ultimo_login TEXT);
        CREATE TABLE IF NOT EXISTS auditoria (
            id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT NOT NULL, login TEXT, ip TEXT,
            acao TEXT NOT NULL, alvo TEXT, detalhe TEXT, status INTEGER);
        CREATE INDEX IF NOT EXISTS auditoria_quando ON auditoria (quando);
        CREATE TABLE IF NOT EXISTS sessoes_painel (
            nonce TEXT PRIMARY KEY, login TEXT NOT NULL, inicio TEXT NOT NULL, ativo_em TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS preferencias (
            login TEXT NOT NULL, chave TEXT NOT NULL, valor TEXT NOT NULL, alterado_em TEXT NOT NULL,
            PRIMARY KEY (login, chave));
    ''')
    _criados.add(str(arq))
    return conn


def _publico(r):
    d = {k: r[k] for k in ('login', 'nome', 'perfil', 'versao', 'criado_em', 'alterado_em', 'ultimo_login')}
    d['ativo'] = bool(r['ativo'])
    return d


def garantir_inicial(hash_antigo):
    """Sem usuários: cria "admin" com a senha antiga do .env. Devolve True se criou."""
    if not hash_antigo:
        return False
    with _lock:
        conn = conectar()
        try:
            if conn.execute('SELECT 1 FROM usuarios LIMIT 1').fetchone():
                return False
            with conn:
                conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, criado_em) VALUES (?, ?, ?, ?, ?)',
                             (LOGIN_INICIAL, 'Administrador (senha antiga do .env)', hash_antigo, 'admin', _agora()))
            return True
        finally:
            conn.close()


def existe_algum():
    conn = conectar()
    try:
        return conn.execute('SELECT 1 FROM usuarios LIMIT 1').fetchone() is not None
    finally:
        conn.close()


def autenticar(login, senha):
    """Usuário (dict público) se login/senha conferem e ele está ativo; senão None."""
    login = (login or '').strip().lower()
    conn = conectar()
    try:
        r = conn.execute('SELECT * FROM usuarios WHERE login = ?', (login,)).fetchone()
        if r is None:
            check_password_hash(_HASH_FALSO, senha or '')
            return None
        if not check_password_hash(r['hash'], senha or '') or not r['ativo']:
            return None
        with conn:
            conn.execute('UPDATE usuarios SET ultimo_login = ? WHERE login = ?', (_agora(), login))
        return _publico(r)
    finally:
        conn.close()


def obter(login):
    conn = conectar()
    try:
        r = conn.execute('SELECT * FROM usuarios WHERE login = ?', (login,)).fetchone()
        return _publico(r) if r else None
    finally:
        conn.close()


def listar():
    conn = conectar()
    try:
        return [_publico(r) for r in conn.execute('SELECT * FROM usuarios ORDER BY login')]
    finally:
        conn.close()


def _validar_senha(senha):
    if not isinstance(senha, str) or len(senha) < SENHA_MIN:
        raise Erro(f'A senha precisa de pelo menos {SENHA_MIN} caracteres.')
    if len(senha) > 200:
        raise Erro('Senha longa demais.')


def _validar_perfil(perfil):
    if perfil not in PERFIS:
        raise Erro('Perfil inválido.')


def _validar_nome(nome):
    nome = (nome or '').strip()
    if not nome or len(nome) > 60 or any(ord(c) < 32 for c in nome):
        raise Erro('Informe o nome (até 60 caracteres).')
    return nome


def criar(login, nome, perfil, senha):
    login = (login or '').strip().lower()
    if not RE_LOGIN.match(login):
        raise Erro('Login: minúsculas, números, ponto, hífen ou sublinhado (2 a 30, começando por letra).')
    nome = _validar_nome(nome)
    _validar_perfil(perfil)
    _validar_senha(senha)
    with _lock:
        conn = conectar()
        try:
            with conn:
                conn.execute('INSERT INTO usuarios (login, nome, hash, perfil, criado_em) VALUES (?, ?, ?, ?, ?)',
                             (login, nome, generate_password_hash(senha), perfil, _agora()))
        except sqlite3.IntegrityError:
            raise Erro(f'Já existe o usuário {login}.') from None
        finally:
            conn.close()
    return obter(login)


def _admins_ativos(conn, exceto=None):
    return conn.execute("SELECT COUNT(*) FROM usuarios WHERE perfil = 'admin' AND ativo = 1 AND login != ?",
                        (exceto or '',)).fetchone()[0]


def alterar(login, nome=None, perfil=None, ativo=None, senha=None):
    """Muda só o que vier (None = não mexe). Perfil, ativo e senha encerram as sessões do usuário."""
    with _lock:
        conn = conectar()
        try:
            r = conn.execute('SELECT * FROM usuarios WHERE login = ?', (login,)).fetchone()
            if r is None:
                raise Erro('Usuário não encontrado.')
            campos, valores, sair = [], [], False
            if nome is not None:
                campos.append('nome = ?')
                valores.append(_validar_nome(nome))
            if perfil is not None and perfil != r['perfil']:
                _validar_perfil(perfil)
                campos.append('perfil = ?')
                valores.append(perfil)
                sair = True
            if ativo is not None and bool(ativo) != bool(r['ativo']):
                campos.append('ativo = ?')
                valores.append(1 if ativo else 0)
                sair = True
            if senha is not None:
                _validar_senha(senha)
                campos.append('hash = ?')
                valores.append(generate_password_hash(senha))
                sair = True
            deixa_de_ser_admin = r['perfil'] == 'admin' and r['ativo'] and (
                (perfil is not None and perfil != 'admin') or ativo is False)
            if deixa_de_ser_admin and not _admins_ativos(conn, exceto=login):
                raise Erro('Precisa sobrar pelo menos um administrador ativo.')
            if not campos:
                return _publico(r)
            if sair:
                campos.append('versao = versao + 1')
            campos.append('alterado_em = ?')
            valores.append(_agora())
            with conn:
                conn.execute(f"UPDATE usuarios SET {', '.join(campos)} WHERE login = ?", (*valores, login))
        finally:
            conn.close()
    return obter(login)


def senha_confere(login, senha):
    """Só confere a senha de um usuário ativo (sem mexer em último login): ex.: redigitar para o terminal."""
    conn = conectar()
    try:
        r = conn.execute('SELECT hash, ativo FROM usuarios WHERE login = ?', (login,)).fetchone()
    finally:
        conn.close()
    if r is None:
        check_password_hash(_HASH_FALSO, senha or '')
        return False
    return bool(r['ativo']) and check_password_hash(r['hash'], senha or '')


def trocar_propria_senha(login, atual, nova):
    conn = conectar()
    try:
        r = conn.execute('SELECT hash FROM usuarios WHERE login = ?', (login,)).fetchone()
    finally:
        conn.close()
    if r is None or not check_password_hash(r['hash'], atual or ''):
        raise Erro('Senha atual incorreta.')
    return alterar(login, senha=nova)


def remover(login):
    with _lock:
        conn = conectar()
        try:
            r = conn.execute('SELECT perfil, ativo FROM usuarios WHERE login = ?', (login,)).fetchone()
            if r is None:
                raise Erro('Usuário não encontrado.')
            if r['perfil'] == 'admin' and r['ativo'] and not _admins_ativos(conn, exceto=login):
                raise Erro('Precisa sobrar pelo menos um administrador ativo.')
            with conn:
                conn.execute('DELETE FROM usuarios WHERE login = ?', (login,))
                conn.execute('DELETE FROM preferencias WHERE login = ?', (login,))
        finally:
            conn.close()


# --- preferências de tela ---
def preferencia(login, chave):
    conn = conectar()
    try:
        r = conn.execute('SELECT valor FROM preferencias WHERE login = ? AND chave = ?', (login, chave)).fetchone()
        return r['valor'] if r else None
    finally:
        conn.close()


def guardar_preferencia(login, chave, valor):
    """valor None apaga (volta ao padrão)."""
    conn = conectar()
    try:
        with conn:
            if valor is None:
                conn.execute('DELETE FROM preferencias WHERE login = ? AND chave = ?', (login, chave))
            else:
                conn.execute('INSERT OR REPLACE INTO preferencias (login, chave, valor, alterado_em) VALUES (?, ?, ?, ?)',
                             (login, chave, valor, _agora()))
    finally:
        conn.close()


def pode(perfil, minimo):
    return NIVEL.get(perfil, -1) >= NIVEL[minimo]


# --- auditoria ---
def registrar(login, ip, acao, alvo=None, detalhe=None, status=None):
    """Nunca derruba a requisição: auditoria que falha só vai para o log do painel."""
    try:
        conn = conectar()
        try:
            with conn:
                conn.execute('INSERT INTO auditoria (quando, login, ip, acao, alvo, detalhe, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
                             (_agora(), login, ip, acao, (alvo or '')[:300] or None, (detalhe or '')[:1000] or None, status))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('Falha ao gravar a auditoria')


def auditoria(limite=200, login=None, texto=None, desde=None, acoes=()):
    """`acoes`: códigos de ação que também valem para o `texto` (a tela mostra "Entrou", o banco guarda "login")."""
    sql, args = 'SELECT * FROM auditoria WHERE 1=1', []
    if login:
        sql += ' AND login = ?'
        args.append(login)
    if texto:
        sql += " AND (acao LIKE ? ESCAPE '\\' OR alvo LIKE ? ESCAPE '\\' OR detalhe LIKE ? ESCAPE '\\'"
        t = '%' + texto.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        args += [t, t, t]
        if acoes:
            sql += f" OR acao IN ({', '.join('?' * len(acoes))})"
            args += acoes
        sql += ')'
    if desde:
        sql += ' AND quando >= ?'
        args.append(desde)
    sql += ' ORDER BY id DESC LIMIT ?'
    args.append(max(1, min(int(limite), 2000)))
    conn = conectar()
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


# --- sessões do painel ---
# O cookie leva só um nonce; a sessão vale enquanto o nonce estiver aqui. "Sair" apaga o nonce (o cookie
# copiado antes não volta a valer), e a sessão vence em SESSAO_MAXIMA desde o login ou em SESSAO_OCIOSA sem
# uso de verdade (as consultas automáticas da tela a cada 5 s não contam: ver app._interativo).
SESSAO_MAXIMA = timedelta(hours=12)
SESSAO_OCIOSA = timedelta(hours=4)
_ATIVO_GRAVAR = timedelta(minutes=1)  # grava o "ativo_em" no máximo uma vez por minuto por sessão


def abrir_sessao(login, agora=None):
    agora = agora or datetime.now()
    nonce = secrets.token_urlsafe(32)
    conn = conectar()
    try:
        with conn:
            conn.execute('DELETE FROM sessoes_painel WHERE inicio < ? OR ativo_em < ?',
                         ((agora - SESSAO_MAXIMA).isoformat(timespec='seconds'),
                          (agora - SESSAO_OCIOSA).isoformat(timespec='seconds')))
            iso = agora.isoformat(timespec='seconds')
            conn.execute('INSERT INTO sessoes_painel (nonce, login, inicio, ativo_em) VALUES (?, ?, ?, ?)',
                         (nonce, login, iso, iso))
        return nonce
    finally:
        conn.close()


def conferir_sessao(nonce, login, interativo, agora=None):
    """A sessão ainda vale? Com `interativo`, marca o uso (só a cada minuto). Vencida é apagada."""
    if not nonce or not isinstance(nonce, str):
        return False
    agora = agora or datetime.now()
    conn = conectar()
    try:
        r = conn.execute('SELECT login, inicio, ativo_em FROM sessoes_painel WHERE nonce = ?', (nonce,)).fetchone()
        if not r or r['login'] != login:
            return False
        inicio, ativo = datetime.fromisoformat(r['inicio']), datetime.fromisoformat(r['ativo_em'])
        if agora - inicio > SESSAO_MAXIMA or agora - ativo > SESSAO_OCIOSA:
            with conn:
                conn.execute('DELETE FROM sessoes_painel WHERE nonce = ?', (nonce,))
            return False
        if interativo and agora - ativo >= _ATIVO_GRAVAR:
            with conn:
                conn.execute('UPDATE sessoes_painel SET ativo_em = ? WHERE nonce = ?',
                             (agora.isoformat(timespec='seconds'), nonce))
        return True
    finally:
        conn.close()


def fechar_sessao(nonce):
    if not nonce or not isinstance(nonce, str):
        return
    conn = conectar()
    try:
        with conn:
            conn.execute('DELETE FROM sessoes_painel WHERE nonce = ?', (nonce,))
    finally:
        conn.close()


def limpar_auditoria(agora=None):
    limite = ((agora or datetime.now()) - timedelta(days=DIAS_AUDITORIA)).isoformat(timespec='seconds')
    conn = conectar()
    try:
        with conn:
            return conn.execute('DELETE FROM auditoria WHERE quando < ?', (limite,)).rowcount
    finally:
        conn.close()
