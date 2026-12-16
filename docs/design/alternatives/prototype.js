const marketRows = [
  {id: "stl", game: "Tampa Bay at St. Louis", sport: "NHL", time: "8:00 PM", pick: "STL moneyline", venue: "Novig", posted: 120, stake: 21.50805, size: 760.42, age: "56s", books: [["FanDuel", 100, -120], ["DraftKings", 103, -115], ["BetMGM", -102, -115]]},
  {id: "edm", game: "Edmonton at Montreal", sport: "NHL", time: "7:30 PM", pick: "Over 7.5", venue: "Novig", posted: 300, stake: 8.59, size: 96.25, age: "6m 18s", books: [["DraftKings", 225, -280], ["FanDuel", 210, -275]], warning: "Main line unverified"},
  {id: "mil", game: "Milwaukee at Dallas", sport: "NBA", time: "8:05 PM", pick: "MIL moneyline", venue: "Novig", posted: 264, stake: 9.71, size: 755.39, age: "5m 44s", books: [["FanDuel", 225, -285], ["BetMGM", 215, -280]]},
  {id: "sac", game: "Sacramento at Phoenix", sport: "NBA", time: "9:00 PM", pick: "SAC +5.5", venue: "Kalshi", posted: -112, stake: 28.75, size: 434.12, age: "2m 06s", books: [["BetMGM", -110, -110], ["DraftKings", -108, -114]]},
  {id: "ott", game: "Buffalo at Ottawa", sport: "NHL", time: "2:00 PM", pick: "OTT −2.5", venue: "Polymarket US", posted: 270, stake: 9.49, size: 261.09, age: "40s", books: [], warning: "No exact reference"}
];

const trades = [
  {day: "Dec 08", game: "Toronto at Boston", pick: "BOS moneyline", sport: "NHL", venue: "Novig", posted: 140, stake: 18.24, chance: .442, outcome: "Win", book: "FanDuel"},
  {day: "Dec 09", game: "Denver at Utah", pick: "DEN −3.5", sport: "NBA", venue: "Kalshi", posted: -102, stake: 26.33, chance: .533, outcome: "Loss", book: "DraftKings"},
  {day: "Dec 10", game: "San Jose at Seattle", pick: "Under 6.5", sport: "NHL", venue: "Novig", posted: 115, stake: 22.11, chance: .484, outcome: "Win", book: "BetMGM"},
  {day: "Dec 10", game: "Miami at Atlanta", pick: "ATL moneyline", sport: "NBA", venue: "Polymarket US", posted: 132, stake: 19.21, chance: .456, outcome: "Win", book: "DraftKings"},
  {day: "Dec 11", game: "Vancouver at Calgary", pick: "CGY moneyline", sport: "NHL", venue: "Novig", posted: -105, stake: 26.92, chance: .534, outcome: "Loss", book: "FanDuel"},
  {day: "Dec 12", game: "Memphis at Chicago", pick: "Under 227.5", sport: "NBA", venue: "Kalshi", posted: 110, stake: 23.18, chance: .496, outcome: "Win", book: "BetMGM"},
  {day: "Dec 13", game: "Buffalo at Detroit", pick: "DET moneyline", sport: "NHL", venue: "Novig", posted: -128, stake: 32.80, chance: .585, outcome: "Loss", book: "FanDuel"},
  {day: "Dec 13", game: "Philadelphia at Dallas", pick: "DAL moneyline", sport: "NHL", venue: "Novig", posted: 151, stake: 16.84, chance: .419, outcome: "Win", book: "DraftKings"},
  {day: "Dec 14", ...marketRows[0], chance: .478261, book: "FanDuel", outcome: "Pending"}
];
const implied = odds => odds > 0 ? 100 / (100 + odds) : -odds / (100 - odds);
const oddsText = odds => odds == null ? "—" : (odds >= 0 ? "+" : "−") + Math.abs(Math.round(odds));
const american = chance => chance <= .5 ? 100 * (1 - chance) / chance : -100 * chance / (1 - chance);
const money = amount => amount == null ? "—" : new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(amount).replace("-", "−");
const percent = (fraction, suffix = "%") => fraction == null ? "—" : (fraction * 100).toFixed(2) + suffix;
const signedPct = (fraction, suffix) => fraction == null ? "—" : (fraction >= 0 ? "+" : "−") + percent(Math.abs(fraction), suffix);
const resultTone = fraction => fraction == null ? "muted" : fraction >= 0 ? "positive" : "negative";
const settled = trades.filter(trade => trade.outcome !== "Pending");
const expectedProfit = (stake, chance) => 25 * chance - stake * (1 - chance);
const bookRows = market => market.books.map(([name, selected, opposite]) => ({
  name, selected, opposite, fair: implied(selected)/(implied(selected)+implied(opposite))
})).sort((first, second) => first.fair - second.fair);
const metrics = market => {
  const selected = bookRows(market)[0];
  const after = market.stake <= 25 ? 2500 / market.stake : -4 * market.stake;
  const ev = !selected ? null : expectedProfit(market.stake, selected.fair) / market.stake;
  return {selected, after, ev};
};
const app = document.querySelector("#app");
const direction = document.querySelector("#direction");
const main = document.querySelector("#work");
const nav = document.querySelector("#product-nav");
const menu = document.querySelector(".mobile-menu");
let marketFilter = "";
let ledgerFilter = "";

