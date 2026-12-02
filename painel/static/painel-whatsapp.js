'use strict';
// Aba "WhatsApp" (whatsapp_gateway.py → API interna do serviço wpp-gateway). Faixa de estado + resumo no topo e
// subabas: Perguntas das 3 h (com resposta manual: operador/admin), Conversas (chat: operador/admin), Mensagens
// recebidas (caixa de entrada), Entregas (status das mensagens que saíram, agrupados por mensagem), Registro completo
// (um evento por linha) e Templates. Perfil leitura não recebe telefone, texto das mensagens nem nome do motorista
// (o servidor nem manda) nem abre Conversas e arquivos.
// Usa api/aviso/esc/$/$$/data/dataHora/desde/numero/trocarHtml/guardar/lembrar/abaAtual do painel.js.

const WPP_SUBS = ['perguntas', 'conversas', 'mensagens', 'entregas', 'registro', 'templates'];
const WPP_LOTE = 200;
const WPP_LOTE_STATUS = 500;

let wppSub = WPP_SUBS.includes(lembrar('wpp-sub', 'perguntas')) ? lembrar('wpp-sub', 'perguntas') : 'perguntas';
let wppVePessoal = false;
let wppResumo = null;
let wppPerguntas = null;
let wppMensagens = { lista: [], mais: false, erro: null, carregado: false };
let wppStatus = { lista: [], erro: null, carregado: false };
let wppEventos = { lista: [], mais: false, erro: null, carregado: false };
let wppValores = { tipos: [], handlers: [] };
let wppTemplates = null;
let wppResponder = null; // { id, passo: 'escolher' | 'confirmar', resposta }
let wppEnviando = false;
const wppFiltro = {
  perguntas: lembrar('wpp-f-perguntas', 'aguardando'),
  mensagens: lembrar('wpp-f-mensagens', 'caixa'),
  entregas: lembrar('wpp-f-entregas', 'todas'),
};

// ---------- textos ----------
const WPP_ENVIO = {
  P: ['Na fila de envio', ''], E: ['Pergunta enviada', 'ok'], F: ['Não foi entregue (3 tentativas)', 'erro'],
  C: ['Não saiu a tempo', 'alerta'],
};
const WPP_3H = {
  P: ['ainda não deu 3 h', ''], W: ['esperando a resposta', 'alerta'], R: ['sem e-mail de 3 h (SIM)', 'ok'],
  E: ['e-mail de 3 h enviado', ''], N: ['liberado, veículo já tinha saído', ''], X: ['sem e-mail (visita repetida)', ''],
};
const WPP_SAIDA = {
  P: ['aguardando a saída', ''], R: ['sem cobrança (SIM)', 'ok'], E: ['e-mail de saída enviado (cobra)', 'alerta'],
  N: ['saída sem e-mail', ''], X: ['visita repetida', ''], F: ['sem posição do GPS', 'alerta'],
};
const WPP_TIPO_MSG = {
  TEXTO: 'Texto', BOTAO: 'Botão', LISTA: 'Lista', image: 'Foto', audio: 'Áudio', video: 'Vídeo', document: 'Documento',
  sticker: 'Figurinha', location: 'Localização', reaction: 'Reação', contacts: 'Contato', unsupported: 'Não suportado',
};
const WPP_TIPOS_ARQUIVO = ['image', 'audio', 'video', 'document', 'sticker'];
const WPP_HANDLER = { pergunta_raio: 'Pergunta das 3 h', chat: 'Conversa (painel)' };
const WPP_RESULTADO = {
  REGISTRADA: ['resposta registrada', 'ok'], JA_RESPONDIDA: ['já estava respondida', ''], EXPIRADA: ['fora do prazo', 'alerta'],
  NAO_ENCONTRADA: ['pergunta não encontrada', 'alerta'], INVALIDA: ['recusada pelo banco', 'erro'], ENVIADA: ['enviada', 'ok'],
  FALHA: ['falhou', 'erro'], OUTRO_NUMERO: ['outro número', ''], CAIXA_ENTRADA: ['caixa de entrada', 'alerta'],
};
const WPP_CATEGORIA = { mensagem: 'Recebida', status: 'Status', envio: 'Enviada', painel: 'Painel', outro: 'Outro' };
const WPP_STATUS = { sent: 'enviada', delivered: 'entregue', read: 'lida', failed: 'falhou' };
const WPP_TEMPLATE_STATUS = {
  APPROVED: ['Aprovado', 'ok'], PENDING: ['Em análise', 'alerta'], IN_APPEAL: ['Em recurso', 'alerta'],
  REJECTED: ['Reprovado', 'erro'], PAUSED: ['Pausado', 'alerta'], DISABLED: ['Desativado', 'erro'],
};
const WPP_CATEGORIA_TEMPLATE = { UTILITY: 'Utilidade', MARKETING: 'Marketing', AUTHENTICATION: 'Autenticação' };

const wppOperacao = (t) => (String(t || '').toUpperCase() === 'DESCARGA' ? 'descarga' : 'coleta');
const wppFone = (f) => (f ? `••••${esc(f)}` : '');
const wppHora = (iso) => (iso ? `<span title="${esc(iso)}">${dataHora(iso)}</span>` : '<span class="suave">—</span>');
const wppSelo = (texto, nivel = '') => `<span class="selo ${nivel}">${esc(texto)}</span>`;
const wppNome = (n) => String(n || '').toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase());
// nome do perfil do WhatsApp (o que a pessoa pôs no app, não o do cadastro): só chega para operador/admin
const wppContato = (nome, final) => (nome
  ? `<strong title="Nome no perfil do WhatsApp">${esc(nome)}</strong>${final ? ` <span class="suave">${wppFone(final)}</span>` : ''}`
  : (final ? `<strong>${wppFone(final)}</strong>` : ''));
const wppIniciais = (nome) => String(nome || '').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/).filter(Boolean)
  .slice(0, 2).map((p) => p[0].toUpperCase()).join('');
const wppPlural = (n, um, varios) => `${numero(n)} ${n === 1 ? um : varios}`;
const wppVazio = (texto, dica = '') => `<div class="vazio"><p><strong>${texto}</strong></p>${dica ? `<p class="suave">${dica}</p>` : ''}</div>`;

function wppDia(iso) {
  const d = data(iso);
  if (!d) return '';
  const hoje = new Date();
  const ontem = new Date(hoje - 864e5);
  if (d.toDateString() === hoje.toDateString()) return 'Hoje';
  if (d.toDateString() === ontem.toDateString()) return 'Ontem';
  return d.toLocaleDateString('pt-BR', { weekday: 'long', day: '2-digit', month: '2-digit' });
}

function wppSoHora(iso) {
  const d = data(iso);
  return d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '';
}

// Áudio, foto, vídeo, documento recebidos: o arquivo vem do serviço (que baixou da Meta) por /api/whatsapp/midia/<id>
// (só operador/admin). Mensagens de antes da versão que guarda os arquivos não têm como ser abertas.
function wppMidiaHtml(ev, preload = 'none') {
  if (!WPP_TIPOS_ARQUIVO.includes(ev.tipo)) return '';
  const tipo = WPP_TIPO_MSG[ev.tipo] || ev.tipo;
  if (!ev.tem_midia) return `<span class="suave wpp-oculto">${esc(tipo)} recebido antes de o painel guardar os arquivos (não dá para abrir)</span>`;
  const url = `/api/whatsapp/midia/${encodeURIComponent(ev.id)}`;
  let html;
  if (ev.tipo === 'audio') html = `<audio class="wpp-audio" controls preload="${preload}" src="${url}"></audio>`;
  else if (ev.tipo === 'video') html = `<video class="wpp-video" controls preload="none" src="${url}"></video>`;
  else if (ev.tipo === 'image' || ev.tipo === 'sticker') {
    html = `<a class="wpp-img-link" href="${url}" target="_blank" rel="noopener" title="Abrir em tamanho real"><img class="wpp-img${ev.tipo === 'sticker' ? ' figurinha' : ''}" src="${url}" alt="${esc(tipo)} recebida" loading="lazy"></a>`;
  } else {
    const pdf = String(ev.midia_mime || '').startsWith('application/pdf');
    html = `<a class="wpp-doc" href="${url}" ${pdf ? 'target="_blank" rel="noopener"' : `download="${esc(ev.midia_nome || '')}"`}><span aria-hidden="true">📄</span> ${esc(ev.midia_nome || 'Documento')}</a>`;
  }
  if (!ev.midia_baixada) {
    html += ev.midia_erro
      ? `<span class="wpp-sub suave" title="${esc(ev.midia_erro)}">O download da Meta falhou; ao abrir, o serviço tenta de novo.</span>`
      : '<span class="wpp-sub suave">Baixando da Meta…</span>';
  }
  return html;
}

