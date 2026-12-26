"""Inventário de PCs por sala (aba Rede e "Cadastrar PCs" no modo em campo do celular): em que sala fica cada PC,
quem usa, em quais impressoras imprime e o IP fixo recomendado.

O painel não altera nada nos PCs: aqui só se anota. A identidade do aparelho é o MAC (o IP muda); quem não tem MAC
legível entra pelo nome do Windows.

Tabelas (painel.db; criadas aqui, sem mexer nas de rede.py e rede_migracao.py):
- rede_salas: nome e andar;
- rede_dispositivos: um por aparelho (pc, notebook, impressora, outro), com MAC único, sala, responsável (só o nome),
  conexão (Wi-Fi ou cabo), IP atual, IP planejado (único, reservado ao salvar), origem (manual/importado/script) e
  versão (trava otimista: ação sobre versão velha volta 409);
- rede_impressoras_uso: em quais impressoras cada PC imprime (N:N).
Carga, uma vez só (rede_meta 'inventario_importado'): as salas do prédio, os rede_ips com MAC (e as impressoras do
plano mesmo sem MAC) e os PCs digitados nos itens da migração de IPs, quando o nome bate com um PC.
Impressoras, sempre (a cada leitura do inventário e antes de salvar um PC): as cadastradas depois na aba Rede ou na
migração entram como aparelho (para aparecer em "Impressoras que usa"), menos as removidas do inventário de propósito
(rede_meta 'impressora_removida:<MAC ou nome>'); migração concluída passa o IP atual do IP antigo para o novo.

IP recomendado: o próximo livre no bloco de IPs da sala do PC (rede_salas.ip_inicio/ip_fim, dentro das faixas marcadas
"para PCs" em rede_faixas.para_pcs); com o bloco cheio, ou sala sem bloco, o próximo livre da sobra (faixa de PCs fora
de qualquer bloco). Livre = sem nada cadastrado, planejado, visto na última varredura ou nos últimos 30 dias. IP do
bloco de outra sala não é aceito. Reservado só ao salvar, dentro do lock: quem salvar depois com o mesmo IP recebe 409
com uma nova sugestão. Um PC que já tem IP planejado o mantém enquanto não muda de sala.
"""
import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

import rede
import rede_migracao

log = logging.getLogger(__name__)

TIPOS = {'pc': 'PC', 'notebook': 'Notebook', 'impressora': 'Impressora', 'outro': 'Outro'}
CONEXOES = {'wifi': 'Wi-Fi', 'cabo': 'Cabo'}
ORIGENS = {'manual': 'Cadastro na tela', 'importado': 'Importado da aba Rede', 'script': 'Coleta por script'}
SALAS_INICIAIS = (('FINANCEIRO', '1º andar'), ('DIRETORIA', '1º andar'), ('COMERCIAL', '1º andar'), ('COMPRAS', '1º andar'),
                  ('OPERACIONAL', 'Térreo'), ('RH', 'Térreo'))
# Bloco de IPs de cada sala (último octeto), marcado uma vez só ('blocos_salas' em rede_meta): 6 por sala em .53-.88;
# .89-.92 e .98-.102 ficam de sobra (TI e sala que encher). Admin muda em "Salas".
BLOCOS_INICIAIS = {'FINANCEIRO': (53, 58), 'DIRETORIA': (59, 64), 'COMERCIAL': (65, 70), 'COMPRAS': (71, 76),
                   'OPERACIONAL': (77, 82), 'RH': (83, 88)}
CATEGORIA_TIPO = {'pc': 'pc', 'notebook': 'notebook', 'impressora': 'impressora'}
DIAS_VISTOS = 30
DIAS_ALERTA = 7
MAX_IMPRESSORAS = 20
MAC_ALEATORIO = ('O MAC {mac} é aleatório (o Windows troca o endereço do Wi-Fi para privacidade): com ele o painel não '
                 'reconhece o PC e o MAC muda de novo. No PC: Configurações → Rede e Internet → Wi-Fi → Propriedades da '
                 'rede da empresa → "Endereço de hardware aleatório": Desativado. Depois desligue e ligue o Wi-Fi e anote o '
                 'MAC novo (ipconfig /all, "Endereço Físico" do adaptador Wi-Fi).')

_criados = set()


class IpTomado(rede_migracao.Conflito):
    """O IP sugerido foi reservado por outra pessoa enquanto esta preenchia: 409 com uma sugestão nova."""

    def __init__(self, texto, sugestao):
        super().__init__(texto)
        self.sugestao = sugestao


def _agora():
    return datetime.now().isoformat(timespec='seconds')


def _ip(valor, rd):
    """IP como o painel manda (número inteiro) ou digitado ('58', '.58', '203.0.113.58')."""
    if isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor < 2 ** 32:
        valor = rede.ip_txt(valor)
    return rede.normalizar_ip(valor, rd)


def _chave(nome):
    return re.sub(r'\s+', ' ', str(nome or '')).strip().casefold()


def _aleatorio(mac):
    return bool(mac) and bool(int(mac[1], 16) & 2)


