// One monitor lane: a scrolling amplitude envelope of a real audio level.
// push() takes the RMS (0..1) that the audio graph measured; nothing here makes
// up a signal. When there are no samples the canvas stays clear and the CSS
// baseline shows through as the "no signal" line.

const WINDOW_MS = 8000;
const REDUCED_CUT_MS = 3000;
const FONT_PX = 12;

// Speech RMS sits around 0.02-0.3, so a square-root curve keeps quiet talk
// visible without clipping loud talk. It only scales the drawing.
function toAmplitude(level) {
  return Math.min(1, Math.sqrt(Math.max(0, level)) * 1.6);
}

export class Trace {
  constructor(canvas, color, { reducedMotion = false } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.color = color;
    this.cutColor = getComputedStyle(canvas).getPropertyValue('--cut').trim() || '#FF8FB0';
    this.reducedMotion = reducedMotion;
    this.samples = []; // { t, level }
    this.cuts = []; // timestamps of "cut off" marks
    this.frame = null;
    this.draw = this.draw.bind(this);
  }

  push(level) {
    this.samples.push({ t: performance.now(), level });
  }

  markCut() {
    this.cuts.push(performance.now());
  }

  start() {
    if (this.frame == null) this.frame = requestAnimationFrame(this.draw);
  }

  // Stops drawing and drops the signal, leaving the flat "no signal" line.
  stop() {
    if (this.frame != null) cancelAnimationFrame(this.frame);
    this.frame = null;
    this.samples = [];
    this.cuts = [];
    this.resize();
    this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
  }

  resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(this.canvas.clientWidth * dpr);
    const h = Math.round(this.canvas.clientHeight * dpr);
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    return dpr;
  }

  draw() {
    this.frame = requestAnimationFrame(this.draw);
    const dpr = this.resize();
    const now = performance.now();
    const { ctx } = this;
    const { width: w, height: h } = this.canvas;
    ctx.clearRect(0, 0, w, h);
    if (this.reducedMotion) this.drawLevelBar(ctx, w, h, dpr, now);
    else this.drawScroll(ctx, w, h, dpr, now);
  }

  drawScroll(ctx, w, h, dpr, now) {
    this.samples = this.samples.filter((s) => now - s.t <= WINDOW_MS);
    this.cuts = this.cuts.filter((t) => now - t <= WINDOW_MS);
    const mid = h / 2;
    const reach = mid - 2 * dpr;
    const xAt = (t) => w - ((now - t) / WINDOW_MS) * w;

    if (this.samples.length > 1) {
      ctx.beginPath();
      for (const s of this.samples) ctx.lineTo(xAt(s.t), mid - toAmplitude(s.level) * reach);
      for (let i = this.samples.length - 1; i >= 0; i--) {
        const s = this.samples[i];
        ctx.lineTo(xAt(s.t), mid + toAmplitude(s.level) * reach);
      }
      ctx.closePath();
      ctx.globalAlpha = 0.3;
      ctx.fillStyle = this.color;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.strokeStyle = this.color;
      ctx.lineWidth = 1.25 * dpr;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }

    for (const t of this.cuts) {
      const x = Math.round(xAt(t)) + 0.5;
      ctx.save();
      ctx.strokeStyle = this.cutColor;
      ctx.lineWidth = dpr;
      ctx.setLineDash([3 * dpr, 3 * dpr]);
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
      ctx.restore();
      this.drawCutLabel(ctx, x + 4 * dpr, h - 3 * dpr, dpr, 'left');
    }
  }

  drawLevelBar(ctx, w, h, dpr, now) {
    const last = this.samples[this.samples.length - 1];
    this.samples = last ? [last] : [];
    if (last) {
      const barH = 6 * dpr;
      ctx.fillStyle = this.color;
      ctx.fillRect(0, (h - barH) / 2, toAmplitude(last.level) * w, barH);
    }
    this.cuts = this.cuts.filter((t) => now - t <= REDUCED_CUT_MS);
    if (this.cuts.length) this.drawCutLabel(ctx, w - 2 * dpr, h - 3 * dpr, dpr, 'right');
  }

  drawCutLabel(ctx, x, y, dpr, align) {
    ctx.fillStyle = this.cutColor;
    ctx.font = `700 ${FONT_PX * dpr}px 'Figtree', 'Segoe UI', system-ui, sans-serif`;
    ctx.textAlign = align;
    ctx.textBaseline = 'bottom';
    ctx.fillText('cut off', x, y);
  }
}