// ---------- abrir a aba e as subabas ----------
function abrirAbaWhatsapp() {
  carregarWppResumo();
  carregarWppPerguntas();
  if (wppSub !== 'conversas') carregarWppConversas(); // contador de não lidas
  abrirSubWpp(wppSub);
}

function abrirSubWpp(nome, filtro = null) {
  wppSub = WPP_SUBS.includes(nome) && (nome !== 'conversas' || wppPodeConversas()) ? nome : 'perguntas';
  guardar('wpp-sub', wppSub);
  $$('.wpp-subaba').forEach((b) => {
    const ativa = b.dataset.wppSub === wppSub;
    b.classList.toggle('ativa', ativa);
    b.setAttribute('aria-selected', ativa ? 'true' : 'false');
  });
  $$('.wpp-secao').forEach((s) => { s.hidden = s.id !== `wpp-sub-${wppSub}`; });
  if (filtro && wppFiltro[wppSub] !== undefined) definirFiltroWpp(wppSub, filtro, false);
  carregarSubWpp(wppSub);
}

function carregarSubWpp(nome) {
  if (nome === 'perguntas') desenharWppPerguntas();
  else if (nome === 'conversas') {
    $('#wpp-chat').classList.toggle('aberta', !!wppConversaId);
    desenharWppConversas();
    desenharWppConversa(true);
    carregarWppConversas();
    carregarWppConversa(true);
  } else if (nome === 'mensagens') carregarWppMensagens();
  else if (nome === 'entregas') carregarWppEntregas();
  else if (nome === 'registro') carregarWppEventos();
  else if (nome === 'templates' && !wppTemplates) carregarWppTemplates();
}

function definirFiltroWpp(sub, valor, redesenhar = true) {
  wppFiltro[sub] = valor;
  guardar(`wpp-f-${sub}`, valor);
  if (!redesenhar) return;
  if (sub === 'perguntas') desenharWppPerguntas();
  else if (sub === 'conversas') desenharWppConversas();
  else if (sub === 'mensagens') desenharWppMensagens();
  else if (sub === 'entregas') desenharWppEntregas();
}

function chipsWpp(sub, opcoes) {
  if (!opcoes.some(([v]) => v === wppFiltro[sub])) wppFiltro[sub] = opcoes[0][0];
  trocarHtml($(`#wpp-chips-${sub}`), opcoes.map(([valor, rotulo, n]) =>
    `<button class="chip ${wppFiltro[sub] === valor ? 'ativo' : ''}" data-wpp-filtro="${sub}" data-valor="${esc(valor)}">${esc(rotulo)}${n != null ? ` <span class="n">${numero(n)}</span>` : ''}</button>`).join(''));
}

function contadorWpp(id, n) {
  const el = $(id);
  el.textContent = n || '';
  el.hidden = !n;
}

// ---------- estado e resumo ----------
async function carregarWppResumo() {
  try {
    wppResumo = await api('/api/whatsapp/resumo');
    wppVePessoal = !!wppResumo.ve_pessoal;
  } catch (e) {
    wppResumo = { erro: e.message, servico: { status: {} } };
  }
  desenharWppResumo();
}

function wppPerguntasAbertas() {
  const lista = (wppPerguntas && wppPerguntas.perguntas) || [];
  return lista.filter((p) => !p.RESPOSTA && p.PODE_RESPONDER_PAINEL);
}

function desenharWppResumo() {
  const d = wppResumo;
  if (!d) return;
  const st = (d.servico && d.servico.status) || {};
  const g = d.gateway;
  const ev = (g && g.eventos_24h) || {};
  const sv = (g && g.servico) || {};
  // ultimo_erro_ciclo = "<data ISO> <erro>" e não é apagado depois de um ciclo bom: só vale se for mais novo
  const erroCiclo = sv.ultimo_erro_ciclo;
  const quandoErro = erroCiclo ? data(erroCiclo.split(' ')[0]) : null;
  const erroAtual = !!erroCiclo && (!data(sv.ultimo_ciclo) || quandoErro > data(sv.ultimo_ciclo));

  // faixa de estado
  let ponto;
  let texto;
  const partes = [];
  if (d.cadastrado === false) {
    ponto = 'alerta'; texto = 'WPP-GATEWAY não está no servicos.json';
  } else if (g) {
    ponto = erroAtual ? 'alerta' : 'ok';
    texto = erroAtual ? 'WPP-GATEWAY no ar, mas o envio das perguntas está falhando' : 'WPP-GATEWAY no ar';
    if (g.dry_run) partes.push(wppSelo('teste (DRY_RUN): não manda perguntas', 'alerta'));
    else if (g.modo_validacao) partes.push(wppSelo('validação: perguntas só para o telefone de teste', 'info'));
    else partes.push(wppSelo('produção: perguntas para os motoristas', 'ok'));
    if (sv.ultimo_ciclo) partes.push(`<span class="suave">último ciclo há ${esc(desde(sv.ultimo_ciclo))}</span>`);
    if (ev.ultimo_evento) partes.push(`<span class="suave">último evento do webhook há ${esc(desde(ev.ultimo_evento.quando))}</span>`);
  } else {
    ponto = 'erro';
    texto = st.estado === 'running' ? 'WPP-GATEWAY rodando, mas a API não responde' : `WPP-GATEWAY fora do ar${st.estado ? ` (${st.estado})` : ''}`;
  }
  trocarHtml($('#wpp-estado'), `<span class="ponto ${ponto}"></span><strong>${esc(texto)}</strong>${partes.join('')}`);
  $('#wpp-estado').className = `wpp-estado ${ponto}`;

  // resumo
  const abertas = wppPerguntas && !wppPerguntas.erro ? wppPerguntasAbertas().length : null;
  const total = wppPerguntas && !wppPerguntas.erro ? (wppPerguntas.perguntas || []).length : null;
  const tile = (rotulo, valor, detalhe, nivel, destino = null) => {
    const attrs = destino ? ` data-wpp-ir="${destino[0]}" data-wpp-ir-filtro="${destino[1] || ''}" title="Abrir"` : '';
    const tag = destino ? 'button' : 'div';
    return `<${tag} class="resumo-item ${nivel}${destino ? '' : ' wpp-fixo'}"${attrs}><span class="resumo-rotulo">${rotulo}</span><span class="resumo-valor">${valor}</span><span class="resumo-detalhe">${detalhe}</span></${tag}>`;
  };
  const n = (v) => numero(v || 0);
  trocarHtml($('#wpp-resumo'), [
    tile('Perguntas aguardando resposta', abertas == null ? '—' : n(abertas),
      total == null ? 'perguntas das 3 h' : `de ${wppPlural(total, 'pergunta', 'perguntas')} nas últimas ${wppPerguntas.horas} h`,
      abertas ? 'alerta' : (abertas === 0 ? 'ok' : ''), ['perguntas', 'aguardando']),
    tile('Caixa de entrada <small>24 h</small>', g ? n(ev.caixa_entrada) : '—',
      g ? `${wppPlural(ev.mensagens || 0, 'mensagem recebida', 'mensagens recebidas')}` : 'sem dados do serviço',
      ev.caixa_entrada ? 'info' : '', ['mensagens', 'caixa']),
    tile('Falhas de entrega <small>24 h</small>', g ? n((ev.falhas_entrega || 0) + (ev.falhas_envio || 0)) : '—',
      g ? `${wppPlural(ev.status || 0, 'status', 'status')} de entrega recebidos` : '—',
      ev.falhas_entrega || ev.falhas_envio ? 'erro' : (g ? 'ok' : ''), ['entregas', 'falhas']),
    tile('Assinaturas recusadas <small>24 h</small>', g ? n(ev.assinaturas_recusadas) : '—',
      'chamadas ao webhook sem a assinatura da Meta', ev.assinaturas_recusadas ? 'alerta' : (g ? 'ok' : '')),
  ].join(''));

  const avisos = [];
  if (d.erro) avisos.push(`<div class="caixa erro">${esc(d.erro)}</div>`);
  if (erroAtual) {
    avisos.push(`<div class="caixa alerta">O envio das perguntas está falhando (${dataHora(erroCiclo.split(' ')[0])}): ${esc(erroCiclo.split(' ').slice(1).join(' '))}</div>`);
  }
  if (g && ev.erros_tratamento) {
    avisos.push(`<div class="caixa alerta">${wppPlural(ev.erros_tratamento, 'mensagem não gravada', 'mensagens não gravadas')} nas últimas 24 h (a Meta entrega de novo; veja o log do serviço).</div>`);
  }
  trocarHtml($('#wpp-aviso'), avisos.join(''));
  contadorWpp('#wpp-n-mensagens', g ? ev.caixa_entrada : 0);
  contadorWpp('#wpp-n-entregas', g ? (ev.falhas_entrega || 0) + (ev.falhas_envio || 0) : 0);
  $('#wpp-rodape').textContent = g
    ? `Usos automáticos: ${(g.tratadores || []).map((t) => WPP_HANDLER[t] || t).join(', ') || '—'}. Eventos guardados por ${ev.retencao_dias || 30} dias no serviço. Atualiza a cada 30 s com a aba aberta.`
    : '';
}

