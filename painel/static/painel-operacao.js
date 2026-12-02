'use strict';
// Aba Operação (alertas por e-mail, backup, relatório semanal, conferência do servidor, auditoria),
// "Minha senha" e "Usuários do painel". Usa api/aviso/confirmar/esc/$/$$/dataHora/numero/trocarHtml do
// painel.js. O servidor confere o perfil de cada ação; o CSS (painel-operacao.css) só esconde botões.

const PERFIL = (document.body.className.match(/perfil-(\w+)/) || [])[1] || 'leitura';
const NIVEL_PERFIL = { leitura: 0, operador: 1, admin: 2 };
const pode = (minimo) => NIVEL_PERFIL[PERFIL] >= NIVEL_PERFIL[minimo];
let operacao = null;

const AVISOS = { problema: 'problema', lembrete: 'lembrete', resolvido: 'resolvido', evento: 'aviso' };
const tamanhoArq = (b) => (b >= 1073741824 ? `${numero(b / 1073741824, 1)} GB` : `${numero(b / 1048576, 1)} MB`);
const verSaida = (t) => (t ? ` <button class="btn pequeno fantasma" data-ver-tarefa="${esc(t.id)}">ver saída</button>` : '');

function abrirAbaOperacao() {
  carregarOperacao();
  if (pode('admin')) carregarAuditoria();
}

async function carregarOperacao() {
  try {
    operacao = await api('/api/operacao');
    desenharOperacao();
  } catch (e) { aviso(e.message, true); }
}

function desenharOperacao() {
  const o = operacao;
  trocarHtml($('#op-alertas'), cartaoAlertas(o));
  trocarHtml($('#op-backup'), cartaoBackup(o));
  // O relatório aberto não pode sumir no redesenho de 10 s.
  if (!$('#op-relatorio [data-rel-aberto]')) trocarHtml($('#op-relatorio'), cartaoRelatorio(o));
  trocarHtml($('#op-servidor'), cartaoServidor(o));
}

function cartaoAlertas(o) {
  const e = o.email;
  const c = o.config_alertas;
  const ligado = c.enviar_email !== false;
  const status = !ligado
    ? '<div class="caixa info"><strong>Envio por e-mail desligado.</strong> Os alertas ficam só na tela. Para ligar: <code>"enviar_email": true</code> na seção <code>alertas</code> do <code>servicos.json</code> (e o SMTP no <code>.env</code> do painel).</div>'
    : e.configurado
    ? `<div class="caixa ok">Enviando para ${e.para.length} endereço(s) da TI (${esc(e.para.join(', '))}) por <code>${esc(e.host)}:${esc(e.porta)}</code>.</div>`
    : `<div class="caixa alerta"><strong>E-mail não configurado.</strong> Falta no <code>.env</code> do painel:
        ${esc([...e.faltando, ...e.invalidos.map((x) => `e-mail inválido ${x}`)].join(', '))}. Os alertas continuam só na tela até lá
        (modelo em <code>painel\\.env.example</code>; depois, "Reiniciar painel").</div>`;
  const ativos = o.alertas.ativos.length
    ? `<ul class="op-lista">${o.alertas.ativos.map((a) => `<li><span class="ponto ${esc(a.nivel)}"></span>
        <div class="op-lista-texto"><strong>${esc(a.titulo)}</strong>
        <span class="suave">desde ${dataHora(a.inicio)} · ${a.notificado ? `${ligado && e.configurado ? 'avisado' : 'registrado'} ${dataHora(a.notificado)}` : 'aguardando a carência'}${a.texto ? ` · ${esc(a.texto)}` : ''}</span></div></li>`).join('')}</ul>`
    : '<p class="suave">✓ Nenhum problema ativo agora.</p>';
  const hist = o.alertas.historico.slice(0, 15);
  const historico = hist.length
    ? `<details class="historico"><summary>Últimos avisos (${hist.length})</summary><table class="tabela"><tbody>
        ${hist.map((h) => `<tr><td>${dataHora(h.quando)}</td><td><span class="selo ${h.aviso === 'resolvido' ? 'ok' : esc(h.nivel || '')}">${esc(AVISOS[h.aviso] || h.aviso)}</span></td>
          <td>${esc(h.titulo)}</td><td>${h.enviado ? '<span class="c-ok" title="enviado">✓</span>' : `<span class="c-alerta" title="${esc(h.erro || '')}">não enviado</span>`}</td></tr>`).join('')}
        </tbody></table></details>` : '';
  const pendente = o.alertas.pendentes ? `<div class="caixa alerta">Falha no envio: ${o.alertas.pendentes} aviso(s) esperando nova tentativa (${dataHora(o.alertas.proxima_tentativa)}).</div>` : '';
  return `<div class="cartao-topo"><div><h2>Alertas</h2><span class="suave">${ligado ? 'o que aparece em "Precisa de atenção", na caixa da TI' : 'histórico do que apareceu em "Precisa de atenção"'}</span></div>
      ${ligado ? `<button class="btn so-operador" data-op="alerta-teste" ${e.configurado ? '' : 'disabled'}>Enviar e-mail de teste</button>` : ''}</div>
    <div class="op-corpo">${status}${pendente}
      <h3 class="op-titulo">Agora</h3>${ativos}${historico}
      <p class="suave op-regras">Sistema fora do ar: aviso depois de ${esc(c.carencia_min)} min (lembrete a cada ${esc(c.lembrete_horas)} h e aviso quando volta) ·
        não voltou depois do reinício · reiniciou ${esc(c.reinicios_24h)}× em 24 h · ${c.erros_no_log ? 'erro novo no log · ' : ''}disco &lt; ${esc(c.disco_min_gb)} GB ·
        memória ≥ ${esc(c.ram_max_pct)}% por ${esc(c.ram_carencia_min)} min · token perto de vencer · backup falhou ou atrasou · atualização, teste ou backup que falhou.
        Ajustes na seção <code>alertas</code> do <code>servicos.json</code>.</p></div>`;
}

