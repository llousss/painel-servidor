"""E-mail (SMTP) dos alertas e do relatório semanal.

Configuração no .env do painel (digitada no servidor, nunca no git):
  SMTP_HOST, SMTP_PORTA (587), SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE (padrão: SMTP_USUARIO),
  SMTP_SEGURANCA (starttls | ssl | nenhuma; padrão starttls, ou ssl na porta 465),
  ALERTA_PARA (e-mails da TI, separados por vírgula ou ponto e vírgula).

Só vai para ALERTA_PARA: o painel nunca manda nada para cliente.
"""
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

RE_EMAIL = re.compile(r'^[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+$')
TIMEOUT = 20
ASSUNTO_PREFIXO = '[Painel do servidor]'


class ErroEnvio(Exception):
    pass


def destinatarios():
    return [e for e in (x.strip() for x in re.split(r'[,;]', os.environ.get('ALERTA_PARA', ''))) if e]


def configuracao():
    """O que a tela mostra (nunca a senha)."""
    host = os.environ.get('SMTP_HOST', '').strip()
    usuario = os.environ.get('SMTP_USUARIO', '').strip()
    try:
        porta = int(os.environ.get('SMTP_PORTA') or 587)
    except ValueError:
        porta = 587
    seguranca = (os.environ.get('SMTP_SEGURANCA') or ('ssl' if porta == 465 else 'starttls')).strip().lower()
    para = destinatarios()
    invalidos = [e for e in para if not RE_EMAIL.match(e)]
    remetente = (os.environ.get('SMTP_REMETENTE') or usuario).strip()
    faltando = [nome for nome, valor in (('SMTP_HOST', host), ('ALERTA_PARA', para), ('SMTP_REMETENTE', remetente)) if not valor]
    if usuario and not os.environ.get('SMTP_SENHA'):
        faltando.append('SMTP_SENHA')
    if seguranca not in ('starttls', 'ssl', 'nenhuma'):
        faltando.append('SMTP_SEGURANCA (starttls, ssl ou nenhuma)')
    return {'configurado': not faltando and not invalidos, 'faltando': faltando, 'invalidos': invalidos,
            'host': host, 'porta': porta, 'seguranca': seguranca, 'usuario': usuario,
            'remetente': remetente, 'para': para}


def _limpar(texto):
    return ' '.join(str(texto).split())[:200]


def enviar(assunto, texto, html=None):
    """Manda para ALERTA_PARA. Levanta ErroEnvio com uma mensagem legível (sem a senha)."""
    c = configuracao()
    if not c['configurado']:
        motivo = ', '.join(c['faltando'] + [f'e-mail inválido: {e}' for e in c['invalidos']])
        raise ErroEnvio(f'E-mail não configurado no .env do painel ({motivo}).')
    msg = EmailMessage()
    msg['Subject'] = f'{ASSUNTO_PREFIXO} {_limpar(assunto)}'
    msg['From'] = c['remetente']
    msg['To'] = ', '.join(c['para'])
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='painel.transportadora.exemplo')
    msg.set_content(texto)
    if html:
        msg.add_alternative(html, subtype='html')
    contexto = ssl.create_default_context()
    try:
        if c['seguranca'] == 'ssl':
            smtp = smtplib.SMTP_SSL(c['host'], c['porta'], timeout=TIMEOUT, context=contexto)
        else:
            smtp = smtplib.SMTP(c['host'], c['porta'], timeout=TIMEOUT)
        with smtp:
            if c['seguranca'] == 'starttls':
                smtp.starttls(context=contexto)
            if c['usuario']:
                smtp.login(c['usuario'], os.environ.get('SMTP_SENHA', ''))
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise ErroEnvio('O servidor de e-mail recusou usuário/senha (SMTP_USUARIO/SMTP_SENHA). '
                        'No Gmail, use uma senha de app.') from None
    except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
        raise ErroEnvio(f'Falha ao enviar e-mail por {c["host"]}:{c["porta"]}: {type(e).__name__}: {e}') from None