function navigation(current, design) {
  nav.innerHTML = [["markets", "Markets"], ["games", "Games"], ["results", "Experiments"], ["watchlist", "Watchlist"], ["settings", "Settings"]].map(([part,label]) => {
    const active = (current === part || part === "results" && current === "ledger" || part === "markets" && current === "detail");
    return '<a href="#' + part + '"' + (active ? ' aria-current="page"' : "") + ">" + label + "</a>";
  }).join("");
  menu.hidden = design === "research";
}

function quoteColumns(market) {
  const {selected, after, ev} = metrics(market);
  return [
    ["Posted", oddsText(market.posted), market.venue],
    ["After fees", oddsText(after), "To win $25"],
    ["Fair", selected ? oddsText(american(selected.fair)) : "—", selected?.name ?? "Reference unavailable"],
    ["Net EV", signedPct(ev), "", resultTone(ev)]
  ];
}

function priceGrid(market) {
  return '<dl class="quote-grid">' + quoteColumns(market).map(([label,value,source,tone]) =>
    '<div><dt>' + label + '</dt><dd class="' + (tone ?? "") + '">' + value + '</dd>' +
    (source ? '<dd class="source">' + source + '</dd>' : '') + '</div>').join("") + '</dl>';
}

function rowTitle(market) {
  return '<strong>' + market.pick + '</strong><span class="source">' + market.game +
    '<br>' + market.sport + ' · ' + market.time + ' ET</span>' +
    (market.warning ? '<span class="condition">' + market.warning + '</span>' : "");
}

function marketTable(list, id) {
  if (!list.length) return '<p role="status" class="empty">No observations match this sport.</p>';
  const rows = list.map(market => {
    const cells = quoteColumns(market).map(([label,value,source,tone]) =>
      '<td role="cell" class="metric"><span class="narrow-label">' + label + '</span><strong class="' + (tone ?? '') +
      '">' + value + '</strong>' + (source ? '<span class="source">' + source + '</span>' : "") + '</td>').join("");
    return '<tr role="row"' + (id === market.id ? ' class="selected"' : "") + '><th scope="row" role="rowheader"><a class="row-title" href="#detail/' +
      market.id + '">' + rowTitle(market) + '</a></th>' + cells + '<td class="observation" role="cell">' +
      money(market.size) + '<span class="source">' + market.age + ' ago</span></td></tr>';
  }).join("");
  return '<table role="table" aria-label="Market observations" class="market-table"><thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Selection</th>' +
    '<th scope="col" role="columnheader">Posted</th><th scope="col" role="columnheader">After fees</th><th scope="col" role="columnheader">Fair</th>' +
    '<th scope="col" role="columnheader">Net EV</th><th scope="col" role="columnheader">Observed size</th></tr></thead><tbody role="rowgroup">' + rows + '</tbody></table>';
}

function editorialMarkets(list) {
  if (!list.length) return '<p role="status" class="empty">No observations match this sport.</p>';
  return list.map(market => '<article class="edition-quote"><header><a class="row-title" href="#detail/' + market.id + '">' + rowTitle(market) +
    '</a></header>' + priceGrid(market) + '<p class="source">' + money(market.size) + ' observed · ' + market.age + ' ago</p></article>').join("");
}

