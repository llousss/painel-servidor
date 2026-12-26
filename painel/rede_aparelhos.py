"""Lista única de aparelhos da aba Rede: junta, por aparelho, o que estava em tabelas separadas.

- inventário (rede_dispositivos: PC, sala, responsável, impressoras, IP reservado);
- endereços cadastrados (rede_ips: IP, se é fixo no aparelho ou reserva no DHCP);
- o que a varredura viu (última varredura e os últimos 30 dias);
- para operador e admin, quem está com algum sistema aberto naquela máquina (sessoes.py).

Só leitura e sem banco próprio: recebe as situações já montadas por rede.py e rede_inventario.py. A identidade é o
MAC; sem MAC dos dois lados, vale o nome (mesmo tipo). Resposta sem MAC nem nome (atrás da ponte de rede) é de quem tem aquele
IP cadastrado ou, sem cadastro, de quem o tem reservado no inventário; a tela avisa ("pelo_ip").
O mesmo nome com MACs diferentes NÃO é juntado: pode ser outra placa do mesmo PC ou outro aparelho, e a tela avisa
("mesmo_nome") para alguém conferir.
Quem mantém nome e MAC iguais nas tabelas ao salvar é o rede_inventario.py (_espelhar_cadastros / apos_salvar_ip).
"""
from datetime import datetime, timedelta

import rede
import rede_inventario

TIPOS_CATEGORIA = {'pc': 'pc', 'notebook': 'notebook', 'impressora': 'impressora'}
DIAS_RECENTE = 7  # sem cadastro e visto há mais tempo: só aparece na busca


def _tipo_da_categoria(categoria):
    return TIPOS_CATEGORIA.get(rede_inventario._chave(categoria), 'outro')


def _novo(chave, tipo, nome, mac):
    return {'chave': chave, 'tipo': tipo, 'nome': nome or '', 'mac': mac or '', 'categoria': '', 'dispositivo': None,
            'cadastros': [], 'sala': None, 'local': '', 'responsavel': '', 'impressoras': [], 'ip_planejado': None,
            'ip': None, 'na_rede': [], 'historico': [], 'visto_em': None, 'agora': False, 'fabricante': '',
            'mesmo_nome': None, 'usando': [], 'pelo_ip': False, '_ip_anotado': None}


def _mesmo_tipo(a, tipo):
    """PC e notebook se confundem fácil no cadastro: contam como o mesmo tipo para casar pelo nome."""
    micro = ('pc', 'notebook')
    return a == tipo or (a in micro and tipo in micro)


def _juntar_cadastros(sit_rede, sit_inv):
    """Aparelhos cadastrados: um por dispositivo do inventário, com os endereços da aba Rede que são dele."""
    lista = []
    for d in sit_inv['dispositivos']:
        a = _novo(f"d{d['id']}", d['tipo'], d['nome'], d['mac'])
        a.update(dispositivo=d['id'], sala=d['sala'], responsavel=d['responsavel'], impressoras=d['impressoras'],
                 ip_planejado=d['ip_planejado'], _ip_anotado=d['ip_atual'])
        lista.append(a)
    por_mac = {a['mac']: a for a in lista if a['mac']}
    for i in sit_rede['ips']:
        tipo, nome, mac = _tipo_da_categoria(i['categoria']), rede_inventario._chave(i['nome']), i['mac'] or ''
        a = por_mac.get(mac) if mac else None
        if a is None:
            iguais = [x for x in lista if rede_inventario._chave(x['nome']) == nome and _mesmo_tipo(x['tipo'], tipo)]
            a = next((x for x in iguais if not (mac and x['mac'])), None)
            if a is None:
                a = _novo(f"i{i['ip']}", tipo, i['nome'], mac)
                a['mesmo_nome'] = iguais[0]['chave'] if iguais else None
                lista.append(a)
        if mac and not a['mac']:
            a['mac'] = mac
        if a['mac']:
            por_mac.setdefault(a['mac'], a)
        a['cadastros'].append(i['ip'])
        a['categoria'] = a['categoria'] or i['categoria'] or ''
        a['local'] = a['local'] or i['local'] or ''
        if i['situacao'] == 'planejado':
            a['ip_planejado'] = a['ip_planejado'] if a['ip_planejado'] is not None else i['ip']
        elif a['_ip_anotado'] is None:
            a['_ip_anotado'] = i['ip']
    return lista, por_mac


