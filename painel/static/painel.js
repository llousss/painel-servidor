'use strict';

const CSRF = document.querySelector('meta[name="csrf-token"]').content;
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

let estado = null;
let abaAtual = 'sistemas';
let filtro = 'todos';
let busca = '';
let detalheId = null;
let tarefaAberta = null;
let saidaFim = 0;
let historicoDetalhe = null; // { id, tarefas } do sistema aberto na gaveta
let focoDetalhe = null; // classe da caixa da gaveta para onde rolar ao abrir (ex.: 'interrompida')
let filtroTarefas = '';

// ---------- utilitários ----------
function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// Troca o conteúdo só se o HTML mudou (o redesenho de 5 s não apaga a seleção de texto à toa) e,
// se o foco do teclado estava lá dentro, devolve-o ao elemento equivalente (mesma tag e atributos).
// firstChild detecta conteúdo trocado por outro caminho (textContent).
function trocarHtml(el, html) {
  if (el._html === html && el._primeiro === el.firstChild) return;
  const ativo = el.contains(document.activeElement) ? document.activeElement : null;
  const chave = ativo && ativo.cloneNode(false).outerHTML;
  el.innerHTML = html;
  el._html = html;
  el._primeiro = el.firstChild;
  if (chave) {
    const igual = [...el.getElementsByTagName(ativo.tagName)].find((n) => n.cloneNode(false).outerHTML === chave);
    if (igual) igual.focus({ preventScroll: true });
  }
}

// Tempo ocioso da sessão (3.3): só conta como uso o pedido feito logo depois de a pessoa mexer na tela. As
// consultas automáticas de uma aba esquecida não mantêm a sessão viva (vence em 4 h sem uso, 12 h no total).
let ultimaInteracao = Date.now();
['pointerdown', 'keydown', 'wheel', 'touchstart'].forEach((ev) =>
  addEventListener(ev, () => { ultimaInteracao = Date.now(); }, { capture: true, passive: true }));
function cabecalhosApi() {
  const h = { 'X-CSRF-Token': CSRF };
  if (Date.now() - ultimaInteracao < 120000) h['X-Painel-Ativo'] = '1';
  return h;
}

// Leitura (GET) presa não pode deixar a tela em "Carregando…" para sempre: desiste depois de
// opcoes.timeout ms (padrão 60 s). Ação (POST) não tem limite: o servidor pode estar no meio dela.
// opcoes.memoria = { etag, dados } de uma leitura que se repete: manda o ETag da última e, se o servidor diz que nada
// mudou (304), devolve o mesmo objeto de antes (quem chama compara com === e nem redesenha).
const LIMITE_LEITURA = 60000;
async function api(caminho, opcoes = {}) {
  const init = { headers: cabecalhosApi() };
  if (opcoes.corpo !== undefined) {
    init.method = 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opcoes.corpo);
  }
  const { memoria } = opcoes;
  if (memoria && memoria.etag) init.headers['If-None-Match'] = memoria.etag;
  const limite = opcoes.timeout ?? (opcoes.corpo === undefined ? LIMITE_LEITURA : 0);
  const controle = limite ? new AbortController() : null;
  const relogio = controle && setTimeout(() => controle.abort(), limite);
  if (controle) init.signal = controle.signal;
  const demorou = () => new Error(`O painel demorou mais de ${Math.round(limite / 1000)} s para responder. Tente de novo.`);
  let resp;
  let dados;
  try {
    try {
      resp = await fetch(caminho, init);
    } catch (e) { // o fetch só rejeita sem resposta nenhuma: rede caiu, painel fora do ar ou passou do limite
      if (controle && controle.signal.aborted) throw demorou();
      throw new Error('Sem conexão com o painel: o servidor não respondeu (rede ou painel fora do ar).');
    }
    if (resp.status === 401) { location.href = '/login'; throw new Error('Sessão expirada'); }
    if (resp.status === 304 && memoria) return memoria.dados;
    dados = await resp.json().catch(() => null);
    if (controle && controle.signal.aborted) throw demorou();
  } finally { clearTimeout(relogio); }
  if (!resp.ok) {
    throw new Error((dados && dados.erro) || (resp.status >= 502 ? `O painel não respondeu (HTTP ${resp.status}).` : `Erro ${resp.status}`));
  }
  if (memoria && dados) { memoria.etag = resp.headers.get('ETag'); memoria.dados = dados; }
  return dados || {};
}

let avisoTimer = null;
function aviso(texto, erro = false) {
  const el = $('#aviso');
  el.textContent = texto;
  el.className = 'aviso' + (erro ? ' erro-aviso' : '');
  el.hidden = false;
  clearTimeout(avisoTimer);
  avisoTimer = setTimeout(() => { el.hidden = true; }, erro ? 8000 : 4000);
}

// Leituras periódicas (setInterval): uma por vez por chave. Numa máquina lenta, ou com o painel
// demorando, os pedidos não se empilham; o próximo ciclo só pede de novo quando o anterior voltou.
const lendoAgora = new Set();
function umaPorVez(chave, fn) {
  if (lendoAgora.has(chave)) return;
  lendoAgora.add(chave);
  Promise.resolve().then(fn).catch(() => {}).finally(() => lendoAgora.delete(chave));
}

// Falha numa leitura periódica: avisa uma vez por sequência de falhas (não a cada 2,5 s);
// depois de uma leitura que deu certo, a próxima falha volta a avisar.
const leiturasFalhando = new Set();
function avisoLeitura(chave, e) {
  if (leiturasFalhando.has(chave)) return;
  leiturasFalhando.add(chave);
  aviso(e.message, true);
}
const leituraOk = (chave) => leiturasFalhando.delete(chave);

// Lista que ainda não tinha carregado e falhou: a mensagem e um "Tentar de novo" no lugar do
// "Carregando…" (sem isso, a tela fica esperando para sempre). fn = a leitura a refazer.
const tentativas = {};
function erroCarga(el, e, chave, fn) {
  tentativas[chave] = fn;
  // trocarHtml: a leitura periódica que falha de novo não recria o botão (o foco do teclado fica nele).
  trocarHtml(el, `<div class="erro-carga"><p class="erro">${esc(e.message)}</p>
    <button type="button" class="btn pequeno" data-tentar="${esc(chave)}">Tentar de novo</button></div>`);
}
document.addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-tentar]');
  if (!b || b.disabled || !tentativas[b.dataset.tentar]) return;
  b.disabled = true;
  b.textContent = 'Tentando…';
  // Falhou de novo com a mesma mensagem: o erroCarga não redesenha, então o botão volta aqui.
  Promise.resolve(tentativas[b.dataset.tentar]()).finally(() => {
    if (b.isConnected) { b.disabled = false; b.textContent = 'Tentar de novo'; }
  });
});

function data(iso) {
  if (!iso) return null;
  const d = new Date(String(iso).replace(' ', 'T'));
  return isNaN(d) ? null : d;
}

function dataHora(iso) {
  const d = data(iso);
  if (!d) return esc(iso || '');
  const hora = d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
  const hoje = new Date();
  const ontem = new Date(hoje - 864e5);
  if (d.toDateString() === hoje.toDateString()) return `hoje ${hora}`;
  if (d.toDateString() === ontem.toDateString()) return `ontem ${hora}`;
  return `${d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })} ${hora}`;
}

function tempo(segundos) {
  let s = Math.max(0, Math.round(segundos));
  if (s < 60) return `${s}s`;
  const d = Math.floor(s / 86400); s -= d * 86400;
  const h = Math.floor(s / 3600); s -= h * 3600;
  const m = Math.floor(s / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}min`;
  return `${m}min`;
}
const desde = (iso) => (data(iso) ? tempo((Date.now() - data(iso)) / 1000) : '');
const numero = (v, casas = 0) => Number(v).toLocaleString('pt-BR', { minimumFractionDigits: casas, maximumFractionDigits: casas });
const memoria = (mb) => (mb >= 1024 ? `${numero(mb / 1024, 1)} GB` : `${numero(mb)} MB`);

// Chip ou botão de alternar: a classe "ativo" (visual) e o aria-pressed (leitor de tela) andam juntos.
function marcar(el, sim) {
  el.classList.toggle('ativo', sim);
  el.setAttribute('aria-pressed', String(sim));
}

// Nome acessível de um cartão de resumo: rótulo, número e detalhe em texto puro (o valor tem <small>).
function nomeCartao(rotulo, valor, detalhe) {
  const t = document.createElement('template');
  t.innerHTML = `${rotulo}: ${valor}${detalhe ? `. ${detalhe}` : ''}`;
  return esc(t.content.textContent.replace(/\s+/g, ' ').trim());
}

function guardar(chave, valor) { try { localStorage.setItem(`painel.${chave}`, valor); } catch (e) { /* sem storage */ } }
function lembrar(chave, padrao) { try { return localStorage.getItem(`painel.${chave}`) ?? padrao; } catch (e) { return padrao; } }

// ---------- modal de confirmação ----------
function confirmar({ titulo, corpo, botao = 'Confirmar', exigir = null, perigo = false }) {
  const modal = $('#modal');
  $('#modal-titulo').textContent = titulo;
  $('#modal-corpo').innerHTML = corpo;
  $('#modal-confirmar').hidden = !exigir;
  $('#modal-esperado').textContent = exigir || '';
  $('#modal-texto').value = '';
  $('#modal-erro').hidden = true;
  const ok = $('#modal-ok');
  ok.textContent = botao;
  ok.className = perigo ? 'btn primario perigo-solido' : 'btn primario';
  return new Promise((resolve) => {
    const aoClicar = (ev) => {
      if (exigir && $('#modal-texto').value.trim() !== exigir) {
        ev.preventDefault();
        $('#modal-erro').textContent = `Digite exatamente "${exigir}".`;
        $('#modal-erro').hidden = false;
      }
    };
    ok.addEventListener('click', aoClicar);
    modal.addEventListener('close', () => {
      ok.removeEventListener('click', aoClicar);
      resolve(modal.returnValue === 'ok' ? { confirmacao: $('#modal-texto').value.trim() } : null);
    }, { once: true });
    modal.returnValue = '';
    modal.showModal();
    // Ação perigosa: o foco fica no "Cancelar" (um Enter reflexo não para um sistema).
    (exigir ? $('#modal-texto') : perigo ? $('#modal-cancelar') : ok).focus();
  });
}

// ---------- aviso por cima dos diálogos ----------
// Um <dialog> aberto com showModal() fica na top layer, acima de qualquer z-index: o #aviso (popover="manual")
// entra na top layer também, a cada aviso novo, para não ficar escurecido atrás do fundo do diálogo. Observa o
// elemento em vez de mexer em aviso(), que só troca hidden, classe e texto.
(() => {
  const el = $('#aviso');
  if (!el || typeof el.showPopover !== 'function') return;
  new MutationObserver(() => {
    const aberto = el.matches(':popover-open');
    if (aberto) el.hidePopover(); // reabrir põe o aviso acima de um diálogo aberto depois dele
    if (!el.hidden) el.showPopover();
  }).observe(el, { attributes: true, attributeFilter: ['hidden', 'class'], childList: true, characterData: true, subtree: true });
})();

// ---------- regras: situação, problemas, atualizações ----------
const servico = (id) => estado.servicos.find((s) => s.id === id);
// Link do sistema: o "endereco" do servicos.json (ex.: veiculos.transportadora.exemplo) ou o endereço do próprio painel.
const urlSistema = (id, porta) => `http://${((estado && servico(id)) || {}).endereco || location.hostname}:${porta}`;
const versaoDe = (s) => (estado.repos[s.repo] || {}).versao || {};
const instalado = (s) => s.status && s.status.estado && s.status.estado !== 'nao_instalado';
// Checagem HTTP (health no servicos.json): a porta abre, mas a página devolve >= 500 ou não responde.
const comErroHttp = (s) => !!(s.status && s.status.estado === 'running' && s.status.porta_ok && s.status.http && s.status.http.ok === false);
const textoHttp = (h) => (h.status ? `a página devolve HTTP ${h.status}` : `a página ${h.erro || 'não respondeu'}`);
const noAr = (s) => s.status.estado === 'running' && s.status.porta_ok !== false && !comErroHttp(s);

function situacao(s) {
  const st = s.status || {};
  const pulsando = !!s.tarefa;
  const extra = s.tarefa ? `${s.tarefa.status === 'fila' ? 'na fila' : 'em andamento'}: ${s.tarefa.titulo}` : null;
  const r = (nivel, texto, detalhe) => ({ nivel, texto, detalhe: extra || detalhe || '', pulsando });
  switch (st.estado) {
    case undefined: return r('neutro', 'Carregando…');
    case 'nao_instalado': return r('neutro', 'Não instalado', 'sem serviço do Windows');
    case 'desconhecido': return r('alerta', 'Desconhecido', st.erro);
    case 'stopped': return r('erro', 'Parado', 'serviço do Windows parado');
    case 'start_pending': return { ...r('alerta', 'Iniciando…'), pulsando: true };
    case 'stop_pending': return { ...r('alerta', 'Parando…'), pulsando: true };
    case 'running': break;
    default: return r('alerta', st.estado);
  }
  const no_ar = st.desde ? `há ${desde(st.desde)}` : '';
  if (st.porta_ok === false) return r('erro', 'Não responde', `porta ${st.porta} fechada`);
  if (comErroHttp(s)) return r('erro', 'Com erro', textoHttp(st.http));
  if (st.modo === 'teste') return r('alerta', 'No ar (teste)', `${no_ar ? no_ar + ' · ' : ''}porta de teste`);
  if (st.reinicios_24h >= 2) return r('alerta', 'Instável', `reiniciou ${st.reinicios_24h}× em 24h`);
  return r('ok', 'No ar', no_ar);
}

// "Precisa de atenção": a lista vem pronta do servidor (atencao.py), com a mesma base dos alertas por
// e-mail e já em ordem (erros, sistema crítico e fora do ar primeiro). Aqui entram só os botões de cada item,
// o "Já vi" do reinício do servidor e o resumo da aba SQL.
function acoesDoItem(p) {
  if (p.tipo === 'impressora' || p.tipo === 'toner') return [{ rotulo: 'Ver impressoras', acao: 'aba-rede', id: 'rede' }];
  const s = p.id ? servico(p.id) : null;
  if (!s && p.tipo !== 'boot') return [];
  // Logs só a partir de operador: para leitura o botão abre a gaveta sem os logs.
  const logs = document.body.classList.contains('perfil-leitura')
    ? { rotulo: 'Detalhes', acao: 'detalhes', id: p.id }
    : { rotulo: 'Ver logs', acao: 'detalhes', id: p.id, logs: true };
  switch (p.tipo) {
    case 'fora':
      if (p.parado) return [{ rotulo: 'Iniciar', acao: 'iniciar', id: s.id, classe: 'primario' }, logs];
      // O próprio painel só reinicia pelo botão do menu (a rota de serviço recusa com 400).
      return [logs, ...(s.painel ? [] : [{ rotulo: 'Reiniciar', acao: 'reiniciar', id: s.id }])];
    case 'erros': return [{ ...logs, log: p.arquivo || undefined }, { rotulo: 'Já vi', acao: 'erros-visto', id: s.id }];
    case 'instavel': case 'desconhecido': return [logs];
    case 'teste': case 'alterado': return [{ rotulo: 'Detalhes', acao: 'detalhes', id: s.id }];
    case 'homologacao': return [{ rotulo: 'Ver teste', acao: 'detalhes', id: s.id }];
    case 'interrompida': return [{ rotulo: 'Refazer ou voltar', acao: 'detalhes', id: s.id, classe: 'primario', foco: 'interrompida' }];
    case 'boot': return [{ rotulo: 'Já vi', acao: 'boot-visto', id: p.chave }];
    default: return [];
  }
}

let cacheProblemas = { de: null, chave: '', lista: [] };
function todosProblemas() {
  const vistos = bootVistos();
  const atencaoSql = typeof sql !== 'undefined' && sql && sql.atencao ? sql.atencao : [];
  const chave = vistos.join(',') + '|' + atencaoSql.length;
  if (cacheProblemas.de === estado && cacheProblemas.chave === chave) return cacheProblemas.lista;
  const lista = (estado.atencao || []).filter((p) => p.tipo !== 'boot' || !vistos.includes(p.chave))
    .map((p) => ({ ...p, acoes: acoesDoItem(p) }));
  // Resumo da aba SQL (painel-sql.js, carregado depois): um item só, com o primeiro alerta de lá.
  if (atencaoSql.length) {
    const n = atencaoSql.length;
    const item = { tipo: 'sql', chave: 'sql', n, nivel: atencaoSql.some((i) => i.nivel === 'erro') ? 'erro' : 'alerta',
      titulo: `Aba SQL: ${plural(n, 'item precisa', 'itens precisam')} de atenção`,
      texto: atencaoSql[0].titulo + (n > 1 ? ` (e mais ${n - 1})` : ''), acoes: [{ rotulo: 'Abrir aba SQL', acao: 'aba-sql', id: 'sql' }] };
    const pos = item.nivel === 'erro' ? lista.findIndex((p) => p.nivel !== 'erro') : -1;
    lista.splice(pos < 0 ? lista.length : pos, 0, item);
  }
  cacheProblemas = { de: estado, chave, lista };
  return lista;
}

const problemasDoSistema = (s) => todosProblemas().filter((p) => p.id === s.id && p.tipo !== 'externo');
const problemasExterno = (x) => todosProblemas().filter((p) => p.id === x.id && p.tipo === 'externo');

// Itens do reinício do servidor que o usuário já viu ("Já vi"), por boot: `${boot}|${id}`.
function bootVistos() {
  try { const l = JSON.parse(lembrar('boot-visto', '[]')); return Array.isArray(l) ? l : []; } catch (e) { return []; }
}

// ---------- sistemas fora do gerenciador (só leitura) ----------
function situacaoExterno(x) {
  const st = x.status || {};
  const r = (nivel, texto, detalhe = '') => ({ nivel, texto, detalhe });
  switch (st.estado) {
    case undefined: return r('neutro', 'Carregando…');
    case 'running': return r('ok', 'Rodando', st.desde ? `há ${desde(st.desde)}` : '');
    case 'stopped': return r('alerta', 'Parado', 'verificar com o fornecedor');
    case 'nao_encontrado': return r('alerta', 'Não encontrado', 'conferir o servicos.json');
    case 'desconhecido': return r('alerta', 'Desconhecido', st.erro || '');
    case 'start_pending': return r('alerta', 'Iniciando…');
    case 'stop_pending': return r('alerta', 'Parando…');
    default: return r('alerta', st.estado);
  }
}

const nivelMax = (lista) => (lista.some((p) => p.nivel === 'erro') ? 'erro' : lista.length ? 'alerta' : 'ok');
const temAtualizacao = (s) => (versaoDe(s).atras || 0) > 0;
const reposComAtualizacao = () => Object.entries(estado.repos).filter(([, r]) => r.versao && r.versao.atras > 0);

// ---------- carregamento ----------
// Sem conexão (2 leituras seguidas falharam) ou com o monitor parado, a tela inteira avisa e fica cinza:
// nada de "No ar" verde com dados velhos.
const MONITOR_VELHO_S = 60;
let pedidoEstado = 0;
let falhasSeguidas = 0;
let semConexaoDesde = null;
let erroConexao = '';

function semConexao() { return falhasSeguidas >= 2 || (!estado && falhasSeguidas > 0); }
function monitorParado() {
  if (!estado || !estado.atualizado || !estado.agora) return false;
  return (data(estado.agora) - data(estado.atualizado)) / 1000 > MONITOR_VELHO_S;
}

function desenharConexao() {
  const caixa = $('#conexao');
  const fora = semConexao();
  const velho = !fora && monitorParado();
  document.body.classList.toggle('desatualizado', fora || velho);
  caixa.hidden = !fora && !velho;
  if (fora) {
    const dados = estado && estado.atualizado ? ` Os dados abaixo são de ${dataHora(estado.atualizado)} e podem estar desatualizados.` : '';
    caixa.innerHTML = `<strong>Sem conexão com o painel desde ${esc(hora(semConexaoDesde))}.</strong>${esc(dados)}
      <span class="suave">Tentando de novo a cada 5 s. ${esc(erroConexao)}</span>`;
  } else if (velho) {
    caixa.innerHTML = `<strong>O monitor do painel parou de coletar.</strong> Os dados são de ${esc(dataHora(estado.atualizado))}.
      <span class="suave">Se continuar, use "Reiniciar painel" no menu.</span>`;
  }
  if (estado) desenharTitulo();
  else document.title = fora ? `(sem conexão) ${TITULO_BASE}` : TITULO_BASE;
}

// Os filtros da Visão geral ficam presos logo abaixo do aviso de conexão, que muda de altura (painel-visao.css).
new ResizeObserver(() => document.body.style.setProperty('--conexao-h', `${$('#conexao').offsetHeight}px`)).observe($('#conexao'));

async function carregarEstado() {
  const meu = ++pedidoEstado;
  try {
    const novo = await api('/api/estado', { timeout: 30000 });
    // Numa máquina lenta uma resposta antiga pode chegar depois da nova: não desenhar estado velho.
    if (meu !== pedidoEstado) return;
    estado = novo;
    falhasSeguidas = 0;
    semConexaoDesde = null;
    desenharTopo();
    desenharBotaoVerificar();
    desenharNumeros();
    desenharAtencao();
    desenharTitulo();
    desenharGrupos();
    if (detalheId) desenharDetalhe();
    desenharConexao();
  } catch (e) {
    if (meu !== pedidoEstado) return;
    falhasSeguidas += 1;
    semConexaoDesde = semConexaoDesde || new Date();
    erroConexao = e.message;
    $('#atualizado').textContent = `Sem resposta do painel desde ${hora(semConexaoDesde)}${estado && estado.atualizado ? ` · mostrando dados de ${dataHora(estado.atualizado)}` : ''}`;
    desenharConexao();
  }
}

// ---------- gráficos ----------
// SVG próprio (a CSP não deixa biblioteca externa). Uma série por gráfico, linha de 2px com área
// suave, eixo de tempo fixo (buracos = painel ou serviço fora), cursor + dica ao passar o mouse
// ou com as setas do teclado. Cursor, ponto, dica e rótulos do eixo são HTML posicionados por
// el.style (permitido pela CSP), porque o SVG estica na largura (preserveAspectRatio="none").
const G_L = 1000;
const G_A = 100;
const pct = (v) => `${numero(v, 1)}%`;
const hora = (d) => d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
const isoDe = (t) => new Date(t).toISOString();
// Hoje: só a hora ("08:24"); outro dia: com a data.
const horaCurta = (iso) => { const d = data(iso); return !d ? '' : d.toDateString() === new Date().toDateString() ? hora(d) : dataHora(iso); };
const rotuloHoras = (h) => (h === 1 ? '1 hora' : h % 24 === 0 && h > 24 ? `${h / 24} dias` : `${h} horas`);

function escalaMax(v, minimo) {
  if (!(v > minimo)) return minimo;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => v <= m);
}

