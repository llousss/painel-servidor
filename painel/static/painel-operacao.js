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
const quandoOp = (iso) => dataHora(iso).replace(' ', ' às '); // "hoje às 02:04"
const DIAS_SEMANA = ['', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo'];
const SETA_OP = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';

function abrirAbaOperacao() {
  carregarOperacao();
  if (pode('admin')) carregarAuditoria();
}

async function carregarOperacao() {
  try {
    operacao = await api('/api/operacao');
    desenharOperacao();
    leituraOk('operacao');
  } catch (e) {
    if (operacao) { avisoLeitura('operacao', e); return; }
    // Nunca carregou: a lista sai do "Carregando…" e mostra o erro com "Tentar de novo".
    erroCarga($('#opr-lista'), e, 'operacao', carregarOperacao);
  }
}

// ---------- rotinas: uma linha por rotina, o resto na gaveta ----------
// ler() resume a rotina: { nivel, situacao, detalhe, acao }. nivel vazio = normal (sem cor); 'info' = em andamento;
// neutro = ainda não aconteceu (ponto cinza). acao = [data-op ou tarefa, rótulo, só operador].
const HORAS_BACKUP_ATRASADO = 26; // o mesmo limite do alerta (backup.py, ATRASO_ALERTA)
const DIAS_RELATORIO_ATRASADO = 8;
const horasDesde = (iso) => (data(operacao.agora) - data(iso)) / 3600000;

function semEmail(o) {
  if (o.config_alertas.enviar_email === false) return 'envio por e-mail desligado';
  return o.email.configurado ? '' : 'e-mail não configurado: os avisos ficam só na tela';
}

const ROTINAS = {
  alertas: {
    nome: 'Alertas',
    agenda: (o) => (semEmail(o) ? 'avisos só na tela' : 'e-mail ao TI quando algo sai do normal'),
    ler(o) {
      const a = o.alertas.ativos;
      const [u] = o.alertas.historico;
      const semEnvio = semEmail(o);
      const envio = semEnvio || (o.alertas.pendentes ? `e-mail não saiu; nova tentativa ${quandoOp(o.alertas.proxima_tentativa)}` : '');
      if (a.length) {
        return { nivel: a.some((x) => x.nivel === 'erro') ? 'erro' : 'alerta', situacao: `${plural(a.length, 'problema', 'problemas')} agora`,
          detalhe: [a.map((x) => x.titulo).join('; '), envio].filter(Boolean).join(' · '), acao: ['ver:alertas', 'Ver problemas'] };
      }
      const falta = o.config_alertas.enviar_email !== false && !o.email.configurado;
      return { nivel: falta || o.alertas.pendentes ? 'alerta' : '', situacao: 'Nenhum problema agora',
        detalhe: envio || (u ? `último aviso ${quandoOp(u.quando)}: ${u.titulo}` : 'nenhum aviso até agora'), acao: ['ver:alertas', 'Ver avisos'] };
    },
  },
  backup: {
    nome: 'Backup',
    agenda: (o) => (o.backup.config.ativo ? `todo dia às ${o.backup.config.horario}` : 'backup automático desligado'),
    ler(o) {
      const b = o.backup;
      const [u] = b.historico;
      const bom = b.historico.find((h) => h.ok);
      const fora = b.drive || b.config.destino;
      const acao = ['backup', 'Fazer backup', true];
      if (b.tarefa) return { nivel: 'info', situacao: `${b.tarefa.titulo}: em andamento`, detalhe: bom ? `o último bom é de ${quandoOp(bom.criado)}` : '', acao: ['', 'Em andamento…', true] };
      if (!u) return { nivel: 'alerta', situacao: 'Nenhum backup feito ainda', detalhe: fora ? '' : 'e falta configurar a cópia fora deste servidor', acao };
      if (!u.ok) {
        return { nivel: 'erro', situacao: `Falhou ${quandoOp(u.criado)}`, acao,
          detalhe: [bom ? `o último bom é de ${quandoOp(bom.criado)}` : 'não há backup bom', u.erro].filter(Boolean).join(' · ') };
      }
      const t = u.teste || u.teste_local;
      if (t && !t.ok) return { nivel: 'erro', situacao: `A conferência do backup de ${quandoOp(u.criado)} falhou`, detalhe: (t.erros || [])[0] || '', acao };
      const copia = fora ? `cópia em ${[b.drive && 'Google Drive', b.config.destino].filter(Boolean).join(' e ')}` : 'só neste servidor, sem cópia fora';
      const detalhe = [b.config.ativo ? '' : 'o automático está desligado', tamanhoArq(u.tamanho || 0), t ? 'conferido' : 'ainda não conferido', copia,
        (u.avisos || []).length ? plural(u.avisos.length, 'aviso', 'avisos') : ''].filter(Boolean).join(' · ');
      if (b.config.ativo && horasDesde(u.criado) > HORAS_BACKUP_ATRASADO) return { nivel: 'alerta', situacao: `Atrasado: o último é de ${quandoOp(u.criado)}`, detalhe, acao };
      return { nivel: fora && b.config.ativo ? '' : 'alerta', situacao: `Feito ${quandoOp(u.criado)}`, detalhe, acao };
    },
  },
  relatorio: {
    nome: 'Relatório semanal',
    agenda: ({ relatorio: { config: c } }) => (c.ativo ? `por e-mail, toda ${DIAS_SEMANA[c.dia_semana] || '?'} às ${c.horario}` : 'envio automático desligado'),
    ler(o) {
      const r = o.relatorio;
      const acao = ['ver:relatorio', 'Ver 7 dias'];
      const detalhe = 'disponibilidade, quedas, erros e atualizações de cada sistema';
      if (!r.enviado) return { nivel: '', neutro: true, situacao: 'Nenhum enviado ainda', detalhe: o.email.configurado ? detalhe : 'e-mail não configurado: dá para ver aqui', acao };
      if (r.config.ativo && horasDesde(r.enviado) > DIAS_RELATORIO_ATRASADO * 24) {
        return { nivel: 'alerta', situacao: `Atrasado: o último saiu ${quandoOp(r.enviado)}`, detalhe: o.email.configurado ? 'o envio desta semana não saiu' : 'e-mail não configurado', acao };
      }
      return { nivel: '', situacao: `Enviado ${quandoOp(r.enviado)}`, detalhe, acao };
    },
  },
  servidor: {
    nome: 'Configuração do servidor',
    agenda: () => 'conferida toda semana',
    ler(o) {
      const c = o.conferencia;
      const u = c.ultima;
      const acao = ['conferir', 'Conferir', true];
      if (c.tarefa) return { nivel: 'info', situacao: 'Conferindo agora…', detalhe: '', acao: ['', 'Em andamento…', true] };
      if (!u) return { nivel: '', neutro: true, situacao: 'Ainda não conferida', detalhe: 'permissões, reinício das 05:00, serviços, firewall e disco', acao };
      if (u.status === 'ok') return { nivel: '', situacao: 'Como esperado', detalhe: `conferida ${quandoOp(u.criada)}`, acao };
      if (servidorDiferente(u)) {
        return { nivel: 'alerta', situacao: 'Diferente do esperado', detalhe: `conferida ${quandoOp(u.criada)} · a correção é feita no servidor`, acao: ['ver:servidor', 'Ver como corrigir'] };
      }
      return { nivel: 'alerta', situacao: u.status === 'interrompida' ? 'A conferência foi interrompida' : 'A conferência não terminou', detalhe: `${quandoOp(u.criada)}${u.resultado ? ` · ${u.resultado}` : ''}`, acao };
    },
  },
};
// O texto é o do acoes.conferir_servidor (código 2 do script); outra falha é da própria conferência.
const servidorDiferente = (u) => u.status === 'erro' && /diferente do esperado/.test(u.resultado || '');

// "ver:<rotina>" abre a gaveta dela; o resto é ação (acaoOperacao); vazio = botão parado.
const botaoOp = ([op, rotulo, operador], classe = '', extra = '') =>
  `<button type="button" class="btn ${classe}${operador ? ' so-operador' : ''}" ${op.startsWith('ver:') ? `data-rotina-abrir="${op.slice(4)}"` : `data-op="${op}"`} ${op ? extra : 'disabled'}>${esc(rotulo)}</button>`;
const verSaida = (t, rotulo = 'Ver saída') => (t ? `<button type="button" class="btn" data-ver-tarefa="${esc(t.id)}">${rotulo}</button>` : '');

function desenharOperacao() {
  const linhas = Object.entries(ROTINAS).map(([id, r]) => ({ id, r, s: r.ler(operacao) }));
  const focada = document.activeElement && document.activeElement.closest('#opr-lista [data-rotina]');
  trocarHtml($('#opr-lista'), linhas.map(({ id, r, s }) => `<div class="opr-linha${['erro', 'alerta'].includes(s.nivel) ? ` nivel-${s.nivel}` : ''}" data-rotina="${id}">
      <span class="ponto ${s.nivel || (s.neutro ? '' : 'ok')}${s.nivel === 'info' ? ' pulsando' : ''}"></span>
      <div class="opr-nome"><strong>${esc(r.nome)}</strong><span class="suave">${esc(r.agenda(operacao))}</span></div>
      <div class="opr-sit"><strong>${esc(s.situacao)}</strong><span class="suave" title="${esc(s.detalhe)}">${esc(s.detalhe)}</span></div>
      <div class="opr-acao">${botaoOp(s.acao, id === 'backup' && s.nivel === 'erro' ? 'primario' : '')}</div>
      <button type="button" class="opr-ir" data-rotina-abrir="${id}" aria-label="Detalhes de ${esc(r.nome)}">${SETA_OP}</button></div>`).join(''));
  // O botão com foco mudou de rótulo ("Fazer backup" → "Em andamento…"): o foco fica na linha.
  if (focada && document.activeElement === document.body) focarRotina(focada.dataset.rotina);
  const n = linhas.filter(({ s }) => s.nivel === 'erro' || s.nivel === 'alerta').length;
  $('#opr-resumo').textContent = n ? `${n} de ${linhas.length} ${n === 1 ? 'precisa' : 'precisam'} de atenção` : 'tudo em ordem';
  if (rotinaAberta) desenharRotina();
  if (audRegistros.length) desenharAuditoria(); // nomes dos sistemas e "Hoje"/"Ontem"; só mexe na tela se mudou
}

// ---------- gaveta da rotina ----------
let rotinaAberta = null;
let origemRotina = null; // quem abriu a gaveta: o foco volta para ele
const focarRotina = (id) => { const b = $(`#opr-lista .opr-ir[data-rotina-abrir="${id}"]`); if (b) b.focus({ preventScroll: true }); };

function abrirRotina(id) {
  if (!operacao) return;
  origemRotina = document.activeElement;
  rotinaAberta = id;
  $('#opr-gaveta').hidden = false;
  $('#fundo-gaveta').hidden = false;
  fundoInerte(true);
  if (id === 'relatorio') gerarRelatorio();
  desenharRotina();
  $('#opr-gaveta-corpo').scrollTop = 0;
  $('#opr-gaveta').focus({ preventScroll: true });
}

function fecharRotina() {
  if (!rotinaAberta) return;
  const id = rotinaAberta;
  rotinaAberta = null;
  $('#opr-gaveta').hidden = true;
  $('#fundo-gaveta').hidden = true;
  fundoInerte(false);
  if (origemRotina && origemRotina.isConnected && origemRotina.closest('#opr-lista')) origemRotina.focus({ preventScroll: true });
  else focarRotina(id);
  origemRotina = null;
}

function desenharRotina() {
  const r = ROTINAS[rotinaAberta];
  const gaveta = $('#opr-gaveta');
  const dentro = gaveta.contains(document.activeElement);
  $('#opr-gaveta-titulo').textContent = r.nome;
  $('#opr-gaveta-sub').textContent = r.agenda(operacao);
  trocarHtml($('#opr-gaveta-corpo'), GAVETAS[rotinaAberta](operacao));
  if (dentro && document.activeElement === document.body) gaveta.focus({ preventScroll: true });
}

const secaoOp = (titulo, html) => `<section><h3>${titulo}</h3>${html}</section>`;

const GAVETAS = {
  alertas(o) {
    const c = o.config_alertas;
    const e = o.email;
    const ligado = c.enviar_email !== false;
    const envio = !ligado
      ? '<div class="caixa info"><strong>Envio por e-mail desligado.</strong> Os alertas ficam só na tela. Para ligar: <code>"enviar_email": true</code> na seção <code>alertas</code> do <code>servicos.json</code> e o SMTP no <code>.env</code> do painel.</div>'
      : !e.configurado
        ? `<div class="caixa alerta"><strong>E-mail não configurado.</strong> Falta no <code>.env</code> do painel: ${esc([...e.faltando, ...e.invalidos.map((x) => `e-mail inválido ${x}`)].join(', '))}. O modelo está em <code>painel\\.env.example</code>; depois, use "Reiniciar painel".</div>`
        : o.alertas.pendentes ? `<div class="caixa alerta">${plural(o.alertas.pendentes, 'aviso não saiu', 'avisos não saíram')}. Nova tentativa ${quandoOp(o.alertas.proxima_tentativa)}.</div>` : '';
    // As ações são as mesmas do "Precisa de atenção" da Visão geral (painel.js).
    const itens = estado ? todosProblemas() : [];
    const ativos = o.alertas.ativos.map((a) => {
      const acoes = ((itens.find((p) => p.chave === a.chave) || {}).acoes || []).map(botaoAcao).join('');
      return `<li><span class="ponto ${esc(a.nivel)}"></span><div class="opr-item"><strong>${esc(a.titulo)}</strong>
        <span class="suave">desde ${dataHora(a.inicio)} · ${a.notificado ? `${ligado && e.configurado ? 'avisado' : 'registrado'} ${dataHora(a.notificado)}` : 'ainda não avisado (aguardando a carência)'}${a.texto ? ` · ${esc(a.texto)}` : ''}</span></div>
        ${acoes ? `<div class="opr-item-acoes">${acoes}</div>` : ''}</li>`;
    });
    const avisos = o.alertas.historico.slice(0, 15).map((h) => `<li><span class="ponto ${h.aviso === 'resolvido' ? 'ok' : esc(h.nivel || '')}"></span>
      <div class="opr-item">${esc(h.titulo)}<span class="suave">${dataHora(h.quando)} · ${esc(AVISOS[h.aviso] || h.aviso)}${h.enviado || !ligado || !e.configurado ? '' : ` · <span class="c-erro">e-mail não saiu${h.erro ? `: ${esc(h.erro)}` : ''}</span>`}</span></div></li>`);
    return `${envio}
      ${secaoOp('Agora', ativos.length ? `<ul class="opr-itens">${ativos.join('')}</ul>` : '<p class="suave">Nenhum problema ativo.</p>')}
      ${secaoOp('Últimos avisos', avisos.length ? `<ul class="opr-itens">${avisos.join('')}</ul>` : '<p class="suave">Nenhum aviso ainda. O primeiro aparece aqui quando algo sair do normal.</p>')}
      ${secaoOp('Quando o painel avisa', `<ul class="opr-regras"><li>Sistema fora do ar por mais de ${esc(c.carencia_min)} min; repete a cada ${esc(c.lembrete_horas)} h e avisa quando volta.</li>
        <li>Sistema que não voltou depois do reinício, ou que reiniciou ${esc(c.reinicios_24h)} vezes em 24 h.</li>${c.erros_no_log ? '<li>Erro novo no log.</li>' : ''}
        <li>Disco com menos de ${esc(c.disco_min_gb)} GB, ou memória em ${esc(c.ram_max_pct)}% ou mais por ${esc(c.ram_carencia_min)} min.</li>
        <li>Token perto de vencer; backup que falhou ou atrasou; atualização ou teste que falhou.</li></ul>
        <p class="suave">Ajustes na seção <code>alertas</code> do <code>servicos.json</code>.</p>`)}
      ${ligado && e.configurado ? secaoOp('Envio', `<p>Para ${plural(e.para.length, 'endereço', 'endereços')} do TI (${esc(e.para.join(', '))}), por <code>${esc(e.host)}:${esc(e.porta)}</code>.</p>
        <div class="opr-acoes">${botaoOp(['alerta-teste', 'Enviar e-mail de teste', true])}</div>`) : ''}`;
  },
  backup(o) {
    const b = o.backup;
    const c = b.config;
    const [u] = b.historico;
    const s = ROTINAS.backup.ler(o);
    const destinos = [b.drive ? 'Google Drive' : '', c.destino ? `<code>${esc(c.destino)}</code>${b.credencial ? ' <span class="suave">(com usuário do .env)</span>' : ''}` : ''].filter(Boolean);
    const caixas = [
      b.tarefa ? `<div class="caixa info">${esc(b.tarefa.titulo)}: em andamento. Os sistemas continuam no ar.</div>` : '',
      !b.tarefa && u && ['erro', 'alerta'].includes(s.nivel) && (destinos.length || s.nivel === 'erro') ? `<div class="caixa ${s.nivel}"><strong>${esc(s.situacao)}</strong>${s.detalhe ? ` · ${esc(s.detalhe)}` : ''}</div>` : '',
      destinos.length ? '' : '<div class="caixa alerta"><strong>Sem cópia fora deste servidor.</strong> Se o disco ou a máquina falhar, o backup vai junto. Configure <code>BACKUP_DRIVE_PASTA</code> no <code>.env</code> do painel.</div>',
      u && (u.avisos || []).length ? `<div class="caixa info"><strong>${plural(u.avisos.length, 'aviso', 'avisos')} no último backup</strong><ul class="opr-regras">${u.avisos.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>` : '',
    ].join('');
    const conferencia = (t) => (!t ? '<span class="suave">não conferido</span>'
      : t.ok ? `<span title="${plural(t.arquivos, 'arquivo', 'arquivos')}, ${t.sqlite_ok === 1 ? '1 banco íntegro' : `${esc(t.sqlite_ok)} bancos íntegros`} · ${dataHora(t.quando)}">conferido</span>`
        : `<span class="c-erro" title="${esc((t.erros || []).join('\n'))}">conferência falhou</span>`);
    const linhas = b.historico.slice(0, 10).map((h) => `<tr><td>${dataHora(h.criado)}${h.automatico ? '' : ' <span class="suave">(manual)</span>'}</td>
      <td>${h.ok ? conferencia(h.teste || h.teste_local) : `<span class="c-erro" title="${esc(h.erro || '')}">falhou</span>`}</td>
      <td class="num">${h.tamanho ? tamanhoArq(h.tamanho) : '—'}</td>
      <td class="num">${h.ok ? `<button type="button" class="btn pequeno so-operador" data-op="backup-testar" data-arquivo="${esc(h.arquivo)}" aria-label="Conferir de novo o backup de ${dataHora(h.criado)}" ${b.tarefa ? 'disabled' : ''}>Conferir</button>` : ''}</td></tr>`);
    return `${caixas}
      <div class="opr-acoes">${botaoOp(b.tarefa ? ['', 'Em andamento…', true] : ['backup', 'Fazer backup agora', true], 'primario')}${verSaida(b.tarefa)}
        ${b.drive ? `<a class="btn" href="${esc(b.drive)}" target="_blank" rel="noopener">Abrir no Google Drive</a>` : ''}</div>
      ${secaoOp('Últimos backups', linhas.length ? `<table class="tabela"><thead><tr><th>Quando</th><th>Resultado</th><th class="num">Tamanho</th><th><span class="vg-so-leitor">Conferir</span></th></tr></thead><tbody>${linhas.join('')}</tbody></table>` : '<p class="suave">Nenhum backup feito ainda.</p>')}
      ${secaoOp('O que é guardado', `<p>Bancos, uploads, <code>.env</code> e dados do painel. ${destinos.length ? `Destino: ${destinos.join(' e ')}, com ${esc(c.manter)} diários e ${esc(c.manter_semanais)} semanais; ` : ''}${esc(c.manter_local)} ficam neste servidor.</p>
        <p class="suave">Cada zip é conferido depois de copiado (CRC, SHA-256 de cada arquivo e integridade dos bancos SQLite). Contém senhas: a pasta de destino precisa ser só do TI. Como restaurar: README do painel-servidor.</p>`)}`;
  },
  relatorio(o) {
    const pronto = relatorioOp.html;
    return `<div class="opr-acoes"><button type="button" class="btn so-operador" data-op="relatorio-enviar" ${o.email.configurado ? '' : 'disabled'}>Enviar por e-mail agora</button>
        ${pronto ? `<button type="button" class="btn" data-op="relatorio-gerar" ${relatorioOp.gerando ? 'disabled' : ''}>${relatorioOp.gerando ? 'Gerando…' : 'Atualizar'}</button>` : ''}${o.email.configurado ? '' : '<span class="suave">Para enviar, falta configurar o e-mail no <code>.env</code> do painel.</span>'}</div>
      ${relatorioOp.erro ? `<div class="caixa erro">${esc(relatorioOp.erro)} <button type="button" class="btn pequeno" data-op="relatorio-gerar">Tentar de novo</button></div>` : ''}
      ${pronto || (relatorioOp.gerando ? '<p class="suave" role="status">Gerando o relatório dos últimos 7 dias…</p>' : '')}`;
  },
  servidor(o) {
    const c = o.conferencia;
    const u = c.ultima;
    const s = ROTINAS.servidor.ler(o);
    const caixa = c.tarefa ? '<div class="caixa info">Conferindo agora. Nada é alterado.</div>'
      : !u ? '<p class="suave">Ainda não conferida pelo painel.</p>'
        : u.status === 'ok' ? `<p>${esc(u.resultado || 'Como esperado.')} <span class="suave">Conferida ${quandoOp(u.criada)}.</span></p>`
          : `<div class="caixa alerta"><strong>${esc(s.situacao)}</strong> na conferência de ${quandoOp(u.criada)}. ${servidorDiferente(u) ? 'A saída mostra o que mudou.' : esc(u.resultado || '')}</div>`;
    return `${caixa}
      <div class="opr-acoes">${botaoOp(c.tarefa ? ['', 'Em andamento…', true] : ['conferir', 'Conferir agora', true])}${verSaida(u, u && servidorDiferente(u) ? 'Ver o que mudou' : 'Ver saída')}</div>
      ${secaoOp('O que é conferido', '<p>Permissões das pastas, reinício das 05:00, serviços, firewall e disco.</p>')}
      ${secaoOp('Como corrigir', `<p>O painel só confere. No servidor, em um PowerShell como Administrador:</p>
        <div class="opr-comando"><code>${esc(COMANDO_CORRIGIR)}</code><button type="button" class="btn pequeno" data-op="copiar-comando">Copiar</button></div>
        <p class="suave">O firewall nunca é ligado pelo script.</p>`)}`;
  },
};
const COMANDO_CORRIGIR = 'C:\\Servicos\\infra\\scripts\\configurar-servidor.ps1 -Aplicar';

$('#opr-gaveta-fechar').addEventListener('click', fecharRotina);
$('#fundo-gaveta').addEventListener('click', fecharRotina);
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Escape' || ev.defaultPrevented || !rotinaAberta || $('dialog[open]')) return;
  ev.preventDefault();
  fecharRotina();
});
// Botão que leva a outra tela (saída da tarefa, detalhes ou logs do sistema): fecha a gaveta antes, na captura.
$('#opr-gaveta').addEventListener('click', (ev) => {
  if (ev.target.closest('[data-ver-tarefa], [data-acao="detalhes"], [data-acao^="aba-"]')) fecharRotina();
}, true);
$('#opr-lista').addEventListener('click', (ev) => {
  const linha = ev.target.closest('[data-rotina]');
  if (linha && !ev.target.closest('button, a') && !String(window.getSelection())) { focarRotina(linha.dataset.rotina); abrirRotina(linha.dataset.rotina); }
});

