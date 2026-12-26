'use strict';
// Aba SQL: catálogo dos programas SQL (repositório sql-empresa), situação ao vivo no banco, jobs
// lidos do script e anexos. Usa os utilitários de painel.js ($, esc, api, aviso, confirmar,
// trocarHtml, data, dataHora, hora, numero, lembrar, guardar, abaAtual), carregado antes.
// Texto vindo do banco ou do repositório sempre passa por esc() ou textContent.

let sql = null;          // resposta de /api/sql/catalogo
let sqlErro = null;      // erro ao carregar (repositório ausente etc.)
let sqlCarregando = false;
let sqlPedido = 0;       // número do último pedido do catálogo (respostas antigas são descartadas)
let sqlCarregadoEm = 0;
let sqlFalhouEm = 0;     // última leitura que falhou: a automática espera o mesmo intervalo para tentar de novo
let sqlForcando = false; // "Atualizar"/"Tentar de novo" em andamento (clique repetido não dispara outro pedido)
let sqlEnviandoGit = false;
let sqlDescobrirPedido = 0;
let visorPedido = 0;     // conteúdo do visor: só a resposta do último "Ver código"/"Comparar" aberto vale
let sqlFiltro = lembrar('sql-filtro', 'todos');
let sqlTipo = '';
let sqlBusca = '';
let sqlAberto = null;    // id do programa na gaveta
const sqlDetalhes = new Map();  // nome -> { carregando, erro, objeto, detalhes }
const sqlDetAbertos = new Set();
let sqlDescobrir = null; // resposta de /api/sql/descobrir
let sqlDescobrirAberto = false;
let sqlHist = null;      // { pid, carregando, erro, dados }: /api/sql/programas/<pid>/historico
const sqlHistAbertos = new Set();  // "h|<nome>" das linhas do tempo abertas na gaveta
let diffAtual = null;    // comparação mostrada no visor
const diffExpandidos = new Set();  // trechos iguais que o usuário abriu

const ROTULO = { procedure: 'SP', funcao: 'função', view: 'view', trigger: 'trigger', tabela: 'tabela', job: 'job' };
const PLURAL = { procedure: 'SPs', funcao: 'funções', view: 'views', trigger: 'triggers', tabela: 'tabelas', job: 'jobs' };
const ORDEM_TIPO = ['tabela', 'funcao', 'view', 'procedure', 'trigger', 'job'];
const SITUACAO = { producao: ['produção', 'ok'], teste: ['teste', 'info'], desativado: ['desativado', ''] };
const EXT_ACEITAS = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'pdf', 'txt', 'md', 'sql', 'html', 'drawio'];
const MAX_ANEXO = 25 * 1024 * 1024;

// ---------- utilitários ----------
function inicioDia(d) { const x = new Date(d); x.setHours(0, 0, 0, 0); return x; }

// "há 5 min", "hoje às 10:32", "ontem às 16:32", "há 3 dias", "há 2 meses".
function relativo(iso) {
  const d = data(iso);
  if (!d) return '';
  const s = (Date.now() - d) / 1000;
  if (s < 60) return 'agora há pouco';
  if (s < 3600) return `há ${Math.floor(s / 60)} min`;
  const dias = Math.round((inicioDia(new Date()) - inicioDia(d)) / 864e5);
  if (dias === 0) return `hoje às ${hora(d)}`;
  if (dias === 1) return `ontem às ${hora(d)}`;
  if (dias < 30) return `há ${dias} dias`;
  if (dias < 365) { const m = Math.round(dias / 30); return `há ${m} ${m === 1 ? 'mês' : 'meses'}`; }
  return `em ${d.toLocaleDateString('pt-BR')}`;
}
const dataCompleta = (iso) => { const d = data(iso); return d ? `${d.toLocaleDateString('pt-BR')} ${hora(d)}` : ''; };
// "01/10 às 15:20" (com o ano, se não for o atual).
const quando = (iso) => {
  const d = data(iso);
  if (!d) return '';
  const opc = d.getFullYear() === new Date().getFullYear() ? { day: '2-digit', month: '2-digit' } : { day: '2-digit', month: '2-digit', year: 'numeric' };
  return `${d.toLocaleDateString('pt-BR', opc)} às ${hora(d)}`;
};
const tamanho = (b) => (b == null ? '' : b >= 1048576 ? `${numero(b / 1048576, 1)} MB` : `${numero(Math.max(1, b / 1024))} KB`);
const programaSql = (id) => (sql ? sql.programas.find((p) => p.id === id) : null);
const urlAnexo = (pid, arquivo, baixar = false) => `/api/sql/programas/${encodeURIComponent(pid)}/anexo?arquivo=${encodeURIComponent(arquivo)}${baixar ? '&baixar=1' : ''}`;
const atr = (nome, v) => (v == null ? '' : ` data-${nome}="${esc(v)}"`);

// api() de painel.js só manda JSON; o upload vai com FormData e precisa do status (409 = já existe).
async function enviarFormData(caminho, fd) {
  const resp = await fetch(caminho, { method: 'POST', headers: { 'X-CSRF-Token': CSRF }, body: fd });
  if (resp.status === 401) { location.href = '/login'; throw new Error('Sessão expirada'); }
  const dados = await resp.json().catch(() => ({}));
  if (!resp.ok) { const e = new Error(dados.erro || `Erro ${resp.status}`); e.status = resp.status; e.dados = dados; throw e; }
  return dados;
}

function avisoGravacao(r, texto) {
  // O erro do git já vem com ponto final às vezes: tira antes de fechar a frase (senão fica "..").
  const motivo = String((r && r.erro_envio) || 'veja o aviso na aba').trim().replace(/[.\s]+$/, '');
  if (r && r.enviado === false) aviso(`${texto} Salvo no servidor, mas não foi para o GitHub: ${motivo}.`, true);
  else aviso(texto);
}

async function copiarTexto(texto) {
  // navigator.clipboard só existe em HTTPS/localhost; o painel roda em HTTP pelo IP.
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(texto); return; } catch (e) { /* cai no modo antigo */ }
  }
  const area = document.createElement('textarea');
  area.value = texto;
  area.setAttribute('readonly', '');
  area.className = 'fora-da-tela';
  // Com um <dialog> modal aberto o resto da página fica inerte: o campo vai dentro do diálogo.
  (document.querySelector('dialog[open]') || document.body).append(area);
  area.select();
  const ok = document.execCommand('copy');
  area.remove();
  if (!ok) throw new Error('O navegador não deixou copiar.');
}

