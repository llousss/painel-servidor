"""Painel gerenciador do servidor da transportadora (Flask + Waitress).

Uso:
  python app.py                  sobe o painel (porta PORT, padrão 8099, em 0.0.0.0)
  python app.py definir-senha    grava PAINEL_SENHA_HASH e SECRET_KEY no .env (senha do usuário "admin"
                                 inicial, usada só enquanto não há nenhum usuário cadastrado)
  python app.py criar-usuario    cria (ou redefine a senha de) um usuário do painel, sem precisar da tela
"""
import codecs
import getpass
import gzip
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, abort, g, jsonify, redirect, render_template, request, send_file,
                   send_from_directory, session, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash

import config
import configuracao

ENV_PATH = config.PAINEL_DIR / '.env'
# Variável do processo > painel/.env > config-comum.env mais próximo (no servidor não há nenhum acima de
# C:\Servicos\infra\painel, então vale só o .env do painel, como antes do configuracao.py).
ARQUIVOS_ENV = configuracao.carregar(config.PAINEL_DIR)

import acoes  # noqa: E402
import agenda as agenda_mod  # noqa: E402
import alertas as alertas_mod  # noqa: E402
import atencao  # noqa: E402
import backup  # noqa: E402
import boots  # noqa: E402
import catalogo_sql  # noqa: E402
import ci  # noqa: E402
import comandos  # noqa: E402
import contas  # noqa: E402
import drive  # noqa: E402
import historico  # noqa: E402
import homologacao  # noqa: E402
import menu  # noqa: E402
import monitor as monitor_mod  # noqa: E402
import notificacoes  # noqa: E402
import rede  # noqa: E402
import rede_migracao  # noqa: E402
import rede_inventario  # noqa: E402
import rede_impressoras  # noqa: E402
import rede_aparelhos  # noqa: E402
import relatorio  # noqa: E402
import sessoes as sessoes_mod  # noqa: E402
import sql_escrita  # noqa: E402
import sql_historico  # noqa: E402
import tarefas  # noqa: E402
import usuarios_app  # noqa: E402
import whatsapp_gateway  # noqa: E402
from sql_banco import ErroBanco  # noqa: E402

PORTA_PADRAO = 8099
ID_VALIDO = re.compile(r'^[A-Za-z0-9._-]{1,80}$')
MAX_FALHAS, BLOQUEIO = 5, timedelta(minutes=15)

log = logging.getLogger('painel')
app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get('SECRET_KEY'),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Strict',
    SESSION_COOKIE_NAME='painel_empresa',
    PERMANENT_SESSION_LIFETIME=contas.SESSAO_MAXIMA,  # o servidor confere de verdade (contas.conferir_sessao)
    MAX_CONTENT_LENGTH=64 * 1024,
)

mon = monitor_mod.Monitor()
sessoes = sessoes_mod.Sessoes(mon)


# Tarefas que viram e-mail quando falham (as de rotina, como iniciar/parar, aparecem só na tela).
AVISAR_FALHA = {'atualizar': 'Atualização', 'voltar': 'Volta de versão', 'homologar': 'Teste da versão nova',
                'publicar': 'Publicação', 'backup': 'Backup', 'conferir': 'Conferência do servidor'}


def _apos_tarefa(t):
    for alvo in t['alvos']:
        if alvo.startswith('repo:'):
            mon.atualizar_versao_local(alvo[5:])
    mon.atualizar_agora()
    if t['status'] == 'erro' and t['tipo'] in AVISAR_FALHA:
        voltou = (t.get('meta') or {}).get('voltou_automatico')
        por = (t.get('meta') or {}).get('por')
        alertas.evento('alerta' if voltou else 'erro', f"{AVISAR_FALHA[t['tipo']]} falhou: {t['titulo']}",
                       (t.get('resultado') or '') + (f' (pedido por {por})' if por else ''))


fila = tarefas.Fila(config.dados_dir() / 'tarefas', ao_terminar=_apos_tarefa)
alertas = alertas_mod.Alertas()
agenda = agenda_mod.Agenda(mon, fila, alertas)


def _parado_pelo_painel(sid):
    """A última ação de serviço em `sid` foi um "Parar" que deu certo (não caiu sozinho)."""
    ultima = fila.listar(limite=1, filtro=lambda t: t['tipo'] in acoes.ACOES_WINSW and f'servico:{sid}' in t['alvos'])
    return bool(ultima) and ultima[0]['tipo'] == 'parar' and ultima[0]['status'] == 'ok'


acoes.foi_parado_pelo_painel = _parado_pelo_painel


def _avisar_interrompidas():
    """Na subida: o que o reinício anterior deixou pela metade vira aviso (e o teste "preparando", "falhou")."""
    homologacao.reconciliar(lambda tid: bool(tid) and (fila.obter(tid) or {}).get('status') in tarefas.ATIVAS)
    for tid in fila.interrompidas:
        t = fila.obter(tid)
        if t and t['tipo'] in AVISAR_FALHA:
            alertas.evento('erro', f"{AVISAR_FALHA[t['tipo']]} interrompida: {t['titulo']}",
                           'O painel foi reiniciado no meio. Confira o sistema e use "Voltar" ou "Refazer" na aba Tarefas.')


_avisar_interrompidas()
_falhas = {}
_falhas_lock = threading.Lock()

# Perfil mínimo por rota (contas.py). GET: leitura, menos GET_ADMIN. POST: admin, menos as listadas.
POST_QUALQUER = {'logout', 'api_minha_senha', 'api_meu_menu'}
POST_OPERADOR = {'api_acao_servico', 'api_erros_vistos', 'api_verificar', 'api_gerar_build', 'api_backup_agora',
                 'api_backup_testar', 'api_alerta_teste', 'api_relatorio_enviar', 'api_conferir_servidor',
                'api_whatsapp_resposta', 'api_whatsapp_enviar', 'api_comando', 'api_rede_ip', 'api_rede_varrer',
                 'api_rede_impressoras_ler', 'api_rede_migracao_acao', 'api_rede_migracao_preparo', 'api_rede_inventario_dispositivo'}
# GET: perfil de cada rota, em lista explícita. Rota GET que não estiver em nenhuma lista fica só para admin
# (o teste tests/test_perfis.py exige que toda rota nova entre numa delas).
# Leitura: estado, histórico, tarefas (sem a saída), operação, builds (sem baixar), rede e o resumo do WhatsApp.
GET_LEITURA = {'index', 'api_estado', 'api_eu', 'api_historico', 'api_tarefas', 'api_operacao', 'api_relatorio',
               'api_builds', 'api_rede', 'api_rede_impressoras', 'api_rede_inventario',
               'api_rede_migracoes', 'api_rede_aparelhos',
               'api_whatsapp_eventos', 'api_whatsapp_falhas', 'api_whatsapp_perguntas', 'api_whatsapp_resumo',
               'api_whatsapp_templates'}
# api_sessoes: nome, IP e máquina de quem está usando cada sistema; WhatsApp: conversas e arquivos dos motoristas.
# Logs dos sistemas e do painel e a saída das tarefas: caminhos, nomes e erros internos (só admin).
GET_OPERADOR = {'api_sessoes', 'api_whatsapp_conversas', 'api_whatsapp_conversa', 'api_whatsapp_midia', 'api_comandos',
                'api_logs', 'api_log', 'api_baixar_log', 'api_tarefa_log', 'baixar_build', 'api_rede_migracao_powershell'}
# Aba SQL (definições, scripts e anexos do banco do ERP) e usuários dos sistemas: só administrador, como no README.
GET_ADMIN = {'api_contas', 'api_auditoria', 'api_usuarios', 'api_sql_buscar', 'api_sql_catalogo', 'api_sql_descobrir',
             'api_sql_objeto', 'api_sql_definicao', 'api_sql_anexo', 'api_sql_comparar', 'api_sql_historico',
             'api_sql_script', 'api_sql_texto', 'api_sql_versao'}
# Entre serviços do próprio servidor (sem sessão): só do 127.0.0.1 e com o token do .env (_token_de_servico).
SERVICO = {'api_servico_impressoras'}
SERVICO_TOKEN_MIN = 32
# Fora do resumo genérico da auditoria: senhas, e os parâmetros/texto da aba Comandos (a rota grava a sua versão).
CAMPOS_SECRETOS = {'senha', 'atual', 'nova', 'repetir', 'parametros', 'comando'}


# --- segurança ---
@app.after_request
def cabecalhos(resp):
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    # Anexo da aba SQL: a rota já põe X-Frame-Options, CSP e cache (PDF: SAMEORIGIN só nessa resposta).
    if resp.headers.pop('X-Painel-Anexo', None):
        return resp
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Content-Security-Policy'] = ("default-src 'self'; img-src 'self' data:; "
                                               "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
    if request.path.startswith('/api/'):
        resp.headers['Cache-Control'] = 'no-store'
    return resp


def _csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = _csrf


def _usuario_da_sessao():
    """Usuário logado, conferido no banco a cada requisição: desativar, trocar a senha ou o perfil
    derruba a sessão na hora (campo versao)."""
    login = session.get('login')
    if not login:
        return None
    u = contas.obter(login)
    if (not u or not u['ativo'] or u['versao'] != session.get('versao')
            or not contas.conferir_sessao(session.get('nonce'), login, _interativo())):
        session.clear()
        return None
    return u


def _interativo():
    """A requisição é uso de verdade (conta para o tempo ocioso)? As consultas automáticas da tela não são: a
    tela só manda X-Painel-Ativo quando a pessoa mexeu (clique, tecla, rolagem) há pouco."""
    return (request.method == 'POST' or request.endpoint in ('index', 'baixar_build', 'api_baixar_log')
            or request.headers.get('X-Painel-Ativo') == '1')


def _perfil_minimo():
    if request.method == 'POST':
        if request.endpoint in POST_QUALQUER:
            return 'leitura'
        return 'operador' if request.endpoint in POST_OPERADOR else 'admin'
    if request.endpoint in GET_LEITURA:
        return 'leitura'
    return 'operador' if request.endpoint in GET_OPERADOR else 'admin'  # GET_ADMIN e rota esquecida


def _token_de_servico():
    """Pedido de outro sistema deste servidor (o de chamados): conexão local e o token certo.
    Se um dia o painel ficar atrás de um proxy nesta máquina, bloquear /api/servico/ nele: tudo chegaria como local."""
    esperado = os.environ.get('PAINEL_CHAMADOS_TOKEN', '').strip()
    enviado = request.headers.get('X-Painel-Token', '')
    return (len(esperado) >= SERVICO_TOKEN_MIN and request.remote_addr in ('127.0.0.1', '::1')
            and secrets.compare_digest(enviado.encode(), esperado.encode()))


