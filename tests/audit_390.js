// Audit DA-7 d'un écran à 390 px (CDC Direction artistique, §13) :
// pas de défilement horizontal, zones tactiles ≥ 44×44 px, contraste du texte ≥ 4,5:1.
// À évaluer avec page.evaluate(AUDIT_390) ; renvoie la liste des écarts (vide = conforme).
() => {
  const MIN_TARGET = 44, MIN_RATIO = 4.5;
  const problems = [];
  const visible = (el) => {
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const label = (el) => {
    const t = (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || el.name || '').trim();
    return `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).join('.') : ''} « ${t.slice(0, 40)} »`;
  };
  const parse = (c) => {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const blend = (top, bottom) => {
    const a = top[3];
    return [0, 1, 2].map((i) => top[i] * a + bottom[i] * (1 - a)).concat(1);
  };
  const background = (el) => {
    const layers = [];
    for (let n = el; n; n = n.parentElement) {
      const c = parse(getComputedStyle(n).backgroundColor);
      if (c && c[3] > 0) { layers.push(c); if (c[3] >= 1) break; }
    }
    let bg = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) bg = blend(layers[i], bg);
    return bg;
  };
  const lum = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };

  const doc = document.documentElement;
  if (doc.scrollWidth > window.innerWidth + 1) {
    problems.push(`défilement horizontal : ${doc.scrollWidth} px pour ${window.innerWidth} px`);
  }

  const targets = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=link]';
  for (const el of document.querySelectorAll(targets)) {
    if (!visible(el) || el.closest('[aria-hidden=true]')) continue;
    // Lien dans une phrase : exception « inline » de WCAG 2.5.8.
    if (el.tagName === 'A' && [...el.parentElement.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
    // Case à cocher / bouton radio : la zone tactile est son libellé englobant.
    const box = ((el.type === 'checkbox' || el.type === 'radio') && el.closest('label')) || el;
    const r = box.getBoundingClientRect();
    if (r.width < MIN_TARGET - 0.5 || r.height < MIN_TARGET - 0.5) {
      problems.push(`zone tactile ${Math.round(r.width)}×${Math.round(r.height)} px : ${label(el)}`);
    }
  }

  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement;
    if (!n.textContent.trim() || seen.has(el) || !visible(el)) continue;
    seen.add(el);
    if (el.closest('[aria-hidden=true], :disabled, script, style, noscript, svg')) continue;
    const s = getComputedStyle(el);
    const fg = parse(s.color);
    if (!fg) continue;
    const bg = background(el);
    const value = ratio(blend(fg, bg), bg);
    if (value < MIN_RATIO) problems.push(`contraste ${value.toFixed(2)}:1 : ${label(el)}`);
  }
  return problems;
}
