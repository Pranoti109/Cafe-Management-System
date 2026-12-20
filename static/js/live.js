(function () {
  var feed = document.getElementById('feed');
  if (!feed) return;
  var url = feed.dataset.url, ctx = null, soundOn = false;

  function count() {
    var m = document.getElementById('feedmeta');
    return m ? parseInt(m.dataset.new || '0', 10) : 0;
  }
  var last = count();

  function beep() {
    if (!ctx) return;
    [0, 0.22].forEach(function (delay) {
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.type = 'sine'; o.frequency.value = 880;
      g.gain.setValueAtTime(0.25, ctx.currentTime + delay);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + delay + 0.18);
      o.connect(g); g.connect(ctx.destination);
      o.start(ctx.currentTime + delay); o.stop(ctx.currentTime + delay + 0.2);
    });
  }

  var btn = document.getElementById('soundBtn');
  if (btn) btn.addEventListener('click', function () {
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) { btn.textContent = 'Sound not supported'; return; }
    ctx = ctx || new AC(); soundOn = !soundOn;
    btn.textContent = soundOn ? '🔔 Sound on' : '🔕 Sound off';
    if (soundOn) beep();
  });

  var refreshButton = document.getElementById('refreshFeed');
  if (refreshButton) refreshButton.addEventListener('click', tick);

  function tick() {
    fetch(url, { credentials: 'same-origin' })
      .then(function (r) {
        if (r.redirected || !r.ok) { location.reload(); return null; }
        return r.text();
      })
      .then(function (html) {
        if (html === null) return;
        feed.innerHTML = html;
        var n = count();
        if (soundOn && n > last) beep();
        last = n;
      })
      .catch(function () { /* keep showing the last data */ });
  }

  window.setInterval(tick, 15000);
})();
