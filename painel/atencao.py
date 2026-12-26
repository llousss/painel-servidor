"""Lista única do "Precisa de atenção": a tela e os alertas por e-mail partem das mesmas condições.

A base é `alertas.condicoes(..., tela=True)` (sistema fora, instável, erros no log, externos, boot, disco,
memória, token, backup): o que a tela mostra é o que o e-mail avalia, com os mesmos limites do servicos.json.
Por cima, só a tela ganha o que não vira e-mail (modo teste, homologação esperando, arquivos alterados,
busca no GitHub que falhou, tarefa de deploy interrompida). Ordem: erros antes de alertas, sistema crítico
primeiro e, dentro disso, quem está fora do ar antes de avisos de rotina (token, backup).
"""
import monitor

# Quanto menor, mais para cima (dentro do mesmo nível e da mesma criticidade).
PRIORIDADE = {'fora': 0, 'boot': 1, 'interrompida': 2, 'externo': 3, 'disco': 4, 'ram': 5, 'instavel': 6,
              'erros': 7, 'homologacao': 8, 'desconhecido': 9, 'teste': 10, 'alterado': 11, 'backup': 12,
              'busca': 13, 'token': 14, 'impressora': 15, 'toner': 16}
# Só no e-mail/histórico: backup sem destino configurado fora do servidor não disputa espaço com o que precisa de ação agora.
SO_NO_EMAIL = {'backup-so-local'}
# Deploys que dá para refazer (app.py: REFAZIVEIS) e o nome de cada um no aviso.
INTERROMPIVEIS = {'atualizar': 'A atualização', 'publicar': 'A publicação', 'voltar': 'A volta de versão',
                  'homologar': 'O teste da versão nova'}


def _item(chave, tipo, nivel, titulo, texto='', sid=None, critico=False, **extra):
    return {'chave': chave, 'tipo': tipo, 'nivel': nivel, 'titulo': titulo, 'texto': texto or '', 'id': sid,
            'critico': bool(critico), **extra}


def _no_ar(st):
    return st.get('estado') == 'running' and monitor.problema(st) is None


def de_condicoes(conds, snap, servicos):
    """Condições do alertas.py como itens da tela (com o sistema, se houver, e o arquivo do log de erros)."""
    por_id = {s['id']: s for s in servicos}
    status = snap.get('servicos') or {}
    itens = []
    for chave, c in (conds or {}).items():
        if chave in SO_NO_EMAIL:
            continue
        tipo, nivel, titulo, texto = c['tipo'], c['nivel'], c['titulo'], c.get('texto') or ''
        partes = chave.split(':')
        sid = partes[1] if tipo in ('fora', 'instavel', 'erros', 'externo') and len(partes) > 1 else None
        s = por_id.get(sid) if tipo != 'externo' else None
        extra = {}
        if tipo == 'erros' and sid:
            extra['arquivo'] = ((status.get(sid) or {}).get('erros_novos') or {}).get('arquivo')
        if tipo == 'fora' and sid:
            extra['parado'] = (status.get(sid) or {}).get('estado') == 'stopped'
        critico = bool(s and s.get('critico'))
        if tipo == 'boot' and chave.startswith('boot:'):
            ids = (snap.get('boot_resumo') or {}).get('nao_voltaram') or []
            critico = any((por_id.get(i) or {}).get('critico') for i in ids)
            if ids and all(_no_ar(status.get(i) or {}) for i in ids):
                nivel, texto = 'alerta', (texto + ' Já estão no ar de novo.').strip()
        itens.append(_item(chave, tipo, nivel, titulo, texto, sid, critico, **extra))
    return itens


def so_da_tela(snap, servicos, repos, homolog, tarefas):
    """O que não vira e-mail. `repos`: {repo: {versao, servicos}}; `homolog`: homologacao.publico();
    `tarefas`: as mais recentes primeiro (fila.listar())."""
    itens = []
    status = snap.get('servicos') or {}
    por_id = {s['id']: s for s in servicos}
    for s in servicos:
        st = status.get(s['id']) or {}
        if st.get('estado') == 'desconhecido':
            itens.append(_item(f"desconhecido:{s['id']}", 'desconhecido', 'alerta', f"Não consegui ler o estado de {s['nome']}",
                               st.get('erro') or '', s['id'], s.get('critico')))
        if st.get('estado') == 'running' and st.get('modo') == 'teste' and not s.get('painel'):
            itens.append(_item(f"teste:{s['id']}", 'teste', 'alerta', f"{s['nome']} está em modo TESTE",
                               f"Rodando na porta de teste {st.get('porta')}"
                               + (' (bots em DRY_RUN não enviam nada).' if s.get('critico') else '.'),
                               s['id'], s.get('critico')))
    falhas = []
    for repo, r in repos.items():
        v = r.get('versao') or {}
        primeiro = (r.get('servicos') or [None])[0]
        if v.get('alterado'):
            itens.append(_item(f'alterado:{repo}', 'alterado', 'alerta', f'Arquivos alterados direto no servidor ({repo})',
                               'O "Atualizar" fica bloqueado até isso ser resolvido (git status no servidor).', primeiro,
                               any((por_id.get(i) or {}).get('critico') for i in r.get('servicos') or [])))
        if v.get('erro_busca'):
            falhas.append((repo, v['erro_busca']))
        h = homolog.get(repo)
        if h:
            sid = next((t['id'] for t in h.get('servicos') or []), primeiro)
            if h.get('situacao') == 'falhou':
                itens.append(_item(f'homologacao:{repo}', 'homologacao', 'alerta',
                                   f"O teste da versão {h.get('curto')} de {repo} falhou",
                                   h.get('erro') or 'Veja a saída da tarefa.', sid))
            elif h.get('situacao') == 'pronto':
                itens.append(_item(f'homologacao:{repo}', 'homologacao', 'alerta',
                                   f"Versão {h.get('curto')} de {repo} em teste, esperando publicar ou descartar",
                                   f"Desde {(h.get('criado') or '')[:16].replace('T', ' ')}"
                                   + (f" ({h['por']})" if h.get('por') else '') + '.', sid))
        ultima = next((t for t in tarefas if f'repo:{repo}' in t.get('alvos', [])), None)
        if ultima and ultima.get('status') == 'interrompida' and ultima.get('tipo') in INTERROMPIVEIS:
            so_teste = ultima['tipo'] == 'homologar'
            itens.append(_item(f"interrompida:{ultima['id']}", 'interrompida', 'alerta' if so_teste else 'erro',
                               f"{INTERROMPIVEIS[ultima['tipo']]} de {repo} foi interrompida",
                               'O painel reiniciou no meio. Confira o sistema e use "Refazer" ou "Voltar".', primeiro,
                               not so_teste and any((por_id.get(i) or {}).get('critico') for i in r.get('servicos') or []),
                               tarefa=ultima['id']))
    if falhas:
        n = len(falhas)
        itens.append(_item('busca', 'busca', 'alerta',
                           f"Não consegui buscar {n} {'repositório' if n == 1 else 'repositórios'} no GitHub",
                           f"{', '.join(r for r, _ in falhas)}: {falhas[0][1]}"))
    return itens


def ordenar(itens):
    return sorted(itens, key=lambda i: (i['nivel'] != 'erro', not i['critico'], PRIORIDADE.get(i['tipo'], 99), i['titulo']))


def montar(conds, snap, servicos, repos, homolog, tarefas):
    return ordenar(de_condicoes(conds, snap, servicos) + so_da_tela(snap, servicos, repos, homolog, tarefas))
