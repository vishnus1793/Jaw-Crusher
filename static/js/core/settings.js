/** Operator-configurable settings, persisted on this device. */

import { DEFAULT_SETTINGS, APP } from '../config.js';
import { local } from './storage.js';

const listeners = new Set();
let current = { ...DEFAULT_SETTINGS, ...local.get('settings', {}) };

/* ── Server sync: settings are stored in the backend database (the browser copy is a cache) ── */
const SYNC_KEYS = ['companyName', 'plantName', 'companyLogo', 'profileName', 'profileRole', 'profilePhoto',
  'freqFull', 'freqPartial', 'freqEmpty', 'manualMin', 'manualMax', 'manualDefault',
  'supportPhone', 'supportCountryCode', 'supportEmail', 'mailTo', 'authSession', 'theme', 'demoPassword'];
const syncOn = () => APP.dataSource !== 'mock';
let dirty = local.get('settingsDirty', {}) || {};   // unsent changes survive a restart
let saveState = Object.keys(dirty).length ? 'pending' : 'saved';
const persistDirty = () => local.set('settingsDirty', dirty);
let pushTimer = null;
let hydrateTimer = null;
let pushing = false;

async function api(method, body) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), 6000);
  try {
    const res = await fetch(`${APP.apiBase || ''}/api/v1/settings`, {
      method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined, signal: ctl.signal,
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  } finally { clearTimeout(t); }
}

async function pushNow() {
  if (pushing || !Object.keys(dirty).length) return saveState === 'saved';
  pushing = true;
  const batch = dirty; dirty = {};
  try { await api('POST', batch); saveState = Object.keys(dirty).length ? 'pending' : 'saved'; }
  catch (e) { dirty = { ...batch, ...dirty }; saveState = 'failed'; window.dispatchEvent(new CustomEvent('cm:settings-failed', { detail: e.message })); console.warn('Settings not saved to server yet, will retry:', e.message); }
  finally { pushing = false; persistDirty(); }
  return saveState === 'saved';
}
function queuePush(partial) {
  if (!syncOn()) return;
  SYNC_KEYS.forEach((k) => { if (k in partial) dirty[k] = partial[k]; });
  if (!Object.keys(dirty).length) return;
  saveState = 'pending'; persistDirty();
  clearTimeout(pushTimer);
  pushTimer = setTimeout(pushNow, 150);
}
setInterval(() => { if (Object.keys(dirty).length) pushNow(); }, 5000);
window.addEventListener('pagehide', () => { if (Object.keys(dirty).length) pushNow(); });

export const settings = {
  get all() { return current; },
  get(key) { return current[key]; },

  /** 'saved' (in the database) | 'pending' | 'failed' (backend not reachable / refused) */
  get saveState() { return syncOn() ? saveState : 'saved'; },
  /** Send any unsent changes now. Resolves true when the database has them. */
  async flush() { if (!syncOn()) return true; clearTimeout(pushTimer); return pushNow(); },

  update(partial) {
    const prev = current;
    current = { ...current, ...partial };
    const ok = local.set('settings', current);
    queuePush(partial);
    listeners.forEach((fn) => fn(current, partial, prev));
    return ok;
  },

  /** Load the saved settings from the backend database (call once at start-up). */
  async hydrate() {
    if (!syncOn()) return false;
    try {
      if (Object.keys(dirty).length) await pushNow();
      const { settings: remote } = await api('GET');
      // Sign-in + password live in the PC database too, so they survive a wiped browser profile.
      if (!('authSession' in dirty)) {
        const ls = local.get('session');
        if (remote && remote.authSession && !ls) local.set('session', remote.authSession);
        else if (remote && remote.authSession === null && ls) local.remove('session');
        else if (ls && !(remote && 'authSession' in remote)) dirty.authSession = ls;
      }
      if (remote && remote.demoPassword && !('demoPassword' in dirty)) local.set('demoPassword', remote.demoPassword);
      const keys = Object.keys(remote || {}).filter((k) => SYNC_KEYS.includes(k) && !(k in dirty));
      if (!keys.length) { // first run with a database: upload what this device already has
        SYNC_KEYS.forEach((k) => { if (JSON.stringify(current[k]) !== JSON.stringify(DEFAULT_SETTINGS[k])) dirty[k] = current[k]; });
        pushNow();
        return true;
      }
      const changed = {};
      keys.forEach((k) => { if (JSON.stringify(current[k]) !== JSON.stringify(remote[k])) changed[k] = remote[k]; });
      if (Object.keys(changed).length) {
        const prev = current;
        current = { ...current, ...changed };
        local.set('settings', current);
        listeners.forEach((fn) => fn(current, changed, prev));
      }
      return true;
    } catch (e) {
      console.warn('Could not load settings from server:', e.message);
      clearTimeout(hydrateTimer);
      hydrateTimer = setTimeout(() => settings.hydrate(), 5000); // backend may still be starting
      return false;
    }
  },

  reset(keys) {
    const partial = {};
    keys.forEach((k) => { partial[k] = DEFAULT_SETTINGS[k]; });
    return this.update(partial);
  },

  subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
};

/**
 * Validates feeder frequency settings. Returns an object of field → message.
 */
export function validateFrequencies(v) {
  const errors = {};
  const { min, max } = APP.vfdLimits;
  const fields = ['freqFull', 'freqPartial', 'freqEmpty', 'manualMin', 'manualMax'];
  fields.forEach((f) => {
    const raw = String(v[f] ?? '').trim();
    const n = Number(raw);
    if (raw === '' || !Number.isFinite(n)) errors[f] = 'Enter a number';
    else if (n < min || n > max) errors[f] = `Must be ${min}–${max} Hz`;
  });
  if (!errors.manualMin && !errors.manualMax && Number(v.manualMin) >= Number(v.manualMax)) {
    errors.manualMax = 'Maximum must be greater than minimum';
  }
  return errors;
}
