// Deck view tab: the whole current deck on one page as a list, card images or overlapping stacks,
// grouped and sorted like the sidebar, with stats and history beside it. Clicking a card opens its
// details. Mode, grouping and sort are remembered per browser; the stats filters are shared with
// the sidebar.

const browsePrefs = (() => { try { return JSON.parse(localStorage.getItem('browse') || '{}'); } catch { return {}; } })();
browsePrefs.mode ??= 'stacks'; browsePrefs.group ??= 'type'; browsePrefs.sort ??= 'cmc';
const saveBrowsePrefs = () => { try { localStorage.setItem('browse', JSON.stringify(browsePrefs)); } catch {} };

// mana cost as symbols: colored pips, generic and anything else (hybrid, Phyrexian, X) as text
function manaEl(cost) {
  const box = el('span', 'mana');
  for (const [, sym] of (cost || '').matchAll(/\{([^}]+)\}/g))
    box.append(/^[WUBRGC]$/.test(sym) ? pipEl(sym.toLowerCase()) : el('span', 'sym', sym));
  return box;
}

const priceOf = n => usdOf(cardData[n] || {});
const browseSorts = {
  cmc: (a, b) => (deck.info[a]?.cmc ?? 0) - (deck.info[b]?.cmc ?? 0) || a.localeCompare(b),
  name: (a, b) => a.localeCompare(b),
  price: (a, b) => priceOf(b) - priceOf(a) || a.localeCompare(b),
  syn: (a, b) => (statFor(edh, b)?.syn ?? -9) - (statFor(edh, a)?.syn ?? -9) || a.localeCompare(b),
};
const textMatch = (n, q) => { const c = cardData[n]; return [n, c?.type_line, c && oracleOf(c)].some(t => norm(t || '').includes(q)); };
const ownClass = n => shortage(n) ? ' short' : isOwned(n) || deck.info[n]?.any ? '' : ' unowned';

let browseGen = 0;
async function renderBrowse() {
  const my = ++browseGen, d = deck;
  await lookup([...cmdrs(d), ...d.cards, ...d.maybe]);
  if (my !== browseGen || d !== deck) return;
  $('preview').style.display = 'none';
  renderBrowseHead(d);
  for (const b of $('bmode').children) b.classList.toggle('on', b.dataset.mode === browsePrefs.mode);

  const by = browsePrefs.group, q = norm($('bq').value), groups = {};
  const shown = n => (!deckFilter || cardData[n] && deckFilter.test(cardData[n])) && (!q || textMatch(n, q));
  const names = d.cards.filter(shown);
  renderFilter($('bfilter'), names.reduce((t, n) => t + qty(d, n), 0), deckFilter ? cmdrs(d).filter(n => cardData[n] && deckFilter.test(cardData[n])) : []);
  if (browsePrefs.sort !== 'added') names.sort(browseSorts[browsePrefs.sort] || browseSorts.cmc);
  for (const n of names) for (const g of groupers[by]({ cmc: 0, colors: [], ...d.info[n] }, n)) (groups[g] ??= []).push(n);

  const box = $('bcards');
  box.innerHTML = '';
  box.className = 'b' + browsePrefs.mode;
  if (!names.length) box.append(el('div', 'dim', d.cards.length ? 'No cards match.' : 'This deck is empty. Add cards above, from Search, or from Tune deck.'));
  for (const t of orderGroups(by, groups)) {
    if (!groups[t]) continue;
    const g = el('div', 'group');
    const h = el('h4');
    h.append(el('span', null, groupLabel(by, t)), el('span', null, groups[t].reduce((n, c) => n + qty(d, c), 0)));
    g.append(h);
    if (browsePrefs.mode === 'list') {
      const ul = el('ul');
      ul.append(...groups[t].map(n => listRow(n, cardButtons(n))));
      g.append(ul);
    } else g.append(...groups[t].map(n => browseCard(n)));
    box.append(g);
  }

  const mb = $('bmaybe');
  mb.innerHTML = '';
  if (d.maybe.length) {
    mb.append(el('h3', null, `Maybeboard (${d.maybe.length})`));
    const ul = el('ul', 'blistcols');
    ul.append(...d.maybe.map(n => listRow(n, maybeButtons(n))));
    mb.append(ul);
  }
  if ($('bstatsbox').open) statsInto($('bstats'));
  renderHistory($('bhistory'));
}

