/* Small dependency-free SVG charts: stacked bars with hover tooltip, legend and table view. */
'use strict';

const Charts = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const el = (tag, attrs = {}) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };

  // Axis scale with clean 1/2/5 steps, e.g. 0-5-10 or 0-0.5-1.0.
  function niceScale(v, maxTicks = 5) {
    v = Math.max(v, 1e-9);
    const raw = v / maxTicks;
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 5, 10].map(m => m * p).find(s => s >= raw);
    const ticks = Math.max(1, Math.ceil(v / step - 1e-9));
    const decimals = Math.max(0, -Math.floor(Math.log10(step) + 1e-9));
    return { step, ticks, max: step * ticks, decimals };
  }

  // Path for a bar whose top corners are rounded and whose baseline end is square.
  function roundedTop(x, y, w, h, r) {
    r = Math.min(r, w / 2, h);
    return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
  }

  function legend(container, series) {
    container.innerHTML = series.map(s =>
      `<span><i style="background:var(${s.color})"></i>${s.label}</span>`).join('');
  }

  function table(container, rows, series, firstCol, unit, fmt = v => v.toFixed(0)) {
    const head = `<tr><th>${firstCol}</th>${series.map(s => `<th>${s.label}</th>`).join('')}<th>Total</th></tr>`;
    const body = rows.map(r => {
      const total = series.reduce((a, s) => a + (r.values[s.key] || 0), 0);
      return `<tr><td>${r.label}</td>${series.map(s => `<td>${fmt(r.values[s.key] || 0)}</td>`).join('')}<td>${fmt(total)}</td></tr>`;
    }).join('');
    container.innerHTML = `<table class="data"><caption class="muted small" style="text-align:left">Values in ${unit}</caption>${head}${body}</table>`;
  }

  /**
   * rows: [{label, values: {key: number}}], series: [{key, label, color: '--series-1'}]
   */
  function stackedBars(container, rows, series, opts = {}) {
    const W = Math.max(320, Math.round(container.clientWidth || 760)), H = opts.height || 240;
    const m = { t: 10, r: 8, b: 26, l: 40 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const fmt = opts.format || (v => v.toFixed(0));
    const totals = rows.map(r => series.reduce((a, s) => a + (r.values[s.key] || 0), 0));
    const scale = niceScale(Math.max(opts.minMax || 0, ...totals));
    const max = scale.max;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', 'aria-label': opts.label || 'Bar chart' });
    container.innerHTML = '';
    container.appendChild(svg);

    // Recessive grid and y axis.
    const axis = el('g', { class: 'axis' });
    for (let i = 0; i <= scale.ticks; i++) {
      const v = scale.step * i, y = m.t + ih - (v / max) * ih;
      svg.appendChild(el('line', { class: 'gridline', x1: m.l, x2: W - m.r, y1: y, y2: y }));
      const t = el('text', { x: m.l - 6, y: y + 4, 'text-anchor': 'end' });
      t.textContent = v.toFixed(scale.decimals);
      axis.appendChild(t);
    }
    svg.appendChild(axis);

    const band = iw / rows.length;
    const bw = Math.max(4, Math.min(band * 0.62, 36));
    const gap = 2;
    const every = opts.labelEvery || 1;
    rows.forEach((row, i) => {
      const x = m.l + i * band + (band - bw) / 2;
      let y = m.t + ih;
      const visible = series.filter(s => (row.values[s.key] || 0) > 0);
      visible.forEach((s, j) => {
        const h = (row.values[s.key] / max) * ih;
        const top = j === visible.length - 1;
        const segH = Math.max(top ? h : h - gap, 0.5);
        y -= h;
        const shape = top
          ? el('path', { d: roundedTop(x, y, bw, segH, 4), fill: `var(${s.color})` })
          : el('rect', { x, y: y + gap, width: bw, height: segH, fill: `var(${s.color})` });
        svg.appendChild(shape);
      });
      if (i % every === 0) {
        const t = el('text', { x: x + bw / 2, y: H - 8, 'text-anchor': 'middle', class: 'axis' });
        t.style.fill = 'var(--text-secondary)';
        t.style.fontSize = '11px';
        t.textContent = row.short ?? row.label;
        svg.appendChild(t);
      }
      // Hit target: the whole column, larger than the bar.
      const hit = el('rect', { x: m.l + i * band, y: m.t, width: band, height: ih, fill: 'transparent' });
      hit.addEventListener('mouseenter', () => show(i));
      hit.addEventListener('mousemove', move);
      hit.addEventListener('mouseleave', hide);
      svg.appendChild(hit);
    });

    const tip = document.createElement('div');
    tip.className = 'tooltip';
    tip.hidden = true;
    container.appendChild(tip);
    function show(i) {
      const r = rows[i];
      tip.innerHTML = `<strong>${r.label}</strong>` + series.map(s =>
        `<div class="t-row"><i style="background:var(${s.color})"></i>${s.label}<span style="margin-left:auto;padding-left:12px">${fmt(r.values[s.key] || 0)} ${opts.unit || ''}</span></div>`).join('')
        + `<div class="t-row muted">Total<span style="margin-left:auto;padding-left:12px">${fmt(totals[i])} ${opts.unit || ''}</span></div>`;
      tip.hidden = false;
    }
    function move(e) {
      const box = container.getBoundingClientRect();
      let x = e.clientX - box.left + 14;
      if (x + tip.offsetWidth > box.width) x = e.clientX - box.left - tip.offsetWidth - 14;
      tip.style.left = `${x}px`;
      tip.style.top = `${Math.max(0, e.clientY - box.top - tip.offsetHeight / 2)}px`;
    }
    function hide() { tip.hidden = true; }
  }

  return { stackedBars, legend, table };
})();
