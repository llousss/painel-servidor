"""Apoio dos testes: login com usuário do painel (contas.py) numa sessão do cliente de teste do Flask."""
import contas

SENHA = 'senha-de-teste-123'


def garantir_usuario(login, perfil='admin', senha=SENHA):
    """Cria o usuário (ou acerta senha/perfil/ativo) no painel.db da raiz atual dos testes."""
    u = contas.obter(login)
    if u is None:
        return contas.criar(login, 'Usuário de teste', perfil, senha)
    return contas.alterar(login, perfil=perfil, ativo=True, senha=senha)


def logar(sess, perfil='admin', login=None):
    """Põe na sessão um usuário de teste com o perfil pedido (padrão: admin)."""
    u = garantir_usuario(login or f'teste-{perfil}', perfil)
    sess['login'] = u['login']
    sess['versao'] = u['versao']
    sess['nonce'] = contas.abrir_sessao(u['login'])
    return u
