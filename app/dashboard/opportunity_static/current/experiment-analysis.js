import {count, link, node, pct, table, time, usd} from './workspace-ui.js';
import {number,venue} from './workspace-format.js';

const missing = 'Unavailable';
const asMoney = value => number(value) == null ? missing : usd(value);
const asCount = value => value == null ? missing : count(value);
const decimal = value => number(value)?.toLocaleString('en-US', {maximumFractionDigits:4}) ?? missing;
const pp = value => number(value) == null ? missing : (number(value) * 100).toFixed(2) + ' pp';
const interval = (lower, upper, format = pct) =>
  number(lower) == null || number(upper) == null ? missing : format(lower) + ' to ' + format(upper);

function duration(value) {
  const seconds = number(value);
  if (seconds == null) return missing;
  const rounded = Math.round(Math.abs(seconds));
  const minutes = Math.floor(rounded / 60);
  const rest = (minutes ? minutes + 'm ' : '') + (rounded % 60) + 's';
  return seconds < 0 && rounded ? '−' + rest : rest;
}

function predictivePercentile(model) {
  const format = model.draws ? value => Math.round(value * 100) + '%' : pct;
  const lower = format(model.actual_percentile_lower);
  const upper = format(model.actual_percentile_upper);
  return lower === upper ? (model.draws ? '≈' : '') + lower : lower + ' to ' + upper;
}

function section(title, ...children) {
  const element = node('section', undefined, 'experiment-section');
  element.append(node('h2', title), ...children);
  return element;
}

function conditions(title, counts) {
  const values = node('dl', undefined, 'experiment-counts');
  for (const [label, value, format = asCount] of counts) {
    const pair = node('div');
    pair.append(node('dt', label), node('dd', format(value)));
    values.append(pair);
  }
  return section(title, values);
}

function resultsTable(summary) {
  const difference = number(summary.pnl_delta_usd);
  const actualRate = number(summary.actual_win_rate);
  const expectedRate = number(summary.expected_win_rate);
  return alignedTable(['Measure', 'Actual', 'Expected', 'Difference'], [
    ['P&L', asMoney(summary.actual_pnl_usd), asMoney(summary.expected_pnl_usd), asMoney(summary.pnl_delta_usd)],
    ['ROI', pct(summary.actual_roi), pct(summary.expected_roi), pp(summary.roi_delta)],
    ['P&L / trade', asMoney(summary.average_actual_profit_usd),
      asMoney(summary.average_expected_profit_usd), difference == null || !summary.comparable_trades ? missing :
        asMoney(difference / summary.comparable_trades)],
    ['Win rate', pct(summary.actual_win_rate), pct(summary.expected_win_rate),
      actualRate == null || expectedRate == null ? missing : pp(actualRate - expectedRate)],
  ]);
}

function alignedTable(headers, rows) {
  const panel = table(headers, rows);
  panel.classList.add('experiment-aligned');
  return panel;
}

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
    const when = choice.value === 'date' ? point.label : time(point.at);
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
  select();
  return {figure, close() {
    observer.disconnect();
    cancelAnimationFrame(frame);
    scheme.removeEventListener('change', scheduleDraw);
  }};
}

