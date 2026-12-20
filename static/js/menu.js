(function () {
  var body = document.body;
  var token = body.dataset.token;
  var orderMode = body.dataset.orderMode || 'dine_in';
  var online = orderMode === 'online';
  var taxPct = parseFloat(body.dataset.tax) || 0;
  var requireLogin = body.dataset.requireLogin === '1';
  var authed = body.dataset.authed === '1';
  var loginUrl = body.dataset.loginUrl || '/login';
  var csrf = document.querySelector('meta[name=csrf]').content;
  var cartScope = online ? 'online' : token;
  var CART_KEY = 'cart:' + cartScope, ORD_KEY = 'orders:' + cartScope;
  var $ = function (id) { return document.getElementById(id); };

  function load(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (e) { return fallback; }
  }
  function store(key, val) { try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) { /* ignore */ } }

  function inr(p) {
    var whole = p % 100 === 0;
    return '₹' + (p / 100).toLocaleString('en-IN', whole ? {} : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  // ---- catalogue from the server-rendered cards
  var items = {};
  document.querySelectorAll('.item').forEach(function (el) {
    items[el.dataset.id] = {
      el: el, name: el.dataset.name, price: parseInt(el.dataset.price, 10), image: el.dataset.image || '',
      veg: el.dataset.veg === '1', off: el.classList.contains('off')
    };
  });

  var cart = load(CART_KEY, {});
  Object.keys(cart).forEach(function (id) {           // drop stale / sold-out / bad entries
    var q = parseInt(cart[id], 10);
    if (!items[id] || items[id].off || !(q > 0)) delete cart[id]; else cart[id] = Math.min(q, 20);
  });

  function totals() {
    var count = 0, sub = 0;
    Object.keys(cart).forEach(function (id) { count += cart[id]; sub += cart[id] * items[id].price; });
    var tax = Math.round(sub * taxPct / 100);
    return { count: count, sub: sub, tax: tax, total: sub + tax };
  }

  function setQty(id, q) {
    q = Math.max(0, Math.min(20, q));
    if (q === 0) delete cart[id]; else cart[id] = q;
    store(CART_KEY, cart);
    render();
  }

  function render() {
    Object.keys(items).forEach(function (id) {
      var it = items[id], add = it.el.querySelector('.add'), st = it.el.querySelector('.stepper');
      if (!add) return;
      var q = cart[id] || 0;
      add.hidden = q > 0; st.hidden = q === 0;
      st.querySelector('.q').textContent = q;
    });
    var t = totals();
    $('cartCount').textContent = t.count;
    $('openCart').setAttribute('aria-label', 'Open shopping cart, ' + t.count + (t.count === 1 ? ' item' : ' items'));
    if (!$('sheet').hidden) renderSheet();
    if (t.count === 0 && !$('sheet').hidden) closeSheet();
  }

  function renderSheet() {
    var box = $('cartLines');
    box.textContent = '';
    Object.keys(cart).forEach(function (id) {
      var it = items[id];
      var row = document.createElement('div'); row.className = 'cline';
      var nm = document.createElement('div'); nm.className = 'cn';
      var thumb = document.createElement('span'); thumb.className = 'cthumb';   // the item's own photo
      var ph = document.createElement('span'); ph.className = 'photo-placeholder'; thumb.appendChild(ph);
      if (it.image) {
        var pic = document.createElement('img'); pic.src = it.image; pic.alt = '';
        pic.addEventListener('error', function () { pic.remove(); });
        thumb.appendChild(pic);
      }
      nm.appendChild(thumb);
      var dot = document.createElement('span'); dot.className = 'vd ' + (it.veg ? 'veg' : 'nonveg');
      nm.appendChild(dot); nm.appendChild(document.createTextNode(it.name));
      var st = document.createElement('div'); st.className = 'stepper2';
      var minus = document.createElement('button'); minus.type = 'button'; minus.textContent = '−';
      var q = document.createElement('b'); q.textContent = cart[id];
      var plus = document.createElement('button'); plus.type = 'button'; plus.textContent = '+';
      minus.onclick = function () { setQty(id, cart[id] - 1); };
      plus.onclick = function () { setQty(id, cart[id] + 1); };
      st.append(minus, q, plus);
      var amt = document.createElement('div'); amt.className = 'ca'; amt.textContent = inr(cart[id] * it.price);
      row.append(nm, st, amt);
      box.appendChild(row);
    });
    var t = totals();
    $('sSub').textContent = inr(t.sub); $('sTax').textContent = inr(t.tax); $('sTotal').textContent = inr(t.total);

    var past = load(ORD_KEY, []);
    $('myOrders').hidden = past.length === 0;
    var ul = $('myOrdersList'); ul.textContent = '';
    past.slice().reverse().slice(0, 8).forEach(function (o) {
      var li = document.createElement('li'), a = document.createElement('a');
      a.href = '/o/' + encodeURIComponent(o.pid); a.textContent = 'Order #' + o.no + ' (' + o.time + ')';
      li.appendChild(a); ul.appendChild(li);
    });
  }

  function openSheet() { renderSheet(); $('sheet').hidden = false; document.body.style.overflow = 'hidden'; }
  function closeSheet() { $('sheet').hidden = true; document.body.style.overflow = ''; }

  var toastTimer;
  function toast(msg) {
    var t = $('toast'); t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 3200);
  }

  function post(url, payload) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(payload)
    }).then(function (r) { return r.json().catch(function () { return { ok: false, error: 'Server error.' }; }); });
  }

  function showOrderError(message) {
    var text = message.toLowerCase(), field = null;
    if (/mobile|contact number|phone/.test(text)) field = $('custPhone');
    else if (/delivery address|address/.test(text)) field = $('custAddress');
    else if (/name/.test(text)) field = $('custName');
    else if (/pickup or delivery/.test(text)) field = $('fulfillment');
    else if (/payment/.test(text)) field = $('paymentMethod');
    if (field && window.MishtiForms) {
      window.MishtiForms.setFieldError(field, message);
      $('cartErr').hidden = true;
      return;
    }
    $('cartErr').textContent = message;
    $('cartErr').hidden = false;
  }

  // ---- item buttons (event delegation)
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-act]');
    if (!b) return;
    var card = b.closest('.item'); if (!card) return;
    var id = card.dataset.id, q = cart[id] || 0;
    if (b.dataset.act === 'add' || b.dataset.act === 'plus') setQty(id, q + 1);
    else if (b.dataset.act === 'minus') setQty(id, q - 1);
  });

  $('openCart').onclick = openSheet;
  $('closeCart').onclick = closeSheet;
  $('sheet').addEventListener('click', function (e) { if (e.target === $('sheet')) closeSheet(); });

  // ---- place order
  var placing = false;
  $('placeOrder').onclick = function () {
    if (placing) return;
    var lines = Object.keys(cart).map(function (id) { return { id: parseInt(id, 10), qty: cart[id] }; });
    if (!lines.length) return;
    if (requireLogin && !authed) {          // not signed in: go to login, the cart stays saved in this browser
      location.href = loginUrl;
      return;
    }
    if (online && window.MishtiForms && !window.MishtiForms.validate($('sheet'))) return;
    placing = true; var btn = $('placeOrder'), defaultLabel = btn.textContent;
    btn.textContent = 'Placing…'; btn.disabled = true; btn.classList.add('is-loading');
    btn.setAttribute('aria-busy', 'true'); $('cartErr').hidden = true;
    var payload = { items: lines, name: $('custName').value, note: $('custNote').value };
    var endpoint = '/t/' + encodeURIComponent(token) + '/order';
    if (online) {
      payload.phone = $('custPhone').value;
      payload.fulfillment = $('fulfillment').value;
      payload.address = $('custAddress').value;
      payload.payment_method = $('paymentMethod').value;
      endpoint = '/online/order';
    }
    post(endpoint, payload).then(function (res) {
      if (res.login_required) {             // session expired or not a customer account
        location.href = res.login_url || loginUrl;
        return;
      }
      if (res.ok) {
        var past = load(ORD_KEY, []);
        past.push({ pid: res.pid, no: res.number, time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) });
        store(ORD_KEY, past.slice(-10));
        cart = {}; store(CART_KEY, cart);
        location.href = res.url;
      } else {
        showOrderError(res.error || 'Could not place the order.');
        placing = false; btn.disabled = false; btn.classList.remove('is-loading');
        btn.removeAttribute('aria-busy'); btn.textContent = defaultLabel;
      }
    }).catch(function () {
      showOrderError('No connection. Please try again.');
      placing = false; btn.disabled = false; btn.classList.remove('is-loading');
      btn.removeAttribute('aria-busy'); btn.textContent = defaultLabel;
    });
  };

  // ---- call waiter / bill
  function call(kind) {
    post('/t/' + encodeURIComponent(token) + '/call', { kind: kind })
      .then(function (r) { toast(r.ok ? r.message : (r.error || 'Could not send request.')); })
      .catch(function () { toast('No connection. Please try again.'); });
  }
  if ($('callWaiter')) $('callWaiter').onclick = function () { call('waiter'); };
  if ($('callBill')) $('callBill').onclick = function () { call('bill'); };

  if (online) {
    var fulfillment = $('fulfillment');
    var address = $('custAddress');
    var cod = $('paymentMethod').querySelector('option[value="cod"]');
    function updateFulfillment() {
      var isDelivery = fulfillment.value === 'delivery';
      $('addressWrap').hidden = !isDelivery;
      address.required = isDelivery;
      cod.hidden = !isDelivery;
      $('paymentMethod').querySelector('option[value="counter"]').hidden = isDelivery;
      $('paymentMethod').value = isDelivery ? 'cod' : 'counter';
      if (window.MishtiForms) window.MishtiForms.refreshRequiredMarks();
    }
    fulfillment.addEventListener('change', updateFulfillment);
    updateFulfillment();
  }

  // ---- search + category and layout controls
  var activeCategory = 'all';
  function applyFilter() {
    if (!$('search')) return;
    var q = $('search').value.trim().toLowerCase(), shown = 0;
    document.querySelectorAll('.cat').forEach(function (sec) {
      var selected = activeCategory === 'all' || sec.dataset.categoryId === activeCategory;
      var hasVisible = false;
      sec.querySelectorAll('.item').forEach(function (el) {
        var matches = selected && (!q || el.dataset.search.indexOf(q) !== -1);
        el.hidden = !matches;
        if (matches) { shown++; hasVisible = true; }
      });
      sec.hidden = !selected || !hasVisible;
    });
    var noMatch = $('noMatch');
    if (noMatch) noMatch.hidden = shown !== 0;
    $('clearSearch').hidden = q.length === 0;
  }
  if ($('search')) $('search').addEventListener('input', applyFilter);
  if ($('clearSearch')) $('clearSearch').addEventListener('click', function () {
    $('search').value = '';
    applyFilter();
    $('search').focus();
  });
  document.querySelectorAll('.menu-category').forEach(function (button) {
    button.addEventListener('click', function () {
      activeCategory = button.dataset.category;
      document.querySelectorAll('.menu-category').forEach(function (tab) {
        var active = tab === button;
        tab.classList.toggle('is-active', active);
        tab.setAttribute('aria-pressed', active);
      });
      applyFilter();
    });
  });
  document.querySelectorAll('[data-layout]').forEach(function (button) {
    button.addEventListener('click', function () {
      var listView = button.dataset.layout === 'list';
      var results = $('menuResults');
      if (results) {
        results.classList.toggle('list-view', listView);
        results.classList.toggle('grid-view', !listView);
      }
      document.querySelectorAll('[data-layout]').forEach(function (toggle) {
        var active = toggle === button;
        toggle.classList.toggle('is-active', active);
        toggle.setAttribute('aria-pressed', active);
      });
    });
  });
  // A photo that fails to load simply shows the neutral placeholder; it is never swapped for another picture.
  document.querySelectorAll('.menu-photo, .menu-cat-thumb img').forEach(function (image) {
    image.addEventListener('error', function () { image.classList.add('photo-unavailable'); });
    if (image.complete && image.naturalWidth === 0) image.classList.add('photo-unavailable');
  });

  render();
  applyFilter();

  // Returning from login: reopen the cart so the customer can continue checkout.
  if (/[?&]checkout=1(&|$)/.test(location.search)) {
    if (authed && totals().count > 0) openSheet();
    try { history.replaceState(null, '', location.pathname); } catch (e) { /* ignore */ }
  }
})();