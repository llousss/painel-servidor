'use strict';
// Aba "WhatsApp" (whatsapp_gateway.py → API interna do serviço wpp-gateway). No topo, o estado em uma linha e o que
// precisa da pessoa agora; embaixo, quatro seções: Perguntas (ao motorista, com resposta manual: operador/admin),
// Conversas (chat: operador/admin), Entregas (falhas primeiro) e Diagnóstico (estado do serviço, mensagens recebidas,
// registro completo e modelos da Meta). O perfil leitura não recebe telefone, texto das mensagens nem nome do
// motorista (o servidor nem manda) nem abre Conversas e arquivos.
// Usa api/aviso/esc/$/$$/data/dataHora/desde/numero/trocarHtml/umaPorVez/guardar/lembrar/abaAtual do painel.js.

const WPP_SUBS = ['perguntas', 'conversas', 'entregas', 'diagnostico'];
const WPP_DIAGS = ['servico', 'mensagens', 'registro', 'modelos'];
const WPP_SUB_ANTIGA = { mensagens: 'mensagens', registro: 'registro', templates: 'modelos' }; // subabas de antes de dez/2026
const WPP_LOTE = 200;
const WPP_LOTE_STATUS = 500;

let wppSub = lembrar('wpp-sub', 'perguntas');
let wppDiag = WPP_SUB_ANTIGA[wppSub] || lembrar('wpp-diag', 'servico');
if (WPP_SUB_ANTIGA[wppSub]) wppSub = 'diagnostico';
if (!WPP_SUBS.includes(wppSub)) wppSub = 'perguntas';
if (!WPP_DIAGS.includes(wppDiag)) wppDiag = 'servico';
let wppVePessoal = false;
let wppResumo = null;
let wppGatewayOk = null; // hora da última leitura em que o serviço respondeu
let wppPerguntas = null;
let wppFalhas = { lista: [], horas: 24, completo: true, erro: null, carregado: false };
let wppMensagens = { lista: [], mais: false, erro: null, carregado: false };
let wppFalhasPeriodo = null; // as de 3 ou 7 dias (as de 24 h são wppFalhas, as mesmas do topo)
let wppStatus = { lista: [], mais: false, erro: null, carregado: false };
let wppEventos = { lista: [], mais: false, erro: null, carregado: false };
let wppValores = { tipos: [], handlers: [] };
let wppTemplates = null;
let wppResponder = null; // { id, resposta }: a confirmação aberta na lista de perguntas
let wppEnviando = false;
// As listas abrem sempre no que pede ação: o filtro não fica guardado de um dia para o outro.
const wppFiltro = { perguntas: 'aguardando', conversas: 'esperando', mensagens: 'caixa', entregas: 'falhas' };
const wppEnt = { horas: 24, origem: 'todas' }; // período e origem das entregas
const wppPerfil = (nome) => document.body.classList.contains(`perfil-${nome}`);
const wppPodeConversas = () => !wppPerfil('leitura');

// ---------- textos ----------
const WPP_ENVIO = {
  P: ['Na fila de envio', ''], E: ['Pergunta enviada', 'ok'], F: ['Não foi entregue (3 tentativas)', 'erro'],
  C: ['Não saiu a tempo', 'alerta'],
};
// Por que a mensagem não chegou, pelo código da Meta: [motivo, o que fazer, é assunto do TI?].
// No assunto do TI, quem não é Admin lê "Avise o TI".
const WPP_ERROS_META = {
  131026: ['O número não recebe mensagens (sem WhatsApp, app desatualizado ou bloqueou a empresa).', 'Ligue e confira o celular no cadastro.'],
  131047: ['Passou de 24 h desde a última mensagem do contato: o WhatsApp só deixa mandar modelo aprovado.', 'Ligue ou espere ele escrever de novo.'],
  131049: ['A Meta segurou a mensagem para não cansar o contato (limite de mensagens da empresa).', 'Não reenvie agora. Se for urgente, ligue.'],
  131050: ['O contato pediu para não receber mensagens desta empresa.', 'Fale com ele por telefone.'],
  131048: ['Envio limitado pela Meta (muitas mensagens marcadas como spam).', 'Veja a qualidade do número no Gerenciador do WhatsApp.', true],
  131056: ['Muitas mensagens seguidas para o mesmo número.', 'Espere alguns minutos antes de mandar outra.'],
  130429: ['A conta passou do limite de envios por segundo.', 'Espere alguns minutos. Se for urgente, ligue.'],
  130472: ['Número em teste da Meta: a mensagem não é entregue de propósito.', 'Se for urgente, ligue.'],
  131051: ['Tipo de mensagem não suportado.', 'Veja o tipo que o sistema mandou no Registro completo.', true],
  131052: ['Problema com o arquivo da mensagem.', 'Confira o arquivo mandado pelo sistema.', true],
  131053: ['Problema com o arquivo da mensagem.', 'Confira o arquivo mandado pelo sistema.', true],
  131000: ['Erro da Meta sem detalhe.', 'Se for urgente, ligue. Se repetir, avise o TI.'],
  131005: ['A conta não tem permissão para este envio.', 'Confira as permissões do token da Meta.', true],
  131008: ['Faltou informação no modelo da mensagem.', 'Confira os campos que o sistema manda para o modelo.', true],
  131009: ['Informação inválida no modelo da mensagem.', 'Confira os campos que o sistema manda para o modelo.', true],
  131031: ['Conta do WhatsApp Business bloqueada pela Meta.', 'Abra o Gerenciador do WhatsApp e veja o motivo do bloqueio.', true],
  131042: ['Problema de pagamento na conta do WhatsApp Business.', 'Confira o pagamento no Gerenciador do WhatsApp.', true],
  132000: ['A quantidade de campos do modelo não confere.', 'Confira os campos que o sistema manda para o modelo.', true],
  132001: ['O modelo da mensagem não existe ou não está aprovado.', 'Veja a situação dele em Diagnóstico, Modelos da Meta.', true],
  132015: ['Modelo de mensagem pausado pela Meta.', 'Veja a situação dele em Diagnóstico, Modelos da Meta.', true],
  132016: ['Modelo de mensagem desativado pela Meta.', 'Veja a situação dele em Diagnóstico, Modelos da Meta.', true],
  368: ['Conta temporariamente bloqueada por política da Meta.', 'Abra o Gerenciador do WhatsApp e veja o motivo do bloqueio.', true],
};
function wppMotivo(erro) {
  const texto = String(erro || '');
  let achado;
  if (!texto) achado = ['A Meta não informou o motivo.', 'Se for urgente, ligue.'];
  else if (/telefone inválido/i.test(texto)) achado = ['O celular no cadastro do motorista é inválido.', 'Ligue e corrija o celular no cadastro.'];
  else if (/^falha de rede/i.test(texto)) achado = ['Sem conexão com a Meta na hora do envio.', 'Se for urgente, ligue. Se repetir, avise o TI.'];
  else {
    const codigo = (texto.match(/\b\d{3,6}\b/g) || []).find((c) => WPP_ERROS_META[c]);
    achado = WPP_ERROS_META[codigo] || ['A Meta não entregou a mensagem.', 'Se for urgente, ligue. Se repetir, avise o TI.'];
  }
  const [motivo, fazer, doTi] = achado;
  return { motivo, fazer: doTi && !wppPerfil('admin') ? 'Avise o TI. Se for urgente, ligue.' : fazer };
}
// O erro como a Meta mandou: só para o Admin
const wppTecnico = (texto) => (texto && wppPerfil('admin') ? `<span class="wpp-tec">${esc(texto)}</span>` : '');

// ALERTA_HORA: o alerta da hora da pergunta (ALERTA_1H/2H/3H da visita); sem a coluna (SP antiga), vale o ALERTA_3H
const WPP_ALERTA_HORA = {
  P: ['ainda não completou a hora', ''], W: ['esperando a resposta', 'alerta'],
  E: ['e-mail ao cliente enviado', ''], R: ['motorista chamado (SIM): sem e-mail', 'ok'],
  N: ['liberado, veículo já tinha saído', ''], X: ['hora pulada, sem e-mail', ''],
  S: ['sem resposta: sem e-mail ao cliente', ''], I: ['pergunta não chegou: aviso só interno', 'alerta'],
};
const WPP_SAIDA = {
  P: ['aguardando a saída', ''], R: ['sem cobrança (SIM)', 'ok'], E: ['e-mail de saída enviado (cobra)', 'alerta'],
  N: ['saída sem e-mail', ''], X: ['visita repetida', ''], F: ['sem posição do GPS', 'alerta'],
};
const WPP_TIPO_MSG = {
  TEXTO: 'Texto', BOTAO: 'Botão', LISTA: 'Lista', image: 'Foto', audio: 'Áudio', video: 'Vídeo', document: 'Documento',
  sticker: 'Figurinha', location: 'Localização', reaction: 'Reação', contacts: 'Contato', unsupported: 'Não suportado',
  lembrete_raio: 'Lembrete', template: 'Modelo', texto: 'Texto',
};
const WPP_TIPOS_ARQUIVO = ['image', 'audio', 'video', 'document', 'sticker'];
// bots que mandam direto pela Meta e avisam o wpp-gateway de cada envio (handler do envio / origem do status)
const WPP_BOTS = { prog_veic: 'PROG_VEIC', desloc_vazio: 'DESLOC_VAZIO', sm_envia: 'SM-ENVIA' };
const WPP_HANDLER = { pergunta_raio: 'Pergunta ao motorista', chat: 'Conversa (painel)', ...WPP_BOTS };
// selos curtos; o texto completo dos resultados da resposta fica em RESULTADOS_RESPOSTA (app.py)
const WPP_RESULTADO = {
  REGISTRADA: ['resposta registrada', 'ok'], JA_RESPONDIDA: ['já respondida ou visita com SIM', ''],
  PRAZO_ENCERRADO: ['prazo encerrado, não vale', 'alerta'], EXPIRADA: ['pergunta com mais de 24 h', 'alerta'],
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
const wppNome = (n) => String(n || '').toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase())
  .replace(/\s(D[aeo]s?|E)(?=\s)/g, (m) => m.toLowerCase()); // "da", "de", "dos"... minúsculos
// nome do cadastro do ERP web (os bots mandam) ou, sem ele, o do perfil do WhatsApp (o que a pessoa pôs no app): só
// chega para operador/admin
function wppNomeDe(x) {
  // o cadastro vem em maiúsculas ("JOAO DA SILVA"); o que não vem ("Operacional (cópia dos bots)") fica como está
  const n = x && x.nome_contato;
  if (n) return { nome: n === n.toUpperCase() ? wppNome(n) : n, fonte: 'Nome no cadastro do ERP web' };
  if (x && x.nome_perfil) return { nome: x.nome_perfil, fonte: 'Nome no perfil do WhatsApp' };
  return { nome: '', fonte: '' };
}
const wppContato = (x, final) => {
  const { nome, fonte } = wppNomeDe(x);
  return nome ? `<strong title="${esc(fonte)}">${esc(nome)}</strong>${final ? ` <span class="suave">${wppFone(final)}</span>` : ''}`
    : (final ? `<strong>${wppFone(final)}</strong>` : '');
};
// envio de bot sem o texto montado (o serviço ainda não leu o modelo na Meta): os campos que foram no modelo
function wppCamposBot(x) {
  const p = (x && x.parametros) || {};
  const campos = [...(p.cabecalho || []), ...(p.corpo || [])].filter((v) => String(v).trim());
  return campos.length ? `${x.template ? `Modelo ${x.template}: ` : ''}${campos.join(' · ')}` : '';
}
const wppIniciais = (nome) => String(nome || '').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/).filter(Boolean)
  .slice(0, 2).map((p) => p[0].toUpperCase()).join('');
const wppPlural = plural; // painel.js

// ---------- leituras ----------
// Toda leitura da aba passa por wppLer: cada lista tem o seu ritmo, a hora da última que deu certo e o erro atual.
// - Sem novidade, o servidor responde 304 e volta o mesmo objeto de antes (memória da página, nunca cache em disco).
// - Falhou: a espera dobra a cada falha (até 2 min); o que já estava na tela fica, com a hora em que foi lido.
// - Trocou o filtro com a leitura anterior no caminho: só a resposta do último pedido vale (a velha devolve null).
const WPP_ESPERA_MAX = 120000;
const wppLeituras = {};
const wppLeitura = (lista) => wppLeituras[lista]
  || (wppLeituras[lista] = { pedido: 0, falhas: 0, proxima: 0, espera: 0, quando: null, erro: null, memoria: null, voando: null });

function wppCada(lista) {
  if (lista === 'conversa') return 8000;
  if (lista === 'conversas' && wppSub === 'conversas') return 10000;
  return lista === 'falhas' || lista === 'falhas-periodo' || abaAtual !== 'whatsapp' ? 60000 : 30000;
}
const wppVence = (lista) => Date.now() >= wppLeitura(lista).proxima;

