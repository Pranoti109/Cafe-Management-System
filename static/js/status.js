(function () {
  var pid = document.body.dataset.pid;
  var status = document.body.dataset.status;
  var paid = document.body.dataset.paid === '1';
  if (!pid || status === 'served' || status === 'cancelled') return;

  function tick() {
    fetch('/o/' + encodeURIComponent(pid) + '/json', { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        if (d.status !== status || d.paid !== paid) {
          if (d.status === 'ready' && navigator.vibrate) navigator.vibrate(200);
          location.reload();
        }
      })
      .catch(function () { /* offline: try again next tick */ });
  }
  setInterval(tick, 5000);
})();