// ---------- relatório ----------
const pctRel = (v) => (v == null ? '—' : `${numero(v, 2)}%`);
const classeRel = (v) => (v == null ? '' : v < 99 ? 'ruim' : v < 99.9 ? 'medio' : 'bom');
const minRel = (m) => (!m ? '—' : m >= 60 ? `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}` : `${m} min`);

// Gerar lê 7 dias de histórico: quem reabre a gaveta logo em seguida vê o mesmo relatório (com a hora em que saiu).
const relatorioOp = { html: '', em: 0, gerando: false, erro: '' };
const RELATORIO_VALE_MS = 10 * 60 * 1000;

async function gerarRelatorio(forcar = false) {
  if (relatorioOp.gerando || (!forcar && relatorioOp.html && Date.now() - relatorioOp.em < RELATORIO_VALE_MS)) return;
  relatorioOp.gerando = true;
  relatorioOp.erro = '';
  if (rotinaAberta === 'relatorio') desenharRotina();
  try {
    const r = await api('/api/operacao/relatorio?dias=7', { timeout: 0 }); // 7 dias de histórico: pode passar de 60 s numa máquina lenta
    const sis = r.sistemas.map((s) => `<tr><td>${esc(s.nome)}${s.critico ? ' <span class="selo alerta">crítico</span>' : ''}</td>
        <td class="num ${classeRel(s.disponibilidade)}">${pctRel(s.disponibilidade)}</td><td class="num suave">${pctRel(s.anterior)}</td>
        <td class="num">${minRel(s.fora_min)}</td><td class="num">${s.reinicios || '—'}</td><td class="num">${s.erros || '—'}</td><td class="num">${s.deploys || '—'}</td></tr>`).join('');
    const m = r.maquina;
    const lista = (titulo, itens) => (itens.length ? secaoOp(titulo, `<ul class="opr-regras">${itens.join('')}</ul>`) : '');
    relatorioOp.html = `<p class="suave">${dataHora(r.inicio)} a ${dataHora(r.fim)} · "no ar" = porta e página respondendo; minutos com o painel fora não contam.</p>
      ${secaoOp('Sistemas', sis ? `<div class="opr-rolagem"><table class="tabela"><thead><tr><th>Sistema</th><th class="num">No ar</th><th class="num">Semana anterior</th><th class="num">Fora</th><th class="num">Quedas</th><th class="num">Erros no log</th><th class="num">Deploys</th></tr></thead><tbody>${sis}</tbody></table></div>`
        : '<p class="suave">Ainda sem dados (a disponibilidade começa a ser gravada com esta versão do painel).</p>')}
      ${m ? secaoOp('Servidor', `<p>CPU média ${numero(m.cpu_media, 1)}% (pico ${numero(m.cpu_pico, 1)}%) · memória média ${numero(m.ram_media, 1)}% (pico ${numero(m.ram_pico, 1)}%)${r.disco_livre_gb != null ? ` · disco livre ${numero(r.disco_livre_gb, 1)} GB` : ''}</p>`) : ''}
      ${lista('Reinícios do servidor', r.boots.map((b) => `<li>${dataHora(b.boot)}${b.no_horario ? '' : ' (fora de hora)'}: ${b.voltaram}/${b.total} voltaram${b.nao_voltaram.length ? ` — não voltaram: ${esc(b.nao_voltaram.join(', '))}` : ''}</li>`))}
      ${lista(`Deploys (${r.deploys.length})`, r.deploys.map((d) => `<li>${dataHora(d.quando)} ${esc(d.titulo)}: ${esc(d.status)}${d.voltou ? ' (voltou sozinho)' : ''}${d.por ? ` · ${esc(d.por)}` : ''}</li>`))}
      ${secaoOp('Backups', `<p>${r.backups.ok} de ${r.backups.total} ok${r.backups.falhas.length ? ` · falhas: ${r.backups.falhas.map((f) => dataHora(f.quando)).join(', ')}` : ''}</p>`)}
      ${lista(`Alertas (${r.alertas.total})`, r.alertas.lista.slice(-10).reverse().map((a) => `<li>${dataHora(a.quando)} ${esc(a.titulo)}</li>`))}
      ${Object.keys(r.acoes_por_usuario).length ? secaoOp('Ações no painel', `<p>${Object.entries(r.acoes_por_usuario).map(([u, n]) => `${esc(u)} (${n})`).join(', ')}</p>`) : ''}`;
    relatorioOp.em = Date.now();
  } catch (e) { relatorioOp.erro = e.message; }
  relatorioOp.gerando = false;
  if (rotinaAberta === 'relatorio') desenharRotina();
}

