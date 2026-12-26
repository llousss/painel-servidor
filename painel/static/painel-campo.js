'use strict';
// Migração de IPs (rede_migracao.py): "modo em campo" no celular (#campo e #campo/<id>) e o card da aba Rede.
// Usa api/aviso/confirmar/esc/$/$$/dataHora/desde/trocarHtml/guardar/lembrar/abaAtual/abrirAba do painel.js,
// pode() do painel-operacao.js. O servidor confere perfil, versão e estado.

let mig = null;
let migErro = null;      // falha da última leitura (Wi-Fi caiu): a tela avisa que os dados podem estar velhos
let migLidoEm = null;
let campoItem = null;    // item aberto no modo em campo (null = lista)
let campoTela = 'mig';   // 'mig' (migração de IPs) ou 'inv' (Cadastrar PCs, painel-inventario.js)
let campoModo = lembrar('campo.modo', 'painel') === 'web' ? 'web' : 'painel';
let campoRedesenhar = false;
let migEditando = null;
const migOcupado = new Set();    // "id:acao" em andamento: o toque duplo não manda de novo
const campoAbertos = new Set();  // <details> que a pessoa abriu (o redesenho não fecha)
const campoFechados = new Set(); // e os que ela fechou (o "Antes de ir a campo" abre sozinho se falta algo)

const MIG_SELO = { pendente: '', andamento: 'alerta', verificado: 'ok', local: 'ok', problema: 'erro' };
const MIG_EVENTO = { criado: 'Criado', editado: 'Editado', checagem: 'Checagem do IP novo', seguiu_ocupado: 'Seguiu com o IP ocupado',
  andamento: 'Em andamento', verificacao: 'Verificação', verificado: 'Verificado', local: 'Conferido no local',
  problema: 'Problema', desfeito: 'Desfeito', extra: 'Checklist', pc: 'PCs' };
