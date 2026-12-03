'use strict';

window.ownerModules = ({api, status, requestError, money, quantity, scaledInput, session, uuidPattern, formatTimestamp}) => {
  const $ = id => document.getElementById(id);
  const sections = ['compras', 'tareas', 'soporte', 'ajustes', 'cierre', 'caja', 'margen'];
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

  async function loadSuppliers(valid) {
    const {items} = await api(purchases + '/suppliers');
    if (!valid()) return;
    const panel = $('compras-body');
    function supplierForm(supplier) {
      const name = input('Nombre del proveedor', {required: true, maxLength: 120, value: supplier?.name || ''});
      const contact = input('Contacto (opcional)', {maxLength: 160, value: supplier?.contact || ''});
      const active = input('Proveedor activo', {type: 'checkbox', checked: supplier?.active ?? true});
      active.label.className = 'choice';
      return form(supplier ? 'Guardar proveedor' : 'Agregar proveedor', operation('compras', async check => {
        await write(purchases + '/suppliers' + (supplier ? '/' + supplier.id : ''), {
          name: name.field.value, contact: contact.field.value, active: active.field.checked,
        }, supplier ? 'PATCH' : 'POST');
        if (check() && valid()) {
          await loadSuppliers(check);
          if (check()) status('compras-status', 'Proveedor guardado.');
        }
      }), [name.label, contact.label, ...(supplier ? [active.label] : [])]);
    }
    panel.replaceChildren(link('Volver a pedidos', '#/compras'), element('h3', 'Proveedores'),
      supplierForm(), ...items.map(supplier => element('details', null, [
        element('summary', supplier.name + (supplier.active ? '' : ' · Archivado')),
        supplierForm(supplier),
      ])));
    status('compras-status', '');
  }

  async function loadPurchases(valid) {
    const [data, catalog, directory] = await Promise.all([
      api(purchases + '/orders'), api('/api/catalog'), api(purchases + '/suppliers'),
    ]);
    if (!valid()) return;
    const panel = $('compras-body');
    const list = element('ul');
    for (const order of data.items) {
      list.append(element('li', null, [link(order.supplier + ' · ' + orderLabels[order.status], '#/compras?pedido=' + order.id)]));
    }
    if (!data.items.length) list.append(element('li', 'Todavía no hay pedidos.'));
    const suppliers = directory.items.filter(item => item.active);
    const supplier = select('Proveedor', [['', 'Elige un proveedor'], ...suppliers.map(item => [item.id, item.name])]);
    supplier.field.required = true;
    const rows = element('div');
    const products = (catalog.items || catalog.products || []).filter(p => p.kind === 'producto' && !p.unlimitedStock);
    const lines = [];
    function addLine() {
      if (lines.length >= 100) return;
      const product = select('Producto', [['', 'Elige un producto'], ...products.map(p => [p.id, p.name + ' (' + units(p) + ')'])]);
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
      link('Proveedores', '#/compras?proveedores=1'),
      link('Recepciones por aprobar', '#/compras?filtro=por_aprobar'),
      link('Pedidos con cantidades pendientes', '#/compras?filtro=pendientes'),
      link('Entregas sin avance', '#/compras?filtro=sin_avance'),
    ]);
    queues.className = 'row';
    panel.replaceChildren(queues, list, element('h3', 'Nuevo pedido'), products.length && suppliers.length ?
      form('Guardar borrador', operation('compras', async check => {
        const result = await write(purchases + '/orders', {supplierId: supplier.field.value, lines: lines.map(line => ({
          productId: line.product.field.value, quantityMilli: amount(line.qty.field, 3),
          unitCostCents: line.cost.field.value.trim() ? amount(line.cost.field, 2) : null,
        }))});
        if (check()) location.hash = '/compras?pedido=' + result.id;
      }), [supplier.label, rows, button('Agregar línea', addLine)]) :
      element('p', suppliers.length ? 'Agrega un producto con inventario para crear un pedido.'
        : 'Agrega un proveedor activo para crear un pedido.'));
    status('compras-status', '');
  }

  function invoiceSection(order, root, reloadOrder) {
    const invoices = order.invoices || [];
    const items = new Map(order.items.map(item => [item.productId, item]));
    const receipts = new Map(order.receipts.map(receipt => [receipt.id, receipt]));
    const billed = new Set(invoices.flatMap(invoice => invoice.receiptIds));
    const section = element('section', null, [element('h3', 'Facturas')]);
    for (const invoice of invoices) {
      const quantityOnly = invoice.lines.some(line => line.orderedUnitCostCents === null);
      section.append(element('section', null, [
        element('h4', invoice.reference + ' · ' + (quantityOnly ? 'Cantidades conciliadas' : 'Conciliada')),
        element('p', invoice.invoiceDate.split('-').reverse().join('/') + ' · Subtotal ' + money(invoice.subtotalCents)),
        element('p', 'Entregas: ' + invoice.receiptIds.map(id => receipts.get(id).shipmentRef).join(', ')),
        element('ul', null, invoice.lines.map(line => element('li',
          items.get(line.productId).name + ' · ' + showQty(line.quantityMilli) + ' facturadas · ' +
          money(line.unitCostCents) + ' por unidad' + (line.orderedUnitCostCents === null ? ' · Sin costo en el pedido' : '')))),
      ]));
    }
    const eligible = order.receipts.filter(receipt => receipt.status === 'approved' && !billed.has(receipt.id) &&
      (receipt.lines || []).some(line => line.acceptedMilli > 0));
    if (!eligible.length) {
      section.append(element('p', 'No hay entregas aprobadas por conciliar.'));
      return section;
    }
    const reference = input('Folio de factura', {required: true, maxLength: 120});
    const date = input('Fecha de factura', {type: 'date', required: true});
    const subtotal = input('Subtotal de factura sin impuestos (MXN)', {required: true, inputMode: 'decimal'});
    const rows = element('div');
    const choices = eligible.map(receipt => {
      const checkbox = input(receipt.shipmentRef, {type: 'checkbox', value: receipt.id});
      checkbox.label.className = 'choice';
      checkbox.field.addEventListener('change', drawLines);
      return checkbox;
    });
    const checkedReceipts = () => choices.filter(choice => choice.field.checked).map(choice => choice.field.value);
    const fields = new Map();
    function drawLines() {
      const accepted = new Map();
      for (const receiptId of checkedReceipts()) {
        for (const line of receipts.get(receiptId).lines) {
          if (line.acceptedMilli > 0) accepted.set(line.productId, (accepted.get(line.productId) || 0) + line.acceptedMilli);
        }
      }
      const previous = new Map(fields);
      fields.clear();
      rows.replaceChildren(...order.items.filter(item => accepted.has(item.productId)).map(item => {
        const old = previous.get(item.productId);
        const qty = input('Facturadas de ' + item.name, {required: true, inputMode: 'decimal', value: old?.qty.field.value || ''});
        const cost = input('Costo facturado de ' + item.name + ' (MXN)', {
          required: true, inputMode: 'decimal', value: old?.cost.field.value || '',
        });
        fields.set(item.productId, {qty, cost});
        return element('fieldset', null, [
          element('legend', item.name),
          element('p', showQty(item.orderedMilli) + ' en pedido · ' + showQty(accepted.get(item.productId)) +
            ' aceptadas en la selección (' + item.unit + ')' + (item.unitCostCents == null
              ? ' · Sin costo de referencia en el pedido' : ' · Costo de pedido ' + money(item.unitCostCents))),
          qty.label, cost.label,
        ]);
      }));
    }
    const selectors = element('fieldset', null, [element('legend', 'Entregas incluidas en la factura'),
      ...choices.map(choice => choice.label)]);
    section.append(form('Conciliar factura', operation('compras', async check => {
      const receiptIds = checkedReceipts();
      if (!receiptIds.length) throw new Error('Selecciona al menos una entrega aprobada.');
      await write(root + '/invoices', {
        reference: reference.field.value, invoiceDate: date.field.value, subtotalCents: amount(subtotal.field, 2),
        receiptIds, lines: [...fields].map(([productId, line]) => ({
          productId, quantityMilli: amount(line.qty.field, 3), unitCostCents: amount(line.cost.field, 2),
        })),
      });
      if (check()) await reloadOrder(check);
    }), [reference.label, date.label, selectors, rows, subtotal.label]));
    return section;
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
      ' aceptadas · ' + showQty(item.pendingMilli) + ' pendientes (' + item.unit + ')' +
      (item.damagedMilli ? ' · ' + showQty(item.damagedMilli) + ' dañadas' : '') +
      (item.unitCostCents === null ? '' : ' · ' + money(item.unitCostCents) + ' por unidad'))));
    panel.replaceChildren(element('h3', order.supplier + ' · ' + orderLabels[order.status]), ...controls, lines);
    if (['issued', 'partial'].includes(order.status)) {
      const reference = input('Referencia de entrega', {required: true, maxLength: 120});
      const amounts = order.items.map(item => ({
        delivered: input('Entregadas de ' + item.name, {inputMode: 'decimal'}),
        damaged: input('Dañadas de ' + item.name, {inputMode: 'decimal'}),
      }));
      panel.append(form('Registrar entrega para revisión', operation('compras', async check => {
        const qty = entry => entry.field.value.trim() ? amount(entry.field, 3) : 0;
        const receipt = order.items.map((item, index) => ({
          productId: item.productId, quantityMilli: qty(amounts[index].delivered),
          damagedMilli: qty(amounts[index].damaged),
        }));
        if (receipt.some(line => line.damagedMilli > line.quantityMilli)) {
          throw new Error('Las unidades dañadas deben estar incluidas en las entregadas.');
        }
        await write(root + '/receipts', {shipmentRef: reference.field.value, lines: receipt.filter(line => line.quantityMilli > 0)});
        if (check()) await openOrder(id, check);
      }), [reference.label, element('p', 'Incluye las unidades dañadas en el total entregado. Solo las unidades en buen estado entran al inventario.'),
        ...amounts.flatMap(entry => [entry.delivered.label, entry.damaged.label])]));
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
      card.append(element('ul', null, (receipt.lines || []).map(line => {
        const item = product.get(line.productId);
        const accepted = line.acceptedMilli ?? line.quantityMilli;
        const label = item ? item.name + ' (' + item.unit + ')' : 'Artículo de la recepción';
        return element('li', label + ' · ' + showQty(line.quantityMilli) +
          ' entregadas · ' + showQty(line.damagedMilli || 0) + ' dañadas · ' + showQty(accepted) + ' en buen estado');
      })));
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
    if (order.status !== 'draft') {
      panel.append(invoiceSection(order, root, check => openOrder(id, check, receiptId)));
    }
    status('compras-status', '');
    panel.querySelector('[data-selected-receipt]')?.focus();
  }

  const taskViews = {overdue: 'Vencidas', open: 'Pendientes', completed: 'Completadas', archived: 'Archivadas'};
  const taskPageSize = 30;

  function taskLink(view, offset = 0) {
    return '#/tareas?estado=' + view + (offset ? '&desde=' + offset : '');
  }

  async function loadTasks(valid, view = 'open', offset = 0) {
    const [tasks, team] = await Promise.all([
      api(taskPath + '?view=' + view + '&limit=' + taskPageSize + '&offset=' + offset), api('/api/tenant/members'),
    ]);
    if (!valid()) return;
    const employees = team.items.filter(item => item.role === 'employee' && item.active);
    const choices = [['', 'Sin asignar'], ...employees.map(item => [item.userId, item.name || item.email])];
    const panel = $('tareas-body');
    function taskForm(task) {
      const title = input('Tarea', {required: true, maxLength: 120, value: task?.title || ''});
      const options = task?.employeeId && !choices.some(([id]) => id === task.employeeId)
        ? [...choices, [task.employeeId, (task.employeeName || 'Empleado') + ' (acceso inactivo)']] : choices;
      const assigned = select('Asignar a', options, task?.employeeId || '');
      const due = input('Fecha límite (opcional)', {type: 'date', value: task?.dueDate || ''});
      return form(task ? 'Guardar tarea' : 'Crear tarea', operation('tareas', async check => {
        const saved = await write(task ? taskPath + '/' + task.id : taskPath, {
          title: title.field.value, employeeId: assigned.field.value || null,
          active: task?.active ?? true, dueDate: due.field.value || null,
        }, task ? 'PATCH' : 'POST');
        if (!check() || !valid()) return;
        if (!task && saved.status && saved.status !== view) {
          location.hash = taskLink(saved.status);
          return;
        }
        await loadTasks(check, view, offset);
        if (check()) status('tareas-status', task ? 'Tarea actualizada.' : 'Tarea creada.');
      }), [title.label, assigned.label, due.label]);
    }
    const filters = element('nav');
    filters.className = 'row task-filters';
    filters.setAttribute('aria-label', 'Estado de las tareas');
    for (const [key,label] of Object.entries(taskViews)) {
      const anchor = link(label + ' (' + (tasks.counts?.[key] || 0) + ')', taskLink(key));
      if (view === key) anchor.setAttribute('aria-current', 'page');
      filters.append(anchor);
    }
    const list = element('ul');
    list.className = 'records';
    for (const task of tasks.items) {
      const row = element('li', null, [element('strong', task.title)]);
      const deadline = task.dueDate ? task.dueDate.split('-').reverse().join('/') : null;
      row.append(element('p', [
        task.employeeName || 'Sin asignar', deadline ? 'Fecha límite ' + deadline : 'Sin fecha límite',
        task.completedAt ? 'Completada por ' + (task.completedByName || 'el empleado asignado')
          + ' · ' + formatTimestamp(task.completedAt) : null,
      ].filter(Boolean).join(' · ')));
      if (!task.completedAt) {
        row.append(element('details', null, [element('summary', 'Editar tarea'), taskForm(task)]));
      }
      row.append(button(task.active ? 'Archivar tarea' : 'Restaurar tarea', operation('tareas', async check => {
        await write(taskPath + '/' + task.id, {
          title: task.title, employeeId: task.employeeId, dueDate: task.dueDate, active: !task.active,
        }, 'PATCH');
        if (check() && valid()) await loadTasks(check, view, offset);
      })));
      list.append(row);
    }
    panel.replaceChildren(filters, element('h3', taskViews[view]),
      tasks.items.length ? list : element('p', 'No hay tareas en este estado.'));
    if (offset) panel.append(link('Tareas anteriores', taskLink(view, Math.max(0, offset - taskPageSize))));
    if (tasks.hasMore) panel.append(link('Más tareas', taskLink(view, offset + taskPageSize)));
    panel.append(element('details', null, [element('summary', 'Nueva tarea'), taskForm(null)]),
      button('Actualizar tareas', operation('tareas', check => loadTasks(check, view, offset))));
    status('tareas-status', '');
  }

  const ticketCategories = {access: 'Acceso', payment: 'Pagos', inventory: 'Inventario', purchases: 'Compras'};
  const ticketStates = {pending: 'Pendiente', assigned: 'En atención', resolved: 'Resuelto'};
  const saleStates = {paid_pey: 'CoDi confirmado', paid_cash: 'Pagada en efectivo', pending: 'Pendiente',
    por_conciliar: 'Por conciliar', expired: 'Vencida', failed: 'Fallida', creating_qr: 'Preparando QR'};
  const reviewOutcomes = {confirmed: 'CoDi confirmado.', no_payment: 'PEY no reporta un pago verificado.',
    discrepancy: 'El folio requiere conciliación.', provider_unavailable: 'No se pudo verificar con PEY.',
    recently_checked: 'Consulta reciente. Revisa cuándo puedes volver a consultar.', unavailable: 'El folio no admite otra consulta.'};

  async function loadSupport(valid, folio = null, expected = null, ticket = null, offset = 0) {
    const panel = $('soporte-body');
    const summary = element('div');
    const sale = input('Folio de venta (opcional)', {maxLength: 36, value: folio || ''});
    const note = input('Descripción', {required: true, maxLength: 1000});
    const subject = input('Asunto', {required: true, maxLength: 120});
    const category = select('Categoría', Object.entries(ticketCategories), folio ? 'payment' : 'access');
    let traceRevision = 0;

    async function showTrace(check, id, expectedStatus = null, outcome = null) {
      const revision = ++traceRevision;
      if (!uuidPattern.test(id)) throw Object.assign(new Error('Revisa el folio de venta.'), {status: 422});
      const path = '/api/owner/support/sales/' + id;
      const trace = await (expectedStatus ? pendingRecord(path) : api(path));
      const open = ['pending', 'creating_qr'].includes(trace.sale.status) && Date.parse(trace.sale.expiresAt) > Date.now();
      if (expectedStatus === 'por_conciliar' && trace.sale.status !== expectedStatus ||
          expectedStatus === 'en_espera' && !open) throw unavailable();
      if (!valid() || !check() || revision !== traceRevision) return;
      const review = trace.review;
      summary.replaceChildren(element('h3','Seguimiento del folio'),
        element('p', (saleStates[trace.sale.status] || trace.sale.status) + ' · ' + money(trace.sale.chargedCents)));
      if (trace.sale.paymentMethod === 'pey') {
        summary.append(element('p', review.lastSuccessfulCheckAt ? 'Última consulta exitosa · ' +
          formatTimestamp(review.lastSuccessfulCheckAt) : 'Sin consulta exitosa registrada.'));
        if (review.eligible) {
          const control = button('Revisar con PEY', operation('soporte', async stillHere => {
            const result = await api(path + '/review', {method: 'POST'});
            if (stillHere() && valid()) await showTrace(stillHere, id, null, result.outcome);
          }));
          if (review.retryAt) {
            control.disabled = true;
            summary.append(element('p','Próxima consulta · ' + formatTimestamp(review.retryAt)));
            setTimeout(() => { if (control.isConnected && valid()) control.disabled = false; },
              Math.max(0, Date.parse(review.retryAt) - Date.now()));
          }
          summary.append(control);
        }
      }
      for (const item of trace.payments) summary.append(element('p',
        (item.source === 'webhook' ? 'Webhook PEY' : item.source === 'reconcile' ? 'Conciliación' : 'Caja') +
        ' · ' + money(item.amountCents) + ' · ' + (item.applied ? 'Aplicado' : 'Sin aplicar')));
      const eventLabels = {applied:'Aplicado',amount_mismatch:'Importe distinto',duplicate_transaction:'Transacción repetida',
        extra_payment:'Pago adicional',late_payment:'Pago tardío'};
      for (const item of trace.webhooks) summary.append(element('p','Evento PEY · ' + (eventLabels[item.outcome] || item.outcome)));
      status('soporte-status',outcome ? reviewOutcomes[outcome] : '');
      if (expectedStatus) { summary.tabIndex = -1; summary.focus(); }
    }

    if (ticket) {
      const path = ticketPath + '/' + ticket;
      const data = await api(path);
      if (!valid()) return;
      const events = element('ul');
      events.className = 'records';
      const timeline = {reply:'Respuesta',resolve:'Resolución',reopen:'Reapertura'};
      function appendPage(page) {
        for (const item of page.events) events.append(element('li',null,[
          element('strong',timeline[item.kind] + ' · ' + (item.actorType === 'staff' ? 'Abarpay' : 'Dueño')),
          element('p',item.message), element('small',item.createdAt && formatTimestamp(item.createdAt)),
        ]));
        if (page.hasMore) {
          const more = button('Más actividad',operation('soporte',async check => {
            const next = await api(path + '?after=' + page.events.at(-1).id);
            if (valid() && check()) { more.remove(); appendPage(next); status('soporte-status',''); }
          }));
          events.after(more);
        }
      }
      const message = input('Mensaje o motivo', {required:true,maxLength:1000});
      const entry = element('form',null,[message.label]);
      function action(actionName,label) {
        return button(label,operation('soporte',async check => {
          if (!entry.reportValidity()) { status('soporte-status','Escribe el mensaje o motivo.'); return; }
          await write(path + '/actions',{action:actionName,version:data.version,message:message.field.value});
          if (valid() && check()) await loadSupport(check,null,null,ticket);
        }));
      }
      entry.addEventListener('submit',event => event.preventDefault());
      if (data.status === 'open') entry.append(action('reply','Enviar respuesta'),action('resolve','Resolver ticket'));
      else entry.append(action('reopen','Reabrir ticket'));
      panel.replaceChildren(link('Volver a tickets','#/soporte'),element('h3',data.subject || 'Ticket sin categoría'),
        element('p',(ticketCategories[data.category] || 'Sin categoría') + ' · ' + ticketStates[data.queueStatus]),
        element('p',data.note), events, entry, summary);
      appendPage(data);
      status('soporte-status','');
      if (data.saleId) await showTrace(valid,data.saleId);
      return;
    }

    const data = await api(ticketPath + '?offset=' + offset);
    if (!valid()) return;
    const saleLookup = input('Folio a consultar', {required:true,maxLength:36,value:folio || ''});
    const list = element('ul');
    list.className = 'records';
    for (const row of data.items) list.append(element('li',null,[
      link(row.subject || 'Ticket sin categoría','#/soporte?ticket=' + row.id),
      element('p',(ticketCategories[row.category] || 'Sin categoría') + ' · ' + ticketStates[row.queueStatus]),
    ]));
    panel.replaceChildren(form('Consultar venta',operation('soporte',check => showTrace(check,saleLookup.field.value.trim())),
      [saleLookup.label]),summary,
    form('Abrir ticket',operation('soporte',async check => {
      const result = await write(ticketPath,{saleId:sale.field.value.trim() || null,subject:subject.field.value,
        category:category.field.value,note:note.field.value});
      if (valid() && check()) location.hash = '#/soporte?ticket=' + result.id;
    }),[subject.label,category.label,sale.label,note.label]),
    element('h3','Tickets del negocio'), list.childElementCount ? list : element('p','No hay tickets.'));
    if (offset) panel.append(link('Tickets anteriores','#/soporte?desde=' + (offset - 30)));
    if (data.hasMore) panel.append(link('Más tickets','#/soporte?desde=' + (offset + 30)));
    status('soporte-status','');
    if (folio) await showTrace(valid,folio,expected);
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

  async function loadMargin(valid) {
    const path = '/api/owner/margin-report';
    const panel = $('margen-body');
    const access = await api(path + '/access');
    if (!valid()) return;
    if (!access.periods.length) {
      status('margen-status', 'El reporte de margen no está disponible para este negocio.');
      return;
    }
    const todayAllowed = access.periods.some(period => period.starts_on <= access.today && access.today <= period.ends_on);
    const previousEnd = access.periods.map(period => period.ends_on).filter(end => end < access.today).sort().at(-1);
    const day = todayAllowed ? access.today : previousEnd || access.periods[0].starts_on;
    const from = input('Desde', {type: 'date', value: day, required: true});
    const to = input('Hasta', {type: 'date', value: day, required: true});
    const product = select('Producto o servicio', [['', 'Todos'], ...access.products.map(item => [item.id, item.name])]);
    const method = select('Método', [['', 'Todos'], ['cash', 'Efectivo'], ['codi', 'CoDi']]);
    const employee = select('Empleado', [['', 'Todos'], ...access.employees.map(item => [item.id, item.name])]);
    const result = element('div');
    result.className = 'stack';
    const amount = cents => cents === null ? '—' : money(cents);
    const percent = value => value === null ? '—' : new Intl.NumberFormat('es-MX', {maximumFractionDigits: 2}).format(value) + ' %';
    const stateNames = {known: 'Con costo', unknown: 'Sin costo', conflict: 'Conflicto de inventario',
      demo: 'CoDi de prueba', unclassified: 'CoDi sin clasificar'};
    const limit = 30;
    let readRevision = 0;

    function saleLink(row) {
      return link('Consultar folio ' + row.saleId, '#/soporte?folio=' + row.saleId);
    }

    function paint(report, params, offset) {
      const t = report.totals;
      const totals = element('dl');
      totals.className = 'metrics';
      for (const [label, value] of [
        ['Ventas con costo', amount(t.coveredSalesCents)], ['Costo de lo vendido', amount(t.costCents)],
        ['Margen bruto sobre ventas con costo', t.marginCents === null ? 'Sin datos de costo' : amount(t.marginCents) + ' · ' + percent(t.marginPercent)],
        ['Ventas sin costo', amount(t.unknownSalesCents)], ['Conflictos de inventario', amount(t.conflictSalesCents)],
        ['Cobertura por importe', percent(t.amountCoveragePercent)],
        ['Cobertura por partidas', percent(t.lineCoveragePercent) + ' · ' + t.coveredLines + ' de ' + t.totalLines],
      ]) totals.append(element('div', null, [element('dt', label), element('dd', value)]));
      result.replaceChildren(totals);
      const csvCount = t.totalLines + Object.values(report.otherCodi).reduce((sum, group) => sum + group.count, 0);
      if (csvCount <= 10000) result.append(link('Descargar CSV', path + '?' + new URLSearchParams({...params, output: 'csv'})));
      else result.append(element('p', 'Elige un periodo más corto para exportar.'));
      const rows = element('ul', null, report.items.map(row => element('li', null, [
        element('strong', row.name + ' · ' + showQty(row.quantityMilli) + ' ' + row.unit),
        element('p', [formatTimestamp(row.occurredAt), row.employee, row.method === 'cash' ? 'Efectivo' : 'CoDi',
          stateNames[row.status]].filter(Boolean).join(' · ')),
        element('p', 'Venta ' + amount(row.netCents) + ' · Costo ' + amount(row.costCents) + ' · Margen ' + amount(row.marginCents)),
        ...(row.status !== 'known' ? [element('small', row.costReason)] : []),
        ...($('owner-archive').hidden ? [saleLink(row)] : [element('span', row.saleId)]),
      ])));
      rows.className = 'records';
      if (rows.childElementCount) result.append(rows);
      if (Object.keys(report.otherCodi).length) {
        const details = element('details', null, [element('summary', 'CoDi fuera del margen comercial')]);
        for (const [kind, group] of Object.entries(report.otherCodi)) details.append(element('p',
          stateNames[kind] + ' · ' + group.count + ' · Cobro verificado ' + amount(group.chargedCents) +
          ' · Mercancía ' + amount(group.ticketCents)));
        for (const row of report.otherCodiItems) {
          details.append(element('p', stateNames[row.status] + ' · Cobro verificado ' + amount(row.chargedCents) +
            ' · Mercancía ' + amount(row.ticketCents), [$('owner-archive').hidden ? saleLink(row) : element('span', row.saleId)]));
        }
        result.append(details);
      }
      if (offset) result.append(button('Anteriores', operation('margen', check => fetchPage(check, params, offset - limit))));
      if (report.hasMore) result.append(button('Siguientes', operation('margen', check => fetchPage(check, params, offset + limit))));
      status('margen-status', csvCount ? '' : 'No hay ventas en el periodo seleccionado.');
    }
    async function fetchPage(check, params, offset = 0) {
      const reading = ++readRevision;
      result.replaceChildren();
      try {
        const report = await api(path + '?' + new URLSearchParams({...params, offset, limit}));
        if (valid() && check() && reading === readRevision) paint(report, params, offset);
      } catch (error) {
        if (valid() && check() && reading === readRevision) throw error;
      }
    }
    const controls = form('Consultar margen', operation('margen', check => {
      const params = {start: from.field.value, end: to.field.value};
      for (const [name, control] of Object.entries({product, method, employee})) {
        if (control.field.value) params[name] = control.field.value;
      }
      return fetchPage(check, params);
    }), [from.label, to.label, product.label, method.label, employee.label]);
    panel.replaceChildren(controls, result);
    await fetchPage(valid, {start: day, end: day});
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

  function cashMovements(shift, late, people, valid) {
    const label = late ? 'Ver ventas que llegaron después del conteo' : 'Ver movimientos incluidos en el conteo';
    const rows = element('ul');
    const panel = element('div');
    async function page(check, offset) {
      const path = '/api/owner/till/shifts/' + shift.id + '/movements?late=' + late + '&offset=' + offset;
      const data = await api(path);
      if (!check() || !valid()) return;
      const kinds = {sale: 'Venta en efectivo', in: 'Entrada', out: 'Salida'};
      const tenders = {cash: 'Efectivo', transfer: 'Transferencia', other: 'Otro medio'};
      rows.replaceChildren(...data.items.map(move => {
        const details = [formatTimestamp(move.occurredAt), people[move.actorId], move.fiadoEntryId ? '' : move.reason].filter(Boolean);
        const kind = move.fiadoEntryId ? 'Abono a fiado' : kinds[move.kind];
        if (late) details.push('Sincronizada ' + formatTimestamp(move.recordedAt));
        const row = element('li', kind + ' · ' + tenders[move.tender] + ' · ' + money(move.amountCents));
        row.append(element('p', details.join(' · ')));
        if (move.saleId) row.append(element('p', 'Folio ' + move.saleId));
        return row;
      }));
      panel.replaceChildren(rows);
      if (!data.items.length) panel.append(element('p', 'Sin movimientos.'));
      if (offset) panel.append(button('Anteriores', operation('caja', next => page(next, offset - 30))));
      if (data.hasMore) panel.append(button('Siguientes', operation('caja', next => page(next, offset + 30))));
      status('caja-status', '');
    }
    return element('div', null, [button(label, operation('caja', check => page(check, 0))), panel]);
  }

  async function loadDrawer(valid, offset = 0) {
    const data = await api('/api/owner/till?offset=' + offset);
    if (!valid()) return;
    const panel = $('caja-body');
    const labels = {delivered: 'Por revisar', accepted: 'Aceptada', observed: 'Observada'};
    panel.replaceChildren(button('Actualizar entregas', operation('caja', check => loadDrawer(check, offset))));
    if (!data.items.length) panel.append(element('p', 'Todavía no hay entregas de caja.'));
    for (const shift of data.items) {
      const card = element('article', null, [
        element('h3', formatTimestamp(shift.deliveredAt || shift.countedAt || shift.openedAt) + ' · ' + labels[shift.status]),
      ]);
      const values = [
        ['Fondo inicial', shift.openingFloatCents], ['Efectivo esperado al contar', shift.expectedCents],
        ['Efectivo contado', shift.countedCents], ['Diferencia', shift.varianceCents],
      ];
      card.append(element('dl', null, values.flatMap(([label, amount]) => [
        element('dt', label), element('dd', amount === null ? 'Sin registro' : money(amount)),
      ])));
      const recordedBy = [data.people[shift.openedBy] && 'Abrió ' + data.people[shift.openedBy],
        data.people[shift.countedBy] && 'Contó ' + data.people[shift.countedBy],
        data.people[shift.deliveredBy] && 'Entregó ' + data.people[shift.deliveredBy]].filter(Boolean);
      if (recordedBy.length) card.append(element('p', recordedBy.join(' · ')));
      card.append(cashMovements(shift, false, data.people, valid));
      if (shift.lateCount) {
        card.append(element('p', 'Ventas sincronizadas después del conteo: ' + shift.lateCount + ' · ' + money(shift.lateCents) +
          '. La diferencia original se conserva.'), cashMovements(shift, true, data.people, valid));
      }
      if (shift.status === 'delivered') {
        const decision = select('Decisión', [['', 'Elige una decisión'], ['accepted', 'Aceptar entrega'], ['observed', 'Registrar observación']]);
        decision.field.required = true;
        const reason = input('Motivo de la revisión', {required: true, maxLength: 300});
        card.append(form('Guardar revisión', operation('caja', async check => {
          await write('/api/owner/till/shifts/' + shift.id + '/review', {
            decision: decision.field.value, reason: reason.field.value.trim(), lateCount: shift.lateCount,
          });
          if (check() && valid()) await loadDrawer(check, offset);
        }), [decision.label, reason.label]));
      } else if (shift.reviewReason) {
        card.append(element('p', [data.people[shift.reviewedBy],
          shift.reviewedAt && formatTimestamp(shift.reviewedAt), shift.reviewReason].filter(Boolean).join(' · ')));
      }
      panel.append(card);
    }
    if (offset) panel.append(button('Entregas anteriores', operation('caja', check => loadDrawer(check, offset - 20))));
    if (data.hasMore) panel.append(button('Más entregas', operation('caja', check => loadDrawer(check, offset + 20))));
    status('caja-status', '');
  }

  const loaders = {compras: loadPurchases, tareas: loadTasks, soporte: loadSupport, ajustes: loadSettings,
    cierre: loadClosing, caja: loadDrawer, margen: loadMargin};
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
        } else if (section === 'compras' && search.get('proveedores') === '1') {
          await loadSuppliers(valid);
        } else if (section === 'compras' && ['por_aprobar', 'pendientes', 'sin_avance'].includes(search.get('filtro'))) {
          const offset = Number(search.get('desde'));
          await loadPurchaseQueue(valid, search.get('filtro'), Number.isSafeInteger(offset) && offset > 0 ? offset : 0);
        } else if (section === 'tareas') {
          const view = search.get('estado');
          const offset = Number(search.get('desde'));
          await loadTasks(valid, Object.hasOwn(taskViews, view) ? view : 'open',
            Number.isSafeInteger(offset) && offset > 0 ? offset : 0);
        } else if (section === 'soporte' && search.has('ticket')) {
          const ticket = search.get('ticket');
          if (!uuidPattern.test(ticket)) throw unavailable();
          await loadSupport(valid,null,null,ticket);
        } else if (section === 'soporte' && search.has('desde')) {
          const offset = Number(search.get('desde'));
          await loadSupport(valid,null,null,null,Number.isSafeInteger(offset) && offset > 0 && offset <= 10000 ? offset : 0);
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