// ---------- auditoria ----------
const ACOES_AUDITORIA = {
  login: 'Entrou', login_falhou: 'Login recusado', api_acao_servico: 'Ação em sistema', api_atualizar: 'Atualizar do GitHub',
  api_voltar: 'Voltar versão', api_homologar: 'Testar versão nova', api_publicar: 'Publicar versão testada', api_descartar_teste: 'Descartar teste',
  api_gerar_build: 'Gerar build', api_reiniciar_painel: 'Reiniciar painel', api_usuarios_acao: 'Usuários de sistema',
  api_contas_acao: 'Usuários do painel', api_minha_senha: 'Trocou a própria senha', api_meu_menu: 'Reorganizou o menu', api_backup_agora: 'Backup manual',
  api_backup_testar: 'Conferir backup', api_alerta_teste: 'E-mail de teste', api_relatorio_enviar: 'Enviar relatório',
  api_conferir_servidor: 'Conferir servidor', api_erros_vistos: '"Já vi" erros', api_verificar: 'Verificar GitHub',
  api_refazer: 'Refazer tarefa interrompida', logout: 'Saiu',
  api_sql_anexo_enviar: 'SQL: anexar arquivo', api_sql_anexo_remover: 'SQL: remover anexo', api_sql_programa_novo: 'SQL: novo programa',
  api_sql_programa_editar: 'SQL: editar programa', api_sql_programa_remover: 'SQL: remover programa',
  api_sql_objeto_adicionar: 'SQL: adicionar objeto', api_sql_objeto_remover: 'SQL: remover objeto',
  api_sql_objeto_do_banco: 'SQL: trazer objeto do banco', api_sql_ignorar: 'SQL: ignorar objeto', api_sql_git_enviar: 'SQL: enviar ao GitHub',
  api_whatsapp_resposta: 'WhatsApp: responder', api_whatsapp_enviar: 'WhatsApp: enviar mensagem',
  api_terminal: 'Comandos: terminal', api_comando: 'Comandos: comando pronto',
  api_rede_faixa: 'Rede: faixas', api_rede_ip: 'Rede: IP cadastrado', api_rede_varrer: 'Rede: varrer agora',
  api_rede_migracoes_salvar: 'Rede: migração de IPs', api_rede_migracao_acao: 'Rede: migração de IPs',
  api_rede_migracao_preparo: 'Rede: preparo da migração', api_rede_inventario_dispositivo: 'Rede: cadastro de PC',
  api_rede_inventario_remover: 'Rede: remover aparelho', api_rede_inventario_salas: 'Rede: salas',
};
// Com a aba lembrada, a auditoria pode chegar antes do /api/estado (os nomes entram no redesenho seguinte).
const nomeSistema = (id) => (estado ? nomeDe(id) : id);
const VERBOS_SERVICO = { iniciar: 'Iniciar', parar: 'Parar', reiniciar: 'Reiniciar' };
const textoAcao = (a) => ACOES_AUDITORIA[a] || (a.startsWith('negado:') ? `Negado: ${ACOES_AUDITORIA[a.slice(7)] || a.slice(7)}` : a.replace(/^api_/, '').replace(/_/g, ' '));
// "Ação em sistema" diz pouco: /api/servicos/<id>/<acao> vira "Reiniciar <nome>".
function textoAcaoRegistro(r) {
  const m = r.acao === 'api_acao_servico' && /^\/api\/servicos\/([^/]+)\/([a-z]+)$/.exec(r.alvo || '');
  if (m && VERBOS_SERVICO[m[2]]) return `${VERBOS_SERVICO[m[2]]} ${nomeSistema(m[1])}`;
  return textoAcao(r.acao);
}
// O caminho só entra no detalhe quando diz em que se mexeu (repositório, build, programa…); inteiro, fica na dica.
function alvoAuditoria(r) {
  const m = /^\/api\/(servicos|repos|builds|sql\/programas|tarefas|comandos|rede\/migracoes|whatsapp\/perguntas|whatsapp\/conversas)\/([^/]+)/.exec(r.alvo || '');
  if (!m || r.acao === 'api_acao_servico' || ['terminal', 'preparo'].includes(m[2])) return '';
  const numero_ = { 'rede/migracoes': 'migração', 'whatsapp/perguntas': 'pergunta', 'whatsapp/conversas': 'conversa' }[m[1]];
  return numero_ ? `${numero_} ${m[2]}` : m[1] === 'servicos' ? nomeSistema(m[2]) : m[2];
}
// "Entrou" na tela é "login" no banco: a busca manda também os códigos cujo nome na tela tem o texto.
const semAcento = (s) => s.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
const acoesComNome = (texto) => Object.keys(ACOES_AUDITORIA).flatMap((a) => [a, `negado:${a}`]).filter((a) => semAcento(textoAcao(a)).includes(semAcento(texto)));

