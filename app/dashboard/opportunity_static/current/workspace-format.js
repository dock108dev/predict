import {clock} from './desk-preferences.js';
import {american, rational} from './comparison-board.js';

export const number=value=>{if(value==null||value==='')return null;const [a,b]=String(value).split('/').map(Number),n=b===undefined?a:a/b;return Number.isFinite(n)?n:null;};
const consequences={reference_exact_pair_unavailable:'No matching reference pair in this pull',reference_two_trusted_books_required:'Fewer than two trusted reference pairs in this pull',acquisition_membership_unverified:'Acquisition membership could not be verified',acquisition_pull_mismatch:'Inputs came from different acquisition pulls',acquisition_receipt_span_exceeded:'Required receipts span more than 10 minutes',price_withdrawn:'Source withdrew this price'};
export const readable=value=>value==null||value===''?'Not recorded':consequences[value]||String(value).replaceAll('_',' ');
export const venue=id=>({kalshi:'Kalshi',polymarket:'Polymarket',polymarket_us:'Polymarket',novig:'Novig',prophetx:'ProphetX',prophetexchange:'ProphetX',fanduel:'FanDuel',draftkings:'DraftKings',betmgm:'BetMGM',caesars:'Caesars',betrivers:'BetRivers',hardrockbet:'Hard Rock Bet',bookmakereu:'Bookmaker.eu',betonline:'BetOnline',bovada:'Bovada',williamhill:'William Hill'})[id]||readable(id);
export function dateTime(value){if(!value)return 'Not recorded';try{return clock(value);}catch{return 'Time unavailable';}}
export function percent(value){const n=number(value);return n===null?null:`${n>0?'+':''}${n.toFixed(2)}%`;}
const americanText=n=>`${n>0?'+':''}${n.toFixed(0)}`;
const exactPrice=value=>String(value).trim().replace(/^\+/,'').replace(/^(-?)\./,(_,sign)=>sign+'0.');

function decimalToAmerican(value) {
  const text=american(exactPrice(value));
  return text==='—' ? null : text.replace('−','-');
}

export function fairOdds(probability, scale=1n) {
  try {
    const [n,d]=rational(exactPrice(probability));
    return n>0n && n<d*scale ? decimalToAmerican(`${d*scale}/${n}`) : null;
  } catch {
    return null;
  }
}

export function priceWithAmerican(value, units='american_odds', equivalent) {
  const n=number(String(value??'').replace('−','-')), supplied=number(String(equivalent??'').replace('−','-'));
  const saved=supplied!==null && Math.abs(supplied)>=100 ? americanText(supplied) : null;
  if (n===null) return saved || 'Price unavailable';
  if (units==='american_odds') return Math.abs(n)>=100 ? americanText(n) : saved || 'Price unavailable';
  const amount=(v,minimumFractionDigits=0)=>v.toLocaleString('en-US',{
    useGrouping:false, minimumFractionDigits, maximumFractionDigits:6,
  });
  const formats={
    decimal_odds:()=>[amount(n,2)+'×',decimalToAmerican(value)],
    usd_per_contract:()=>['$'+amount(n,2),fairOdds(value)],
    cents_per_contract:()=>[amount(n)+'¢',fairOdds(value,100n)],
    percent:()=>[amount(n)+'%',fairOdds(value,100n)],
    probability:()=>[amount(n*100)+'%',fairOdds(value)],
  };
  const [source,derived]=Object.hasOwn(formats,units) ? formats[units]() : [amount(n)+' '+readable(units),null];
  const comparison=saved || derived;
  return comparison ? `${source} (${comparison})` : source;
}

export const odds=priceWithAmerican;
export function selection(offer){const label=offer.selection_label||offer.outcome_label||offer.outcome||offer.side;const line=offer.line??offer.selection?.signed_line;return [label?readable(label):'Selection identity unresolved',line==null||offer.family==='moneyline'?null:((offer.family||offer.market)==='spread'&&number(line)>0?'+':'')+(number(line)===null?String(line):String(number(line)))].filter(Boolean).join(' ');}
