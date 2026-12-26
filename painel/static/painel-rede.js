'use strict';
// Aba Rede (rede.py): leitura dos dados, "Precisa de atenção", mapa, faixas e diálogo do IP.
// A busca, a lista única de aparelhos e a gaveta ficam em painel-aparelhos.js.
// Usa api/aviso/confirmar/esc/$/$$/dataHora/desde/trocarHtml/guardar/lembrar/abaAtual do painel.js e
// pode() do painel-operacao.js. O servidor confere o perfil de cada ação; aqui só some o que não pode.

let rede = null;
let redeSeq = 0;         // leitura que começou antes de uma gravação é descartada
let apLidoEm = null;
let redeIpAberto = null; // IP (número) do diálogo aberto, ou 'novo'
let redeFaixaEditando = null;
let redeVarrendoAntes = false;
let redeNaTela = false; // a aba já foi desenhada (o contador de fora da aba também preenche `rede`)

const NIVEL_ORDEM = { erro: 0, alerta: 1 };
const METODO_CURTO = { aparelho: 'Fixo no aparelho', reserva: 'Reserva DHCP' };

function abrirAbaRede() { carregarRede(true); }

// Rede, inventário e a lista única vêm juntos, do mesmo momento. Impressoras e migração têm leitura própria: na
// abertura (contadores) e, depois, só com a subaba delas (ou a gaveta) na tela.
async function carregarRede(tudo = false) {
  if (tudo || !mig || apSub === 'migracao') carregarMig();
  if (tudo || !imps || apSub === 'impressoras' || apAberto) carregarImp();
  const n = ++redeSeq;
  try {
    const d = await api('/api/rede/aparelhos');
    if (n !== redeSeq) return;
    rede = d.rede;
    aparelhos = d.aparelhos;
    aceitarInv(d.inventario);
    apLidoEm = new Date();
    desenharRede();
    leituraOk('rede');
  } catch (e) {
    if (n !== redeSeq) return;
    desenharEstadoAp(e);
    if (redeNaTela) { avisoLeitura('rede', e); return; }
    erroCarga($('#rede-lista'), e, 'rede', carregarRede);
  }
}

// Depois de gravar: desenha já com o que o servidor devolveu e relê a lista única.
function aplicarRede(r) {
  redeSeq++;
  rede = r;
  desenharRede();
  carregarRede();
}

