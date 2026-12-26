/** Profile & Settings: profile, company branding, feeder frequencies, preferences, account. */

import { settings, validateFrequencies } from '../core/settings.js';
import { sound } from '../core/sounds.js';
import { auth } from '../core/auth.js';
import { APP, DEFAULT_SETTINGS } from '../config.js';
import { icon } from '../ui/icons.js';
import {
  $, modal, toast, confirmDialog, field, showErrors, readImageFile, logoHTML, avatarHTML,
} from '../ui/components.js';
import { esc } from '../core/format.js';
import { pwa } from '../pwa/install.js';
import { notifications } from '../pwa/notifications.js';
import { installFlow } from '../ui/shell.js';
import { DataService } from '../services/dataService.js';
import { requestPin } from '../ui/pinDialog.js';
import { pinGuard } from '../core/security.js';
import { adjustImage } from '../ui/imageAdjust.js';
import { isKiosk } from '../kiosk.js';

let offInstall = null;
let offEditKeys = null;

/* Edit lock: profile, company, feeder and support details are read-only (and their edit buttons
   hidden) until Alt + C is pressed on this page. Alt + C again, leaving the page, or 3 minutes
   without touching anything locks it again. */
const EDIT_IDLE_MS = 3 * 60 * 1000;

function row({ ic, tone = 'blue', label, desc = '', value = '', act, href, chevron = true, extra = '', gated = false, editOnly = false }) {
  const tag = href ? 'a' : 'button';
  const attrs = href ? `href="${href}"` : `type="button" data-act="${act}"`;
  return `<${tag} class="list-row${gated ? ' gated' : ''}${editOnly ? ' edit-only' : ''}" ${attrs}>
    <span class="icon-tile soft-${tone}">${icon(ic, { size: 18 })}</span>
    <span class="grow"><span class="label">${esc(label)}</span>${desc ? `<span class="desc" style="display:block">${desc}</span>` : ''}</span>
    ${value ? `<span class="value">${value}</span>` : ''}${extra}
    ${chevron ? icon('chevron', { size: 18 }) : ''}
  </${tag}>`;
}

/* ── Editors ── */

function imagePicker({ name, current, preview, maxSize, adjust = false }) {
  return `<div class="upload-row" data-picker="${name}">
    <div class="${name === 'logo' ? 'logo-box' : ''}" data-preview>${preview}</div>
    <div class="btns">
      <label class="btn btn-ghost btn-sm">${icon('image', { size: 16 })}${current ? 'Change' : 'Upload'}
        <input type="file" accept="image/png,image/jpeg,image/webp,image/svg+xml" hidden data-file data-max="${maxSize}"></label>
      ${adjust ? `<button type="button" class="btn btn-ghost btn-sm" data-adjust ${current ? '' : 'hidden'}>${icon('sliders', { size: 16 })}Adjust</button>` : ''}
      <button type="button" class="btn btn-ghost btn-sm" data-remove ${current ? '' : 'hidden'}>Remove</button>
    </div>
  </div>`;
}

function wirePicker(el, onChange, renderPreview, { adjust = false, getCurrent } = {}) {
  const input = $('[data-file]', el);
  const adjBtn = $('[data-adjust]', el);
  const apply = (url) => {
    onChange(url);
    $('[data-preview]', el).innerHTML = renderPreview(url);
    $('[data-remove]', el).hidden = !url;
    if (adjBtn) adjBtn.hidden = !url;
  };
  const runAdjust = async (src) => {
    try {
      const out = await adjustImage(src, { title: 'Adjust profile photo' });
      return out || src;      // cancelled -> keep the picture as it is
    } catch (e) { toast(e.message, 'error'); return src; }
  };
  input.addEventListener('change', async () => {
    try {
      let url = await readImageFile(input.files[0], Number(input.dataset.max));
      if (adjust) url = await runAdjust(url);   // position the new photo right after choosing it
      apply(url);
    } catch (e) {
      toast(e.message, 'error');
    }
    input.value = '';
  });
  if (adjBtn) adjBtn.addEventListener('click', async () => { const cur = getCurrent?.(); if (cur) apply(await runAdjust(cur)); });
  $('[data-remove]', el).addEventListener('click', () => apply(null));
}

