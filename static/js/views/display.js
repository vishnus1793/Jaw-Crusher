/** Display screen: the full-screen status board shown first on the kiosk.
 *
 *  - Tap anywhere (except the buttons) -> opens the full Crusher Monitoring app (Dashboard)
 *  - Control mode           -> Machine page of the app
 *  - Runtime                -> Dashboard
 *  - Logout / Shutdown / Restart ask for the PIN
 *  - Light / Dark theme toggle
 */

import { icon } from '../ui/icons.js';
import { store } from '../core/store.js';
import { settings } from '../core/settings.js';
import { auth } from '../core/auth.js';
import { DataService } from '../services/dataService.js';
import { requestPin } from '../ui/pinDialog.js';
import { closePowerMenu } from '../ui/powerMenu.js';
import { toast } from '../ui/components.js';
import { fmtDuration, toISODate, esc } from '../core/format.js';
import { FEEDER_STATES } from '../config.js';

let timers = [];
let unsub = null;
let unsubSettings = null;
let rootEl = null;

const PILE = '<svg viewBox="0 0 64 48" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="3" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M4 44 20 24l8 8 12-18 20 30z"/><path d="M20 24l7 20M40 14l-8 30M28 32l12 12"/></svg>';
const PAUSE_ICON = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M10 8v8M14 8v8"/></svg>';
const SUN = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
const MOON = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';

/* Simple line drawing of a jaw crusher (original artwork) */
const CRUSHER = `<svg viewBox="0 0 220 150" fill="none" stroke="currentColor" stroke-width="3" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
  <rect x="14" y="24" width="30" height="108" rx="2"/><path d="M14 44h30M14 64h30"/>
  <path d="M44 40l16-14h70l24 14v18"/><path d="M50 132V70h62l14 62z"/>
  <path d="M62 84h42M62 98h42M62 112h42" stroke-width="2.4"/>
  <circle cx="168" cy="72" r="46"/><circle cx="168" cy="72" r="30"/><circle cx="168" cy="72" r="10"/>
  <path d="M130 120l24-18M205 100l-22 18" stroke-width="2.4"/><path d="M8 140h206"/>
</svg>`;

const ROCKS = (side) => `<svg class="dsp-rocks dsp-rocks-${side}" viewBox="0 0 320 170" preserveAspectRatio="xMidYMax meet" aria-hidden="true">
  <polygon points="0,170 0,60 40,30 70,55 110,10 150,50 190,40 230,90 270,80 320,130 320,170"/>
  <polygon class="r2" points="0,170 0,110 30,90 60,110 100,85 140,120 180,100 220,140 260,130 320,160 320,170"/>
  <polygon class="r3" points="40,30 70,55 60,90 30,90 0,60"/><polygon class="r3" points="110,10 150,50 140,80 100,85 80,50"/>
</svg>`;

function clockParts(d = new Date()) {
  const t = d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', hour12: true }).replace(/ /g, ' ').toUpperCase();
  const dt = d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  return { t, dt };
}

/** Company brand block, taken from the company profile (Profile → Change logo & company details).
 *  First word of the company name is the headline, the rest the small spaced line. */
function companyBrandHTML() {
  const words = String(settings.get('companyName') || '').trim().split(/\s+/).filter(Boolean);
  const head = words[0] || 'Company';
  const rest = words.slice(1).join(' ').toUpperCase();
  const logo = settings.get('companyLogo') || '/assets/kbm-icon.png';
  return `<img src="${esc(logo)}" alt="" class="dsp-ic dsp-ic-co"><div><b>${esc(head)}</b>${rest ? `<span>${esc(rest)}</span>` : ''}</div>`;
}

