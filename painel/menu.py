"""Menu lateral do painel: os itens (abas) e a ordem que cada usuário escolheu.

A ordem fica em `preferencias` (contas.py, painel.db) e só guarda os ids. Item novo, que ainda não estava na ordem
salva, entra logo depois do vizinho que tem na ordem padrão; id que não existe mais é ignorado.
"""
import json
import logging

import contas

PREFERENCIA = 'menu_ordem'
# id = aba (`#aba-<id>` no index.html); classe = perfil que vê (painel-operacao.css); contador = `#n-<id>`.
ITENS = (
    {'id': 'sistemas', 'nome': 'Visão geral'},
    {'id': 'tarefas', 'nome': 'Tarefas', 'contador': True},
    {'id': 'builds', 'nome': 'Builds ERP web'},
    {'id': 'sql', 'nome': 'SQL', 'classe': 'so-admin', 'contador': True},
    {'id': 'operacao', 'nome': 'Operação', 'contador': True},
    {'id': 'rede', 'nome': 'Rede', 'contador': True},
    {'id': 'whatsapp', 'nome': 'WhatsApp', 'contador': True},
    {'id': 'comandos', 'nome': 'Comandos', 'classe': 'so-operador', 'contador': True},
    {'id': 'usuarios', 'nome': 'Usuários ativos', 'classe': 'so-operador', 'contador': True},
)
PADRAO = [i['id'] for i in ITENS]
log = logging.getLogger(__name__)


def completar(salva):
    """Ordem completa e sem repetição a partir da salva (que pode ser de uma versão anterior do painel)."""
    ordem = list(dict.fromkeys(i for i in salva if i in PADRAO))
    for n, item in enumerate(PADRAO):
        if item not in ordem:
            ordem.insert(ordem.index(PADRAO[n - 1]) + 1 if n else 0, item)
    return ordem


def ordem_de(login):
    try:
        salva = json.loads(contas.preferencia(login, PREFERENCIA) or '[]')
        return completar(salva if isinstance(salva, list) else [])
    except Exception:  # noqa: BLE001 (preferência ilegível não pode impedir o painel de abrir)
        log.exception('Ordem do menu ilegível para %s: usando a padrão', login)
        return list(PADRAO)


def itens_de(login):
    por_id = {i['id']: i for i in ITENS}
    return [por_id[i] for i in ordem_de(login)]


def salvar(login, ordem):
    """`ordem` = lista de ids; None volta para a ordem padrão. Devolve a ordem que ficou valendo."""
    if ordem is None:
        contas.guardar_preferencia(login, PREFERENCIA, None)
        return list(PADRAO)
    if (not isinstance(ordem, list) or not all(isinstance(i, str) for i in ordem)
            or len(set(ordem)) != len(ordem) or set(ordem) - set(PADRAO)):
        raise contas.Erro('Ordem do menu inválida. Recarregue a página e tente de novo.')
    ordem = completar(ordem)
    contas.guardar_preferencia(login, PREFERENCIA, json.dumps(ordem))
    return ordem