def _registros_vistos(sit_rede, sit_inv):
    """[(ip, mac, nome, quando, agora, pc, extra)] sem repetição: a última varredura vem primeiro e vale mais."""
    ultima = sit_rede['varredura'] or {}
    # Roteador que responde por vários IPs (a ponte de rede): o MAC dele no histórico não identifica nenhum aparelho.
    proxies = {p['mac'] for p in ultima.get('proxies', []) if p.get('mac')}
    pcs = {(v['ip'], v['mac'] or ''): v['pc'] for v in sit_inv['vistos']}
    vistos, feitos = [], set()
    for e in ultima.get('aparelhos', []):
        mac = e.get('mac') or ''
        feitos.add((e['ip'], mac))
        vistos.append((e['ip'], mac, e.get('nome') or '', ultima.get('quando'), True, pcs.get((e['ip'], mac), False), e))
    for ip, linhas in sit_rede['vistos'].items():
        for v in linhas:
            if v['mac'] in proxies or (int(ip), v['mac']) in feitos:
                continue
            vistos.append((int(ip), v['mac'], v.get('nome') or '', v['ultimo'], False, pcs.get((int(ip), v['mac']), False), {}))
    # Última resposta do IP mais nova que qualquer MAC lido nele: alguém respondeu sem se identificar. Na faixa do DHCP
    # não vale: lá o IP muda de dono.
    agora, com_mac = {v[0] for v in vistos if v[4]}, {}
    for ip, mac, _nome, quando, *_ in vistos:
        if mac:
            com_mac[ip] = max(com_mac.get(ip, ''), quando or '')
    for ip, quando in sit_rede['respostas'].items():
        f = rede.faixa_de(int(ip), sit_rede['faixas'])
        if int(ip) not in agora and quando > com_mac.get(int(ip), '') and not (f and f['tipo'] == 'dhcp'):
            vistos.append((int(ip), '', '', quando, False, False, {}))
    vistos.sort(key=lambda v: not (v[1] or v[2]))  # na mesma hora, quem se identificou vale mais
    vistos.sort(key=lambda v: v[3] or '', reverse=True)
    vistos.sort(key=lambda v: not v[4])
    return vistos


def _dono_do_visto(por_mac, por_ip, por_reserva, nomes, ip, mac, nome, quando, impressora):
    if mac and mac in por_mac:
        return por_mac[mac]
    chave = rede_inventario._chave(nome)
    if chave and len(nomes.get(chave, ())) == 1:  # nome repetido não identifica ninguém
        return nomes[chave][0]
    # Sem MAC legível (atrás da ponte de rede): o endereço cadastrado diz de quem é. Com MAC e nome diferentes, é outro aparelho.
    dono = por_ip.get(ip)
    if dono and (not mac or not dono['mac']) and not (chave and dono['tipo'] in ('pc', 'notebook')):
        return dono
    # Só o IP reservado liga a resposta ao aparelho: não vale se ele já se identificou em outro IP nessa hora ou depois.
    reserva = por_reserva.get(ip)
    if reserva and not mac and not chave and not (impressora and reserva['tipo'] != 'impressora') and (reserva['visto_em'] or '') < (quando or ''):
        return reserva
    return None


