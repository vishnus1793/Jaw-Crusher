/** Power button (Restart / Power off the kiosk PC) shown next to the profile picture.
 *  Protected by the PIN + a confirmation. The backend only accepts it from the PC itself. */

import { modal, confirmDialog, toast, $ } from './components.js';
import { icon } from './icons.js';
import { requestPin } from './pinDialog.js';
import { esc } from '../core/format.js';
import { APP } from '../config.js';
import { auth } from '../core/auth.js';

const ACTIONS = {
  restart: { label: 'Restart', doing: 'Restarting', icon: 'refresh', tone: 'btn-primary', msg: 'Restart this computer now? The monitoring screen will close and start again.' },
  shutdown: { label: 'Power off', doing: 'Powering off', icon: 'power', tone: 'btn-danger', msg: 'Power off this computer? Monitoring stops until someone switches it on again.' },
};

export function powerButtonHTML(cls = 'icon-btn') {
  return `<button type="button" class="${cls}" data-power aria-label="Power options" title="Power options">${icon('power')}</button>`;
}

async function post(path, body) {
  const res = await fetch(`${APP.apiBase || ''}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok || !data?.ok) throw new Error(data?.error || `HTTP ${res.status}`);
  return data;
}

/** Dropdown under the power button: Shutdown / Restart / Logout (each asks for the PIN). */
let menuEl = null;
export function closePowerMenu() { menuEl?.remove(); menuEl = null; }

export function openPowerMenu(anchor) {
  const was = menuEl && menuEl.dataset.for === (anchor?.dataset.pid || '');
  closePowerMenu();
  if (was || !anchor) return;
  anchor.dataset.pid = anchor.dataset.pid || String(Math.random()).slice(2);
  const loggedIn = !!auth.user && !anchor.closest('.dsp');
  const el = document.createElement('div');
  el.className = 'power-dd';
  el.dataset.for = anchor.dataset.pid;
  el.setAttribute('role', 'menu');
  el.innerHTML = `
    <button type="button" role="menuitem" data-act="shutdown"><span class="red">${icon('power', { size: 18 })}</span>Shutdown</button>
    <button type="button" role="menuitem" data-act="restart">${icon('refresh', { size: 18 })}Restart</button>
    ${loggedIn ? `<button type="button" role="menuitem" data-act="logout">${icon('logout', { size: 18 })}Logout</button>` : ''}`;
  document.body.appendChild(el);
  const r = anchor.getBoundingClientRect();
  const w = el.offsetWidth;
  el.style.top = `${Math.round(r.bottom + 8)}px`;
  el.style.left = `${Math.round(Math.min(window.innerWidth - w - 8, Math.max(8, r.right - w)))}px`;
  el.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const act = b.dataset.act;
    closePowerMenu();
    setTimeout(() => (act === 'logout' ? logoutWithPin() : runAction(act)), 120);
  });
  menuEl = el;
}

export async function logoutWithPin() {
  const ok = await requestPin({ title: 'Logout', message: 'Enter PIN to log out', context: 'Logout' });
  if (ok) document.dispatchEvent(new Event('cm:logout'));
}

export async function runPowerAction(action) {
  return runAction(action);
}

async function runAction(action) {
  const a = ACTIONS[action];
  const pinOk = await requestPin({ title: `${a.label} PC`, message: `Enter PIN to ${a.label.toLowerCase()} this computer`, context: `${a.label} PC` });
  if (!pinOk) return;
  // The PIN is the confirmation; the 8 s countdown below can still be cancelled.

  let delay = 8;
  try {
    const r = await post('/api/system/power', { action });
    delay = Number(r.delay_seconds) || delay;
  } catch (e) {
    toast(`Could not ${a.label.toLowerCase()}: ${e.message}`, 'error', 5000);
    return;
  }
  countdown(a, delay);
}

function countdown(a, seconds) {
  let left = seconds;
  let timer = null;
  modal({
    title: `${a.doing}…`,
    size: 'sm',
    dismissible: false,
    body: `<p class="confirm-msg" style="text-align:center">${esc(a.doing)} in <strong data-left>${left}</strong> s</p>`,
    footer: '<button class="btn btn-ghost btn-block" data-cancel>Cancel</button>',
    onMount(el, close) {
      const out = $('[data-left]', el);
      timer = setInterval(() => {
        left -= 1;
        if (left <= 0) { clearInterval(timer); el.querySelector('.modal-body').innerHTML = `<p class="confirm-msg" style="text-align:center">${esc(a.doing)}… please wait</p>`; $('[data-cancel]', el)?.remove(); return; }
        out.textContent = String(left);
      }, 1000);
      $('[data-cancel]', el).onclick = async () => {
        clearInterval(timer);
        try { await post('/api/system/power/cancel'); toast('Cancelled', 'success'); }
        catch (e) { toast(`Could not cancel: ${e.message}`, 'error', 5000); }
        close();
      };
    },
  });
}

let ready = false;
export function initPowerMenu() {
  if (ready) return;
  ready = true;
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-power]');
    if (btn) { e.stopPropagation(); openPowerMenu(btn); return; }
    if (menuEl && !e.target.closest('.power-dd')) closePowerMenu();
  }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closePowerMenu(); });
  window.addEventListener('resize', closePowerMenu);
  window.addEventListener('hashchange', closePowerMenu);
}