// ---------- utilitários de endereço ----------
const ipTxt = (n) => [n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join('.');
const oct = (n) => `.${n - rede.rede.base}`;
const faixaDe = (n) => rede.faixas.find((f) => f.inicio <= n && n <= f.fim) || null;
const cadastro = (n) => rede.ips.find((i) => i.ip === n) || null;
const aparelhosMapa = () => new Map(((rede.varredura || {}).aparelhos || []).map((e) => [e.ip, e]));
function alertasMapa() {
  const m = new Map();
  rede.alertas.filter((a) => a.ip != null).forEach((a) => { if (!m.has(a.ip)) m.set(a.ip, []); m.get(a.ip).push(a); });
  return m;
}
const nivelDe = (lista) => (lista && lista.length ? (lista.some((a) => a.nivel === 'erro') ? 'erro' : 'alerta') : null);
const swatch = (f) => `<span class="rede-cor cor-${esc(f ? f.cor : 'nenhuma')}" aria-hidden="true"></span>`;
const intervalo = (f) => `${oct(f.inicio)} a ${oct(f.fim)}`;

function nomeVisto(e) {
  if (!e) return '';
  const hp = e.hp || {};
  return e.nome || hp.modelo || '';
}

// ---------- desenho ----------
// Contador de uma subaba (painel-aparelhos.js, painel-impressoras.js e painel-campo.js).
function apContador(id, n, nivel) {
  const el = $(id);
  el.hidden = !n;
  el.textContent = n || '';
  el.className = `contador ${nivel}`;
}

function desenharRede() {
  if (!rede) return;
  redeNaTela = true;
  const ap = aparelhosMapa();
  const al = alertasMapa();
  desenharAtencaoRede();
  desenharMapa(ap, al);
  desenharLegenda();
  desenharAparelhos();
  desenharContadorRede();
  const r = rede.rede;
  $('#rede-rodape').textContent = `Sub-rede ${r.sub_rede} · gateway ${r.gateway} · DNS ${r.dns} · `
    + (r.varrer_a_cada_min > 0 ? `varredura automática a cada ${r.varrer_a_cada_min} min` : 'varredura automática desligada')
    + ' · vista a partir do servidor (o que ele alcança pela rede)';
  const botao = $('[data-rede="varrer"]');
  botao.disabled = rede.varrendo;
  botao.textContent = rede.varrendo ? 'Varrendo…' : 'Varrer agora';
  botao.classList.toggle('carregando', rede.varrendo);
  if (redeVarrendoAntes && !rede.varrendo) {
    const falha = rede.erro_varredura && rede.erro_varredura.erro;
    if (falha) aviso(`A varredura falhou: ${falha}`, true);
    else aviso(`Varredura concluída: ${plural(((rede.varredura || {}).aparelhos || []).length, 'aparelho respondeu', 'aparelhos responderam')}.`);
  }
  redeVarrendoAntes = rede.varrendo;
  if (redeIpAberto !== null && $('#rede-ip-dialogo').open) desenharVistoIp();
}

function desenharContadorRede() {
  const erros = rede.atencao.filter((a) => a.nivel === 'erro').length;
  const n = $('#n-rede');
  n.hidden = !rede.atencao.length;
  n.textContent = rede.atencao.length;
  n.className = `contador ${erros ? 'erro' : 'alerta'}`;
}

function desenharAtencaoRede() {
  const lista = rede.atencao;
  if (!rede.varredura && !lista.length) {
    trocarHtml($('#rede-atencao'), '<div class="caixa info rede-pad-caixa">Ainda sem varredura. Clique em <strong>Varrer agora</strong>: o servidor testa cada IP da rede (só leitura) e aponta conflitos.</div>');
    return;
  }
  if (!lista.length) {
    trocarHtml($('#rede-atencao'), '<p class="rede-pad suave">✓ Nada fora do plano na última varredura.</p>');
    return;
  }
  const botao = (a) => {
    if (a.acao === 'cadastrar') return `<button class="btn pequeno so-operador" data-rede-cadastrar="${a.ip}">Cadastrar</button>`;
    if (a.acao === 'filtrar') return `<button class="btn pequeno fantasma" data-rede-ver-faixa="${a.faixa ?? ''}">Ver lista</button>`;
    if (a.ip != null) return `<button class="btn pequeno fantasma" data-rede-ip="${a.ip}">Ver</button>`;
    return '';
  };
  trocarHtml($('#rede-atencao'), `<ul class="op-lista rede-atencao">${lista.map((a) => {
    const c = a.ip != null ? cadastro(a.ip) : null;
    const fx = a.faixa != null ? rede.faixas.find((f) => f.id === a.faixa) : null;
    const nome = c ? c.nome : a.ip != null ? (apNoIp(a.ip) || {}).nome : '';
    const quem = a.ip != null ? `<strong class="rede-mono">${esc(oct(a.ip))}</strong>${nome ? ` <strong>${esc(nome)}</strong>` : ''}`
      : `<strong>${fx ? `${swatch(fx)} ${esc(fx.nome)}` : a.tipo === 'proxy_arp' ? 'Roteador no meio da rede' : 'Rede'}</strong>`;
    return `<li><span class="ponto ${esc(a.nivel)}"></span><div class="op-lista-texto">${quem}<span class="rede-alerta-texto">${esc(a.texto)}</span></div>${botao(a)}</li>`;
  }).join('')}</ul>`);
}

function estadoCelula(n, ap, al) {
  const c = cadastro(n);
  const e = ap.get(n);
  const nivel = nivelDe(al.get(n));
  if (nivel) return nivel;
  if (c && c.situacao === 'planejado') return 'planejado';
  // sem linha em Endereços, mas de um PC do inventário: também tem cadastro
  const dono = c || (e ? (apNoIp(n) || {}).cadastrado : false);
  if (dono && e) return 'ok';
  if (c) return rede.varredura ? 'calado' : 'cadastrado';
  if (e) return 'visto';
  const reservado = aparelhos.find((a) => a.dispositivo != null && a.ip_planejado === n);
  return reservado ? (reservado.ip === n ? 'calado' : 'planejado') : 'livre';
}

const ESTADO_TEXTO = { erro: 'conflito ou erro', alerta: 'precisa de atenção', planejado: 'a configurar', ok: 'cadastrado e respondeu',
  calado: 'cadastrado, não respondeu', cadastrado: 'cadastrado', visto: 'em uso, sem cadastro', livre: 'livre' };

function desenharMapa(ap, al) {
  const base = rede.rede.base;
  const total = rede.rede.ultimo - base + 2; // .0 até o broadcast
  const celulas = [];
  for (let o = 0; o < total; o++) {
    const n = base + o;
    if (n < rede.rede.primeiro || n > rede.rede.ultimo) {
      celulas.push(`<span class="rede-cel fora" title="${o === 0 ? 'endereço da rede' : 'broadcast'}">${o}</span>`);
      continue;
    }
    const f = faixaDe(n);
    const c = cadastro(n);
    const e = ap.get(n);
    const est = estadoCelula(n, ap, al);
    const nome = c ? c.nome : ((apDonoDoIp(n) || {}).nome || nomeVisto(e));
    const dica = `${ipTxt(n)}${nome ? ` · ${nome}` : ''}\n${f ? f.nome : 'fora das faixas'} · ${ESTADO_TEXTO[est]}`;
    celulas.push(`<button class="rede-cel cor-${esc(f ? f.cor : 'nenhuma')} est-${est}" data-rede-ip="${n}" title="${esc(dica)}" aria-label="${esc(dica)}">${o}</button>`);
  }
  trocarHtml($('#rede-mapa'), celulas.join(''));
  const v = rede.varredura;
  $('#rede-mapa-sub').textContent = v ? `última varredura ${dataHora(v.quando)} (há ${desde(v.quando)})` : 'sem varredura ainda';
}

function desenharLegenda() {
  const faixas = rede.faixas.map((f) => {
    const usados = f.em_uso;
    const pct = Math.min(100, Math.round((usados / f.tamanho) * 100));
    const livre = f.proximo_livre != null
      ? `<button class="btn pequeno fantasma so-operador" data-rede-novo-em="${f.proximo_livre}" title="Cadastrar no próximo IP livre desta faixa">+ ${esc(oct(f.proximo_livre))}</button>` : '';
    return `<div class="rede-faixa cor-${esc(f.cor)}" title="${esc(f.obs)}">
      ${swatch(f)}<div class="rede-faixa-texto"><div><button type="button" class="ap-link" data-ap-faixa="${f.id}" title="Ver os aparelhos desta faixa">${esc(f.nome)}</button>${f.tipo === 'dhcp' ? ' <span class="selo info">DHCP</span>' : f.tipo === 'reservado' ? ' <span class="selo">reservado</span>' : ''}</div>
      <div class="suave rede-mono">${esc(intervalo(f))} · ${usados}/${f.tamanho} em uso</div>
      <div class="rede-barra"><span data-pct="${pct}"></span></div></div>${livre}</div>`;
  }).join('');
  const marcas = ['ok', 'calado', 'visto', 'planejado', 'alerta', 'erro'].map((e) =>
    `<span class="rede-marca"><span class="rede-cel-mini est-${e}"></span>${ESTADO_TEXTO[e]}</span>`).join('');
  trocarHtml($('#rede-legenda'), `${faixas || '<p class="suave">Nenhuma faixa no plano.</p>'}<div class="rede-marcas">${marcas}</div>`);
  // A CSP do painel barra style="" no HTML; pelo DOM pode.
  $$('#rede-legenda [data-pct]').forEach((el) => { el.style.width = `${el.dataset.pct}%`; });
}

// ---------- diálogo do IP ----------
function abrirIp(n, novo = null) {
  const c = n != null ? cadastro(n) : null;
  redeIpAberto = c ? n : 'novo';
  const f = $('#rede-ip-form');
  f.reset();
  $('#rede-ip-erro').hidden = true;
  $('#rede-categorias').innerHTML = rede.categorias.map((x) => `<option value="${esc(x)}">`).join('');
  const dados = c || novo || {};
  f.elements.ip.value = dados.ip != null ? ipTxt(dados.ip) : '';
  f.elements.nome.value = dados.nome || '';
  f.elements.categoria.value = dados.categoria || '';
  f.elements.mac.value = dados.mac || '';
  f.elements.metodo.value = dados.metodo || 'aparelho';
  f.elements.situacao.value = dados.situacao || 'ativo';
  f.elements.local.value = dados.local || '';
  f.elements.obs.value = dados.obs || '';
  $('#rede-ip-titulo').textContent = c ? `${ipTxt(n)} · ${c.nome}` : 'Cadastrar IP';
  $('#rede-ip-remover').hidden = !c;
  $('#rede-ip-campos').disabled = !pode('operador');
  if (c && c.alterado_em) $('#rede-ip-titulo').title = `alterado ${dataHora(c.alterado_em)} por ${c.alterado_por || '?'}`;
  desenharVistoIp();
  $('#rede-ip-dialogo').showModal();
  (pode('operador') ? (c ? f.elements.nome : (f.elements.ip.value ? f.elements.nome : f.elements.ip)) : $('#rede-ip-dialogo button[value="cancelar"]')).focus();
}

// Sugestão a partir do que a varredura viu (botão "Cadastrar").
function abrirCadastroVisto(n) {
  const e = aparelhosMapa().get(n) || {};
  const hp = e.hp || {};
  const f = faixaDe(n);
  abrirIp(null, { ip: n, nome: e.nome || '', mac: e.mac || '', categoria: e.tipo && rede.categorias.includes(e.tipo) ? e.tipo : (e.tipo === 'Celular/Linux' ? '' : (e.tipo || '')),
    metodo: f && f.tipo === 'dhcp' ? 'reserva' : 'aparelho', obs: hp.modelo ? hp.modelo : '' });
}

function linhaInfo(rotulo, valor) { return valor ? `<dt>${rotulo}</dt><dd>${valor}</dd>` : ''; }

function desenharVistoIp() {
  const form = $('#rede-ip-form');
  let n = redeIpAberto === 'novo' ? null : redeIpAberto;
  if (n == null) {
    try { const t = form.elements.ip.value.trim().replace(/^\./, ''); n = /^\d{1,3}$/.test(t) ? rede.rede.base + Number(t) : null;
      if (n == null && /^\d+\.\d+\.\d+\.\d+$/.test(t)) { const p = t.split('.').map(Number); n = ((p[0] << 24) >>> 0) + (p[1] << 16) + (p[2] << 8) + p[3]; }
    } catch (e) { n = null; }
  }
  const alertas = n != null ? rede.alertas.filter((a) => a.ip === n) : [];
  trocarHtml($('#rede-ip-alertas'), alertas.map((a) => `<div class="caixa ${a.nivel === 'erro' ? 'erro' : 'alerta'}">${esc(a.texto)}</div>`).join(''));
  const f = n != null ? faixaDe(n) : null;
  const e = n != null ? aparelhosMapa().get(n) : null;
  const vistos = n != null ? (rede.vistos[String(n)] || []) : [];
  let html = `<h3>Faixa</h3><p>${f ? `${swatch(f)} <strong>${esc(f.nome)}</strong> <span class="suave rede-mono">${esc(intervalo(f))}</span>${f.obs ? `<br><span class="suave">${esc(f.obs)}</span>` : ''}` : '<span class="suave">fora das faixas do plano</span>'}</p>`;
  html += '<h3>Na última varredura</h3>';
  if (!rede.varredura) {
    html += '<p class="suave">Ainda não houve varredura.</p>';
  } else if (!e) {
    html += '<p class="suave">Não respondeu (desligado, dormindo ou o IP está livre).</p>';
  } else {
    const hp = e.hp || {};
    const nb = e.netbios || {};
    html += `<dl class="rede-dl">
      ${linhaInfo('Ping', e.responde_ping ? `respondeu · TTL ${esc((e.ttls_distintos || []).join(' e '))}${e.saltos ? ` · ${plural(e.saltos, 'salto', 'saltos')} até ele` : ''}` : 'não responde ping (visto pela ARP)')}
      ${linhaInfo('MAC do aparelho', e.mac ? `<code>${esc(e.mac)}</code>${e.fabricante ? ` <span class="suave">${esc(e.fabricante)}</span>` : ''}` : '')}
      ${linhaInfo('MAC na ARP', e.mac_arp ? `<code>${esc(e.mac_arp)}</code>${e.mac_proxy ? ' <span class="selo alerta">proxy: não é o MAC do aparelho</span>' : ''}` : '')}
      ${linhaInfo('Nome (Windows)', nb.nome ? `${esc(nb.nome)}${nb.grupo ? ` <span class="suave">${esc(nb.grupo)}</span>` : ''}` : '')}
      ${linhaInfo('Impressora', hp.modelo ? `${esc(hp.modelo)}${hp.nome ? ` · ${esc(hp.nome)}` : ''}` : (e.impressora ? 'porta 9100 aberta' : ''))}
      ${linhaInfo('IP na impressora', hp.metodo_ip ? (/manual/i.test(hp.metodo_ip) ? 'fixo (manual)' : esc(hp.metodo_ip)) : '')}
      ${linhaInfo('Wi-Fi da impressora', hp.mac_wifi ? (hp.wifi_conectado ? '<span class="c-alerta">ligado e conectado</span>' + (hp.cabo_conectado ? ' (também está no cabo)' : '') : 'desconectado') : '')}
    </dl>`;
  }
  if (vistos.length) {
    html += `<h3>Quem usou este IP (30 dias)</h3><ul class="rede-vistos">${vistos.map((v) => `<li><code>${esc(v.mac)}</code>
      ${v.nome ? esc(v.nome) : ''} <span class="suave">${v.fabricante ? `${esc(v.fabricante)} · ` : ''}${v.vezes}× · último ${esc(dataHora(v.ultimo))}</span></li>`).join('')}</ul>`;
  }
  trocarHtml($('#rede-ip-visto'), html);
}

$('#rede-ip-form').addEventListener('input', (ev) => { if (ev.target.name === 'ip' && redeIpAberto === 'novo') desenharVistoIp(); });

$('#rede-ip-form').addEventListener('submit', async (ev) => {
  if (ev.submitter && ev.submitter.value !== 'ok') return; // "Fechar"
  ev.preventDefault();
  const f = ev.target;
  const pedido = { acao: 'salvar' };
  ['ip', 'nome', 'categoria', 'mac', 'metodo', 'situacao', 'local', 'obs'].forEach((k) => { pedido[k] = f.elements[k].value; });
  if (redeIpAberto !== 'novo') pedido.ip_antigo = ipTxt(redeIpAberto);
  const botao = $('#rede-ip-salvar');
  botao.disabled = true;
  try {
    const novo = await api('/api/rede/ips', { corpo: pedido });
    $('#rede-ip-dialogo').close();
    redeIpAberto = null;
    aplicarRede(novo);
    aviso(`${pedido.nome.trim()} salvo.`);
  } catch (e) {
    $('#rede-ip-erro').textContent = e.message;
    $('#rede-ip-erro').hidden = false;
  } finally { botao.disabled = false; }
});

$('#rede-ip-remover').addEventListener('click', async () => {
  const c = cadastro(redeIpAberto);
  if (!c) return;
  const ok = await confirmar({ titulo: `Remover ${ipTxt(c.ip)} (${c.nome}) do cadastro?`, botao: 'Remover', perigo: true,
    corpo: '<p>Só tira do plano do painel: nada muda no aparelho nem no roteador.</p>' });
  if (!ok) return;
  try {
    const novo = await api('/api/rede/ips', { corpo: { acao: 'remover', ip: ipTxt(c.ip) } });
    $('#rede-ip-dialogo').close();
    redeIpAberto = null;
    aplicarRede(novo);
    aviso(`${c.nome} removido do cadastro.`);
  } catch (e) {
    // Diálogo continua aberto: o erro fica nele.
    $('#rede-ip-erro').textContent = e.message;
    $('#rede-ip-erro').hidden = false;
  }
});

$('#rede-ip-dialogo').addEventListener('close', () => { redeIpAberto = null; });

// ---------- faixas ----------
function abrirFaixas() {
  $('#rede-faixa-cor').innerHTML = rede.cores.map((c) => `<option value="${c}">${c}</option>`).join('');
  editarFaixa(null);
  desenharFaixasDialogo();
  $('#rede-faixas-dialogo').showModal();
}

function desenharFaixasDialogo() {
  $('#rede-faixas-lista').innerHTML = `<table class="tabela rede-faixas-tabela"><thead><tr><th></th><th>Faixa</th><th>Endereços</th><th>Tipo</th><th class="num">Em uso</th><th></th></tr></thead><tbody>
    ${rede.faixas.map((f) => `<tr class="${redeFaixaEditando === f.id ? 'rede-editando' : ''}"><td>${swatch(f)}</td><td><strong>${esc(f.nome)}</strong>${f.para_pcs ? ' <span class="selo ok">IP dos PCs</span>' : ''}${f.obs ? `<div class="suave rede-sub">${esc(f.obs)}</div>` : ''}</td>
      <td class="rede-mono">${esc(intervalo(f))}</td><td>${esc(rede.tipos_faixa[f.tipo] || f.tipo)}</td><td class="num">${f.em_uso}/${f.tamanho}</td>
      <td><button type="button" class="btn pequeno" data-rede-faixa="${f.id}">Editar</button></td></tr>`).join('')}
    </tbody></table>`;
}

function editarFaixa(id) {
  const f = rede.faixas.find((x) => x.id === id) || null;
  redeFaixaEditando = f ? f.id : null;
  const form = $('#rede-faixa-form');
  form.reset();
  $('#rede-faixa-erro').hidden = true;
  if (f) {
    form.elements.inicio.value = f.inicio - rede.rede.base;
    form.elements.fim.value = f.fim - rede.rede.base;
    form.elements.tipo.value = f.tipo;
    form.elements.cor.value = f.cor;
    form.elements.nome.value = f.nome;
    form.elements.obs.value = f.obs;
    form.elements.para_pcs.checked = !!f.para_pcs;
  }
  $('#rede-faixa-form-titulo').textContent = f ? `Editar "${f.nome}"` : 'Nova faixa';
  $('#rede-faixa-remover').hidden = !f;
  desenharFaixasDialogo();
}

$('#rede-faixa-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const pedido = { acao: 'salvar', id: redeFaixaEditando };
  ['inicio', 'fim', 'tipo', 'cor', 'nome', 'obs'].forEach((k) => { pedido[k] = form.elements[k].value; });
  pedido.para_pcs = form.elements.para_pcs.checked;
  // Duplo clique em "Salvar faixa" numa faixa nova criaria duas faixas iguais.
  const botao = $('#rede-faixa-salvar');
  if (botao.disabled) return;
  botao.disabled = true;
  try {
    const novo = await api('/api/rede/faixas', { corpo: pedido });
    aplicarRede(novo);
    editarFaixa(null);
    aviso('Faixa salva.');
  } catch (e) {
    $('#rede-faixa-erro').textContent = e.message;
    $('#rede-faixa-erro').hidden = false;
  } finally { botao.disabled = false; }
});

