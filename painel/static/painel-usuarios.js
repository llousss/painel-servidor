'use strict';
// Usuários de um sistema (servicos.json "usuarios"): lista, novo, renomear, trocar senha,
// ativar/desativar e remover. Usa api/aviso/confirmar/esc/$ do painel.js; o diálogo fica fora da
// gaveta do detalhe, que é redesenhada a cada atualização.

const usuariosTela = { id: null, senhaMin: 8, lista: [], modo: null, login: null };

function abrirUsuarios(id) {
  const s = servico(id);
  usuariosTela.id = id;
  // textos de cada sistema vêm do servicos.json ("usuarios": texto, login_rotulo, senha_min)
  const cfg = (s && s.usuarios) || {};
  usuariosTela.senhaMin = cfg.senha_min || 8;
  $('#usuarios-titulo').textContent = `Usuários · ${s ? s.nome : id}`;
  $('#usuarios-texto').textContent = cfg.texto || 'Trocar a senha, desativar ou remover tira a pessoa do sistema na hora.';
  $('#usuarios-login-rotulo').textContent = cfg.login_rotulo || 'Login';
  $('#usuarios-senha-rotulo').textContent = `Senha (mín. ${usuariosTela.senhaMin})`;
  fecharFormUsuario();
  $('#usuarios-erro').hidden = true;
  $('#usuarios-lista').innerHTML = '<p class="suave">Carregando…</p>';
  $('#usuarios-dialogo').showModal();
  carregarUsuarios();
}

async function carregarUsuarios() {
  try {
    desenharUsuarios((await api(`/api/servicos/${encodeURIComponent(usuariosTela.id)}/usuarios`)).usuarios);
  } catch (e) {
    $('#usuarios-lista').innerHTML = `<p class="erro">${esc(e.message)}</p>`;
  }
}

function desenharUsuarios(lista) {
  usuariosTela.lista = lista;
  if (!lista.length) { $('#usuarios-lista').innerHTML = '<p class="suave">Nenhum usuário cadastrado.</p>'; return; }
  const linhas = lista.map((u) => `<tr>
      <td><code>${esc(u.login)}</code></td><td>${esc(u.nome || '')}</td>
      <td>${u.ativo ? '<span class="selo ok">ativo</span>' : '<span class="selo erro">desativado</span>'}</td>
      <td class="suave">${esc((u.criado_em || '').slice(0, 10).split('-').reverse().join('/'))}</td>
      <td class="usuarios-acoes">
        <button type="button" class="btn" data-usuario-acao="alterar" data-login="${esc(u.login)}">Nome</button>
        <button type="button" class="btn" data-usuario-acao="senha" data-login="${esc(u.login)}">Senha</button>
        <button type="button" class="btn" data-usuario-acao="${u.ativo ? 'desativar' : 'ativar'}" data-login="${esc(u.login)}">${u.ativo ? 'Desativar' : 'Ativar'}</button>
        <button type="button" class="btn perigo" data-usuario-acao="remover" data-login="${esc(u.login)}">Remover</button>
      </td></tr>`).join('');
  $('#usuarios-lista').innerHTML = `<table class="tabela"><thead><tr><th>Login</th><th>Nome</th><th>Situação</th><th>Criado</th><th></th></tr></thead>
    <tbody>${linhas}</tbody></table>`;
}

// Formulário único (novo / nome / senha), aberto acima da lista.
function abrirFormUsuario(modo, login = null) {
  const u = usuariosTela.lista.find((x) => x.login === login) || {};
  usuariosTela.modo = modo;
  usuariosTela.login = login;
  const titulos = { criar: 'Novo usuário', alterar: `Nome de ${login}`, senha: `Nova senha de ${login}` };
  $('#usuarios-form-titulo').textContent = titulos[modo];
  $('#usuarios-campo-login').hidden = modo !== 'criar';
  $('#usuarios-campo-nome').hidden = modo === 'senha';
  $('#usuarios-campo-senha').hidden = modo === 'alterar';
  const f = $('#usuarios-form');
  f.reset();
  f.elements.nome.value = modo === 'alterar' ? (u.nome || '') : '';
  $('#usuarios-form-erro').hidden = true;
  f.hidden = false;
  $('#usuarios-novo').hidden = true;
  (modo === 'criar' ? f.elements.login : modo === 'alterar' ? f.elements.nome : f.elements.senha).focus();
}