function markup() {
  const dark = document.documentElement.getAttribute('data-theme') !== 'light';
  return `
  <div class="dsp" data-dsp>
    ${ROCKS('l')}${ROCKS('r')}
    <header class="dsp-head">
      <div class="dsp-brands">
        <div class="dsp-brand"><img src="/assets/nithil-icon.png" alt="" class="dsp-ic"><div><b>Nithil</b><span>INNOVATIONS</span></div></div>
        <i class="dsp-vsep"></i>
        <div class="dsp-brand" data-company>${companyBrandHTML()}</div>
      </div>
      <div class="dsp-tools">
        <button type="button" class="dsp-themebtn" data-theme-toggle aria-label="Switch theme"><span class="dsp-themeic" data-theme-ic>${dark ? SUN : MOON}</span><span class="dsp-themelbl" data-theme-label>${dark ? 'Light' : 'Dark'}</span></button>
        <i class="dsp-vsep"></i>
        <div class="dsp-clock"><b data-clock>--:--</b><span data-date></span></div>
        <button type="button" class="dsp-pwr" data-power aria-label="Shutdown / Restart" title="Shutdown / Restart">${icon('power', { size: 30 })}<span>Power</span></button>
      </div>
    </header>

    <main class="dsp-main">
      <section class="dsp-card dsp-freq">
        <small>MAX FREQUENCY</small>
        <div class="dsp-num dsp-num-sm"><b data-max>--</b><span>Hz</span></div>
        <i class="dsp-rule"></i>
        <small>CURRENT FREQUENCY</small>
        <div class="dsp-num"><b data-hz>--</b><span>Hz</span></div>
      </section>

      <section class="dsp-cam">
        <div class="dsp-cam-title">LIVE CAMERA FEED</div>
        <div class="dsp-cam-shape"><div class="dsp-cam-inner">
          <img data-cam alt="Live camera feed" draggable="false">
          <div class="dsp-cam-off" data-cam-off>Connecting to camera…</div>
          <i class="dsp-grid"></i>
          <div class="dsp-feeder" data-feeder>${PILE}<b>--</b></div>
        </div></div>
      </section>

      <section class="dsp-card dsp-chart">
        <small>FREQUENCY / PRODUCTION ANALYTICS</small>
        <svg viewBox="0 0 420 220" preserveAspectRatio="none" aria-hidden="true" data-chart>
          <defs><linearGradient id="dspa" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ff9a1f" stop-opacity=".55"/><stop offset="1" stop-color="#ff9a1f" stop-opacity="0"/></linearGradient></defs>
          <path class="ax" d="M44 10V186H410"/>
          <path data-area fill="url(#dspa)" d=""/><path data-line class="ln" d=""/><path data-line2 class="ln2" d=""/>
        </svg>
        <span class="dsp-yl">Hz</span><span class="dsp-xl">Time</span>
      </section>

      <section class="dsp-card dsp-status-card">
        <small>CRUSHER STATUS</small>
        <div class="dsp-srow"><div class="dsp-machine">${CRUSHER}</div><div class="dsp-status" data-status><i class="dot"></i><b>--</b></div></div>
        <p data-status-note>Waiting for data…</p>
      </section>

      <section class="dsp-card dsp-modecard">
        <small>CONTROL MODE</small>
        <button type="button" class="dsp-mode" data-go="machine" data-mode-auto aria-label="Control mode - open Machine page">${icon('refresh', { size: 34 })}<b>AUTO</b></button>
        <div class="dsp-manual" data-mode-manual><i></i><span>MANUAL</span></div>
      </section>
    </main>

    <footer class="dsp-stats">
      <svg class="dsp-bar" viewBox="0 0 1000 120" preserveAspectRatio="none" aria-hidden="true"><polygon points="0,66 34,26 300,26 350,3 650,3 700,26 966,26 1000,66 962,117 38,117"/></svg>
      <button type="button" class="dsp-stat" data-go="dashboard" aria-label="Runtime - open Dashboard"><span class="ic">${icon('clock', { size: 56, stroke: 1.6 })}</span><span><small>RUNTIME</small><b data-runtime>--</b></span></button>
      <i class="dsp-sep"></i>
      <div class="dsp-stat"><span class="ic">${PILE}</span><span><small data-prod-label>PRODUCTION</small><b data-prod>--</b></span></div>
      <i class="dsp-sep"></i>
      <div class="dsp-stat"><span class="ic">${PAUSE_ICON}</span><span><small>DOWNTIME</small><b data-down>--</b></span></div>
    </footer>
  </div>`;
}