// ---------- perguntas das 3 h ----------
async function carregarWppPerguntas() {
  try {
    wppPerguntas = await api(`/api/whatsapp/perguntas?horas=${encodeURIComponent($('#wpp-horas').value)}`);
    wppVePessoal = !!wppPerguntas.ve_pessoal;
  } catch (e) {
    wppPerguntas = { erro: e.message };
  }
  const abertas = wppPerguntas.erro ? 0 : wppPerguntasAbertas().length;
  contadorWpp('#wpp-n-perguntas', abertas);
  contadorWpp('#n-whatsapp', abertas);
  desenharWppResumo();
  if (wppSub === 'perguntas') desenharWppPerguntas();
}

function wppGrupoPergunta(p) {
  if (p.RESPOSTA) return 'respondidas';
  return p.PODE_RESPONDER_PAINEL ? 'aguardando' : 'encerradas';
}

function wppAndamento(p) {
  const [envio, nivelEnvio] = WPP_ENVIO[p.STATUS] || [p.STATUS, ''];
  const linhas = [];
  const tituloErro = p.ERRO_ENVIO ? ` title="${esc(p.ERRO_ENVIO)}"` : '';
  linhas.push(`<li class="${nivelEnvio}"${tituloErro}><span class="wpp-marca"></span>${esc(envio)}${p.DATA_ENVIO ? ` <span class="suave">${wppSoHora(p.DATA_ENVIO)}</span>` : ''}${p.STATUS === 'F' && p.ERRO_ENVIO ? `<span class="wpp-sub erro">${esc(p.ERRO_ENVIO)}</span>` : ''}</li>`);
  if (p.RESPOSTA) {
    const sim = p.RESPOSTA === 'SIM';
    const origem = { BOTAO: 'pelo botão', TEXTO: 'escrevendo', PAINEL: 'pelo painel' }[p.ORIGEM_RESPOSTA] || '';
    const titulo = wppVePessoal && p.TEXTO_RESPOSTA ? ` title="${esc(p.TEXTO_RESPOSTA)}"` : '';
    linhas.push(`<li class="${sim ? 'ok' : 'alerta'}"${titulo}><span class="wpp-marca"></span><strong>Respondeu ${sim ? 'SIM' : 'NÃO'}</strong> ${esc(origem)} <span class="suave">${wppSoHora(p.DATA_RESPOSTA)}</span></li>`);
  } else if (p.PODE_RESPONDER_PAINEL && (p.STATUS === 'F' || p.STATUS === 'C')) {
    linhas.push('<li class="pendente"><span class="wpp-marca"></span>O motorista não recebeu a pergunta: se ele avisou por outro meio, registre a resposta</li>');
  } else if (p.PODE_RESPONDER_PAINEL) {
    const base = p.DATA_ENVIO || p.DATINC;
    linhas.push(`<li class="pendente"><span class="wpp-marca"></span>Aguardando resposta${base ? ` há ${esc(desde(base))}` : ''}</li>`);
  } else {
    linhas.push('<li class="pendente"><span class="wpp-marca"></span>Sem resposta (prazo de 24 h encerrado)</li>');
  }
  return `<ol class="wpp-linha-tempo">${linhas.join('')}</ol>`;
}

function wppEfeito(p) {
  if (!p.GRUPOS) return '<span class="suave">—</span>';
  const item = (rotulo, mapa, cod) => {
    if (!cod) return '';
    const [texto, nivel] = mapa[cod] || [cod, ''];
    return `<span class="wpp-efeito-linha ${nivel}"><span class="wpp-efeito-rot">${rotulo}</span>${esc(texto)}</span>`;
  };
  return item('3 h', WPP_3H, p.ALERTA_3H) + item('Saída', WPP_SAIDA, p.ALERTA_SAIDA)
    + (p.GRUPOS > 1 ? `<span class="wpp-sub suave">${p.GRUPOS} grupos de e-mail</span>` : '');
}

function wppConfirmacao(p) {
  const r = wppResponder;
  const op = wppOperacao(p.TIPO_OPERACAO);
  const alvo = `<strong>${esc(p.CODVEI || '—')}</strong> (${op} em ${esc(p.RAZSOC_CLIENTE || '—')})`;
  if (r.passo === 'escolher') {
    return `<p><strong>O motorista avisou por outro meio?</strong> Registre a resposta dele para ${alvo}:</p>
      <div class="wpp-botoes">
        <button class="btn pequeno" data-wpp="escolher" data-resposta="SIM">Sim, a ${op} já foi feita</button>
        <button class="btn pequeno" data-wpp="escolher" data-resposta="NAO">Não, ainda aguardando</button>
        <button class="btn pequeno fantasma" data-wpp="cancelar">Cancelar</button>
      </div>`;
  }
  const sim = r.resposta === 'SIM';
  const efeito = sim
    ? 'Sem e-mail de 3 h e sem e-mail de saída (sem cobrança de estadia) nesta visita, se ainda não saíram.'
    : 'Segue como antes: e-mail de 3 h e saída com cobrança.';
  const aindaNaFila = p.STATUS === 'P' ? ' A pergunta ainda não saiu: não será mais enviada ao motorista.' : '';
  return `<p><strong>Confirmar ${sim ? 'SIM' : 'NÃO'}</strong> para ${alvo}? ${efeito}${aindaNaFila}</p>
    <p class="suave">O motorista não recebe mensagem. O registro fica na auditoria do painel com o seu usuário; quem decide o efeito é o banco.</p>
    <div class="wpp-botoes">
      <button class="btn pequeno primario" data-wpp="confirmar" ${wppEnviando ? 'disabled' : ''}>${wppEnviando ? 'Registrando…' : `Confirmar ${sim ? 'SIM' : 'NÃO'}`}</button>
      <button class="btn pequeno fantasma" data-wpp="voltar" ${wppEnviando ? 'disabled' : ''}>Voltar</button>
    </div>`;
}

function desenharWppPerguntas() {
  const d = wppPerguntas;
  if (!d) return;
  if (d.erro) {
    trocarHtml($('#wpp-chips-perguntas'), '');
    trocarHtml($('#wpp-perguntas'), `<div class="caixa erro">${esc(d.erro)}</div>`);
    return;
  }
  const lista = d.perguntas || [];
  const conta = { aguardando: 0, respondidas: 0, encerradas: 0 };
  lista.forEach((p) => { conta[wppGrupoPergunta(p)] += 1; });
  chipsWpp('perguntas', [['aguardando', 'Aguardando resposta', conta.aguardando], ['respondidas', 'Respondidas', conta.respondidas],
    ['encerradas', 'Encerradas sem resposta', conta.encerradas], ['todas', 'Todas', lista.length]]);
  const filtro = wppFiltro.perguntas;
  const visiveis = filtro === 'todas' ? lista : lista.filter((p) => wppGrupoPergunta(p) === filtro);
  if (wppResponder && !lista.some((p) => p.ID === wppResponder.id && p.PODE_RESPONDER_PAINEL)) wppResponder = null;
  if (!visiveis.length) {
    const textos = { aguardando: 'Nenhuma pergunta aguardando resposta.', respondidas: 'Nenhuma pergunta respondida neste período.',
      encerradas: 'Nenhuma pergunta encerrada sem resposta.', todas: `Nenhuma pergunta nas últimas ${d.horas} h.` };
    trocarHtml($('#wpp-perguntas'), wppVazio(textos[filtro] || textos.todas, lista.length && filtro !== 'todas' ? 'Veja as outras pelo filtro acima.' : ''));
    return;
  }
  const pessoal = wppVePessoal;
  const colunas = 4 + (pessoal ? 1 : 0) + (d.pode_responder ? 1 : 0);
  const linhas = visiveis.map((p) => {
    const aberta = wppResponder && wppResponder.id === p.ID;
    const acao = d.pode_responder
      ? `<td class="wpp-acao">${p.PODE_RESPONDER_PAINEL && !aberta
        ? `<button class="btn pequeno" data-wpp="responder" data-id="${esc(p.ID)}">Registrar resposta</button>` : ''}</td>` : '';
    let html = `<tr class="${aberta ? 'wpp-aberta' : ''}">
      <td class="wpp-visita"><strong>${esc(p.CODVEI || '—')}</strong> ${wppSelo(wppOperacao(p.TIPO_OPERACAO))}
        <span class="wpp-cliente">${esc(p.RAZSOC_CLIENTE || '—')}</span>
        <span class="wpp-sub suave">chegou ${dataHora(p.DATA_CHEGADA)} · pergunta nº ${esc(p.ID)}</span></td>
      ${pessoal ? `<td>${esc(wppNome(p.NOME_MOTORISTA) || '—')}<span class="wpp-sub suave">${wppFone(p.TELEFONE_FINAL)}</span></td>` : ''}
      <td>${wppAndamento(p)}</td>
      <td class="wpp-efeito">${wppEfeito(p)}</td>
      ${acao}
    </tr>`;
    if (aberta) html += `<tr class="wpp-confirma"><td colspan="${colunas}"><div class="caixa info">${wppConfirmacao(p)}</div></td></tr>`;
    return html;
  }).join('');
  trocarHtml($('#wpp-perguntas'), `<div class="wpp-rolagem"><table class="tabela wpp-tabela"><thead><tr>
    <th>Visita</th>${pessoal ? '<th>Motorista</th>' : ''}<th>Andamento</th><th>Efeito na visita</th>${d.pode_responder ? '<th></th>' : ''}
    </tr></thead><tbody>${linhas}</tbody></table></div>`);
}

