'use strict';
// Inventário de PCs por sala (rede_inventario.py): "Cadastrar PCs" no modo em campo (#campo/pcs, #campo/pcs/<sala>,
// #campo/pc/<id>, #campo/pc/novo) e as salas (diálogo da aba Rede). A lista de PCs da aba Rede fica em painel-aparelhos.js.
// Usa esc/$/$$/aviso/confirmar/dataHora/desde/trocarHtml do painel.js, pode() do painel-operacao.js e
// apiMig/ipT/octT/campoAberto/campoTela/abasCampo/sairCampo do painel-campo.js. O servidor confere perfil, versão,
// sala, MAC e o IP reservado; aqui só se ajuda a preencher.

let inv = null;
let invErro = null;      // falha da última leitura (Wi-Fi caiu): a tela avisa que os dados podem estar velhos
let invLidoEm = null;
let invSeq = 0;
let invRota = { tela: 'salas' };
let invForm = null;      // cadastro aberto (cópia editável: o redesenho de 10 s não apaga o que foi digitado)
let invBusca = '';
let invResultados = [];
let invSalvando = false;
let invRetorno = null;   // para onde voltar depois de salvar: 'rede' (veio da aba Rede) ou um #campo/…
let invRedesenhar = false;
let invSalaEditando = null;

