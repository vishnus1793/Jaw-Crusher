/** Entry point: theme, PWA, auth gate, shell, data service, router. */

import { settings } from './core/settings.js';
import { auth } from './core/auth.js';
import { DataService } from './services/dataService.js';
import { initPWA } from './pwa/install.js';
import { initKiosk } from './kiosk.js';
import { notifications } from './pwa/notifications.js';
import { renderShell, refreshBranding } from './ui/shell.js';
import { startRouter, stopRouter, rerender } from './router.js';
import { renderLogin } from './views/login.js';
import { toast } from './ui/components.js';
import { renderDisplay, destroyDisplay } from './views/display.js';
import { sound } from './core/sounds.js';
import { installSettingsAudit } from './services/auditService.js';

const app = document.getElementById('app');
const loginRoot = document.getElementById('login-root');
const displayRoot = document.getElementById('display-root');

/* ── Display-screen mode: ?display=1 (set by the kiosk launcher) is remembered ── */
try {
  const q = new URLSearchParams(location.search).get('display');
  if (q === '1') localStorage.setItem('cm.display', 'on');
  else if (q === '0') localStorage.removeItem('cm.display');
} catch (e) { /* storage unavailable */ }
const displayMode = () => { try { return localStorage.getItem('cm.display') === 'on'; } catch (e) { return false; } };
let pendingRoute = null;

/* ── Theme ── */
const darkMq = window.matchMedia('(prefers-color-scheme: dark)');
export function applyTheme() {
  const pref = settings.get('theme');
  const t = pref === 'system' ? (darkMq.matches ? 'dark' : 'light') : pref;
  document.documentElement.setAttribute('data-theme', t);
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', t === 'dark' ? '#0f1a33' : '#1b2d5b');
}
darkMq.addEventListener?.('change', applyTheme);

/* ── Session ── */
let started = false;

async function ensureData() {
  if (!started) { started = true; try { await DataService.start(); } catch (e) { console.warn('DataService.start failed', e); } }
}

async function enterApp() {
  destroyDisplay();
  displayRoot.hidden = true;
  loginRoot.innerHTML = '';
  loginRoot.hidden = true;
  document.querySelector('[data-skip]').hidden = false;
  app.hidden = false;
  renderShell(app);
  await ensureData();
  if (pendingRoute) { location.hash = '#/' + pendingRoute; pendingRoute = null; }
  else if (!location.hash || location.hash === '#/' || location.hash === '#') location.replace('#/dashboard');
  startRouter();
}

export function logout() {
  auth.logout();
  stopRouter();
  app.hidden = true;
  app.innerHTML = '';
  if (displayMode()) { showDisplay(); return; }
  DataService.stop();
  started = false;
  showLogin();
}

/** Full-screen status board. Tapping anywhere (except power/theme/logout) opens the app. */
async function showDisplay() {
  stopRouter();
  app.hidden = true;
  app.innerHTML = '';
  loginRoot.innerHTML = '';
  loginRoot.hidden = true;
  document.querySelector('[data-skip]').hidden = true;
  displayRoot.hidden = false;
  renderDisplay(displayRoot, { onOpen: openFromDisplay, onLogin: () => openFromDisplay('dashboard') });
  ensureData().catch((e) => console.warn('Data service not ready', e)); // display stays up even if backend is slow
}

function openFromDisplay(route) {
  pendingRoute = route || 'dashboard';
  destroyDisplay();
  displayRoot.hidden = true;
  if (auth.user) enterApp(); else showLogin();
}

document.addEventListener('cm:display', showDisplay);

/* A form must never submit natively (that reloads the page -> Display screen and loses the edit).
   The on-screen keyboard's Done / the Enter key presses the dialog's Save button instead. */
document.addEventListener('submit', (e) => {
  if (e.defaultPrevented) return;
  e.preventDefault();
  const dlg = e.target.closest('[role="dialog"]');
  const save = dlg && (dlg.querySelector('[data-save]') || dlg.querySelector('.modal-foot .btn-primary, .btn-primary'));
  if (save && !save.disabled) save.click();
});
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-display-btn]')) { e.preventDefault(); showDisplay(); }
});

function showLogin() {
  loginRoot.hidden = false;
  document.querySelector('[data-skip]').hidden = true;
  renderLogin(loginRoot, { onSuccess: enterApp });
  if (displayMode()) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'login-back-display'; b.textContent = '← Display screen';
    b.onclick = showDisplay;
    loginRoot.appendChild(b);
  }
}

document.addEventListener('cm:logout', logout);

// "Skip to content" without changing the hash route.
document.querySelector('[data-skip]')?.addEventListener('click', (e) => {
  e.preventDefault();
  document.getElementById('view')?.focus();
});

/* ── Live alert side effects ── */
let _saveWarnAt = 0;
window.addEventListener('cm:settings-failed', (e) => {
  if (Date.now() - _saveWarnAt < 30000) return; _saveWarnAt = Date.now();
  toast(`Settings not saved to the PC database yet (${e.detail || 'backend unreachable'}). Will keep retrying.`, 'warning', 6000);
});
document.addEventListener('cm:alert', (e) => {
  const a = e.detail;
  if (a.severity === 'fault' || a.severity === 'warning') {
    sound.play(a.severity === 'fault' ? 'alert' : 'notify');
    toast(`${a.title}: ${a.description}`, a.severity === 'fault' ? 'error' : 'warning', 4500);
  }
  if (document.hidden && (a.severity === 'fault' || a.severity === 'warning')) {
    notifications.showLocal(a.title, a.description);
  }
});

/* ── Settings changes ── */
settings.subscribe((_, changed) => {
  if ('theme' in changed) applyTheme();
  if (['freqFull', 'freqPartial', 'freqEmpty', 'manualMin', 'manualMax'].some((k) => k in changed)) DataService.refresh();
  const shown = ['companyName', 'plantName', 'companyLogo', 'profileName', 'profilePhoto', 'profileRole',
    'supportPhone', 'supportCountryCode', 'supportEmail', 'freqFull', 'freqPartial', 'freqEmpty', 'manualMin', 'manualMax', 'manualDefault'];
  if (shown.some((k) => k in changed) && !app.hidden) {
    if (['companyName', 'plantName', 'companyLogo', 'profileName', 'profilePhoto', 'profileRole'].some((k) => k in changed)) refreshBranding();
    rerender(); // the open page (Profile, Machine, Help…) shows the new values straight away
  }
});

/* ── Boot ── */
applyTheme();
installSettingsAudit();
initPWA();
initKiosk();
// Load the saved settings from the database first (max 2.5 s), then show the first screen.
Promise.race([settings.hydrate(), new Promise((r) => setTimeout(r, 4000))]).finally(() => {
  if (displayMode()) showDisplay();
  else if (auth.user) enterApp(); else showLogin();
});
