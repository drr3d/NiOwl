// Offline Mermaid diagram renderer for NiOwl local notes and AI summaries.
// Lazy-loads ./mermaid.min.js only when a ```mermaid block is shown. Uses strict securityLevel + DOMParser (no innerHTML).

let _mermaidPromise = null;
let _renderQueue = Promise.resolve();
let _seq = 0;

function enqueueRender(fn) {
  const next = _renderQueue.then(fn, fn);
  _renderQueue = next.catch(() => {});
  return next;
}

function loadMermaid() {
  if (window.mermaid) return Promise.resolve(window.mermaid);
  if (_mermaidPromise) return _mermaidPromise;
  _mermaidPromise = new Promise((resolve, reject) => {
    const sc = document.createElement('script');
    sc.src = './mermaid.min.js';
    sc.async = true;
    sc.onload = () => (window.mermaid ? resolve(window.mermaid) : reject(new Error('Mermaid library did not initialize.')));
    sc.onerror = () => { _mermaidPromise = null; reject(new Error('Could not load local mermaid.min.js.')); };
    document.head.append(sc);
  });
  return _mermaidPromise;
}

function isDarkTheme() {
  return document.documentElement.dataset.theme === 'dark';
}

function initMermaidTheme(m) {
  const dark = isDarkTheme();
  m.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    theme: dark ? 'dark' : 'default',
    fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif',
    flowchart: {useMaxWidth: false, htmlLabels: false, curve: 'basis'},
    sequence: {useMaxWidth: false},
    state: {useMaxWidth: false},
    er: {useMaxWidth: false},
    class: {useMaxWidth: false},
    themeVariables: dark
      ? {
          darkMode: true,
          background: '#111a28',
          primaryColor: '#253451',
          primaryTextColor: '#e5ebf5',
          primaryBorderColor: '#6d7de8',
          lineColor: '#8da2c6',
          secondaryColor: '#1b2637',
          tertiaryColor: '#162030',
          clusterBkg: '#162030',
          clusterBorder: '#3a4b66',
          edgeLabelBackground: '#1b2637',
        }
      : {
          darkMode: false,
          background: '#f4f6fa',
          primaryColor: '#edf0ff',
          primaryTextColor: '#20293b',
          primaryBorderColor: '#5664d8',
          lineColor: '#596780',
          secondaryColor: '#ffffff',
          tertiaryColor: '#f4f6fa',
          edgeLabelBackground: '#ffffff',
        },
  });
}

function parseSanitizedSvg(svgText) {
  const doc = new DOMParser().parseFromString(String(svgText || ''), 'image/svg+xml');
  const err = doc.querySelector('parsererror');
  if (err || !doc.documentElement || doc.documentElement.tagName.toLowerCase() !== 'svg') {
    throw new Error('Invalid SVG output from Mermaid.');
  }
  // Defensive DOM strip on top of Mermaid strict DOMPurify.
  doc.querySelectorAll('script, iframe, object, embed').forEach(n => n.remove());
  doc.querySelectorAll('*').forEach(node => {
    for (const attr of [...node.attributes]) {
      const name = attr.name.toLowerCase();
      if (name.startsWith('on')) node.removeAttribute(attr.name);
      else if ((name === 'href' || name === 'xlink:href') && /^\s*javascript:/i.test(attr.value)) {
        node.removeAttribute(attr.name);
      }
    }
  });
  return document.importNode(doc.documentElement, true);
}

function detectDiagramKind(src) {
  for (const raw of String(src || '').split('\n')) {
    const line = raw.trim();
    if (!line || line.startsWith('%%')) continue;
    const m = line.match(/^([A-Za-z][A-Za-z0-9_-]*)/);
    return m ? m[1] : 'diagram';
  }
  return 'diagram';
}

function svgIntrinsicSize(svgEl) {
  const vb = svgEl.getAttribute('viewBox');
  if (vb) {
    const parts = vb.trim().split(/[\s,]+/).map(Number);
    if (parts.length === 4 && parts[2] > 0 && parts[3] > 0) return {w: parts[2], h: parts[3]};
  }
  const w = parseFloat(svgEl.getAttribute('width')) || 0;
  const h = parseFloat(svgEl.getAttribute('height')) || 0;
  return {w: w > 0 ? w : 640, h: h > 0 ? h : 360};
}