function renderBrowseHead(d) {
  const r = deckSummary(d), head = $('bhead');
  head.innerHTML = '';
  const art = el('div', 'bcmds');
  for (const n of cmdrs(d)) {
    const c = el('div', 'cmd'), img = el('img'), rm = el('button', null, 'Remove');
    img.src = big(d.info[n]?.img) || ''; img.alt = img.title = n;
    img.onclick = () => cardDetails(n);
    rm.onclick = () => { if (n === d.partner) setPartnerOf(d, null); else setCommanderOf(d, null); renderDeck(); loadEdh(); };
    c.append(img, rm);
    art.append(c);
  }
  if (!d.commander) art.append(el('div', 'empty', 'No commander yet: use ★ on a card, or "Commander" on a search result'));
  const info = el('div', 'binfo');
  const sel = el('select');
  sel.title = 'Switch deck';
  sel.append(...Object.keys(decks).sort().map(n => new Option(`${n} (${deckSize(decks[n])})`, n, false, n === d.name)));
  sel.onchange = () => openDeck(sel.value);
  const title = el('div', 'btitle');
  const pips = el('span', 'pips');
  if (d.commander) pips.append(...pipsOf(d.identity).map(pipEl));
  title.append(sel, pips);
  const facts = el('div', 'facts');
  const fact = (text, cls, tip) => { const f = el('span', cls, text); if (tip) f.title = tip; facts.append(f); };
  fact(`${r.size}/100 cards`, r.size === 100 ? 'ok' : r.size > 100 ? 'bad' : '');
  fact(`$${r.value.toFixed(0)} value`);
  fact(r.missing ? `${r.missing} not owned · $${r.missingUsd.toFixed(0)}` : 'all owned', r.missing ? '' : 'ok', 'Cards you don\'t own, and what they cost');
  if (r.gc) fact(`${r.gc} Game Changer${r.gc > 1 ? 's' : ''}`, '', r.cards.filter(c => c.game_changer).map(c => c.name).join('\n'));
  if (d.folder) fact(`folder: ${d.folder}`);
  if (d.theme) fact(`EDHREC theme: ${d.theme}`);
  const themes = el('div', 'themes');
  for (const t of topThemes(d, r.cards, 5)) {
    const a = el('a', 'filter' + (deckFilter?.label === t.label ? ' on' : ''), t.label);
    a.href = '#'; a.title = `${t.count} cards; show them`;
    a.onclick = e => { e.preventDefault(); showOnly(t.label, c => !isLand(c) && (c.tags || []).includes(t.label), t.s.query); };
    themes.append(a);
  }
  const acts = el('div', 'acts');
  const act = (label, fn, tip) => { const b = el('button', null, label); b.onclick = fn; if (tip) b.title = tip; acts.append(b); };
  act('Copy decklist', () => { $('export').click(); $('status').textContent = 'copied decklist'; });
  act('Copy unowned', () => $('exportmissing').click(), $('exportmissing').title);
  act('Tune', () => showView('tune'));
  act('Playtest', () => showView('play'));
  act('Rename', () => $('rendeck').click());
  info.append(title, facts, themes, acts);
  head.append(art, info);
}

// a sidebar-style row with the mana cost and price added; the name opens the card's details
function listRow(n, buttons) {
  const li = deckRow(n, { onName: () => cardDetails(n), buttons });
  const at = li.querySelector('.x');
  const price = priceOf(n);
  li.insertBefore(manaEl(cardData[n]?.mana_cost), at);
  li.insertBefore(el('span', 'price', price ? `$${price.toFixed(2)}` : ''), at);
  return li;
}

// card image for the Cards and Stacks modes; badges sit under the image, or (stacks, where only
// the title bar shows) on the art just below it
function browseCard(n) {
  const i = deck.info[n] || {}, c = el('div', 'dcard' + ownClass(n));
  const img = el('img');
  img.src = big(i.img) || ''; img.alt = n; img.loading = 'lazy';
  c.append(img);
  if (qty(deck, n) > 1) c.append(el('span', 'qty', `×${qty(deck, n)}`));
  c.title = n + (ownClass(n) === ' unowned' ? ' (not owned)' : ownClass(n) ? ` (${shortage(n)})` : '');
  c.onclick = () => cardDetails(n);
  if (browsePrefs.mode === 'stacks') { preview(c, i.img); return c; }
  const cap = el('div', 'cap'), s = statFor(edh, n), price = priceOf(n);
  if (ownClass(n) === ' unowned') cap.append(el('span', 'tag', 'not owned'));
  else if (ownClass(n)) { const t = el('span', 'tag warn', 'short'); t.title = shortage(n); cap.append(t); }
  if (s) cap.append(el('span', 'edh', `${s.syn >= 0 ? '+' : ''}${Math.round(s.syn * 100)}% syn`));
  if (price) cap.append(el('span', 'dim', `$${price.toFixed(2)}`));
  const acts = el('span', 'acts');
  for (const [label, title, fn, cls] of cardButtons(n)) {
    const b = el('button', 'x' + (cls ? ' ' + cls : ''), label);
    b.title = title;
    b.onclick = e => { e.stopPropagation(); fn(); };
    acts.append(b);
  }
  cap.append(acts);
  c.append(cap);
  return c;
}