// opcoes: novo = não aproveita um pedido igual que ainda está no caminho; falhou(dados) = erro que veio num 200;
// timeout. Devolve { dados, erro } ou null (resposta velha).
function wppLer(lista, caminho, { novo = false, falhou = null, timeout } = {}) {
  const l = wppLeitura(lista);
  if (l.voando && l.voando.caminho === caminho && !novo) return l.voando.promessa;
  if (!l.memoria || l.memoria.caminho !== caminho) l.memoria = { caminho, etag: null, dados: null };
  const { memoria } = l;
  const inicio = Date.now();
  l.pedido += 1;
  const meu = l.pedido;
  const promessa = (async () => {
    let dados = null;
    let erro = null;
    try {
      dados = await api(caminho, { memoria, timeout });
      if (falhou) erro = falhou(dados);
    } catch (e) { erro = e.message; }
    if (l.pedido !== meu) return null;
    l.voando = null;
    l.erro = erro;
    l.falhas = erro ? l.falhas + 1 : 0;
    if (!erro) l.quando = new Date();
    l.espera = Math.min(wppCada(lista) * 2 ** l.falhas, WPP_ESPERA_MAX);
    l.proxima = inicio + l.espera - 1000; // 1 s de folga: o tique é de 5 s
    return { dados, erro };
  })();
  l.voando = { caminho, promessa };
  return promessa;
}

const wppHoraDe = (d) => (d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '');
// Causa técnica (porta, token, HTTP) só para o Admin; para os outros, a frase simples.
const wppErroSimples = (msg) => (!wppPerfil('admin') && /WPP|token|HTTP|porta|Rota|serviço/i.test(msg || '')
  ? 'O WhatsApp não respondeu ao painel.' : msg);
// Lista que falhou: com dados antigos, uma faixa com a hora deles (se o topo já não estiver avisando); sem dados, o
// erro no lugar da lista, com o botão de tentar de novo.
function wppFaixa(lista) {
  const l = wppLeitura(lista);
  if (!l.erro || wppEstado().parado) return '';
  return `<div class="caixa alerta wpp-faixa">Não deu para atualizar esta lista${l.quando ? `: o que está aqui é das ${wppHoraDe(l.quando)}` : ''}. ${esc(wppErroSimples(l.erro))} O painel tenta de novo sozinho.</div>`;
}
const wppSemDados = (erro) => `<div class="erro-carga"><p><strong>Não deu para carregar.</strong></p><p class="suave">${esc(wppErroSimples(erro))}</p>
  <button type="button" class="btn pequeno" data-wpp="atualizar">Tentar de novo</button></div>`;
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

// ---------- listas que mudam item a item ----------
// itens = [{ k, html }], um elemento por item. Só quem mudou é trocado: rolagem, seleção, foco e áudio dos outros ficam.
// Item com áudio ou vídeo tocando espera a próxima vez.
const wppTocando = (el) => [...el.querySelectorAll('audio, video')].some((m) => !m.paused && !m.ended);
function wppItens(ul, itens) {
  const antes = new Map([...ul.children].map((el) => [el.dataset.k, el]));
  const ficam = new Set(itens.map((i) => String(i.k)));
  [...ul.children].forEach((el) => { if (!ficam.has(el.dataset.k)) el.remove(); });
  let ref = ul.firstElementChild;
  itens.forEach(({ k, html }) => {
    let el = antes.get(String(k));
    if (!el || (el._html !== html && !wppTocando(el))) {
      const t = document.createElement('template');
      t.innerHTML = html;
      const novo = t.content.firstElementChild;
      novo.dataset.k = k;
      novo._html = html;
      if (el) {
        if (el === ref) ref = novo;
        el.replaceWith(novo);
      }
      el = novo;
    }
    if (el === ref) ref = ref.nextElementSibling;
    else ul.insertBefore(el, ref);
  });
}

// Se o redesenho trocou o item em que o foco estava, devolve o foco ao mesmo botão dele (ou à própria lista).
function wppComFoco(caixa, desenhar) {
  const ativo = caixa.contains(document.activeElement) && document.activeElement !== caixa ? document.activeElement : null;
  const item = ativo && ativo.closest('[data-k]');
  const assinatura = ativo && ativo.cloneNode(false).outerHTML;
  desenhar();
  if (!ativo || document.activeElement === ativo) return;
  const mesmo = item && [...caixa.querySelectorAll('[data-k]')].find((el) => el.dataset.k === item.dataset.k);
  const iguais = mesmo ? [...mesmo.querySelectorAll(ativo.tagName)] : [];
  (iguais.find((el) => el.cloneNode(false).outerHTML === assinatura) || iguais[0] || caixa).focus({ preventScroll: true });
}

// ---------- abrir a aba e as seções ----------
function abrirAbaWhatsapp() {
  carregarWppResumo();
  carregarWppPerguntas();
  carregarWppFalhas();
  if (wppSub !== 'conversas') carregarWppConversas(); // o topo conta quem espera resposta
  abrirSubWpp(wppSub);
}

function abrirSubWpp(nome, filtro = null) {
  wppSub = WPP_SUBS.includes(nome) && (nome !== 'conversas' || wppPodeConversas()) ? nome : 'perguntas';
  guardar('wpp-sub', wppSub);
  $$('.wpp-subaba').forEach((b) => {
    const ativa = b.dataset.wppSub === wppSub;
    b.classList.toggle('ativa', ativa);
    b.setAttribute('aria-selected', String(ativa));
    b.tabIndex = ativa ? 0 : -1; // setas trocam de seção; Tab segue para o conteúdo
  });
  $$('.wpp-secao').forEach((s) => { s.hidden = s.id !== `wpp-sub-${wppSub}`; });
  if (filtro) definirFiltroWpp(wppSub, filtro, false);
  if (wppSub === 'diagnostico') abrirDiagWpp(wppDiag);
  else carregarSubWpp();
}

function abrirDiagWpp(nome) {
  wppDiag = nome;
  guardar('wpp-diag', nome);
  $$('[data-wpp-diag]').forEach((b) => {
    b.classList.toggle('ativo', b.dataset.wppDiag === nome);
    b.setAttribute('aria-pressed', String(b.dataset.wppDiag === nome));
  });
  $$('.wpp-diag').forEach((s) => { s.hidden = s.id !== `wpp-diag-${nome}`; });
  carregarSubWpp();
}

function carregarSubWpp() {
  if (wppSub === 'perguntas') desenharWppPerguntas();
  else if (wppSub === 'conversas') {
    $('#wpp-chat').classList.toggle('aberta', !!wppConversaId);
    desenharWppConversas();
    desenharWppConversa(true);
    carregarWppConversas();
    carregarWppConversa({ tudo: true, rolar: true });
  } else if (wppSub === 'entregas') carregarWppEntregas();
  else if (wppDiag === 'servico') desenharWppServico();
  else if (wppDiag === 'mensagens') carregarWppMensagens();
  else if (wppDiag === 'registro') carregarWppEventos();
  else if (!wppTemplates) carregarWppTemplates();
}

// Botão "Atualizar" do topo: relê o topo e a seção aberta, sem esperar o ritmo de cada lista.
function atualizarWpp() {
  carregarWppResumo();
  carregarWppPerguntas();
  carregarWppFalhas();
  carregarWppConversas();
  if (wppSub === 'conversas') carregarWppConversa({ tudo: true });
  else if (wppSub === 'entregas') carregarWppEntregas();
  else if (wppSub === 'diagnostico' && wppDiag === 'mensagens') carregarWppMensagens();
  else if (wppSub === 'diagnostico' && wppDiag === 'registro') carregarWppEventos();
}

function definirFiltroWpp(sub, valor, redesenhar = true) {
  wppFiltro[sub] = valor;
  if (!redesenhar) return;
  if (sub === 'perguntas') desenharWppPerguntas();
  else if (sub === 'conversas') desenharWppConversas();
  else if (sub === 'mensagens') desenharWppMensagens();
  else if (sub === 'entregas') carregarWppEntregas();
}

function chipsWpp(sub, opcoes) {
  if (!opcoes.some(([v]) => v === wppFiltro[sub])) wppFiltro[sub] = opcoes[0][0];
  trocarHtml($(`#wpp-chips-${sub}`), opcoes.map(([valor, rotulo, n]) =>
    `<button type="button" class="chip ${wppFiltro[sub] === valor ? 'ativo' : ''}" aria-pressed="${wppFiltro[sub] === valor}" data-wpp-filtro="${sub}" data-valor="${esc(valor)}">${esc(rotulo)}${n != null ? ` <span class="n">${numero(n)}</span>` : ''}</button>`).join(''));
}

// ---------- estado e o que precisa de você ----------
async function carregarWppResumo() {
  const antes = wppResumo && !!wppResumo.gateway;
  // o painel responde 200 mesmo com o serviço fora do ar: conta como falha para espaçar as tentativas
  const r = await wppLer('resumo', '/api/whatsapp/resumo', { falhou: (d) => (d.gateway ? null : d.erro || 'sem resposta') });
  if (!r) return;
  if (r.dados) {
    wppResumo = r.dados;
    wppVePessoal = !!r.dados.ve_pessoal;
    if (r.dados.gateway) wppGatewayOk = new Date();
    // voltou a responder: as listas que estavam esperando a próxima tentativa leem já
    if (r.dados.gateway && antes === false) Object.values(wppLeituras).forEach((l) => { if (l.erro) l.proxima = 0; });
  }
  desenharWppTopo();
  if (wppSub === 'diagnostico' && wppDiag === 'servico') desenharWppServico();
}

// Uma linha por mensagem que não chegou nas últimas 24 h (o topo e a lista mostram o mesmo número).
async function carregarWppFalhas() {
  const r = await wppLer('falhas', '/api/whatsapp/falhas?horas=24');
  if (!r) return;
  wppFalhas = r.dados ? { lista: r.dados.falhas, horas: 24, completo: r.dados.completo, erro: null, carregado: true }
    : { ...wppFalhas, erro: r.erro, carregado: true };
  desenharWppTopo();
  if (wppSub === 'entregas') desenharWppEntregas();
}

function wppPerguntasAbertas() {
  const lista = (wppPerguntas && wppPerguntas.perguntas) || [];
  return lista.filter((p) => !p.RESPOSTA && p.PODE_RESPONDER_PAINEL);
}

// ultimo_erro_ciclo = "<data ISO> <erro>" e não é apagado depois de um ciclo bom: só vale se for mais novo
function wppErroCiclo(sv) {
  const erro = sv && sv.ultimo_erro_ciclo;
  if (!erro) return null;
  const [quando, ...resto] = erro.split(' ');
  return !data(sv.ultimo_ciclo) || data(quando) > data(sv.ultimo_ciclo) ? { quando, texto: resto.join(' ') } : null;
}

// Situação em uma frase: { nivel, titulo, caixa: [nivel, html], selo, parado }. parado = os dados da tela são antigos.
function wppEstado() {
  const d = wppResumo;
  const l = wppLeitura('resumo');
  const admin = wppPerfil('admin');
  const antigos = wppGatewayOk ? ` Abaixo estão os dados das ${wppHoraDe(wppGatewayOk)}.` : '';
  const tentar = ` Nova tentativa em até ${tempo(l.espera / 1000)}.`;
  if (!d && !l.erro) return { nivel: '', titulo: 'Conferindo o WhatsApp…' };
  if (!d || (l.erro && d.gateway)) {
    return { nivel: 'alerta', parado: true, titulo: wppGatewayOk ? `Sem atualização desde ${wppHoraDe(wppGatewayOk)}` : 'Não deu para conferir o WhatsApp',
      caixa: ['alerta', `A última leitura falhou. ${esc(wppErroSimples(l.erro))}${wppGatewayOk ? ` Os números abaixo são das ${wppHoraDe(wppGatewayOk)} e podem ter mudado.` : ''}${tentar}`] };
  }
  if (d.cadastrado === false) return { nivel: 'alerta', titulo: 'WhatsApp não configurado neste servidor', caixa: ['alerta', admin ? 'O wpp-gateway não está no servicos.json.' : 'Avise o TI.'] };
  const g = d.gateway;
  if (!g) {
    const st = (d.servico && d.servico.status && d.servico.status.estado) || '';
    const causa = admin ? ` <span class="wpp-causa">Causa: ${esc(d.erro || 'sem detalhe')}${st ? ` Serviço do Windows: ${esc(st)}.` : ''} Veja os logs do wpp-gateway em Visão geral.</span>` : '';
    const ajuda = admin ? '' : ' Avise o TI. Se for urgente, ligue para o motorista.';
    if (d.token === false || /token/i.test(d.erro || '')) {
      return { nivel: 'erro', parado: true, titulo: 'O painel está sem acesso ao WhatsApp',
        caixa: ['erro', `<strong>O WhatsApp pode estar funcionando, mas o painel não consegue ler nem responder.</strong>${ajuda}${antigos}${causa}`] };
    }
    return { nivel: 'erro', parado: true, titulo: st === 'running' ? 'O WhatsApp não está respondendo' : 'WhatsApp fora do ar',
      caixa: ['erro', `<strong>${st === 'running' ? 'As perguntas podem não estar saindo e as mensagens podem não estar chegando.' : 'As perguntas não estão saindo e nenhuma mensagem está chegando.'}</strong>${ajuda}${antigos}${tentar}${causa}`] };
  }
  const erro = wppErroCiclo(g.servico);
  if (erro) {
    return { nivel: 'alerta', titulo: 'WhatsApp no ar, mas as perguntas não estão saindo',
      caixa: ['alerta', `O envio das perguntas aos motoristas está falhando (${dataHora(erro.quando)}).${admin ? ` <span class="wpp-causa">Causa: ${esc(erro.texto)}</span>` : ' Avise o TI.'}`] };
  }
  if (g.dry_run) return { nivel: 'alerta', titulo: 'WhatsApp em modo de teste', selo: ['nenhuma mensagem sai', 'alerta'] };
  return { nivel: 'ok', titulo: 'WhatsApp funcionando', selo: g.modo_validacao ? ['validação: perguntas só para o telefone de teste', 'info'] : null };
}

