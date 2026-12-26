'use strict';
// Aba Rede: busca, subabas, lista única de aparelhos e gaveta de detalhes (rede_aparelhos.py junta inventário,
// endereços cadastrados e o que a varredura viu). Mapa, faixas e o diálogo do IP ficam em painel-rede.js; o cadastro
// do PC, em painel-inventario.js; impressoras e migração, em painel-impressoras.js e painel-campo.js.
// Usa os utilitários do painel.js, copiarTexto (painel-sql.js) e pode() (painel-operacao.js).

let aparelhos = [];
const AP_SUBS = ['aparelhos', 'atencao', 'impressoras', 'mapa', 'migracao'];
let apSub = AP_SUBS.includes(lembrar('rede.sub', '')) ? lembrar('rede.sub', '') : 'aparelhos';
let apTermo = '';
let apTipo = lembrar('rede.tipo', 'todos');
let apSala = '';
let apFaixa = null;      // id da faixa (vem do mapa ou de "Precisa de atenção")
let apModo = lembrar('rede.modo', 'lista') === 'salas' ? 'salas' : 'lista';
let apOrdem = { por: 'ip', desc: false };
let apAntesDaBusca = null; // filtros de antes de digitar: a busca olha tudo e, ao limpar, eles voltam
let apAberto = null;     // { chave, mac } do aparelho na gaveta
let apOrigem = null;     // quem abriu a gaveta (o foco volta para lá)
let apResultados = [];

const AP_TIPO = { pc: 'PC', notebook: 'Notebook', impressora: 'Impressora', outro: 'Outro' };
const AP_FILTROS = [
  ['todos', 'Todos', () => true],
  ['pcs', 'PCs', (a) => a.cadastrado && (a.tipo === 'pc' || a.tipo === 'notebook')],
  ['impressoras', 'Impressoras', (a) => a.cadastrado && a.tipo === 'impressora'],
  ['outros', 'Outros', (a) => a.cadastrado && a.tipo === 'outro'],
  ['sem-cadastro', 'Sem cadastro', (a) => !a.cadastrado],
];
const AP_DESENHO = {
  pc: '<rect x="2.5" y="3.5" width="15" height="10" rx="1.5"></rect><path d="M7 17h6M10 13.5V17"></path>',
  notebook: '<rect x="4" y="4" width="12" height="8.5" rx="1.2"></rect><path d="M2 15.5h16"></path>',
  impressora: '<path d="M6 7V3h8v4M6 14H3.5V7h13v7H14"></path><rect x="6" y="11.5" width="8" height="5.5"></rect>',
  outro: '<rect x="3" y="6" width="14" height="8" rx="1.5"></rect><path d="M6.5 10h.01M10 10h4"></path>',
};
const apIcone = (tipo) => `<svg class="ap-icone" viewBox="0 0 20 20" role="img" aria-label="${AP_TIPO[tipo] || 'Outro'}">${AP_DESENHO[tipo] || AP_DESENHO.outro}</svg>`;

// ---------- consultas ----------
// Sem acento e em minúsculas, letra por letra: a posição achada vale no texto original (para o realce).
const apPlano = (s) => [...String(s ?? '')].map((c) => c.normalize('NFD')[0].toLowerCase()).join('');
const apPorChave = (chave) => aparelhos.find((a) => a.chave === chave) || null;
const apPorDispositivo = (id) => aparelhos.find((a) => a.dispositivo === id) || null;
const apPorMac = (mac) => (mac ? aparelhos.find((a) => a.mac === mac) : null) || null;
const apNome = (a) => a.nome || 'Sem nome';
const apSalaNome = (a) => (invSala(a.sala) || {}).nome || '';
const apLugar = (a) => apSalaNome(a) || a.local || '';
const apImpressora = (a) => (imps && a.dispositivo != null ? imps.impressoras.find((i) => i.id === a.dispositivo) : null) || null;
const apNoIp = (n) => aparelhos.find((a) => a.na_rede.includes(n)) || null;
// Quem responde neste IP; sem ninguém respondendo, para quem ele está cadastrado ou reservado.
const apDonoDoIp = (n) => apNoIp(n) 
  || aparelhos.find((a) => a.cadastrado && (a.ip_planejado === n || a.cadastros.includes(n))) || null;

// "58", ".58" ou "203.0.113.58" -> número do IP; outra coisa -> null
function apIpExato(texto) {
  const t = texto.trim();
  if (!rede) return null;
  const { base, primeiro, ultimo } = rede.rede;
  let n = null;
  if (/^\.?[1-9]\d{0,2}$/.test(t)) n = base + Number(t.replace('.', ''));
  else if (/^\d{1,3}(\.\d{1,3}){3}$/.test(t)) n = t.split('.').reduce((s, p) => s * 256 + Number(p), 0);
  return n != null && n >= primeiro && n <= ultimo ? n : null;
}

