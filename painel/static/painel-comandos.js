'use strict';
// Aba Comandos: comandos prontos (comandos.py) e terminal do administrador. Usa api/aviso/esc/$/$$/dataHora/
// trocarHtml (painel.js) e copiarTexto (painel-sql.js).
// O servidor confere perfil, rede e senha; a tela só esconde o que não vale para quem está vendo.

let cmdDados = null;
let cmdTarefa = null; // tarefa mostrada na saída
let cmdSaidaFim = 0;
let cmdGeracao = 0;
let cmdLendo = false;
let cmdReler = false;
let cmdRecentes = [];

const CMD_STATUS = { fila: ['Na fila', 'info'], rodando: ['Rodando', 'info'], ok: ['Concluído', 'ok'],
  erro: ['Erro', 'erro'], interrompida: ['Interrompida', 'alerta'] };

function abrirAbaComandos() {
  carregarComandos();
  carregarRecentes();
}

async function carregarComandos() {
  try {
    const novo = await api('/api/comandos');
    // Redesenhar o catálogo apaga o que foi digitado: só quando ele mudou.
    const mudou = !cmdDados || JSON.stringify(novo.comandos) !== JSON.stringify(cmdDados.comandos);
    cmdDados = novo;
    if (mudou) desenharCatalogo();
    desenharTerminal();
  } catch (e) {
    if (cmdDados) aviso(e.message, true);
    else erroCarga($('#cmd-catalogo'), e, 'comandos', carregarComandos);
  }
}

function campoComando(c, p) {
  const id = `cmd-${c.id}-${p.nome}`;
  let campo;
  if (p.tipo === 'escolha' || p.tipo === 'repo') {
    campo = `<select id="${id}" name="${esc(p.nome)}">${p.opcoes.map((o) => `<option value="${esc(o.valor)}"${o.valor === p.padrao ? ' selected' : ''}>${esc(o.rotulo)}</option>`).join('')}</select>`;
  } else if (p.tipo === 'numero') {
    campo = `<input id="${id}" name="${esc(p.nome)}" type="number" min="${esc(p.min)}" max="${esc(p.max)}" value="${esc(p.padrao ?? '')}" required>`;
  } else if (p.tipo === 'senha') {
    campo = `<input id="${id}" name="${esc(p.nome)}" type="password" autocomplete="new-password" maxlength="200" required>`;
  } else {
    campo = `<input id="${id}" name="${esc(p.nome)}" type="text" maxlength="253" spellcheck="false" autocapitalize="none" required>`;
  }
  return `<label class="cmd-campo" for="${id}"><span>${esc(p.rotulo)}</span>${campo}</label>`;
}

function desenharCatalogo() {
  const grupos = [];
  cmdDados.comandos.forEach((c) => {
    let g = grupos.find((x) => x.nome === c.grupo);
    if (!g) grupos.push(g = { nome: c.grupo, itens: [] });
    g.itens.push(c);
  });
  $('#cmd-catalogo').innerHTML = grupos.map((g) => `<div class="cartao cmd-grupo">
    <div class="cartao-topo"><h2>${esc(g.nome)}</h2>
      <span class="suave">${g.nome === 'Gerar' ? 'o resultado aparece logo abaixo do comando, só na sua tela: não fica em log nem na auditoria'
        : 'roda em segundo plano; a saída aparece no quadro Saída e fica guardada na aba Tarefas'}</span></div>
    ${g.itens.map((c) => `<form class="cmd-item" data-cmd="${esc(c.id)}">
      <div class="cmd-item-texto"><strong>${esc(c.nome)}</strong><span class="suave">${esc(c.descricao)}</span></div>
      <div class="cmd-item-acao">${c.parametros.map((p) => campoComando(c, p)).join('')}
        <button class="btn ${c.instantaneo ? 'primario' : ''}" type="submit">${c.instantaneo ? 'Gerar' : 'Executar'}</button></div>
    </form>`).join('')}</div>`).join('');
}

function desenharTerminal() {
  const t = cmdDados.terminal;
  $('#cmd-raiz').textContent = t.raiz;
  const sel = $('#cmd-terminal-timeout');
  if (!sel.options.length) {
    sel.innerHTML = t.timeouts.map((m) => `<option value="${m}"${m === 2 ? ' selected' : ''}>${m} min</option>`).join('');
  }
  $('#cmd-terminal-texto').maxLength = t.max;
  const box = $('#cmd-terminal-bloqueio');
  box.hidden = !t.bloqueado;
  box.textContent = t.bloqueado || '';
  $$('#cmd-terminal-form textarea, #cmd-terminal-form button, #cmd-terminal-form select').forEach((el) => { el.disabled = !!t.bloqueado; });
}