const ipT = (n) => [n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join('.');
const octT = (n) => `.${n & 255}`;
const campoAberto = () => document.body.classList.contains('modo-campo');
const migItem = (id) => (mig ? mig.itens.find((x) => x.id === id) : null) || null;
const migConcluido = (i) => i.estado === 'verificado' || i.estado === 'local';
const seloMig = (i) => `<span class="selo ${MIG_SELO[i.estado] || ''}">${esc((mig.estados || {})[i.estado] || i.estado)}</span>`;
const deIp = (i) => (i.ip_antigo == null ? 'DHCP' : `${i.antigo_dhcp ? 'DHCP ' : ''}${octT(i.ip_antigo)}`);
const migHora = (d) => (d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');

function vistoMig(i) {
  const v = i.visto;
  if (!v) return i.mac ? 'ainda não visto pela varredura' : 'não visto pela varredura';
  if (v.pelo === 'varredura') return `${octT(v.ip)} respondeu há ${desde(v.quando)} (MAC não legível daqui)`;
  return `visto em ${octT(v.ip)} há ${desde(v.quando)}${v.pelo === 'ip' ? ' (pelo IP)' : ''}`;
}

// GET/POST com status e corpo do erro (409 traz "confirmar" ou "conflito"); sem rede vira uma mensagem clara.
async function apiMig(caminho, corpo) {
  const init = { headers: cabecalhosApi() }; // painel.js (marca o uso para o tempo ocioso da sessão)
  if (corpo !== undefined) {
    init.method = 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(corpo);
  }
  let resp;
  try {
    resp = await fetch(caminho, init);
  } catch (e) {
    const erro = new Error('Sem conexão com o painel. Confira o Wi-Fi da empresa e tente de novo.');
    erro.semRede = true;
    throw erro;
  }
  if (resp.status === 401) { location.href = '/login'; throw new Error('Sessão expirada'); }
  const dados = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const erro = new Error(dados.erro || `Erro ${resp.status}`);
    erro.status = resp.status;
    erro.dados = dados;
    throw erro;
  }
  return dados;
}

// Cada resposta que grava "mig" ganha um número; uma leitura que começou antes de uma ação terminar é descartada
// (senão traria a versão velha do item e a próxima ação daria conflito).
let migSeq = 0;

async function carregarMig() {
  const n = ++migSeq;
  try {
    const dados = await apiMig('/api/rede/migracoes');
    if (n !== migSeq) return;
    mig = dados;
    migErro = null;
    migLidoEm = new Date();
  } catch (e) {
    if (n !== migSeq) return;
    migErro = e.message;
  }
  desenharMig();
}

function aceitarMig(dados) {
  migSeq++;
  mig = dados;
  migErro = null;
  migLidoEm = new Date();
}

function desenharMig() {
  if (campoAberto()) desenharCampo();
  desenharCartaoMig();
}

// ---------- card da aba Rede (tela grande) ----------
function quemImprime(i) {
  const q = i.quem_imprime || [];
  return q.length ? q.map((p) => `${p.nome}${p.responsavel ? ` (${p.responsavel})` : ''}`).join(', ') : '';
}

function desenharCartaoMig() {
  if (!mig) return;
  const p = mig.progresso;
  apContador('#ap-n-migracao', p.total - p.concluidos, p.problemas ? 'erro' : '');
  $('#rede-mig-sub').textContent = p.total
    ? [`${p.concluidos} de ${p.total} configurados`, p.andamento && `${p.andamento} em andamento`, p.problemas && `${p.problemas} com problema`].filter(Boolean).join(' · ')
    : 'nenhum aparelho para migrar';
  const prep = mig.preparo.filter((x) => x.feito).length;
  const pct = p.total ? Math.round((p.concluidos / p.total) * 100) : 0;
  const linhas = mig.itens.map((i) => `<tr class="rede-linha${i.estado === 'problema' ? ' tem-erro' : i.estado === 'andamento' ? ' tem-alerta' : ''}" data-mig-abrir="${i.id}" tabindex="0">
      <td><strong>${esc(i.nome)}</strong>${i.local ? `<div class="suave rede-sub">${esc(i.local)}</div>` : ''}
        <div class="suave rede-sub">${quemImprime(i) ? `Imprimem aqui: ${esc(quemImprime(i))}` : 'Ninguém marcado no inventário'}</div></td>
      <td class="rede-mono rede-col-ip">${esc(deIp(i))} → <strong>${esc(octT(i.ip_novo))}</strong></td>
      <td>${seloMig(i)}${i.estado === 'andamento' && i.responsavel ? `<div class="suave rede-sub">com ${esc(i.responsavel)}</div>` : ''}</td>
      <td class="rede-col-mac rede-mono">${esc(i.mac || '—')}</td>
      <td class="rede-col-visto suave">${esc(vistoMig(i))}</td>
      <td class="rede-col-acao"><button class="btn pequeno fantasma so-admin" data-mig-editar="${i.id}">Editar</button></td></tr>`).join('');
  trocarHtml($('#rede-mig-corpo'), `<div class="mig-cartao-topo">
      <div class="mig-barra" role="progressbar" aria-valuemin="0" aria-valuemax="${p.total}" aria-valuenow="${p.concluidos}" aria-label="Configurados"><span data-pct="${pct}"></span></div>
      <a class="btn pequeno fantasma" href="#campo">Antes de ir a campo: ${prep} de ${mig.preparo.length}</a></div>
    ${mig.itens.length ? `<div class="rede-tabela-rolagem"><table class="tabela rede-tabela"><thead><tr><th>Aparelho</th><th>IP</th><th>Estado</th>
      <th class="rede-col-mac">MAC</th><th class="rede-col-visto">Última vez visto</th><th></th></tr></thead><tbody>${linhas}</tbody></table></div>`
    : '<p class="vazio">Nenhum aparelho para migrar. Use "+ Item".</p>'}`);
  $$('#rede-mig-corpo [data-pct]').forEach((el) => { el.style.width = `${el.dataset.pct}%`; });
}

// ---------- modo em campo ----------
function desenharCampo() {
  if (campoTela === 'inv') return; // "Cadastrar PCs" desenha a própria tela (painel-inventario.js)
  const corpo = $('#campo-corpo');
  const foco = document.activeElement;
  if (corpo.contains(foco) && foco.matches('input:not([type=checkbox]):not([type=radio]), textarea')) {
    campoRedesenhar = true; // não apaga o que a pessoa está digitando; redesenha ao sair do campo
    return;
  }
  campoRedesenhar = false;
  if (!mig) {
    trocarHtml(corpo, migErro
      ? `${topoCampo(false)}<div class="caixa erro">Não deu para carregar: ${esc(migErro)}</div><button class="btn campo-btn" data-campo="recarregar">Tentar de novo</button>`
      : `${topoCampo(false)}<p class="suave">Carregando…</p>`);
    return;
  }
  let i = campoItem != null ? migItem(campoItem) : null;
  if (campoItem != null && !i) { // removido por alguém: volta para a lista
    campoItem = null;
    history.replaceState(null, '', '#campo');
    i = null;
  }
  trocarHtml(corpo, i ? htmlItemCampo(i) : htmlListaCampo());
  $$('#campo-corpo [data-pct]').forEach((el) => { el.style.width = `${el.dataset.pct}%`; });
}

// Abas do modo em campo: Migração de IPs e Cadastrar PCs (inventário).
function abasCampo(atual) {
  return `<strong class="campo-titulo">Modo em campo</strong><nav class="campo-abas" aria-label="Modo em campo">
    <a class="chip${atual === 'mig' ? ' ativo' : ''}" href="#campo"${atual === 'mig' ? ' aria-current="page"' : ''}>Migração de IPs</a>
    <a class="chip${atual === 'inv' ? ' ativo' : ''}" href="#campo/pcs"${atual === 'inv' ? ' aria-current="page"' : ''}>Cadastrar PCs</a></nav>`;
}

function topoCampo(voltar) {
  return `<div class="campo-topo">${voltar ? '<button class="btn campo-voltar" data-campo="lista">← Lista</button>' : abasCampo('mig')}
    <button class="btn pequeno fantasma" data-campo="sair">Painel completo</button></div>
    ${migErro && mig ? `<div class="caixa alerta campo-offline" role="status">${esc(migErro)} Dados de ${esc(migHora(migLidoEm))}.</div>` : ''}`;
}

function detalhes(chave, aberto, resumo, conteudo, classe = 'campo-det') {
  const abrir = campoAbertos.has(chave) || (aberto && !campoFechados.has(chave));
  return `<details class="${classe}" data-det="${esc(chave)}"${abrir ? ' open' : ''}><summary>${resumo}</summary>${conteudo}</details>`;
}

function htmlListaCampo() {
  const p = mig.progresso;
  const pct = p.total ? Math.round((p.concluidos / p.total) * 100) : 0;
  const feitos = mig.preparo.filter((x) => x.feito).length;
  const prep = mig.preparo.map((x) => `<li>
      <label class="campo-check-linha"><input type="checkbox" data-campo-preparo="${esc(x.id)}"${x.feito ? ' checked' : ''}${pode('operador') ? '' : ' disabled'}>
        <span><strong>${esc(x.titulo)}</strong><span class="suave">${esc(x.texto)}</span>
        ${x.sinal ? `<span class="campo-sinal ${x.sinal.n ? 'c-alerta' : 'c-ok'}">${esc(x.sinal.texto)}</span>` : ''}
        ${x.feito ? `<span class="c-ok">✓ ${esc(x.por || '')} · ${esc(dataHora(x.em))}${x.obs ? ` · ${esc(x.obs)}` : ''}</span>` : ''}</span></label></li>`).join('');
  const itens = mig.itens.map((i) => {
    let linha = '';
    if (i.estado === 'andamento') linha = `com ${i.responsavel || '?'} desde ${dataHora(i.iniciado_em)}`;
    else if (i.estado === 'problema') linha = i.problema;
    else if (migConcluido(i)) linha = i.pcs.length ? `PCs: ${i.pcs.filter((x) => x.feito).length} de ${i.pcs.length} reinstalados` : 'PCs: nenhum anotado ainda';
    return `<li><button class="campo-item est-${esc(i.estado)}" data-campo-abrir="${i.id}">
        <span class="campo-item-topo"><strong>${esc(i.nome)}</strong>${seloMig(i)}</span>
        <span class="campo-item-ip rede-mono">${esc(deIp(i))} → ${esc(octT(i.ip_novo))}</span>
        <span class="suave">${esc([i.local, i.mac ? `MAC …${i.mac.slice(-5)}` : 'MAC a anotar', vistoMig(i)].filter(Boolean).join(' · '))}</span>
        ${linha ? `<span class="campo-item-linha">${esc(linha)}</span>` : ''}</button></li>`;
  }).join('');
  return `${topoCampo(false)}
    <div class="campo-progresso">
      <div><strong class="campo-progresso-num">${p.concluidos} de ${p.total}</strong> configurados</div>
      <div class="campo-barra" role="progressbar" aria-valuemin="0" aria-valuemax="${p.total}" aria-valuenow="${p.concluidos}" aria-label="Configurados"><span data-pct="${pct}"></span></div>
      <div class="suave">${esc([p.andamento && `${p.andamento} em andamento`, p.problemas && `${p.problemas} com problema`].filter(Boolean).join(' · ') || ' ')}</div>
    </div>
    ${detalhes('preparo', feitos < mig.preparo.length, `Antes de ir a campo <span class="selo ${feitos === mig.preparo.length ? 'ok' : 'alerta'}">${feitos} de ${mig.preparo.length}</span>`,
      `<ul class="campo-checklist">${prep}</ul><p class="suave">Não bloqueia a migração; sem isso, o IP novo pode voltar a dar conflito e o servidor confirma menos aparelhos sozinho.</p>`, 'campo-det campo-preparo')}
    ${itens ? `<ul class="campo-itens">${itens}</ul>` : '<p class="vazio">Nenhum aparelho para migrar.</p>'}
    <p class="campo-rodape suave">Atualizado às ${esc(migHora(migLidoEm))}. Toda ação fica na auditoria com o seu login.</p>`;
}

function htmlChecagem(i) {
  const c = i.checagem;
  if (!c) return '';
  const cls = { livre: 'ok', proprio: 'info', ocupado: 'alerta', recente: 'alerta' }[c.situacao] || 'info';
  const titulo = { livre: `${octT(i.ip_novo)} livre agora`, proprio: 'O aparelho já está no IP novo', ocupado: `${octT(i.ip_novo)} ocupado`, recente: `${octT(i.ip_novo)} usado há pouco` }[c.situacao] || 'Checagem';
  return `<div class="caixa ${cls} campo-resultado"><strong>${esc(titulo)}</strong><p>${esc(c.texto)}</p><span class="suave">checado ${esc(dataHora(c.quando))}</span></div>`;
}

function htmlVerificacao(i) {
  const v = i.verificacao;
  if (!v) return '';
  const cls = { confirmado: 'ok', outro: 'erro', mac_novo: 'info' }[v.classe] || 'neutra';
  const titulo = { confirmado: '✓ Confirmado pelo servidor', outro: 'Outro aparelho no IP novo', mac_novo: 'Respondeu: confira o MAC' }[v.classe]
    || (v.ainda_antigo ? `Ainda responde no IP antigo (${octT(i.ip_antigo)})` : 'Não deu para confirmar daqui');
  return `<div class="caixa ${cls} campo-resultado" role="status"><strong>${esc(titulo)}</strong><p>${esc(v.texto)}</p><span class="suave">${esc(v.por || '')} · ${esc(dataHora(v.quando))}</span></div>`;
}

function botaoMig(i, acao, texto, classe = '', ocupadoTexto = 'Aguarde…') {
  const busy = migOcupado.has(`${i.id}:${acao}`);
  return `<button class="btn campo-btn ${classe}${busy ? ' carregando' : ''}" data-mig-acao="${acao}" data-id="${i.id}"${busy ? ' disabled' : ''}>${esc(busy ? ocupadoTexto : texto)}</button>`;
}

function htmlItemCampo(i) {
  const ipN = ipT(i.ip_novo);
  const ipA = i.ip_antigo != null ? ipT(i.ip_antigo) : null;
  const verificando = `Consultando ${octT(i.ip_novo)}… (até 15 s)`;
  const op = pode('operador');
  const v = i.verificacao || {};
  const inconclusivo = ['sem_resposta', 'sem_mac'].includes(v.classe);
  const valores = [['IP', ipN], ['Máscara', mig.valores.mascara], ['Gateway', mig.valores.gateway], ['DNS', mig.valores.dns]]
    .map(([r, x]) => `<div class="campo-valor"><span class="campo-valor-rotulo">${r}</span><span class="campo-valor-num rede-mono">${esc(x)}</span>
      <button class="btn campo-copiar" data-copiar="${esc(x)}" aria-label="Copiar ${r.toLowerCase()} ${esc(x)}">Copiar</button></div>`).join('');
  const extras = i.extras_lista.length ? `<h3>No aparelho também</h3><ul class="campo-checklist">${i.extras_lista.map((x) => {
    const f = i.extras[x.id] || {};
    return `<li><label class="campo-check-linha"><input type="checkbox" data-mig-extra="${esc(x.id)}" data-id="${i.id}"${f.feito ? ' checked' : ''}${op ? '' : ' disabled'}>
      <span>${esc(x.texto)}${f.feito ? `<span class="c-ok">✓ ${esc(f.por || '')} · ${esc(dataHora(f.em))}</span>` : ''}</span></label></li>`;
  }).join('')}</ul>` : '';
  const links = `<div class="campo-links">${ipA ? `<a class="btn campo-btn" href="http://${esc(ipA)}/" target="_blank" rel="noopener noreferrer">Abrir a página atual (${esc(octT(i.ip_antigo))})</a>` : ''}
    <a class="btn campo-btn" href="http://${esc(ipN)}/" target="_blank" rel="noopener noreferrer">Abrir a página nova (${esc(octT(i.ip_novo))})</a></div>`;
  const pcs = `<ul class="campo-checklist">${i.pcs.map((p) => `<li class="campo-pc"><label class="campo-check-linha"><input type="checkbox" data-pc-feito="${esc(p.id)}" data-id="${i.id}"${p.feito ? ' checked' : ''}${op ? '' : ' disabled'}>
      <span><strong>${esc(p.nome)}</strong>${p.feito ? `<span class="c-ok">✓ ${esc(p.por || '')} · ${esc(dataHora(p.em))}</span>` : '<span class="suave">falta reinstalar</span>'}</span></label>
      <button class="btn pequeno fantasma so-operador" data-pc-remover="${esc(p.id)}" data-id="${i.id}" aria-label="Tirar ${esc(p.nome)} da lista">Tirar</button></li>`).join('')}</ul>
    <form class="campo-pc-form so-operador" data-mig-pc-form="${i.id}"><input name="nome" maxlength="60" placeholder="Nome do PC (ex.: MARINA-FINANCEIRO)" aria-label="Nome do PC" autocomplete="off">
      <button class="btn">Adicionar</button></form>
    <button class="btn campo-btn" data-campo="script" data-id="${i.id}">Script PowerShell para os PCs</button>`;

  let meio = '';
  if (i.estado === 'pendente' || i.estado === 'problema') {
    meio = `${i.estado === 'problema' ? `<div class="caixa erro campo-resultado"><strong>Com problema</strong><p>${esc(i.problema)}</p></div>` : ''}
      <section class="campo-bloco"><h2>1. Antes de mexer no aparelho</h2>
        <p>O servidor confere se o <strong class="rede-mono">${esc(ipN)}</strong> está livre agora (ping, ARP e histórico de 30 dias). Se estiver ocupado, mostra quem está nele.</p>
        ${htmlChecagem(i)}
        ${botaoMig(i, 'comecar', `Começar: checar ${octT(i.ip_novo)} e ver o passo a passo`, 'primario so-operador', `Checando ${octT(i.ip_novo)}…`)}
        ${htmlVerificacao(i)}
        <p class="suave campo-ja">Já trocou o IP? ${botaoMig(i, 'verificar', 'Verificar agora', 'so-operador', verificando)}</p>
      </section>`;
  } else if (i.estado === 'andamento') {
    meio = `${htmlChecagem(i)}
      <section class="campo-bloco"><h2>2. Trocar o IP no aparelho</h2>
        <div class="campo-modo" role="group" aria-label="Onde trocar o IP">
          <button class="chip${campoModo === 'painel' ? ' ativo' : ''}" data-campo-modo="painel" aria-pressed="${campoModo === 'painel'}">Painel do aparelho</button>
          <button class="chip${campoModo === 'web' ? ' ativo' : ''}" data-campo-modo="web" aria-pressed="${campoModo === 'web'}">Página web</button>
        </div>
        <ol class="campo-passos">${(i.passos[campoModo] || []).map((x) => `<li>${esc(x)}</li>`).join('')}</ol>
        <div class="campo-valores">${valores}</div>
        ${i.nota ? `<p class="suave">${esc(i.nota)}</p>` : ''}
        <div class="caixa alerta">${esc(i.aviso)}</div>
        ${links}
        ${extras}
      </section>
      <section class="campo-bloco"><h2>3. Conferir</h2>
        ${htmlVerificacao(i)}
        ${botaoMig(i, 'verificar', v.classe ? 'Verificar de novo' : 'Salvei no aparelho: verificar', `${v.classe ? '' : 'primario '}so-operador`, verificando)}
        ${v.classe === 'mac_novo' && !i.mac ? '<button class="btn campo-btn primario so-operador" data-campo="gravar-mac" data-id="' + i.id + '">É este aparelho: gravar o MAC</button>' : ''}
        ${inconclusivo || v.classe === 'mac_novo' ? `<button class="btn campo-btn${inconclusivo ? ' primario' : ''} so-operador" data-campo="local" data-id="${i.id}">Conferi no local</button>` : ''}
        ${!i.mac ? `<p class="suave">MAC ainda não anotado. ${esc(i.mac_onde)}</p>` : ''}
      </section>`;
  } else {
    meio = `<div class="caixa ok campo-resultado"><strong>✓ ${esc(mig.estados[i.estado])}</strong>
        <p>${esc((mig.como_concluiu || {})[i.concluido_como] || '')} · ${esc(i.concluido_por || '')} · ${esc(dataHora(i.concluido_em))}</p>
        ${i.motivo ? `<p class="suave">${esc(i.motivo)}</p>` : ''}
        ${i.estado === 'local' ? '<p class="suave">Quando a varredura achar o MAC no IP novo, vira "verificado" sozinho.</p>' : ''}</div>
      ${i.estado === 'local' ? botaoMig(i, 'verificar', 'Verificar pelo servidor agora', 'so-operador', verificando) : ''}
      ${extras ? `<section class="campo-bloco">${extras}</section>` : ''}`;
  }
  return `${topoCampo(true)}
    <div class="campo-cabeca"><h1 class="campo-nome">${esc(i.nome)}</h1>${seloMig(i)}</div>
    <div class="campo-ips rede-mono">${esc(ipA ? `${i.antigo_dhcp ? 'DHCP ' : ''}${ipA}` : 'DHCP')} → <strong>${esc(ipN)}</strong></div>
    <dl class="campo-dl">
      <dt>Local</dt><dd>${i.local ? esc(i.local) : '<span class="suave">não informado</span>'}</dd>
      <dt>Modelo</dt><dd>${esc(i.modelo_nome)}</dd>
      <dt>MAC</dt><dd>${i.mac ? `<span class="rede-mono">${esc(i.mac)}</span>` : '<span class="c-alerta">a anotar</span>'}</dd>
      <dt>Visto</dt><dd>${esc(vistoMig(i))}</dd>
      ${i.estado === 'andamento' && i.responsavel ? `<dt>Com</dt><dd>${esc(i.responsavel)} desde ${esc(dataHora(i.iniciado_em))}</dd>` : ''}
    </dl>
    ${meio}
    ${i.estado === 'andamento' ? `<button class="btn campo-btn perigo-texto so-operador" data-campo="problema" data-id="${i.id}">Deu problema</button>` : ''}
    <section class="campo-bloco"><h2>Quem imprime aqui</h2>
      ${(i.quem_imprime || []).length ? `<ul class="campo-checklist">${i.quem_imprime.map((p) => `<li><strong>${esc(p.nome)}</strong>${p.responsavel ? ` · ${esc(p.responsavel)}` : ''}${p.sala ? ` <span class="suave">· ${esc(p.sala)}</span>` : ''}</li>`).join('')}</ul>`
        : `<p class="suave">Nenhum PC marcado no inventário${i.impressora_inventario == null ? ' (a impressora ainda não está no inventário)' : ''}.</p>`}
      <a class="btn campo-btn" href="#campo/pcs">Cadastrar PCs</a></section>
    ${detalhes(`pcs-${i.id}`, migConcluido(i), `Depois: PCs${i.pcs.length ? ` (${i.pcs.filter((x) => x.feito).length} de ${i.pcs.length})` : ''}`, `<p>${esc(i.pcs_texto)}</p>${pcs}`)}
    ${detalhes(`desfazer-${i.id}`, false, 'Como desfazer', `<p>${esc(i.desfazer)}</p>
      <p class="suave">IP antigo guardado: <span class="rede-mono">${esc(ipA || 'DHCP')}</span></p>
      ${i.estado !== 'pendente' ? `<button class="btn campo-btn so-operador" data-campo="desfazer" data-id="${i.id}">Voltei o IP no aparelho (desfazer)</button>` : ''}`)}
    ${detalhes(`hist-${i.id}`, false, `Histórico (${i.eventos.length})`, i.eventos.length
      ? `<ul class="campo-eventos">${i.eventos.map((e) => `<li><span class="suave">${esc(dataHora(e.quando))} · ${esc(e.por || '')}</span>
        <strong>${esc(MIG_EVENTO[e.evento] || e.evento)}</strong>${e.texto ? `<span>${esc(e.texto)}</span>` : ''}</li>`).join('')}</ul>`
      : '<p class="suave">Nada ainda.</p>')}`;
}

// ---------- ações ----------
async function executarMig(id, acao, extra = {}) {
  const chave = `${id}:${acao}`;
  const item = migItem(id);
  if (!item || migOcupado.has(chave)) return null;
  migOcupado.add(chave);
  desenharMig();
  let confirmarErro = null;
  let resultado = null;
  try {
    resultado = await apiMig(`/api/rede/migracoes/${id}`, { acao, versao: item.versao, ...extra });
    aceitarMig(resultado);
    // checar/começar/verificar: o resultado aparece na própria tela, sem aviso por cima
    if (resultado.mensagem && !['extra', 'pc', 'checar', 'comecar', 'verificar'].includes(acao)) aviso(resultado.mensagem);
  } catch (e) {
    if (e.status === 409 && e.dados && e.dados.confirmar) confirmarErro = e;
    else {
      aviso(e.message, true);
      if (e.status === 409 || e.status === 400) carregarMig(); // outra pessoa mexeu: mostra o estado atual
    }
  } finally {
    migOcupado.delete(chave);
    desenharMig();
  }
  const depois = migItem(id);
  // mudou de estado (ex.: concluído): o resultado fica no topo da tela
  if (resultado && depois && depois.estado !== item.estado && campoAberto() && campoItem === id) window.scrollTo(0, 0);
  if (confirmarErro) {
    carregarMig(); // a checagem fica gravada no item mesmo sem seguir
    return confirmarMig(id, acao, extra, confirmarErro);
  }
  return resultado;
}

async function confirmarMig(id, acao, extra, e) {
  const c = e.dados.confirmar;
  if (c.tipo === 'assumir') {
    const ok = await confirmar({ titulo: e.message, botao: 'Assumir',
      corpo: '<p>A troca de responsável fica no histórico do item e na auditoria.</p>' });
    return ok ? executarMig(id, acao, { ...extra, assumir: true }) : null;
  }
  if (c.tipo === 'ocupado') {
    const hist = ((c.checagem || {}).historico || []).map((h) => `<li><span class="rede-mono">${esc(h.mac)}</span>${h.nome ? ` ${esc(h.nome)}` : ''} <span class="suave">${esc(dataHora(h.ultimo))}</span></li>`).join('');
    const f = await formulario({
      titulo: `${c.ip} não está livre`,
      html: `<div class="caixa alerta">${esc(e.message)}</div>${hist ? `<p>Usaram este IP:</p><ul>${hist}</ul>` : ''}
        <p>Para seguir mesmo assim, digite <strong class="rede-mono">${esc(c.ip)}</strong> e o motivo. Fica na auditoria.</p>
        <label>IP novo<input name="confirmacao" inputmode="decimal" autocomplete="off" required class="rede-mono"></label>
        <label>Motivo<textarea name="motivo" rows="2" maxlength="300" required placeholder="ex.: é o celular de um visitante, que já saiu"></textarea></label>`,
      botao: 'Seguir mesmo assim', perigo: true,
      validar: (d) => ((d.confirmacao || '').trim() !== c.ip ? `Digite exatamente ${c.ip}.`
        : (d.motivo || '').trim().length < 5 ? 'Explique o motivo em poucas palavras.' : null),
    });
    return f ? executarMig(id, acao, { ...extra, forcar: true, confirmacao: f.confirmacao.trim(), motivo: f.motivo.trim() }) : null;
  }
  aviso(e.message, true);
  return null;
}

// Diálogo de formulário (#campo-dialogo). Resolve com os campos, ou null se cancelou.
function formulario({ titulo, html, botao = 'OK', perigo = false, validar = null }) {
  const dlg = $('#campo-dialogo');
  const form = $('#campo-dialogo-form');
  $('#campo-dialogo-titulo').textContent = titulo;
  $('#campo-dialogo-corpo').innerHTML = html;
  $('#campo-dialogo-erro').hidden = true;
  const ok = $('#campo-dialogo-ok');
  ok.textContent = botao;
  ok.className = perigo ? 'btn primario perigo-solido' : 'btn primario';
  return new Promise((resolve) => {
    const aoEnviar = (ev) => {
      if (ev.submitter && ev.submitter.value !== 'ok') return;
      const vazio = [...form.querySelectorAll('[required]')].find((c) => !String(c.value || '').trim());
      const dados = Object.fromEntries(new FormData(form));
      const msg = vazio ? 'Preencha os campos obrigatórios.' : (validar && validar(dados));
      if (msg) {
        ev.preventDefault();
        $('#campo-dialogo-erro').textContent = msg;
        $('#campo-dialogo-erro').hidden = false;
        (vazio || form.querySelector('#campo-dialogo-corpo input, #campo-dialogo-corpo textarea') || ok).focus();
      }
    };
    form.addEventListener('submit', aoEnviar);
    dlg.addEventListener('close', () => {
      form.removeEventListener('submit', aoEnviar);
      resolve(dlg.returnValue === 'ok' ? Object.fromEntries(new FormData(form)) : null);
    }, { once: true });
    dlg.returnValue = '';
    dlg.showModal();
    const primeiro = form.querySelector('#campo-dialogo-corpo input:not([type=radio]), #campo-dialogo-corpo textarea');
    (primeiro || ok).focus();
  });
}

async function conferirLocal(i) {
  const v = i.verificacao || {};
  const sugestao = ['sem_resposta', 'sem_mac'].includes(v.classe) ? 'O servidor não alcança o aparelho (ponte de rede no meio).' : '';
  const opcoes = mig.como_local.map(({ id: k, texto: t }, n) => `<label class="check campo-opcao"><input type="radio" name="como" value="${esc(k)}"${n === 0 ? ' checked' : ''}> ${esc(t)}</label>`).join('');
  const mac = i.mac
    ? `<label>4 últimos dígitos do MAC, como aparecem no aparelho<input name="mac4" class="rede-mono campo-input-grande" maxlength="5" autocapitalize="none" spellcheck="false" autocomplete="off" placeholder="ex.: 0a01" required></label>`
    : '<label>MAC do aparelho (se conseguir ver)<input name="mac" class="rede-mono" maxlength="17" autocapitalize="none" spellcheck="false" autocomplete="off" placeholder="ex.: 30:8d:99:aa:0a:01"></label>';
  const f = await formulario({
    titulo: `Conferi no local: ${i.nome}`,
    html: `<p>Para quando o servidor não consegue confirmar sozinho. Fica registrado com o seu login e o motivo.</p>
      <fieldset class="campo-opcoes"><legend>Como você conferiu</legend>${opcoes}</fieldset>
      ${mac}<p class="suave">${esc(i.mac_onde)}</p>
      <label>Motivo<textarea name="motivo" rows="2" maxlength="300" required>${esc(sugestao)}</textarea></label>`,
    botao: 'Marcar como conferido',
    validar: (d) => ((d.motivo || '').trim().length < 5 ? 'Explique o motivo em poucas palavras.'
      : i.mac && (d.mac4 || '').replace(/[^0-9a-f]/gi, '').length !== 4 ? 'Digite os 4 últimos dígitos do MAC (ex.: 0a01).'
        : i.mac && !i.mac.replace(/:/g, '').endsWith((d.mac4 || '').replace(/[^0-9a-f]/gi, '').toLowerCase())
          ? 'Os 4 últimos dígitos não batem com o MAC cadastrado. Confira se é o aparelho certo.' : null),
  });
  if (f) executarMig(i.id, 'conferir_local', { como: f.como, motivo: f.motivo.trim(), mac4: f.mac4 || '', mac: f.mac || '' });
}

async function gravarMacMig(i) {
  const mac = ((i.verificacao || {}).novo || {}).mac || '';
  const ok = await confirmar({ titulo: `Gravar o MAC ${mac} como de ${i.nome}?`, botao: 'Gravar e concluir',
    corpo: `<p>Confira no aparelho (${esc(i.mac_onde)}) se o MAC é este. O item fica como verificado pelo servidor.</p>` });
  if (ok) executarMig(i.id, 'gravar_mac');
}

async function problemaMig(i) {
  const f = await formulario({ titulo: `Deu problema: ${i.nome}`, botao: 'Anotar problema',
    html: '<label>O que aconteceu<textarea name="texto" rows="3" maxlength="300" required placeholder="ex.: o visor não aceita o gateway"></textarea></label><p class="suave">O item fica "com problema" até alguém começar de novo.</p>' });
  if (f) executarMig(i.id, 'problema', { texto: f.texto.trim() });
}

async function desfazerMig(i) {
  const f = await formulario({ titulo: `Desfazer: ${i.nome}`, botao: 'Desfazer', perigo: true,
    html: `<p>${esc(i.desfazer)}</p><p>Use depois de voltar o IP no aparelho. O item volta para "pendente" e o IP novo volta a ficar "a configurar".</p>
      <label>Motivo (opcional)<textarea name="motivo" rows="2" maxlength="300"></textarea></label>` });
  if (f) executarMig(i.id, 'desfazer', { motivo: (f.motivo || '').trim() });
}

async function abrirScriptMig(id) {
  $('#mig-ps-texto').textContent = 'Gerando…';
  $('#mig-ps-dialogo').showModal();
  try {
    $('#mig-ps-texto').textContent = (await apiMig(`/api/rede/migracoes/${id}/powershell`)).texto;
  } catch (e) { $('#mig-ps-texto').textContent = e.message; }
}

async function marcarPreparo(chave, feito, caixa) {
  let obs = '';
  if (feito && chave === 'ponte') {
    const f = await formulario({ titulo: 'Cabos da ponte de rede', botao: 'Marcar como conferido',
      html: '<label>O que você encontrou (opcional)<textarea name="obs" rows="3" maxlength="300" placeholder="ex.: 2 cabos: WAN do roteador e switch do 1º andar (passei para o roteador)"></textarea></label>' });
    if (!f) { caixa.checked = false; return; }
    obs = (f.obs || '').trim();
  }
  caixa.disabled = true;
  try {
    aceitarMig(await apiMig('/api/rede/migracoes/preparo', { item: chave, feito, obs }));
  } catch (e) { aviso(e.message, true); caixa.checked = !feito; }
  finally { caixa.disabled = false; desenharMig(); }
}

// Copiar: no http:// da rede local o celular não libera a área de transferência moderna; cai no método antigo.
async function migCopiar(texto) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(texto);
      aviso(`Copiado: ${texto}`);
      return;
    }
  } catch (e) { /* tenta o método antigo */ }
  const ta = document.createElement('textarea');
  ta.value = texto;
  ta.setAttribute('readonly', '');
  ta.className = 'campo-copia-oculta';
  document.body.appendChild(ta);
  ta.select();
  ta.setSelectionRange(0, texto.length);
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  ta.remove();
  aviso(ok ? `Copiado: ${texto}` : 'Não deu para copiar aqui: segure o dedo no número para selecionar.', !ok);
}