async function confirmarWppResposta() {
  const r = wppResponder;
  if (!r || wppEnviando) return;
  wppEnviando = true;
  desenharWppPerguntas();
  try {
    await api(`/api/whatsapp/perguntas/${encodeURIComponent(r.id)}/resposta`, { corpo: { resposta: r.resposta } });
    aviso(`Resposta ${r.resposta === 'SIM' ? 'SIM' : 'NÃO'} registrada na pergunta nº ${r.id}.`);
  } catch (e) {
    aviso(e.message, true);
  } finally {
    wppResponder = null;
    wppEnviando = false;
  }
  carregarWppPerguntas();
  carregarWppResumo();
}

// ---------- conversas (chat) ----------
// Uma conversa por contato (o serviço agrupa pelo telefone e manda só um id e o final). Texto livre só até 24 h depois
// da última mensagem do contato (regra da Meta). "Não lida" fica no navegador de cada um (localStorage).
let wppConversas = { lista: [], erro: null, carregado: false };
let wppConversa = null;
let wppConversaId = Number(lembrar('wpp-conversa', '')) || null;
let wppEnviandoChat = false;
let wppRedesenharChat = false;
const wppRascunhos = {};
const wppFiltroConversas = { busca: '' };
wppFiltro.conversas = lembrar('wpp-f-conversas', 'todas');

const wppLida = (id) => Number(lembrar(`wpp-lida-${id}`, '0')) || 0;
const wppNaoLida = (c) => !!c.ultima_recebida_id && c.ultima_recebida_id > wppLida(c.id);
const wppSemResposta = (c) => !!c.ultimo && c.ultimo.categoria === 'mensagem';
const wppPodeConversas = () => !document.body.classList.contains('perfil-leitura');

function wppQuandoCurto(iso) {
  const d = data(iso);
  if (!d) return '';
  if (d.toDateString() === new Date().toDateString()) return wppSoHora(iso);
  if (d.toDateString() === new Date(Date.now() - 864e5).toDateString()) return 'ontem';
  return d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' });
}

function wppTextoEnvio(ev) {
  if (ev.handler === 'pergunta_raio' && ev.tipo === 'template') {
    return `Pergunta das 3 h: a carga/descarga já foi feita? (${String(ev.texto || '').replace(/^pergunta \d+ · /, '')})`;
  }
  return ev.texto || '';
}

function wppPrevia(u) {
  if (!u) return '';
  if (u.categoria === 'envio') {
    const quem = u.handler === 'chat' ? (u.usuario || 'painel') : 'automático';
    return `<span class="suave">${esc(quem)}:</span> ${esc(wppTextoEnvio(u))}`;
  }
  const tipo = WPP_TIPO_MSG[u.tipo] || u.tipo;
  if (WPP_TIPOS_ARQUIVO.includes(u.tipo)) return `<span class="wpp-conv-tipo">${esc(tipo)}</span> ${esc(u.texto || '')}`;
  return esc(u.texto || `[${tipo}]`);
}

async function carregarWppConversas() {
  if (!wppPodeConversas()) return;
  try {
    const d = await api('/api/whatsapp/conversas');
    wppConversas = { lista: d.conversas || [], erro: null, carregado: true };
  } catch (e) {
    wppConversas = { ...wppConversas, erro: e.message, carregado: true };
  }
  contadorWpp('#wpp-n-conversas', wppConversas.lista.filter(wppNaoLida).length);
  if (wppSub === 'conversas') desenharWppConversas();
}

function desenharWppConversas() {
  const d = wppConversas;
  if (!d.carregado) return;
  if (d.erro) {
    trocarHtml($('#wpp-chips-conversas'), '');
    trocarHtml($('#wpp-conversas'), `<li class="caixa erro">${esc(d.erro)}</li>`);
    return;
  }
  const lista = d.lista;
  chipsWpp('conversas', [['todas', 'Todas', lista.length], ['sem-resposta', 'Sem resposta', lista.filter(wppSemResposta).length],
    ['nao-lidas', 'Não lidas', lista.filter(wppNaoLida).length]]);
  const busca = wppFiltroConversas.busca.toLowerCase();
  const digitos = busca.replace(/\D/g, '');
  const visiveis = lista.filter((c) => (wppFiltro.conversas === 'todas' || (wppFiltro.conversas === 'sem-resposta' && wppSemResposta(c))
      || (wppFiltro.conversas === 'nao-lidas' && wppNaoLida(c)))
    && (!busca || String(c.nome_perfil || '').toLowerCase().includes(busca) || (digitos && String(c.telefone_final || '').includes(digitos))));
  if (!visiveis.length) {
    trocarHtml($('#wpp-conversas'), `<li class="wpp-convs-vazio suave">${lista.length ? 'Nenhuma conversa com esse filtro.' : 'Ninguém escreveu para o número nos últimos 30 dias.'}</li>`);
    return;
  }
  trocarHtml($('#wpp-conversas'), visiveis.map((c) => {
    const ini = wppIniciais(c.nome_perfil);
    const naoLida = wppNaoLida(c);
    const ultimo = c.ultimo || {};
    return `<li><button type="button" class="wpp-conv${c.id === wppConversaId ? ' ativa' : ''}${naoLida ? ' nao-lida' : ''}" data-wpp-conversa="${esc(c.id)}"${c.id === wppConversaId ? ' aria-current="true"' : ''}>
      <span class="wpp-avatar${ini ? ' nome' : ''}" aria-hidden="true">${esc(ini || c.telefone_final || '?')}</span>
      <span class="wpp-conv-corpo">
        <span class="wpp-conv-topo"><strong>${esc(c.nome_perfil || (c.telefone_final ? `••••${c.telefone_final}` : 'Contato'))}</strong><span class="wpp-conv-hora">${esc(wppQuandoCurto(ultimo.quando))}</span></span>
        <span class="wpp-conv-previa">${wppPrevia(ultimo)}</span>
        <span class="wpp-conv-selos">${c.nome_perfil && c.telefone_final ? `<span class="suave">${wppFone(c.telefone_final)}</span>` : ''}${wppSemResposta(c) ? '<span class="selo alerta">sem resposta</span>' : ''}${naoLida ? '<span class="wpp-conv-ponto" title="Mensagem nova"></span>' : ''}</span>
      </span>
    </button></li>`;
  }).join(''));
}

function abrirWppConversa(id) {
  if (wppConversaId) wppRascunhos[wppConversaId] = $('#wpp-chat-texto').value;
  wppConversaId = id;
  guardar('wpp-conversa', id || '');
  wppConversa = null;
  wppRedesenharChat = false;
  wppNoFim = true;
  $('#wpp-chat-texto').value = (id && wppRascunhos[id]) || '';
  $('#wpp-chat').classList.toggle('aberta', !!id);
  desenharWppConversas();
  desenharWppConversa(true);
  if (id) carregarWppConversa(true);
}

async function carregarWppConversa(rolarAoFim = false) {
  const id = wppConversaId;
  if (!id) return;
  try {
    const d = await api(`/api/whatsapp/conversas/${encodeURIComponent(id)}`);
    if (id !== wppConversaId) return;
    wppConversa = d;
  } catch (e) {
    if (id !== wppConversaId) return;
    wppConversa = { erro: e.message };
  }
  desenharWppConversa(rolarAoFim);
}

function wppTicks(st) {
  if (!st) return '';
  if (st.final === 'failed') return `<span class="wpp-tick falhou" title="${esc(st.erro || 'A Meta não entregou')}">⚠ não entregue</span>`;
  const rot = { sent: ['✓', 'enviada'], delivered: ['✓✓', 'entregue'], read: ['✓✓', 'lida'] }[st.final];
  return rot ? `<span class="wpp-tick ${st.final}" title="${rot[1]}${st.quando ? ` ${esc(dataHora(st.quando))}` : ''}" aria-label="${rot[1]}">${rot[0]}</span>` : '';
}