// Resultado: o da tarefa, quando o pedido virou uma (o HTTP 202 só diz "aceito"); senão, o do pedido.
// O código HTTP fica na dica (title).
const SIT_AUDITORIA = {
  ok: ['concluída', 'suave'], erro: ['falhou', 'c-erro'], interrompida: ['interrompida', 'c-alerta'],
  fila: ['na fila', 'suave'], rodando: ['em andamento', 'suave'], apagada: ['sem registro da tarefa', 'suave'],
};
function resultadoAuditoria(r) {
  const http = r.status == null ? '' : `HTTP ${r.status}`;
  if (r.tarefa) {
    const t = r.tarefa;
    const [rot, cls] = t.status === 'erro' && t.voltou_automatico ? ['falhou e voltou', 'c-alerta'] : SIT_AUDITORIA[t.status] || [t.status, ''];
    const dica = [http, t.resultado].filter(Boolean).join(' · ');
    // Falhou: o resultado leva à saída da tarefa.
    if (['erro', 'interrompida'].includes(t.status)) return `<button type="button" class="opr-link ${cls}" data-ver-tarefa="${esc(t.id)}" title="${esc(dica)} · ver a saída">${esc(rot)}</button>`;
    return `<span class="${cls}" title="${esc(dica)}">${esc(rot)}</span>`;
  }
  if (r.status == null) return '';
  const rot = r.status < 400 ? 'ok' : r.status === 403 ? 'negado' : r.status === 409 ? 'recusado (ocupado)' : 'recusado';
  return `<span class="${r.status < 400 ? 'suave' : 'c-erro'}" title="${esc(http)}">${esc(rot)}</span>`;
}