function cartaoBackup(o) {
  const b = o.backup;
  const c = b.config;
  const [ultimo] = b.historico;
  const destino = c.destino
    ? `<p>Destino: <code>${esc(c.destino)}</code>${b.credencial ? ' <span class="suave">(com usuário do .env)</span>' : ''} · guarda ${esc(c.manter)} lá e ${esc(c.manter_local)} aqui</p>`
    : '<div class="caixa alerta"><strong>Sem pasta de rede:</strong> o backup fica só neste servidor (não protege se o disco ou a máquina falhar). Configure <code>backup.destino</code> no <code>servicos.json</code>.</div>';
  const teste = (t) => (!t ? '' : t.ok ? `<span class="selo ok" title="${esc(t.arquivos)} arquivo(s), ${esc(t.sqlite_ok)} banco(s) íntegro(s) · ${dataHora(t.quando)}">conferido ✓</span>`
    : `<span class="selo erro" title="${esc((t.erros || []).join('\n'))}">conferência falhou</span>`);
  const ultimoHtml = !ultimo ? '<p class="suave">Nenhum backup feito ainda.</p>'
    : `<div class="caixa ${ultimo.ok ? 'ok' : 'erro'}"><strong>${ultimo.ok ? 'Último backup ok' : 'Último backup falhou'}</strong> — ${dataHora(ultimo.criado)}
        ${ultimo.tamanho ? ` · ${tamanhoArq(ultimo.tamanho)} · ${esc(ultimo.arquivos)} arquivo(s)` : ''} ${teste(ultimo.teste || ultimo.teste_local)}
        ${ultimo.erro ? `<br>${esc(ultimo.erro)}` : ''}${ultimo.avisos && ultimo.avisos.length ? `<br><span class="suave">${esc(ultimo.avisos.length)} aviso(s): ${esc(ultimo.avisos[0])}</span>` : ''}</div>`;
  const linhas = b.historico.slice(0, 10).map((h) => `<tr><td>${dataHora(h.criado)}${h.automatico ? '' : ' <span class="suave">(manual)</span>'}</td>
      <td>${h.ok ? '<span class="c-ok">ok</span>' : '<span class="c-erro">falhou</span>'} ${teste(h.teste || h.teste_local)}</td>
      <td class="num">${h.tamanho ? tamanhoArq(h.tamanho) : '—'}</td>
      <td>${h.ok ? `<button class="btn pequeno so-operador" data-op="backup-testar" data-arquivo="${esc(h.arquivo)}" ${b.tarefa ? 'disabled' : ''}>Conferir</button>` : ''}</td></tr>`).join('');
  return `<div class="cartao-topo"><div><h2>Backup</h2><span class="suave">todo dia às ${esc(c.horario)} · bancos, uploads, .env e dados do painel</span></div>
      <button class="btn primario so-operador" data-op="backup" ${b.tarefa ? 'disabled' : ''}>${b.tarefa ? 'Em andamento…' : 'Fazer backup agora'}</button></div>
    <div class="op-corpo">${b.tarefa ? `<div class="caixa info"><span class="ponto info pulsando em-linha"></span> ${esc(b.tarefa.titulo)}${verSaida(b.tarefa)}</div>` : ''}
      ${destino}${ultimoHtml}
      ${linhas ? `<details class="historico"><summary>Backups anteriores</summary><table class="tabela"><thead><tr><th>Quando</th><th>Resultado</th><th class="num">Tamanho</th><th></th></tr></thead><tbody>${linhas}</tbody></table></details>` : ''}
      <p class="suave op-regras">Cada zip leva um manifesto com o SHA-256 de cada arquivo e é conferido depois de copiado (CRC, SHA-256 e integridade dos bancos SQLite).
        Contém senhas (.env): a pasta de destino precisa ser só da TI. Como restaurar: README do painel-servidor.</p></div>`;
}

