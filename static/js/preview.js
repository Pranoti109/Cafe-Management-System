// Shows the image the manager just picked, so they can see exactly what will be saved.
(function () {
  document.querySelectorAll('input[type=file][data-preview]').forEach(function (input) {
    var target = document.getElementById(input.dataset.preview);
    if (!target) return;
    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file || !/^image\//.test(file.type)) { target.classList.add('is-hidden'); return; }
      if (target.dataset.url) URL.revokeObjectURL(target.dataset.url);
      target.dataset.url = URL.createObjectURL(file);
      target.src = target.dataset.url;
      target.classList.remove('is-hidden');
      var current = document.getElementById('currentPhoto');
      if (current) current.classList.add('is-hidden');   // the new photo will replace it
    });
  });
}());