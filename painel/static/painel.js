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

async function api(caminho, opcoes = {}) {
  const init = { headers: { 'X-CSRF-Token': CSRF } };
  if (opcoes.corpo !== undefined) {
    init.method = 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opcoes.corpo);
  }
  const resp = await fetch(caminho, init);
  if (resp.status === 401) { location.href = '/login'; throw new Error('Sessão expirada'); }
  const dados = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(dados.erro || `Erro ${resp.status}`);
  return dados;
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
    (exigir ? $('#modal-texto') : ok).focus();
  });
}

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

function problemasDoSistema(s) {
  const st = s.status || {};
  const v = versaoDe(s);
  const lista = [];
  const add = (nivel, titulo, texto, acoes) => lista.push({ nivel, titulo, texto, acoes, id: s.id });
  const logs = { rotulo: 'Ver logs', acao: 'detalhes', id: s.id, logs: true };
  const crit = s.critico ? ' Sistema crítico.' : '';
  // O próprio painel só reinicia pelo botão do topo (a rota de serviço recusa com 400).
  const reiniciar = !s.painel ? [{ rotulo: 'Reiniciar', acao: 'reiniciar', id: s.id }]
    : estado.painel_servico ? [{ rotulo: 'Reiniciar painel', acao: 'reiniciar-painel', id: s.id }] : [];
  if (st.estado === 'stopped') {
    add('erro', `${s.nome} está parado`, `O serviço do Windows não está rodando.${crit}`,
      [{ rotulo: 'Iniciar', acao: 'iniciar', id: s.id, classe: 'primario' }, logs]);
  } else if (st.estado === 'running' && st.porta_ok === false) {
    add('erro', `${s.nome} não responde na porta ${st.porta}`, `O processo está rodando, mas a página não abre.${crit}`,
      [logs, ...reiniciar]);
  } else if (comErroHttp(s)) {
    add('erro', `${s.nome} está com erro`, `A porta ${st.porta} abre, mas ${textoHttp(st.http)} (${st.http.caminho}).${crit}`,
      [logs, ...reiniciar]);
  } else if (st.estado === 'desconhecido') {
    add('alerta', `Não consegui ler o estado de ${s.nome}`, st.erro || '', [logs]);
  }
  const en = st.erros_novos;
  if (st.estado === 'running' && en && en.n > 0) {
    add('alerta', `${s.nome} escreveu ${en.n} linha(s) de erro desde ${dataHora(en.desde)}`,
      en.ultima ? `Última: ${en.ultima}` : 'Veja o log de erros do programa.',
      [{ rotulo: 'Ver logs', acao: 'detalhes', id: s.id, log: en.arquivo, logs: true }, { rotulo: 'Já vi', acao: 'erros-visto', id: s.id }]);
  }
  if (st.estado === 'running' && st.reinicios_24h >= 2) {
    add('alerta', `${s.nome} reiniciou ${st.reinicios_24h} vezes em 24h`,
      `Pode estar caindo e voltando sozinho. Último: ${dataHora(st.ultimo_reinicio)}.`, [logs]);
  }
  if (st.estado === 'running' && st.modo === 'teste' && !s.painel) {
    add('alerta', `${s.nome} está em modo TESTE`, `Rodando na porta de teste ${st.porta}${s.critico ? ' (bots em DRY_RUN não enviam nada)' : ''}.`,
      [{ rotulo: 'Detalhes', acao: 'detalhes', id: s.id }]);
  }
  if (v.alterado) {
    add('alerta', `Arquivos alterados direto no servidor (${s.repo})`, 'O "Atualizar" fica bloqueado até isso ser resolvido (git status no servidor).',
      [{ rotulo: 'Detalhes', acao: 'detalhes', id: s.id }]);
  }
  return lista;
}

