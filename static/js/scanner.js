(function () {
  var dialog = document.getElementById('scannerDialog');
  var openButton = document.getElementById('scannerOpen');
  var closeButton = document.getElementById('scannerClose');
  var video = document.getElementById('scannerVideo');
  var message = document.getElementById('scannerMessage');
  var stream = null;
  var detector = null;
  var frame = 0;

  function stopCamera() {
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.srcObject = null;
    video.hidden = true;
  }

  function closeScanner() {
    stopCamera();
    dialog.hidden = true;
    openButton.focus();
  }

  var linkInput = document.getElementById('qrLinkInput');
  var linkError = document.getElementById('qrLinkError');
  var linkForm = document.getElementById('qrLinkForm');
  var checking = false;

  function showLinkError(text) {
    linkError.textContent = text;
    linkError.hidden = false;
    linkInput.classList.add('is-invalid');
    linkInput.setAttribute('aria-invalid', 'true');
  }

  function clearLinkError() {
    linkError.textContent = '';
    linkError.hidden = true;
    linkInput.classList.remove('is-invalid');
    linkInput.removeAttribute('aria-invalid');
  }

  // Quick browser-side check; the server then confirms the table really exists and is active.
  function localLinkError(value) {
    if (!value) return 'Table QR link is required.';
    var target;
    try {
      target = new URL(value, window.location.origin);
    } catch (error) {
      return 'Enter a valid table QR link.';
    }
    if (target.protocol !== 'http:' && target.protocol !== 'https:') return 'Enter a valid table QR link.';
    if (target.origin !== window.location.origin || !/^\/t\/[A-Za-z0-9_-]+\/?$/.test(target.pathname)) {
      return 'That link is not a valid table QR for this restaurant.';
    }
    return '';
  }

  var csrf = (document.querySelector('meta[name=csrf]') || {}).content || '';

  // Resolves to an error message ('' when the link was valid and the page is opening).
  function openTableUrl(value) {
    var problem = localLinkError(value);
    if (problem) return Promise.resolve(problem);
    return fetch('/scan/validate', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ link: value })
    }).then(function (response) {
      return response.json().catch(function () { return { ok: false, error: 'Could not check this link. Please try again.' }; });
    }).then(function (result) {
      if (!result.ok) return result.error || 'Enter a valid table QR link.';
      stopCamera();
      window.location.assign(result.url);
      return '';
    }).catch(function () {
      return 'Could not check this link. Check your connection and try again.';
    });
  }

  async function scanFrame() {
    if (!stream || dialog.hidden) return;
    try {
      var codes = await detector.detect(video);
      if (!stream || dialog.hidden) return;
      if (codes.length && codes[0].rawValue) {
        var scanned = await openTableUrl(codes[0].rawValue.trim());
        if (!scanned) return;                       // valid table: page is opening
        message.textContent = scanned + ' Try again or paste the table QR link below.';
        await new Promise(function (resolve) { setTimeout(resolve, 1500); });   // do not hammer the server
        if (!stream || dialog.hidden) return;
      }
    } catch (error) {
      stopCamera();
      message.textContent = 'The camera could not read this QR code. Try pasting the table QR link below.';
      return;
    }
    if (stream && !dialog.hidden) frame = requestAnimationFrame(scanFrame);
  }

  async function startCamera() {
    message.textContent = 'Allow camera access to scan your table QR code.';
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !('BarcodeDetector' in window)) {
      message.textContent = 'Camera scanning is not supported in this browser. Scan the printed table QR with your phone camera or paste its link below.';
      return;
    }
    try {
      detector = new window.BarcodeDetector({ formats: ['qr_code'] });
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: 'environment' } }
      });
      video.srcObject = stream;
      video.hidden = false;
      await video.play();
      message.textContent = 'Point your camera at the QR code on your table.';
      scanFrame();
    } catch (error) {
      stopCamera();
      message.textContent = error.name === 'NotAllowedError'
        ? 'Camera permission was denied. Allow access in your browser settings or paste the table QR link below.'
        : 'Could not start the camera. Paste the table QR link below or use your phone camera.';
    }
  }

  openButton.addEventListener('click', function () {
    dialog.hidden = false;
    closeButton.focus();
    startCamera();
  });
  closeButton.addEventListener('click', closeScanner);
  dialog.addEventListener('click', function (event) {
    if (event.target === dialog) closeScanner();
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && !dialog.hidden) closeScanner();
  });
  linkInput.addEventListener('input', clearLinkError);
  linkForm.addEventListener('submit', function (event) {
    event.preventDefault();
    if (checking) return;
    var value = linkInput.value.trim();
    linkInput.value = value;
    var problem = localLinkError(value);
    if (problem) {
      showLinkError(problem);
      linkInput.focus();
      return;
    }
    clearLinkError();
    checking = true;
    openTableUrl(value).then(function (error) {
      checking = false;
      if (error) {
        showLinkError(error);
        linkInput.focus();
      }
    });
  });
  window.addEventListener('pagehide', stopCamera);
})();