// Minutos até o fim do prazo (para cima), ou null se a pergunta não está correndo prazo
function wppMinutos(p) {
  const fim = data(p.PRAZO_RESPOSTA);
  if (!fim || ['F', 'C', 'P'].includes(p.STATUS)) return null;
  const min = (fim - Date.now()) / 6e4;
  return min > 0 ? Math.ceil(min) : null;
}

const wppEsperaResposta = (c) => wppSemResposta(c) && !!c.janela_aberta; // passou das 24 h: não dá mais para responder

function wppAgora() {
  const itens = [];
  const lidas = wppPerguntas && !wppPerguntas.erro;
  const abertas = wppPerguntasAbertas();
  const minutos = abertas.map(wppMinutos).filter((m) => m != null);
  const menor = minutos.length ? Math.min(...minutos) : null;
  itens.push(['perguntas', 'aguardando', lidas ? abertas.length : null, !abertas.length ? '' : menor != null && menor <= 5 ? 'erro' : 'alerta',
    abertas.length === 1 ? 'pergunta espera resposta' : 'perguntas esperam resposta',
    !abertas.length ? 'nenhuma agora' : menor != null ? `a mais urgente vence em ${menor} min` : 'nenhuma com prazo correndo', 'perguntas']);
  if (wppPodeConversas()) {
    const n = wppConversas.lista.filter(wppEsperaResposta);
    const antiga = n.map((c) => c.ultima_recebida).filter(Boolean).sort()[0];
    itens.push(['conversas', 'esperando', wppConversas.carregado && (wppConversas.lista.length || !wppConversas.erro) ? n.length : null, n.length ? 'alerta' : '',
      n.length === 1 ? 'conversa espera resposta' : 'conversas esperam resposta',
      !n.length ? 'nenhuma agora' : antiga ? `a mais antiga espera há ${desde(antiga)}` : '', 'conversas']);
  }
  const f = wppFalhas;
  itens.push(['entregas', 'falhas', f.carregado && (f.lista.length || !f.erro) ? f.lista.length : null, f.lista.length ? 'erro' : '',
    f.lista.length === 1 ? 'mensagem não entregue' : 'mensagens não entregues', 'nas últimas 24 h', 'falhas']);
  return itens.map(([sub, filtro, n, nivel, rotulo, detalhe, lista]) => {
    const erro = wppLeitura(lista).erro;
    const d = n == null ? (erro ? 'não deu para ler agora' : 'lendo…') : detalhe;
    const valor = n == null ? '—' : `${numero(n)}${sub === 'entregas' && !f.completo ? '+' : ''}`;
    return `<button type="button" class="wpp-agora-item ${n ? nivel : ''}" data-wpp-ir="${sub}" data-wpp-ir-filtro="${filtro}">
      <span class="wpp-agora-n">${valor}</span><span class="wpp-agora-rot">${rotulo}</span><span class="wpp-agora-det">${esc(d)}</span><span class="wpp-agora-ir" aria-hidden="true">Ver</span></button>`;
  }).join('');
}

let wppTituloFalado = null;
function desenharWppTopo() {
  if (abaAtual !== 'whatsapp') return;
  const e = wppEstado();
  const ev = (wppResumo && wppResumo.gateway && wppResumo.gateway.eventos_24h) || {};
  const ultima = ev.ultima_mensagem || (ev.ultimo_evento && ev.ultimo_evento.categoria === 'mensagem' ? ev.ultimo_evento.quando : null);
  trocarHtml($('#wpp-estado'), `<h2><span class="ponto ${e.nivel}" aria-hidden="true"></span>${esc(e.titulo)}</h2>
    ${e.selo ? wppSelo(...e.selo) : ''}${ultima && !e.parado ? `<span class="suave">Última mensagem recebida há ${desde(ultima)}</span>` : ''}
    <span class="wpp-topo-fim">${wppGatewayOk ? `<span class="suave">Atualizado às ${wppHoraDe(wppGatewayOk)}</span>` : ''}<button type="button" class="btn pequeno" data-wpp="atualizar">Atualizar</button></span>`);
  trocarHtml($('#wpp-aviso'), e.caixa ? `<div class="caixa ${e.caixa[0]}">${e.caixa[1]}</div>` : '');
  trocarHtml($('#wpp-agora'), wppResumo || wppLeitura('resumo').erro ? wppAgora() : '');
  // leitor de tela: só quando a situação muda, não a cada atualização
  if (wppTituloFalado && wppTituloFalado !== e.titulo) $('#wpp-fala').textContent = e.titulo;
  if (e.nivel) wppTituloFalado = e.titulo;
  $('#aba-whatsapp').classList.toggle('wpp-parado', !!e.parado);
}

function contadorWpp(id, n) {
  const el = $(id);
  el.textContent = n || '';
  el.hidden = !n;
}

// ---------- perguntas ao motorista (1 h, 2 h e 3 h no cliente) ----------
async function carregarWppPerguntas(novo = false) {
  const r = await wppLer('perguntas', `/api/whatsapp/perguntas?horas=${encodeURIComponent($('#wpp-horas').value)}`, { novo });
  if (!r) return;
  if (r.dados) {
    wppPerguntas = r.dados;
    wppVePessoal = !!r.dados.ve_pessoal;
  } else if (!wppPerguntas || wppPerguntas.erro) wppPerguntas = { erro: r.erro };
  contadorWpp('#n-whatsapp', wppPerguntas.erro ? 0 : wppPerguntasAbertas().length);
  desenharWppTopo();
  if (abaAtual === 'whatsapp' && wppSub === 'perguntas') desenharWppPerguntas();
}

function wppGrupoPergunta(p) {
  if (p.RESPOSTA) return 'respondidas';
  return p.PODE_RESPONDER_PAINEL ? 'aguardando' : 'encerradas';
}

const wppHoraPergunta = (p) => Number(p.HORA) || 3; // pergunta antiga (sem HORA) era a das 3 h

// As que esperam resposta, em ordem de urgência: quem ainda responde, quem só se acha ligando, a hora que já passou
// (a visita ainda aceita resposta) e a que nem saiu.
const WPP_GRUPOS_ABERTAS = [
  ['prazo', 'Dentro do prazo', 'a que vence antes fica em cima'],
  ['nao', 'Não chegou ao motorista', 'só dá para saber ligando'],
  ['venceu', 'O prazo da hora passou', 'a visita ainda aceita resposta'],
  ['fila', 'Ainda não saiu', 'o motorista recebe em instantes'],
];
function wppGrupoAberta(p) {
  if (p.STATUS === 'F' || p.STATUS === 'C') return 'nao';
  if (p.STATUS === 'P') return 'fila';
  const fim = data(p.PRAZO_RESPOSTA);
  return fim && fim <= Date.now() ? 'venceu' : 'prazo';
}

function wppEfeitoSemResposta(p) {
  const alerta = p.ALERTA_HORA !== undefined ? p.ALERTA_HORA : p.ALERTA_3H;
  if (alerta === 'S') return 'sem e-mail ao cliente nesta hora';
  if (alerta === 'E') return 'contou como NÃO: e-mail desta hora ao cliente';
  if (alerta === 'W') return 'o e-mail desta hora sai (ou não) na próxima execução';
  return 'sem resposta nesta hora';
}

// O que aconteceu na visita por causa da pergunta (alerta da hora e da saída)
function wppEfeito(p) {
  if (!p.GRUPOS) return '';
  const item = (rotulo, mapa, cod) => {
    if (!cod) return '';
    const [texto, nivel] = mapa[cod] || [cod, ''];
    return `<span class="wpp-efeito-linha ${nivel}"><span class="wpp-efeito-rot">${rotulo}</span>${esc(texto)}</span>`;
  };
  // ALERTA_HORA = o alerta da hora desta pergunta; SP antiga (sem a coluna) só mandava o ALERTA_3H
  const temHora = 'ALERTA_HORA' in p;
  return item(`${temHora ? wppHoraPergunta(p) : 3} h`, WPP_ALERTA_HORA, temHora ? p.ALERTA_HORA : p.ALERTA_3H)
    + item('Saída', WPP_SAIDA, p.ALERTA_SAIDA)
    + (p.GRUPOS > 1 ? `<span class="wpp-sub suave">${p.GRUPOS} grupos de e-mail</span>` : '');
}

function wppPerguntaQuem(p, extra = '') {
  const pessoa = wppVePessoal ? ` · ${esc(wppNome(p.NOME_MOTORISTA) || 'motorista sem nome')} <span class="suave">${wppFone(p.TELEFONE_FINAL)}</span>` : '';
  const passos = [p.DATA_CHEGADA ? `chegou ${dataHora(p.DATA_CHEGADA)}` : '', p.DATA_ENVIO ? `enviada ${dataHora(p.DATA_ENVIO)}` : '',
    `pergunta nº ${esc(p.ID)}`, p.ID_VISITA && p.ID_VISITA !== p.ID ? `visita nº ${esc(p.ID_VISITA)}` : ''].filter(Boolean).join(' · ');
  return `<div class="wpp-perg-quem"><strong>${esc(p.CODVEI || 'sem placa')}</strong>${pessoa} · ${wppOperacao(p.TIPO_OPERACAO)}
    <span class="wpp-perg-cliente">${esc(p.RAZSOC_CLIENTE || 'cliente não informado')} · pergunta das ${wppHoraPergunta(p)} h</span>${extra}
    <span class="wpp-perg-passos">${passos}</span></div>`;
}

function wppPrazoCaixa(p, grupo) {
  const caixa = (nivel, forte, fraco, texto = true) => `<div class="wpp-falta ${nivel}${texto ? ' texto' : ''}"><strong>${forte}</strong><span>${fraco}</span></div>`;
  if (grupo === 'nao') return caixa('alerta', p.STATUS === 'C' ? 'Não saiu' : 'Não chegou', wppPodeConversas() ? 'ligue para ele' : 'sem aviso ao motorista');
  if (grupo === 'fila') return caixa('', 'Na fila', 'ainda não saiu');
  if (grupo === 'venceu') return caixa('', `Venceu ${wppSoHora(p.PRAZO_RESPOSTA)}`, 'ainda vale');
  const min = wppMinutos(p);
  if (min == null) return caixa('', 'Esperando', p.DATA_ENVIO ? `há ${desde(p.DATA_ENVIO)}` : 'sem prazo');
  return caixa(min <= 5 ? 'erro' : min <= 10 ? 'alerta' : '', `${min} min`, min <= 5 ? 'vence logo' : 'para vencer', false);
}

function wppConfirmacao(p) {
  const sim = wppResponder.resposta === 'SIM';
  const op = wppOperacao(p.TIPO_OPERACAO);
  const h = wppHoraPergunta(p);
  const efeito = sim
    ? 'As perguntas desta visita param: sem os próximos e-mails ao cliente e sem cobrança de estadia na saída, se ainda não saíram.'
    : `O cliente recebe o e-mail das ${h} h, se ainda não saiu. ${h < 3 ? 'A pergunta da hora seguinte sai normalmente.' : 'Na saída, vai o e-mail com o tempo cobrado.'}`;
  const naFila = p.STATUS === 'P' ? ' A pergunta não será mais enviada ao motorista.' : '';
  return `<div class="wpp-conf" role="group" tabindex="-1" aria-labelledby="wpp-conf-titulo" aria-describedby="wpp-conf-efeito">
    <p id="wpp-conf-titulo"><strong>Registrar que ${esc(p.CODVEI || 'o motorista')} ${sim ? `já foi chamado para a ${op}` : `ainda não foi chamado para a ${op}`}?</strong></p>
    <p id="wpp-conf-efeito">${efeito}${naFila} O motorista não recebe mensagem. Fica registrado no seu nome.</p>
    <div class="wpp-botoes">
      <button type="button" class="btn primario" data-wpp="confirmar" ${wppEnviando ? 'disabled' : ''}>${wppEnviando ? 'Registrando…' : sim ? 'Registrar: já foi chamado' : 'Registrar: ainda não'}</button>
      <button type="button" class="btn" data-wpp="cancelar" ${wppEnviando ? 'disabled' : ''}>Cancelar</button>
    </div></div>`;
}

function wppPerguntaAberta(p, pode) {
  const grupo = wppGrupoAberta(p);
  const aberta = wppResponder && wppResponder.id === p.ID;
  let extra = '';
  if (grupo === 'nao') extra = `<span class="wpp-sub">${esc(p.STATUS === 'C' ? 'O WhatsApp não conseguiu mandar a tempo.' : wppMotivo(p.ERRO_ENVIO).motivo)}</span>${wppTecnico(p.ERRO_ENVIO)}`;
  else if (grupo === 'venceu') extra = `<span class="wpp-sub">Sem resposta: ${wppEfeitoSemResposta(p)}.</span>`;
  const placa = esc(p.CODVEI || `pergunta ${p.ID}`);
  const botoes = pode && !aberta ? `<div class="wpp-botoes">
      <button type="button" class="btn" data-wpp="responder" data-id="${esc(p.ID)}" data-resposta="SIM" aria-label="${placa}: já foi chamado">Já foi chamado</button>
      <button type="button" class="btn" data-wpp="responder" data-id="${esc(p.ID)}" data-resposta="NAO" aria-label="${placa}: ainda não foi chamado">Ainda não</button></div>` : '';
  return `<li class="wpp-perg">${wppPrazoCaixa(p, grupo)}${wppPerguntaQuem(p, extra)}${botoes}${aberta ? wppConfirmacao(p) : ''}</li>`;
}