const AUD_PAGINA = 50;
const AUD_LEITURA = 300; // quantos registros vêm por vez do servidor (que devolve no máximo 2000)
const AUD_MAX = 2000;
let audTimer = null;
let audPedido = 0;
let audRegistros = [];
let audMostrar = AUD_PAGINA;
let audLimite = AUD_LEITURA;

async function carregarAuditoria() {
  // Filtro trocado no meio da leitura: só a resposta do último pedido é desenhada.
  const meu = ++audPedido;
  const login = $('#aud-login').value;
  const texto = $('#aud-texto').value.trim();
  const q = new URLSearchParams({ limite: audLimite });
  if (login) q.set('login', login);
  if (texto) { q.set('texto', texto); acoesComNome(texto).forEach((a) => q.append('acao', a)); }
  try {
    const d = await api(`/api/auditoria?${q}`);
    if (meu !== audPedido) return;
    const sel = $('#aud-login');
    const atuais = [...sel.options].map((op) => op.value).slice(1).join(',');
    if (atuais !== d.usuarios.join(',')) {
      sel.innerHTML = '<option value="">Todos os usuários</option>' + d.usuarios.map((u) => `<option>${esc(u)}</option>`).join('');
      sel.value = login;
    }
    audRegistros = d.registros;
    desenharAuditoria();
  } catch (e) {
    if (meu !== audPedido) return;
    audRegistros = []; // senão o redesenho de 10 s mostraria os do filtro anterior
    erroCarga($('#aud-lista'), e, 'auditoria', carregarAuditoria);
  }
}