function editProfile() {
  let photo = settings.get('profilePhoto');
  const prev = (url) => (url ? `<img class="avatar" src="${url}" width="64" height="64" alt="">` : avatarHTML(64));
  modal({
    title: 'Edit Profile',
    body: `<form novalidate data-form>
      ${imagePicker({ name: 'photo', current: photo, preview: prev(photo), maxSize: 640, adjust: true })}
      ${field({ name: 'profileName', label: 'Profile name', value: settings.get('profileName'), attrs: 'maxlength="40" required' })}
      ${field({ name: 'profileRole', label: 'Role', value: settings.get('profileRole'), attrs: 'maxlength="40"', hint: 'Shown on your profile. Roles and permissions will come from the backend later.' })}
    </form>`,
    footer: '<button class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary" data-save>Save</button>',
    onMount(el, close) {
      wirePicker($('[data-picker="photo"]', el), (u) => { photo = u; }, prev, { adjust: true, getCurrent: () => photo });
      $('[data-cancel]', el).onclick = close;
      $('[data-save]', el).onclick = () => {
        const f = $('[data-form]', el);
        const name = f.profileName.value.trim();
        if (!name) return showErrors(f, { profileName: 'Enter a name' });
        if (!settings.update({ profileName: name, profileRole: f.profileRole.value.trim() || 'Administrator', profilePhoto: photo })) {
          return toast('Could not save — image may be too large for device storage', 'error');
        }
        toast('Profile updated', 'success');
        close();
      };
    },
  });
}

function editCompany() {
  let logo = settings.get('companyLogo');
  const prev = (url) => (url ? `<img src="${url}" alt="">` : logoHTML(64));
  modal({
    title: 'Company Information',
    body: `<form novalidate data-form>
      <div class="field-label">Company logo</div>
      ${imagePicker({ name: 'logo', current: logo, preview: prev(logo), maxSize: 512 })}
      <p class="form-note" style="margin:-6px 0 14px">Used on login, header, profile and reports. Square PNG works best. Stored on this device.</p>
      ${field({ name: 'companyName', label: 'Company name', value: settings.get('companyName'), attrs: 'maxlength="60" required' })}
      ${field({ name: 'plantName', label: 'Plant / site name', value: settings.get('plantName'), attrs: 'maxlength="60" required' })}
    </form>`,
    footer: '<button class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary" data-save>Save</button>',
    onMount(el, close) {
      wirePicker($('[data-picker="logo"]', el), (u) => { logo = u; }, prev);
      $('[data-cancel]', el).onclick = close;
      $('[data-save]', el).onclick = () => {
        const f = $('[data-form]', el);
        const errs = {};
        if (!f.companyName.value.trim()) errs.companyName = 'Enter the company name';
        if (!f.plantName.value.trim()) errs.plantName = 'Enter the plant / site name';
        showErrors(f, errs);
        if (Object.keys(errs).length) return;
        if (!settings.update({ companyName: f.companyName.value.trim(), plantName: f.plantName.value.trim(), companyLogo: logo })) {
          return toast('Could not save — logo may be too large for device storage', 'error');
        }
        toast('Company information updated', 'success');
        close();
      };
    },
  });
}

const EMPTY_FIELDS = ['freqEmpty', 'manualMin', 'manualMax'];