@app.before_request
def proteger():
    if request.endpoint in ('login', 'static'):
        return None
    if request.endpoint in SERVICO:
        return None if _token_de_servico() else (jsonify(erro='Não autorizado.'), 401)
    u = _usuario_da_sessao()
    if not u:
        if request.path.startswith('/api/'):
            return jsonify(erro='Sessão expirada. Entre de novo.'), 401
        return redirect(url_for('login'))
    g.usuario = u
    if request.method == 'POST':
        enviado = request.headers.get('X-CSRF-Token') or request.form.get('csrf')
        if not enviado or not secrets.compare_digest(enviado, session.get('csrf', '')):
            return jsonify(erro='Token CSRF inválido. Recarregue a página.'), 403
    minimo = _perfil_minimo()
    if not contas.pode(u['perfil'], minimo):  # o POST negado entra na auditoria (after_request) com 403
        msg = (f"Seu perfil ({contas.NOMES_PERFIL[u['perfil']]}) não permite esta ação: "
               f"precisa de {contas.NOMES_PERFIL[minimo]}.")
        if request.path.startswith('/api/'):
            return jsonify(erro=msg), 403
        abort(403, description=msg)
    sessoes.registrar_painel(u, _ip(), request.headers.get('User-Agent'), request.path)
    return None


def _resumo_pedido(status):
    """O que foi pedido, para a auditoria (sem senhas). Corpo recusado (413) não é lido de novo."""
    partes = [f'{k}={v}' for k, v in (request.view_args or {}).items()]
    if status == 413:
        return ' '.join(partes + ['(corpo grande demais)'])
    try:
        if request.is_json:
            corpo = request.get_json(silent=True)
            if isinstance(corpo, dict):
                partes += [f'{k}={str(v)[:80]}' for k, v in corpo.items()
                           if k not in CAMPOS_SECRETOS and v not in (None, '', {}, [])]
        elif request.files:
            partes += [f'arquivo={f.filename}' for f in request.files.values()]
    except Exception:  # noqa: BLE001 (a auditoria nunca pode derrubar a resposta)
        pass
    if g.get('auditoria_extra'):  # o que a rota quer deixar na auditoria (ex.: resultado da resposta no WhatsApp)
        partes.append(g.auditoria_extra)
    if g.get('auditoria_tarefa'):  # o resultado final da tarefa aparece na auditoria (api_auditoria)
        partes.append(f'tarefa_criada={g.auditoria_tarefa}')
    return ' '.join(partes)


@app.after_request
def auditar(resp):
    u = g.get('usuario')
    if request.method == 'POST' and u and request.endpoint not in ('login', None):
        contas.registrar(u['login'], _ip(), request.endpoint, request.path, _resumo_pedido(resp.status_code), resp.status_code)
    return resp


@app.context_processor
def _usuario_no_template():
    return {'usuario': g.get('usuario'), 'nomes_perfil': contas.NOMES_PERFIL}


def _ip():
    return request.remote_addr or '?'


@app.route('/login', methods=['GET', 'POST'])
def login():
    erro = None
    # Primeira subida com usuários: a senha antiga do .env vira o usuário "admin".
    contas.garantir_inicial(os.environ.get('PAINEL_SENHA_HASH'))
    if request.method == 'POST':
        enviado = request.form.get('csrf', '')
        # Sem sessão, session.get('csrf', '') é '' e compare_digest('', '') daria True.
        if not enviado or not secrets.compare_digest(enviado, session.get('csrf', '')):
            erro = 'Página expirada. Tente de novo.'
        else:
            ip = _ip()
            # A tentativa conta antes de conferir a senha, dentro do lock: requisições em paralelo
            # não conseguem ler o mesmo contador e passar do limite.
            with _falhas_lock:
                falhas, ate = _falhas.get(ip, (0, None))
                bloqueado = ate is not None and datetime.now() < ate
                if not bloqueado:
                    falhas += 1
                    _falhas[ip] = (0, datetime.now() + BLOQUEIO) if falhas >= MAX_FALHAS else (falhas, None)
            tentado = re.sub(r'[^a-z0-9._-]', '', (request.form.get('login') or '').strip().lower())[:30]
            u = None if bloqueado else contas.autenticar(tentado, request.form.get('senha', ''))
            if bloqueado:
                erro = f'Muitas tentativas. Tente de novo às {ate:%H:%M}.'
            elif u:
                with _falhas_lock:
                    _falhas.pop(ip, None)
                contas.fechar_sessao(session.get('nonce'))  # login de novo no mesmo navegador: a anterior acaba
                session.clear()
                session.permanent = True
                session['login'] = u['login']
                session['versao'] = u['versao']
                session['nonce'] = contas.abrir_sessao(u['login'])
                _csrf()
                log.info('Login de %s (%s)', u['login'], ip)
                contas.registrar(u['login'], ip, 'login', status=200)
                return redirect(url_for('index'))
            else:
                # O texto tentado só vai para o log e a auditoria se for um usuário que existe: quem digita a
                # senha no campo do usuário não deixa a senha gravada (só admin).
                existe = bool(tentado) and contas.obter(tentado) is not None
                quem = f'usuário {tentado}' if existe else 'usuário que não existe'
                log.warning('Login errado de %s: %s (%d)', ip, quem, falhas)
                contas.registrar(tentado if existe else None, ip, 'login_falhou', status=401)
                time.sleep(1)
                erro = 'Usuário ou senha incorretos.'
    lembrado = request.form.get('login', '') if request.method == 'POST' else ''
    return render_template('login.html', erro=erro, login=lembrado[:30])


@app.post('/logout')
def logout():
    sessoes.sair_painel(g.usuario['login'], _ip())
    contas.fechar_sessao(session.get('nonce'))  # o cookie, mesmo copiado, não vale mais
    session.clear()
    return redirect(url_for('login'))


# --- usuários do painel e auditoria (contas.py) ---
@app.errorhandler(contas.Erro)
def erro_conta(e):
    return jsonify(erro=str(e)), 422


@app.get('/api/eu')
def api_eu():
    u = g.usuario
    return jsonify(login=u['login'], nome=u['nome'], perfil=u['perfil'], perfil_nome=contas.NOMES_PERFIL[u['perfil']])


@app.post('/api/eu/senha')
def api_minha_senha():
    d = _json()
    u = contas.trocar_propria_senha(g.usuario['login'], d.get('atual'), d.get('nova'))
    session['versao'] = u['versao']  # esta sessão continua; as outras do mesmo usuário caem
    return jsonify(ok=True)


@app.post('/api/eu/menu')
def api_meu_menu():
    """Ordem do menu lateral de quem está logado: {"ordem": [ids]} ou {"ordem": null} para a padrão."""
    d = _json()
    if 'ordem' not in d:
        abort(400, description='Falta a ordem do menu.')
    return jsonify(ordem=menu.salvar(g.usuario['login'], d['ordem']))


@app.get('/api/contas')
def api_contas():
    return jsonify(usuarios=contas.listar(), senha_min=contas.SENHA_MIN,
                   perfis=[{'id': p, 'nome': contas.NOMES_PERFIL[p]} for p in contas.PERFIS])


@app.post('/api/contas')
def api_contas_acao():
    d = _json()
    acao, login = d.get('acao'), str(d.get('login') or '')
    eu = g.usuario['login']
    if acao == 'criar':
        contas.criar(login, d.get('nome'), d.get('perfil'), d.get('senha'))
    elif acao == 'alterar':
        if login == eu and d.get('perfil') not in (None, g.usuario['perfil']):
            abort(400, description='Para mudar o seu próprio perfil, peça a outro administrador.')
        contas.alterar(login, nome=d.get('nome'), perfil=d.get('perfil'))
    elif acao == 'senha':
        if login == eu:
            abort(400, description='Para a sua própria senha, use "Minha senha".')
        contas.alterar(login, senha=d.get('senha'))
    elif acao in ('ativar', 'desativar', 'remover'):
        if login == eu:
            abort(400, description='Você não pode desativar nem remover o próprio usuário.')
        if acao == 'remover':
            contas.remover(login)
        else:
            contas.alterar(login, ativo=acao == 'ativar')
    else:
        abort(400, description='Ação inválida.')
    return jsonify(usuarios=contas.listar())


RE_ACAO_AUDITORIA = re.compile(r'^(?:negado:)?[a-z0-9_]{1,60}$')
RE_TAREFA_CRIADA = re.compile(r'\btarefa_criada=(\d{8}-\d{6}-[0-9a-f]{4})\b')


@app.get('/api/auditoria')
def api_auditoria():
    """O pedido (quem, o quê, HTTP) e, quando ele virou tarefa, como a tarefa terminou."""
    a = request.args
    registros = contas.auditoria(a.get('limite', 300, type=int), a.get('login') or None,
                                 (a.get('texto') or '')[:80] or None,
                                 acoes=[x for x in a.getlist('acao')[:200] if RE_ACAO_AUDITORIA.match(x)])
    for r in registros:
        m = RE_TAREFA_CRIADA.search(r.get('detalhe') or '')
        if m:
            r['detalhe'] = RE_TAREFA_CRIADA.sub('', r['detalhe']).strip()
            t = fila.obter(m.group(1))
            r['tarefa'] = ({k: t.get(k) for k in ('id', 'titulo', 'status', 'resultado', 'fim')}
                           | {'voltou_automatico': bool((t.get('meta') or {}).get('voltou_automatico'))}) if t \
                else {'id': m.group(1), 'status': 'apagada'}
    return jsonify(registros=registros, usuarios=[u['login'] for u in contas.listar()])


# --- páginas ---
@app.get('/')
def index():
    return render_template('index.html', itens_menu=menu.itens_de(g.usuario['login']))


# --- estado ---
def _token_info():
    exp = os.environ.get('GITHUB_TOKEN_EXPIRA')
    info = {'configurado': bool(os.environ.get('GITHUB_TOKEN')), 'expira': exp, 'dias': None}
    try:
        info['dias'] = (date.fromisoformat(exp) - date.today()).days
    except (TypeError, ValueError):
        pass
    return info


RE_ENDERECO = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')


def _endereco(s):
    """Nome (sem http:// nem porta) usado nos links "Abrir sistema", do campo "endereco" do servicos.json.
    Sem ele (ou inválido), a tela usa o mesmo endereço pelo qual o painel foi aberto."""
    e = s.get('endereco')
    return e.lower() if isinstance(e, str) and RE_ENDERECO.match(e) else None