function cartaoRelatorio(o) {
  const r = o.relatorio;
  const dias = ['', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo'];
  return `<div class="cartao-topo"><div><h2>Relatório semanal</h2><span class="suave">${r.config.ativo ? `por e-mail toda ${esc(dias[r.config.dia_semana] || '?')} às ${esc(r.config.horario)}` : 'envio automático desligado'}
      ${r.enviado ? ` · último: ${dataHora(r.enviado)}` : ''}</span></div>
      <div class="op-linha"><button class="btn" data-op="relatorio-ver">Ver últimos 7 dias</button>
      <button class="btn so-operador" data-op="relatorio-enviar" ${operacao.email.configurado ? '' : 'disabled'}>Enviar agora</button></div></div>
    <div class="op-corpo" id="op-relatorio-corpo"><p class="suave">Disponibilidade de cada sistema (comparada com a semana anterior), quedas, erros no log, deploys, reinícios do servidor, backups e alertas.</p></div>`;
}

function cartaoServidor(o) {
  const c = o.conferencia;
  const u = c.ultima;
  const sit = !u ? '<p class="suave">Ainda não conferido pelo painel.</p>'
    : `<div class="caixa ${u.status === 'ok' ? 'ok' : ['fila', 'rodando'].includes(u.status) ? 'info' : 'alerta'}">${u.status === 'ok' ? '✓ ' : ''}${esc(u.resultado || (u.status === 'rodando' ? 'Conferindo…' : u.status))}
        <span class="suave"> · ${dataHora(u.criada)}</span>${verSaida(u)}</div>`;
  return `<div class="cartao-topo"><div><h2>Configuração do servidor</h2><span class="suave">permissões, reinício das 05:00, serviços, firewall e disco · confere sozinho toda semana</span></div>
      <button class="btn so-operador" data-op="conferir" ${c.tarefa ? 'disabled' : ''}>${c.tarefa ? 'Conferindo…' : 'Conferir agora'}</button></div>
    <div class="op-corpo">${sit}
      <p class="suave op-regras">O painel só confere. Para corrigir, no servidor, PowerShell como Administrador:<br>
        <code>C:\\Servicos\\infra\\scripts\\configurar-servidor.ps1 -Aplicar</code> (o firewall nunca é ligado pelo script).</p></div>`;
}

// ---------- relatório ----------
const pctRel = (v) => (v == null ? '—' : `${numero(v, 2)}%`);
const classeRel = (v) => (v == null ? '' : v < 99 ? 'ruim' : v < 99.9 ? 'medio' : 'bom');
const minRel = (m) => (!m ? '—' : m >= 60 ? `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}` : `${m} min`);

async function verRelatorio() {
  const corpo = $('#op-relatorio-corpo');
  corpo.innerHTML = '<p class="suave">Gerando…</p>';
  try {
    const r = await api('/api/operacao/relatorio?dias=7');
    const sis = r.sistemas.map((s) => `<tr><td>${esc(s.nome)}${s.critico ? ' <span class="selo alerta">crítico</span>' : ''}</td>
        <td class="num ${classeRel(s.disponibilidade)}">${pctRel(s.disponibilidade)}</td><td class="num suave">${pctRel(s.anterior)}</td>
        <td class="num">${minRel(s.fora_min)}</td><td class="num">${s.reinicios || '—'}</td><td class="num">${s.erros || '—'}</td><td class="num">${s.deploys || '—'}</td></tr>`).join('');
    const m = r.maquina;
    const lista = (titulo, itens) => (itens.length ? `<h4>${titulo}</h4><ul>${itens.join('')}</ul>` : '');
    corpo.innerHTML = `<div class="op-relatorio" data-rel-aberto>
      <p class="suave">${dataHora(r.inicio)} a ${dataHora(r.fim)} · "no ar" = porta e página respondendo; minutos com o painel fora não contam.</p>
      ${sis ? `<table class="tabela"><thead><tr><th>Sistema</th><th class="num">No ar</th><th class="num">Semana anterior</th><th class="num">Fora</th><th class="num">Quedas</th><th class="num">Erros no log</th><th class="num">Deploys</th></tr></thead><tbody>${sis}</tbody></table>`
        : '<p class="suave">Ainda sem dados (a disponibilidade começa a ser gravada com esta versão do painel).</p>'}
      ${m ? `<h4>Servidor</h4><p>CPU média ${numero(m.cpu_media, 1)}% (pico ${numero(m.cpu_pico, 1)}%) · memória média ${numero(m.ram_media, 1)}% (pico ${numero(m.ram_pico, 1)}%)${r.disco_livre_gb != null ? ` · disco livre ${numero(r.disco_livre_gb, 1)} GB` : ''}</p>` : ''}
      ${lista('Reinícios do servidor', r.boots.map((b) => `<li>${dataHora(b.boot)}${b.no_horario ? '' : ' (fora de hora)'}: ${b.voltaram}/${b.total} voltaram${b.nao_voltaram.length ? ` — não voltaram: ${esc(b.nao_voltaram.join(', '))}` : ''}</li>`))}
      ${lista(`Deploys (${r.deploys.length})`, r.deploys.map((d) => `<li>${dataHora(d.quando)} ${esc(d.titulo)}: ${esc(d.status)}${d.voltou ? ' (voltou sozinho)' : ''}${d.por ? ` · ${esc(d.por)}` : ''}</li>`))}
      <h4>Backups</h4><p>${r.backups.ok} de ${r.backups.total} ok${r.backups.falhas.length ? ` · falhas: ${r.backups.falhas.map((f) => dataHora(f.quando)).join(', ')}` : ''}</p>
      ${lista(`Alertas (${r.alertas.total})`, r.alertas.lista.slice(-10).reverse().map((a) => `<li>${dataHora(a.quando)} ${esc(a.titulo)}</li>`))}
      ${Object.keys(r.acoes_por_usuario).length ? `<h4>Ações no painel</h4><p>${Object.entries(r.acoes_por_usuario).map(([u, n]) => `${esc(u)} (${n})`).join(', ')}</p>` : ''}
      <p><button class="btn pequeno" data-op="relatorio-fechar">Fechar relatório</button></p></div>`;
  } catch (e) { corpo.innerHTML = `<p class="erro">${esc(e.message)}</p>`; }
}

// ---------- auditoria ----------
const ACOES_AUDITORIA = {
  login: 'Entrou', login_falhou: 'Login recusado', api_acao_servico: 'Ação em sistema', api_atualizar: 'Atualizar do GitHub',
  api_voltar: 'Voltar versão', api_homologar: 'Testar versão nova', api_publicar: 'Publicar versão testada', api_descartar_teste: 'Descartar teste',
  api_gerar_build: 'Gerar build', api_reiniciar_painel: 'Reiniciar painel', api_usuarios_acao: 'Usuários de sistema',
  api_contas_acao: 'Usuários do painel', api_minha_senha: 'Trocou a própria senha', api_backup_agora: 'Backup manual',
  api_backup_testar: 'Conferir backup', api_alerta_teste: 'E-mail de teste', api_relatorio_enviar: 'Enviar relatório',
  api_conferir_servidor: 'Conferir servidor', api_erros_vistos: '"Já vi" erros', api_verificar: 'Verificar GitHub',
};
const textoAcao = (a) => ACOES_AUDITORIA[a] || (a.startsWith('negado:') ? `Negado: ${ACOES_AUDITORIA[a.slice(7)] || a.slice(7)}` : a.replace(/^api_/, '').replace(/_/g, ' '));

let audTimer = null;
async function carregarAuditoria() {
  const login = $('#aud-login').value;
  const texto = $('#aud-texto').value.trim();
  try {
    const d = await api(`/api/auditoria?limite=300${login ? `&login=${encodeURIComponent(login)}` : ''}${texto ? `&texto=${encodeURIComponent(texto)}` : ''}`);
    const sel = $('#aud-login');
    const atuais = [...sel.options].map((op) => op.value).slice(1).join(',');
    if (atuais !== d.usuarios.join(',')) {
      sel.innerHTML = '<option value="">Todos os usuários</option>' + d.usuarios.map((u) => `<option>${esc(u)}</option>`).join('');
      sel.value = login;
    }
    $('#aud-lista').innerHTML = d.registros.length ? `<table class="tabela"><thead><tr><th>Quando</th><th>Usuário</th><th>Ação</th><th>Detalhe</th><th>Resultado</th><th>IP</th></tr></thead><tbody>
      ${d.registros.map((r) => `<tr><td>${dataHora(r.quando)}</td><td>${esc(r.login || '—')}</td><td>${esc(textoAcao(r.acao))}</td>
        <td class="aud-detalhe">${esc([r.alvo, r.detalhe].filter(Boolean).join(' · '))}</td>
        <td>${r.status == null ? '' : r.status < 400 ? '<span class="c-ok">ok</span>' : `<span class="c-erro">${esc(r.status)}</span>`}</td><td class="suave">${esc(r.ip || '')}</td></tr>`).join('')}
      </tbody></table>` : '<p class="suave">Nada registrado com esse filtro.</p>';
  } catch (e) { $('#aud-lista').innerHTML = `<p class="erro">${esc(e.message)}</p>`; }
}
$('#aud-login').addEventListener('change', carregarAuditoria);
$('#aud-texto').addEventListener('input', () => { clearTimeout(audTimer); audTimer = setTimeout(carregarAuditoria, 300); });

// ---------- ações da aba ----------
async function acaoOperacao(b) {
  const op = b.dataset.op;
  if (op === 'relatorio-ver') { verRelatorio(); return; }
  if (op === 'relatorio-fechar') { trocarHtml($('#op-relatorio'), cartaoRelatorio(operacao)); return; }
  const pedidos = {
    'alerta-teste': ['/api/operacao/alerta-teste', {}, 'Enviar um e-mail de teste para a TI?'],
    backup: ['/api/operacao/backup', {}, 'Fazer um backup agora? Leva alguns minutos e usa disco e rede; os sistemas continuam no ar.'],
    'backup-testar': ['/api/operacao/backup/testar', { arquivo: b.dataset.arquivo }, `Conferir ${b.dataset.arquivo}? (lê o zip inteiro do destino)`],
    'relatorio-enviar': ['/api/operacao/relatorio/enviar', {}, 'Enviar agora o relatório dos últimos 7 dias para a TI?'],
    conferir: ['/api/operacao/conferir-servidor', {}, 'Conferir a configuração do servidor agora? Nada é alterado.'],
  };
  const [rota, corpo, pergunta] = pedidos[op] || [];
  if (!rota) return;
  if (!(await confirmar({ titulo: b.textContent.trim(), corpo: `<p>${esc(pergunta)}</p>`, botao: 'Confirmar' }))) return;
  b.disabled = true;
  try {
    const r = await api(rota, { corpo });
    if (r.tarefa) aviso(`${r.tarefa.titulo}: em andamento (acompanhe na aba Tarefas).`);
    else if (op === 'alerta-teste') aviso(`E-mail de teste enviado para ${r.para} endereço(s).`);
    else aviso('Relatório enviado.');
    carregarOperacao();
  } catch (e) { aviso(e.message, true); b.disabled = false; }
}

document.addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-op]');
  if (b && !b.disabled) acaoOperacao(b);
});