// Marcas do eixo de horas alinhadas ao relógio local: 00h 06h 12h 18h em 24 h, uma por hora em 6 h etc.
function marcasEixo(t0, t1) {
  const span = (t1 - t0) / 3600e3;
  const passo = span <= 0.5 ? 5 : span <= 1.5 ? 15 : span <= 3 ? 30 : span <= 8 ? 60 : span <= 16 ? 180 : span <= 30 ? 360 : 1440;
  const unidade = Math.min(passo, 60);
  const d = new Date(t0);
  d.setSeconds(0, 0);
  d.setMinutes(Math.ceil(d.getMinutes() / unidade) * unidade);
  const lista = [];
  for (; d.getTime() <= t1; d.setMinutes(d.getMinutes() + unidade)) {
    if ((d.getHours() * 60 + d.getMinutes()) % passo) continue;
    const texto = passo >= 1440 ? d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })
      : passo >= 60 ? `${String(d.getHours()).padStart(2, '0')}h` : hora(d);
    lista.push({ t: d.getTime(), texto });
  }
  return lista;
}

function criarGrafico(rotulo, formato, classe = '') {
  const el = document.createElement('div');
  el.className = `spark ${classe}`;
  el.tabIndex = 0;
  el.setAttribute('role', 'img');
  el.innerHTML = `<svg viewBox="0 0 ${G_L} ${G_A}" preserveAspectRatio="none" aria-hidden="true"></svg>
    <div class="spark-cursor" hidden></div><div class="spark-ponto" hidden></div><div class="spark-dica" hidden></div>
    <div class="spark-vazio" hidden></div><div class="spark-escala" aria-hidden="true"></div><div class="spark-eixo" aria-hidden="true"></div>`;
  const [svg, cursor, ponto, dica, vazio, escala, eixo] = el.children;
  let pts = [];
  let t0 = 0;
  let t1 = 1;
  let ymax = 1;
  let atual = -1;
  let passoMin = 1;
  let info = { parcial: false, desde: null, marcas: 0 };
  const x = (t) => ((t - t0) / (t1 - t0)) * G_L;
  const y = (v) => G_A - 2 - Math.min(1, Math.max(0, v) / ymax) * (G_A - 4);

  function esconder() { atual = -1; cursor.hidden = ponto.hidden = dica.hidden = true; }

  function mostrar(i) {
    if (!pts.length) return;
    atual = Math.max(0, Math.min(pts.length - 1, i));
    const p = pts[atual];
    const fx = (p.t - t0) / (t1 - t0);
    cursor.style.left = ponto.style.left = `${fx * 100}%`;
    ponto.style.top = `${(y(p.v) / G_A) * 100}%`;
    // Texto do usuário nunca entra por innerHTML: só textContent.
    dica.textContent = '';
    const valor = document.createElement('strong');
    valor.textContent = formato(p.v);
    dica.append(valor, ` ${rotulo}${passoMin > 1 && p.pico > p.v ? ` · pico ${formato(p.pico)}` : ''}`,
      document.createElement('br'), dataHora(new Date(p.t).toISOString()));
    dica.classList.toggle('a-esquerda', fx > 0.6);
    if (fx > 0.6) { dica.style.left = ''; dica.style.right = `${(1 - fx) * 100}%`; } else { dica.style.right = ''; dica.style.left = `${fx * 100}%`; }
    cursor.hidden = ponto.hidden = dica.hidden = false;
  }

  function maisPerto(t) {
    let lo = 0;
    let hi = pts.length - 1;
    while (lo < hi) { const m = (lo + hi) >> 1; if (pts[m].t < t) lo = m + 1; else hi = m; }
    return lo > 0 && t - pts[lo - 1].t < pts[lo].t - t ? lo - 1 : lo;
  }

  el.addEventListener('pointermove', (ev) => {
    if (!pts.length) return;
    const r = el.getBoundingClientRect();
    mostrar(maisPerto(t0 + ((ev.clientX - r.left) / r.width) * (t1 - t0)));
  });
  el.addEventListener('pointerleave', () => { if (document.activeElement !== el) esconder(); });
  el.addEventListener('focus', () => mostrar(pts.length - 1));
  el.addEventListener('blur', esconder);
  el.addEventListener('keydown', (ev) => {
    const passos = { ArrowLeft: -1, ArrowRight: 1, PageUp: -30, PageDown: 30 };
    if (ev.key in passos) mostrar((atual < 0 ? pts.length - 1 : atual) + passos[ev.key]);
    else if (ev.key === 'Home') mostrar(0);
    else if (ev.key === 'End') mostrar(pts.length - 1);
    else return;
    ev.preventDefault();
  });

  // dados: resposta de /api/historico; idx: 1 = cpu, 3 = ram (a seguinte é o pico); max: número fixo ou { minimo }.
  function desenhar(dados, { idx, max, horas }) {
    t1 = Date.now();
    const inicioJanela = t1 - horas * 3600e3;
    passoMin = dados.passo_min || 1;
    const passoMs = passoMin * 60e3;
    pts = (dados.pontos || []).map((p) => ({ t: p[0] + passoMs / 2, v: p[idx], pico: p[idx + 1] })).filter((p) => p.t >= inicioJanela);
    // Dados cobrindo só parte da janela (histórico recém-começado): o eixo começa no primeiro ponto
    // (mínimo de 15 min), senão poucos minutos viram um traço perdido na ponta direita.
    const inicioDados = pts.length ? pts[0].t - passoMs / 2 : t1;
    const parcial = pts.length > 0 && inicioDados > inicioJanela + passoMs * 2;
    t0 = parcial ? Math.min(inicioDados, t1 - 15 * 60e3) : inicioJanela;
    ymax = typeof max === 'number' ? max : escalaMax(Math.max(0, ...pts.map((p) => p.v)) * 1.1, max.minimo);
    const segs = [];
    pts.forEach((p, i) => {
      if (!i || p.t - pts[i - 1].t > passoMs * 2.5) segs.push([]);
      segs[segs.length - 1].push(p);
    });
    const xy = (p) => `${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`;
    const linha = segs.map((s) => `M${s.map(xy).join('L')}${s.length === 1 ? 'h3' : ''}`).join('');
    const area = segs.map((s) => `M${x(s[0].t).toFixed(1)},${G_A}L${s.map(xy).join('L')}L${x(s[s.length - 1].t).toFixed(1)},${G_A}Z`).join('');
    const visiveis = (dados.marcas || []).filter((m) => m.t >= t0);
    const marcas = visiveis.map((m) =>
      `<line class="spark-marca ${m.tipo === 'reinicio' ? 'reinicio' : ''}" x1="${x(m.t).toFixed(1)}" x2="${x(m.t).toFixed(1)}" y1="0" y2="${G_A}" vector-effect="non-scaling-stroke"></line>`).join('');
    svg.innerHTML = `<line class="spark-base" x1="0" x2="${G_L}" y1="${G_A - 0.5}" y2="${G_A - 0.5}" vector-effect="non-scaling-stroke"></line>${marcas}
      ${area ? `<path class="spark-area" d="${area}"></path><path class="spark-linha" d="${linha}" vector-effect="non-scaling-stroke"></path>` : ''}`;
    vazio.hidden = pts.length > 0;
    vazio.textContent = 'sem dados ainda';
    escala.textContent = pts.length ? formato(ymax) : '';
    eixo.textContent = '';
    for (const m of pts.length ? marcasEixo(t0, t1) : []) {
      const fx = (m.t - t0) / (t1 - t0);
      if (fx < 0.03 || fx > 0.97) continue; // cortaria na borda
      const r = document.createElement('span');
      r.textContent = m.texto;
      r.style.left = `${fx * 100}%`;
      eixo.append(r);
    }
    info = { parcial, desde: parcial ? inicioDados : null, marcas: visiveis.length };
    const pico = pts.reduce((a, p) => (!a || p.pico > a.pico ? p : a), null);
    const resumo = pico ? { media: pts.reduce((s, p) => s + p.v, 0) / pts.length, pico: pico.pico, quando: pico.t, ultimo: pts[pts.length - 1].v } : null;
    const periodo = parcial ? `desde ${dataHora(isoDe(inicioDados))}` : `nas últimas ${rotuloHoras(horas)}`;
    el.setAttribute('aria-label', resumo
      ? `${rotulo} ${periodo}: média ${formato(resumo.media)}, pico ${formato(resumo.pico)} em ${dataHora(isoDe(resumo.quando))}`
      : `${rotulo}: sem dados ainda`);
    if (atual >= 0) mostrar(Math.min(atual, pts.length - 1));
    return resumo;
  }

  function limpar() {
    pts = []; svg.innerHTML = ''; escala.textContent = ''; eixo.textContent = '';
    vazio.hidden = false; vazio.textContent = 'carregando…'; esconder();
  }

  // parcial/desde: os dados começam depois do início da janela; marcas: linhas tracejadas visíveis.
  return { el, desenhar, limpar, info: () => info };
}

// ---------- números da Visão geral ----------
// Um cartão com sete células, montado uma vez e atualizado no lugar: o foco do teclado não se perde a cada 5 s.
// `uso` abre o histórico na gaveta "Uso do servidor"; `barra` mostra a porcentagem como barra fina.
const NUMEROS = [
  { chave: 'sistemas', rotulo: 'Sistemas no ar', ponto: true, dica: 'Filtrar a lista' },
  { chave: 'atualizacoes', rotulo: 'Atualizações', dica: 'Mostrar os sistemas com atualização' },
  { chave: 'tarefas', rotulo: 'Tarefas', dica: 'Abrir a aba Tarefas' },
  { chave: 'usuarios', rotulo: 'Usuários ativos', dica: 'Ver quem está usando agora' },
  { chave: 'cpu', rotulo: 'CPU', uso: true, barra: true, dica: 'Ver o histórico' },
  { chave: 'ram', rotulo: 'Memória', uso: true, barra: true, dica: 'Ver o histórico' },
  { chave: 'disco', rotulo: 'Disco', barra: true },
];

function montarNumeros() {
  // Disco não tem histórico, e o perfil leitura vê só o número de usuários: não são botões.
  const leitura = document.body.classList.contains('perfil-leitura');
  $('#vg-numeros').innerHTML = NUMEROS.map((n) => {
    const botao = n.dica && !(n.chave === 'usuarios' && leitura);
    const tag = botao ? 'button' : 'div';
    const attrs = !botao ? '' : ` type="button" ${n.uso ? 'data-abrir-uso' : 'data-ir-numero'}="${n.chave}"`;
    return `<${tag} class="vg-numero" data-numero="${n.chave}"${attrs}>
      <span class="vg-numero-rotulo">${n.rotulo}</span>
      <span class="vg-numero-linha">${n.ponto ? '<span class="ponto"></span>' : ''}<span class="vg-numero-valor">—</span><span class="vg-numero-detalhe"></span></span>
      ${n.barra ? '<span class="vg-numero-barra" aria-hidden="true"><span></span></span>' : ''}</${tag}>`;
  }).join('');
}

// detalhe = o texto curto da célula; completo = a frase inteira, no title e no nome acessível.
function numeroVg(chave, { valor, detalhe = '', completo = detalhe, nivel = '', pct: p = null }) {
  const n = NUMEROS.find((x) => x.chave === chave);
  const el = $(`[data-numero="${chave}"]`);
  el.className = `vg-numero${nivel ? ` nivel-${nivel}` : ''}`;
  el.querySelector('.vg-numero-valor').textContent = valor;
  el.querySelector('.vg-numero-detalhe').textContent = detalhe;
  if (n.ponto) el.querySelector('.ponto').className = `ponto ${nivel || 'ok'}`;
  // A CSP (default-src 'self') bloqueia style="" inline no HTML; el.style via JS é permitido.
  if (n.barra) el.querySelector('.vg-numero-barra > span').style.width = p == null ? '0' : `${Math.max(2, Math.min(100, p))}%`;
  const texto = `${n.rotulo}: ${valor}${completo ? `. ${completo}` : ''}`;
  const botao = el.tagName === 'BUTTON';
  el.title = botao ? `${texto}. ${n.dica}.` : texto;
  if (botao) el.setAttribute('aria-label', texto);
}