// Pontos do aparelho para o que foi digitado (0 = não bate). Toda palavra precisa bater em algum campo.
function apPontos(a, termo) {
  const t = apPlano(termo).trim();
  if (!t) return 1;
  const nome = apPlano(a.nome);
  const exato = apIpExato(termo);
  if (exato != null && (a.na_rede.includes(exato) || a.ip === exato)) return 100;
  if (nome === t) return 90;
  const ips = [...new Set([a.ip, a.ip_planejado, ...a.na_rede, ...a.cadastros, ...a.historico.map((h) => h.ip)].filter((n) => n != null))];
  const mac = a.mac.replace(/:/g, '');
  const textos = [nome, apPlano(a.responsavel), apPlano(apLugar(a)), apPlano(a.local), apPlano(a.categoria), apPlano(a.fabricante),
    apPlano(AP_TIPO[a.tipo]), ...a.usando.map((u) => apPlano(u.nome))];
  let pontos = 0;
  for (const p of t.split(/\s+/)) {
    const hex = /^[0-9a-f:.-]+$/.test(p) ? p.replace(/[^0-9a-f]/g, '') : '';
    const num = p.replace(/^\./, '');
    let v = 0;
    if (nome.startsWith(p)) v = 60;
    else if (nome.includes(p)) v = 50;
    else if (textos.some((x) => x.includes(p))) v = 40;
    else if (/^\d{1,3}$/.test(num) ? ips.some((n) => String(n & 255).startsWith(num)) : /^[\d.]+$/.test(p) && ips.some((n) => ipTxt(n).includes(p))) v = 30;
    else if (hex.length >= 4 && mac.includes(hex)) v = 30;
    if (!v) return 0;
    pontos = Math.max(pontos, v);
  }
  return pontos;
}

function apRealce(texto) {
  const plano = apPlano(texto);
  const letras = [...String(texto ?? '')];
  const p = apPlano(apTermo).trim().split(/\s+/).find((x) => x && plano.includes(x));
  if (!p) return esc(texto);
  const i = [...plano.slice(0, plano.indexOf(p))].length;
  const n = [...p].length;
  return `${esc(letras.slice(0, i).join(''))}<mark>${esc(letras.slice(i, i + n).join(''))}</mark>${esc(letras.slice(i + n).join(''))}`;
}

// ---------- subabas ----------
function abrirSubRede(nome, foco = false) {
  apSub = AP_SUBS.includes(nome) ? nome : 'aparelhos';
  guardar('rede.sub', apSub);
  $$('.ap-subaba').forEach((b) => {
    const ativa = b.dataset.apSub === apSub;
    b.setAttribute('aria-selected', String(ativa));
    b.tabIndex = ativa ? 0 : -1;
    if (ativa && foco) b.focus();
    if (ativa) b.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });
  $$('.ap-secao').forEach((s) => { s.hidden = s.id !== `ap-sub-${apSub}`; });
}

// ---------- desenho ----------
function desenharAparelhos() {
  if (!rede || !inv) return;
  desenharEstadoAp();
  desenharRespostaAp();
  desenharListaAp();
  if (apAberto) desenharGavetaAp();
  apContador('#ap-n-atencao', rede.atencao.length, rede.atencao.some((a) => a.nivel === 'erro') ? 'erro' : 'alerta');
}

function desenharEstadoAp(falha = null) {
  const v = rede && rede.varredura;
  let html;
  if (falha) html = `<span class="ponto erro"></span> Sem conexão com o painel${apLidoEm ? `: dados das ${apLidoEm.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}` : ''}`;
  else if (!v) html = 'Ainda não houve varredura';
  else html = `${plural(v.aparelhos.length, 'aparelho respondeu', 'aparelhos responderam')} na varredura de ${esc(dataHora(v.quando))}`;
  trocarHtml($('#ap-estado'), html);
}