$('#rede-faixa-nova').addEventListener('click', () => editarFaixa(null));
$('#rede-faixa-remover').addEventListener('click', async () => {
  const f = rede.faixas.find((x) => x.id === redeFaixaEditando);
  if (!f) return;
  const ok = await confirmar({ titulo: `Remover a faixa "${f.nome}"?`, botao: 'Remover', perigo: true,
    corpo: '<p>Os IPs cadastrados nela continuam, mas passam a aparecer como "fora das faixas".</p>' });
  if (!ok) return;
  try {
    const novo = await api('/api/rede/faixas', { corpo: { acao: 'remover', id: f.id } });
    aplicarRede(novo);
    editarFaixa(null);
    aviso('Faixa removida.');
  } catch (e) {
    $('#rede-faixa-erro').textContent = e.message;
    $('#rede-faixa-erro').hidden = false;
  }
});
$('#rede-faixas-lista').addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-rede-faixa]');
  if (b) editarFaixa(Number(b.dataset.redeFaixa));
});

// ---------- eventos da aba ----------
$$('[data-fechar-dialogo]').forEach((b) => b.addEventListener('click', () => b.closest('dialog').close()));

let redePedindoVarredura = false;
async function varrerRede() {
  // O botão só fica desabilitado quando o estado da rede diz "varrendo": até lá, o 2º clique não pede de novo.
  if (redePedindoVarredura) return;
  redePedindoVarredura = true;
  const botao = $('[data-rede="varrer"]');
  botao.disabled = true;
  try {
    await api('/api/rede/varrer', { corpo: {} });
    aviso('Varredura iniciada: leva cerca de 1 minuto.');
    redeVarrendoAntes = true;
    if (rede) rede.varrendo = true;
  } catch (e) { aviso(e.message, true); } finally {
    redePedindoVarredura = false;
    if (rede) desenharRede(); else botao.disabled = false;
  }
}