function desenharNumeros() {
  const inst = estado.servicos.filter(instalado);
  const ok = inst.filter(noAr).length;
  const fora = inst.length - ok;
  if (inst.length || estado.atualizado) {
    numeroVg('sistemas', { valor: ok, detalhe: `de ${inst.length}${fora ? ` · ${fora} fora` : ''}`, nivel: fora ? 'erro' : '',
      completo: `de ${inst.length} instalados, ${fora ? `${fora} fora do ar ou com erro` : 'todos respondendo'}` });
  }
  const repos = reposComAtualizacao().map(([n]) => n);
  numeroVg('atualizacoes', { valor: repos.length, detalhe: repos.join(', ') || 'nenhuma',
    completo: repos.length ? `${plural(repos.length, 'repositório', 'repositórios')} (${repos.join(', ')}), ${
      plural(estado.servicos.filter(temAtualizacao).length, 'sistema', 'sistemas')}` : 'Tudo na última versão' });
  const ativas = estado.tarefas_ativas || [];
  numeroVg('tarefas', { valor: ativas.length, detalhe: ativas.length ? ativas[0].titulo : 'nenhuma agora' });
  const ua = estado.usuarios_ativos || { pessoas: 0, sistemas_com_uso: 0 };
  numeroVg('usuarios', { valor: ua.pessoas, detalhe: ua.pessoas ? `em ${plural(ua.sistemas_com_uso, 'sistema', 'sistemas')}` : 'ninguém agora' });
  const nUa = $('#n-usuarios');
  nUa.textContent = ua.pessoas;
  nUa.hidden = !ua.pessoas;

  const m = estado.maquina || {};
  if (!m.nome) return;
  const uso = (v) => (v == null ? '—' : `${numero(Math.min(100, Math.max(0, v)))}%`);
  const ramUsada = m.ram_total_gb ? (m.ram / 100) * m.ram_total_gb : null;
  const semDisco = m.disco_livre_gb == null;
  const discoPct = m.disco_total_gb && !semDisco ? 100 - (m.disco_livre_gb / m.disco_total_gb) * 100 : null;
  const livres = semDisco ? 'sem leitura' : `${numero(m.disco_livre_gb, 1)} GB livres`;
  numeroVg('cpu', { valor: uso(m.cpu), completo: 'Uso do processador agora', pct: m.cpu, nivel: m.cpu >= 90 ? 'erro' : m.cpu >= 70 ? 'alerta' : '' });
  numeroVg('ram', { valor: uso(m.ram), pct: m.ram, nivel: m.ram >= 90 ? 'erro' : m.ram >= 80 ? 'alerta' : '',
    detalhe: ramUsada == null ? '' : `${numero(ramUsada, 1)} de ${numero(m.ram_total_gb)} GB` });
  numeroVg('disco', { valor: uso(discoPct), pct: discoPct, detalhe: livres,
    completo: `${livres}${!semDisco && m.disco_total_gb ? ` de ${numero(m.disco_total_gb)} GB` : ''}`,
    nivel: semDisco ? '' : m.disco_livre_gb < 5 || discoPct >= 95 ? 'erro' : m.disco_livre_gb < 10 || discoPct >= 90 ? 'alerta' : '' });
}

function irNumero(chave) {
  if (chave === 'tarefas' || chave === 'usuarios') { abrirAba(chave); return; }
  // Sistema fora por uma tarefa em andamento (ex.: reiniciando) não é problema: filtrar por ele daria uma lista vazia.
  const fora = estado && estado.servicos.filter(instalado).some((s) => !noAr(s) && problemasDoSistema(s).length);
  definirFiltro(chave === 'atualizacoes' ? 'atualizacao' : fora ? 'atencao' : 'todos');
  // Tela baixa ou celular: a lista filtrada pode estar abaixo da dobra.
  if ($('#grupos').getBoundingClientRect().top > innerHeight * 0.6) $('.vg-filtros').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// ---------- gaveta "Uso do servidor" (histórico de CPU/memória da máquina) ----------
const graficoCpuMaquina = criarGrafico('CPU', pct, 'grande');
const graficoRamMaquina = criarGrafico('memória', pct, 'grande');
const HORAS_MAQUINA = [1, 6, 24, 168];
let horasMaquina = HORAS_MAQUINA.includes(Number(lembrar('uso-maquina-horas', '24'))) ? Number(lembrar('uso-maquina-horas', '24')) : 24;
let histMaquina = null; // { horas, dados }
let usoMaquinaAberto = false;
let origemUso = null; // a célula (CPU ou Memória) que abriu a gaveta: o foco volta para ela
const seriesMaquina = $('#uso-maquina-series');
seriesMaquina.innerHTML = [['cpu', 'CPU'], ['ram', 'Memória']].map(([k, rotulo]) =>
  `<div class="uso-serie" data-serie="${k}"><div class="uso-rotulo"><span>${rotulo}</span><span class="uso-stats" data-stats="${k}"></span></div><div data-grafico="${k}"></div></div>`).join('');
seriesMaquina.querySelector('[data-grafico="cpu"]').replaceWith(graficoCpuMaquina.el);
seriesMaquina.querySelector('[data-grafico="ram"]').replaceWith(graficoRamMaquina.el);

function statsMaquina(chave, r) {
  const box = seriesMaquina.querySelector(`[data-stats="${chave}"]`);
  box.textContent = '';
  if (!r) return;
  // Pico de hoje: "às 14:32"; de outro dia: "(ontem 21:41)".
  const quando = isoDe(r.quando);
  const dePico = new Date(r.quando).toDateString() === new Date().toDateString() ? ` às ${horaCurta(quando)}` : ` (${dataHora(quando)})`;
  for (const [rotulo, valor, extra] of [['média', r.media], ['pico', r.pico, dePico], ['agora', r.ultimo]]) {
    const item = document.createElement('span');
    const forte = document.createElement('strong');
    forte.textContent = pct(valor);
    item.append(`${rotulo} `, forte, extra || '');
    box.append(item);
  }
}

function desenharUsoMaquina() {
  $$('[data-horas-maquina]').forEach((b) => marcar(b, Number(b.dataset.horasMaquina) === horasMaquina));
  if (!histMaquina) { $('#uso-maquina-cobertura').textContent = 'carregando…'; return; }
  const { dados, horas } = histMaquina;
  const rc = graficoCpuMaquina.desenhar(dados, { idx: 1, max: { minimo: 25 }, horas });
  const rr = graficoRamMaquina.desenhar(dados, { idx: 3, max: 100, horas });
  statsMaquina('cpu', rc);
  statsMaquina('ram', rr);
  const info = graficoCpuMaquina.info();
  $('#uso-maquina-cobertura').textContent = !rc ? 'Sem dados ainda: o painel grava um ponto por minuto.'
    : info.parcial ? `Coletando desde ${dataHora(isoDe(info.desde))} — ainda não há ${rotuloHoras(horas)} de dados.`
      : horas === 1 ? 'Última hora' : `Últimas ${rotuloHoras(horas)}`;
  $('#uso-maquina-marcas').hidden = !info.marcas;
}

async function carregarHistMaquina() {
  const horas = horasMaquina;
  try {
    const dados = await api(`/api/historico?alvo=maquina&horas=${horas}`);
    if (horas !== horasMaquina || !usoMaquinaAberto) return;
    histMaquina = { horas, dados };
    desenharUsoMaquina();
  } catch (e) { /* o gráfico fica com o que tinha */ }
}

function abrirUsoMaquina(chave) {
  if (detalheId) fecharDetalhe();
  usoMaquinaAberto = true;
  origemUso = $(`[data-abrir-uso="${chave}"]`);
  // O gráfico clicado vem primeiro.
  seriesMaquina.prepend(seriesMaquina.querySelector(`[data-serie="${chave}"]`));
  const m = estado && estado.maquina;
  $('#uso-maquina-sub').textContent = `CPU e memória${m && m.nome ? ` de ${m.nome}` : ''} · um ponto por minuto, guardado por 7 dias`;
  $('#uso-maquina').hidden = false;
  $('#fundo-gaveta').hidden = false;
  desenharUsoMaquina();
  carregarHistMaquina();
  $('#uso-maquina-fechar').focus();
}

function fecharUsoMaquina() {
  if (!usoMaquinaAberto) return;
  usoMaquinaAberto = false;
  $('#uso-maquina').hidden = true;
  $('#fundo-gaveta').hidden = true;
  if (origemUso) origemUso.focus({ preventScroll: true });
}

function trocarHorasMaquina(horas) {
  horasMaquina = horas;
  guardar('uso-maquina-horas', String(horas));
  histMaquina = null;
  graficoCpuMaquina.limpar();
  graficoRamMaquina.limpar();
  statsMaquina('cpu', null);
  statsMaquina('ram', null);
  desenharUsoMaquina();
  carregarHistMaquina();
}

// ---------- chips do topo (boot e token) ----------
const nomeDe = (id) => (servico(id) || {}).nome || id;

// [texto, nível]. Falha real fica neutra aqui: o vermelho (com os detalhes) é o item em "Precisa de atenção".
function textoBoot(b) {
  const d = data(b.boot);
  const hoje = d && d.toDateString() === new Date().toDateString();
  const prefixo = b.no_horario
    ? `Boot ${hoje ? '' : `${d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })} `}${estado.reinicio_diario}`
    : `Boot fora de hora (${dataHora(b.boot)})`;
  if (!b.concluido) return [`${prefixo} · voltando ${b.voltaram}/${b.total}`, 'info'];
  const nomes = b.nao_voltaram.map(nomeDe);
  if (nomes.length) return [`${prefixo} · ${nomes.length === 1 ? `${nomes[0]} não voltou` : `${nomes.length} não voltaram: ${nomes.join(', ')}`}`, ''];
  // Painel subiu depois da janela: não há como saber como foi o boot (o tooltip mostra serviço por serviço).
  if (b.reconstruido) return [`${prefixo} · painel subiu às ${horaCurta(b.primeira_coleta)} — sem dados do boot`, ''];
  const em = b.maior_segundos != null ? ` em ${tempo(b.maior_segundos)}` : '';
  if (b.incertos.length) return [`${prefixo} · ${b.voltaram} voltaram${em}, ${b.incertos.length} sem dados`, ''];
  return [`${prefixo} · ${b.voltaram}/${b.total} voltaram${em}`, b.no_horario ? 'ok' : ''];
}

function textoBootServico(e, b) {
  if (e.estado === 'ok') return `voltou em ${tempo(e.segundos)}`;
  if (e.estado === 'nao') return b && b.reconstruido ? 'fora do ar quando o painel subiu' : 'não voltou em 20 min';
  if (e.estado === 'incerto') return e.voltou ? `subiu às ${horaCurta(e.voltou)}, depois da janela de 20 min` : 'sem dados';
  return 'aguardando…';
}

function desenharBoot() {
  const b = estado.boot_resumo;
  const el = $('#boot');
  el.hidden = !b || !b.total;
  if (el.hidden) return;
  const [texto, nivel] = textoBoot(b);
  el.textContent = texto;
  el.className = `selo${nivel ? ` ${nivel}` : ''}`;
  const linhas = Object.values(b.servicos).sort((a, c) => (c.segundos ?? 1e9) - (a.segundos ?? 1e9))
    .map((e) => `${e.nome}: ${textoBootServico(e, b)}`);
  el.title = [`Boot: ${dataHora(b.boot)}${b.no_horario ? ` (reinício das ${estado.reinicio_diario})` : ' (fora do horário agendado)'}`,
    ...(b.reconstruido ? [`O painel só começou a olhar às ${horaCurta(b.primeira_coleta)}: vale o início de cada processo.`] : []), ...linhas].join('\n');
}

function desenharTopo() {
  const m = estado.maquina || {};
  $('#servidor-nome').textContent = m.nome ? `${m.nome} · ${location.hostname} · ligado há ${desde(m.boot)}` : 'coletando…';
  desenharBoot();
  // Chip discreto: o alerta (com a cor) é o item em "Precisa de atenção".
  const t = estado.token;
  const tok = $('#token');
  tok.hidden = !(!t.configurado || (t.dias !== null && t.dias <= 30));
  tok.textContent = !t.configurado ? 'Sem token do GitHub' : t.dias < 0 ? 'Token GitHub vencido' : `Token GitHub: ${plural(t.dias, 'dia', 'dias')}`;
  tok.className = 'selo';
  $('#btn-reiniciar-painel').hidden = !estado.painel_servico;

  // Alertas ativos são problemas: âmbar (regra das cores no painel.css, "resumo").
  $('#n-operacao').className = 'contador alerta';
  $('#n-operacao').hidden = !estado.alertas_ativos;
  $('#n-operacao').textContent = estado.alertas_ativos || '';
  const ativas = estado.tarefas_ativas || [];
  $('#n-tarefas').hidden = !ativas.length;
  $('#n-tarefas').textContent = ativas.length;
  // Contador da aba Comandos também fora dela (a aba só lê as execuções com ela aberta).
  const comandos = ativas.filter((t) => t.tipo === 'comando' || t.tipo === 'terminal').length;
  $('#n-comandos').hidden = !comandos;
  $('#n-comandos').textContent = comandos || '';
  const faixa = $('#faixa-tarefa');
  const rodando = ativas.find((t) => t.status === 'rodando') || ativas[0];
  faixa.hidden = !rodando;
  if (rodando) {
    const fila = ativas.length - 1;
    trocarHtml(faixa, `<span class="ponto info pulsando"></span>
      <span><strong>${rodando.status === 'rodando' ? 'Executando' : 'Na fila'}:</strong> ${esc(rodando.titulo)}
      ${rodando.inicio ? `<span class="suave">· há ${desde(rodando.inicio)}</span>` : ''}
      ${fila > 0 ? `<span class="suave">· mais ${plural(fila, 'tarefa', 'tarefas')}</span>` : ''}</span>
      <button class="btn pequeno" data-ver-tarefa="${esc(rodando.id)}">Ver saída</button>`);
  }
  $('#atualizado').textContent = estado.atualizado ? `Dados de ${dataHora(estado.atualizado)} · atualiza sozinho a cada 5 s` : '';
}

// ---------- atenção ----------
function botaoAcao(a) {
  const attrs = (a.repo ? `data-repo="${esc(a.repo)}"` : `data-id="${esc(a.id)}"`) + (a.log ? ` data-log="${esc(a.log)}"` : '')
    + (a.logs ? ' data-logs="1"' : '') + (a.foco ? ` data-foco="${esc(a.foco)}"` : '');
  return `<button class="btn pequeno ${a.classe || ''}" data-acao="${a.acao}" ${attrs}>${esc(a.rotulo)}</button>`;
}

// Aberto ou recolhido fica no navegador (primeira visita: aberto). Recolher não resolve nada: o bloco só some sem itens.
let atencaoAberta = lembrar('atencao-aberta', '1') === '1';

// Itens que a pessoa já tinha visto ao recolher: { chave: [nivel, quantidade] } (a quantidade só muda no item da aba SQL).
let atencaoVistos = {};
function lerVistos() {
  try {
    const v = JSON.parse(lembrar('atencao-vistos', JSON.stringify(atencaoVistos)));
    if (v && typeof v === 'object' && !Array.isArray(v)) atencaoVistos = v;
  } catch (e) { /* conteúdo estragado: vale o que está na memória */ }
  return atencaoVistos;
}
function gravarVistos(v) {
  atencaoVistos = v;
  guardar('atencao-vistos', JSON.stringify(v));
}
const marcaVisto = (p) => [p.nivel, p.n || 1];

// Sumiu de verdade ou só ainda não carregou? A aba SQL chega ~3 s depois da página, e o que depende das versões
// (git) volta aos poucos quando o painel reinicia.
function aindaNaoCarregou(chave) {
  if (chave === 'sql') return typeof sql === 'undefined' || !sql;
  if (chave === 'busca' || chave.startsWith('alterado:')) return Object.values(estado.repos).some((r) => !r.versao);
  return false;
}

// Vistos que continuam valendo com a lista de agora. Quem melhorou (erro que virou alerta) fica com o nível novo:
// se piorar de novo, conta como novidade.
function vistosAtuais(probs, vistos) {
  const r = {};
  Object.entries(vistos).forEach(([chave, v]) => {
    const p = probs.find((x) => x.chave === chave);
    if (p) r[chave] = novidade(p, vistos) ? v : marcaVisto(p);
    else if (aindaNaoCarregou(chave)) r[chave] = v;
  });
  return r;
}
function novidade(p, vistos) {
  const v = Object.hasOwn(vistos, p.chave) ? vistos[p.chave] : null;
  return !v || (p.nivel === 'erro' && v[0] !== 'erro') || (p.n || 1) > v[1];
}

// Dados velhos ou ainda sem coleta não dizem o que é novo nem o que sumiu.
const atencaoConfiavel = () => !!estado.atualizado && !semConexao() && !monitorParado();

// Com o bloco recolhido: erro novo abre sozinho (e é anunciado); alerta novo só aparece no selo "N novos".
function conferirNovidades(probs) {
  if (atencaoAberta || !atencaoConfiavel()) return;
  const vistos = lerVistos();
  const erros = probs.filter((p) => p.nivel === 'erro' && novidade(p, vistos));
  if (erros.length) {
    atencaoAberta = true;
    guardar('atencao-aberta', '1');
    $('#atencao-fala').textContent = `Precisa de atenção: ${erros.map((p) => p.titulo).join('; ')}`;
    return;
  }
  const atuais = vistosAtuais(probs, vistos);
  if (JSON.stringify(atuais) !== JSON.stringify(vistos)) gravarVistos(atuais);
}

function alternarAtencao() {
  atencaoAberta = !atencaoAberta;
  guardar('atencao-aberta', atencaoAberta ? '1' : '0');
  if (!atencaoAberta) {
    const probs = todosProblemas();
    gravarVistos({ ...vistosAtuais(probs, lerVistos()), ...Object.fromEntries(probs.map((p) => [p.chave, marcaVisto(p)])) });
    $('#atencao-fala').textContent = '';
  }
  desenharAtencao();
}