export function editFrequencies() {
  const s = settings.all;
  let unlocked = pinGuard.recentlyVerified; // shared 5-minute PIN window
  modal({
    title: 'Feeder Frequency Settings',
    body: `<form novalidate data-form>
      <div class="eyebrow" style="margin-bottom:10px">Automatic frequency per AI state</div>
      <div class="form-grid">
        ${field({ name: 'freqFull', label: 'Full', type: 'number', value: s.freqFull, suffix: 'Hz', attrs: 'inputmode="decimal" step="1"' })}
        ${field({ name: 'freqPartial', label: 'Partially full', type: 'number', value: s.freqPartial, suffix: 'Hz', attrs: 'inputmode="decimal" step="1"' })}
      </div>
      <div class="protected" data-protected>
        <div class="protected-head">
          <div><div class="eyebrow">Empty feeder speed</div><div class="form-note" data-lockmsg>PIN required to change these values.</div></div>
          <button type="button" class="btn btn-ghost btn-sm" data-unlock>${icon('lock', { size: 16 })}Unlock</button>
        </div>
        ${field({ name: 'freqEmpty', label: 'Empty (automatic)', type: 'number', value: s.freqEmpty, suffix: 'Hz', attrs: 'inputmode="decimal" step="1" readonly' })}
        <div class="form-grid">
          ${field({ name: 'manualMin', label: 'Manual minimum', type: 'number', value: s.manualMin, suffix: 'Hz', attrs: 'inputmode="decimal" step="1" readonly' })}
          ${field({ name: 'manualMax', label: 'Manual maximum', type: 'number', value: s.manualMax, suffix: 'Hz', attrs: 'inputmode="decimal" step="1" readonly' })}
        </div>
      </div>
      <p class="form-note">Allowed drive range ${APP.vfdLimits.min}–${APP.vfdLimits.max} Hz. Changes are recorded in the Audit Log. In the final system these values are saved to and enforced by the backend.</p>
    </form>`,
    footer: '<button class="btn btn-ghost" data-reset>Defaults</button><button class="btn btn-primary" data-save>Save</button>',
    onMount(el, close) {
      const f = $('[data-form]', el);
      const box = $('[data-protected]', el);
      const setLocked = (locked) => {
        EMPTY_FIELDS.forEach((k) => { f[k].readOnly = locked; });
        box.classList.toggle('is-locked', locked);
        const b = $('[data-unlock]', el);
        b.hidden = !locked;
        $('[data-lockmsg]', el).innerHTML = locked
          ? 'PIN required to change these values.'
          : `<span class="t-green">${icon('check', { size: 14 })} Unlocked — PIN valid for ${Math.max(1, Math.round(pinGuard.remainingSec / 60))} more min.</span>`;
      };
      setLocked(!unlocked);
      const unlock = async () => {
        if (unlocked) return true;
        unlocked = await requestPin({ context: 'Empty feeder speed settings' });
        setLocked(!unlocked);
        if (unlocked) f.freqEmpty.focus();
        return unlocked;
      };
      $('[data-unlock]', el).onclick = unlock;
      // Trying to edit a locked field opens the PIN prompt.
      EMPTY_FIELDS.forEach((k) => f[k].addEventListener('focus', () => { if (!unlocked) { f[k].blur(); unlock(); } }));
      $('[data-reset]', el).onclick = () => {
        const D = DEFAULT_SETTINGS;
        const d = { freqFull: D.freqFull, freqPartial: D.freqPartial, ...(unlocked ? { freqEmpty: D.freqEmpty, manualMin: D.manualMin, manualMax: D.manualMax } : {}) };
        Object.entries(d).forEach(([k, v]) => { f[k].value = v; });
        showErrors(f, {});
        if (!unlocked) toast('Full and Partial reset. Unlock with PIN to reset Empty settings.', 'info');
      };
      $('[data-save]', el).onclick = async () => {
        const v = Object.fromEntries(['freqFull', 'freqPartial', ...EMPTY_FIELDS].map((k) => [k, f[k].value]));
        const errs = validateFrequencies(v);
        showErrors(f, errs);
        if (Object.keys(errs).length) return;
        const n = Object.fromEntries(Object.entries(v).map(([k, x]) => [k, Math.round(Number(x))]));
        const emptyChanged = EMPTY_FIELDS.some((k) => n[k] !== settings.get(k));
        if (emptyChanged && !unlocked) { toast('Enter the PIN to change Empty speed settings', 'warning'); return; }
        // The PIN window may have expired while the form was open — ask again.
        if (emptyChanged && !pinGuard.recentlyVerified) {
          const again = await requestPin({ message: 'PIN expired — enter PIN again to save Empty feeder speed settings', context: 'Empty feeder speed settings' });
          if (!again) return;
        }
        if (!unlocked) EMPTY_FIELDS.forEach((k) => { delete n[k]; });
        const lo = n.manualMin ?? settings.get('manualMin');
        const hi = n.manualMax ?? settings.get('manualMax');
        const md = Math.min(hi, Math.max(lo, settings.get('manualDefault')));
        settings.update({ ...n, manualDefault: md });
        toast('Frequency settings saved', 'success');
        close();
      };
    },
  });
}