$('#aba-rede').addEventListener('click', (ev) => {
  const acao = ev.target.closest('[data-rede]');
  if (acao) {
    const a = acao.dataset.rede;
    if (a === 'varrer') varrerRede();
    else if (a === 'faixas') abrirFaixas();
    else if (a === 'novo') abrirIp(null);
    return;
  }
  const cad = ev.target.closest('[data-rede-cadastrar]');
  if (cad && inv) {
    const a = apNoIp(Number(cad.dataset.redeCadastrar));
    if (a && !a.cadastrado) cadastrarAparelho(a.chave); else abrirCadastroVisto(Number(cad.dataset.redeCadastrar));
    return;
  }
  const novoEm = ev.target.closest('[data-rede-novo-em]');
  if (novoEm) { abrirIp(null, { ip: Number(novoEm.dataset.redeNovoEm) }); return; }
  const verFaixa = ev.target.closest('[data-rede-ver-faixa]');
  if (verFaixa) { apVerFaixa(verFaixa.dataset.redeVerFaixa === '' ? null : Number(verFaixa.dataset.redeVerFaixa), 'sem-cadastro'); return; }
  const alvo = ev.target.closest('[data-rede-ip]');
  if (alvo && rede && inv) abrirPorIp(Number(alvo.dataset.redeIp));
});