def juntar(sit_rede, sit_inv, pessoas=()):
    lista, por_mac = _juntar_cadastros(sit_rede, sit_inv)
    situacao_ip = {i['ip']: i['situacao'] for i in sit_rede['ips']}
    por_ip = {ip: a for a in lista for ip in a['cadastros'] if situacao_ip[ip] == 'ativo'}
    for a in lista:
        if a['_ip_anotado'] is not None:
            por_ip.setdefault(a['_ip_anotado'], a)
    # IP com linha em Endereços fica de fora: "a configurar" quem confirma é a migração.
    por_reserva = {a['ip_planejado']: a for a in lista
                   if a['ip_planejado'] is not None and a['ip_planejado'] not in situacao_ip and a['ip_planejado'] not in por_ip}
    nomes = {}
    for a in lista:
        nomes.setdefault(rede_inventario._chave(a['nome']), []).append(a)

    for ip, mac, nome, quando, agora, pc, e in _registros_vistos(sit_rede, sit_inv):
        a = _dono_do_visto(por_mac, por_ip, por_reserva, nomes, ip, mac, nome, quando, bool(e.get('impressora')))
        if a is None and not agora and not mac and not nome:
            continue  # resposta antiga, sem identificação e sem dono: não é um aparelho
        if a is None:
            hp = e.get('hp') or {}
            impressora = bool(e.get('impressora') or hp)
            a = _novo(f'v{mac or ip}', 'impressora' if impressora else 'pc' if pc else 'outro', nome or hp.get('modelo'), mac)
            a['categoria'] = e.get('tipo') or ''
            lista.append(a)
            if mac:
                por_mac[mac] = a
            if nome:
                nomes.setdefault(rede_inventario._chave(nome), []).append(a)
        if agora:
            # sem MAC nem nome legíveis, só o endereço cadastrado liga a resposta ao aparelho: a tela diz isso
            a['pelo_ip'] = not mac and not nome and not a['agora']
            a['agora'] = True
            a['na_rede'].append(ip)
        if a['visto_em'] is None or (quando or '') > a['visto_em']:
            a['visto_em'] = quando
            if not agora:
                a['pelo_ip'] = not mac and not nome
        if not any(h['ip'] == ip for h in a['historico']):
            a['historico'].append({'ip': ip, 'quando': quando, 'agora': agora})
        a['fabricante'] = a['fabricante'] or rede.fabricante(mac) or ''

    limite = _limite_recente()
    for a in lista:
        anotado = a.pop('_ip_anotado')
        # IP de agora > o anotado, se respondeu nele > o último visto > o anotado
        if a['na_rede']:
            a['ip'] = anotado if anotado in a['na_rede'] else a['na_rede'][0]
        elif a['historico']:
            a['ip'] = a['historico'][0]['ip']
        else:
            a['ip'] = anotado
        a['cadastrado'] = a['dispositivo'] is not None or bool(a['cadastros'])
        a['recente'] = a['cadastrado'] or (a['visto_em'] or '') >= limite
    _anotar_pessoas(lista, pessoas)
    lista.sort(key=lambda a: (a['nome'] == '', rede_inventario._chave(a['nome']), a['ip'] or 0))
    return lista


def _limite_recente():
    return (datetime.now() - timedelta(days=DIAS_RECENTE)).isoformat(timespec='seconds')


def _anotar_pessoas(lista, pessoas):
    """Quem está com sistema aberto agora, na máquina que responde naquele IP. Só com o IP confirmado na varredura."""
    por_ip = {}
    for a in lista:
        for ip in a['na_rede']:
            por_ip.setdefault(rede.ip_txt(ip), a)
    for p in pessoas:
        a = por_ip.get(p['ip'])
        if a is not None and len(a['usando']) < 10:
            a['usando'].append({'nome': p['nome'], 'sistema': p['sistema']})


def pessoas_ativas(instantaneo, nomes_sistemas):
    """[{ip, nome, sistema}] de quem está ativo e identificado (login), do retrato de sessoes.instantaneo()."""
    return [{'ip': p['ip'], 'nome': p['nome'] or p['login'], 'sistema': nomes_sistemas.get(sid, sid)}
            for sid, s in instantaneo['sistemas'].items() for p in s['pessoas'] if p['ativo'] and p['login']]


def situacao(pessoas=()):
    """Tudo o que a aba Rede desenha, do mesmo momento (antes eram duas leituras separadas)."""
    inv = rede_inventario.situacao()  # primeiro: ela cria/sincroniza os aparelhos que a rede vai mostrar
    r = rede.situacao()
    return {'rede': r, 'inventario': inv, 'aparelhos': juntar(r, inv, pessoas)}
