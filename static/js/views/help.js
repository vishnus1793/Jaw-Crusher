/** Help & Support (opened from Profile). */

import { settings } from '../core/settings.js';
import { icon } from '../ui/icons.js';
import { esc } from '../core/format.js';
import { APP } from '../config.js';
import { modal, toast } from '../ui/components.js';

const showNumber = (title, num, hint) => modal({
  title, size: 'sm',
  body: `<div style="text-align:center;padding:8px 0"><div style="font-size:30px;font-weight:800;letter-spacing:.02em;word-break:break-all">${esc(num)}</div><p class="subtle" style="margin-top:10px">${esc(hint)}</p></div>`,
  footer: '<button type="button" class="btn btn-ghost" data-close>Close</button><button type="button" class="btn btn-primary" data-copy>Copy number</button>',
  onMount(el, close) {
    el.querySelector('[data-close]').onclick = close;
    el.querySelector('[data-copy]').onclick = async () => { try { await navigator.clipboard.writeText(num); toast('Number copied', 'success'); } catch { toast('Copy is not available here', 'info'); } };
  },
});

const writeToSupport = (to, company) => modal({
  title: 'Message support', size: 'md',
  body: `<form novalidate data-f class="stack-y"><p class="subtle">Sent from this PC to ${esc(to)}</p><label class="field"><span class="field-label">Your message</span><textarea name="m" rows="5" maxlength="2000" placeholder="Describe the problem…" style="width:100%"></textarea></label><div data-err role="alert" style="color:#e5483e;font-weight:600;min-height:18px"></div></form>`,
  footer: '<button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" data-send>Send</button>',
  onMount(el, close) {
    const err = el.querySelector('[data-err]'); const btn = el.querySelector('[data-send]');
    el.querySelector('[data-close]').onclick = close;
    btn.onclick = async () => {
      const m = el.querySelector('textarea').value.trim();
      if (!m) { err.textContent = 'Type your message first'; return; }
      btn.disabled = true; btn.textContent = 'Sending…'; err.textContent = '';
      try {
        const r = await fetch('/api/v1/support/message', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: m, to, company }) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
        toast('Message sent to support', 'success'); close();
      } catch (e) { err.textContent = `${e.message}. You can also write to ${to} from another device.`; btn.disabled = false; btn.textContent = 'Send'; }
    };
  },
});

export default {
  id: 'help',
  head: () => ({ title: 'Help & Support', subtitle: 'We are here to help', back: '#/profile' }),

  render(root) {
    const s = settings.all;
    const phone = s.supportPhone.replace(/\D/g, '');
    const intl = `${s.supportCountryCode}${phone}`;
    root.innerHTML = `
      <div style="max-width:620px;margin:0 auto" class="stack-y">
        <div class="support-hero">
          <div class="icon-tile soft-blue">${icon('help', { size: 32 })}</div>
          <h2 style="font-size:20px">Need help?</h2>
          <p class="muted" style="font-size:14px">Contact support for the Crusher Monitor system.</p>
        </div>
        <button type="button" class="support-btn" data-wa style="width:100%;text-align:left">
          <span class="icon-tile wa">${icon('whatsapp', { size: 24 })}</span>
          <span class="grow"><strong>WhatsApp Support</strong><span>${esc(phone)}</span></span>${icon('chevron', { size: 18 })}
        </button>
        <button type="button" class="support-btn" data-call style="width:100%;text-align:left">
          <span class="icon-tile call">${icon('phone', { size: 22 })}</span>
          <span class="grow"><strong>Call Support</strong><span>${esc(phone)}</span></span>${icon('chevron', { size: 18 })}
        </button>
        <button type="button" class="support-btn" data-mail style="width:100%;text-align:left">
          <span class="icon-tile mail">${icon('mail', { size: 22 })}</span>
          <span class="grow"><strong>Email Support</strong><span>${esc(s.supportEmail)}</span></span>${icon('chevron', { size: 18 })}
        </button>
        ${s.supportEmail === 'support@example.com' ? `<p class="form-note" style="text-align:center">The support email is a placeholder. Set the real address in Profile › Support contact.</p>` : ''}
        <section class="card">
          <div class="card-title" style="margin-bottom:10px">${icon('clock', { size: 16 })}Quick guide</div>
          <div class="kv"><span>Manual feeder speed</span><strong>Only when AI shows EMPTY</strong></div>
          <div class="kv"><span>Manual range</span><strong>${s.manualMin}–${s.manualMax} Hz</strong></div>
          <div class="kv"><span>Reports</span><strong>Analytics › Download Report</strong></div>
          <div class="kv"><span>App version</span><strong>${APP.version}</strong></div>
        </section>
      </div>`;
    const full = `+${intl}`;
    root.querySelector('[data-wa]').onclick = () => showNumber('WhatsApp Support', full, 'Send a WhatsApp message to this number from your phone.');
    root.querySelector('[data-call]').onclick = () => showNumber('Call Support', full, 'Call this number from your phone.');
    root.querySelector('[data-mail]').onclick = () => writeToSupport(s.supportEmail, s.companyName);
  },
};