// status de cada mensagem que saiu (pelo fim do wamid): o mais adiantado vale; "failed" vence
function wppStatusPorWamid(eventos) {
  const ordem = { sent: 1, delivered: 2, read: 3 };
  const mapa = {};
  eventos.filter((ev) => ev.categoria === 'status' && ev.wamid).forEach((ev) => {
    const s = mapa[ev.wamid] || (mapa[ev.wamid] = { final: null, quando: null, erro: null, origem: ev.origem, id: ev.id, primeiro: ev.quando });
    if (ev.tipo === 'failed') { s.final = 'failed'; s.erro = ev.erro; s.quando = ev.quando; return; }
    if (s.final !== 'failed' && (ordem[ev.tipo] || 0) > (ordem[s.final] || 0)) { s.final = ev.tipo; s.quando = ev.quando; }
  });
  return mapa;
}

function wppItemChat(ev, status) {
  const hora = `<span class="wpp-chat-hora" title="${esc(ev.quando)}">${wppSoHora(ev.quando)}</span>`;
  if (ev.categoria === 'bot') {
    return `<li class="wpp-chat-sis"><span>Mensagem de um bot (PROG_VEIC, DESLOC_VAZIO ou SM-ENVIA) · ${esc(WPP_STATUS[ev.final] || ev.final || '')} · ${wppSoHora(ev.quando)}</span></li>`;
  }
  if (ev.categoria === 'mensagem') {
    const tipo = WPP_TIPO_MSG[ev.tipo] || ev.tipo;
    let corpo = wppMidiaHtml(ev, 'metadata'); // na conversa aberta: mostra a duração (lista longa: só ao tocar)
    if (ev.texto) corpo += `<span class="wpp-bolha-texto">${esc(ev.texto)}</span>`;
    if (!corpo) corpo = `<span class="suave wpp-oculto">${esc(tipo)}</span>`;
    if (ev.payload) corpo += `<code class="wpp-payload" title="Código do botão">${esc(ev.payload)}</code>`;
    let uso = '';
    if (ev.handler) {
      const [rot, nivel] = WPP_RESULTADO[ev.resultado] || [String(ev.resultado || '').toLowerCase(), ''];
      uso = `<span class="wpp-chat-uso">${esc(WPP_HANDLER[ev.handler] || ev.handler)}: ${wppSelo(rot, nivel)}</span>`;
    } else if (ev.estado === 'erro') uso = `<span class="wpp-chat-uso">${wppSelo('não gravada', 'erro')}</span>`;
    return `<li class="wpp-chat-msg recebida">
      <div class="wpp-chat-bolha">${ev.contexto ? '<span class="wpp-chat-ctx">↩ respondendo a uma mensagem</span>' : ''}${corpo}
        <span class="wpp-chat-rodape">${uso}${hora}</span></div></li>`;
  }
  const falhou = ev.resultado === 'FALHA';
  const autor = ev.handler === 'chat' ? (ev.usuario || 'painel') : `automático · ${WPP_HANDLER[ev.handler] || ev.handler || 'serviço'}`;
  return `<li class="wpp-chat-msg enviada${falhou ? ' falhou' : ''}${ev.handler === 'chat' ? '' : ' auto'}">
    <div class="wpp-chat-bolha"><span class="wpp-bolha-texto">${esc(wppTextoEnvio(ev))}</span>
      ${falhou ? `<span class="wpp-sub erro">Não saiu: ${esc(ev.erro || 'erro da Meta')}</span>` : ''}
      <span class="wpp-chat-rodape"><span class="wpp-chat-autor">${esc(autor)}</span>${hora}${falhou ? '' : wppTicks(status)}</span></div></li>`;
}

// "Colado no fim": quem está lendo o fim da conversa continua no fim quando chega mensagem ou uma foto termina de
// carregar (a altura muda depois do desenho); quem rolou para cima fica onde está.
let wppNoFim = true;
function wppRolarAoFim() {
  const caixa = $('#wpp-chat-msgs');
  caixa.scrollTop = caixa.scrollHeight;
  wppNoFim = true;
}

function wppMidiaTocando() {
  return [...$('#wpp-chat-msgs').querySelectorAll('audio, video')].some((m) => !m.paused && !m.ended);
}

function desenharWppConversa(rolarAoFim = false) {
  const aberta = !!wppConversaId;
  $('#wpp-chat-nada').hidden = aberta;
  $('#wpp-chat-topo').hidden = !aberta;
  $('#wpp-chat-msgs').hidden = !aberta;
  $('#wpp-chat-form').hidden = !aberta;
  if (!aberta) return;
  const c = wppConversa;
  const resumo = wppConversas.lista.find((x) => x.id === wppConversaId) || {};
  const nome = (c && c.nome_perfil) || resumo.nome_perfil;
  const final = (c && c.telefone_final) || resumo.telefone_final;
  let janela = '';
  if (c && !c.erro) {
    janela = c.janela_aberta
      ? wppSelo(`pode responder até ${dataHora(c.janela_ate)}`, 'ok')
      : wppSelo(c.ultima_recebida ? 'fora das 24 h para responder' : 'ainda não escreveu para o número', 'alerta');
  }
  trocarHtml($('#wpp-chat-topo'), `<button type="button" class="btn pequeno fantasma wpp-chat-voltar" data-wpp="conversa-voltar" aria-label="Voltar para a lista">←</button>
    <span class="wpp-avatar${wppIniciais(nome) ? ' nome' : ''}" aria-hidden="true">${esc(wppIniciais(nome) || final || '?')}</span>
    <div class="wpp-chat-quem"><strong>${esc(nome || (final ? `••••${final}` : 'Contato'))}</strong>
      <span class="suave">${final ? wppFone(final) : ''}${nome ? ' · nome do perfil do WhatsApp' : ''}</span></div>
    <div class="wpp-chat-estado">${janela}<button type="button" class="btn pequeno" data-wpp="conversa-atualizar">Atualizar</button></div>`);

  const caixa = $('#wpp-chat-msgs');
  if (!c) {
    trocarHtml(caixa, '<p class="suave wpp-carregando">Carregando a conversa…</p>');
  } else if (c.erro) {
    trocarHtml(caixa, `<div class="caixa erro">${esc(c.erro)}</div>`);
  } else if (wppMidiaTocando()) {
    wppRedesenharChat = true; // não corta o áudio que está tocando: redesenha quando parar
  } else {
    wppRedesenharChat = false;
    const noFim = wppNoFim;
    const status = wppStatusPorWamid(c.eventos || []);
    const envios = new Set((c.eventos || []).filter((ev) => ev.categoria === 'envio' && ev.wamid).map((ev) => ev.wamid));
    const itens = (c.eventos || []).filter((ev) => ev.categoria !== 'status');
    Object.entries(status).forEach(([wamid, s]) => {
      if (!envios.has(wamid) && s.origem === 'outro') itens.push({ categoria: 'bot', id: s.id, quando: s.primeiro, final: s.final });
    });
    itens.sort((a, b) => a.id - b.id);
    let dia = null;
    const partes = [];
    itens.forEach((ev) => {
      const d2 = wppDia(ev.quando);
      if (d2 !== dia) { partes.push(`<li class="wpp-chat-dia"><span>${esc(d2)}</span></li>`); dia = d2; }
      partes.push(wppItemChat(ev, status[ev.wamid]));
    });
    trocarHtml(caixa, itens.length ? `<ul class="wpp-chat-lista">${partes.join('')}</ul>`
      : '<p class="suave wpp-carregando">Nenhuma mensagem nos últimos 30 dias.</p>');
    if (rolarAoFim || noFim) wppRolarAoFim();
    const ultimaRecebida = Math.max(0, ...itens.filter((ev) => ev.categoria === 'mensagem').map((ev) => ev.id));
    if (ultimaRecebida > wppLida(wppConversaId) && !document.hidden) {
      guardar(`wpp-lida-${wppConversaId}`, ultimaRecebida);
      contadorWpp('#wpp-n-conversas', wppConversas.lista.filter(wppNaoLida).length);
      desenharWppConversas();
    }
  }
  atualizarWppCompositor();
}

function atualizarWppCompositor() {
  const c = wppConversa;
  let aviso = '';
  if (c && !c.erro) {
    if (c.pode_enviar === false) aviso = 'Esta é a instância de teste do serviço (DRY_RUN): não manda mensagens.';
    else if (!c.ultima_recebida) aviso = 'Este contato ainda não escreveu para o número: o WhatsApp só deixa mandar texto livre depois que ele escrever (antes, só template aprovado).';
    else if (!c.janela_aberta) aviso = `Passaram 24 h da última mensagem dele (${dataHora(c.ultima_recebida)}): o WhatsApp não deixa mais responder em texto livre. Espere ele escrever de novo ou ligue.`;
  }
  const pode = !!c && !c.erro && !aviso;
  $('#wpp-chat-aviso').textContent = aviso;
  $('#wpp-chat-aviso').hidden = !aviso;
  $('#wpp-chat-texto').disabled = !pode || wppEnviandoChat;
  $('#wpp-chat-enviar').disabled = !pode || wppEnviandoChat || !$('#wpp-chat-texto').value.trim();
  $('#wpp-chat-enviar').textContent = wppEnviandoChat ? 'Enviando…' : 'Enviar';
}

