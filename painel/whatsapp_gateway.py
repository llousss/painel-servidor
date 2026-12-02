"""Aba WhatsApp: cliente da API interna do WPP-GATEWAY (repositório wpp-gateway, porta 8016, só 127.0.0.1).

O painel não fala com a Meta nem com o banco do ERP: tudo passa pelo serviço, que guarda os eventos do webhook
(SQLite, 30 dias), lê as perguntas das 3 h (SP_AVISO_V2_PERGUNTAS_ABERTAS), registra a resposta manual
(SP_AVISO_V2_PERGUNTA_RESPOSTA com ORIGEM 'PAINEL'), guarda áudios/fotos recebidos e manda o texto do chat (Conversas).
O serviço exige o token WPP_PAINEL_TOKEN (mesmo valor no .env dos dois lados) e recusa pedido que veio pelo túnel da
Cloudflare. O telefone completo nunca chega ao painel: as conversas têm um id do serviço.

Endereço: http://127.0.0.1:<porta do servicos.json> ou WPP_GATEWAY_URL (só http://127.0.0.1|localhost:<porta>,
ex.: a porta_teste 18016 ao testar o painel na máquina de desenvolvimento).
"""
import http.client
import json
import os
import re
from urllib.parse import urlencode

import config

SERVICO_ID = 'wpp-gateway'
TIMEOUT = 8
TOKEN_MIN = 32
_RE_URL = re.compile(r'^http://(127\.0\.0\.1|localhost):(\d{2,5})/?$')


class ErroGateway(Exception):
    def __init__(self, msg, status=503):
        super().__init__(msg)
        self.status = status


def _destino():
    url = os.environ.get('WPP_GATEWAY_URL', '').strip()
    if url:
        m = _RE_URL.match(url)
        if not m:
            raise ErroGateway('WPP_GATEWAY_URL inválido: use http://127.0.0.1:<porta>.')
        return '127.0.0.1', int(m.group(2))
    s = config.servico(SERVICO_ID)
    if not s or not s.get('porta'):
        raise ErroGateway(f'{SERVICO_ID} não está no servicos.json.')
    return '127.0.0.1', int(s['porta'])


def configurado():
    return len(os.environ.get('WPP_PAINEL_TOKEN', '').strip()) >= TOKEN_MIN


def _http(metodo, caminho, corpo=None, timeout=TIMEOUT, limite=4 * 2**20):
    """Pedido cru à API interna: (status, Content-Type, bytes). Erros de rede e de status viram ErroGateway."""
    token = os.environ.get('WPP_PAINEL_TOKEN', '').strip()
    if len(token) < TOKEN_MIN:
        raise ErroGateway('Falta WPP_PAINEL_TOKEN (32+ caracteres) no .env do painel, o mesmo valor do .env do serviço.')
    host, porta = _destino()
    headers = {'X-Painel-Token': token}
    dados = None
    if corpo is not None:
        dados = json.dumps(corpo).encode()
        headers['Content-Type'] = 'application/json'
    conn = http.client.HTTPConnection(host, porta, timeout=timeout)
    try:
        conn.request(metodo, caminho, body=dados, headers=headers)
        resp = conn.getresponse()
        bruto = resp.read(limite + 1)
        status, tipo = resp.status, resp.getheader('Content-Type') or ''
    except (OSError, http.client.HTTPException) as erro:
        raise ErroGateway(f'Serviço WPP-GATEWAY não respondeu na porta {porta} ({type(erro).__name__}).') from None
    finally:
        conn.close()
    if status >= 400:
        try:
            resposta = json.loads(bruto or b'{}')
        except ValueError:
            resposta = {}
        msg = resposta.get('erro') if isinstance(resposta, dict) else None
        if status == 401:
            msg = 'O serviço recusou o token: confira se WPP_PAINEL_TOKEN é igual nos dois .env.'
        elif status == 404 and not msg:
            msg = 'Rota não encontrada no serviço (versão antiga do WPP-GATEWAY?).'
        # recusa com motivo (pedido inválido, fora da janela de 24 h, Meta recusou) passa adiante com o mesmo status
        repassa = status in (400, 404, 409, 502) and msg
        raise ErroGateway(msg or f'Serviço respondeu HTTP {status}.', status if repassa else (502 if status == 401 else 503))
    if len(bruto) > limite:
        raise ErroGateway('Resposta do serviço grande demais.', 502)
    return status, tipo, bruto