// "Está com quem?" respondido direto quando o que foi digitado é um IP.
function desenharRespostaAp() {
  const n = apIpExato(apTermo);
  const alvo = $('#ap-resposta');
  if (n == null) { trocarHtml(alvo, ''); return; }
  const agora = aparelhos.filter((a) => a.na_rede.includes(n));
  const cad = aparelhos.find((a) => a.cadastrado && !a.na_rede.includes(n)
    && (a.ip === n || a.cadastros.some((c) => c === n && cadastro(c).situacao !== 'planejado')));
  const reserva = aparelhos.find((a) => a.ip_planejado === n && a.ip !== n);
  const antes = aparelhos.map((a) => ({ a, h: a.historico.find((h) => h.ip === n && !h.agora) })).filter((x) => x.h && x.a !== agora[0])
    .sort((x, y) => (x.h.quando < y.h.quando ? 1 : -1))[0];
  const f = faixaDe(n);
  const quem = (a) => [a.responsavel, apLugar(a)].filter(Boolean).map(esc).join(' · ');
  const nome = (a) => `<button type="button" class="ap-link" data-ap-abrir="${esc(a.chave)}">${esc(apNome(a))}</button>`;
  let nivel = 'livre';
  let titulo;
  const linhas = [];
  if (agora.length) {
    const a = agora[0];
    nivel = agora.length > 1 || (rede.alertas.some((x) => x.ip === n && x.nivel === 'erro')) ? 'erro' : 'ok';
    titulo = `está com ${agora.map(nome).join(' e ')}`;
    if (quem(a)) linhas.push(quem(a));
    linhas.push(`Respondeu ${esc(dataHora(a.visto_em))}${a.pelo_ip ? `. ${AP_PELO_IP}` : ''}`);
    if (cad) linhas.push(`<span class="c-alerta">Este IP está cadastrado para ${nome(cad)}</span>`);
  } else if (cad) {
    nivel = 'calado';
    titulo = `é de ${nome(cad)}, que não respondeu na última varredura`;
    if (quem(cad)) linhas.push(quem(cad));
    linhas.push(cad.visto_em ? `Visto ${esc(dataHora(cad.visto_em))}${cad.ip != null && cad.ip !== n ? ` em ${esc(oct(cad.ip))}` : ''}` : 'Ainda não respondeu à varredura');
    if (!cad.agora) linhas.push(apSemResposta());
  } else if (reserva) {
    nivel = 'calado';
    titulo = `está reservado para ${nome(reserva)}`;
    if (quem(reserva)) linhas.push(quem(reserva));
    linhas.push(reserva.ip == null ? `O aparelho ainda não respondeu à varredura. ${apSemResposta()}` : `O aparelho ${reserva.agora ? 'responde hoje' : 'foi visto por último'} em ${esc(oct(reserva.ip))}`);
  } else {
    titulo = rede.varredura ? 'não respondeu e não tem cadastro' : 'não tem cadastro';
  }
  if (antes && !(cad && antes.a === cad)) linhas.push(`Antes: ${nome(antes.a)}, visto ${esc(dataHora(antes.h.quando))}`);
  if (reserva && (agora.length || cad)) linhas.push(`Reservado para ${nome(reserva)}`);
  linhas.push(`${swatch(f)} ${f ? `Faixa ${esc(f.nome)}` : 'Fora das faixas do plano'}`);
  const a = agora[0] || cad || reserva;
  const botao = a ? (a.nome ? `<button type="button" class="btn pequeno" data-ap-copiar="${esc(a.nome)}">Copiar nome</button>` : '')
    + `<button type="button" class="btn pequeno" data-ap-abrir="${esc(a.chave)}">Ver detalhes</button>`
    : `<button type="button" class="btn pequeno so-operador" data-rede-novo-em="${n}">Cadastrar este IP</button>`;
  trocarHtml(alvo, `<div class="ap-resposta ${nivel}"><div><p class="ap-resposta-titulo"><strong class="rede-mono">${esc(ipTxt(n))}</strong> ${titulo}</p>
    <p class="suave">${linhas.join('<span class="ap-sep" aria-hidden="true"> · </span>')}</p></div><div class="ap-resposta-acoes">${botao}</div></div>`);
}

function apFiltrar(ignorarTipo = false) {
  const faixa = apFaixa != null ? rede.faixas.find((f) => f.id === apFaixa) : null;
  const tipo = (AP_FILTROS.find((f) => f[0] === apTipo) || AP_FILTROS[0])[2];
  return aparelhos.map((a) => ({ a, pontos: apPontos(a, apTermo) })).filter(({ a, pontos }) => {
    if (!pontos || (!a.recente && !apTermo.trim())) return false;
    if (!ignorarTipo && !tipo(a)) return false;
    if (apSala === 'nenhuma' ? a.sala != null : apSala && String(a.sala) !== apSala) return false;
    return !faixa || [a.ip, ...a.na_rede].some((n) => n != null && faixa.inicio <= n && n <= faixa.fim);
  });
}

function apOrdenar(itens) {
  const { por, desc } = apOrdem;
  const v = { ip: (a) => a.ip ?? Infinity, nome: (a) => apPlano(a.nome) || '\uffff', sala: (a) => apPlano(apLugar(a)) || '\uffff' }[por];
  const lado = desc ? -1 : 1;
  return itens.sort((x, y) => {
    if (apTermo.trim() && x.pontos !== y.pontos) return y.pontos - x.pontos; // na busca, o mais parecido primeiro
    const [a, b] = [v(x.a), v(y.a)];
    return (a < b ? -1 : a > b ? 1 : (x.a.ip ?? Infinity) - (y.a.ip ?? Infinity)) * lado;
  }).map((x) => x.a);
}

function desenharFiltrosAp() {
  const base = apFiltrar(true).map((x) => x.a);
  const faixa = apFaixa != null ? rede.faixas.find((f) => f.id === apFaixa) : null;
  trocarHtml($('#ap-chips'), AP_FILTROS.map(([id, rotulo, f]) =>
    `<button type="button" class="chip${apTipo === id ? ' ativo' : ''}" data-ap-tipo="${id}" aria-pressed="${apTipo === id}">${rotulo} <span class="n">${base.filter(f).length}</span></button>`).join('')
    + (faixa ? `<button type="button" class="chip ativo" data-ap-sem-faixa aria-label="Tirar o filtro da faixa ${esc(faixa.nome)}">Faixa ${esc(faixa.nome)} ✕</button>` : ''));
  const sel = $('#ap-sala');
  const html = `<option value="">Todas as salas</option>${inv.salas.map((s) => `<option value="${s.id}">${esc(s.nome)}${s.andar ? ` · ${esc(s.andar)}` : ''}</option>`).join('')}<option value="nenhuma">Sem sala</option>`;
  if (sel._html !== html) { sel.innerHTML = html; sel._html = html; }
  sel.value = apSala;
  if (sel.value !== apSala) { apSala = ''; sel.value = ''; } // a sala filtrada foi removida
  $$('[data-ap-modo]').forEach((b) => marcar(b, b.dataset.apModo === apModo));
}