function ajustarWppTexto() {
  const t = $('#wpp-chat-texto');
  t.style.height = 'auto';
  t.style.height = `${Math.min(t.scrollHeight, 160)}px`;
}

async function enviarWppChat() {
  const campo = $('#wpp-chat-texto');
  const texto = campo.value.trim();
  const id = wppConversaId;
  if (!texto || wppEnviandoChat || !id) return;
  wppEnviandoChat = true;
  atualizarWppCompositor();
  try {
    await api(`/api/whatsapp/conversas/${encodeURIComponent(id)}/mensagens`, { corpo: { texto } });
    if (id === wppConversaId) campo.value = '';
    delete wppRascunhos[id];
  } catch (e) {
    aviso(e.message, true);
  } finally {
    wppEnviandoChat = false;
    ajustarWppTexto();
  }
  await carregarWppConversa(true);
  carregarWppConversas();
  campo.focus();
}

// ---------- mensagens recebidas ----------
function wppQuery(params) {
  return new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString();
}

async function carregarWppMensagens(mais = false) {
  const p = { categoria: 'mensagem', limite: WPP_LOTE };
  if (wppVePessoal) p.telefone = $('#wpp-msg-telefone').value.replace(/\D/g, '');
  if (mais && wppMensagens.lista.length) p.antes_id = wppMensagens.lista[wppMensagens.lista.length - 1].id;
  try {
    const d = await api(`/api/whatsapp/eventos?${wppQuery(p)}`);
    wppVePessoal = !!d.ve_pessoal;
    wppMensagens = { lista: mais ? wppMensagens.lista.concat(d.eventos) : d.eventos, mais: d.eventos.length >= WPP_LOTE, erro: null, carregado: true };
  } catch (e) {
    wppMensagens = { ...wppMensagens, erro: e.message, carregado: true };
  }
  desenharWppMensagens();
}

function wppGrupoMensagem(m) {
  return m.handler ? 'tratadas' : 'caixa';
}

function wppMensagemHtml(m) {
  const tipo = WPP_TIPO_MSG[m.tipo] || m.tipo || 'Mensagem';
  let corpo;
  if (!wppVePessoal) {
    corpo = `<span class="suave wpp-oculto">${esc(tipo)} · conteúdo oculto no perfil Leitura</span>`;
  } else {
    corpo = (wppMidiaHtml(m) + (m.texto ? `<span class="wpp-bolha-texto">${esc(m.texto)}</span>` : ''))
      || `<span class="suave wpp-oculto">${esc(tipo)}</span>`;
  }
  const payload = m.payload ? `<code class="wpp-payload" title="Código do botão">${esc(m.payload)}</code>` : '';
  let destino;
  if (m.estado === 'erro') destino = `${wppSelo('não gravada', 'erro')}<span class="wpp-sub suave">a Meta entrega de novo</span>`;
  else if (m.estado === 'processando') destino = wppSelo('tratando', 'alerta');
  else if (m.handler) {
    const [rot, nivel] = WPP_RESULTADO[m.resultado] || [String(m.resultado || '').toLowerCase(), ''];
    destino = `<span class="wpp-destino-uso">${esc(WPP_HANDLER[m.handler] || m.handler)}</span>${wppSelo(rot, nivel)}`;
  } else {
    const [rot, nivel] = WPP_RESULTADO[m.resultado] || WPP_RESULTADO.CAIXA_ENTRADA;
    destino = wppSelo(rot, nivel);
  }
  const iniciais = wppVePessoal ? wppIniciais(m.nome_perfil) : '';
  let quem = '<span class="wpp-avatar sem" aria-hidden="true">✉</span>';
  if (iniciais) quem = `<span class="wpp-avatar nome" aria-hidden="true">${esc(iniciais)}</span>`;
  else if (wppVePessoal && m.telefone_final) quem = `<span class="wpp-avatar" aria-hidden="true">${esc(m.telefone_final)}</span>`;
  return `<li class="wpp-msg ${m.handler ? '' : 'caixa'}">
    ${quem}
    <div class="wpp-msg-corpo">
      <div class="wpp-msg-topo">${(wppVePessoal && wppContato(m.nome_perfil, m.telefone_final)) || '<strong>Contato</strong>'}
        <span class="suave">${wppSoHora(m.quando)}</span><span class="selo">${esc(tipo)}</span>${m.contexto ? '<span class="suave wpp-resp" title="Respondeu (arrastou) uma mensagem anterior">↩ resposta a uma mensagem</span>' : ''}</div>
      <div class="wpp-bolha">${corpo}${payload}</div>
    </div>
    <div class="wpp-msg-destino">${destino}</div>
  </li>`;
}

function desenharWppMensagens() {
  const d = wppMensagens;
  if (!d.carregado) return;
  const lista = d.lista;
  const conta = { caixa: 0, tratadas: 0 };
  lista.forEach((m) => { conta[wppGrupoMensagem(m)] += 1; });
  chipsWpp('mensagens', [['caixa', 'Caixa de entrada', conta.caixa], ['tratadas', 'Tratadas automaticamente', conta.tratadas],
    ['todas', 'Todas', lista.length]]);
  if (d.erro) {
    trocarHtml($('#wpp-mensagens'), `<div class="caixa erro">${esc(d.erro)}</div>`);
    return;
  }
  const filtro = wppFiltro.mensagens;
  const visiveis = filtro === 'todas' ? lista : lista.filter((m) => wppGrupoMensagem(m) === filtro);
  if (!visiveis.length) {
    trocarHtml($('#wpp-mensagens'), wppVazio(filtro === 'caixa' ? 'Nada na caixa de entrada.' : 'Nenhuma mensagem.',
      'As mensagens ficam guardadas por 30 dias.'));
    return;
  }
  let dia = null;
  const partes = [];
  visiveis.forEach((m) => {
    const d2 = wppDia(m.quando);
    if (d2 !== dia) {
      if (dia !== null) partes.push('</ul>');
      partes.push(`<h3 class="wpp-dia">${esc(d2)}</h3><ul class="wpp-msgs">`);
      dia = d2;
    }
    partes.push(wppMensagemHtml(m));
  });
  partes.push('</ul>');
  trocarHtml($('#wpp-mensagens'), partes.join('')
    + (d.mais ? '<div class="wpp-mais"><button class="btn pequeno" data-wpp="mais-mensagens">Carregar mais antigas</button></div>' : '')
    + (wppVePessoal ? '' : '<p class="suave wpp-nota">Seu perfil (Leitura) não mostra telefone nem texto das mensagens.</p>'));
}

// ---------- entregas (status agrupados por mensagem) ----------
async function carregarWppEntregas() {
  try {
    const d = await api(`/api/whatsapp/eventos?${wppQuery({ categoria: 'status', limite: WPP_LOTE_STATUS })}`);
    wppVePessoal = !!d.ve_pessoal;
    wppStatus = { lista: d.eventos, erro: null, carregado: true };
  } catch (e) {
    wppStatus = { ...wppStatus, erro: e.message, carregado: true };
  }
  desenharWppEntregas();
}

function wppAgruparEntregas(lista) {
  const grupos = new Map();
  lista.forEach((ev) => {
    const chave = ev.wamid || `id${ev.id}`;
    let g = grupos.get(chave);
    if (!g) {
      g = { chave, wamid: ev.wamid, origem: ev.origem, telefone_final: ev.telefone_final, nome_perfil: ev.nome_perfil,
        passos: {}, erro: null, ultimo: ev.quando };
      grupos.set(chave, g);
    }
    if (!g.passos[ev.tipo] || ev.quando < g.passos[ev.tipo]) g.passos[ev.tipo] = ev.quando;
    if (ev.erro) g.erro = ev.erro;
    if (ev.quando > g.ultimo) g.ultimo = ev.quando;
    if (!g.telefone_final && ev.telefone_final) g.telefone_final = ev.telefone_final;
    if (!g.nome_perfil && ev.nome_perfil) g.nome_perfil = ev.nome_perfil;
  });
  return [...grupos.values()].map((g) => {
    g.final = g.passos.failed ? 'failed' : g.passos.read ? 'read' : g.passos.delivered ? 'delivered' : 'sent';
    g.dosBots = !g.origem || g.origem === 'outro' || g.origem === 'outro_numero';
    return g;
  }).sort((a, b) => (a.ultimo < b.ultimo ? 1 : -1));
}