# ---------- banco ----------
def _garantir(conn):
    if str(rede.contas.caminho()) in _criados:
        return
    rede_migracao._garantir(conn)  # tabelas e carga inicial da migração antes (a importação lê os PCs de lá)
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS rede_salas (
            id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL COLLATE NOCASE UNIQUE, andar TEXT,
            ordem INTEGER, versao INTEGER NOT NULL DEFAULT 1, alterado_em TEXT, alterado_por TEXT,
            ip_inicio INTEGER, ip_fim INTEGER);
        CREATE TABLE IF NOT EXISTS rede_dispositivos (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, nome TEXT NOT NULL, mac TEXT UNIQUE,
            sala INTEGER REFERENCES rede_salas (id), responsavel TEXT, conexao TEXT, ip_atual INTEGER,
            ip_planejado INTEGER UNIQUE, obs TEXT, origem TEXT NOT NULL DEFAULT 'manual',
            versao INTEGER NOT NULL DEFAULT 1, criado_em TEXT, criado_por TEXT, alterado_em TEXT, alterado_por TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS rede_dispositivos_nome ON rede_dispositivos (tipo, nome COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS rede_impressoras_uso (
            pc INTEGER NOT NULL REFERENCES rede_dispositivos (id) ON DELETE CASCADE,
            impressora INTEGER NOT NULL REFERENCES rede_dispositivos (id) ON DELETE CASCADE,
            criado_em TEXT, criado_por TEXT, PRIMARY KEY (pc, impressora));
        CREATE INDEX IF NOT EXISTS rede_impressoras_uso_imp ON rede_impressoras_uso (impressora);
    ''')
    # banco de antes do bloco por sala: cria as colunas (outra conexão pode ter criado ao mesmo tempo)
    colunas = {c['name'] for c in conn.execute('PRAGMA table_info(rede_salas)')}
    for col in ('ip_inicio', 'ip_fim'):
        if col not in colunas:
            try:
                with conn:
                    conn.execute(f'ALTER TABLE rede_salas ADD COLUMN {col} INTEGER')
            except sqlite3.OperationalError as e:
                if 'duplicate column' not in str(e):
                    raise
    with conn:
        # a marca entra primeiro: segura a escrita, e uma segunda conexão ao mesmo tempo não importa de novo
        if conn.execute("INSERT OR IGNORE INTO rede_meta VALUES ('inventario_importado', ?)", (_agora(),)).rowcount:
            _importar(conn)
        if conn.execute("INSERT OR IGNORE INTO rede_meta VALUES ('blocos_salas', ?)", (_agora(),)).rowcount:
            _blocos_iniciais(conn)
    _criados.add(str(rede.contas.caminho()))


def _blocos_iniciais(conn):
    """Uma vez só: o bloco de IPs de cada sala (BLOCOS_INICIAIS), se a sala existe e ainda não tem bloco, o
    bloco inteiro cabe numa faixa de PCs e não encosta no bloco de outra sala."""
    base = int(rede.sub_rede().network_address)
    faixas = _faixas_pcs(conn)
    for nome, (ini, fim) in BLOCOS_INICIAIS.items():
        ini, fim = base + ini, base + fim
        s = conn.execute('SELECT id, ip_inicio FROM rede_salas WHERE nome = ? COLLATE NOCASE', (nome,)).fetchone()
        if not s or s['ip_inicio'] is not None or not any(f['inicio'] <= ini and fim <= f['fim'] for f in faixas):
            continue
        if conn.execute('SELECT 1 FROM rede_salas WHERE ip_inicio <= ? AND ip_fim >= ?', (fim, ini)).fetchone():
            continue
        conn.execute('UPDATE rede_salas SET ip_inicio = ?, ip_fim = ? WHERE id = ?', (ini, fim, s['id']))


@contextmanager
def _banco():
    conn = rede.conectar()
    try:
        _garantir(conn)
        with conn:
            yield conn
    finally:
        conn.close()


def _sala_por_texto(salas, *textos):
    """Sala cujo nome bate com o texto (ou aparece nele como palavra): "sala do RH" -> RH."""
    for t in textos:
        k = _chave(t)
        if not k:
            continue
        for sid, nome in salas:
            if k == _chave(nome):
                return sid
        for sid, nome in salas:
            if re.search(rf'(^|\W){re.escape(_chave(nome))}($|\W)', k):
                return sid
    return None


def _importar(conn):
    """Carga única: salas do prédio, aparelhos de rede_ips e da migração, e os PCs anotados na migração."""
    agora = _agora()
    if not conn.execute('SELECT 1 FROM rede_salas LIMIT 1').fetchone():
        for ordem, (nome, andar) in enumerate(SALAS_INICIAIS):
            conn.execute('INSERT INTO rede_salas (nome, andar, ordem, alterado_em, alterado_por) VALUES (?, ?, ?, ?, ?)',
                         (nome, andar, ordem, agora, 'carga inicial'))
    salas = [(r['id'], r['nome']) for r in conn.execute('SELECT id, nome FROM rede_salas')]
    pcs_faixa = [(f['inicio'], f['fim']) for f in rede.faixas(conn) if f['para_pcs'] and f['tipo'] == 'fixo']

    def existe(tipo, nome, mac):
        return _existe(conn, tipo, nome, mac)

    def inserir(tipo, nome, mac, ip_atual, ip_planejado, sala, obs):
        _inserir(conn, tipo, nome, mac, ip_atual, ip_planejado, sala, obs, agora, 'importação')

    # rede_ips: os com MAC (o "em uso" antes do "a configurar": o IP atual vem dele) e as impressoras sem MAC
    for r in conn.execute("SELECT * FROM rede_ips ORDER BY situacao = 'planejado', ip").fetchall():
        tipo = CATEGORIA_TIPO.get(_chave(r['categoria']), 'outro')
        if not r['mac'] and tipo != 'impressora':
            continue
        if existe(tipo, r['nome'], r['mac']):
            continue
        ativo = r['situacao'] == 'ativo'
        planejado = r['ip'] if (tipo == 'pc' and ativo and r['metodo'] == 'aparelho'
                                and any(a <= r['ip'] <= b for a, b in pcs_faixa)) else None
        inserir(tipo, r['nome'], r['mac'], r['ip'] if ativo else None, planejado,
                _sala_por_texto(salas, r['local'], r['nome']), None)
    # itens da migração que ainda não viraram aparelho (pelo MAC ou pelo nome)
    for m in conn.execute('SELECT * FROM rede_migracoes').fetchall():
        tipo = 'impressora' if (rede_migracao.MODELOS.get(m['modelo']) or {}).get('categoria') == 'Impressora' else 'outro'
        concluido = m['estado'] in rede_migracao.CONCLUIDOS
        if existe(tipo, m['nome'], m['mac']):  # já veio de rede_ips (o "a configurar" do IP novo): completa o IP atual
            conn.execute('UPDATE rede_dispositivos SET ip_atual = COALESCE(ip_atual, ?) WHERE (mac IS NOT NULL AND mac = ?) '
                         'OR (tipo = ? AND nome = ? COLLATE NOCASE)',
                         (m['ip_novo'] if concluido else m['ip_antigo'], m['mac'], tipo, m['nome']))
            continue
        inserir(tipo, m['nome'], m['mac'], m['ip_novo'] if concluido else m['ip_antigo'], None,
                _sala_por_texto(salas, m['local'], m['nome']), None)
    # PCs digitados na migração -> vínculos, quando o nome bate com um PC/notebook já cadastrado
    for m in conn.execute('SELECT * FROM rede_migracoes').fetchall():
        imp = _impressora_da_migracao(conn, m)
        if not imp:
            continue
        for p in rede_migracao._json_col(m['pcs'], []):
            pc = conn.execute("SELECT id FROM rede_dispositivos WHERE tipo IN ('pc', 'notebook') AND nome = ? COLLATE NOCASE",
                              (str(p.get('nome') or '').strip(),)).fetchone()
            if pc:
                conn.execute('INSERT OR IGNORE INTO rede_impressoras_uso (pc, impressora, criado_em, criado_por) '
                             'VALUES (?, ?, ?, ?)', (pc['id'], imp, agora, 'importação'))


def _existe(conn, tipo, nome, mac):
    if mac and conn.execute('SELECT 1 FROM rede_dispositivos WHERE mac = ?', (mac,)).fetchone():
        return True
    return bool(conn.execute('SELECT 1 FROM rede_dispositivos WHERE tipo = ? AND nome = ? COLLATE NOCASE',
                             (tipo, nome)).fetchone())


def _inserir(conn, tipo, nome, mac, ip_atual, ip_planejado, sala, obs, agora, por):
    conn.execute('INSERT OR IGNORE INTO rede_dispositivos (tipo, nome, mac, sala, ip_atual, ip_planejado, obs, origem, '
                 "criado_em, criado_por, alterado_em, alterado_por) VALUES (?, ?, ?, ?, ?, ?, ?, 'importado', ?, ?, ?, ?)",
                 (tipo, nome[:60], mac, sala, ip_atual, ip_planejado, obs, agora, por, agora, por))


def _marcas_removida(mac, nome):
    return [f'impressora_removida:{x}' for x in (mac, _chave(nome)) if x]


def _removida(conn, mac, nome):
    marcas = _marcas_removida(mac, nome)
    return bool(marcas) and bool(conn.execute(
        f"SELECT 1 FROM rede_meta WHERE chave IN ({','.join('?' * len(marcas))})", marcas).fetchone())  # noqa: S608


def _sincronizar_impressoras(conn):
    """Impressoras da migração e da aba Rede que ainda não são aparelho do inventário entram (menos as removidas de
    propósito); migração concluída leva o IP atual da impressora do IP antigo para o novo. Escreve só se mudar algo."""
    agora = None
    salas = None
    migracoes = conn.execute('SELECT * FROM rede_migracoes').fetchall()
    candidatos = []  # (nome, mac, ip_atual, local): migração primeiro (traz o IP atual), depois a aba Rede
    for m in migracoes:
        if (rede_migracao.MODELOS.get(m['modelo']) or {}).get('categoria') == 'Impressora':
            concluido = m['estado'] in rede_migracao.CONCLUIDOS
            candidatos.append((m['nome'], m['mac'], m['ip_novo'] if concluido else m['ip_antigo'], m['local']))
    for r in conn.execute('SELECT * FROM rede_ips ORDER BY ip').fetchall():
        if CATEGORIA_TIPO.get(_chave(r['categoria'])) == 'impressora':
            candidatos.append((r['nome'], r['mac'], r['ip'] if r['situacao'] == 'ativo' else None, r['local']))
    for nome, mac, ip_atual, local in candidatos:
        nome = (nome or '').strip()
        if not nome or _existe(conn, 'impressora', nome, mac) or _removida(conn, mac, nome):
            continue
        if salas is None:
            salas = [(x['id'], x['nome']) for x in conn.execute('SELECT id, nome FROM rede_salas')]
            agora = _agora()
        _inserir(conn, 'impressora', nome, mac, ip_atual, None, _sala_por_texto(salas, local, nome), None, agora,
                 'aba Rede')
    for m in migracoes:
        if m['estado'] in rede_migracao.CONCLUIDOS and m['ip_novo'] is not None:
            imp = _impressora_da_migracao(conn, m)
            if imp:
                conn.execute('UPDATE rede_dispositivos SET ip_atual = ?, versao = versao + 1 WHERE id = ? '
                             'AND (ip_atual IS NULL OR ip_atual = ?) AND ip_atual IS NOT ?',
                             (m['ip_novo'], imp, m['ip_antigo'], m['ip_novo']))


def _impressora_da_migracao(conn, m):
    """Aparelho (impressora) de um item da migração: pelo MAC, senão pelo nome."""
    r = None
    if m['mac']:
        r = conn.execute("SELECT id FROM rede_dispositivos WHERE mac = ? AND tipo = 'impressora'", (m['mac'],)).fetchone()
    if not r:
        r = conn.execute("SELECT id FROM rede_dispositivos WHERE tipo = 'impressora' AND nome = ? COLLATE NOCASE",
                         (m['nome'],)).fetchone()
    return r['id'] if r else None


# ---------- IP recomendado ----------
def _faixas_pcs(conn):
    return [f for f in rede.faixas(conn) if f['para_pcs'] and f['tipo'] == 'fixo']


def _ocupados(conn, dispositivo=None, mac=None, nome=None):
    """{ip: 'quem'} que não pode ser recomendado a um PC. O próprio aparelho não ocupa o seu IP: mesmo id, mesmo MAC
    ou, no que a varredura viu, o mesmo nome do Windows (o MAC pode ter mudado, ex.: Wi-Fi com MAC aleatório)."""
    proprio_mac, proprio_nome = mac, _chave(nome)
    if dispositivo is not None and not (proprio_mac and proprio_nome):
        r = conn.execute('SELECT mac, nome FROM rede_dispositivos WHERE id = ?', (dispositivo,)).fetchone()
        if r:
            proprio_mac, proprio_nome = proprio_mac or r['mac'], proprio_nome or _chave(r['nome'])

    def e_proprio(m, n):
        return bool((proprio_mac and m == proprio_mac) or (proprio_nome and _chave(n) == proprio_nome))

    oc, dos_meus = {}, set()  # dos_meus: IPs em que o próprio aparelho foi visto
    limite = (datetime.now() - timedelta(days=DIAS_VISTOS)).isoformat(timespec='seconds')
    for v in conn.execute('SELECT ip, mac, nome FROM rede_vistos WHERE ultimo >= ?', (limite,)):
        if e_proprio(v['mac'], v['nome']):
            dos_meus.add(v['ip'])
        else:
            oc.setdefault(v['ip'], f"visto na rede: {v['nome'] or v['mac']}")
    u = rede._ultima_varredura(conn) or {}
    for e in u.get('aparelhos', []):
        if not e_proprio(e.get('mac'), e.get('nome')):
            oc.setdefault(e['ip'], f"respondeu na última varredura: {e.get('nome') or e.get('mac') or 'sem MAC legível'}")
    # Respondeu há poucos dias sem MAC legível (atrás da ponte de rede): não é livre. Os IPs do próprio aparelho não contam.
    meus = set()
    if dispositivo is not None:
        r = conn.execute('SELECT ip_atual, ip_planejado FROM rede_dispositivos WHERE id = ?', (dispositivo,)).fetchone()
        meus = {r['ip_atual'], r['ip_planejado']} if r else set()
    for ip in rede.ips_vistos(conn, 24 * rede.DIAS_SEM_MAC):
        if ip not in meus and ip not in dos_meus:
            oc.setdefault(ip, 'respondeu na rede há poucos dias (sem MAC legível)')
    for m in conn.execute('SELECT ip_novo, nome FROM rede_migracoes'):
        oc[m['ip_novo']] = f"IP novo de \"{m['nome']}\" na migração"
    for i in conn.execute('SELECT ip, nome, mac FROM rede_ips'):
        if not (proprio_mac and i['mac'] == proprio_mac):
            oc[i['ip']] = f"cadastrado na aba Rede para \"{i['nome']}\""
    for d in conn.execute('SELECT id, nome, ip_atual, ip_planejado FROM rede_dispositivos WHERE id IS NOT ?', (dispositivo,)):
        if d['ip_atual'] is not None:
            oc.setdefault(d['ip_atual'], f"IP atual de \"{d['nome']}\"")
        if d['ip_planejado'] is not None:
            oc[d['ip_planejado']] = f"reservado para \"{d['nome']}\""
    return oc


def _livres(conn, dispositivo=None, mac=None, nome=None):
    oc = _ocupados(conn, dispositivo, mac, nome)
    return [n for f in _faixas_pcs(conn) for n in range(f['inicio'], f['fim'] + 1) if n not in oc]


def _blocos(conn):
    """{sala: (nome, início, fim)} das salas com bloco de IPs."""
    return {r['id']: (r['nome'], r['ip_inicio'], r['ip_fim']) for r in conn.execute(
        'SELECT id, nome, ip_inicio, ip_fim FROM rede_salas WHERE ip_inicio IS NOT NULL AND ip_fim IS NOT NULL')}


def _candidatos(conn, sala, blocos=None):
    """(IPs do bloco da sala, IPs da sobra), só o que está numa faixa de PCs. Sobra = faixa de PCs fora de qualquer bloco."""
    faixas = _faixas_pcs(conn)
    blocos = _blocos(conn) if blocos is None else blocos
    na_faixa = lambda n: any(f['inicio'] <= n <= f['fim'] for f in faixas)  # noqa: E731
    proprio = [n for n in range(blocos[sala][1], blocos[sala][2] + 1) if na_faixa(n)] if sala in blocos else []
    de_bloco = {n for _, i, f in blocos.values() for n in range(i, f + 1)}
    sobra = [n for f in faixas for n in range(f['inicio'], f['fim'] + 1) if n not in de_bloco]
    return proprio, sobra


def _bloco_de_outra(conn, ip, sala, blocos=None):
    """(nome, início, fim) do bloco de outra sala que contém o IP, ou None."""
    blocos = _blocos(conn) if blocos is None else blocos
    return next((b for sid, b in blocos.items() if sid != sala and b[1] <= ip <= b[2]), None)


def sugestao(conn, sala=None, dispositivo=None, mac=None, nome=None, ocupados=None, blocos=None):
    """Próximo IP livre para um PC da sala: o bloco dela primeiro, depois a sobra."""
    oc = _ocupados(conn, dispositivo, mac, nome) if ocupados is None else ocupados
    proprio, sobra = _candidatos(conn, sala, blocos)
    return next((n for n in proprio + sobra if n not in oc), None)


def _intervalos(nums):
    """'.53–.58 e .98' a partir de uma lista de IPs (contíguos viram intervalo)."""
    partes, nums = [], sorted(nums)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        partes.append(f'.{nums[i] & 255}' if i == j else f'.{nums[i] & 255}–.{nums[j] & 255}')
        i = j + 1
    return ' e '.join(partes)


def _texto_faixas(conn):
    return ' e '.join(f".{f['inicio'] & 255}–.{f['fim'] & 255}" for f in _faixas_pcs(conn)) or 'nenhuma faixa marcada'


def _texto_permitidos(conn, sala):
    proprio, sobra = _candidatos(conn, sala)
    nome = (_blocos(conn).get(sala) or ('',))[0]
    partes = ([f'do bloco de {nome} ({_intervalos(proprio)})'] if proprio else []) + \
             ([f'da sobra ({_intervalos(sobra)})'] if sobra else [])
    return ' ou '.join(partes) or f'da faixa de PCs ({_texto_faixas(conn)})'


def _faixa_cheia(conn, sala=None):
    proprio, _ = _candidatos(conn, sala)
    if proprio:
        nome = _blocos(conn)[sala][0]
        return rede.Erro(f'Não há IP livre para {nome}: o bloco da sala ({_intervalos(proprio)}) e a sobra da faixa de PCs '
                         'estão cheios. Um admin precisa aumentar o bloco da sala em "Salas", liberar IPs ou marcar outra '
                         'faixa fixa como "para PCs" em Editar faixas.')
    if not _blocos(conn):
        return rede.Erro(f'A faixa de PCs ({_texto_faixas(conn)}) está cheia: não há IP livre para recomendar. Um admin '
                         'precisa liberar IPs ou marcar outra faixa fixa como "para PCs" em Editar faixas.')
    return rede.Erro(f'A faixa de PCs ({_texto_faixas(conn)}) não tem IP livre fora dos blocos das salas. Um admin precisa '
                     'dar um bloco a esta sala em "Salas", liberar IPs ou marcar outra faixa fixa como "para PCs" em '
                     'Editar faixas.')


def _permitido(conn, ip, sala):
    """IP numa faixa de PCs e fora do bloco de outra sala (o da própria sala ou a sobra)."""
    return any(f['inicio'] <= ip <= f['fim'] for f in _faixas_pcs(conn)) and _bloco_de_outra(conn, ip, sala) is None


def _validar_planejado(conn, ip, sala, dispositivo, mac=None, nome=None):
    if not any(f['inicio'] <= ip <= f['fim'] for f in _faixas_pcs(conn)):
        raise rede.Erro(f'{rede.ip_txt(ip)} não fica numa faixa de PCs ({_texto_faixas(conn)}).')
    outra = _bloco_de_outra(conn, ip, sala)
    if outra:
        raise rede.Erro(f'{rede.ip_txt(ip)} é do bloco da sala {outra[0]} ({_intervalos(range(outra[1], outra[2] + 1))}). '
                        f'Use um IP {_texto_permitidos(conn, sala)}.')
    quem = _ocupados(conn, dispositivo, mac, nome).get(ip)
    if quem:
        nova = sugestao(conn, sala, dispositivo, mac, nome)
        if nova is None:
            raise _faixa_cheia(conn, sala)
        raise IpTomado(f'{rede.ip_txt(ip)} não está mais livre ({quem}). A nova sugestão é {rede.ip_txt(nova)}: '
                       'confira e salve de novo.', nova)


# ---------- ganchos em rede.py ----------
def ocupados_pelo_inventario(conn):
    try:
        return {r['ip_planejado']: f"reservado para \"{r['nome']}\" (inventário)"
                for r in conn.execute('SELECT nome, ip_planejado FROM rede_dispositivos WHERE ip_planejado IS NOT NULL')}
    except rede.sqlite3.OperationalError:  # inventário ainda não criado neste banco
        return {}


def conhecidos_do_inventario(conn):
    """Aparelhos com cadastro no inventário: a aba Rede não os acusa como "sem cadastro"."""
    try:
        return [{'nome': r['nome'], 'mac': r['mac'] or '', 'atual': r['ip_atual'], 'planejado': r['ip_planejado']}
                for r in conn.execute('SELECT nome, mac, ip_atual, ip_planejado FROM rede_dispositivos')]
    except rede.sqlite3.OperationalError:
        return []


def conferir_ip_da_aba_rede(conn, ip, mac, nome):
    """Cadastro na aba Rede: o IP reservado a um PC no inventário só pode ser dele (mesmo MAC ou nome)."""
    try:
        r = conn.execute('SELECT nome, mac FROM rede_dispositivos WHERE ip_planejado = ?', (ip,)).fetchone()
    except rede.sqlite3.OperationalError:
        return
    if r and not ((mac and r['mac'] == mac) or _chave(r['nome']) == _chave(nome)):
        raise rede.Erro(f"{rede.ip_txt(ip)} está reservado para o PC \"{r['nome']}\" no inventário. Escolha outro IP "
                        'ou mude o IP planejado do PC antes.')


def _mesmo_aparelho(a, b):
    """Duas linhas (nome, mac, tipo) do mesmo aparelho: o MAC decide; sem ele de um dos lados, nome e tipo iguais."""
    if a['mac'] and b['mac']:
        return a['mac'] == b['mac']
    micro = ('pc', 'notebook')
    return _chave(a['nome']) == _chave(b['nome']) and (a['tipo'] == b['tipo'] or (a['tipo'] in micro and b['tipo'] in micro))


def _renomear_migracoes(conn, antes, nome):
    for m in conn.execute('SELECT id, nome, mac, modelo FROM rede_migracoes').fetchall():
        tipo = 'impressora' if (rede_migracao.MODELOS.get(m['modelo']) or {}).get('categoria') == 'Impressora' else 'outro'
        if m['nome'] != nome and _mesmo_aparelho(antes, {'nome': m['nome'], 'mac': m['mac'], 'tipo': tipo}):
            conn.execute('UPDATE rede_migracoes SET nome = ? WHERE id = ?', (nome, m['id']))


def _espelhar_cadastros(conn, antes, nome, mac, por):
    """Aparelho editado no inventário: os endereços dele na aba Rede (e o item da migração) ganham o mesmo nome e MAC."""
    antes = {'nome': antes['nome'], 'mac': antes['mac'], 'tipo': antes['tipo']}
    for i in conn.execute('SELECT ip, nome, mac, categoria FROM rede_ips ORDER BY situacao = \'planejado\', ip').fetchall():
        tipo = CATEGORIA_TIPO.get(_chave(i['categoria']), 'outro')
        if not _mesmo_aparelho(antes, {'nome': i['nome'], 'mac': i['mac'], 'tipo': tipo}):
            continue
        novo_mac = i['mac']
        # um MAC só pode estar em um endereço
        if mac and mac != i['mac'] and not conn.execute('SELECT 1 FROM rede_ips WHERE mac = ? AND ip != ?', (mac, i['ip'])).fetchone():
            novo_mac = mac
        if (nome, novo_mac) != (i['nome'], i['mac']):
            conn.execute('UPDATE rede_ips SET nome = ?, mac = ?, alterado_em = ?, alterado_por = ? WHERE ip = ?',
                         (nome, novo_mac, _agora(), por, i['ip']))
    _renomear_migracoes(conn, antes, nome)


def apos_salvar_ip(conn, antes, depois, por):
    """Endereço editado na aba Rede: o aparelho do inventário acompanha o nome e o MAC (mesma transação)."""
    if antes is None or (antes['nome'], antes['mac']) == (depois['nome'], depois['mac']):
        return
    velho = {'nome': antes['nome'], 'mac': antes['mac'], 'tipo': CATEGORIA_TIPO.get(_chave(antes['categoria']), 'outro')}
    try:
        linhas = conn.execute('SELECT id, tipo, nome, mac FROM rede_dispositivos').fetchall()
    except rede.sqlite3.OperationalError:  # inventário ainda não criado neste banco
        return
    d = next((x for x in linhas if _mesmo_aparelho(velho, x)), None)
    if d is None:
        return
    nome = depois['nome']
    mudou_nome = _chave(nome) != _chave(antes['nome'])
    conhecido = antes['mac'] or d['mac']
    if mudou_nome and depois['mac'] and conhecido and depois['mac'] != conhecido:
        return  # nome e MAC de outro aparelho: o endereço trocou de dono, o PC antigo continua como está
    if mudou_nome and not depois['mac'] and any(x['id'] != d['id'] and _chave(x['nome']) == _chave(nome) for x in linhas):
        return  # sem MAC, com o nome de outro aparelho já cadastrado: também é troca de dono
    mac = depois['mac'] if depois['mac'] and d['mac'] in (None, antes['mac']) else d['mac']
    if any(x['id'] != d['id'] and x['tipo'] == d['tipo'] and _chave(x['nome']) == _chave(nome) for x in linhas):
        raise rede.Erro(f'Já existe um {TIPOS[d["tipo"]]} chamado "{nome}" no inventário. Use outro nome.')
    dono = next((x for x in linhas if mac and x['id'] != d['id'] and x['mac'] == mac), None)
    if dono:
        raise rede.Erro(f"O MAC {mac} já é de \"{dono['nome']}\" no inventário. Um aparelho, um cadastro.")
    if (nome, mac) != (d['nome'], d['mac']):
        conn.execute('UPDATE rede_dispositivos SET nome = ?, mac = ?, versao = versao + 1, alterado_em = ?, alterado_por = ? '
                     'WHERE id = ?', (nome, mac, _agora(), por, d['id']))
    _renomear_migracoes(conn, velho, nome)


def apos_varredura(resultado):
    """A varredura achou o MAC de um aparelho: o IP atual acompanha (não mexe na versão: não é edição de ninguém)."""
    por_mac = {e['mac']: e['ip'] for e in resultado.get('aparelhos', []) if e.get('mac')}
    if not por_mac:
        return
    try:
        with rede._lock, _banco() as conn:
            for d in conn.execute('SELECT id, mac, ip_atual FROM rede_dispositivos WHERE mac IS NOT NULL').fetchall():
                ip = por_mac.get(d['mac'])
                if ip is not None and ip != d['ip_atual']:
                    conn.execute('UPDATE rede_dispositivos SET ip_atual = ? WHERE id = ?', (ip, d['id']))
    except Exception:  # noqa: BLE001 (nunca derruba a varredura)
        log.exception('Inventário: falha ao conferir a varredura')


rede.OCUPADOS.append(ocupados_pelo_inventario)
rede.CONHECIDOS.append(conhecidos_do_inventario)
rede.AO_SALVAR_IP.append(conferir_ip_da_aba_rede)
rede.APOS_SALVAR_IP.append(apos_salvar_ip)
rede.AO_REGISTRAR.append(apos_varredura)


# ---------- situação (o que as telas mostram) ----------
def _vistos(conn, macs_disp, nomes_disp, impressoras_mac, cad_ips):
    """Aparelhos vistos nos últimos 30 dias (e os da última varredura sem MAC legível), para a busca no navegador."""
    limite = (datetime.now() - timedelta(days=DIAS_VISTOS)).isoformat(timespec='seconds')
    u = rede._ultima_varredura(conn) or {}
    ultimos = {e['ip']: e for e in u.get('aparelhos', [])}
    proxies = {p['mac'] for p in u.get('proxies', []) if p.get('mac')}
    lista, vistos_ip_mac = [], set()

    def entrada(ip, mac, nome, ultimo, e):
        fab = rede.fabricante(mac)
        imp = bool((e or {}).get('impressora') or (mac and (mac in impressoras_mac or mac[:8] == '30:8d:99'))
                   or (fab or '').startswith('Hon Hai'))
        cad = cad_ips.get(ip)
        pc = not imp and not (e or {}).get('servidor') and bool(
            (e or {}).get('netbios') or (e or {}).get('tipo') == 'PC' or (nome and not _aleatorio(mac)))
        if cad and _chave(cad['categoria']) not in ('', 'pc'):
            pc = False  # cadastrado na aba Rede como servidor, rede, câmera…
        disp = macs_disp.get(mac) if mac else None
        if disp is None and nome:
            disp = nomes_disp.get(_chave(nome))
        return {'ip': ip, 'mac': mac, 'nome': nome, 'ultimo': ultimo, 'fabricante': fab, 'aleatorio': _aleatorio(mac),
                'impressora': imp, 'pc': pc, 'dispositivo': disp}

    for v in conn.execute('SELECT ip, mac, nome, ultimo FROM rede_vistos WHERE ultimo >= ? ORDER BY ultimo DESC', (limite,)):
        if v['mac'] in proxies:
            continue
        vistos_ip_mac.add((v['ip'], v['mac']))
        lista.append(entrada(v['ip'], v['mac'], v['nome'], v['ultimo'], ultimos.get(v['ip']) if
                             (ultimos.get(v['ip']) or {}).get('mac') == v['mac'] else None))
    for ip, e in ultimos.items():
        if e.get('mac') and (ip, e['mac']) in vistos_ip_mac:
            continue
        if not e.get('mac') and not e.get('nome'):
            continue  # atrás da ponte de rede, sem nome nem MAC: não dá para reconhecer na busca
        lista.append(entrada(ip, e.get('mac'), e.get('nome'), u.get('quando'), e))
    return lista


def _disp_dict(r, imps, visto):
    return {'id': r['id'], 'tipo': r['tipo'], 'nome': r['nome'], 'mac': r['mac'] or '', 'sala': r['sala'],
            'responsavel': r['responsavel'] or '', 'conexao': r['conexao'] or '', 'ip_atual': r['ip_atual'],
            'ip_planejado': r['ip_planejado'], 'obs': r['obs'] or '', 'origem': r['origem'], 'versao': r['versao'],
            'impressoras': imps, 'visto': visto, 'mac_aleatorio': _aleatorio(r['mac']),
            'alterado_em': r['alterado_em'], 'alterado_por': r['alterado_por']}


def situacao():
    with rede._lock, _banco() as conn:
        _sincronizar_impressoras(conn)
    with _banco() as conn:
        salas = [dict(r) for r in conn.execute('SELECT * FROM rede_salas ORDER BY ordem IS NULL, ordem, nome')]
        linhas = conn.execute('SELECT * FROM rede_dispositivos ORDER BY nome COLLATE NOCASE').fetchall()
        uso = {}
        for v in conn.execute('SELECT pc, impressora FROM rede_impressoras_uso ORDER BY impressora'):
            uso.setdefault(v['pc'], []).append(v['impressora'])
        ultima = {}
        for v in conn.execute('SELECT mac, ip, MAX(ultimo) AS ultimo FROM rede_vistos GROUP BY mac'):
            ultima[v['mac']] = {'ip': v['ip'], 'quando': v['ultimo']}
        cad_ips = {i['ip']: i for i in rede.ips(conn)}
        macs_disp = {r['mac']: r['id'] for r in linhas if r['mac']}
        nomes_disp = {_chave(r['nome']): r['id'] for r in linhas}
        imp_macs = {r['mac'] for r in linhas if r['tipo'] == 'impressora' and r['mac']}
        imp_macs |= {i['mac'] for i in cad_ips.values() if i['mac'] and _chave(i['categoria']) == 'impressora'}
        vistos = _vistos(conn, macs_disp, nomes_disp, imp_macs, cad_ips)
        oc = _ocupados(conn)
        blocos = _blocos(conn)
        ip_sugerido = sugestao(conn, None, ocupados=oc, blocos=blocos)  # PC sem sala ou sala sem bloco: a sobra
        livres = len(_livres(conn))
        sobra = _candidatos(conn, None, blocos)[1]
        for s in salas:
            proprio = _candidatos(conn, s['id'], blocos)[0]
            s['ip_sugerido'] = sugestao(conn, s['id'], ocupados=oc, blocos=blocos)
            s['bloco_tamanho'] = len(proprio)
            s['bloco_livres'] = sum(1 for n in proprio if n not in oc)
            s['bloco_texto'] = _intervalos(proprio)
        faixas_pcs = [{'inicio': f['inicio'], 'fim': f['fim'], 'nome': f['nome']} for f in _faixas_pcs(conn)]
        migracoes = conn.execute('SELECT id, nome, mac, pcs FROM rede_migracoes').fetchall()
        mig_imp = {m['id']: _impressora_da_migracao(conn, m) for m in migracoes}
    disp = [_disp_dict(r, uso.get(r['id'], []), ultima.get(r['mac']) if r['mac'] else None) for r in linhas]
    imps = [d for d in disp if d['tipo'] == 'impressora']
    usadas = {i for d in disp for i in d['impressoras']}
    for s in salas:
        pcs = [d for d in disp if d['sala'] == s['id'] and d['tipo'] in ('pc', 'notebook')]
        s['total'] = len(pcs)
        s['com_dono'] = sum(1 for d in pcs if d['responsavel'])
    limite = (datetime.now() - timedelta(days=DIAS_ALERTA)).isoformat(timespec='seconds')
    sem_cadastro, ja = [], set()
    for v in vistos:
        if v['pc'] and v['dispositivo'] is None and (v['ultimo'] or '') >= limite:
            k = v['mac'] or _chave(v['nome'])
            if k not in ja:
                ja.add(k)
                sem_cadastro.append(v)
    # PCs anotados à mão na migração (lista de reinstalar): sugestão de impressoras ao cadastrar um PC com esse nome
    anotados = {}
    for m in migracoes:
        imp = mig_imp.get(m['id'])
        if imp:
            for p in rede_migracao._json_col(m['pcs'], []):
                anotados.setdefault(_chave(p.get('nome')), []).append(imp)
    return {
        'salas': salas, 'dispositivos': disp, 'vistos': vistos, 'ip_sugerido': ip_sugerido, 'livres': livres,
        'faixas_pcs': faixas_pcs, 'anotados_migracao': anotados,
        'sobra': {'texto': _intervalos(sobra), 'tamanho': len(sobra), 'livres': sum(1 for n in sobra if n not in oc)},
        'alertas': {'pcs_sem_cadastro': sem_cadastro,
                    'impressoras_sem_pc': [d['id'] for d in imps if d['id'] not in usadas]},
        'tipos': TIPOS, 'conexoes': CONEXOES, 'origens': ORIGENS, 'agora': _agora(),
    }


def anotar_migracoes(d):
    """Completa a situação da migração com "quem imprime aqui" (PCs vinculados a cada impressora)."""
    try:
        with _banco() as conn:
            for i in d.get('itens', []):
                m = conn.execute('SELECT id, nome, mac FROM rede_migracoes WHERE id = ?', (i['id'],)).fetchone()
                imp = _impressora_da_migracao(conn, m) if m else None
                i['impressora_inventario'] = imp
                i['quem_imprime'] = [{'id': r['id'], 'nome': r['nome'], 'responsavel': r['responsavel'] or '',
                                      'sala': r['sala_nome'] or ''}
                                     for r in conn.execute(
                                         'SELECT d.id, d.nome, d.responsavel, s.nome AS sala_nome FROM rede_impressoras_uso u '
                                         'JOIN rede_dispositivos d ON d.id = u.pc LEFT JOIN rede_salas s ON s.id = d.sala '
                                         'WHERE u.impressora = ? ORDER BY d.nome COLLATE NOCASE', (imp,))] if imp else []
    except Exception:  # noqa: BLE001 (o inventário nunca derruba a tela da migração)
        log.exception('Inventário: falha ao anotar quem imprime nas migrações')
    return d


# ---------- ações ----------
def _carregar(conn, did):
    r = conn.execute('SELECT * FROM rede_dispositivos WHERE id = ?', (did,)).fetchone()
    if not r:
        raise rede.Erro('Aparelho não encontrado (alguém pode ter removido). Recarregue a tela.')
    return r


def _id(valor, rotulo='Aparelho'):
    try:
        return int(valor)
    except (TypeError, ValueError):
        raise rede.Erro(f'{rotulo} inválido.') from None


def _conferir_versao(r, d, oque='este aparelho'):
    try:
        v = int(d.get('versao'))
    except (TypeError, ValueError):
        raise rede.Erro('Falta a versão. Recarregue a tela.') from None
    if v != r['versao']:
        quem = r['alterado_por'] or 'outra pessoa'
        raise rede_migracao.Conflito(f'{quem} alterou {oque} às {rede_migracao._hora(r["alterado_em"])}. A tela foi '
                                     'atualizada: confira antes de salvar de novo.')


def salvar_dispositivo(d, por):
    """Cadastra ou edita um aparelho e as impressoras que ele usa. Devolve (id, texto para o aviso)."""
    tipo = d.get('tipo') if d.get('tipo') in TIPOS else None
    if not tipo:
        raise rede.Erro('Escolha o tipo do aparelho.')
    nome = rede._texto(d, 'nome', 60, True, 'o nome do Windows')
    responsavel = rede._texto(d, 'responsavel', 60, rotulo='o responsável')
    obs = rede._texto(d, 'obs', 300, rotulo='a observação', linhas=True)
    conexao = d.get('conexao') if d.get('conexao') in CONEXOES else None
    if d.get('conexao') not in (None, '') and not conexao:
        raise rede.Erro('Conexão inválida.')
    mac = rede.normalizar_mac(d.get('mac'))
    sala = _id(d['sala'], 'Sala') if d.get('sala') not in (None, '') else None
    rd = rede.sub_rede()
    ip_atual = _ip(d['ip_atual'], rd) if d.get('ip_atual') not in (None, '') else None
    pedido_ip = _ip(d['ip_planejado'], rd) if d.get('ip_planejado') not in (None, '') else None
    impressoras = d.get('impressoras') or []
    if not isinstance(impressoras, list) or len(impressoras) > MAX_IMPRESSORAS:
        raise rede.Erro(f'Escolha no máximo {MAX_IMPRESSORAS} impressoras.')
    impressoras = sorted({_id(i, 'Impressora') for i in impressoras})
    if tipo == 'impressora' and impressoras:
        raise rede.Erro('Impressora não imprime em outra impressora: tire as marcadas.')
    did = _id(d['id']) if d.get('id') not in (None, '') else None
    with rede._lock, _banco() as conn:
        r = None
        if did is not None:
            r = _carregar(conn, did)
            _conferir_versao(r, d)
        # MAC aleatório: confirma quando entra (não a cada edição do mesmo PC, que já foi avisado)
        if mac and _aleatorio(mac) and (r is None or r['mac'] != mac) and not rede_migracao._sim(d.get('aceitar_mac_aleatorio')):
            raise rede_migracao.PrecisaConfirmar(MAC_ALEATORIO.format(mac=mac), {'tipo': 'mac_aleatorio', 'mac': mac})
        if sala is not None and not conn.execute('SELECT 1 FROM rede_salas WHERE id = ?', (sala,)).fetchone():
            raise rede.Erro('Sala não encontrada (alguém pode ter removido). Recarregue a tela.')
        mesmo = conn.execute('SELECT id FROM rede_dispositivos WHERE tipo = ? AND nome = ? COLLATE NOCASE AND id IS NOT ?',
                             (tipo, nome, did)).fetchone()
        if mesmo:
            raise rede.Erro(f'Já existe um {TIPOS[tipo]} chamado "{nome}". Abra o cadastro dele em vez de criar outro.')
        if mac:
            dono = conn.execute('SELECT d.nome, s.nome AS sala FROM rede_dispositivos d LEFT JOIN rede_salas s ON s.id = d.sala '
                                'WHERE d.mac = ? AND d.id IS NOT ?', (mac, did)).fetchone()
            if dono:
                raise rede.Erro(f"O MAC {mac} já é de \"{dono['nome']}\"{' (' + dono['sala'] + ')' if dono['sala'] else ''}. "
                                'Um aparelho, um cadastro: confira se é o mesmo PC.')
        _sincronizar_impressoras(conn)
        validas = {x['id'] for x in conn.execute("SELECT id FROM rede_dispositivos WHERE tipo = 'impressora'")}
        if any(i not in validas for i in impressoras):
            raise rede.Erro('Uma das impressoras marcadas não existe mais. Recarregue a tela.')
        # IP planejado, só de PC (todo PC tem um): pediu um IP diferente do que já tinha -> confere se está livre e
        # não é do bloco de outra sala (o outro pode ter reservado enquanto esta pessoa preenchia: 409 com sugestão
        # nova); senão mantém o que tinha, a menos que o PC tenha mudado para uma sala de cujo bloco o IP não é;
        # PC sem nenhum -> o próximo livre do bloco da sala (ou da sobra). Outro tipo não reserva (e solta o que tinha).
        ip_planejado = None
        if tipo == 'pc':
            atual = r['ip_planejado'] if r is not None else None
            if pedido_ip is not None and pedido_ip != atual:
                _validar_planejado(conn, pedido_ip, sala, did, mac, nome)
                ip_planejado = pedido_ip
            elif atual is not None and (r['sala'] == sala or _permitido(conn, atual, sala)):
                ip_planejado = atual
            else:
                ip_planejado = sugestao(conn, sala, did, mac, nome)
                if ip_planejado is None:
                    raise _faixa_cheia(conn, sala)
        elif pedido_ip is not None:
            raise rede.Erro(f'IP fixo recomendado só para PC (notebook fica para a próxima etapa). Tire o IP planejado de "{nome}".')
        if 'ip_atual' not in d and r is not None:
            ip_atual = r['ip_atual']
        agora = _agora()
        valores = dict(tipo=tipo, nome=nome, mac=mac, sala=sala, responsavel=responsavel, conexao=conexao,
                       ip_atual=ip_atual, ip_planejado=ip_planejado, obs=obs)
        if r is None:
            origem = d.get('origem') if d.get('origem') in ('manual', 'script') else 'manual'
            cur = conn.execute('INSERT INTO rede_dispositivos (tipo, nome, mac, sala, responsavel, conexao, ip_atual, ip_planejado, '
                               'obs, origem, criado_em, criado_por, alterado_em, alterado_por) '
                               'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                               (*valores.values(), origem, agora, por, agora, por))
            did = cur.lastrowid
        else:
            sets = ', '.join(f'{k} = ?' for k in valores)
            conn.execute(f'UPDATE rede_dispositivos SET {sets}, versao = versao + 1, alterado_em = ?, alterado_por = ? '  # noqa: S608
                         'WHERE id = ?', (*valores.values(), agora, por, did))
            if (nome, mac) != (r['nome'], r['mac']):
                _espelhar_cadastros(conn, r, nome, mac, por)
        antes = {x['impressora'] for x in conn.execute('SELECT impressora FROM rede_impressoras_uso WHERE pc = ?', (did,))}
        for i in antes - set(impressoras):
            conn.execute('DELETE FROM rede_impressoras_uso WHERE pc = ? AND impressora = ?', (did, i))
        for i in set(impressoras) - antes:
            conn.execute('INSERT INTO rede_impressoras_uso (pc, impressora, criado_em, criado_por) VALUES (?, ?, ?, ?)',
                         (did, i, agora, por))
    texto = f'{nome} salvo' + (f'; IP {rede.ip_txt(ip_planejado)} reservado' if ip_planejado is not None and
                               (r is None or r['ip_planejado'] != ip_planejado) else '') + '.'
    return did, texto


def remover_dispositivo(d, por):
    did = _id(d.get('id'))
    with rede._lock, _banco() as conn:
        r = _carregar(conn, did)
        _conferir_versao(r, d)
        conn.execute('DELETE FROM rede_impressoras_uso WHERE pc = ? OR impressora = ?', (did, did))
        conn.execute('DELETE FROM rede_dispositivos WHERE id = ?', (did,))
        if r['tipo'] == 'impressora':  # removida de propósito: a sincronização com a aba Rede não a traz de volta
            for marca in _marcas_removida(r['mac'], r['nome']):
                conn.execute('INSERT OR REPLACE INTO rede_meta VALUES (?, ?)', (marca, _agora()))
    return f"{r['nome']} removido do inventário" + (f" (IP {rede.ip_txt(r['ip_planejado'])} liberado)" if r['ip_planejado'] else '') + '.'


def salvar_sala(d, por):
    nome = rede._texto(d, 'nome', 40, True, 'o nome da sala')
    andar = rede._texto(d, 'andar', 30, rotulo='o andar')
    try:
        ordem = int(d['ordem']) if d.get('ordem') not in (None, '') else None
    except (TypeError, ValueError):
        raise rede.Erro('Ordem inválida.') from None
    sid = _id(d['id'], 'Sala') if d.get('id') not in (None, '') else None
    with rede._lock, _banco() as conn:
        if sid is not None:
            r = conn.execute('SELECT * FROM rede_salas WHERE id = ?', (sid,)).fetchone()
            if not r:
                raise rede.Erro('Sala não encontrada (alguém pode ter removido). Recarregue a tela.')
            _conferir_versao(r, d, 'esta sala')
        if conn.execute('SELECT 1 FROM rede_salas WHERE nome = ? COLLATE NOCASE AND id IS NOT ?', (nome, sid)).fetchone():
            raise rede.Erro(f'Já existe a sala "{nome}".')
        # bloco de IPs: sem as chaves (tela antiga no cache) mantém o que a sala já tinha
        if 'ip_inicio' in d or 'ip_fim' in d or sid is None:
            ini, fim = _bloco_pedido(conn, d, sid)
        else:
            ini, fim = r['ip_inicio'], r['ip_fim']
        if sid is None:
            if ordem is None:
                ordem = (conn.execute('SELECT MAX(ordem) AS m FROM rede_salas').fetchone()['m'] or 0) + 1
            conn.execute('INSERT INTO rede_salas (nome, andar, ordem, ip_inicio, ip_fim, alterado_em, alterado_por) '
                         'VALUES (?, ?, ?, ?, ?, ?, ?)', (nome, andar, ordem, ini, fim, _agora(), por))
        else:
            conn.execute('UPDATE rede_salas SET nome = ?, andar = ?, ordem = COALESCE(?, ordem), ip_inicio = ?, ip_fim = ?, '
                         'versao = versao + 1, alterado_em = ?, alterado_por = ? WHERE id = ?',
                         (nome, andar, ordem, ini, fim, _agora(), por, sid))


def _bloco_pedido(conn, d, sid):
    """(início, fim) do bloco de IPs pedido para a sala, ou (None, None) sem bloco. Precisa caber inteiro numa faixa de
    PCs e não encostar no bloco de outra sala. PCs que já têm IP reservado fora do bloco o mantêm."""
    vazio = lambda k: d.get(k) in (None, '')  # noqa: E731
    if vazio('ip_inicio') and vazio('ip_fim'):
        return None, None
    if vazio('ip_inicio') or vazio('ip_fim'):
        raise rede.Erro('Informe o primeiro e o último IP do bloco da sala, ou deixe os dois vazios.')
    rd = rede.sub_rede()
    ini, fim = _ip(d['ip_inicio'], rd), _ip(d['ip_fim'], rd)
    if ini > fim:
        raise rede.Erro('O primeiro IP do bloco precisa vir antes do último.')
    if not any(f['inicio'] <= ini and fim <= f['fim'] for f in _faixas_pcs(conn)):
        raise rede.Erro(f'O bloco {_intervalos(range(ini, fim + 1))} precisa ficar inteiro dentro de uma faixa de PCs '
                        f'({_texto_faixas(conn)}).')
    outra = conn.execute('SELECT nome, ip_inicio, ip_fim FROM rede_salas WHERE ip_inicio <= ? AND ip_fim >= ? AND id IS NOT ?',
                         (fim, ini, sid)).fetchone()
    if outra:
        raise rede.Erro(f"Encosta no bloco da sala {outra['nome']} "
                        f"({_intervalos(range(outra['ip_inicio'], outra['ip_fim'] + 1))}).")
    return ini, fim


def remover_sala(d, por):
    sid = _id(d.get('id'), 'Sala')
    with rede._lock, _banco() as conn:
        r = conn.execute('SELECT * FROM rede_salas WHERE id = ?', (sid,)).fetchone()
        if not r:
            raise rede.Erro('Sala não encontrada.')
        _conferir_versao(r, d, 'esta sala')
        n = conn.execute('SELECT COUNT(*) AS n FROM rede_dispositivos WHERE sala = ?', (sid,)).fetchone()['n']
        if n:
            raise rede.Erro(f'A sala "{r["nome"]}" tem {n} aparelho(s). Mude-os de sala antes de remover.')
        conn.execute('DELETE FROM rede_salas WHERE id = ?', (sid,))