def _cfg_publica(s):
    campos = ('id', 'nome', 'repo', 'tipo', 'porta', 'porta_teste', 'critico', 'painel', 'observacao', 'health')
    return {**{k: s.get(k) for k in campos}, 'endereco': _endereco(s), 'usuarios': usuarios_app.publica(s)}


@app.get('/api/estado')
def api_estado():
    snap = mon.instantaneo()
    lista = []
    for s in config.servicos():
        item = _cfg_publica(s)
        item['status'] = snap['servicos'].get(s['id'], {})
        item['tarefa'] = fila.ativa_para(f"servico:{s['id']}") or fila.ativa_para(f"repo:{s['repo']}")
        lista.append(item)
    repos = {}
    homolog = homologacao.publico()
    for repo, svcs in config.repos().items():
        v = snap['versoes'].get(repo)
        repos[repo] = {'servicos': [s['id'] for s in svcs], 'versao': v,
                       'critico': any(s.get('critico') for s in svcs),
                       'tarefa': fila.ativa_para(f'repo:{repo}'),
                       'ci': {'local': ci.em_cache(repo, (v or {}).get('sha')),
                              'remoto': ci.em_cache(repo, (v or {}).get('remoto_sha'))},
                       'homologacao': homolog.get(repo),
                       'homologavel': [s['id'] for s in svcs if not homologacao.motivo_sem_teste(s)],
                       'sem_teste': {s['id']: homologacao.motivo_sem_teste(s) for s in svcs
                                     if not s.get('painel') and homologacao.motivo_sem_teste(s)}}
    recentes = fila.listar()
    ativas = [{k: t[k] for k in ('id', 'titulo', 'status', 'inicio', 'tipo')}
              for t in recentes if t['status'] in ('fila', 'rodando') and _ve_tarefa(t)]
    # Mesma base dos alertas por e-mail (agenda.condicoes), mais o que só a tela mostra (atencao.py).
    conds = agenda.condicoes(datetime.now(), snap, tela=True) if snap.get('atualizado') else None
    lista_atencao = atencao.montar(conds, snap, config.servicos(), repos, homolog, recentes) if conds is not None else []
    # Fora do gerenciador: só leitura (nenhuma rota de ação aceita esses ids).
    externos = [{'id': e['id'], 'nome': e.get('nome') or e['id'], 'observacao': e.get('observacao'),
                 'status': snap['externos'].get(e['id'], {})} for e in config.externos()]
    return jsonify(servicos=lista, repos=repos, maquina=snap['maquina'], atualizado=snap['atualizado'],
                   token=_token_info(), infra=config.INFRA_REPO, tarefas_ativas=ativas,
                   painel_servico=acoes.rodando_como_servico(), externos=externos,
                   boot_resumo=snap['boot_resumo'], reinicio_diario=config.reinicio_diario(),
                   busca_github=snap['busca'], eu={k: g.usuario[k] for k in ('login', 'nome', 'perfil')},
                   alertas_ativos=len(alertas.publico()['ativos']), usuarios_ativos=_resumo_sessoes(),
                   atencao=lista_atencao, agora=datetime.now().isoformat(timespec='seconds'))


# --- usuários ativos agora (sessoes.py) ---
def _resumo_sessoes():
    """Só os números, para a visão geral (os nomes ficam em /api/sessoes, que pede perfil operador)."""
    r = sessoes.instantaneo()
    return {'pessoas': r['pessoas_ativas'], 'sistemas_com_uso': r['sistemas_com_uso'], 'atualizado': r['atualizado'],
            'por_sistema': {sid: v['ativos'] for sid, v in r['sistemas'].items()}}


@app.get('/api/sessoes')
def api_sessoes():
    nomes = {s['id']: s.get('nome') or s['id'] for s in config.servicos()}
    r = sessoes.instantaneo()
    sistemas = [{'id': sid, 'nome': nomes.get(sid, sid), **v} for sid, v in r['sistemas'].items()]
    sistemas.sort(key=lambda x: (-x['ativos'], -x['parados'], x['nome'].lower()))
    return jsonify({**{k: v for k, v in r.items() if k != 'sistemas'}, 'sistemas': sistemas})


def _json():
    return request.get_json(silent=True) or {}


def _enfileirar(*args, **kwargs):
    kwargs['meta'] = {**(kwargs.get('meta') or {}), 'por': g.usuario['login']}
    try:
        t = fila.enfileirar(*args, **kwargs)
    except tarefas.Ocupado as e:
        return jsonify(erro=str(e), tarefa=e.tarefa), 409
    g.auditoria_tarefa = t['id']
    return jsonify(tarefa=t), 202


def _exigir_confirmacao(criticos, esperado):
    """Nos sistemas críticos, o usuário precisa digitar o nome (conferido também aqui no servidor)."""
    if criticos and (_json().get('confirmacao') or '').strip() != esperado:
        abort(400, description=f'Sistema crítico: digite "{esperado}" para confirmar.')


@app.errorhandler(HTTPException)
def erro_json(e):
    """Na API, todo erro sai em JSON (405, 413 e 500 saíam como HTML e a tela não mostrava a causa)."""
    if request.path.startswith('/api/'):
        if e.code == 500:  # exceção não tratada: o Flask já gravou o traceback no log do painel
            return jsonify(erro='Erro interno do painel. Veja o log do serviço empresa-painel.'), 500
        if e.code == 413:
            limite = '25 MB' if request.path.endswith('/anexos') else '64 KB'
            return jsonify(erro=f'Envio grande demais (limite desta operação: {limite}).'), 413
        return jsonify(erro=e.description), e.code
    return e


def _servico_ou_404(sid):
    s = config.servico(sid) if ID_VALIDO.match(sid) else None
    if not s:
        abort(404, description='Sistema não encontrado.')
    return s


def _repo_ou_404(repo):
    if not ID_VALIDO.match(repo) or repo not in config.repos():
        abort(404, description='Repositório não encontrado.')
    return repo


# --- serviços ---
@app.post('/api/servicos/<sid>/<acao>')
def api_acao_servico(sid, acao):
    s = _servico_ou_404(sid)
    if acao not in acoes.ACOES_WINSW:
        abort(404, description='Ação inválida.')
    if s.get('painel'):
        abort(400, description='Use "Reiniciar painel" no topo da página.')
    if acao != 'iniciar':
        _exigir_confirmacao(s.get('critico'), s['id'])
    log.info('%s %s por %s', acao, sid, _ip())
    # Fila própria: não espera um deploy de 45 min de outro sistema. Com o deploy do próprio repositório
    # não convive ("tambem"): o Atualizar acharia o serviço parado de propósito no meio do reinício.
    return _enfileirar(acao, f"{acao.capitalize()} {s['nome']}", [f'servico:{sid}'], acoes.acao_servico(s, acao),
                       fila='rapidas', tambem=[f"repo:{s['repo']}"])


@app.get('/api/servicos/<sid>/logs')
def api_logs(sid):
    s = _servico_ou_404(sid)
    lista = [{k: v for k, v in a.items() if k != 'caminho'} for a in monitor_mod.arquivos_log(s)]
    return jsonify(arquivos=lista)


@app.get('/api/servicos/<sid>/logs/<path:nome>')
def api_log(sid, nome):
    s = _servico_ou_404(sid)
    linhas = min(max(request.args.get('linhas', 400, type=int), 10), 8000)
    try:
        return jsonify(texto=monitor_mod.ler_log(s, nome, linhas))
    except KeyError:
        abort(404, description='Log não encontrado.')


@app.get('/api/servicos/<sid>/baixar-log/<path:nome>')
def api_baixar_log(sid, nome):
    """Arquivo inteiro. Só nomes da lista branca (arquivos_log); nenhum caminho vem do usuário."""
    s = _servico_ou_404(sid)
    arq = next((a for a in monitor_mod.arquivos_log(s) if a['nome'] == nome), None)
    if arq is None:
        abort(404, description='Log não encontrado.')
    log.info('download do log %s/%s por %s', sid, nome, _ip())
    return send_file(arq['caminho'], mimetype='text/plain', as_attachment=True,
                     download_name=f"{sid}-{Path(nome).name}", conditional=False, max_age=0)


# ---------- usuários do sistema (pelo script que o próprio sistema expõe; ver usuarios_app.py)
def _usuarios(s, pedido):
    try:
        return jsonify(usuarios=usuarios_app.executar(s, pedido))
    except usuarios_app.Falha as e:
        return jsonify(erro=str(e)), 422


@app.get('/api/servicos/<sid>/usuarios')
def api_usuarios(sid):
    return _usuarios(_servico_ou_404(sid), {'acao': 'listar'})


@app.post('/api/servicos/<sid>/usuarios')
def api_usuarios_acao(sid):
    s = _servico_ou_404(sid)
    corpo = _json()
    pedido = {k: corpo.get(k) for k in ('acao', 'login', 'nome', 'senha') if isinstance(corpo.get(k), str)}
    if pedido.get('acao') == 'listar' or pedido.get('acao') not in usuarios_app.ACOES:
        abort(400, description='Ação inválida.')
    try:
        lista = usuarios_app.executar(s, pedido)
    except usuarios_app.Falha as e:
        return jsonify(erro=str(e)), 422
    # a senha nunca vai para o log
    log.info('usuários de %s: %s %s por %s', s['id'], pedido['acao'], (pedido.get('login') or '').upper(), _ip())
    return jsonify(usuarios=lista)


@app.post('/api/servicos/<sid>/erros/visto')
def api_erros_vistos(sid):
    s = _servico_ou_404(sid)
    mon.marcar_erros_vistos(s['id'])
    return jsonify(ok=True)


# --- histórico de CPU/memória ---
def _ms(d):
    return int(d.timestamp() * 1000)


@app.get('/api/historico')
def api_historico():
    """?alvo=maquina|<id do serviço>&horas=1..168. Pontos agrupados + marcas de reinício."""
    alvo = request.args.get('alvo', '')
    if alvo != historico.MAQUINA:
        alvo = _servico_ou_404(alvo)['id']
    horas = min(max(request.args.get('horas', 24, type=int), 1), historico.HORAS_MAX)
    inicio = datetime.now() - timedelta(hours=horas)
    dados = historico.consultar(alvo, horas)
    marcas = []
    vistos = []
    boot_atual = mon.instantaneo()['maquina'].get('boot')
    for b in [{'boot': boot_atual, 'no_horario': None}] + boots.carregar():
        try:
            d = datetime.fromisoformat(b['boot'])
        except (TypeError, ValueError):
            continue
        if d >= inicio and not any(boots.mesmo_boot(d, v) for v in vistos):
            vistos.append(d)
            marcas.append({'t': _ms(d), 'tipo': 'boot'})
    if alvo != historico.MAQUINA:
        marcas += [{'t': _ms(d), 'tipo': 'reinicio'} for d in mon.reinicios(alvo) if d >= inicio]
    marcas.sort(key=lambda m: m['t'])
    return jsonify(alvo=alvo, horas=horas, marcas=marcas, **dados)