// A varredura sai do servidor: sem resposta não quer dizer desligado.
const apSemResposta = () => (rede.varredura_parcial
  ? 'Pode estar ligado: há um roteador (ponte de rede) no meio e o servidor não alcança todos os aparelhos'
  : 'Pode estar desligado ou não responder ao servidor');
const AP_PELO_IP = 'Identificado só pelo IP: o MAC e o nome não são legíveis daqui';

function apNaRede(a) {
  if (a.agora) return `<span class="ap-estado-rede agora"><span class="ponto ok"></span>Respondeu</span>${a.na_rede.length > 1 ? `<div class="suave rede-sub">em ${a.na_rede.length} IPs</div>` : ''}`;
  if (a.visto_em) return `<span class="ap-estado-rede" title="${esc(apSemResposta())}"><span class="ponto"></span>Visto ${esc(dataHora(a.visto_em))}</span>`;
  return `<span class="ap-estado-rede" title="${esc(apSemResposta())}"><span class="ponto"></span>Sem resposta</span>${rede.varredura_parcial ? '<div class="suave rede-sub">pode estar ligado</div>' : ''}`;
}

function apAlertas(a) {
  const ips = new Set([a.ip, ...a.na_rede, ...a.cadastros]);
  return rede.alertas.filter((x) => x.ip != null && ips.has(x.ip));
}

function apColunaImp(a) {
  if (a.tipo === 'impressora') {
    const i = apImpressora(a);
    const semPc = a.dispositivo != null && !aparelhos.some((x) => x.impressoras.includes(a.dispositivo)) ? '<span class="c-alerta">nenhum PC marcado</span>' : '';
    if (!i) return semPc;
    return [i.toner != null ? `Toner ${i.toner}%${i.toner_nivel && i.toner_nivel !== 'ok' ? ` <span class="selo ${esc(i.toner_nivel)}">baixo</span>` : ''}` : '',
      i.pcs.length ? `<span class="suave">${plural(i.pcs.length, 'PC imprime', 'PCs imprimem')} nela</span>` : semPc].filter(Boolean).join('<br>');
  }
  return esc(a.impressoras.map((id) => (invDisp(id) || {}).nome).filter(Boolean).join(', '));
}

function apLinha(a) {
  const nivel = nivelDe(apAlertas(a));
  const sub = [a.responsavel ? apRealce(a.responsavel) : a.cadastrado && a.dispositivo != null && a.tipo === 'pc' ? '<span class="c-alerta">sem responsável</span>' : '',
    a.cadastrado ? (a.tipo === 'outro' ? esc(a.categoria) : '') : esc(a.fabricante || (a.tipo === 'outro' ? a.categoria : ''))].filter(Boolean).join(' · ');
  const planejado = a.ip_planejado != null && a.ip_planejado !== a.ip ? `<div class="suave rede-sub">vai para ${esc(oct(a.ip_planejado))}</div>` : '';
  // Achado por um IP que ele já não usa: a linha diz por que está ali.
  const antigo = apTermo.trim().split(/\s+/).map(apIpExato).map((n) => a.historico.find((h) => h.ip === n && h.ip !== a.ip && !a.na_rede.includes(n))).find(Boolean);
  const usou = antigo ? `<div class="suave rede-sub">usou ${esc(oct(antigo.ip))} até ${esc(dataHora(antigo.quando))}</div>` : '';
  const copiar = a.ip != null ? `<button type="button" class="ap-copiar" data-ap-copiar="${esc(ipTxt(a.ip))}" title="Copiar o IP" aria-label="Copiar o IP ${esc(ipTxt(a.ip))}"><svg viewBox="0 0 20 20" aria-hidden="true"><rect x="7" y="7" width="9.5" height="9.5" rx="1.5"></rect><path d="M13 4H4.5v8.5"></path></svg></button>` : '';
  return `<tr class="rede-linha${nivel ? ` tem-${nivel}` : ''}" data-ap-abrir="${esc(a.chave)}">
    <td class="ap-col-nome"><div class="ap-nome-caixa">${apIcone(a.tipo)}<div><button type="button" class="ap-nome" data-ap-abrir="${esc(a.chave)}">${a.nome ? apRealce(a.nome) : 'Sem nome'}</button>
      ${a.cadastrado ? '' : ' <span class="selo">sem cadastro</span>'}${a.dispositivo != null && macAleatorio(a.mac) ? ' <span class="selo alerta" title="MAC aleatório: desligue no Windows e anote o MAC novo">MAC aleat.</span>' : ''}${nivel ? ` <span class="selo ${nivel}">${nivel === 'erro' ? 'conflito' : 'conferir'}</span>` : ''}
      ${sub ? `<div class="suave rede-sub">${sub}</div>` : ''}</div></div></td>
    <td class="ap-col-ip"><span class="rede-mono">${a.ip != null ? apRealce(ipTxt(a.ip)) : '<span class="suave">sem IP</span>'}</span>${copiar}${planejado}${usou}</td>
    <td class="ap-col-sala">${apLugar(a) ? apRealce(apLugar(a)) : '<span class="suave">—</span>'}</td>
    <td class="ap-col-rede">${apNaRede(a)}</td>
    <td class="ap-col-imp">${apColunaImp(a)}</td>
    <td class="ap-col-acao">${a.cadastrado ? '' : `<button type="button" class="btn pequeno so-operador" data-ap-cadastrar="${esc(a.chave)}">Cadastrar</button>`}</td></tr>`;
}

