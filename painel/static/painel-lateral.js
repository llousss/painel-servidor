'use strict';
// Menu lateral: abre e fecha pelo botão ☰ ou puxando com o mouse/dedo, e cada pessoa arruma a ordem dos itens
// (salva na conta: POST /api/eu/menu, menu.py). As larguras e os três tamanhos de tela estão em painel-lateral.css.

const lateral = $('#lateral');
const listaMenu = $('#lateral .abas');
const bordaLateral = $('#lateral-borda');
const telaLarga = matchMedia('(min-width: 1200px)'); // aberto empurra o conteúdo; abaixo disso, passa por cima
let organizandoMenu = false;
let gestoMenu = null; // { id, x, y, item, tipo: null | 'puxar' | 'mover', ... }

// ---------- abrir e fechar ----------
const lateralAberta = () => (telaLarga.matches ? !document.body.classList.contains('menu-fechado') : document.body.classList.contains('menu-sobre'));

function sincronizarLateral() {
  const aberta = lateralAberta();
  lateral.classList.toggle('estreita', !aberta);
  $('#btn-lateral').setAttribute('aria-expanded', String(aberta));
  // Só com os ícones à vista o nome vai para a dica do mouse.
  $$('#lateral .aba').forEach((b) => { b.title = aberta ? '' : b.querySelector('.aba-nome').textContent; });
}

function definirLateral(abrir) {
  if (!abrir) {
    organizarMenu(false);
    if (lateral.contains(document.activeElement)) $('#btn-lateral').focus({ preventScroll: true });
  }
  if (telaLarga.matches) {
    document.body.classList.toggle('menu-fechado', !abrir);
    // Cookie e não localStorage: o servidor já desenha a página no estado certo, sem piscar.
    document.cookie = `painel_menu=${abrir ? 'aberto' : 'fechado'}; path=/; max-age=31536000; samesite=lax`;
  } else {
    document.body.classList.toggle('menu-sobre', abrir);
    $('#conteudo').inert = abrir;
  }
  sincronizarLateral();
}

// Esc (painel.js), depois das gavetas.
function fecharLateralNoEsc() {
  if (organizandoMenu) organizarMenu(false);
  else if (!telaLarga.matches && lateralAberta()) definirLateral(false);
}

$('#btn-lateral').addEventListener('click', () => definirLateral(!lateralAberta()));
$('#lateral-fundo').addEventListener('click', () => definirLateral(false));
telaLarga.addEventListener('change', () => {
  organizarMenu(false);
  if (document.body.classList.contains('menu-sobre')) {
    document.body.classList.remove('menu-sobre');
    $('#conteudo').inert = false;
  }
  sincronizarLateral();
});

// Chips do topo (boot, token): sem espaço ao lado das ações, vão para o começo do conteúdo.
const topoApertado = matchMedia('(max-width: 1180px)');
function posicionarChips() {
  if (topoApertado.matches) $('#conteudo').prepend($('.topo-chips'));
  else $('.topo-acoes').before($('.topo-chips'));
}
topoApertado.addEventListener('change', posicionarChips);

// ---------- ordem dos itens ----------
const itensMenu = () => $$('#lateral .aba');
const itensVisiveis = () => itensMenu().filter((b) => b.offsetParent !== null || b.getClientRects().length);
const ordemNaTela = () => itensMenu().map((b) => b.dataset.aba);
let ordemSalva = ordemNaTela();

function aplicarOrdem(ids) {
  if (ids.join() === ordemNaTela().join()) return;
  const foco = document.activeElement;
  ids.forEach((id) => listaMenu.append($(`#aba-botao-${CSS.escape(id)}`)));
  if (listaMenu.contains(foco)) foco.focus({ preventScroll: true });
}

// Um pedido por vez; mudou de novo no meio, vai só a última ordem. ordem null = padrão.
let gravandoOrdem = false;
let esperaTeclado = null; // setas seguidas viram um pedido só (cada pedido é uma linha na auditoria)
let ordemPendente; // undefined = nada a gravar
async function gravarOrdem(ordem, mensagem) {
  clearTimeout(esperaTeclado);
  esperaTeclado = null;
  ordemPendente = ordem;
  if (gravandoOrdem) return;
  gravandoOrdem = true;
  try {
    while (ordemPendente !== undefined) {
      const enviar = ordemPendente;
      ordemPendente = undefined;
      ordemSalva = (await api('/api/eu/menu', { corpo: { ordem: enviar } })).ordem;
    }
    // Mexeu de novo enquanto gravava (arraste ou setas): a tela está mais nova que a resposta.
    if (!gestoMenu && !esperaTeclado) aplicarOrdem(ordemSalva);
    if (mensagem) aviso(mensagem);
  } catch (e) {
    ordemPendente = undefined;
    if (!gestoMenu) aplicarOrdem(ordemSalva); // arrastando outro item: ao soltar, a ordem toda é gravada de novo
    aviso(`A ordem do menu não foi salva: ${e.message}`, true);
  } finally { gravandoOrdem = false; }
}