# --- repositórios ---
@app.post('/api/repos/<repo>/verificar')
def api_verificar(repo):
    mon.verificar_github(None if repo == '*' else _repo_ou_404(repo))
    return jsonify(ok=True, busca=mon.instantaneo()['busca']), 202


def _criticos_do_repo(repo):
    return [s['id'] for s in config.repos()[repo] if s.get('critico')]


def _token():
    token = os.environ.get('GITHUB_TOKEN')
    if not token:
        abort(400, description='GITHUB_TOKEN não configurado no .env do painel.')
    return token


def _conferir_ci(repo, sha, token):
    """Versão com os testes do GitHub (Actions) vermelhos só entra com "ignorar_ci" (digitando a frase)."""
    # O monitor atualiza o cache a cada minuto: a rede só é usada se ainda não há resultado.
    r = (ci.em_cache(repo, sha) or ci.status(repo, sha, token)) if sha else None
    if r and r['estado'] == 'falha' and not _json().get('ignorar_ci'):
        abort(409, description=f'Os testes do GitHub falharam em {sha[:7]} ({r.get("nome") or "CI"}). '
                               'Corrija antes ou confirme que quer instalar mesmo assim.')
    return r


@app.post('/api/repos/<repo>/atualizar')
def api_atualizar(repo):
    repo = _repo_ou_404(repo)
    token = _token()
    _exigir_confirmacao(_criticos_do_repo(repo), repo)
    # O commit que a tela mostrou (remoto_sha do último fetch): é ele que entra, mesmo que chegue outro depois.
    sha = (mon.instantaneo()['versoes'].get(repo) or {}).get('remoto_sha') if repo != config.INFRA_REPO else None
    _conferir_ci(repo, sha, token)
    log.info('atualizar %s por %s', repo, g.usuario['login'])
    return _enfileirar('atualizar', f'Atualizar {repo} do GitHub', [f'repo:{repo}'], acoes.atualizar_repo(repo, token, sha),
                       meta={'ignorou_ci': bool(_json().get('ignorar_ci'))})


# --- homologação: versão nova em paralelo, na porta de teste (homologacao.py) ---
def _homologavel(repo):
    repo = _repo_ou_404(repo)
    if repo == config.INFRA_REPO:
        abort(400, description='A infra e o painel não têm homologação em paralelo.')
    return repo


def _sha_para_testar(repo):
    """"Testar de novo" de um teste pronto: o mesmo commit (não um que chegou depois no GitHub). De um teste que
    falhou: o último do GitHub, que pode ser a correção (repetir o commit que falhou não adianta)."""
    h = homologacao.carregar().get(repo)
    if h and h.get('sha') and h.get('situacao') != 'falhou':
        return h['sha']
    return (mon.instantaneo()['versoes'].get(repo) or {}).get('remoto_sha')


def _exigir_homologavel(repo):
    if not homologacao.elegiveis(repo):
        fora = '; '.join(f"{s['nome']}: {m}" for s, m in homologacao.bloqueados(repo))
        abort(400, description='Nada deste repositório pode ser testado em paralelo'
                               + (f' ({fora}).' if fora else ' (nenhum sistema instalado).'))


@app.post('/api/repos/<repo>/homologar')
def api_homologar(repo):
    repo = _homologavel(repo)
    token = _token()
    _exigir_homologavel(repo)
    sha = _sha_para_testar(repo)
    _conferir_ci(repo, sha, token)
    log.info('homologar %s por %s', repo, g.usuario['login'])
    return _enfileirar('homologar', f'Testar versão nova de {repo} (porta de teste)', [f'repo:{repo}'],
                       homologacao.homologar(repo, token, sha, por=g.usuario['login']))


@app.post('/api/repos/<repo>/publicar')
def api_publicar(repo):
    repo = _homologavel(repo)
    token = _token()
    h = homologacao.carregar().get(repo)
    if not h or h.get('situacao') != 'pronto':
        abort(400, description='Não há versão testada e pronta deste repositório.')
    _exigir_confirmacao(_criticos_do_repo(repo), repo)
    log.info('publicar %s (%s) por %s', repo, h['sha'][:7], g.usuario['login'])
    return _enfileirar('publicar', f"Publicar {repo} {h['sha'][:7]} em produção", [f'repo:{repo}'],
                       homologacao.publicar(repo, token))


@app.post('/api/repos/<repo>/descartar')
def api_descartar_teste(repo):
    repo = _homologavel(repo)
    log.info('descartar teste de %s por %s', repo, g.usuario['login'])
    return _enfileirar('descartar', f'Descartar teste de {repo}', [f'repo:{repo}'], homologacao.descartar(repo))


# Tarefas que trocam o código de produção e podem ser desfeitas com "Voltar versão" (publicar = atualizar
# para o commit testado).
DESFAZIVEIS = ('atualizar', 'publicar')


def _origem_do_voltar(repo, tid):
    origem = fila.obter(str(tid or ''))
    if (not origem or origem['tipo'] not in DESFAZIVEIS + ('voltar',) or f'repo:{repo}' not in origem['alvos']
            or origem['status'] in tarefas.ATIVAS or not origem['meta'].get('antes')):
        abort(400, description='Escolha uma atualização deste repositório para desfazer.')
    if origem['meta'].get('voltou_para'):
        abort(400, description='Essa atualização já voltou sozinha para a versão anterior.')
    return origem


@app.post('/api/repos/<repo>/voltar')
def api_voltar(repo):
    repo = _repo_ou_404(repo)
    origem = _origem_do_voltar(repo, _json().get('tarefa'))
    _exigir_confirmacao(_criticos_do_repo(repo), repo)
    sha = origem['meta']['antes']
    log.info('voltar %s para %s por %s', repo, sha, _ip())
    return _enfileirar('voltar', f'Voltar {repo} para {sha[:7]}', [f'repo:{repo}'], acoes.voltar_versao(repo, sha),
                       meta={'origem': origem['id']})


REFAZIVEIS = ('atualizar', 'publicar', 'voltar', 'homologar')


@app.post('/api/tarefas/<tid>/refazer')
def api_refazer(tid):
    """Refaz uma tarefa de deploy que o reinício do painel interrompeu, com o que ela já tinha anotado: o mesmo
    commit, a versão de antes (para a volta automática) e quem estava parado de propósito."""
    t = fila.obter(tid) if ID_VALIDO.match(tid) else None
    if not t or t['tipo'] not in REFAZIVEIS or t['status'] != 'interrompida':
        abort(400, description='Só dá para refazer uma atualização, publicação, volta ou teste interrompido.')
    repo = next((a[5:] for a in t['alvos'] if a.startswith('repo:')), None)
    repo = _repo_ou_404(repo or '')
    m = t.get('meta') or {}
    meta = {'refaz': t['id'], **({'parados': m['parados']} if 'parados' in m else {})}
    if t['tipo'] == 'homologar':
        repo = _homologavel(repo)
        token = _token()
        _exigir_homologavel(repo)
        sha = m.get('sha') or _sha_para_testar(repo)
        _conferir_ci(repo, sha, token)
        log.info('refazer homologar %s por %s', repo, g.usuario['login'])
        return _enfileirar('homologar', f'Testar versão nova de {repo} (porta de teste)', [f'repo:{repo}'],
                           homologacao.homologar(repo, token, sha, por=g.usuario['login']), meta=meta)
    _exigir_confirmacao(_criticos_do_repo(repo), repo)
    if t['tipo'] == 'voltar':
        origem = _origem_do_voltar(repo, m.get('origem'))
        sha = origem['meta']['antes']
        log.info('refazer voltar %s para %s por %s', repo, sha, g.usuario['login'])
        return _enfileirar('voltar', f'Voltar {repo} para {sha[:7]}', [f'repo:{repo}'], acoes.voltar_versao(repo, sha),
                           meta={**meta, 'origem': origem['id']})
    token = _token()
    if t['tipo'] == 'publicar':
        h = homologacao.carregar().get(repo)
        if not h or h.get('situacao') != 'pronto' or (m.get('homologado') and m['homologado'] != h['sha']):
            abort(400, description='A versão testada mudou ou não está mais pronta: confira a gaveta do sistema.')
        log.info('refazer publicar %s (%s) por %s', repo, h['sha'][:7], g.usuario['login'])
        return _enfileirar('publicar', f"Publicar {repo} {h['sha'][:7]} em produção", [f'repo:{repo}'],
                           homologacao.publicar(repo, token, refazer_antes=m.get('antes')), meta=meta)
    sha = m.get('depois') or ((mon.instantaneo()['versoes'].get(repo) or {}).get('remoto_sha')
                              if repo != config.INFRA_REPO else None)
    _conferir_ci(repo, sha, token)
    log.info('refazer atualizar %s por %s', repo, g.usuario['login'])
    return _enfileirar('atualizar', f'Atualizar {repo} do GitHub', [f'repo:{repo}'],
                       acoes.atualizar_repo(repo, token, sha, refazer_antes=m.get('antes')),
                       meta={**meta, 'ignorou_ci': bool(_json().get('ignorar_ci'))})


# --- tarefas ---
def _alvos_do_filtro(texto):
    """?alvo=servico:<id>,repo:<repo>: formato inválido dá 400; sistema/repositório inexistente, 404."""
    alvos = set()
    for item in texto.split(','):
        tipo, _, nome = item.strip().partition(':')
        if tipo not in ('servico', 'repo', 'build') or not ID_VALIDO.match(nome):
            abort(400, description='Filtro de alvo inválido.')
        {'servico': _servico_ou_404, 'repo': _repo_ou_404, 'build': _build_ou_404}[tipo](nome)
        alvos.add(f'{tipo}:{nome}')
    return alvos


def _ve_tarefa(t):
    """Tarefas da aba Comandos guardam o perfil mínimo para ver título e saída (o terminal: só admin)."""
    return contas.pode(g.usuario['perfil'], (t.get('meta') or {}).get('perfil') or 'leitura')


