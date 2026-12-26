'use strict';
// Aba "Usuários ativos" (sessoes.py): quem está usando cada sistema agora, ao vivo (5 s com a aba aberta).
// Usa api/aviso/esc/$/$$/data/tempo/dataHora/trocarHtml/guardar/lembrar do painel.js.

let sessoesDados = null;
let sessoesFoco = null; // sistema a destacar ao abrir pela visão geral (selo "N usuários")
let uaFiltro = lembrar('ua-filtro', 'ativos');
let uaBusca = '';
let sessoesLendo = false;   // leitura em andamento: o automático de 5 s não empilha outra com o servidor lento
let sessoesErro = null;     // última leitura falhou: a tela continua com a anterior e o rodapé diz desde quando
let sessoesLidoEm = null;

function abrirAbaSessoes() {
  carregarSessoes();
}

async function carregarSessoes() {
  if (sessoesLendo) return;
  sessoesLendo = true;
  try {
    sessoesDados = await api('/api/sessoes');
    sessoesErro = null;
    sessoesLidoEm = new Date();
    desenharSessoes();
  } catch (e) {
    sessoesFoco = null;
    sessoesErro = e.message;
    // Com uma leitura anterior na tela, uma falha passageira não apaga a lista: só o rodapé avisa.
    if (sessoesDados) desenharRodapeSessoes();
    else trocarHtml($('#ua-sistemas'), `<div class="cartao ua-vazio"><p class="erro">${esc(e.message)}</p></div>`);
  } finally {
    sessoesLendo = false;
  }
}

function desenharRodapeSessoes() {
  const d = sessoesDados;
  const rodape = $('#ua-rodape');
  if (!d) { rodape.textContent = ''; return; }
  const coleta = data(d.atualizado) ? ` (última coleta ${dataHora(d.atualizado)})` : ' (primeira coleta ainda não terminou)';
  const regra = `Ativo = algum sinal nos últimos ${Math.round(d.janela_ativo / 60)} min; parados saem da lista depois de ${Math.round(d.janela_lista / 60)} min.`;
  rodape.textContent = sessoesErro
    ? `Sem atualizar desde ${sessoesLidoEm ? hora(sessoesLidoEm) : '—'}: ${sessoesErro.replace(/[.\s]+$/, '')}. Tentando de novo a cada 5 s. ${regra}`
    : `Atualiza sozinho a cada 5 s${coleta}. ${regra}`;
  rodape.classList.toggle('c-alerta', !!sessoesErro);
}

function sinal(iso) {
  const d = data(iso);
  if (!d) return '';
  return Date.now() - d < 20000 ? 'agora' : `há ${desde(iso)}`;
}

function horaDe(iso) {
  const d = data(iso);
  return d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '';
}

function passaBusca(p) {
  if (!uaBusca) return true;
  return [p.nome, p.login, p.maquina, p.ip, p.navegador, p.pagina].join(' ').toLowerCase().includes(uaBusca);
}

function linhaPessoa(p, identifica) {
  const nomePerfil = { admin: 'Administrador', operador: 'Operador', leitura: 'Leitura' }[p.perfil] || '';
  let quem;
  if (p.login) {
    quem = `<strong>${esc(p.nome || p.login)}</strong><span class="suave">${esc(p.login)}${nomePerfil ? ` · ${esc(nomePerfil)}` : ''}</span>`;
  } else if (identifica) {
    quem = '<strong class="ua-anonimo">Sem login</strong><span class="suave">conectado, ainda não entrou</span>';
  } else {
    quem = '<strong class="ua-anonimo">Não identificado</strong><span class="suave">o sistema não tem login</span>';
  }
  const maquina = p.maquina
    ? `<strong>${esc(p.maquina)}</strong><span class="suave">${esc(p.ip)}</span>`
    : `<strong>${esc(p.ip)}</strong><span class="suave">nome na rede desconhecido</span>`;
  const onde = [p.navegador, p.pagina].filter(Boolean);
  const conexoes = p.conexoes
    ? `${p.conexoes} ${p.conexoes === 1 ? 'conexão aberta' : 'conexões abertas'}`
    : 'sem conexão aberta';
  return `<div class="ua-linha ${p.ativo ? '' : 'parado'}">
    <span class="ponto ${p.ativo ? 'ok' : ''}" title="${p.ativo ? 'Ativo agora' : 'Parado'}"></span>
    <div class="ua-col ua-quem">${quem}</div>
    <div class="ua-col ua-maquina"><span class="ua-rot">Máquina</span>${maquina}</div>
    <div class="ua-col ua-onde"><span class="ua-rot">Navegador e página</span>${onde.length
      ? `<span>${esc(p.navegador || '—')}</span><span class="suave ua-pagina" title="${esc(p.pagina)}">${esc(p.pagina || conexoes)}</span>`
      : `<span>—</span><span class="suave">${esc(conexoes)}</span>`}</div>
    <div class="ua-col ua-desde"><span class="ua-rot">Desde</span><strong>${esc(horaDe(p.inicio))}</strong><span class="suave">há ${esc(desde(p.inicio))}</span></div>
    <div class="ua-col ua-sinal"><span class="ua-rot">Último sinal</span><strong class="${p.ativo ? 'c-ok' : ''}">${esc(sinal(p.sinal))}</strong><span class="suave">${p.ativo ? 'ativo' : 'parado'}</span></div>
  </div>`;
}