function apGrupoSala(s, lista) {
  const pcs = lista.filter((a) => a.dispositivo != null && (a.tipo === 'pc' || a.tipo === 'notebook'));
  const info = [s && s.andar, pcs.length ? `${pcs.filter((a) => a.responsavel).length} de ${pcs.length} PCs com responsável` : '', s ? textoBloco(s) : ''].filter(Boolean);
  return `<tbody><tr class="ap-grupo"><th colspan="6" scope="rowgroup"><div><span><strong>${esc(s ? s.nome : 'Sem sala')}</strong> <span class="suave">${esc(info.join(' · '))}</span></span>
    ${s ? `<a class="btn pequeno fantasma so-operador" href="#campo/pcs/${s.id}" aria-label="Cadastrar PC em ${esc(s.nome)}">+ PC</a>` : ''}</div></th></tr>
    ${lista.length ? lista.map(apLinha).join('') : '<tr class="ap-grupo-vazio"><td colspan="6" class="suave">Nenhum aparelho nesta sala ainda.</td></tr>'}</tbody>`;
}

function desenharListaAp() {
  desenharFiltrosAp();
  const lista = apOrdenar(apFiltrar());
  apResultados = lista;
  const filtrado = apTermo.trim() || apSala || apFaixa != null || apTipo !== 'todos';
  $('#ap-contagem').textContent = `${plural(lista.length, 'aparelho', 'aparelhos')}${lista.length ? ` · ${plural(lista.filter((a) => a.agora).length, 'respondeu', 'responderam')} ao servidor` : ''}`;
  if (!lista.length && (filtrado || apModo === 'lista')) {
    const t = apTermo.trim();
    const texto = t ? `Nenhum aparelho com "${esc(t)}".` : apTipo === 'sem-cadastro' ? 'Todo aparelho visto está cadastrado.' : 'Nenhum aparelho com esses filtros.';
    const dica = t ? 'A busca olha nome, IP, responsável, sala e MAC, inclusive o que foi visto nos últimos 30 dias. PC desligado e nunca cadastrado não aparece.' : '';
    trocarHtml($('#rede-lista'), `<div class="vazio"><p><strong>${texto}</strong></p>${dica ? `<p class="suave">${dica}</p>` : ''}${filtrado ? '<button type="button" class="btn pequeno" data-ap-limpar>Limpar busca e filtros</button>' : ''}</div>`);
    return;
  }
  let corpo;
  if (apModo === 'salas') {
    const grupos = inv.salas.map((s) => [s, lista.filter((a) => a.sala === s.id)]).concat([[null, lista.filter((a) => invSala(a.sala) == null)]]);
    corpo = grupos.filter(([s, l]) => l.length || (s && !filtrado)).map(([s, l]) => apGrupoSala(s, l)).join('');
  } else corpo = `<tbody>${lista.map(apLinha).join('')}</tbody>`;
  const th = (id, rotulo, classe) => `<th class="${classe}" aria-sort="${apOrdem.por === id ? (apOrdem.desc ? 'descending' : 'ascending') : 'none'}"><button type="button" class="ap-ordem" data-ap-ordem="${id}">${rotulo}<span aria-hidden="true">${apOrdem.por === id ? (apOrdem.desc ? ' ↓' : ' ↑') : ''}</span></button></th>`;
  trocarHtml($('#rede-lista'), `<div class="rede-tabela-rolagem"><table class="tabela rede-tabela ap-tabela"><thead><tr>${th('nome', 'Aparelho', 'ap-col-nome')}${th('ip', 'IP', 'ap-col-ip')}
    ${th('sala', 'Sala', 'ap-col-sala')}<th class="ap-col-rede">Na rede</th><th class="ap-col-imp">Impressão</th><th class="ap-col-acao"><span class="ap-oculto">Ações</span></th></tr></thead>${corpo}</table></div>`);
}

// ---------- gaveta ----------
function abrirAparelho(chave) {
  const a = apPorChave(chave);
  if (!a) return;
  const g = $('#ap-gaveta');
  const fechada = g.hidden;
  if (fechada) apOrigem = document.activeElement;
  apAberto = { chave: a.chave, mac: a.mac };
  g.hidden = false;
  $('#fundo-gaveta').hidden = false;
  fundoInerte(true);
  desenharGavetaAp();
  $('#ap-gaveta-corpo').scrollTop = 0;
  g.focus({ preventScroll: true });
}