function markets(design, picked) {
  const filtered = marketRows.filter(market => !marketFilter || market.sport === marketFilter);
  const heading = '<header class="page-head"><div><h1>Markets</h1><p class="source">Next 24 hours · Observed at 10:14 AM ET</p></div></header>';
  const filter = '<label class="field">Sport <select id="market-filter"><option value="">All sports</option>' +
    ["NBA", "NHL"].map(value => '<option' + (value === marketFilter ? ' selected' : '') + '>' + value + '</option>').join("") + '</select></label>';
  const rowCount = '<span class="source">' + filtered.length + (filtered.length === 1 ? ' observation' : ' observations') + '</span>';
  if (design === "terminal") {
    return heading + '<div class="terminal-grid"><aside class="terminal-filters" aria-label="Market filters"><h2>Screen</h2>' + filter +
      '<p class="source">Scope<br><strong>Next 24 hours</strong></p><p class="source">Pricing basis<br><strong>To win $25</strong></p></aside><section aria-label="Market results">' +
      '<div class="terminal-bar"><h2>Market screen</h2>' + rowCount + '</div>' + marketTable(filtered, picked?.id) +
      '</section><section class="inspector" aria-label="Selected observation">' +
      (picked ? marketDetail(picked, design, true) : '<h2>Quote inspector</h2><p>Select a market to inspect references and settlement assumptions.</p>') +
      '</section></div>';
  }
  if (design === "editorial") {
    return heading + '<div class="edition-index"><aside><h2>Session</h2><p>Prices ranked by net EV where a reference supports a calculation.</p>' +
      filter + '</aside><section aria-label="Market results">' + editorialMarkets(filtered) + '</section></div>';
  }
  return heading + '<div class="toolbar">' + filter + rowCount + '</div>' + marketTable(filtered);
}

function referenceTable(market) {
  const rows = bookRows(market).map((row, index) => '<tr><th scope="row">' + row.name +
    (index === 0 ? '<span class="source">Selected</span>' : "") + '</th><td>' + oddsText(row.selected) +
    '</td><td>' + oddsText(row.opposite) + '</td><td>' + percent(row.fair) + '</td><td>' + oddsText(american(row.fair)) + '</td></tr>');
  if (!rows.length) return '<p class="empty">There was no exact reference for this observation.</p>';
  return '<table class="ref-table"><caption class="sr-only">Eligible two-sided sportsbooks</caption><thead><tr><th scope="col">Sportsbook</th><th scope="col">Pick</th><th scope="col">Other side</th><th scope="col">Fair win</th><th scope="col">Fair odds</th></tr></thead><tbody>' +
    rows.join("") + '</tbody></table>';
}

function marketDetail(market, design, inline) {
  const {selected, ev} = metrics(market);
  const titleTag = inline ? "h2" : "h1";
  const rawProfit = market.posted > 0 ? market.stake * market.posted / 100 : market.stake * 100 / -market.posted;
  const top = '<header class="page-head"><div><a class="crumb" href="#markets">Markets</a><' + titleTag + '>' + market.pick + '</' + titleTag + '>' +
    '<p class="source">' + market.game + ' · ' + market.sport + ' · ' + market.time + ' ET</p></div></header>';
  const prices = '<section class="price-block" aria-label="Market prices">' + priceGrid(market) +
    '<p class="source">' + money(market.size) + ' observed · ' + market.age + ' ago</p>' +
    (market.warning ? '<p class="condition">' + market.warning + '</p>' : "") + '</section>';
  const reference = '<section id="references" class="diagnostic"><h2>Fair odds references</h2>' +
    (selected ? '<p class="source">10:13 AM ET observation · Lowest fair win probability selected</p>' : '') +
    referenceTable(market) + (selected ? '<details><summary>How the price was derived</summary><p>' + selected.name + ' showed ' +
      oddsText(selected.selected) + ' on this selection and ' + oddsText(selected.opposite) + ' on the other side. Divide the ' +
      percent(implied(selected.selected)) + ' implied chance by the sum of both implied chances to get ' + percent(selected.fair) +
      ' fair win probability.</p></details>' : '') + '</section>';
  const cash = '<section class="diagnostic" id="cashflows"><h2>Stake and payout</h2><dl class="fact-list"><dt>Stake</dt><dd>' +
    money(market.stake) + '</dd><dt>Modeled win fee</dt><dd>' + money(rawProfit - 25) +
    '</dd><dt>Net win profit</dt><dd>$25.00</dd><dt>Expected profit</dt><dd>' + (ev == null ? "—" : money(ev * market.stake)) +
    '</dd></dl></section>';
  if (design === "terminal") return top + prices + '<details open><summary>Reference inputs</summary>' + reference + '</details><details><summary>Cash flows</summary>' + cash + '</details>';
  if (design === "editorial") return top + '<div class="edition-index"><aside><h2>The price</h2>' + prices + '</aside><div>' + reference + cash + '</div></div>';
  return top + prices + '<nav class="local-tabs" aria-label="Quote detail"><a href="#references" data-scroll>Fair odds references</a>' +
    '<a href="#cashflows" data-scroll>Stake and payout</a></nav>' + reference + cash;
}