export function showResults(target, result, url) {
  const {summary, participation, series, assessment, campaign, analysis} = result;
  const performance = node('section', undefined, 'experiment-section experiment-results');
  performance.setAttribute('aria-label', 'Actual and expected');
  performance.append(resultsTable(summary),
    node('p', `${asCount(summary.comparable_trades)} comparable trades · ${asMoney(summary.comparable_stake_usd)} committed`,
      'experiment-note'));
  if (summary.win_rate_trades != null && summary.win_rate_trades !== summary.comparable_trades) performance.append(node('p',
    `Win rates use ${count(summary.win_rate_trades)} settled binary trades with saved probabilities.`, 'experiment-note'));
  if (assessment?.text) {
    const note = node('p', assessment.text, 'experiment-assessment');
    const model = analysis?.predictive;
    if (assessment.state === 'model_comparison' && model?.state === 'available') {
      note.textContent = assessment.text.replace(/\.$/, '') +
        ` (${interval(model.lower_usd, model.upper_usd, asMoney)}).`;
    }
    performance.append(note);
  }
  const chart = (series?.game?.length || series?.trade?.length || series?.date?.length) ? performanceFigure(series) : null;
  if (chart) performance.append(chart.figure);
  else performance.append(node('p', 'No cumulative P&L yet.', 'experiment-note'));
  const trades = conditions('Trades and outcomes', [
    ['Recorded trades', summary.recorded_trades], ['Settled trades', summary.settled_trades],
    ['Pending', summary.pending_trades], ['Unresolved', summary.unresolved_trades],
    ['Wins', summary.wins], ['Losses', summary.losses], ['Pushes', summary.pushes],
    ['Voids', summary.voids], ['Recorded stake', summary.committed_usd, asMoney],
    ['Maximum drawdown', summary.max_drawdown_usd, asMoney], ['Duration (days)', campaign.duration_days, decimal],
  ]);
  if (Object.keys(summary.settlement_reasons || {}).length) {
    const reasons = node('details');
    reasons.append(node('summary','Settlement limitations'), table(['Recorded reason', 'Trades'],
      Object.entries(summary.settlement_reasons).map(([reason,total]) => [reason, asCount(total)])));
    trades.append(reasons);
  }
  target.append(performance,trades);
  if (participation) {
    const games = conditions('Game participation', [
      ['Scheduled', participation.scheduled_games], ['Eligible', participation.eligible_games],
      ['Evaluated', participation.evaluated_games], ['Qualifying', participation.qualifying_games],
      ['Screened with a qualifying observation', participation.screened_qualifying_games],
      ['Traded', participation.traded_games], ['Verified passes', participation.verified_passes],
      ['Excluded', participation.excluded_games],
      ['Unevaluated', participation.unevaluated_games], ['Awaiting decisions', participation.awaiting_decisions],
      ['Settled with a trade', participation.settled_games],
    ]);
    if (participation.coverage === 'retained_campaign_decisions') games.append(node('p',
      'Passes use retained screening only. Schedule, eligibility and pending decisions require full coverage.', 'experiment-note'));
    games.append(link('Review games', url({campaign:campaign.id, view:'games'}), 'research-button'));
    target.append(games);
  }
  return chart?.close;
}

function analyticalSection(title, model, render) {
  const content = section(title);
  if (model?.state === 'available') render(content, model);
  const method = [model?.population, model?.assumption].filter(Boolean);
  if (method.length) content.append(node('p', method.join(' '), 'experiment-note'));
  if (model?.reason) content.append(node('p', model.reason, 'experiment-note'));
  else if (model?.state !== 'available') content.append(node('p', missing, 'experiment-note'));
  return content;
}

const segments = [
  ['league','League'], ['venue','Venue'], ['market_type','Market type'], ['reference','Reference sportsbook'],
  ['ev','Recorded EV'], ['posted_odds','Posted odds'], ['effective_odds','Effective odds'],
  ['probability','Fair probability'], ['liquidity','Observed liquidity'], ['lead_time','Time before start'], ['date','Date'],
];

function segmentation(content, groups, campaignId, url) {
  const field = node('label', 'Group by');
  const select = node('select');
  for (const [key, label] of segments) {
    const option = node('option', label);
    option.value = key;
    select.append(option);
  }
  field.append(select);
  const results = node('div');
  const paint = () => {
    const entries = groups[select.value] ?? [];
    if (!entries.length) {
      results.replaceChildren(node('p', 'No segment observations are available.'));
      return;
    }
    results.replaceChildren(table(['Segment', 'Games', 'Settled', 'Actual P&L', 'Expected P&L', 'Actual ROI', 'Expected ROI'],
      entries.map(entry => {
        const filter = {league:'league', venue:'venue', market_type:'family'}[select.value];
        const evidence = filter && entry.key && entry.key !== 'Unknown' ?
          link(entry.key, url({campaign:campaignId, view:'ledger', [filter]:entry.key})) : entry.key;
        return [evidence, asCount(entry.traded_games), asCount(entry.settled_trades),
          asMoney(entry.actual_pnl_usd), asMoney(entry.expected_pnl_usd), pct(entry.actual_roi), pct(entry.expected_roi)];
      })));
  };
  select.onchange = paint;
  paint();
  return content.append(field, results);
}

