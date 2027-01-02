const assert = require('node:assert/strict');

class Element {
  children = [];
  textContent = '';
  append(...items) { this.children.push(...items); }
  get text() {
    return [this.textContent, ...this.children.map(child => child.text ?? child)].join(' ').replace(/\s+/g, ' ').trim();
  }
}

global.document = {documentElement: {dataset:{}}, createElement: () => new Element()};

(async () => {
  const cards = await import('../app/dashboard/opportunity_static/current/dashboard-verification.js');
  const now = Date.now();
  const packet = {
    revision: 'a'.repeat(64), current_revision: 'b'.repeat(64),
    dashboard: {
      stake_usd: '25', book: {sequence: 4657, ask_price: '69/200', available_best_ask_quantity: '51335'},
    },
    production: {
      book: {sequence:4658, ask_price:'69/200', available_best_ask_quantity:'13168',
        valid_until:new Date(now + 5000).toISOString()},
      displayed_price_contracts:'13168', displayed_price_contracts_change:'-38167', contracts_change:'-38167',
      ask_change:'0', displayed_price_purchase_usd:'45.4296', available_purchase_usd:'45.4296',
      stake_supported:true, displayed_price_stake_supported:true,
    },
  };
  const recorded = cards.verificationSavedCard(packet, {});
  assert.match(recorded.text, /34\.5¢.*Saved contracts at ask 51,335.*Saved book sequence 4657/);
  assert.doesNotMatch(recorded.text, /Recorded fair odds|Unavailable/);
  const priced = {...packet, dashboard: {...packet.dashboard, fair_odds:'+242', reference:{book:'fanduel'}}};
  assert.match(cards.verificationSavedCard(priced, {}).text, /Recorded fair odds \+242 · FanDuel/);
  assert.match(recorded.text, /newer quote revision/);
  const comparison = cards.verificationProductionCard(packet, now);
  assert.match(comparison.text, /13,168.*Depth change at displayed limit -38,167.*\$45\.43.*Ask change 0¢/);
  assert.doesNotMatch(cards.verificationProductionCard(packet, now + 5000).text, /13,168/);
  Object.assign(packet.production, {reason:'production_no_ask', displayed_price_contracts:'0',
    displayed_price_contracts_change:'-51335'});
  assert.match(cards.verificationProductionCard(packet, now).text, /Depth change at displayed limit -51,335/);
  assert.doesNotMatch(cards.verificationProductionCard(packet, now + 5000).text, /-51,335/);
  console.log('PASS recorded quote, unchanged ask, depth change, empty side and expiry');
})().catch(error => { console.error(error); process.exitCode = 1; });