setInterval(() => { if (!document.hidden && abaAtual === 'operacao') carregarOperacao(); }, 10000);

// ---------- minha senha ----------
$('#btn-minha-senha').addEventListener('click', () => {
  fecharMenu();
  $('#senha-form').reset();
  $('#senha-erro').hidden = true;
  $('#senha-dialogo').showModal();
  $('#senha-atual').focus();
});

$('#senha-salvar').addEventListener('click', async (ev) => {
  ev.preventDefault();
  const f = $('#senha-form');
  const erro = (t) => { $('#senha-erro').textContent = t; $('#senha-erro').hidden = false; };
  if (f.elements.nova.value.length < 10) { erro('A nova senha precisa de pelo menos 10 caracteres.'); return; }
  if (f.elements.nova.value !== f.elements.repetir.value) { erro('As senhas não conferem.'); return; }
  try {
    await api('/api/eu/senha', { corpo: { atual: f.elements.atual.value, nova: f.elements.nova.value } });
    f.reset();
    $('#senha-dialogo').close();
    aviso('Senha trocada.');
  } catch (e) { erro(e.message); }
});
$('#senha-dialogo').addEventListener('close', () => $('#senha-form').reset());

// ---------- usuários do painel ----------
const contasTela = { lista: [], modo: null, login: null };
const NOME_PERFIL = { leitura: 'Leitura', operador: 'Operador', admin: 'Administrador' };