export function showAnalysis(target, result, url) {
  const {analysis, campaign} = result;
  const description = analysis.descriptive;
  if (description?.distributions) {
    const names = {posted_decimal_odds:'Posted decimal odds', fair_probability:'Fair probability', recorded_ev:'Recorded EV',
      stake:'Stake', net_win_receipt:'Net win receipt', realized_return:'Settled return on stake',
      observed_liquidity:'Observed liquidity', lead_time:'Decision lead time'};
    const units = {ratio:pct, usd:asMoney, decimal_multiplier:value => value == null ? missing : decimal(value) + '×',
      seconds:duration};
    const distribution = Object.entries(description.distributions).map(([key,row]) => {
      const format = units[row.unit] || decimal;
      const name = node('span', names[key] || key);
      if (row.missing) name.append(node('small', `${count(row.missing)} missing`, 'experiment-measure-count'));
      return [name, format(row.median), format(row.mean), interval(row.min, row.max, format)];
    });
    const returns = description.distributions.realized_return;
    const gameROI = description.game_weighted_realized_roi;
    const optional = gameROI?.n ? [node('p',
      `Equal-weight game ROI ${pct(gameROI.mean)} · ${count(gameROI.n)} games` +
      (gameROI.missing ? ` · ${count(gameROI.missing)} missing complete cash flows` : ''), 'experiment-note')] : [];
    const sample = result.summary?.recorded_trades;
    const sampleText = [sample != null && `${count(sample)} recorded trades`,
      returns && `${count(returns.n + returns.missing)} comparable settlements`].filter(Boolean).join(' · ');
    const measures = alignedTable(['Measure', 'Median', 'Mean', 'Range'], distribution);
    measures.classList.add('experiment-distributions');
    target.append(section('Trade distributions', ...(sampleText ? [node('p', sampleText, 'experiment-note')] : []),
      measures, ...optional));
  }
  const unavailable = [];
  function analysisPanel(title, model, render) {
    if (model?.state === 'available' || model?.reason || model?.population || model?.assumption)
      return analyticalSection(title, model, render);
    unavailable.push(title);
    return null;
  }
  const panels = [
    analysisPanel('Segments', {state:'available', ...analysis}, element =>
      segmentation(element, analysis.segments ?? {}, campaign.id, url)),
    analysisPanel('Predictive outcomes', analysis.predictive, (element, model) => {
      element.append(node('p', `${asCount(model.n)} trades`),
        table(['Model output', 'Value'], [
          ['95% model prediction interval', interval(model.lower_usd, model.upper_usd, asMoney)],
          ['Median modeled paper P&L', asMoney(model.median_usd)], ['Modeled probability of profit', pct(model.profit_probability)],
          ['Mean modeled paper P&L', asMoney(model.modeled_mean_usd)],
          ['Actual P&L percentile', predictivePercentile(model)],
          ['Standard deviation', asMoney(model.standard_deviation_usd)],
          ['Distance from mean (SD)', decimal(model.standardized_deviation)],
        ]));
      if (model.draws) element.append(node('p',`${count(model.draws)} reproducible draws. Up to ${pp(model.probability_error_95)} sampling error for an individual probability at 95%.`, 'experiment-note'));
      else if (model.method === 'exact_enumeration') element.append(node('p','Every possible outcome in this population was included.', 'experiment-note'));
      if (model.histogram?.length) {
        const distribution = node('details');
        distribution.append(node('summary', 'Modeled P&L distribution'),
          table(['Paper P&L range', 'Probability'], model.histogram.map(bin => [
            interval(bin.lower_usd, bin.upper_usd, asMoney), pct(bin.probability),
          ])));
        element.append(distribution);
      }
    }),
    analysisPanel('Probability calibration', analysis.calibration, (element, model) => {
      element.append(node('p', `${asCount(model.n)} distinct settled selections · Brier score ${decimal(model.brier_score)} · Log loss ${decimal(model.log_loss)}`),
        table(['Predicted range', 'Trades', 'Expected win rate', 'Observed win rate', '95% snapshot interval'],
          model.bins.filter(bin => bin.n).map(bin => [
            interval(bin.min, bin.max), asCount(bin.n), pct(bin.expected_win_rate), pct(bin.observed_win_rate),
            interval(bin.observed_rate_lower, bin.observed_rate_upper),
          ])));
      if (model.by_reference?.length) {
        const books = node('details');
        books.append(node('summary','Selected sportsbook cohorts'), table(['Sportsbook', 'Selections', 'Brier score', 'Log loss'],
          model.by_reference.map(book => [venue(book.book), asCount(book.n), decimal(book.brier_score), decimal(book.log_loss)])));
        element.append(books);
      }
    }),
    analysisPanel('Sequential evidence', analysis.frequentist, (element, model) => {
      const evidence = {
        supports:'The conditional ROI interval lies above zero.',
        contradicts:'The conditional ROI interval lies below zero.',
        inconclusive:'The conditional ROI interval includes zero.',
      }[model.zero_edge_assessment];
      if (evidence) element.append(node('p',evidence));
      element.append(node('p', `${asCount(model.n)} observations · ${pct(model.level)} confidence level`),
        table(['Time-uniform interval', 'Range'], [
          ['Average conditional paper ROI', interval(model.roi_lower, model.roi_upper)],
          ['Deviation from modeled ROI', interval(model.roi_delta_lower, model.roi_delta_upper)],
        ]));
    }),
    analysisPanel('Bayesian estimates', analysis.bayesian, (element, model) => {
      element.append(node('p', `${asCount(model.n)} trades · Posterior estimates by prior`),
        table(['Prior', 'Mean ROI', '95% credible interval', 'Probability ROI exceeds zero'], model.priors.map(prior => [
          ({break_even_centered:'Break-even centered', weakly_informative:'Weakly informative', model_centered:'Model centered'})[prior.name] || prior.name,
          pct(prior.mean_roi), interval(prior.roi_lower, prior.roi_upper), pct(prior.probability_positive_roi),
        ])));
    }),
    analysisPanel('Sample planning', analysis.maturity, (element, model) => {
      element.append(node('p', `${decimal(model.effective_game_count)} effective games by stake concentration`),
        table(['Target ROI', 'Estimated games'], model.planning.map(row => [pct(row.effect_roi), asCount(row.required_games)])));
    }),
    analysisPanel('Market behavior', analysis.market_behavior, (element, model) => {
      const movement = model.closing_line_value;
      const agreement = model.reference_agreement;
      const metrics = [
        ['Median entry liquidity', model.entry_liquidity_n ?
          `${asMoney(model.entry_liquidity_median_usd)} across ${count(model.entry_liquidity_n)} trades` : missing],
        ['Matched late asks', movement?.n == null ? missing : `${count(movement.n)} of ${count(movement.checked)} checked`],
      ];
      if (movement?.state === 'available') metrics.push(
        ['Median pre-start price movement', pct(movement.median_before_fee_clv)],
        ['Positive pre-start movement', pct(movement.share_positive)]);
      if (agreement?.state === 'available') metrics.push(['Median sportsbook probability spread',
        pp(agreement.median_probability_span) + ` across ${count(agreement.n)} trades`]);
      element.append(table(['Evidence', 'Value'], metrics));
      if (movement?.state !== 'available' && movement?.checked)
        element.append(node('p', 'The checked trades had no retained same-venue ask in the closing window.', 'experiment-note'));
      if (movement?.assumption) element.append(node('p',movement.assumption,'experiment-note'));
      const limits = [agreement?.reason, model.price_persistence?.reason].filter(Boolean);
      if (limits.length) {
        const coverage = node('details');
        coverage.append(node('summary', 'Market evidence limits'),
          ...limits.map(reason => node('p', reason, 'experiment-note')));
        element.append(coverage);
      }
    }),
  ];
  target.append(...panels.filter(Boolean));
  if (unavailable.length) target.append(section('Unavailable for this sample',
    node('p', unavailable.join(' · '), 'experiment-note')));
}

