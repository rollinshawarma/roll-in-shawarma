/* Roll-In Shawarma — deals, shared by the website, QR page and kiosk.
 *
 *  - The member deals (one list for every platform) and what each one
 *    includes / lets you pick.
 *  - Taco Day: every taco order drops to the deal price on the day the
 *    staff portal sets (Offers -> Taco Day; default the 2nd Tuesday of the
 *    month, truck time America/New_York). The rule comes from
 *    taco_deal_config() (taco-day.sql); the checkout servers read the same
 *    rule, so what the page shows is what gets charged.
 *  - Day deals (day-deals.sql): Frankie Friday, Taco Trio... bundles for
 *    everyone, only on their day (Offers -> Day offers). Same config call.
 *  - A small step-by-step picker for the deals (website + QR page;
 *    the kiosk keeps its own big-screen picker but uses this list).
 *
 * Deal prices come from the menu (menu_items, category "Deals"); each
 * pick is a $0 "Deal Selections" item so the kitchen sees exactly what
 * to make. The server refuses deals without a member and picks without
 * a deal.
 */
(function(){
  var SODAS = ['Soda - Coke', 'Soda - Diet Coke', 'Soda - Coke Zero', 'Soda - Sprite', 'Soda - Root Beer', 'Soda - Water'];
  var FRANKIES = ['Butter Chicken Frankie', 'Chicken Tikka Frankie', 'Tandoori Chicken Frankie', 'Signature Chicken Frankie', 'Paneer Frankie'];
  var BOWLS = ['Butter Chicken Bowl', 'Chicken Tikka Bowl', 'Tandoori Chicken Bowl', 'Signature Chicken Bowl', 'Veggie Bowl'];
  var TACOS = ['Butter Chicken Tacos', 'Chicken Tikka Tacos', 'Tandoori Chicken Tacos', 'Signature Chicken Tacos'];
  var LOADED = ['Loaded Fries - Butter Chicken', 'Loaded Fries - Chicken Tikka', 'Loaded Fries - Tandoori Chicken', 'Loaded Fries - Signature Chicken'];

  var SPECS = {
    'Treat Yourself': {
      blurb: 'Loaded Fries, a Frankie Roll and a soda',
      fixed: [],
      steps: [
        { label: 'Choose your Loaded Fries', count: 1, options: LOADED },
        { label: 'Choose 1 Frankie Roll', count: 1, options: FRANKIES },
        { label: 'Choose 1 soda', count: 1, options: SODAS }
      ]
    },
    'Flavor Fiesta': {
      blurb: 'A taco order, a Chicken Shawarma, fries and a soda',
      fixed: ['Chicken Shawarma', 'Fries'],
      steps: [
        { label: 'Choose 1 taco order', count: 1, options: TACOS },
        { label: 'Choose 1 soda', count: 1, options: SODAS }
      ]
    },
    'Family Deal': {
      blurb: 'A Chicken Shawarma, 2 Frankie Rolls and a Rice Bowl',
      fixed: ['Chicken Shawarma'],
      steps: [
        { label: 'Choose 2 Frankie Rolls', count: 2, options: FRANKIES },
        { label: 'Choose 1 Rice Bowl', count: 1, options: BOWLS }
      ]
    },
    'Dinner Party Deal': {
      blurb: '2 Shawarmas, 2 Frankies, 2 Rice Bowls, 2 Peri Peri Fries, 2 sodas',
      fixed: ['Chicken Shawarma', 'Chicken Shawarma', 'Peri Peri Fries', 'Peri Peri Fries'],
      steps: [
        { label: 'Choose 2 Frankie Rolls', count: 2, options: FRANKIES },
        { label: 'Choose 2 Rice Bowls', count: 2, options: BOWLS },
        { label: 'Choose 2 sodas', count: 2, options: SODAS }
      ]
    }
  };
  var ORDER = ['Treat Yourself', 'Flavor Fiesta', 'Family Deal', 'Dinner Party Deal'];
  // Day deals (day-deals.sql): for everyone, only on their day (Offers -> Day offers).
  // Menu category "Day Deals"; same picker and $0 picks as the member deals.
  SPECS['Frankie Friday'] = {
    blurb: '2 Frankie Rolls, your choice',
    fixed: [],
    steps: [ { label: 'Choose 2 Frankie Rolls', count: 2, options: FRANKIES } ],
    // what the same food costs on its own today (for "Save $x"), and the parts in words
    value: [ { cat: 'Frankie Rolls', n: 2 } ],
    parts: ['2 Frankie Rolls', 'Any flavors you like'],
    cta: 'Build my Frankie Friday'
  };
  SPECS['Taco Trio'] = {
    blurb: 'A taco order (3 tacos), fries and a soda',
    fixed: ['Fries'],
    steps: [
      { label: 'Choose 1 taco order', count: 1, options: TACOS },
      { label: 'Choose 1 soda', count: 1, options: SODAS }
    ],
    value: [ { cat: 'Tacos', n: 1 }, { cat: 'Sides', name: 'Fries', n: 1 }, { cat: 'Drinks', name: 'Soda', n: 1 } ],
    parts: ['3 tacos, your flavor', 'Fries', 'A soda'],
    cta: 'Build my Taco Trio'
  };
  var DAY_ORDER = ['Taco Trio', 'Frankie Friday'];

  // ---- Taco Day rule (taco-day.sql). Until the server answers we use the last rule
  // this device saw, else the default (2nd Tuesday, $6.99). Pages wait for `ready`
  // (at most ~2.5 s) before pricing the menu.
  var DEFAULT_DEALS = [
    { name: 'Frankie Friday', enabled: true, follow_taco: false, week: 1, weekday: 5, skip: [], price: 14.99 },
    { name: 'Taco Trio', enabled: true, follow_taco: true, week: 2, weekday: 2, skip: [], price: 12.99 }
  ];
  function normDeal(d){ return { name: String(d.name), enabled: !!d.enabled, follow_taco: !!d.follow_taco, week: Number(d.week), weekday: Number(d.weekday), skip: d.skip || [], price: d.price == null ? null : Number(d.price) }; }
  var CFG = { enabled: true, week: 2, weekday: 2, price: 6.99, skip: [], deals: DEFAULT_DEALS };
  try { var cached = JSON.parse(localStorage.getItem('rlTacoCfg') || 'null'); if (cached && typeof cached.weekday === 'number') { CFG = cached; if (!CFG.deals) CFG.deals = DEFAULT_DEALS; } } catch (e) {}
  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var ORD = ['', '1st', '2nd', '3rd', '4th', 'last'];
  var ready = new Promise(function(res){
    var done = false, t = setTimeout(function(){ if (!done) { done = true; res(CFG); } }, 2500);
    try {
      fetch('https://njcmcaoyzujijiyfardx.supabase.co/rest/v1/rpc/taco_deal_config', { method: 'POST', headers: { 'Content-Type': 'application/json', apikey: 'sb_publishable_KKGHpbDgmjrw0jdpxTlWKg_JzMgmCO_', Authorization: 'Bearer sb_publishable_KKGHpbDgmjrw0jdpxTlWKg_JzMgmCO_' }, body: '{}' })
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(c){
          if (c && typeof c.weekday === 'number') { CFG = { enabled: !!c.enabled, week: Number(c.week), weekday: Number(c.weekday), price: Number(c.price), skip: c.skip || [], deals: (c.deals || []).map(normDeal) }; if (window.RollinDeals) window.RollinDeals.tacoPrice = CFG.price; try { localStorage.setItem('rlTacoCfg', JSON.stringify(CFG)); } catch (e) {} }
        }, function(){})
        .then(function(){ if (!done) { done = true; clearTimeout(t); res(CFG); } });
    } catch (e) { done = true; clearTimeout(t); res(CFG); }
  });
  // truck-time date parts for a moment
  function truckParts(d){
    try {
      var f = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: 'numeric', month: 'numeric', day: 'numeric', weekday: 'long' }).formatToParts(d || new Date());
      var o = {}; f.forEach(function(x){ o[x.type] = x.value; });
      return { y: Number(o.year), m: Number(o.month), d: Number(o.day), w: DAYS.indexOf(o.weekday) };
    } catch (e) { d = d || new Date(); return { y: d.getFullYear(), m: d.getMonth() + 1, d: d.getDate(), w: d.getDay() }; }
  }
  function iso(p){ return p.y + '-' + ('0' + p.m).slice(-2) + '-' + ('0' + p.d).slice(-2); }
  function isTacoParts(p, c){
    c = c || CFG;
    if (!c.enabled || p.w !== c.weekday || (c.skip || []).indexOf(iso(p)) >= 0) return false;
    if (c.week === 0) return true;
    if (c.week >= 1 && c.week <= 4) return Math.floor((p.d - 1) / 7) + 1 === c.week;
    var dim = new Date(p.y, p.m, 0).getDate();   // last one of the month
    return p.d + 7 > dim;
  }
  // "Tuesday" on a taco day (truck time), else null
  function tacoDay(d){ var p = truckParts(d); return isTacoParts(p) ? DAYS[p.w] : null; }
  // the next taco day from today (Date at truck noon) or null if switched off
  function nextTacoDay(from){
    if (!CFG.enabled) return null;
    var p = truckParts(from), base = new Date(Date.UTC(p.y, p.m - 1, p.d, 12));
    for (var i = 0; i < 400; i++) {
      var dt = new Date(base.getTime() + i * 86400000), q = { y: dt.getUTCFullYear(), m: dt.getUTCMonth() + 1, d: dt.getUTCDate(), w: dt.getUTCDay() };
      if (isTacoParts(q)) return dt;
    }
    return null;
  }
  // "2nd Tuesday of every month" / "every Tuesday" / "last Tuesday of every month"
  function ruleText(c){ return c.week === 0 ? 'every ' + DAYS[c.weekday] : 'the ' + ORD[c.week] + ' ' + DAYS[c.weekday] + ' of every month'; }
  function tacoRule(){ return ruleText(CFG); }

  // ---- Day deals: same rule shape as Taco Day, or "on Taco Day" ----
  function dealCfg(name){ var l = CFG.deals || []; for (var i = 0; i < l.length; i++) if (l[i].name === name) return l[i]; return null; }
  function isDealParts(p, name, cfg){
    cfg = cfg || CFG;
    var l = cfg.deals || [], d = null;
    for (var i = 0; i < l.length; i++) if (l[i].name === name) d = l[i];
    if (!d || !d.enabled || (d.skip || []).indexOf(iso(p)) >= 0) return false;
    if (d.follow_taco) return isTacoParts(p, cfg);
    return isTacoParts(p, { enabled: true, week: d.week, weekday: d.weekday, skip: [] });
  }
  function isoParts(isoDate){ var p = isoDate.split('-').map(Number); return { y: p[0], m: p[1], d: p[2], w: new Date(Date.UTC(p[0], p[1] - 1, p[2], 12)).getUTCDay() }; }
  // Names of the day deals on today (truck time), in display order.
  function todayDeals(d){ var p = truckParts(d); return DAY_ORDER.filter(function(n){ return isDealParts(p, n); }); }
  function isDayDealToday(name, d){ return isDealParts(truckParts(d), name); }
  function nextDealDay(name, from){
    var c = dealCfg(name); if (!c || !c.enabled) return null;
    var p = truckParts(from), base = new Date(Date.UTC(p.y, p.m - 1, p.d, 12));
    for (var i = 0; i < 400; i++) {
      var dt = new Date(base.getTime() + i * 86400000), q = { y: dt.getUTCFullYear(), m: dt.getUTCMonth() + 1, d: dt.getUTCDate(), w: dt.getUTCDay() };
      if (isDealParts(q, name)) return dt;
    }
    return null;
  }
  // "on Taco Day" / "the 1st Friday of every month"
  function dealRule(name){ var c = dealCfg(name); if (!c) return ''; return c.follow_taco ? 'on Taco Day (' + tacoRule() + ')' : ruleText(c); }
  // A day deal with the price from the settings (the menu item carries the same price).
  function dealPrice(name, fallback){ var c = dealCfg(name); return c && c.price != null ? c.price : fallback; }
  // Menu rows from get_public_menu: on a taco day every taco order drops to the
  // deal price. The regular price is kept for a strike-through.
  function applyTacoPricing(items){
    var day = tacoDay(), price = CFG.price; if (window.RollinDeals) window.RollinDeals.tacoPrice = price;
    (items || []).forEach(function(it){
      if (it.category !== 'Tacos') return;
      if (it.regular_price == null) it.regular_price = Number(it.price);
      it.price = day ? Math.min(Number(it.regular_price), price) : Number(it.regular_price);
      it.taco_deal = !!day && Number(it.regular_price) > price;
    });
    return day;
  }
  function shortName(n){ return String(n).replace(/^Soda - /, '').replace(/^Loaded Fries - /, ''); }

  // ---- step-by-step picker (website + QR page) ----
  // Colors come from the page: --dp-bg, --dp-card, --dp-ink, --dp-muted,
  // --dp-line, --dp-accent, --dp-accent-ink.
  var css = '' +
    '.dp-scrim{position:fixed;inset:0;z-index:400;background:rgba(0,0,0,.5)}' +
    '.dp-sheet{position:fixed;z-index:401;left:50%;bottom:0;transform:translateX(-50%);width:min(480px,100%);max-height:88vh;display:flex;flex-direction:column;background:var(--dp-bg,#fff);color:var(--dp-ink,#1d1d1f);border-radius:24px 24px 0 0;font-family:inherit}' +
    '@media (min-width:700px){.dp-sheet{bottom:auto;top:50%;transform:translate(-50%,-50%);border-radius:24px}}' +
    '.dp-head{padding:20px 20px 10px;position:relative}.dp-head h3{margin:0;font-size:22px;font-weight:800;letter-spacing:-.02em}' +
    '.dp-step{margin-top:4px;font-size:14px;color:var(--dp-muted,#6e6e73)}.dp-inc{margin-top:8px;font-size:13px;color:var(--dp-muted,#6e6e73)}' +
    '.dp-x{position:absolute;right:14px;top:14px;width:36px;height:36px;border-radius:50%;border:0;background:var(--dp-card,#f5f5f7);color:inherit;font-size:22px;line-height:1;cursor:pointer}' +
    '.dp-opts{overflow-y:auto;padding:4px 20px 12px;display:flex;flex-direction:column;gap:8px}' +
    '.dp-opt{display:flex;align-items:center;gap:12px;width:100%;min-height:52px;padding:8px 12px;border-radius:14px;border:1.5px solid var(--dp-line,#e3e3e8);background:var(--dp-card,#fff);color:inherit;font:inherit;text-align:left;cursor:pointer}' +
    '.dp-opt.on{border-color:var(--dp-accent,#1d1d1f)}.dp-opt .n{flex:1;font-weight:600}' +
    '.dp-cnt{min-width:28px;height:28px;border-radius:14px;display:inline-flex;align-items:center;justify-content:center;font-weight:800;background:var(--dp-line,#e3e3e8)}' +
    '.dp-opt.on .dp-cnt{background:var(--dp-accent,#1d1d1f);color:var(--dp-accent-ink,#fff)}' +
    '.dp-minus{display:inline-flex;align-items:center;justify-content:center;flex:none;box-sizing:border-box;padding:0;line-height:1;width:32px;height:32px;border-radius:50%;border:1.5px solid var(--dp-line,#e3e3e8);background:transparent;color:inherit;font-size:18px;cursor:pointer}' +
    '.dp-foot{display:flex;gap:10px;padding:12px 20px calc(16px + env(safe-area-inset-bottom,0px));border-top:1px solid var(--dp-line,#e3e3e8)}' +
    '.dp-back{height:50px;padding:0 18px;border-radius:999px;border:1.5px solid var(--dp-line,#e3e3e8);background:transparent;color:inherit;font:inherit;font-weight:700;cursor:pointer}' +
    '.dp-next{flex:1;height:50px;border-radius:999px;border:0;background:var(--dp-accent,#1d1d1f);color:var(--dp-accent-ink,#fff);font:inherit;font-weight:800;font-size:16px;cursor:pointer}' +
    '.dp-next:disabled{opacity:.45;cursor:default}' +
    '.dp-unit{border:1.5px solid var(--dp-line,#e3e3e8);border-radius:14px;background:var(--dp-card,#fff)}' +
    '.dp-unit>summary{display:flex;align-items:center;gap:10px;min-height:52px;padding:8px 12px;cursor:pointer;list-style:none}' +
    '.dp-unit>summary::-webkit-details-marker{display:none}' +
    '.dp-unit>summary .n{flex:1;font-weight:600}.dp-unit>summary .s{font-size:13px;color:var(--dp-muted,#6e6e73);text-align:right;max-width:55%}' +
    '.dp-unit>summary::after{content:"Edit";font-size:13px;font-weight:700;color:var(--dp-accent,#1d1d1f)}' +
    '.dp-unit[open]>summary::after{content:"Done"}' +
    '.dp-unit-body{padding:0 12px 12px}.dp-unit-body .ing-block{margin-top:6px}';
  var styled = false, root = null, state = null;

  function el(html){ var d = document.createElement('div'); d.innerHTML = html; return d.firstChild; }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]; }); }
  function money(n){ return '$' + Number(n || 0).toFixed(2); }

  function close(){
    if (!root) return;
    root.scrim.remove(); root.sheet.remove(); root = null; state = null;
    document.documentElement.style.overflow = '';
  }
  // ---- last step: make each dish your way (What's included + a note) ----
  var RI = function(){ return window.RollinIngredients; };
  function pickItem(n){ return { category: 'Deal Selections', name: n }; }
  function canCustomize(n){ return !!RI() && RI().included(pickItem(n)).length > 0; }
  function allPicks(){
    var out = [];
    state.spec.fixed.forEach(function(n){ out.push(n); });
    state.picks.forEach(function(p){ Object.keys(p).forEach(function(n){ for (var k = 0; k < p[n]; k++) out.push(n); }); });
    return out;
  }
  function buildUnits(){
    var prev = state.units || [];
    state.units = allPicks().filter(canCustomize).map(function(n, i){
      var old = prev[i] && prev[i].name === n ? prev[i] : null;
      return old || { name: n, remove: [], note: '' };
    });
  }
  function hasCustomStep(){ return !!RI() && allPicks().some(canCustomize); }
  function stepCount(){ return state.spec.steps.length + (hasCustomStep() ? 1 : 0); }
  function unitSummary(u){ return RI().summary({ remove: u.remove, note: u.note }) || 'As is'; }
  function renderCustom(){
    var s = root.sheet;
    s.querySelector('.dp-step').textContent = 'Step ' + (state.i + 1) + ' of ' + stepCount() + ' \u00b7 Make it your way (optional)';
    var counts = {};
    s.querySelector('.dp-opts').innerHTML = state.units.map(function(u, i){
      counts[u.name] = (counts[u.name] || 0) + 1;
      var dup = state.units.filter(function(x){ return x.name === u.name; }).length > 1;
      return '<details class="dp-unit" data-unit="' + i + '"' + (state.openUnit === i ? ' open' : '') + '>' +
        '<summary><span class="n">' + esc(shortName(u.name)) + (dup ? ' ' + counts[u.name] : '') + '</span><span class="s">' + esc(unitSummary(u)) + '</span></summary>' +
        '<div class="dp-unit-body"><div class="dp-unit-ing">' + RI().chipsHtml(pickItem(u.name), u.remove) + '</div>' + RI().noteHtml(u.note) + '</div>' +
      '</details>';
    }).join('');
    s.querySelector('.dp-back').style.display = '';
    var next = s.querySelector('.dp-next');
    next.textContent = 'Add deal \u00b7 ' + money(state.deal.price);
    next.disabled = false;
  }
  function render(){
    if (state.i >= state.spec.steps.length) return renderCustom();
    var spec = state.spec, step = spec.steps[state.i], picks = state.picks[state.i];
    var total = Object.keys(picks).reduce(function(s, k){ return s + picks[k]; }, 0);
    var s = root.sheet;
    s.querySelector('.dp-step').textContent = 'Step ' + (state.i + 1) + ' of ' + stepCount() + ' · ' + step.label + ' (' + total + '/' + step.count + ')';
    s.querySelector('.dp-opts').innerHTML = step.options.filter(function(n){ return state.available(n); }).map(function(n){
      var c = picks[n] || 0;
      return '<button type="button" class="dp-opt' + (c ? ' on' : '') + '" data-dp="' + esc(n) + '">' +
        '<span class="n">' + esc(shortName(n)) + '</span>' +
        (c ? '<span class="dp-minus" role="button" aria-label="Remove one" data-dp-minus="' + esc(n) + '">−</span>' : '') +
        '<span class="dp-cnt">' + c + '</span></button>';
    }).join('');
    s.querySelector('.dp-back').style.display = state.i ? '' : 'none';
    var next = s.querySelector('.dp-next');
    var last = state.i === spec.steps.length - 1 && !(total === step.count && hasCustomStep());
    next.textContent = last ? 'Add deal · ' + money(state.deal.price) : 'Next';
    next.disabled = total !== step.count;
  }
  function openPicker(opts){
    var spec = SPECS[opts.deal.name];
    if (!spec) return false;
    if (!styled) { var st = document.createElement('style'); st.textContent = css; document.head.appendChild(st); styled = true; }
    close();
    state = { deal: opts.deal, spec: spec, i: 0, picks: spec.steps.map(function(){ return {}; }), onAdd: opts.onAdd,
              available: opts.available || function(){ return true; } };
    var scrim = el('<div class="dp-scrim"></div>');
    var sheet = el('<section class="dp-sheet" role="dialog" aria-modal="true" aria-label="' + esc(opts.deal.name) + '">' +
      '<div class="dp-head"><h3>' + esc(opts.deal.name) + '</h3>' +
      '<div class="dp-inc">' + esc(spec.fixed.length ? 'Includes ' + spec.fixed.map(shortName).join(', ') + '. ' : '') + money(opts.deal.price) + '</div>' +
      '<div class="dp-step"></div><button type="button" class="dp-x" aria-label="Close">×</button></div>' +
      '<div class="dp-opts"></div>' +
      '<div class="dp-foot"><button type="button" class="dp-back">Back</button><button type="button" class="dp-next">Next</button></div></section>');
    document.body.appendChild(scrim); document.body.appendChild(sheet);
    root = { scrim: scrim, sheet: sheet };
    document.documentElement.style.overflow = 'hidden';
    scrim.addEventListener('click', close);
    sheet.querySelector('.dp-x').addEventListener('click', close);
    sheet.querySelector('.dp-back').addEventListener('click', function(){ if (state.i) { state.i -= 1; render(); } });
    sheet.querySelector('.dp-next').addEventListener('click', function(){
      if (state.i < state.spec.steps.length - 1 || (state.i === state.spec.steps.length - 1 && hasCustomStep())) {
        state.i += 1;
        if (state.i === state.spec.steps.length) { buildUnits(); state.openUnit = null; }
        render(); return;
      }
      // Same dish made the same way = one line with a quantity.
      var lines = {}, order = [];
      function put(n, remove, note){
        var key = n + '|' + (remove || []).join(',') + '|' + (note || '');
        if (!lines[key]) { lines[key] = { name: n, qty: 0 }; if (remove && remove.length) lines[key].remove = remove.slice(); if (note) lines[key].note = note; order.push(key); }
        lines[key].qty += 1;
      }
      var units = state.i >= state.spec.steps.length ? (state.units || []) : [];
      var used = {};
      allPicks().forEach(function(n){
        var u = null;
        for (var k = 0; k < units.length; k++) if (!used[k] && units[k].name === n) { u = units[k]; used[k] = 1; break; }
        put(n, u ? RI().clean(pickItem(n), u.remove) : null, u ? RI().cleanNote(u.note) : '');
      });
      var onAdd = state.onAdd, deal = state.deal;
      close();
      onAdd(deal, order.map(function(k){ return lines[k]; }));
    });
    sheet.querySelector('.dp-opts').addEventListener('toggle', function(e){
      var d = e.target.closest && e.target.closest('.dp-unit');
      if (d && d.open) state.openUnit = +d.getAttribute('data-unit');
    }, true);
    sheet.querySelector('.dp-opts').addEventListener('input', function(e){
      if (!e.target.matches('[data-ing-note]')) return;
      var u = state.units[+e.target.closest('.dp-unit').getAttribute('data-unit')];
      u.note = e.target.value;
      e.target.closest('.dp-unit').querySelector('summary .s').textContent = unitSummary(u);
    });
    sheet.querySelector('.dp-opts').addEventListener('click', function(e){
      if (state.i >= state.spec.steps.length) {
        var chip = e.target.closest('[data-ing]');
        if (!chip) return;
        var box = chip.closest('.dp-unit'), u = state.units[+box.getAttribute('data-unit')];
        u.remove = RI().clean(pickItem(u.name), RI().toggle(u.remove, chip.getAttribute('data-ing')));
        box.querySelector('.dp-unit-ing').innerHTML = RI().chipsHtml(pickItem(u.name), u.remove);
        box.querySelector('summary .s').textContent = unitSummary(u);
        var again = box.querySelector('[data-ing="' + chip.getAttribute('data-ing') + '"]'); if (again) again.focus();
        return;
      }
      var minus = e.target.closest('[data-dp-minus]');
      var picks = state.picks[state.i], step = state.spec.steps[state.i];
      if (minus) {
        var m = minus.getAttribute('data-dp-minus');
        picks[m] -= 1; if (picks[m] <= 0) delete picks[m];
        render(); return;
      }
      var b = e.target.closest('[data-dp]');
      if (!b) return;
      var total = Object.keys(picks).reduce(function(s, k){ return s + picks[k]; }, 0);
      var n = b.getAttribute('data-dp');
      if (total < step.count) { picks[n] = (picks[n] || 0) + 1; }
      else if (step.count === 1) { state.picks[state.i] = {}; state.picks[state.i][n] = 1; }
      render();
    });
    document.addEventListener('keydown', function onKey(e){ if (e.key === 'Escape') { close(); document.removeEventListener('keydown', onKey); } });
    render();
    return true;
  }

  window.RollinDeals = {
    specs: SPECS,
    order: ORDER,
    dayOrder: DAY_ORDER,
    todayDeals: todayDeals,
    isDayDealToday: isDayDealToday,
    nextDealDay: nextDealDay,
    dealRule: dealRule,
    dealPrice: dealPrice,
    isDealDate: function(name, isoDate, c){ return isDealParts(isoParts(isoDate), name, c); },
    tacoPrice: CFG.price,
    tacoDay: tacoDay,
    nextTacoDay: nextTacoDay,
    tacoRule: tacoRule,
    tacoConfig: function(){ return CFG; },
    isTacoDate: function(isoDate, c){ return isTacoParts(isoParts(isoDate), c); },
    ready: ready,
    applyTacoPricing: applyTacoPricing,
    shortName: shortName,
    openPicker: openPicker
  };
})();