/** Smooth SVG path through points (Catmull-Rom -> cubic Bezier). */
function smooth(pts) {
  if (pts.length < 2) return '';
  let d = `M${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += `C${c1[0].toFixed(1)} ${c1[1].toFixed(1)} ${c2[0].toFixed(1)} ${c2[1].toFixed(1)} ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
  }
  return d;
}

export function renderDisplay(root, { onOpen, onLogin }) {
  destroyDisplay();
  rootEl = root;
  root.innerHTML = markup();
  root.hidden = false;
  document.body.classList.add('display-open');
  const q = (s) => root.querySelector(s);

  /* ── navigation: tap anywhere = open the app, except the controls ── */
  root.querySelector('[data-dsp]').addEventListener('click', (e) => {
    if (e.target.closest('[data-theme-toggle], [data-power], .power-dd')) return;
    const go = e.target.closest('[data-go]');
    onOpen(go ? go.dataset.go : 'dashboard');
  });

  /* ── theme (button shows the theme you will switch to) ── */
  const syncTheme = () => {
    const dark = document.documentElement.getAttribute('data-theme') !== 'light';
    q('[data-theme-ic]').innerHTML = dark ? SUN : MOON;
    q('[data-theme-label]').textContent = dark ? 'Light' : 'Dark';
  };
  q('[data-theme-toggle]').addEventListener('click', () => {
    const dark = document.documentElement.getAttribute('data-theme') !== 'light';
    settings.update({ theme: dark ? 'light' : 'dark' });
    setTimeout(syncTheme, 0);
  });

  /* ── company name / logo follow the company profile, also while this screen is open ── */
  unsubSettings = settings.subscribe((_cur, partial) => {
    if (partial && ('companyName' in partial || 'companyLogo' in partial)) q('[data-company]').innerHTML = companyBrandHTML();
  });

  /* ── clock ── */
  const tick = () => { const c = clockParts(); q('[data-clock]').textContent = c.t; q('[data-date]').textContent = c.dt; };
  tick();
  timers.push(setInterval(tick, 1000));

  /* ── live values ── */
  const STATUS = {
    RUNNING: ['green', 'RUNNING', 'Normal Operation'],
    STOPPED: ['gray', 'STOPPED', 'Crusher idle'],
    WARNING: ['amber', 'WARNING', 'Check alerts'],
    FAULT: ['red', 'FAULT', 'Operator action required'],
  };
  const FEED = { FULL: 'FULLY FILLED', PARTIAL: 'PARTIALLY FILLED', EMPTY: 'EMPTY' };
  const paint = (st) => {
    const live = st.connection?.online !== false;
    const [tone, label, note] = STATUS[st.crusher.status] || ['gray', String(st.crusher.status || '--'), ''];
    const s = q('[data-status]');
    s.className = `dsp-status tone-${tone}`;
    s.querySelector('b').textContent = label;
    q('[data-status-note]').textContent = live ? note : 'Backend not reachable';
    const hz = Number(st.vfd.outputHz) > 0 ? st.vfd.outputHz : st.vfd.commandHz;
    q('[data-hz]').textContent = live && hz != null ? String(Math.round(hz)) : '--';
    const f = FEEDER_STATES[st.feeder.aiState];
    const fe = q('[data-feeder]');
    fe.className = `dsp-feeder feed-${(st.feeder.aiState || '').toLowerCase()}`;
    fe.querySelector('b').textContent = live && f ? (FEED[st.feeder.aiState] || f.label.toUpperCase()) : '--';
    const manual = String(st.vfd.mode || st.vfd.requestedMode || 'AUTO').toUpperCase() === 'MANUAL';
    q('[data-mode-auto]').classList.toggle('off', manual);
    q('[data-mode-manual]').classList.toggle('on', manual);
    drawChart(st);
    q('[data-max]').textContent = String(settings.get('freqEmpty') ?? '--');
  };
  const drawChart = (st) => {
    const svg = q('[data-chart]');
    const tr = (st.trend || []).slice(-90);
    if (tr.length < 2) { svg.querySelector('[data-line]').setAttribute('d', ''); svg.querySelector('[data-area]').setAttribute('d', ''); return; }
    const max = Math.max(Number(settings.get('freqEmpty')) || 50, ...tr.map((p) => p.hz || 0)) * 1.08;
    const X0 = 48, X1 = 408, Y0 = 14, Y1 = 184;
    const pts = tr.map((p, i) => [X0 + (X1 - X0) * (i / (tr.length - 1)), Y1 - (Y1 - Y0) * Math.min(1, (p.hz || 0) / max)]);
    const d = smooth(pts);
    svg.querySelector('[data-line]').setAttribute('d', d);
    svg.querySelector('[data-area]').setAttribute('d', `${d}L${X1} ${Y1}L${X0} ${Y1}Z`);
    // blue line: smoothed trend (moving average) so rises/falls in load are easy to see
    const k = 6;
    const avg = pts.map((p, i) => { const sl = pts.slice(Math.max(0, i - k), i + 1); return [p[0], sl.reduce((a, b) => a + b[1], 0) / sl.length]; });
    svg.querySelector('[data-line2]').setAttribute('d', smooth(avg));
  };
  paint(store.state);
  unsub = store.subscribe((st) => paint(st));

  /* live camera (MJPEG from the backend); stops when the screen closes */
  const cam = q('[data-cam]'); const camOff = q('[data-cam-off]');
  cam.addEventListener('load', () => { camOff.hidden = true; });
  cam.addEventListener('error', () => { camOff.hidden = false; camOff.textContent = 'Camera offline'; timers.push(setTimeout(startCam, 8000)); });
  const startCam = () => { if (rootEl) cam.src = `/stream/mjpeg?t=${Date.now()}`; };
  startCam();

  /* today's totals */
  const loadToday = async () => {
    try {
      const d = toISODate(new Date());
      const a = await DataService.getAnalytics({ from: d, to: d, label: 'Today' });
      if (!rootEl) return;
      q('[data-runtime]').textContent = a.runtimeSec == null ? '--' : fmtShort(a.runtimeSec);
      q('[data-prod-label]').textContent = a.productionEstimated ? 'EST. PRODUCTION' : 'PRODUCTION';
      q('[data-prod]').textContent = a.outputT == null
        ? '--'
        : `${a.productionEstimated ? '~' : ''}${Math.round(a.outputT)} t`;
      q('[data-down]').textContent = a.downtimeSec == null ? '--' : fmtShort(a.downtimeSec);
    } catch { /* keep last values */ }
  };
  loadToday();
  timers.push(setInterval(loadToday, 30000));
}

function fmtShort(sec) {
  const s = fmtDuration(sec);                      // "5h 4m"
  return s.replace(/(\d+)h (\d+)m/, (_, h, m) => `${h}h ${String(m).padStart(2, '0')}m`);
}

export function destroyDisplay() {
  closePowerMenu();
  const cam = rootEl?.querySelector('[data-cam]');
  if (cam) { cam.removeAttribute('src'); }
  timers.forEach(clearInterval);
  timers = [];
  unsub?.();
  unsub = null;
  unsubSettings?.();
  unsubSettings = null;
  document.body.classList.remove('display-open');
  if (rootEl) { rootEl.hidden = true; rootEl.innerHTML = ''; }
  rootEl = null;
}
