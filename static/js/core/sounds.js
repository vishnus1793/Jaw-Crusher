/** Plant sounds: unique steel-bell notification and fault alert (tuned 0.8-4 kHz to cut through crusher noise). */

const FILES = { notify: '/assets/sounds/notify.wav', alert: '/assets/sounds/alert.wav', boot: '/assets/sounds/boot.wav' };
const cache = {};
let lastAt = 0;

export const sound = {
  get enabled() { try { return localStorage.getItem('cm.sound') !== 'off'; } catch { return true; } },
  set enabled(v) { try { localStorage.setItem('cm.sound', v ? 'on' : 'off'); } catch { /* ignore */ } },

  /** name: 'notify' | 'alert' | 'boot'. force = play even if sounds are switched off (Test button). */
  play(name, { force = false } = {}) {
    if (!force && !this.enabled) return;
    const now = Date.now();
    if (!force && now - lastAt < 1500) return; // avoid a burst of overlapping alarms
    lastAt = now;
    try {
      const a = cache[name] || (cache[name] = new Audio(FILES[name]));
      a.currentTime = 0;
      a.volume = 1;
      a.play().catch(() => { /* blocked until first tap - ignored */ });
    } catch { /* no audio device */ }
  },
};