function diaAuditoria(d) {
  const hoje = new Date();
  const ontem = new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate() - 1);
  if (d.toDateString() === hoje.toDateString()) return 'Hoje';
  if (d.toDateString() === ontem.toDateString()) return 'Ontem';
  const ano = d.getFullYear() === hoje.getFullYear() ? {} : { year: 'numeric' };
  return `${d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit', ...ano })}, ${DIAS_SEMANA[d.getDay() || 7]}`;
}

function desenharAuditoria() {
  const el = $('#aud-lista');
  if (!audRegistros.length) {
    const filtrado = $('#aud-login').value || $('#aud-texto').value.trim();
    trocarHtml(el, `<div class="vazio">${filtrado ? 'Nada registrado com esse filtro. <button type="button" class="btn pequeno" data-op="aud-limpar">Limpar filtro</button>' : 'Nada registrado ainda. Entradas e ações no painel aparecem aqui.'}</div>`);
    return;
  }
  let ultimo = '';
  const linhas = audRegistros.slice(0, audMostrar).map((r) => {
    const d = data(r.quando);
    const dia = d ? diaAuditoria(d) : '';
    const divisoria = dia === ultimo ? '' : `<tr class="opr-dia"><th colspan="6" scope="rowgroup">${esc(dia)}</th></tr>`;
    ultimo = dia;
    const detalhe = [alvoAuditoria(r), r.detalhe].filter(Boolean).join(' · ');
    return `${divisoria}<tr><td class="suave" title="${d ? esc(d.toLocaleString('pt-BR')) : ''}">${d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : esc(r.quando || '')}</td>
      <td>${esc(r.login || '—')}</td><td>${esc(textoAcaoRegistro(r))}</td>
      <td class="suave"><span class="opr-aud-detalhe" title="${esc([r.alvo, r.detalhe].filter(Boolean).join(' · '))}">${esc(detalhe)}</span></td>
      <td>${resultadoAuditoria(r)}</td><td class="suave">${esc(r.ip || '')}</td></tr>`;
  }).join('');
  const resta = audRegistros.length - audMostrar;
  const mais = resta > 0 ? `<button type="button" class="btn" data-op="aud-mais">Mostrar mais ${Math.min(AUD_PAGINA, resta)}</button>`
    : audRegistros.length < audLimite ? ''
      : audLimite < AUD_MAX ? '<button type="button" class="btn" data-op="aud-antigos">Buscar mais antigos</button>'
        : `<span class="suave">Aqui aparecem os ${numero(AUD_MAX)} mais recentes. Para ver mais antigos, filtre por usuário ou texto.</span>`;
  trocarHtml(el, `<table class="opr-aud"><thead><tr><th>Hora</th><th>Usuário</th><th>Ação</th><th>Detalhe</th><th>Resultado</th><th>IP</th></tr></thead><tbody>${linhas}</tbody></table>
    ${mais ? `<div class="opr-mais">${mais}</div>` : ''}`);
}