$('#btn-usuarios-painel').addEventListener('click', async () => {
  fecharMenu();
  fecharFormConta();
  $('#contas-lista').innerHTML = '<p class="suave">Carregando…</p>';
  $('#contas-dialogo').showModal();
  try { desenharContas((await api('/api/contas')).usuarios); } catch (e) { $('#contas-lista').innerHTML = `<p class="erro">${esc(e.message)}</p>`; }
});

function desenharContas(lista) {
  contasTela.lista = lista;
  const eu = estado && estado.eu ? estado.eu.login : null;
  $('#contas-lista').innerHTML = `<table class="tabela"><thead><tr><th>Login</th><th>Nome</th><th>Perfil</th><th>Situação</th><th>Último acesso</th><th></th></tr></thead><tbody>
    ${lista.map((u) => `<tr><td><code>${esc(u.login)}</code>${u.login === eu ? ' <span class="suave">(você)</span>' : ''}</td><td>${esc(u.nome)}</td>
      <td>${esc(NOME_PERFIL[u.perfil] || u.perfil)}</td>
      <td>${u.ativo ? '<span class="selo ok">ativo</span>' : '<span class="selo erro">desativado</span>'}</td>
      <td class="suave">${u.ultimo_login ? dataHora(u.ultimo_login) : 'nunca'}</td>
      <td class="usuarios-acoes">
        <button type="button" class="btn" data-conta="alterar" data-login="${esc(u.login)}">Editar</button>
        ${u.login === eu ? '' : `<button type="button" class="btn" data-conta="senha" data-login="${esc(u.login)}">Senha</button>
        <button type="button" class="btn" data-conta="${u.ativo ? 'desativar' : 'ativar'}" data-login="${esc(u.login)}">${u.ativo ? 'Desativar' : 'Ativar'}</button>
        <button type="button" class="btn perigo" data-conta="remover" data-login="${esc(u.login)}">Remover</button>`}
      </td></tr>`).join('')}</tbody></table>`;
}

