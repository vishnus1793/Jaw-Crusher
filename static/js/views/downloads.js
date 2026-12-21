/** Downloaded Files: every report downloaded from Analytics is kept on the PC and listed here. */

import { icon } from '../ui/icons.js';
import { esc } from '../core/format.js';
import { $, modal, toast, confirmDialog } from '../ui/components.js';
import { requestPin } from '../ui/pinDialog.js';
import { settings } from '../core/settings.js';
import { showPdf } from '../ui/pdfView.js';

const TYPE = {
  pdf: { label: 'PDF', tone: 'soft-red' },
  csv: { label: 'CSV', tone: 'soft-green' },
  xlsx: { label: 'Excel', tone: 'soft-green' },
  jpg: { label: 'Photo', tone: 'soft-blue' },
};

const fmtSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const fmtWhen = (iso) => {
  const d = new Date(iso);
  return `${d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })} · ${d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', hour12: true })}`;
};
const url = (name, dl = false) => `/api/v1/files/${encodeURIComponent(name)}${dl ? '?download=1' : ''}`;

async function api(path, opts) {
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const MAIL_CSS = `<style>
.ml{display:flex;flex-direction:column;gap:14px}.ml [hidden]{display:none!important}
.ml-file{display:flex;align-items:center;gap:12px;padding:12px 14px;border-radius:14px;background:var(--surface-2,rgba(127,127,140,.1));border:1px solid var(--border,rgba(127,127,140,.25))}
.ml-file .ft{flex:none;width:42px;height:42px;border-radius:11px;display:grid;place-items:center;font-weight:800;font-size:12px;color:#fff;letter-spacing:.04em}
.ml-file .ft.pdf{background:#e5483e}.ml-file .ft.xlsx,.ml-file .ft.csv{background:#1f9d57}.ml-file .ft.jpg{background:#2f6fe4}
.ml-file b{display:block;font-size:14.5px;word-break:break-all}.ml-file span{font-size:12.5px;opacity:.7}
.ml-net{display:flex;align-items:center;gap:10px;padding:10px 14px;border-radius:12px;font-size:14px;font-weight:600}
.ml-net i{width:10px;height:10px;border-radius:50%;flex:none;background:currentColor}
.ml-net.chk{background:rgba(127,127,140,.14);color:inherit}.ml-net.chk i{animation:mlp 1s infinite alternate}
.ml-net.on{background:rgba(31,157,87,.14);color:#1f9d57}.ml-net.off{background:rgba(229,72,62,.13);color:#e5483e}
.ml-net button{margin-left:auto;border:0;background:none;color:inherit;font:inherit;text-decoration:underline;cursor:pointer;padding:4px 6px}
@keyframes mlp{from{opacity:.25}to{opacity:1}}
.ml label{display:flex;flex-direction:column;gap:6px;font-size:13px;font-weight:600;opacity:.95}
.ml-in{display:flex;align-items:center;gap:10px;padding:0 14px;min-height:50px;border-radius:12px;border:1.5px solid var(--border,rgba(127,127,140,.35));background:var(--surface,transparent)}
.ml-in:focus-within{border-color:var(--primary,#ff9a1f);box-shadow:0 0 0 3px rgba(255,154,31,.18)}
.ml-in svg{flex:none;opacity:.6}.ml-in input{flex:1;min-width:0;border:0;outline:0;background:transparent;color:inherit;font:inherit;font-size:16px;padding:12px 0}
.ml-chips{display:flex;gap:8px;flex-wrap:wrap}.ml-chips button{border:1px solid var(--border,rgba(127,127,140,.35));background:transparent;color:inherit;border-radius:99px;padding:7px 14px;font:inherit;font-size:13px;cursor:pointer}
.ml-chips{align-items:center}.ml-chips .ml-chip{display:inline-flex;align-items:center;border:1px solid var(--border,rgba(127,127,140,.35));border-radius:99px;overflow:hidden}
.ml-chips .ml-chip button{border:0;border-radius:0;padding:7px 10px 7px 14px}.ml-chips .ml-chip button.x{padding:7px 12px 7px 6px;opacity:.6;font-size:15px;line-height:1}
.ml-chips .ml-clear{border-color:transparent;color:#e5483e;text-decoration:underline;padding:7px 8px}
.ml-set{display:flex;flex-direction:column;gap:10px;padding:12px;border-radius:14px;border:1px dashed var(--border,rgba(127,127,140,.45))}
.ml-set select{min-height:46px;border-radius:12px;border:1.5px solid var(--border,rgba(127,127,140,.35));background:var(--surface,transparent);color:inherit;font:inherit;font-size:15px;padding:0 10px}
.ml-set small{opacity:.7;font-weight:400;line-height:1.4}.ml-row2{display:flex;gap:8px}.ml-row2>*{flex:1;min-width:0}
.ml-err{min-height:18px;font-size:13px;color:#e5483e;font-weight:600}
.ml-done{display:flex;flex-direction:column;align-items:center;gap:10px;padding:18px 0;text-align:center}
.ml-done .ck{width:64px;height:64px;border-radius:50%;background:rgba(31,157,87,.15);color:#1f9d57;display:grid;place-items:center}
</style>`;
const getRecent = () => { try { return JSON.parse(localStorage.getItem('cm.mailRecent') || '[]'); } catch { return []; } };
const setRecent = (l) => { try { localStorage.setItem('cm.mailRecent', JSON.stringify(l)); } catch { /* ignore */ } };
const addRecent = (a) => { try { localStorage.setItem('cm.mailRecent', JSON.stringify([a, ...getRecent().filter((x) => x !== a)].slice(0, 4))); } catch { /* ignore */ } };

/** Ask for the recipient and e-mail the saved report as an attachment (checks the internet first). */
function emailDialog(f) {
  modal({
    title: 'Email report',
    body: `${MAIL_CSS}<form data-mailform novalidate class="ml">
        <div class="ml-file"><span class="ft ${f.type}" style="color:#fff;opacity:1">${f.type === 'xlsx' ? 'XLS' : f.type === 'jpg' ? 'JPG' : f.type.toUpperCase()}</span><div><b>${esc(f.name)}</b><span>${fmtSize(f.size)} · attached to the email</span></div></div>
        <div class="ml-net chk" data-net><i></i><span data-net-text>Checking internet connection…</span></div>
        <div class="ml-net chk" data-mailnet hidden><i></i><span data-mailnet-text></span></div>
        <div class="ml-set" data-setup hidden>
          <label>Mail provider
            <select name="prov"><option value="gmail">Gmail</option><option value="outlook">Outlook / Hotmail / Office 365</option><option value="zoho">Zoho Mail</option><option value="other">Other (enter server)</option></select>
          </label>
          <label>Sender e-mail address
            <span class="ml-in"><input type="email" name="suser" autocomplete="off" placeholder="company@gmail.com"></span>
          </label>
          <label>Password <span style="font-weight:400;opacity:.65" data-pwhint>(Gmail: App Password)</span>
            <span class="ml-in"><input type="password" name="spass" autocomplete="new-password" placeholder="16-letter app password"></span>
          </label>
          <div class="ml-row2" data-server hidden>
            <label>Mail server<span class="ml-in"><input type="text" name="shost" autocomplete="off" placeholder="smtp.example.com"></span></label>
            <label>Port<span class="ml-in"><input type="text" name="sport" inputmode="numeric" value="587"></span></label>
          </div>
          <small data-gmailhelp>Gmail needs an App Password: Google Account → Security → 2-Step Verification → App passwords. Spaces are fine.</small>
          <div class="ml-err" data-seterr role="alert"></div>
          <div style="display:flex;gap:8px"><button type="button" class="btn btn-ghost" data-setcancel>Cancel</button><button type="button" class="btn btn-primary" data-setsave style="flex:1">Save &amp; test</button></div>
        </div>
        <label>Send to
          <span class="ml-in">${icon('mail', { size: 18 })}<input type="email" name="to" inputmode="email" autocomplete="off" placeholder="name@example.com" value="${esc(settings.get('mailTo') || '')}"></span>
        </label>
        <div class="ml-chips" data-chips></div>
        <label>Message <span style="font-weight:400;opacity:.65">(optional)</span>
          <span class="ml-in"><input type="text" name="message" autocomplete="off" placeholder="Please find the attached crusher report."></span>
        </label>
        <div class="ml-err" data-err role="alert"></div>
      </form>`,
    footer: '<button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" data-send disabled>Send email</button>',
    onMount(el, close) {
      const form = el.querySelector('[data-mailform]');
      const err = el.querySelector('[data-err]');
      const btn = el.querySelector('[data-send]');
      const net = el.querySelector('[data-net]');
      const netText = el.querySelector('[data-net-text]');
      let online = false;
      const mailnet = el.querySelector('[data-mailnet]');
      const mailText = el.querySelector('[data-mailnet-text]');
      const setup = el.querySelector('[data-setup]');
      const setErr = el.querySelector('[data-seterr]');
      const setNet = (cls, text, retry) => {
        net.className = `ml-net ${cls}`;
        netText.textContent = text;
        net.querySelector('button')?.remove();
        if (retry) { const r = document.createElement('button'); r.type = 'button'; r.textContent = 'Check again'; r.addEventListener('click', check); net.appendChild(r); }
      };
      const setMail = (cls, text, label, fn) => {
        mailnet.hidden = false; mailnet.className = `ml-net ${cls}`; mailText.textContent = text;
        mailnet.querySelector('button')?.remove();
        if (label) { const r = document.createElement('button'); r.type = 'button'; r.textContent = label; r.addEventListener('click', fn); mailnet.appendChild(r); }
      };
      const openSetup = () => { setup.hidden = false; setErr.textContent = ''; form.suser.focus(); };
      const check = async () => {
        setNet('chk', 'Checking internet connection…');
        mailnet.hidden = true; btn.disabled = true; online = false;
        try {
          const d = await api('/api/v1/internet');
          if (!d.online) { setNet('off', 'No internet connection — connect the PC and try again', true); return; }
          setNet('on', 'Internet connected');
          if (!d.configured) { setMail('off', 'Email sender is not set up on this PC', 'Set up email', openSetup); return; }
          if (!d.smtp) { setMail('off', `Cannot reach the mail server (${d.host}) — check the server name / port`, 'Change', openSetup); return; }
          online = true; btn.disabled = false;
          setMail('on', `Ready — sending from ${d.user}`, 'Change', openSetup);
        } catch (e) {
          if (/404/.test(e.message)) setNet('off', 'Backend is outdated (no internet-check route). Copy the new main.py and restart the PC.', true);
          else setNet('off', 'Cannot reach the crusher backend — restart the PC if this continues', true);
        }
      };
      const PROV = { gmail: ['smtp.gmail.com', 587], outlook: ['smtp-mail.outlook.com', 587], zoho: ['smtp.zoho.in', 587] };
      const onProv = () => {
        const o = form.prov.value === 'other';
        el.querySelector('[data-server]').hidden = !o;
        el.querySelector('[data-gmailhelp]').hidden = form.prov.value !== 'gmail';
        el.querySelector('[data-pwhint]').textContent = form.prov.value === 'gmail' ? '(Gmail: App Password)' : '';
      };
      form.prov.addEventListener('change', onProv); onProv();
      el.querySelector('[data-setcancel]').addEventListener('click', () => { setup.hidden = true; });
      el.querySelector('[data-setsave]').addEventListener('click', async (ev) => {
        const b = ev.currentTarget; const user = form.suser.value.trim(); const pw = form.spass.value;
        let host; let port;
        if (form.prov.value === 'other') { host = form.shost.value.trim(); port = parseInt(form.sport.value, 10) || 587; } else [host, port] = PROV[form.prov.value];
        if (!EMAIL_RE.test(user)) { setErr.textContent = 'Enter the sender e-mail address'; return; }
        if (!pw) { setErr.textContent = 'Enter the password'; return; }
        if (!host) { setErr.textContent = 'Enter the mail server'; return; }
        setErr.textContent = ''; b.disabled = true; b.textContent = 'Testing login…';
        try {
          await api('/api/v1/email/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ host, port, user, password: pw }) });
          form.spass.value = ''; setup.hidden = true; toast('Email sender saved', 'success'); check();
        } catch (e) { setErr.textContent = e.message; } finally { b.disabled = false; b.textContent = 'Save & test'; }
      });
      check();
      const chips = el.querySelector('[data-chips]');
      const drawChips = () => {
        const list = [...new Set([settings.get('mailTo'), ...getRecent()].filter(Boolean))].slice(0, 4);
        chips.hidden = !list.length;
        chips.innerHTML = list.map((r) => `<span class="ml-chip"><button type="button" data-r="${esc(r)}">${esc(r)}</button><button type="button" class="x" data-del="${esc(r)}" aria-label="Remove ${esc(r)}">✕</button></span>`).join('')
          + (list.length ? '<button type="button" class="ml-clear" data-clear>Clear history</button>' : '');
      };
      drawChips();
      chips.addEventListener('click', (e) => {
        const c = e.target.closest('[data-r]'); const d = e.target.closest('[data-del]');
        if (c) { form.to.value = c.dataset.r; err.textContent = ''; return; }
        if (d) { const a = d.dataset.del; setRecent(getRecent().filter((x) => x !== a)); if (settings.get('mailTo') === a) settings.update({ mailTo: '' }); drawChips(); return; }
        if (e.target.closest('[data-clear]')) { setRecent([]); settings.update({ mailTo: '' }); form.to.value = ''; drawChips(); toast('E-mail history cleared', 'success'); }
      });
      el.querySelector('[data-close]')?.addEventListener('click', () => close?.());
      const send = async () => {
        const to = form.to.value.trim();
        if (!EMAIL_RE.test(to)) { err.textContent = 'Enter a valid e-mail address'; return; }
        if (!online) { err.textContent = 'No internet connection — press "Check again"'; return; }
        err.textContent = ''; btn.disabled = true; btn.textContent = 'Sending…';
        try {
          await api(`/api/v1/files/${encodeURIComponent(f.name)}/email`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ to, message: form.message.value.trim() || undefined }),
          });
          settings.update({ mailTo: to }); addRecent(to);
          form.outerHTML = `<div class="ml-done"><div class="ck">${icon('check', { size: 34 })}</div><b style="font-size:18px">Email sent</b><span style="opacity:.75;word-break:break-all">${esc(f.name)}<br>sent to ${esc(to)}</span></div>`;
          btn.remove(); el.querySelector('[data-close].btn')?.replaceChildren('Close');
          toast(`Report sent to ${to}`, 'success');
        } catch (e) { err.textContent = e.message; btn.disabled = false; btn.textContent = 'Send email'; check(); }
      };
      btn.addEventListener('click', send);
      form.addEventListener('submit', (e) => { e.preventDefault(); send(); });
    },
  });
}