function desenharAtencao() {
  const probs = todosProblemas();
  conferirNovidades(probs);
  const box = $('#atencao');
  box.hidden = !probs.length;
  if (!probs.length) return;
  const novos = atencaoAberta || !atencaoConfiavel() ? 0 : probs.filter((p) => novidade(p, atencaoVistos)).length;
  $('#atencao-topo').setAttribute('aria-expanded', String(atencaoAberta));
  trocarHtml($('#atencao-resumo'), `<span class="ponto ${nivelMax(probs)}"></span><strong>Precisa de atenção</strong>
    <span class="vg-atencao-total">${probs.length}<span class="vg-so-leitor"> ${probs.length === 1 ? 'item' : 'itens'}</span></span>
    ${novos ? `<span class="selo alerta">${plural(novos, 'novo', 'novos')}</span>` : ''}
    ${atencaoAberta ? '' : `<span class="vg-atencao-previa">${esc(probs[0].titulo)}${probs.length > 1 ? ` · e mais ${probs.length - 1}` : ''}</span>`}`);
  $('#atencao-lista').hidden = !atencaoAberta;
  trocarHtml($('#atencao-lista'), probs.map((p) => `<li>
      <span class="ponto ${p.nivel}"></span>
      <div class="vg-atencao-texto"><strong>${esc(p.titulo)}</strong> <span class="suave">${esc(p.texto)}</span></div>
      <div class="vg-atencao-acoes">${(p.acoes || []).map(botaoAcao).join('')}</div></li>`).join(''));
}

// ---------- título da aba e favicon ----------
// Sem Notification API: exige HTTPS e o painel roda em HTTP pelo IP.
const TITULO_BASE = document.title;
const iconeLink = document.querySelector('link[rel="icon"]');
const ICONE_BASE = iconeLink ? iconeLink.getAttribute('href') : null;
const ICONE_ERRO = ICONE_BASE ? ICONE_BASE.replace(/logo-32\.png$/, 'logo-32-erro.png') : null;

function desenharTitulo() {
  const probs = todosProblemas();
  const erro = nivelMax(probs) === 'erro';
  const prefixo = semConexao() ? '(sem conexão) ' : monitorParado() ? '(dados parados) ' : '';
  document.title = prefixo + (probs.length ? `${erro ? '⚠ ' : ''}(${probs.length}) ${TITULO_BASE}` : TITULO_BASE);
  const icone = erro ? ICONE_ERRO : ICONE_BASE;
  if (iconeLink && iconeLink.getAttribute('href') !== icone) iconeLink.setAttribute('href', icone);
}

// ---------- lista de sistemas ----------
function passaFiltro(s) {
  if (busca) {
    const alvo = `${s.nome} ${s.id} ${s.repo}`.toLowerCase();
    if (!alvo.includes(busca)) return false;
  }
  if (filtro === 'atencao') return problemasDoSistema(s).length > 0;
  if (filtro === 'atualizacao') return temAtualizacao(s);
  if (filtro === 'criticos') return !!s.critico;
  return true;
}

// Testes do GitHub Actions (ci.py): selo curto ao lado da versão.
const ciDe = (repo, qual) => ((estado.repos[repo] || {}).ci || {})[qual] || null;
function seloCi(c, longo = false) {
  if (!c) return '';
  const tit = (t) => esc(`${t}${c.nome ? ` (${c.nome})` : ''}`);
  const link = (cls, txt, t) => (c.url
    ? `<a class="selo ci ${cls}" href="${esc(c.url)}" target="_blank" rel="noopener" title="${tit(t)}">${txt}</a>`
    : `<span class="selo ci ${cls}" title="${tit(t)}">${txt}</span>`);
  if (c.estado === 'sucesso') return link('ok', longo ? '✓ testes passaram' : 'CI ✓', 'Testes do GitHub passaram');
  if (c.estado === 'falha') return link('erro', longo ? '✗ testes falharam' : 'CI ✗', 'Testes do GitHub falharam');
  if (c.estado === 'rodando') return link('info', longo ? 'testes rodando…' : 'CI…', 'Testes do GitHub ainda rodando');
  if (c.estado === 'sem_permissao' && longo) return `<span class="selo ci" title="${esc(c.erro || '')}">sem permissão para ler o CI</span>`;
  if (c.estado === 'sem_ci' && longo) return `<span class="suave">${c.sem_workflow ? 'repositório sem testes no GitHub' : 'testes não rodaram neste commit'}</span>`;
  return '';
}

function celulaVersao(s) {
  const v = versaoDe(s);
  if (!v.existe) return `<span class="suave">${v.existe === false ? 'sem clone' : 'verificando…'}</span>`;
  const h = (estado.repos[s.repo] || {}).homologacao;
  // Na lista, o CI só aparece quando diz algo (falhou ou rodando); "testes passaram" fica na gaveta.
  const ciLista = (c) => (c && c.estado !== 'sucesso' ? seloCi(c) : '');
  const remoto = () => ciLista(ciDe(s.repo, 'remoto'));
  if (h) return `<span class="selo info" title="${esc(h.assunto || '')}">em teste: ${esc(h.curto)}</span> ${remoto()}`;
  if (v.atras) return `<button class="selo info" data-acao="atualizar" data-repo="${esc(s.repo)}" title="Ver o que mudou e atualizar">⬆ ${plural(v.atras, 'atualização', 'atualizações')}</button> ${remoto()}`;
  if (v.alterado) return '<span class="selo alerta">alterado no servidor</span>';
  if (v.frente) return `<span class="selo alerta">${plural(v.frente, 'commit', 'commits')} só aqui</span>`;
  if (v.erro) return '<span class="selo erro">erro no git</span>';
  return `<code title="Na última versão: ${esc(v.assunto)}">${esc(v.curto)}</code><span class="vg-so-leitor">, na última versão</span> ${ciLista(ciDe(s.repo, 'local'))}`;
}

// Quantas pessoas usam o sistema agora (sessoes.py); clicar abre a aba Usuários ativos.
function seloUsuarios(id) {
  const n = ((estado.usuarios_ativos || {}).por_sistema || {})[id];
  if (!n) return '';
  return `<button class="selo usuarios" data-ver-usuarios="${esc(id)}" title="Ver quem está usando agora">● ${n} ${n === 1 ? 'usuário' : 'usuários'}</button>`;
}

const SETA_DIREITA = '<svg class="vg-seta" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';
const nivelLinha = (sit) => (sit.nivel === 'erro' || sit.nivel === 'alerta' ? ` nivel-${sit.nivel}` : '');
const estadoLinha = (sit) => `<div class="vg-sis-estado" title="${esc(sit.texto + (sit.detalhe ? ` · ${sit.detalhe}` : ''))}"><span class="estado-txt ${sit.nivel}">${esc(sit.texto)}</span>${
  sit.detalhe ? `<span class="suave"> · ${esc(sit.detalhe)}</span>` : ''}</div>`;
const recursosLinha = (st) => (st.estado === 'running' && st.ram_mb != null
  ? `<span title="CPU · memória">${numero(st.cpu, 1)}% · ${memoria(st.ram_mb)}</span>` : '');

function linhaSistema(s) {
  const st = s.status || {};
  const sit = situacao(s);
  const ocupado = !!s.tarefa;
  let rapida = '';
  // aria-label com o nome do sistema: 20 botões "Reiniciar" iguais não dizem nada a quem usa leitor de tela.
  const nome = esc(s.nome);
  if (ocupado) rapida = '<button class="btn pequeno" disabled>Em andamento…</button>';
  else if (s.painel) rapida = '';
  else if (st.estado === 'stopped') rapida = `<button class="btn pequeno primario" data-acao="iniciar" data-id="${esc(s.id)}" aria-label="Iniciar ${nome}">Iniciar</button>`;
  else if (st.estado === 'running') rapida = `<button class="btn pequeno" data-acao="reiniciar" data-id="${esc(s.id)}" aria-label="Reiniciar ${nome}">Reiniciar</button>`;
  const porta = st.porta
    ? `<a href="${esc(urlSistema(s.id, st.porta))}" target="_blank" rel="noopener" title="Abrir o sistema">:${esc(st.porta)} ↗</a>`
    : `<span class="suave">${s.porta || s.porta_teste ? '—' : 'sem porta'}</span>`;
  const tags = [
    st.modo === 'teste' ? '<span class="selo info">teste</span>' : '',
    s.painel ? '<span class="selo info">este painel</span>' : '',
    seloUsuarios(s.id),
  ].join('');
  return `<div class="vg-sis${nivelLinha(sit)}${s.id === detalheId ? ' selecionado' : ''}" data-sis="${esc(s.id)}" tabindex="0">
    <span class="ponto ${sit.nivel}${sit.pulsando ? ' pulsando' : ''}"></span>
    <div class="vg-sis-nome"><strong title="${nome}">${nome}</strong>${tags}</div>
    ${estadoLinha(sit)}
    <div class="vg-sis-porta">${porta}</div>
    <div class="vg-sis-recursos">${recursosLinha(st)}</div>
    <div class="vg-sis-versao">${celulaVersao(s)}</div>
    <div class="vg-sis-acoes">${rapida}<button class="vg-ir" data-acao="detalhes" data-id="${esc(s.id)}" aria-label="Detalhes de ${nome}" title="Detalhes">${SETA_DIREITA}</button></div>
  </div>`;
}

function passaFiltroExterno(x) {
  if (busca && !`${x.nome} ${x.id}`.toLowerCase().includes(busca)) return false;
  if (filtro === 'atencao') return problemasExterno(x).length > 0;
  return filtro === 'todos';
}

// Só leitura: sem botões e sem gaveta (o painel não controla esses sistemas).
function linhaExterno(x) {
  const st = x.status || {};
  const sit = situacaoExterno(x);
  const portas = (st.portas || []).map((p) => `<span class="selo ${p.ok ? 'ok' : 'erro'}" title="porta ${esc(p.porta)} ${p.ok ? 'responde' : 'fechada'}">:${esc(p.porta)}</span>`).join(' ');
  return `<div class="vg-sis externo${nivelLinha(sit)}">
    <span class="ponto ${sit.nivel}"></span>
    <div class="vg-sis-nome"><strong title="${esc(x.observacao || x.nome)}">${esc(x.nome)}</strong>${x.observacao ? `<span class="suave">${esc(x.observacao)}</span>` : ''}</div>
    ${estadoLinha(sit)}
    <div class="vg-sis-porta">${portas || '<span class="suave">—</span>'}</div>
    <div class="vg-sis-recursos">${recursosLinha(st)}</div>
    <div class="vg-sis-versao"></div>
    <div class="vg-sis-acoes"></div>
  </div>`;
}

function desenharGrupos() {
  const visiveis = estado.servicos.filter(passaFiltro);
  const externos = estado.externos || [];
  const externosVisiveis = externos.filter(passaFiltroExterno);
  const grupos = [
    ['Críticos', 'não podem ficar parados', visiveis.filter((s) => s.critico), linhaSistema],
    ['Demais sistemas', '', visiveis.filter((s) => !s.critico), linhaSistema],
    ['Outros (fora do gerenciador)', 'só leitura', externosVisiveis, linhaExterno],
  ].filter(([, , l]) => l.length);
  const contagem = {
    todos: estado.servicos.length + externos.length,
    atencao: estado.servicos.filter((s) => problemasDoSistema(s).length).length + externos.filter((x) => problemasExterno(x).length).length,
    atualizacao: estado.servicos.filter(temAtualizacao).length,
    criticos: estado.servicos.filter((s) => s.critico).length,
  };
  $$('.chip[data-filtro]').forEach((c) => {
    const rotulo = c.textContent.replace(/\s*\d+$/, '');
    c.innerHTML = `${esc(rotulo)} <span class="n">${contagem[c.dataset.filtro]}</span>`;
    marcar(c, c.dataset.filtro === filtro);
  });
  trocarHtml($('#grupos'), grupos.length
    ? grupos.map(([titulo, sub, lista, linha]) => `<div>
        <div class="vg-grupo-titulo"><h2>${titulo}</h2><span>${sub ? sub + ' · ' : ''}${lista.length}</span></div>
        <div class="cartao vg-lista">${lista.map(linha).join('')}</div></div>`).join('')
    : `<div class="cartao vazio">${filtro === 'atencao' ? '✓ Nenhum sistema precisa de atenção.' : filtro === 'atualizacao' ? '✓ Todos os sistemas estão na última versão.' : 'Nenhum sistema encontrado.'}</div>`);
}

// ---------- gaveta de detalhes ----------
// Com a gaveta aberta, o que fica atrás dela sai do Tab e do leitor de tela (inert); os <dialog> abertos por
// cima dela (confirmações, usuários) ficam fora desta lista.
const FUNDO_DA_GAVETA = ['header.topo', '#lateral', '#conteudo', '#campo'];
let origemDetalhe = null; // quem abriu a gaveta: o foco volta para ele ao fechar
const fundoInerte = (sim) => FUNDO_DA_GAVETA.forEach((sel) => { const el = $(sel); if (el) el.inert = sim; });

function abrirDetalhe(id, log = null, focoLogs = false) {
  fecharUsoMaquina();
  const fechada = $('#detalhe').hidden;
  const outro = id !== detalheId;
  if (fechada) origemDetalhe = document.activeElement;
  detalheId = id;
  $('#detalhe').hidden = false;
  $('#fundo-gaveta').hidden = false;
  fundoInerte(true);
  if (outro) { historicoDetalhe = null; $('#log-busca').value = ''; nivelLog(false); limparUsoDetalhe(); }
  desenharDetalhe();
  if (!detalheId) return; // o sistema sumiu da lista: desenharDetalhe já fechou a gaveta
  desenharGrupos();
  // Logs recolhidos, para as informações e as ações caberem na tela; abrem sozinhos com "Ver logs" ou
  // quando o sistema escreveu erro novo no log.
  const en = (servico(id).status || {}).erros_novos;
  const erroNovo = (fechada || outro) && en && en.n > 0;
  if (focoLogs || log || erroNovo) abrirLogs(true, log || (erroNovo ? en.arquivo : null));
  else if (fechada || outro) abrirLogs(false);
  carregarHistoricoDetalhe();
  if (outro) carregarUsoDetalhe();
  if (fechada) $('#detalhe').focus({ preventScroll: true });
  // "Ver logs": no celular a gaveta rola inteira e os logs ficam lá embaixo.
  if (focoLogs) $('#detalhe .gaveta-logs').scrollIntoView({ block: 'start' });
}

// Bloco de uso (CPU/memória) da gaveta: fica fora de #detalhe-corpo (redesenhado a cada 5 s) para
// o gráfico não perder o cursor nem o foco do teclado.
const graficoCpuDetalhe = criarGrafico('CPU', pct);
const graficoRamDetalhe = criarGrafico('memória', memoria);
let horasUso = lembrar('uso-horas', '24') === '168' ? 168 : 24;
let usoDetalhe = null; // { id, horas, dados }
const blocoUso = $('#detalhe-uso');
blocoUso.innerHTML = `<div class="bloco-topo"><h3>Uso de CPU e memória</h3>
    <div class="alternar" role="group" aria-label="Período"><button data-horas="24">24 h</button><button data-horas="168">7 dias</button></div></div>
  <div class="uso-serie"><div class="uso-rotulo"><span>CPU</span><span class="suave" data-legenda="cpu"></span></div><div data-grafico="cpu"></div></div>
  <div class="uso-serie"><div class="uso-rotulo"><span>Memória</span><span class="suave" data-legenda="ram"></span></div><div data-grafico="ram"></div></div>
  <p class="uso-marcas suave"><span class="marca-chave"></span> reinício do servidor <span class="marca-chave reinicio"></span> reinício automático do sistema</p>`;
blocoUso.querySelector('[data-grafico="cpu"]').replaceWith(graficoCpuDetalhe.el);
blocoUso.querySelector('[data-grafico="ram"]').replaceWith(graficoRamDetalhe.el);

function limparUsoDetalhe() {
  usoDetalhe = null;
  graficoCpuDetalhe.limpar();
  graficoRamDetalhe.limpar();
  blocoUso.querySelectorAll('[data-legenda]').forEach((el) => { el.textContent = ''; });
}

function desenharUsoDetalhe() {
  blocoUso.querySelectorAll('[data-horas]').forEach((b) => marcar(b, Number(b.dataset.horas) === horasUso));
  if (!usoDetalhe) return;
  const { dados, horas } = usoDetalhe;
  const legenda = (r, f) => (r ? `média ${f(r.media)} · pico ${f(r.pico)} (${dataHora(new Date(r.quando).toISOString())})` : '');
  const rc = graficoCpuDetalhe.desenhar(dados, { idx: 1, max: { minimo: 5 }, horas });
  const rr = graficoRamDetalhe.desenhar(dados, { idx: 3, max: { minimo: 100 }, horas });
  blocoUso.querySelector('[data-legenda="cpu"]').textContent = legenda(rc, pct);
  blocoUso.querySelector('[data-legenda="ram"]').textContent = legenda(rr, memoria);
  blocoUso.querySelector('.uso-marcas').hidden = !(dados.marcas || []).length;
}

async function carregarUsoDetalhe() {
  const id = detalheId;
  const horas = horasUso;
  if (!id) return;
  try {
    const dados = await api(`/api/historico?alvo=${encodeURIComponent(id)}&horas=${horas}`);
    if (id !== detalheId || horas !== horasUso) return;
    usoDetalhe = { id, horas, dados };
    desenharUsoDetalhe();
  } catch (e) { /* fica o que tinha */ }
}

function celulaHttp(st, health) {
  const h = st.http;
  if (st.estado !== 'running' || !st.porta_ok) return '';
  if (!h) return `<span class="suave">verificando <code>${esc(health.caminho || '/')}</code>…</span>`;
  const selo = h.ok ? `<span class="selo ok">${h.status ? `HTTP ${esc(h.status)}` : 'ok'}</span>`
    : `<span class="selo erro">${h.status ? `HTTP ${esc(h.status)}` : 'sem resposta'}</span>`;
  return `${selo} ${esc(numero(h.ms))} ms <span class="suave">· <code>${esc(h.caminho)}</code> · ${dataHora(h.quando)}</span>`;
}

