import { DataService } from '../services/dataService.js';
import { confirmDialog, field, toast } from './components.js';
import { esc, toISODate } from '../core/format.js';
import { icon } from './icons.js';

export function oeeInputHTML({ idealTph, date, minDate = date, maxDate = date }) {
  const today = toISODate(new Date());
  const currentRate = Number.isFinite(idealTph) && idealTph > 0
    ? `Current rate: ${idealTph} t/h`
    : 'Required to calculate Performance';

  return `
    <details class="demo oee-input">
      <summary>Add missing OEE data</summary>
      <div class="demo-body">
        <p class="form-note">Enter one measured production increment, not a running total. Leave good tonnes blank if quality was not inspected. ${esc(currentRate)}.</p>
        <form data-oee-form novalidate>
          <div class="form-grid">
            ${field({
              name: 'production_date',
              label: 'Measurement date',
              type: 'date',
              value: date,
              attrs: `min="${minDate}" max="${maxDate || today}"`,
            })}
            ${field({
              name: 'total_tonnes',
              label: 'Measured production',
              type: 'number',
              suffix: 't',
              attrs: 'min="0" max="1000" step="0.001" inputmode="decimal"',
            })}
            ${field({
              name: 'good_tonnes',
              label: 'Inspected good production (optional)',
              type: 'number',
              suffix: 't',
              attrs: 'min="0" step="0.001" inputmode="decimal"',
              hint: 'Use only actual quality inspection results.',
            })}
            ${field({
              name: 'ideal_tph',
              label: 'Plant-approved ideal rate (optional)',
              type: 'number',
              suffix: 't/h',
              attrs: 'min="0" step="0.001" inputmode="decimal"',
            })}
          </div>
          <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
            <button class="btn btn-ghost btn-sm" type="submit">Save measured values</button>
            <button class="btn btn-danger btn-sm" type="button" data-oee-reset>${icon('refresh', { size: 15 })}Reset Values</button>
            <span class="form-note" data-oee-error role="alert"></span>
          </div>
        </form>
      </div>
    </details>`;
}

export function bindOeeInput(container, onSaved) {
  const form = container.querySelector('[data-oee-form]');
  if (!form) return;

  form.querySelector('[data-oee-reset]').addEventListener('click', async (event) => {
    const reset = event.currentTarget;
    if (reset.disabled) return;
    const dateInput = form.elements.namedItem('production_date');
    const productionDate = dateInput.value;
    if (!productionDate || !dateInput.reportValidity()) return;

    reset.disabled = true;
    const confirmed = await confirmDialog({
      title: 'Reset OEE values?',
      message: `Remove manually entered production and quality measurements for ${productionDate}, and restore the ideal rate to its configured default? Machine data and other production records will be preserved.`,
      confirmLabel: 'Reset values',
      danger: true,
    });
    if (!confirmed) {
      reset.disabled = false;
      return;
    }

    form.querySelector('[type="submit"]').disabled = true;
    const error = form.querySelector('[data-oee-error]');
    const draft = Object.fromEntries(new FormData(form).entries());
    error.textContent = '';
    try {
      await DataService.resetOeeInputs({ production_date: productionDate });
      form.reset();
      form.elements.namedItem('production_date').value = toISODate(new Date());
      toast('OEE values reset. Machine history was preserved.', 'success');
      try {
        await onSaved();
        const refreshedForm = container.querySelector('[data-oee-form]');
        if (refreshedForm) {
          refreshedForm.elements.namedItem('production_date').value = toISODate(new Date());
        }
      } catch (refreshError) {
        console.error('OEE reset succeeded but refresh failed:', refreshError);
        toast('Reset completed, but the display could not refresh. Reload the page.', 'warning');
      }
    } catch (resetError) {
      const message = resetError.message || 'Could not reset OEE values.';
      try {
        await onSaved();
        const refreshedForm = container.querySelector('[data-oee-form]');
        if (refreshedForm) {
          for (const [name, value] of Object.entries(draft)) {
            const input = refreshedForm.elements.namedItem(name);
            if (input) input.value = value;
          }
          refreshedForm.querySelector('[data-oee-error]').textContent = message;
        }
      } catch (refreshError) {
        console.error('Could not refresh OEE data after reset error:', refreshError);
        error.textContent = message;
      }
      toast(message, 'error');
    } finally {
      if (reset.isConnected) reset.disabled = false;
      const currentSubmit = container.querySelector('[data-oee-form] [type="submit"]');
      if (currentSubmit) currentSubmit.disabled = false;
    }
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const error = form.querySelector('[data-oee-error]');
    const submit = form.querySelector('[type="submit"]');
    const values = new FormData(form);
    const total = String(values.get('total_tonnes') || '').trim();
    const good = String(values.get('good_tonnes') || '').trim();
    const rate = String(values.get('ideal_tph') || '').trim();
    error.textContent = '';

    if (!total && !rate) {
      error.textContent = 'Enter measured production or the approved ideal rate.';
      return;
    }
    if (!total && good) {
      error.textContent = 'Enter total production before good production.';
      return;
    }
    if (total && good && Number(good) > Number(total)) {
      error.textContent = 'Good production cannot exceed total production.';
      return;
    }
    if (!form.reportValidity()) return;

    const body = {};
    if (total) {
      body.total_tonnes = Number(total);
      body.production_date = values.get('production_date');
    }
    if (good) body.good_tonnes = Number(good);
    if (rate) body.ideal_tph = Number(rate);

    submit.disabled = true;
    try {
      await DataService.saveOeeInputs(body);
      toast('Measured OEE inputs saved.', 'success');
      await onSaved();
    } catch (saveError) {
      error.textContent = saveError.message || 'Could not save OEE inputs.';
      toast(error.textContent, 'error');
    } finally {
      if (submit.isConnected) submit.disabled = false;
    }
  });
}
