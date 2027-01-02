// Render only the sides from one saved book. A best price from another
// venue must never complete the pair or explain a historical probability.
import {fairOdds,number,odds,selection,venue} from './workspace-format.js';
import {node,pct} from './workspace-ui.js';
import {referenceComparisons} from './dashboard-price-evidence.js';
export function implied(american) {
  const value = number(american);
  if (value === null || Math.abs(value) < 100) return null;
  return value > 0 ? 100 / (value + 100) : -value / (100 - value);
}

export function strip(entries) {
  const list=node('dl',undefined,'price-strip');
  for (const [label,value] of entries) {
    const item=node('div');
    const amount=node('dd',value??'—');
    if (value==null) amount.setAttribute('aria-label','Not recorded');
    item.append(node('dt',label),amount);
    list.append(item);
  }
  return list;
}

export function bookPrices(reference={},identity={}) {
  const side=reference.selected_outcome||identity.side;
  const other={over:'under',under:'over',home:'away',away:'home'}[side];
  const label=(key,opposite)=>{
    const team=identity[key+'_team']||identity[key];
    const name=(key==='over'||key==='under')?key:team||(opposite?identity.opposite_label:identity.selection_label)||key;
    let line=number(identity.line);
    if (opposite&&identity.family==='spread'&&line!=null) line=-line;
    return name?selection({family:identity.family,selection_label:name,line}).replace(/^./,s=>s.toUpperCase()):opposite?'Opposite':'Selection';
  };
  const prices=referenceComparisons({...reference,selected_outcome:side}).map(row=>{
    const price=(entry,key)=>entry?.side===key&&key&&(!entry.venue||entry.venue===row.book)&&entry.price_american!=null?entry:null;
    return {...row,take:price(row.take,side),opposite:price(row.opposite,other)};
  });
  return {side,prices,first:label(side,false),second:label(other,true)};
}

const quote=price=>price?odds(price.price_american):null;
export function fairDetails(reference,identity,stage='Original') {
  const {prices,first,second}=bookPrices(reference,identity);
  const content=node('section',undefined,'fair-details');
  const selected=prices.find(item=>item.selected);
  const pair=[selected?.take,selected?.opposite].filter(Boolean);
  const provider=pair[0]?.provider||reference.provider;
  content.append(node('h4',[stage,venue(reference.book),provider&&('via '+(provider==='sportsgameodds'?'SportsGameOdds':provider))].filter(Boolean).join(' · ')));
  const a=implied(selected?.take?.price_american),b=implied(selected?.opposite?.price_american);
  const p=number(reference.probability);
  if (a&&b&&p!=null&&Math.abs(a/(a+b)-p)<1e-9) {
    content.append(node('p',first+' implies '+pct(a)+' and '+second+' implies '+pct(b)+'.'),
      node('p','No-vig win chance = '+pct(a)+' ÷ ('+pct(a)+' + '+pct(b)+') ≈ '+pct(p)+' · Fair odds '+fairOdds(reference.probability)));
  } else content.append(node('p',p==null?'No fair probability recorded.':'Saved fair chance '+pct(p)+'. The saved sides cannot reproduce this estimate.'));
  if (reference.selection_policy==='lowest-no-vig-two-trusted-books-2') {
    content.append(node('p','Predict used the lowest fair win probability among qualifying sportsbooks.'));
  } else if (reference.selection_policy) content.append(node('p','Saved selection policy · '+reference.selection_policy));
  for (const {book,take,opposite,probability,selected} of prices) {
    const row=node('section',undefined,'pair-candidate');
    row.dataset.book=book;
    const clocks=[take,opposite].map(price=>['source_at','received_at','checked_at'].flatMap((key,i)=>{
      const time=price?.[key];
      return time&&Number.isFinite(Date.parse(time))?[['Source','Received','Checked'][i]+' '+new Date(time).toISOString()]:[];
    }).join(' · '));
    row.append(node('strong',venue(book)+(selected?' · Selected':'')),
      strip([[first,quote(take)],[second,quote(opposite)],['Fair chance',probability==null?null:pct(probability)]]));
    if (clocks.some(Boolean)) {
      const timing=node('details');
      timing.append(node('summary','Quote times · UTC'));
      clocks.forEach((value,i)=>{if(value) timing.append(node('p',[first,second][i]+' · '+value));});
      row.append(timing);
    }
    content.append(row);
  }
  return content;
}

export function pairPanel(reference,identity,stage='Original',expandable=true) {
  const {prices,first,second}=bookPrices(reference,identity);
  const pair=prices.find(item=>item.selected);
  const panel=node('section',undefined,'pair-panel');
  const head=node('div',undefined,'pair-heading');
  head.append(node('strong',reference.book?venue(reference.book):'Sportsbook not recorded'),node('small',stage));
  panel.append(head);
  if (pair?.take||pair?.opposite||reference.probability!=null) {
    panel.append(strip([[first,quote(pair?.take)],[second,quote(pair?.opposite)],['No-vig odds',fairOdds(reference.probability)]]));
    if (reference.probability!=null) panel.append(node('small','Fair chance · '+pct(reference.probability)));
  }
  if (!pair?.take||!pair?.opposite) panel.append(node('p','The saved sportsbook pair is incomplete.'));
  if (expandable&&pair) {
    const detail=node('details');
    detail.append(node('summary','Fair odds'),fairDetails(reference,identity,stage));
    panel.append(detail);
  }
  return panel;
}