function wppEntregaHtml(g) {
  const origem = g.dosBots ? (g.origem === 'outro_numero' ? 'Outro número do app' : 'Bots (PROG_VEIC, DESLOC_VAZIO, SM-ENVIA)')
    : (WPP_HANDLER[g.origem] || g.origem);
  let passos;
  if (g.final === 'failed') {
    passos = `<div class="wpp-falha">${wppSelo('não entregue', 'erro')} <span>${esc(g.erro || 'a Meta não informou o motivo')}</span> <span class="suave">${wppSoHora(g.passos.failed)}</span></div>`;
  } else {
    // a Meta às vezes manda só o status final (ex.: "lida" sem "entregue"): as etapas anteriores ficam implícitas
    const ordem = ['sent', 'delivered', 'read'];
    const ate = ordem.indexOf(g.final);
    passos = `<ol class="wpp-passos">${[['sent', 'Enviada'], ['delivered', 'Entregue'], ['read', 'Lida']].map(([k, rot], i) => {
      const feito = i <= ate;
      const hora = g.passos[k] ? wppSoHora(g.passos[k]) : (feito ? '✓' : '—');
      return `<li class="${feito ? 'feito' : ''}"><span class="wpp-marca"></span>${rot}<span class="suave">${hora}</span></li>`;
    }).join('')}</ol>`;
  }
  return `<li class="wpp-ent ${g.final === 'failed' ? 'falhou' : ''}">
    <div class="wpp-ent-quem">${(wppVePessoal && wppContato(g.nome_perfil, g.telefone_final)) || '<strong>Destinatário</strong>'}
      <span class="wpp-sub suave">${esc(origem)}</span>
      ${g.wamid ? `<span class="wpp-sub suave wpp-wamid" title="Identificador da mensagem">${esc(g.wamid.slice(-10))}</span>` : ''}</div>
    ${passos}
  </li>`;
}

function desenharWppEntregas() {
  const d = wppStatus;
  if (!d.carregado) return;
  if (d.erro) {
    trocarHtml($('#wpp-chips-entregas'), '');
    trocarHtml($('#wpp-entregas'), `<div class="caixa erro">${esc(d.erro)}</div>`);
    return;
  }
  const grupos = wppAgruparEntregas(d.lista);
  const falhas = grupos.filter((g) => g.final === 'failed').length;
  const doGateway = grupos.filter((g) => !g.dosBots).length;
  chipsWpp('entregas', [['todas', 'Todas', grupos.length], ['falhas', 'Não entregues', falhas],
    ['gateway', 'Perguntas das 3 h', doGateway], ['bots', 'Dos bots', grupos.length - doGateway]]);
  const f = wppFiltro.entregas;
  const visiveis = grupos.filter((g) => f === 'todas' || (f === 'falhas' && g.final === 'failed')
    || (f === 'gateway' && !g.dosBots) || (f === 'bots' && g.dosBots));
  const lidas = grupos.filter((g) => g.final === 'read').length;
  const entregues = grupos.filter((g) => g.final === 'delivered').length;
  const resumo = grupos.length
    ? `<p class="wpp-ent-resumo">${wppPlural(grupos.length, 'mensagem', 'mensagens')}: <strong class="c-ok">${numero(lidas)} lidas</strong> · ${numero(entregues)} entregues e não lidas · ${numero(grupos.length - lidas - entregues - falhas)} só enviadas · <strong class="${falhas ? 'c-erro' : ''}">${numero(falhas)} não entregues</strong>
       <span class="suave">(dos últimos ${numero(d.lista.length)} status; "lida" só aparece se a pessoa deixa a confirmação de leitura ligada)</span></p>`
    : '';
  trocarHtml($('#wpp-entregas'), resumo + (visiveis.length
    ? `<ul class="wpp-ents">${visiveis.map(wppEntregaHtml).join('')}</ul>`
    : wppVazio(f === 'falhas' ? 'Nenhuma mensagem deixou de ser entregue.' : 'Nenhuma mensagem neste filtro.')));
}

// ---------- registro completo ----------
function wppFiltrosRegistro() {
  const f = {
    categoria: $('#wpp-categoria').value, handler: $('#wpp-handler').value, tipo: $('#wpp-tipo').value,
    desde: $('#wpp-desde').value, ate: $('#wpp-ate').value,
  };
  if (wppVePessoal) f.telefone = $('#wpp-telefone').value.replace(/\D/g, '');
  return f;
}

async function carregarWppEventos(mais = false) {
  const f = wppFiltrosRegistro();
  f.limite = WPP_LOTE;
  if (mais && wppEventos.lista.length) f.antes_id = wppEventos.lista[wppEventos.lista.length - 1].id;
  try {
    const d = await api(`/api/whatsapp/eventos?${wppQuery(f)}`);
    wppVePessoal = !!d.ve_pessoal;
    wppEventos = { lista: mais ? wppEventos.lista.concat(d.eventos) : d.eventos, mais: d.eventos.length >= WPP_LOTE, erro: null, carregado: true };
    wppValores = d.valores || wppValores;
    preencherWppSelects();
  } catch (e) {
    wppEventos = { ...wppEventos, erro: e.message, carregado: true };
  }
  desenharWppEventos();
}

function preencherWppSelects() {
  const preencher = (sel, fixas, valores, rotulo = (v) => v) => {
    const atual = sel.value;
    const opcoes = fixas + valores.map((v) => `<option value="${esc(v)}">${esc(rotulo(v))}</option>`).join('');
    if (sel._opcoes !== opcoes) {
      sel.innerHTML = opcoes;
      sel._opcoes = opcoes;
      sel.value = [...sel.options].some((o) => o.value === atual) ? atual : '';
    }
  };
  preencher($('#wpp-handler'), '<option value="">Todos os tratadores</option><option value="caixa">Caixa de entrada (sem tratador)</option>',
    wppValores.handlers || [], (v) => WPP_HANDLER[v] || v);
  preencher($('#wpp-tipo'), '<option value="">Todos os tipos</option>', wppValores.tipos || [],
    (v) => (WPP_STATUS[v] ? `${v} (${WPP_STATUS[v]})` : WPP_TIPO_MSG[v] ? `${v} (${WPP_TIPO_MSG[v]})` : v));
}

function wppResultado(ev) {
  if (ev.estado === 'erro') return `<span class="selo erro" title="${esc(ev.erro || '')}">não gravada</span>`;
  if (ev.estado === 'processando') return wppSelo('tratando', 'alerta');
  if (ev.categoria === 'status') return ev.tipo === 'failed' ? wppSelo('falhou', 'erro') : wppSelo(WPP_STATUS[ev.tipo] || ev.tipo);
  if (!ev.resultado) return '';
  const [rot, nivel] = WPP_RESULTADO[ev.resultado] || [String(ev.resultado).toLowerCase().replace(/_/g, ' '), ''];
  return wppSelo(rot, nivel);
}

function wppConteudo(ev) {
  const partes = [];
  if (ev.payload) partes.push(`<code>${esc(ev.payload)}</code>`);
  if (wppVePessoal && ev.texto) partes.push(`<span class="wpp-texto" title="${esc(ev.texto)}">${esc(ev.texto)}</span>`);
  if (ev.erro && ev.estado !== 'erro') partes.push(`<span class="wpp-sub erro">${esc(ev.erro)}</span>`);
  return partes.join(' ') || '<span class="suave">—</span>';
}

function desenharWppEventos() {
  const d = wppEventos;
  if (!d.carregado) return;
  if (d.erro) {
    trocarHtml($('#wpp-eventos'), `<div class="caixa erro">${esc(d.erro)}</div>`);
    return;
  }
  const pessoal = wppVePessoal;
  if (!d.lista.length) {
    trocarHtml($('#wpp-eventos'), wppVazio('Nenhum evento com esses filtros.'));
    return;
  }
  const linhas = d.lista.map((ev) => {
    let quem;
    if (ev.handler) quem = esc(WPP_HANDLER[ev.handler] || ev.handler);
    else if (ev.categoria === 'status') quem = `<span class="wpp-sub suave">mensagem de</span>${esc(ev.origem === 'outro' ? 'bots' : (WPP_HANDLER[ev.origem] || ev.origem || ''))}`;
    else quem = '<span class="suave">—</span>';
    return `<tr>
      <td>${wppHora(ev.quando)}${ev.wamid ? `<span class="wpp-sub suave wpp-wamid" title="Identificador da mensagem">${esc(ev.wamid.slice(-10))}</span>` : ''}</td>
      <td><strong>${esc(WPP_CATEGORIA[ev.categoria] || ev.categoria)}</strong><span class="wpp-sub suave">${esc(ev.categoria === 'status' ? '' : (WPP_TIPO_MSG[ev.tipo] || ev.tipo || ''))}</span></td>
      <td>${quem}</td>
      ${pessoal ? `<td>${wppFone(ev.telefone_final) || '<span class="suave">—</span>'}${ev.nome_perfil ? `<span class="wpp-sub suave" title="Nome no perfil do WhatsApp">${esc(ev.nome_perfil)}</span>` : ''}</td>` : ''}
      <td class="wpp-conteudo">${wppConteudo(ev)}</td>
      <td>${wppResultado(ev)}</td>
    </tr>`;
  }).join('');
  trocarHtml($('#wpp-eventos'), `<div class="wpp-rolagem"><table class="tabela wpp-tabela"><thead><tr>
      <th>Quando</th><th>Evento</th><th>Tratador / origem</th>${pessoal ? '<th>Telefone</th>' : ''}<th>Conteúdo</th><th>Resultado</th>
    </tr></thead><tbody>${linhas}</tbody></table></div>
    ${d.mais ? '<div class="wpp-mais"><button class="btn pequeno" data-wpp="mais-registro">Carregar mais antigos</button></div>' : ''}
    ${pessoal ? '' : '<p class="suave wpp-nota">Seu perfil (Leitura) não mostra telefone nem texto das mensagens.</p>'}`);
  $('#wpp-eventos-sub').textContent = `${wppPlural(d.lista.length, 'evento', 'eventos')} na tela, um por linha, para análise. Guardados por 30 dias no serviço.`;
}