function fecharDetalhe() {
  const id = detalheId;
  const ativo = document.activeElement;
  const voltarFoco = !ativo || ativo === document.body || $('#detalhe').contains(ativo);
  detalheId = null;
  $('#detalhe').hidden = true;
  $('#fundo-gaveta').hidden = true;
  fundoInerte(false);
  abrirLogs(false);
  if (estado) desenharGrupos();
  // O foco volta para quem abriu; se ele foi redesenhado nesse meio-tempo, para a linha do sistema.
  if (voltarFoco) {
    const alvo = origemDetalhe && origemDetalhe.isConnected && origemDetalhe !== document.body ? origemDetalhe
      : id && $(`[data-sis="${CSS.escape(id)}"]`);
    if (alvo) alvo.focus();
  }
  origemDetalhe = null;
}

function desenharDetalhe() {
  const s = servico(detalheId);
  if (!s) { fecharDetalhe(); return; }
  const st = s.status || {};
  const sit = situacao(s);
  const v = versaoDe(s);
  const repo = estado.repos[s.repo] || {};
  const ocupado = !!s.tarefa || !!repo.tarefa;
  const rodando = st.estado === 'running';
  $('#detalhe-titulo').textContent = s.nome;
  $('#detalhe-sub').innerHTML = `${esc(s.id)} · ${esc(s.tipo)} · repositório <code>${esc(s.repo)}</code>
    ${s.critico ? ' <span class="selo alerta">crítico</span>' : ''}${st.modo === 'teste' ? ' <span class="selo info">teste</span>' : ''}`;

  const acoes = [];
  if (st.porta && rodando) acoes.push(`<a class="btn primario" href="${esc(urlSistema(s.id, st.porta))}" target="_blank" rel="noopener">Abrir sistema ↗</a>`);
  if (s.painel) {
    acoes.push(`<button class="btn" data-acao="atualizar" data-repo="${esc(s.repo)}" ${ocupado || !v.existe ? 'disabled' : ''}>Atualizar infra (scripts)</button>`);
    if (estado.painel_servico) acoes.push('<button class="btn" data-acao="reiniciar-painel">Reiniciar painel</button>');
  } else if (instalado(s)) {
    if (!rodando) acoes.push(`<button class="btn primario" data-acao="iniciar" data-id="${esc(s.id)}" ${ocupado ? 'disabled' : ''}>Iniciar</button>`);
    if (rodando) acoes.push(`<button class="btn" data-acao="reiniciar" data-id="${esc(s.id)}" ${ocupado ? 'disabled' : ''}>Reiniciar</button>`);
    if (rodando) acoes.push(`<button class="btn perigo" data-acao="parar" data-id="${esc(s.id)}" ${ocupado ? 'disabled' : ''}>Parar</button>`);
    acoes.push(`<button class="btn" data-acao="atualizar" data-repo="${esc(s.repo)}" ${ocupado || !v.existe || v.erro ? 'disabled' : ''}>
      ${v.atras ? `Atualizar (${plural(v.atras, 'nova', 'novas')})` : 'Atualizar do GitHub'}</button>`);
  }
  if (s.usuarios && instalado(s)) acoes.push(`<button class="btn" data-usuarios="${esc(s.id)}">Usuários</button>`);  // painel-usuarios.js

  const dado = (rotulo, valor) => `<div><dt>${rotulo}</dt><dd>${valor || '<span class="suave">—</span>'}</dd></div>`;
  const dados = [
    dado('Serviço do Windows', `<code>empresa-${esc(s.id)}</code>`),
    dado('Modo', st.modo === 'teste' ? 'teste' : st.modo === 'producao' ? 'produção' : ''),
    dado('Porta', st.porta ? `${esc(st.porta)} ${st.porta_ok === true ? '<span class="selo ok">responde</span>' : st.porta_ok === false ? '<span class="selo erro">fechada</span>' : ''}` : 'sem porta (bot)'),
    s.health ? dado('Resposta HTTP', celulaHttp(st, s.health)) : '',
    dado('No ar desde', rodando && st.desde ? `${dataHora(st.desde)} <span class="suave">(${desde(st.desde)})</span>` : ''),
    dado('CPU / memória', rodando && st.ram_mb != null ? `${numero(st.cpu, 1)}% · ${memoria(st.ram_mb)}` : ''),
    dado('Reinícios não pedidos (24h)', st.reinicios_24h == null ? '' : `${st.reinicios_24h}${st.ultimo_reinicio ? ` <span class="suave">· último ${dataHora(st.ultimo_reinicio)}</span>` : ''}`),
    dadoBoot(s),
  ].join('');

  let versao = '';
  if (v.existe) {
    const infoBusca = v.ultima_busca ? `Última busca no GitHub: ${dataHora(new Date(v.ultima_busca * 1000).toISOString())}` : 'Ainda não buscou no GitHub';
    versao = `<p>Em produção: <code>${esc(v.curto)}</code> ${esc(v.assunto)} <span class="suave">(${dataHora(v.data)})</span></p>`;
    if (v.atras) {
      versao += `<div class="caixa info"><strong>${plural(v.atras, 'atualização', 'atualizações')} no GitHub</strong> ${seloCi(ciDe(s.repo, 'remoto'), true)}
        <ul class="commits">${(v.novos || []).map((c) => `<li><code>${esc(c.curto)}</code><span>${esc(c.assunto)}</span><span class="suave">${esc(c.autor)} · ${dataHora(c.data)}</span></li>`).join('')}</ul></div>`;
    } else if (v.atras === 0 && !v.alterado) {
      versao += `<div class="caixa ok">✓ Igual ao GitHub. ${seloCi(ciDe(s.repo, 'local'), true)}</div>`;
    }
    versao += blocoHomologacao(s, repo, v, ocupado);
    if (v.alterado) versao += '<div class="caixa alerta">Há arquivos versionados alterados direto no servidor: o "Atualizar" fica bloqueado.</div>';
    if (v.erro_busca) versao += `<div class="caixa alerta">Falha ao buscar no GitHub: ${esc(v.erro_busca)}</div>`;
    const irmaos = repo.servicos ? repo.servicos.filter((id) => id !== s.id).map((id) => (servico(id) || {}).nome || id) : [];
    if (irmaos.length) versao += `<p class="suave">Mesmo repositório de: ${esc(irmaos.join(', '))} — atualizam juntos.</p>`;
    versao += `<p class="suave">${infoBusca}</p>`;
  } else {
    versao = '<p class="suave">Sem clone git deste sistema.</p>';
  }

  trocarHtml($('#detalhe-corpo'), `
    <div class="caixa ${sit.nivel === 'neutro' ? 'info' : sit.nivel}"><strong>${esc(sit.texto)}</strong>${sit.detalhe ? ` — ${esc(sit.detalhe)}` : ''}</div>
    ${s.observacao ? `<p class="suave">${esc(s.observacao)}</p>` : ''}
    ${acoes.length ? `<div class="bloco"><div class="acoes-grandes">${acoes.join('')}</div></div>` : ''}
    <div class="bloco"><h3>Informações</h3><dl class="dados">${dados}</dl></div>
    <div class="bloco"><h3>Versão</h3>${versao}</div>
    <div class="bloco"><h3>Últimas ações</h3>${blocoHistorico(s, ocupado)}</div>`);
  $('#detalhe-uso').hidden = !instalado(s);
}

// Deploy em duas etapas (homologacao.py): versão nova numa cópia, na porta de teste, antes da produção.
function blocoHomologacao(s, repo, v, ocupado) {
  const h = repo.homologacao;
  const podeTestar = (repo.homologavel || []).includes(s.id);
  if (!h) {
    const motivo = (repo.sem_teste || {})[s.id];
    if (v.atras && motivo && instalado(s)) {
      return `<div class="caixa homolog"><span><strong>Sem teste em paralelo:</strong> ${esc(s.nome)} ${esc(motivo)}.
        Para liberar, o TI cadastra "env_teste" no servicos.json (ou "seguro_em_teste": true, se o sistema só lê).</span></div>`;
    }
    if (!v.atras || !podeTestar || !instalado(s)) return '';
    return `<div class="caixa homolog"><span><strong>Testar antes de publicar:</strong> sobe a versão ${esc(v.remoto_curto || 'nova')} numa cópia separada,
        na porta de teste${s.porta ? ` (${esc(s.porta_teste)})` : ''}${s.critico && !s.porta ? ', com DRY_RUN (não envia nada)' : ''} e com uma cópia dos dados. A produção não é tocada.</span>
      <div class="acoes-grandes"><button class="btn" data-acao="homologar" data-repo="${esc(s.repo)}" ${ocupado ? 'disabled' : ''}>Testar versão nova</button></div></div>`;
  }
  const sit = { preparando: ['info', 'Preparando o teste…'], pronto: ['ok', 'Pronto para conferir'], falhou: ['erro', 'O teste falhou'] }[h.situacao] || ['info', h.situacao];
  const servicos = (h.servicos || []).map((t) => {
    const no = t.estado === 'running' && t.porta_ok !== false;
    const est = t.estado === 'running' ? (t.porta_ok === false ? 'não responde' : 'no ar') : t.estado === 'stopped' ? 'parado' : t.estado || 'não instalado';
    const abrir = t.porta && no ? ` <a href="${esc(urlSistema(t.id, t.porta))}" target="_blank" rel="noopener">abrir :${esc(t.porta)} ↗</a>` : '';
    return `<li>${esc(t.nome)}: <span class="${no ? 'c-ok' : 'c-alerta'}">${esc(est)}</span>${abrir}</li>`;
  }).join('');
  const parado = (h.servicos || []).some((t) => t.estado !== 'running') && h.situacao === 'pronto';
  return `<div class="caixa ${sit[0]} homolog"><span><strong>Em teste: <code>${esc(h.curto)}</code></strong> ${esc(h.assunto || '')}
      <span class="suave">· ${dataHora(h.criado)}${h.por ? ` por ${esc(h.por)}` : ''}</span></span>
    <span><strong>${esc(sit[1])}</strong>${h.erro ? ` — ${esc(h.erro)}` : ''}${h.tarefa ? ` <button class="btn pequeno fantasma" data-ver-tarefa="${esc(h.tarefa)}">ver saída</button>` : ''}</span>
    ${servicos ? `<ul>${servicos}</ul>` : ''}
    ${parado ? '<span class="suave">Serviço de teste parado (o reinício das 05:00 não sobe a homologação): teste de novo ou descarte.</span>' : ''}
    <div class="acoes-grandes">
      ${h.situacao === 'pronto' && !parado ? `<button class="btn primario" data-acao="publicar" data-repo="${esc(s.repo)}" ${ocupado ? 'disabled' : ''}>Publicar em produção</button>` : ''}
      ${h.situacao !== 'preparando' ? `<button class="btn" data-acao="homologar" data-repo="${esc(s.repo)}" ${ocupado ? 'disabled' : ''}>Testar de novo</button>` : ''}
      <button class="btn perigo" data-acao="descartar-teste" data-repo="${esc(s.repo)}" ${ocupado ? 'disabled' : ''}>Descartar teste</button>
    </div></div>`;
}

function dadoBoot(s) {
  const b = estado.boot_resumo;
  const e = b && b.servicos[s.id];
  if (!e) return '';
  const cls = { ok: 'ok', nao: 'erro', esperando: 'info' }[e.estado];
  const txt = esc(textoBootServico(e, b));
  const texto = cls ? `<span class="selo ${cls}">${txt}</span>` : `<span class="suave">${txt}</span>`;
  return `<div><dt>Após o reinício do servidor</dt><dd>${texto}${e.voltou && e.estado === 'ok' ? ` <span class="suave">· ${dataHora(e.voltou)}</span>` : ''}</dd></div>`;
}

const alvoDoSistema = (s) => `servico:${s.id},repo:${s.repo}`;

async function carregarHistoricoDetalhe() {
  const s = detalheId && servico(detalheId);
  if (!s) return;
  try {
    const { tarefas } = await api(`/api/tarefas?alvo=${encodeURIComponent(alvoDoSistema(s))}`);
    if (s.id !== detalheId) return;
    const antes = JSON.stringify(historicoDetalhe && historicoDetalhe.tarefas);
    historicoDetalhe = { id: s.id, tarefas };
    if (JSON.stringify(tarefas) !== antes) desenharDetalhe();
    // "Refazer ou voltar" do "Precisa de atenção": leva direto à caixa da tarefa interrompida.
    const caixa = focoDetalhe && document.querySelector(`#detalhe .caixa.${focoDetalhe}`);
    if (caixa) caixa.scrollIntoView({ block: 'center' });
    focoDetalhe = null;
  } catch (e) { /* a gaveta continua com o que tinha */ }
}

// Tarefas que trocam o código de produção ("publicar" = atualizar para o commit testado) e as que dá para
// refazer depois de um reinício do painel no meio (app.py: DESFAZIVEIS e REFAZIVEIS).
const DESFAZIVEIS = ['atualizar', 'publicar'];
const REFAZIVEIS = ['atualizar', 'publicar', 'voltar', 'homologar'];
const podeVoltarTarefa = (t) => DESFAZIVEIS.includes(t.tipo) && t.meta && t.meta.antes && t.meta.depois
  && t.meta.antes !== t.meta.depois && !t.meta.voltou_para && !['fila', 'rodando'].includes(t.status);

// Atualização que pode ser desfeita: a última mudança de código do repositório (atualizar/publicar/voltar que
// chegou a trocar o commit) precisa ser uma atualização ou publicação, e nada pode estar rodando no repositório.
function atualizacaoParaVoltar(s, tarefas, ocupado) {
  const doRepo = tarefas.filter((t) => t.alvos.includes(`repo:${s.repo}`));
  if (ocupado || doRepo.some((t) => ['fila', 'rodando'].includes(t.status))) return null;
  const ultima = doRepo.find((t) => [...DESFAZIVEIS, 'voltar'].includes(t.tipo) && t.meta && t.meta.depois);
  // Se a atualização já voltou sozinha (voltou_para), o código está na versão anterior: nada a desfazer.
  return ultima && podeVoltarTarefa(ultima) ? ultima : null;
}

// Última tarefa de deploy do repositório que o reinício do painel deixou pela metade (e nada veio depois).
function interrompidaDoRepo(repo, tarefas) {
  const doRepo = tarefas.filter((t) => t.alvos.includes(`repo:${repo}`));
  const ultima = doRepo[0];
  return ultima && ultima.status === 'interrompida' && REFAZIVEIS.includes(ultima.tipo) ? ultima : null;
}

function caixaInterrompida(t, ocupado) {
  const voltar = podeVoltarTarefa(t);
  const onde = t.meta && t.meta.depois
    ? `O código já estava em <code>${esc(t.meta.depois.slice(0, 7))}</code>, mas os sistemas podem não ter sido reinstalados.`
    : 'Ela parou antes de trocar o código de produção.';
  return `<div class="caixa alerta interrompida"><span><strong>${esc(t.titulo)}</strong> foi interrompida (o painel reiniciou no meio, ${dataHora(t.fim || t.criada)}). ${onde}</span>
    <div class="acoes-grandes">
      <button class="btn primario" data-refazer="${esc(t.id)}" ${ocupado ? 'disabled' : ''}>Refazer</button>
      ${voltar ? `<button class="btn" data-voltar="${esc(t.id)}" ${ocupado ? 'disabled' : ''}>Voltar para ${esc(t.meta.antes.slice(0, 7))}</button>` : ''}
      <button class="btn pequeno fantasma" data-ver-tarefa="${esc(t.id)}">ver saída</button>
    </div></div>`;
}

function blocoHistorico(s, ocupado) {
  if (!historicoDetalhe || historicoDetalhe.id !== s.id) return '<p class="suave">carregando…</p>';
  const { tarefas } = historicoDetalhe;
  if (!tarefas.length) return '<p class="suave">Nenhuma ação registrada para este sistema.</p>';
  const voltar = atualizacaoParaVoltar(s, tarefas, ocupado);
  const interrompida = interrompidaDoRepo(s.repo, tarefas);
  const itens = tarefas.slice(0, 5).map((t) => {
    const [rot] = sitTarefa(t);
    return `<li>${pontoTarefa(t)}
      <div class="hist-texto"><strong>${esc(t.titulo)}</strong>
        <span class="suave">${dataHora(t.criada)} · ${esc(rot)}${duracaoTarefa(t) ? ` · ${duracaoTarefa(t)}` : ''}${t.meta && t.meta.por ? ` · ${esc(t.meta.por)}` : ''}</span>
        ${t.resultado ? `<span class="hist-resultado">${esc(t.resultado)}</span>` : ''}</div>
      <button class="btn pequeno fantasma" data-ver-tarefa="${esc(t.id)}">ver saída</button></li>`;
  }).join('');
  const botao = interrompida ? caixaInterrompida(interrompida, ocupado) : voltar
    ? `<div class="caixa info hist-voltar"><span>Última atualização: <code>${esc(voltar.meta.antes.slice(0, 7))}</code> → <code>${esc(voltar.meta.depois.slice(0, 7))}</code> (${dataHora(voltar.criada)})</span>
        <button class="btn pequeno" data-voltar="${esc(voltar.id)}">Voltar para ${esc(voltar.meta.antes.slice(0, 7))}</button></div>` : '';
  return `${botao}<ul class="hist-lista">${itens}</ul>`;
}

// ---------- logs ----------
// Mesmas palavras que o monitor conta como erro (monitor.py, RE_ERRO).
const RE_LOG_ERRO = /\b(?:ERROR|CRITICAL|FATAL|ERRO)\b|Traceback|Exception|\b\w*Error:|\b[Ee]rro\b/;
const RE_LOG_AVISO = /\b(?:WARNING|WARN)\b|Warning:/;
let logLinhas = [];
let logNiveis = []; // 'erro' | 'aviso' | '' por linha (o traceback inteiro conta como erro)
let logSoProblemas = false;
let logAlvos = []; // linhas para onde ↑/↓ pulam: achados da busca ou o início de cada erro
let logPos = -1;
let logPendente = null; // leitura nova guardada enquanto a pessoa lê mais acima ou seleciona texto
let logGrudado = true; // a pessoa está no fim do log: linhas novas e mudança de tamanho mantêm lá

