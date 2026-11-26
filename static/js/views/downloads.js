/** Downloaded Files: every report downloaded from Analytics is kept on the PC and listed here. */

import { icon } from '../ui/icons.js';
import { esc } from '../core/format.js';
import { $, modal, toast, confirmDialog } from '../ui/components.js';
import { requestPin } from '../ui/pinDialog.js';
import { settings } from '../core/settings.js';

const TYPE = {
  pdf: { label: 'PDF', tone: 'soft-red' },
  csv: { label: 'CSV', tone: 'soft-green' },
  xlsx: { label: 'Excel', tone: 'soft-green' },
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

/** Ask for the recipient and e-mail the saved report as an attachment. */
function emailDialog(f) {
  modal({
    title: 'Email report',
    body: `<form data-mailform novalidate class="stack-y">
        <p class="subtle" style="margin:0;word-break:break-all">${esc(f.name)} · ${fmtSize(f.size)}</p>
        <label class="field"><span class="label">To</span><input type="email" name="to" autocomplete="off" placeholder="name@example.com" value="${esc(settings.get('mailTo') || '')}"></label>
        <label class="field"><span class="label">Message (optional)</span><input type="text" name="message" autocomplete="off" placeholder="Please find the attached crusher report."></label>
        <div class="form-note" data-err role="alert" style="color:var(--red,#e5342b)"></div>
      </form>`,
    footer: '<button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" data-send>Send email</button>',
    onMount(el, close) {
      const form = el.querySelector('[data-mailform]');
      const err = el.querySelector('[data-err]');
      const btn = el.querySelector('[data-send]');
      el.querySelector('[data-close]')?.addEventListener('click', () => close?.());
      const send = async () => {
        const to = form.to.value.trim();
        if (!EMAIL_RE.test(to)) { err.textContent = 'Enter a valid e-mail address'; return; }
        err.textContent = ''; btn.disabled = true; btn.textContent = 'Sending…';
        try {
          await api(`/api/v1/files/${encodeURIComponent(f.name)}/email`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ to, message: form.message.value.trim() || undefined }),
          });
          settings.update({ mailTo: to });
          toast(`Report sent to ${to}`, 'success');
          close?.();
        } catch (e) { err.textContent = e.message; btn.disabled = false; btn.textContent = 'Send email'; }
      };
      btn.addEventListener('click', send);
      form.addEventListener('submit', (e) => { e.preventDefault(); send(); });
    },
  });
}

function preview(f) {
  if (f.type === 'xlsx') { toast('Excel files cannot be previewed here — use Email', 'info'); return; }
  modal({
    title: f.name,
    size: 'lg',
    body: f.type === 'pdf'
      ? `<iframe src="${url(f.name)}" title="${esc(f.name)}" style="width:100%;height:62vh;border:1px solid var(--border);border-radius:10px;background:#fff"></iframe>`
      : '<pre data-csv style="margin:0;max-height:62vh;overflow:auto;font:12.5px/1.5 var(--mono, monospace);white-space:pre">Loading…</pre>',
    footer: `<button type="button" class="btn btn-primary" data-mail>${icon('mail', { size: 18 })}Email this file</button>`,
    async onMount(el) {
      el.querySelector('[data-mail]')?.addEventListener('click', () => emailDialog(f));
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
            <div class="seg" data-filter style="flex:none;white-space:nowrap">${[['all', 'All'], ['pdf', 'PDF'], ['xlsx', 'Excel'], ['csv', 'CSV']].map(([k, l]) => `<button type="button" data-f="${k}" class="${filter === k ? 'on' : ''}">${l}</button>`).join('')}</div>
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