function problemasGerais() {
  const lista = [];
  const m = estado.maquina || {};
  const t = estado.token || {};
  if (!t.configurado) lista.push({ nivel: 'erro', titulo: 'Token do GitHub não configurado', texto: 'Sem ele o painel não busca versões nem atualiza. Rode scripts\\configurar-token-github.ps1 no servidor.' });
  else if (t.dias !== null && t.dias <= 30) lista.push({ nivel: t.dias <= 7 ? 'erro' : 'alerta', titulo: t.dias < 0 ? 'Token do GitHub vencido' : `Token do GitHub expira em ${t.dias} dia(s)`, texto: 'Gere um novo no GitHub (Contents: Read-only) e rode scripts\\configurar-token-github.ps1 no servidor.' });
  if (m.disco_livre_gb != null && m.disco_livre_gb < 10) lista.push({ nivel: m.disco_livre_gb < 5 ? 'erro' : 'alerta', titulo: `Pouco espaço em disco: ${numero(m.disco_livre_gb, 1)} GB livres`, texto: 'Builds, logs e atualizações podem falhar.' });
  if (m.ram >= 90) lista.push({ nivel: 'alerta', titulo: `Memória do servidor em ${numero(m.ram)}%`, texto: 'Veja na lista quem está usando mais RAM.' });
  const falhas = Object.entries(estado.repos).filter(([, r]) => r.versao && r.versao.erro_busca);
  if (falhas.length) {
    lista.push({ nivel: 'alerta', titulo: `Não consegui buscar ${falhas.length} repositório(s) no GitHub`, texto: `${falhas.map(([n]) => n).join(', ')}: ${falhas[0][1].versao.erro_busca}` });
  }
  for (const [repo, r] of Object.entries(estado.repos)) {
    const h = r.homologacao;
    if (!h) continue;
    const id = r.servicos.find((sid) => (h.servicos || []).some((t) => t.id === sid)) || r.servicos[0];
    const det = { rotulo: 'Ver teste', acao: 'detalhes', id };
    if (h.situacao === 'falhou') lista.push({ nivel: 'alerta', titulo: `O teste da versão ${h.curto} de ${repo} falhou`, texto: h.erro || 'Veja a saída da tarefa.', acoes: [det] });
    else if (h.situacao === 'pronto') lista.push({ nivel: 'alerta', titulo: `Versão ${h.curto} de ${repo} em teste, esperando publicar ou descartar`, texto: `Desde ${dataHora(h.criado)}${h.por ? ` (${h.por})` : ''}.`, acoes: [det] });
  }
  // Resumo da aba SQL (painel-sql.js, carregado depois): um item só, com o primeiro alerta de lá.
  const atencaoSql = typeof sql !== 'undefined' && sql && sql.atencao ? sql.atencao : [];
  if (atencaoSql.length) {
    const n = atencaoSql.length;
    lista.push({ nivel: atencaoSql.some((i) => i.nivel === 'erro') ? 'erro' : 'alerta',
      titulo: `Aba SQL: ${n} item(ns) precisa(m) de atenção`,
      texto: atencaoSql[0].titulo + (n > 1 ? ` (e mais ${n - 1})` : ''), acoes: [{ rotulo: 'Abrir aba SQL', acao: 'aba-sql', id: 'sql' }] });
  }
  return lista;
}

// Itens do reinício do servidor que o usuário já viu ("Já vi"), por boot: `${boot}|${id}`.
function bootVistos() {
  try { const l = JSON.parse(lembrar('boot-visto', '[]')); return Array.isArray(l) ? l : []; } catch (e) { return []; }
}