function studyNav(route, design) {
  const tabs = [['results','Results'],['ledger','Paper Trade Ledger']];
  return '<nav class="' + (design === "research" ? 'study-index' : 'local-tabs') + '" aria-label="Experiment">' +
    tabs.map(([key, label]) => '<a href="#' + key + '"' + (route === key ? ' aria-current="page"' : '') + '>' + label + '</a>').join("") + '</nav>';
}

function studyHead() {
  return '<header class="page-head"><div><p class="context">Experiments</p><h1>Win $25 after fees</h1>' +
    '<p class="source">Dec 8–14 · Paper results · Pregame main lines above 3% recorded net EV</p></div></header>';
}

function summaryData() {
  const committed = settled.reduce((total, trade) => total + trade.stake, 0);
  const actual = settled.reduce((total, trade) => total + (trade.outcome === "Win" ? 25 : -trade.stake), 0);
  const expected = settled.reduce((total, trade) => total + expectedProfit(trade.stake, trade.chance), 0);
  return {committed, actual, expected};
}

function scoreTable() {
  const {committed, actual, expected} = summaryData();
  return '<table class="score"><caption class="sr-only">Performance on the eight settled trades</caption><thead><tr><th scope="col">Settled performance</th>' +
    '<th scope="col">Actual</th><th scope="col">Expected</th><th scope="col">Difference</th></tr></thead><tbody>' +
    '<tr><th scope="row">Paper P&amp;L</th><td>' + money(actual) + '</td><td>' + money(expected) + '</td><td class="' + resultTone(actual-expected) + '">' +
    money(actual-expected) + '</td></tr><tr><th scope="row">ROI</th><td>' + signedPct(actual/committed) + '</td><td>' +
    signedPct(expected/committed) + '</td><td class="' + resultTone(actual-expected) + '">' + signedPct((actual-expected)/committed, " pp") + '</td></tr></tbody></table>';
}

function chartSection() {
  return '<figure class="chart"><figcaption><strong>Cumulative paper P&amp;L</strong><span class="source">By settled trade · USD</span></figcaption>' +
    '<canvas id="result-chart" role="img" aria-label="Eight settled trades. Actual paper P and L fluctuates above and below the modeled total, finishing at ' +
    money(summaryData().actual) + ' compared with an expected ' + money(summaryData().expected) + '."></canvas><p class="chart-key"><span>━ Actual</span><span>┄ Expected</span></p>' +
    '<details class="chart-data"><summary>View chart values</summary><table><thead><tr><th scope="col">Trade</th><th scope="col">Actual</th><th scope="col">Expected</th></tr></thead>' +
    '<tbody id="chart-values"></tbody></table></details></figure>';
}

function studyResults(design) {
  const facts = '<dl class="study-facts"><div><dt>Unique games</dt><dd>9</dd></div><div><dt>Settled trades</dt><dd>8</dd></div>' +
    '<div><dt>Pending trades</dt><dd>1</dd></div><div><dt>Settled stake</dt><dd>' + money(summaryData().committed) + '</dd></div></dl>';
  const note = '<p class="assessment">Actual P&amp;L is above expectation on the same eight settled trades. This sample gives a preliminary view of performance.</p>';
  if (design === "terminal") return studyHead() + studyNav("results", design) + '<div class="terminal-study"><div>' +
    chartSection() + '</div><aside><h2>Experiment readout</h2>' + scoreTable() + facts + note + '</aside></div>';
  if (design === "editorial") return studyHead() + studyNav("results", design) + '<div class="edition-index"><aside>' +
    '<h2>Settled performance</h2>' + note + facts + '</aside><section>' + chartSection() + scoreTable() + '</section></div>';
  return studyHead() + '<div class="research-study">' + studyNav("results", design) + '<section class="study-body">' +
    scoreTable() + facts + chartSection() + note + '</section></div>';
}

