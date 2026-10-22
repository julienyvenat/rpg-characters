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
