/* On-screen keyboard (OSK) for Crusher Monitor.
 *
 * Self-contained: no imports, no changes needed in other views. It watches the
 * page, so it works for the login screen, dialogs (PIN, OEE input…) and every
 * view that is rendered later.
 *
 *  • Floating keyboard button (bottom-right) on any screen that has a text field.
 *  • Small keyboard button inside every `.field-control` text field.
 *  • Auto-opens when a field is focused on a touch / kiosk screen.
 *  • Full keyboard for text & passwords, number pad for number / phone fields.
 *
 * Switches:  ?osk=1  → always auto-open (remembered)      ?osk=off → never auto-open
 */

const FIELD =
  'input:not([type]), input[type="text"], input[type="password"], input[type="email"], ' +
  'input[type="number"], input[type="tel"], input[type="search"], input[type="url"], textarea';

const ls = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
};

// ── Mode: should the keyboard pop up by itself? ───────────────────────────
(function readSwitch() {
  const q = new URLSearchParams(location.search).get('osk');
  if (q === '1' || q === 'on') ls.set('cm.osk', 'on');
  else if (q === '0' || q === 'off') ls.set('cm.osk', 'off');
  else if (q === 'auto') ls.del('cm.osk');
})();

function autoMode() {
  const pref = ls.get('cm.osk');
  if (pref === 'off') return false;
  if (pref === 'on') return true;
  const coarseBig = matchMedia('(pointer: coarse)').matches && innerWidth >= 900; // touch panel / tablet
  const fullscreen = matchMedia('(display-mode: fullscreen)').matches || matchMedia('(display-mode: standalone)').matches && matchMedia('(pointer: coarse)').matches;
  return coarseBig || fullscreen;
}

// ── Layouts ───────────────────────────────────────────────────────────────
const K = (label, key, cls = '', grow = 1) => ({ label, key, cls, grow });
const chars = (s) => [...s].map((c) => K(c, c));

const TEXT_LOWER = [
  [...chars('1234567890'), K('⌫', 'backspace', 'osk-fn', 1.6)],
  [...chars('qwertyuiop')],
  [K('', 'spacer', 'osk-spacer', 0.5), ...chars('asdfghjkl'), K('Enter', 'enter', 'osk-fn osk-accent', 1.6)],
  [K('⇧', 'shift', 'osk-fn', 1.5), ...chars('zxcvbnm'), ...chars(',.'), K('⇧', 'shift', 'osk-fn', 1.5)],
  [K('?123', 'sym', 'osk-fn', 1.5), K('@', '@'), K('Space', ' ', 'osk-space', 5), K('.com', '.com', 'osk-fn', 1.4), K('←', 'left', 'osk-fn'), K('→', 'right', 'osk-fn'), K('Hide', 'hide', 'osk-fn', 1.4)],
];
const TEXT_SYM = [
  [...chars('1234567890'), K('⌫', 'backspace', 'osk-fn', 1.6)],
  [...chars('@#$%&*-+=()')],
  [K('', 'spacer', 'osk-spacer', 0.5), ...chars('!"\':;/?_'), K('Enter', 'enter', 'osk-fn osk-accent', 1.6)],
  [...chars('~`^|\\{}[]<>')],
  [K('ABC', 'alpha', 'osk-fn', 1.5), K('Space', ' ', 'osk-space', 6), K('←', 'left', 'osk-fn'), K('→', 'right', 'osk-fn'), K('Hide', 'hide', 'osk-fn', 1.4)],
];
const NUMPAD = [
  [...chars('789'), K('⌫', 'backspace', 'osk-fn')],
  [...chars('456'), K('−', '-')],
  [...chars('123'), K('.', '.')],
  [K('0', '0', '', 2), K('Hide', 'hide', 'osk-fn'), K('Done', 'enter', 'osk-fn osk-accent')],
];

const DIGITS = [
  [...chars('789'), K('⌫', 'backspace', 'osk-fn')],
  [...chars('456'), K('Hide', 'hide', 'osk-fn')],
  [...chars('123'), K('Done', 'enter', 'osk-fn osk-accent')],
  [K('', 'spacer', 'osk-spacer', 1), K('0', '0', '', 1), K('', 'spacer', 'osk-spacer', 2)],
];
const digitsOnly = (el) => !!el && el.dataset && el.dataset.oskMode === 'digits';

