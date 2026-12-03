'use strict';

window.ownerOperations = ({api, status, requestError, money, quantity, scaledInput, session, formatDate}) => {
  const $ = id => document.getElementById(id);
  const pendingLabel = 'Se interrumpió la respuesta. Confirma el registro pendiente antes de iniciar otro.';
  const readVersion = new Map();
  const writes = new Set();
  let adjustment;
  let customer;
  let reminderContact;
  let fiadoOffset = 0;
  let fiadoFilters = new URLSearchParams();
  let teamMember;
  let teamItems = [];
  let teamDevices = new Map();
  let inviteRevision = 0;
  let adjustmentTrigger;
  let teamTrigger;

  function asQuantity(milli, unit) {
    const label = unit === 'pieza' && milli !== 1000 ? 'piezas' : unit;
    return quantity.format(milli / 1000) + ' ' + label;
  }

  function record(title, detail, button) {
    const row = document.createElement('li');
    const heading = document.createElement('div');
    heading.className = 'record-title';
    const label = document.createElement('strong');
    label.textContent = title;
    heading.append(label);
    if (button) heading.append(button);
    const description = document.createElement('small');
    description.textContent = detail;
    row.append(heading, description);
    return row;
  }

  function actionButton(text, label, handler) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'secondary';
    button.textContent = text;
    button.setAttribute('aria-label', label);
    button.addEventListener('click', handler);
    return button;
  }

  async function loadSection(section, endpoint, draw) {
    const identity = session();
    const version = (readVersion.get(section) || 0) + 1;
    readVersion.set(section, version);
    $('refresh-' + section).disabled = true;
    status(section + '-status', 'Cargando…');
    try {
      const data = await api(endpoint);
      if (session() !== identity || readVersion.get(section) !== version) return;
      status(section + '-status', '');
      draw(data);
      return true;
    } catch (error) {
      if (session() === identity && readVersion.get(section) === version) {
        requestError(section + '-status', error, 'No se pudo actualizar. Intenta de nuevo.');
      }
    } finally {
      if (readVersion.get(section) === version) $('refresh-' + section).disabled = false;
    }
  }

  function pendingKey(section) {
    return 'abarpay.owner.operation.' + session().tenantId + '.' + section;
  }

  function pending(section) {
    try { return JSON.parse(sessionStorage.getItem(pendingKey(section))); }
    catch (_) { return null; }
  }

  async function submit(section, statusId, input, refresh, syncControls) {
    const identity = session();
    if (!identity || writes.has(section)) return;
    const storageKey = pendingKey(section);
    const saved = pending(section);
    const attempt = saved || {...input, key: crypto.randomUUID()};
    if (!attempt.url) return;
    try {
      if (!saved) sessionStorage.setItem(storageKey, JSON.stringify(attempt));
    } catch (_) {
      status(statusId, 'El navegador no pudo guardar el intento. Revisa su configuración.', true);
      return;
    }
    writes.add(section);
    syncControls();
    status(statusId, 'Guardando…');
    try {
      await api(attempt.url, {method: attempt.method || 'POST', body: attempt.body, key: attempt.key});
      sessionStorage.removeItem(storageKey);
      if (session() !== identity) return;
      status(statusId, 'Guardado.');
      await refresh();
    } catch (error) {
      if (session() !== identity) return;
      if ([400, 404, 409, 422].includes(error.status)) {
        sessionStorage.removeItem(storageKey);
        status(statusId, error.message, true);
        if (section === 'inventory' && error.status === 409) {
          adjustment = null;
          await loadInventory();
          status('inventory-status', 'La existencia cambió. Selecciona el producto y vuelve a confirmar el conteo.', true);
          $('inventory-status').tabIndex = -1;
          $('inventory-status').focus();
        }
      } else requestError(statusId, error, pendingLabel);
    } finally {
      writes.delete(section);
      if (session() === identity) syncControls();
    }
  }

  function syncAdjustment() {
    const saved = pending('inventory');
    $('adjust-panel').hidden = !saved && !adjustment;
    $('adjust-form').hidden = !!saved || !adjustment;
    $('retry-inventory').hidden = !saved;
    $('retry-inventory').disabled = writes.has('inventory');
    if (saved) {
      $('adjust-label').textContent = saved.label;
      if (!writes.has('inventory') && !$('adjust-status').textContent) status('adjust-status', pendingLabel, true);
    }
  }

  async function loadInventory() {
    syncAdjustment();
    return loadSection('inventory', '/api/owner/inventory', data => {
      $('inventory-items').replaceChildren(...data.items.map(item => {
        const stock = item.unlimitedStock ? 'Existencia ilimitada' : asQuantity(item.stockMilli, item.unit);
        const button = item.unlimitedStock ? null : actionButton('Ajustar', 'Ajustar ' + item.name, event => {
          if (pending('inventory')) {
            syncAdjustment();
            $('retry-inventory').focus();
            return;
          }
          adjustment = item;
          adjustmentTrigger = event.currentTarget;
          $('adjust-label').textContent = item.name + ' · Actual: ' + stock;
          $('adjust-stock').value = String(item.stockMilli / 1000);
          $('adjust-reason').value = '';
          status('adjust-status', '');
          syncAdjustment();
          $('adjust-stock').focus();
        });
        const row = record(item.name, stock, button);
        row.dataset.productId = item.id;
        row.dataset.stockMilli = item.stockMilli;
        return row;
      }));
      $('inventory-movements').replaceChildren(...data.movements.map(entry => {
        const change = (entry.deltaMilli > 0 ? '+' : '') + quantity.format(entry.deltaMilli / 1000);
        const reason = {sale: 'Venta', sale_oversell: 'Faltante por venta sin conexión'}[entry.reason] || entry.reason;
        return record(entry.name + ' · ' + change, reason +
          ' · ' + formatDate(entry.createdAt));
      }));
      $('inventory-movements-empty').hidden = data.movements.length > 0;
      if (adjustment && !pending('inventory') &&
          data.items.find(item => item.id === adjustment.id)?.stockMilli !== adjustment.stockMilli) {
        adjustment = null;
        syncAdjustment();
        status('inventory-status', 'La existencia cambió. Vuelve a seleccionar el producto y confirma el conteo.', true);
      } else if (!data.items.length) {
        status('inventory-status', 'Agrega productos en Catálogo para ver sus existencias.');
      }
    });
  }

  function saveAdjustment(input) {
    return submit('inventory', 'adjust-status', input, async () => {
      adjustment = null;
      if (await loadInventory()) status('inventory-status', 'Existencia confirmada.');
    }, syncAdjustment);
  }

  $('adjust-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!adjustment) return;
    const stockMilli = scaledInput('adjust-stock', 3);
    const reason = $('adjust-reason').value.trim();
    if (stockMilli === null || stockMilli > 2147483647 || !reason) {
      status('adjust-status', 'Revisa la existencia contada y escribe el motivo.', true);
      return;
    }
    saveAdjustment({
      url: '/api/owner/inventory/' + adjustment.id + '/adjust',
      label: adjustment.name + ' · Conteo: ' + asQuantity(stockMilli, adjustment.unit),
      body: {stockMilli, expectedStockMilli: adjustment.stockMilli, reason},
    });
  });
  $('cancel-adjust').addEventListener('click', () => {
    adjustment = null;
    syncAdjustment();
    (adjustmentTrigger?.isConnected ? adjustmentTrigger : $('refresh-inventory')).focus();
  });
  $('retry-inventory').addEventListener('click', () => saveAdjustment());
  $('refresh-inventory').addEventListener('click', loadInventory);

  function syncForm(section, formId, statusId) {
    const saved = pending(section);
    $(formId).hidden = !!saved;
    $('retry-' + section).hidden = !saved;
    $('retry-' + section).disabled = writes.has(section);
    if (saved && !writes.has(section) && !$(statusId).textContent) {
      status(statusId, saved.label + ' · ' + pendingLabel, true);
    }
    return saved;
  }

  function syncCustomerForm() {
    syncForm('customer', 'customer-form', 'customer-status');
  }

  function syncFiadoForm() {
    const saved = syncForm('fiado', 'fiado-entry-form', 'fiado-entry-status');
    $('fiado-detail').hidden = !saved && !customer;
    $('refresh-fiado-detail').hidden = !customer;
    $('fiado-credit-panel').hidden = !customer;
    $('fiado-requests').hidden = !!saved || !customer || !$('fiado-request-items').childElementCount;
    configureFiadoCharge();
    if (!customer) {
      $('fiado-customer').textContent = saved?.label || '';
      $('fiado-balance').textContent = '';
      $('fiado-entries').replaceChildren();
    }
    return saved;
  }

  function balanceLabel(cents) {
    return cents < 0 ? 'Saldo a favor ' + money(-cents) : 'Saldo pendiente ' + money(cents);
  }

  function loadFiado(offset = fiadoOffset) {
    syncCustomerForm();
    syncFiadoForm();
    const limit = 20;
    const params = new URLSearchParams(fiadoFilters);
    params.set('offset', offset);
    params.set('limit', limit);
    return loadSection('fiado', '/api/owner/fiado/portfolio?' + params, data => {
      fiadoOffset = offset;
      $('fiado-prev').hidden = offset === 0;
      $('fiado-next').hidden = !data.hasMore;
      $('fiado-portfolio-total').textContent = money(data.outstandingCents) + ' por cobrar · ' +
        data.customersWithDebt + ' clientes con saldo';
      $('fiado-items').replaceChildren(...data.items.map(item => record(
        item.name,
        [item.lastPaymentAt ? 'Último abono ' + formatDate(Date.parse(item.lastPaymentAt) / 1000) : 'Sin abonos registrados',
          item.pendingOverrides ? item.pendingOverrides + (item.pendingOverrides === 1 ? ' solicitud pendiente' : ' solicitudes pendientes') : ''
        ].filter(Boolean).join(' · '),
        actionButton('Ver cuenta', 'Ver cuenta de ' + item.name, () => openCustomer(item)),
      )));
      if (!data.items.length) status('fiado-status', 'No hay clientes que coincidan con la búsqueda.');
    });
  }

  function resetReminder() {
    reminderContact = null;
    $('fiado-contact').reset();
    $('fiado-message').textContent = '';
    $('fiado-reminder-last').textContent = '';
    $('fiado-whatsapp').removeAttribute('href');
    $('fiado-preview').hidden = true;
    $('fiado-reminder-preview').hidden = true;
    status('fiado-reminder-status', '');
  }

  function openCustomer(item) {
    if (writes.has('fiado')) return;
    const attempt = pending('fiado');
    if (attempt && !attempt.url.startsWith(customerRoute(item) + '/')) {
      syncFiadoForm();
      $('retry-fiado').focus();
      return;
    }
    if (item.id !== customer?.id) {
      resetReminder();
      $('fiado-entry-form').reset();
      $('fiado-credit-form').reset();
      $('fiado-credit-panel').open = false;
      status('fiado-credit-status', '');
      $('fiado-request-items').replaceChildren();
      $('fiado-entries').replaceChildren();
      status('fiado-entry-status', '');
    }
    customer = item;
    $('fiado-customer').textContent = item.name;
    $('fiado-balance').textContent = '';
    syncFiadoForm();
    $('fiado-customer').tabIndex = -1;
    $('fiado-customer').focus();
    loadCustomer();
  }

  function customerRoute(item) {
    return '/api/owner/fiado/customers/' + item.id;
  }

  function loadCustomer() {
    if (!customer) return;
    return loadSection('fiado-detail', customerRoute(customer), data => {
      $('fiado-balance').textContent = balanceLabel(data.balanceCents);
      $('fiado-limit').value = data.creditLimitCents == null ? '' : (data.creditLimitCents / 100).toFixed(2);
      $('fiado-days').value = data.dueDays ?? '';
      renderFiadoRequests(data.overrideRequests || []);
      reminderContact = data;
      $('fiado-phone').value = data.phone || '';
      $('fiado-consent').checked = data.remindersConsent;
      $('fiado-preview').hidden = !(data.phone && data.remindersConsent && data.balanceCents > 0);
      $('fiado-reminder-preview').hidden = true;
      $('fiado-reminder-last').textContent = data.lastReminderAt
        ? 'Último recordatorio registrado · ' + formatDate(Date.parse(data.lastReminderAt) / 1000) : 'Sin recordatorios registrados.';
      $('fiado-entries').replaceChildren(...data.items.map(entry => {
        const kind = entry.kind === 'payment' ? 'Abono' : 'Cargo';
        const methods = {cash: 'Efectivo', transfer: 'Transferencia'};
        const method = entry.kind === 'payment' ? methods[entry.paymentMethod] || 'Método sin registrar' : '';
        return record(kind + ' · ' + money(entry.amountCents), [method, entry.note, entry.dueDate ? 'Vence ' + displayFiadoDate(entry.dueDate) : '',
          entry.overrideReason ? 'Excepción' + (entry.approvedBy ? ' autorizada por ' + entry.approvedBy : '') +
            ': ' + entry.overrideReason : '', formatDate(entry.createdAt)].filter(Boolean).join(' · '));
      }));
      if (!data.items.length) status('fiado-detail-status', 'Todavía no hay movimientos.');
    });
  }

  function displayFiadoDate(date) {
    return date.split('-').reverse().join('/');
  }

  function configureFiadoCharge() {
    const charge = $('fiado-kind').value === 'charge';
    $('fiado-charge-options').hidden = !charge;
    const override = charge && $('fiado-override').checked;
    $('fiado-override-reason-label').hidden = !override;
    $('fiado-override-reason').required = override;
  }

  function renderFiadoRequests(requests) {
    const selected = customer;
    const items = requests.map(request => {
      const item = record(money(request.amountCents), [
        request.requester ? 'Solicitó ' + request.requester : '',
        request.note,
        request.dueDate ? 'Vence ' + displayFiadoDate(request.dueDate) : '',
      ].filter(Boolean).join(' · '));
      const form = document.createElement('form');
      const label = document.createElement('label');
      label.textContent = 'Motivo de la autorización';
      const input = document.createElement('input');
      input.required = true;
      input.maxLength = 300;
      label.append(input);
      const button = document.createElement('button');
      button.textContent = 'Autorizar y registrar cargo';
      form.append(label, button);
      form.addEventListener('submit', event => {
        event.preventDefault();
        if (customer !== selected || pending('fiado')) return;
        const reason = input.value.trim();
        if (!reason) { status('fiado-entry-status', 'Escribe el motivo de la autorización.', true); return; }
        saveFiado({
          url: customerRoute(selected) + '/override-requests/' + request.id + '/approve',
          label: selected.name + ' · ' + money(request.amountCents), body: {reason},
        });
      });
      item.append(form);
      return item;
    });
    $('fiado-request-items').replaceChildren(...items);
    $('fiado-requests').hidden = !items.length || !!pending('fiado');
  }

  function amountAndNote(prefix, statusId) {
    const amountCents = scaledInput(prefix + '-amount', 2);
    const note = $(prefix + '-note').value.trim();
    if (!amountCents || amountCents > 2147483647 || !note) {
      status(statusId, 'Escribe un importe mayor que cero y un concepto.', true);
      return null;
    }
    return {amountCents, note};
  }

  function saveCustomer(input) {
    return submit('customer', 'customer-status', input, async () => {
      $('customer-form').reset();
      await loadFiado();
    }, syncCustomerForm);
  }

  function saveFiado(input) {
    return submit('fiado', 'fiado-entry-status', input, async () => {
      $('fiado-entry-form').reset();
      await Promise.all([loadFiado(), loadCustomer()]);
    }, syncFiadoForm);
  }

  $('customer-form').addEventListener('submit', event => {
    event.preventDefault();
    const name = $('customer-name').value.trim();
    if (!name) { status('customer-status', 'Escribe el nombre del cliente.', true); return; }
    saveCustomer({url: '/api/owner/fiado/customers', label: name, body: {name}});
  });
  $('fiado-kind').addEventListener('change', configureFiadoCharge);
  $('fiado-override').addEventListener('change', configureFiadoCharge);
  $('fiado-entry-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!customer || pending('fiado')) return;
    const movement = amountAndNote('fiado', 'fiado-entry-status');
    if (!movement) return;
    const kind = $('fiado-kind').value;
    const charge = kind === 'charge';
    const override = charge && $('fiado-override').checked;
    const reason = $('fiado-override-reason').value.trim();
    if (override && !reason) {
      status('fiado-entry-status', 'Escribe el motivo de la excepción.', true);
      return;
    }
    const dueDate = charge ? $('fiado-due-date').value || null : null;
    saveFiado({
      url: customerRoute(customer) + (override ? '/overrides' : '/entries'),
      label: customer.name + ' · ' + money(movement.amountCents),
      body: override ? {...movement, dueDate, reason} : {...movement, kind, dueDate},
    });
  });

  $('fiado-credit-form').addEventListener('submit', async event => {
    event.preventDefault();
    const selected = customer;
    const identity = session();
    if (!selected || !identity) return;
    const rawLimit = $('fiado-limit').value.trim();
    const limit = rawLimit === '' ? null : scaledInput('fiado-limit', 2);
    if (rawLimit !== '' && limit == null) {
      status('fiado-credit-status', 'Escribe un límite válido con hasta dos decimales.', true);
      return;
    }
    const rawDays = $('fiado-days').value;
    const control = event.submitter;
    if (control) control.disabled = true;
    try {
      await api(customerRoute(selected) + '/credit-terms', {
        method: 'PATCH', body: {creditLimitCents: limit, dueDays: rawDays === '' ? null : Number(rawDays)},
      });
      if (session() === identity && customer === selected) status('fiado-credit-status', 'Límite y plazo guardados.');
    } catch (error) {
      if (session() === identity && customer === selected) requestError('fiado-credit-status', error, 'No se pudo guardar.');
    } finally { if (control) control.disabled = false; }
  });
  $('retry-customer').addEventListener('click', () => saveCustomer());
  $('retry-fiado').addEventListener('click', () => saveFiado());
  $('refresh-fiado').addEventListener('click', () => loadFiado());
  $('fiado-filter').addEventListener('submit', event => {
    event.preventDefault();
    fiadoFilters = new URLSearchParams({q: $('fiado-query').value});
    if ($('fiado-unpaid').value) fiadoFilters.set('unpaid_days', $('fiado-unpaid').value);
    if ($('fiado-pending-only').checked) fiadoFilters.set('pending_override', 'true');
    loadFiado(0);
  });
  $('fiado-prev').addEventListener('click', () => loadFiado(Math.max(0, fiadoOffset - 20)));
  $('fiado-next').addEventListener('click', () => loadFiado(fiadoOffset + 20));

  $('fiado-contact').addEventListener('input', () => {
    $('fiado-preview').hidden = true;
    $('fiado-reminder-preview').hidden = true;
  });
  $('fiado-contact').addEventListener('submit', async event => {
    event.preventDefault();
    if (!customer) return;
    const selected = customer;
    const identity = session();
    const control = event.submitter;
    if (control) control.disabled = true;
    try {
      await api(customerRoute(selected) + '/contact', {method: 'PATCH', body: {
        phone: $('fiado-phone').value, remindersConsent: $('fiado-consent').checked,
      }});
      if (session() === identity && customer === selected) {
        status('fiado-reminder-status', 'Contacto guardado.');
        await loadCustomer();
      }
    } catch (error) {
      if (session() === identity && customer === selected) requestError('fiado-reminder-status', error, 'No se pudo guardar el contacto.');
    } finally { if (control) control.disabled = false; }
  });
  $('fiado-preview').addEventListener('click', () => {
    const phone = reminderContact?.phone?.replace(/^\+/, '');
    if (!/^[1-9][0-9]{7,14}$/.test(phone || '')) {
      status('fiado-reminder-status', 'Guarda un número válido.', true);
      return;
    }
    const message = 'Hola, ' + customer.name + '. Te escribimos de ' + $('store-name').textContent +
      ' para recordarte que tienes un saldo pendiente. Cuando puedas, comunícate con nosotros para revisarlo. Gracias.';
    $('fiado-message').textContent = message;
    $('fiado-whatsapp').href = 'https://wa.me/' + phone + '?text=' + encodeURIComponent(message);
    $('fiado-reminder-preview').hidden = false;
    $('fiado-whatsapp').focus();
  });
  $('fiado-mark-sent').addEventListener('click', () => {
    if (!customer) return;
    const selected = customer;
    const section = 'reminder.' + selected.id;
    const control = $('fiado-mark-sent');
    submit(section, 'fiado-reminder-status', {url: customerRoute(selected) + '/reminders'}, async () => {
      if (customer === selected) await loadCustomer();
    }, () => { control.disabled = writes.has(section); });
  });
  $('refresh-fiado-detail').addEventListener('click', loadCustomer);

  function syncExpenseForm() {
    syncForm('expenses', 'expense-form', 'expense-status');
  }

  function loadExpenses() {
    syncExpenseForm();
    return loadSection('expenses', '/api/owner/expenses', data => {
      $('expenses-total').textContent = 'Total registrado ' + money(data.totalCents);
      $('expenses-items').replaceChildren(...data.items.map(entry => record(
        entry.note || 'Gasto', money(entry.amountCents) + ' · ' + formatDate(entry.createdAt),
      )));
      if (!data.items.length) status('expenses-status', 'Todavía no hay gastos.');
    });
  }

  function saveExpense(input) {
    return submit('expenses', 'expense-status', input, async () => {
      $('expense-form').reset();
      await loadExpenses();
    }, syncExpenseForm);
  }

  $('expense-form').addEventListener('submit', event => {
    event.preventDefault();
    const body = amountAndNote('expense', 'expense-status');
    if (body) saveExpense({
      url: '/api/owner/expenses', label: body.note + ' · ' + money(body.amountCents), body,
    });
  });
  $('retry-expenses').addEventListener('click', () => saveExpense());
  $('refresh-expenses').addEventListener('click', loadExpenses);

  const teamFields = {
    'team-sell': 'canSell', 'team-fiado': 'canFiado',
    'team-inventory': 'canInventory', 'team-active': 'active',
  };
  const memberName = item => item.name || item.email || (item.role === 'owner' ? 'Dueño del negocio' : 'Persona vinculada');

  function syncTeam() {
    const saved = syncForm('team', 'team-form', 'team-edit-status');
    $('team-editor').hidden = !saved && !teamMember;
    const device = teamDevices.get(teamMember?.userId);
    $('replace-team-device').hidden = !privateInvites || !device?.canReplace;
    $('team-device-status').textContent = teamMember ? deviceDetails(device).join(' · ') : '';
    if (saved) $('team-member').textContent = saved.label;
  }

  let privateInvites = false;

  function deviceDetails(device) {
    if (!device) return [];
    const details = [device.status === 'linked' ? 'Celular vinculado' : 'Sin celular vinculado'];
    if (device.linkedAt) details.push('Vinculado el ' + formatDate(Date.parse(device.linkedAt) / 1000));
    if (device.replacementExpiresAt) {
      details.push('Reemplazo pendiente hasta el ' + formatDate(Date.parse(device.replacementExpiresAt) / 1000));
    }
    return details;
  }

  async function loadPrivateInvites() {
    const identity = session();
    if (!identity) return;
    const revision = ++inviteRevision;
    let data;
    try { data = await api('/api/employee-enrollment/invitations?include_devices=true'); }
    catch (error) {
      if (session() !== identity || revision !== inviteRevision || error.status === 404) return;
      requestError('team-invite-status', error, 'No se pudieron cargar las invitaciones.');
      return;
    }
    if (session() !== identity || revision !== inviteRevision) return;
    privateInvites = true;
    teamDevices = new Map((data.devices || []).map(device => [device.userId, device]));
    drawTeam();
    syncTeam();
    $('team-invite-phone-label').hidden = true;
    $('team-invite-phone').disabled = true;
    $('team-invite-name-label').hidden = false;
    $('team-invite-name').disabled = false;
    $('team-invite-name').required = true;
    const labels = {pending: 'Pendiente', accepted: 'Aceptada', expired: 'Vencida', revoked: 'Revocada'};
    $('team-invite-list').replaceChildren(...data.items.map(item => {
      const revoke = item.status === 'pending' ? actionButton('Revocar', 'Revocar invitación de ' + item.name, async event => {
        const button = event.currentTarget;
        button.disabled = true;
        try {
          await api('/api/employee-enrollment/invitations/' + item.id, {method: 'DELETE'});
          if (session() !== identity) return;
          clearInviteLink();
          await loadPrivateInvites();
        } catch (error) {
          if (session() === identity) requestError('team-invite-status', error, 'No se pudo revocar.');
        }
        button.disabled = false;
      }) : null;
      const when = item.acceptedAt || item.revokedAt || item.expiresAt;
      return record(item.name, [
        item.replacement ? 'Reemplazo de celular' : 'Invitación de empleado',
        labels[item.status], when && (item.status === 'pending' ? 'Vence el ' : '') + formatDate(Date.parse(when) / 1000),
      ].filter(Boolean).join(' · '), revoke);
    }));
    $('team-invite-empty').hidden = data.items.length > 0;
  }

  function loadTeam() {
    syncTeam();
    loadPrivateInvites();
    return loadSection('team', '/api/tenant/members', data => {
      teamItems = data.items;
      drawTeam();
    });
  }

  function drawTeam() {
    const activeMember = document.activeElement?.dataset.teamEdit;
    const items = $('team-items');
    items.replaceChildren(...teamItems.map(item => {
      const name = memberName(item);
      const role = item.role === 'owner' ? 'Dueño' : 'Empleado';
      const details = [role, item.active ? 'Acceso activo' : 'Acceso suspendido'];
      if (item.role !== 'owner') {
        const permissions = [item.canSell && 'Cobrar', item.canFiado && 'Fiar', item.canInventory && 'Ajustar inventario']
          .filter(Boolean);
        details.push(permissions.length ? permissions.join(', ') : 'Sin permisos de operación');
        details.push(...deviceDetails(teamDevices.get(item.userId)));
      }
      const edit = item.role === 'owner' ? null : actionButton('Editar permisos', 'Editar permisos de ' + name, event => {
        if (pending('team')) { syncTeam(); $('retry-team').focus(); return; }
        teamMember = item;
        teamTrigger = event.currentTarget;
        $('team-member').textContent = name;
        status('team-edit-status', '');
        for (const [field, key] of Object.entries(teamFields)) $(field).checked = item[key];
        syncTeam();
        $('team-sell').focus();
      });
      if (edit) edit.dataset.teamEdit = item.userId;
      return record(name, details.join(' · '), edit);
    }));
    if (activeMember) items.querySelector('[data-team-edit="' + activeMember + '"]')?.focus();
  }

  function saveTeam(input) {
    return submit('team', 'team-edit-status', input, async () => {
      teamMember = null;
      if (await loadTeam()) status('team-status', 'Permisos guardados.');
    }, syncTeam);
  }

  $('team-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!teamMember) return;
    const body = Object.fromEntries(Object.entries(teamFields).map(([field, key]) => [key, $(field).checked]));
    saveTeam({url: '/api/tenant/members/' + teamMember.userId, method: 'PATCH', label: memberName(teamMember), body});
  });
  $('replace-team-device').addEventListener('click', async event => {
    if (!teamDevices.get(teamMember?.userId)?.canReplace) return;
    const control = event.currentTarget;
    const identity = session();
    if (!confirm('Sincroniza las ventas del celular anterior antes de entregar este enlace. El acceso anterior se cerrará cuando se vincule el celular nuevo.')) return;
    control.disabled = true;
    try {
      const invitation = await api('/api/employee-enrollment/invitations/replacement/' + teamMember.userId, {method: 'POST'});
      if (session() !== identity) return;
      showInviteLink(invitation, true);
      await loadPrivateInvites();
      status('team-invite-status', 'Comparte el enlace privado con la persona desde su nuevo celular.');
    } catch (error) {
      if (session() === identity) requestError('team-edit-status', error, 'No se pudo preparar el reemplazo.');
    } finally { control.disabled = false; }
  });

  $('retry-team').addEventListener('click', () => saveTeam());
  $('cancel-team').addEventListener('click', () => {
    teamMember = null;
    syncTeam();
    (teamTrigger?.isConnected ? teamTrigger : $('refresh-team')).focus();
  });
  $('refresh-team').addEventListener('click', loadTeam);

  function clearInviteLink() {
    $('team-invite-result').hidden = true;
    $('team-invite-url').value = '';
    $('team-invite-expiry').textContent = '';
  }

  function showInviteLink(invite, isPrivate) {
    $('team-invite-url').value = new URL((isPrivate ? '/unirse#' : '/invite/') + encodeURIComponent(invite.token), location.origin).href;
    $('team-invite-expiry').textContent = invite.expiresAt ? 'Vence el ' + formatDate(invite.expiresAt) : '';
    $('team-invite-result').hidden = false;
  }

  $('team-invite-form').addEventListener('submit', async event => {
    event.preventDefault();
    const identity = session();
    const button = $('create-team-invite');
    if (!identity || button.disabled) return;
    const digits = $('team-invite-phone').value.replace(/\D/g, '');
    const phone = digits.length === 12 && digits.startsWith('52') ? digits.slice(2) : digits;
    if (!privateInvites && phone.length !== 10) {
      status('team-invite-status', 'Escribe un número mexicano de 10 dígitos.', true);
      return;
    }
    const body = {
      ...(privateInvites ? {name: $('team-invite-name').value.trim()} : {phone}), canSell: $('invite-sell').checked, canFiado: $('invite-fiado').checked,
      canInventory: $('invite-inventory').checked,
    };
    const controls = [...event.currentTarget.elements];
    for (const control of controls) control.disabled = true;
    clearInviteLink();
    status('team-invite-status', 'Preparando la invitación…');
    try {
      const path = privateInvites ? '/api/employee-enrollment/invitations' : '/api/tenant/members/invite';
      const invite = await api(path, {method: 'POST', body});
      if (session() !== identity) return;
      showInviteLink(invite, privateInvites);
      $('team-invite-form').reset();
      if (privateInvites) await loadPrivateInvites();
      status('team-invite-status', 'Invitación lista. Comparte el enlace con la persona invitada.');
    } catch (error) {
      if (session() === identity) requestError('team-invite-status', error, 'No se pudo confirmar la invitación. Intenta de nuevo.');
    } finally {
      for (const control of controls) control.disabled = false;
      $('team-invite-phone').disabled = privateInvites;
      $('team-invite-name').disabled = !privateInvites;
    }
  });

  $('copy-team-invite').addEventListener('click', async () => {
    const field = $('team-invite-url');
    try {
      await navigator.clipboard.writeText(field.value);
      status('team-invite-status', 'Enlace copiado.');
    } catch (_) {
      field.select();
      status('team-invite-status', 'Copia el enlace seleccionado.');
    }
  });

  const sections = {inventario: loadInventory, fiado: loadFiado, gastos: loadExpenses, equipo: loadTeam};
  return {
    load(section) {
      sections[section]?.();
    },
    reset() {
      privateInvites = false;
      inviteRevision += 1;
      teamItems = [];
      teamDevices.clear();
      $('team-invite-list').replaceChildren();
      $('team-invite-empty').hidden = true;
      $('team-invite-phone-label').hidden = false;
      $('team-invite-phone').disabled = false;
      $('team-invite-name-label').hidden = true;
      $('team-invite-name').disabled = true;
      adjustment = null;
      customer = null;
      resetReminder();
      fiadoOffset = 0;
      fiadoFilters = new URLSearchParams();
      $('fiado-filter').reset();
      $('fiado-portfolio-total').textContent = '';
      $('fiado-prev').hidden = true;
      $('fiado-next').hidden = true;
      teamMember = null;
      clearInviteLink();
      for (const id of ['adjust-panel', 'fiado-detail', 'team-editor']) $(id).hidden = true;
      for (const id of ['inventory-items', 'inventory-movements', 'fiado-items', 'fiado-entries', 'fiado-request-items', 'expenses-items',
        'team-items', 'expenses-total']) $(id).replaceChildren();
      for (const id of ['adjust-status', 'customer-status', 'fiado-entry-status', 'fiado-credit-status', 'expense-status', 'team-edit-status',
        'team-invite-status']) status(id, '');
      for (const id of ['adjust-form', 'customer-form', 'fiado-entry-form', 'fiado-credit-form', 'expense-form', 'team-form', 'team-invite-form']) $(id).reset();
    },
  };
};