// ---------- rotas (#campo, #campo/<id>) ----------
function rotaCampo() {
  const m = location.hash.match(/^#campo(?:\/(\d+))?$/);
  const telaInv = /^#campo\/pcs?(\/|$)/.test(location.hash);
  const abrir = !!m || telaInv;
  const novoItem = m && m[1] ? Number(m[1]) : null;
  const mudou = abrir !== campoAberto() || novoItem !== campoItem || (telaInv ? 'inv' : 'mig') !== campoTela;
  document.body.classList.toggle('modo-campo', abrir);
  $('#campo').hidden = !abrir;
  campoItem = novoItem;
  campoTela = telaInv ? 'inv' : 'mig';
  if (telaInv) {
    if (typeof rotaInventario === 'function') rotaInventario(mudou); // painel-inventario.js (carrega depois deste)
    return;
  }
  if (abrir) {
    desenharCampo();
    carregarMig();
    if (mudou) window.scrollTo(0, 0);
  }
}

function sairCampo() {
  history.pushState(null, '', location.pathname + location.search);
  rotaCampo();
  abrirAba('rede');
}

window.addEventListener('hashchange', rotaCampo);

$('#campo').addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-campo]');
  if (b) {
    const a = b.dataset.campo;
    const i = b.dataset.id ? migItem(Number(b.dataset.id)) : null;
    if (a === 'lista') location.hash = '#campo';
    else if (a === 'sair') sairCampo();
    else if (a === 'recarregar') carregarMig();
    else if (a === 'script' && i) abrirScriptMig(i.id);
    else if (a === 'local' && i) conferirLocal(i);
    else if (a === 'gravar-mac' && i) gravarMacMig(i);
    else if (a === 'problema' && i) problemaMig(i);
    else if (a === 'desfazer' && i) desfazerMig(i);
    return;
  }
  const abrir = ev.target.closest('[data-campo-abrir]');
  if (abrir) { location.hash = `#campo/${abrir.dataset.campoAbrir}`; return; }
  const modo = ev.target.closest('[data-campo-modo]');
  if (modo) { campoModo = modo.dataset.campoModo; guardar('campo.modo', campoModo); desenharCampo(); return; }
  const copiar = ev.target.closest('[data-copiar]');
  if (copiar) { migCopiar(copiar.dataset.copiar); return; }
  const acao = ev.target.closest('[data-mig-acao]');
  if (acao && !acao.disabled) { executarMig(Number(acao.dataset.id), acao.dataset.migAcao); return; }
  const remover = ev.target.closest('[data-pc-remover]');
  if (remover) {
    ev.preventDefault();
    executarMig(Number(remover.dataset.id), 'pc', { pc: 'remover', id: remover.dataset.pcRemover });
  }
});

