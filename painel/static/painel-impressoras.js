'use strict';
// Card "Impressoras" da aba Rede (rede_impressoras.py): toner, situação, páginas, PCs afetados e consumo por sala.
// Usa api/aviso/esc/$/dataHora/desde/numero/plural/trocarHtml/abaAtual do painel.js e ipTxt do painel-rede.js.
// Gráficos em SVG com atributos (a CSP não deixa usar style="" na página).

let imps = null;
let impLendoAntes = false;
let impRelogio = null;
const impAbertas = new Set(); // detalhes abertos, para o redesenho não fechar

const IMP_NIVEL = { ok: 'ok', problema: 'alerta', offline: 'erro', sem_caminho: '', sem_leitura: '', sem_ip: '' };
const IMP_ICONE = { ok: '✓', problema: '!', offline: '✕', sem_caminho: '?', sem_leitura: '…', sem_ip: '—' };
const IMP_ORDEM = { offline: 0, problema: 1, sem_caminho: 2, ok: 3, sem_leitura: 4, sem_ip: 5 };
const impPaginas = (n) => plural(n, 'página', 'páginas');
const diaCurto = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;

async function carregarImp() {
  try {
    imps = await api('/api/rede/impressoras');
    desenharImp();
    leituraOk('impressoras');
  } catch (e) {
    if (imps) avisoLeitura('impressoras', e);
    else { erroCarga($('#rede-imp-corpo'), e, 'impressoras', carregarImp); }
  }
}

function desenharImp() {
  const lista = [...imps.impressoras].sort((a, b) => IMP_ORDEM[a.estado] - IMP_ORDEM[b.estado] || a.nome.localeCompare(b.nome, 'pt-BR'));
  const ruins = lista.filter((i) => i.estado === 'offline' || i.estado === 'problema' || (i.toner_nivel && i.toner_nivel !== 'ok'));
  apContador('#ap-n-impressoras', ruins.length, ruins.some((i) => i.estado === 'offline' || i.toner_nivel === 'erro') ? 'erro' : 'alerta');
  if (rede && inv) { desenharListaAp(); if (apAberto) desenharGavetaAp(); } // toner na lista única
  if (!lista.length) {
    trocarHtml($('#rede-imp-corpo'), '<p class="vazio">Nenhuma impressora cadastrada. Use "+ Cadastrar IP" em Aparelhos, com a categoria Impressora.</p>');
    return;
  }
  const comIp = lista.filter((i) => i.estado !== 'sem_ip').length;
  const ok = lista.filter((i) => i.estado === 'ok').length;
  $('#rede-imp-sub').textContent = `${ok} de ${comIp} prontas · ${imps.ler_a_cada_min > 0 ? `leitura a cada ${imps.ler_a_cada_min} min` : 'leitura automática desligada'}`;
  trocarHtml($('#rede-imp-corpo'), `<div class="imp-grade">${lista.map(cartaoImp).join('')}</div>${tabelaSalasImp()}`);
  const b = $('[data-imp="ler"]');
  b.disabled = imps.lendo;
  b.textContent = imps.lendo ? 'Lendo…' : 'Ler agora';
  if (impLendoAntes && !imps.lendo) aviso('Leitura das impressoras concluída.');
  impLendoAntes = imps.lendo;
  clearTimeout(impRelogio);
  if (imps.lendo) impRelogio = setTimeout(() => { if (abaAtual === 'rede' && !document.hidden) carregarImp(); }, 4000);
}