const preLog = $('#log-texto');
const plural = (n, um, varios) => `${numero(n)} ${n === 1 ? um : varios}`;

function mensagemLog(texto) {
  logLinhas = [];
  logNiveis = [];
  logAlvos = [];
  logPos = -1;
  logPendente = null;
  logGrudado = true;
  preLog.textContent = texto;
  $('#log-contagem').textContent = '';
  $('#log-nav').hidden = true;
  $('#log-fim').hidden = true;
}

function niveisLog(linhas) {
  let traceback = false;
  return linhas.map((l) => {
    if (l.startsWith('Traceback (most recent call last)')) { traceback = true; return 'erro'; }
    if (traceback) {
      if (/^\s/.test(l) && l.trim()) return 'erro';
      traceback = false;
      // Linha da exceção, que fecha o traceback (sem confundir com a próxima linha de log com data).
      if (l.trim() && !/^\d{4}-\d\d-\d\d/.test(l)) return 'erro';
    }
    return RE_LOG_ERRO.test(l) ? 'erro' : RE_LOG_AVISO.test(l) ? 'aviso' : '';
  });
}

function linhaLog(i, reTermo) {
  const linha = logLinhas[i];
  const nivel = logNiveis[i];
  // O texto do log pode ter HTML: tudo passa por esc(); split com grupo deixa os achados nos índices ímpares.
  const html = reTermo
    ? linha.split(reTermo).map((p, k) => (k % 2 ? `<mark>${esc(p)}</mark>` : esc(p))).join('')
    : esc(linha);
  return `<div class="l${nivel ? ` l-${nivel}` : ''}" data-i="${i}">${html}</div>`;
}

const logNoFim = () => preLog.scrollTop + preLog.clientHeight >= preLog.scrollHeight - 30;
function selecionandoLog() {
  const s = getSelection();
  return !!s && !s.isCollapsed && preLog.contains(s.anchorNode);
}