// ---------- templates ----------
async function carregarWppTemplates(forcar = false) {
  try {
    wppTemplates = await api(`/api/whatsapp/templates${forcar ? '?forcar=1' : ''}`);
  } catch (e) {
    wppTemplates = null;
    trocarHtml($('#wpp-templates'), `<div class="caixa erro">${esc(e.message)}</div>`);
    return;
  }
  const lista = wppTemplates.templates || [];
  $('#wpp-templates-sub').textContent = `${wppPlural(lista.length, 'modelo', 'modelos')} na conta do WhatsApp · lido da Meta ${dataHora(wppTemplates.lido_em)} · só leitura`;
  trocarHtml($('#wpp-templates'), lista.length ? `<div class="wpp-templates">${lista.map((t) => {
    const [rotulo, nivel] = WPP_TEMPLATE_STATUS[t.status] || [t.status, ''];
    return `<div class="wpp-template"><code>${esc(t.nome)}</code>
      <span class="suave">${esc(WPP_CATEGORIA_TEMPLATE[t.categoria] || t.categoria)} · ${esc(t.idioma)}</span>${wppSelo(rotulo, nivel)}</div>`;
  }).join('')}</div>` : wppVazio('Nenhum template na conta.'));
}

// ---------- eventos da tela ----------
$('#aba-whatsapp').addEventListener('click', (ev) => {
  const sub = ev.target.closest('[data-wpp-sub]');
  if (sub) { abrirSubWpp(sub.dataset.wppSub); return; }
  const ir = ev.target.closest('[data-wpp-ir]');
  if (ir) {
    abrirSubWpp(ir.dataset.wppIr, ir.dataset.wppIrFiltro || null);
    $('.wpp-painel').scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }
  const chip = ev.target.closest('[data-wpp-filtro]');
  if (chip) { definirFiltroWpp(chip.dataset.wppFiltro, chip.dataset.valor); return; }
  const conv = ev.target.closest('[data-wpp-conversa]');
  if (conv) { abrirWppConversa(Number(conv.dataset.wppConversa)); return; }
  const b = ev.target.closest('[data-wpp]');
  if (!b || b.disabled) return;
  const acao = b.dataset.wpp;
  if (acao === 'perguntas') { carregarWppPerguntas(); carregarWppResumo(); }
  else if (acao === 'conversa-atualizar') { carregarWppConversa(); carregarWppConversas(); }
  else if (acao === 'conversa-voltar') abrirWppConversa(null); // sem conversa aberta: nada fica marcado como lido
  else if (acao === 'mensagens') carregarWppMensagens();
  else if (acao === 'mais-mensagens') carregarWppMensagens(true);
  else if (acao === 'entregas') carregarWppEntregas();
  else if (acao === 'templates') carregarWppTemplates(true);
  else if (acao === 'mais-registro') carregarWppEventos(true);
  else if (acao === 'responder') { wppResponder = { id: Number(b.dataset.id), passo: 'escolher' }; desenharWppPerguntas(); }
  else if (acao === 'escolher') { wppResponder = { ...wppResponder, passo: 'confirmar', resposta: b.dataset.resposta }; desenharWppPerguntas(); }
  else if (acao === 'voltar') { wppResponder = { ...wppResponder, passo: 'escolher' }; desenharWppPerguntas(); }
  else if (acao === 'cancelar') { wppResponder = null; desenharWppPerguntas(); }
  else if (acao === 'confirmar') confirmarWppResposta();
  if (['responder', 'escolher', 'voltar'].includes(acao)) {
    const alvo = $('#wpp-perguntas .wpp-confirma button');
    if (alvo) alvo.focus();
  }
});
$('#wpp-filtros').addEventListener('submit', (ev) => { ev.preventDefault(); carregarWppEventos(); });
['#wpp-categoria', '#wpp-handler', '#wpp-tipo', '#wpp-desde', '#wpp-ate'].forEach((s) => $(s).addEventListener('change', () => carregarWppEventos()));
let wppBuscaTimer = null;
$('#wpp-msg-telefone').addEventListener('input', () => { clearTimeout(wppBuscaTimer); wppBuscaTimer = setTimeout(() => carregarWppMensagens(), 400); });
$('#wpp-horas').value = ['24', '72', '168'].includes(lembrar('wpp-horas', '24')) ? lembrar('wpp-horas', '24') : '24';
$('#wpp-horas').addEventListener('change', () => { guardar('wpp-horas', $('#wpp-horas').value); carregarWppPerguntas(); });

// chat
$('#wpp-conv-busca').addEventListener('input', () => { wppFiltroConversas.busca = $('#wpp-conv-busca').value.trim(); desenharWppConversas(); });
$('#wpp-chat-form').addEventListener('submit', (ev) => { ev.preventDefault(); enviarWppChat(); });
$('#wpp-chat-texto').addEventListener('input', () => { ajustarWppTexto(); atualizarWppCompositor(); });
$('#wpp-chat-texto').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); enviarWppChat(); }
});
// arquivo que o serviço não conseguiu baixar da Meta: troca o player quebrado por um aviso (eventos de mídia não sobem)
$('#aba-whatsapp').addEventListener('error', (ev) => {
  const el = ev.target;
  if (!el.matches || !el.matches('.wpp-audio, .wpp-video, .wpp-img') || el.dataset.falhou) return;
  el.dataset.falhou = '1';
  const alvo = el.closest('.wpp-img-link') || el;
  alvo.insertAdjacentHTML('afterend', '<span class="wpp-sub erro">Não foi possível baixar o arquivo da Meta (ele pode ter expirado).</span>');
  alvo.hidden = true;
}, true);
$('#wpp-chat-msgs').addEventListener('scroll', () => {
  const c = $('#wpp-chat-msgs');
  wppNoFim = c.scrollHeight - c.scrollTop - c.clientHeight < 60;
});
['load', 'loadedmetadata'].forEach((tipo) => $('#wpp-chat-msgs').addEventListener(tipo, () => {
  if (wppNoFim) wppRolarAoFim();
}, true));
// redesenho adiado enquanto um áudio tocava
['pause', 'ended'].forEach((tipo) => $('#wpp-chat-msgs').addEventListener(tipo, () => {
  if (wppRedesenharChat && !wppMidiaTocando()) desenharWppConversa();
}, true));

// A cada 30 s com a aba aberta: estado, perguntas (a confirmação aberta continua: o estado fica em wppResponder) e a
// subaba visível — listas só se a pessoa não carregou páginas antigas.
setInterval(() => {
  if (document.hidden || abaAtual !== 'whatsapp') return;
  carregarWppResumo();
  if (!wppEnviando) carregarWppPerguntas();
  if (wppSub !== 'conversas') carregarWppConversas();
  if (wppSub === 'mensagens' && wppMensagens.lista.length <= WPP_LOTE) carregarWppMensagens();
  else if (wppSub === 'entregas') carregarWppEntregas();
  else if (wppSub === 'registro' && wppEventos.lista.length <= WPP_LOTE) carregarWppEventos();
}, 30000);

// Conversas abertas: a lista a cada 10 s e a conversa a cada 5 s (quase em tempo real; o serviço é local).
let wppTiqueChat = 0;
setInterval(() => {
  if (document.hidden || abaAtual !== 'whatsapp' || wppSub !== 'conversas') return;
  wppTiqueChat += 1;
  if (wppConversaId && !wppEnviandoChat) carregarWppConversa();
  if (wppTiqueChat % 2 === 0) carregarWppConversas();
}, 5000);

// A aba pode ter ficado guardada como a última aberta (painel.js abriu antes deste arquivo carregar).
if (abaAtual === 'whatsapp') abrirAbaWhatsapp();
