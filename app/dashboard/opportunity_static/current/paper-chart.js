import {count,node,usd} from './workspace-ui.js';
import {number} from './workspace-format.js';
const missing = 'Unavailable';
const asMoney = value => number(value) == null ? missing : usd(value);
const axisMoney = digits => new Intl.NumberFormat('en-US', {
  style:'currency', currency:'USD', minimumFractionDigits:digits, maximumFractionDigits:digits,
});
const seriesChoices = [['game', 'Game'], ['trade', 'Trade'], ['date', 'Date']];

export function performanceFigure(series) {
  const figure = node('figure', undefined, 'experiment-figure');
  const title = node('figcaption', 'Cumulative paper P&L');
  const field = node('label', 'Group by');
  const choice = node('select');
  const choices = seriesChoices.filter(([key]) => series[key]?.length);
  for (const [value, label] of choices) {
    const option = node('option', label);
    option.value = value;
    choice.append(option);
  }
  field.append(choice);
  const header = node('div', undefined, 'experiment-chart-heading');
  header.append(title);
  if (choices.length > 1) header.append(field);
  const legend = node('p', undefined, 'experiment-chart-legend');
  const actualKey = node('span', 'Actual', 'chart-actual');
  const expectedKey = node('span', 'Expected', 'chart-expected');
  legend.append(actualKey, expectedKey);
  const canvas = node('canvas');
  canvas.setAttribute('aria-hidden', 'true');
  const inspect = node('label', 'Inspect a point');
  const index = node('input');
  index.type = 'range';
  index.min = '1';
  inspect.append(index);
  const coordinate = node('output');
  coordinate.setAttribute('aria-live', 'off');
  inspect.append(coordinate);
  figure.append(header, legend, canvas, inspect);

  let points = [], frame = 0;
  function observed(indexValue) {
    return points[indexValue - 1];
  }

  function updatePoint() {
    const point = observed(Number(index.value));
    if (!point) return;
    const when = choice.value === 'date' ? point.label : new Date(point.at).toISOString().replace('T',' ').replace('Z',' UTC');
    coordinate.textContent = [when, count(point.trades) + (point.trades === 1 ? ' accumulated trade' : ' accumulated trades'), asMoney(point.actual_pnl_usd) + ' actual',
      asMoney(point.expected_pnl_usd) + ' expected'].join(' · ');
    index.setAttribute('aria-valuetext', coordinate.textContent);
    draw();
  }

  function draw() {
    const width = figure.clientWidth;
    if (width < 100 || !points.length) return;
    const height = width < 540 ? 205 : 275;
    const ratio = window.devicePixelRatio || 1;
    const deviceWidth = Math.round(width * ratio);
    const deviceHeight = Math.round(height * ratio);
    if (canvas.width !== deviceWidth || canvas.height !== deviceHeight) {
      canvas.width = deviceWidth;
      canvas.height = deviceHeight;
      canvas.style.height = height + 'px';
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.setLineDash([]);
    ctx.font = '12px ' + getComputedStyle(figure).fontFamily;
    const actual = points.map(point => number(point.actual_pnl_usd));
    const expected = points.map(point => number(point.expected_pnl_usd));
    const amounts = [0, ...actual.filter(Number.isFinite), ...expected.filter(Number.isFinite)];
    const low = Math.min(...amounts);
    const high = Math.max(...amounts);
    const rough = high === low ? 1 : Math.max(.01, (high - low) / 4);
    const scale = 10 ** Math.floor(Math.log10(rough));
    const step = scale * ([1, 2, 5, 10].find(tick => tick * scale >= rough) ?? 10);
    const ticks = axisMoney(step < 1 ? 2 : 0);
    const lowerY = Math.floor(low / step) * step;
    const upperY = Math.max(step + lowerY, Math.ceil(high / step) * step);
    const left = Math.max(ctx.measureText(ticks.format(lowerY)).width,
      ctx.measureText(ticks.format(upperY)).width) + 14;
    const right = width - 8;
    const top = 10;
    const bottom = height - 26;
    const x = value => left + value * (right - left) / points.length;
    const y = value => bottom - (value - lowerY) * (bottom - top) / (upperY - lowerY);
    const muted = getComputedStyle(legend).color;
    ctx.fillStyle = muted;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (let value = lowerY; value <= upperY + step / 100; value += step) {
      ctx.save();
      ctx.globalAlpha = .3;
      ctx.strokeStyle = muted;
      ctx.beginPath();
      ctx.moveTo(left, y(value));
      ctx.lineTo(right, y(value));
      ctx.stroke();
      ctx.restore();
      ctx.fillText(ticks.format(Math.abs(value) < step / 100 ? 0 : value), left - 7, y(value));
    }
    const active = Math.max(1, Math.min(points.length, Number(index.value)));
    ctx.save();
    ctx.globalAlpha = .45;
    ctx.strokeStyle = muted;
    ctx.beginPath();
    ctx.moveTo(x(active), top);
    ctx.lineTo(x(active), bottom);
    ctx.stroke();
    ctx.restore();

    for (const [values, color, dashes] of [
      [actual, getComputedStyle(actualKey).color, []],
      [expected, getComputedStyle(expectedKey).color, [6, 4]],
    ]) {
      ctx.beginPath();
      ctx.moveTo(x(0), y(0));
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.setLineDash(dashes);
      let connecting = true;
      for (const [position, value] of values.entries()) {
        if (Number.isFinite(value)) {
          if (connecting) {
            ctx.lineTo(x(position + 1), y(value));
          } else {
            ctx.moveTo(x(position + 1), y(value));
          }
          connecting = true;
        } else connecting = false;
      }
      ctx.stroke();
      const selected = values[active - 1];
      if (Number.isFinite(selected)) {
        ctx.beginPath();
        ctx.fillStyle = color;
        ctx.arc(x(active), y(selected), 3, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.fillStyle = muted;
    ctx.fillText(count(points.length), right, height - 7);
    ctx.textAlign = 'left';
    ctx.fillText('0', left, height - 7);
    ctx.textAlign = 'center';
    ctx.fillText({game:'Game sequence', trade:'Trade sequence', date:'Observed date sequence'}[choice.value],
      (left + right) / 2, height - 7);
  }

  function select() {
    points = series[choice.value] ?? [];
    index.max = String(points.length);
    index.value = index.max;
    index.disabled = points.length < 2;
    updatePoint();
  }
  choice.onchange = select;
  index.oninput = updatePoint;
  const scheduleDraw = () => {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(draw);
  };
  const observer = new ResizeObserver(scheduleDraw);
  observer.observe(figure);
  const scheme = window.matchMedia('(prefers-color-scheme: dark)');
  scheme.addEventListener('change', scheduleDraw);
  const theme=new MutationObserver(scheduleDraw);
  theme.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  select();
  return {figure, close() {
    observer.disconnect();
    theme.disconnect();
    cancelAnimationFrame(frame);
    scheme.removeEventListener('change', scheduleDraw);
  }};
}
