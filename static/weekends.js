'use strict';
const $ = id => document.getElementById(id);
// Page language, chosen by the server (?lang=, cookie or browser): Italian or English.
const LANG = document.documentElement.lang === 'en' ? 'en' : 'it';
const LOCALE = LANG === 'en' ? 'en-GB' : 'it-IT';
const tr = (it, en) => LANG === 'en' ? en : it;
const days = tr(['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom'], ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']);
const NO_BUDGET = 100000;
// Contrail design system: icon sprite, segmented thumbs, dialogs and tooltips;
// Contrail Web: the filters drawer on narrow screens.
if (window.Contrail) Contrail.init(document);
if (window.ContrailWeb) ContrailWeb.init(document);
// Theme: light by default, or dark, or the system setting. The choice is kept in this browser.
{
  const root = document.documentElement;
  $('theme-choice').value = root.hasAttribute('data-theme') ? root.dataset.theme : 'auto';
  $('theme-choice').onchange = event => {
    const theme = event.target.value;
    if (window.Contrail) Contrail.setTheme(theme); else if (theme === 'auto') root.removeAttribute('data-theme'); else root.dataset.theme = theme;
    try { localStorage.setItem('flight-finder-theme', theme); } catch { /* storage optional */ }
  };
}
const icon = (name, size = '') => `<svg class="ct-icon${size ? ' ct-icon--' + size : ''}" aria-hidden="true" focusable="false"><use href="#ct-icon-${name}"></use></svg>`;
let jobId = null, pollTimer = null, offset = 0, rendering = '';
let restorePending = true, rechecking = false, pollSequence = 0;
let airportLabels = {};
let resultView = null, resultJob = null, focusResult = '', filterTimer;
const filterFields = {max_price:'filter-price',min_hours:'filter-hours',origin:'filter-origin',destination:'filter-destination',airline:'filter-airline',home_before:'filter-home',deal:'filter-deal'};
// Google price insights: which detail panels are open and the legs already asked,
// kept across the re-renders of a running search.
const openInsights = new Set(), legInsights = new Map();
function resultQuery() {
  const params = new URLSearchParams({sort:$('result-sort').value,offset});
  for (const [key,id] of Object.entries(filterFields)) if ($(id).value && !$(id).disabled) params.set(key,$(id).value);
  const excluded = [...$('excluded-options').querySelectorAll('input:checked')].map(el=>el.value);
  if (excluded.length) params.set('exclude',excluded.join(','));
  if (focusResult) params.set('focus',focusResult);
  return params.toString();
}
const airportInfo = code => airportLabels[code] || {city:code,name:tr('Aeroporto ','Airport ')+code};
const flag = code => {
  const country = airportInfo(code).country;
  return /^[a-z]{2}$/.test(country || '') ? `<img class="flag" src="/static/flags/${country}.png" alt="" width="20" height="15">` : '';
};
// One option per city; the value lists its airports (e.g. "LGW,LTN,STN").
function cityOptions(codes) {
  const cities = new Map();
  for (const code of codes) {
    const city = airportInfo(code).city;
    cities.set(city, [...(cities.get(city) || []), code]);
  }
  return [...cities].map(([city,list]) => [list.sort().join(','), `${city} (${list.join(', ')})`]).sort((a,b)=>a[1].localeCompare(b[1],LANG));
}
const shortDay = iso => new Date(iso.slice(0,10)+'T12:00:00').toLocaleDateString(LOCALE,{weekday:'short',day:'numeric',month:'short'});
const money = n => new Intl.NumberFormat(LOCALE, {style:'currency',currency:'EUR',maximumFractionDigits:n % 1 ? 2 : 0}).format(n);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const duration = minutes => `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`;
const countLabel = (n, single, plural) => `${n} ${n === 1 ? single : plural}`;
const tripLabel = spec => spec.trip_type === 'one_way' ? tr('solo andata','one way') : tr('andata e ritorno','return');
const localTime = iso => iso.slice(11,16);
const localDay = iso => new Date(iso.slice(0,10) + 'T12:00:00').toLocaleDateString(LOCALE, {weekday:'short',day:'numeric',month:'short'});

const nightsBetween = (a, b) => Math.round((new Date(b.slice(0,10)+'T12:00:00') - new Date(a.slice(0,10)+'T12:00:00')) / 864e5);
function renderCalendar(items) {
  if (!items.length) return '';
  const byDay = new Map();
  for (const item of items) {
    const key = item.date.slice(0,10);
    if (!byDay.has(key)) byDay.set(key, []);
    byDay.get(key).push(item);
  }
  const best = [...byDay.values()].map(list => Math.min(...list.map(x => x.price)));
  const lo = Math.min(...best), hi = Math.max(...best);
  const tier = p => hi === lo || p <= lo + (hi-lo)/3 ? 'cheap' : p <= lo + 2*(hi-lo)/3 ? 'mid' : 'high';
  const keys = [...byDay.keys()].sort();
  const months = [];
  for (let d = new Date(keys[0]+'T12:00:00'); d <= new Date(keys.at(-1)+'T12:00:00'); d.setMonth(d.getMonth()+1, 1)) months.push([d.getFullYear(), d.getMonth()]);
  const pad = n => String(n).padStart(2,'0');
  const weekdays = tr(['lun','mar','mer','gio','ven','sab','dom'],['mon','tue','wed','thu','fri','sat','sun']).map(w => `<span class="cal-wd">${w}</span>`).join('');
  const html = months.map(([y, m]) => {
    const first = new Date(y, m, 1, 12), days = new Date(y, m+1, 0).getDate();
    const cells = Array.from({length:(first.getDay()+6)%7}, () => '<span class="cal-empty"></span>');
    for (let day = 1; day <= days; day++) {
      const key = `${y}-${pad(m+1)}-${pad(day)}`, list = byDay.get(key);
      if (!list) { cells.push(`<span class="cal-day cal-none"><b>${day}</b></span>`); continue; }
      list.sort((a,b) => a.price - b.price);
      const top = list[0], isBest = top.price === lo;
      const nights = top.return_date ? nightsBetween(top.date, top.return_date) : null;
      const sub = list.length > 1 ? `${list.length} ${tr('ritorni','returns')}` : nights === null ? tr('solo andata','one way') : nights === 0 ? tr('in giornata','same day') : `${nights} ${nights === 1 ? tr('notte','night') : tr('notti','nights')}`;
      const tip = list.map(x => `${localDay(x.date)}${x.return_date ? ' → '+localDay(x.return_date) : ''}: ${money(x.price)}`).join('\n');
      cells.push(`<span class="cal-day cal-${tier(top.price)}${isBest ? ' cal-best' : ''}" title="${escapeHTML(tip)}"><b>${day}</b><strong>${money(top.price)}</strong><small>${sub}</small>${isBest ? '<span class="ct-badge ct-badge--highlight cal-top">top</span>' : ''}</span>`);
    }
    const title = first.toLocaleDateString(LOCALE, {month:'long', year:'numeric'});
    return `<section class="cal-month"><h4>${title}</h4><div class="cal-grid">${weekdays}${cells.join('')}</div></section>`;
  }).join('');
  const legend = `<div class="cal-legend"><span><i class="cal-cheap"></i>${tr('più economico','cheapest')}</span><span><i class="cal-mid"></i>${tr('nella media','average')}</span><span><i class="cal-high"></i>${tr('più caro','most expensive')}</span><span class="cal-hint">${tr('Prezzo minimo per giorno di partenza · passa sopra un giorno per vedere i ritorni','Lowest price per departure day · hover over a day to see the returns')}</span></div>`;
  return legend + `<div class="cal-months">${html}</div>`;
}
const dateISO = value => `${value.getFullYear()}-${String(value.getMonth()+1).padStart(2,'0')}-${String(value.getDate()).padStart(2,'0')}`;
const addDays = (iso, n) => { const d = new Date(iso+'T12:00:00'); d.setDate(d.getDate()+n); return dateISO(d); };
function error(message) { $('error').textContent = message; $('error').hidden = !message; }
function safeLink(url) {
  try { const u = new URL(url); return u.protocol === 'https:' && u.hostname === 'www.google.com' ? u.href : '#'; }
  catch { return '#'; }
}
async function api(path, method='GET', body) {
  const response = await fetch(path, {method, headers:{'Content-Type':'application/json'},
    ...(body === undefined ? {} : {body: JSON.stringify(body)})});
  const data = await response.json();
  if (!response.ok) { const failure = new Error(data.error || tr('Qualcosa è andato storto. Riprova.','Something went wrong. Please try again.')); failure.status = response.status; throw failure; }
  return data;
}

// Airports
const selectedAirports = {
  origins: new Map([['VCE',tr('Venezia','Venice')],['TSF','Treviso']]), destinations: new Map()
};
// A whole country is one entry, keyed "@" + ISO code, holding its airports.
function renderAirports(kind) {
  $(kind+'-chips').innerHTML = [...selectedAirports[kind]].map(([code,name]) => name.codes
    ? `<button type="button" class="ct-chip ct-chip--input airport-chip" data-code="${escapeHTML(code)}" aria-label="${tr('Rimuovi','Remove')} ${escapeHTML(name.name)}" title="${escapeHTML(name.cities.join(', '))}"><img class="flag" src="/static/flags/${escapeHTML(name.country)}.png" alt="" width="20" height="15"><strong>${escapeHTML(name.name)}</strong><span class="ct-tag">${name.codes.length} ${tr('aeroporti','airports')}</span>${icon('x-circle')}</button>`
    : `<button type="button" class="ct-chip ct-chip--input airport-chip" data-code="${escapeHTML(code)}" aria-label="${tr('Rimuovi','Remove')} ${escapeHTML(name)}"><strong>${escapeHTML(name)}</strong>${name === code ? '' : `<span class="ct-tag">${escapeHTML(code)}</span>`}${icon('x-circle')}</button>`).join('');
  if (kind === 'destinations') {
    const groups = [...selectedAirports.destinations.values()].filter(item => item.codes);
    $('country-preview').hidden = !groups.length;
    $('country-list').replaceChildren(...groups.map(group => {
      const row = document.createElement('p');
      row.textContent = group.name + ' · ' + group.cities.join(', ');
      return row;
    }));
  }
}
const destinationCodes = () => [...new Set([...selectedAirports.destinations].flatMap(([code,name]) => name.codes || [code]))];
function addCountry(hit) {
  const codes = hit.airports.map(a => a.code);
  if (new Set([...destinationCodes(), ...codes]).size > 200) return error(tr('Hai raggiunto il numero massimo di aeroporti.','You have reached the maximum number of airports.'));
  const map = selectedAirports.destinations;
  codes.forEach(code => map.delete(code));  // the country already includes them
  map.set('@'+hit.country, {name:hit.city, country:hit.country, codes, cities:hit.airports.map(a => a.city + ' (' + a.code + ')')});
  renderAirports('destinations');
}
function addAirport(kind, airport) {
  const map = selectedAirports[kind];
  if (kind === 'destinations' && destinationCodes().includes(airport.code)) return;
  if (!map.has(airport.code) && (kind === 'origins' ? map.size >= 10 : destinationCodes().length >= 200)) return error(tr('Hai raggiunto il numero massimo di aeroporti.','You have reached the maximum number of airports.'));
  map.set(airport.code, airport.city || airport.name || airport.code);
  renderAirports(kind);
}
// Keep the smaller catalog available. IATA includes airports without scheduled flights.
function countryOptions(country) {
  const all = [...country.airports, ...country.extra];
  const options = [];
  if (!country.iata_only && country.airports.length <= 200) {
    options.push({...country, scope:tr('Catalogo voli','Flight catalog')});
  }
  if (country.extra.length || !options.length) {
    const parts = Math.ceil(all.length / 200);
    for (let i=0; i<parts; i++) {
      const part = parts > 1 ? ' · ' + (i+1) + '/' + parts : '';
      const scope = tr('Codici IATA, voli da verificare','IATA codes, flights unverified') + part;
      options.push({...country, scope, airports:all.slice(i*200,(i+1)*200)});
    }
  }
  return options;
}
const fold = text => text.normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
const countryNames = new Intl.DisplayNames([LANG],{type:'region'});
let countryCatalog = {key:null, list:[]};
async function countryHits(q) {
  const key = [...selectedAirports.origins.keys()].join(',');
  if (countryCatalog.key !== key) {
    const data = await api('/api/countries?origins='+encodeURIComponent(key));
    countryCatalog = {key, list:Object.entries(data.countries).map(([country,entry]) => ({country, city:countryNames.of(country.toUpperCase()), ...entry}))};
  }
  const needle = fold(q);
  return countryCatalog.list.filter(c => fold(c.city).startsWith(needle) || c.country === needle)
    .sort((a,b) => a.city.localeCompare(b.city,LANG)).slice(0,3).flatMap(countryOptions);
}
for (const kind of ['origins','destinations']) {
  const input = $(kind+'-query'), suggestions = $(kind+'-suggestions');
  let timer, sequence = 0, hits = [], active = -1;
  const close = () => { sequence++; suggestions.hidden = true; input.setAttribute('aria-expanded','false'); input.removeAttribute('aria-activedescendant'); active = -1; };
  const choose = hit => { hit.airports ? addCountry(hit) : addAirport(kind,hit); input.value = ''; close(); input.focus(); };
  $(kind+'-chips').onclick = event => {
    const button = event.target.closest('[data-code]'); if (!button) return;
    selectedAirports[kind].delete(button.dataset.code); renderAirports(kind);
  };
  suggestions.onclick = event => { const button = event.target.closest('[data-index]'); if (button) choose(hits[Number(button.dataset.index)]); };
  input.oninput = () => {
    clearTimeout(timer); close();
    const q = input.value.trim(), current = sequence;
    if (q.length < 2) return;
    timer = setTimeout(async () => {
      try {
        const data = await api('/api/airports?q='+encodeURIComponent(q));
        if (sequence !== current || input.value.trim() !== q) return;
        const countries = kind === 'destinations' ? await countryHits(q).catch(() => []) : [];
        if (sequence !== current || input.value.trim() !== q) return;
        const chosen = kind === 'destinations' ? new Set(destinationCodes()) : selectedAirports[kind];
        hits = [...countries.filter(c => !selectedAirports[kind].has('@'+c.country)), ...data.airports.filter(a => !chosen.has(a.code))];
        suggestions.innerHTML = hits.map((a,i) => `<button type="button" class="ct-menu__item suggestion" role="option" aria-selected="false" id="${kind}-option-${i}" data-index="${i}"><span class="suggestion__icon">${icon(a.airports ? 'globe-hemisphere-west' : 'airplane-tilt')}</span><span class="suggestion__text"><span class="suggestion__title">${escapeHTML(a.city || a.name)}</span><small>${a.airports ? escapeHTML(a.scope + ' · ' + countLabel(a.airports.length,tr('aeroporto','airport'),tr('aeroporti','airports'))) : escapeHTML(a.name)}</small></span>${a.airports ? `<img class="flag" src="/static/flags/${escapeHTML(a.country)}.png" alt="" width="20" height="15">` : `<span class="ct-tag">${escapeHTML(a.code)}</span>`}</button>`).join('');
        suggestions.hidden = !hits.length; input.setAttribute('aria-expanded',String(!!hits.length));
      } catch { close(); }
    },200);
  };
  input.onkeydown = event => {
    if (event.key === 'Escape') { close(); return; }
    if (['ArrowDown','ArrowUp'].includes(event.key) && !suggestions.hidden) {
      event.preventDefault(); active = (active + (event.key === 'ArrowDown' ? 1 : -1) + hits.length) % hits.length;
      suggestions.querySelectorAll('[role=option]').forEach((el,i) => el.setAttribute('aria-selected',String(i === active)));
      input.setAttribute('aria-activedescendant',kind+'-option-'+active); return;
    }
    if (event.key === 'Backspace' && !input.value && selectedAirports[kind].size) {
      selectedAirports[kind].delete([...selectedAirports[kind].keys()].at(-1)); renderAirports(kind); return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      if (!suggestions.hidden) return choose(hits[Math.max(active,0)]);
      const codes = input.value.toUpperCase().trim().split(/[\s,;]+/);
      if (codes.every(code => /^[A-Z0-9]{3}$/.test(code))) { codes.forEach(code => addAirport(kind,{code})); input.value = ''; close(); }
      else error(tr('Scegli un aeroporto tra quelli suggeriti.','Choose one of the suggested airports.'));
    }
  };
  document.addEventListener('click', event => { if (!$(kind+'-picker').contains(event.target)) close(); });
  $(kind+'-picker').addEventListener('click', event => { if (!event.target.closest('button')) input.focus(); });
  renderAirports(kind);
}

// Trip type and date mode as Contrail segmented controls over the hidden selects.
function syncSegmented() {
  document.querySelectorAll('.ct-segmented[data-target]').forEach(group => {
    const value = $(group.dataset.target).value;
    const inputs = [...group.querySelectorAll('input')];
    inputs.forEach(input => { input.checked = input.value === value; });
    group.style.setProperty('--index', Math.max(0, inputs.findIndex(input => input.checked)));
  });
}
document.querySelectorAll('.ct-segmented[data-target]').forEach(group => group.addEventListener('change', event => {
  const choice = event.target.value;
  $(group.dataset.target).value = choice;
  if (group.dataset.target === 'date-mode' && choice === 'fixed' && $('end-date').value > addDays($('start-date').value,14)) $('end-date').value = addDays($('start-date').value,3);
  updateModes();
}));

// Steppers (travelers, nights): − and + around the number inputs.
document.addEventListener('click', event => {
  const button = event.target.closest('[data-step]'); if (!button) return;
  const input = $(button.dataset.step);
  input.value = Math.min(Number(input.max), Math.max(Number(input.min), (Number(input.value) || 0) + Number(button.dataset.delta)));
  input.dispatchEvent(new Event('input', {bubbles: true}));
});

// Travelers
function travelersSummary() {
  const n = id => Number($(id).value) || 0;
  const people = [countLabel(n('adults'),tr('adulto','adult'),tr('adulti','adults'))];
  if (n('children')) people.push(countLabel(n('children'),tr('bambino','child'),tr('bambini','children')));
  if (n('infants')) people.push(countLabel(n('infants'),tr('neonato','infant'),tr('neonati','infants')));
  $('travelers-summary').textContent = `${people.join(', ')} · ${$('seat').selectedOptions[0].textContent}`;
}
$('travelers').addEventListener('input', travelersSummary);
$('travelers').addEventListener('change', travelersSummary);

for (const [id, selected] of [['departure-days',4],['return-days',6]]) {
  $(id).innerHTML = days.map((d,i) => `<label class="ct-chip day-chip"><input type="checkbox" class="ct-visually-hidden" value="${i}" ${i === selected ? 'checked' : ''}>${d}</label>`).join('');
}
const today = dateISO(new Date());
$('start-date').value = addDays(today,1); $('start-date').min = today;
$('end-date').value = addDays(today,31); $('end-date').min = today;
function showFields(id, show) {
  $(id).hidden = !show;
  $(id).querySelectorAll('input,select').forEach(el => el.disabled = !show);
}
function updateModes() {
  const round = $('trip-type').value === 'round_trip', flexible = $('date-mode').value === 'flexible';
  showFields('end-field',round || flexible);
  showFields('nights-fields',round && flexible);
  showFields('return-fields',round);
  showFields('return-airport-fields',round);
  showFields('return-arrival-fields',round);
  showFields('return-duration-fields',round);
  showFields('min-hours-field',round);
  showFields('departure-days',flexible);
  showFields('return-days',round && flexible);
  showFields('destinations-picker',!$('anywhere').checked);
  showFields('destination-set-field',$('anywhere').checked);
  $('return-departure').disabled = !round || $('anywhere').checked;
  if ($('anywhere').checked) $('return-departure').value = 'same';
  $('start-label').textContent = flexible ? tr('Dal','From') : tr('Partenza','Departure');
  $('end-label').textContent = flexible ? tr('Al','To') : tr('Ritorno','Return');
  $('period-hint').textContent = flexible ? (round
    ? tr('Confrontiamo tutte le partenze e i ritorni possibili in questo periodo, nei giorni e con le notti che scegli.','We compare every possible departure and return in this period, on the days and with the nights you choose.')
    : tr('Confrontiamo tutte le partenze possibili in questo periodo, nei giorni che scegli.','We compare every possible departure in this period, on the days you choose.')) : '';
  $('period-hint').hidden = !flexible;
  $('budget-label').textContent = round ? tr('Budget A/R','Return budget') : 'Budget';
  $('deadline-label').textContent = round ? tr('A casa entro le (giorno del ritorno)','Home by (day of return)') : tr('Arrivo entro le (giorno della partenza)','Arrival by (day of departure)');
  syncSegmented();
}
$('anywhere').onchange = updateModes;
$('preset-weekend').onclick = () => {
  $('trip-type').value = 'round_trip'; $('date-mode').value = 'flexible';
  for (const [id,day] of [['departure-days',4],['return-days',6]]) $(id).querySelectorAll('input').forEach(el => el.checked = Number(el.value) === day);
  $('min-nights').value = '2'; $('max-nights').value = '2';
  for (const prefix of ['departure','return']) { $(prefix+'-min').value = '17:00'; $(prefix+'-max').value = '23:59'; }
  updateModes();
};
$('preset-anytime').onclick = () => {
  document.querySelectorAll('.days input').forEach(el => el.checked = true);
  for (const prefix of ['departure','return']) { $(prefix+'-min').value = '00:00'; $(prefix+'-max').value = '23:59'; }
};
function restoreForm(spec) {
  for (const kind of ['origins','destinations']) {
    selectedAirports[kind] = new Map(spec[kind].map(code => [code, airportLabels[code]?.city || code])); renderAirports(kind);
  }
  for (const key of ['start_date','end_date','departure_min','departure_max','return_min','return_max','min_nights','max_nights','budget','adults','children','max_stops','return_airport','baggage','airline_mode']) $(key.replaceAll('_','-')).value = spec[key];
  const defaults = {destination_set:'real',trip_type:'round_trip',date_mode:'flexible',return_departure:'same',seat:'economy',infants:0,departure_arrival_min:'00:00',departure_arrival_max:'23:59',return_arrival_min:'00:00',return_arrival_max:'23:59'};
  for (const [key,defaultValue] of Object.entries(defaults)) $(key.replaceAll('_','-')).value = spec[key] ?? defaultValue;
  for (const [id,key] of [['departure-days','departure_days'],['return-days','return_days']]) $(id).querySelectorAll('input').forEach(el => el.checked = spec[key].includes(Number(el.value)));
  for (const [id,key] of [['self-transfer','allow_self_transfer'],['airport-change','allow_airport_change'],['exclude-basic-economy','exclude_basic_economy'],['schengen-transfers','schengen_transfers_only']]) $(id).checked = !!spec[key];
  $('final-arrival').value = spec.final_arrival_max || ''; $('min-hours').value = spec.min_destination_hours;
  $('airlines').value = (spec.airlines || []).join(', '); $('anywhere').checked = !spec.destinations.length;
  for (const prefix of ['departure','return']) {
    $(prefix+'-duration-min').value = (spec[prefix+'_duration_min'] || 0)/60;
    const max = spec[prefix+'_duration_max'] ?? 4320;
    $(prefix+'-duration-max').value = max === 4320 ? '' : max/60;
  }
  $('min-layover').value = spec.min_layover_minutes || 0;
  $('max-layover').value = (spec.max_layover_minutes ?? 4320) === 4320 ? '' : spec.max_layover_minutes;
  if (spec.budget === NO_BUDGET) $('budget').value = '';
  updateModes(); travelersSummary();
}
function values() {
  const num = (id,fallback=0) => $(id).value === '' ? fallback : Number($(id).value);
  for (const kind of ['origins','destinations']) {
    if (kind === 'destinations' && $('anywhere').checked) continue;
    const text = $(kind+'-query').value.trim();
    if (text) {
      const codes = text.toUpperCase().split(/[\s,;]+/);
      if (!codes.every(code => /^[A-Z0-9]{3}$/.test(code))) throw new Error(tr('Scegli gli aeroporti tra quelli suggeriti prima di cercare.','Choose the airports from the suggestions before searching.'));
      codes.forEach(code => addAirport(kind,{code})); $(kind+'-query').value = '';
    }
  }
  if (!selectedAirports.origins.size) throw new Error(tr('Da dove parti? Aggiungi almeno un aeroporto.','Where are you leaving from? Add at least one airport.'));
  const round = $('trip-type').value === 'round_trip', flexible = $('date-mode').value === 'flexible';
  const spec = {
    origins:[...selectedAirports.origins.keys()],destinations:$('anywhere').checked ? [] : destinationCodes(),
    trip_type:$('trip-type').value, date_mode:$('date-mode').value,destination_set:$('destination-set').value,
    start_date:$('start-date').value, end_date:round || flexible ? $('end-date').value : $('start-date').value,
    departure_days:[...$('departure-days').querySelectorAll('input:checked')].map(el => Number(el.value)),
    return_days:[...$('return-days').querySelectorAll('input:checked')].map(el => Number(el.value)),
    min_nights:round && flexible ? num('min-nights') : 2, max_nights:round && flexible ? num('max-nights') : 2,
    budget:num('budget',NO_BUDGET), adults:num('adults'),children:num('children'),infants:num('infants'),max_stops:num('max-stops'),
    return_airport:round ? $('return-airport').value : 'same',return_departure:round ? $('return-departure').value : 'same',
    baggage:$('baggage').value,seat:$('seat').value,airline_mode:$('airline-mode').value,airlines:$('airlines').value,
    allow_self_transfer:$('self-transfer').checked,allow_airport_change:$('airport-change').checked,exclude_basic_economy:$('exclude-basic-economy').checked,schengen_transfers_only:$('schengen-transfers').checked,
    final_arrival_max:$('final-arrival').value || null,min_destination_hours:round ? num('min-hours') : 0,
    min_layover_minutes:num('min-layover'),max_layover_minutes:num('max-layover',4320)
  };
  for (const prefix of ['departure','return']) {
    for (const bound of ['min','max']) {
      spec[prefix+'_'+bound] = $(prefix+'-'+bound).value;
      spec[prefix+'_arrival_'+bound] = $(prefix+'-arrival-'+bound).value || (bound === 'min' ? '00:00' : '23:59');
      spec[prefix+'_duration_'+bound] = num(prefix+'-duration-'+bound,bound === 'min' ? 0 : 72)*60;
    }
  }
  if (!round) { spec.return_min='00:00';spec.return_max='23:59';spec.return_arrival_min='00:00';spec.return_arrival_max='23:59';spec.return_duration_min=0;spec.return_duration_max=4320; }
  if (!$('anywhere').checked && !spec.destinations.length) throw new Error(tr('Dove vuoi andare? Aggiungi una destinazione oppure scegli Ovunque.','Where do you want to go? Add a destination or choose Anywhere.'));
  return spec;
}

// One click: validate and start.
$('trip-form').onsubmit = async event => {
  event.preventDefault(); error('');
  if (rechecking) return error(tr('Attendi la fine dell’aggiornamento del prezzo.','Wait for the price update to finish.'));
  $('plan-button').disabled = true; $('plan-button').setAttribute('aria-busy','true');
  try {
    const body = values();
    await api('/api/search/plan','POST',body);
    const data = await api('/api/search/jobs','POST',body);
    jobId = data.id; offset = 0; rendering = ''; restorePending = false;
    resetResultFilters(); resultView = null; focusResult = '';
    $('result-feedback').textContent = '';
    try { localStorage.setItem('flight-finder-job',jobId); } catch { /* storage optional */ }
    history.replaceState(null,'',`?ricerca=${jobId}`);
    setSearchOpen(false);
    await poll(); $('progress-panel').scrollIntoView({behavior:'smooth',block:'start'});
  } catch(e) { error(e.message); }
  finally { $('plan-button').disabled = false; $('plan-button').removeAttribute('aria-busy'); }
};
updateModes(); travelersSummary();
// Narrow screens: once there are results the form folds into a summary.
function setSearchOpen(open) {
  document.body.classList.toggle('search-open', open);
  $('edit-search').setAttribute('aria-expanded', String(open));
}
$('edit-search').onclick = () => setSearchOpen(!document.body.classList.contains('search-open'));

const states = tr(
  {running:'Stiamo cercando i voli migliori…',cancelling:'Ci fermiamo…',cancelled:'Ricerca fermata',blocked:'Ricerca in pausa',interrupted:'Ricerca interrotta',complete:'Ricerca completata'},
  {running:'Searching for the best flights…',cancelling:'Stopping…',cancelled:'Search stopped',blocked:'Search paused',interrupted:'Search interrupted',complete:'Search complete'});
// The server measures the pace of this search; before its first requests it
// has no estimate yet (eta_seconds is null).
function remaining(job) {
  if (job.eta_seconds == null) return tr('qualche minuto','a few minutes');
  const minutes = Math.ceil(job.eta_seconds / 60);
  return minutes <= 1 ? tr('meno di un minuto','less than a minute') : tr(`circa ${minutes} minuti`,`about ${minutes} minutes`);
}
async function poll() {
  clearTimeout(pollTimer);
  if (!jobId || rechecking) return;
  const sequence = ++pollSequence, currentJobId = jobId, query = resultQuery();
  $('results-panel').setAttribute('aria-busy','true');
  try {
    const job = await api(`/api/search/jobs/${jobId}?${query}`);
    if (sequence !== pollSequence || currentJobId !== jobId || rechecking) return;
    airportLabels = job.airports || {};
    resultJob = job; offset = job.offset;
    syncResultFilters(job);
    syncExport(job);
    $('filter-error').hidden = true;
    if (resultView === null) resultView = job.plan.candidate_count > 1 ? 'destinations' : 'trips';
    if (restorePending) { restorePending = false; restoreForm(job.request); }
    const running = ['running','cancelling'].includes(job.status);
    $('features').hidden = true; document.body.classList.add('has-results');
    $('progress-panel').hidden = job.status === 'complete'; $('results-panel').hidden = false;
    $('progress-panel').dataset.status = job.status;
    $('status-label').textContent = states[job.status] || job.status;
    $('progress').max = job.total || 1; $('progress').value = job.completed;
    const found = countLabel(job.result_count,tr('viaggio trovato','trip found'),tr('viaggi trovati','trips found'));
    $('progress-text').textContent = running
      ? tr(`${found} finora · ancora ${remaining(job)}`,`${found} so far · ${remaining(job)} left`)
      : found;
    $('current').textContent = running && job.current ? tr('Ora: ','Now: ') + job.current.replace(/\b[A-Z0-9]{3}\b/g,code => airportLabels[code]?.city || code) : '';
    const r = job.request;
    const travelers = countLabel(r.adults+r.children+r.infants,tr('viaggiatore','traveler'),tr('viaggiatori','travelers'));
    $('job-summary').textContent = `${r.origins.map(code=>airportInfo(code).city).join(' + ')} → ${r.destinations.length ? r.destinations.map(code=>airportInfo(code).city).join(', ') : tr('ovunque','anywhere')} · ${localDay(r.start_date)}${r.start_date === r.end_date ? '' : ' – '+localDay(r.end_date)} · ${travelers}`;
    $('search-summary-text').textContent = $('job-summary').textContent;
    $('issues').textContent = job.issues.join(' '); $('issues').hidden = !job.issues.length;
    $('cancel').hidden = !running;
    $('cancel').disabled = job.status === 'cancelling';
    $('resume').hidden = !['cancelled','blocked','interrupted'].includes(job.status);
    const oneWay = r.trip_type === 'one_way';
    $('results-heading').textContent = job.filtered_count
      ? tr(`${countLabel(job.filtered_count,'viaggio','viaggi')} ${oneWay ? 'di sola andata' : 'andata e ritorno'}`,
        countLabel(job.filtered_count,oneWay ? 'one-way trip' : 'return trip',oneWay ? 'one-way trips' : 'return trips'))
      : (running ? tr('Cerchiamo…','Searching…') : tr('Nessun viaggio','No trips'));
    $('result-note').textContent = `${job.status === 'complete' ? '' : tr('I risultati si aggiornano mentre cerchiamo. ','Results update while we search. ')}${tr(`Prezzi totali per ${travelers}, orari locali.`,`Total prices for ${travelers}, local times.`)}`;
    $('calendar-panel').hidden = !(job.calendar?.length > 1);
    $('calendar').innerHTML = renderCalendar(job.calendar || []);
    const calendar = job.calendar || [];
    $('calendar-hint').textContent = calendar.length ? tr(
      `Da ${money(Math.min(...calendar.map(x => x.price)))} · ${countLabel(new Set(calendar.map(x => x.date.slice(0,10))).size,'giorno di partenza','giorni di partenza')}`,
      `From ${money(Math.min(...calendar.map(x => x.price)))} · ${countLabel(new Set(calendar.map(x => x.date.slice(0,10))).size,'departure day','departure days')}`) : '';
    const version = `${job.updated_at}|${query}|${resultView}|${job.results.map(x=>x.needs_recheck).join(',')}`;
    if (rendering !== version) {
      rendering = version;
      renderExploration(job);
    }
    if (focusResult) {
      const target = job.focused_id && document.querySelector(`#results [data-id="${CSS.escape(job.focused_id)}"]`);
      focusResult = '';
      if (target) {
        target.classList.add('trip-focused'); target.tabIndex = -1;
        target.scrollIntoView({behavior:'smooth',block:'start'}); target.focus({preventScroll:true});
      } else $('result-feedback').textContent = tr('Questo viaggio non è più tra i risultati.','This trip is no longer among the results.');
    }
    if (running) pollTimer = setTimeout(poll,2500);
    else if (job.status === 'complete') pollTimer = setTimeout(poll,30000);
  } catch(e) {
    if (sequence !== pollSequence || currentJobId !== jobId) return;
    if ($('results-panel').hidden) error(e.message);
    $('filter-error').textContent = e.message; $('filter-error').hidden = false;
    if (e.status === 404) {
      jobId = null; restorePending = false;
      $('results-panel').hidden = true; $('progress-panel').hidden = true; $('features').hidden = false; error('');
      document.body.classList.remove('has-results');
      try { localStorage.removeItem('flight-finder-job'); } catch { /* storage optional */ }
      history.replaceState(null,'',location.pathname);
      return;
    }
    if (e.status !== 400) pollTimer = setTimeout(poll, 10000);
  } finally { if (sequence === pollSequence) $('results-panel').setAttribute('aria-busy','false'); }
}

// Result filters
function syncOptions(id, options, allLabel) {
  const el = $(id), value = el.value;
  const markup = '<option value="">' + allLabel + '</option>' + options.map(([code,label])=>`<option value="${escapeHTML(code)}">${escapeHTML(label)}</option>`).join('');
  if (el.dataset.options !== markup) {
    el.innerHTML = markup; el.dataset.options = markup;
    if (value && !options.some(([code])=>code === value)) el.add(new Option(value,value));
    el.value = value;
  }
}
function syncResultFilters(job) {
  const f = job.facets, names = codes => codes.map(code=>[code,`${airportInfo(code).city} (${code})`]).sort((a,b)=>a[1].localeCompare(b[1],LANG));
  syncOptions('filter-origin',names(f.origins),tr('Tutti gli aeroporti','All airports'));
  syncOptions('filter-destination',cityOptions(f.destinations),tr('Tutte','All'));
  syncOptions('filter-airline',f.airlines.map(a=>[a.code,a.name]),tr('Tutte','All'));
  const options = $('excluded-options'), version = JSON.stringify(cityOptions(f.destinations));
  if (options.dataset.version !== version) {
    const selected = new Set([...options.querySelectorAll('input:checked')].map(el=>el.value));
    options.innerHTML = cityOptions(f.destinations).map(([code,name])=>`<label class="ct-choice exclude-option"><input type="checkbox" class="ct-check" value="${escapeHTML(code)}" ${selected.has(code) ? 'checked' : ''}>${escapeHTML(name)}</label>`).join('');
    options.dataset.version = version;
  }
  const round = job.request.trip_type !== 'one_way';
  showFields('filter-hours-field',round); showFields('filter-home-field',round);
  const excluded = options.querySelectorAll('input:checked').length;
  $('excluded-count').textContent = excluded ? '('+excluded+')' : '';
  $('filter-count').textContent = job.filtered_count === job.result_count ? '' : `${job.filtered_count} ${tr('di','of')} ${job.result_count}`;
}
// The PDF follows the active filters; sorting and paging do not apply to it.
function syncExport(job) {
  const params = new URLSearchParams(resultQuery());
  for (const key of ['sort','offset','focus']) params.delete(key);
  const query = params.toString();
  $('export-pdf').href = `/api/search/jobs/${jobId}/export.pdf${query ? '?'+query : ''}`;
  $('export-pdf').hidden = !job.filtered_count;
}
// Asks how many flights to keep per destination, then downloads.
// A page loaded before the dialog existed keeps the plain download link.
if ($('export-dialog')) {
$('export-pdf').addEventListener('click', event => {
  event.preventDefault();
  try { $('export-count').value = localStorage.getItem('exportCount') || 3; } catch (error) {}
  $('export-dialog').showModal();
  $('export-count').select();
});
$('export-cancel').addEventListener('click', () => $('export-dialog').close());
$('export-dialog').addEventListener('submit', () => {
  const count = $('export-count').value;
  try { localStorage.setItem('exportCount', count); } catch (error) {}
  const href = $('export-pdf').getAttribute('href');
  location.href = href + (href.includes('?') ? '&' : '?') + 'per_city=' + encodeURIComponent(count);
});
}
function resetResultFilters() {
  for (const id of Object.values(filterFields)) $(id).value = '';
  $('excluded-options').querySelectorAll('input').forEach(el=>el.checked=false);
}
function refreshResults() {
  clearTimeout(filterTimer); pollSequence++; clearTimeout(pollTimer);
  if (!$('result-filters').reportValidity()) { $('results-panel').setAttribute('aria-busy','false'); return; }
  offset = 0; focusResult = ''; rendering = ''; poll();
}
$('result-filters').onsubmit = event => { event.preventDefault(); refreshResults(); };
$('result-filters').onreset = event => { event.preventDefault(); resetResultFilters(); refreshResults(); };
$('result-filters').oninput = () => {
  clearTimeout(filterTimer); pollSequence++; clearTimeout(pollTimer);
  filterTimer = setTimeout(refreshResults,250);
};

// Highlights
// Highlights: each card leads with the number it is about (price, stay, gain).
const recommendationIcons = {cheapest:'receipt-fill', longest:'timer-fill', balanced:'sparkle-fill'};
function recommendationCard(title, trip, explanation, kind) {
  const label = `<span class="reco__head"><span class="reco__icon">${icon(recommendationIcons[kind],'sm')}</span><span class="reco__kind">${title}</span></span>`;
  if (!trip) return `<div class="recommendation reco reco--${kind} unavailable">${label}<p class="reco__reason">${explanation}</p></div>`;
  const here = trip.destination_airport_change ? tr('tra i voli','between flights') : tr('a destinazione','at destination');
  const stay = trip.useful_minutes != null ? duration(trip.useful_minutes) : '';
  const hero = {
    cheapest: `<strong class="reco__value">${money(trip.price)}</strong><span class="reco__unit">${trip.return_date ? tr('andata e ritorno','return') : tr('solo andata','one way')}</span>`,
    longest: `<strong class="reco__value">${stay}</strong><span class="reco__unit">${here}</span>`,
    balanced: trip.extra_minutes != null
      ? `<strong class="reco__value">+${duration(trip.extra_minutes)}</strong><span class="reco__unit">${tr(`${here} per ${money(trip.extra_price)} in più`,`${here} for ${money(trip.extra_price)} more`)}</span>`
      : `<strong class="reco__value">${money(trip.price)}</strong>`,
  }[kind];
  const facts = [
    kind === 'cheapest' ? '' : `<span>${money(trip.price)}</span>`,
    kind === 'longest' || !stay ? '' : `<span>${icon('clock','xs')}${stay} ${here}</span>`,
    kind === 'balanced' && trip.extra_minutes ? `<span>${tr(`${money(trip.extra_price / (trip.extra_minutes / 60))} per ora in più`,`${money(trip.extra_price / (trip.extra_minutes / 60))} per extra hour`)}</span>` : '',
  ].filter(Boolean).join('');
  return `<button type="button" class="recommendation reco reco--${kind}" data-trip="${escapeHTML(trip.id)}">${label}<span class="reco__hero">${hero}</span><span class="reco__place">${flag(trip.destination)}<strong>${escapeHTML(airportInfo(trip.destination).city)}</strong></span><span class="reco__dates">${shortDay(trip.date)}${trip.return_date ? ' – '+shortDay(trip.return_date) : ''} · ${tr('da','from')} ${escapeHTML(airportInfo(trip.origin).city)}</span>${facts ? `<span class="reco__facts">${facts}</span>` : ''}<span class="reco__reason">${explanation}</span></button>`;
}
function renderRecommendations(job) {
  const r = job.recommendations, round = job.request.trip_type !== 'one_way';
  $('recommendations-panel').hidden = !r.cheapest;
  $('recommendation-method').hidden = !round;
  $('recommendations').innerHTML = recommendationCard(tr('Il più economico','The cheapest'),r.cheapest,tr('Il prezzo più basso trovato.','The lowest price found.'),'cheapest') +
    (round ? recommendationCard(tr('Più tempo a destinazione','Most time at destination'),r.longest,r.longest?.id === r.cheapest?.id ? tr('Ed è anche il più economico.','And it is also the cheapest.') : r.longest ? tr('Il soggiorno più lungo.','The longest stay.') : tr('Nessun confronto possibile.','No comparison possible.'),'longest') +
    recommendationCard(tr('Il miglior compromesso','The best trade-off'),r.balanced,r.balanced
      ? tr(`Rispetto al più economico: ${money(r.balanced.extra_price)} in più, ${duration(r.balanced.extra_minutes)} in più sul posto.`,`Compared with the cheapest: ${money(r.balanced.extra_price)} more, ${duration(r.balanced.extra_minutes)} more there.`)
      : tr('Il più economico è già la scelta migliore.','The cheapest is already the best choice.'),'balanced') : '');
  $('recommendations').classList.toggle('single', !round);
}
function renderExploration(job) {
  renderRecommendations(job);
  const grouped = resultView === 'destinations';
  $('view-destinations').setAttribute('aria-pressed',String(grouped));
  $('view-trips').setAttribute('aria-pressed',String(!grouped));
  $('back-destinations').hidden = !$('filter-destination').value;
  $('destination-groups').hidden = !grouped;
  $('results').hidden = grouped;
  $('density').hidden = grouped;
  $('result-pagination').hidden = grouped || !job.has_more && offset === 0;
  const running = ['running','cancelling'].includes(job.status);
  const empty = job.result_count
    ? `<div class="cw-state empty-results"><span class="cw-state__icon">${icon('funnel')}</span><h3 class="cw-state__title">${tr('Nessun viaggio con questi filtri','No trips match these filters')}</h3><p class="cw-state__body">${tr('Prova ad alzare il prezzo massimo o ad azzerare i filtri.','Try raising the maximum price or resetting the filters.')}</p><div class="cw-state__actions"><button type="button" class="ct-button" data-reset-results>${tr('Azzera filtri','Reset filters')}</button></div></div>`
    : running
      ? `<div class="cw-state empty-results searching"><span class="cw-state__icon"><span class="ct-spinner ct-spinner--lg" aria-hidden="true"></span></span><h3 class="cw-state__title">${tr('Stiamo cercando…','Searching…')}</h3><p class="cw-state__body">${tr('I primi voli compaiono qui appena li troviamo.','The first flights show up here as soon as we find them.')}</p></div>`
      : `<div class="cw-state empty-results"><span class="cw-state__icon">${icon('airplane-tilt')}</span><h3 class="cw-state__title">${tr('Nessun volo trovato','No flights found')}</h3><p class="cw-state__body">${tr('Prova altre date, aggiungi aeroporti vicini, accetta uno scalo o alza il budget.','Try other dates, add nearby airports, accept a stop or raise the budget.')}</p></div>`;
  // Filter on every airport of the city in the full pool, not only those left by the filters.
  const cityValues = new Map(cityOptions(job.facets.destinations).map(([value]) => [airportInfo(value.split(',')[0]).city, value]));
  $('destination-groups').innerHTML = job.groups.length ? job.groups.map(group => {
    const t = group.featured, codes = group.destinations;
    const airports = codes.length === 1 ? airportInfo(codes[0]).name : `${codes.length} ${tr('aeroporti','airports')} · ${codes.join(', ')}`;
    return `<button type="button" class="destination-card cw-card cw-card--raised" data-destination="${escapeHTML(cityValues.get(group.city) || group.destination)}"><span class="destination-name"><strong>${flag(codes[0])}${escapeHTML(group.city)}</strong><small>${escapeHTML(airports)}</small></span><span class="destination-price"><small>${tr('da','from')}</small>${money(group.cheapest.price)}</span>${insightStatus(group.cheapest.price_insight, true)}<span class="destination-best">${icon('calendar-blank','xs')}${shortDay(t.date)}${t.return_date ? ' – '+shortDay(t.return_date) : ''} · ${tr('da','from')} ${escapeHTML(airportInfo(t.origin).city)}</span><span class="destination-more">${countLabel(group.count,tr('opzione','option'),tr('opzioni','options'))}${icon('caret-right','xs')}</span></button>`;
  }).join('') : empty;
  $('results').innerHTML = job.results.length ? job.results.map(card).join('') : empty;
  $('prev-page').disabled = offset === 0; $('next-page').disabled = !job.has_more;
  $('page-label').textContent = job.filtered_count ? `${offset+1}–${offset+job.results.length} ${tr('di','of')} ${job.filtered_count}` : '';
}
// Compact view: one dense row per trip for long lists; the full card stays one click away.
function setDensity(compact) {
  $('results').classList.toggle('trip-list--compact', compact);
  $('density').setAttribute('aria-pressed', String(compact));
  try { localStorage.setItem('flight-finder-density', compact ? 'compact' : 'cards'); } catch { /* storage optional */ }
}
$('density').onclick = () => setDensity($('density').getAttribute('aria-pressed') !== 'true');
try { setDensity(localStorage.getItem('flight-finder-density') === 'compact'); } catch { /* storage optional */ }
for (const view of ['destinations','trips']) $('view-'+view).onclick = () => {
  resultView = view; if (resultJob) renderExploration(resultJob);
};
$('back-destinations').onclick = () => { $('filter-destination').value = ''; resultView = 'destinations'; refreshResults(); };
$('destination-groups').onclick = event => {
  const button = event.target.closest('[data-destination]');
  if (!button) return;
  $('filter-destination').value = button.dataset.destination; resultView = 'trips'; refreshResults();
};
$('recommendations').onclick = event => {
  const button = event.target.closest('[data-trip]'); if (!button) return;
  clearTimeout(filterTimer); focusResult = button.dataset.trip; resultView = 'trips'; rendering = ''; poll();
};
$('results-panel').addEventListener('click',event=>{
  if (event.target.closest('[data-reset-results]')) { resetResultFilters(); refreshResults(); }
});

// Trip cards
function airlineLogo(segment) {
  const code = segment.airline_code, name = segment.airline_name || code;
  const image = /^[A-Z0-9]{2}$/.test(code) ? `<img class="airline-logo" src="https://www.gstatic.com/flights/airline_logos/70px/${encodeURIComponent(code)}.png" alt="" width="32" height="32" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : '';
  return `<span class="ct-avatar ct-avatar--sm airline-mark" title="${escapeHTML(name)}"><span class="airline-initial" aria-hidden="true">${escapeHTML(name.slice(0,1))}</span>${image}</span>`;
}
function leg(quote, title) {
  const first = quote.segments[0], last = quote.segments.at(-1), stops = quote.segments.length-1;
  const airlines = [...new Set(quote.segments.map(s => s.airline_name || s.airline_code))].join(', ');
  const numbers = quote.segments.map(s => `${s.airline_code} ${s.flight_number}`).join(' + ');
  const nextDay = last.arrival.slice(0,10) !== first.departure.slice(0,10);
  const via = stops ? quote.segments.slice(0,-1).map(seg => airportInfo(seg.to_code).city).join(', ') : '';
  return `<div class="leg">
    <div class="leg-airline">${airlineLogo(first)}</div>
    <div class="leg-body">
      <div class="leg-label">${title} · ${shortDay(first.departure)}</div>
      <div class="cw-leg">
        <div class="cw-leg__point"><strong>${localTime(first.departure)}</strong><span title="${escapeHTML(airportInfo(first.from_code).name)}">${escapeHTML(first.from_code)}</span></div>
        <div class="cw-leg__line"><span>${duration(quote.duration_min)}</span><span class="${stops ? 'stops' : 'nonstop ct-success'}">${stops ? countLabel(stops,tr('scalo','stop'),tr('scali','stops')) + (via ? ' · ' + escapeHTML(via) : '') : tr('Diretto','Direct')}</span></div>
        <div class="cw-leg__point"><strong>${localTime(last.arrival)}${nextDay ? '<sup>+1</sup>' : ''}</strong><span title="${escapeHTML(airportInfo(last.to_code).name)}">${escapeHTML(last.to_code)}</span></div>
      </div>
      <div class="leg-meta">${escapeHTML(airlines)} · ${escapeHTML(numbers)}${stops && quote.self_transfer === true ? ` · <b class="ct-warning">${tr('cambio volo a carico tuo','self-transfer')}</b>` : ''}</div>
    </div>
  </div>`;
}
// Google price insights. Only Google's own verdict is shown, and only when it
// describes this trip (same airports, dates and price); otherwise we say why not.
const insightLevels = {
  low: {dot: 'success', text: 'ct-success', label: () => tr('Prezzo basso','Low price')},
  typical: {dot: 'warning', text: 'ct-warning', label: () => tr('Prezzo nella norma','Typical price')},
  high: {dot: 'danger', text: 'ct-danger', label: () => tr('Prezzo alto','High price')},
};
function insightReason(insight) {
  const google = insight.google;
  return {
    pending: tr('Stiamo chiedendo a Google l’andamento dei prezzi…','Asking Google for price trends…'),
    not_checked: tr('Google non ha fornito l’andamento dei prezzi per queste date.','Google gave no price trends for these dates.'),
    no_data: tr('Google non pubblica l’andamento dei prezzi per questa ricerca.','Google publishes no price trends for this search.'),
    baggage: tr('Con il bagaglio incluso nel prezzo Google non pubblica l’andamento dei prezzi.','With baggage in the price Google publishes no price trends.'),
    route: tr('Aeroporti diversi all’andata e al ritorno: Google non ha un unico biglietto A/R da valutare.','Different airports out and back: Google has no single return ticket to rate.'),
    mismatch: tr('La risposta di Google riguardava altri aeroporti o altre date.','Google’s answer was about other airports or dates.'),
    flight_not_found: tr('Questi voli non sono tra i risultati di Google per queste date.','These flights are not among Google’s results for these dates.'),
    price_differs: google ? tr(`Google valuta il prezzo più basso di questa ricerca, ${money(google.price)}, non questo.`,`Google rates the lowest price of this search, ${money(google.price)}, not this one.`) : tr('Il prezzo di Google è diverso da questo.','Google’s price differs from this one.'),
  }[insight.reason] || tr('Confronto non disponibile.','Comparison not available.');
}
function insightStatus(insight, compact = false) {
  if (!insight) return '';
  const level = insight.status === 'available' && insightLevels[insight.level];
  if (!level) {
    if (compact) return '';
    return `<p class="price-insight price-insight--none ct-secondary" title="${escapeHTML(insightReason(insight))}">${insight.reason === 'pending' ? tr('Andamento prezzi in arrivo…','Price trends on the way…') : tr('Andamento prezzi non disponibile','Price trends not available')}</p>`;
  }
  const saving = insight.difference ? `<span class="price-insight__detail">${tr(`${money(insight.difference)} in meno del solito`,`${money(insight.difference)} less than usual`)}</span>` : '';
  // Inside a button (destination cards) only phrasing content is allowed: a span.
  const tag = compact ? 'span' : 'p';
  return `<${tag} class="price-insight"><span class="price-insight__level"><span class="ct-status-dot ct-status-dot--${level.dot}" aria-hidden="true"></span><strong class="${level.text}">${level.label()}</strong></span>${compact ? '' : `<span class="price-insight__detail">${tr('Di solito','Usually')} <span class="ct-tnum">${money(insight.low)}–${money(insight.high)}</span></span>${saving}`}</${tag}>`;
}
function historyChart(history, label) {
  if (!history || history.length < 2) return '';
  const prices = history.map(point => point[1]), low = Math.min(...prices), high = Math.max(...prices);
  const span = high - low || 1, last = history.length - 1;
  const points = history.map(([, price], index) => `${(index / last * 100).toFixed(2)} ${(36 - (price - low) / span * 32).toFixed(2)}`);
  const stroke = 'M' + points.join(' L');
  const day = ms => new Date(ms).toLocaleDateString(LOCALE, {day:'numeric', month:'short'});
  const summary = tr(`${label}: dal ${day(history[0][0])} al ${day(history[last][0])}, da ${money(prices[0])} a ${money(prices[last])}, minimo ${money(low)}, massimo ${money(high)}.`,
    `${label}: from ${day(history[0][0])} to ${day(history[last][0])}, from ${money(prices[0])} to ${money(prices[last])}, lowest ${money(low)}, highest ${money(high)}.`);
  return `<figure class="ct-chart price-history"><svg class="ct-line" viewBox="0 0 100 40" preserveAspectRatio="none" role="img" aria-label="${escapeHTML(summary)}"><line class="ct-line__grid" x1="0" y1="40" x2="100" y2="40"/><path class="ct-line__area" d="${stroke} L100 40 L0 40Z"/><path class="ct-line__stroke" d="${stroke}"/></svg><figcaption class="price-history__axis ct-secondary"><span>${day(history[0][0])} · ${money(prices[0])}</span><span>${tr('min','low')} ${money(low)} · ${tr('max','high')} ${money(high)}</span><span>${day(history[last][0])} · ${money(prices[last])}</span></figcaption></figure>`;
}
function insightBody(insight, label) {
  if (!insight) return '';
  const checked = (insight.checked_at || insight.google?.checked_at) ? new Date(insight.checked_at || insight.google.checked_at).toLocaleString(LOCALE, {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'}) : '';
  const google = insight.status === 'available' ? insight : insight.google;
  const lines = [];
  if (insight.status === 'available') lines.push(insightStatus(insight));
  else lines.push(`<p class="price-insight-reason">${escapeHTML(insightReason(insight))}</p>`);
  if (google && insight.status !== 'available') lines.push(`<p class="ct-secondary">${tr(`Per questa ricerca Google indica prezzi abituali di ${money(google.low)}–${money(google.high)}.`,`For this search Google lists usual prices of ${money(google.low)}–${money(google.high)}.`)}</p>`);
  if (insight.history) lines.push(historyChart(insight.history, label));
  if (checked) lines.push(`<p class="price-insight-source ct-secondary">${tr('Dati di Google Flights del ','Google Flights data from ')}${checked}</p>`);
  return lines.join('');
}
function legInsightsMarkup(id) {
  const data = legInsights.get(id);
  if (!data) return '';
  if (data.error) return `<p class="ct-callout ct-callout--warning">${escapeHTML(data.error)}</p>`;
  return ['outbound','inbound'].filter(side => data[side]).map(side => {
    const title = side === 'outbound' ? tr('Andata','Outbound') : tr('Ritorno','Return');
    return `<section class="leg-insight"><h4>${title}</h4>${insightBody(data[side], tr('Prezzi del volo di ','Prices of the ') + title.toLowerCase())}</section>`;
  }).join('');
}
function insightDetails(pair) {
  const insight = pair.price_insight;
  if (!insight || insight.reason === 'pending') return '';
  const round = !!pair.inbound;
  return `<details class="ct-disclosure price-insight-panel" data-insight="${escapeHTML(pair.id)}"${openInsights.has(pair.id) ? ' open' : ''}><summary><span>${tr('Andamento dei prezzi su Google','Price trends on Google')}</span>${icon('caret-right','sm')}</summary><div class="ct-disclosure__body">
    ${insightBody(insight, round ? tr('Prezzi di questa ricerca andata e ritorno','Prices of this return search') : tr('Prezzi di questa ricerca','Prices of this search'))}
    ${round ? `<div class="leg-insights-actions"><button type="button" class="ct-button ct-button--sm leg-insights-button"${legInsights.has(pair.id) && !legInsights.get(pair.id).error ? ' hidden' : ''}>${tr('Approfondisci andata e ritorno','Check outbound and return')}</button><span class="leg-insights-status ct-secondary" role="status"></span></div><div class="leg-insights">${legInsightsMarkup(pair.id)}</div>` : ''}
  </div></details>`;
}
function card(pair) {
  const outbound = pair.outbound, first = outbound.segments[0], last = outbound.segments.at(-1);
  const origin = first.from_code, dest = last.to_code, round = !!pair.inbound;
  const away = round ? pair.inbound.segments[0].from_code : null;
  const home = round ? pair.inbound.segments.at(-1).to_code : null;
  const checked = new Date(pair.checked_at).toLocaleTimeString(LOCALE,{hour:'2-digit',minute:'2-digit'});
  const people = outbound.travelers;
  const link = (url, label, cls) => url ? `<a class="${cls}" href="${escapeHTML(safeLink(url))}" target="_blank" rel="noopener noreferrer">${label}</a>` : '';
  const primary = round ? (pair.round_trip_url || outbound.booking_url) : outbound.booking_url;
  // A cheaper single return ticket with this outbound: a hint, its return may differ.
  const single = pair.round_trip_from;
  const tags = [
    round ? `<span class="trip-fact stay">${icon('timer','sm')}${duration(pair.useful_minutes)} ${dest === away ? tr('a destinazione','at destination') : tr('tra i voli','between flights')}</span>` : '',
    round ? `<span class="trip-fact">${icon('ticket','sm')}${tr('2 biglietti separati','2 separate tickets')}</span>` : '',
    {cabin:`<span class="trip-fact">${icon('suitcase','sm')}${tr('Trolley incluso','Cabin bag included')}</span>`,checked:`<span class="trip-fact">${icon('suitcase','sm')}${tr('Valigia inclusa','Checked bag included')}</span>`}[outbound.baggage] || '',
  ].join('');
  return `<article class="trip cw-result" data-id="${escapeHTML(pair.id)}">
    <div class="cw-result__body trip-main">
      <div class="trip-head"><h3 class="cw-result__title">${escapeHTML(airportInfo(origin).city)}${icon('arrow-right','sm')}${flag(dest)}${escapeHTML(airportInfo(dest).city)}</h3><span>${round ? countLabel(pair.nights,tr('notte','night'),tr('notti','nights')) : tr('Solo andata','One way')}${round && home !== origin ? tr(' · rientro a ',' · back to ') + escapeHTML(airportInfo(home).city) : ''}</span></div>
      <div class="legs">${leg(outbound,tr('Andata','Outbound'))}${round ? leg(pair.inbound,tr('Ritorno','Return')) : ''}</div>
      ${round && dest !== away ? `<p class="ct-callout ct-callout--warning trip-notice">${tr(`Arrivi a ${escapeHTML(airportInfo(dest).name)} e riparti da ${escapeHTML(airportInfo(away).name)}: il trasferimento è a carico tuo.`,`You land at ${escapeHTML(airportInfo(dest).name)} and fly back from ${escapeHTML(airportInfo(away).name)}: getting between them is up to you.`)}</p>` : ''}
      <div class="trip-facts">${tags}</div>
      ${insightDetails(pair)}
    </div>
    <div class="cw-result__side trip-side">
      <div class="cw-price trip-price"><strong>${money(pair.price)}</strong><span>${round ? tr('andata e ritorno','return') : tr('solo andata','one way')}${people > 1 ? `, ${people} ${tr('persone','people')}` : ''}</span></div>
      ${insightStatus(pair.price_insight)}
      ${single ? `<p class="ct-callout single-ticket" title="${tr('Prezzo di Google per un solo biglietto di andata e ritorno con questo volo di andata. Il ritorno si sceglie su Google e può non essere quello mostrato qui.','Google’s price for a single return ticket with this outbound flight. The return is chosen on Google and may not be the one shown here.')}">${tr(`Con questa andata Google vende un biglietto A/R unico da ${money(single)}, ma con un ritorno che può essere diverso da questo.`,`With this outbound Google sells a single return ticket from ${money(single)}, but its return may differ from this one.`)}</p>` : ''}
      ${link(primary, `${tr('Vedi offerta','View deal')}${icon('arrow-up-right','sm')}`, 'ct-button ct-button--sm cw-button-ink trip-offer')}
      ${round ? `<div class="leg-links">${link(outbound.booking_url,tr('Solo andata','Outbound only'),'ct-link')}${link(pair.inbound.booking_url,tr('Solo ritorno','Return only'),'ct-link')}</div>` : ''}
      <div class="price-age ${pair.needs_recheck ? 'stale' : ''}"><span>${pair.needs_recheck ? `<span class="ct-warning">${tr('Prezzo da aggiornare','Price needs updating')}</span>` : tr('Prezzo delle ','Price as of ') + checked}</span><button type="button" class="recheck ct-button ct-button--plain ct-button--sm">${icon('arrows-clockwise','sm')}${tr('Aggiorna','Update')}</button></div>
      <div class="recheck-output" role="status"></div>
    </div>
  </article>`;
}
$('results').addEventListener('error',event => {
  if (event.target.matches('img.airline-logo')) event.target.hidden = true;
},true);
$('results').addEventListener('toggle', event => {
  const panel = event.target.closest?.('[data-insight]');
  if (panel) panel.open ? openInsights.add(panel.dataset.insight) : openInsights.delete(panel.dataset.insight);
}, true);
// Outbound and return asked one by one, on request; the answers stay for this page.
async function askLegInsights(button) {
  const article = button.closest('[data-id]'), id = article.dataset.id, status = article.querySelector('.leg-insights-status');
  button.disabled = true; status.textContent = tr('Chiedo a Google…','Asking Google…');
  try {
    legInsights.set(id, await api(`/api/search/jobs/${jobId}/results/${id}/price-insights/legs`,'POST',{}));
    status.textContent = '';
  } catch(e) {
    legInsights.set(id, {error: `${tr('Non è stato possibile chiedere a Google','Could not ask Google')}: ${e.message}`});
    status.textContent = '';
  } finally { button.disabled = false; }
  article.querySelector('.leg-insights').innerHTML = legInsightsMarkup(id);
  button.hidden = !legInsights.get(id).error;
}
$('results').onclick = async event => {
  const legButton = event.target.closest('button.leg-insights-button');
  if (legButton) { askLegInsights(legButton); return; }
  const button = event.target.closest('button.recheck'); if (!button) return;
  const article = button.closest('[data-id]'), output = article.querySelector('.recheck-output');
  if (rechecking) return;
  rechecking = true; clearTimeout(pollTimer);
  button.disabled = true; output.textContent = tr('Aggiorno il prezzo…','Updating the price…');
  $('result-feedback').textContent = '';
  try {
    const data = await api(`/api/search/jobs/${jobId}/results/${article.dataset.id}/recheck`,'POST',{});
    $('result-feedback').textContent = data.status === 'confirmed'
      ? (data.price_changed ? tr(`Il prezzo è cambiato: ora ${money(data.result.price)}.`,`The price changed: now ${money(data.result.price)}.`) : tr('Prezzo confermato.','Price confirmed.'))
      : data.message;
  } catch(e) { $('result-feedback').textContent = `${tr('Non è stato possibile aggiornare il prezzo','Could not update the price')}: ${e.message}`; }
  finally {
    button.disabled = false; output.textContent = ''; rechecking = false; rendering = '';
    await poll();
  }
};
$('cancel').onclick = async () => { try { await api(`/api/search/jobs/${jobId}/cancel`,'POST',{}); await poll(); } catch(e){error(e.message);} };
$('resume').onclick = async () => {
  $('resume').disabled = true; error('');
  try { await api(`/api/search/jobs/${jobId}/resume`,'POST',{}); }
  catch(e) { if (e.status !== 409) error(e.message); }
  finally { $('resume').disabled = false; await poll(); }
};
$('result-sort').onchange = refreshResults;
$('prev-page').onclick = () => {offset=Math.max(0,offset-50); poll();};
$('next-page').onclick = () => {offset+=50; poll();};
// A shared or bookmarked link wins over the last search in this browser.
jobId = new URLSearchParams(location.search).get('ricerca');
if (!jobId) try { jobId = localStorage.getItem('flight-finder-job'); } catch { /* storage optional */ }
if (jobId) poll();
// Restarts the portal, waits for it to answer again and reloads the page.
if ($('restart')) $('restart').addEventListener('click', async () => {
  const button = $('restart');
  const failed = () => { button.disabled = false; button.removeAttribute('aria-busy'); button.setAttribute('aria-label', tr('Riavvio non riuscito','Restart failed')); button.dataset.ctTooltip = tr('Riavvio non riuscito','Restart failed'); };
  button.disabled = true; button.setAttribute('aria-busy','true'); button.setAttribute('aria-label', tr('Riavvio…','Restarting…'));
  try {
    const response = await fetch('/api/restart', {method: 'POST'});
    if (!response.ok) throw new Error('restart');
  } catch (error) {
    failed();
    return;
  }
  await new Promise(resolve => setTimeout(resolve, 1200));
  for (let attempt = 0; attempt < 60; attempt++) {
    try { if ((await fetch('/api/health', {cache: 'no-store'})).ok) { location.reload(); return; } } catch (error) {}
    await new Promise(resolve => setTimeout(resolve, 500));
  }
  failed();
});
// The language links keep the current search (?ricerca=) in the address.
document.querySelectorAll('.language-switch [data-lang]').forEach(link => link.addEventListener('click', event => {
  event.preventDefault();
  const params = new URLSearchParams(location.search);
  params.set('lang', link.dataset.lang);
  if (jobId) params.set('ricerca', jobId);
  location.href = `${location.pathname}?${params}`;
}));