function fecharAparelho(devolverFoco = true) {
  if (!apAberto) return;
  const { chave } = apAberto;
  apAberto = null;
  $('#ap-gaveta').hidden = true;
  $('#fundo-gaveta').hidden = true;
  fundoInerte(false);
  if (devolverFoco) {
    const alvo = apOrigem && apOrigem.isConnected && apOrigem !== document.body ? apOrigem : $(`#rede-lista .ap-nome[data-ap-abrir="${CSS.escape(chave)}"]`);
    if (alvo) alvo.focus({ preventScroll: true });
  }
  apOrigem = null;
}

function desenharGavetaAp() {
  const a = apPorChave(apAberto.chave) || apPorMac(apAberto.mac); // cadastrou ou trocou de IP: a chave muda, o MAC não
  if (!a) { fecharAparelho(); return; }
  apAberto = { chave: a.chave, mac: a.mac };
  const bot = (chave, texto) => `<button type="button" class="ap-link" data-ap-abrir="${esc(chave)}">${esc(texto)}</button>`;
  const copia = (valor, rotulo) => `<button type="button" class="btn pequeno" data-ap-copiar="${esc(valor)}">${rotulo}</button>`;
  $('#ap-gaveta-titulo').textContent = apNome(a);
  $('#ap-gaveta-sub').textContent = [a.tipo === 'outro' && a.categoria ? a.categoria : AP_TIPO[a.tipo], a.responsavel, apLugar(a)].filter(Boolean).join(' · ');
  const cads = a.cadastros.map(cadastro).filter(Boolean);
  const imp = apImpressora(a);
  const partes = [];

  const acoes = [a.nome ? copia(a.nome, 'Copiar nome') : '', a.ip != null ? copia(ipTxt(a.ip), 'Copiar IP') : '',
    imp && a.ip != null ? `<a class="btn pequeno" href="http://${ipTxt(a.ip)}" target="_blank" rel="noopener">Abrir página da impressora</a>` : '',
    a.cadastrado ? '' : `<button type="button" class="btn pequeno primario so-operador" data-ap-cadastrar="${esc(a.chave)}">Cadastrar</button>`,
    a.dispositivo != null ? `<button type="button" class="btn pequeno so-operador" data-ap-editar="${a.dispositivo}">Editar aparelho</button>`
      : a.cadastrado && a.tipo === 'pc' ? `<button type="button" class="btn pequeno primario so-operador" data-ap-cadastrar="${esc(a.chave)}">Informar sala e responsável</button>` : ''];
  partes.push(`<div class="ap-gaveta-acoes">${acoes.join('')}</div>`);

  const avisos = apAlertas(a).map((x) => `<div class="caixa ${x.nivel === 'erro' ? 'erro' : 'alerta'}">${esc(x.texto)}</div>`);
  const gemeo = a.mesmo_nome && apPorChave(a.mesmo_nome);
  if (gemeo) avisos.push(`<div class="caixa alerta">Há outro cadastro com o nome ${bot(gemeo.chave, apNome(gemeo))} e outro MAC. Se for o mesmo aparelho, deixe o mesmo MAC nos dois.</div>`);
  partes.push(avisos.join(''));

  const seco = (titulo, html) => (html ? `<section class="ap-bloco"><h3>${titulo}</h3>${html}</section>` : '');
  const f = a.ip != null ? faixaDe(a.ip) : null;
  const estado = a.agora ? `<span class="c-ok">Respondeu</span> ${esc(dataHora(a.visto_em))}${a.pelo_ip ? `<br><span class="suave">${AP_PELO_IP}.</span>` : ''}`
    : `${a.visto_em ? `Não respondeu agora. Visto ${esc(dataHora(a.visto_em))}` : 'Ainda não respondeu à varredura'}
      <br><span class="suave">${a.visto_em && a.pelo_ip ? `${AP_PELO_IP}. ` : ''}${apSemResposta()}.</span>`;
  partes.push(seco('Na rede', `<dl class="rede-dl">
    ${linhaInfo('IP', a.ip != null ? `<strong class="rede-mono">${esc(ipTxt(a.ip))}</strong>${a.na_rede.length > 1 ? ` <span class="suave">também em ${a.na_rede.filter((n) => n !== a.ip).map((n) => esc(oct(n))).join(', ')}</span>` : ''}` : 'sem IP conhecido')}
    ${linhaInfo('Reservado', a.ip_planejado != null && a.ip_planejado !== a.ip ? `<span class="rede-mono">${esc(ipTxt(a.ip_planejado))}</span> <span class="suave">ainda não configurado no aparelho</span>` : '')}
    ${linhaInfo('Situação', estado)}
    ${linhaInfo('Faixa', a.ip != null ? `${swatch(f)} ${f ? esc(f.nome) : 'fora das faixas do plano'}` : '')}
    ${linhaInfo('MAC', a.mac ? `<code>${esc(a.mac)}</code>${a.fabricante ? ` <span class="suave">${esc(a.fabricante)}</span>` : ''}${macAleatorio(a.mac) ? ' <span class="selo alerta">aleatório</span>' : ''}` : '<span class="suave">não informado</span>')}
  </dl>`));

  partes.push(seco('Usando agora', a.usando.length ? `<ul class="ap-itens">${a.usando.map((u) => `<li>${esc(u.nome)} <span class="suave">${esc(u.sistema)}</span></li>`).join('')}</ul>` : ''));

  if (a.tipo === 'impressora') {
    const pcs = aparelhos.filter((x) => a.dispositivo != null && x.impressoras.includes(a.dispositivo));
    partes.push(seco('Toner e situação', imp ? `<p>${esc(imp.texto)}${imp.toner != null ? ` · toner em ${imp.toner}%` : ''} <button type="button" class="ap-link" data-ap-ir="impressoras">Ver consumo</button></p>` : ''));
    partes.push(seco('Quem imprime nela', pcs.length ? `<ul class="ap-itens">${pcs.map((p) => `<li>${bot(p.chave, apNome(p))} <span class="suave">${esc([p.responsavel, apSalaNome(p)].filter(Boolean).join(' · '))}</span></li>`).join('')}</ul>`
      : '<p class="suave">Nenhum PC marcado. Marque a impressora no cadastro de cada PC.</p>'));
  } else if (a.dispositivo != null) {
    const usa = a.impressoras.map(apPorDispositivo).filter(Boolean);
    partes.push(seco('Imprime em', usa.length ? `<ul class="ap-itens">${usa.map((p) => `<li>${bot(p.chave, apNome(p))}</li>`).join('')}</ul>` : '<p class="suave">Nenhuma impressora marcada.</p>'));
  }

  partes.push(seco('Endereços cadastrados', cads.length ? `<ul class="ap-itens">${cads.map((c) => `<li><span><span class="rede-mono">${esc(ipTxt(c.ip))}</span> <span class="suave">${esc(METODO_CURTO[c.metodo] || '')}${c.situacao === 'planejado' ? ' · a configurar' : ''}${c.nome !== a.nome ? ` · cadastrado como ${esc(c.nome)}` : ''}</span></span>
    <button type="button" class="btn pequeno fantasma" data-rede-ip="${c.ip}">${pode('operador') ? 'Editar IP' : 'Ver IP'}</button></li>`).join('')}</ul>` : ''));

  partes.push(seco('IPs usados nos últimos 30 dias', a.historico.length ? `<ul class="ap-itens">${a.historico.slice(0, 15).map((h) => `<li><span class="rede-mono">${esc(ipTxt(h.ip))}</span> <span class="suave">${h.agora ? 'na última varredura' : `visto ${esc(dataHora(h.quando))}`}</span></li>`).join('')}</ul>` : ''));
  const outros = a.ip != null ? aparelhos.filter((x) => x !== a && x.historico.some((h) => h.ip === a.ip)) : [];
  partes.push(seco(`Outros que usaram o ${a.ip != null ? esc(oct(a.ip)) : ''}`, outros.length ? `<ul class="ap-itens">${outros.slice(0, 10).map((x) => `<li>${bot(x.chave, x.nome || x.mac || 'Sem nome')} <span class="suave">visto ${esc(dataHora(x.historico.find((h) => h.ip === a.ip).quando))}</span></li>`).join('')}</ul>` : ''));
  trocarHtml($('#ap-gaveta-corpo'), partes.join(''));
}