function studyLedger(design, selected) {
  const visible = trades.map((trade, index) => ({trade,index})).filter(({trade}) => !ledgerFilter || trade.outcome === ledgerFilter);
  const filter = '<label class="field">Settlement <select id="ledger-filter"><option value="">All outcomes</option>' +
    ['Win', 'Loss', 'Pending'].map(value => '<option' + (value === ledgerFilter ? ' selected' : '') + '>' + value + '</option>').join("") + '</select></label>';
  const row = ({trade,index}) => '<tr role="row"><th role="rowheader" scope="row"><a class="row-title" href="#ledger/' + index + '">' + trade.game +
    '<span class="source">' + trade.day + ' · ' + trade.pick + '</span></a></th><td role="cell"><span class="narrow-label">Posted</span>' +
    oddsText(trade.posted) + '<span class="source">' + trade.venue + '</span></td><td role="cell"><span class="narrow-label">Fair</span>' + oddsText(american(trade.chance)) +
    '<span class="source">' + trade.book + '</span></td><td role="cell"><span class="narrow-label">Stake</span>' + money(trade.stake) +
    '</td><td role="cell"><span class="narrow-label">P&amp;L</span>' + money(trade.outcome === "Pending" ? null : trade.outcome === "Win" ? 25 : -trade.stake) +
    '<span class="source">' + trade.outcome + '</span></td></tr>';
  const table = '<table role="table" aria-label="Paper Trade Ledger" class="ledger-table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Trade</th>' +
    '<th role="columnheader" scope="col">Posted</th><th role="columnheader" scope="col">Fair</th><th role="columnheader" scope="col">Stake</th><th role="columnheader" scope="col">P&amp;L</th>' +
    '</tr></thead><tbody role="rowgroup">' + visible.toReversed().map(row).join("") + '</tbody></table>';
  const ledger = '<section class="study-body"><div class="toolbar">' + filter + '<span class="source">' + visible.length + (visible.length === 1 ? ' trade' : ' trades') + '</span></div>' + table + '</section>';
  const detail = selected ? '<section class="ledger-detail diagnostic"><a href="#ledger">Back to ledger</a>' +
    '<h2>' + selected.game + '</h2><p class="source">' + selected.day + ' · ' + selected.pick + '</p><dl class="fact-list"><dt>Posted odds</dt><dd>' +
    oddsText(selected.posted) + '</dd><dt>Fair win probability</dt><dd>' + percent(selected.chance) + ' · ' + selected.book +
    '</dd><dt>Committed stake</dt><dd>' + money(selected.stake) + '</dd><dt>Net win profit</dt><dd>$25.00</dd><dt>Expected paper profit</dt><dd>' +
    money(expectedProfit(selected.stake, selected.chance)) + '</dd><dt>Outcome</dt><dd>' + selected.outcome + '</dd></dl></section>' : '';
  if (design === "terminal") return studyHead() + studyNav("ledger", design) + (selected ? '<div class="terminal-study">' + ledger + detail + '</div>' : ledger);
  if (design === "editorial") return studyHead() + studyNav("ledger", design) + '<div class="edition-index"><aside><h2>Trade evidence</h2>' +
    '<p>Open an entry to reconstruct the saved expectation.</p></aside>' + (selected ? detail : ledger) + '</div>';
  return studyHead() + '<div class="research-study">' + studyNav("ledger", design) + (selected ? detail : ledger) + '</div>';
}