function baixarTexto(nome, texto) {
  const url = URL.createObjectURL(new Blob([texto], { type: 'text/plain;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = nome;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// ---------- carregamento ----------
// clicado = "Atualizar"/"Tentar de novo": um clique repetido enquanto o pedido anterior não volta é ignorado.
async function carregarSql(forcar = false, clicado = false) {
  if (!document.body.classList.contains('perfil-admin')) return; // aba SQL: só administrador (o servidor dá 403)
  if (sqlCarregando && !forcar) return;
  if (clicado && sqlForcando) return;
  // Depois de uma gravação a leitura forçada pode cruzar com uma automática mais antiga: só a
  // resposta do pedido mais novo vale (senão a tela volta ao estado de antes da gravação).
  const meu = ++sqlPedido;
  sqlCarregando = true;
  if (clicado) sqlForcando = true;
  if (sql) desenharFontesSql(); else desenharSql();
  try {
    // Forçar faz pull/push no GitHub: é POST (com CSRF e auditoria).
    const novo = forcar ? await api('/api/sql/catalogo/atualizar', { corpo: {} }) : await api('/api/sql/catalogo');
    if (meu !== sqlPedido) return;
    sql = novo;
    sqlErro = null;
    sqlCarregadoEm = Date.now();
  } catch (e) {
    if (meu !== sqlPedido) return;
    // A leitura automática que falha de novo não repete o aviso (a faixa do topo mostra "sem atualizar");
    // avisa na primeira falha e quando a pessoa pediu.
    if (sql && (clicado || !sqlErro)) aviso(`Não consegui atualizar a aba SQL: ${e.message}`, true);
    sqlErro = e.message;
    sqlFalhouEm = Date.now();
  } finally {
    if (meu === sqlPedido) sqlCarregando = false;
    // Pedido superado por um mais novo sai sem redesenhar: o botão volta aqui.
    if (clicado) { sqlForcando = false; marcarBotoesSql(); }
  }
  desenharSql();
  if (sqlAberto) {
    desenharGavetaSql();
    if (forcar) carregarHistoricoSql(sqlAberto);
  }
  // O resumo da aba Sistemas tem um item com os alertas daqui (painel.js, problemasGerais).
  if (typeof estado !== 'undefined' && estado) { desenharAtencao(); desenharTitulo(); }
}

function abrirAbaSql() {
  if (!sql || Date.now() - sqlCarregadoEm > 60000) carregarSql();
  else desenharSql();
}

// ---------- regras ----------
const itensDoPrograma = (p) => (sql ? sql.atencao.filter((i) => i.programa === p.id) : []);

function nivelPrograma(p) {
  const itens = itensDoPrograma(p);
  if (itens.some((i) => i.nivel === 'erro')) return 'erro';
  if (itens.length) return 'alerta';
  if (sql.banco.erro) return 'neutro';
  return p.situacao === 'desativado' ? 'neutro' : 'ok';
}

function passaFiltroSql(p) {
  if (sqlFiltro === 'atencao' && !itensDoPrograma(p).length) return false;
  if (['producao', 'teste', 'desativado'].includes(sqlFiltro) && p.situacao !== sqlFiltro) return false;
  if (sqlTipo && !p.objetos.some((o) => o.tipo === sqlTipo)) return false;
  if (sqlBusca) {
    const alvo = `${p.nome} ${p.id} ${p.descricao} ${p.objetos.map((o) => o.nome).join(' ')}`.toLowerCase();
    if (!alvo.includes(sqlBusca)) return false;
  }
  return true;
}

// ---------- desenho da aba ----------
// Botões fixos do topo (index.html) e os redesenhados: sem catálogo não há onde cadastrar nem com o que
// cruzar o Descobrir; "Atualizar"/"Tentar de novo" e o envio ao GitHub ficam travados enquanto o pedido anda.
function marcarBotoesSql() {
  const semCatalogo = !sql;
  document.querySelectorAll('#aba-sql [data-sql="novo-programa"], #aba-sql [data-sql="descobrir"]').forEach((b) => {
    b.disabled = semCatalogo;
    if (semCatalogo) b.dataset.titulo ??= b.title;
    b.title = semCatalogo ? 'Disponível quando o catálogo do sql-empresa abrir' : (b.dataset.titulo ?? b.title);
  });
  document.querySelectorAll('[data-sql="atualizar"]').forEach((b) => {
    b.disabled = sqlForcando;
    b.classList.toggle('carregando', sqlForcando);
  });
  document.querySelectorAll('[data-sql="git-enviar"]').forEach((b) => { b.disabled = sqlEnviandoGit; });
}

function desenharSql() {
  desenharFontesSql();
  desenharContadorSql();
  if (!sql) {
    $('#sql-resumo').innerHTML = '';
    $('#sql-atencao').hidden = true;
    $('#sql-chips').innerHTML = '';
    trocarHtml($('#sql-lista'), sqlErro
      ? `<div class="cartao vazio sql-erro-geral"><strong>Não consegui abrir a aba SQL</strong><p>${esc(sqlErro)}</p>
          <button class="btn" data-sql="atualizar">Tentar de novo</button></div>`
      : '<div class="cartao vazio">Carregando o catálogo…</div>');
    $('#sql-rodape').textContent = '';
    marcarBotoesSql();
    return;
  }
  desenharResumoSql();
  desenharAtencaoSql();
  desenharChipsSql();
  desenharListaSql();
  $('#sql-rodape').textContent = `Repositório em ${sql.repo}. Situação do banco guardada por até 1 min; "Atualizar" relê na hora.`;
  marcarBotoesSql();
}

function desenharContadorSql() {
  const n = $('#n-sql');
  const itens = sql ? sql.atencao : [];
  n.hidden = !itens.length;
  n.textContent = itens.length;
  n.className = `contador ${itens.some((i) => i.nivel === 'erro') ? 'erro' : itens.length ? 'alerta' : ''}`;
  n.title = itens.length ? `${plural(itens.length, 'item precisa', 'itens precisam')} de atenção na aba SQL` : '';
}

function desenharFontesSql() {
  const el = $('#sql-fontes');
  if (!sql) {
    // Sem catálogo: o ponto só aparece com o texto (antes ficava um ponto pulsando sozinho no canto).
    let html = '';
    if (sqlCarregando) html = '<span class="sql-fonte"><span class="ponto info pulsando"></span><span>Lendo o banco e o repositório…</span></span>';
    else if (sqlErro) html = '<span class="sql-fonte"><span class="ponto erro"></span><span class="c-erro">Catálogo sem leitura</span></span>';
    trocarHtml(el, html);
    marcarBotoesSql();
    return;
  }
  const b = sql.banco;
  const g = sql.git;
  const banco = b.erro
    ? `<span class="ponto erro"></span><span>Banco <strong>${esc(b.banco)}</strong> · <span class="c-erro">sem leitura</span></span>`
    : `<span class="ponto ok"></span><span>Banco <strong>${esc(b.banco)}</strong> · lido ${esc(relativo(b.lido_em))}</span>`;
  let repo;
  if (!g.clone) repo = '<span class="ponto erro"></span><span>Repositório <code>sql-empresa</code> · <span class="c-erro">não é um clone git</span></span>';
  else if (g.pendentes) {
    repo = `<span class="ponto alerta"></span><span>Repositório <code>${esc(g.branch)}</code> <code>${esc(g.curto)}</code> ·
      <button class="selo alerta" data-sql="git-enviar" title="${esc(g.erro || '')}">${plural(g.pendentes, 'alteração não enviada', 'alterações não enviadas')} ao GitHub · ${sqlEnviandoGit ? 'enviando…' : 'Tentar de novo'}</button></span>`;
  } else {
    const sinc = g.erro ? `<span class="c-alerta" title="${esc(g.erro)}">sem contato com o GitHub</span>`
      : g.sincronizado_em ? `igual ao GitHub (${esc(relativo(g.sincronizado_em))})` : 'tudo enviado';
    repo = `<span class="ponto ${g.erro ? 'alerta' : 'ok'}"></span><span>Repositório <code>${esc(g.branch || '?')}</code> <code>${esc(g.curto || '')}</code> · ${sinc}</span>`;
  }
  // Última leitura falhou: a tela ainda mostra a anterior, e isso fica dito aqui (o aviso sai uma vez só).
  const parado = sqlErro && !sqlCarregando
    ? `<span class="sql-fonte"><span class="ponto alerta"></span><span class="c-alerta" title="${esc(sqlErro)}">sem atualizar desde ${esc(hora(new Date(sqlCarregadoEm)))}</span></span>`
    : '';
  trocarHtml(el, `<span class="sql-fonte">${banco}</span><span class="sql-fonte">${repo}</span>${parado}
    ${sqlCarregando ? '<span class="sql-fonte suave"><span class="ponto info pulsando"></span>atualizando…</span>' : ''}`);
  marcarBotoesSql();
}

function desenharResumoSql() {
  const progs = sql.programas;
  const objs = progs.flatMap((p) => p.objetos.filter((o) => o.tipo !== 'job'));
  const jobs = progs.flatMap((p) => p.objetos.filter((o) => o.tipo === 'job'));
  const existem = objs.filter((o) => o.ao_vivo.estado === 'existe').length;
  const faltam = objs.filter((o) => o.ao_vivo.estado === 'nao_existe').length;
  const porSit = (s) => progs.filter((p) => p.situacao === s).length;
  const sit = [['producao', 'em produção', 'em produção'], ['teste', 'em teste', 'em teste'], ['desativado', 'desativado', 'desativados']]
    .filter(([s]) => porSit(s)).map(([s, um, varios]) => plural(porSit(s), um, varios)).join(' · ');
  const probs = sql.atencao;
  const nivel = probs.some((i) => i.nivel === 'erro') ? 'erro' : probs.length ? 'alerta' : 'ok';
  const card = (n, rotulo, valor, detalhe, alvo) => `<button class="resumo-item ${n}" data-sql="resumo"${atr('alvo', alvo)} aria-label="${nomeCartao(rotulo, valor, detalhe)}">
      <span class="resumo-rotulo">${rotulo}</span><span class="resumo-valor">${valor}</span><span class="resumo-detalhe">${detalhe}</span></button>`;
  const jobsIncompletos = jobs.filter((o) => !o.job.completo).length;
  trocarHtml($('#sql-resumo'), [
    card('info', 'Programas', progs.length, esc(sit || 'nenhum cadastrado'), 'todos'),
    card(sql.banco.erro ? 'erro' : faltam ? 'erro' : 'ok', 'Objetos no banco', `${existem}<small> de ${objs.length}</small>`,
      sql.banco.erro ? 'sem leitura do banco agora' : faltam ? plural(faltam, 'não encontrado', 'não encontrados') : 'todos encontrados', 'objetos'),
    card(jobsIncompletos ? 'alerta' : 'info', 'Jobs', jobs.length, jobsIncompletos ? `${jobsIncompletos} sem script completo` : 'lidos do script no repositório', 'jobs'),
    card(nivel, 'Precisam de atenção', probs.length, probs.length ? esc(probs[0].titulo) : 'nada pendente', 'atencao'),
  ].join(''));
}

function botaoAtencaoSql(i) {
  if (i.acao === 'abrir' && i.programa) return `<button class="btn pequeno" data-sql="abrir"${atr('programa', i.programa)}${atr('objeto', i.objeto)}>Abrir programa</button>`;
  if (i.acao === 'diff' && i.programa) return `<button class="btn pequeno primario" data-sql="atencao-diff"${atr('programa', i.programa)}${atr('objeto', i.objeto)}>Ver diferença</button>`;
  if (i.acao === 'historico-script' && i.programa) return `<button class="btn pequeno" data-sql="atencao-hist"${atr('programa', i.programa)}${atr('objeto', i.objeto)}>Ver histórico do script</button>`;
  if (i.acao === 'git-enviar') return '<button class="btn pequeno primario" data-sql="git-enviar">Tentar de novo</button>';
  if (i.acao === 'atualizar') return '<button class="btn pequeno" data-sql="atualizar">Tentar de novo</button>';
  return '';
}

function desenharAtencaoSql() {
  const itens = sql.atencao;
  const box = $('#sql-atencao');
  box.hidden = !itens.length;
  if (!itens.length) return;
  const nivel = itens.some((i) => i.nivel === 'erro') ? 'erro' : 'alerta';
  trocarHtml(box, `<div class="cartao-topo"><h2><span class="ponto ${nivel}"></span> Precisa de atenção</h2>
      <span class="suave">${plural(itens.length, 'item', 'itens')}</span></div>
    <ul class="atencao-lista">${itens.map((i) => `<li><span class="ponto ${i.nivel}"></span>
      <div class="atencao-texto"><strong>${esc(i.titulo)}</strong><span class="suave">${esc(i.texto)}</span></div>
      <div class="atencao-acoes">${botaoAtencaoSql(i)}</div></li>`).join('')}</ul>`);
}

function desenharChipsSql() {
  const progs = sql.programas;
  const chips = [['todos', 'Todos', progs.length], ['producao', 'Produção', progs.filter((p) => p.situacao === 'producao').length],
    ['teste', 'Teste', progs.filter((p) => p.situacao === 'teste').length],
    ['desativado', 'Desativados', progs.filter((p) => p.situacao === 'desativado').length],
    ['atencao', 'Precisam de atenção', progs.filter((p) => itensDoPrograma(p).length).length]];
  trocarHtml($('#sql-chips'), chips.map(([v, r, n]) =>
    `<button class="chip ${sqlFiltro === v ? 'ativo' : ''}" aria-pressed="${sqlFiltro === v}" data-sql="filtro"${atr('valor', v)}>${r} <span class="n">${n}</span></button>`).join(''));
}

function selosTipos(p) {
  const n = {};
  p.objetos.forEach((o) => { n[o.tipo] = (n[o.tipo] || 0) + 1; });
  return ORDEM_TIPO.filter((t) => n[t]).map((t) => `<span class="selo">${n[t] > 1 ? `${n[t]} ${PLURAL[t]}` : ROTULO[t]}</span>`).join('');
}

function linhaPrograma(p) {
  const [sitTexto, sitCls] = SITUACAO[p.situacao] || ['sem situação', 'alerta'];
  const itens = itensDoPrograma(p);
  const alteracao = p.ultima_alteracao
    ? `<span>Alterado ${esc(relativo(p.ultima_alteracao))}</span><span class="suave">${esc(dataCompleta(p.ultima_alteracao))} no banco</span>`
    : `<span class="suave">${sql.banco.erro ? 'sem leitura do banco' : 'sem data no banco'}</span>`;
  const resumo = itens.length ? `<span class="sql-prog-alerta c-${itens[0].nivel}">${esc(itens[0].titulo)}${itens.length > 1 ? ` (+${itens.length - 1})` : ''}</span>` : '';
  return `<div class="sql-prog ${p.id === sqlAberto ? 'selecionado' : ''}" data-sql="abrir"${atr('programa', p.id)} tabindex="0">
    <span class="ponto ${nivelPrograma(p)}"></span>
    <div class="sql-prog-nome"><strong>${esc(p.nome)}</strong><span class="suave">${esc(p.descricao || p.id)}</span>${resumo}</div>
    <div class="sql-prog-tipos">${selosTipos(p) || '<span class="suave">sem objetos</span>'}</div>
    <div class="sql-prog-sit"><span class="selo ${sitCls}">${esc(sitTexto)}</span></div>
    <div class="sql-prog-data">${alteracao}</div>
    <div class="sql-prog-acoes"><button class="btn pequeno fantasma" data-sql="abrir"${atr('programa', p.id)}>Abrir</button></div>
  </div>`;
}

function desenharListaSql() {
  const lista = sql.programas.filter(passaFiltroSql);
  let html;
  if (!sql.programas.length) {
    html = `<div class="cartao vazio"><strong>Nenhum programa cadastrado ainda.</strong>
      <p>Cadastre um com "Novo programa" ou veja em "Descobrir" o que existe no banco.</p></div>`;
  } else if (!lista.length) {
    html = `<div class="cartao vazio">${sqlFiltro === 'atencao' ? '✓ Nenhum programa precisa de atenção.' : 'Nenhum programa com esse filtro.'}</div>`;
  } else {
    html = `<div class="cartao lista-sql">${lista.map(linhaPrograma).join('')}</div>`;
  }
  trocarHtml($('#sql-lista'), html);
}

// ---------- gaveta do programa ----------
function abrirProgramaSql(id, objeto = null) {
  if (sqlDescobrirAberto) fecharDescobrir(false);
  const outro = id !== sqlAberto;
  sqlAberto = id;
  if (outro) { sqlDetAbertos.clear(); fecharVisor(); }
  // Abrir o programa também captura as versões no banco (o servidor grava o que mudou).
  if (outro || !sqlHist || sqlHist.pid !== id) carregarHistoricoSql(id);
  $('#sql-gaveta').hidden = false;
  $('#fundo-gaveta').hidden = false;
  desenharGavetaSql();
  desenharListaSql();
  if (objeto) {
    const alvo = $(`[data-objeto-bloco="${CSS.escape(objeto.toLowerCase())}"]`);
    if (alvo) { alvo.scrollIntoView({ block: 'center' }); alvo.classList.add('sql-destaque'); setTimeout(() => alvo.classList.remove('sql-destaque'), 1800); }
  } else if (outro) {
    $('#sql-gaveta-corpo').scrollTop = 0;
  }
  if (outro) $('#sql-gaveta-fechar').focus({ preventScroll: true });
}

function fecharGavetaSql() {
  if (!sqlAberto) return;
  const id = sqlAberto;
  const ativo = document.activeElement;
  const voltarFoco = !ativo || ativo === document.body || $('#sql-gaveta').contains(ativo);
  sqlAberto = null;
  fecharVisor();
  $('#sql-gaveta').hidden = true;
  if (!sqlDescobrirAberto) $('#fundo-gaveta').hidden = true;
  if (sql) desenharListaSql();
  // O foco volta para a linha do programa (redesenhada acima).
  const linha = voltarFoco && !sqlDescobrirAberto && $(`.sql-prog[data-programa="${CSS.escape(id)}"]`);
  if (linha) linha.focus();
}

function estadoObjeto(o) {
  const v = o.ao_vivo || {};
  switch (v.estado) {
    case 'existe': {
      const partes = [`Alterada ${relativo(v.alterado)} <span class="suave">(${esc(dataCompleta(v.alterado))})</span>`];
      if (v.tipo === 'trigger') partes.push(`na tabela <code>${esc(v.tabela || '?')}</code> · ${v.desabilitada ? '<span class="c-alerta">desabilitada</span>' : 'habilitada'}`);
      if (v.tipo === 'tabela') partes.push(`≈ ${plural(v.linhas, 'linha', 'linhas')} · ${plural(v.n_colunas, 'coluna', 'colunas')}`);
      if (v.tipo && v.tipo !== o.tipo) partes.push(`<span class="c-alerta">no banco é ${esc(ROTULO[v.tipo] || v.tipo)}</span>`);
      const nivel = (v.tipo && v.tipo !== o.tipo) || v.desabilitada ? 'alerta' : 'ok';
      return [nivel, partes.join(' · ')];
    }
    case 'nao_existe': return ['erro', '<span class="c-erro">Não existe no banco</span>'];
    case 'outro_banco': return ['neutro', 'Em outro banco: o painel só lê o banco configurado'];
    default: return ['neutro', 'Sem leitura do banco agora'];
  }
}

function textoScript(o) {
  if (!o.script) return '<span class="c-alerta">sem script no repositório</span>';
  const onde = o.script.repo ? `<code>${esc(o.script.repo)}</code>: <code>${esc(o.script.caminho)}</code>` : `<code>${esc(o.script.caminho)}</code>`;
  const st = { ok: '', nao_encontrado: ' <span class="c-alerta">(arquivo não encontrado)</span>', outro_repo: ' <span class="suave">(repositório não está neste servidor)</span>' }[o.script_status] || '';
  return `${onde}${st}`;
}

function linkObjeto(nome, pid) {
  const p = pid && programaSql(pid);
  if (!p) return `<code>${esc(nome)}</code>`;
  const rot = pid === sqlAberto ? 'neste programa' : esc(p.nome);
  return `<a href="#" data-sql="abrir"${atr('programa', pid)}${atr('objeto', nome)}><code>${esc(nome)}</code></a> <span class="suave">(${rot})</span>`;
}

function blocoObjeto(p, o) {
  const [nivel, estado] = estadoObjeto(o);
  const v = o.ao_vivo || {};
  const chave = o.nome.toLowerCase();
  const podeVerCodigo = v.estado === 'existe';
  const det = sqlDetalhes.get(chave);
  const aberto = sqlDetAbertos.has(chave);
  return `<div class="sql-obj" data-objeto-bloco="${esc(chave)}">
    <div class="sql-obj-topo">
      <span class="ponto ${nivel}"></span>
      <div class="sql-obj-nome"><span class="selo">${esc(ROTULO[o.tipo])}</span> <code>${esc(o.nome)}</code></div>
      <div class="sql-obj-acoes">
        ${podeVerCodigo ? `<button class="btn pequeno" data-sql="codigo-banco"${atr('nome', o.nome)}>${o.tipo === 'tabela' ? 'Estrutura no banco' : 'Código no banco'}</button>` : ''}
        ${o.script_status === 'ok' ? `<button class="btn pequeno" data-sql="codigo-repo"${atr('programa', p.id)}${atr('nome', o.nome)}${atr('tipo', o.tipo)}>Script</button>` : ''}
        <button class="btn pequeno fantasma perigo-texto" data-sql="remover-objeto"${atr('programa', p.id)}${atr('nome', o.nome)}${atr('tipo', o.tipo)} title="Tirar do catálogo (não mexe no banco nem no script)">Remover</button>
      </div>
    </div>
    <div class="sql-obj-linha">${estado}</div>
    <div class="sql-obj-linha suave">Script: ${textoScript(o)}</div>
    ${linhaComparacao(p, o)}
    ${o.observacao ? `<div class="sql-obj-linha suave">${esc(o.observacao)}</div>` : ''}
    ${detalhesHistorico(p, o)}
    ${podeVerCodigo ? `<details class="sql-det" data-sql-det="${esc(o.nome)}"${aberto ? ' open' : ''}>
      <summary>${o.tipo === 'tabela' ? 'Colunas, índices e dependências' : 'Dependências'}</summary>
      <div class="sql-det-corpo">${aberto ? corpoDetalhes(det) : ''}</div></details>` : ''}
  </div>`;
}

function corpoDetalhes(det) {
  if (!det || det.carregando) return '<p class="suave">carregando…</p>';
  if (det.erro) return `<p class="c-erro">${esc(det.erro)}</p>`;
  const d = det.detalhes || {};
  const partes = [];
  if (d.colunas) {
    partes.push(`<table class="tabela sql-colunas"><thead><tr><th>Coluna</th><th>Tipo</th><th>Nulo</th><th>Padrão</th></tr></thead><tbody>
      ${d.colunas.map((c) => `<tr><td><code>${esc(c.nome)}</code></td><td>${esc(c.calculada ? `AS ${c.calculada}` : c.tipo)}${c.identity ? ' <span class="selo">identity</span>' : ''}</td>
        <td>${c.nulo ? 'sim' : 'não'}</td><td><code>${esc(c.padrao || '')}</code></td></tr>`).join('')}</tbody></table>`);
    if (d.indices && d.indices.length) {
      partes.push(`<p class="sql-det-titulo">Índices</p><ul class="sql-det-lista">${d.indices.map((i) => `<li><code>${esc(i.nome)}</code>
        <span class="suave">${i.pk ? 'chave primária · ' : i.unico ? 'único · ' : ''}${esc(i.tipo.toLowerCase())} · ${esc(i.colunas.join(', '))}${i.incluidas.length ? ` + ${esc(i.incluidas.join(', '))}` : ''}</span></li>`).join('')}</ul>`);
    }
  }
  const lista = (titulo, itens, vazio) => `<p class="sql-det-titulo">${titulo}</p>${itens.length
    ? `<ul class="sql-det-lista">${itens.map((x) => {
      const pid = sql && sql.programas.find((p) => p.objetos.some((o) => o.nome.toLowerCase() === x.nome.toLowerCase()));
      return `<li>${linkObjeto(x.nome, pid && pid.id)}${x.tipo ? ` <span class="selo">${esc(ROTULO[x.tipo] || x.tipo)}</span>` : ''}${x.banco ? ` <span class="suave">em ${esc(x.banco)}</span>` : ''}</li>`;
    }).join('')}</ul>` : `<p class="suave">${vazio}</p>`}`;
  partes.push(lista('Usa', d.usa || [], 'Não referencia outros objetos.'));
  partes.push(lista('Usado por', d.usado_por || [], 'Nenhum objeto do banco referencia este.'));
  return partes.join('');
}

async function carregarDetalhes(nome) {
  const chave = nome.toLowerCase();
  sqlDetalhes.set(chave, { carregando: true });
  try {
    const r = await api(`/api/sql/objeto?nome=${encodeURIComponent(nome)}&detalhes=1`);
    sqlDetalhes.set(chave, r);
  } catch (e) {
    sqlDetalhes.set(chave, { erro: e.message });
  }
  const box = $(`[data-sql-det="${CSS.escape(nome)}"] .sql-det-corpo`);
  if (box) box.innerHTML = corpoDetalhes(sqlDetalhes.get(chave));
}

function blocoJob(p, o) {
  const j = o.job;
  const nivel = !j.completo || j.erro ? 'alerta' : j.habilitado === false ? 'neutro' : 'ok';
  const agendas = j.agendas.map((a) => `<li>${esc(a.texto)}${a.habilitada ? '' : ' <span class="selo alerta">agenda desabilitada</span>'}</li>`).join('');
  const passos = j.passos.map((s) => `<li>
      <div><strong>${esc(s.nome)}</strong> <span class="suave">· no banco ${esc(s.banco)}${s.subsistema.toUpperCase() !== 'TSQL' ? ` · ${esc(s.subsistema)}` : ''}</span></div>
      <code class="sql-cmd">${esc(s.comando.trim())}</code>
      ${s.chama.length ? `<div class="sql-obj-linha">Chama: ${s.chama.map((c) => `${linkObjeto(c.nome, c.programa)}${c.existe === false ? ' <span class="selo erro">não existe no banco</span>' : ''}`).join(', ')}</div>` : ''}
      <div class="sql-obj-linha suave">Se der certo, ${esc(s.se_ok)}; se falhar, ${esc(s.se_falha)}.</div></li>`).join('');
  const hab = j.habilitado === null ? '' : j.habilitado ? '<span class="selo ok">habilitado no script</span>' : '<span class="selo alerta">desabilitado no script</span>';
  return `<div class="sql-obj sql-job" data-objeto-bloco="${esc(o.nome.toLowerCase())}">
    <div class="sql-obj-topo">
      <span class="ponto ${nivel}"></span>
      <div class="sql-obj-nome"><span class="selo">job</span> <strong class="sql-job-nome">${esc(o.nome)}</strong></div>
      <div class="sql-obj-acoes">
        ${o.script_status === 'ok' ? `<button class="btn pequeno" data-sql="codigo-repo"${atr('programa', p.id)}${atr('nome', o.nome)}${atr('tipo', 'job')}>Ver script</button>` : ''}
        <button class="btn pequeno fantasma perigo-texto" data-sql="remover-objeto"${atr('programa', p.id)}${atr('nome', o.nome)}${atr('tipo', 'job')} title="Tirar do catálogo (não mexe no job)">Remover</button>
      </div>
    </div>
    <div class="sql-obj-linha"><span class="selo info" title="O painel não acessa os jobs no banco (msdb)">vem do repositório</span> ${hab}</div>
    ${j.erro ? `<div class="caixa alerta">${esc(j.erro)}</div>` : ''}
    ${!j.completo ? `<div class="caixa alerta"><strong>Job sem script completo no repositório.</strong> Falta: ${esc(j.faltando.join(', '))}. Gere no SSMS ("Script Job as &gt; CREATE To") e coloque no repositório.</div>` : ''}
    ${o.script_mudou ? `<div class="caixa alerta"><strong>Script do job mudou — falta pedir a execução ao DBA?</strong>
      Desde ${o.script_mudou.referencia === 'aplicada' ? 'a última alteração aplicada' : 'que entrou no repositório'} (${esc(quando(o.script_mudou.desde))}, commit <code>${esc(o.script_mudou.commit)}</code>):
      <ul class="sql-mudancas">${o.script_mudou.mudancas.map((m) => `<li>${esc(m)}</li>`).join('')}</ul></div>` : ''}
    ${agendas ? `<p class="sql-det-titulo">Agenda</p><ul class="sql-agendas">${agendas}</ul>` : ''}
    ${passos ? `<p class="sql-det-titulo">Passos</p><ol class="sql-passos">${passos}</ol>` : ''}
    ${o.observacao ? `<div class="sql-obj-linha suave">${esc(o.observacao)}</div>` : ''}
    <div class="sql-obj-linha suave">Script: ${textoScript(o)}</div>
    ${detalhesHistorico(p, o)}
    <p class="sql-nota">Informações do job vêm do script no repositório (o painel não acessa os jobs no banco). Situação, histórico e falhas de execução só no SSMS ou com o DBA.</p>
  </div>`;
}

function blocoAnexos(p) {
  const itens = p.anexos.map((a) => {
    let mini;
    if (!a.existe) mini = '<span class="sql-anexo-ext erro">sumiu</span>';
    else if (a.visual === 'imagem') mini = `<img src="${esc(urlAnexo(p.id, a.arquivo))}" alt="" loading="lazy">`;
    else mini = `<span class="sql-anexo-ext ${a.visual}">${esc(a.ext.toUpperCase() || '?')}</span>`;
    const abrir = !a.existe ? '' : a.visual === 'pdf'
      ? `<a class="sql-anexo-mini" href="${esc(urlAnexo(p.id, a.arquivo))}" target="_blank" rel="noopener" title="Abrir em nova aba">${mini}</a>`
      : a.visual === 'baixar'
        ? `<a class="sql-anexo-mini" href="${esc(urlAnexo(p.id, a.arquivo, true))}" title="Baixar (${esc(a.ext)} não é aberto no navegador)">${mini}</a>`
        : `<button class="sql-anexo-mini" data-sql="anexo-ver"${atr('arquivo', a.arquivo)}${atr('visual', a.visual)} title="Ver">${mini}</button>`;
    return `<div class="sql-anexo">
      ${abrir || `<span class="sql-anexo-mini">${mini}</span>`}
      <div class="sql-anexo-texto"><strong>${esc(a.titulo)}</strong>
        ${a.descricao ? `<span class="suave">${esc(a.descricao)}</span>` : ''}
        <span class="suave sql-anexo-arq" title="${esc(a.arquivo)}">${esc(a.arquivo)}${a.tamanho != null ? ` · ${tamanho(a.tamanho)}` : ''}</span></div>
      <div class="sql-anexo-acoes">
        ${a.existe ? `<a class="btn pequeno" href="${esc(urlAnexo(p.id, a.arquivo, true))}">Baixar</a>` : ''}
        <button class="btn pequeno fantasma perigo-texto" data-sql="anexo-remover"${atr('arquivo', a.arquivo)}${atr('docs', a.em_docs ? '1' : '')}>Remover</button>
      </div></div>`;
  }).join('');
  return `<div class="sql-anexos" data-sql-soltar="1">
    ${itens}
    <button class="sql-anexo-novo" data-sql="anexo-novo"><strong>+ Adicionar anexo</strong><span class="suave">ou arraste um arquivo aqui · imagem, PDF, texto · até 25 MB</span></button>
  </div>`;
}

function desenharGavetaSql() {
  const p = programaSql(sqlAberto);
  if (!p) { fecharGavetaSql(); return; }
  const [sitTexto, sitCls] = SITUACAO[p.situacao] || ['sem situação', 'alerta'];
  $('#sql-gaveta-titulo').textContent = p.nome;
  $('#sql-gaveta-sub').innerHTML = `<code>programas/${esc(p.id)}</code> · <span class="selo ${sitCls}">${esc(sitTexto)}</span>`;
  const itens = itensDoPrograma(p);
  const objetos = p.objetos.filter((o) => o.tipo !== 'job');
  const jobs = p.objetos.filter((o) => o.tipo === 'job');
  const sistema = p.sistema_relacionado && sql.sistemas.find((s) => s.id === p.sistema_relacionado);
  const dado = (rotulo, valor) => `<div><dt>${rotulo}</dt><dd>${valor || '<span class="suave">—</span>'}</dd></div>`;
  const acoes = [
    `<button class="btn" data-sql="editar"${atr('programa', p.id)}>Editar cadastro</button>`,
    `<button class="btn" data-sql="novo-objeto"${atr('programa', p.id)}>Adicionar objeto</button>`,
    p.removivel ? `<button class="btn perigo" data-sql="remover-programa"${atr('programa', p.id)}>Remover programa</button>` : '',
  ].join('');
  trocarHtml($('#sql-gaveta-corpo'), `
    ${itens.length ? `<div class="caixa ${itens.some((i) => i.nivel === 'erro') ? 'erro' : 'alerta'}"><ul class="sql-itens">${itens.map((i) => `<li><strong>${esc(i.titulo)}</strong> — ${esc(i.texto)}</li>`).join('')}</ul></div>` : ''}
    ${p.descricao ? `<p class="sql-descricao">${esc(p.descricao)}</p>` : '<p class="suave">Sem descrição.</p>'}
    <div class="bloco"><div class="acoes-grandes">${acoes}</div></div>
    <div class="bloco"><h3>Informações</h3><dl class="dados">
      ${dado('Situação', `<span class="selo ${sitCls}">${esc(sitTexto)}</span>`)}
      ${dado('Banco', esc(p.banco))}
      ${dado('Sistema relacionado', sistema ? `<a href="#" data-sql="ver-sistema"${atr('id', sistema.id)}>${esc(sistema.nome)}</a>` : esc(p.sistema_relacionado || ''))}
      ${dado('Última alteração no banco', p.ultima_alteracao ? `${esc(relativo(p.ultima_alteracao))} <span class="suave">(${esc(dataCompleta(p.ultima_alteracao))})</span>` : '')}
      ${dado('Cadastro atualizado', p.atualizado_em ? esc(dataCompleta(p.atualizado_em)) : '')}
      ${dado('Pasta no repositório', `<code>programas/${esc(p.id)}</code>`)}
    </dl>${p.observacoes ? `<p class="suave sql-obs">${esc(p.observacoes)}</p>` : ''}</div>
    <div class="bloco"><h3>Objetos no banco (${objetos.length})</h3>
      ${objetos.length ? objetos.map((o) => blocoObjeto(p, o)).join('') : '<p class="suave">Nenhum objeto cadastrado. Use "Adicionar objeto".</p>'}</div>
    ${jobs.length ? `<div class="bloco"><h3>Jobs (${jobs.length})</h3>${jobs.map((o) => blocoJob(p, o)).join('')}</div>` : ''}
    <div class="bloco"><h3>Anexos (${p.anexos.length})</h3>${blocoAnexos(p)}</div>`);
}

// ---------- banco × repositório e linha do tempo ----------
const attrsObjeto = (p, o) => `${atr('programa', p.id)}${atr('nome', o.nome)}${atr('tipo', o.tipo)}`;
const botaoComparar = (p, o, a, b, rotulo, classe = '') => `<button class="btn pequeno ${classe}" data-sql="comparar"${attrsObjeto(p, o)}${atr('a', a)}${atr('b', b)}>${rotulo}</button>`;

// "Atualizar repositório com o banco": só scripts do sql-empresa (script.repo se atualiza no repositório
// do sistema) e nunca job (sem msdb). O servidor confere tudo de novo antes de gravar.
const podeAtualizarRepo = (o) => o.tipo !== 'job' && !(o.script && o.script.repo) && (o.ao_vivo || {}).estado === 'existe';
const botaoAtualizarRepo = (p, o, caso, classe = '') => (podeAtualizarRepo(o)
  ? `<button class="btn pequeno ${classe}" data-sql="atualizar-repo"${attrsObjeto(p, o)}${atr('caso', caso)}>${caso === 'so_banco' ? 'Exportar do banco para o repositório' : 'Atualizar repositório com o banco'}</button>`
  : '');

function linhaComparacao(p, o) {
  const c = o.comparacao || {};
  const linha = (selo, texto, ...botoes) => `<div class="sql-obj-linha sql-comp"><span class="suave">Banco × repositório:</span> ${selo}
    ${texto ? `<span class="sql-comp-texto">${texto}</span>` : ''}${botoes.join('')}</div>`;
  switch (c.estado) {
    case 'igual': return linha('<span class="selo ok">igual</span>', '');
    case 'diferente':
      if (c.caso === 'repo_a_frente') {
        return linha('<span class="selo alerta">repositório à frente</span>',
          `O script mudou ${esc(quando(c.desde))}; o banco está na versão de ${esc(quando(c.alterado))}. Falta pedir a execução ao DBA?`,
          botaoComparar(p, o, 'banco', 'repo', 'Ver diferença', 'primario'), botaoAtualizarRepo(p, o, 'repo_a_frente', 'fantasma'));
      }
      return linha('<span class="selo erro">alterado direto no banco</span>', `Diferente do repositório desde ${esc(quando(c.desde))}.`,
        botaoComparar(p, o, 'repo', 'banco', 'Ver diferença', 'primario'), botaoAtualizarRepo(p, o, 'banco_alterado'));
    case 'so_repositorio':
      return c.sumiu
        ? linha('<span class="selo erro">sumiu do banco</span>', `Existia até a versão de ${esc(quando(c.ultima_versao))} (última capturada).`)
        : linha('<span class="selo alerta">só no repositório</span>', 'Ainda não foi criado no banco.');
    // Script cadastrado mas arquivo sumido também cai aqui: exportar só quando não há script no cadastro.
    case 'so_banco': return linha('<span class="selo alerta">só no banco</span>', 'Sem script no repositório para comparar.',
      o.script ? '' : botaoAtualizarRepo(p, o, 'so_banco'));
    case 'nao_comparavel': return linha('<span class="selo">não comparável</span>', esc(c.motivo || ''));
    default: return '';
  }
}

function detalhesHistorico(p, o) {
  const chave = `h|${o.nome.toLowerCase()}`;
  const aberto = sqlHistAbertos.has(chave);
  const n = o.historico ? o.historico.n : 0;
  const titulo = o.tipo === 'job' ? 'Histórico do script' : `Histórico de versões${n ? ` <span class="suave">(${n} no banco)</span>` : ''}`;
  return `<details class="sql-det sql-hist" data-sql-hist="${esc(chave)}"${atr('programa', p.id)}${atr('nome', o.nome)}${aberto ? ' open' : ''}>
    <summary>${titulo}</summary><div class="sql-hist-corpo">${aberto ? corpoHistorico(p, o) : ''}</div></details>`;
}

function itemVersao(p, o, v, temScript) {
  const titulo = v.inicial
    ? `<strong>Versão inicial capturada em ${esc(quando(v.capturada_em))}</strong> <span class="suave">· alterada no banco em ${esc(quando(v.modify_date))}</span>`
    : `<strong>Alterado em ${esc(quando(v.modify_date))}</strong> <span class="suave">(detectado pelo painel em ${esc(quando(v.capturada_em))})</span>`;
  const selos = `${v.atual ? '<span class="selo info">atual no banco</span>' : ''}${v.igual_repo ? '<span class="selo ok">igual ao repositório</span>' : ''}`;
  const ref = `v:${v.id}`;
  return `<li class="sql-tl-item${v.atual ? ' atual' : ''}"><div class="sql-tl-topo">${titulo} ${selos}</div>
    <div class="sql-tl-acoes">
      <button class="btn pequeno" data-sql="ver-ref"${attrsObjeto(p, o)}${atr('ref', ref)}>Ver código</button>
      ${v.inicial ? '' : botaoComparar(p, o, ref, 'anterior', 'Comparar com a anterior')}
      ${temScript ? botaoComparar(p, o, ref, 'repo', 'Comparar com o repositório') : ''}
      <button class="btn pequeno fantasma" data-sql="baixar-ref"${attrsObjeto(p, o)}${atr('ref', ref)}>Baixar .sql</button>
    </div></li>`;
}

function itemCommit(p, o, c, k, s) {
  const ref = `c:${c.commit}`;
  const ultimo = k === s.total - 1;
  const mud = c.mudancas && c.mudancas.length ? `<ul class="sql-mudancas">${c.mudancas.map((m) => `<li>${esc(m)}</li>`).join('')}</ul>` : '';
  const podeBanco = o.tipo !== 'job' && (o.ao_vivo || {}).estado === 'existe';
  return `<li class="sql-tl-item"><div class="sql-tl-topo"><strong>${esc(quando(c.data))}</strong>
      <span class="suave">· ${esc(c.autor)} · <code>${esc(c.curto)}</code></span>${k === 0 ? ' <span class="selo info">atual</span>' : ''}</div>
    <div class="sql-tl-msg">${esc(c.mensagem)}</div>
    ${s.caminho && !c.caminho.endsWith(s.caminho) ? `<div class="suave sql-tl-caminho">em <code>${esc(c.caminho)}</code></div>` : ''}
    ${mud}
    <div class="sql-tl-acoes">
      <button class="btn pequeno" data-sql="ver-ref"${attrsObjeto(p, o)}${atr('ref', ref)}>Ver esta versão</button>
      ${ultimo ? '' : botaoComparar(p, o, ref, 'anterior', 'Comparar com a anterior')}
      ${podeBanco ? botaoComparar(p, o, 'banco', ref, 'Comparar com o banco') : ''}
      <button class="btn pequeno fantasma" data-sql="baixar-ref"${attrsObjeto(p, o)}${atr('ref', ref)}>Baixar .sql</button>
    </div></li>`;
}

function corpoHistorico(p, o) {
  if (!sqlHist || sqlHist.pid !== p.id || (sqlHist.carregando && !sqlHist.dados)) return '<p class="suave">carregando…</p>';
  if (sqlHist.erro && !sqlHist.dados) return `<p class="c-erro">${esc(sqlHist.erro)}</p>`;
  const h = sqlHist.dados.objetos[o.nome.toLowerCase()];
  if (!h) return '<p class="suave">Sem histórico para este objeto.</p>';
  const partes = [];
  const temScript = o.script_status === 'ok';
  if (o.tipo !== 'job') {
    partes.push('<p class="sql-det-titulo">No banco</p>');
    partes.push(h.versoes.length
      ? `<ol class="sql-tl">${h.versoes.map((v) => itemVersao(p, o, v, temScript)).join('')}</ol>`
      : `<p class="suave">Nenhuma versão capturada ainda. O painel captura a cada ${esc(sqlHist.dados.estado.intervalo_min)} min e ao abrir o programa.</p>`);
    partes.push(`<p class="sql-nota">${esc(sqlHist.dados.aviso)} Versões guardadas pelo painel desde que o objeto entrou no catálogo.</p>`);
  }
  partes.push(`<p class="sql-det-titulo">No repositório (script)</p>`);
  const s = h.script;
  if (!s.caminho) partes.push('<p class="suave">Sem script cadastrado.</p>');
  else if (!temScript) partes.push('<p class="suave">O script não está disponível neste servidor.</p>');
  else if (!s.git) partes.push('<p class="suave">O script não está num clone git neste servidor: sem histórico.</p>');
  else if (!s.commits.length) partes.push('<p class="suave">Nenhum commit do script ainda.</p>');
  else {
    partes.push(`<ol class="sql-tl">${s.commits.map((c, k) => itemCommit(p, o, c, k, s)).join('')}</ol>`);
    if (s.total > s.commits.length) partes.push(`<p class="suave">Mostrando os ${s.commits.length} commits mais recentes de ${s.total}.</p>`);
  }
  return partes.join('');
}

function atualizarHistoricosAbertos() {
  const p = programaSql(sqlAberto);
  if (!p) return;
  document.querySelectorAll('#sql-gaveta-corpo details[data-sql-hist][open]').forEach((det) => {
    const o = catalogoObjeto(p, det.dataset.nome);
    if (o) det.querySelector('.sql-hist-corpo').innerHTML = corpoHistorico(p, o);
  });
}

async function carregarHistoricoSql(pid) {
  const anterior = sqlHist && sqlHist.pid === pid ? sqlHist.dados : null;
  sqlHist = { pid, carregando: true, erro: null, dados: anterior };
  try {
    const dados = await api(`/api/sql/programas/${encodeURIComponent(pid)}/historico`);
    if (!sqlHist || sqlHist.pid !== pid) return;
    sqlHist = { pid, carregando: false, erro: null, dados };
  } catch (e) {
    if (!sqlHist || sqlHist.pid !== pid) return;
    sqlHist = { pid, carregando: false, erro: e.message, dados: anterior };
  }
  if (sqlAberto === pid) atualizarHistoricosAbertos();
}

const catalogoObjeto = (p, nome) => p && p.objetos.find((o) => o.nome.toLowerCase() === (nome || '').toLowerCase());

function urlObjeto(caminho, pid, nome, tipo, extra) {
  return `/api/sql/programas/${encodeURIComponent(pid)}/${caminho}?${new URLSearchParams({ nome, tipo, ...extra })}`;
}

async function verRef(pid, nome, tipo, ref, baixar = false) {
  const meu = baixar ? null : visorCarregando(nome);
  try {
    const r = await api(urlObjeto('versao', pid, nome, tipo, { ref }));
    if (baixar) { baixarTexto(r.arquivo, r.texto); return; }
    if (meu !== visorPedido) return;
    abrirVisor({ titulo: `${nome} · ${r.titulo}`, sub: [r.sub, r.aviso].filter(Boolean).join(' · '), texto: r.texto, nome: r.arquivo });
  } catch (e) {
    if (baixar) aviso(e.message, true);
    else if (meu === visorPedido) abrirVisor({ titulo: nome, sub: 'erro', texto: e.message });
  }
}

async function compararSql(pid, nome, tipo, a, b) {
  const meu = visorCarregando(nome);
  try {
    const r = await api(urlObjeto('comparar', pid, nome, tipo, { a, b }));
    if (meu === visorPedido) abrirDiff(nome, r);
  } catch (e) {
    if (meu === visorPedido) abrirVisor({ titulo: nome, sub: 'erro', texto: e.message });
  }
}

// ---------- visor de diferenças ----------
// O servidor manda os blocos (difflib); aqui só se monta lado a lado ou unificado. Trechos iguais
// longos ficam colapsados ("⋯ N linhas iguais"), com DIFF_CTX linhas de contexto em volta.
const DIFF_CTX = 3;
// Celular: sempre unificado (duas colunas de código não cabem). Fora dele vale a escolha guardada.
const DIFF_ESTREITO = 600;
const modoDiff = () => (window.innerWidth < DIFF_ESTREITO ? 'unificado' : lembrar('sql-diff-modo', '') || (window.innerWidth < 900 ? 'unificado' : 'lado'));

function abrirDiff(nome, r) {
  abrirVisor({ titulo: nome, sub: `${r.a.titulo} → ${r.b.titulo}`, texto: '' });
  diffAtual = { nome, r };
  diffExpandidos.clear();
  ['#sql-visor-texto', '#sql-visor-barra', '#sql-visor-copiar', '#sql-visor-baixar'].forEach((s) => { $(s).hidden = true; });
  $('#sql-visor-diff').hidden = false;
  $('#sql-visor-modos').hidden = !!r.nao_comparavel || window.innerWidth < DIFF_ESTREITO;
  desenharDiff();
  $('#sql-visor-diff').scrollTop = 0;
  $('#sql-visor-diff').focus({ preventScroll: true });
}

function marcarTrechos(texto, faixas) {
  if (!faixas || !faixas.length) return esc(texto) || ' ';
  let html = '';
  let pos = 0;
  faixas.forEach(([ini, fim]) => {
    html += esc(texto.slice(pos, ini)) + `<mark class="d-r">${esc(texto.slice(ini, fim))}</mark>`;
    pos = fim;
  });
  return html + esc(texto.slice(pos));
}

function linhasDiff(blocos, modo) {
  const out = [];
  const nl = (n) => `<span class="dn">${n ?? ''}</span>`;
  const igual = (b, k) => (modo === 'lado'
    ? `<div class="dl2">${nl(b.a + k)}<span class="dt">${esc(b.linhas[k]) || ' '}</span>${nl(b.b + k)}<span class="dt">${esc(b.linhas[k]) || ' '}</span></div>`
    : `<div class="dl">${nl(b.a + k)}${nl(b.b + k)}<span class="ds"> </span><span class="dt">${esc(b.linhas[k]) || ' '}</span></div>`);
  blocos.forEach((b, i) => {
    if (b.tipo === 'igual') {
      const n = b.linhas.length;
      const cabeca = i === 0 ? 0 : Math.min(DIFF_CTX, n);
      const cauda = i === blocos.length - 1 ? 0 : Math.min(DIFF_CTX, n);
      if (diffExpandidos.has(i) || n <= cabeca + cauda + 2) {
        for (let k = 0; k < n; k += 1) out.push(igual(b, k));
        return;
      }
      for (let k = 0; k < cabeca; k += 1) out.push(igual(b, k));
      const ocultas = n - cabeca - cauda;
      out.push(`<button class="d-pulo" data-sql="diff-expandir" data-bloco="${i}">⋯ ${plural(ocultas, 'linha igual', 'linhas iguais')} · mostrar</button>`);
      for (let k = n - cauda; k < n; k += 1) out.push(igual(b, k));
      return;
    }
    const realce = b.realce || [];
    if (modo === 'lado') {
      const total = Math.max(b.menos.length, b.mais.length);
      for (let k = 0; k < total; k += 1) {
        const r = realce[k] || [[], []];
        const esq = k < b.menos.length ? `${nl(b.a + k)}<span class="dt d-menos">${marcarTrechos(b.menos[k], r[0])}</span>` : `${nl()}<span class="dt d-vazio"></span>`;
        const dir = k < b.mais.length ? `${nl(b.b + k)}<span class="dt d-mais">${marcarTrechos(b.mais[k], r[1])}</span>` : `${nl()}<span class="dt d-vazio"></span>`;
        out.push(`<div class="dl2">${esq}${dir}</div>`);
      }
      return;
    }
    b.menos.forEach((t, k) => out.push(`<div class="dl d-menos">${nl(b.a + k)}${nl()}<span class="ds">−</span><span class="dt">${marcarTrechos(t, (realce[k] || [])[0])}</span></div>`));
    b.mais.forEach((t, k) => out.push(`<div class="dl d-mais">${nl()}${nl(b.b + k)}<span class="ds">+</span><span class="dt">${marcarTrechos(t, (realce[k] || [])[1])}</span></div>`));
  });
  return out.join('');
}

function desenharDiff() {
  if (!diffAtual) return;
  const { r } = diffAtual;
  const modo = modoDiff();
  $('#sql-gaveta').classList.toggle('diff-larga', modo === 'lado' && !r.nao_comparavel);
  document.querySelectorAll('#sql-visor-modos [data-modo]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.modo === modo)));
  const lado = (x, cls, sinal) => `<div class="sql-diff-lado ${cls}"><span class="sql-diff-sinal">${sinal}</span>
    <div><strong>${esc(x.titulo)}</strong><span class="suave">${esc(x.sub || '')}</span></div></div>`;
  const cab = [`<div class="sql-diff-lados">${lado(r.a, 'menos', '−')}${lado(r.b, 'mais', '+')}</div>`];
  if (r.modo === 'estrutura') cab.push('<p class="suave sql-diff-nota">Tabela: comparando colunas, tipos, nulo e índices (o script e a estrutura reconstruída do banco não têm o mesmo texto).</p>');
  ['aviso_a', 'aviso_b'].forEach((k) => { if (r[k]) cab.push(`<div class="caixa alerta">${esc(r[k])}</div>`); });
  if (r.nao_comparavel) {
    cab.push(`<div class="caixa alerta"><strong>Não dá para comparar.</strong> ${esc(r.nao_comparavel)}</div>`);
    trocarHtml($('#sql-visor-diff'), `<div class="sql-diff-cab">${cab.join('')}</div>`);
    return;
  }
  if (r.mudancas) {
    cab.push(r.mudancas.length
      ? `<div class="caixa info sql-diff-job"><strong>O que mudou no job</strong><ul class="sql-mudancas">${r.mudancas.map((m) => `<li>${esc(m)}</li>`).join('')}</ul></div>`
      : `<p class="suave sql-diff-nota">${r.diff.iguais ? '' : 'Nada mudou nos parâmetros do job (nome, agenda, passos): só comentários ou formatação.'}</p>`);
  }
  const d = r.diff;
  cab.push(d.iguais
    ? '<div class="caixa ok">Sem diferenças <span class="suave">(ignorando fim de linha, espaços no fim da linha e CREATE OR ALTER × CREATE)</span>.</div>'
    : `<p class="sql-diff-cont"><span class="c-ok">+${numero(d.mais)}</span> <span class="c-erro">−${numero(d.menos)}</span> ${d.mais + d.menos === 1 ? 'linha' : 'linhas'} · ${numero(d.linhas_a)} → ${numero(d.linhas_b)} linhas</p>`);
  if (r.aviso) cab.push(`<p class="sql-nota">${esc(r.aviso)}</p>`);
  trocarHtml($('#sql-visor-diff'), `<div class="sql-diff-cab">${cab.join('')}</div>
    <div class="sql-diff ${modo === 'lado' ? 'lado' : 'unificado'}">${linhasDiff(d.blocos, modo)}</div>`);
}

// ---------- visor de código / texto / imagem ----------
let visor = { texto: '', linhas: [], nome: 'arquivo.txt', alvos: [], pos: -1 };

function abrirVisor({ titulo, sub = '', texto = null, nome = 'arquivo.txt', imagem = null }) {
  $('#sql-gaveta-corpo').hidden = true;
  $('#sql-visor').hidden = false;
  $('#sql-visor-titulo').textContent = titulo;
  $('#sql-visor-sub').textContent = sub;
  const ehImagem = !!imagem;
  diffAtual = null;
  $('#sql-gaveta').classList.remove('diff-larga');
  $('#sql-visor-diff').hidden = true;
  $('#sql-visor-modos').hidden = true;
  $('#sql-visor-texto').hidden = ehImagem;
  $('#sql-visor-barra').hidden = ehImagem;
  $('#sql-visor-copiar').hidden = ehImagem;
  $('#sql-visor-baixar').hidden = ehImagem;
  $('#sql-visor-imagem').hidden = !ehImagem;
  if (ehImagem) {
    visorPedido += 1; // um "Ver código" ainda em andamento não troca a imagem
    $('#sql-visor-imagem img').src = imagem;
    $('#sql-visor-imagem a').href = imagem;
    $('#sql-visor-imagem img').alt = titulo;
    return;
  }
  visor = { texto: texto ?? '', linhas: (texto ?? '').replace(/\r\n?/g, '\n').split('\n'), nome, alvos: [], pos: -1 };
  $('#sql-visor-busca').value = '';
  desenharVisor();
  $('#sql-visor-texto').scrollTop = 0;
  $('#sql-visor-texto').focus({ preventScroll: true });
}

// Abre o visor em "carregando…" e devolve o número do pedido: quem pediu só desenha a resposta se ele ainda
// for o último (clicar em "Ver código" de A e logo de B não pode acabar mostrando A).
function visorCarregando(titulo) {
  abrirVisor({ titulo, sub: 'carregando…', texto: '' });
  $('#sql-visor-texto').textContent = 'carregando…';
  visorPedido += 1;
  return visorPedido;
}

function fecharVisor() {
  visorPedido += 1; // resposta que chegar depois de fechar não reabre o visor
  if ($('#sql-visor').hidden) return false;
  $('#sql-visor').hidden = true;
  $('#sql-gaveta').classList.remove('diff-larga');
  diffAtual = null;
  $('#sql-gaveta-corpo').hidden = false;
  $('#sql-visor-imagem img').removeAttribute('src');
  return true;
}

function desenharVisor() {
  const termo = $('#sql-visor-busca').value;
  const t = termo.toLowerCase();
  const re = termo ? new RegExp(`(${termo.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi') : null;
  visor.alvos = t ? visor.linhas.map((l, i) => (l.toLowerCase().includes(t) ? i : -1)).filter((i) => i >= 0) : [];
  visor.pos = -1;
  const html = visor.linhas.map((l, i) => {
    const corpo = re ? l.split(re).map((p, k) => (k % 2 ? `<mark>${esc(p)}</mark>` : esc(p))).join('') : esc(l);
    return `<div class="l" data-i="${i}"><span class="ln">${i + 1}</span><span class="lt">${corpo || ' '}</span></div>`;
  }).join('');
  $('#sql-visor-texto').innerHTML = html || '<div class="l l-corte">(vazio)</div>';
  $('#sql-visor-contagem').textContent = t ? `${plural(visor.alvos.length, 'linha', 'linhas')} com "${termo}"` : plural(visor.linhas.length, 'linha', 'linhas');
}

function pularVisor(passo) {
  const n = visor.alvos.length;
  if (!n) return;
  visor.pos = visor.pos < 0 ? (passo < 0 ? n - 1 : 0) : (visor.pos + passo + n) % n;
  const pre = $('#sql-visor-texto');
  pre.querySelectorAll('.l-atual').forEach((el) => el.classList.remove('l-atual'));
  const el = pre.querySelector(`[data-i="${visor.alvos[visor.pos]}"]`);
  if (el) { el.classList.add('l-atual'); pre.scrollTop = el.offsetTop - pre.clientHeight / 3; }
  $('#sql-visor-contagem').textContent = `${numero(visor.pos + 1)} de ${numero(n)}`;
}

async function verCodigoBanco(nome) {
  const meu = visorCarregando(nome);
  try {
    const r = await api(`/api/sql/objeto/definicao?nome=${encodeURIComponent(nome)}`);
    if (meu !== visorPedido) return;
    const sub = r.reconstruida
      ? `Tabela reconstruída de sys.columns/sys.indexes · alterada em ${dataCompleta(r.alterado)}`
      : `Definição atual no banco · alterada em ${dataCompleta(r.alterado)} · lida ${relativo(r.lido_em)}`;
    abrirVisor({ titulo: r.nome, sub, texto: r.definicao, nome: `${r.nome.split('.').pop()}_banco.sql` });
  } catch (e) {
    if (meu === visorPedido) abrirVisor({ titulo: nome, sub: 'erro', texto: e.message });
  }
}

async function verScript(pid, nome, tipo) {
  const meu = visorCarregando(nome);
  try {
    const r = await api(`/api/sql/programas/${encodeURIComponent(pid)}/script?nome=${encodeURIComponent(nome)}&tipo=${encodeURIComponent(tipo)}`);
    if (meu !== visorPedido) return;
    abrirVisor({ titulo: nome, sub: `Script no repositório · ${r.repo ? `${r.repo}: ` : ''}${r.caminho}`, texto: r.texto,
      nome: r.caminho.split('/').pop() });
  } catch (e) {
    if (meu === visorPedido) abrirVisor({ titulo: nome, sub: 'erro', texto: e.message });
  }
}

async function verAnexo(arquivo, visual) {
  const p = programaSql(sqlAberto);
  const a = p && p.anexos.find((x) => x.arquivo === arquivo);
  if (!a) return;
  if (visual === 'imagem') { abrirVisor({ titulo: a.titulo, sub: a.arquivo, imagem: urlAnexo(p.id, a.arquivo) }); return; }
  const meu = visorCarregando(a.titulo);
  try {
    const r = await api(`/api/sql/programas/${encodeURIComponent(p.id)}/texto?caminho=${encodeURIComponent(arquivo)}`);
    if (meu === visorPedido) abrirVisor({ titulo: a.titulo, sub: a.arquivo, texto: r.texto, nome: arquivo.split('/').pop() });
  } catch (e) {
    if (meu === visorPedido) abrirVisor({ titulo: a.titulo, sub: 'erro', texto: e.message });
  }
}

// ---------- formulários ----------
let dialogoEnviar = null;
let dialogoResolver = null;

function formularioSql({ titulo, corpo, botao = 'Salvar', aoEnviar, aoAbrir }) {
  const dlg = $('#sql-dialogo');
  $('#sql-dialogo-titulo').textContent = titulo;
  $('#sql-dialogo-corpo').innerHTML = corpo;
  $('#sql-dialogo-erro').hidden = true;
  $('#sql-dialogo-ok').textContent = botao;
  $('#sql-dialogo-ok').disabled = false;
  dialogoEnviar = aoEnviar;
  return new Promise((resolve) => {
    dialogoResolver = resolve;
    dlg.returnValue = '';
    dlg.showModal();
    if (aoAbrir) aoAbrir($('#sql-dialogo-corpo'));
    const primeiro = $('#sql-dialogo-corpo').querySelector('input:not([type=hidden]):not([disabled]), select, textarea');
    if (primeiro) primeiro.focus();
  });
}

$('#sql-dialogo-form').addEventListener('submit', async (ev) => {
  const botao = ev.submitter;
  if (!botao || botao.value !== 'ok') return; // Cancelar fecha sozinho
  ev.preventDefault();
  const ok = $('#sql-dialogo-ok');
  const texto = ok.textContent;
  ok.disabled = true;
  ok.textContent = 'Salvando…';
  $('#sql-dialogo-erro').hidden = true;
  try {
    const r = await dialogoEnviar($('#sql-dialogo-corpo'));
    $('#sql-dialogo').close('ok');
    if (dialogoResolver) dialogoResolver(r ?? true);
    dialogoResolver = null;
  } catch (e) {
    $('#sql-dialogo-erro').textContent = e.message;
    $('#sql-dialogo-erro').hidden = false;
  } finally {
    ok.disabled = false;
    ok.textContent = texto;
  }
});
$('#sql-dialogo').addEventListener('close', () => {
  if (dialogoResolver) { dialogoResolver(null); dialogoResolver = null; }
});

const campo = (raiz, nome) => raiz.querySelector(`[name="${nome}"]`);
const valor = (raiz, nome) => (campo(raiz, nome) ? campo(raiz, nome).value.trim() : '');

function slug(texto) {
  return texto.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);
}

function camposPrograma(p) {
  const opcoes = (atual) => ['producao', 'teste', 'desativado'].map((s) => `<option value="${s}"${s === atual ? ' selected' : ''}>${SITUACAO[s][0]}</option>`).join('');
  const sistemas = `<option value="">nenhum</option>${sql.sistemas.map((s) => `<option value="${esc(s.id)}"${p && p.sistema_relacionado === s.id ? ' selected' : ''}>${esc(s.nome)} (${esc(s.id)})</option>`).join('')}
    ${p && p.sistema_relacionado && !sql.sistemas.some((s) => s.id === p.sistema_relacionado) ? `<option value="${esc(p.sistema_relacionado)}" selected>${esc(p.sistema_relacionado)}</option>` : ''}`;
  return `
    <label>Nome<input name="nome" maxlength="200" required value="${esc(p ? p.nome : '')}" placeholder="Ex.: Aviso de chegada V3"></label>
    ${p ? '' : `<label>Identificador (nome da pasta)<input name="id" maxlength="60" required pattern="[a-z0-9]+(-[a-z0-9]+)*" placeholder="aviso-chegada-v3" spellcheck="false">
      <span class="sql-ajuda">Letras minúsculas, números e hífens. Não muda depois.</span></label>`}
    <label>O que faz<textarea name="descricao" rows="3" maxlength="4000" placeholder="Em uma ou duas frases, para quem não conhece o programa.">${esc(p ? p.descricao : '')}</textarea></label>
    <div class="sql-form-linha">
      <label>Situação<select name="situacao">${opcoes(p ? p.situacao : 'teste')}</select></label>
      <label>Sistema relacionado<select name="sistema_relacionado">${sistemas}</select></label>
    </div>
    <label>Observações<textarea name="observacoes" rows="3" maxlength="8000">${esc(p ? p.observacoes : '')}</textarea></label>`;
}

const dadosPrograma = (raiz) => ({ nome: valor(raiz, 'nome'), descricao: valor(raiz, 'descricao'), situacao: valor(raiz, 'situacao'),
  sistema_relacionado: valor(raiz, 'sistema_relacionado'), observacoes: valor(raiz, 'observacoes') });

async function novoPrograma(objetoSugerido = null) {
  if (!sql) return null;
  const r = await formularioSql({
    titulo: objetoSugerido ? `Novo programa com ${objetoSugerido.nome}` : 'Novo programa',
    corpo: camposPrograma(null),
    botao: 'Criar programa',
    aoAbrir: (raiz) => {
      let mexeu = false;
      campo(raiz, 'id').addEventListener('input', () => { mexeu = true; });
      campo(raiz, 'nome').addEventListener('input', () => { if (!mexeu) campo(raiz, 'id').value = slug(campo(raiz, 'nome').value); });
    },
    aoEnviar: async (raiz) => {
      const d = { ...dadosPrograma(raiz), id: valor(raiz, 'id') };
      if (!d.nome) throw new Error('Preencha o nome.');
      if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(d.id)) throw new Error('Identificador: só letras minúsculas, números e hífens (ex.: aviso-chegada-v3).');
      return api('/api/sql/programas', { corpo: d });
    },
  });
  if (!r) return null;
  avisoGravacao(r, `Programa ${r.id} criado.`);
  await carregarSql();
  if (objetoSugerido) await adicionarObjeto(r.id, objetoSugerido);
  else abrirProgramaSql(r.id);
  return r;
}

async function editarPrograma(pid) {
  const p = programaSql(pid);
  if (!p) return;
  const r = await formularioSql({
    titulo: `Editar ${p.nome}`, corpo: camposPrograma(p),
    aoEnviar: (raiz) => {
      const d = dadosPrograma(raiz);
      if (!d.nome) throw new Error('Preencha o nome.');
      return api(`/api/sql/programas/${encodeURIComponent(pid)}`, { corpo: d });
    },
  });
  if (!r) return;
  avisoGravacao(r, 'Cadastro salvo.');
  carregarSql();
}

async function removerPrograma(pid) {
  const p = programaSql(pid);
  if (!p) return;
  const ok = await confirmar({ titulo: `Remover ${p.nome}`, perigo: true, botao: 'Remover programa', exigir: pid,
    corpo: `<p>Apaga a pasta <code>programas/${esc(pid)}</code> do repositório (cadastro e anexos), com commit.</p>
      <p class="suave">Não mexe em nada no banco. O que foi apagado continua no histórico do git.</p>` });
  if (!ok) return;
  try {
    const r = await api(`/api/sql/programas/${encodeURIComponent(pid)}/remover`, { corpo: ok });
    fecharGavetaSql();
    avisoGravacao(r, 'Programa removido.');
    carregarSql();
  } catch (e) { aviso(e.message, true); }
}

// Objeto: tipo, nome e de onde vem o script. sugerido = item do "Descobrir" ({nome, tipo, origens}).
function camposObjeto(p, sugerido) {
  const tipos = ['procedure', 'funcao', 'view', 'trigger', 'tabela', 'job'];
  const tipo = sugerido ? sugerido.tipo : 'procedure';
  const progs = sql.programas.filter((x) => !x.erros.length || x.id === (p && p.id));
  const seletorPrograma = sugerido ? `<label>Programa<select name="programa">${progs.map((x) => `<option value="${esc(x.id)}"${p && p.id === x.id ? ' selected' : ''}>${esc(x.nome)}</option>`).join('')}</select></label>` : '';
  return `${seletorPrograma}
    <div class="sql-form-linha sql-form-tipo-nome">
      <label>Tipo<select name="tipo"${sugerido ? ' disabled' : ''}>${tipos.map((t) => `<option value="${t}"${t === tipo ? ' selected' : ''}>${t === 'procedure' ? 'SP (procedure)' : ROTULO[t]}</option>`).join('')}</select></label>
      <label>Nome<input name="nome" maxlength="260" required spellcheck="false" value="${esc(sugerido ? sugerido.nome : '')}"${sugerido ? ' readonly' : ''} placeholder="dbo.SP_X (job: só o nome do job)"></label>
    </div>
    <fieldset class="sql-script-opcoes"><legend>Script no repositório</legend>
      <label class="check"><input type="radio" name="script_modo" value="arquivo"><span>Arquivo deste programa</span></label>
      <select name="caminho_local" aria-label="Arquivo do programa"></select>
      <label class="check"><input type="radio" name="script_modo" value="repo"><span>Em outro repositório (do sistema)</span></label>
      <div class="sql-form-linha" data-modo="repo">
        <input name="repo" placeholder="empresa/sm-envia" spellcheck="false" aria-label="Repositório">
        <input name="caminho_repo" placeholder="pasta/arquivo.sql" spellcheck="false" aria-label="Caminho no repositório">
      </div>
      <label class="check" data-nao-job><input type="radio" name="script_modo" value="exportar"><span>Exportar a definição atual do banco (baseline em <code>sql/</code>)</span></label>
      <label class="check" data-nao-job><input type="radio" name="script_modo" value="nenhum"><span>Sem script por enquanto (vira pendência)</span></label>
    </fieldset>
    <label>Observação<input name="observacao" maxlength="1000" placeholder="Ex.: AFTER INSERT na MANIFESTOS (tabela do ERP)."></label>`;
}

function prepararCamposObjeto(raiz, sugerido) {
  const atualizar = () => {
    const prog = programaSql(valor(raiz, 'programa') || raiz.dataset.programa);
    const arquivos = prog ? prog.arquivos_sql : [];
    const sel = campo(raiz, 'caminho_local');
    const antes = sel.value;
    // Arquivo que o Descobrir achou dentro do próprio programa vem primeiro.
    const achado = sugerido && (sugerido.origens || []).find((o) => o.programa === (prog && prog.id));
    sel.innerHTML = arquivos.length ? arquivos.map((a) => `<option value="${esc(a)}">${esc(a)}</option>`).join('') : '<option value="">(nenhum .sql em sql/)</option>';
    sel.value = achado ? achado.caminho_programa : antes || arquivos[0] || '';
    const radio = (v) => raiz.querySelector(`[name="script_modo"][value="${v}"]`);
    radio('arquivo').disabled = !arquivos.length;
    const ehJob = (valor(raiz, 'tipo') || (sugerido && sugerido.tipo)) === 'job';
    raiz.querySelectorAll('[data-nao-job] input').forEach((r) => { r.disabled = ehJob; });
    if (!raiz.querySelector('[name="script_modo"]:checked:not(:disabled)')) {
      const externo = sugerido && (sugerido.origens || []).find((o) => !o.programa && o.repo !== 'sql-empresa');
      const modo = achado ? 'arquivo' : externo ? 'repo' : sugerido && !ehJob ? 'exportar' : arquivos.length ? 'arquivo' : 'repo';
      radio(modo).checked = true;
      if (externo && modo === 'repo') {
        campo(raiz, 'repo').value = externo.repo.includes('/') ? externo.repo : `empresa/${externo.repo.toLowerCase()}`;
        campo(raiz, 'caminho_repo').value = externo.caminho;
      }
    }
    const modo = (raiz.querySelector('[name="script_modo"]:checked') || {}).value;
    sel.disabled = modo !== 'arquivo';
    raiz.querySelectorAll('[data-modo="repo"] input').forEach((i) => { i.disabled = modo !== 'repo'; });
  };
  raiz.addEventListener('change', atualizar);
  atualizar();
}

async function adicionarObjeto(pid, sugerido = null) {
  const p = programaSql(pid);
  const r = await formularioSql({
    titulo: sugerido ? `Adicionar ${sugerido.nome} a um programa` : `Adicionar objeto a ${p ? p.nome : pid}`,
    corpo: camposObjeto(p, sugerido), botao: 'Adicionar',
    aoAbrir: (raiz) => { raiz.dataset.programa = pid || ''; prepararCamposObjeto(raiz, sugerido); },
    aoEnviar: async (raiz) => {
      const destino = valor(raiz, 'programa') || pid;
      const modo = (raiz.querySelector('[name="script_modo"]:checked') || {}).value;
      const d = { tipo: valor(raiz, 'tipo') || (sugerido && sugerido.tipo), nome: valor(raiz, 'nome'), observacao: valor(raiz, 'observacao'), script_modo: modo };
      if (!d.nome) throw new Error('Preencha o nome.');
      if (modo === 'arquivo') d.caminho = valor(raiz, 'caminho_local');
      if (modo === 'repo') { d.repo = valor(raiz, 'repo'); d.caminho = valor(raiz, 'caminho_repo'); }
      const resp = await api(`/api/sql/programas/${encodeURIComponent(destino)}/objetos`, { corpo: d });
      return { ...resp, destino, nome: d.nome };
    },
  });
  if (!r) return;
  avisoGravacao(r, r.script && r.script.caminho && r.script.caminho.startsWith('sql/') && !r.script.repo
    ? `${r.nome} adicionado (script ${r.script.caminho}).` : `${r.nome} adicionado.`);
  await carregarSql();
  if (sqlDescobrirAberto) carregarDescobrir();
  else abrirProgramaSql(r.destino, r.nome);
}

async function removerObjeto(pid, nome, tipo) {
  const ok = await confirmar({ titulo: `Tirar ${nome} do catálogo`, botao: 'Remover do catálogo', perigo: true,
    corpo: `<p>Remove <code>${esc(nome)}</code> do <code>programa.json</code>.</p>
      <p class="suave">Não mexe no banco${tipo === 'job' ? ' nem no job' : ''} e não apaga o script do repositório.</p>` });
  if (!ok) return;
  try {
    avisoGravacao(await api(`/api/sql/programas/${encodeURIComponent(pid)}/objetos/remover`, { corpo: { nome, tipo } }), `${nome} removido do catálogo.`);
    carregarSql();
  } catch (e) { aviso(e.message, true); }
}

async function atualizarRepoComBanco(pid, nome, tipo, caso) {
  const o = catalogoObjeto(programaSql(pid), nome) || {};
  const caminho = o.script && o.script.caminho;
  const exportar = caso === 'so_banco';
  const oQue = exportar
    ? `<p>Cria um script em <code>sql/</code> com a definição atual de <code>${esc(nome)}</code> no banco e liga ao objeto no <code>programa.json</code>.</p>`
    : tipo === 'tabela'
      ? `<p>Troca o arquivo <code>${esc(caminho || '')}</code> inteiro pela estrutura atual de <code>${esc(nome)}</code>, reconstruída do banco (colunas, tipos, defaults, PK e índices).</p>
        <p class="suave">Só funciona se o arquivo for só desta tabela. Nomes de constraint gerados pelo sistema ficam de fora.</p>`
      : `<p>Troca, em <code>${esc(caminho || '')}</code>, o trecho de <code>${esc(nome)}</code> pela definição atual do banco. O resto do arquivo fica como está, e o <code>CREATE OR ALTER</code> do script é mantido.</p>`;
  const alerta = caso === 'repo_a_frente'
    ? '<p class="c-erro"><strong>O script tem mudanças que ainda não foram para o banco.</strong> Elas saem do arquivo (continuam no histórico do git). Se elas ainda vão ser executadas, não faça isso.</p>'
    : '';
  const ok = await confirmar({ titulo: exportar ? `Exportar ${nome} do banco` : `Atualizar o script de ${nome}`,
    botao: exportar ? 'Exportar' : 'Atualizar repositório', perigo: caso === 'repo_a_frente',
    corpo: `${oQue}${alerta}<p class="suave">Grava um commit no <code>sql-empresa</code> e envia ao GitHub. Não executa nada no banco.</p>` });
  if (!ok) return;
  try {
    const r = await api(`/api/sql/programas/${encodeURIComponent(pid)}/objetos/atualizar-do-banco`, { corpo: { nome, tipo } });
    const texto = r.acao === 'igual' ? `${nome}: o script já estava igual ao banco.`
      : r.acao === 'exportado' ? `${nome} exportado para ${r.caminho}.` : `Script de ${nome} atualizado com o banco.`;
    avisoGravacao(r, texto);
    carregarSql(true);
  } catch (e) { aviso(e.message, true); }
}

// ---------- anexos ----------
function camposAnexo() {
  return `<label>Arquivo<input type="file" name="arquivo" required accept="${EXT_ACEITAS.map((e) => `.${e}`).join(',')}"></label>
    <span class="sql-ajuda">${EXT_ACEITAS.join(', ')} · até 25 MB. SVG não (por segurança); HTML e drawio ficam só para baixar.</span>
    <label>Título<input name="titulo" maxlength="200" placeholder="Ex.: Fluxograma"></label>
    <label>Descrição<input name="descricao" maxlength="1000" placeholder="Opcional"></label>`;
}

async function enviarAnexo(pid, raiz, substituir = false) {
  const arq = campo(raiz, 'arquivo').files[0];
  if (!arq) throw new Error('Escolha um arquivo.');
  const e = arq.name.includes('.') ? arq.name.split('.').pop().toLowerCase() : '';
  if (!EXT_ACEITAS.includes(e)) throw new Error(`Tipo .${e || '?'} não permitido.`);
  if (arq.size > MAX_ANEXO) throw new Error(`O arquivo tem ${tamanho(arq.size)}; o limite é 25 MB.`);
  const fd = new FormData();
  fd.append('arquivo', arq);
  fd.append('titulo', valor(raiz, 'titulo'));
  fd.append('descricao', valor(raiz, 'descricao'));
  if (substituir) fd.append('substituir', '1');
  try {
    return await enviarFormData(`/api/sql/programas/${encodeURIComponent(pid)}/anexos`, fd);
  } catch (err) {
    if (err.status === 409 && err.dados && err.dados.existe && !substituir) {
      const ok = await confirmar({ titulo: 'Substituir anexo?', botao: 'Substituir',
        corpo: `<p>Já existe <code>${esc(err.dados.arquivo)}</code> neste programa. Substituir pelo arquivo novo?</p><p class="suave">A versão anterior continua no histórico do git.</p>` });
      if (!ok) throw new Error('Envio cancelado: o anexo já existe.');
      return enviarAnexo(pid, raiz, true);
    }
    throw err;
  }
}

async function novoAnexo(pid, arquivos = null) {
  const r = await formularioSql({
    titulo: 'Adicionar anexo', corpo: camposAnexo(), botao: 'Enviar',
    aoAbrir: (raiz) => {
      const input = campo(raiz, 'arquivo');
      const titulo = campo(raiz, 'titulo');
      input.addEventListener('change', () => {
        if (input.files[0] && !titulo.value) titulo.value = input.files[0].name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
      });
      if (arquivos && arquivos.length) { input.files = arquivos; input.dispatchEvent(new Event('change')); }
    },
    aoEnviar: (raiz) => enviarAnexo(pid, raiz),
  });
  if (!r) return;
  avisoGravacao(r, `Anexo ${r.arquivo} enviado.`);
  carregarSql();
}

async function removerAnexo(arquivo, emDocs) {
  const pid = sqlAberto;
  const corpo = `<p>Tirar <code>${esc(arquivo)}</code> da lista de anexos?</p>
    ${emDocs ? '<label class="check"><input type="checkbox" id="sql-apagar-arquivo" checked><span>Apagar também o arquivo de <code>docs/</code></span></label>'
    : '<p class="suave">O arquivo fica no repositório (não está em docs/).</p>'}
    <p class="suave">Tudo continua no histórico do git.</p>`;
  const ok = await confirmar({ titulo: 'Remover anexo', corpo, botao: 'Remover', perigo: true });
  if (!ok) return;
  const apagar = !!(emDocs && $('#sql-apagar-arquivo') && $('#sql-apagar-arquivo').checked);
  try {
    avisoGravacao(await api(`/api/sql/programas/${encodeURIComponent(pid)}/anexos/remover`, { corpo: { arquivo, apagar_arquivo: apagar } }), 'Anexo removido.');
    carregarSql();
  } catch (e) { aviso(e.message, true); }
}

// ---------- descobrir ----------
function abrirDescobrir() {
  if (sqlAberto) fecharGavetaSql();
  sqlDescobrirAberto = true;
  $('#sql-descobrir').hidden = false;
  $('#fundo-gaveta').hidden = false;
  if (!sqlDescobrir) $('#sql-descobrir-sugestoes').innerHTML = '<p class="suave">Procurando no banco e nos scripts dos repositórios…</p>';
  carregarDescobrir();
}

function fecharDescobrir(fundo = true) {
  sqlDescobrirAberto = false;
  $('#sql-descobrir').hidden = true;
  if (fundo && !sqlAberto) $('#fundo-gaveta').hidden = true;
}

async function carregarDescobrir(forcar = false) {
  // Abrir e logo clicar em "Procurar de novo": só a última resposta vale.
  const meu = ++sqlDescobrirPedido;
  try {
    const r = await api(`/api/sql/descobrir${forcar ? '?forcar=1' : ''}`, { timeout: forcar ? 0 : undefined });
    if (meu !== sqlDescobrirPedido) return;
    sqlDescobrir = r;
    desenharDescobrir();
  } catch (e) {
    if (meu !== sqlDescobrirPedido) return;
    $('#sql-descobrir-sugestoes').innerHTML = `<div class="caixa erro">${esc(e.message)}</div><button class="btn" data-sql="descobrir-atualizar">Tentar de novo</button>`;
  }
}

function itemSugestao(o, extra = '', livre = false) {
  const ver = o.tipo === 'tabela' ? 'Estrutura' : 'Ver código';
  const prog = o.programa && programaSql(o.programa);
  return `<div class="sql-sug">
    <div class="sql-sug-nome"><span class="selo">${esc(ROTULO[o.tipo] || o.tipo)}</span> <code>${esc(o.nome)}</code>
      <span class="suave">alterada ${esc(relativo(o.alterado))} · ${esc(dataCompleta(o.alterado))}</span></div>
    ${extra}
    <div class="sql-sug-acoes">
      <button class="btn pequeno" data-sql="sug-codigo"${atr('nome', o.nome)}>${ver}</button>
      ${prog ? `<span class="suave">já catalogado em <a href="#" data-sql="abrir"${atr('programa', prog.id)}${atr('objeto', o.nome)}>${esc(prog.nome)}</a></span>` : `
      <button class="btn pequeno${livre ? '' : ' primario'}" data-sql="sug-adicionar"${atr('nome', o.nome)}>Adicionar a um programa</button>
      <button class="btn pequeno" data-sql="sug-novo"${atr('nome', o.nome)}>Novo programa</button>
      ${livre ? '' : `<button class="btn pequeno fantasma" data-sql="sug-ignorar"${atr('nome', o.nome)} title="Põe o nome em config.json > ignorar">Não é nosso</button>`}`}
    </div></div>`;
}

function desenharDescobrir() {
  const d = sqlDescobrir;
  const origem = (o) => `<div class="suave sql-sug-origem">Criado em: ${o.origens.slice(0, 3).map((x) => `<code>${esc(x.repo)}/${esc(x.caminho)}</code>`).join(', ')}${o.origens.length > 3 ? ` e mais ${o.origens.length - 3}` : ''}</div>`;
  const pastas = d.pastas.length ? plural(d.pastas.length, 'pasta de repositório', 'pastas de repositórios') : 'nenhuma pasta de repositório';
  $('#sql-descobrir-sugestoes').innerHTML = `
    <div class="bloco-topo"><span class="suave">Banco lido ${esc(relativo(d.lido_em))} · scripts de ${esc(pastas)}</span>
      <button class="btn pequeno" data-sql="descobrir-atualizar">Procurar de novo</button></div>
    ${d.config_erro ? `<div class="caixa alerta">${esc(d.config_erro)}</div>` : ''}
    <div class="bloco"><h3>Criados nos scripts dos repositórios (${d.fortes.length})</h3>
      <p class="suave sql-explica">Têm CREATE/ALTER num .sql do sql-empresa ou dos sistemas, existem no banco e não estão em nenhum programa.</p>
      ${d.fortes.length ? d.fortes.map((o) => itemSugestao(o, origem(o))).join('') : '<p class="sql-vazio-curto">✓ Nada pendente: tudo o que os scripts criam já está catalogado.</p>'}</div>
    <div class="bloco"><h3>Pelo nome (${d.por_padrao.length})</h3>
      <p class="suave sql-explica">Casam com os padrões do <code>config.json</code>: ${d.padroes.map((x) => `<code>${esc(x)}</code>`).join(', ') || 'nenhum'}.</p>
      ${d.por_padrao.length ? d.por_padrao.map((o) => itemSugestao(o, `<div class="suave">Padrão <code>${esc(o.padrao)}</code></div>`)).join('') : '<p class="sql-vazio-curto">✓ Nenhum objeto novo com esses nomes.</p>'}</div>`;
}

const sugestaoPorNome = (nome) => {
  const d = sqlDescobrir || {};
  return [...(d.fortes || []), ...(d.por_padrao || []), ...((sqlLivre && sqlLivre.itens) || [])].find((o) => o.nome === nome);
};
let sqlLivre = null;

async function buscarLivre() {
  const params = new URLSearchParams({ texto: $('#sql-livre-texto').value.trim(), tipo: $('#sql-livre-tipo').value, desde: $('#sql-livre-desde').value });
  const box = $('#sql-livre-resultado');
  box.innerHTML = '<p class="suave">Buscando…</p>';
  try {
    sqlLivre = await api(`/api/sql/buscar?${params}`);
    box.innerHTML = sqlLivre.itens.length
      ? `<p class="suave">${plural(sqlLivre.total, 'objeto', 'objetos')}${sqlLivre.total > sqlLivre.itens.length ? `, mostrando os ${sqlLivre.itens.length} alterados mais recentemente` : ''}.</p>${sqlLivre.itens.map((o) => itemSugestao(o, '', true)).join('')}`
      : '<p class="sql-vazio-curto">Nenhum objeto com esse filtro.</p>';
  } catch (e) { box.innerHTML = `<div class="caixa erro">${esc(e.message)}</div>`; }
}

async function verCodigoSugestao(nome) {
  // Fora da gaveta do programa: o visor abre numa gaveta própria só com o código.
  fecharDescobrir(false);
  sqlAberto = null;
  $('#sql-gaveta').hidden = false;
  $('#sql-gaveta-titulo').textContent = nome;
  $('#sql-gaveta-sub').textContent = 'Objeto do banco (Descobrir)';
  $('#sql-gaveta-corpo').innerHTML = '<p class="suave">Feche para voltar ao Descobrir.</p>';
  $('#fundo-gaveta').hidden = false;
  sqlVoltarDescobrir = true;
  await verCodigoBanco(nome);
}
let sqlVoltarDescobrir = false;

async function ignorarSugestao(nome) {
  const ok = await confirmar({ titulo: 'Não é nosso', botao: 'Ignorar',
    corpo: `<p>Colocar <code>${esc(nome.split('.').pop())}</code> em <code>config.json &gt; ignorar</code>?</p><p class="suave">Ele deixa de aparecer nas sugestões. Commit no sql-empresa.</p>` });
  if (!ok) return;
  try {
    avisoGravacao(await api('/api/sql/ignorar', { corpo: { nome } }), `${nome} ignorado.`);
    carregarDescobrir(true);
  } catch (e) { aviso(e.message, true); }
}

// ---------- git ----------
async function enviarGit() {
  if (sqlEnviandoGit) return; // "Tentar de novo" clicado duas vezes: um envio só
  sqlEnviandoGit = true;
  desenharFontesSql();
  try {
    const r = await api('/api/sql/git/enviar', { corpo: {} });
    if (r.enviado) aviso('Alterações enviadas ao GitHub.');
    else aviso(`Ainda não foi: ${r.erro}`, true);
  } catch (e) { aviso(e.message, true); }
  finally { sqlEnviandoGit = false; }
  desenharFontesSql();
  carregarSql();
}

// ---------- eventos ----------
function fecharGavetaOuVoltar() {
  fecharGavetaSql();
  fecharVisor();
  $('#sql-gaveta').hidden = true;
  if (sqlVoltarDescobrir) { sqlVoltarDescobrir = false; abrirDescobrir(); }
  else if (!sqlDescobrirAberto) $('#fundo-gaveta').hidden = true;
}

document.addEventListener('click', (ev) => {
  const el = ev.target.closest('[data-sql]');
  if (!el || el.disabled) return;
  const d = el.dataset;
  const acao = d.sql;
  if (el.tagName === 'A') ev.preventDefault();
  if (acao === 'abrir') {
    // Clique em botão/link dentro da linha: o mais interno vale.
    if (sqlVoltarDescobrir) sqlVoltarDescobrir = false;
    abrirProgramaSql(d.programa, d.objeto || null);
  } else if (acao === 'atualizar') carregarSql(true, true);
  else if (acao === 'filtro') { sqlFiltro = d.valor; guardar('sql-filtro', sqlFiltro); desenharChipsSql(); desenharListaSql(); }
  else if (acao === 'resumo') {
    const alvo = d.alvo;
    if (alvo === 'atencao') { $('#sql-atencao').scrollIntoView({ behavior: 'smooth', block: 'start' }); return; }
    sqlFiltro = 'todos';
    sqlTipo = alvo === 'jobs' ? 'job' : '';
    $('#sql-tipo').value = sqlTipo;
    desenharChipsSql();
    desenharListaSql();
    $('#sql-lista').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } else if (acao === 'fechar-gaveta') fecharGavetaOuVoltar();
  else if (acao === 'fechar-visor') { if (sqlVoltarDescobrir) fecharGavetaOuVoltar(); else fecharVisor(); }
  else if (acao === 'visor-copiar') copiarTexto(visor.texto).then(() => aviso('Copiado.')).catch((e) => aviso(e.message, true));
  else if (acao === 'visor-baixar') baixarTexto(visor.nome, visor.texto);
  else if (acao === 'visor-prox') pularVisor(1);
  else if (acao === 'visor-ant') pularVisor(-1);
  else if (acao === 'codigo-banco') verCodigoBanco(d.nome);
  else if (acao === 'codigo-repo') verScript(d.programa, d.nome, d.tipo);
  else if (acao === 'editar') editarPrograma(d.programa);
  else if (acao === 'novo-programa') novoPrograma();
  else if (acao === 'remover-programa') removerPrograma(d.programa);
  else if (acao === 'novo-objeto') adicionarObjeto(d.programa);
  else if (acao === 'remover-objeto') removerObjeto(d.programa, d.nome, d.tipo);
  else if (acao === 'atualizar-repo') atualizarRepoComBanco(d.programa, d.nome, d.tipo, d.caso);
  else if (acao === 'anexo-ver') verAnexo(d.arquivo, d.visual);
  else if (acao === 'anexo-novo') novoAnexo(sqlAberto);
  else if (acao === 'anexo-remover') removerAnexo(d.arquivo, d.docs === '1');
  else if (acao === 'ver-sistema') { fecharGavetaSql(); abrirAba('sistemas'); abrirDetalhe(d.id); }
  else if (acao === 'descobrir') abrirDescobrir();
  else if (acao === 'fechar-descobrir') fecharDescobrir();
  else if (acao === 'descobrir-atualizar') { $('#sql-descobrir-sugestoes').innerHTML = '<p class="suave">Procurando…</p>'; carregarDescobrir(true); }
  else if (acao === 'sug-codigo') verCodigoSugestao(d.nome);
  else if (acao === 'sug-adicionar') {
    const s = sugestaoPorNome(d.nome);
    const destino = (s && (s.origens || []).find((o) => o.programa && programaSql(o.programa))) || null;
    const primeiro = sql.programas[0];
    adicionarObjeto(destino ? destino.programa : primeiro && primeiro.id, s || { nome: d.nome, tipo: 'procedure', origens: [] });
  } else if (acao === 'sug-novo') novoPrograma(sugestaoPorNome(d.nome) || null);
  else if (acao === 'sug-ignorar') ignorarSugestao(d.nome);
  else if (acao === 'git-enviar') enviarGit();
  else if (acao === 'comparar') compararSql(d.programa, d.nome, d.tipo, d.a, d.b);
  else if (acao === 'ver-ref') verRef(d.programa, d.nome, d.tipo, d.ref);
  else if (acao === 'baixar-ref') verRef(d.programa, d.nome, d.tipo, d.ref, true);
  else if (acao === 'diff-modo') { guardar('sql-diff-modo', d.modo); desenharDiff(); }
  else if (acao === 'diff-expandir') { diffExpandidos.add(Number(d.bloco)); desenharDiff(); }
  else if (acao === 'atencao-diff' || acao === 'atencao-hist') {
    const o = catalogoObjeto(programaSql(d.programa), d.objeto);
    if (acao === 'atencao-hist' && o) sqlHistAbertos.add(`h|${o.nome.toLowerCase()}`);
    abrirProgramaSql(d.programa, d.objeto || null);
    if (acao === 'atencao-diff' && o) {
      const c = o.comparacao || {};
      compararSql(d.programa, o.nome, o.tipo, c.caso === 'banco_alterado' ? 'repo' : 'banco', c.caso === 'banco_alterado' ? 'banco' : 'repo');
    }
  }
});

// Detalhes (colunas/dependências) carregam ao abrir e continuam abertos no redesenho.
document.addEventListener('toggle', (ev) => {
  const det = ev.target;
  if (det instanceof HTMLDetailsElement && det.dataset.sqlHist) {
    if (det.open) {
      sqlHistAbertos.add(det.dataset.sqlHist);
      const p = programaSql(det.dataset.programa);
      const o = catalogoObjeto(p, det.dataset.nome);
      if (o) det.querySelector('.sql-hist-corpo').innerHTML = corpoHistorico(p, o);
    } else sqlHistAbertos.delete(det.dataset.sqlHist);
    return;
  }
  if (!(det instanceof HTMLDetailsElement) || !det.dataset.sqlDet) return;
  const nome = det.dataset.sqlDet;
  const chave = nome.toLowerCase();
  if (det.open) {
    sqlDetAbertos.add(chave);
    const atual = sqlDetalhes.get(chave);
    if (!atual || atual.erro) carregarDetalhes(nome);
    else det.querySelector('.sql-det-corpo').innerHTML = corpoDetalhes(atual);
  } else sqlDetAbertos.delete(chave);
}, true);

// Arrastar um arquivo para a área de anexos abre o formulário já com ele.
document.addEventListener('dragover', (ev) => {
  const zona = ev.target.closest && ev.target.closest('[data-sql-soltar]');
  if (!zona || !sqlAberto) return;
  ev.preventDefault();
  zona.classList.add('soltando');
});
document.addEventListener('dragleave', (ev) => {
  const zona = ev.target.closest && ev.target.closest('[data-sql-soltar]');
  if (zona && !zona.contains(ev.relatedTarget)) zona.classList.remove('soltando');
});
document.addEventListener('drop', (ev) => {
  const zona = ev.target.closest && ev.target.closest('[data-sql-soltar]');
  if (!zona || !sqlAberto) return;
  ev.preventDefault();
  zona.classList.remove('soltando');
  if (ev.dataTransfer.files.length) novoAnexo(sqlAberto, ev.dataTransfer.files);
});

$('#sql-tipo').addEventListener('change', (ev) => { sqlTipo = ev.target.value; if (sql) desenharListaSql(); });
$('#sql-busca').addEventListener('input', (ev) => { sqlBusca = ev.target.value.trim().toLowerCase(); if (sql) desenharListaSql(); });
$('#sql-visor-busca').addEventListener('input', desenharVisor);
$('#sql-visor-busca').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter') { ev.preventDefault(); pularVisor(ev.shiftKey ? -1 : 1); }
  else if (ev.key === 'Escape' && ev.target.value) { ev.preventDefault(); ev.stopPropagation(); ev.target.value = ''; desenharVisor(); }
});
$('#sql-busca-livre').addEventListener('submit', (ev) => { ev.preventDefault(); buscarLivre(); });
// Linha do programa pelo teclado: em tela estreita o botão "Abrir" some e a linha é o caminho.
$('#sql-lista').addEventListener('keydown', (ev) => {
  if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.matches('.sql-prog')) { ev.preventDefault(); ev.target.click(); }
});
$('#fundo-gaveta').addEventListener('click', () => { if (sqlAberto || !$('#sql-gaveta').hidden) { sqlVoltarDescobrir = false; fecharGavetaOuVoltar(); } if (sqlDescobrirAberto) fecharDescobrir(); });

// Esc: fecha primeiro o visor, depois a gaveta. Em captura, antes do Esc do painel.js.
window.addEventListener('keydown', (ev) => {
  // Com um <dialog> aberto por cima, o Esc fecha só ele.
  if (ev.key !== 'Escape' || $('dialog[open]') || ev.defaultPrevented) return;
  // Esc com texto na busca do visor só limpa a busca (o listener do campo trata).
  if (ev.target === $('#sql-visor-busca') && ev.target.value) return;
  if (!$('#sql-gaveta').hidden) {
    ev.preventDefault();
    if (sqlVoltarDescobrir || !fecharVisor()) fecharGavetaOuVoltar();
  } else if (sqlDescobrirAberto) {
    ev.preventDefault();
    fecharDescobrir();
  }
}, true);

// Atualização: a cada 1 min com a aba SQL aberta; fora dela, a cada 5 min (só para o contador da aba).
setInterval(() => {
  if (document.hidden) return;
  const naAba = abaAtual === 'sql';
  // Depois de uma falha, espera o mesmo intervalo (não a cada 15 s) para tentar de novo.
  const ultima = Math.max(sqlCarregadoEm, sqlFalhouEm);
  if (Date.now() - ultima >= (naAba ? 55000 : 300000)) carregarSql();
}, 18000);
// Relativos ("há 3 min") andam sozinhos sem ir ao servidor.
setInterval(() => { if (!document.hidden && abaAtual === 'sql' && sql) desenharFontesSql(); }, 30000);

if (abaAtual === 'sql') abrirAbaSql();
else setTimeout(() => { if (!sql) carregarSql(); }, 3000);