function fecharFormUsuario() {
  $('#usuarios-form').hidden = true;
  $('#usuarios-form').reset();  // a senha digitada não fica no campo
  $('#usuarios-novo').hidden = false;
}

async function enviarUsuario(pedido) {
  const r = await api(`/api/servicos/${encodeURIComponent(usuariosTela.id)}/usuarios`, { corpo: pedido });
  desenharUsuarios(r.usuarios);
  return r;
}

$('#usuarios-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const erro = (texto) => { $('#usuarios-form-erro').textContent = texto; $('#usuarios-form-erro').hidden = false; };
  const modo = usuariosTela.modo;
  let login = modo === 'criar' ? f.elements.login.value.trim() : usuariosTela.login;
  if (modo !== 'alterar') {
    const min = usuariosTela.senhaMin;
    if (f.elements.senha.value.length < min) { erro(`A senha precisa de pelo menos ${min} caracteres.`); return; }
    if (f.elements.senha.value !== f.elements.repetir.value) { erro('As senhas não conferem.'); return; }
  }
  const pedido = { acao: modo, login };
  if (modo !== 'senha') pedido.nome = f.elements.nome.value.trim();
  if (modo !== 'alterar') pedido.senha = f.elements.senha.value;
  const botao = $('#usuarios-salvar');
  botao.disabled = true;
  try {
    const r = await enviarUsuario(pedido);
    // o sistema normaliza o login (maiúsculo no ERP web, minúsculo na auditoria): mostrar como ficou
    login = (r.usuarios.find((u) => u.login.toLowerCase() === login.toLowerCase()) || { login }).login;
    fecharFormUsuario();
    aviso({ criar: `Usuário ${login} criado.`, alterar: `Nome de ${login} alterado.`,
      senha: `Senha de ${login} trocada (a sessão aberta dele foi encerrada).` }[modo]);
  } catch (e) {
    erro(e.message);
  } finally {
    botao.disabled = false;
  }
});

$('#usuarios-dialogo').addEventListener('click', async (ev) => {
  if (ev.target.closest('#usuarios-novo')) { abrirFormUsuario('criar'); return; }
  if (ev.target.closest('#usuarios-cancelar')) { fecharFormUsuario(); return; }
  const b = ev.target.closest('[data-usuario-acao]');
  if (!b) return;
  const { usuarioAcao: acao, login } = b.dataset;
  if (acao === 'alterar' || acao === 'senha') { abrirFormUsuario(acao, login); return; }
  if (acao === 'remover') {
    const ok = await confirmar({ titulo: `Remover ${login}?`, botao: 'Remover', perigo: true, exigir: login,
      corpo: '<p>O usuário deixa de entrar no sistema na hora. O que ele já fez continua registrado com o login dele.</p>'
        + '<p class="suave">Para só bloquear por um tempo, use "Desativar".</p>' });
    if (!ok) return;
  }
  if (acao === 'desativar') {
    const ok = await confirmar({ titulo: `Desativar ${login}?`, botao: 'Desativar', perigo: true,
      corpo: '<p>A sessão aberta com esse login no sistema é encerrada na hora, e o login fica bloqueado até alguém ativar de novo.</p><p class="suave">Nada é apagado.</p>' });
    if (!ok) return;
  }
  $('#usuarios-erro').hidden = true;
  b.disabled = true;
  try {
    await enviarUsuario({ acao, login });
    aviso({ ativar: `${login} ativado.`, desativar: `${login} desativado (saiu do sistema).`, remover: `${login} removido.` }[acao]);
  } catch (e) {
    // O erro fica no próprio diálogo, perto do botão (o aviso de baixo some sozinho).
    $('#usuarios-erro').textContent = e.message;
    $('#usuarios-erro').hidden = false;
    b.disabled = false;
  }
});

$('#usuarios-dialogo').addEventListener('close', fecharFormUsuario);

// Botão "Usuários" da gaveta do detalhe (montado em desenharDetalhe).
document.addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-usuarios]');
  if (b) abrirUsuarios(b.dataset.usuarios);
});