function editSupport() {
  const s = settings.all;
  modal({
    title: 'Support Contact',
    size: 'sm',
    body: `<form novalidate data-form>
      ${field({ name: 'supportPhone', label: 'WhatsApp / phone number', type: 'tel', value: s.supportPhone, attrs: 'inputmode="tel" maxlength="15"', hint: `Country code +${s.supportCountryCode} is added for WhatsApp.` })}
      ${field({ name: 'supportEmail', label: 'Support email', type: 'email', value: s.supportEmail, attrs: 'inputmode="email"' })}
    </form>`,
    footer: '<button class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary" data-save>Save</button>',
    onMount(el, close) {
      const f = $('[data-form]', el);
      $('[data-cancel]', el).onclick = close;
      $('[data-save]', el).onclick = () => {
        const phone = f.supportPhone.value.replace(/[^\d]/g, '');
        const email = f.supportEmail.value.trim();
        const errs = {};
        if (phone.length < 10) errs.supportPhone = 'Enter a 10-digit number';
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) errs.supportEmail = 'Enter a valid email address';
        showErrors(f, errs);
        if (Object.keys(errs).length) return;
        settings.update({ supportPhone: phone.slice(-10), supportEmail: email });
        toast('Support contact saved', 'success');
        close();
      };
    },
  });
}

const FOLDER_INFO = {
  logos: 'Company logo', profiles: 'Admin photo + profile details', reports: 'PDF / Excel / CSV reports + snapshots',
  documents: 'Monthly audit-log CSV', archives: 'Old data (30+ days), per table per day', backups: 'Daily copy of the database',
};