function filtrarAuditoria() {
  clearTimeout(audTimer);
  audMostrar = AUD_PAGINA;
  audLimite = AUD_LEITURA;
  carregarAuditoria();
}
async function maisAuditoria(b) {
  if (b.dataset.op === 'aud-antigos') {
    b.disabled = true;
    audLimite = Math.min(AUD_MAX, audLimite + AUD_LEITURA);
    audMostrar += AUD_PAGINA;
    await carregarAuditoria();
  } else {
    audMostrar += AUD_PAGINA;
    desenharAuditoria();
  }
  const botao = $('#aud-lista .opr-mais .btn'); // o botão foi redesenhado: o foco continua nele
  if (botao && document.activeElement === document.body) botao.focus({ preventScroll: true });
}
$('#aud-login').addEventListener('change', filtrarAuditoria);
$('#aud-texto').addEventListener('input', () => { clearTimeout(audTimer); audTimer = setTimeout(filtrarAuditoria, 300); });

// ---------- ações da aba ----------
async function acaoOperacao(b) {
  const op = b.dataset.op;
  if (op === 'relatorio-gerar') { gerarRelatorio(true); return; }
  if (op === 'copiar-comando') { copiarTexto(COMANDO_CORRIGIR).then(() => aviso('Comando copiado.')).catch((e) => aviso(e.message, true)); return; }
  if (op === 'aud-mais' || op === 'aud-antigos') { maisAuditoria(b); return; }
  if (op === 'aud-limpar') { $('#aud-login').value = ''; $('#aud-texto').value = ''; $('#aud-texto').focus(); filtrarAuditoria(); return; }
  const pedidos = {
    'alerta-teste': ['/api/operacao/alerta-teste', {}, 'Enviar um e-mail de teste para o TI?'],
    backup: ['/api/operacao/backup', {}, 'Fazer um backup agora? Leva alguns minutos e usa disco e rede; os sistemas continuam no ar.'],
    'backup-testar': ['/api/operacao/backup/testar', { arquivo: b.dataset.arquivo }, `Conferir ${b.dataset.arquivo}? (lê o zip inteiro do destino)`],
    'relatorio-enviar': ['/api/operacao/relatorio/enviar', {}, 'Enviar agora o relatório dos últimos 7 dias para o TI?'],
    conferir: ['/api/operacao/conferir-servidor', {}, 'Conferir a configuração do servidor agora? Nada é alterado.'],
  };
  const [rota, corpo, pergunta] = pedidos[op] || [];
  if (!rota) return;
  if (!(await confirmar({ titulo: b.textContent.trim(), corpo: `<p>${esc(pergunta)}</p>`, botao: 'Confirmar' }))) return;
  b.disabled = true;
  try {
    const r = await api(rota, { corpo });
    if (r.tarefa) aviso(`${r.tarefa.titulo}: em andamento (acompanhe na aba Tarefas).`);
    else if (op === 'alerta-teste') aviso(`E-mail de teste enviado para ${plural(r.para, 'endereço', 'endereços')}.`);
    else aviso('Relatório enviado.');
    if (pode('admin')) carregarAuditoria();
    await carregarOperacao();
    b.disabled = false; // se o HTML não mudou (e-mail de teste), o botão é o mesmo e volta a valer
  } catch (e) { aviso(e.message, true); b.disabled = false; }
}