// ── State ─────────────────────────────────────────────────────────────────
let target = null;            // the field being typed into
let mode = 'alpha';           // alpha | sym | numpad
let shift = false, caps = false, lastShiftTap = 0;
let open = false;
let manual = false;           // opened by the button (stay open on blur)
const savedInputMode = new WeakMap();
const numBuf = new WeakMap(); // number inputs reject partial values like "5." or "-"
const shifted = new Map();    // fixed ancestors we moved out of the keyboard's way

let kb, fab;

const ICON = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="5" width="20" height="14" rx="2.5"/><path d="M6 9h.01M10 9h.01M14 9h.01M18 9h.01M6 13h.01M18 13h.01M9 15.5h6"/></svg>';

function isField(el) { return !!el && el.matches && el.matches(FIELD) && !el.disabled && !el.readOnly && el.dataset.osk !== 'off'; }
function visible(el) { return el.getClientRects().length > 0; }
function isNumeric(el) {
  if (el.tagName === 'TEXTAREA') return false;
  const t = el.type;
  const im = savedInputMode.has(el) ? savedInputMode.get(el) : el.getAttribute('inputmode');
  const m = (el.dataset.oskMode === 'digits' ? 'numeric' : (im && im !== 'none' ? im : el.dataset.oskMode || '')).toLowerCase();
  return t === 'number' || t === 'tel' || m === 'numeric' || m === 'decimal' || m === 'tel';
}

// ── Build DOM ─────────────────────────────────────────────────────────────
function build() {
  kb = document.createElement('div');
  kb.className = 'osk';
  kb.setAttribute('role', 'group');
  kb.setAttribute('aria-label', 'On-screen keyboard');
  kb.hidden = true;
  document.body.appendChild(kb);

  // Never let a key press steal focus from the text field.
  kb.addEventListener('mousedown', (e) => e.preventDefault());
  kb.addEventListener('pointerdown', onKeyDown);
  addEventListener('pointerup', stopRepeat);
  addEventListener('pointercancel', stopRepeat);

  fab = document.createElement('button');
  fab.type = 'button';
  fab.className = 'osk-fab';
  fab.hidden = true;
  fab.setAttribute('aria-label', 'On-screen keyboard');
  fab.title = 'On-screen keyboard';
  fab.innerHTML = ICON;
  fab.addEventListener('mousedown', (e) => e.preventDefault());
  fab.addEventListener('click', () => {
    if (open) return hide();
    const f = isField(target) && visible(target) ? target : firstField();
    if (f) openFor(f);
  });
  document.body.appendChild(fab);
}

// ── Draggable keyboard (position is remembered on this device) ────────────
const POS_KEY = 'cm.oskPos';
let pos = null;
try { pos = JSON.parse(localStorage.getItem(POS_KEY) || 'null'); } catch { pos = null; }
const floating = () => !!pos;

function applyPos() {
  if (!pos) { kb.classList.remove('osk-float'); kb.style.left = kb.style.top = ''; return; }
  kb.classList.add('osk-float');
  const w = kb.offsetWidth, h = kb.offsetHeight;
  const x = Math.min(Math.max(0, pos.x), Math.max(0, innerWidth - w));
  const y = Math.min(Math.max(0, pos.y), Math.max(0, innerHeight - h));
  kb.style.left = x + 'px'; kb.style.top = y + 'px';
}
function savePos() { try { if (pos) localStorage.setItem(POS_KEY, JSON.stringify(pos)); else localStorage.removeItem(POS_KEY); } catch { /* ignore */ } }