function preview(f) {
  if (f.type === 'xlsx') { toast('Excel files cannot be previewed here — use Email', 'info'); return; }
  let viewer = null;
  const body = f.type === 'pdf'
    ? '<div data-pdf style="height:62vh;overflow:auto;background:#6b7280;border-radius:10px;padding:6px"></div>'
    : f.type === 'jpg'
      ? `<img src="${url(f.name)}" alt="${esc(f.name)}" draggable="false" style="display:block;max-width:100%;max-height:62vh;margin:0 auto;border-radius:10px">`
      : '<pre data-csv style="margin:0;max-height:62vh;overflow:auto;font:12.5px/1.5 var(--mono, monospace);white-space:pre">Loading…</pre>';
  modal({
    title: f.name,
    size: 'lg',
    body,
    footer: `${f.type === 'pdf' ? '<button type="button" class="btn btn-ghost" data-zo aria-label="Zoom out">−</button><button type="button" class="btn btn-ghost" data-zi aria-label="Zoom in">+</button>' : ''}<button type="button" class="btn btn-primary" data-mail>${icon('mail', { size: 18 })}Email this file</button>`,
    onClose: () => viewer?.destroy(),
    async onMount(el) {
      el.querySelector('[data-mail]')?.addEventListener('click', () => emailDialog(f));
      if (f.type === 'pdf') {
        const host = el.querySelector('[data-pdf]');
        try {
          viewer = await showPdf(host, url(f.name));
          el.querySelector('[data-zi]')?.addEventListener('click', () => viewer.zoom(0.25));
          el.querySelector('[data-zo]')?.addEventListener('click', () => viewer.zoom(-0.25));
        } catch (e) { host.innerHTML = `<p style="padding:18px;color:#fff">Could not show this PDF (${esc(e.message || 'error')}). Use Email to send it.</p>`; }
        return;
      }
      if (f.type !== 'csv') return;
      try {
        const txt = await (await fetch(url(f.name))).text();
        const lines = txt.replace(/^﻿/, '').split(/\r?\n/);
        $('[data-csv]', el).textContent = lines.slice(0, 400).join('\n') + (lines.length > 400 ? `\n… (${lines.length - 400} more lines — email the file to see everything)` : '');
      } catch { $('[data-csv]', el).textContent = 'Could not load the file.'; }
    },
  });
}