// ---------- saída ----------
function mostrarStatus(t) {
  const [rot, cls] = CMD_STATUS[t.status] || [t.status, ''];
  const st = $('#cmd-saida-status');
  st.hidden = false;
  st.textContent = rot;
  st.className = `selo ${cls}`;
  $('#cmd-saida-titulo').textContent = t.titulo;
}

function mostrarResultado(html) {
  const box = $('#cmd-resultado');
  box.hidden = !html;
  box.innerHTML = html || '';
}

// Valor gerado (senha etc.): aparece logo abaixo do próprio comando, onde a pessoa clicou. O quadro Saída
// fica para as tarefas (em tela estreita ele está bem mais abaixo, fora da vista).
function limparGerado() {
  $$('#cmd-catalogo .cmd-gerado').forEach((el) => el.remove());
}

function mostrarGerado(r, form) {
  limparGerado();
  const box = document.createElement('div');
  box.className = 'cmd-gerado';
  box.setAttribute('role', 'status');
  box.innerHTML = `<div class="cmd-valor"><code id="cmd-valor">${esc(r.valor)}</code>
      <button class="btn pequeno" type="button" data-cmd-copiar>Copiar</button></div>
    ${r.texto ? `<p class="suave">${esc(r.texto)}</p>` : ''}
    <p class="suave">Não fica guardado em lugar nenhum: copie agora. Sai da tela ao trocar de aba.</p>`;
  form.after(box);
  box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

// Em tela estreita a saída fica embaixo do catálogo: rolar até ela se estiver fora da vista.
function mostrarCartaoSaida() {
  const cartao = $('.cmd-saida-cartao');
  const r = cartao.getBoundingClientRect();
  if (r.top > innerHeight - 120 || r.bottom < 80) cartao.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function acompanhar(t) {
  cmdTarefa = t.id;
  cmdSaidaFim = 0;
  cmdGeracao++;
  mostrarResultado('');
  $('#cmd-saida').hidden = false;
  $('#cmd-saida').textContent = '';
  mostrarStatus(t);
  mostrarCartaoSaida();
  lerSaidaComando();
}

async function lerSaidaComando() {
  if (!cmdTarefa) return;
  if (cmdLendo) { cmdReler = true; return; }
  cmdLendo = true;
  const geracao = cmdGeracao;
  try {
    const d = await api(`/api/tarefas/${encodeURIComponent(cmdTarefa)}/log?desde=${cmdSaidaFim}`);
    if (geracao !== cmdGeracao) return;
    const pre = $('#cmd-saida');
    const noFim = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent += d.texto;
    cmdSaidaFim = d.fim;
    if (noFim) pre.scrollTop = pre.scrollHeight;
    mostrarStatus(d.tarefa);
    const fim = !['fila', 'rodando'].includes(d.tarefa.status);
    mostrarResultado(fim && d.tarefa.resultado && d.tarefa.status !== 'ok'
      ? `<div class="caixa ${(CMD_STATUS[d.tarefa.status] || [])[1] || ''}">${esc(d.tarefa.resultado)}</div>` : '');
    if (fim && cmdRecentes.some((t) => t.id === d.tarefa.id && t.status !== d.tarefa.status)) carregarRecentes();
    leituraOk('cmd-saida');
  } catch (e) { if (geracao === cmdGeracao) avisoLeitura('cmd-saida', e); } finally {
    cmdLendo = false;
    if (cmdReler) { cmdReler = false; lerSaidaComando(); }
  }
}

async function carregarRecentes() {
  try {
    const { tarefas } = await api('/api/tarefas');
    cmdRecentes = tarefas.filter((t) => t.tipo === 'comando' || t.tipo === 'terminal').slice(0, 12);
    const ativas = cmdRecentes.filter((t) => ['fila', 'rodando'].includes(t.status)).length;
    $('#n-comandos').hidden = !ativas;
    $('#n-comandos').textContent = ativas;
    trocarHtml($('#cmd-recentes'), cmdRecentes.length ? cmdRecentes.map((t) => {
      const [rot, cls] = CMD_STATUS[t.status] || [t.status, ''];
      return `<li class="cmd-recente${t.id === cmdTarefa ? ' selecionada' : ''}" data-cmd-tarefa="${esc(t.id)}" tabindex="0" role="button">
        <span class="ponto ${cls}"></span>
        <div class="hist-texto"><strong>${esc(t.titulo)}</strong>
          <span class="hist-resultado">${dataHora(t.criada)} · ${esc((t.meta || {}).por || '')} · ${esc(rot)}</span></div></li>`;
    }).join('') : '<li class="suave">Nenhuma ainda.</li>');
    leituraOk('cmd-recentes');
  } catch (e) { avisoLeitura('cmd-recentes', e); }
}

// ---------- executar ----------
async function executarComando(form) {
  const c = cmdDados.comandos.find((x) => x.id === form.dataset.cmd);
  const parametros = {};
  c.parametros.forEach((p) => { parametros[p.nome] = form.elements[p.nome].value; });
  const botao = form.querySelector('button[type=submit]');
  botao.disabled = true;
  try {
    const r = await api(`/api/comandos/${encodeURIComponent(c.id)}`, { corpo: { parametros } });
    if (r.resultado) {
      mostrarGerado(r.resultado, form);
      c.parametros.filter((p) => p.tipo === 'senha').forEach((p) => { form.elements[p.nome].value = ''; });
    } else {
      acompanhar(r.tarefa);
      carregarRecentes();
    }
  } catch (e) { aviso(e.message, true); } finally { botao.disabled = false; }
}

function pedirSenha(comando) {
  const modal = $('#cmd-senha-modal');
  $('#cmd-senha-previa').textContent = comando;
  $('#cmd-senha').value = '';
  $('#cmd-senha-erro').hidden = true;
  modal.returnValue = '';
  return new Promise((resolve) => {
    modal.addEventListener('close', () => {
      const senha = $('#cmd-senha').value;
      $('#cmd-senha').value = '';
      resolve(modal.returnValue === 'ok' && senha ? senha : null);
    }, { once: true });
    modal.showModal();
    $('#cmd-senha').focus();
  });
}

async function executarTerminal() {
  const comando = $('#cmd-terminal-texto').value.trim();
  if (!comando) { $('#cmd-terminal-texto').focus(); return; }
  const senha = await pedirSenha(comando);
  if (!senha) return;
  try {
    const r = await api('/api/comandos/terminal', { corpo: { comando, senha, timeout: Number($('#cmd-terminal-timeout').value) } });
    acompanhar(r.tarefa);
    carregarRecentes();
  } catch (e) { aviso(e.message, true); }
}

$('#cmd-catalogo').addEventListener('submit', (ev) => {
  const form = ev.target.closest('form[data-cmd]');
  if (!form) return;
  ev.preventDefault();
  executarComando(form);
});
$('#cmd-terminal-form').addEventListener('submit', (ev) => { ev.preventDefault(); executarTerminal(); });
$('#cmd-terminal-texto').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); executarTerminal(); }
});
$('#cmd-recentes').addEventListener('click', (ev) => {
  const li = ev.target.closest('[data-cmd-tarefa]');
  const t = li && cmdRecentes.find((x) => x.id === li.dataset.cmdTarefa);
  if (t) { acompanhar(t); carregarRecentes(); }
});
$('#cmd-recentes').addEventListener('keydown', (ev) => {
  if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.matches('[data-cmd-tarefa]')) { ev.preventDefault(); ev.target.click(); }
});
$('#cmd-catalogo').addEventListener('click', async (ev) => {
  if (!ev.target.closest('[data-cmd-copiar]')) return;
  try { await copiarTexto($('#cmd-valor').textContent); aviso('Copiado.'); } catch (e) { aviso(e.message, true); }
});
// Valor gerado não fica na tela depois de sair da aba.
$$('.aba').forEach((b) => b.addEventListener('click', () => { if (b.dataset.aba !== 'comandos') limparGerado(); }));

setInterval(() => {
  if (document.hidden || abaAtual !== 'comandos') return;
  if (cmdTarefa) lerSaidaComando();
  umaPorVez('cmd-recentes', carregarRecentes);
}, 2500);
if (abaAtual === 'comandos') abrirAbaComandos();