// Details for one card: big image, rules text, ownership, EDHREC stats, its roles and strategies
// (click one to filter the deck by it), other decks running it, and the deck actions.
function cardDetails(name) {
  const c = cardData[name], i = deck.info[name] || {};
  if (!c) return;
  $('cdimg').src = large(i.img || small(c)) || '';
  const box = $('cdtext');
  box.innerHTML = '';
  const h = el('h3');
  h.append(el('span', null, name), manaEl(c.mana_cost));
  box.append(h, el('div', 'dim', c.type_line));
  for (const p of oracleOf(c).split('\n').filter(Boolean)) box.append(el('p', 'oracle', p));
  // the database lists the card's stats and then each face's, so single-faced cards repeat theirs
  const pt = [...new Set(c.power.map((p, k) => `${p}/${c.toughness[k]}`))];
  if (pt.length) box.append(el('div', 'dim', pt.join(' // ')));

  const facts = el('div', 'facts');
  facts.append(el('span', isOwned(name) ? 'ok' : '', isOwned(name) ? `You own ${ownedCount(name)}` : i.any ? 'Basic land' : 'Not owned'));
  if (shortage(name)) facts.append(el('span', 'warn', shortage(name)));
  if (usdOf(c)) facts.append(el('span', null, `$${usdOf(c).toFixed(2)}`));
  if (deck.commander) facts.append(el('span', 'accent', 'EDHREC: ' + describe(statFor(edh, name))));
  if (c.game_changer) facts.append(el('span', 'warn', 'Game Changer'));
  box.append(facts);

  const close = () => $('carddlg').close();
  const chip = (label, test, query) => {
    const b = el('button', 'chipbtn', label);
    b.title = 'Show the deck\'s cards with this';
    b.onclick = e => { e.preventDefault(); close(); showView('browse'); deckFilter = null; showOnly(label, test, query); };
    return b;
  };
  const chips = el('div', 'chips');
  for (const [label, role, , query] of ROLES) if (hasRole(c, role)) chips.append(chip(label, x => hasRole(x, role), query));
  for (const t of c.tags || []) chips.append(chip(t, x => (x.tags || []).includes(t), strategies[t]?.query));
  if (chips.children.length) box.append(el('h4', null, 'Roles and strategies'), chips);

  const others = decksWith(name).filter(x => x !== deck);
  if (others.length) {
    box.append(el('h4', null, `Also in ${others.length} deck${others.length > 1 ? 's' : ''}`));
    const list = el('div', 'chips');
    for (const x of others) {
      const b = el('button', 'chipbtn', x.name);
      b.onclick = e => { e.preventDefault(); close(); openDeck(x.name); };
      list.append(b);
    }
    box.append(list);
  }

  const buttons = deck.cards.includes(name) ? cardButtons(name) : deck.maybe.includes(name) ? maybeButtons(name) : [];
  if (buttons.length) {
    const acts = el('div', 'acts');
    for (const [, title, fn, cls] of buttons) {
      const b = el('button', cls, title);
      b.onclick = e => { e.preventDefault(); close(); fn(); };
      acts.append(b);
    }
    box.append(acts);
  }
  $('carddlg').showModal();
}
$('carddlg').onclick = e => { if (e.target === $('carddlg')) $('carddlg').close(); };  // click outside to close

for (const b of $('bmode').children) b.onclick = () => { browsePrefs.mode = b.dataset.mode; saveBrowsePrefs(); renderBrowse(); };
$('bgroup').value = browsePrefs.group;
$('bsort').value = browsePrefs.sort;
for (const [id, key] of [['bgroup', 'group'], ['bsort', 'sort']])
  $(id).onchange = () => { browsePrefs[key] = $(id).value; saveBrowsePrefs(); renderBrowse(); };
let bqTimer;
$('bq').oninput = () => { clearTimeout(bqTimer); bqTimer = setTimeout(renderBrowse, 150); };
$('bundo').onclick = undo;
