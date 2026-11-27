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
  form.querySelector('[data-description-submit]').disabled = true;
  form.querySelector('[data-description-progress]').hidden = false;
});

window.addEventListener('pageshow', function () {
  document.querySelectorAll('[data-description-form]').forEach(function (form) {
    form.querySelector('[data-description-submit]').disabled = false;
    form.querySelector('[data-description-progress]').hidden = true;
  });
});

// Dictation (Web Speech API): appended to the textarea; the button stays hidden without the API.
document.querySelectorAll('[data-dictate]').forEach(function (button) {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const field = document.getElementById(button.dataset.dictate);
  const status = button.parentElement.querySelector('[data-dictate-status]');
  if (!Recognition || !field) return;
  let active = null;
  button.hidden = false;
  // Never keep the microphone open once the idea is sent or the page is left.
  function stop() { if (active) active.stop(); }
  if (button.form) button.form.addEventListener('submit', stop);
  window.addEventListener('pagehide', stop);
  function stopped() {
    active = null;
    button.setAttribute('aria-pressed', 'false');
    if (status) status.hidden = true;
  }
  button.addEventListener('click', function () {
    if (active) { active.stop(); return; }
    const recognition = new Recognition();
    const before = field.value.replace(/\s+$/, '');
    recognition.lang = button.dataset.lang || 'fr-FR';
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.onresult = function (event) {
      let spoken = '';
      for (let index = 0; index < event.results.length; index += 1) spoken += event.results[index][0].transcript;
      field.value = ((before ? before + ' ' : '') + spoken.trim()).slice(0, field.maxLength > 0 ? field.maxLength : undefined);
      field.dispatchEvent(new Event('input', {bubbles: true}));
    };
    recognition.onend = stopped;
    recognition.onerror = stopped;
    active = recognition;
    button.setAttribute('aria-pressed', 'true');
    if (status) status.hidden = false;
    try { recognition.start(); } catch (error) { stopped(); }
  });
});