$('#campo').addEventListener('change', (ev) => {
  const t = ev.target;
  if (t.matches('[data-campo-preparo]')) marcarPreparo(t.dataset.campoPreparo, t.checked, t);
  else if (t.matches('[data-mig-extra]')) executarMig(Number(t.dataset.id), 'extra', { extra: t.dataset.migExtra, feito: t.checked });
  else if (t.matches('[data-pc-feito]')) executarMig(Number(t.dataset.id), 'pc', { pc: 'feito', id: t.dataset.pcFeito, feito: t.checked });
});

$('#campo').addEventListener('submit', async (ev) => {
  const f = ev.target.closest('[data-mig-pc-form]');
  if (!f) return;
  ev.preventDefault();
  const nome = f.elements.nome.value.trim();
  if (!nome) { f.elements.nome.focus(); return; }
  f.elements.nome.blur();
  const r = await executarMig(Number(f.dataset.migPcForm), 'pc', { pc: 'adicionar', nome });
  if (r) { const novo = $(`#campo [data-mig-pc-form="${f.dataset.migPcForm}"] input`); if (novo) novo.value = ''; }
});

// <details>: lembra o que a pessoa abriu e fechou ("toggle" não borbulha: captura).
$('#campo').addEventListener('toggle', (ev) => {
  const d = ev.target;
  if (!d.matches || !d.matches('details[data-det]')) return;
  const k = d.dataset.det;
  if (d.open) { campoAbertos.add(k); campoFechados.delete(k); } else { campoAbertos.delete(k); campoFechados.add(k); }
}, true);