function abrirFormConta(modo, login = null) {
  const u = contasTela.lista.find((x) => x.login === login) || {};
  contasTela.modo = modo;
  contasTela.login = login;
  $('#contas-form-titulo').textContent = { criar: 'Novo usuário', alterar: `Editar ${login}`, senha: `Nova senha de ${login}` }[modo];
  $('#contas-campo-login').hidden = modo !== 'criar';
  $('#contas-campo-nome').hidden = modo === 'senha';
  $('#contas-campo-perfil').hidden = modo === 'senha' || (estado && estado.eu && login === estado.eu.login);
  $('#contas-campo-senha').hidden = modo === 'alterar';
  const f = $('#contas-form');
  f.reset();
  f.elements.nome.value = modo === 'alterar' ? u.nome || '' : '';
  f.elements.perfil.value = modo === 'alterar' ? u.perfil : 'operador';
  $('#contas-form-erro').hidden = true;
  f.hidden = false;
  $('#contas-novo').hidden = true;
  (modo === 'criar' ? f.elements.login : modo === 'alterar' ? f.elements.nome : f.elements.senha).focus();
}

function fecharFormConta() {
  $('#contas-form').hidden = true;
  $('#contas-form').reset();
  $('#contas-novo').hidden = false;
}

$('#contas-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const erro = (t) => { $('#contas-form-erro').textContent = t; $('#contas-form-erro').hidden = false; };
  const modo = contasTela.modo;
  const pedido = { acao: modo, login: modo === 'criar' ? f.elements.login.value.trim().toLowerCase() : contasTela.login };
  if (modo !== 'senha') pedido.nome = f.elements.nome.value.trim();
  if (modo !== 'senha' && !$('#contas-campo-perfil').hidden) pedido.perfil = f.elements.perfil.value;
  if (modo !== 'alterar') {
    if (f.elements.senha.value.length < 10) { erro('A senha precisa de pelo menos 10 caracteres.'); return; }
    if (f.elements.senha.value !== f.elements.repetir.value) { erro('As senhas não conferem.'); return; }
    pedido.senha = f.elements.senha.value;
  }
  try {
    desenharContas((await api('/api/contas', { corpo: pedido })).usuarios);
    fecharFormConta();
    aviso({ criar: `Usuário ${pedido.login} criado.`, alterar: `${pedido.login} alterado.`, senha: `Senha de ${pedido.login} trocada (as sessões dele foram encerradas).` }[modo]);
  } catch (e) { erro(e.message); }
});

