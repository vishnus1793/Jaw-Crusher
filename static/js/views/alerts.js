/** Alerts list with severity filters. */

import { DataService } from '../services/dataService.js';
import { icon } from '../ui/icons.js';
import { $ } from '../ui/components.js';
import { setHTML, alertRowHTML } from '../ui/widgets.js';
import { toISODate } from '../core/format.js';

const FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'fault', label: 'Fault' },
  { id: 'warning', label: 'Warning' },
  { id: 'info', label: 'Info' },
  { id: 'normal', label: 'Normal' },
];
let filter = 'all';
let selDay = null;        // 'YYYY-MM-DD' (local) – null = today
let history = [];
const readLocal = new Set();   // history rows marked read here         // older alerts fetched once for the day pages

const dayKey = (t) => toISODate(t);
const todayKey = () => toISODate(new Date());
const dayLabel = (k) => {
  const t = todayKey();
  const y = toISODate(new Date(Date.now() - 864e5));
  const d = new Date(`${k}T12:00:00`);
  const txt = d.toLocaleDateString('en-IN', { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' });
  return k === t ? `Today · ${txt}` : k === y ? `Yesterday · ${txt}` : txt;
};

async function loadHistory(view) {
  try {
    const r = await fetch('/api/v1/alerts?limit=3000');
    if (r.ok) { const d = await r.json(); if (Array.isArray(d)) history = d; }
  } catch { /* the live list below still works */ }
  view.update(view._st, '*');
}

export default {
  id: 'alerts',
  head: () => ({ title: 'Alerts', subtitle: 'Crusher, feeder and VFD events — one day per page' }),

  render(root) {
    selDay = null;
    root.innerHTML = `
      <div class="stack-y">
        <div class="al-day" data-day>
          <button class="btn btn-ghost" data-prev aria-label="Previous day">${icon('back', { size: 20 })}<span>Previous</span></button>
          <label class="al-pick"><b data-daylabel></b><span class="subtle" data-daycount></span>
            <select data-dayselect aria-label="Choose a day"></select></label>
          <button class="btn btn-ghost" data-next aria-label="Next day"><span>Next</span>${icon('back', { size: 20 }).replace('class="ic', 'style="transform:scaleX(-1)" class="ic')}</button>
          <button class="btn btn-ghost" data-today>Today</button>
        </div>
        <div style="display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap">
          <div class="tabs" data-filters></div>
          <button class="btn btn-ghost btn-sm" data-readall>${icon('check', { size: 16 })}Mark all read</button>
        </div>
        <section class="card" data-list aria-live="polite"></section>
      </div>
      <style>
        .al-day{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
        .al-pick{position:relative;flex:1;min-width:200px;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:52px;border-radius:14px;border:1.5px solid var(--border,rgba(127,127,140,.35));padding:6px 12px;cursor:pointer;text-align:center}
        .al-pick b{font-size:15px}.al-pick select{position:absolute;inset:0;opacity:0;width:100%;height:100%;cursor:pointer}
        .al-day .btn{min-height:52px}
        @media(max-width:700px){.al-day .btn span{display:none}}
      </style>`;
    const go = (dir) => {
      const days = this._days || [];
      const cur = selDay || todayKey();
      if (dir === 0) { selDay = null; }
      else {
        // step to the neighbouring day that HAS alerts; if none, one calendar day
        const idx = days.findIndex((d) => d.k === cur);
        const nb = dir < 0 ? days.filter((d) => d.k < cur).sort((a, b) => (a.k < b.k ? 1 : -1))[0]
                            : days.filter((d) => d.k > cur).sort((a, b) => (a.k < b.k ? -1 : 1))[0];
        if (nb) selDay = nb.k; else if (idx < 0 && dir > 0) selDay = null;
      }
      this.update(this._st, '*');
    };
    $('[data-prev]', root).addEventListener('click', () => go(-1));
    $('[data-next]', root).addEventListener('click', () => go(1));
    $('[data-today]', root).addEventListener('click', () => go(0));
    $('[data-dayselect]', root).addEventListener('change', (e) => { selDay = e.target.value === todayKey() ? null : e.target.value; this.update(this._st, '*'); });
    $('[data-filters]', root).addEventListener('click', (e) => {
      const b = e.target.closest('[data-f]');
      if (!b) return;
      filter = b.dataset.f;
      this.update(this._st, '*');
    });
    $('[data-readall]', root).addEventListener('click', () => {
      const ids = (this._dayItems || []).filter((a) => !a.read).map((a) => a.id);
      ids.forEach((i) => readLocal.add(String(i)));
      DataService.markAlertsRead(ids.length ? ids : undefined);
      this.update(this._st, '*');
    });
    $('[data-list]', root).addEventListener('click', (e) => {
      const row = e.target.closest('[data-id]');
      if (row) { readLocal.add(String(row.dataset.id)); DataService.markAlertsRead([row.dataset.id]); this.update(this._st, '*'); }
    });
    loadHistory(this);
  },

  update(st, path) {
    this._st = st;
    if (path !== 'alerts' && path !== '*') return;
    const root = document.getElementById('view');
    if (!root || !$('[data-list]', root)) return;

    // live store wins (it has the latest read flags); older rows come from the history fetch
    const byId = new Map(history.map((a) => [String(a.id), a]));
    (st.alerts || []).forEach((a) => byId.set(String(a.id), a));
    byId.forEach((a, k) => { if (readLocal.has(k) && !a.read) byId.set(k, { ...a, read: true }); });
    const all = [...byId.values()].sort((a, b) => new Date(b.time) - new Date(a.time));

    const dayMap = new Map();
    all.forEach((a) => { const k = dayKey(a.time); dayMap.set(k, (dayMap.get(k) || 0) + 1); });
    const t = todayKey();
    if (!dayMap.has(t)) dayMap.set(t, 0);
    this._days = [...dayMap].map(([k, n]) => ({ k, n })).sort((a, b) => (a.k < b.k ? 1 : -1));

    const cur = selDay || t;
    const dayAll = all.filter((a) => dayKey(a.time) === cur);
    this._dayItems = dayAll;

    $('[data-daylabel]', root).textContent = dayLabel(cur);
    $('[data-daycount]', root).textContent = `${dayAll.length} alert${dayAll.length === 1 ? '' : 's'}${dayAll.some((a) => !a.read) ? ` · ${dayAll.filter((a) => !a.read).length} unread` : ''}`;
    const sel = $('[data-dayselect]', root);
    sel.innerHTML = (this._days.some((d) => d.k === cur) ? this._days : [{ k: cur, n: 0 }, ...this._days])
      .map((d) => `<option value="${d.k}" ${d.k === cur ? 'selected' : ''}>${dayLabel(d.k)} (${d.n})</option>`).join('');
    const older = this._days.some((d) => d.k < cur);
    $('[data-prev]', root).disabled = !older;
    $('[data-next]', root).disabled = cur >= t;
    $('[data-today]', root).disabled = cur === t;

    const counts = { all: dayAll.length };
    dayAll.forEach((a) => { counts[a.severity] = (counts[a.severity] || 0) + 1; });
    setHTML($('[data-filters]', root), FILTERS.map((f) => `<button class="tab ${filter === f.id ? 'on' : ''}" data-f="${f.id}">${f.label}<span class="count">${counts[f.id] || 0}</span></button>`).join(''));
    const items = filter === 'all' ? dayAll : dayAll.filter((a) => a.severity === filter);
    const unread = dayAll.some((a) => !a.read);
    $('[data-readall]', root).disabled = !unread;
    if (!items.length) {
      setHTML($('[data-list]', root), `<div style="text-align:center;padding:36px 10px" class="subtle">${icon('checkCircle', { size: 32, cls: 't-green' }).replace('class="ic', 'style="margin:0 auto 10px" class="ic')}No ${filter === 'all' ? '' : `${filter} `}alerts on ${dayLabel(cur)}</div>`);
      return;
    }
    setHTML($('[data-list]', root), items.map((a) => alertRowHTML(a)).join(''));
  },
};