function desenharLog() {
  const termo = $('#log-busca').value.trim();
  const t = termo.toLowerCase();
  const reTermo = termo ? new RegExp(`(${termo.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi') : null;
  const total = logLinhas.length;
  const filtrando = !!t || logSoProblemas;
  const achou = logLinhas.map((l, i) => (!t || l.toLowerCase().includes(t)) && (!logSoProblemas || !!logNiveis[i]));
  const ctx = filtrando && $('#log-contexto').checked ? 3 : 0;
  const visivel = achou.map(() => !filtrando);
  if (filtrando) {
    achou.forEach((a, i) => {
      if (a) for (let j = Math.max(0, i - ctx); j <= Math.min(total - 1, i + ctx); j++) visivel[j] = true;
    });
  }
  const inicioErro = (i) => logNiveis[i] === 'erro' && logNiveis[i - 1] !== 'erro';
  const nErros = logNiveis.filter((_, i) => inicioErro(i)).length;
  const nAvisos = logNiveis.filter((n) => n === 'aviso').length;
  logAlvos = logLinhas.map((_, i) => i).filter((i) => (t ? achou[i] : inicioErro(i)));
  logPos = -1;

  const partes = [filtrando ? `${numero(achou.filter(Boolean).length)} de ${plural(total, 'linha', 'linhas')}` : plural(total, 'linha', 'linhas')];
  if (nErros) partes.push(`<span class="c-erro">${plural(nErros, 'erro', 'erros')}</span>`);
  if (nAvisos) partes.push(`<span class="c-aviso">${plural(nAvisos, 'aviso', 'avisos')}</span>`);
  $('#log-contagem').innerHTML = total ? partes.join(' · ') : '';
  desenharNavLog();

  if (!total) { preLog.textContent = '(vazio)'; return; }
  if (!visivel.some(Boolean)) {
    preLog.textContent = t ? 'Nenhuma linha com esse texto.' : 'Nenhum erro ou aviso nestas linhas.';
    return;
  }
  const html = [];
  let anterior = -1;
  const corte = (n) => `<div class="l l-corte">⋯ ${plural(n, 'linha escondida', 'linhas escondidas')}</div>`;
  visivel.forEach((v, i) => {
    if (!v) return;
    if (i !== anterior + 1) html.push(corte(i - anterior - 1));
    html.push(linhaLog(i, reTermo));
    anterior = i;
  });
  if (anterior < total - 1) html.push(corte(total - 1 - anterior));
  trocarHtml(preLog, html.join(''));
}

function desenharNavLog() {
  const busca = !!$('#log-busca').value.trim();
  const n = logAlvos.length;
  $('#log-nav').hidden = !n;
  $('#log-pos').textContent = logPos < 0
    ? (busca ? plural(n, 'achado', 'achados') : `pular ${n === 1 ? 'para o erro' : 'entre erros'}`)
    : `${busca ? 'achado' : 'erro'} ${numero(logPos + 1)} de ${numero(n)}`;
}

// ↑ a partir do fim vai para o erro/achado mais recente; depois anda um a um, dando a volta.
function pularLog(passo) {
  if (logPendente) mostrarLinhas(logPendente);
  const n = logAlvos.length;
  if (!n) return;
  logPos = logPos < 0 ? (passo < 0 ? n - 1 : 0) : (logPos + passo + n) % n;
  preLog.querySelectorAll('.l-atual').forEach((el) => el.classList.remove('l-atual'));
  const el = preLog.querySelector(`[data-i="${logAlvos[logPos]}"]`);
  if (el) {
    el.classList.add('l-atual');
    preLog.scrollTop = el.offsetTop - preLog.clientHeight / 3;
  }
  desenharNavLog();
  desenharBotaoFim();
}

function desenharBotaoFim() {
  const b = $('#log-fim');
  b.hidden = !logLinhas.length || (logGrudado && !logPendente);
  if (b.hidden) return;
  let txt = '↓ Ir para o fim';
  if (logPendente) {
    const k = logPendente.lastIndexOf(logLinhas[logLinhas.length - 1]);
    const novas = k >= 0 ? logPendente.length - 1 - k : 0;
    txt = novas > 0 ? `↓ ${plural(novas, 'linha nova', 'linhas novas')}` : '↓ Há linhas novas';
  }
  b.textContent = txt;
}

function mostrarLinhas(linhas, irParaFim = false) {
  const noFim = irParaFim || logGrudado;
  logLinhas = linhas;
  logNiveis = niveisLog(linhas);
  logPendente = null;
  desenharLog();
  if (noFim) { preLog.scrollTop = preLog.scrollHeight; logGrudado = true; }
  desenharBotaoFim();
}

function caminhoLog(id, nome) {
  return `/api/servicos/${encodeURIComponent(id)}/logs/${encodeURIComponent(nome)}`;
}

// Logs recolhidos: só o título fica na gaveta e nada é lido do servidor.
let logsAbertos = false;
function abrirLogs(sim, preferido = null) {
  if (sim && document.body.classList.contains('perfil-leitura')) return; // logs: só operador e admin
  logsAbertos = sim;
  $('#detalhe').classList.toggle('logs-recolhidos', !sim);
  $('#log-abrir').setAttribute('aria-expanded', String(sim));
  $('#log-abrir').title = sim ? 'Recolher os logs' : 'Mostrar os logs';
  if (sim && detalheId) { carregarListaLogs(preferido); return; }
  $('#log-arquivo').innerHTML = '';
  $('#log-baixar').hidden = true;
  $('.gaveta-logs').classList.add('sem-arquivo');
  mensagemLog('');
}

async function carregarListaLogs(preferido = null) {
  const id = detalheId;
  const sel = $('#log-arquivo');
  // Sem arquivo na lista (lendo pela 1ª vez ou nenhum log): o seletor vazio e os filtros ficam escondidos.
  const area = $('.gaveta-logs');
  area.classList.toggle('sem-arquivo', !sel.options.length);
  mensagemLog('carregando…');
  $('#log-baixar').hidden = true;
  try {
    const { arquivos } = await api(`/api/servicos/${encodeURIComponent(id)}/logs`);
    if (id !== detalheId || !logsAbertos) return;
    area.classList.toggle('sem-arquivo', !arquivos.length);
    // Mais útil primeiro: log próprio do app, depois saída, erros e o log do WinSW.
    const ordem = (a) => (a.nome.startsWith('app/') ? 0 : a.nome.endsWith('.out.log') ? 1 : a.nome.endsWith('.err.log') ? 2 : 3);
    const rotulo = (a) => (a.nome.startsWith('app/') ? `Log do sistema (${a.nome.slice(4)})`
      : a.nome.endsWith('.out.log') ? 'Saída do programa' : a.nome.endsWith('.err.log') ? 'Erros do programa'
        : a.nome.endsWith('.wrapper.log') ? 'Serviço (WinSW)' : a.nome);
    arquivos.sort((a, b) => ordem(a) - ordem(b));
    sel.innerHTML = arquivos.map((a) => `<option value="${esc(a.nome)}">${esc(rotulo(a))} · ${numero(a.tamanho / 1024)} KB · ${dataHora(a.modificado)}</option>`).join('');
    if (!arquivos.length) { mensagemLog('Nenhum log encontrado para este sistema.'); return; }
    if (preferido && arquivos.some((a) => a.nome === preferido)) sel.value = preferido;
    await lerLog(true);
  } catch (e) {
    if (id === detalheId && logsAbertos) mensagemLog(e.message);
  }
}

async function lerLog(irParaFim = false) {
  const nome = $('#log-arquivo').value;
  const id = detalheId;
  if (!nome || !id) return;
  const baixar = $('#log-baixar');
  baixar.href = `/api/servicos/${encodeURIComponent(id)}/baixar-log/${encodeURIComponent(nome)}`;
  baixar.hidden = false;
  try {
    const { texto } = await api(`${caminhoLog(id, nome)}?linhas=${encodeURIComponent($('#log-linhas').value)}`);
    if (id !== detalheId || nome !== $('#log-arquivo').value) return;
    const linhas = texto ? texto.split('\n') : [];
    // Lendo mais acima ou selecionando texto: a tela não se mexe; o botão avisa que chegou coisa nova.
    if (!irParaFim && logLinhas.length && (!logGrudado || selecionandoLog())) {
      if (linhas.join('\n') !== logLinhas.join('\n')) logPendente = linhas;
      desenharBotaoFim();
      return;
    }
    mostrarLinhas(linhas, irParaFim);
    leituraOk('log');
  } catch (e) {
    if (id !== detalheId || nome !== $('#log-arquivo').value) return;
    // Falha passageira na leitura ao vivo: as linhas já na tela ficam (com um aviso só);
    // a mensagem no lugar do log só quando não há nada para mostrar ou o pedido foi do usuário.
    if (!irParaFim && logLinhas.length) avisoLeitura('log', e);
    else mensagemLog(e.message);
  }
}

function expandirLogs(sim) {
  $('#detalhe').classList.toggle('logs-expandido', sim);
  const b = $('#log-expandir');
  b.setAttribute('aria-pressed', String(sim));
  b.textContent = sim ? 'Recolher' : 'Expandir';
  b.title = sim ? 'Voltar a mostrar os detalhes do sistema' : 'Usar a gaveta toda para os logs';
  guardar('log-expandido', sim ? '1' : '');
}

function nivelLog(problemas) {
  logSoProblemas = problemas;
  $$('[data-log-nivel]').forEach((b) => marcar(b, !!b.dataset.logNivel === problemas));
}

// ---------- ações ----------
async function acaoServico(id, acao) {
  const s = servico(id);
  const verbo = { iniciar: 'Iniciar', parar: 'Parar', reiniciar: 'Reiniciar' }[acao];
  let corpo = `<p>${verbo} <strong>${esc(s.nome)}</strong>?</p>`;
  if (acao === 'reiniciar') corpo += '<p class="suave">O sistema fica fora do ar por alguns segundos enquanto reinicia.</p>';
  if (acao === 'parar') corpo += '<p class="suave">O sistema fica fora do ar até alguém iniciar de novo (ou até o reinício diário das 05:00).</p>';
  const exigir = s.critico && acao !== 'iniciar' ? s.id : null;
  if (exigir) corpo += '<div class="caixa alerta"><strong>Sistema crítico.</strong> Se for em horário de uso, combine antes com quem usa.</div>';
  const r = await confirmar({ titulo: `${verbo} ${s.nome}`, corpo, botao: verbo, exigir, perigo: acao === 'parar' });
  if (!r) return;
  try {
    const { tarefa } = await api(`/api/servicos/${encodeURIComponent(id)}/${acao}`, { corpo: r });
    aviso(`${tarefa.titulo}: em andamento.`);
    carregarEstado();
  } catch (e) { aviso(e.message, true); }
}

async function atualizarRepo(repo) {
  const r = estado.repos[repo];
  const v = r.versao || {};
  const svcs = estado.servicos.filter((s) => r.servicos.includes(s.id));
  const inst = svcs.filter((s) => instalado(s) && !s.painel);
  const criticos = svcs.filter((s) => s.critico);
  const node = inst.filter((s) => s.tipo === 'node' && s.status.estado !== 'stopped');
  let corpo = '';
  if (v.atras) {
    corpo += `<p><strong>${numero(v.atras)}</strong> ${v.atras === 1 ? 'atualização' : 'atualizações'} em <code>${esc(repo)}</code> (<code>${esc(v.curto)}</code> → <code>${esc(v.remoto_curto)}</code>):</p>
      <ul class="commits">${(v.novos || []).map((c) => `<li><code>${esc(c.curto)}</code><span>${esc(c.assunto)}</span><span class="suave">${esc(c.autor)} · ${dataHora(c.data)}</span></li>`).join('')}</ul>`;
  } else {
    corpo += `<p>Pela última busca, <code>${esc(repo)}</code> já está igual ao GitHub. O painel busca de novo e, se não houver nada novo, não reinicia nada.</p>`;
  }
  const parados = inst.filter((s) => s.status.estado === 'stopped');
  const ligados = inst.filter((s) => s.status.estado !== 'stopped');
  if (inst.length) {
    if (ligados.length) corpo += `<p>Depois de baixar o código, reinstala e reinicia: ${ligados.map((s) => `<strong>${esc(s.nome)}</strong>`).join(', ')}.</p>`;
    if (parados.length) corpo += `<p class="suave">${parados.map((s) => esc(s.nome)).join(', ')} ${parados.length > 1 ? 'estão parados e vão continuar parados' : 'está parado e vai continuar parado'} (só ${parados.length > 1 ? 'são reinstalados' : 'é reinstalado'}).</p>`;
    if (repo !== estado.infra) corpo += `<p class="suave">${inst.length > 1 ? 'Se algum deles não subir' : 'Se ele não subir'} na versão nova, o painel volta sozinho para <code>${esc(v.curto || 'a versão atual')}</code>${inst.length > 1 ? ' e reinstala todos' : ''}.</p>`;
  } else if (repo === estado.infra) {
    corpo += '<p>Só atualiza scripts e <code>servicos.json</code>. Para carregar mudanças no próprio painel, use "Reiniciar painel" depois.</p>';
  }
  if (node.length) corpo += `<div class="caixa alerta">${node.map((s) => esc(s.nome)).join(', ')} ${node.length === 1 ? 'fica parado' : 'ficam parados'} durante a instalação das dependências (npm), o que pode levar alguns minutos nesta máquina.</div>`;
  if (criticos.length) {
    corpo += `<div class="caixa alerta"><strong>Inclui sistema crítico</strong> (${criticos.map((s) => esc(s.nome)).join(', ')}).
      Prefira "Testar versão nova" (na gaveta do sistema): sobe em paralelo na porta de teste${criticos.some((s) => !s.porta) ? ' (bots com DRY_RUN)' : ''} sem tocar a produção. Se a versão nova não subir, ela é desfeita sozinha; se subir mas não estiver boa, use "Voltar versão".</div>`;
  }
  const c = repo !== estado.infra ? ciDe(repo, 'remoto') : null;
  let ignorarCi = false;
  if (c && c.estado === 'falha') {
    const ok = await confirmar({ titulo: 'Testes do GitHub falharam', perigo: true, exigir: 'instalar mesmo assim', botao: 'Continuar',
      corpo: `<div class="caixa erro">Os testes do GitHub (${esc(c.nome || 'CI')}) <strong>falharam</strong> em <code>${esc(v.remoto_curto)}</code>.
        ${c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener">Ver no GitHub ↗</a>` : ''}</div><p>O certo é corrigir antes. Instalar assim mesmo?</p>` });
    if (!ok) return;
    ignorarCi = true;
  } else if (c && c.estado === 'rodando') {
    corpo += '<div class="caixa info">Os testes do GitHub desta versão ainda estão rodando. Se puder, espere terminar.</div>';
  } else if (c && c.estado === 'sucesso') {
    corpo += `<p>${seloCi(c, true)}</p>`;
  }
  const resp = await confirmar({ titulo: `Atualizar ${repo}`, corpo, botao: v.atras ? 'Atualizar agora' : 'Buscar e atualizar', exigir: criticos.length ? repo : null });
  if (!resp) return;
  try {
    const { tarefa } = await api(`/api/repos/${encodeURIComponent(repo)}/atualizar`, { corpo: { ...resp, ignorar_ci: ignorarCi } });
    aviso('Atualização iniciada.');
    fecharDetalhe();
    abrirAba('tarefas');
    abrirTarefa(tarefa.id);
  } catch (e) { aviso(e.message, true); }
}

async function homologarRepo(repo) {
  const r = estado.repos[repo];
  const v = r.versao || {};
  const h = r.homologacao;
  const svcs = estado.servicos.filter((s) => (r.homologavel || []).includes(s.id) && instalado(s));
  const c = ciDe(repo, 'remoto');
  let ignorarCi = false;
  if (c && c.estado === 'falha') {
    const ok = await confirmar({ titulo: 'Testes do GitHub falharam', perigo: true, exigir: 'testar mesmo assim', botao: 'Continuar',
      corpo: `<div class="caixa erro">Os testes do GitHub falharam em <code>${esc(v.remoto_curto)}</code>.</div><p>Subir esta versão para teste mesmo assim?</p>` });
    if (!ok) return;
    ignorarCi = true;
  }
  const corpo = `<p>Sobe <code>${esc((h && h.curto) || v.remoto_curto || 'a última versão')}</code> de <code>${esc(repo)}</code> numa cópia separada (${'C:\\Servicos\\apps-teste'}), com os dados copiados da produção:</p>
    <ul>${svcs.map((s) => `<li><strong>${esc(s.nome)}</strong>: ${s.porta ? `porta de teste ${esc(s.porta_teste)}` : 'sem porta (DRY_RUN: não envia nada)'}</li>`).join('')}</ul>
    <p class="suave">A produção continua como está. Depois de conferir, use "Publicar em produção" (ou "Descartar teste"). O teste fica no ar até lá, mas não volta sozinho depois do reinício das 05:00.</p>`;
  if (!(await confirmar({ titulo: `Testar versão nova de ${repo}`, corpo, botao: 'Subir teste' }))) return;
  try {
    const { tarefa } = await api(`/api/repos/${encodeURIComponent(repo)}/homologar`, { corpo: { ignorar_ci: ignorarCi } });
    aviso('Teste iniciado.');
    fecharDetalhe();
    abrirAba('tarefas');
    abrirTarefa(tarefa.id);
  } catch (e) { aviso(e.message, true); }
}

async function publicarRepo(repo) {
  const r = estado.repos[repo];
  const h = r.homologacao;
  const criticos = estado.servicos.filter((s) => r.servicos.includes(s.id) && s.critico);
  const corpo = `<p>Publicar <code>${esc(h.curto)}</code> (${esc(h.assunto || '')}) em produção?</p>
    <p class="suave">É o mesmo "Atualizar" de sempre, mas exatamente para o commit testado (com volta automática se não subir). Depois, os serviços de teste são removidos.</p>`;
  const resp = await confirmar({ titulo: `Publicar ${repo}`, corpo, botao: 'Publicar', exigir: criticos.length ? repo : null });
  if (!resp) return;
  try {
    const { tarefa } = await api(`/api/repos/${encodeURIComponent(repo)}/publicar`, { corpo: resp });
    fecharDetalhe();
    abrirAba('tarefas');
    abrirTarefa(tarefa.id);
  } catch (e) { aviso(e.message, true); }
}

async function descartarTeste(repo) {
  if (!(await confirmar({ titulo: `Descartar teste de ${repo}`, botao: 'Descartar', perigo: true,
    corpo: '<p>Para e remove os serviços de teste. A produção não é tocada; a cópia em apps-teste fica para o próximo teste.</p>' }))) return;
  try {
    const { tarefa } = await api(`/api/repos/${encodeURIComponent(repo)}/descartar`, { corpo: {} });
    aviso(`${tarefa.titulo}: em andamento.`);
    carregarEstado();
  } catch (e) { aviso(e.message, true); }
}

async function acharTarefa(tid) {
  const achar = (lista) => (lista || []).find((x) => x.id === tid);
  const t = achar(historicoDetalhe && historicoDetalhe.tarefas) || achar(tarefasCache);
  if (t) return t;
  try { return achar((await api('/api/tarefas')).tarefas); } catch (e) { aviso(e.message, true); return null; }
}

const repoDaTarefa = (t) => (t.alvos.find((a) => a.startsWith('repo:')) || '').slice(5);

async function refazerTarefa(tid) {
  const t = await acharTarefa(tid);
  if (!t) return;
  const repo = repoDaTarefa(t);
  const r = estado.repos[repo] || {};
  const m = t.meta || {};
  const exigir = t.tipo !== 'homologar' && r.critico ? repo : null;
  const parados = (m.parados || []).map(nomeDe);
  const corpo = `<p>Refazer <strong>${esc(t.titulo)}</strong>, interrompida pelo reinício do painel?</p>
    ${t.tipo === 'atualizar' || t.tipo === 'publicar' ? `<p class="suave">${m.depois ? `Vai para o mesmo commit (<code>${esc(m.depois.slice(0, 7))}</code>) e reinstala os sistemas` : 'Busca de novo no GitHub e reinstala os sistemas'}; se algum não subir, volta sozinho para <code>${esc((m.antes || '').slice(0, 7) || 'a versão anterior')}</code>.</p>` : ''}
    ${t.tipo === 'voltar' ? '<p class="suave">Volta para a mesma versão e reinstala os sistemas do repositório.</p>' : ''}
    ${t.tipo === 'homologar' ? `<p class="suave">Sobe de novo o teste de <code>${esc((m.sha || '').slice(0, 7) || 'a versão nova')}</code>, sem tocar a produção.</p>` : ''}
    ${parados.length ? `<p class="suave">${esc(parados.join(', '))} ${parados.length > 1 ? 'estavam parados e continuam parados' : 'estava parado e continua parado'}.</p>` : ''}`;
  const resp = await confirmar({ titulo: 'Refazer tarefa interrompida', corpo, botao: 'Refazer', exigir });
  if (!resp) return;
  try {
    const { tarefa } = await api(`/api/tarefas/${encodeURIComponent(tid)}/refazer`, { corpo: resp });
    aviso(`${tarefa.titulo}: ${tarefa.status === 'fila' ? 'na fila' : 'em andamento'}.`);
    fecharDetalhe();
    abrirAba('tarefas');
    abrirTarefa(tarefa.id);
  } catch (e) { aviso(e.message, true); }
}

async function voltarVersao(tid) {
  const t = await acharTarefa(tid);
  if (!t) return;
  const repo = repoDaTarefa(t);
  const r = estado.repos[repo] || {};
  const corpo = `<p>Voltar <code>${esc(repo)}</code> para a versão anterior (<code>${esc(t.meta.antes.slice(0, 7))}</code>) e reinstalar os sistemas dele?</p>
    <p class="suave">Arquivos fora do git (.env, bancos, uploads) não são tocados.</p>`;
  const resp = await confirmar({ titulo: 'Voltar versão', corpo, botao: 'Voltar versão', exigir: r.critico ? repo : null });
  if (!resp) return;
  try {
    const { tarefa } = await api(`/api/repos/${encodeURIComponent(repo)}/voltar`, { corpo: { ...resp, tarefa: tid } });
    if (abaAtual === 'tarefas') { abrirTarefa(tarefa.id); carregarTarefas(); return; }
    aviso(`${tarefa.titulo}: em andamento.`);
    carregarEstado();
    carregarHistoricoDetalhe();
  } catch (e) { aviso(e.message, true); }
}

async function reiniciarPainel() {
  const ok = await confirmar({ titulo: 'Reiniciar painel', corpo: '<p>O painel fica fora por alguns segundos e a página recarrega sozinha quando ele voltar. Os outros sistemas não são afetados.</p>', botao: 'Reiniciar' });
  if (!ok) return;
  // fetch próprio (e não api()): a recusa traz "pode_forcar" e a lista das tarefas ativas.
  const enviar = async (corpo) => {
    const resp = await fetch('/api/painel/reiniciar', {
      method: 'POST', headers: { 'X-CSRF-Token': CSRF, 'Content-Type': 'application/json' }, body: JSON.stringify(corpo),
    });
    if (resp.status === 401) { location.href = '/login'; throw new Error('Sessão expirada'); }
    return { ok: resp.ok, status: resp.status, dados: await resp.json().catch(() => ({})) };
  };
  // Recarrega quando o painel voltar: consulta /login a cada 2 s, até 90 s. Espera ver o painel cair
  // (o reinício começa uns 3 s depois da resposta); se não chegar a ver, recarrega depois de 30 s.
  const esperarVoltar = () => {
    const inicio = Date.now();
    let caiu = false;
    const tentar = async () => {
      const passou = Date.now() - inicio;
      let respondeu = false;
      try {
        const opcoes = { cache: 'no-store' };
        if (window.AbortSignal && AbortSignal.timeout) opcoes.signal = AbortSignal.timeout(8000);
        respondeu = (await fetch('/login', opcoes)).ok;
      } catch (e) { /* fora do ar */ }
      if (!respondeu) caiu = true;
      if (respondeu && (caiu || passou >= 30000)) { location.reload(); return; }
      if (passou >= 90000) {
        aviso('O painel não voltou em 90 s. Confira o serviço empresa-painel no servidor e recarregue a página.', true);
        return;
      }
      aviso(`Reiniciando o painel… (${Math.round(passou / 1000)} s)`);
      setTimeout(tentar, 2000);
    };
    setTimeout(tentar, 2000);
  };
  try {
    let r = await enviar({});
    if (!r.ok && r.dados.pode_forcar) {
      const linhas = (r.dados.tarefas || []).map((t) => {
        const quando = t.status === 'rodando' ? `rodando há ${desde(t.inicio)}` : `na fila há ${desde(t.criada)}`;
        return `<li>${esc(t.titulo)}: ${quando}${t.travada ? ' (passou do tempo máximo)' : ''}</li>`;
      }).join('');
      const forcar = await confirmar({
        titulo: 'Forçar reinício do painel',
        corpo: `<p>${esc(r.dados.erro)}</p><ul>${linhas}</ul><p>Forçando, essas tarefas são encerradas junto com o painel e ficam como "interrompidas". Depois, confira cada sistema na aba Tarefas.</p>`,
        botao: 'Forçar reinício', exigir: 'forçar', perigo: true,
      });
      if (!forcar) return;
      r = await enviar({ forcar: true, confirmacao: forcar.confirmacao });
    }
    if (!r.ok) throw new Error(r.dados.erro || `Erro ${r.status}`);
    aviso('Reiniciando o painel…');
    esperarVoltar();
  } catch (e) { aviso(e.message, true); }
}

async function errosVistos(id) {
  try {
    await api(`/api/servicos/${encodeURIComponent(id)}/erros/visto`, { corpo: {} });
    setTimeout(carregarEstado, 800);
  } catch (e) { aviso(e.message, true); }
}

function bootVisto(chave) {
  // Guarda só os do boot atual (o resto já não aparece).
  const boot = estado.boot_resumo && estado.boot_resumo.boot;
  const lista = bootVistos().filter((k) => boot && k.includes(boot));
  if (!lista.includes(chave)) lista.push(chave);
  guardar('boot-visto', JSON.stringify(lista));
  desenharAtencao();
  desenharTitulo();
}

function executarAcao(el) {
  const { acao, id, repo } = el.dataset;
  if (acao === 'detalhes') { focoDetalhe = el.dataset.foco || null; abrirDetalhe(id, el.dataset.log, !!el.dataset.logs); }
  else if (acao === 'erros-visto') errosVistos(id);
  else if (acao === 'boot-visto') bootVisto(id);
  else if (acao === 'atualizar') atualizarRepo(repo);
  else if (acao === 'homologar') homologarRepo(repo);
  else if (acao === 'publicar') publicarRepo(repo);
  else if (acao === 'descartar-teste') descartarTeste(repo);
  else if (acao === 'reiniciar-painel') reiniciarPainel();
  else if (acao === 'aba-sql') { abrirAba('sql'); window.scrollTo({ top: 0 }); }
  else if (acao === 'aba-rede') { abrirAba('rede'); window.scrollTo({ top: 0 }); }
  else acaoServico(id, acao);
}

// ---------- tarefas ----------
const SIT_TAREFA = {
  fila: ['na fila', 'info', true], rodando: ['executando', 'info', true], ok: ['concluída', 'ok', false],
  erro: ['falhou', 'erro', false], interrompida: ['interrompida', 'alerta', false],
};
// Atualização que falhou mas voltou sozinha para a versão anterior: o sistema está de pé, é só um alerta.
const sitTarefa = (t) => (t.status === 'erro' && t.meta && t.meta.voltou_automatico
  ? ['falhou e voltou', 'alerta', false] : SIT_TAREFA[t.status] || [t.status, '', false]);
const pontoTarefa = (t) => {
  const [, cls, pulsa] = sitTarefa(t);
  return `<span class="ponto ${cls}${pulsa ? " pulsando" : ""}"></span>`;
};
const duracaoTarefa = (t) => (t.inicio ? tempo(((data(t.fim) || new Date()) - data(t.inicio)) / 1000) : '');
let tarefasCache = [];

function opcoesFiltroTarefas() {
  const sel = $('#filtro-tarefas');
  if (!estado || sel.options.length === estado.servicos.length + 1) return;
  sel.innerHTML = '<option value="">Todos os sistemas</option>'
    + estado.servicos.map((s) => `<option value="${esc(alvoDoSistema(s))}">${esc(s.nome)}</option>`).join('');
  sel.value = filtroTarefas;
  if (sel.value !== filtroTarefas) filtroTarefas = '';
}

async function carregarTarefas() {
  opcoesFiltroTarefas();
  const filtroPedido = filtroTarefas;
  try {
    const { tarefas } = await api(`/api/tarefas${filtroPedido ? `?alvo=${encodeURIComponent(filtroPedido)}` : ''}`);
    if (filtroPedido !== filtroTarefas) return;
    tarefasCache = tarefas;
    $('#lista-tarefas').innerHTML = tarefas.map((t) => {
      const [rot] = sitTarefa(t);
      return `<div class="tarefa ${t.id === tarefaAberta ? 'selecionada' : ''}" data-tarefa="${esc(t.id)}">
        ${pontoTarefa(t)}
        <span class="tarefa-titulo">${esc(t.titulo)}</span>
        <span class="suave">${dataHora(t.criada)}</span>
        <span class="tarefa-meta">${esc(rot)}${duracaoTarefa(t) ? ` · ${duracaoTarefa(t)}` : ''}${t.meta && t.meta.por ? ` · ${esc(t.meta.por)}` : ''}${t.resultado ? ` · ${esc(t.resultado)}` : ''}</span>
      </div>`;
    }).join('') || `<div class="vazio">${filtroPedido ? 'Nenhuma tarefa deste sistema.' : 'Nenhuma tarefa ainda. Reinícios, atualizações e builds aparecem aqui.'}</div>`;
    if (tarefaAberta) desenharResumoTarefa(tarefas.find((t) => t.id === tarefaAberta));
    leituraOk('tarefas');
  } catch (e) {
    if (filtroPedido !== filtroTarefas) return;
    if (!$('#lista-tarefas').firstElementChild || $('#lista-tarefas .erro-carga')) erroCarga($('#lista-tarefas'), e, 'tarefas', carregarTarefas);
    else avisoLeitura('tarefas', e);
  }
}

function desenharResumoTarefa(t) {
  const box = $('#saida-resumo');
  if (!t) { box.hidden = true; return; }
  const [rot, cls] = sitTarefa(t);
  $('#saida-status').hidden = false;
  $('#saida-status').textContent = rot;
  $('#saida-status').className = `selo ${cls}`;
  const podeVoltar = podeVoltarTarefa(t);
  const podeRefazer = t.status === 'interrompida' && REFAZIVEIS.includes(t.tipo);
  let texto = t.resultado || (t.status === 'rodando' ? `Executando há ${duracaoTarefa(t)}…` : t.status === 'fila' ? 'Aguardando a tarefa anterior terminar.' : '');
  if (podeRefazer) texto += ' Confira o sistema: refaça a tarefa ou volte para a versão anterior.';
  box.hidden = !texto && !podeVoltar && !podeRefazer;
  box.innerHTML = `<div class="caixa ${cls}">${esc(texto)}
    ${podeRefazer ? ` <button class="btn pequeno primario" data-refazer="${esc(t.id)}">Refazer</button>` : ''}
    ${podeVoltar ? ` <button class="btn pequeno" data-voltar="${esc(t.id)}">Voltar para ${esc(t.meta.antes.slice(0, 7))}</button>` : ''}</div>`;
}

async function abrirTarefa(tid) {
  tarefaAberta = tid;
  saidaFim = 0;
  geracaoSaida++;
  $('#saida').textContent = '';
  $$('.tarefa').forEach((el) => el.classList.toggle('selecionada', el.dataset.tarefa === tid));
  desenharResumoTarefa(tarefasCache.find((t) => t.id === tid));
  await lerSaida();
}

let lendoSaida = false;
let relerSaida = false;
let geracaoSaida = 0; // muda a cada abrirTarefa: uma leitura antiga não anexa texto na saída zerada
async function lerSaida() {
  // Uma leitura por vez: duas em paralelo usariam o mesmo "desde" e duplicariam o texto.
  if (!tarefaAberta) return;
  if (document.body.classList.contains('perfil-leitura')) {
    $('#saida').textContent = 'A saída das tarefas é só para operador e administrador.';
    return;
  }
  if (lendoSaida) { relerSaida = true; return; }
  lendoSaida = true;
  const tid = tarefaAberta;
  const geracao = geracaoSaida;
  try {
    const d = await api(`/api/tarefas/${encodeURIComponent(tid)}/log?desde=${saidaFim}`);
    if (geracao !== geracaoSaida) return;
    const pre = $('#saida');
    const noFim = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent += d.texto;
    saidaFim = d.fim;
    if (noFim) pre.scrollTop = pre.scrollHeight;
    $('#saida-titulo').textContent = d.tarefa.titulo;
    desenharResumoTarefa(d.tarefa);
    leituraOk('saida');
  } catch (e) { if (geracao === geracaoSaida) avisoLeitura('saida', e); } finally {
    lendoSaida = false;
    if (relerSaida) { relerSaida = false; lerSaida(); }
  }
}

// ---------- builds ----------
async function carregarBuilds() {
  try {
    const { builds, manter } = await api('/api/builds');
    // O redesenho de 10 s não pode fechar "Builds anteriores" que o usuário abriu.
    const abertos = new Set($$('#lista-builds details[open]').map((d) => d.dataset.hist));
    trocarHtml($('#lista-builds'), builds.map((b) => {
      const [ultimo, ...antigos] = b.historico;
      const atualizado = ultimo && b.github && b.github.remoto_sha ? ultimo.commit === b.github.remoto_sha : null;
      let frescor = '';
      if (b.github && b.github.erro_busca) frescor += `<span class="selo alerta" title="${esc(b.github.erro_busca)}">Não consegui consultar o GitHub</span> `;
      if (atualizado === true) frescor += '<span class="selo ok">✓ igual ao GitHub</span>';
      else if (atualizado === false) frescor += `<span class="selo alerta">GitHub tem versão mais nova (${esc(b.github.remoto_curto)})</span>`;
      if (b.github && b.github.ci) frescor += ` ${seloCi(b.github.ci)}`;
      const gerando = b.tarefa
        ? `<div class="caixa info"><span class="ponto info pulsando em-linha"></span>
            ${b.tarefa.status === 'fila' ? 'Na fila…' : 'Gerando build…'} <button class="btn pequeno fantasma" data-ver-tarefa="${esc(b.tarefa.id)}">ver saída</button></div>` : '';
      const destaque = !b.pendente && (!ultimo || atualizado === false);
      const botaoGerar = `<button class="btn ${destaque ? 'primario' : ''}" data-build="${esc(b.id)}" ${b.pendente || b.tarefa ? 'disabled' : ''}>Gerar novo build</button>`;
      const ultimoHtml = ultimo
        ? `<div class="ultimo-build"><div><strong>${esc(ultimo.arquivo)}</strong>
             <span class="suave">${dataHora(ultimo.criado)} · commit <code title="${esc(ultimo.assunto)}">${esc(ultimo.commit.slice(0, 7))}</code> · ${numero(ultimo.tamanho / 1048576, 1)} MB</span>
             <div class="frescor">${frescor}</div></div>
             <a class="btn primario" href="/builds/${encodeURIComponent(b.id)}/${encodeURIComponent(ultimo.arquivo)}">Baixar</a></div>`
        : (b.pendente ? '' : '<p class="suave">Nenhum build gerado pelo painel ainda.</p>');
      const historico = antigos.length
        ? `<details class="historico" data-hist="${esc(b.id)}"${abertos.has(b.id) ? ' open' : ''}><summary>Builds anteriores (${antigos.length})</summary>
            <table class="tabela"><thead><tr><th>Arquivo</th><th>Gerado</th><th>Commit</th><th class="num">Tamanho</th></tr></thead><tbody>
            ${antigos.map((h) => `<tr><td><a href="/builds/${encodeURIComponent(b.id)}/${encodeURIComponent(h.arquivo)}">${esc(h.arquivo)}</a></td>
              <td>${dataHora(h.criado)}</td><td><code title="${esc(h.assunto)}">${esc(h.commit.slice(0, 7))}</code></td>
              <td class="num">${numero(h.tamanho / 1048576, 1)} MB</td></tr>`).join('')}
            </tbody></table></details>` : '';
      return `<div class="cartao">
        <div class="cartao-topo"><div><h2>${esc(b.nome)}</h2><span class="suave">repositório <code>${esc(b.repo)}</code>${b.pendente ? '' : ` · guarda os últimos ${esc(manter)} builds`}</span></div>${botaoGerar}</div>
        <div class="build-corpo">
          ${b.pendente ? `<div class="caixa alerta">${esc(b.pendente)}</div>` : ''}
          ${gerando}${ultimoHtml}${historico}
        </div></div>`;
    }).join(''));
    leituraOk('builds');
  } catch (e) {
    const lista = $('#lista-builds');
    if (!lista.firstElementChild || lista.querySelector('.erro-carga')) erroCarga(lista, e, 'builds', carregarBuilds);
    else avisoLeitura('builds', e);
  }
}

async function gerarBuild(id) {
  const corpo = `<p>Gerar um novo pacote a partir da última versão do GitHub?</p>
    <p class="suave">Leva alguns minutos e usa CPU do servidor; os sistemas continuam rodando. Nada é publicado no ERP web: o zip fica aqui para download.</p>`;
  if (!(await confirmar({ titulo: 'Gerar build ERP web', corpo, botao: 'Gerar' }))) return;
  try {
    const { tarefa } = await api(`/api/builds/${encodeURIComponent(id)}/gerar`, { corpo: {} });
    aviso('Build iniciado. Você pode acompanhar na aba Tarefas.');
    carregarBuilds();
    carregarEstado();
    tarefaAberta = tarefa.id;
  } catch (e) { aviso(e.message, true); }
}

// ---------- abas e eventos ----------
function abrirAba(nome) {
  // Aba lembrada que o perfil não vê mais (ex.: SQL, agora só de admin): abre a visão geral.
  const botao = $(`.aba[data-aba="${CSS.escape(nome)}"]`);
  if (!botao || getComputedStyle(botao).display === 'none') nome = 'sistemas';
  abaAtual = nome;
  document.body.dataset.aba = nome;
  guardar('aba', nome);
  $$('.aba').forEach((b) => {
    b.classList.toggle('ativa', b.dataset.aba === nome);
    b.setAttribute('aria-selected', String(b.dataset.aba === nome));
  });
  // Janela baixa, o menu lateral rola: a ativa (inclusive a lembrada ao recarregar) fica à vista.
  const ativa = $(`.aba[data-aba="${CSS.escape(nome)}"]`);
  if (ativa) ativa.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  $$('.painel-aba').forEach((s) => { s.hidden = s.id !== `aba-${nome}`; });
  if (nome === 'tarefas') { carregarTarefas(); if (tarefaAberta) abrirTarefa(tarefaAberta); }
  if (nome === 'builds') carregarBuilds();
  // A aba SQL fica em painel-sql.js (carregado depois deste arquivo).
  if (nome === 'sql' && typeof abrirAbaSql === 'function') abrirAbaSql();
  if (nome === 'operacao' && typeof abrirAbaOperacao === 'function') abrirAbaOperacao();
  if (nome === 'usuarios' && typeof abrirAbaSessoes === 'function') abrirAbaSessoes();
  if (nome === 'whatsapp' && typeof abrirAbaWhatsapp === 'function') abrirAbaWhatsapp();
  if (nome === 'comandos' && typeof abrirAbaComandos === 'function') abrirAbaComandos();
  if (nome === 'rede' && typeof abrirAbaRede === 'function') abrirAbaRede();
}

function definirFiltro(novo) {
  filtro = novo;
  guardar('filtro', novo);
  if (estado) desenharGrupos();
}

$$('.aba').forEach((b) => b.addEventListener('click', () => abrirAba(b.dataset.aba)));
$$('.chip[data-filtro]').forEach((c) => c.addEventListener('click', () => definirFiltro(c.dataset.filtro)));
$('#atencao-topo').addEventListener('click', alternarAtencao);
$('#busca').addEventListener('input', (ev) => { busca = ev.target.value.trim().toLowerCase(); if (estado) desenharGrupos(); });
// Linha do sistema pelo teclado: Enter ou espaço abre os detalhes, como o clique.
$('#grupos').addEventListener('keydown', (ev) => {
  if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.matches('[data-sis]')) {
    ev.preventDefault();
    abrirDetalhe(ev.target.dataset.sis);
  }
});