function problemasBoot() {
  const b = estado.boot_resumo;
  if (!b || !b.concluido) return [];
  const vistos = bootVistos();
  const lista = [];
  const visto = (id) => vistos.includes(`${b.boot}|${id}`);
  const jaVi = (id) => ({ rotulo: 'Já vi', acao: 'boot-visto', id: `${b.boot}|${id}` });
  if (!b.no_horario && !visto('servidor')) {
    lista.push({ nivel: 'alerta', titulo: `O servidor reiniciou fora de hora (${dataHora(b.boot)})`,
      texto: `O reinício agendado é às ${estado.reinicio_diario}. Pode ter sido queda de energia ou reinício manual.`, acoes: [jaVi('servidor')] });
  }
  const quando = b.no_horario ? `do reinício das ${estado.reinicio_diario}` : 'do reinício do servidor';
  for (const sid of b.nao_voltaram) {
    const s = servico(sid);
    if (!s || visto(sid)) continue;
    const agoraNoAr = instalado(s) && noAr(s);
    const jaNoAr = `já está no ar${s.status.desde ? ` desde ${dataHora(s.status.desde)}` : ''}`;
    // Reconstruído (painel subiu depois da janela): só se sabe que estava fora quando o painel subiu.
    const texto = b.reconstruido
      ? `Estava fora do ar quando o painel subiu (${dataHora(b.primeira_coleta)})${agoraNoAr ? `; ${jaNoAr}` : ' e continua fora'}.`
      : agoraNoAr ? `Não subiu nos 20 min depois do boot; ${jaNoAr}.` : 'Não subiu sozinho nos 20 min depois do boot e continua fora do ar.';
    lista.push({ nivel: agoraNoAr ? 'alerta' : 'erro', id: sid, texto,
      titulo: b.reconstruido ? `${s.nome} estava fora do ar depois ${quando}` : `${s.nome} não voltou depois ${quando}`,
      acoes: [{ rotulo: 'Ver logs', acao: 'detalhes', id: sid, logs: true }, jaVi(sid)] });
  }
  return lista;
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

function problemasExterno(x) {
  const st = x.status || {};
  if (st.estado === 'stopped') {
    return [{ nivel: 'alerta', titulo: `${x.nome} está parado`, texto: `Fora do gerenciador — verificar com o fornecedor.${x.observacao ? ` ${x.observacao}` : ''}`, acoes: [] }];
  }
  if (st.estado === 'nao_encontrado') {
    return [{ nivel: 'alerta', titulo: `Não encontrei ${x.nome} no servidor`, texto: 'Fora do gerenciador: confira o nome do serviço ou do processo em servicos.json (externos).', acoes: [] }];
  }
  return [];
}

// Tudo o que vai para "Precisa de atenção" (e para o título da aba), erros primeiro.
function todosProblemas() {
  const lista = problemasGerais().concat(problemasBoot(), estado.servicos.flatMap(problemasDoSistema),
    (estado.externos || []).flatMap(problemasExterno));
  return lista.sort((a, b) => (a.nivel === 'erro' ? 0 : 1) - (b.nivel === 'erro' ? 0 : 1));
}

const nivelMax = (lista) => (lista.some((p) => p.nivel === 'erro') ? 'erro' : lista.length ? 'alerta' : 'ok');
const temAtualizacao = (s) => (versaoDe(s).atras || 0) > 0;
const reposComAtualizacao = () => Object.entries(estado.repos).filter(([, r]) => r.versao && r.versao.atras > 0);

// ---------- carregamento ----------
let pedidoEstado = 0;
async function carregarEstado() {
  const meu = ++pedidoEstado;
  try {
    const novo = await api('/api/estado');
    // Numa máquina lenta uma resposta antiga pode chegar depois da nova: não desenhar estado velho.
    if (meu !== pedidoEstado) return;
    estado = novo;
    desenharTopo();
    desenharBotaoVerificar();
    desenharResumo();
    desenharAtencao();
    desenharTitulo();
    desenharGrupos();
    if (detalheId) desenharDetalhe();
  } catch (e) {
    if (meu === pedidoEstado) $('#atualizado').textContent = `Falha ao atualizar: ${e.message}`;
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

// ---------- topo ----------
// Medidores só com o "agora" (valor + barra); o histórico abre na gaveta "Uso do servidor".
const MEDIDORES = [['cpu', 'CPU', true], ['ram', 'Memória', true], ['disco', 'Disco', false]];

function montarMedidores() {
  $('#medidores').innerHTML = MEDIDORES.map(([chave, rotulo, hist]) => {
    const tag = hist ? 'button' : 'div';
    const attrs = hist ? ` type="button" data-abrir-uso="${chave}" title="Ver o histórico de ${rotulo === 'CPU' ? 'CPU' : 'memória'}"` : '';
    return `<${tag} class="medidor${hist ? ' clicavel' : ''}" data-medidor="${chave}"${attrs}>
      <span class="medidor-rotulo"><span>${rotulo}</span>${hist ? '<span class="medidor-ver">histórico ›</span>' : ''}</span>
      <span class="medidor-valor">—</span>
      <span class="barra" role="progressbar" aria-label="${rotulo}" aria-valuemin="0" aria-valuemax="100"><span></span></span>
      <span class="medidor-detalhe">coletando…</span></${tag}>`;
  }).join('');
}

// Atualiza no lugar (sem recriar): o foco do teclado não se perde a cada 5 s.
function medidor(chave, valor, detalhe, nivel) {
  const m = $(`[data-medidor="${chave}"]`);
  const p = Math.min(100, Math.max(0, valor || 0));
  m.querySelector('.medidor-valor').textContent = valor == null ? '—' : `${numero(p)}%`;
  const barra = m.querySelector('.barra');
  barra.className = `barra ${nivel}`;
  barra.setAttribute('aria-valuenow', Math.round(p));
  // A CSP (default-src 'self') bloqueia style="" inline no HTML; el.style via JS é permitido.
  barra.firstElementChild.style.width = `${Math.max(2, p)}%`;
  m.querySelector('.medidor-detalhe').textContent = detalhe;
}

// ---------- gaveta "Uso do servidor" (histórico de CPU/memória da máquina) ----------
const graficoCpuMaquina = criarGrafico('CPU', pct, 'grande');
const graficoRamMaquina = criarGrafico('memória', pct, 'grande');
const HORAS_MAQUINA = [1, 6, 24, 168];
let horasMaquina = HORAS_MAQUINA.includes(Number(lembrar('uso-maquina-horas', '24'))) ? Number(lembrar('uso-maquina-horas', '24')) : 24;
let histMaquina = null; // { horas, dados }
let usoMaquinaAberto = false;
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
  $$('[data-horas-maquina]').forEach((b) => b.classList.toggle('ativo', Number(b.dataset.horasMaquina) === horasMaquina));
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
  const volta = $('[data-abrir-uso]');
  if (volta) volta.focus({ preventScroll: true });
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
  if (m.nome) {
    const discoPct = m.disco_total_gb && m.disco_livre_gb != null ? 100 - (m.disco_livre_gb / m.disco_total_gb) * 100 : null;
    const ramUsada = m.ram_total_gb ? (m.ram / 100) * m.ram_total_gb : null;
    medidor('cpu', m.cpu, 'uso do processador agora', m.cpu >= 90 ? 'erro' : m.cpu >= 70 ? 'alerta' : '');
    medidor('ram', m.ram, ramUsada != null ? `${numero(ramUsada, 1)} de ${numero(m.ram_total_gb)} GB em uso` : '', m.ram >= 90 ? 'erro' : m.ram >= 80 ? 'alerta' : '');
    medidor('disco', discoPct, m.disco_livre_gb == null ? 'sem leitura do disco'
      : `${numero(m.disco_livre_gb, 1)} GB livres${m.disco_total_gb ? ` de ${numero(m.disco_total_gb)} GB` : ''}`, m.disco_livre_gb == null ? '' : m.disco_livre_gb < 5 ? 'erro' : m.disco_livre_gb < 10 ? 'alerta' : '');
  }
  desenharBoot();
  // Chip discreto: o alerta (com a cor) é o item em "Precisa de atenção".
  const t = estado.token;
  const tok = $('#token');
  tok.hidden = !(!t.configurado || (t.dias !== null && t.dias <= 30));
  tok.textContent = !t.configurado ? 'Sem token do GitHub' : t.dias < 0 ? 'Token GitHub vencido' : `Token GitHub: ${t.dias} dia(s)`;
  tok.className = 'selo';
  $('#btn-reiniciar-painel').hidden = !estado.painel_servico;

  $('#n-operacao').hidden = !estado.alertas_ativos;
  $('#n-operacao').textContent = estado.alertas_ativos || '';
  const ativas = estado.tarefas_ativas || [];
  $('#n-tarefas').hidden = !ativas.length;
  $('#n-tarefas').textContent = ativas.length;
  const faixa = $('#faixa-tarefa');
  const rodando = ativas.find((t) => t.status === 'rodando') || ativas[0];
  faixa.hidden = !rodando;
  if (rodando) {
    const fila = ativas.length - 1;
    trocarHtml(faixa, `<span class="ponto info pulsando"></span>
      <span><strong>${rodando.status === 'rodando' ? 'Executando' : 'Na fila'}:</strong> ${esc(rodando.titulo)}
      ${rodando.inicio ? `<span class="suave">· há ${desde(rodando.inicio)}</span>` : ''}
      ${fila > 0 ? `<span class="suave">· mais ${fila} tarefa(s)</span>` : ''}</span>
      <button class="btn pequeno" data-ver-tarefa="${esc(rodando.id)}">Ver saída</button>`);
  }
  $('#atualizado').textContent = estado.atualizado ? `Dados de ${dataHora(estado.atualizado)} · atualiza sozinho a cada 5 s` : '';
}

// ---------- resumo ----------
function desenharResumo() {
  const inst = estado.servicos.filter(instalado);
  const noArLista = inst.filter(noAr);
  const fora = inst.length - noArLista.length;
  const probs = todosProblemas();
  const atual = reposComAtualizacao();
  const ativas = estado.tarefas_ativas || [];
  const ua = estado.usuarios_ativos || { pessoas: 0, sistemas_com_uso: 0 };
  const nUa = $('#n-usuarios');
  nUa.textContent = ua.pessoas;
  nUa.hidden = !ua.pessoas;
  const card = (nivel, rotulo, valor, detalhe, alvo) =>
    `<button class="resumo-item ${nivel}" data-resumo="${alvo}"><span class="resumo-rotulo">${rotulo}</span>
      <span class="resumo-valor">${valor}</span><span class="resumo-detalhe">${detalhe}</span></button>`;
  $('#resumo').innerHTML = [
    card(fora ? 'erro' : 'ok', 'Sistemas no ar', `${noArLista.length}<small> de ${inst.length}</small>`,
      fora ? `${fora} fora do ar ou com erro` : 'todos respondendo', 'todos'),
    card(nivelMax(probs), 'Precisam de atenção', probs.length, probs.length ? esc(probs[0].titulo) : 'nada pendente', 'atencao'),
    card(atual.length ? 'info' : 'ok', 'Atualizações no GitHub', atual.length,
      atual.length ? esc(atual.map(([n]) => n).join(', ')) : 'tudo na última versão', 'atualizacao'),
    card(ativas.length ? 'info' : '', 'Tarefas em andamento', ativas.length,
      ativas.length ? esc(ativas[0].titulo) : 'nenhuma agora', 'tarefas'),
    card(ua.pessoas ? 'info' : '', 'Usuários ativos agora', ua.pessoas,
      ua.pessoas ? `em ${ua.sistemas_com_uso} sistema${ua.sistemas_com_uso === 1 ? '' : 's'}` : 'ninguém usando agora', 'usuarios'),
  ].join('');
}

// ---------- atenção ----------
function botaoAcao(a) {
  const attrs = (a.repo ? `data-repo="${esc(a.repo)}"` : `data-id="${esc(a.id)}"`) + (a.log ? ` data-log="${esc(a.log)}"` : '')
    + (a.logs ? ' data-logs="1"' : '');
  return `<button class="btn pequeno ${a.classe || ''}" data-acao="${a.acao}" ${attrs}>${esc(a.rotulo)}</button>`;
}

function desenharAtencao() {
  const probs = todosProblemas();
  const box = $('#atencao');
  box.hidden = !probs.length;
  if (!probs.length) return;
  trocarHtml(box, `<div class="cartao-topo"><h2><span class="ponto ${nivelMax(probs)}"></span> Precisa de atenção</h2>
      <span class="suave">${probs.length} item(ns)</span></div>
    <ul class="atencao-lista">${probs.map((p) => `<li>
      <span class="ponto ${p.nivel}"></span>
      <div class="atencao-texto"><strong>${esc(p.titulo)}</strong><span class="suave">${esc(p.texto)}</span></div>
      <div class="atencao-acoes">${(p.acoes || []).map(botaoAcao).join('')}</div></li>`).join('')}</ul>`);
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
  document.title = probs.length ? `${erro ? '⚠ ' : ''}(${probs.length}) ${TITULO_BASE}` : TITULO_BASE;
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
  if (h) return `<span class="selo info" title="${esc(h.assunto || '')}">em teste: ${esc(h.curto)}</span> ${seloCi(ciDe(s.repo, 'remoto'))}`;
  if (v.atras) return `<button class="selo info" data-acao="atualizar" data-repo="${esc(s.repo)}" title="Ver o que mudou e atualizar">⬆ ${v.atras} atualização(ões)</button> ${seloCi(ciDe(s.repo, 'remoto'))}`;
  if (v.alterado) return '<span class="selo alerta">alterado no servidor</span>';
  if (v.frente) return `<span class="selo alerta">${v.frente} commit(s) só aqui</span>`;
  if (v.erro) return '<span class="selo erro">erro no git</span>';
  return `<span class="selo ok" title="${esc(v.assunto)}">✓ atualizado</span> <code>${esc(v.curto)}</code> ${seloCi(ciDe(s.repo, 'local'))}`;
}

// Quantas pessoas usam o sistema agora (sessoes.py); clicar abre a aba Usuários ativos.
function seloUsuarios(id) {
  const n = ((estado.usuarios_ativos || {}).por_sistema || {})[id];
  if (!n) return '';
  return `<button class="selo usuarios" data-ver-usuarios="${esc(id)}" title="Ver quem está usando agora">● ${n} ${n === 1 ? 'usuário' : 'usuários'}</button>`;
}

function linhaSistema(s) {
  const st = s.status || {};
  const sit = situacao(s);
  const ocupado = !!s.tarefa;
  let rapida = '';
  if (ocupado) rapida = '<button class="btn pequeno" disabled>Em andamento…</button>';
  else if (s.painel) rapida = '';
  else if (st.estado === 'stopped') rapida = `<button class="btn pequeno primario" data-acao="iniciar" data-id="${esc(s.id)}">Iniciar</button>`;
  else if (st.estado === 'running') rapida = `<button class="btn pequeno" data-acao="reiniciar" data-id="${esc(s.id)}">Reiniciar</button>`;
  const porta = st.porta
    ? `<a href="${esc(urlSistema(s.id, st.porta))}" target="_blank" rel="noopener" title="Abrir o sistema">:${esc(st.porta)} ↗</a>`
    : `<span class="suave">${s.porta || s.porta_teste ? '—' : 'sem porta'}</span>`;
  const recursos = st.estado === 'running' && st.ram_mb != null
    ? `<strong>${numero(st.cpu, 1)}%</strong> CPU · <strong>${memoria(st.ram_mb)}</strong>` : '';
  const tags = [
    s.critico ? '<span class="selo alerta">crítico</span>' : '',
    st.modo === 'teste' ? '<span class="selo info">teste</span>' : '',
    s.painel ? '<span class="selo info">este painel</span>' : '',
    seloUsuarios(s.id),
  ].join('');
  return `<div class="sis ${s.id === detalheId ? 'selecionado' : ''}" data-sis="${esc(s.id)}">
    <span class="ponto ${sit.nivel}${sit.pulsando ? ' pulsando' : ''}"></span>
    <div class="sis-nome"><strong>${esc(s.nome)}</strong><span class="sis-sub">${esc(s.id)} ${tags}</span></div>
    <div class="sis-estado"><span class="estado-txt ${sit.nivel}">${esc(sit.texto)}</span><span class="suave">${esc(sit.detalhe)}</span></div>
    <div class="sis-porta">${porta}</div>
    <div class="sis-recursos">${recursos}</div>
    <div class="sis-versao">${celulaVersao(s)}</div>
    <div class="sis-acoes">${rapida}<button class="btn pequeno fantasma" data-acao="detalhes" data-id="${esc(s.id)}">Detalhes</button></div>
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
  const recursos = st.estado === 'running' && st.ram_mb != null
    ? `<strong>${numero(st.cpu, 1)}%</strong> CPU · <strong>${memoria(st.ram_mb)}</strong>` : '';
  return `<div class="sis externo">
    <span class="ponto ${sit.nivel}"></span>
    <div class="sis-nome"><strong>${esc(x.nome)}</strong><span class="sis-sub"><span class="selo">fora do gerenciador</span>${x.observacao ? ` ${esc(x.observacao)}` : ''}</span></div>
    <div class="sis-estado"><span class="estado-txt ${sit.nivel}">${esc(sit.texto)}</span><span class="suave">${esc(sit.detalhe)}</span></div>
    <div class="sis-porta sis-portas">${portas || '<span class="suave">—</span>'}</div>
    <div class="sis-recursos">${recursos}</div>
    <div class="sis-versao"></div>
    <div class="sis-acoes"></div>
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
    c.classList.toggle('ativo', c.dataset.filtro === filtro);
  });
  trocarHtml($('#grupos'), grupos.length
    ? grupos.map(([titulo, sub, lista, linha]) => `<div class="grupo">
        <div class="grupo-titulo"><h2>${titulo}</h2><span>${sub ? sub + ' · ' : ''}${lista.length}</span></div>
        <div class="cartao lista-sis">${lista.map(linha).join('')}</div></div>`).join('')
    : `<div class="cartao vazio">${filtro === 'atencao' ? '✓ Nenhum sistema precisa de atenção.' : filtro === 'atualizacao' ? '✓ Todos os sistemas estão na última versão.' : 'Nenhum sistema encontrado.'}</div>`);
}