function wireDrag() {
  let drag = null;
  kb.addEventListener('pointerdown', (e) => {
    const grip = e.target.closest('.osk-grip');
    if (!grip) return;
    e.preventDefault();
    const r = kb.getBoundingClientRect();
    drag = { dx: e.clientX - r.left, dy: e.clientY - r.top, id: e.pointerId };
    grip.setPointerCapture?.(e.pointerId);
    pos = { x: r.left, y: r.top };
    applyPos();
    document.documentElement.style.setProperty('--osk-h', '0px');
  });
  kb.addEventListener('pointermove', (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    pos = { x: e.clientX - drag.dx, y: e.clientY - drag.dy };
    applyPos();
  });
  const end = (e) => {
    if (!drag || (e && e.pointerId !== drag.id)) return;
    drag = null;
    if (pos) { pos = { x: parseFloat(kb.style.left) || 0, y: parseFloat(kb.style.top) || 0 }; savePos(); }
  };
  kb.addEventListener('pointerup', end);
  kb.addEventListener('pointercancel', end);
  // Double-tap the grip to dock the keyboard back at the bottom.
  kb.addEventListener('dblclick', (e) => {
    if (!e.target.closest('.osk-grip')) return;
    pos = null; savePos(); applyPos();
    document.documentElement.style.setProperty('--osk-h', kb.offsetHeight + 'px');
  });
  window.addEventListener('resize', () => { if (open && pos) applyPos(); });
}

function render() {
  const rows = mode === 'numpad' ? (digitsOnly(target) ? DIGITS : NUMPAD) : mode === 'sym' ? TEXT_SYM : TEXT_LOWER;
  kb.dataset.digits = String(mode === 'numpad' && digitsOnly(target));
  kb.className = 'osk' + (pos ? ' osk-float' : '') + (mode === 'numpad' ? ' osk-num' : '') + (shift || caps ? ' osk-shifted' : '');
  kb.innerHTML = '<div class="osk-grip" title="Drag to move · double-tap to dock" aria-label="Drag to move the keyboard"><span></span></div>' + rows.map((row) =>
    '<div class="osk-row">' + row.map((k) => {
      if (k.key === 'spacer') return `<span class="osk-gap" style="flex:${k.grow}"></span>`;
      let label = k.label;
      if (mode === 'alpha' && (shift || caps) && /^[a-z]$/.test(label)) label = label.toUpperCase();
      const on = k.key === 'shift' && (shift || caps) ? ' osk-on' : '';
      const aria = { backspace: 'Backspace', enter: 'Enter', shift: 'Shift', hide: 'Hide keyboard', left: 'Cursor left', right: 'Cursor right', sym: 'Numbers and symbols', alpha: 'Letters', ' ': 'Space' }[k.key] || label;
      return `<button type="button" tabindex="-1" class="osk-key ${k.cls}${on}" data-k="${esc(k.key)}" aria-label="${esc(aria)}" style="flex:${k.grow}">${esc(label)}</button>`;
    }).join('') + '</div>').join('');
}
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

// ── Show / hide ───────────────────────────────────────────────────────────
function openFor(el, fromButton = true) {
  if (!isField(el)) return;
  target = el;
  manual = fromButton;
  mode = isNumeric(el) ? 'numpad' : (mode === 'numpad' ? 'alpha' : mode);
  shift = false;
  suppressNativeKeyboard(el);
  render();
  kb.hidden = false;
  applyPos();
  open = true;
  document.documentElement.classList.add('osk-open');
  requestAnimationFrame(() => {
    document.documentElement.style.setProperty('--osk-h', floating() ? '0px' : kb.offsetHeight + 'px');
    if (document.activeElement !== el) el.focus({ preventScroll: true });
    reveal(el);
    syncUi();
  });
}

function hide() {
  if (!open) return;
  open = false; manual = false;
  kb.hidden = true;
  document.documentElement.classList.remove('osk-open');
  document.documentElement.style.removeProperty('--osk-h');
  shifted.forEach((_, el) => { el.style.translate = ''; });
  shifted.clear();
  syncUi();
}

// Touch PCs may pop up Windows' own keyboard as well; ask the browser not to.
function suppressNativeKeyboard(el) {
  if (!savedInputMode.has(el)) savedInputMode.set(el, el.getAttribute('inputmode'));
  el.setAttribute('inputmode', 'none');
}

