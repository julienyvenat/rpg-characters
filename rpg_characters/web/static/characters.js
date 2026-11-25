document.addEventListener('click', function (event) {
  if (event.target.closest('[data-print]')) window.print();
});

document.addEventListener('change', function (event) {
  if (!event.target.matches('[data-rest-kind]')) return;
  const form = event.target.closest('form');
  const long = event.target.value === 'long';
  for (const [name, value] of Object.entries({duration_hours:long?8:1, sleep_hours:long?6:0, light_hours:long?2:1,
      duration_minutes:0, sleep_minutes:0, light_minutes:0})) {
    if (form.elements.namedItem(name)) form.elements.namedItem(name).value = value;
  }
});

document.addEventListener('submit', function (event) {
  const form = event.target;
  if (!form.matches('[data-description-form]')) return;
  form.querySelector('button').disabled = true;
  form.querySelector('[data-description-progress]').hidden = false;
});

window.addEventListener('pageshow', function () {
  document.querySelectorAll('[data-description-form]').forEach(function (form) {
    form.querySelector('button').disabled = false;
    form.querySelector('[data-description-progress]').hidden = true;
  });
});