function wppPerguntaFechada(p) {
  let resposta;
  if (p.RESPOSTA) {
    const sim = p.RESPOSTA === 'SIM';
    const texto = wppVePessoal ? String(p.TEXTO_RESPOSTA || '') : '';
    // "painel: <login>" = quem registrou; escrevendo = o que o motorista escreveu
    const como = { BOTAO: 'pelo botão', TEXTO: `escrevendo${texto ? `: "${texto}"` : ''}`,
      PAINEL: `pelo painel${texto.startsWith('painel:') ? `, por ${texto.slice(7).trim()}` : ''}` }[p.ORIGEM_RESPOSTA] || '';
    resposta = `${wppSelo(sim ? 'já foi chamado' : 'ainda não', sim ? 'ok' : 'alerta')}<span class="wpp-sub suave">${esc(como)} ${dataHora(p.DATA_RESPOSTA)}</span>`;
  } else {
    const [envio, nivel] = WPP_ENVIO[p.STATUS] || [p.STATUS, ''];
    const prazo = p.PRAZO_RESPOSTA ? `prazo até ${dataHora(p.PRAZO_RESPOSTA)}` : '';
    const chegou = p.STATUS === 'E';
    resposta = `${wppSelo(chegou ? 'sem resposta' : envio.toLowerCase(), chegou ? '' : nivel)}<span class="wpp-sub suave">${prazo}</span>
      ${chegou ? '' : `<span class="wpp-sub">${esc(p.ERRO_ENVIO ? wppMotivo(p.ERRO_ENVIO).motivo : '')}</span>${wppTecnico(p.ERRO_ENVIO)}`}
      <span class="wpp-sub suave">Não aceita mais resposta.</span>`;
  }
  return `<li class="wpp-perg-fim">${wppPerguntaQuem(p)}<div>${resposta}</div><div class="wpp-efeito">${wppEfeito(p)}</div></li>`;
}

function desenharWppPerguntas() {
  const d = wppPerguntas;
  const caixa = $('#wpp-perguntas');
  if (!d) return;
  if (d.erro) {
    trocarHtml($('#wpp-chips-perguntas'), '');
    trocarHtml(caixa, wppSemDados(d.erro));
    return;
  }
  const lista = d.perguntas || [];
  const conta = { aguardando: 0, respondidas: 0, encerradas: 0 };
  lista.forEach((p) => { conta[wppGrupoPergunta(p)] += 1; });
  chipsWpp('perguntas', [['aguardando', 'Esperando resposta', conta.aguardando], ['respondidas', 'Respondidas', conta.respondidas],
    ['encerradas', 'Sem resposta', conta.encerradas], ['todas', 'Todas', lista.length]]);
  const filtro = wppFiltro.perguntas;
  if (wppResponder && !wppEnviando && !lista.some((p) => p.ID === wppResponder.id && p.PODE_RESPONDER_PAINEL)) {
    wppResponder = null;
    aviso('Essa pergunta deixou de aceitar resposta (alguém respondeu ou o prazo acabou).');
  }
  const visiveis = filtro === 'todas' ? lista : lista.filter((p) => wppGrupoPergunta(p) === filtro);
  const faixa = wppFaixa('perguntas');
  if (!visiveis.length) {
    const textos = { aguardando: ['Nenhuma pergunta esperando resposta', 'Os motoristas responderam ou não há ninguém parado em cliente agora.'],
      respondidas: ['Nenhuma pergunta respondida neste período'], encerradas: ['Nenhuma pergunta ficou sem resposta neste período'],
      todas: [`Nenhuma pergunta nas últimas ${d.horas} h`] };
    trocarHtml(caixa, faixa + wppVazio(...textos[filtro]));
    return;
  }
  wppComFoco(caixa, () => {
    if (filtro !== 'aguardando') {
      trocarHtml(caixa, `${faixa}<ul class="wpp-lista"></ul>`);
      wppItens(caixa.querySelector('.wpp-lista'), visiveis.map((p) => ({ k: p.ID,
        html: wppGrupoPergunta(p) === 'aguardando' ? wppPerguntaAberta(p, d.pode_responder) : wppPerguntaFechada(p) })));
      return;
    }
    trocarHtml(caixa, faixa + WPP_GRUPOS_ABERTAS.map(([g, titulo, dica]) =>
      `<section data-wpp-grupo="${g}" aria-label="${titulo}"><h3 class="wpp-grupo">${titulo} <span>${dica}</span></h3><ul class="wpp-lista"></ul></section>`).join(''));
    const prazo = (p) => (data(p.PRAZO_RESPOSTA) || data(p.DATA_ENVIO) || data(p.DATINC) || new Date(0)).getTime();
    WPP_GRUPOS_ABERTAS.forEach(([g]) => {
      const doGrupo = visiveis.filter((p) => wppGrupoAberta(p) === g).sort((a, b) => prazo(a) - prazo(b));
      const secao = caixa.querySelector(`[data-wpp-grupo="${g}"]`);
      secao.hidden = !doGrupo.length;
      wppItens(secao.querySelector('ul'), doGrupo.map((p) => ({ k: p.ID, html: wppPerguntaAberta(p, d.pode_responder) })));
    });
  });
}

function abrirWppConfirmacao(id, resposta) {
  if (wppEnviando) return;
  wppResponder = { id, resposta };
  desenharWppPerguntas();
  // o foco vai para a pergunta, não para o botão: um Enter segurado ou repetido não registra sem querer
  const conf = $('#wpp-perguntas .wpp-conf');
  if (conf) conf.focus({ preventScroll: true });
  if (conf) conf.scrollIntoView({ block: 'nearest' });
}
function fecharWppConfirmacao() {
  const id = wppResponder && wppResponder.id;
  wppResponder = null;
  desenharWppPerguntas();
  const b = id && $(`#wpp-perguntas [data-wpp="responder"][data-id="${CSS.escape(String(id))}"]`);
  if (b) b.focus();
}

async function confirmarWppResposta() {
  const r = wppResponder;
  if (!r || wppEnviando) return;
  wppEnviando = true;
  desenharWppPerguntas();
  let registrou = false;
  try {
    await api(`/api/whatsapp/perguntas/${encodeURIComponent(r.id)}/resposta`, { corpo: { resposta: r.resposta } });
    registrou = true;
    aviso(`Registrado: ${r.resposta === 'SIM' ? 'já foi chamado' : 'ainda não foi chamado'} (pergunta nº ${r.id}).`);
  } catch (e) {
    aviso(e.message, true);
  }
  // relê antes de fechar a confirmação: a lista não volta por um instante com os botões da pergunta já respondida
  await carregarWppPerguntas(true);
  wppEnviando = false;
  wppResponder = null;
  desenharWppPerguntas();
  if (registrou && wppSub === 'perguntas') $('#wpp-perguntas').focus({ preventScroll: true });
  carregarWppResumo();
}

// ---------- conversas (chat) ----------
// Uma conversa por contato (o serviço agrupa pelo telefone e manda só um id e o final). Texto livre só até 24 h depois
// da última mensagem do contato (regra da Meta). "Não lida" fica no navegador de cada um (localStorage). O rascunho
// fica só na memória da página: é texto para motorista, não vai para o disco.
//
// Conversa aberta: a cada 5 s vem só o fim (WPP_FIM eventos), que é juntado por id ao que já está na tela. Relê tudo ao
// abrir, a cada 5 min e quando o fim não basta: lacuna entre os dois, ou arquivo/mensagem mais antigos ainda em
// andamento (essas linhas mudam no lugar).
const WPP_FIM = 30;
const WPP_LIMITES = [100, 300, 500]; // "Mostrar mensagens mais antigas"; 500 eventos (com os status) é o máximo do serviço
const WPP_TUDO_CADA = 300000;
let wppConversas = { lista: [], erro: null, carregado: false };
let wppConversa = null; // resposta do serviço + limite, truncada; ou { erro }
let wppConversaId = Number(lembrar('wpp-conversa', '')) || null;
let wppLimite = WPP_LIMITES[0];
let wppTudoEm = 0;
let wppFimLido = null;
let wppEnviandoChat = false;
const wppRascunhos = {};
const wppFiltroConversas = { busca: '' };

const wppLida = (id) => Number(lembrar(`wpp-lida-${id}`, '0')) || 0;
const wppNaoLida = (c) => !!c.ultima_recebida_id && c.ultima_recebida_id > wppLida(c.id);
// o serviço diz se o contato escreveu por último (mensagem de bot não conta como resposta)
const wppSemResposta = (c) => (typeof c.esperando === 'boolean' ? c.esperando : !!c.ultimo && c.ultimo.categoria === 'mensagem');

function wppQuandoCurto(iso) {
  const d = data(iso);
  if (!d) return '';
  if (d.toDateString() === new Date().toDateString()) return wppSoHora(iso);
  if (d.toDateString() === new Date(Date.now() - 864e5).toDateString()) return 'ontem';
  return d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' });
}

function wppTextoEnvio(ev) {
  // texto do gateway: "pergunta 123 (2h) · ABC1D23 · descarga" / "lembrete da pergunta 123 (3h) · descarga"
  // (as de antes de 18/11 não têm a hora: eram só a das 3 h, "a carga/descarga já foi feita?")
  const t = String(ev.texto || '');
  // na falha (status da Meta completado com o envio dela) o tipo é "failed": vale o começo do texto
  if (ev.handler === 'pergunta_raio' && (['template', 'lembrete_raio'].includes(ev.tipo) || (ev.tipo === 'failed' && /^(lembrete da )?pergunta \d/.test(t)))) {
    const h = (t.match(/^(?:lembrete da )?pergunta \d+ \((\d)h\)/) || [])[1];
    const resto = t.replace(/^(?:lembrete da )?pergunta \d+ (?:\(\dh\) )?· /, '');
    const pergunta = h ? 'já foi chamado para a coleta/descarga?' : 'a carga/descarga já foi feita?';
    return `${t.startsWith('lembrete') ? 'Lembrete da pergunta' : 'Pergunta'} das ${h || 3} h: ${pergunta} (${resto})`;
  }
  return ev.texto || wppCamposBot(ev);
}

function wppPrevia(u) {
  if (!u) return '';
  if (u.categoria === 'envio') {
    const quem = u.handler === 'chat' ? (u.usuario || 'painel') : (WPP_BOTS[u.handler] || 'automático');
    return `<span class="suave">${esc(quem)}:</span> ${esc(wppTextoEnvio(u))}`;
  }
  const tipo = WPP_TIPO_MSG[u.tipo] || u.tipo;
  if (WPP_TIPOS_ARQUIVO.includes(u.tipo)) return `<span class="wpp-conv-tipo">${esc(tipo)}</span> ${esc(u.texto || '')}`;
  return esc(u.texto || `[${tipo}]`);
}

async function carregarWppConversas(novo = false) {
  if (!wppPodeConversas()) return;
  const r = await wppLer('conversas', '/api/whatsapp/conversas', { novo });
  if (!r) return;
  wppConversas = r.dados ? { lista: r.dados.conversas || [], erro: null, carregado: true } : { ...wppConversas, erro: r.erro, carregado: true };
  desenharWppTopo();
  if (wppSub === 'conversas') desenharWppConversas();
}

const WPP_GRUPO_CONVERSA = {
  esperando: wppEsperaResposta,
  vencidas: (c) => wppSemResposta(c) && !c.janela_aberta,
  'nao-lidas': (c) => wppNaoLida(c),
  todas: () => true,
};

function wppConversaHtml(c) {
  const { nome, fonte } = wppNomeDe(c);
  const naoLida = wppNaoLida(c);
  const ultimo = c.ultimo || {};
  const final = c.telefone_final ? wppFone(c.telefone_final) : '';
  let estado = '';
  if (wppEsperaResposta(c)) estado = `<span class="wpp-conv-espera">esperando há ${desde(c.ultima_recebida)}</span>`;
  else if (wppSemResposta(c)) estado = '<span>sem resposta, passou de 24 h</span>';
  if (wppRascunhos[c.id] && c.id !== wppConversaId) estado += '<span class="wpp-conv-rascunho">rascunho</span>';
  return `<li><button type="button" class="wpp-conv${c.id === wppConversaId ? ' ativa' : ''}${naoLida ? ' nao-lida' : ''}" data-wpp-conversa="${esc(c.id)}"${c.id === wppConversaId ? ' aria-current="true"' : ''}>
      <span class="wpp-conv-topo"><strong${fonte ? ` title="${esc(fonte)}"` : ''}>${esc(nome) || final || 'Contato'}</strong>${nome && final ? `<span class="suave">${final}</span>` : ''}<span class="wpp-conv-hora">${esc(wppQuandoCurto(ultimo.quando))}</span></span>
      <span class="wpp-conv-previa">${wppPrevia(ultimo)}</span>
      ${estado || naoLida ? `<span class="wpp-conv-estado">${estado}${naoLida ? '<span class="wpp-conv-nova">mensagem nova</span>' : ''}</span>` : ''}
    </button></li>`;
}