// ---------- gaveta de detalhes ----------
function abrirDetalhe(id, log = null, focoLogs = false) {
  fecharUsoMaquina();
  const outro = id !== detalheId;
  detalheId = id;
  $('#detalhe').hidden = false;
  $('#fundo-gaveta').hidden = false;
  if (outro) { historicoDetalhe = null; $('#log-busca').value = ''; nivelLog(false); limparUsoDetalhe(); }
  desenharDetalhe();
  desenharGrupos();
  carregarListaLogs(log);
  carregarHistoricoDetalhe();
  if (outro) carregarUsoDetalhe();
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
  blocoUso.querySelectorAll('[data-horas]').forEach((b) => b.classList.toggle('ativo', Number(b.dataset.horas) === horasUso));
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
  detalheId = null;
  $('#detalhe').hidden = true;
  $('#fundo-gaveta').hidden = true;
  $('#log-arquivo').innerHTML = '';
  mensagemLog('');
  if (estado) desenharGrupos();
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
      ${v.atras ? `Atualizar (${v.atras} nova(s))` : 'Atualizar do GitHub'}</button>`);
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
      versao += `<div class="caixa info"><strong>${v.atras} atualização(ões) no GitHub</strong> ${seloCi(ciDe(s.repo, 'remoto'), true)}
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
  } catch (e) { /* a gaveta continua com o que tinha */ }
}