export function showComparison(target, comparison) {
  if (comparison.state === 'unavailable') {
    target.append(node('p', comparison.reason));
    return;
  }
  const {left, right, overlap} = comparison;
  const measures = [
    ['Traded games', 'traded_games', asCount], ['Settled trades', 'settled_trades', asCount],
    ['Comparable trades', 'comparable_trades', asCount], ['Compared stake', 'comparable_stake_usd', asMoney],
    ['Actual paper P&L', 'actual_pnl_usd', asMoney], ['Expected paper P&L', 'expected_pnl_usd', asMoney],
    ['Actual paper ROI', 'actual_roi', pct], ['Expected paper ROI', 'expected_roi', pct],
    ['Maximum drawdown', 'max_drawdown_usd', asMoney],
  ];
  target.append(section('Full experiments', alignedTable(['Measure', left.campaign.name, right.campaign.name], [
    ['Start date', left.campaign.start_date, right.campaign.start_date],
    ['End date', left.campaign.end_date, right.campaign.end_date],
    ['Target paper win', asMoney(left.campaign.target_profit_usd), asMoney(right.campaign.target_profit_usd)],
    ['Minimum recorded EV', pct(left.campaign.minimum_ev), pct(right.campaign.minimum_ev)],
    ...measures.map(([label, key, format]) => [label, format(left.summary[key]), format(right.summary[key])]),
  ])));
  if (left.evidence && right.evidence) {
    const modelPrior = side => side.evidence.bayesian?.priors?.find(prior => prior.name === 'model_centered');
    const rows = [
      ['Evaluated games', side => asCount(side.participation?.evaluated_games)],
      ['Verified passes', side => asCount(side.participation?.verified_passes)],
      ['Calibration sample', side => asCount(side.evidence.calibration?.n)],
      ['Brier score', side => decimal(side.evidence.calibration?.brier_score)],
      ['Conditional ROI confidence sequence', side => interval(side.evidence.frequentist?.roi_lower, side.evidence.frequentist?.roi_upper)],
      ['Model-centered posterior mean ROI', side => pct(modelPrior(side)?.mean_roi)],
      ['Model-centered 95% credible interval', side => interval(modelPrior(side)?.roi_lower, modelPrior(side)?.roi_upper)],
    ];
    target.append(section('Evidence in each experiment', alignedTable(['Measure', left.campaign.name, right.campaign.name],
      rows.map(([label, get]) => [label, get(left), get(right)])), node('p',
      'Each estimate uses that experiment’s own eligible population and assumptions.', 'experiment-note')));
  }
  if (overlap) target.append(conditions('Shared observations', [
    ['Games', overlap.shared_games], ['Selections', overlap.shared_selections],
    ['Games with a comparable settlement in both', overlap.comparable_games],
  ]));
  if (overlap?.comparable_games) target.append(section('Matched games',
    alignedTable(['Paper measure', left.campaign.name, right.campaign.name], measures.map(([label, key, format]) =>
      [label, format(left.matched[key]), format(right.matched[key])])),
    node('p', 'Same games, each experiment’s own selections and stakes.', 'experiment-note')));
  if (comparison.inference?.reason || overlap?.reason) target.append(node('p',
    comparison.inference?.reason || overlap.reason, 'experiment-note'));
}
