/** Kiosk guard: keeps the operator inside the app.
 *  Active when the launcher opens the app (?kiosk=1, remembered) or the window is full-screen / installed. */

const Q = new URLSearchParams(location.search).get('kiosk');
try { if (Q === '1') localStorage.setItem('cm.kiosk', '1'); else if (Q === '0') localStorage.removeItem('cm.kiosk'); } catch { /* ignore */ }

export const isKiosk = () => {
  try { if (localStorage.getItem('cm.kiosk') === '1') return true; } catch { /* ignore */ }
  return ['fullscreen', 'standalone', 'minimal-ui'].some((m) => matchMedia(`(display-mode: ${m})`).matches);
};

export function initKiosk() {
  if (!isKiosk()) return;
  document.documentElement.classList.add('kiosk');

  // No right-click menu (Save as, Print, Inspect, Open in new tab ...) - text fields keep Paste via OSK.
  document.addEventListener('contextmenu', (e) => e.preventDefault(), true);

  // Browser shortcuts that open Windows windows or leave the app.
  document.addEventListener('keydown', (e) => {
    const k = (e.key || '').toLowerCase();
    const ctrl = e.ctrlKey || e.metaKey;
    const block = (ctrl && ['s', 'p', 'o', 'u', 'j', 'h', 'd', 'n', 't', 'k', 'e', 'g', 'b'].includes(k))
      || (ctrl && e.shiftKey && ['i', 'j', 'c', 'o', 'p', 'n', 't', 'delete'].includes(k))
      || e.key === 'F12' || e.key === 'F1' || e.key === 'F3' || e.key === 'F6' || e.key === 'F7'
      || (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || k === 'home'));
    if (block) { e.preventDefault(); e.stopPropagation(); }
  }, true);

  // Dropping a file / link on the page would open it and replace the app.
  ['dragover', 'drop', 'dragstart'].forEach((t) => document.addEventListener(t, (e) => e.preventDefault(), true));

  // Links that point outside the app (http, mailto, tel, new tab) never navigate.
  const outside = (a) => {
    const raw = a.getAttribute('href');
    if (!raw || raw.startsWith('#')) return false;
    if (a.target && a.target !== '_self') return true;
    try { const u = new URL(raw, location.href); return u.origin !== location.origin || u.protocol === 'mailto:' || u.protocol === 'tel:'; } catch { return true; }
  };
  const stopLink = (e) => {
    const a = e.target.closest?.('a[href]');
    if (a && outside(a)) { e.preventDefault(); e.stopImmediatePropagation(); }
  };
  ['click', 'auxclick', 'mousedown'].forEach((t) => document.addEventListener(t, stopLink, true));
  window.open = () => null;
}