// Keep the focused field visible above the keyboard (also inside fixed dialogs).
function reveal(el) {
  if (floating()) return; // the operator placed the keyboard; do not scroll the page
  const kbTop = innerHeight - kb.offsetHeight;
  let r = el.getBoundingClientRect();
  if (r.bottom + 12 <= kbTop && r.top >= 0) return;
  el.scrollIntoView({ block: 'center', behavior: 'auto' });
  r = el.getBoundingClientRect();
  if (r.bottom + 12 > kbTop) {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      if (getComputedStyle(p).position === 'fixed') {
        const dy = r.bottom + 12 - kbTop;
        p.style.translate = `0 ${-Math.min(dy, Math.max(0, r.top - 8))}px`;
        shifted.set(p, true);
        break;
      }
    }
  }
}

// ── Typing ────────────────────────────────────────────────────────────────
let repeatT = null, repeatI = null;
function stopRepeat() { clearTimeout(repeatT); clearInterval(repeatI); repeatT = repeatI = null; }

/* Touch screens send a "ghost" mouse/click at the finger position AFTER pointerdown. When Done / Hide
   removes the keyboard on pointerdown, that ghost click lands on whatever is underneath (often the
   dialog backdrop or Cancel) and closes the PIN dialog before it is verified. Swallow it. */
let ghostUntil = 0;
for (const t of ['mousedown', 'mouseup', 'click', 'touchend']) {
  document.addEventListener(t, (e) => {
    if (Date.now() > ghostUntil || e.target.closest?.('.osk, .osk-fab')) return;
    e.preventDefault(); e.stopImmediatePropagation();
  }, true);
}

function onKeyDown(e) {
  const b = e.target.closest('.osk-key');
  if (!b) return;
  e.preventDefault();
  const key = b.dataset.k;
  if (key === 'enter' || key === 'hide') ghostUntil = Date.now() + 700;
  press(key);
  if (key === 'backspace' || key === 'left' || key === 'right') {
    stopRepeat();
    repeatT = setTimeout(() => { repeatI = setInterval(() => press(key), 55); }, 420);
  }
}

function press(key) {
  const el = target;
  if (!isField(el) && !['hide'].includes(key)) return;
  switch (key) {
    case 'hide': return hide();
    case 'sym': mode = 'sym'; return render();
    case 'alpha': mode = 'alpha'; return render();
    case 'shift': {
      const now = Date.now();
      if (now - lastShiftTap < 400) { caps = true; shift = false; }
      else if (caps) { caps = false; shift = false; }
      else shift = !shift;
      lastShiftTap = now;
      return render();
    }
    case 'backspace': return edit(el, '', 'back');
    case 'left': return moveCaret(el, -1);
    case 'right': return moveCaret(el, 1);
    case 'enter': return enter(el);
    case '.com': return insert(el, '.com');
    default: {
      let ch = key;
      if (mode === 'alpha' && (shift || caps) && /^[a-z]$/.test(ch)) ch = ch.toUpperCase();
      insert(el, ch);
      if (shift && !caps) { shift = false; render(); }
    }
  }
}

function insert(el, text) { edit(el, text, 'ins'); }

function fire(el, type, data) {
  el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: type, data }));
}

function edit(el, text, op) {
  if (el.type === 'number') return editNumber(el, text, op);
  let s, e;
  try { s = el.selectionStart; e = el.selectionEnd; } catch { s = null; }
  if (s == null) { // email etc. – caret not exposed
    el.value = op === 'back' ? el.value.slice(0, -1) : el.value + text;
    return fire(el, op === 'back' ? 'deleteContentBackward' : 'insertText', text || null);
  }
  if (op === 'back') {
    if (s === e) { if (s === 0) return; s -= 1; }
    el.setRangeText('', s, e, 'end');
    return fire(el, 'deleteContentBackward', null);
  }
  if (el.maxLength > 0 && el.value.length - (e - s) + text.length > el.maxLength) return;
  el.setRangeText(text, s, e, 'end');
  fire(el, 'insertText', text);
}

function editNumber(el, text, op) {
  const rec = numBuf.get(el);
  let buf = rec && el.value === rec.shown ? rec.buf : el.value;
  if (op === 'back') buf = buf.slice(0, -1);
  else if (text === '-') buf = buf.startsWith('-') ? buf.slice(1) : '-' + buf;
  else if (text === '.') { if (buf.includes('.')) return; buf += buf === '' || buf === '-' ? '0.' : '.'; }
  else buf += text;
  el.value = buf;
  numBuf.set(el, { buf, shown: el.value });
  fire(el, op === 'back' ? 'deleteContentBackward' : 'insertText', text || null);
}