$('#campo').addEventListener('focusout', () => {
  setTimeout(() => { if (campoRedesenhar) desenharCampo(); }, 0);
});

// ---------- card e edição (admin) ----------
$('#aba-rede').addEventListener('click', (ev) => {
  const editar = ev.target.closest('[data-mig-editar]');
  if (editar) { abrirEdicaoMig(Number(editar.dataset.migEditar)); return; }
  if (ev.target.closest('[data-mig="novo"]')) { abrirEdicaoMig(null); return; }
  const linha = ev.target.closest('[data-mig-abrir]');
  if (linha) location.hash = `#campo/${linha.dataset.migAbrir}`;
});
$('#aba-rede').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && ev.target.matches('tr[data-mig-abrir]')) ev.target.click();
});

function desenharExtrasMig(ativos) {
  const m = mig.modelos[$('#mig-modelo').value] || { extras: {} };
  const lista = Object.entries(m.extras);
  $('#mig-extras').hidden = !lista.length;
  $('#mig-extras-lista').innerHTML = lista.map(([k, t]) => `<label class="check"><input type="checkbox" name="extras" value="${esc(k)}"${!ativos || ativos.includes(k) ? ' checked' : ''}> ${esc(t)}</label>`).join('');
}

function abrirEdicaoMig(id) {
  if (!mig) return;
  const i = id != null ? migItem(id) : null;
  migEditando = i;
  const f = $('#mig-form');
  f.reset();
  $('#mig-erro').hidden = true;
  $('#mig-modelo').innerHTML = Object.entries(mig.modelos).map(([k, m]) => `<option value="${esc(k)}">${esc(m.nome)}</option>`).join('');
  f.elements.nome.value = i ? i.nome : '';
  f.elements.local.value = i ? i.local : '';
  f.elements.modelo.value = i ? i.modelo : 'generico';
  f.elements.ip_antigo.value = i && i.ip_antigo != null ? ipT(i.ip_antigo) : '';
  f.elements.ip_novo.value = i ? ipT(i.ip_novo) : '';
  f.elements.antigo_dhcp.checked = !!(i && i.antigo_dhcp);
  f.elements.mac.value = i ? i.mac : '';
  desenharExtrasMig(i ? i.extras_ativos : null);
  $('#mig-titulo').textContent = i ? `Editar: ${i.nome}` : 'Novo aparelho para migrar';
  $('#mig-remover').hidden = !i;
  $('#mig-dialogo').showModal();
  f.elements.nome.focus();
}

