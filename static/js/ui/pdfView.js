/** In-app PDF viewer (pdf.js, bundled in /vendor/pdfjs) - keeps the operator inside the app:
 *  no browser PDF toolbar, no Save / Print windows. */

let lib = null;
async function load() {
  if (lib) return lib;
  lib = await import('/vendor/pdfjs/pdf.min.js');
  lib.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.js';
  return lib;
}

/** Draws every page of the PDF at `url` into `host`. Returns { zoom(delta), destroy() }. */
export async function showPdf(host, url) {
  host.innerHTML = '<p class="subtle" style="padding:18px;text-align:center">Loading…</p>';
  let doc = null; let scale = 1; let dead = false; let drawing = 0;
  const pdfjs = await load();
  const buf = await (await fetch(url)).arrayBuffer();
  doc = await pdfjs.getDocument({ data: buf }).promise;

  const draw = async () => {
    const token = ++drawing;
    const box = document.createElement('div');
    box.style.cssText = 'display:flex;flex-direction:column;align-items:center;gap:12px;padding:6px';
    const width = Math.max(280, host.clientWidth - 24);
    for (let n = 1; n <= doc.numPages; n += 1) {
      if (dead || token !== drawing) return;
      const page = await doc.getPage(n);
      const base = page.getViewport({ scale: 1 });
      const vp = page.getViewport({ scale: (width / base.width) * scale });
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const c = document.createElement('canvas');
      c.width = Math.floor(vp.width * dpr); c.height = Math.floor(vp.height * dpr);
      c.style.cssText = `width:${Math.floor(vp.width)}px;height:${Math.floor(vp.height)}px;background:#fff;box-shadow:0 1px 6px rgba(0,0,0,.25);border-radius:4px;flex:none`;
      box.appendChild(c);
      if (n === 1) host.replaceChildren(box);
      await page.render({ canvasContext: c.getContext('2d'), viewport: vp, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null }).promise;
    }
  };
  await draw();
  return {
    zoom(delta) { scale = Math.min(3, Math.max(0.6, scale + delta)); return draw(); },
    destroy() { dead = true; try { doc?.destroy(); } catch { /* ignore */ } },
  };
}