function desenharWppConversas() {
  const d = wppConversas;
  if (!d.carregado) return;
  const lista = d.lista;
  const alvo = $('#wpp-conversas');
  trocarHtml($('#wpp-convs-aviso'), lista.length ? wppFaixa('conversas') : '');
  if (!lista.length && d.erro) {
    trocarHtml($('#wpp-chips-conversas'), '');
    trocarHtml(alvo, `<li>${wppSemDados(d.erro)}</li>`);
    return;
  }
  const conta = (g) => lista.filter(WPP_GRUPO_CONVERSA[g]).length;
  chipsWpp('conversas', [['esperando', 'Esperando', conta('esperando')], ['vencidas', 'Passou de 24 h', conta('vencidas')],
    ['nao-lidas', 'Não lidas', conta('nao-lidas')], ['todas', 'Todas', lista.length]]);
  // quem busca quer achar a pessoa: a busca vale em todas as conversas, qualquer que seja o filtro
  const busca = wppFiltroConversas.busca.toLowerCase();
  const digitos = busca.replace(/\D/g, '');
  $('#wpp-chips-conversas').classList.toggle('wpp-buscando', !!busca);
  const visiveis = busca
    ? lista.filter((c) => `${c.nome_perfil || ''} ${c.nome_contato || ''}`.toLowerCase().includes(busca) || (digitos && String(c.telefone_final || '').includes(digitos)))
    : lista.filter(WPP_GRUPO_CONVERSA[wppFiltro.conversas]);
  if (!visiveis.length) {
    const vazio = busca ? ['Ninguém com esse nome ou final.', lista.length >= 100 ? 'A lista tem as 100 conversas mais recentes.' : ''] : {
      esperando: ['Nenhuma conversa esperando resposta', 'Escolha "Todas" para ver as anteriores.'],
      vencidas: ['Nenhuma conversa passou de 24 h sem resposta', ''], 'nao-lidas': ['Nenhuma mensagem nova', ''],
      todas: ['Nenhuma conversa nos últimos 30 dias', ''] }[wppFiltro.conversas];
    trocarHtml(alvo, `<li>${wppVazio(...vazio)}</li>`);
    return;
  }
  const itens = visiveis.map((c) => ({ k: c.id, html: wppConversaHtml(c) }));
  if (lista.length >= 100 && (busca || wppFiltro.conversas === 'todas')) itens.push({ k: 'fim', html: '<li class="wpp-convs-vazio suave">Estas são as 100 conversas mais recentes.</li>' });
  wppComFoco(alvo, () => wppItens(alvo, itens));
}

const wppTelaEstreita = () => matchMedia('(max-width: 900px)').matches; // lista ou conversa, uma por vez

function abrirWppConversa(id) {
  const antes = wppConversaId;
  wppConversaId = id;
  guardar('wpp-conversa', id || '');
  wppConversa = null;
  wppFimLido = null;
  wppTudoEm = 0;
  wppLimite = WPP_LIMITES[0];
  wppNoFim = true;
  $('#wpp-chat-texto').value = (id && wppRascunhos[id]) || '';
  ajustarWppTexto();
  $('#wpp-chat').classList.toggle('aberta', !!id);
  desenharWppConversas();
  desenharWppConversa(true);
  if (id) carregarWppConversa({ rolar: true });
  if (wppSub !== 'conversas' || !wppTelaEstreita()) return;
  // celular: a lista e a conversa trocam de lugar, e o foco vai junto
  const alvo = id ? $('#wpp-chat-topo button') : $(`#wpp-conversas [data-wpp-conversa="${Number(antes)}"]`) || $('#wpp-conversas');
  if (alvo) alvo.focus({ preventScroll: true });
  $('#wpp-chat').scrollIntoView({ block: 'start' });
}

function wppPrecisaTudo() {
  const c = wppConversa;
  if (!c || c.erro) return true;
  const passou = Date.now() - wppTudoEm;
  if (passou > WPP_TUDO_CADA) return true;
  return passou > 30000 && c.eventos.slice(0, -WPP_FIM).some((ev) => ev.estado === 'processando'
    || (ev.tem_midia && !ev.midia_baixada && !ev.midia_erro));
}

// Junta o fim da conversa ao que já está na tela. false = sobrou lacuna entre os dois (precisa reler tudo).
function wppJuntarFim(d) {
  const c = wppConversa;
  const ultimo = c.eventos.length ? c.eventos[c.eventos.length - 1].id : 0;
  if (d.eventos.length >= WPP_FIM && d.eventos[0].id > ultimo) return false;
  const porId = new Map(c.eventos.map((ev) => [ev.id, ev]));
  d.eventos.forEach((ev) => porId.set(ev.id, ev));
  wppConversa = { ...c, ...d, limite: c.limite, truncada: c.truncada, eventos: [...porId.values()].sort((a, b) => a.id - b.id) };
  return true;
}

async function carregarWppConversa({ tudo = false, rolar = false, novo = false } = {}) {
  const id = wppConversaId;
  if (!id) return;
  const inteira = tudo || wppPrecisaTudo();
  const limite = inteira ? wppLimite : WPP_FIM;
  const r = await wppLer('conversa', `/api/whatsapp/conversas/${encodeURIComponent(id)}?limite=${limite}`, { novo });
  if (!r || id !== wppConversaId) return;
  const d = r.dados;
  if (!d) {
    if (!wppConversa) wppConversa = { erro: r.erro };
  } else if (inteira) {
    wppConversa = { ...d, eventos: d.eventos || [], limite, truncada: (d.eventos || []).length >= limite };
    wppTudoEm = Date.now();
    wppFimLido = null;
  } else if (d !== wppFimLido) {
    if (!wppJuntarFim(d)) { await carregarWppConversa({ tudo: true, rolar }); return; }
    wppFimLido = d;
  } else if (!rolar) { // nada mudou: nem redesenha (só o prazo para responder anda)
    atualizarWppCompositor();
    return;
  }
  desenharWppConversa(rolar);
}

async function mostrarWppAntigas() {
  const maior = WPP_LIMITES.find((n) => n > wppLimite);
  if (!maior) return;
  wppLimite = maior;
  wppNoFim = false;
  const b = $('#wpp-chat-msgs [data-wpp="mais-conversa"]');
  if (b) { b.disabled = true; b.textContent = 'Carregando…'; }
  const antes = wppConversa;
  await carregarWppConversa({ tudo: true, novo: true });
  if (b) { b.disabled = false; b.textContent = 'Mostrar mensagens mais antigas'; }
  if (wppConversa === antes) {
    wppLimite = antes.limite;
    aviso(wppErroSimples(wppLeitura('conversa').erro || 'Não deu para carregar.'), true);
  } else $('#wpp-chat-msgs').focus({ preventScroll: true });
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
    return `<li class="wpp-chat-sis"><span>Mensagem de um sistema automático · ${esc(WPP_STATUS[ev.final] || ev.final || '')} · ${wppSoHora(ev.quando)}</span></li>`;
  }
  if (ev.categoria === 'mensagem') {
    const tipo = WPP_TIPO_MSG[ev.tipo] || ev.tipo;
    let corpo = wppMidiaHtml(ev, 'metadata'); // na conversa aberta: mostra a duração (lista longa: só ao tocar)
    if (ev.texto) corpo += `<span class="wpp-bolha-texto">${esc(ev.texto)}</span>`;
    if (!corpo) corpo = `<span class="suave wpp-oculto">${esc(tipo)}</span>`;
    corpo += wppTecnico(ev.payload && `botão ${ev.payload}`);
    let uso = '';
    if (ev.handler) {
      const [rot] = WPP_RESULTADO[ev.resultado] || [String(ev.resultado || '').toLowerCase()];
      uso = `<span class="wpp-chat-uso">${esc(WPP_HANDLER[ev.handler] || ev.handler)}: ${esc(rot)}</span>`;
    } else if (ev.estado === 'erro') uso = `<span class="wpp-chat-uso">${wppSelo('não gravada', 'erro')}</span>`;
    return `<li class="wpp-chat-msg recebida">
      <div class="wpp-chat-bolha">${ev.contexto ? '<span class="wpp-chat-ctx">respondendo a uma mensagem</span>' : ''}${corpo}
        <span class="wpp-chat-rodape">${uso}${hora}</span></div></li>`;
  }
  const recusada = ev.resultado === 'FALHA';
  const falhou = recusada || (status && status.final === 'failed');
  const erro = recusada ? ev.erro : status && status.erro;
  const autor = ev.handler === 'chat' ? (ev.usuario || 'painel') : `automática · ${WPP_HANDLER[ev.handler] || ev.handler || 'serviço'}`;
  const sobre = [ev.referencia, ev.placa].filter(Boolean).join(' · ');
  const situacao = !falhou && status && WPP_STATUS[status.final]
    ? `<span title="${status.quando ? esc(dataHora(status.quando)) : ''}">${WPP_STATUS[status.final]}</span>` : '';
  return `<li class="wpp-chat-msg enviada${falhou ? ' falhou' : ''}${ev.handler === 'chat' ? '' : ' auto'}">
    <div class="wpp-chat-bolha">${sobre ? `<span class="wpp-chat-ctx" title="${esc(ev.template ? `Modelo na Meta: ${ev.template}` : '')}">${esc(sobre)}</span>` : ''}<span class="wpp-bolha-texto">${esc(wppTextoEnvio(ev))}</span>
      ${falhou ? `<span class="wpp-chat-falha"><strong>Não chegou.</strong> ${esc(wppMotivo(erro).motivo)}</span>${wppTecnico(erro)}` : ''}
      <span class="wpp-chat-rodape"><span class="wpp-chat-autor">${esc(autor)}</span>${hora}${situacao}</span></div></li>`;
}

// "Colado no fim": quem está lendo o fim da conversa continua no fim quando chega mensagem ou uma foto termina de
// carregar (a altura muda depois do desenho); quem rolou para cima fica onde está.
let wppNoFim = true;
function wppRolarAoFim() {
  const caixa = $('#wpp-chat-msgs');
  caixa.scrollTop = caixa.scrollHeight;
  wppNoFim = true;
}

// O que aparece na conversa: mensagens e envios, mais uma linha para cada mensagem de bot de que só se tem o status
function wppItensConversa(c) {
  const status = wppStatusPorWamid(c.eventos);
  const envios = new Set(c.eventos.filter((ev) => ev.categoria === 'envio' && ev.wamid).map((ev) => ev.wamid));
  const itens = c.eventos.filter((ev) => ev.categoria !== 'status');
  // com a conversa cortada no começo, um status lá em cima pode ser de um envio que ficou de fora: não é de bot sem aviso
  const inicio = c.truncada && itens.length ? itens[0].id : 0;
  Object.entries(status).forEach(([wamid, s]) => {
    if (s.id > inicio && !envios.has(wamid) && (s.origem === 'outro' || WPP_BOTS[s.origem])) itens.push({ categoria: 'bot', id: s.id, quando: s.primeiro, final: s.final });
  });
  itens.sort((a, b) => a.id - b.id);
  let dia = null;
  const saida = [];
  itens.forEach((ev) => {
    const d2 = wppDia(ev.quando);
    if (d2 !== dia) { saida.push({ k: `dia-${ev.id}`, html: `<li class="wpp-chat-dia"><span>${esc(d2)}</span></li>` }); dia = d2; }
    saida.push({ k: ev.id, html: wppItemChat(ev, status[ev.wamid]) });
  });
  return { saida, ultimaRecebida: Math.max(0, ...itens.filter((ev) => ev.categoria === 'mensagem').map((ev) => ev.id)) };
}