export default {
  id: 'downloads',
  head: () => ({ title: 'Downloaded Files', subtitle: 'Reports saved from Analytics', back: '#/analytics' }),

  async render(root) {
    root.innerHTML = '<div class="stack-y" data-wrap><section class="card subtle">Loading…</section></div>';
    const wrap = $('[data-wrap]', root);
    let files = [];
    let folder = '';
    let filter = 'all';
    let q = '';

    const draw = () => {
      const shown = files.filter((f) => (filter === 'all' || f.type === filter) && f.name.toLowerCase().includes(q.toLowerCase()));
      wrap.innerHTML = `
        <section class="card">
          <div class="card-head"><div class="card-title">${icon('file', { size: 16 })}Saved reports</div><span class="subtle" style="font-size:12px">${files.length} file${files.length === 1 ? '' : 's'}</span></div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px">
            <input type="search" data-q placeholder="Search file name" value="${esc(q)}" aria-label="Search files" style="flex:1;min-width:180px">
            <div class="seg" data-filter style="flex:none;white-space:nowrap">${[['all', 'All'], ['pdf', 'PDF'], ['xlsx', 'Excel'], ['csv', 'CSV'], ['jpg', 'Photos']].map(([k, l]) => `<button type="button" data-f="${k}" class="${filter === k ? 'on' : ''}">${l}</button>`).join('')}</div>
          </div>
          ${shown.length ? `<div class="list">${shown.map((f, i) => `
            <div class="list-row" data-i="${files.indexOf(f)}">
              <span class="icon-tile ${TYPE[f.type].tone}">${icon('file', { size: 18 })}</span>
              <span class="grow"><span class="label" style="word-break:break-all">${esc(f.name)}</span><span class="desc" style="display:block">${TYPE[f.type].label} · ${fmtSize(f.size)} · ${fmtWhen(f.modified)}</span></span>
              <span style="display:flex;gap:6px">
                ${f.type === 'xlsx' ? '' : `<button class="btn btn-ghost btn-sm" data-act="view">View</button>`}
                <button class="btn btn-ghost btn-sm" data-act="mail">${icon('mail', { size: 16 })}Email</button>
                <button class="icon-btn" data-act="del" aria-label="Delete ${esc(f.name)}">${icon('x', { size: 18 })}</button>
              </span>
            </div>`).join('')}</div>`
          : `<p class="subtle" style="padding:18px 4px">${files.length ? 'No files match.' : 'No reports downloaded yet. Open Analytics → Download Report; every report you create is kept here, ready to email.'}</p>`}
          ${folder ? `<p class="form-note" style="margin-top:12px">Stored on this PC in: ${esc(folder)}</p>` : ''}
        </section>`;
      const search = $('[data-q]', wrap);
      search.addEventListener('input', () => { q = search.value; const pos = search.selectionStart; draw(); const n = $('[data-q]', wrap); n.focus(); try { n.setSelectionRange(pos, pos); } catch { /* ignore */ } });
      $('[data-filter]', wrap).addEventListener('click', (e) => { const b = e.target.closest('[data-f]'); if (b) { filter = b.dataset.f; draw(); } });
      wrap.querySelectorAll('.list-row').forEach((row) => {
        const f = files[Number(row.dataset.i)];
        row.querySelector('[data-act=view]')?.addEventListener('click', () => preview(f));
        row.querySelector('[data-act=mail]')?.addEventListener('click', () => emailDialog(f));
        row.querySelector('[data-act=del]').addEventListener('click', async () => {
          if (!(await requestPin({ title: 'Delete file', message: `Enter PIN to delete ${f.name}`, context: 'Delete report file' }))) return;
          if (!(await confirmDialog({ title: 'Delete this file?', message: f.name, confirmLabel: 'Delete', danger: true }))) return;
          try { await api(url(f.name), { method: 'DELETE' }); toast('File deleted', 'success'); load(); }
          catch (err) { toast(`Could not delete: ${err.message}`, 'error'); }
        });
      });
    };

    const load = async () => {
      try {
        const d = await api('/api/v1/files');
        files = d.files || []; folder = d.folder || '';
        draw();
      } catch (e) {
        wrap.innerHTML = `<section class="card subtle">Could not load the file list (${esc(e.message)}). Is the backend running the latest main.py?</section>`;
      }
    };
    this._on = () => load();
    document.addEventListener('cm:files', this._on);
    load();
  },

  destroy() { if (this._on) document.removeEventListener('cm:files', this._on); },
};