function cartaoImp(i) {
  const sala = i.sala_nome && i.sala_nome.toLowerCase() !== i.nome.toLowerCase() ? esc(i.sala_nome) : '';
  const ip = i.ip != null ? `<a class="rede-mono" href="http://${ipTxt(i.ip)}" target="_blank" rel="noopener" title="Abrir a página da impressora">${ipTxt(i.ip)}</a>` : '';
  const fora = i.estado === 'offline' || i.estado === 'sem_caminho';
  const quando = fora && i.desde ? `há ${desde(i.desde)}` : i.estado === 'problema' && i.problema_desde ? `há ${desde(i.problema_desde)}` : '';
  return `<article class="imp-item nivel-${IMP_NIVEL[i.estado] || 'neutro'}">
    <header><div><h3>${esc(i.nome)}</h3><span class="suave">${[sala, ip].filter(Boolean).join(' · ') || 'sem IP cadastrado'}</span></div>
      <span class="selo ${IMP_NIVEL[i.estado]}"><span aria-hidden="true">${IMP_ICONE[i.estado]}</span> ${esc(i.texto)}</span></header>
    ${quando ? `<p class="imp-nota">${quando}${fora && i.lido_em ? ` · última leitura ${esc(dataHora(i.lido_em))}` : ''}</p>` : ''}
    ${i.estado === 'sem_caminho' ? '<p class="imp-nota">Fica atrás da ponte de rede e nada de trás dela respondeu: ela pode estar imprimindo normalmente.</p>' : ''}
    ${i.toner != null ? tonerImp(i) : ''}
    ${i.consumo ? consumoImp(i) : ''}
    ${afetadosImp(i)}
  </article>`;
}

function tonerImp(i) {
  const nivel = i.toner_nivel || 'ok';
  const fim = i.previsao_dias == null ? '' : i.previsao_dias === 0 ? 'acaba hoje' : `acaba em cerca de ${plural(i.previsao_dias, 'dia', 'dias')}`;
  const cart = (i.toners.find((t) => t.cartucho) || {}).cartucho;
  const partes = [i.restantes != null ? `~${impPaginas(i.restantes)}` : '', fim, cart ? `cartucho ${esc(cart)}` : ''].filter(Boolean);
  const w = Math.max(i.toner > 0 ? 3 : 0, i.toner);
  return `<div class="imp-toner"><div class="imp-linha"><span>Toner</span><strong>${i.toner}%${nivel === 'ok' ? '' : ` <span class="selo ${nivel}">${nivel === 'erro' ? 'trocar já' : 'separar o próximo'}</span>`}</strong></div>
    <svg class="imp-medidor ${nivel}" viewBox="0 0 100 6" preserveAspectRatio="none" role="img" aria-label="Toner em ${i.toner}%"><rect class="trilho" width="100" height="6"></rect><rect class="cheio" width="${w}" height="6"></rect></svg>
    ${partes.length ? `<span class="suave">${partes.join(' · ')}</span>` : ''}</div>`;
}

function consumoImp(i) {
  const c = i.consumo;
  const max = Math.max(1, ...c.serie.map((d) => d.n || 0));
  const barras = c.serie.map((d, k) => {
    const h = d.n ? Math.max(1.5, (d.n / max) * 36) : 0;
    const dica = `${diaCurto(d.dia)}: ${d.n == null ? 'sem leitura' : impPaginas(d.n)}`;
    return `<g data-dica="${dica}"><rect class="alvo" x="${k * 8}" y="0" width="8" height="40"></rect>${h ? `<path class="barra" d="M${k * 8 + 1} 38V${(38 - h + Math.min(2, h)).toFixed(1)}q0-${Math.min(2, h).toFixed(1)} 2-${Math.min(2, h).toFixed(1)}h2q2 0 2 ${Math.min(2, h).toFixed(1)}V38z"></path>` : ''}</g>`;
  }).join('');
  const resumo = `Páginas por dia, últimos 30 dias (pico: ${numero(max === 1 && !c.d30 ? 0 : max)})`;
  return `<div class="imp-consumo">
    <dl><div><dt>Hoje</dt><dd>${numero(c.hoje)}</dd></div><div><dt>7 dias</dt><dd>${numero(c.d7)}</dd></div><div><dt>Este mês</dt><dd>${numero(c.mes)}</dd></div>${c.mes_anterior != null ? `<div><dt>Mês anterior</dt><dd>${numero(c.mes_anterior)}</dd></div>` : ''}</dl>
    <svg class="imp-barras" viewBox="0 0 240 40" role="img" aria-label="${resumo}">${barras}<line x1="0" x2="240" y1="38.5" y2="38.5"></line></svg>
    <span class="suave imp-dica" data-padrao="${resumo}">${resumo}</span></div>`;
}