document.addEventListener('click', (ev) => {
  const abre = ev.target.closest('[data-rotina-abrir]');
  if (abre) { abrirRotina(abre.dataset.rotinaAbrir); return; }
  const b = ev.target.closest('[data-op]');
  if (b && !b.disabled) acaoOperacao(b);
});

setInterval(() => { if (!document.hidden && abaAtual === 'operacao') umaPorVez('operacao', carregarOperacao); }, 10000);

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
  // Duplo clique (ou Enter repetido) não pode mandar a troca duas vezes: a 2ª falharia com "senha atual errada".
  const botao = $('#senha-salvar');
  if (botao.disabled) return;
  botao.disabled = true;
  try {
    await api('/api/eu/senha', { corpo: { atual: f.elements.atual.value, nova: f.elements.nova.value } });
    f.reset();
    $('#senha-dialogo').close();
    aviso('Senha trocada.');
  } catch (e) { erro(e.message); } finally { botao.disabled = false; }
});
$('#senha-dialogo').addEventListener('close', () => $('#senha-form').reset());

// ---------- usuários do painel ----------
const contasTela = { lista: [], modo: null, login: null };
const NOME_PERFIL = { leitura: 'Leitura', operador: 'Operador', admin: 'Administrador' };

$('#btn-usuarios-painel').addEventListener('click', async () => {
  fecharMenu();
  fecharFormConta();
  $('#contas-erro').hidden = true;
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
  const botao = $('#contas-salvar');
  if (botao.disabled) return;
  botao.disabled = true;
  try {
    desenharContas((await api('/api/contas', { corpo: pedido })).usuarios);
    fecharFormConta();
    aviso({ criar: `Usuário ${pedido.login} criado.`, alterar: `${pedido.login} alterado.`, senha: `Senha de ${pedido.login} trocada (as sessões dele foram encerradas).` }[modo]);
  } catch (e) { erro(e.message); } finally { botao.disabled = false; }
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
  if (acao === 'desativar' && !(await confirmar({ titulo: `Desativar ${login}?`, botao: 'Desativar', perigo: true,
    corpo: '<p>A sessão aberta com esse login é encerrada na hora, e o login fica bloqueado no painel até alguém ativar de novo.</p><p class="suave">Nada é apagado.</p>' }))) return;
  $('#contas-erro').hidden = true;
  b.disabled = true;
  try {
    desenharContas((await api('/api/contas', { corpo: { acao, login } })).usuarios);
    aviso({ ativar: `${login} ativado.`, desativar: `${login} desativado (saiu do painel).`, remover: `${login} removido.` }[acao]);
  } catch (e) {
    // O erro fica no próprio diálogo, perto do botão (o aviso de baixo some sozinho).
    $('#contas-erro').textContent = e.message;
    $('#contas-erro').hidden = false;
    b.disabled = false;
  }
});
$('#contas-dialogo').addEventListener('close', fecharFormConta);

// A aba pode ter ficado guardada como a última aberta (painel.js abriu antes deste arquivo carregar).
if (abaAtual === 'operacao') abrirAbaOperacao();