/** AWS S3 cloud storage: what is uploaded, last result, and Sync now. */
async function cloudStorage() {
  const get = async () => { const r = await fetch('/api/v1/cloud-storage'); return r.json(); };
  let st;
  try { st = await get(); } catch { toast('Cannot reach the PC backend', 'error'); return; }
  const when = (iso) => (iso ? new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
  const body = (x) => `
    <div class="stack-y">
      <div class="kv"><span>Status</span><strong style="color:${!x.enabled ? 'inherit' : x.lastError ? '#e5483e' : '#1f9d57'}">${!x.enabled ? 'Not set up' : x.lastError ? 'Error — will retry' : x.lastOk ? 'Connected' : 'Waiting for first upload'}</strong></div>
      ${x.enabled ? `<div class="kv"><span>Bucket</span><strong>${esc(x.bucket)}${x.prefix ? ` / ${esc(x.prefix)}` : ''} · ${esc(x.region)}</strong></div>
      <div class="kv"><span>Last upload</span><strong>${when(x.lastOk)}</strong></div>
      <div class="kv"><span>Reports waiting</span><strong>${x.pendingReports}</strong></div>
      <div class="kv"><span>Last backup</span><strong>${esc(x.lastBackupDay || '—')}</strong></div>` : '<p class="subtle">Add <b>S3_BUCKET</b> and the AWS keys to the <b>.env</b> file on this PC, then restart. Nothing leaves this PC until then.</p>'}
      <div class="section-title" style="margin:6px 0 0">Saved on this PC</div>
      <div class="kv"><span>Folder</span><strong style="word-break:break-all;text-align:right">${esc(x.localDir || '')}</strong></div>
      ${x.localError ? `<p style="color:#e5483e;font-weight:600;word-break:break-word">${esc(x.localError)}</p>` : ''}
      ${x.lastError ? `<p style="color:#e5483e;font-weight:600;word-break:break-word">${esc(x.lastError)}</p>` : ''}
      <div class="section-title" style="margin:6px 0 0">Folders (same names on this PC and in S3)</div>
      <div>${x.folders.map((f) => `<div class="kv"><span>${esc(f)}/ <small class="subtle">(${(x.localCounts || {})[f] || 0} files)</small></span><strong style="font-weight:500;text-align:right">${esc(FOLDER_INFO[f] || '')}</strong></div>`).join('')}</div>
    </div>`;
  modal({
    title: 'Storage & cloud (AWS S3)', size: 'md', body: body(st),
    footer: `<button type="button" class="btn btn-ghost" data-close>Close</button><button type="button" class="btn btn-primary" data-sync>Sync now</button>`,
    onMount(el, close) {
      el.querySelector('[data-close]').onclick = close;
      const b = el.querySelector('[data-sync]');
      if (!b) return;
      b.onclick = async () => {
        b.disabled = true; b.textContent = 'Uploading…';
        try {
          const r = await fetch('/api/v1/cloud-storage/sync', { method: 'POST' });
          const d = await r.json().catch(() => ({}));
          toast(r.ok && d.ok ? (st.enabled ? 'Saved and uploaded to AWS S3' : 'Saved in the storage folder') : (d.error || 'Upload failed'), r.ok && d.ok ? 'success' : 'error');
          st = await get();
          el.querySelector('.modal-body').innerHTML = body(st);
        } catch { toast('Upload failed', 'error'); } finally { b.disabled = false; b.textContent = 'Sync now'; }
      };
    },
  });
}

function changePassword() {
  const pw = (name, label, ac) => `
    <label class="field"><span class="field-label">${label}</span>
      <span class="field-control"><input name="${name}" type="password" autocomplete="${ac}" style="padding-right:46px">
      <button type="button" class="pw-toggle" data-pw aria-label="Show password">${icon('eye', { size: 18 })}</button></span>
      <span class="field-error" data-err="${name}"></span></label>`;
  modal({
    title: 'Change Password',
    size: 'sm',
    body: `<form novalidate data-form>
      ${pw('current', 'Current password', 'current-password')}
      ${pw('next', 'New password', 'new-password')}
      ${pw('confirm', 'Confirm new password', 'new-password')}
      <div class="banner soft-amber" style="font-size:12.5px">${icon('shield', { size: 16 })}<div>Prototype only: the password is checked and stored on this device, not on a server. Secure password management will be handled by the backend.</div></div>
    </form>`,
    footer: '<button class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary" data-save>Update password</button>',
    onMount(el, close) {
      const f = $('[data-form]', el);
      el.querySelectorAll('[data-pw]').forEach((b) => b.addEventListener('click', () => {
        const inp = b.previousElementSibling;
        const show = inp.type === 'password';
        inp.type = show ? 'text' : 'password';
        b.innerHTML = icon(show ? 'eyeOff' : 'eye', { size: 18 });
      }));
      $('[data-cancel]', el).onclick = close;
      $('[data-save]', el).onclick = async () => {
        const errs = await auth.changePassword({ current: f.current.value, next: f.next.value, confirm: f.confirm.value });
        showErrors(f, errs);
        if (Object.keys(errs).length) return;
        toast('Password changed on this device', 'success');
        close();
      };
    },
  });
}

/* ── View ── */

export default {
  id: 'profile',
  head: () => ({ title: 'Profile & Settings', subtitle: 'Account, company and preferences' }),

  render(root) {
    const s = settings.all;
    const notifState = !notifications.supported ? 'Not supported in this browser'
      : notifications.permission === 'denied' ? 'Blocked in browser settings'
        : s.notifications ? (notifications.pushReady ? 'On' : 'On · push server not connected yet') : 'Off';
    root.dataset.edit = '0';
    root.innerHTML = `
      <div class="edit-banner" data-edit-banner hidden>
        <span class="edit-dot"></span><b>Edit mode is ON</b><span>Details can be changed now. Press Alt + C to lock.</span>
        <button type="button" class="btn btn-ghost btn-sm" data-edit-lock>Lock</button>
      </div>
      <div class="profile-cols">
        <div>
          <div class="section-title">My Profile</div>
          <section class="card">
            <div class="profile-card">
              ${avatarHTML(64)}
              <div style="flex:1;min-width:0">
                <div class="profile-name">${esc(s.profileName)}</div>
                <div class="muted" style="font-size:14px">${esc(s.profileRole)}</div>
                <div class="subtle" style="font-size:12.5px;margin-top:2px">Signed in as ${esc(auth.user?.username || APP.demoUser.username)}</div>
              </div>
              <button class="icon-btn edit-only" data-act="profile" aria-label="Edit profile">${icon('edit', { size: 18 })}</button>
            </div>
          </section>

          <div class="section-title">Company</div>
          <section class="card">
            <div class="profile-card" style="margin-bottom:12px">
              <div class="logo-box">${logoHTML(64)}</div>
              <div style="flex:1;min-width:0">
                <div class="eyebrow">Company</div>
                <div style="font-weight:700;font-size:16px">${esc(s.companyName)}</div>
                <div class="eyebrow" style="margin-top:6px">Plant / Site</div>
                <div style="font-weight:600">${esc(s.plantName)}</div>
              </div>
              <button class="icon-btn edit-only" data-act="company" aria-label="Edit company">${icon('edit', { size: 18 })}</button>
            </div>
            <button class="btn btn-ghost btn-sm btn-block edit-only" data-act="company">${icon('image', { size: 16 })}Change logo & company details</button>
          </section>

          <div class="section-title">Feeder Control</div>
          <div class="list">
            ${row({ ic: 'sliders', label: 'Feeder frequency settings', desc: `Full ${s.freqFull} · Partial ${s.freqPartial} · Empty ${s.freqEmpty} Hz (Empty: PIN)`, act: 'freq', gated: true })}
            ${row({ ic: 'hand', tone: 'amber', label: 'Manual empty speed range', desc: `${s.manualMin}–${s.manualMax} Hz · only while AI detects EMPTY · PIN protected`, act: 'freq', gated: true })}
          </div>
        </div>

        <div>
          <div class="section-title">Preferences</div>
          <div class="list">
            <div class="list-row">
              <span class="icon-tile soft-blue">${icon('moon', { size: 18 })}</span>
              <span class="grow"><span class="label">Theme</span></span>
              <div class="seg" style="width:210px;padding:3px" data-theme-seg>
                ${['light', 'dark', 'system'].map((t) => `<button type="button" data-t="${t}" class="${s.theme === t ? 'on' : ''}" style="height:32px;font-size:12.5px;letter-spacing:0">${t[0].toUpperCase() + t.slice(1)}</button>`).join('')}
              </div>
            </div>
            <div class="list-row">
              <span class="icon-tile soft-blue">${icon('bell', { size: 18 })}</span>
              <span class="grow"><span class="label">Push notifications</span><span class="desc" style="display:block" data-notif-state>${esc(notifState)}</span></span>
              <label class="switch"><input type="checkbox" data-notif ${s.notifications ? 'checked' : ''} ${notifications.supported ? '' : 'disabled'} aria-label="Push notifications"><span></span></label>
            </div>
            <div class="list-row">
              <span class="icon-tile soft-amber">${icon('zap', { size: 18 })}</span>
              <span class="grow"><span class="label">Alert sounds</span><span class="desc" style="display:block">Steel-bell notification and fault alarm</span></span>
              <button type="button" class="btn btn-ghost btn-sm" data-sound-test style="margin-right:8px">Test</button>
              <button type="button" class="btn btn-ghost btn-sm" data-sound-mute aria-pressed="${sound.enabled ? 'false' : 'true'}" style="margin-right:10px;min-width:78px"></button>
              <label class="switch"><input type="checkbox" data-sound ${sound.enabled ? 'checked' : ''} aria-label="Alert sounds"><span></span></label>
            </div>
            <div data-install-row></div>
          </div>

          <div class="section-title">Account & Support</div>
          <div class="list">
            ${row({ ic: 'lock', label: 'Change password', act: 'password', editOnly: true })}
            ${row({ ic: 'phone', tone: 'green', label: 'Support contact', desc: `${esc(s.supportPhone)} · ${esc(s.supportEmail)}`, act: 'support', gated: true })}
            ${row({ ic: 'wifi', tone: 'blue', label: 'Storage & cloud (AWS S3)', desc: 'logos · profiles · reports · documents · archives · backups', act: 'cloud' })}
            ${row({ ic: 'file', tone: 'green', label: 'Downloaded files', desc: 'Reports saved from Analytics', href: '#/downloads' })}
            ${row({ ic: 'help', label: 'Help & Support', desc: 'WhatsApp, call or email', href: '#/help' })}
          </div>

          <div style="margin-top:20px">
            <button class="btn btn-danger-soft btn-block" data-act="logout">${icon('logout', { size: 18 })}Logout</button>
          </div>
          <p class="about">${esc(APP.name)} v${APP.version} (${APP.build})<br>
            Data source: ${DataService.source === 'mock' ? 'Demo data — hardware not connected' : esc(APP.apiBase)}<br>
            Settings are stored on this device.</p>
        </div>
      </div>`;

    const actions = {
      profile: editProfile,
      company: editCompany,
      freq: editFrequencies,
      support: editSupport,
      password: changePassword,
      install: installFlow,
      cloud: cloudStorage,
      logout: async () => {
        const { logoutWithPin } = await import('../ui/powerMenu.js');
        await logoutWithPin();
      },
    };
    const GATED = new Set(['profile', 'company', 'freq', 'support', 'password']);
    let editOn = false;
    let idleTimer = null;
    const setEdit = (on, { quiet = false } = {}) => {
      editOn = on;
      root.dataset.edit = on ? '1' : '0';
      $('[data-edit-banner]', root).hidden = !on;
      root.querySelectorAll('.gated').forEach((el) => { el.disabled = !on; el.tabIndex = on ? 0 : -1; });
      clearTimeout(idleTimer);
      if (on) idleTimer = setTimeout(() => setEdit(false), EDIT_IDLE_MS);
      if (!quiet) toast(on ? 'Edit mode on' : 'Edit mode off — details locked', on ? 'success' : 'info');
    };
    const touch = () => { if (editOn) { clearTimeout(idleTimer); idleTimer = setTimeout(() => setEdit(false), EDIT_IDLE_MS); } };
    const onKey = (e) => {
      if (e.altKey && !e.ctrlKey && !e.metaKey && e.code === 'KeyC') { e.preventDefault(); setEdit(!editOn); } else touch();
    };
    window.addEventListener('keydown', onKey);
    root.addEventListener('pointerdown', touch);
    offEditKeys = () => { window.removeEventListener('keydown', onKey); clearTimeout(idleTimer); };
    $('[data-edit-lock]', root).addEventListener('click', () => setEdit(false));
    setEdit(false, { quiet: true });

    root.addEventListener('click', (e) => {
      const b = e.target.closest('[data-act]');
      if (!b || !actions[b.dataset.act]) return;
      if (GATED.has(b.dataset.act) && !editOn) return;   // locked: nothing to edit
      actions[b.dataset.act]();
    });

    $('[data-theme-seg]', root).addEventListener('click', (e) => {
      const b = e.target.closest('[data-t]');
      if (!b) return;
      settings.update({ theme: b.dataset.t });
      root.querySelectorAll('[data-t]').forEach((x) => x.classList.toggle('on', x === b));
    });

    const muteBtn = $('[data-sound-mute]', root);
    const soundSw = $('[data-sound]', root);
    const paintMute = () => {
      const muted = !sound.enabled;
      muteBtn.textContent = muted ? 'Unmute' : 'Mute';
      muteBtn.setAttribute('aria-pressed', String(muted));
      muteBtn.style.color = muted ? '#e5483e' : '';
      muteBtn.style.borderColor = muted ? '#e5483e' : '';
      soundSw.checked = !muted;
    };
    const setSound = (on) => { sound.enabled = on; if (!on) sound.stop(); paintMute(); if (on) sound.play('notify', { force: true }); };
    paintMute();
    soundSw.addEventListener('change', (e) => setSound(e.target.checked));
    muteBtn.addEventListener('click', () => setSound(!sound.enabled));
    $('[data-sound-test]', root).addEventListener('click', () => {
      if (!sound.enabled) { toast('Sound is muted — tap Unmute to hear it', 'info'); return; }
      sound.play('notify', { force: true });
    });

    $('[data-notif]', root).addEventListener('change', async (e) => {
      const stateEl = $('[data-notif-state]', root);
      if (e.target.checked) {
        const r = await notifications.enable();
        if (!r.ok) { e.target.checked = false; toast(r.reason, 'warning', 4500); stateEl.textContent = 'Off'; return; }
        stateEl.textContent = notifications.pushReady ? 'On' : 'On · push server not connected yet';
        toast('Notifications enabled on this device', 'success');
      } else {
        notifications.disable();
        stateEl.textContent = 'Off';
      }
    });

    const renderInstall = () => {
      const el = $('[data-install-row]', root);
      if (!el) return;
      if (isKiosk()) { el.innerHTML = ''; return; } // already a kiosk - nothing to install
      const desc = pwa.isStandalone ? 'Installed — running as an app'
        : pwa.installAvailable ? (pwa.isIOS ? 'Add to Home Screen from Safari' : 'Install on this device (Android / Windows)')
          : 'Use Chrome or Edge to install';
      el.innerHTML = row({ ic: 'install', tone: 'green', label: 'Install App', desc, act: 'install', chevron: !pwa.isStandalone });
      if (pwa.isStandalone) el.querySelector('button').disabled = true;
    };
    renderInstall();
    offInstall = pwa.onChange(renderInstall);

    if (/[?&]edit=freq/.test(location.hash)) {
      history.replaceState(null, '', '#/profile');
      editFrequencies();
    }
  },

  destroy() { offInstall?.(); offEditKeys?.(); offEditKeys = null; },
};