// Clique num IP (mapa, atenção): o aparelho que está nele; sem nenhum, o cadastro do endereço.
function abrirPorIp(n) {
  const a = apDonoDoIp(n);
  if (a) abrirAparelho(a.chave);
  else if (cadastro(n)) abrirIp(n);
  else abrirIp(null, { ip: n });
}

// PC vai para o inventário (sala, responsável, impressoras); o resto, para o cadastro de IP.
function cadastrarAparelho(chave) {
  const a = apPorChave(chave);
  if (!a) return;
  if (a.tipo === 'pc' && a.nome) {
    fecharAparelho(false);
    invForm = formNovo({ nome: a.nome, mac: a.mac, ip_atual: a.ip, sala: null, visto: a.ip != null ? { ip: a.ip, quando: a.visto_em, mac: a.mac } : null });
    invRetorno = 'rede';
    location.hash = '#campo/pc/novo';
  } else if (a.agora) abrirCadastroVisto(a.ip);
  else abrirIp(null, { ip: a.ip, nome: a.nome, mac: a.mac, metodo: (faixaDe(a.ip) || {}).tipo === 'dhcp' ? 'reserva' : 'aparelho' });
}

// ---------- filtros e busca ----------
function apBuscar(texto) {
  const tinha = !!apTermo.trim();
  const tem = !!texto.trim();
  if (tem && !tinha) {
    apAntesDaBusca = { tipo: apTipo, sala: apSala, faixa: apFaixa };
    apTipo = 'todos'; apSala = ''; apFaixa = null;
  } else if (!tem && tinha && apAntesDaBusca) {
    ({ tipo: apTipo, sala: apSala, faixa: apFaixa } = apAntesDaBusca);
    apAntesDaBusca = null;
  }
  if (tem && apSub !== 'aparelhos') abrirSubRede('aparelhos');
  apTermo = texto;
  if (rede && inv) { desenharRespostaAp(); desenharListaAp(); }
}