$('#contas-dialogo').addEventListener('click', async (ev) => {
  if (ev.target.closest('#contas-novo')) { abrirFormConta('criar'); return; }
  if (ev.target.closest('#contas-cancelar')) { fecharFormConta(); return; }
  const b = ev.target.closest('[data-conta]');
  if (!b) return;
  const { conta: acao, login } = b.dataset;
  if (acao === 'alterar' || acao === 'senha') { abrirFormConta(acao, login); return; }
  if (acao === 'remover' && !(await confirmar({ titulo: `Remover ${login}?`, botao: 'Remover', perigo: true, exigir: login,
    corpo: '<p>O usuário deixa de entrar no painel na hora. O que ele fez continua na auditoria.</p><p class="suave">Para só bloquear, use "Desativar".</p>' }))) return;
  b.disabled = true;
  try {
    desenharContas((await api('/api/contas', { corpo: { acao, login } })).usuarios);
    aviso({ ativar: `${login} ativado.`, desativar: `${login} desativado (saiu do painel).`, remover: `${login} removido.` }[acao]);
  } catch (e) { aviso(e.message, true); b.disabled = false; }
});
$('#contas-dialogo').addEventListener('close', fecharFormConta);

// A aba pode ter ficado guardada como a última aberta (painel.js abriu antes deste arquivo carregar).
if (abaAtual === 'operacao') abrirAbaOperacao();