function cartaoSistema(s) {
  const pessoas = s.pessoas.filter((p) => (uaFiltro === 'todos' || p.ativo) && passaBusca(p));
  const servico = ((estado && estado.servicos) || []).find((x) => x.id === s.id);
  const porta = servico && servico.status && servico.status.porta;
  const link = porta
    ? `<a href="${esc(urlSistema(s.id, porta))}" target="_blank" rel="noopener" title="Abrir o sistema">:${esc(porta)} ↗</a>` : '';
  const contagem = `<span class="selo ${s.ativos ? 'ok' : ''}">${s.ativos} ${s.ativos === 1 ? 'ativo' : 'ativos'}</span>`
    + (s.parados ? ` <span class="selo">${s.parados} ${s.parados === 1 ? 'parado' : 'parados'}</span>` : '');
  const avisos = [];
  if (s.erro) avisos.push(`<div class="caixa alerta">Não deu para saber quem está logado (${esc(s.erro)}). Abaixo, só as máquinas conectadas.</div>`);
  else if (!s.identifica) avisos.push('<p class="suave ua-nota">Sistema sem login: mostra a máquina conectada (nome na rede e IP), não a pessoa.</p>');
  const corpo = pessoas.length
    ? pessoas.map((p) => linhaPessoa(p, s.identifica && !s.erro)).join('')
    : `<p class="suave ua-nada">${uaBusca ? 'Ninguém encontrado com essa busca.' : 'Ninguém ativo agora.'}</p>`;
  return `<div class="cartao ua-sistema" data-ua-sis="${esc(s.id)}">
    <div class="cartao-topo"><div><h2>${esc(s.nome)}</h2><span class="suave">${esc(s.id)} ${link}</span></div><div class="ua-contagem">${contagem}</div></div>
    ${avisos.join('')}<div class="ua-lista">${corpo}</div>
  </div>`;
}

function desenharSessoes() {
  const d = sessoesDados;
  if (!d) return;
  const logados = d.sistemas.reduce((n, s) => n + s.pessoas.filter((p) => p.ativo && p.login).length, 0);
  const anonimos = d.sistemas.reduce((n, s) => n + s.pessoas.filter((p) => p.ativo && !p.login).length, 0);
  const tile = (rotulo, valor, detalhe, nivel = '') =>
    `<div class="resumo-item ${nivel}"><span class="resumo-rotulo">${rotulo}</span><span class="resumo-valor">${valor}</span><span class="resumo-detalhe">${detalhe}</span></div>`;
  trocarHtml($('#ua-resumo'), [
    tile('Pessoas ativas agora', d.pessoas_ativas, 'estimado por máquina e login', d.pessoas_ativas ? 'info' : ''),
    tile('Sistemas em uso', d.sistemas_com_uso, d.sistemas_com_uso ? esc(d.sistemas.filter((s) => s.ativos).map((s) => s.nome).join(', ')) : 'nenhum agora'),
    tile('Logados', logados, 'com nome e login'),
    tile('Máquinas sem login', anonimos, 'sistemas sem login ou na tela de entrada'),
  ].join(''));

  const visiveis = d.sistemas.filter((s) => {
    if (s.id === sessoesFoco) return true;
    const pessoas = s.pessoas.filter((p) => (uaFiltro === 'todos' || p.ativo) && passaBusca(p));
    return pessoas.length || (uaFiltro === 'todos' && !uaBusca && s.identifica);
  });
  trocarHtml($('#ua-sistemas'), visiveis.length
    ? `<div class="ua-grade">${visiveis.map(cartaoSistema).join('')}</div>`
    : `<div class="cartao ua-vazio"><p><strong>${uaBusca ? 'Ninguém encontrado com essa busca.' : 'Ninguém usando os sistemas agora.'}</strong></p>
        <p class="suave">${uaFiltro === 'ativos' && !uaBusca ? 'Use "Incluir parados" para ver quem usou nos últimos 15 min.' : ''}</p></div>`);
  desenharRodapeSessoes();

  if (sessoesFoco) {
    const el = document.querySelector(`[data-ua-sis="${CSS.escape(sessoesFoco)}"]`);
    sessoesFoco = null;
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      el.classList.add('destaque');
      setTimeout(() => el.classList.remove('destaque'), 1600);
    }
  }
}

function definirFiltroUa(novo) {
  uaFiltro = novo;
  guardar('ua-filtro', novo);
  $$('[data-ua-filtro]').forEach((c) => marcar(c, c.dataset.uaFiltro === novo));
  desenharSessoes();
}

$$('[data-ua-filtro]').forEach((c) => c.addEventListener('click', () => definirFiltroUa(c.dataset.uaFiltro)));
$('#ua-busca').addEventListener('input', (ev) => { uaBusca = ev.target.value.trim().toLowerCase(); desenharSessoes(); });
definirFiltroUa(uaFiltro === 'todos' ? 'todos' : 'ativos');

setInterval(() => { if (!document.hidden && abaAtual === 'usuarios') carregarSessoes(); }, 8000);

// A aba pode ter ficado guardada como a última aberta (painel.js abriu antes deste arquivo carregar).
// Perfil leitura não vê a aba (só o número na visão geral).
if (abaAtual === 'usuarios') {
  if (document.body.classList.contains('perfil-leitura')) abrirAba('sistemas');
  else abrirAbaSessoes();
}