function apLimpar() {
  apAntesDaBusca = null;
  apTermo = ''; apTipo = 'todos'; apSala = ''; apFaixa = null;
  $('#ap-busca').value = '';
  guardar('rede.tipo', apTipo);
  desenharRespostaAp();
  desenharListaAp();
}

function apVerFaixa(id, tipo) {
  apLimpar();
  apFaixa = id;
  apTipo = tipo;
  abrirSubRede('aparelhos', true);
  desenharListaAp();
}

$('#ap-busca').addEventListener('input', (ev) => apBuscar(ev.target.value));
$('#ap-busca').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && apTermo.trim() && apResultados.length) { ev.preventDefault(); abrirAparelho(apResultados[0].chave); }
  else if (ev.key === 'Escape' && ev.target.value) { ev.preventDefault(); ev.target.value = ''; apBuscar(''); }
  else if (ev.key === 'ArrowDown') { const p = $('#rede-lista .ap-nome'); if (p) { ev.preventDefault(); p.focus(); } }
});
$('#ap-sala').addEventListener('change', (ev) => { apSala = ev.target.value; desenharListaAp(); });

async function apCopiar(texto) {
  try { await copiarTexto(texto); aviso(`Copiado: ${texto}`); } catch (e) { aviso('Não deu para copiar. Selecione o texto e use Ctrl+C.', true); }
}

// Cliques comuns à aba e à gaveta (que fica fora dela). Devolve true se tratou.
function apClique(ev) {
  const alvo = ev.target.closest('[data-ap-copiar],[data-ap-cadastrar],[data-ap-editar],[data-ap-ir],[data-ap-abrir]');
  if (!alvo) return false;
  const d = alvo.dataset;
  if (d.apCopiar !== undefined) apCopiar(d.apCopiar);
  else if (d.apCadastrar !== undefined) cadastrarAparelho(d.apCadastrar);
  else if (d.apEditar !== undefined) { fecharAparelho(false); invRetorno = 'rede'; invForm = null; location.hash = `#campo/pc/${d.apEditar}`; }
  else if (d.apIr !== undefined) { fecharAparelho(false); abrirSubRede(d.apIr, true); }
  else if (!String(window.getSelection())) abrirAparelho(d.apAbrir); // selecionar o texto da linha não abre
  return true;
}

$('#aba-rede').addEventListener('click', (ev) => {
  const sub = ev.target.closest('[data-ap-sub]');
  if (sub) { abrirSubRede(sub.dataset.apSub); carregarRede(); return; }
  if (!rede || !inv || apClique(ev)) return;
  const b = ev.target.closest('button');
  if (!b) return;
  const d = b.dataset;
  if (d.apTipo) { apTipo = d.apTipo; if (!apTermo.trim()) guardar('rede.tipo', apTipo); desenharListaAp(); }
  else if (d.apModo) { apModo = d.apModo; guardar('rede.modo', apModo); desenharListaAp(); }
  else if (d.apOrdem) { apOrdem = { por: d.apOrdem, desc: apOrdem.por === d.apOrdem && !apOrdem.desc }; desenharListaAp(); }
  else if (d.apSemFaixa !== undefined) { apFaixa = null; desenharListaAp(); }
  else if (d.apLimpar !== undefined) { apLimpar(); $('#ap-busca').focus(); }
  else if (d.apExemplo) { $('#ap-busca').value = d.apExemplo; apBuscar(d.apExemplo); $('#ap-busca').focus(); }
  else if (d.apFaixa) apVerFaixa(Number(d.apFaixa), 'todos');
});
$('.ap-subabas').addEventListener('keydown', (ev) => {
  const passo = { ArrowRight: 1, ArrowLeft: -1 }[ev.key];
  if (!passo) return;
  ev.preventDefault();
  abrirSubRede(AP_SUBS[(AP_SUBS.indexOf(apSub) + passo + AP_SUBS.length) % AP_SUBS.length], true);
  carregarRede();
});

$('#ap-gaveta').addEventListener('click', (ev) => {
  if (apClique(ev)) return;
  const ip = ev.target.closest('[data-rede-ip]');
  if (ip) abrirIp(Number(ip.dataset.redeIp));
});
$('#ap-gaveta-fechar').addEventListener('click', () => fecharAparelho());
$('#fundo-gaveta').addEventListener('click', () => fecharAparelho());
document.addEventListener('keydown', (ev) => {
  if (ev.defaultPrevented || $('dialog[open]')) return;
  if (ev.key === 'Escape' && apAberto) { ev.preventDefault(); fecharAparelho(); return; }
  if (ev.key === '/' && !ev.ctrlKey && !ev.metaKey && !ev.altKey && abaAtual === 'rede' && !apAberto && !campoAberto()
    && !ev.target.matches('input, textarea, select, [contenteditable]')) { ev.preventDefault(); $('#ap-busca').focus(); $('#ap-busca').select(); }
});

abrirSubRede(apSub);
// Por último: a aba pode ter ficado guardada como a última aberta, e o desenho usa todos os arquivos da rede.
if (abaAtual === 'rede') abrirAbaRede();