function moveCaret(el, d) {
  try {
    const p = Math.max(0, Math.min(el.value.length, (el.selectionStart ?? el.value.length) + d));
    el.setSelectionRange(p, p);
  } catch { /* number/email fields have no caret */ }
}

function enter(el) {
  if (el.tagName === 'TEXTAREA') return insert(el, '\n');
  const ev = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true });
  const go = el.dispatchEvent(ev);
  el.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
  // Commit the typed value (typing through the on-screen keys only fires "input").
  el.dispatchEvent(new Event('change', { bubbles: true }));
  const scope = el.form || el.closest('[role="dialog"], .modal, dialog') || null;
  const fields = scope ? [...scope.querySelectorAll(FIELD)].filter((f) => isField(f) && visible(f) && !f.disabled && !f.readOnly) : [];
  const i = fields.indexOf(el);
  if (go && el.form && fields.length <= 1) { el.form.requestSubmit(); return hide(); } // PIN-style single field
  if (go && i >= 0 && i < fields.length - 1) { fields[i + 1].focus(); return; }     // next field, keyboard stays
  hide();
  try { el.blur(); } catch { /* ignore */ }
}

// ── Page watching ─────────────────────────────────────────────────────────
function firstField() {
  return [...document.querySelectorAll(FIELD)].find((f) => isField(f) && visible(f)) || null;
}

document.addEventListener('focusin', (e) => {
  const el = e.target;
  if (!isField(el)) return;
  target = el;
  if (autoMode()) {
    suppressNativeKeyboard(el);
    if (!open || kb.classList.contains('osk-num') !== isNumeric(el) || kb.dataset.digits !== String(digitsOnly(el))) { openFor(el, false); }
    else { reveal(el); }
  } else if (open) {
    mode = isNumeric(el) ? 'numpad' : (mode === 'numpad' ? 'alpha' : mode);
    render(); reveal(el);
  }
});

// Tapping anywhere outside the keyboard / a field closes an auto-opened keyboard.
document.addEventListener('pointerdown', (e) => {
  if (!open || manual) return;
  if (e.target.closest('.osk, .osk-inline, .osk-fab') || isField(e.target)) return;
  hide();
}, true);

document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && open) hide(); });
addEventListener('resize', () => { if (open) { document.documentElement.style.setProperty('--osk-h', kb.offsetHeight + 'px'); reveal(target); } });

// A dialog that disappears must not leave the keyboard hanging.
function syncUi() {
  if (open && (!target || !document.contains(target))) return hide();
  fab.hidden = open || !firstField();
}

let scanQueued = false;
function scan() {
  scanQueued = false;
  const auto = autoMode();
  document.querySelectorAll(FIELD).forEach((el) => {
    if (!isField(el)) return;
    if (auto && el.getAttribute('inputmode') !== 'none') suppressNativeKeyboard(el);
    const host = el.closest('.field-control');
    if (host && !host.querySelector(':scope > .osk-inline') && el.parentElement === host) addInline(host, el);
  });
  syncUi();
}
function queueScan() { if (!scanQueued) { scanQueued = true; requestAnimationFrame(scan); } }

function addInline(host, input) {
  host.classList.add('osk-host');
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'osk-inline';
  btn.tabIndex = -1;
  btn.setAttribute('aria-label', 'Open on-screen keyboard');
  btn.title = 'On-screen keyboard';
  btn.innerHTML = ICON;
  btn.addEventListener('mousedown', (e) => e.preventDefault());
  btn.addEventListener('click', () => (open && target === input ? hide() : openFor(input)));
  host.appendChild(btn);
  // Sit to the left of any suffix ("t/h"), show/hide-password eye, etc.
  const extra = [...host.children].filter((c) => c !== input && c !== btn).reduce((w, c) => w + c.offsetWidth, 0);
  btn.style.right = 6 + extra + 'px';
  input.style.paddingRight = 44 + extra + 'px';
}

function init() {
  build();
  wireDrag();
  new MutationObserver(queueScan).observe(document.body, { childList: true, subtree: true });
  scan();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