@app.get('/api/tarefas')
def api_tarefas():
    alvo = request.args.get('alvo')
    if alvo is None:
        return jsonify(tarefas=fila.listar(filtro=_ve_tarefa))
    alvos = _alvos_do_filtro(alvo)
    return jsonify(tarefas=fila.listar(filtro=lambda t: bool(alvos & set(t['alvos'])) and _ve_tarefa(t)))


@app.get('/api/tarefas/<tid>/log')
def api_tarefa_log(tid):
    t = fila.obter(tid) if ID_VALIDO.match(tid) else None
    if not t or not _ve_tarefa(t):
        abort(404, description='Tarefa não encontrada.')
    desde = max(request.args.get('desde', 0, type=int), 0)
    arq = fila.arquivo_log(tid)
    texto, fim = '', desde
    if arq.exists():
        with open(arq, 'rb') as f:
            f.seek(desde)
            dados = f.read(512 * 1024)
        # Não cortar um caractere UTF-8 ao meio: os bytes incompletos do fim ficam para a próxima leitura.
        decodificador = codecs.getincrementaldecoder('utf-8')('replace')
        texto = decodificador.decode(dados, final=False)
        fim = desde + len(dados) - len(decodificador.getstate()[0])
    return jsonify(tarefa=t, texto=texto, fim=fim)


# --- builds ERP web ---
def _build_ou_404(bid):
    r = config.build_erp_web(bid) if ID_VALIDO.match(bid) else None
    if not r:
        abort(404, description='Build não encontrado.')
    return r


@app.get('/api/builds')
def api_builds():
    lista = []
    snap = mon.instantaneo()
    versoes, remotos = snap['versoes'], snap['remotos']
    for r in config.erp_web():
        # Último commit do GitHub (do clone de produção ou, sem ele, do ls-remote) para avisar que o
        # build ficou velho.
        v = versoes.get(r['repo']) or remotos.get(r['repo']) or {}
        github = ({k: v.get(k) for k in ('remoto_sha', 'remoto_curto', 'ultima_busca', 'erro_busca')}
                  if v.get('remoto_sha') or v.get('erro_busca') else None)
        if github:
            github['ci'] = ci.em_cache(r['repo'], v.get('remoto_sha'))
        lista.append({'id': r['id'], 'nome': r['nome'], 'repo': r['repo'], 'pendente': r.get('pendente'),
                      'historico': acoes.historico_builds(r)[:30], 'github': github,
                      'tarefa': fila.ativa_para(f"build:{r['id']}")})
    return jsonify(builds=lista, manter=config.manter_builds())


@app.post('/api/builds/<bid>/gerar')
def api_gerar_build(bid):
    r = _build_ou_404(bid)
    if r.get('pendente'):
        abort(400, description=r['pendente'])
    token = os.environ.get('GITHUB_TOKEN')
    if not token:
        abort(400, description='GITHUB_TOKEN não configurado no .env do painel.')
    log.info('build %s por %s', bid, _ip())
    return _enfileirar('build', f"Build {r['nome']}", [f'build:{bid}'], acoes.gerar_build(r, token), fila='builds')


@app.get('/builds/<bid>/<arquivo>')
def baixar_build(bid, arquivo):
    r = _build_ou_404(bid)
    if arquivo not in {b['arquivo'] for b in acoes.historico_builds(r)}:
        abort(404)
    return send_from_directory(acoes.pasta_builds(r), arquivo, as_attachment=True)


# --- aba SQL (catalogo_sql.py: leitura; sql_escrita.py: repositório) ---
# Nenhuma rota recebe SQL: o banco só é lido pelas consultas fixas do sql_banco.py.
# Histórico/diff (sql_historico.py): /api/sql/programas/<pid>/historico|comparar|versao.
# Etapa seguinte: alterações em /api/sql/alteracoes/*.
TIPOS_MIME_ANEXO = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'webp': 'image/webp',
                    'gif': 'image/gif', 'pdf': 'application/pdf'}


@app.errorhandler(catalogo_sql.ErroCadastro)
def erro_cadastro(e):
    return jsonify(erro=str(e), **e.extra), e.status


@app.errorhandler(ErroBanco)
def erro_banco(e):
    return jsonify(erro=str(e), banco=True), 503


def _forcar():
    return request.args.get('forcar') == '1'


@app.get('/api/sql/catalogo')
def api_sql_catalogo():
    return _catalogo_sql(False)


@app.post('/api/sql/catalogo/atualizar')
def api_sql_catalogo_atualizar():
    """O "Atualizar" da aba SQL: faz pull/push no GitHub, por isso é POST (CSRF e auditoria), e não GET."""
    return _catalogo_sql(True)


def _catalogo_sql(forcar):
    if forcar:
        sql_escrita.sincronizar(bloquear=True)
    else:
        sql_escrita.sincronizar()
    dados = catalogo_sql.catalogo(forcar)
    git = sql_escrita.estado_git()
    if git['pendentes'] and not git['gravando']:
        dados['atencao'].insert(0, {'nivel': 'alerta', 'titulo': f"{git['pendentes']} alteração(ões) não enviada(s) ao GitHub",
                                    'texto': git['erro'] or 'Estão salvas no servidor, falta enviar.', 'acao': 'git-enviar',
                                    'programa': None, 'objeto': None})
    dias = git['token_dias']
    if git['token_escrita'] and dias is not None and dias <= 30:
        dados['atencao'].append({'nivel': 'erro' if dias <= 7 else 'alerta',
                                 'titulo': 'Token de escrita do sql-empresa vencido' if dias < 0 else f'Token de escrita do sql-empresa expira em {dias} dia(s)',
                                 'texto': 'Gere outro no GitHub e rode scripts\\configurar-token-sql.ps1 no servidor.',
                                 'acao': None, 'programa': None, 'objeto': None})
    dados['git'] = git
    dados['sistemas'] = [{'id': s['id'], 'nome': s['nome']} for s in config.servicos()]
    return jsonify(dados)


@app.get('/api/sql/objeto')
def api_sql_objeto():
    """?nome=dbo.X[&detalhes=1]: situação no banco (sem definição)."""
    info, det = catalogo_sql.objeto_vivo(request.args.get('nome', ''), _forcar(), request.args.get('detalhes') == '1')
    return jsonify(objeto=catalogo_sql.publico(info), detalhes=det)


@app.get('/api/sql/objeto/definicao')
def api_sql_definicao():
    """Código atual no banco. Tabela não tem OBJECT_DEFINITION: vai o CREATE TABLE reconstruído."""
    nome = request.args.get('nome', '')
    info, _ = catalogo_sql.objeto_vivo(nome, _forcar())
    if info is None:
        abort(404, description='Objeto não existe no banco.')
    reconstruida = info['tipo'] == 'tabela'
    if reconstruida:
        info, det = catalogo_sql.objeto_vivo(nome, detalhes=True)
        definicao = catalogo_sql.ddl_tabela(info['nome'], det)
    else:
        definicao = info['definicao'] or ''
    return jsonify(nome=info['nome'], tipo=info['tipo'], alterado=info['alterado'], definicao=definicao,
                   reconstruida=reconstruida, lido_em=catalogo_sql.estado_banco()['lido_em'])


def _programa(pid):
    pasta = catalogo_sql.pasta_programa(pid)
    return pasta, catalogo_sql.ler_programa(pasta)


@app.get('/api/sql/programas/<pid>/script')
def api_sql_script(pid):
    """Script do repositório de um objeto do programa (pasta do programa ou repositório do sistema)."""
    _, p = _programa(pid)
    obj = catalogo_sql.objeto_do_programa(p, request.args.get('nome', ''), request.args.get('tipo') or None)
    if not obj:
        abort(404, description='Objeto não está neste programa.')
    s = obj['script'] or {}
    return jsonify(texto=catalogo_sql.texto_script(obj), caminho=s.get('caminho'), repo=s.get('repo'))


@app.get('/api/sql/programas/<pid>/texto')
def api_sql_texto(pid):
    """Arquivo de texto do programa (.sql, .md, .txt), para o visor."""
    pasta, _ = _programa(pid)
    caminho = request.args.get('caminho', '')
    alvo = catalogo_sql.caminho_seguro(pasta, caminho)
    if not alvo or not alvo.is_file() or catalogo_sql.ext(alvo.name) not in catalogo_sql.EXT_TEXTO:
        abort(404, description='Arquivo não encontrado.')
    if alvo.stat().st_size > catalogo_sql.MAX_TEXTO:
        abort(413, description='Arquivo grande demais para o visor: baixe.')
    from sql_scripts import ler_texto
    return jsonify(texto=ler_texto(alvo), caminho=caminho)


@app.get('/api/sql/programas/<pid>/anexo')
def api_sql_anexo(pid):
    """?arquivo=docs/x.pdf[&baixar=1]. Imagem e PDF abrem no navegador; o resto só baixa. SVG nunca é
    servido como imagem e HTML nunca é renderizado (sempre download, como octet-stream)."""
    pasta, p = _programa(pid)
    arquivo = request.args.get('arquivo', '')
    if arquivo not in {a['arquivo'] for a in p['anexos']}:
        abort(404, description='Anexo não está na lista deste programa.')
    alvo = catalogo_sql.caminho_seguro(pasta, arquivo)
    if not alvo or not alvo.is_file():
        abort(404, description='Arquivo do anexo não encontrado.')
    e = catalogo_sql.ext(alvo.name)
    baixar = request.args.get('baixar') == '1' or e not in TIPOS_MIME_ANEXO
    tipo = TIPOS_MIME_ANEXO.get(e) or ('text/plain' if e in catalogo_sql.EXT_TEXTO else 'application/octet-stream')
    if e == 'html' or e not in catalogo_sql.VISUAL_ANEXO:
        tipo = 'application/octet-stream'
    resp = send_file(alvo, mimetype=tipo, as_attachment=baixar, download_name=alvo.name, conditional=True, max_age=0)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-cache'
    if e == 'pdf' and not baixar:
        # O visor de PDF do navegador precisa poder se enquadrar na própria origem: só nesta resposta.
        resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
        resp.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'"
    else:
        resp.headers['X-Frame-Options'] = 'DENY'
        resp.headers['Content-Security-Policy'] = "default-src 'none'; img-src 'self'; frame-ancestors 'none'; sandbox"
    resp.headers['X-Painel-Anexo'] = '1'
    return resp