function afetadosImp(i) {
  const n = i.pcs.length;
  const pcs = n ? `<ul>${i.pcs.map((p) => `<li>${esc(p.nome)}${p.responsavel ? ` <span class="suave">${esc(p.responsavel)}</span>` : ''}</li>`).join('')}</ul>`
    : '<p class="suave">Nenhum PC ligado a ela no inventário. Marque a impressora no cadastro de cada PC.</p>';
  const dias = i.consumo ? i.consumo.serie.filter((d) => d.n).reverse() : [];
  const tabela = dias.length ? `<table class="tabela"><thead><tr><th>Dia</th><th class="num">Páginas</th></tr></thead><tbody>${dias.map((d) => `<tr><td>${diaCurto(d.dia)}</td><td class="num">${numero(d.n)}</td></tr>`).join('')}</tbody></table>` : '';
  const ficha = [i.modelo ? esc(i.modelo) : '', i.serie ? `série ${esc(i.serie)}` : '', i.paginas != null ? `${impPaginas(i.paginas)} no contador` : '',
    i.atolamentos != null ? plural(i.atolamentos, 'atolamento', 'atolamentos') : ''].filter(Boolean).join(' · ');
  const reserva = i.reserva ? `<p class="caixa info imp-reserva">Enquanto isso, usar <strong>${esc(i.reserva.nome)}</strong> (${ipTxt(i.reserva.ip)})${i.reserva.outro_andar ? ', em outro andar' : ''}.</p>` : '';
  return `${reserva}<details data-imp-id="${i.id}"${impAbertas.has(i.id) ? ' open' : ''}><summary>${n ? `${plural(n, 'PC imprime', 'PCs imprimem')} nela` : 'Detalhes'}</summary>${pcs}${tabela}${ficha ? `<p class="suave">${ficha}</p>` : ''}</details>`;
}

function tabelaSalasImp() {
  if (!imps.salas.length) return '<p class="suave rede-pad">O consumo aparece a partir da primeira leitura do contador de páginas; a média e a previsão de fim do toner, depois de 3 dias.</p>';
  return `<div class="imp-salas"><h3>Páginas por sala</h3><table class="tabela"><thead><tr><th>Sala</th><th class="num">Hoje</th><th class="num">7 dias</th><th class="num">Este mês</th><th class="num">30 dias</th></tr></thead>
    <tbody>${imps.salas.map((s) => `<tr><td>${esc(s.nome)}</td><td class="num">${numero(s.hoje)}</td><td class="num">${numero(s.d7)}</td><td class="num">${numero(s.mes)}</td><td class="num">${numero(s.d30)}</td></tr>`).join('')}</tbody></table></div>`;
}

const corpoImp = $('#rede-imp-corpo');
corpoImp.addEventListener('toggle', (e) => {
  const id = Number(e.target.dataset.impId);
  if (!id || !e.target.isConnected) return;
  if (e.target.open) impAbertas.add(id); else impAbertas.delete(id);
}, true);
corpoImp.addEventListener('pointerover', (e) => {
  const g = e.target.closest('g[data-dica]');
  if (g) g.closest('.imp-consumo').querySelector('.imp-dica').textContent = g.dataset.dica;
});
corpoImp.addEventListener('pointerout', (e) => {
  const svg = e.target.closest('.imp-barras');
  if (!svg || svg.contains(e.relatedTarget)) return;
  const d = svg.parentElement.querySelector('.imp-dica');
  d.textContent = d.dataset.padrao;
});
$('[data-imp="ler"]').addEventListener('click', async (e) => {
  e.currentTarget.disabled = true;
  try {
    await api('/api/rede/impressoras/ler', { corpo: {} });
    aviso('Lendo as impressoras: leva até 1 minuto.');
  } catch (x) { aviso(x.message, true); }
  carregarImp();
});