// Atualiza a cada 15 s com a aba aberta; a cada 2 s enquanto a varredura roda.
setInterval(() => {
  if (document.hidden || abaAtual !== 'rede' || campoAberto()) return;
  if (rede && rede.varrendo) umaPorVez('rede', carregarRede);
}, 2000);
setInterval(() => {
  if (document.hidden || abaAtual !== 'rede' || campoAberto() || (rede && rede.varrendo)) return;
  if (!$('#rede-ip-dialogo').open && !$('#rede-faixas-dialogo').open) umaPorVez('rede', carregarRede);
}, 18000);

// Fora da aba: o contador de "Precisa de atenção" a cada 2 min (muda com a varredura), sem o resto da aba.
async function contarRedeFora() {
  try {
    const r = await api('/api/rede');
    if (abaAtual === 'rede') return; // a aba abriu no meio: ela mesma desenha
    rede = r;
    desenharContadorRede();
  } catch (e) { /* o contador fica como estava; a aba mostra o erro quando abrir */ }
}
const contarRedeSeFora = () => {
  if (!document.hidden && abaAtual !== 'rede' && !document.body.classList.contains('modo-campo')) umaPorVez('rede', contarRedeFora);
};
setInterval(contarRedeSeFora, 120000);
setTimeout(contarRedeSeFora, 4000);