@app.post('/api/sql/programas/<pid>/anexos')
def api_sql_anexo_enviar(pid):
    # Limite só desta rota (o global continua 64 KB): 25 MB do arquivo + folga do multipart.
    request.max_content_length = sql_escrita.MAX_ANEXO + 256 * 1024
    log.info('anexo em %s por %s', pid, _ip())
    r = sql_escrita.adicionar_anexo(pid, request.files.get('arquivo'), request.form.get('titulo'),
                                    request.form.get('descricao'), request.form.get('substituir') == '1')
    return jsonify(r)


@app.post('/api/sql/programas/<pid>/anexos/remover')
def api_sql_anexo_remover(pid):
    d = _json()
    log.info('remover anexo em %s por %s', pid, _ip())
    return jsonify(sql_escrita.remover_anexo(pid, d.get('arquivo'), bool(d.get('apagar_arquivo'))))


@app.post('/api/sql/programas')
def api_sql_programa_novo():
    log.info('novo programa SQL por %s', _ip())
    return jsonify(sql_escrita.criar_programa(_json()))


@app.post('/api/sql/programas/<pid>')
def api_sql_programa_editar(pid):
    log.info('editar programa SQL %s por %s', pid, _ip())
    return jsonify(sql_escrita.editar_programa(pid, _json()))


@app.post('/api/sql/programas/<pid>/remover')
def api_sql_programa_remover(pid):
    log.info('remover programa SQL %s por %s', pid, _ip())
    return jsonify(sql_escrita.remover_programa(pid, _json().get('confirmacao')))


@app.post('/api/sql/programas/<pid>/objetos')
def api_sql_objeto_adicionar(pid):
    log.info('adicionar objeto em %s por %s', pid, _ip())
    return jsonify(sql_escrita.adicionar_objeto(pid, _json()))


@app.post('/api/sql/programas/<pid>/objetos/remover')
def api_sql_objeto_remover(pid):
    d = _json()
    log.info('remover objeto de %s por %s', pid, _ip())
    return jsonify(sql_escrita.remover_objeto(pid, d.get('tipo'), d.get('nome')))


@app.post('/api/sql/programas/<pid>/objetos/atualizar-do-banco')
def api_sql_objeto_do_banco(pid):
    """Grava no script do sql-empresa a definição atual do banco (só lê o banco; nada é executado lá)."""
    d = _json()
    log.info('atualizar script de %s %s com o banco por %s', pid, d.get('nome'), _ip())
    return jsonify(sql_escrita.atualizar_script_do_banco(pid, d.get('tipo'), d.get('nome')))


def _objeto_do_programa(pid):
    _, p = _programa(pid)
    obj = catalogo_sql.objeto_do_programa(p, request.args.get('nome', ''), request.args.get('tipo') or None)
    if not obj:
        abort(404, description='Objeto não está neste programa.')
    return p, obj


@app.get('/api/sql/programas/<pid>/historico')
def api_sql_historico(pid):
    """Linha do tempo de cada objeto do programa: versões no banco (capturadas agora, se mudaram) e
    commits do script."""
    _, p = _programa(pid)
    return jsonify(sql_historico.linha_do_tempo(p))


@app.get('/api/sql/programas/<pid>/comparar')
def api_sql_comparar(pid):
    """?nome&tipo&a&b — a/b: banco | repo | v:<id> | c:<commit> | anterior (b = a versão antes de a)."""
    p, obj = _objeto_do_programa(pid)
    a, b = request.args.get('a', ''), request.args.get('b', '')
    if b == 'anterior':
        b, a = a, sql_historico.referencia_anterior(p, obj, a)
        if not a:
            abort(404, description='Esta é a primeira versão: não há anterior para comparar.')
    return jsonify(sql_historico.comparar_refs(p, obj, a, b))


@app.get('/api/sql/programas/<pid>/versao')
def api_sql_versao(pid):
    """?nome&tipo&ref: texto de uma versão (para ver e baixar)."""
    p, obj = _objeto_do_programa(pid)
    return jsonify(sql_historico.resolver(p, obj, request.args.get('ref', '')))


@app.get('/api/sql/descobrir')
def api_sql_descobrir():
    return jsonify(catalogo_sql.descobrir(_forcar()))


@app.get('/api/sql/buscar')
def api_sql_buscar():
    a = request.args
    return jsonify(catalogo_sql.buscar(a.get('texto', '')[:128], a.get('tipo', ''), a.get('desde', '')))


@app.post('/api/sql/ignorar')
def api_sql_ignorar():
    log.info('ignorar objeto na descoberta por %s', _ip())
    return jsonify(sql_escrita.ignorar(_json().get('nome')))


@app.post('/api/sql/git/enviar')
def api_sql_git_enviar():
    log.info('enviar sql-empresa ao GitHub por %s', _ip())
    return jsonify(sql_escrita.enviar_pendentes())


# --- operação: alertas, backup, relatório semanal, conferência do servidor ---
def _ultima_tarefa(tipo):
    return next((t for t in fila.listar(limite=300) if t['tipo'] == tipo), None)


@app.get('/api/operacao')
def api_operacao():
    agora = datetime.now()
    estado_agenda = config.ler_json(agenda_mod.caminho(), {})
    cb, cr = backup.cfg(), relatorio.cfg()
    email = notificacoes.configuracao()
    email['para'] = [f"{e.split('@')[0][:2]}…@{e.split('@')[-1]}" if '@' in e else '…' for e in email['para']]
    return jsonify(
        email=email, alertas=alertas.publico(), config_alertas=alertas_mod.cfg(),
        backup={'config': {k: cb[k] for k in ('ativo', 'destino', 'horario', 'manter', 'manter_semanais', 'manter_local')},
                'drive': drive.link() if drive.ligado() else None, 'credencial': bool(os.environ.get('BACKUP_USUARIO')), 'historico': backup.historico()[:30],
                'tarefa': fila.ativa_para('backup'), 'ultimo_dia': estado_agenda.get('backup_dia')},
        relatorio={'config': cr, 'enviado': estado_agenda.get('relatorio_enviado')},
        conferencia={'ultima': _ultima_tarefa('conferir'), 'tarefa': fila.ativa_para('servidor')},
        agora=agora.isoformat(timespec='seconds'))


@app.post('/api/operacao/alerta-teste')
def api_alerta_teste():
    try:
        notificacoes.enviar('E-mail de teste do painel',
                            f"Teste pedido por {g.usuario['login']} em {datetime.now():%d/%m/%Y %H:%M}. "
                            'Se chegou, os alertas e o relatório semanal vão chegar também.')
    except notificacoes.ErroEnvio as e:
        return jsonify(erro=str(e)), 422
    return jsonify(ok=True, para=len(notificacoes.destinatarios()))


@app.post('/api/operacao/backup')
def api_backup_agora():
    return _enfileirar('backup', 'Backup (manual)', ['backup'], backup.tarefa_backup(), fila='manutencao')


@app.post('/api/operacao/backup/testar')
def api_backup_testar():
    arquivo = str(_json().get('arquivo') or '')
    if not backup.RE_ARQUIVO.match(arquivo):
        abort(400, description='Arquivo de backup inválido.')
    return _enfileirar('testar-backup', f'Conferir {arquivo}', ['backup'], backup.tarefa_testar(arquivo), fila='manutencao')


@app.get('/api/operacao/relatorio')
def api_relatorio():
    dias = min(max(request.args.get('dias', 7, type=int), 1), 14)
    return jsonify(relatorio.gerar(dias=dias, mon=mon, fila=fila, alertas=alertas))


@app.post('/api/operacao/relatorio/enviar')
def api_relatorio_enviar():
    r = relatorio.gerar(mon=mon, fila=fila, alertas=alertas)
    try:
        notificacoes.enviar(relatorio.assunto(r), relatorio.texto(r), relatorio.html(r))
    except notificacoes.ErroEnvio as e:
        return jsonify(erro=str(e)), 422
    return jsonify(ok=True)


@app.post('/api/operacao/conferir-servidor')
def api_conferir_servidor():
    return _enfileirar('conferir', 'Conferir configuração do servidor', ['servidor'], acoes.conferir_servidor(),
                       fila='manutencao')


# --- aba WhatsApp (whatsapp_gateway.py: API interna do serviço wpp-gateway) ---
# Telefone (4 últimos dígitos), texto das mensagens e nome do motorista: só operador e admin.
RE_DIA = re.compile(r'^\d{4}-\d{2}-\d{2}$')
RE_FILTRO_WPP = re.compile(r'^[A-Za-z0-9_]{1,40}$')
TEXTO_CHAT_MAX = 1000
# Resultados da SP_AVISO_V2_PERGUNTA_RESPOSTA além de REGISTRADA (os selos curtos ficam em WPP_RESULTADO no JS).
RESULTADOS_RESPOSTA = {
    'JA_RESPONDIDA': 'Essa pergunta já tinha resposta ou a visita já tem um SIM. Nada mudou.',
    'PRAZO_ENCERRADO': ('Prazo encerrado: passou o prazo da pergunta das 3 h; a resposta não vale e a cobrança segue '
                        'pelo raio. Nada foi registrado.'),
    'EXPIRADA': 'Pergunta com mais de 24 h: não aceita mais resposta. Nada foi registrado.',
    'NAO_ENCONTRADA': 'Pergunta não encontrada no banco.',
    'INVALIDA': 'O banco recusou o pedido (resposta ou pergunta inválida).',
}


@app.errorhandler(whatsapp_gateway.ErroGateway)
def erro_gateway(e):
    return jsonify(erro=str(e), gateway=True), e.status


def _ve_pessoal():
    return contas.pode(g.usuario['perfil'], 'operador')


GZIP_MINIMO = 1024


def _json_leve(dados):
    """Resposta das leituras que a tela repete: 304 sem corpo se nada mudou desde o ETag que ela mandou, e gzip.
    O `no-store` continua (cabecalhos): são dados pessoais, e quem guarda o ETag é a memória da página, não o cache
    do navegador. `agora` fica fora do ETag, senão ele mudaria a cada segundo."""
    base = json.dumps({k: v for k, v in dados.items() if k != 'agora'}, sort_keys=True, ensure_ascii=False)
    etag = hashlib.sha256(base.encode()).hexdigest()[:32]
    if request.if_none_match.contains(etag):
        resp = app.response_class(status=304)
    else:
        resp = jsonify(dados)
        if 'gzip' in request.accept_encodings and len(resp.data) >= GZIP_MINIMO:
            resp.data = gzip.compress(resp.data, 5)
            resp.headers['Content-Encoding'] = 'gzip'
    resp.headers['Vary'] = 'Accept-Encoding'
    resp.set_etag(etag)
    return resp


