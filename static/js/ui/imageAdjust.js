/** Image adjuster: drag to move, slider / mouse wheel to zoom, "Fit" to show the whole picture.
 *  Resolves with a square PNG data URL (what you see in the circle), or null when cancelled. */

import { modal, $ } from './components.js';

const PREVIEW = 260;   // preview box in CSS px

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('Could not open this image'));
    img.src = src;
  });
}

export async function adjustImage(src, { title = 'Adjust photo', size = 320 } = {}) {
  const img = await loadImage(src);
  const iw = img.naturalWidth || 1;
  const ih = img.naturalHeight || 1;
  const cover = PREVIEW / Math.min(iw, ih);   // scale at which the picture just fills the circle
  const fit = PREVIEW / Math.max(iw, ih);     // scale at which the whole picture is visible
  let zoom = 1;                                // 1 = fills the circle
  let ox = 0;                                  // picture centre offset from the middle, in preview px
  let oy = 0;
  let white = false;

  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };

    modal({
      title,
      size: 'sm',
      body: `<div class="adj">
        <div class="adj-stage" data-stage style="width:${PREVIEW}px;height:${PREVIEW}px"><canvas data-cv width="${PREVIEW}" height="${PREVIEW}"></canvas><i class="adj-ring"></i></div>
        <p class="adj-hint">Drag the picture to move it</p>
        <label class="adj-zoom"><span>Zoom</span><input type="range" min="30" max="400" value="100" data-zoom aria-label="Zoom"></label>
        <div class="adj-row">
          <button type="button" class="btn btn-ghost btn-sm" data-fit>Fit whole picture</button>
          <button type="button" class="btn btn-ghost btn-sm" data-fill>Fill circle</button>
          <label class="adj-white"><input type="checkbox" data-white> White background</label>
        </div>
      </div>`,
      footer: '<button class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary" data-apply>Apply</button>',
      onClose: () => finish(null),
      onMount(el, close) {
        const cv = $('[data-cv]', el);
        const ctx = cv.getContext('2d');
        const slider = $('[data-zoom]', el);

        const clamp = () => {                 // keep part of the picture inside the circle
          const lim = PREVIEW / 2;
          ox = Math.max(-lim, Math.min(lim, ox));
          oy = Math.max(-lim, Math.min(lim, oy));
        };
        const draw = (c, S) => {              // S = output size in px (preview or final)
          const k = S / PREVIEW;
          c.clearRect(0, 0, S, S);
          if (white) { c.fillStyle = '#fff'; c.fillRect(0, 0, S, S); }
          const sc = cover * zoom * k;
          const w = iw * sc;
          const h = ih * sc;
          c.imageSmoothingQuality = 'high';
          c.drawImage(img, S / 2 + ox * k - w / 2, S / 2 + oy * k - h / 2, w, h);
        };
        const paint = () => { clamp(); draw(ctx, PREVIEW); };
        const setZoom = (z) => {
          zoom = Math.max(0.3, Math.min(4, z));
          slider.value = String(Math.round(zoom * 100));
          paint();
        };

        let drag = null;
        cv.style.touchAction = 'none';
        cv.addEventListener('pointerdown', (e) => {
          cv.setPointerCapture(e.pointerId);
          drag = { x: e.clientX, y: e.clientY, ox, oy };
        });
        cv.addEventListener('pointermove', (e) => {
          if (!drag) return;
          ox = drag.ox + (e.clientX - drag.x);
          oy = drag.oy + (e.clientY - drag.y);
          paint();
        });
        const end = () => { drag = null; };
        cv.addEventListener('pointerup', end);
        cv.addEventListener('pointercancel', end);
        cv.addEventListener('wheel', (e) => { e.preventDefault(); setZoom(zoom * (e.deltaY < 0 ? 1.08 : 1 / 1.08)); }, { passive: false });

        slider.addEventListener('input', () => setZoom(Number(slider.value) / 100));
        $('[data-fit]', el).onclick = () => { ox = 0; oy = 0; setZoom(fit / cover); };
        $('[data-fill]', el).onclick = () => { ox = 0; oy = 0; setZoom(1); };
        $('[data-white]', el).addEventListener('change', (e) => { white = e.target.checked; paint(); });

        $('[data-cancel]', el).onclick = close;
        $('[data-apply]', el).onclick = () => {
          const out = document.createElement('canvas');
          out.width = size;
          out.height = size;
          draw(out.getContext('2d'), size);
          finish(out.toDataURL('image/png'));
          close();
        };
        paint();
      },
    });
  });
}