function desenharWppConversa(rolarAoFim = false) {
  const aberta = !!wppConversaId;
  $('#wpp-chat-nada').hidden = aberta;
  $('#wpp-chat-topo').hidden = !aberta;
  $('#wpp-chat-msgs').hidden = !aberta;
  $('#wpp-chat-form').hidden = !aberta;
  $('#wpp-chat-faixa').hidden = !aberta;
  if (!aberta) return;
  const c = wppConversa;
  const resumo = wppConversas.lista.find((x) => x.id === wppConversaId) || {};
  const contato = wppNomeDe(c && !c.erro ? c : resumo);
  const { nome } = contato;
  const perfil = (c && c.nome_perfil) || resumo.nome_perfil;
  const final = (c && c.telefone_final) || resumo.telefone_final;
  // o nome do perfil aparece junto quando é diferente do cadastro
  const fonteNome = !nome ? '' : contato.fonte === 'Nome no perfil do WhatsApp' ? 'nome do perfil do WhatsApp'
    : `nome no cadastro${perfil && perfil !== nome ? `, no WhatsApp: ${esc(perfil)}` : ''}`;
  trocarHtml($('#wpp-chat-topo'), `<button type="button" class="btn pequeno wpp-chat-voltar" data-wpp="conversa-voltar">Voltar</button>
    <div class="wpp-chat-quem"><h3>${esc(nome) || (final ? wppFone(final) : 'Contato')}</h3>
      <span class="suave">${[nome && final ? wppFone(final) : '', fonteNome].filter(Boolean).join(' · ')}</span></div>`);
  trocarHtml($('#wpp-chat-faixa'), c && !c.erro ? wppFaixa('conversa') : '');

  const caixa = $('#wpp-chat-msgs');
  if (!c) trocarHtml(caixa, '<p class="suave wpp-carregando">Carregando a conversa…</p>');
  else if (c.erro) trocarHtml(caixa, wppSemDados(c.erro));
  else {
    const { saida, ultimaRecebida } = wppItensConversa(c);
    const colado = rolarAoFim || wppNoFim;
    // a mensagem que está no alto da vista: se algo muda acima dela, a rolagem acompanha e ela não sai do lugar
    const vista = colado ? null : [...caixa.querySelectorAll('.wpp-chat-msg')].find((el) => el.offsetTop + el.offsetHeight > caixa.offsetTop + caixa.scrollTop);
    const altura = vista && vista.offsetTop;
    trocarHtml(caixa, '<div class="wpp-chat-mais"></div><ul class="wpp-chat-lista"></ul>');
    const mais = !c.truncada ? '' : WPP_LIMITES.some((n) => n > c.limite)
      ? '<button type="button" class="btn pequeno" data-wpp="mais-conversa">Mostrar mensagens mais antigas</button>'
      : '<span class="suave">As mais antigas (até 30 dias) estão em Diagnóstico, Registro completo, pelo final do telefone.</span>';
    trocarHtml(caixa.querySelector('.wpp-chat-mais'), saida.length ? mais : '<p class="suave wpp-carregando">Nenhuma mensagem nos últimos 30 dias.</p>');
    wppItens(caixa.querySelector('.wpp-chat-lista'), saida);
    if (colado) wppRolarAoFim();
    else if (vista && vista.isConnected) caixa.scrollTop += vista.offsetTop - altura;
    if (ultimaRecebida > wppLida(wppConversaId) && !document.hidden && caixa.offsetParent) { // só o que está à vista
      guardar(`wpp-lida-${wppConversaId}`, ultimaRecebida);
      desenharWppConversas();
    }
  }
  atualizarWppCompositor();
}

function wppAte(iso) {
  const d = data(iso);
  if (!d) return '';
  const amanha = new Date(Date.now() + 864e5);
  return d.toDateString() === amanha.toDateString() ? `amanhã às ${wppSoHora(iso)}` : dataHora(iso).replace(' ', ' às ');
}

// Pode responder? Uma frase com o prazo de 24 h ou com o motivo de não dar.
function atualizarWppCompositor() {
  const c = wppConversa;
  let html = '';
  let pode = false;
  let nivel = '';
  if (c && !c.erro) {
    const resta = data(c.janela_ate) - Date.now();
    if (c.pode_enviar === false) html = '<strong>Serviço em modo de teste:</strong> não manda mensagens.';
    else if (!c.ultima_recebida) html = '<strong>Ainda não dá para escrever.</strong> O WhatsApp só aceita texto livre depois que o contato escrever para o número.';
    else if (!c.janela_aberta || resta <= 0) html = `<strong>Não dá para responder por aqui.</strong> Passaram 24 h da última mensagem dele (${dataHora(c.ultima_recebida)}), e o WhatsApp não aceita mais texto. Ligue ou espere ele escrever de novo.`;
    else {
      pode = true;
      nivel = resta < 72e5 ? 'alerta' : 'aberta'; // menos de 2 h
      html = `<strong>Pode responder até ${wppAte(c.janela_ate)}</strong> (faltam ${resta > 36e5 ? `${Math.floor(resta / 36e5)} h` : `${Math.ceil(resta / 6e4)} min`}).`;
    }
  }
  const alvo = $('#wpp-chat-aviso');
  trocarHtml(alvo, html);
  alvo.hidden = !html;
  alvo.className = `wpp-chat-aviso ${nivel}`;
  const campo = $('#wpp-chat-texto');
  // com texto escrito a caixa não some, mesmo se o prazo acabar: dá para copiar o que foi escrito
  $('.wpp-chat-escrever').hidden = !pode && !campo.value.trim();
  campo.readOnly = !pode || wppEnviandoChat; // readOnly, não disabled: não perde o foco nem o cursor
  $('#wpp-chat-enviar').disabled = !pode || wppEnviandoChat || !campo.value.trim();
  $('#wpp-chat-enviar').textContent = wppEnviandoChat ? 'Enviando…' : 'Enviar';
}

function ajustarWppTexto() {
  const t = $('#wpp-chat-texto');
  t.style.height = 'auto';
  t.style.height = `${Math.min(t.scrollHeight + 2, 160)}px`;
}

async function enviarWppChat() {
  const campo = $('#wpp-chat-texto');
  const texto = campo.value.trim();
  const id = wppConversaId;
  if (!texto || wppEnviandoChat || !id || $('#wpp-chat-enviar').disabled) return;
  wppEnviandoChat = true;
  atualizarWppCompositor();
  try {
    await api(`/api/whatsapp/conversas/${encodeURIComponent(id)}/mensagens`, { corpo: { texto } });
    delete wppRascunhos[id];
    if (id === wppConversaId) campo.value = '';
  } catch (e) {
    aviso(e.message, true); // o texto continua na caixa
  } finally {
    wppEnviandoChat = false;
    ajustarWppTexto();
    atualizarWppCompositor();
  }
  carregarWppConversas(true);
  if (id !== wppConversaId) return;
  await carregarWppConversa({ rolar: true, novo: true });
  if (wppSub === 'conversas' && id === wppConversaId) campo.focus();
}

// Da falha para a conversa: o evento não traz o id dela, então procura pelo final do telefone e pelo nome. Só abre se for
// uma e o nome bater; senão mostra a lista filtrada pelo final (4 dígitos sozinhos podem ser de outra pessoa).
async function abrirWppConversaDe(final, nomes) {
  if (!wppConversas.carregado) await carregarWppConversas();
  const iguais = wppConversas.lista.filter((c) => c.telefone_final === final
    && [c.nome_contato, c.nome_perfil].some((n) => n && nomes.includes(n)));
  abrirWppConversa(iguais.length === 1 ? iguais[0].id : null);
  wppFiltroConversas.busca = iguais.length === 1 ? '' : final;
  $('#wpp-conv-busca').value = wppFiltroConversas.busca;
  irParaWpp('conversas', 'todas');
}

// ---------- diagnóstico: estado do serviço ----------
function desenharWppServico() {
  const alvo = $('#wpp-diag-servico');
  const d = wppResumo;
  if (!d) { trocarHtml(alvo, wppLeitura('resumo').erro ? wppSemDados(wppLeitura('resumo').erro) : '<p class="suave wpp-carregando">Carregando…</p>'); return; }
  const st = (d.servico && d.servico.status) || {};
  const g = d.gateway;
  const sv = (g && g.servico) || {};
  const ev = (g && g.eventos_24h) || {};
  const erro = wppErroCiclo(sv);
  const n = (v) => numero(v || 0);
  const ha = (iso) => (iso ? `há ${esc(desde(iso))} <span class="suave">(${dataHora(iso)})</span>` : '—');
  const modo = !g ? '' : g.dry_run ? 'teste: não manda nada (DRY_RUN)' : g.modo_validacao ? 'validação: perguntas só para o telefone de teste' : 'produção: perguntas para os motoristas';
  const linhas = [['Serviço (wpp-gateway)', g ? `no ar, respondendo${st.desde ? ` há ${esc(desde(st.desde))}` : ''}`
    : `<strong class="c-erro">não respondeu</strong> <span class="wpp-sub">${esc(wppErroSimples(d.erro))}${st.estado ? ` Serviço do Windows: ${esc(st.estado)}.` : ''}</span>`]];
  if (g) {
    linhas.push(['Modo', esc(modo)],
      ['Última verificação da fila de perguntas', ha(sv.ultimo_ciclo) + (erro ? `<span class="wpp-sub c-erro">Falhou em ${dataHora(erro.quando)}${wppPerfil('admin') ? `: ${esc(erro.texto)}` : ''}</span>` : '')],
      ['Último aviso da Meta (webhook)', ev.ultimo_evento ? ha(ev.ultimo_evento.quando) : 'nenhum nas últimas 24 h'],
      ['Mensagens recebidas em 24 h', `${n(ev.mensagens)}, ${n(ev.caixa_entrada)} na caixa de entrada`],
      ['Mensagens enviadas em 24 h', `${n(ev.envios)}, com ${plural(ev.status || 0, 'aviso', 'avisos')} de entrega`],
      ['Falhas registradas em 24 h', `${n(ev.falhas_entrega)} na entrega, ${n(ev.falhas_envio)} no envio das perguntas e conversas, ${n(ev.falhas_bots)} no envio dos bots <span class="wpp-sub suave">Conta cada tentativa. Entregas mostra uma linha por mensagem.</span>`],
      ['Mensagens não gravadas em 24 h', ev.erros_tratamento ? `<strong class="c-erro">${n(ev.erros_tratamento)}</strong> <span class="wpp-sub suave">A Meta entrega de novo; veja o log do serviço.</span>` : 'nenhuma'],
      ['Chamadas sem a assinatura da Meta em 24 h', `${n(ev.assinaturas_recusadas)}${ev.assinaturas_recusadas ? ', bloqueadas. Só preocupa se crescer muito.' : ''}`],
      ['Usos automáticos', esc((g.tratadores || []).map((t) => WPP_HANDLER[t] || t).join(', ') || '—')],
      ['Eventos guardados por', `${n(ev.retencao_dias || 30)} dias`]);
  }
  trocarHtml(alvo, `<dl class="wpp-kv">${linhas.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`);
}

// ---------- mensagens recebidas ----------
function wppQuery(params) {
  return new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString();
}

