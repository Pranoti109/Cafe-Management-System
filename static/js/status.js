(function () {
  var openButton = document.getElementById('openCancelOrder');
  var dialog = document.getElementById('cancelOrderDialog');
  var keepButton = document.getElementById('keepOrder');
  var confirmButton = document.getElementById('confirmCancelOrder');
  var cancelForm = document.getElementById('cancelOrderForm');
  var refreshButton = document.getElementById('refreshStatus');

  function closeDialog() {
    if (!dialog) return;
    dialog.hidden = true;
    document.body.classList.remove('confirm-open');
    if (openButton) openButton.focus();
  }

  if (openButton && dialog && keepButton && confirmButton && cancelForm) {
    openButton.addEventListener('click', function () {
      dialog.hidden = false;
      document.body.classList.add('confirm-open');
      keepButton.focus();
    });
    keepButton.addEventListener('click', closeDialog);
    confirmButton.addEventListener('click', function () {
      cancelForm.submit();
    });
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog) closeDialog();
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !dialog.hidden) closeDialog();
    });
  }

  if (refreshButton) refreshButton.addEventListener('click', function () {
    window.location.reload();
  });
})();