function organizarMenu(sim) {
  if (sim === organizandoMenu) return;
  organizandoMenu = sim;
  if (!sim && esperaTeclado) gravarOrdem(ordemNaTela());
  if (sim && !lateralAberta()) definirLateral(true);
  lateral.classList.toggle('organizando', sim);
  $('#lateral-dica').hidden = !sim;
  $('#lateral-padrao').hidden = !sim;
  const b = $('#lateral-organizar');
  b.setAttribute('aria-pressed', String(sim));
  b.querySelector('.aba-nome').textContent = sim ? 'Concluir' : 'Organizar menu';
  b.title = sim ? '' : 'Organizar menu';
}
$('#lateral-organizar').addEventListener('click', () => organizarMenu(!organizandoMenu));
$('#lateral-padrao').addEventListener('click', () => gravarOrdem(null, 'Menu de volta à ordem padrão.'));

// Põe o item antes de `antes` (null = no fim) e desliza os vizinhos para o lugar novo.
const semAnimacao = matchMedia('(prefers-reduced-motion: reduce)');
function porItem(item, antes) {
  const vizinhos = itensVisiveis().filter((b) => b !== item);
  const topos = vizinhos.map((b) => b.getBoundingClientRect().top);
  listaMenu.insertBefore(item, antes);
  if (semAnimacao.matches) return;
  vizinhos.forEach((b, i) => {
    const d = topos[i] - b.getBoundingClientRect().top;
    if (d) b.animate([{ transform: `translateY(${d}px)` }, { transform: 'none' }], { duration: 140, easing: 'ease-out' });
  });
}

// No teclado: ↑ e ↓ andam pelos itens; organizando, levam o item junto.
listaMenu.addEventListener('keydown', (ev) => {
  const passo = { ArrowUp: -1, ArrowDown: 1 }[ev.key];
  const item = ev.target.closest('.aba');
  if (!passo || !item || ev.ctrlKey || ev.altKey || ev.metaKey) return;
  ev.preventDefault();
  const visiveis = itensVisiveis();
  const vizinho = visiveis[visiveis.indexOf(item) + passo];
  if (!vizinho) return;
  if (!organizandoMenu) { vizinho.focus(); return; }
  porItem(item, passo < 0 ? vizinho : vizinho.nextSibling);
  item.focus();
  aviso(`${item.querySelector('.aba-nome').textContent}: posição ${itensVisiveis().indexOf(item) + 1} de ${visiveis.length}.`);
  clearTimeout(esperaTeclado);
  esperaTeclado = setTimeout(() => gravarOrdem(ordemNaTela()), 700);
});

// Organizando, o clique não troca de aba. Fora disso, escolher um item fecha o menu que está por cima da tela.
lateral.addEventListener('click', (ev) => {
  if (organizandoMenu && ev.target.closest('.aba')) { ev.stopPropagation(); ev.preventDefault(); }
}, true);
listaMenu.addEventListener('click', (ev) => {
  if (ev.target.closest('.aba') && !telaLarga.matches && lateralAberta()) definirLateral(false);
});

// ---------- gestos: puxar o menu (de lado) e arrastar um item (para cima e para baixo) ----------
const medidaMenu = (nome) => parseFloat(getComputedStyle(document.body).getPropertyValue(nome)) || 0;

function comecarGesto(ev) {
  if ((gestoMenu && gestoMenu.tipo) || ev.button !== 0 || !ev.isPrimary) return;
  const item = ev.target.closest('.aba');
  const alca = !!ev.target.closest('.aba-pega');
  gestoMenu = {
    id: ev.pointerId, x: ev.clientX, y: ev.clientY, item, tipo: null, alvo: ev.currentTarget,
    // No toque, arrastar o dedo sobre a lista rola a lista: mover, só pela alça.
    move: !!item && lateralAberta() && (alca || ev.pointerType === 'mouse'),
    soMove: !!item && organizandoMenu && (alca || ev.pointerType === 'mouse'),
  };
}
lateral.addEventListener('pointerdown', comecarGesto);
bordaLateral.addEventListener('pointerdown', comecarGesto);