async function carregarWppMensagens(mais = false) {
  const p = { categoria: 'mensagem', limite: WPP_LOTE };
  if (wppVePessoal) p.telefone = $('#wpp-msg-telefone').value.replace(/\D/g, '');
  if (mais && wppMensagens.lista.length) p.antes_id = wppMensagens.lista[wppMensagens.lista.length - 1].id;
  const r = await wppLer('mensagens', `/api/whatsapp/eventos?${wppQuery(p)}`);
  if (!r) return;
  const d = r.dados;
  wppMensagens = d ? { lista: mais ? wppMensagens.lista.concat(d.eventos) : d.eventos, mais: d.eventos.length >= WPP_LOTE, erro: null, carregado: true }
    : { ...wppMensagens, erro: r.erro, carregado: true };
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
  const iniciais = wppVePessoal ? wppIniciais(wppNomeDe(m).nome) : '';
  let quem = '<span class="wpp-avatar sem" aria-hidden="true">✉</span>';
  if (iniciais) quem = `<span class="wpp-avatar nome" aria-hidden="true">${esc(iniciais)}</span>`;
  else if (wppVePessoal && m.telefone_final) quem = `<span class="wpp-avatar" aria-hidden="true">${esc(m.telefone_final)}</span>`;
  return `<li class="wpp-msg ${m.handler ? '' : 'na-caixa'}">
    ${quem}
    <div class="wpp-msg-corpo">
      <div class="wpp-msg-topo">${(wppVePessoal && wppContato(m, m.telefone_final)) || '<strong>Contato</strong>'}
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
  const alvo = $('#wpp-mensagens');
  if (d.erro && !lista.length) { trocarHtml(alvo, wppSemDados(d.erro)); return; }
  const faixa = wppFaixa('mensagens');
  const filtro = wppFiltro.mensagens;
  const visiveis = filtro === 'todas' ? lista : lista.filter((m) => wppGrupoMensagem(m) === filtro);
  if (!visiveis.length) {
    trocarHtml(alvo, faixa + wppVazio(filtro === 'caixa' ? 'Nada na caixa de entrada' : 'Nenhuma mensagem',
      'As mensagens ficam guardadas por 30 dias.'));
    return;
  }
  let dia = null;
  const itens = [];
  visiveis.forEach((m) => {
    const d2 = wppDia(m.quando);
    if (d2 !== dia) itens.push({ k: `dia-${m.id}`, html: `<li class="wpp-dia"><h3>${esc(d2)}</h3></li>` });
    dia = d2;
    itens.push({ k: m.id, html: wppMensagemHtml(m) });
  });
  wppComFoco(alvo, () => {
    if (!alvo.querySelector('.wpp-msgs')) trocarHtml(alvo, '<div class="wpp-msgs-topo"></div><ul class="wpp-msgs"></ul><div class="wpp-msgs-fim"></div>');
    trocarHtml(alvo.querySelector('.wpp-msgs-topo'), faixa);
    wppItens(alvo.querySelector('.wpp-msgs'), itens);
    trocarHtml(alvo.querySelector('.wpp-msgs-fim'), (d.mais ? '<div class="wpp-mais"><button type="button" class="btn pequeno" data-wpp="mais-mensagens">Carregar mais antigas</button></div>' : '')
      + (wppVePessoal ? '' : '<p class="suave wpp-nota">Seu perfil (Leitura) não mostra telefone nem texto das mensagens.</p>'));
  });
}

// ---------- entregas ----------
// "Não entregues" é a mesma lista do topo (uma linha por mensagem, inclusive as recusadas no envio). "Todas as enviadas"
// junta os avisos da Meta por mensagem, em páginas de WPP_LOTE_STATUS avisos.
const wppFalhasDoPeriodo = () => (wppEnt.horas === 24 ? wppFalhas : wppFalhasPeriodo && wppFalhasPeriodo.horas === wppEnt.horas ? wppFalhasPeriodo : null);

function carregarWppEntregas() {
  desenharWppEntregas();
  if (wppEnt.horas === 24) carregarWppFalhas();
  else carregarWppFalhasPeriodo();
  if (wppFiltro.entregas === 'todas') carregarWppStatus();
}

async function carregarWppFalhasPeriodo() {
  const { horas } = wppEnt;
  const r = await wppLer('falhas-periodo', `/api/whatsapp/falhas?horas=${horas}`);
  if (!r || horas !== wppEnt.horas) return;
  const antes = wppFalhasDoPeriodo() || { lista: [], horas, completo: true };
  wppFalhasPeriodo = r.dados ? { lista: r.dados.falhas, horas, completo: r.dados.completo, erro: null, carregado: true }
    : { ...antes, erro: r.erro, carregado: true };
  desenharWppEntregas();
}

async function carregarWppStatus(mais = false) {
  const p = { categoria: 'status', limite: WPP_LOTE_STATUS };
  if (mais && wppStatus.lista.length) p.antes_id = wppStatus.lista[wppStatus.lista.length - 1].id;
  const r = await wppLer(mais ? 'entregas-antigas' : 'entregas', `/api/whatsapp/eventos?${wppQuery(p)}`, { novo: mais });
  if (!r) return;
  const s = wppStatus;
  if (!r.dados) {
    if (mais) { aviso(wppErroSimples(r.erro), true); wppStatus = { ...s, carregando: false }; }
    else wppStatus = { ...s, erro: r.erro, carregado: true };
    desenharWppEntregas();
    return;
  }
  const novos = r.dados.eventos;
  const cheia = novos.length >= WPP_LOTE_STATUS;
  const base = { erro: null, carregado: true, carregando: false };
  // a primeira página se junta ao que já está na tela se alcançar o mais novo de lá; senão há lacuna e começa de novo
  const emenda = mais || (s.lista.length && novos.length && novos[novos.length - 1].id <= s.lista[0].id);
  if (!emenda) wppStatus = { ...base, lista: novos, mais: cheia };
  else {
    const porId = new Map(s.lista.concat(novos).map((ev) => [ev.id, ev]));
    wppStatus = { ...base, lista: [...porId.values()].sort((a, b) => b.id - a.id), mais: mais ? cheia : s.mais, carregando: !mais && s.carregando };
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
        nome_contato: ev.nome_contato, passos: {}, erro: null, quando: ev.quando };
      grupos.set(chave, g);
    }
    if (!g.passos[ev.tipo] || ev.quando < g.passos[ev.tipo]) g.passos[ev.tipo] = ev.quando;
    if (ev.erro) g.erro = ev.erro;
    if (ev.quando > g.quando) g.quando = ev.quando;
    if (!g.telefone_final && ev.telefone_final) g.telefone_final = ev.telefone_final;
    if (!g.nome_perfil && ev.nome_perfil) g.nome_perfil = ev.nome_perfil;
    if (!g.nome_contato && ev.nome_contato) g.nome_contato = ev.nome_contato;
    if (WPP_BOTS[ev.origem]) g.origem = ev.origem; // o aviso do bot chegou depois do primeiro status
  });
  return [...grupos.values()].map((g) => {
    g.final = g.passos.failed ? 'failed' : g.passos.read ? 'read' : g.passos.delivered ? 'delivered' : 'sent';
    return g;
  });
}

// quem mandou: 'perguntas', 'conversas' ou 'bots' (inclusive o que saiu por outro sistema ou número)
const wppRemetente = (x) => x.handler || x.origem;
const wppOrigemDe = (x) => ({ pergunta_raio: 'perguntas', chat: 'conversas' }[wppRemetente(x)] || 'bots');
function wppOrigemTexto(x) {
  const r = wppRemetente(x);
  if (WPP_BOTS[r]) return `Bot ${WPP_BOTS[r]}`;
  if (r === 'outro_numero') return 'Outro número do app';
  return !r || r === 'outro' ? 'Bots (PROG_VEIC, DESLOC_VAZIO, SM-ENVIA)' : WPP_HANDLER[r] || r;
}

function wppEntregaQuem(x) {
  const quem = (wppVePessoal && wppContato(x, x.telefone_final)) || '<strong>Destinatário</strong>';
  const sobre = [x.referencia, wppVePessoal ? x.placa : '', x.destinatario === 'operacional' ? 'cópia para o Operacional' : ''].filter(Boolean).join(' · ');
  const texto = wppVePessoal && x.texto && !sobre ? wppTextoEnvio(x) : '';
  return `<div class="wpp-ent-quem">${quem}
    <span class="wpp-sub suave">${esc(wppOrigemTexto(x))} · ${dataHora(x.quando)}</span>
    ${sobre || texto ? `<span class="wpp-sub wpp-ent-sobre">${esc(sobre || texto)}</span>` : ''}</div>`;
}

function wppFalhaHtml(x) {
  const { motivo, fazer } = wppMotivo(x.erro);
  const vezes = x.tentativas_envio > 1 ? ` <span class="suave">Tentou ${x.tentativas_envio} vezes.</span>` : '';
  const abrir = wppPodeConversas() && x.telefone_final && x.destinatario !== 'operacional'
    ? `<button type="button" class="btn pequeno" data-wpp="abrir-conversa" data-id="${esc(x.id || x.chave)}" aria-label="Abrir a conversa com ${esc(wppNomeDe(x).nome || `final ${x.telefone_final}`)}">Abrir conversa</button>` : '';
  return `<li class="wpp-ent falhou">${wppEntregaQuem(x)}
    <div class="wpp-ent-motivo"><strong>${esc(motivo)}</strong>${vezes}<span class="wpp-ent-fazer">${esc(fazer)}</span>${wppTecnico(x.erro)}</div>${abrir}</li>`;
}

function wppEntregaHtml(g) {
  // a Meta às vezes manda só o aviso final (ex.: "lida" sem "entregue"): vale o mais adiantado
  const passos = [['sent', 'enviada'], ['delivered', 'entregue'], ['read', 'lida']].filter(([k]) => g.passos[k])
    .map(([k, rot]) => `${rot} ${wppSoHora(g.passos[k])}`).join(' · ');
  return `<li class="wpp-ent">${wppEntregaQuem(g)}
    <div>${wppSelo(WPP_STATUS[g.final], g.final === 'sent' ? '' : 'ok')}<span class="wpp-sub suave">${passos}</span></div></li>`;
}

// Todas as enviadas no período: as que a Meta avisou + as recusadas no envio (que não têm aviso). Com mais páginas para
// trás, a lista para na hora do aviso mais antigo já lido: antes dela estaria incompleta.
function wppTodasEntregas() {
  const inicio = new Date(Date.now() - wppEnt.horas * 36e5);
  const antigo = wppStatus.lista.length ? data(wppStatus.lista[wppStatus.lista.length - 1].quando) : null;
  const mais = wppStatus.mais && antigo > inicio;
  const corte = mais ? antigo : inicio;
  const falhas = wppFalhasDoPeriodo();
  const porWamid = new Map(((falhas && falhas.lista) || []).filter((x) => x.wamid).map((x) => [x.wamid, x]));
  // a falha traz mais detalhes (do que era a mensagem) que o aviso da Meta
  const grupos = wppAgruparEntregas(wppStatus.lista).map((g) => (g.final === 'failed' ? { ...g, ...porWamid.get(g.wamid), final: 'failed' } : g));
  const recusadas = ((falhas && falhas.lista) || []).filter((x) => x.categoria === 'envio').map((x) => ({ ...x, final: 'failed' }));
  return { mais, antigo, lista: grupos.concat(recusadas).filter((x) => data(x.quando) >= corte).sort((a, b) => (a.quando < b.quando ? 1 : -1)) };
}

function desenharWppEntregas() {
  const todas = wppFiltro.entregas === 'todas';
  const falhas = wppFalhasDoPeriodo();
  const daOrigem = (x) => wppEnt.origem === 'todas' || wppOrigemDe(x) === wppEnt.origem;
  const lidas = falhas && falhas.carregado && (falhas.lista.length || !falhas.erro);
  const naoEntregues = lidas ? falhas.lista.filter(daOrigem) : [];
  chipsWpp('entregas', [['falhas', 'Não entregues', lidas ? naoEntregues.length : null], ['todas', 'Todas as enviadas', null]]);
  $('#wpp-ent-horas').value = String(wppEnt.horas);
  $('#wpp-ent-origem').value = wppEnt.origem;
  const alvo = $('#wpp-entregas');
  const erro = todas ? wppStatus.erro && !wppStatus.lista.length && wppStatus.erro : falhas && !lidas && falhas.erro;
  if (erro) { trocarHtml(alvo, wppSemDados(erro)); return; }
  if (!lidas && !(falhas && falhas.erro && todas) || (todas && !wppStatus.carregado)) { trocarHtml(alvo, '<p class="suave wpp-carregando">Carregando…</p>'); return; }
  const periodo = { 24: 'nas últimas 24 h', 72: 'nos últimos 3 dias', 168: 'nos últimos 7 dias' }[wppEnt.horas];
  let lista = naoEntregues;
  let resumo = '';
  let fim = '';
  if (todas) {
    const t = wppTodasEntregas();
    lista = t.lista.filter(daOrigem);
    const n = (f) => lista.filter((x) => x.final === f).length;
    const nao = n('failed');
    resumo = lista.length ? `<p class="wpp-ent-resumo">${plural(lista.length, 'mensagem', 'mensagens')} ${t.mais ? `desde ${dataHora(t.antigo.toISOString())}` : periodo}: ${plural(n('read'), 'lida', 'lidas')}, ${plural(n('delivered'), 'entregue e não lida', 'entregues e não lidas')}, ${plural(n('sent'), 'só enviada', 'só enviadas')}, ${plural(nao, 'não entregue', 'não entregues')}.
      <span class="suave">"Lida" só aparece se a pessoa deixa a confirmação de leitura ligada.</span></p>` : '';
    if (t.mais) fim = `<div class="wpp-mais"><button type="button" class="btn pequeno" data-wpp="mais-entregas"${wppStatus.carregando ? ' disabled' : ''}>${wppStatus.carregando ? 'Carregando…' : 'Carregar mais antigas'}</button></div>`;
  }
  if (falhas && !falhas.completo) fim += '<p class="suave wpp-nota">Muitos envios neste período: pode haver falhas mais antigas que não aparecem aqui.</p>';
  const faixa = wppFaixa(wppEnt.horas === 24 ? 'falhas' : 'falhas-periodo') || (todas ? wppFaixa('entregas') : '');
  if (!lista.length) {
    const deQuem = wppEnt.origem === 'todas' ? '' : ' desta origem';
    trocarHtml(alvo, faixa + (todas ? wppVazio(`Nenhuma mensagem enviada${deQuem} ${periodo}`) : wppVazio(`Todas as mensagens${deQuem} foram entregues`, `Nenhuma falha ${periodo}.`)) + fim);
    return;
  }
  wppComFoco(alvo, () => {
    if (!alvo.querySelector('.wpp-ents')) trocarHtml(alvo, '<div class="wpp-ent-topo"></div><ul class="wpp-ents"></ul><div class="wpp-ent-fim"></div>');
    trocarHtml(alvo.querySelector('.wpp-ent-topo'), faixa + resumo);
    trocarHtml(alvo.querySelector('.wpp-ent-fim'), fim);
    wppItens(alvo.querySelector('.wpp-ents'), lista.map((x) => ({ k: x.wamid || x.chave || `id${x.id}`, html: x.final === 'failed' || !todas ? wppFalhaHtml(x) : wppEntregaHtml(x) })));
  });
}

function mudarWppEntregas(mudanca) {
  Object.assign(wppEnt, mudanca);
  carregarWppEntregas();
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
  const r = await wppLer('registro', `/api/whatsapp/eventos?${wppQuery(f)}`);
  if (!r) return;
  const d = r.dados;
  wppEventos = d ? { lista: mais ? wppEventos.lista.concat(d.eventos) : d.eventos, mais: d.eventos.length >= WPP_LOTE, erro: null, carregado: true }
    : { ...wppEventos, erro: r.erro, carregado: true };
  if (d) { wppValores = d.valores || wppValores; preencherWppSelects(); }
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
  preencher($('#wpp-handler'), '<option value="">Todos os usos</option><option value="caixa">Caixa de entrada (sem uso automático)</option>',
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
  if (ev.referencia || ev.template) {  // envio avisado por bot
    const sobre = [ev.referencia, wppVePessoal ? ev.placa : '', ev.destinatario === 'operacional'
      ? `cópia para o Operacional${wppVePessoal && ev.motorista_copia ? ` (motorista ${wppNome(ev.motorista_copia)})` : ''}` : '']
      .filter(Boolean).join(' · ');
    partes.push(`<span class="wpp-sub" title="${esc(ev.template ? `Modelo na Meta: ${ev.template}` : '')}">${esc(sobre || ev.template)}</span>`);
  }
  const texto = wppVePessoal ? (ev.categoria === 'envio' ? wppTextoEnvio(ev) : ev.texto) : '';
  if (texto) partes.push(`<span class="wpp-texto" title="${esc(texto)}">${esc(texto)}</span>`);
  if (ev.erro && ev.estado !== 'erro') partes.push(`<span class="wpp-sub erro">${esc(ev.erro)}</span>`);
  return partes.join(' ') || '<span class="suave">—</span>';
}

function desenharWppEventos() {
  const d = wppEventos;
  if (!d.carregado) return;
  if (d.erro && !d.lista.length) { trocarHtml($('#wpp-eventos'), wppSemDados(d.erro)); return; }
  const faixa = wppFaixa('registro');
  const pessoal = wppVePessoal;
  if (!d.lista.length) {
    trocarHtml($('#wpp-eventos'), faixa + wppVazio('Nenhum evento com esses filtros', 'Os eventos ficam guardados por 30 dias.'));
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
      ${pessoal ? `<td>${wppFone(ev.telefone_final) || '<span class="suave">—</span>'}${wppNomeDe(ev).nome ? `<span class="wpp-sub suave" title="${esc(wppNomeDe(ev).fonte)}">${esc(wppNomeDe(ev).nome)}</span>` : ''}</td>` : ''}
      <td class="wpp-conteudo">${wppConteudo(ev)}</td>
      <td>${wppResultado(ev)}</td>
    </tr>`;
  }).join('');
  trocarHtml($('#wpp-eventos'), `${faixa}<div class="wpp-rolagem" tabindex="0" role="region" aria-label="Registro completo"><table class="tabela wpp-tabela"><thead><tr>
      <th>Quando</th><th>Evento</th><th>Uso / origem</th>${pessoal ? '<th>Telefone</th>' : ''}<th>Conteúdo</th><th>Resultado</th>
    </tr></thead><tbody>${linhas}</tbody></table></div>
    ${d.mais ? '<div class="wpp-mais"><button class="btn pequeno" data-wpp="mais-registro">Carregar mais antigos</button></div>' : ''}
    ${pessoal ? '' : '<p class="suave wpp-nota">Seu perfil (Leitura) não mostra telefone nem texto das mensagens.</p>'}`);
  $('#wpp-eventos-sub').textContent = `${wppPlural(d.lista.length, 'evento', 'eventos')} na tela, um por linha, para análise. Guardados por 30 dias no serviço.`;
}