const INV_TIPOS = ['pc', 'notebook', 'outro', 'impressora'];
const invSala = (id) => (inv && id != null ? inv.salas.find((s) => s.id === id) : null) || null;
const invDisp = (id) => (inv && id != null ? inv.dispositivos.find((d) => d.id === id) : null) || null;
const invImpressoras = () => inv.dispositivos.filter((d) => d.tipo === 'impressora');
const invPcs = () => inv.dispositivos.filter((d) => d.tipo === 'pc' || d.tipo === 'notebook');
const invTelaAberta = () => campoAberto() && campoTela === 'inv';
const chaveNome = (s) => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
const macAleatorio = (mac) => {
  const h = String(mac || '').toLowerCase().replace(/[^0-9a-f]/g, '');
  return h.length === 12 && (parseInt(h[1], 16) & 2) === 2;
};
const naFaixaPcs = (n) => n != null && inv.faixas_pcs.some((f) => f.inicio <= n && n <= f.fim);
// Bloco de IPs por sala: o PC recebe do bloco da sala dele; bloco cheio (ou sala sem bloco) -> a sobra da faixa de PCs.
const temBloco = (s) => !!s && s.ip_inicio != null && s.ip_fim != null;
const blocoDeOutra = (n, sala) => inv.salas.find((s) => s.id !== sala && temBloco(s) && s.ip_inicio <= n && n <= s.ip_fim) || null;
const permitidoNaSala = (n, sala) => naFaixaPcs(n) && !blocoDeOutra(n, sala);
const sugeridoDaSala = (sala) => { const s = invSala(sala); return s ? s.ip_sugerido : inv.ip_sugerido; };
const noBloco = (n, sala) => { const s = invSala(sala); return temBloco(s) && n != null && s.ip_inicio <= n && n <= s.ip_fim; };
function textoPermitidos(sala) {
  const s = invSala(sala);
  const partes = [];
  if (temBloco(s) && s.bloco_tamanho) partes.push(`do bloco de ${s.nome} (${s.bloco_texto})`);
  if (inv.sobra.tamanho) partes.push(`da sobra (${inv.sobra.texto})`);
  return partes.join(' ou ') || `da faixa de PCs (${faixasTexto()})`;
}
function textoBloco(s) {
  if (!temBloco(s) || !s.bloco_tamanho) return 'sem bloco de IPs: usa a sobra';
  return `IPs ${s.bloco_texto} · ${s.bloco_livres ? `${s.bloco_livres} livre${s.bloco_livres === 1 ? '' : 's'}` : 'bloco cheio, usa a sobra'}`;
}
const invHora = (d) => (d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
const macCurto = (mac) => (mac ? `…${mac.slice(-5)}` : '');

// ---------- dados ----------
async function carregarInv() {
  const n = ++invSeq;
  try {
    const d = await apiMig('/api/rede/inventario');
    if (n !== invSeq) return;
    inv = d;
    invErro = null;
    invLidoEm = new Date();
  } catch (e) {
    if (n !== invSeq) return;
    invErro = e.status >= 500 && !(e.dados || {}).erro ? `O painel não respondeu (erro ${e.status}).` : e.message;
  }
  desenharInv();
}

function aceitarInv(d) {
  invSeq++; // descarta leitura que começou antes da gravação
  inv = d;
  invErro = null;
  invLidoEm = new Date();
}

function desenharInv() {
  if (invTelaAberta()) desenharInvCampo();
}

// ---------- rotas ----------
function lerRotaInv() {
  const h = location.hash;
  let m;
  if ((m = h.match(/^#campo\/pc\/(\d+)$/))) return { tela: 'form', id: Number(m[1]) };
  if (h === '#campo/pc/novo') return { tela: 'form', id: null };
  if (h === '#campo/pcs/novos') return { tela: 'novos' };
  if (h === '#campo/pcs/sem-sala') return { tela: 'sala', sala: null };
  if ((m = h.match(/^#campo\/pcs\/(\d+)$/))) return { tela: 'sala', sala: Number(m[1]) };
  return { tela: 'salas' };
}

// Chamada por rotaCampo (painel-campo.js) quando o endereço é #campo/pcs… ou #campo/pc/…
function rotaInventario(mudou) {
  const antes = invRota;
  invRota = lerRotaInv();
  if (invRota.tela === 'form') {
    if (invRota.id != null && (!invForm || invForm.id !== invRota.id)) invForm = null; // montado quando os dados chegam
    if (invRota.id == null && (!invForm || invForm.id != null)) invForm = inv ? formNovo({}) : null;
  }
  if (invRota.tela === 'sala' && (antes.tela !== 'sala' || antes.sala !== invRota.sala)) invBusca = '';
  desenharInvCampo();
  carregarInv();
  if (mudou) window.scrollTo(0, 0);
}

function irInv(hash) {
  invRetorno = location.hash;
  location.hash = hash;
}

function voltarDoForm() {
  const sala = invForm ? invForm.sala : null;
  invForm = null;
  if (invRetorno === 'rede') { invRetorno = null; sairCampo(); return; }
  location.hash = invRetorno && /^#campo\/pcs/.test(invRetorno) ? invRetorno : sala != null ? `#campo/pcs/${sala}` : '#campo/pcs';
}

// ---------- formulário (cópia editável) ----------
function formNovo(b) {
  const sala = b.sala !== undefined ? b.sala : (invRota.sala ?? null);
  const nome = b.nome || '';
  const sugeridas = (inv && inv.anotados_migracao[chaveNome(nome)]) || [];
  return { id: null, versao: null, tipo: 'pc', nome, mac: b.mac || '', sala, responsavel: '', conexao: b.conexao || '',
    ip_atual: b.ip_atual ?? null, ip_planejado: null, ip_proposto: null, ip_manual: '', obs: '',
    impressoras: new Set(sugeridas), sugeridas: sugeridas.length > 0, visto: b.visto || null, sujo: false, aviso_ip: '' };
}

function formDe(d) {
  return { id: d.id, versao: d.versao, tipo: d.tipo, nome: d.nome, mac: d.mac, sala: d.sala, responsavel: d.responsavel,
    conexao: d.conexao, ip_atual: d.ip_atual, ip_planejado: d.ip_planejado, ip_proposto: null, ip_manual: '', obs: d.obs,
    impressoras: new Set(d.impressoras), sugeridas: false, visto: d.visto, sujo: false, aviso_ip: '' };
}

// IP que vai ser reservado ao salvar: o já planejado (enquanto o PC não muda para uma sala de cujo bloco ele não é);
// senão o atual, se já está no bloco da sala ou na sobra e não é de outro; senão o recomendado pelo servidor para a
// sala (ou o que veio no 409, se outra pessoa reservou o mostrado antes). O servidor aplica a mesma regra.
function ipProposto(f) {
  if (f.ip_proposto != null) return f.ip_proposto; // sugestão nova de um 409 vale mais que a reserva antiga
  const salvo = f.id != null ? invDisp(f.id) : null;
  if (f.ip_planejado != null && ((salvo && salvo.sala === f.sala) || permitidoNaSala(f.ip_planejado, f.sala))) return f.ip_planejado;
  const deOutro = (n) => inv.dispositivos.some((d) => d.id !== f.id && (d.ip_planejado === n || d.ip_atual === n));
  if (permitidoNaSala(f.ip_atual, f.sala) && !deOutro(f.ip_atual)) return f.ip_atual;
  return sugeridoDaSala(f.sala);
}

// ---------- modo em campo ----------
function desenharInvCampo() {
  if (!invTelaAberta()) return;
  const corpo = $('#campo-corpo');
  const foco = document.activeElement;
  if (corpo.contains(foco) && foco.matches('input:not([type=checkbox]):not([type=radio]), textarea, select')) {
    invRedesenhar = true; // não apaga o que a pessoa está digitando; redesenha ao sair do campo
    return;
  }
  invRedesenhar = false;
  if (!inv) {
    trocarHtml(corpo, invErro
      ? `${topoInv(null)}<div class="caixa erro">Não deu para carregar: ${esc(invErro)}</div><button class="btn campo-btn" data-inv="recarregar">Tentar de novo</button>`
      : `${topoInv(null)}<p class="suave">Carregando…</p>`);
    return;
  }
  let html;
  if (invRota.tela === 'form') {
    if (!invForm && invRota.id == null) invForm = formNovo({});
    if (!invForm) {
      const d = invDisp(invRota.id);
      if (d) invForm = formDe(d);
    }
    html = invForm ? htmlFormInv() : `${topoInv('#campo/pcs')}<div class="caixa alerta">Este aparelho não está mais no inventário (alguém pode ter removido).</div>`;
  } else if (invRota.tela === 'sala') {
    html = invRota.sala != null && !invSala(invRota.sala)
      ? `${topoInv('#campo/pcs')}<div class="caixa alerta">Sala não encontrada (alguém pode ter removido).</div>`
      : htmlSalaInv();
  } else if (invRota.tela === 'novos') {
    html = htmlNovosInv();
  } else {
    html = htmlSalasInv();
  }
  trocarHtml(corpo, html);
  $$('#campo-corpo [data-pct]').forEach((el) => { el.style.width = `${el.dataset.pct}%`; });
  if (invRota.tela === 'sala') desenharResultadosInv();
}

function topoInv(voltar, rotulo = '← Salas') {
  return `<div class="campo-topo">${voltar ? `<button class="btn campo-voltar" data-inv-ir="${esc(voltar)}">${esc(rotulo)}</button>` : abasCampo('inv')}
    <button class="btn pequeno fantasma" data-campo="sair">Painel completo</button></div>
    ${invErro && inv ? `<div class="caixa alerta campo-offline" role="status">${esc(invErro)} Dados de ${esc(invHora(invLidoEm))}.</div>` : ''}`;
}

function barraDono(s) {
  const pct = s.total ? Math.round((s.com_dono / s.total) * 100) : 0;
  return `<div class="campo-barra" role="progressbar" aria-valuemin="0" aria-valuemax="${s.total}" aria-valuenow="${s.com_dono}" aria-label="PCs com dono"><span data-pct="${pct}"></span></div>`;
}

function impressorasDaSala(sid) {
  return invImpressoras().filter((d) => d.sala === sid).map((d) => d.nome);
}

function htmlSalasInv() {
  const pcs = invPcs();
  const semSala = pcs.filter((d) => d.sala == null);
  const novos = inv.alertas.pcs_sem_cadastro.length;
  const andares = [];
  inv.salas.forEach((s) => {
    let g = andares.find((a) => a.andar === (s.andar || ''));
    if (!g) { g = { andar: s.andar || '', salas: [] }; andares.push(g); }
    g.salas.push(s);
  });
  const itemSala = (s) => {
    const imps = impressorasDaSala(s.id);
    return `<li><button class="campo-item inv-sala-item${s.total && s.com_dono === s.total ? ' est-verificado' : s.total ? ' est-andamento' : ''}" data-inv-ir="#campo/pcs/${s.id}">
      <span class="campo-item-topo"><strong>${esc(s.nome)}</strong><span class="suave">${s.total ? `${s.com_dono} de ${s.total} PCs com dono` : 'nenhum PC ainda'}</span></span>
      ${s.total ? barraDono(s) : ''}
      <span class="suave rede-mono inv-bloco">${esc(textoBloco(s))}</span>
      ${imps.length ? `<span class="suave">Impressora${imps.length > 1 ? 's' : ''}: ${esc(imps.join(', '))}</span>` : ''}</button></li>`;
  };
  const total = pcs.length;
  const dono = pcs.filter((d) => d.responsavel).length;
  return `${topoInv(null)}
    <div class="campo-progresso">
      <div><strong class="campo-progresso-num">${dono} de ${total}</strong> PCs com dono</div>
      <div class="suave">${esc(`${inv.livres} IP${inv.livres === 1 ? '' : 's'} livre${inv.livres === 1 ? '' : 's'} na faixa de PCs (${faixasTexto()})`)}${inv.sobra.tamanho ? ` · ${esc(`sobra ${inv.sobra.texto}: ${inv.sobra.livres} livre${inv.sobra.livres === 1 ? '' : 's'}`)}` : ''}</div>
    </div>
    ${novos ? `<a class="caixa alerta inv-alerta-link" href="#campo/pcs/novos"><strong>${novos} PC${novos > 1 ? 's' : ''} visto${novos > 1 ? 's' : ''} na rede sem cadastro</strong><span>Ver e cadastrar →</span></a>` : ''}
    ${andares.map((g) => `<h2 class="inv-andar">${esc(g.andar || 'Sem andar')}</h2><ul class="campo-itens">${g.salas.map(itemSala).join('')}</ul>`).join('')}
    ${semSala.length ? `<h2 class="inv-andar">Sem sala</h2><ul class="campo-itens"><li><button class="campo-item est-problema" data-inv-ir="#campo/pcs/sem-sala">
      <span class="campo-item-topo"><strong>${semSala.length} aparelho${semSala.length > 1 ? 's' : ''} sem sala</strong></span><span class="suave">Abra e escolha a sala de cada um.</span></button></li></ul>` : ''}
    <p class="campo-rodape suave">Atualizado às ${esc(invHora(invLidoEm))}. Toda ação fica na auditoria com o seu login.</p>`;
}

function faixasTexto() {
  return inv.faixas_pcs.map((f) => `${octT(f.inicio)}–${octT(f.fim)}`).join(' e ') || 'nenhuma faixa marcada';
}

function linhaPc(d) {
  const ip = d.ip_planejado != null
    ? `${d.ip_atual != null && d.ip_atual !== d.ip_planejado ? `${octT(d.ip_atual)} → ` : ''}<strong>${esc(octT(d.ip_planejado))}</strong>`
    : d.ip_atual != null ? esc(octT(d.ip_atual)) : '<span class="suave">sem IP</span>';
  const imps = d.impressoras.map((i) => (invDisp(i) || {}).nome).filter(Boolean);
  return `<li><button class="campo-item${d.responsavel ? ' est-verificado' : ' est-andamento'}" data-inv-ir="#campo/pc/${d.id}">
    <span class="campo-item-topo"><strong>${esc(d.nome)}</strong><span class="rede-mono inv-ip-lista">${ip}</span></span>
    <span>${d.responsavel ? esc(d.responsavel) : '<span class="c-alerta">sem dono</span>'}${d.tipo === 'notebook' ? ' · <span class="suave">notebook</span>' : ''}${d.conexao ? ` · <span class="suave">${esc(inv.conexoes[d.conexao])}</span>` : ''}</span>
    <span class="suave">${imps.length ? `Imprime em: ${esc(imps.join(', '))}` : 'Nenhuma impressora marcada'}</span></button></li>`;
}

function htmlSalaInv() {
  const s = invSala(invRota.sala);
  const pcs = invPcs().filter((d) => d.sala === invRota.sala);
  const outros = inv.dispositivos.filter((d) => d.sala === invRota.sala && d.tipo === 'outro');
  const imps = invRota.sala != null ? impressorasDaSala(invRota.sala) : [];
  const com = pcs.filter((d) => d.responsavel).length;
  return `${topoInv('#campo/pcs')}
    <div class="campo-cabeca"><h1 class="campo-nome">${esc(s ? s.nome : 'Sem sala')}</h1>${s && s.andar ? `<span class="selo">${esc(s.andar)}</span>` : ''}</div>
    ${s ? `<div class="campo-progresso"><div><strong class="campo-progresso-num">${com} de ${pcs.length}</strong> PCs com dono</div>${pcs.length ? barraDono({ total: pcs.length, com_dono: com }) : ''}
      <div class="suave rede-mono inv-bloco">${esc(textoBloco(s))}${temBloco(s) && s.ip_sugerido != null ? ` · próximo ${esc(octT(s.ip_sugerido))}` : ''}</div>
      ${imps.length ? `<div class="suave">Impressora${imps.length > 1 ? 's' : ''} da sala: ${esc(imps.join(', '))}</div>` : ''}</div>` : ''}
    ${s && pode('operador') ? `<section class="campo-bloco inv-busca-bloco"><h2>Achar o PC</h2>
      <label class="inv-busca-rotulo" for="inv-busca">Parte do nome do Windows ou do IP</label>
      <input id="inv-busca" class="inv-busca" type="search" value="${esc(invBusca)}" placeholder="ex.: MARINA ou 58" autocomplete="off" autocapitalize="characters" spellcheck="false" enterkeyhint="search">
      <div id="inv-resultados" class="inv-resultados" aria-live="polite"></div></section>` : ''}
    <h2 class="inv-andar">PCs ${s ? 'desta sala' : 'sem sala'} (${pcs.length})</h2>
    ${pcs.length ? `<ul class="campo-itens">${pcs.map(linhaPc).join('')}</ul>` : '<p class="vazio">Nenhum PC cadastrado aqui ainda. Use a busca acima.</p>'}
    ${outros.length ? `<h2 class="inv-andar">Outros aparelhos (${outros.length})</h2><ul class="campo-itens">${outros.map(linhaPc).join('')}</ul>` : ''}`;
}

function htmlNovosInv() {
  const lista = inv.alertas.pcs_sem_cadastro;
  return `${topoInv('#campo/pcs')}
    <div class="campo-cabeca"><h1 class="campo-nome">Vistos sem cadastro</h1></div>
    <p class="suave">PCs que a varredura do servidor viu nos últimos 7 dias e ainda não estão no inventário. Toque para cadastrar; a sala você escolhe no cadastro.</p>
    ${lista.length ? `<ul class="campo-itens">${lista.map((v, i) => `<li>${botaoVisto(v, `data-inv-novo="${i}"`)}</li>`).join('')}</ul>` : '<p class="vazio">Nenhum. Todos os PCs vistos estão cadastrados.</p>'}`;
}

function botaoVisto(v, attr) {
  const d = v.dispositivo != null ? invDisp(v.dispositivo) : null;
  const sala = d ? invSala(d.sala) : null;
  const info = [v.mac ? `MAC ${macCurto(v.mac)}` : 'MAC não legível daqui', v.ultimo ? `visto há ${desde(v.ultimo)}` : ''].filter(Boolean).join(' · ');
  return `<button class="campo-item inv-res" ${attr}>
    <span class="campo-item-topo"><strong>${v.nome ? esc(v.nome) : '<span class="suave">sem nome</span>'}</strong><span class="rede-mono inv-ip-lista">${v.ip != null ? esc(octT(v.ip)) : ''}</span></span>
    <span class="suave">${esc(info)}</span>
    ${d ? `<span class="selo info">já cadastrado${sala ? ` em ${esc(sala.nome)}` : ''}: abrir</span>` : ''}
    ${v.aleatorio ? '<span class="selo alerta">MAC aleatório</span>' : ''}</button>`;
}

// Busca no navegador: vistos pela varredura (nome do Windows, IP, MAC) e PCs já cadastrados.
function buscarInv(texto) {
  const t = chaveNome(texto).replace(/^\./, '');
  if (!t) return [];
  const soNum = /^\d{1,3}$/.test(t);
  const hex = t.replace(/[^0-9a-f]/g, '');
  const bateIp = (n) => n != null && (soNum ? String(n & 255).startsWith(t) : ipT(n).includes(t));
  const bate = (nome, ip, mac) => (nome && chaveNome(nome).includes(t)) || bateIp(ip)
    || (hex.length >= 4 && mac && mac.replace(/:/g, '').includes(hex));
  const res = [];
  const ja = new Set();
  inv.vistos.forEach((v) => {
    if (v.impressora || !bate(v.nome, v.ip, v.mac)) return;
    const k = v.mac || `ip${v.ip}`;
    if (ja.has(k) || (v.dispositivo != null && ja.has(`d${v.dispositivo}`))) return;
    ja.add(k);
    if (v.dispositivo != null) ja.add(`d${v.dispositivo}`);
    res.push({ v });
  });
  inv.dispositivos.forEach((d) => {
    if (d.tipo === 'impressora' || ja.has(`d${d.id}`) || !bate(d.nome, d.ip_atual, d.mac)) return;
    res.push({ v: { nome: d.nome, ip: d.ip_atual, mac: d.mac, ultimo: d.visto && d.visto.quando, dispositivo: d.id, aleatorio: d.mac_aleatorio } });
  });
  return res.slice(0, 20);
}

function desenharResultadosInv() {
  const alvo = $('#inv-resultados');
  if (!alvo) return;
  const texto = invBusca.trim();
  invResultados = buscarInv(texto);
  const exato = invResultados.some((r) => chaveNome(r.v.nome) === chaveNome(texto));
  trocarHtml(alvo, !texto
    ? '<p class="suave inv-dica">A lista vem da varredura do servidor (últimos 30 dias). PC desligado ou atrás da ponte de rede pode não aparecer: cadastre pelo nome.</p>'
    : `${invResultados.length ? `<ul class="campo-itens">${invResultados.map((r, i) => `<li>${botaoVisto(r.v, `data-inv-res="${i}"`)}</li>`).join('')}</ul>`
      : '<p class="suave inv-dica">Nada encontrado na rede com esse nome ou IP.</p>'}
      ${exato ? '' : `<button class="btn campo-btn" data-inv="pelo-nome">Não achei: cadastrar "${esc(texto.toUpperCase())}" pelo nome</button>`}`);
}

function abrirVisto(v, sala) {
  if (v.dispositivo != null) { irInv(`#campo/pc/${v.dispositivo}`); return; }
  invForm = formNovo({ nome: v.nome || '', mac: v.mac || '', ip_atual: v.ip, sala,
    visto: v.ip != null ? { ip: v.ip, quando: v.ultimo, mac: v.mac } : null });
  irInv('#campo/pc/novo');
}

// ---------- tela do cadastro ----------
function chipsInv(nome, valores, atual, rotulos) {
  return `<div class="campo-modo inv-chips-${valores.length}" role="group" aria-label="${esc(nome)}">${valores.map((v) => `<button type="button" class="chip${atual === v ? ' ativo' : ''}" data-inv-chip="${esc(nome)}" data-valor="${esc(v)}" aria-pressed="${atual === v}">${esc(rotulos[v])}</button>`).join('')}</div>`;
}

function htmlFormInv() {
  const f = invForm;
  const d = f.id != null ? invDisp(f.id) : null;
  const op = pode('operador');
  const voltar = invRetorno && /^#campo\/pcs/.test(invRetorno) ? invRetorno : f.sala != null ? `#campo/pcs/${f.sala}` : '#campo/pcs';
  const outro = d && d.versao !== f.versao;
  const salas = `<option value="">Escolha a sala…</option>${inv.salas.map((s) => `<option value="${s.id}"${s.id === f.sala ? ' selected' : ''}>${esc(s.nome)}${s.andar ? ` · ${esc(s.andar)}` : ''}</option>`).join('')}`;
  const imps = invImpressoras().slice().sort((a, b) => (a.sala === f.sala ? 0 : 1) - (b.sala === f.sala ? 0 : 1) || a.nome.localeCompare(b.nome));
  const chipsImp = imps.length ? `<div class="chips inv-chips-imp" role="group" aria-label="Impressoras que usa">${imps.map((i) => {
    const on = f.impressoras.has(i.id);
    const sala = invSala(i.sala);
    return `<button type="button" class="chip inv-chip-imp${on ? ' ativo' : ''}" data-inv-imp="${i.id}" aria-pressed="${on}">${on ? '✓ ' : ''}${esc(i.nome)}${sala && i.sala !== f.sala && chaveNome(sala.nome) !== chaveNome(i.nome) ? `<small> · ${esc(sala.nome)}</small>` : ''}</button>`;
  }).join('')}</div>` : '<p class="suave">Nenhuma impressora no inventário ainda.</p>';
  let ip = '';
  if (f.tipo === 'pc') {
    const prop = ipProposto(f);
    const manual = f.ip_manual.trim();
    const reservado = f.ip_planejado != null && prop === f.ip_planejado && !manual;
    const titulo = reservado ? 'IP planejado' : 'IP recomendado';
    const sub = reservado ? 'Já reservado para este PC.' : 'Fica reservado para este PC ao salvar.';
    const sala = invSala(f.sala);
    const origem = prop == null || manual ? '' : noBloco(prop, f.sala) ? `Do bloco de ${sala.nome} (${sala.bloco_texto}).`
      : !sala ? 'Escolha a sala para receber um IP do bloco dela.'
        : temBloco(sala) && sala.bloco_tamanho ? (reservado ? 'Fora do bloco da sala: reservado antes.' : `Bloco de ${sala.nome} (${sala.bloco_texto}) cheio: IP da sobra.`)
          : `${sala.nome} não tem bloco de IPs: IP da sobra.`;
    ip = `<section class="campo-bloco"><h2>${titulo}</h2>
      ${f.aviso_ip ? `<div class="caixa alerta" role="alert">${esc(f.aviso_ip)}</div>` : ''}
      ${manual ? `<p>Você escolheu <strong class="rede-mono">${esc(manual)}</strong>. O servidor confere se está livre ao salvar.</p>`
        : prop != null ? `<div class="campo-valor inv-ip"><span class="campo-valor-rotulo">IP fixo</span><span class="campo-valor-num rede-mono">${esc(ipT(prop))}</span></div>${origem ? `<p class="inv-ip-origem">${esc(origem)}</p>` : ''}<p class="suave">${sub} O IP ainda não muda no PC: isso é feito na visita.</p>`
          : `<div class="caixa erro" role="alert">Não há IP livre ${esc(textoPermitidos(f.sala))}. Um admin precisa aumentar o bloco da sala em "Salas", liberar IPs ou marcar outra faixa em Editar faixas.</div>`}
      <details class="inv-ip-manual"${manual ? ' open' : ''}><summary>Usar outro IP</summary>
        <label>IP (só o final ou completo)<input data-inv-campo="ip_manual" value="${esc(f.ip_manual)}" inputmode="decimal" autocomplete="off" placeholder="ex.: 215" class="rede-mono"></label>
        <p class="suave">Use um IP ${esc(textoPermitidos(f.sala))}.</p></details></section>`;
  } else if (f.tipo === 'notebook') {
    ip = '<p class="suave inv-nota">Notebook não recebe IP fixo agora: fica para a próxima etapa (o .bat que alterna entre DHCP e IP fixo).</p>';
  }
  const conexaoDica = f.conexao === 'wifi'
    ? 'O IP fixo vai no adaptador Wi-Fi, e o Windows usa o mesmo IP em qualquer rede: só para PC que não sai da empresa. Desligue o "Endereço de hardware aleatório" antes de anotar o MAC.'
    : f.conexao === 'cabo' ? 'O IP fixo vai no adaptador Ethernet (cabo). Anote o MAC da placa de rede com fio.' : '';
  const visto = f.visto ? `visto em ${octT(f.visto.ip)}${f.visto.quando ? ` há ${desde(f.visto.quando)}` : ''}` : f.id == null ? 'cadastro pelo nome (não visto na rede)' : 'ainda não identificado pela varredura';
  return `${topoInv(voltar, '← Voltar')}
    <div class="campo-cabeca"><h1 class="campo-nome">${f.id == null ? 'Novo aparelho' : esc(d ? d.nome : f.nome)}</h1>${d && d.origem !== 'manual' ? `<span class="selo">${esc(inv.origens[d.origem] || d.origem)}</span>` : ''}</div>
    <p class="suave inv-visto">${esc(visto)}${f.ip_atual != null ? ` · IP atual ${esc(octT(f.ip_atual))}` : ''}</p>
    ${outro ? `<div class="caixa alerta" role="status">${esc(d.alterado_por || 'Outra pessoa')} alterou este aparelho ${esc(dataHora(d.alterado_em))}. ${f.sujo ? 'Ao salvar, você verá o conflito: confira antes.' : ''}</div>` : ''}
    <form id="inv-form" class="inv-form" novalidate autocomplete="off">
      <fieldset class="inv-campos"${op ? '' : ' disabled'}>
        <label>Nome do Windows<input data-inv-campo="nome" value="${esc(f.nome)}" maxlength="60" required autocapitalize="characters" spellcheck="false" placeholder="ex.: MARINA-FINANCEIRO"></label>
        <span class="inv-rotulo">Tipo</span>
        ${chipsInv('tipo', INV_TIPOS, f.tipo, inv.tipos)}
        <label>Sala<select data-inv-campo="sala">${salas}</select></label>
        ${f.tipo !== 'impressora' ? `<label>Responsável (só o nome)<input data-inv-campo="responsavel" value="${esc(f.responsavel)}" maxlength="60" autocapitalize="words" placeholder="ex.: Marina"></label>` : ''}
        <span class="inv-rotulo">Conexão</span>
        ${chipsInv('conexao', ['wifi', 'cabo'], f.conexao, inv.conexoes)}
        ${conexaoDica ? `<p class="suave inv-dica">${esc(conexaoDica)}</p>` : ''}
        <label>MAC<input data-inv-campo="mac" value="${esc(f.mac)}" maxlength="17" autocapitalize="none" spellcheck="false" class="rede-mono" placeholder="ex.: 00:1a:2b:3c:4d:5e"></label>
        ${macAleatorio(f.mac) ? `<div class="caixa alerta" role="status"><strong>MAC aleatório</strong><p>${f.conexao === 'cabo'
          ? 'Placa com fio quase nunca usa MAC aleatório: confira se este não é o MAC do Wi-Fi. No PC: ipconfig /all → "Endereço Físico" do adaptador Ethernet.'
          : 'Com ele o painel não reconhece o PC, e o Windows troca o endereço de novo. No PC: Configurações → Rede e Internet → Wi-Fi → Propriedades da rede da empresa → "Endereço de hardware aleatório": Desativado. Depois anote o MAC novo.'}</p></div>`
          : '<p class="suave inv-dica">No PC: Prompt de comando → <span class="rede-mono">ipconfig /all</span> → "Endereço Físico" do adaptador que está em uso.</p>'}
        ${f.tipo !== 'impressora' ? `<span class="inv-rotulo">Impressoras que usa</span>
          ${f.sugeridas ? '<p class="suave inv-dica">Pré-marcadas pela lista de PCs da migração de IPs: confira.</p>' : ''}
          ${chipsImp}` : ''}
      </fieldset>
      ${ip}
      <fieldset class="inv-campos"${op ? '' : ' disabled'}>
        <label>Observação<textarea data-inv-campo="obs" rows="2" maxlength="300">${esc(f.obs)}</textarea></label>
      </fieldset>
      ${op ? `<button class="btn campo-btn primario${invSalvando ? ' carregando' : ''}" data-inv="salvar"${invSalvando ? ' disabled' : ''}>${invSalvando ? 'Salvando…' : f.id == null ? 'Salvar no inventário' : 'Salvar'}</button>` : '<p class="suave">Seu perfil só permite ver.</p>'}
      ${d && pode('admin') ? '<button type="button" class="btn campo-btn perigo-texto" data-inv="remover">Remover do inventário</button>' : ''}
    </form>
    ${d ? `<p class="campo-rodape suave">Última alteração: ${esc(d.alterado_por || '')} · ${esc(dataHora(d.alterado_em))}</p>` : ''}`;
}

async function salvarInv(extra = {}) {
  const f = invForm;
  if (!f || invSalvando) return;
  if (!f.nome.trim()) { aviso('Informe o nome do Windows.', true); return; }
  if (f.tipo !== 'impressora' && f.sala == null) { aviso('Escolha a sala.', true); return; }
  const pedido = { tipo: f.tipo, nome: f.nome.trim(), mac: f.mac.trim(), sala: f.sala ?? '', responsavel: f.responsavel.trim(),
    conexao: f.conexao, obs: f.obs.trim(),
    impressoras: f.tipo === 'impressora' ? [] : [...f.impressoras], ...extra };
  if (f.tipo === 'pc') {
    const ip = f.ip_manual.trim() || ipProposto(f);
    if (ip != null) pedido.ip_planejado = ip;
  }
  // ip_atual só no cadastro novo: na edição o servidor mantém o que a varredura atualizou
  if (f.id != null) { pedido.id = f.id; pedido.versao = f.versao; } else { pedido.ip_atual = f.ip_atual ?? ''; }
  invSalvando = true;
  desenharInvCampo();
  let confirmarErro = null;
  try {
    const r = await apiMig('/api/rede/inventario/dispositivos', pedido);
    aceitarInv(r);
    aviso(r.mensagem);
    invSalvando = false;
    voltarDoForm();
    return;
  } catch (e) {
    if (e.status === 409 && e.dados && e.dados.ip_sugerido != null) {
      f.ip_proposto = e.dados.ip_sugerido; // outra pessoa reservou o IP mostrado: a tela mostra o novo antes de salvar
      f.ip_manual = '';
      f.aviso_ip = e.message;
      aviso('O IP mudou: confira e salve de novo.', true);
      carregarInv();
    } else if (e.status === 409 && e.dados && e.dados.confirmar) {
      confirmarErro = e;
    } else {
      aviso(e.message, true);
      if (e.status === 409) { // outra pessoa salvou antes: mostra o que ela gravou
        invForm = null;
        carregarInv();
      }
    }
  } finally {
    invSalvando = false;
    desenharInvCampo();
  }
  if (confirmarErro && confirmarErro.dados.confirmar.tipo === 'mac_aleatorio') {
    const ok = await confirmar({ titulo: 'Salvar com MAC aleatório?', botao: 'Salvar assim mesmo',
      corpo: `<p>${esc(confirmarErro.message)}</p><p>O melhor é desligar no PC e anotar o MAC novo. Se salvar assim, o PC fica marcado com MAC aleatório.</p>` });
    if (ok) salvarInv({ ...extra, aceitar_mac_aleatorio: true });
  } else if (confirmarErro) {
    aviso(confirmarErro.message, true);
  }
}

async function removerInv() {
  const f = invForm;
  const d = f ? invDisp(f.id) : null;
  if (!d) return;
  const ok = await confirmar({ titulo: `Remover ${d.nome} do inventário?`, botao: 'Remover', perigo: true,
    corpo: `<p>Some o aparelho e as impressoras ligadas a ele${d.ip_planejado != null ? `, e o IP ${esc(ipT(d.ip_planejado))} fica livre` : ''}. Nada muda no PC.</p>` });
  if (!ok) return;
  try {
    const r = await apiMig('/api/rede/inventario/dispositivos/remover', { id: d.id, versao: f.versao });
    aceitarInv(r);
    aviso(r.mensagem);
    voltarDoForm();
  } catch (e) {
    aviso(e.message, true);
    if (e.status === 409) { invForm = null; carregarInv(); }
  }
}

// ---------- eventos do modo em campo ----------
$('#campo').addEventListener('click', (ev) => {
  if (!invTelaAberta()) return;
  const ir = ev.target.closest('[data-inv-ir]');
  if (ir) { ev.preventDefault(); irInv(ir.dataset.invIr); return; }
  const res = ev.target.closest('[data-inv-res]');
  if (res) { const r = invResultados[Number(res.dataset.invRes)]; if (r) abrirVisto(r.v, invRota.sala); return; }
  const novo = ev.target.closest('[data-inv-novo]');
  if (novo) { const v = inv.alertas.pcs_sem_cadastro[Number(novo.dataset.invNovo)]; if (v) abrirVisto(v, null); return; }
  const chip = ev.target.closest('[data-inv-chip]');
  if (chip && invForm) {
    const campo = chip.dataset.invChip;
    const valor = chip.dataset.valor;
    invForm[campo] = campo === 'conexao' && invForm.conexao === valor ? '' : valor; // conexão: tocar de novo desmarca
    invForm.sujo = true;
    desenharInvCampo();
    return;
  }
  const imp = ev.target.closest('[data-inv-imp]');
  if (imp && invForm) {
    const id = Number(imp.dataset.invImp);
    if (invForm.impressoras.has(id)) invForm.impressoras.delete(id); else invForm.impressoras.add(id);
    invForm.sujo = true;
    invForm.sujoImp = true;
    invForm.sugeridas = false;
    desenharInvCampo();
    return;
  }
  const a = ev.target.closest('[data-inv]');
  if (!a) return;
  const acao = a.dataset.inv;
  if (acao === 'recarregar') carregarInv();
  else if (acao === 'pelo-nome') { invForm = formNovo({ nome: invBusca.trim().toUpperCase(), sala: invRota.sala }); irInv('#campo/pc/novo'); }
  else if (acao === 'salvar') { ev.preventDefault(); salvarInv(); }
  else if (acao === 'remover') removerInv();
});

$('#campo').addEventListener('input', (ev) => {
  if (!invTelaAberta()) return;
  const t = ev.target;
  if (t.id === 'inv-busca') { invBusca = t.value; desenharResultadosInv(); return; }
  if (t.dataset.invCampo && invForm) {
    const k = t.dataset.invCampo;
    invForm[k] = k === 'sala' ? (t.value === '' ? null : Number(t.value)) : t.value;
    invForm.sujo = true;
    invRedesenhar = true; // avisos (MAC aleatório, impressoras sugeridas) aparecem ao sair do campo
    if (k === 'nome' && invForm.id == null && !invForm.sujoImp) { // nome anotado na migração: pré-marca as impressoras
      const sug = inv.anotados_migracao[chaveNome(t.value)] || [];
      if (sug.length) { invForm.impressoras = new Set(sug); invForm.sugeridas = true; }
    }
    if (k === 'ip_manual') invForm.aviso_ip = '';
  }
});
$('#campo').addEventListener('change', (ev) => {
  if (invTelaAberta() && ev.target.dataset.invCampo === 'sala') {
    if (invForm) { invForm.ip_proposto = null; invForm.aviso_ip = ''; } // a sugestão do 409 era da sala anterior
    ev.target.blur();
    desenharInvCampo();
  }
});
$('#campo').addEventListener('submit', (ev) => {
  if (ev.target.id !== 'inv-form') return;
  ev.preventDefault();
  if (document.activeElement) document.activeElement.blur();
  salvarInv();
});
// Redesenho adiado ao sair de um campo: se o dedo/mouse ainda está apertado (tocou num chip ou botão), espera soltar,
// senão o DOM é trocado entre o mousedown e o click e o toque se perde.
let invApertado = false;
function redesenharDepoisDoCampo() {
  setTimeout(() => {
    if (!invApertado && invRedesenhar && invTelaAberta() && !$('#campo-corpo').contains(document.activeElement)) desenharInvCampo();
  }, 0);
}
$('#campo').addEventListener('focusout', redesenharDepoisDoCampo);
document.addEventListener('pointerdown', () => { invApertado = true; }, true);
document.addEventListener('pointerup', () => { invApertado = false; redesenharDepoisDoCampo(); }, true);
document.addEventListener('pointercancel', () => { invApertado = false; redesenharDepoisDoCampo(); }, true);
window.addEventListener('blur', () => { invApertado = false; }); // soltou fora da janela

$('#aba-rede').addEventListener('click', (ev) => {
  if (ev.target.closest('[data-inv="salas"]')) abrirSalasInv();
});

// ---------- salas (admin) ----------
function abrirSalasInv() {
  if (!inv) return;
  editarSalaInv(null);
  $('#inv-salas-dialogo').showModal();
}

function desenharSalasDialogo() {
  $('#inv-salas-lista').innerHTML = `<table class="tabela"><thead><tr><th>Sala</th><th>Andar</th><th>Bloco de IPs</th><th class="num">Aparelhos</th><th></th></tr></thead><tbody>
    ${inv.salas.map((s) => `<tr class="${invSalaEditando === s.id ? 'rede-editando' : ''}"><td><strong>${esc(s.nome)}</strong></td><td>${esc(s.andar || '')}</td>
      <td class="rede-mono">${temBloco(s) ? `${esc(octT(s.ip_inicio))}–${esc(octT(s.ip_fim))} <span class="suave">(${s.bloco_livres} livre${s.bloco_livres === 1 ? '' : 's'})</span>` : '<span class="suave">sem bloco</span>'}</td>
      <td class="num">${inv.dispositivos.filter((d) => d.sala === s.id).length}</td>
      <td><button type="button" class="btn pequeno" data-inv-sala="${s.id}">Editar</button></td></tr>`).join('')}</tbody></table>`;
}

function editarSalaInv(id) {
  const s = invSala(id);
  invSalaEditando = s ? s.id : null;
  const form = $('#inv-sala-form');
  form.reset();
  $('#inv-sala-erro').hidden = true;
  if (s) {
    form.elements.nome.value = s.nome;
    form.elements.andar.value = s.andar || '';
    form.elements.ordem.value = s.ordem ?? '';
    form.elements.ip_inicio.value = temBloco(s) ? s.ip_inicio % 256 : '';
    form.elements.ip_fim.value = temBloco(s) ? s.ip_fim % 256 : '';
  }
  $('#inv-sala-sobra').textContent = inv.sobra.tamanho ? `Sobra hoje (faixa de PCs fora dos blocos): ${inv.sobra.texto}.` : 'Sem sobra: toda a faixa de PCs está nos blocos.';
  $('#inv-sala-form-titulo').textContent = s ? `Editar "${s.nome}"` : 'Nova sala';
  $('#inv-sala-remover').hidden = !s;
  desenharSalasDialogo();
}

$('#inv-salas-lista').addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-inv-sala]');
  if (b) editarSalaInv(Number(b.dataset.invSala));
});
$('#inv-sala-nova').addEventListener('click', () => editarSalaInv(null));
$('#inv-sala-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const s = invSala(invSalaEditando);
  const pedido = { acao: 'salvar', nome: form.elements.nome.value.trim(), andar: form.elements.andar.value.trim(), ordem: form.elements.ordem.value.trim(),
    ip_inicio: form.elements.ip_inicio.value.trim(), ip_fim: form.elements.ip_fim.value.trim() };
  if (s) { pedido.id = s.id; pedido.versao = s.versao; }
  try {
    aceitarInv(await apiMig('/api/rede/inventario/salas', pedido));
    desenharInv();
    carregarRede();
    editarSalaInv(null);
    aviso('Sala salva.');
  } catch (e) {
    $('#inv-sala-erro').textContent = e.message;
    $('#inv-sala-erro').hidden = false;
    if (e.status === 409) carregarInv().then(() => editarSalaInv(invSalaEditando));
  }
});
$('#inv-sala-remover').addEventListener('click', async () => {
  const s = invSala(invSalaEditando);
  if (!s) return;
  const ok = await confirmar({ titulo: `Remover a sala "${s.nome}"?`, botao: 'Remover', perigo: true,
    corpo: '<p>Só dá para remover sala sem aparelhos.</p>' });
  if (!ok) return;
  try {
    aceitarInv(await apiMig('/api/rede/inventario/salas', { acao: 'remover', id: s.id, versao: s.versao }));
    desenharInv();
    carregarRede();
    editarSalaInv(null);
    aviso('Sala removida.');
  } catch (e) {
    $('#inv-sala-erro').textContent = e.message;
    $('#inv-sala-erro').hidden = false;
  }
});

// Atualiza a cada 10 s com "Cadastrar PCs" aberto (parado com diálogo aberto ou salvando) e ao voltar para a aba.
setInterval(() => {
  if (!document.hidden && invTelaAberta() && !$$('dialog[open]').length && !invSalvando) carregarInv();
}, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden && invTelaAberta()) carregarInv(); });

if (campoAberto() && campoTela === 'inv') rotaInventario(true);
