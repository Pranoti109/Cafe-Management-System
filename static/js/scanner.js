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

  function openTableUrl(value) {
    var target;
    try {
      target = new URL(value, window.location.origin);
    } catch (error) {
      message.textContent = 'Enter a valid table QR link.';
      return;
    }
    var match = target.pathname.match(/^\/t\/([A-Za-z0-9_-]+)\/?$/);
    if (target.origin !== window.location.origin || !match) {
      message.textContent = 'That link is not a valid table QR for this restaurant.';
      return;
    }
    stopCamera();
    window.location.assign('/t/' + encodeURIComponent(match[1]));
  }

  async function scanFrame() {
    if (!stream || dialog.hidden) return;
    try {
      var codes = await detector.detect(video);
      if (!stream || dialog.hidden) return;
      if (codes.length && codes[0].rawValue) {
        openTableUrl(codes[0].rawValue);
        return;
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
  document.getElementById('qrLinkForm').addEventListener('submit', function (event) {
    event.preventDefault();
    openTableUrl(document.getElementById('qrLinkInput').value.trim());
  });
  window.addEventListener('pagehide', stopCamera);
})();