// ---------- modelos da Meta ----------
async function carregarWppTemplates(forcar = false) {
  const r = await wppLer('modelos', `/api/whatsapp/templates${forcar ? '?forcar=1' : ''}`, { timeout: forcar ? 0 : undefined });
  if (!r) return;
  if (!r.dados) {
    if (!wppTemplates) trocarHtml($('#wpp-templates'), wppSemDados(r.erro));
    else aviso(wppErroSimples(r.erro), true);
    return;
  }
  wppTemplates = r.dados;
  const lista = wppTemplates.templates || [];
  $('#wpp-templates-sub').textContent = `${wppPlural(lista.length, 'modelo', 'modelos')} na conta do WhatsApp · lido da Meta ${dataHora(wppTemplates.lido_em)} · só leitura`;
  trocarHtml($('#wpp-templates'), lista.length ? `<div class="wpp-templates">${lista.map((t) => {
    const [rotulo, nivel] = WPP_TEMPLATE_STATUS[t.status] || [t.status, ''];
    return `<div class="wpp-template"><code>${esc(t.nome)}</code>
      <span class="suave">${esc(WPP_CATEGORIA_TEMPLATE[t.categoria] || t.categoria)} · ${esc(t.idioma)}</span>${wppSelo(rotulo, nivel)}</div>`;
  }).join('')}</div>` : wppVazio('Nenhum modelo na conta'));
}

// ---------- eventos da tela ----------
// Do topo para a lista: o foco vai para a seção aberta e, se ela estiver fora da vista, a tela rola até lá.
function irParaWpp(sub, filtro) {
  abrirSubWpp(sub, filtro);
  $(`#wpp-aba-${wppSub}`).focus({ preventScroll: true });
  const suave = !matchMedia('(prefers-reduced-motion: reduce)').matches;
  const painel = $('.wpp-painel');
  // já dá para ver o começo da lista? então não mexe na rolagem
  if (painel.getBoundingClientRect().top > innerHeight - 260) painel.scrollIntoView({ behavior: suave ? 'smooth' : 'auto', block: 'start' });
}
$('.wpp-subabas').addEventListener('keydown', (ev) => {
  const abas = $$('.wpp-subaba').filter((b) => getComputedStyle(b).display !== 'none');
  const i = abas.indexOf(document.activeElement);
  const alvo = { ArrowRight: i + 1, ArrowLeft: i - 1 + abas.length, Home: 0, End: abas.length - 1 }[ev.key];
  if (i < 0 || alvo === undefined) return;
  ev.preventDefault();
  const b = abas[alvo % abas.length];
  abrirSubWpp(b.dataset.wppSub);
  b.focus();
});
$('#aba-whatsapp').addEventListener('click', (ev) => {
  const sub = ev.target.closest('[data-wpp-sub]');
  if (sub) { abrirSubWpp(sub.dataset.wppSub); return; }
  const diag = ev.target.closest('[data-wpp-diag]');
  if (diag) { abrirDiagWpp(diag.dataset.wppDiag); return; }
  const ir = ev.target.closest('[data-wpp-ir]');
  if (ir) {
    if (ir.dataset.wppIr === 'entregas') Object.assign(wppEnt, { horas: 24, origem: 'todas' }); // a lista com o número do topo
    if (ir.dataset.wppIr === 'conversas') {
      wppFiltroConversas.busca = '';
      $('#wpp-conv-busca').value = '';
      if (wppTelaEstreita()) abrirWppConversa(null); // no celular, o número leva à lista, não à última conversa aberta
    }
    irParaWpp(ir.dataset.wppIr, ir.dataset.wppIrFiltro);
    return;
  }
  const chip = ev.target.closest('[data-wpp-filtro]');
  if (chip) { definirFiltroWpp(chip.dataset.wppFiltro, chip.dataset.valor); return; }
  const conv = ev.target.closest('[data-wpp-conversa]');
  if (conv) { abrirWppConversa(Number(conv.dataset.wppConversa)); return; }
  const b = ev.target.closest('[data-wpp]');
  if (!b || b.disabled) return;
  const acao = b.dataset.wpp;
  if (acao === 'atualizar') atualizarWpp();
  else if (acao === 'conversa-voltar') abrirWppConversa(null); // sem conversa aberta: nada fica marcado como lido
  else if (acao === 'mais-conversa') mostrarWppAntigas();
  else if (acao === 'mais-entregas') { wppStatus.carregando = true; desenharWppEntregas(); carregarWppStatus(true); }
  else if (acao === 'abrir-conversa') {
    const f = wppFalhasDoPeriodo();
    const x = ((f && f.lista) || []).find((y) => String(y.id) === b.dataset.id) || wppAgruparEntregas(wppStatus.lista).find((g) => g.chave === b.dataset.id);
    if (x) abrirWppConversaDe(x.telefone_final, [x.nome_contato, x.nome_perfil]);
  } else if (acao === 'mais-mensagens') carregarWppMensagens(true);
  else if (acao === 'templates') carregarWppTemplates(true);
  else if (acao === 'mais-registro') carregarWppEventos(true);
  else if (acao === 'responder') abrirWppConfirmacao(Number(b.dataset.id), b.dataset.resposta);
  else if (acao === 'cancelar') fecharWppConfirmacao();
  else if (acao === 'confirmar') confirmarWppResposta();
});
$('#wpp-perguntas').addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && wppResponder && !wppEnviando) { ev.preventDefault(); fecharWppConfirmacao(); }
});
$('#wpp-filtros').addEventListener('submit', (ev) => { ev.preventDefault(); carregarWppEventos(); });
['#wpp-categoria', '#wpp-handler', '#wpp-tipo', '#wpp-desde', '#wpp-ate'].forEach((s) => $(s).addEventListener('change', () => carregarWppEventos()));
let wppBuscaTimer = null;
$('#wpp-msg-telefone').addEventListener('input', () => { clearTimeout(wppBuscaTimer); wppBuscaTimer = setTimeout(() => carregarWppMensagens(), 400); });
$('#wpp-horas').value = ['24', '72', '168'].includes(lembrar('wpp-horas', '24')) ? lembrar('wpp-horas', '24') : '24';
$('#wpp-horas').addEventListener('change', () => {
  guardar('wpp-horas', $('#wpp-horas').value);
  trocarHtml($('#wpp-perguntas'), '<p class="suave wpp-carregando">Carregando…</p>');
  carregarWppPerguntas();
});

$('#wpp-ent-horas').addEventListener('change', () => mudarWppEntregas({ horas: Number($('#wpp-ent-horas').value) }));
$('#wpp-ent-origem').addEventListener('change', () => mudarWppEntregas({ origem: $('#wpp-ent-origem').value }));

// chat
$('#wpp-conv-busca').addEventListener('input', () => { wppFiltroConversas.busca = $('#wpp-conv-busca').value.trim(); desenharWppConversas(); });
$('#wpp-chat-form').addEventListener('submit', (ev) => { ev.preventDefault(); enviarWppChat(); });
$('#wpp-chat-texto').addEventListener('input', () => {
  if (wppConversaId) wppRascunhos[wppConversaId] = $('#wpp-chat-texto').value;
  ajustarWppTexto();
  atualizarWppCompositor();
});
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
let wppTopoAntes = 0;
$('#wpp-chat-msgs').addEventListener('scroll', () => {
  const c = $('#wpp-chat-msgs');
  // só sai do fim quem rolou para cima: a área que encolhe também dispara este evento
  wppNoFim = c.scrollHeight - c.scrollTop - c.clientHeight < 60 || (wppNoFim && c.scrollTop >= wppTopoAntes);
  wppTopoAntes = c.scrollTop;
});
// a caixa de escrever cresce ou aparece: a área das mensagens encolhe, e quem estava no fim continua nele
new ResizeObserver(() => { if (wppNoFim) wppRolarAoFim(); }).observe($('#wpp-chat-msgs'));
['load', 'loadedmetadata'].forEach((tipo) => $('#wpp-chat-msgs').addEventListener(tipo, () => {
  if (wppNoFim) wppRolarAoFim();
}, true));
// a mensagem com áudio tocando não foi redesenhada (wppItens): agora pode
['pause', 'ended'].forEach((tipo) => $('#wpp-chat-msgs').addEventListener(tipo, () => desenharWppConversa(), true));

// ---------- atualização automática ----------
// Um tique a cada 5 s. As leituras de fundo vão uma de cada vez, na ordem do que é mais urgente, cada uma no seu ritmo
// (wppCada): com o serviço lento, os pedidos não se empilham. Só a conversa aberta corre em paralelo. Aba do navegador
// oculta: nada é lido; ao voltar, tudo o que venceu é lido na hora.
function wppRodada() {
  const r = [];
  if (!wppEnviando) r.push(['perguntas', carregarWppPerguntas]);
  if (abaAtual !== 'whatsapp') return r; // fora da aba: só o contador (a pergunta tem prazo de 15 min)
  r.push(['resumo', carregarWppResumo], ['falhas', carregarWppFalhas]);
  if (wppPodeConversas()) r.push(['conversas', carregarWppConversas]);
  // listas longas: só se a pessoa não carregou páginas antigas
  if (wppSub === 'entregas' && wppEnt.horas !== 24) r.push(['falhas-periodo', carregarWppFalhasPeriodo]);
  if (wppSub === 'entregas' && wppFiltro.entregas === 'todas') r.push(['entregas', carregarWppStatus]);
  if (wppSub === 'diagnostico' && wppDiag === 'mensagens' && wppMensagens.lista.length <= WPP_LOTE) r.push(['mensagens', carregarWppMensagens]);
  else if (wppSub === 'diagnostico' && wppDiag === 'registro' && wppEventos.lista.length <= WPP_LOTE) r.push(['registro', carregarWppEventos]);
  return r;
}
function wppTique() {
  if (document.hidden || (abaAtual !== 'whatsapp' && document.body.classList.contains('modo-campo'))) return;
  if (abaAtual === 'whatsapp') { // os minutos que faltam andam mesmo sem leitura nova
    desenharWppTopo();
    if (wppSub === 'perguntas') desenharWppPerguntas();
  }
  umaPorVez('wpp-fundo', async () => {
    for (const [lista, ler] of wppRodada()) if (wppVence(lista) && !document.hidden) await ler(); // eslint-disable-line no-await-in-loop
  });
  if (abaAtual === 'whatsapp' && wppSub === 'conversas' && wppConversaId && !wppEnviandoChat && wppVence('conversa')
    && !wppLeitura('conversa').voando) { // uma leitura maior no caminho (mais antigas) não pode ser trocada por esta
    umaPorVez('wpp-conversa', () => carregarWppConversa());
  }
}
setInterval(wppTique, 8000);
setTimeout(wppTique, 3000);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  wppTudoEm = 0; // enquanto estava oculta, linhas antigas podem ter mudado
  wppTique();
});

// A aba pode ter ficado guardada como a última aberta (painel.js abriu antes deste arquivo carregar).
if (abaAtual === 'whatsapp') abrirAbaWhatsapp();