function decidirGesto(g, dx, dy) {
  if (Math.max(Math.abs(dx), Math.abs(dy)) < 7) return;
  if (!g.soMove && Math.abs(dx) > Math.abs(dy)) g.tipo = 'puxar';
  else if (g.move) g.tipo = 'mover';
  else { gestoMenu = null; return; }
  g.alvo.setPointerCapture(g.id);
  if (g.tipo === 'puxar') {
    Object.assign(g, { aberta: lateralAberta(), largura: lateral.getBoundingClientRect().width, min: medidaMenu('--lat-fechada'), max: medidaMenu('--lat-aberta') });
    document.body.classList.add('menu-puxando');
  } else {
    g.pega = g.y - g.item.getBoundingClientRect().top;
    g.item.classList.add('arrastando');
  }
}

function puxar(g, ev) {
  g.agora = Math.min(g.max, Math.max(g.min, g.largura + ev.clientX - g.x));
  document.body.style.setProperty('--lat-largura', `${g.agora}px`);
  lateral.classList.toggle('estreita', g.agora < g.min + 40);
}

function mover(g, ev) {
  const outros = itensVisiveis().filter((b) => b !== g.item);
  const topo = ev.clientY - g.pega;
  const meio = topo + g.item.offsetHeight / 2;
  // offsetTop: posição final, sem a animação dos vizinhos no meio do caminho.
  const base = listaMenu.getBoundingClientRect().top - listaMenu.scrollTop - listaMenu.offsetTop;
  const antes = outros.find((b) => meio < base + b.offsetTop + b.offsetHeight / 2) || null;
  const visiveis = itensVisiveis();
  if ((visiveis[visiveis.indexOf(g.item) + 1] || null) !== antes) porItem(g.item, antes);
  g.item.style.transform = `translateY(${topo - (base + g.item.offsetTop)}px)`;
}

addEventListener('pointermove', (ev) => {
  const g = gestoMenu;
  if (!g || ev.pointerId !== g.id) return;
  // Soltou fora da janela antes de o gesto ser decidido (ainda sem captura): não há pointerup.
  if (!g.tipo && !ev.buttons) { gestoMenu = null; return; }
  if (!g.tipo) decidirGesto(g, ev.clientX - g.x, ev.clientY - g.y);
  if (g.tipo === 'puxar') puxar(g, ev);
  else if (g.tipo === 'mover') mover(g, ev);
});

function terminarGesto(ev) {
  const g = gestoMenu;
  if (!g || ev.pointerId !== g.id) return;
  gestoMenu = null;
  if (!g.tipo) return;
  const cancelado = ev.type === 'pointercancel';
  // O navegador ainda manda um clique depois de soltar: esse não pode trocar de aba.
  const engolir = (c) => { c.stopPropagation(); c.preventDefault(); };
  addEventListener('click', engolir, { capture: true, once: true });
  setTimeout(() => removeEventListener('click', engolir, true), 0);
  if (g.tipo === 'puxar') {
    // Basta puxar um terço do caminho; a transição volta a valer antes de soltar a largura.
    const andou = (g.agora ?? g.largura) - g.largura;
    const virar = !cancelado && Math.abs(andou) > (g.max - g.min) / 3 && (andou > 0) !== g.aberta;
    document.body.classList.remove('menu-puxando');
    void lateral.offsetWidth;
    document.body.style.removeProperty('--lat-largura');
    if (virar) definirLateral(!g.aberta);
    else sincronizarLateral();
    return;
  }
  g.item.classList.remove('arrastando');
  g.item.style.transform = '';
  if (cancelado) aplicarOrdem(ordemSalva);
  // Com um pedido em andamento, ordemSalva ainda é a anterior: grava sempre.
  else if (gravandoOrdem || ordemNaTela().join() !== ordemSalva.join()) gravarOrdem(ordemNaTela(), 'Ordem do menu salva na sua conta.');
}
addEventListener('pointerup', terminarGesto);
addEventListener('pointercancel', terminarGesto);

posicionarChips();
sincronizarLateral();