@app.get('/api/whatsapp/resumo')
def api_whatsapp_resumo():
    status = mon.instantaneo()['servicos'].get(whatsapp_gateway.SERVICO_ID, {})
    s = config.servico(whatsapp_gateway.SERVICO_ID)
    try:
        gateway, erro = whatsapp_gateway.saude(), None
    except whatsapp_gateway.ErroGateway as e:
        gateway, erro = None, str(e)
    return jsonify(cadastrado=bool(s), servico={'nome': (s or {}).get('nome'), 'porta': (s or {}).get('porta'),
                                                'status': status},
                   gateway=gateway, erro=erro, token=whatsapp_gateway.configurado(), ve_pessoal=_ve_pessoal())


@app.get('/api/whatsapp/eventos')
def api_whatsapp_eventos():
    a = request.args
    filtros = {'limite': min(max(a.get('limite', 200, type=int), 1), 500), 'antes_id': a.get('antes_id', type=int)}
    for k in ('categoria', 'tipo', 'handler'):
        v = (a.get(k) or '').strip()
        if v and not RE_FILTRO_WPP.match(v):
            abort(400, description=f'Filtro {k} inválido.')
        filtros[k] = v or None
    for k in ('desde', 'ate'):
        v = (a.get(k) or '').strip()
        if v and not RE_DIA.match(v):
            abort(400, description='Data inválida (use AAAA-MM-DD).')
        filtros[k] = v or None
    ve = _ve_pessoal()
    if ve:  # filtrar por telefone também revelaria o número: só quem já o vê
        filtros['telefone_final'] = re.sub(r'\D', '', a.get('telefone') or '')[-4:] or None
    r = whatsapp_gateway.eventos(**filtros)
    lista = [whatsapp_gateway.filtrar_evento(ev, ve) for ev in r.get('eventos') or []]
    return _json_leve({'eventos': lista, 'valores': r.get('valores') or {}, 'limite': r.get('limite'), 've_pessoal': ve})


@app.get('/api/whatsapp/falhas')
def api_whatsapp_falhas():
    """Mensagens que não chegaram, uma linha por mensagem (whatsapp_gateway.falhas)."""
    horas = min(max(request.args.get('horas', 24, type=int), 1), 168)
    ve = _ve_pessoal()
    lista, completo = whatsapp_gateway.falhas(horas)
    return _json_leve({'falhas': [whatsapp_gateway.filtrar_evento(ev, ve) for ev in lista], 'horas': horas,
                       'completo': completo, 've_pessoal': ve})


@app.get('/api/whatsapp/perguntas')
def api_whatsapp_perguntas():
    horas = min(max(request.args.get('horas', 24, type=int), 1), 720)
    ve = _ve_pessoal()
    r = whatsapp_gateway.perguntas(horas)
    return _json_leve({'perguntas': [whatsapp_gateway.filtrar_pergunta(p, ve) for p in r.get('perguntas') or []],
                       'horas': horas, 've_pessoal': ve, 'pode_responder': ve})


@app.post('/api/whatsapp/perguntas/<int:pid>/resposta')
def api_whatsapp_resposta(pid):
    resposta = str(_json().get('resposta') or '').upper()
    if resposta not in ('SIM', 'NAO') or pid <= 0:
        abort(400, description='Resposta inválida: SIM ou NAO.')
    r = whatsapp_gateway.responder(pid, resposta, g.usuario['login'])
    resultado = r.get('RESULTADO') or '?'
    g.auditoria_extra = f'resultado={resultado}'
    log.info('resposta %s da pergunta %s pelo painel por %s: %s', resposta, pid, g.usuario['login'], resultado)
    if resultado != 'REGISTRADA':
        return jsonify(erro=RESULTADOS_RESPOSTA.get(resultado, f'O banco devolveu {resultado}.'), resultado=resultado), 409
    return jsonify(ok=True, resultado=resultado, pergunta=r)


@app.get('/api/whatsapp/templates')
def api_whatsapp_templates():
    return jsonify(whatsapp_gateway.templates(request.args.get('forcar') == '1'))


# Conversas (chat com quem escreveu para o número): só operador e admin (GET_OPERADOR / POST_OPERADOR).
@app.get('/api/whatsapp/conversas')
def api_whatsapp_conversas():
    return _json_leve(whatsapp_gateway.conversas())


@app.get('/api/whatsapp/conversas/<int:cid>')
def api_whatsapp_conversa(cid):
    limite = min(max(request.args.get('limite', 300, type=int), 1), 500)  # eventos, contando os status (máximo do serviço)
    return _json_leve({**whatsapp_gateway.conversa(cid, limite), 'limite': limite})


@app.post('/api/whatsapp/conversas/<int:cid>/mensagens')
def api_whatsapp_enviar(cid):
    texto = str(_json().get('texto') or '').strip()
    if not texto or len(texto) > TEXTO_CHAT_MAX or cid <= 0:
        abort(400, description=f'Escreva a mensagem (até {TEXTO_CHAT_MAX} caracteres).')
    r = whatsapp_gateway.enviar(cid, texto, g.usuario['login'])
    log.info('WhatsApp: %s respondeu na conversa %s', g.usuario['login'], cid)
    return jsonify(r)


@app.get('/api/whatsapp/midia/<int:eid>')
def api_whatsapp_midia(eid):
    """Áudio, foto, vídeo ou PDF recebido: na própria tela. Outros tipos: download com nome neutro."""
    dados, tipo = whatsapp_gateway.midia(eid)
    nome = f'whatsapp-{eid}{whatsapp_gateway.MIDIA_NA_TELA.get(tipo, ".bin")}'
    return send_file(io.BytesIO(dados), mimetype=tipo or 'application/octet-stream', as_attachment=not tipo,
                     download_name=nome, max_age=0)


# --- aba Comandos (comandos.py) ---
@app.errorhandler(comandos.Erro)
def erro_comando(e):
    return jsonify(erro=str(e)), 422


def _terminal_bloqueado():
    """Motivo de o terminal não abrir para este pedido, ou None."""
    if not comandos.secao()['terminal']:
        return 'Terminal desligado no servicos.json ("comandos": {"terminal": false}).'
    if not contas.pode(g.usuario['perfil'], 'admin'):
        return 'Só administrador usa o terminal.'
    return comandos.origem_local(request.remote_addr, request.headers)


@app.get('/api/comandos')
def api_comandos():
    eu = g.usuario['perfil']
    return jsonify(comandos=[c for c in comandos.publico() if contas.pode(eu, c['perfil'])],
                   terminal={'bloqueado': _terminal_bloqueado(), 'max': comandos.TERMINAL_MAX,
                             'timeouts': comandos.TERMINAL_TIMEOUTS, 'raiz': str(config.raiz())})


@app.post('/api/comandos/terminal')
def api_terminal():
    d = _json()
    motivo = _terminal_bloqueado()
    if motivo:
        abort(403, description=motivo)
    texto, minutos = comandos.validar_terminal(d.get('comando'), d.get('timeout'))
    g.auditoria_extra = f'terminal={texto[:500]!r}'
    _conferir_senha_terminal(str(d.get('senha') or ''))
    log.info('terminal por %s (%s)', g.usuario['login'], _ip())
    return _enfileirar('terminal', comandos.titulo_terminal(texto), ['terminal'], comandos.terminal(texto, minutos),
                       meta={'perfil': 'admin'}, fila='terminal')


def _conferir_senha_terminal(senha):
    """A senha do próprio usuário a cada execução; 5 erradas seguidas bloqueiam o terminal dele por 15 min."""
    chave, login = f"terminal:{g.usuario['login']}", g.usuario['login']
    with _falhas_lock:
        falhas, ate = _falhas.get(chave, (0, None))
        if ate is not None and datetime.now() < ate:
            abort(429, description=f'Muitas senhas erradas. Tente de novo às {ate:%H:%M}.')
        falhas += 1
        _falhas[chave] = (0, datetime.now() + BLOQUEIO) if falhas >= MAX_FALHAS else (falhas, None)
    if contas.senha_confere(login, senha):
        with _falhas_lock:
            _falhas.pop(chave, None)
        return
    log.warning('terminal: senha errada de %s (%s)', login, _ip())
    time.sleep(1)
    abort(403, description='Senha incorreta.')


@app.post('/api/comandos/<cid>')
def api_comando(cid):
    c = comandos.obter(cid)
    if not c or not contas.pode(g.usuario['perfil'], c['perfil']):
        abort(404, description='Comando não encontrado.')
    limpos = comandos.validar(c, _json().get('parametros'))
    g.auditoria_extra = comandos.resumo_auditoria(c, limpos)
    if 'gerar' in c:  # resposta na hora: o valor não vai para disco nem para a auditoria
        return jsonify(resultado=c['gerar'](limpos))
    return _enfileirar('comando', comandos.titulo(c, limpos), [f'comando:{cid}'], c['tarefa'](limpos),
                       meta={'perfil': c['perfil']}, fila='comandos')


# --- aba Rede (rede.py): faixas de IP, IPs cadastrados e varredura feita pelo servidor ---
# Faixas: admin. IPs e varredura: operador. Ver: leitura.
@app.errorhandler(rede.Erro)
def erro_rede(e):
    return jsonify(erro=str(e)), 400


@app.get('/api/rede')
def api_rede():
    return jsonify(rede.situacao())


@app.get('/api/rede/aparelhos')
def api_rede_aparelhos():
    """Lista única da aba Rede. Quem está usando a máquina: só operador e admin, como em /api/sessoes."""
    pessoas = ()
    if contas.pode(g.usuario['perfil'], 'operador'):
        nomes = {s['id']: s.get('nome') or s['id'] for s in config.servicos()}
        pessoas = rede_aparelhos.pessoas_ativas(sessoes.instantaneo(), nomes)
    return jsonify(rede_aparelhos.situacao(pessoas))


@app.post('/api/rede/faixas')
def api_rede_faixa():
    d = _json()
    if d.get('acao') == 'salvar':
        rede.salvar_faixa(d, g.usuario['login'])
    elif d.get('acao') == 'remover':
        rede.remover_faixa(d.get('id'))
    else:
        abort(400, description='Ação inválida.')
    return jsonify(rede.situacao())


@app.post('/api/rede/ips')
def api_rede_ip():
    d = _json()
    if d.get('acao') == 'salvar':
        rede.salvar_ip(d, g.usuario['login'])
    elif d.get('acao') == 'remover':
        rede.remover_ip(d.get('ip'))
    else:
        abort(400, description='Ação inválida.')
    return jsonify(rede.situacao())