$('#mig-modelo').addEventListener('change', () => desenharExtrasMig(null));

$('#mig-form').addEventListener('submit', async (ev) => {
  if (ev.submitter && ev.submitter.value !== 'ok') return;
  ev.preventDefault();
  const f = ev.target;
  const pedido = { acao: 'salvar', antigo_dhcp: f.elements.antigo_dhcp.checked,
    extras_ativos: $$('#mig-extras-lista input:checked').map((c) => c.value) };
  ['nome', 'local', 'modelo', 'ip_antigo', 'ip_novo', 'mac'].forEach((k) => { pedido[k] = f.elements[k].value.trim(); });
  if (migEditando) { pedido.id = migEditando.id; pedido.versao = migEditando.versao; }
  const botao = $('#mig-salvar');
  botao.disabled = true;
  try {
    aceitarMig(await apiMig('/api/rede/migracoes', pedido));
    $('#mig-dialogo').close();
    desenharMig();
    if (typeof carregarRede === 'function') carregarRede(); // o IP novo aparece "a configurar" na lista
    aviso(`${pedido.nome} salvo.`);
  } catch (e) {
    $('#mig-erro').textContent = e.message;
    $('#mig-erro').hidden = false;
  } finally { botao.disabled = false; }
});

$('#mig-remover').addEventListener('click', async () => {
  const i = migEditando;
  if (!i) return;
  const ok = await confirmar({ titulo: `Remover ${i.nome} da migração?`, botao: 'Remover', perigo: true,
    corpo: '<p>Some o item e o histórico dele. Nada muda no aparelho. Se ainda não foi concluído, o IP novo deixa de aparecer como "a configurar".</p>' });
  if (!ok) return;
  try {
    aceitarMig(await apiMig('/api/rede/migracoes', { acao: 'remover', id: i.id, versao: i.versao }));
    $('#mig-dialogo').close();
    desenharMig();
    aviso(`${i.nome} removido da migração.`);
  } catch (e) {
    $('#mig-erro').textContent = e.message;
    $('#mig-erro').hidden = false;
  }
});

$('#mig-ps-copiar').addEventListener('click', () => migCopiar($('#mig-ps-texto').textContent));

// Atualiza a cada 10 s com o modo em campo aberto (parado se há diálogo aberto ou ação em andamento) e ao voltar
// para a aba do navegador (celular que ficou no bolso).
setInterval(() => {
  if (!document.hidden && campoAberto() && campoTela === 'mig' && !$$('dialog[open]').length && !migOcupado.size) carregarMig();
}, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden && campoAberto() && campoTela === 'mig') carregarMig(); });

rotaCampo();