document.addEventListener('click', (ev) => {
  const verTarefa = ev.target.closest('[data-ver-tarefa]');
  if (verTarefa) { if (detalheId) fecharDetalhe(); abrirAba('tarefas'); abrirTarefa(verTarefa.dataset.verTarefa); return; }
  const verUsuarios = ev.target.closest('[data-ver-usuarios]');
  if (verUsuarios) {
    if (!document.body.classList.contains('perfil-leitura')) { sessoesFoco = verUsuarios.dataset.verUsuarios; abrirAba('usuarios'); }
    return;
  }
  const numeroClicado = ev.target.closest('[data-ir-numero]');
  if (numeroClicado) { irNumero(numeroClicado.dataset.irNumero); return; }
  const acao = ev.target.closest('[data-acao]');
  if (acao && !acao.disabled) { executarAcao(acao); return; }
  const abrirUso = ev.target.closest('[data-abrir-uso]');
  if (abrirUso) { abrirUsoMaquina(abrirUso.dataset.abrirUso); return; }
  const horasMaq = ev.target.closest('[data-horas-maquina]');
  if (horasMaq) { trocarHorasMaquina(Number(horasMaq.dataset.horasMaquina)); return; }
  const horas = ev.target.closest('[data-horas]');
  if (horas) {
    horasUso = Number(horas.dataset.horas);
    guardar('uso-horas', String(horasUso));
    limparUsoDetalhe();
    desenharUsoDetalhe();
    carregarUsoDetalhe();
    return;
  }
  const voltar = ev.target.closest('[data-voltar]');
  if (voltar) { voltarVersao(voltar.dataset.voltar); return; }
  const refazer = ev.target.closest('[data-refazer]');
  if (refazer) { refazerTarefa(refazer.dataset.refazer); return; }
  const build = ev.target.closest('[data-build]');
  if (build && !build.disabled) { gerarBuild(build.dataset.build); return; }
  const tarefa = ev.target.closest('[data-tarefa]');
  if (tarefa) { abrirTarefa(tarefa.dataset.tarefa); return; }
  // Clique na linha (fora de links/botões) abre os detalhes.
  const linha = ev.target.closest('[data-sis]');
  if (linha && !ev.target.closest('a, button')) { abrirDetalhe(linha.dataset.sis); return; }
  if (!ev.target.closest('.menu')) fecharMenu();
});

function fecharMenu() { $('#menu-lista').hidden = true; $('#btn-menu').setAttribute('aria-expanded', 'false'); }
$('#btn-menu').addEventListener('click', () => {
  const abrir = $('#menu-lista').hidden;
  $('#menu-lista').hidden = !abrir;
  $('#btn-menu').setAttribute('aria-expanded', String(abrir));
});
$('#btn-reiniciar-painel').addEventListener('click', () => { fecharMenu(); reiniciarPainel(); });
$('#detalhe-fechar').addEventListener('click', fecharDetalhe);
$('#fundo-gaveta').addEventListener('click', () => { fecharDetalhe(); fecharUsoMaquina(); });
$('#uso-maquina-fechar').addEventListener('click', fecharUsoMaquina);
$('#log-arquivo').addEventListener('change', () => { mensagemLog('carregando…'); lerLog(true); });
$('#log-linhas').addEventListener('change', (ev) => { guardar('log-linhas', ev.target.value); lerLog(true); });
$('#log-auto').addEventListener('change', (ev) => { if (ev.target.checked) lerLog(); });
const filtrarLog = () => mostrarLinhas(logPendente || logLinhas, true);
$('#log-busca').addEventListener('input', filtrarLog);
$('#log-busca').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter') { ev.preventDefault(); pularLog(ev.shiftKey ? -1 : 1); }
  // Esc com texto na busca limpa a busca em vez de fechar a gaveta.
  else if (ev.key === 'Escape' && ev.target.value) { ev.stopPropagation(); ev.target.value = ''; filtrarLog(); }
});
$('#log-contexto').addEventListener('change', filtrarLog);
$$('[data-log-nivel]').forEach((b) => b.addEventListener('click', () => { nivelLog(!!b.dataset.logNivel); filtrarLog(); }));
$('#log-ant').addEventListener('click', () => pularLog(-1));
$('#log-prox').addEventListener('click', () => pularLog(1));
$('#log-fim').addEventListener('click', () => mostrarLinhas(logPendente || logLinhas, true));
$('#log-expandir').addEventListener('click', () => expandirLogs(!$('#detalhe').classList.contains('logs-expandido')));
$('#log-abrir').addEventListener('click', () => abrirLogs(!logsAbertos));
preLog.addEventListener('scroll', () => {
  logGrudado = logNoFim();
  // Voltou ao fim com linhas novas guardadas: mostra já, sem esperar a próxima leitura.
  if (logPendente && logGrudado && !selecionandoLog()) mostrarLinhas(logPendente, true);
  else desenharBotaoFim();
}, { passive: true });
// Gaveta expandida/recolhida ou janela redimensionada: quem estava no fim continua no fim.
new ResizeObserver(() => { if (logGrudado) preLog.scrollTop = preLog.scrollHeight; }).observe(preLog);
$('#filtro-tarefas').addEventListener('change', (ev) => { filtroTarefas = ev.target.value; carregarTarefas(); });
// Com qualquer <dialog> aberto (confirmação, "Minha senha", usuários…), o Esc é dele: fecha só o diálogo.
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Escape' || $('dialog[open]') || ev.defaultPrevented) return;
  if (!$('#menu-lista').hidden) fecharMenu();
  else if (detalheId) fecharDetalhe();
  else if (usoMaquinaAberto) fecharUsoMaquina();
  else fecharLateralNoEsc(); // painel-lateral.js
});

// "/" vai para a busca de sistemas (na aba Rede, para a busca de lá: painel-aparelhos.js).
document.addEventListener('keydown', (ev) => {
  if (ev.key !== '/' || ev.ctrlKey || ev.metaKey || ev.altKey || ev.defaultPrevented || abaAtual !== 'sistemas') return;
  if ($('dialog[open]') || detalheId || usoMaquinaAberto || document.body.classList.contains('modo-campo')
    || ev.target.matches('input, textarea, select, [contenteditable]')) return;
  ev.preventDefault();
  $('#busca').focus();
  $('#busca').select();
});

// "Verificar GitHub": o botão acompanha a busca (feita em segundo plano pelo monitor) e, ao
// terminar, diz o que achou. esperaBusca = fim da rodada anterior; a nossa é a próxima que terminar.
let esperaBusca = null;
let esperaBuscaTimer = null;
let buscaTimer = null;
function pararEsperaBusca() { esperaBusca = null; clearTimeout(esperaBuscaTimer); }
function desenharBotaoVerificar() {
  const b = estado.busca_github || {};
  if (esperaBusca !== null && !b.rodando && b.fim && b.fim !== esperaBusca) {
    pararEsperaBusca();
    const falhas = Object.entries(estado.repos).filter(([, r]) => r.versao && r.versao.erro_busca);
    const novas = reposComAtualizacao();
    if (falhas.length) aviso(`Não consegui buscar ${plural(falhas.length, 'repositório', 'repositórios')} no GitHub: ${falhas.map(([n]) => n).join(', ')}.`, true);
    else if (novas.length) aviso(`GitHub verificado: ${plural(novas.length, 'repositório', 'repositórios')} com atualização (${novas.map(([n]) => n).join(', ')}).`);
    else aviso('GitHub verificado: tudo igual ao GitHub.');
    if (abaAtual === 'builds') carregarBuilds();
  }
  const btn = $('#btn-verificar');
  const ocupado = b.rodando || esperaBusca !== null;
  btn.disabled = ocupado;
  btn.classList.toggle('carregando', ocupado);
  btn.innerHTML = ocupado
    ? `<span class="ponto info pulsando em-linha"></span>Verificando${b.rodando && b.total ? ` ${b.feitos}/${b.total}` : '…'}`
    : '<span class="so-largo">Verificar </span>GitHub';
  btn.title = b.fim ? `Última verificação: ${dataHora(b.fim)}. Clique para buscar agora a última versão de todos os repositórios.`
    : 'Buscar agora a última versão de todos os repositórios no GitHub';
  // Durante a busca, acompanhar mais de perto que o ciclo normal de 5 s.
  clearTimeout(buscaTimer);
  if (ocupado) buscaTimer = setTimeout(carregarEstado, 1500);
}

$('#btn-verificar').addEventListener('click', async () => {
  if (esperaBusca !== null) return;
  esperaBusca = (estado && estado.busca_github && estado.busca_github.fim) || '';
  if (estado) desenharBotaoVerificar();
  // Rede muito lenta ou monitor travado: o botão não pode ficar preso.
  esperaBuscaTimer = setTimeout(() => { pararEsperaBusca(); if (estado) desenharBotaoVerificar(); }, 5 * 60000);
  try {
    await api('/api/repos/*/verificar', { corpo: {} });
    carregarEstado();
  } catch (e) {
    pararEsperaBusca();
    if (estado) desenharBotaoVerificar();
    aviso(e.message, true);
  }
});

// Atualização periódica (pausa com a aba do navegador escondida).
// No modo em campo (celular, painel-campo.js) a visão geral fica escondida: não gasta bateria nem dados com ela.
// umaPorVez: com o painel demorando, o ciclo seguinte espera a resposta do anterior em vez de empilhar pedidos.
setInterval(() => { if (!document.hidden && !document.body.classList.contains('modo-campo')) umaPorVez('estado', carregarEstado); }, 8000);
setInterval(() => { if (!document.hidden && detalheId && logsAbertos && $('#log-auto').checked) umaPorVez('log', () => lerLog()); }, 8000);
setInterval(() => { if (!document.hidden && detalheId) umaPorVez('historico', carregarHistoricoDetalhe); }, 8000);
setInterval(() => {
  if (document.hidden || abaAtual !== 'tarefas') return;
  umaPorVez('tarefas', carregarTarefas);
  lerSaida();
}, 2500);
setInterval(() => { if (!document.hidden && abaAtual === 'builds') umaPorVez('builds', carregarBuilds); }, 10000);
// O histórico ganha um ponto por minuto: buscar mais que isso não mostra nada novo.
setInterval(() => { if (!document.hidden && usoMaquinaAberto) umaPorVez('hist-maquina', carregarHistMaquina); }, 60000);
setInterval(() => { if (!document.hidden && detalheId) umaPorVez('uso-detalhe', carregarUsoDetalhe); }, 60000);

filtro = lembrar('filtro', 'todos');
if (['500', '2000', '8000'].includes(lembrar('log-linhas', '500'))) $('#log-linhas').value = lembrar('log-linhas', '500');
if (lembrar('log-expandido', '') === '1') expandirLogs(true);
abrirAba(lembrar('aba', 'sistemas'));
montarNumeros();
carregarEstado();