// Atualização que pode ser desfeita: a última mudança de código do repositório (atualizar/voltar que
// chegou a trocar o commit) precisa ser uma atualização, e nada pode estar rodando no repositório.
function atualizacaoParaVoltar(s, tarefas, ocupado) {
  const doRepo = tarefas.filter((t) => t.alvos.includes(`repo:${s.repo}`));
  if (ocupado || doRepo.some((t) => ['fila', 'rodando'].includes(t.status))) return null;
  const ultima = doRepo.find((t) => ['atualizar', 'voltar'].includes(t.tipo) && t.meta && t.meta.depois);
  // Se a atualização já voltou sozinha (voltou_para), o código está na versão anterior: nada a desfazer.
  return ultima && ultima.tipo === 'atualizar' && ultima.meta.antes && !ultima.meta.voltou_para ? ultima : null;
}

function blocoHistorico(s, ocupado) {
  if (!historicoDetalhe || historicoDetalhe.id !== s.id) return '<p class="suave">carregando…</p>';
  const { tarefas } = historicoDetalhe;
  if (!tarefas.length) return '<p class="suave">Nenhuma ação registrada para este sistema.</p>';
  const voltar = atualizacaoParaVoltar(s, tarefas, ocupado);
  const itens = tarefas.slice(0, 5).map((t) => {
    const [rot] = sitTarefa(t);
    return `<li>${pontoTarefa(t)}
      <div class="hist-texto"><strong>${esc(t.titulo)}</strong>
        <span class="suave">${dataHora(t.criada)} · ${esc(rot)}${duracaoTarefa(t) ? ` · ${duracaoTarefa(t)}` : ''}${t.meta && t.meta.por ? ` · ${esc(t.meta.por)}` : ''}</span>
        ${t.resultado ? `<span class="hist-resultado">${esc(t.resultado)}</span>` : ''}</div>
      <button class="btn pequeno fantasma" data-ver-tarefa="${esc(t.id)}">ver saída</button></li>`;
  }).join('');
  const botao = voltar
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

async function carregarListaLogs(preferido = null) {
  const id = detalheId;
  const sel = $('#log-arquivo');
  mensagemLog('carregando…');
  $('#log-baixar').hidden = true;
  try {
    const { arquivos } = await api(`/api/servicos/${encodeURIComponent(id)}/logs`);
    if (id !== detalheId) return;
    // Mais útil primeiro: log próprio do app, depois saída, erros e o log do WinSW.
    const ordem = (a) => (a.nome.startsWith('app/') ? 0 : a.nome.endsWith('.out.log') ? 1 : a.nome.endsWith('.err.log') ? 2 : 3);
    const rotulo = (a) => (a.nome.startsWith('app/') ? `Log do sistema (${a.nome.slice(4)})`
      : a.nome.endsWith('.out.log') ? 'Saída do programa' : a.nome.endsWith('.err.log') ? 'Erros do programa'
        : a.nome.endsWith('.wrapper.log') ? 'Serviço (WinSW)' : a.nome);
    arquivos.sort((a, b) => ordem(a) - ordem(b));
    sel.innerHTML = arquivos.map((a) => `<option value="${esc(a.nome)}">${esc(rotulo(a))} · ${numero(a.tamanho / 1024)} KB · ${dataHora(a.modificado)}</option>`).join('');
    if (!arquivos.length) { mensagemLog('Nenhum log encontrado.'); return; }
    if (preferido && arquivos.some((a) => a.nome === preferido)) sel.value = preferido;
    await lerLog(true);
  } catch (e) { mensagemLog(e.message); }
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
  } catch (e) { mensagemLog(e.message); }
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
  $$('[data-log-nivel]').forEach((b) => b.classList.toggle('ativo', !!b.dataset.logNivel === problemas));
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
  const node = inst.filter((s) => s.tipo === 'node');
  let corpo = '';
  if (v.atras) {
    corpo += `<p><strong>${v.atras}</strong> atualização(ões) em <code>${esc(repo)}</code> (<code>${esc(v.curto)}</code> → <code>${esc(v.remoto_curto)}</code>):</p>
      <ul class="commits">${(v.novos || []).map((c) => `<li><code>${esc(c.curto)}</code><span>${esc(c.assunto)}</span><span class="suave">${esc(c.autor)} · ${dataHora(c.data)}</span></li>`).join('')}</ul>`;
  } else {
    corpo += `<p>Pela última busca, <code>${esc(repo)}</code> já está igual ao GitHub. O painel busca de novo e, se não houver nada novo, não reinicia nada.</p>`;
  }
  if (inst.length) {
    corpo += `<p>Depois de baixar o código, reinstala e reinicia: ${inst.map((s) => `<strong>${esc(s.nome)}</strong>`).join(', ')}.</p>`;
    if (repo !== estado.infra) corpo += `<p class="suave">${inst.length > 1 ? 'Se algum deles não subir' : 'Se ele não subir'} na versão nova, o painel volta sozinho para <code>${esc(v.curto || 'a versão atual')}</code>${inst.length > 1 ? ' e reinstala todos' : ''}.</p>`;
  } else if (repo === estado.infra) {
    corpo += '<p>Só atualiza scripts e <code>servicos.json</code>. Para carregar mudanças no próprio painel, use "Reiniciar painel" depois.</p>';
  }
  if (node.length) corpo += `<div class="caixa alerta">${node.map((s) => esc(s.nome)).join(', ')} fica(m) parado(s) durante a instalação das dependências (npm), o que pode levar alguns minutos nesta máquina.</div>`;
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

async function voltarVersao(tid) {
  const achar = (lista) => (lista || []).find((x) => x.id === tid);
  let t = achar(historicoDetalhe && historicoDetalhe.tarefas) || achar(tarefasCache);
  if (!t) {
    try { t = achar((await api('/api/tarefas')).tarefas); } catch (e) { aviso(e.message, true); return; }
  }
  if (!t) return;
  const repo = t.alvos[0].slice(5);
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
  const ok = await confirmar({ titulo: 'Reiniciar painel', corpo: '<p>O painel fica fora por alguns segundos e a página recarrega sozinha. Os outros sistemas não são afetados.</p>', botao: 'Reiniciar' });
  if (!ok) return;
  try {
    await api('/api/painel/reiniciar', { corpo: {} });
    aviso('Reiniciando o painel…');
    setTimeout(() => location.reload(), 12000);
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
  const lista = bootVistos().filter((k) => k.startsWith(`${boot}|`));
  if (!lista.includes(chave)) lista.push(chave);
  guardar('boot-visto', JSON.stringify(lista));
  desenharResumo();
  desenharAtencao();
  desenharTitulo();
}

function executarAcao(el) {
  const { acao, id, repo } = el.dataset;
  if (acao === 'detalhes') abrirDetalhe(id, el.dataset.log, !!el.dataset.logs);
  else if (acao === 'erros-visto') errosVistos(id);
  else if (acao === 'boot-visto') bootVisto(id);
  else if (acao === 'atualizar') atualizarRepo(repo);
  else if (acao === 'homologar') homologarRepo(repo);
  else if (acao === 'publicar') publicarRepo(repo);
  else if (acao === 'descartar-teste') descartarTeste(repo);
  else if (acao === 'reiniciar-painel') reiniciarPainel();
  else if (acao === 'aba-sql') { abrirAba('sql'); window.scrollTo({ top: 0 }); }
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
  } catch (e) { aviso(e.message, true); }
}

function desenharResumoTarefa(t) {
  const box = $('#saida-resumo');
  if (!t) { box.hidden = true; return; }
  const [rot, cls] = sitTarefa(t);
  $('#saida-status').hidden = false;
  $('#saida-status').textContent = rot;
  $('#saida-status').className = `selo ${cls}`;
  const podeVoltar = t.tipo === 'atualizar' && t.meta && t.meta.antes && t.meta.depois && !t.meta.voltou_para
    && !['fila', 'rodando'].includes(t.status);
  const texto = t.resultado || (t.status === 'rodando' ? `Executando há ${duracaoTarefa(t)}…` : t.status === 'fila' ? 'Aguardando a tarefa anterior terminar.' : '');
  box.hidden = !texto && !podeVoltar;
  box.innerHTML = `<div class="caixa ${cls}">${esc(texto)}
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
  } catch (e) { aviso(e.message, true); } finally {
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
  } catch (e) { aviso(e.message, true); }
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
  abaAtual = nome;
  guardar('aba', nome);
  $$('.aba').forEach((b) => b.classList.toggle('ativa', b.dataset.aba === nome));
  $$('.painel-aba').forEach((s) => { s.hidden = s.id !== `aba-${nome}`; });
  if (nome === 'tarefas') { carregarTarefas(); if (tarefaAberta) abrirTarefa(tarefaAberta); }
  if (nome === 'builds') carregarBuilds();
  // A aba SQL fica em painel-sql.js (carregado depois deste arquivo).
  if (nome === 'sql' && typeof abrirAbaSql === 'function') abrirAbaSql();
  if (nome === 'operacao' && typeof abrirAbaOperacao === 'function') abrirAbaOperacao();
  if (nome === 'usuarios' && typeof abrirAbaSessoes === 'function') abrirAbaSessoes();
  if (nome === 'whatsapp' && typeof abrirAbaWhatsapp === 'function') abrirAbaWhatsapp();
}

function definirFiltro(novo) {
  filtro = novo;
  guardar('filtro', novo);
  if (estado) desenharGrupos();
}

$$('.aba').forEach((b) => b.addEventListener('click', () => abrirAba(b.dataset.aba)));
$$('.chip[data-filtro]').forEach((c) => c.addEventListener('click', () => definirFiltro(c.dataset.filtro)));
$('#busca').addEventListener('input', (ev) => { busca = ev.target.value.trim().toLowerCase(); if (estado) desenharGrupos(); });

document.addEventListener('click', (ev) => {
  const verTarefa = ev.target.closest('[data-ver-tarefa]');
  if (verTarefa) { if (detalheId) fecharDetalhe(); abrirAba('tarefas'); abrirTarefa(verTarefa.dataset.verTarefa); return; }
  const verUsuarios = ev.target.closest('[data-ver-usuarios]');
  if (verUsuarios) {
    if (!document.body.classList.contains('perfil-leitura')) { sessoesFoco = verUsuarios.dataset.verUsuarios; abrirAba('usuarios'); }
    return;
  }
  const resumo = ev.target.closest('[data-resumo]');
  if (resumo) {
    if (resumo.dataset.resumo === 'tarefas') abrirAba('tarefas');
    else if (resumo.dataset.resumo === 'usuarios') { if (!document.body.classList.contains('perfil-leitura')) abrirAba('usuarios'); }
    else { definirFiltro(resumo.dataset.resumo); $('.barra-filtros').scrollIntoView({ behavior: 'smooth', block: 'start' }); }
    return;
  }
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
preLog.addEventListener('scroll', () => {
  logGrudado = logNoFim();
  // Voltou ao fim com linhas novas guardadas: mostra já, sem esperar a próxima leitura.
  if (logPendente && logGrudado && !selecionandoLog()) mostrarLinhas(logPendente, true);
  else desenharBotaoFim();
}, { passive: true });
// Gaveta expandida/recolhida ou janela redimensionada: quem estava no fim continua no fim.
new ResizeObserver(() => { if (logGrudado) preLog.scrollTop = preLog.scrollHeight; }).observe(preLog);
$('#filtro-tarefas').addEventListener('change', (ev) => { filtroTarefas = ev.target.value; carregarTarefas(); });
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Escape' || $('#modal').open || ev.defaultPrevented) return;
  if (!$('#menu-lista').hidden) fecharMenu();
  else if (detalheId) fecharDetalhe();
  else if (usoMaquinaAberto) fecharUsoMaquina();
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
    if (falhas.length) aviso(`Não consegui buscar ${falhas.length} repositório(s) no GitHub: ${falhas.map(([n]) => n).join(', ')}.`, true);
    else if (novas.length) aviso(`GitHub verificado: ${novas.length} repositório(s) com atualização (${novas.map(([n]) => n).join(', ')}).`);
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
setInterval(() => { if (!document.hidden) carregarEstado(); }, 5000);
setInterval(() => { if (!document.hidden && detalheId && $('#log-auto').checked) lerLog(); }, 5000);
setInterval(() => { if (!document.hidden && detalheId) carregarHistoricoDetalhe(); }, 5000);
setInterval(() => {
  if (document.hidden || abaAtual !== 'tarefas') return;
  carregarTarefas();
  lerSaida();
}, 2500);
setInterval(() => { if (!document.hidden && abaAtual === 'builds') carregarBuilds(); }, 10000);
// O histórico ganha um ponto por minuto: buscar mais que isso não mostra nada novo.
setInterval(() => { if (!document.hidden && usoMaquinaAberto) carregarHistMaquina(); }, 60000);
setInterval(() => { if (!document.hidden && detalheId) carregarUsoDetalhe(); }, 60000);

filtro = lembrar('filtro', 'todos');
if (['500', '2000', '5000'].includes(lembrar('log-linhas', '500'))) $('#log-linhas').value = lembrar('log-linhas', '500');
if (lembrar('log-expandido', '') === '1') expandirLogs(true);
abrirAba(lembrar('aba', 'sistemas'));
montarMedidores();
carregarEstado();