export function createMermaidBlock(source, {el, copy}) {
  const src = String(source || '').replace(/\r/g, '').trim();
  const kind = detectDiagramKind(src);
  let mode = 'diagram';
  let scale = 1;
  let baseW = 0;
  let baseH = 0;
  let renderedSvg = null;
  let lastTheme = '';

  const zoomLabel = el('span', {class: 'mmd-zoom', text: '100%'});
  const btnOut = el('button', {class: 'quiet mmd-btn', type: 'button', title: 'Zoom out', 'aria-label': 'Zoom out', text: '−'});
  const btnIn = el('button', {class: 'quiet mmd-btn', type: 'button', title: 'Zoom in', 'aria-label': 'Zoom in', text: '+'});
  const btnFit = el('button', {class: 'quiet mmd-btn', type: 'button', title: 'Fit diagram to width', text: 'Fit'});
  const btnToggle = el('button', {class: 'quiet mmd-btn', type: 'button', text: 'Source'});
  const btnCopy = el('button', {class: 'quiet mmd-btn', type: 'button', text: 'Copy', onclick: () => copy(src)});

  const canvas = el('div', {class: 'mmd-canvas'});
  const stage = el('div', {class: 'mmd-stage', tabindex: '0', 'aria-label': `Mermaid ${kind} diagram`}, canvas);
  const errBox = el('div', {class: 'mmd-err', hidden: true});
  const srcBox = el('pre', {class: 'mmd-src', hidden: true}, el('code', {text: src}));

  const card = el('div', {class: 'mmd-card'},
    el('div', {class: 'mmd-bar'},
      el('span', {class: 'mmd-title', text: `Mermaid · ${kind}`}),
      el('div', {class: 'mmd-tools'}, btnOut, zoomLabel, btnIn, btnFit, btnToggle, btnCopy)),
    errBox,
    stage,
    srcBox);

  function applyScale(next) {
    scale = Math.max(0.25, Math.min(3.5, Number(next) || 1));
    zoomLabel.textContent = `${Math.round(scale * 100)}%`;
    if (renderedSvg && baseW > 0 && baseH > 0) {
      renderedSvg.style.width = `${Math.round(baseW * scale)}px`;
      renderedSvg.style.height = `${Math.round(baseH * scale)}px`;
      renderedSvg.style.maxWidth = 'none';
    }
  }

  function fitWidth() {
    if (!renderedSvg || baseW <= 0) return;
    const avail = Math.max(220, (stage.clientWidth || 640) - 24);
    applyScale(Math.min(1, avail / baseW));
  }

  function setMode(next) {
    mode = next;
    const showSrc = mode === 'source';
    stage.hidden = showSrc;
    srcBox.hidden = !showSrc;
    btnOut.hidden = showSrc;
    btnIn.hidden = showSrc;
    btnFit.hidden = showSrc;
    zoomLabel.hidden = showSrc;
    btnToggle.textContent = showSrc ? 'Diagram' : 'Source';
  }

  btnOut.addEventListener('click', () => applyScale(scale / 1.25));
  btnIn.addEventListener('click', () => applyScale(scale * 1.25));
  btnFit.addEventListener('click', fitWidth);
  btnToggle.addEventListener('click', () => setMode(mode === 'diagram' ? 'source' : 'diagram'));

  // Ctrl/Cmd + wheel zoom on the diagram viewport; plain wheel scrolls naturally.
  stage.addEventListener('wheel', ev => {
    if (!ev.ctrlKey && !ev.metaKey) return;
    ev.preventDefault();
    applyScale(ev.deltaY < 0 ? scale * 1.15 : scale / 1.15);
  }, {passive: false});

  // Drag-to-pan inside the diagram viewport.
  let pan = null;
  stage.addEventListener('pointerdown', ev => {
    if (ev.button !== 0) return;
    pan = {id: ev.pointerId, x: ev.clientX, y: ev.clientY, sl: stage.scrollLeft, st: stage.scrollTop};
    stage.classList.add('panning');
    try { stage.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
  });
  stage.addEventListener('pointermove', ev => {
    if (!pan || ev.pointerId !== pan.id) return;
    stage.scrollLeft = pan.sl - (ev.clientX - pan.x);
    stage.scrollTop = pan.st - (ev.clientY - pan.y);
  });
  const endPan = ev => {
    if (!pan || ev.pointerId !== pan.id) return;
    pan = null;
    stage.classList.remove('panning');
    try { stage.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
  };
  stage.addEventListener('pointerup', endPan);
  stage.addEventListener('pointercancel', endPan);

  async function render(force = false) {
    const themeNow = isDarkTheme() ? 'dark' : 'light';
    if (!force && renderedSvg && lastTheme === themeNow) return;
    lastTheme = themeNow;
    errBox.hidden = true;
    if (!renderedSvg) canvas.replaceChildren(el('div', {class: 'mmd-loading', text: 'Rendering diagram…'}));
    try {
      const m = await loadMermaid();
      const res = await enqueueRender(async () => {
        initMermaidTheme(m);
        const id = `niowl-mmd-${++_seq}`;
        return m.render(id, src);
      });
      const svgEl = parseSanitizedSvg(res && res.svg ? res.svg : res);
      const sz = svgIntrinsicSize(svgEl);
      baseW = sz.w;
      baseH = sz.h;
      renderedSvg = svgEl;
      canvas.replaceChildren(svgEl);
      if (force) applyScale(scale);
      else requestAnimationFrame(() => fitWidth());
    } catch (e) {
      renderedSvg = null;
      errBox.textContent = `Mermaid render error: ${(e && e.message) ? String(e.message).split('\n')[0] : 'invalid diagram'}`;
      errBox.hidden = false;
      setMode('source');
    }
  }

  card._mmdRender = render;
  // Defer render slightly until the card is attached to the document so fitWidth sees real stage width.
  queueMicrotask(() => { if (card.isConnected) render(false); else setTimeout(() => render(false), 0); });
  return card;
}

export function rerenderAllMermaid() {
  document.querySelectorAll('.mmd-card').forEach(card => {
    if (typeof card._mmdRender === 'function') card._mmdRender(true);
  });
}