function drawChart() {
  const canvas = document.querySelector("#result-chart");
  if (!canvas) return;
  const style = getComputedStyle(app);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = window.devicePixelRatio;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const context = canvas.getContext("2d");
  context.scale(scale, scale);
  context.font = "12px system-ui";
  context.textBaseline = "middle";
  const plot = {left: 44, right: width - 17, top: 16, bottom: height - 27};
  const atX = number => plot.left + number * (plot.right - plot.left)/settled.length;
  const atY = value => plot.bottom - (value + 10) * (plot.bottom - plot.top) / 70;
  for (const line of [-10,0,20,40,60]) {
    context.lineWidth = line === 0 ? 1.5 : 1;
    context.strokeStyle = style.getPropertyValue(line === 0 ? "--muted" : "--line");
    context.beginPath();
    context.moveTo(plot.left, atY(line));
    context.lineTo(plot.right, atY(line));
    context.stroke();
    context.fillStyle = style.getPropertyValue("--muted");
    context.fillText(line < 0 ? "−$10" : "$" + line, 3, atY(line));
  }
  const rows = [{actual:0,expected:0}];
  for (const trade of settled) {
    const previous = rows.at(-1);
    rows.push({
      actual: previous.actual + (trade.outcome === "Win" ? 25 : -trade.stake),
      expected: previous.expected + expectedProfit(trade.stake, trade.chance)
    });
  }
  for (const [series, shade, dash] of [["actual","--accent",[]],["expected","--muted",[6,4]]]) {
    context.strokeStyle = style.getPropertyValue(shade);
    context.lineWidth = 2.4;
    context.setLineDash(dash);
    context.beginPath();
    rows.forEach((row,index) => {
      if (!index) context.moveTo(atX(index),atY(row[series]));
      else { context.lineTo(atX(index),atY(rows[index-1][series])); context.lineTo(atX(index),atY(row[series])); }
    });
    context.stroke();
  }
  context.fillStyle = style.getPropertyValue("--muted");
  for (const tradeNumber of [0,2,4,6,8]) {
    context.fillText(String(tradeNumber), atX(tradeNumber)-3, height-12);
  }
  document.querySelector("#chart-values").innerHTML = rows.map((row,index) =>
    '<tr><th scope="row">' + index + '</th><td>' + money(row.actual) + '</td><td>' + money(row.expected) + '</td></tr>').join("");
}

function render({focus = false} = {}) {
  const [locationKey = "markets", id] = window.location.hash.slice(1).split("/");
  const route = locationKey || "markets";
  const design = direction.value;
  app.dataset.design = design;
  navigation(route, design);
  menu.setAttribute("aria-expanded", "false");
  const market = marketRows.find(row => row.id === id) ?? marketRows[0];
  if (route === "detail") {
    main.innerHTML = design === "terminal" ? markets(design,market) : marketDetail(market,design,false);
  } else if (route === "results") {
    main.innerHTML = studyResults(design);
  } else if (route === "ledger") {
    main.innerHTML = studyLedger(design, id == null ? null : trades[Number(id)]);
  } else if (["games","watchlist","settings"].includes(route)) {
    const title = {games:"Games",watchlist:"Watchlist",settings:"Settings"}[route];
    main.innerHTML = '<header class="page-head"><h1>' + title + '</h1></header><p class="empty">This alternative illustrates Markets and Experiment workflows.</p>';
  } else {
    main.innerHTML = markets(design);
  }
  if (focus) {
    if (route === "detail" && design === "terminal") main.querySelector(".inspector").scrollIntoView({block:"nearest"});
    else { main.focus({preventScroll:true}); window.scrollTo(0,0); }
  }
  requestAnimationFrame(drawChart);
}

function changeFilter(event) {
  const id = event.target.id;
  if (id === "market-filter") marketFilter = event.target.value;
  else if (id === "ledger-filter") ledgerFilter = event.target.value;
  else return;
  render();
  document.getElementById(id).focus({preventScroll:true});
}

direction.addEventListener("change", () => {
  const url = new URL(window.location);
  url.searchParams.set("direction", direction.value);
  history.replaceState(null,"",url);
  render();
});
main.addEventListener("change", changeFilter);
main.addEventListener("click", event => {
  const link = event.target.closest("[data-scroll]");
  if (!link) return;
  event.preventDefault();
  const target = document.querySelector(link.getAttribute("href"));
  target.scrollIntoView();
  target.setAttribute("tabindex","-1");
  target.focus({preventScroll:true});
});
menu.addEventListener("click", () => menu.setAttribute("aria-expanded", String(menu.getAttribute("aria-expanded") !== "true")));
window.addEventListener("hashchange", () => render({focus:true}));
window.addEventListener("resize", drawChart);
const initialDirection = new URLSearchParams(window.location.search).get("direction");
if (["terminal","research","editorial"].includes(initialDirection)) direction.value = initialDirection;
render();