def _pedir(metodo, caminho, params=None, corpo=None, timeout=TIMEOUT):
    if params:
        caminho += '?' + urlencode({k: v for k, v in params.items() if v not in (None, '')})
    _, _, bruto = _http(metodo, caminho, corpo, timeout)
    try:
        return json.loads(bruto or b'{}')
    except ValueError:
        return {}


def saude():
    return _pedir('GET', '/interno/saude', timeout=4)


def eventos(**filtros):
    return _pedir('GET', '/interno/eventos', params=filtros)


def perguntas(horas=24):
    return _pedir('GET', '/interno/perguntas', params={'horas': horas}, timeout=25)


def responder(id_pergunta, resposta, usuario):
    return _pedir('POST', f'/interno/perguntas/{int(id_pergunta)}/resposta',
                  corpo={'resposta': resposta, 'usuario': usuario}, timeout=25)


def templates(forcar=False):
    return _pedir('GET', '/interno/templates', params={'forcar': '1' if forcar else None}, timeout=40)


def conversas(limite=100):
    return _pedir('GET', '/interno/conversas', params={'limite': limite})


def conversa(id_conversa):
    return _pedir('GET', f'/interno/conversas/{int(id_conversa)}')


def enviar(id_conversa, texto, usuario):
    return _pedir('POST', f'/interno/conversas/{int(id_conversa)}/mensagens', corpo={'texto': texto, 'usuario': usuario},
                  timeout=25)


# Arquivo recebido (áudio, foto...): o gateway baixa da Meta na hora se ainda não tinha. Tipos que o navegador mostra na
# própria tela; o resto vai como download (application/octet-stream), nunca HTML/SVG/JS servidos pelo painel.
MIDIA_MAX = 20 * 2**20
MIDIA_NA_TELA = {'audio/ogg': '.ogg', 'audio/mpeg': '.mp3', 'audio/mp4': '.m4a', 'audio/aac': '.aac',
                 'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'video/mp4': '.mp4',
                 'application/pdf': '.pdf'}


def midia(id_evento):
    """(bytes, tipo): tipo é o Content-Type do serviço se estiver em MIDIA_NA_TELA, senão None (baixar como arquivo)."""
    _, tipo, bruto = _http('GET', f'/interno/midia/{int(id_evento)}', timeout=90, limite=MIDIA_MAX)
    tipo = tipo.split(';')[0].strip().lower()
    return bruto, (tipo if tipo in MIDIA_NA_TELA else None)


# ---------------------------------------------------------------- o que cada perfil vê

# Evento para o perfil leitura: lista BRANCA (campo novo do serviço, como o nome do perfil do WhatsApp, só aparece
# para leitura se for incluído aqui de propósito). Fora dela: telefone_final, texto, contexto, nome_perfil...
CAMPOS_EVENTO_LEITURA = ('id', 'quando', 'quando_meta', 'categoria', 'tipo', 'origem', 'wamid', 'payload', 'handler',
                         'resultado', 'erro', 'estado', 'tentativas')
CAMPOS_PESSOAIS_PERGUNTA = ('NOME_MOTORISTA', 'TEXTO_RESPOSTA', 'TELEFONE_FINAL')


def filtrar_evento(ev, ve_pessoal):
    return ev if ve_pessoal else {k: v for k, v in ev.items() if k in CAMPOS_EVENTO_LEITURA}


def filtrar_pergunta(p, ve_pessoal):
    return p if ve_pessoal else {k: v for k, v in p.items() if k not in CAMPOS_PESSOAIS_PERGUNTA}
