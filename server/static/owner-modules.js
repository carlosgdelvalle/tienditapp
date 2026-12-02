'use strict';

window.ownerModules = ({api, status, requestError, money, quantity, scaledInput, session, uuidPattern}) => {
  const $ = id => document.getElementById(id);
  const sections = ['compras', 'tareas', 'soporte', 'ajustes', 'cierre'];
  const orderLabels = {draft: 'Borrador', issued: 'Emitido', partial: 'Recepción parcial', received: 'Recibido', canceled: 'Cancelado'};
  const purchases = '/api/owner/purchases';
  const taskPath = '/api/owner/tasks';
  const ticketPath = '/api/owner/support/tickets';
  const showQty = n => quantity.format(n / 1000);
  const units = item => item.unit || 'pieza';
  let revision = 0;

  function element(tag, text, children = []) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    node.append(...children);
    return node;
  }

  function button(label, action) {
    const node = element('button', label);
    node.type = 'button';
    node.addEventListener('click', () => action(node));
    return node;
  }

  function input(label, config = {}) {
    const field = Object.assign(element('input'), config);
    return {field, label: element('label', label, [field])};
  }

  function select(label, options, value = '') {
    const field = element('select');
    for (const [id, name] of options) {
      const option = element('option', name);
      option.value = id;
      field.add(option);
    }
    field.value = value;
    return {field, label: element('label', label, [field])};
  }

  function form(label, action, fields) {
    const submit = element('button', label);
    const result = element('form', null, [...fields, submit]);
    result.addEventListener('submit', event => {
      event.preventDefault();
      action(submit);
    });
    return result;
  }

  function operation(section, action) {
    const owner = session();
    return async control => {
      if (!owner || owner !== session() || control?.disabled) return;
      const hash = location.hash;
      const valid = () => owner === session() && location.hash === hash;
      if (control) control.disabled = true;
      status(section + '-status', 'Cargando…');
      try {
        await action(valid);
      } catch (error) {
        if (valid()) requestError(section + '-status', error, 'No se pudo completar. Intenta de nuevo.');
      } finally {
        if (control) control.disabled = false;
      }
    };
  }

  function link(label, href) {
    return Object.assign(element('a', label), {href});
  }

  function unavailable() {
    return Object.assign(new Error('Este pendiente ya no está disponible en este negocio.'), {status: 404});
  }

  async function pendingRecord(path) {
    try {
      return await api(path);
    } catch (error) {
      if (error.status === 404) throw unavailable();
      throw error;
    }
  }

  function write(path, body, method = 'POST') {
    if (method !== 'POST') return api(path, {method, body});
    const journal = 'abarpay.module.' + session().tenantId + '.' + path;
    const payload = JSON.stringify(body);
    let attempt;
    try { attempt = JSON.parse(sessionStorage.getItem(journal)); } catch (_) { /* create a new intent */ }
    const key = attempt?.payload === payload ? attempt.key : crypto.randomUUID();
    sessionStorage.setItem(journal, JSON.stringify({payload, key}));
    return api(path, {method, body, key}).then(result => {
      sessionStorage.removeItem(journal);
      return result;
    }).catch(error => {
      if (error.status && error.status < 500) sessionStorage.removeItem(journal);
      throw error;
    });
  }

  function amount(field, decimals) {
    const parsed = scaledInput(field, decimals);
    if (parsed === null || !Number.isSafeInteger(parsed)) throw new Error('Revisa las cantidades.');
    return parsed;
  }

  async function loadPurchaseQueue(valid, filter, offset) {
    const limit = 20;
    const receipts = filter === 'por_aprobar';
    const titles = {por_aprobar: 'Recepciones por aprobar', pendientes: 'Pedidos con cantidades pendientes',
      sin_avance: 'Entregas sin avance en 7 días'};
    const path = purchases + (receipts ? '/pending-receipts?' : '/follow-up?state=' +
      (filter === 'sin_avance' ? 'stalled' : 'open') + '&') + 'limit=' + limit + '&offset=' + offset;
    const data = await api(path);
    if (!valid()) return;
    const list = element('ul', null, data.items.map(item => element('li', null, [
      receipts ? link(item.shipmentRef + ' · ' + item.supplier,
        '#/compras?pedido=' + item.orderId + '&recepcion=' + item.id)
        : link(item.supplier + ' · ' + orderLabels[item.status] + (item.stalled ? ' · Sin avance' : ''),
          '#/compras?pedido=' + item.id),
    ])));
    list.className = 'records';
    const page = pos => '#/compras?filtro=' + filter + '&desde=' + pos;
    const panel = $('compras-body');
    panel.replaceChildren(link('Todos los pedidos', '#/compras'), element('h3', titles[filter]), list);
    if (offset) panel.append(link('Anteriores', page(Math.max(0, offset - limit))));
    if (data.hasMore) panel.append(link('Siguientes', page(offset + limit)));
    status('compras-status', data.items.length ? '' : 'No hay resultados para este filtro.');
  }

  async function loadPurchases(valid) {
    const [data, catalog] = await Promise.all([api(purchases + '/orders'), api('/api/catalog')]);
    if (!valid()) return;
    const panel = $('compras-body');
    const list = element('ul');
    for (const order of data.items) {
      list.append(element('li', null, [link(order.supplier + ' · ' + orderLabels[order.status], '#/compras?pedido=' + order.id)]));
    }
    if (!data.items.length) list.append(element('li', 'Todavía no hay pedidos.'));
    const supplier = input('Proveedor', {required: true, maxLength: 120});
    const rows = element('div');
    const products = (catalog.items || catalog.products || []).filter(p => p.kind === 'producto' && !p.unlimitedStock);
    const lines = [];
    function addLine() {
      if (lines.length >= 100) return;
      const product = select('Producto', products.map(p => [p.id, p.name + ' (' + units(p) + ')']));
      product.field.required = true;
      const qty = input('Cantidad', {required: true, inputMode: 'decimal'});
      const cost = input('Costo unitario MXN', {inputMode: 'decimal'});
      const line = {product, qty, cost};
      const row = element('fieldset', null, [product.label, qty.label, cost.label, button('Quitar línea', () => {
        if (lines.length === 1) return;
        lines.splice(lines.indexOf(line), 1);
        row.remove();
      })]);
      lines.push(line);
      rows.append(row);
    }
    addLine();
    const queues = element('div', null, [
      link('Recepciones por aprobar', '#/compras?filtro=por_aprobar'),
      link('Pedidos con cantidades pendientes', '#/compras?filtro=pendientes'),
      link('Entregas sin avance', '#/compras?filtro=sin_avance'),
    ]);
    queues.className = 'row';
    panel.replaceChildren(queues, list, element('h3', 'Nuevo pedido'), products.length ?
      form('Guardar borrador', operation('compras', async check => {
        const result = await write(purchases + '/orders', {supplier: supplier.field.value, lines: lines.map(line => ({
          productId: line.product.field.value, quantityMilli: amount(line.qty.field, 3),
          unitCostCents: line.cost.field.value.trim() ? amount(line.cost.field, 2) : null,
        }))});
        if (check()) location.hash = '/compras?pedido=' + result.id;
      }), [supplier.label, rows, button('Agregar línea', addLine)]) :
      element('p', 'Agrega un producto con inventario para crear un pedido.'));
    status('compras-status', '');
  }

  async function openOrder(id, valid, receiptId = null) {
    const path = purchases + '/orders/' + id;
    const order = await (receiptId ? pendingRecord(path) : api(path));
    if (receiptId && !order.receipts.some(receipt => receipt.id === receiptId && receipt.status === 'awaiting_approval')) {
      throw unavailable();
    }
    if (!valid()) return;
    const root = purchases + '/orders/' + id;
    const panel = $('compras-body');
    const controls = [link('Volver a pedidos', '#/compras')];
    if (order.status === 'draft') controls.push(button('Emitir pedido', operation('compras', async check => {
      await write(root + '/issue', {}); if (check()) await openOrder(id, check);
    })));
    if (['draft', 'issued', 'partial'].includes(order.status)) controls.push(button('Cancelar pedido',
      operation('compras', async check => {
        if (!confirm('¿Cancelar el pedido y cerrar las cantidades pendientes?')) { status('compras-status', ''); return; }
        await write(root + '/cancel', {}); if (check()) await openOrder(id, check);
      })));
    const lines = element('ul', null, order.items.map(item => element('li',
      item.name + ' · ' + showQty(item.orderedMilli) + ' pedidas · ' + showQty(item.receivedMilli) +
      ' recibidas · ' + showQty(item.pendingMilli) + ' pendientes (' + item.unit + ')' +
      (item.unitCostCents === null ? '' : ' · ' + money(item.unitCostCents) + ' por unidad'))));
    panel.replaceChildren(element('h3', order.supplier + ' · ' + orderLabels[order.status]), ...controls, lines);
    if (['issued', 'partial'].includes(order.status)) {
      const reference = input('Referencia de entrega', {required: true, maxLength: 120});
      const amounts = order.items.map(item => input('Recibidas de ' + item.name, {inputMode: 'decimal'}));
      panel.append(form('Registrar entrega para revisión', operation('compras', async check => {
        const receipt = order.items.map((item, index) => ({
          productId: item.productId, quantityMilli: amounts[index].field.value.trim() ?
            amount(amounts[index].field, 3) : 0,
        })).filter(line => line.quantityMilli > 0);
        await write(root + '/receipts', {shipmentRef: reference.field.value, lines: receipt});
        if (check()) await openOrder(id, check);
      }), [reference.label, ...amounts.map(entry => entry.label)]));
    }
    panel.append(element('h3', 'Recepciones'));
    for (const receipt of order.receipts) {
      const card = element('section');
      if (receipt.id === receiptId) {
        card.dataset.selectedReceipt = '';
        card.tabIndex = -1;
        card.setAttribute('aria-label', 'Recepción seleccionada ' + receipt.shipmentRef);
      }
      card.append(element('h4', receipt.shipmentRef + ' · ' +
        (receipt.status === 'approved' ? 'Aprobada' : 'Por aprobar')));
      if (receipt.actor) card.append(element('p', 'Registró: ' + receipt.actor));
      if (receipt.approver) card.append(element('p', 'Aprobó: ' + receipt.approver));
      if (receipt.excessReason) card.append(element('p', 'Motivo del excedente: ' + receipt.excessReason));
      const product = new Map(order.items.map(item => [item.productId, item]));
      card.append(element('ul', null, (receipt.lines || []).map(line =>
        element('li', product.get(line.productId)?.name + ' · ' + showQty(line.quantityMilli)))));
      if (receipt.status === 'awaiting_approval') {
        const reason = input('Motivo si apruebas un excedente', {maxLength: 180});
        card.append(form('Aprobar recepción', operation('compras', async check => {
          await write(purchases + '/receipts/' + receipt.id + '/approve', {excessReason: reason.field.value});
          if (check()) {
            if (receiptId) location.replace('#/compras?pedido=' + id);
            else await openOrder(id, check);
          }
        }), [reason.label]));
      }
      panel.append(card);
    }
    status('compras-status', '');
    panel.querySelector('[data-selected-receipt]')?.focus();
  }

  async function loadTasks(valid) {
    const [tasks, team] = await Promise.all([api(taskPath), api('/api/tenant/members')]);
    if (!valid()) return;
    const employees = team.items.filter(item => item.role === 'employee' && item.active);
    const choices = [['', 'Sin asignar'], ...employees.map(item => [item.userId, item.name || item.email])];
    const panel = $('tareas-body');
    panel.replaceChildren(element('h3', 'Nueva tarea'));
    function taskForm(task) {
      const title = input('Tarea', {required: true, maxLength: 120, value: task?.title || ''});
      const assigned = select('Asignar a', choices, task?.employeeId || '');
      const active = input('Activa', {type: 'checkbox', checked: task?.active ?? true});
      return form(task ? 'Guardar tarea' : 'Crear tarea', operation('tareas', async check => {
        await write(task ? taskPath + '/' + task.id : taskPath, {
          title: title.field.value, employeeId: assigned.field.value || null, active: active.field.checked,
        }, task ? 'PATCH' : 'POST');
        if (check()) await loadTasks(check);
      }), [title.label, assigned.label, active.label]);
    }
    panel.append(taskForm(null), element('h3', 'Tareas del negocio'));
    for (const task of tasks.items) panel.append(element('fieldset', null, [element('legend', task.title), taskForm(task)]));
    status('tareas-status', '');
  }

  async function loadSupport(valid, folio = null, expected = null) {
    const data = await api(ticketPath);
    if (!valid()) return;
    const panel = $('soporte-body');
    const sale = input('Folio de venta', {required: true, maxLength: 36, value: folio || ''});
    const ticketFolio = input('Folio del ticket (opcional)', {maxLength: 36, value: folio || ''});
    const categories = [['access', 'Acceso'], ['payments', 'Pagos'], ['inventory', 'Inventario'], ['purchases', 'Compras']];
    const category = select('Motivo del ticket', categories, 'payments');
    const note = input('Describe el problema', {required: true, maxLength: 1000});
    const timeline = element('div');
    async function showTrace(check, id, expectedStatus = null) {
      if (!uuidPattern.test(id)) throw Object.assign(new Error('Revisa el folio de venta.'), {status: 422});
      const path = '/api/owner/support/sales/' + id;
      const [trace, detail] = await Promise.all([
        expectedStatus ? pendingRecord(path) : api(path),
        expectedStatus ? pendingRecord('/api/sales/' + id) : api('/api/sales/' + id),
      ]);
      const isOpen = ['pending', 'creating_qr'].includes(trace.sale.status)
        && Date.parse(trace.sale.expiresAt) > Date.now();
      if (expectedStatus === 'por_conciliar' && trace.sale.status !== expectedStatus ||
          expectedStatus === 'en_espera' && !isOpen) throw unavailable();
      if (!check()) return;
      const statusLabels = {paid_pey: 'CoDi confirmado', paid_cash: 'Pagada en efectivo', pending: 'Pendiente',
        por_conciliar: 'Por conciliar', expired: 'Vencida', failed: 'Fallida', creating_qr: 'Preparando QR'};
      timeline.replaceChildren(element('h3', 'Seguimiento del folio'),
        element('p', (statusLabels[trace.sale.status] || trace.sale.status) + ' · ' + money(trace.sale.chargedCents)),
        element('p', 'Forma de pago · ' + ({cash: 'Efectivo', pey: 'CoDi', fiado: 'Fiado'}[detail.paymentMethod] || 'Otro')),
        ...(detail.cashReceivedCents !== null ? [element('p', 'Efectivo recibido · ' + money(detail.cashReceivedCents)),
          element('p', 'Cambio · ' + money(detail.changeCents || 0))] : []),
        element('ul', null, detail.items.map(item => element('li',
          item.name + ' · ' + showQty(item.qtyMilli) + ' ' + item.unit + ' × ' +
          money(item.unitPriceCents) + ' · ' + money(item.lineTotalCents)))),
        ...trace.payments.map(item => element('p', (item.source === 'webhook' ? 'Webhook PEY' :
          item.source === 'reconcile' ? 'Conciliación' : 'Caja') + ' · ' +
          money(item.amountCents) + ' · ' + (item.applied ? 'Aplicado' : 'Sin aplicar'))),
        ...trace.webhooks.map(item => element('p', 'Evento PEY · ' + ({
          applied: 'Aplicado', amount_mismatch: 'Importe distinto', duplicate_transaction: 'Transacción repetida',
          extra_payment: 'Pago adicional', late_payment: 'Pago tardío',
        }[item.outcome] || item.outcome))));
      const checkedAt = trace.sale.lastSuccessfulCheckAt;
      const verification = element('p', checkedAt
        ? 'Última consulta a PEY · ' + new Date(checkedAt).toLocaleString('es-MX') : '');
      if (trace.sale.paymentMethod === 'pey' && ['pending', 'expired', 'por_conciliar'].includes(trace.sale.status)) {
        timeline.append(button('Revisar con PEY', operation('soporte', async check => {
          const checked = await api(path + '/reconcile', {method: 'POST'});
          if (!check()) return;
          await showTrace(check, id);
          if (!check()) return;
          const messages = {checked: 'Consulta a PEY completada.', unavailable: 'PEY no respondió. Estado pendiente de verificación.',
            rate_limited: 'Ya hay una consulta reciente. Intenta en unos segundos.',
            not_applicable: 'El cobro no tiene un QR disponible para consulta.'};
          status('soporte-status', messages[checked.verification]);
        })));
      }
      if (checkedAt) timeline.append(verification);
      status('soporte-status', '');
      if (expectedStatus) { timeline.tabIndex = -1; timeline.focus(); }
    }
    panel.replaceChildren(form('Consultar venta', operation('soporte', check =>
      showTrace(check, sale.field.value.trim())), [sale.label]), timeline,
    form('Abrir ticket', operation('soporte', async check => {
      const id = ticketFolio.field.value.trim();
      if (id && !uuidPattern.test(id)) throw Object.assign(new Error('Revisa el folio de venta.'), {status: 422});
      await write(ticketPath, {saleId: id || null, category: category.field.value, note: note.field.value});
      if (check()) await loadSupport(check);
    }), [category.label, ticketFolio.label, note.label]), element('h3', 'Tickets del negocio'));
    for (const ticket of data.items) {
      const card = element('section', null, [element('h4', ticket.status === 'open' ? 'Abierto' : 'Resuelto'),
        element('p', new Map(categories).get(ticket.category)), element('p', ticket.note),
        element('p', ticket.saleId ? 'Folio ' + ticket.saleId : 'Sin folio de venta')]);
      if (ticket.resolution && !ticket.updates?.some(update => update.action === 'resolve')) {
        card.append(element('p', ticket.resolution));
      }
      for (const update of ticket.updates || []) {
        const label = {update: 'Actualización', resolve: 'Resolución', reopen: 'Reapertura'}[update.action];
        card.append(element('p', label + ' · ' + update.message));
      }
      if (ticket.status === 'open') {
        const resolution = input('Resolución', {required: true, maxLength: 1000});
        card.append(form('Resolver ticket', operation('soporte', async check => {
          await write(ticketPath + '/' + ticket.id + '/resolve', {resolution: resolution.field.value});
          if (check()) await loadSupport(check);
        }), [resolution.label]));
      }
      panel.append(card);
    }
    status('soporte-status', '');
    if (folio) await showTrace(valid, folio, expected);
  }

  async function loadClosing(valid) {
    const path = '/api/owner/closing-report';
    const [today, team] = await Promise.all([api(path), api('/api/tenant/members')]);
    if (!valid()) return;
    const from = input('Desde', {type: 'date', value: today.start, required: true});
    const to = input('Hasta', {type: 'date', value: today.end, required: true});
    const method = select('Método', [['', 'Todos'], ['cash', 'Efectivo'], ['codi', 'CoDi'], ['fiado', 'Fiado']]);
    const employee = select('Empleado', [['', 'Todos'], ...team.items.map(member =>
      [member.userId, member.name || member.email || 'Integrante'])]);
    const result = element('div');
    const labels = {cash: 'Efectivo', codi: 'CoDi confirmado', charge: 'Fiado generado', payment: 'Abonos a fiado'};
    const limit = 30;
    function paint(report, params, offset) {
      const totals = element('dl');
      totals.className = 'metrics';
      for (const [kind, label] of Object.entries(labels)) {
        totals.append(element('div', null, [element('dt', label), element('dd', money(report.totals[kind]))]));
      }
      const date = new Intl.DateTimeFormat('es-MX', {dateStyle: 'medium', timeStyle: 'short', timeZone: report.timezone});
      const rows = element('ul', null, report.items.map(row => element('li', null, [
        element('strong', labels[row.kind] + ' · ' + money(row.cents)),
        element('small', [date.format(new Date(row.occurredAt)), row.employee].filter(Boolean).join(' · ')),
        ...(row.saleId ? [link('Consultar folio ' + row.saleId, '#/soporte?folio=' + row.saleId)] : []),
      ])));
      rows.className = 'records';
      result.replaceChildren(totals);
      if (report.receivingAccountLabel) result.append(element('p', 'Destino CoDi verificado · ' + report.receivingAccountLabel));
      if (report.count <= 10000) result.append(link('Descargar CSV', path + '?' + new URLSearchParams({...params, output: 'csv'})));
      else result.append(element('p', 'Elige un periodo más corto para exportar.'));
      result.append(rows);
      if (offset) result.append(button('Anteriores', operation('cierre', check => fetchPage(check, params, offset - limit))));
      if (report.hasMore) result.append(button('Siguientes', operation('cierre', check => fetchPage(check, params, offset + limit))));
      status('cierre-status', rows.childElementCount ? '' : 'No hay movimientos en el periodo seleccionado.');
    }
    async function fetchPage(check, params, offset = 0) {
      const report = await api(path + '?' + new URLSearchParams({...params, offset, limit}));
      if (check()) paint(report, params, offset);
    }
    const controls = form('Consultar cierre', operation('cierre', check => {
      const params = {start: from.field.value, end: to.field.value};
      if (method.field.value) params.method = method.field.value;
      if (employee.field.value) params.employee = employee.field.value;
      return fetchPage(check, params);
    }), [from.label, to.label, method.label, employee.label]);
    $('cierre-body').replaceChildren(controls, result);
    paint(today, {start: today.start, end: today.end}, 0);
  }

  async function loadSettings(valid) {
    const path = '/api/owner/settings';
    const profile = await api(path);
    if (!valid()) return;
    const name = input('Nombre del negocio', {required: true, maxLength: 120, value: profile.name});
    const type = input('Giro', {maxLength: 80, value: profile.businessType});
    const owner = input('Nombre del dueño', {maxLength: 120, value: profile.ownerName});
    $('ajustes-body').replaceChildren(form('Guardar perfil', operation('ajustes', async check => {
      const saved = await write(path, {name: name.field.value, businessType: type.field.value, ownerName: owner.field.value}, 'PATCH');
      if (check()) {
        $('store-name').textContent = saved.name;
        status('ajustes-status', 'Perfil guardado.');
      }
    }), [name.label, type.label, owner.label]), element('p', 'Zona horaria: ' + profile.timezone),
    element('p', profile.codiConfigured ? 'CoDi configurado para este negocio.' : 'CoDi sin configurar.'),
    button('Cerrar sesión', () => $('logout').click()));
    status('ajustes-status', '');
  }

  const loaders = {compras: loadPurchases, tareas: loadTasks, soporte: loadSupport, ajustes: loadSettings, cierre: loadClosing};
  return {
    load(section, search) {
      if (!loaders[section]) return false;
      const current = ++revision;
      $(section + '-body').replaceChildren();
      operation(section, async stillHere => {
        const valid = () => stillHere() && current === revision;
        if (section === 'compras' && search.has('pedido')) {
          const id = search.get('pedido');
          const receiptId = search.get('recepcion');
          if (!uuidPattern.test(id) || (receiptId !== null && !uuidPattern.test(receiptId))) throw unavailable();
          await openOrder(id, valid, receiptId);
        } else if (section === 'compras' && ['por_aprobar', 'pendientes', 'sin_avance'].includes(search.get('filtro'))) {
          const offset = Number(search.get('desde'));
          await loadPurchaseQueue(valid, search.get('filtro'), Number.isSafeInteger(offset) && offset > 0 ? offset : 0);
        } else if (section === 'soporte' && search.has('folio')) {
          const folio = search.get('folio');
          if (!uuidPattern.test(folio)) throw unavailable();
          const state = search.get('estado');
          await loadSupport(valid, folio, state === 'por_conciliar' ? state
            : ['pending', 'creating_qr'].includes(state) ? 'en_espera' : null);
        } else await loaders[section](valid);
      })();
      return true;
    },
    reset() {
      revision += 1;
      for (const section of sections) {
        $(section + '-body').replaceChildren();
        status(section + '-status', '');
      }
    },
  };
};