@app.post('/api/rede/varrer')
def api_rede_varrer():
    if not rede.varrer_em_segundo_plano(g.usuario['login']):
        return jsonify(erro='Já há uma varredura em andamento.'), 409
    return jsonify(ok=True), 202


# --- Impressoras (rede_impressoras.py): toner, situação, consumo e PCs afetados ---
@app.get('/api/rede/impressoras')
def api_rede_impressoras():
    return jsonify(rede_impressoras.situacao())


@app.post('/api/rede/impressoras/ler')
def api_rede_impressoras_ler():
    if not rede_impressoras.ler_em_segundo_plano():
        return jsonify(erro='Já há uma leitura em andamento.'), 409
    return jsonify(ok=True), 202


@app.get('/api/servico/impressoras')
def api_servico_impressoras():
    return jsonify(rede_impressoras.para_servico())


# --- Migração de IPs (rede_migracao.py): modo em campo no celular e card na aba Rede ---
# Ver: leitura. Checar, começar, verificar, conferir no local, checklists e "antes de ir a campo": operador.
# Criar, editar e remover itens (o plano): admin.
@app.errorhandler(rede_migracao.Conflito)
def erro_migracao_conflito(e):
    return jsonify(erro=str(e), conflito=True), 409


@app.errorhandler(rede_migracao.PrecisaConfirmar)
def erro_migracao_confirmar(e):
    return jsonify(erro=str(e), confirmar=e.dados), 409


def _mig_situacao():
    """Situação da migração com "quem imprime aqui" (vínculos do inventário)."""
    return rede_inventario.anotar_migracoes(rede_migracao.situacao())


@app.get('/api/rede/migracoes')
def api_rede_migracoes():
    return jsonify(_mig_situacao())


@app.post('/api/rede/migracoes')
def api_rede_migracoes_salvar():
    d = _json()
    if d.get('acao') == 'salvar':
        rede_migracao.salvar(d, g.usuario['login'])
    elif d.get('acao') == 'remover':
        rede_migracao.remover(d, g.usuario['login'])
    else:
        abort(400, description='Ação inválida.')
    return jsonify(_mig_situacao())


@app.post('/api/rede/migracoes/<int:mid>')
def api_rede_migracao_acao(mid):
    texto = rede_migracao.acao(mid, _json(), g.usuario['login'])
    if texto:
        g.auditoria_extra = f'resultado={texto[:200]}'
    return jsonify(mensagem=texto, **_mig_situacao())


@app.post('/api/rede/migracoes/preparo')
def api_rede_migracao_preparo():
    rede_migracao.marcar_preparo(_json(), g.usuario['login'])
    return jsonify(_mig_situacao())


@app.get('/api/rede/migracoes/<int:mid>/powershell')
def api_rede_migracao_powershell(mid):
    return jsonify(texto=rede_migracao.powershell(mid))


# --- Inventário de PCs por sala (rede_inventario.py): "Cadastrar PCs" no modo em campo e card na aba Rede ---
# Ver: leitura. Cadastrar/editar aparelho e as impressoras que ele usa: operador. Remover aparelho e salas: admin.
@app.errorhandler(rede_inventario.IpTomado)
def erro_inventario_ip_tomado(e):
    return jsonify(erro=str(e), conflito=True, ip_sugerido=e.sugestao), 409


@app.get('/api/rede/inventario')
def api_rede_inventario():
    return jsonify(rede_inventario.situacao())


@app.post('/api/rede/inventario/dispositivos')
def api_rede_inventario_dispositivo():
    d = _json()
    did, texto = rede_inventario.salvar_dispositivo(d, g.usuario['login'])
    g.auditoria_extra = f'id={did} resultado={texto[:200]}'
    return jsonify(mensagem=texto, id=did, **rede_inventario.situacao())


@app.post('/api/rede/inventario/dispositivos/remover')
def api_rede_inventario_remover():
    texto = rede_inventario.remover_dispositivo(_json(), g.usuario['login'])
    g.auditoria_extra = f'resultado={texto[:200]}'
    return jsonify(mensagem=texto, **rede_inventario.situacao())


@app.post('/api/rede/inventario/salas')
def api_rede_inventario_salas():
    d = _json()
    if d.get('acao') == 'salvar':
        rede_inventario.salvar_sala(d, g.usuario['login'])
    elif d.get('acao') == 'remover':
        rede_inventario.remover_sala(d, g.usuario['login'])
    else:
        abort(400, description='Ação inválida.')
    return jsonify(rede_inventario.situacao())


# --- painel ---
CONFIRMA_FORCAR = 'forçar'


@app.post('/api/painel/reiniciar')
def api_reiniciar_painel():
    if not acoes.rodando_como_servico() or not acoes.servico_painel():
        abort(400, description='O painel não está rodando como serviço (empresa-painel).')
    d = _json()
    ativas = fila.listar(limite=tarefas.MAX_HISTORICO, filtro=lambda t: t['status'] in tarefas.ATIVAS)
    if ativas:
        agora = datetime.now()
        rodando = [t for t in ativas if t['status'] == 'rodando']
        no_prazo = [t for t in rodando if not tarefas.vencida(t, agora)]
        travadas = [t for t in ativas if tarefas.vencida(t, agora)]
        # Forçar: uma tarefa passou do tempo máximo (timeout + folga) e nenhuma outra ainda roda no prazo.
        pode_forcar = bool(travadas) and not no_prazo
        if not d.get('forcar'):
            primeira = (no_prazo or rodando or ativas)[0]
            msg = f"Espere terminar: {primeira['titulo']}."
            if pode_forcar:
                msg = f"{travadas[0]['titulo']} passou do tempo máximo e parece travada. Um administrador pode forçar."
            return jsonify(erro=msg, pode_forcar=pode_forcar,
                           tarefas=[{'titulo': t['titulo'], 'status': t['status'], 'inicio': t['inicio'],
                                     'criada': t['criada'], 'travada': tarefas.vencida(t, agora)} for t in ativas]), 409
        if not contas.pode(g.usuario['perfil'], 'admin'):
            abort(403, description='Só um administrador pode forçar o reinício do painel.')
        if not pode_forcar:
            limite = tarefas.prazo(no_prazo[0]) if no_prazo else None
            quando = f" (tempo máximo até {limite.strftime('%d/%m %H:%M')})" if limite else ''
            alvo = no_prazo[0]['titulo'] if no_prazo else ativas[0]['titulo']
            abort(409, description=f'Ainda não dá para forçar: {alvo} está no prazo{quando}.')
        if (d.get('confirmacao') or '').strip() != CONFIRMA_FORCAR:
            abort(400, description=f'Digite "{CONFIRMA_FORCAR}" para confirmar.')
        log.warning('reiniciar painel FORÇADO por %s (%s) com tarefa(s) ativa(s): %s', g.usuario['login'], _ip(),
                    '; '.join(f"{t['id']} {t['titulo']} [{t['status']}]" for t in ativas))
    else:
        log.info('reiniciar painel por %s', _ip())
    acoes.reiniciar_painel()
    return jsonify(ok=True), 202


# --- linha de comando ---
def definir_senha():
    senha = getpass.getpass('Nova senha do painel: ')
    if len(senha) < 10:
        sys.exit('Use pelo menos 10 caracteres.')
    if getpass.getpass('Repita: ') != senha:
        sys.exit('As senhas não conferem.')
    linhas = ENV_PATH.read_text(encoding='utf-8-sig').splitlines() if ENV_PATH.exists() else []
    tem_chave = any(re.match(r'^\s*SECRET_KEY\s*=\s*\S', l) for l in linhas)
    linhas = [l for l in linhas if not re.match(r'^\s*PAINEL_SENHA_HASH\s*=', l)]
    # Aspas simples: o hash tem "$" e o python-dotenv não deve interpolar.
    linhas.append(f"PAINEL_SENHA_HASH='{generate_password_hash(senha)}'")
    if not tem_chave:
        linhas.append(f'SECRET_KEY={secrets.token_hex(32)}')
    # Reescreve o mesmo arquivo (mantém as permissões restritas que ele já tem).
    with open(ENV_PATH, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(linhas) + '\n')
    print(f'Senha gravada em {ENV_PATH}. Reinicie o painel.')
    if contas.existe_algum():
        print('Atenção: já há usuários cadastrados no painel; esta senha só vale enquanto não houver nenhum. '
              'Para trocar a senha de um usuário: python app.py criar-usuario')


def criar_usuario():
    """Cria um usuário ou redefine a senha de um existente (ex.: esqueceu a senha do único admin)."""
    login = input('Login (minúsculas): ').strip().lower()
    existente = contas.obter(login)
    senha = getpass.getpass('Senha: ')
    if getpass.getpass('Repita: ') != senha:
        sys.exit('As senhas não conferem.')
    try:
        if existente:
            contas.alterar(login, senha=senha, ativo=True)
            print(f'Senha de {login} redefinida (e usuário ativado).')
        else:
            nome = input('Nome: ').strip()
            perfil = input(f"Perfil ({'/'.join(contas.PERFIS)}) [admin]: ").strip() or 'admin'
            contas.criar(login, nome, perfil, senha)
            print(f'Usuário {login} criado.')
    except contas.Erro as e:
        sys.exit(str(e))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'definir-senha':
        definir_senha()
        return
    if len(sys.argv) > 1 and sys.argv[1] == 'criar-usuario':
        criar_usuario()
        return
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    log.info('Configuração lida de: %s', ', '.join(ARQUIVOS_ENV) or 'nenhum arquivo (só variáveis do processo)')
    if contas.garantir_inicial(os.environ.get('PAINEL_SENHA_HASH')):
        log.info('Usuário "%s" criado com a senha antiga do .env (PAINEL_SENHA_HASH).', contas.LOGIN_INICIAL)
    if not app.config['SECRET_KEY'] or not contas.existe_algum():
        sys.exit(f'Falta SECRET_KEY em {ENV_PATH} ou nenhum usuário cadastrado. Rode: python app.py definir-senha '
                 '(ou criar-usuario)')
    comandos.limpar_temporarios()
    mon.iniciar()
    sessoes.iniciar()
    fila.iniciar()
    agenda.iniciar()
    rede.iniciar()
    rede_impressoras.iniciar()
    from waitress import serve
    porta = int(os.environ.get('PORT', PORTA_PADRAO))
    log.info('Painel em http://0.0.0.0:%d', porta)
    serve(app, host='0.0.0.0', port=porta, threads=8, ident=None)


if __name__ == '__main__':
    main()
