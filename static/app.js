// Stocks Analyzer UI — plain JS, no build step.
const $ = (s) => document.querySelector(s);
// ---- Auth: app token kept in this browser, sent as a Bearer header ----
const TOKEN_KEY = 'stocks-analyzer-token';
const getToken = () => { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; } };
const setToken = (t) => { try { localStorage.setItem(TOKEN_KEY, t); } catch { /* private mode */ } };
let signinWaiters = [];
function requireSignin() {
  return new Promise((resolve) => {
    signinWaiters.push(resolve);
    if (!$('#signin').open) $('#signin').showModal();
  });
}
const api = async (path, opts = {}) => {
  for (;;) {
    const res = await fetch(path, { ...opts, headers: { ...(opts.headers || {}), Authorization: `Bearer ${getToken()}` } });
    if (res.status === 401) { await requireSignin(); continue; }
    if (!res.ok) {
      const err = new Error((await res.json().catch(() => ({}))).detail || res.statusText);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }
};

const fmt = {
  pct: (v) => v == null ? '—' : `<span class="${v >= 0 ? 'up' : 'down'}">${(v * 100).toFixed(1)}%</span>`,
  num: (v, d = 2) => v == null ? '—' : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }),
  usd: (v) => v == null ? '—' : v.toLocaleString(undefined, { style: 'currency', currency: 'USD' }),
  big: (v) => v == null ? '—' : v >= 1e9 ? (v / 1e9).toFixed(1) + 'B' : v >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : v.toFixed(0),
  esc: (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])),
};

let rows = [];
let watchlist = new Set();
let sort = { key: 'ret_3m', desc: true };

// Generic sortable table: cols = [{key, label, f(row) -> html, l: leftAlign}]
function renderTable(el, cols, data, sortState, onSort, onClick, limit = Infinity) {
  const sorted = [...data].sort((a, b) => {
    const x = a[sortState.key], y = b[sortState.key];
    if (x == null) return 1; if (y == null) return -1;
    return (x > y ? 1 : x < y ? -1 : 0) * (sortState.desc ? -1 : 1);
  }).slice(0, limit);
  el.innerHTML = `<thead><tr>${cols.map((c) =>
    `<th data-k="${c.key}" class="${c.l ? 'l' : ''}${c.sm === false ? ' hide-sm' : ''}">${c.label}${sortState.key === c.key ? (sortState.desc ? ' ▾' : ' ▴') : ''}</th>`).join('')}</tr></thead>
    <tbody>${sorted.map((r, i) => `<tr data-i="${i}">${cols.map((c) =>
      `<td class="${c.l ? 'l' : ''}${c.sm === false ? ' hide-sm' : ''}">${c.f ? c.f(r) : fmt.esc(r[c.key])}</td>`).join('')}</tr>`).join('')}</tbody>`;
  el.querySelectorAll('th').forEach((th) => th.onclick = () => {
    const k = th.dataset.k;
    onSort(sortState.key === k ? { key: k, desc: !sortState.desc } : { key: k, desc: true });
  });
  if (onClick) el.querySelectorAll('tbody tr').forEach((tr) => tr.onclick = () => onClick(sorted[tr.dataset.i]));
}

// ---- Screener ----
const screenerCols = [
  { key: 'symbol', label: 'Symbol', f: (r) => `${watchlist.has(r.symbol) ? '<span class="star">★</span> ' : ''}<b>${fmt.esc(r.symbol)}</b>` },
  { key: 'name', sm: false, label: 'Name', l: true },
  { key: 'sector', sm: false, label: 'Sector', l: true },
  { key: 'price', label: 'Price', f: (r) => fmt.num(r.price) },
  { key: 'chg_1d', label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'ret_1m', sm: false, label: '1M', f: (r) => fmt.pct(r.ret_1m) },
  { key: 'ret_3m', label: '3M', f: (r) => fmt.pct(r.ret_3m) },
  { key: 'ret_ytd', sm: false, label: 'YTD', f: (r) => fmt.pct(r.ret_ytd) },
  { key: 'ret_1y', label: '1Y', f: (r) => fmt.pct(r.ret_1y) },
  { key: 'rel_3m', sm: false, label: 'vs SPY 3M', f: (r) => fmt.pct(r.rel_3m) },
  { key: 'rsi14', label: 'RSI', f: (r) => fmt.num(r.rsi14, 0) },
  { key: 'off_high', sm: false, label: 'Off 52w hi', f: (r) => fmt.pct(r.off_high) },
  { key: 'vol_60d', sm: false, label: 'Vol', f: (r) => fmt.num(r.vol_60d ? r.vol_60d * 100 : null, 0) + (r.vol_60d ? '%' : '') },
  { key: 'signals', sm: false, label: 'Signals', l: true, f: (r) => (r.signals || []).map((s) => `<span class="chip">${s}</span>`).join('') },
];

function renderScreener() {
  const q = $('#q').value.trim().toLowerCase();
  const sector = $('#sector').value, signal = $('#signal').value, watchOnly = $('#watchOnly').checked;
  const data = rows.filter((r) =>
    (!q || r.symbol.toLowerCase().includes(q) || (r.name || '').toLowerCase().includes(q)) &&
    (!sector || r.sector === sector) &&
    (!signal || (r.signals || []).includes(signal)) &&
    (!watchOnly || watchlist.has(r.symbol)));
  $('#count').textContent = `${data.length} of ${rows.length}`;
  renderTable($('#screener'), screenerCols, data, sort, (s) => { sort = s; renderScreener(); }, (r) => openDetail(r.symbol));
}

async function loadScreener() {
  const snap = await api('/api/screener');
  rows = snap.rows;
  $('#updated').textContent = snap.refresh.running ? 'Refreshing…'
    : snap.updated_at ? `Updated ${new Date(snap.updated_at).toLocaleString()}` : 'No data yet';
  const sectors = [...new Set(rows.map((r) => r.sector))].sort();
  const cur = $('#sector').value;
  $('#sector').innerHTML = '<option value="">All sectors</option>' + sectors.map((s) => `<option>${fmt.esc(s)}</option>`).join('');
  $('#sector').value = cur;
  renderScreener();
  return snap.refresh;
}

async function pollRefresh() {
  const st = await loadScreener();
  if (st.running) setTimeout(pollRefresh, 3000);
  else if (st.error) $('#updated').textContent = `Refresh failed: ${st.error}`;
}

// ---- Sectors ----
let sectorSort = { key: 'ret_3m', desc: true }, sectorData = [];
const sectorCols = [
  { key: 'sector', label: 'Sector' },
  { key: 'count', label: 'Stocks' },
  { key: 'chg_1d', label: '1D (median)', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'ret_1w', sm: false, label: '1W', f: (r) => fmt.pct(r.ret_1w) },
  { key: 'ret_1m', sm: false, label: '1M', f: (r) => fmt.pct(r.ret_1m) },
  { key: 'ret_3m', label: '3M', f: (r) => fmt.pct(r.ret_3m) },
  { key: 'ret_ytd', sm: false, label: 'YTD', f: (r) => fmt.pct(r.ret_ytd) },
  { key: 'ret_1y', label: '1Y', f: (r) => fmt.pct(r.ret_1y) },
  { key: 'pct_above_200d', sm: false, label: '% above 200D', f: (r) => fmt.num(r.pct_above_200d * 100, 0) + '%' },
];
function renderSectors() {
  renderTable($('#sectors'), sectorCols, sectorData, sectorSort, (s) => { sectorSort = s; renderSectors(); },
    (r) => { $('#sector').value = r.sector; switchTab('screener'); renderScreener(); });
}
async function loadSectors() { sectorData = await api('/api/sectors'); renderSectors(); }

// ---- Portfolio ----
let pfSort = { key: 'value', desc: true }, pfData = null;
const pfCols = [
  { key: 'symbol', label: 'Symbol', f: (r) => `<b>${fmt.esc(r.symbol)}</b>` },
  { key: 'sector', sm: false, label: 'Sector', l: true },
  { key: 'shares', label: 'Shares', f: (r) => sharesFmt(r.shares) },
  { key: 'avg_cost', sm: false, label: 'Avg cost', f: (r) => fmt.usd(r.avg_cost) },
  { key: 'price', label: 'Price', f: (r) => fmt.usd(r.price) },
  { key: 'chg_1d', sm: false, label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'value', label: 'Value', f: (r) => fmt.usd(r.value) },
  { key: 'pl', label: 'P/L', f: (r) => r.pl == null ? '—' : `<span class="${r.pl >= 0 ? 'up' : 'down'}">${fmt.usd(r.pl)}</span>` },
  { key: 'pl_pct', sm: false, label: 'P/L %', f: (r) => fmt.pct(r.pl_pct) },
  { key: 'weight', sm: false, label: 'Weight', f: (r) => r.weight == null ? '—' : (r.weight * 100).toFixed(1) + '%' },
];
// Plain-language definitions, shown on hover for card labels and in the page footer.
const GLOSSARY = [
  ['IV rank', 'Where implied volatility sits in its own past-year range: 0% = lowest, 100% = highest.'],
  ['straddle', 'Buying the at-the-money call and put. Its price is the move the market is charging for, up or down, by expiry.'],
  ['Expected move', 'The at-the-money straddle price: the size of move, either way, that options are pricing in by expiry.'],
  ['Implied vol', 'Implied volatility (IV): how big a move option prices assume, expressed per year.'],
  ['Realized vol', 'How much the stock has actually been moving recently, on the same yearly scale as IV.'],
  ['VIX1D', 'VIX1D / VIX9D / VIX: the market\'s expected S&P 500 volatility over the next 1 day, 9 days and 30 days. Higher = more movement priced in.'],
  ['DTE', 'Days to expiry. 0DTE = the option expires today.'],
  ['Delta', 'How much the position gains or loses for a $1 move in the stock, in shares.'],
  ['Theta', 'What time decay earns (+) or costs (−) the position per day if nothing else changes.'],
  ['Vega', 'How much the position gains or loses if implied volatility rises one point.'],
  ['Profit factor', 'Total won ÷ total lost. Above 1 = profitable overall.'],
  ['Win rate', 'Share of trades that made money.'],
];
const tipFor = (label) => {
  const l = String(label).toLowerCase();
  const hit = GLOSSARY.find(([k]) => l.includes(k.toLowerCase()));
  return hit ? hit[1] : '';
};
const card = (k, v) => {
  const tip = tipFor(k.replace(/<[^>]*>/g, ''));
  return `<div class="card"><div class="k"${tip ? ` title="${fmt.esc(tip)}" data-tip` : ''}>${k}</div><div class="v">${v}</div></div>`;
};
function renderPortfolio() {
  if (!pfData || pfData.empty) {
    $('#pfSummary').innerHTML = '<p class="muted">No portfolio imported yet.</p>';
    $('#portfolio').innerHTML = '';
    return;
  }
  const p = pfData;
  $('#pfSummary').innerHTML = card('Value', fmt.usd(p.total_value)) + card('Cost basis', fmt.usd(p.total_cost)) +
    card('Unrealized P/L', `<span class="${p.total_pl >= 0 ? 'up' : 'down'}">${fmt.usd(p.total_pl)}</span>`) +
    (p.realized_pl != null ? card('Realized P/L', fmt.usd(p.realized_pl)) : '') +
    (p.dividends != null ? card('Dividends', fmt.usd(p.dividends)) : '') +
    Object.entries(p.sector_weights).slice(0, 4).map(([s, w]) => card(fmt.esc(s), (w * 100).toFixed(1) + '%')).join('');
  renderTable($('#portfolio'), pfCols, p.holdings, pfSort, (s) => { pfSort = s; renderPortfolio(); }, (r) => openDetail(r.symbol));
}
async function loadPortfolio() { pfData = await api('/api/portfolio'); renderPortfolio(); }

$('#csv').onchange = async (e) => {
  const file = e.target.files[0]; if (!file) return;
  try {
    const r = await api('/api/portfolio/import', { method: 'POST', headers: { 'Content-Type': 'text/csv' }, body: await file.text() });
    alert(`Imported ${r.holdings} holdings`);
    loadPortfolio();
  } catch (err) { alert(`Import failed: ${err.message}`); }
  e.target.value = '';
};
$('#clearPf').onclick = async () => {
  if (confirm('Remove the imported portfolio?')) { await api('/api/portfolio', { method: 'DELETE' }); loadPortfolio(); }
};

// ---- Detail dialog ----
let charts = [];
let detailSymbol = null;
async function openDetail(symbol) {
  detailSymbol = symbol;
  const d = await api(`/api/stock/${encodeURIComponent(symbol)}?window=${$('#dWindow').value}`);
  if (detailSymbol !== symbol) return;
  const s = d.summary;
  $('#dTitle').textContent = `${d.symbol} ${fmt.num(s.price)}`;
  $('#dSub').textContent = [d.name, d.sector, d.industry, `as of ${s.as_of}`].filter(Boolean).join(' · ');
  $('#dStats').innerHTML = card('1D', fmt.pct(s.chg_1d)) + card('1M', fmt.pct(s.ret_1m)) + card('YTD', fmt.pct(s.ret_ytd)) +
    card('1Y', fmt.pct(s.ret_1y)) + card('RSI 14', fmt.num(s.rsi14, 0)) + card('SMA 50 / 200', `${fmt.num(s.sma50, 0)} / ${fmt.num(s.sma200, 0)}`) +
    card('52w range', `${fmt.num(s.low_52w, 0)}–${fmt.num(s.high_52w, 0)}`) + card('Avg volume', fmt.big(s.avg_volume));
  const updateWatch = () => $('#dWatch').textContent = watchlist.has(d.symbol) ? '★ Watching' : '☆ Watch';
  updateWatch();
  $('#dWatch').onclick = async () => {
    watchlist.has(d.symbol) ? watchlist.delete(d.symbol) : watchlist.add(d.symbol);
    watchlist = new Set(await api('/api/watchlist', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify([...watchlist]) }));
    updateWatch(); renderScreener();
  };
  if (!$('#detail').open) $('#detail').showModal();
  $('#dTrend').innerHTML = trendText(d.symbol, d.trend.summary, `${d.trend.window}-day`);
  drawCharts(d.chart, d.trend);
}
$('#dWindow').onchange = () => { if (detailSymbol) openDetail(detailSymbol); };

// One-line plain-language reading of the latest speed and acceleration.
function trendText(sym, s, windowLabel) {
  if (!s || s.speed == null) return '<span class="muted">Not enough data yet.</span>';
  const cls = s.state.startsWith('rising') ? 'up' : s.state.startsWith('falling') ? 'down' : '';
  const since = !s.direction_since ? null
    : s.unit === '%/hour' ? s.direction_since.slice(11, 16) : s.direction_since.replace(' 00:00', '');
  return `<span class="${cls}">${fmt.esc(sym)} ${fmt.esc(s.state)}</span>: ` +
    `${s.speed >= 0 ? '+' : ''}${s.speed.toFixed(s.unit === '%/hour' ? 3 : 2)}${s.unit}, ` +
    `${s.pace_vs_usual.toFixed(1)}× its usual pace` +
    `<div class="sub">${windowLabel} slope.${s.turned_recently ? ' Direction changed in the last few bars.' : ''}` +
    `${since ? ` Moving this way since ${fmt.esc(since)}.` : ''}</div>`;
}

// Speed / acceleration histograms, kept in step with a main chart by TIME (not bar
// position: these series start later than the price, because each needs a full window).
function addTrendCharts(mainChart, trend, speedEl, accelEl, extra = {}) {
  const opts = { ...chartOpts(), ...extra };
  const fmtFor = (pts) => {
    const big = Math.max(...pts.map((p) => Math.abs(p.value)), 1e-9);
    const precision = Math.min(5, Math.max(0, 2 - Math.floor(Math.log10(big))));
    return { type: 'price', precision, minMove: 10 ** -precision };
  };
  const sp = LightweightCharts.createChart(speedEl, opts);
  sp.addHistogramSeries({ priceFormat: fmtFor(trend.speed) })
    .setData(trend.speed.map((p) => ({ ...p, color: p.value >= 0 ? '#148a4b' : '#c7372f' })));
  const ac = LightweightCharts.createChart(accelEl, opts);
  ac.addHistogramSeries({ priceFormat: fmtFor(trend.accel) })
    .setData(trend.accel.map((p) => ({ ...p, color: p.value >= 0 ? '#2f6fed' : '#e0a800' })));
  syncByTime([mainChart, sp, ac]);
  return [sp, ac];
}

function syncByTime(list) {
  let busy = false;
  list.forEach((src) => src.timeScale().subscribeVisibleTimeRangeChange((r) => {
    if (busy || !r) return;
    busy = true;
    list.forEach((dst) => { if (dst !== src) { try { dst.timeScale().setVisibleRange(r); } catch { /* not drawn yet */ } } });
    busy = false;
  }));
}

function drawCharts(c, trend) {
  charts.forEach((ch) => ch.remove()); charts = [];
  if (!window.LightweightCharts) { $('#chart').textContent = 'Chart library failed to load.'; return; }
  const dark = matchMedia('(prefers-color-scheme: dark)').matches;
  const opts = { rightPriceScale: { minimumWidth: 78 }, layout: { background: { color: 'transparent' }, textColor: dark ? '#9399a6' : '#6b6f7a' },
    grid: { vertLines: { visible: false }, horzLines: { color: dark ? '#2a2e36' : '#e3e4e8' } }, autoSize: true };
  const main = LightweightCharts.createChart($('#chart'), opts);
  main.addCandlestickSeries().setData(c.candles);
  main.addLineSeries({ color: '#2f6fed', lineWidth: 1, title: 'SMA50' }).setData(c.sma50);
  main.addLineSeries({ color: '#e0a800', lineWidth: 1, title: 'SMA200' }).setData(c.sma200);
  const rsi = LightweightCharts.createChart($('#rsiChart'), opts);
  const r = rsi.addLineSeries({ color: '#8b5cf6', lineWidth: 1, title: 'RSI' });
  r.setData(c.rsi14);
  [30, 70].forEach((p) => r.createPriceLine({ price: p, color: '#888', lineStyle: 2, lineWidth: 1 }));
  charts = [main, rsi];
  if (trend) charts.push(...addTrendCharts(main, trend, $('#speedChart'), $('#accelChart')));
  else syncByTime([main, rsi]);
  if (trend) syncByTime([main, rsi]);
  // Show the last ~6 months by default; scroll or pinch to see more.
  const last = c.candles.length ? c.candles[c.candles.length - 1].time : null;
  if (last) {
    const from = new Date(last); from.setMonth(from.getMonth() - 6);
    main.timeScale().setVisibleRange({ from: from.toISOString().slice(0, 10), to: last });
  }
}
$('#dClose').onclick = () => $('#detail').close();

// ---- Options history (from CSV) ----
let optData = null, optGroupSort = { key: 'trades', desc: true }, optTripSort = { key: 'close_date', desc: true };
const money = (v) => v == null ? '—' : `<span class="${v >= 0 ? 'up' : 'down'}">${fmt.usd(v)}</span>`;
const pctPlain = (v) => v == null ? '—' : (v * 100).toFixed(0) + '%';
const groupCols = [
  { key: 'group', label: 'Group' },
  { key: 'trades', label: 'Trades' },
  { key: 'win_rate', label: 'Win rate', f: (r) => pctPlain(r.win_rate) },
  { key: 'total_pl', label: 'Total P/L', f: (r) => money(r.total_pl) },
  { key: 'expectancy', label: 'Avg P/L per trade', f: (r) => money(r.expectancy) },
  { key: 'avg_win', sm: false, label: 'Avg win', f: (r) => money(r.avg_win) },
  { key: 'avg_loss', sm: false, label: 'Avg loss', f: (r) => money(r.avg_loss) },
  { key: 'profit_factor', sm: false, label: 'Profit factor', f: (r) => fmt.num(r.profit_factor) },
  { key: 'largest_loss', sm: false, label: 'Largest loss', f: (r) => money(r.largest_loss) },
];
const contract = (r) => `<b>${fmt.esc(r.underlying)}</b> ${fmt.esc(r.expiry)} ${fmt.num(r.strike)} ${fmt.esc(r.type)}`;
const tripCols = [
  { key: 'close_date', label: 'Closed', f: (r) => fmt.esc(r.close_date) },
  { key: 'underlying', label: 'Contract', l: true, f: contract },
  { key: 'side', sm: false, label: 'Side', l: true },
  { key: 'qty', sm: false, label: 'Qty', f: (r) => fmt.num(r.qty, 0) },
  { key: 'dte_at_open', sm: false, label: 'DTE at open', f: (r) => r.dte_at_open ?? '—' },
  { key: 'hold_days', sm: false, label: 'Held (days)', f: (r) => r.hold_days ?? '—' },
  { key: 'premium', sm: false, label: 'Premium', f: (r) => fmt.usd(r.premium) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
  { key: 'pl_pct', sm: false, label: 'P/L % of premium', f: (r) => fmt.pct(r.pl_pct) },
  { key: 'outcome', label: 'Outcome', l: true },
];
const openCols = [
  { key: 'underlying', label: 'Contract', f: contract },
  { key: 'side', label: 'Side', l: true },
  { key: 'qty', label: 'Qty', f: (r) => fmt.num(r.qty, 0) },
  { key: 'open_date', label: 'Opened', f: (r) => fmt.esc(r.open_date) },
  { key: 'cost_per_contract', label: 'Cost per contract', f: (r) => fmt.usd(r.cost_per_contract) },
];
function renderOptions() {
  if (!optData || optData.empty) {
    $('#optSummary').innerHTML = `<p class="muted">${optData && optData.has_portfolio
      ? 'The imported file has no options trades (or it is a simple holdings CSV). Import a Robinhood activity report on the Portfolio tab.'
      : 'Import a Robinhood activity report on the Portfolio tab to grade your options trades.'}</p>`;
    ['#optGroups', '#optOpen', '#optTrips'].forEach((t) => $(t).innerHTML = '');
    return;
  }
  const o = optData.overall;
  $('#optSummary').innerHTML = card('Round trips', o.trades) + card('Win rate', pctPlain(o.win_rate)) +
    card('Total P/L', money(o.total_pl)) + card('Avg P/L per trade', money(o.expectancy)) +
    card('Avg win / avg loss', `${fmt.usd(o.avg_win)} / ${fmt.usd(o.avg_loss)}`) +
    card('Profit factor', fmt.num(o.profit_factor)) + card('Largest loss', money(o.largest_loss)) +
    card('Bought contracts expired worthless', pctPlain(o.long_expired_worthless)) +
    (optData.unmatched_rows ? card('Unmatched rows', `${optData.unmatched_rows} <span class="muted">(opened before report start)</span>`) : '');
  renderTable($('#optGroups'), groupCols, optData.by[$('#optGroup').value], optGroupSort, (s) => { optGroupSort = s; renderOptions(); });
  renderTable($('#optOpen'), openCols, optData.open, { key: 'open_date', desc: true }, () => {});
  renderTable($('#optTrips'), tripCols, optData.trips, optTripSort, (s) => { optTripSort = s; renderOptions(); });
}
async function loadOptions() { optData = await api('/api/options/history'); renderOptions(); }
$('#optGroup').onchange = renderOptions;

// ---- Robinhood (read-only) ----
const greek = (v, d = 2) => v == null ? '—' : v.toFixed(d);
const flagHtml = (f) => {
  const cls = /breached|within|down/.test(f) ? 'warn' : /profit|up /.test(f) ? 'good' : '';
  return `<span class="flag ${cls}">${fmt.esc(f)}</span>`;
};
const rhOptCols = [
  { key: 'flags', label: 'Watch', l: true, f: (r) => (r.flags || []).map(flagHtml).join('') || '<span class="muted">—</span>' },
  { key: 'expiry', label: 'Contract', f: contract },
  { key: 'distance_pct', sm: false, label: 'Price vs strike', f: (r) => r.distance_pct == null ? '—' :
    `${fmt.num(r.underlying_price)} <span class="muted">(${r.distance_pct > 0 ? 'strike ' + pct1(r.distance_pct) + ' above' : 'strike ' + pct1(-r.distance_pct) + ' below'})</span>` },
  { key: 'dte', label: 'DTE' },
  { key: 'side', label: 'Side', l: true },
  { key: 'qty', label: 'Qty', f: (r) => fmt.num(r.qty, 0) },
  { key: 'avg_price', sm: false, label: 'Avg price', f: (r) => fmt.num(r.avg_price) },
  { key: 'mark', label: 'Mark', f: (r) => fmt.num(r.mark) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
  { key: 'pl_pct', sm: false, label: 'P/L %', f: (r) => fmt.pct(r.pl_pct) },
  { key: 'implied_volatility', sm: false, label: 'IV', f: (r) => pctPlain(r.implied_volatility) },
  { key: 'delta', sm: false, label: 'Delta', f: (r) => greek(r.delta) },
  { key: 'theta', sm: false, label: 'Theta/day', f: (r) => greek(r.theta, 3) },
];
const rhStockCols = [
  { key: 'symbol', label: 'Symbol', f: (r) => `<b>${fmt.esc(r.symbol)}</b>` },
  { key: 'name', sm: false, label: 'Name', l: true },
  { key: 'shares', label: 'Shares', f: (r) => sharesFmt(r.shares) },
  { key: 'avg_cost', sm: false, label: 'Avg cost', f: (r) => fmt.usd(r.avg_cost) },
  { key: 'price', label: 'Price', f: (r) => fmt.usd(r.price) },
  { key: 'chg_1d', sm: false, label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'value', sm: false, label: 'Value', f: (r) => fmt.usd(r.value) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
];
const LOGIN_HELP = `<p>To connect, open a terminal on the server, go to the Stocks_Analyzer folder
  (inside the manager's <code>projects/</code> folder), and run:</p>
  <p><code>.venv/bin/python -m app.rh_login</code></p>
  <p class="muted">Enter your Robinhood login there and approve the push notification in the Robinhood app.
  Your password is never stored, and this app has no code that can place trades.</p>
  <button id="rhRetry">Check again</button>`;
async function loadRobinhood() {
  const st = await api('/api/robinhood/status');
  const body = $('#rhBody');
  if (!st.connected) {
    body.hidden = true;
    const why = st.reason === 'expired' ? '<p><b>Your Robinhood session expired.</b></p>'
      : st.reason === 'error' ? `<p><b>${fmt.esc(st.error)}</b></p>` : '<p><b>Not connected to Robinhood.</b></p>';
    $('#rhStatus').className = `notice ${st.reason === 'not_logged_in' ? '' : 'error'}`;
    $('#rhStatus').innerHTML = why + (st.reason === 'not_logged_in' ? '' : '<p>Live quotes have fallen back to Yahoo (about 15 minutes delayed).</p>') + LOGIN_HELP;
    $('#rhRetry').onclick = loadRobinhood;
    return;
  }
  $('#rhStatus').className = `notice ${st.renewal_failed ? 'error' : st.expiring_soon ? 'warn' : ''}`;
  $('#rhStatus').innerHTML = (st.expiring_soon || st.renewal_failed
    ? `<b>Robinhood session expires in ${st.expires_in_hours < 48 ? Math.round(st.expires_in_hours) + ' hours' : (st.expires_in_hours / 24).toFixed(1) + ' days'}.</b>
       ${st.renewal_failed ? 'Automatic renewal failed: log in again before then (on the server: <code>.venv/bin/python -m app.rh_login</code>), or live data falls back to Yahoo (delayed).'
         : 'The app will try to renew it automatically during the last day.'}<br>` : '') +
    `Connected to Robinhood (read-only use). Session expires in ${st.expires_in_hours} h.
    <button id="rhDisconnect" class="ghost">Disconnect</button>`;
  $('#rhDisconnect').onclick = async () => {
    if (confirm('Delete the saved Robinhood session from this server?')) {
      await api('/api/robinhood/session', { method: 'DELETE' }); loadRobinhood();
    }
  };
  body.hidden = false;
  try {
    const pos = await api('/api/robinhood/positions');
    $('#rhStatus').innerHTML += ` <span class="hint">· positions updated ${new Date().toLocaleTimeString()} (auto every minute)</span>`;
    renderTable($('#rhOptions'), rhOptCols, pos.options, { key: 'dte', desc: false }, () => {});
    renderTable($('#rhStocks'), rhStockCols, pos.stocks, { key: 'value', desc: true }, () => {}, (r) => openDetail(r.symbol));
    if (!pos.options.length) $('#rhOptions').innerHTML = '<tbody><tr><td class="muted">No open option positions.</td></tr></tbody>';
  } catch (err) { $('#rhStatus').innerHTML += `<p class="down">${fmt.esc(err.message)}</p>`; }
}

async function loadExpirations() {
  const sym = $('#chainSym').value.trim().toUpperCase();
  if (!sym) return;
  $('#chainInfo').textContent = 'Loading expirations…';
  try {
    const d = await api(`/api/robinhood/expirations/${encodeURIComponent(sym)}`);
    $('#chainExp').innerHTML = d.expirations.slice(0, 40).map((e) => `<option>${fmt.esc(e)}</option>`).join('');
    $('#chainInfo').textContent = '';
  } catch (err) { $('#chainInfo').textContent = err.message; }
}
$('#chainSym').addEventListener('change', loadExpirations);
$('#chainLoad').onclick = async () => {
  const sym = $('#chainSym').value.trim().toUpperCase();
  if (!$('#chainExp').value) await loadExpirations();
  const exp = $('#chainExp').value; if (!sym || !exp) return;
  $('#chainInfo').textContent = 'Loading chain…';
  try {
    const c = await api(`/api/robinhood/chain/${encodeURIComponent(sym)}?expiration=${exp}&strikes=${$('#chainWidth').value}`);
    const em = c.expected_move;
    $('#chainInfo').innerHTML = `${c.symbol} ${fmt.usd(c.spot)} · ${c.dte} DTE` +
      (em ? ` · expected move ±${fmt.usd(em.dollars)} (±${(em.pct * 100).toFixed(1)}%): ${fmt.num(em.low)}–${fmt.num(em.high)}` : '');
    renderChain(c);
  } catch (err) { $('#chainInfo').textContent = err.message; }
};
function renderChain(c) {
  const atm = c.expected_move ? c.expected_move.strike : null;
  const side = (o, itm) => {
    o = o || {};
    const spread = o.bid != null && o.ask != null && o.ask > 0 ? (o.ask - o.bid) / ((o.ask + o.bid) / 2) : null;
    const cls = itm ? 'itm' : '';
    return [`${fmt.num(o.bid)} / ${fmt.num(o.ask)}`, spread == null ? '—' : (spread * 100).toFixed(0) + '%',
      pctPlain(o.implied_volatility), greek(o.delta), greek(o.theta, 3), fmt.big(o.open_interest), pctPlain(o.chance_long)]
      .map((v) => `<td class="${cls}">${v}</td>`);
  };
  const heads = ['Bid / ask', 'Spread', 'IV', 'Delta', 'Theta', 'OI', 'Win% (buy)'];
  $('#chain').innerHTML = `<thead><tr><th colspan="7" class="l">Calls</th><th></th><th colspan="7" class="l">Puts</th></tr>
    <tr>${heads.map((h) => `<th>${h}</th>`).join('')}<th>Strike</th>${heads.map((h) => `<th>${h}</th>`).join('')}</tr></thead>
    <tbody>${c.rows.map((r) => `<tr>${side(r.call, c.spot && r.strike < c.spot).join('')}
      <td class="${r.strike === atm ? 'atm' : ''}">${fmt.num(r.strike)}</td>${side(r.put, c.spot && r.strike > c.spot).join('')}</tr>`).join('')}</tbody>`;
}

// ---- Odds & strategy ----
let odds = null, oddsTargets = [], oddsChain = null, legs = [], oddsCharts = [];
const pct0 = (v) => v == null ? '—' : (v * 100).toFixed(0) + '%';
const pct1 = (v) => v == null ? '—' : (v * 100).toFixed(1) + '%';
// Small moves (0DTE) need two decimals or different numbers read the same.
const sharesFmt = (v) => v == null ? '—' : (+v).toLocaleString(undefined, { maximumFractionDigits: 4 });
const pctA = (v) => v == null ? '—' : (v * 100).toFixed(Math.abs(v) < 0.01 ? 2 : 1) + '%';
const chartOpts = () => {
  const dark = matchMedia('(prefers-color-scheme: dark)').matches;
  return { layout: { background: { color: 'transparent' }, textColor: dark ? '#9399a6' : '#6b6f7a' },
    grid: { vertLines: { visible: false }, horzLines: { color: dark ? '#2a2e36' : '#e3e4e8' } }, autoSize: true,
    rightPriceScale: { minimumWidth: 78 } };
};

async function oddsExpirations() {
  const sym = $('#oddsSym').value.trim().toUpperCase(); if (!sym) return;
  $('#oddsInfo').textContent = 'Loading expirations…';
  try {
    const d = await api(`/api/options/expirations/${encodeURIComponent(sym)}`);
    $('#oddsExp').innerHTML = d.expirations.slice(0, 40).map((e) => `<option>${fmt.esc(e)}</option>`).join('');
    // Default to the first expiry about a week or more out.
    const wk = d.expirations.find((e) => (new Date(e) - new Date()) / 864e5 >= 6);
    if (wk) $('#oddsExp').value = wk;
    $('#oddsInfo').textContent = `Data: ${d.source}`;
  } catch (err) { $('#oddsInfo').textContent = err.message; }
}

let oddsSeq = 0;
async function loadOdds() {
  const sym = $('#oddsSym').value.trim().toUpperCase();
  if (!$('#oddsExp').value) await oddsExpirations();
  const exp = $('#oddsExp').value; if (!sym || !exp) return;
  const seq = ++oddsSeq;
  $('#oddsInfo').textContent = 'Loading…';
  try {
    const q = oddsTargets.length ? `&targets=${oddsTargets.join(',')}` : '';
    const [o, ch] = await Promise.all([
      api(`/api/odds/${encodeURIComponent(sym)}?expiration=${encodeURIComponent(exp)}${q}`),
      api(`/api/options/chain/${encodeURIComponent(sym)}?expiration=${encodeURIComponent(exp)}`)]);
    if (seq !== oddsSeq) return;  // a newer request was made while this one ran
    [odds, oddsChain] = [o, ch];
    $('#oddsInfo').textContent = `Data: ${odds.source}`;
    $('#oddsBody').hidden = false;
    renderOdds();
    renderLegs();
    loadIvHistory(sym);
  } catch (err) { $('#oddsInfo').textContent = err.message; }
}

function renderOdds() {
  const o = odds, em = o.expected_move, r = o.range, rk = o.iv_rank, rec = o.expected_move_record;
  const rank = rk.rank == null ? `collecting (${rk.days}/20 days)` : `${pct0(rk.rank)} <span class="muted">(pctile ${pct0(rk.percentile)})</span>`;
  $('#oddsCards').innerHTML = card(`${fmt.esc(o.symbol)} price`, fmt.usd(o.spot)) +
    card('Days to expiry', `${o.dte} <span class="muted">(${o.trading_days} sessions)</span>`) +
    card('Implied vol (ATM)', pct1(o.iv)) + card('Realized vol (20d)', pct1(o.rv20)) +
    card('IV rank (1y)', rank) +
    card('Expected move', `±${fmt.usd(em.dollars)} <span class="muted">(±${pct1(em.pct)})</span>`) +
    card('Expected range', `${fmt.num(r.low)}–${fmt.num(r.high)}`) +
    card('Finishes inside range', `${pct0(r.implied)} market · ${pct0(r.historical && r.historical.at_expiry)} history`) +
    card('Never leaves range', `${pct0(r.historical && r.historical.whole_time)} <span class="muted">history</span>`) +
    card('Expected move held', rec.samples ? `${pct0(rec.inside_rate)} <span class="muted">of ${rec.samples}</span>` : '<span class="muted">needs logged history</span>');
  $('#oddsBasis').textContent = `history: ${o.history_windows} windows of ${o.trading_days} sessions over ${o.history_years ?? 0} years · IV from ${o.iv_source}`;
  const hp = (h, k) => h && h[k] != null ? pct0(h[k]) : '—';
  const dc = (x, k) => x.historical && x.historical[k] != null && Math.abs(x.implied[k] - x.historical[k]) >= 0.10 ? 'diff' : '';
  $('#oddsTable').innerHTML = `<thead><tr><th class="l">Level</th><th>Price</th><th class="hide-sm">Move</th>
      <th>Finish above<br><span class="muted">market · history</span></th>
      <th class="hide-sm">Finish below<br><span class="muted">market · history</span></th>
      <th>Touch before expiry<br><span class="muted">market · history</span></th></tr></thead><tbody>` +
    o.odds.map((x) => `<tr><td class="l">${fmt.esc(x.label)}</td><td>${fmt.num(x.target)}</td><td class="hide-sm">${fmt.pct(x.distance)}</td>
      <td class="${dc(x, 'above')}">${pct0(x.implied.above)} · ${hp(x.historical, 'above')}</td>
      <td class="hide-sm ${dc(x, 'below')}">${pct0(x.implied.below)} · ${hp(x.historical, 'below')}</td>
      <td class="${dc(x, 'touch')}">${pct0(x.implied.touch)} · ${hp(x.historical, 'touch')}</td></tr>`).join('') + '</tbody>';
  drawCone();
}

function drawCone() {
  oddsCharts.forEach((c) => c.remove()); oddsCharts = [];
  if (!window.LightweightCharts) return;
  const ch = LightweightCharts.createChart($('#coneChart'), chartOpts());
  ch.addLineSeries({ color: '#2f6fed', lineWidth: 2, title: odds.symbol }).setData(odds.recent);
  const band = (key, style, color) => ch.addLineSeries({ color, lineWidth: 1, lineStyle: style, lastValueVisible: true, priceLineVisible: false })
    .setData(odds.cone.map((p) => ({ time: p.time, value: p[key] })));
  band('up1', 2, '#e0a800'); band('dn1', 2, '#e0a800'); band('up2', 3, '#c7372f'); band('dn2', 3, '#c7372f');
  ch.timeScale().fitContent();
  oddsCharts.push(ch);
}

$('#oddsSym').addEventListener('change', () => { $('#oddsExp').innerHTML = ''; oddsTargets = []; legs = []; oddsExpirations(); });
$('#oddsLoad').onclick = loadOdds;
$('#oddsExp').onchange = () => { legs = []; loadOdds(); };
$('#oddsAddTarget').onclick = () => {
  const v = parseFloat($('#oddsTarget').value);
  if (v > 0) { oddsTargets = [...oddsTargets, v].slice(-5); $('#oddsTarget').value = ''; loadOdds(); }
};

// Strategy legs editor
function renderLegs() {
  const strikes = oddsChain ? oddsChain.rows.map((r) => r.strike) : [];
  const quote = (l) => {
    const row = oddsChain && oddsChain.rows.find((r) => r.strike === Number(l.strike));
    return row && row[l.type] ? row[l.type] : null;
  };
  if (!legs.length) { $('#stLegs').innerHTML = '<tbody><tr><td class="muted l">Pick a template or add legs.</td></tr></tbody>'; return; }
  $('#stLegs').innerHTML = `<thead><tr><th class="l">Side</th><th class="l">Type</th><th>Strike</th><th>Qty</th><th>Bid / ask</th><th>Mark</th><th>IV</th><th>Delta</th><th></th></tr></thead><tbody>` +
    legs.map((l, i) => {
      const q = quote(l) || {};
      return `<tr>
        <td class="l"><select data-i="${i}" data-k="side"><option ${l.side === 'buy' ? 'selected' : ''}>buy</option><option ${l.side === 'sell' ? 'selected' : ''}>sell</option></select></td>
        <td class="l"><select data-i="${i}" data-k="type"><option ${l.type === 'call' ? 'selected' : ''}>call</option><option ${l.type === 'put' ? 'selected' : ''}>put</option></select></td>
        <td><select data-i="${i}" data-k="strike">${strikes.map((k) => `<option ${k === Number(l.strike) ? 'selected' : ''}>${k}</option>`).join('')}</select></td>
        <td><input data-i="${i}" data-k="qty" type="number" min="1" max="100" value="${l.qty}" style="width:4em"></td>
        <td>${fmt.num(q.bid)} / ${fmt.num(q.ask)}</td><td>${fmt.num(q.mark)}</td><td>${pct0(q.implied_volatility)}</td><td>${q.delta == null ? '—' : q.delta.toFixed(2)}</td>
        <td><button class="ghost" data-del="${i}">✕</button></td></tr>`;
    }).join('') + '</tbody>';
  $('#stLegs').querySelectorAll('select, input').forEach((el) => el.onchange = () => {
    const l = legs[el.dataset.i];
    l[el.dataset.k] = el.dataset.k === 'qty' ? Math.max(1, parseInt(el.value, 10) || 1) : el.dataset.k === 'strike' ? Number(el.value) : el.value;
    renderLegs();
  });
  $('#stLegs').querySelectorAll('[data-del]').forEach((b) => b.onclick = () => { legs.splice(b.dataset.del, 1); renderLegs(); });
}
$('#stAddLeg').onclick = () => {
  if (!oddsChain || legs.length >= 4) return;
  const atm = oddsChain.rows.reduce((a, r) => Math.abs(r.strike - oddsChain.spot) < Math.abs(a.strike - oddsChain.spot) ? r : a);
  legs.push({ side: 'buy', type: 'call', strike: atm.strike, qty: 1 }); renderLegs();
};
$('#stTemplate').onchange = () => { if ($('#stTemplate').value) analyzeStrategy($('#stTemplate').value); };
$('#stAnalyze').onclick = () => analyzeStrategy(null);

async function analyzeStrategy(template) {
  if (!odds) return;
  const body = { symbol: odds.symbol, expiration: odds.expiration,
    take_profit: (parseFloat($('#stTp').value) || 0) / 100, stop_loss: parseFloat($('#stSl').value) || 0 };
  if (template) body.template = template; else body.legs = legs;
  if (!template && !legs.length) return;
  try {
    const r = await api('/api/strategy', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    legs = r.legs.map((l) => ({ side: l.side, type: l.type, strike: l.strike, qty: l.qty }));
    $('#stTemplate').value = '';
    renderLegs(); renderStrategy(r);
  } catch (err) { alert(err.message); }
}

function renderStrategy(r) {
  $('#stResult').hidden = false;
  const lim = (v) => v == null ? 'unlimited' : fmt.usd(v);
  const g = r.greeks;
  $('#stCards').innerHTML = card(r.kind === 'credit' ? 'Credit received' : 'Debit paid', fmt.usd(Math.abs(r.net_premium))) +
    card('Max profit', lim(r.max_profit)) + card('Max loss', r.max_loss == null ? '<span class="down">unlimited</span>' : money(r.max_loss)) +
    card('Breakeven' + (r.breakevens.length > 1 ? 's' : ''), r.breakevens.map((b) => fmt.num(b)).join(' / ') || '—') +
    card('Delta (shares)', g.delta == null ? '—' : g.delta.toFixed(0)) +
    card('Theta per day', g.theta == null ? '—' : money(g.theta)) +
    card('Vega per IV point', g.vega == null ? '—' : money(g.vega));
  const o = r.outcomes, rules = r.rules;
  const row = (label, x) => x ? `<tr><td class="l">${label}</td><td>${pct0(x.chance_of_profit)}</td><td>${money(x.expected_pl)}</td>
    <td class="hide-sm">${x.avg_win == null ? '—' : money(x.avg_win)}</td><td class="hide-sm">${x.avg_loss == null ? '—' : money(x.avg_loss)}</td>
    <td class="hide-sm">${x.p5 == null ? '—' : `${fmt.usd(x.p5)} to ${fmt.usd(x.p95)}`}</td><td class="hide-sm">${x.days == null ? '—' : x.days}</td></tr>` : '';
  const wr = rules.with_rules;
  const ruleLabel = [rules.take_profit ? `take profit at ${pct0(rules.take_profit)}` : '', rules.stop_loss ? `stop at ${rules.stop_loss}× premium` : ''].filter(Boolean).join(', ');
  $('#stOutcomes').innerHTML = `<thead><tr><th class="l">Scenario</th><th>Chance of profit</th><th>Average P/L</th><th class="hide-sm">Avg win</th><th class="hide-sm">Avg loss</th><th class="hide-sm">Middle 90% of outcomes</th><th class="hide-sm">Avg days held</th></tr></thead><tbody>` +
    row('Hold to expiry · option market odds', { ...o.implied, days: r.dte }) +
    row(`Hold to expiry · history (${o.historical ? o.historical.windows : 0} windows)`, o.historical ? { ...o.historical, days: r.dte } : null) +
    (ruleLabel ? row(`With exits (${ruleLabel}) · simulated`, { ...wr, days: wr.avg_days_held.toFixed(1) }) : '') + '</tbody>';
  $('#stNote').innerHTML = `Average P/L is the expected value: what this trade makes per try on average, if the odds are right. ` +
    `It's the number that matters over many trades; a high chance of profit with a negative average still loses money. ` +
    (wr.took_profit != null ? `With exits: took profit ${pct0(wr.took_profit)} of the time` : '') +
    (wr.stopped_out != null ? `, stopped out ${pct0(wr.stopped_out)}.` : '.') +
    ` Prices use each leg's mark (mid); real fills are usually worse.`;
  drawPL(r);
}

const axisUsd = (v) => (v < 0 ? '-' : '') + '$' + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 });

function niceTicks(lo, hi, n = 5) {
  const span = hi - lo || 1, raw = span / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => span / x <= n) || 10 * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(10));
  return out;
}

function drawPL(r) {
  const W = Math.max(320, Math.round($('#plChart').clientWidth || 900)), H = 280, P = { l: 70, r: 16, t: 14, b: 30 };
  const xs = r.curve.price, ys1 = r.curve.at_expiry, ys2 = r.curve.halfway;
  const ymin = Math.min(...ys1, ...ys2, 0), ymax = Math.max(...ys1, ...ys2, 0);
  const pad = (ymax - ymin) * 0.08 || 1;
  const X = (v) => P.l + (v - xs[0]) / (xs[xs.length - 1] - xs[0]) * (W - P.l - P.r);
  const Y = (v) => P.t + (ymax + pad - v) / (ymax - ymin + 2 * pad) * (H - P.t - P.b);
  const path = (ys) => ys.map((y, i) => `${i ? 'L' : 'M'}${X(xs[i]).toFixed(1)},${Y(y).toFixed(1)}`).join('');
  const em = odds.expected_move;
  const yt = niceTicks(ymin, ymax, 5);
  const xt = niceTicks(xs[0], xs[xs.length - 1], W < 500 ? 4 : 7);
  const up = getComputedStyle(document.documentElement).getPropertyValue('--up');
  const down = getComputedStyle(document.documentElement).getPropertyValue('--down');
  $('#plChart').innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
    <defs><clipPath id="above"><rect x="0" y="0" width="${W}" height="${Y(0)}"/></clipPath>
      <clipPath id="below"><rect x="0" y="${Y(0)}" width="${W}" height="${H}"/></clipPath></defs>
    <rect x="${X(Math.max(em.low, xs[0]))}" y="${P.t}" width="${Math.max(0, X(Math.min(em.high, xs[xs.length - 1])) - X(Math.max(em.low, xs[0])))}" height="${H - P.t - P.b}" fill="currentColor" opacity="0.05"/>
    ${yt.map((v) => `<line class="axis" x1="${P.l}" x2="${W - P.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${P.l - 6}" y="${Y(v) + 4}" text-anchor="end">${axisUsd(v)}</text>`).join('')}
    ${xt.map((v) => `<text x="${X(v)}" y="${H - 10}" text-anchor="middle">${v.toFixed(0)}</text>`).join('')}
    <line x1="${P.l}" x2="${W - P.r}" y1="${Y(0)}" y2="${Y(0)}" stroke="currentColor" opacity="0.4"/>
    <line x1="${X(r.spot)}" x2="${X(r.spot)}" y1="${P.t}" y2="${H - P.b}" stroke="#2f6fed" stroke-dasharray="3 3"/>
    <path d="${path(ys2)}" fill="none" stroke="#8b5cf6" stroke-width="1.5" stroke-dasharray="5 4"/>
    <path d="${path(ys1)}" fill="none" stroke="${up}" stroke-width="2.5" clip-path="url(#above)"/>
    <path d="${path(ys1)}" fill="none" stroke="${down}" stroke-width="2.5" clip-path="url(#below)"/>
  </svg>
  <div class="hint">P/L at expiry (solid) and halfway to expiry (dashed purple), by price at that time. Blue line: today's price. Shaded: expected range.</div>`;
}

async function loadIvHistory(sym) {
  const d = await api(`/api/iv/${encodeURIComponent(sym)}`);
  const rows = d.rows;
  $('#ivNote').textContent = rows.length ? `${rows.length} day${rows.length > 1 ? 's' : ''} logged` : 'nothing logged yet for this symbol. SPY, QQQ, IWM, your watchlist and holdings are logged daily at 3:45pm ET; add other symbols to your watchlist.';
  const el = $('#ivChart');
  if (el._chart) { el._chart.remove(); el._chart = null; }
  if (!rows.length || !window.LightweightCharts) { el.style.height = '0'; return; }
  el.style.height = '200px';
  const ch = LightweightCharts.createChart(el, chartOpts());
  const line = (key, color, title) => ch.addLineSeries({ color, lineWidth: 2, title, priceFormat: { type: 'percent' } })
    .setData(rows.filter((r) => r[key] != null).map((r) => ({ time: r.date, value: +(r[key] * 100).toFixed(2) })));
  line('iv30', '#2f6fed', '30-day IV'); line('rv20', '#e0a800', '20-day realized'); line('front_iv', '#8b5cf6', 'front IV');
  ch.timeScale().fitContent();
  el._chart = ch;
}

async function loadIvLogStatus() {
  const s = await api('/api/ivlog');
  $('#ivLogStatus').innerHTML = `<b>Automatic IV log</b> ${s.enabled ? '' : '<span class="down">(off: STOCKS_IV_LOGGER=0)</span>'}<br>
    Saves IV, expected move, skew and realized volatility once a trading day at 3:45pm ET, using ${fmt.esc(s.source)}.
    Tracking ${s.symbols.length} symbols: ${s.symbols.map(fmt.esc).join(', ')}.<br>
    Last snapshot: ${s.last_run ? `${fmt.esc(s.last_run)} (${s.last_count} symbols)` : 'none since the app started'}${s.next_run ? ` · next: ${fmt.esc(s.next_run)}` : ''}
    ${s.errors && s.errors.length ? `<br><span class="down">${s.errors.slice(-3).map(fmt.esc).join('<br>')}</span>` : ''}
    <br><button id="ivLogNow" class="ghost" ${s.running ? 'disabled' : ''}>${s.running ? 'Logging…' : 'Log now'}</button>
    <span class="hint">A manual snapshot is replaced by the 3:45pm one, so the history stays consistent.</span>`;
  $('#ivLogNow').onclick = async () => { await api('/api/ivlog/run', { method: 'POST' }); setTimeout(loadIvLogStatus, 1500); };
}

// ---- 0DTE ----
let zData = null, zTargets = [], zChart = null, zTimer = null, zCfg = null;

async function zInit() {
  const st = await api('/api/intraday');
  zCfg = st.config;
  const cur = $('#zSym').value;
  $('#zSym').innerHTML = zCfg.symbols.map((s) => `<option>${fmt.esc(s)}</option>`).join('');
  if (cur && zCfg.symbols.includes(cur)) $('#zSym').value = cur;
  renderCollector(st);
  loadEvents();
  if (!zData) loadZ();
}

let zSeq = 0, zLoading = false;
async function loadZ(fromTimer = false) {
  const sym = $('#zSym').value; if (!sym) return;
  if (fromTimer && zLoading) return;  // don't pile up refreshes on a slow connection
  const seq = ++zSeq;
  zLoading = true;
  const params = new URLSearchParams({ days: $('#zDays').value });
  if ($('#zAt').value) params.set('at', $('#zAt').value);
  if (zTargets.length) params.set('targets', zTargets.join(','));
  params.set('trend_window', $('#zTrendWindow').value);
  $('#zInfo').textContent = 'Loading…';
  try {
    const data = await api(`/api/zerodte/${encodeURIComponent(sym)}?${params}`);
    if (seq !== zSeq) return;  // the symbol/time changed while this was loading
    zData = data;
    zData.loadedAt = Date.now();
    $('#zInfo').innerHTML = `${zData.in_session ? 'Market open' : 'Market closed: last quotes'} · data: ${zData.front ? fmt.esc(zData.front.source) : '—'} · updated <span id="zAge">${new Date().toLocaleTimeString()}</span>`;
    $('#zBody').hidden = false;
    renderZ();
  } catch (err) {
    if (seq === zSeq) $('#zInfo').textContent = err.message;
  } finally {
    if (seq === zSeq) zLoading = false;
  }
}

// "1.18× expensive" style tag, same thresholds and colors as the verdict.
const priceTag = (r) => r == null ? '—'
  : `<span class="tag ${r > 1.15 ? 'expensive' : r < 0.85 ? 'cheap' : ''}">${r.toFixed(2)}× ${r > 1.15 ? 'expensive' : r < 0.85 ? 'cheap' : 'fair'}</span>`;

function zVerdict(d) {
  const f = d.front, h = d.history;
  if (!f || !f.straddle || !h.count) return { cls: '', text: 'Not enough data for a verdict yet.', sub: '' };
  // Price vs value: the straddle's cost compared with the average move it has had to pay for.
  const ratio = f.pct / h.mean_abs;
  let cls = '', label, who = '';
  if (ratio > 1.15) { cls = 'expensive'; label = 'Options look EXPENSIVE'; who = 'favors selling premium'; }
  else if (ratio < 0.85) { cls = 'cheap'; label = 'Options look CHEAP'; who = 'favors buying options'; }
  else label = 'Options look FAIRLY PRICED';
  const text = `${label} <span class="ratio">${ratio.toFixed(2)}×</span>`;
  const sub = `Straddle <b>${fmt.usd(f.straddle)}</b> vs average move <b>${fmt.usd(h.mean_abs * d.spot)}</b> ` +
    `from ${d.at} to the close${who ? ` · ${who}` : ''}`;
  const beat = d.straddle_exceeded_hist;
  const why = `The ${f.dte}DTE straddle (±${pctA(f.pct)}) is what the market charges for a move either way; ` +
    `${fmt.esc(d.symbol)}'s average move from ${d.at} to the close has been ±${pctA(h.mean_abs)} over ${h.count} days. ` +
    (beat != null ? `The move was bigger than the straddle on ${pct0(beat)} of those days (about 42% when fairly priced). ` : '') +
    (cls === 'expensive' ? 'Expensive suits credit spreads and iron condors.' : cls === 'cheap' ? 'Cheap suits long calls/puts and debit spreads.' : '');
  return { cls, text, sub, why };
}

function renderZ() {
  const d = zData, f = d.front, h = d.history, v = d.vix || {};
  const verdict = zVerdict(d);
  $('#zEvent').innerHTML = `<div class="verdict ${verdict.cls}">${verdict.text}<div class="sub">${verdict.sub}</div>` +
    (verdict.why ? `<details class="why"><summary>Why</summary>${verdict.why}</details>` : '') + `</div>` +
    (d.today_event ? `<div class="event-banner"><b>Event day: ${fmt.esc(d.today_event)}.</b> Moves are usually bigger than on normal days; compare with "Event days only".</div>` : '');
  const vixCard = () => v['^VIX1D'] ? card('VIX1D · VIX9D · VIX',
    ['^VIX1D', '^VIX9D', '^VIX'].map((k) => v[k] ? v[k].value.toFixed(1) : '—').join(' · ') +
    (v.term && v.term !== 'normal' ? ' <span class="down">inverted</span>' : '')) : '';
  const later = d.live.filter((x) => (!f || x.expiry !== f.expiry) && x.straddle);
  const others = later.length ? card('Later expiries (straddle)', later.map((x) =>
    `${x.dte}DTE ±${fmt.usd(x.straddle)} <span class="muted">(${pctA(x.pct)})</span>`).join('<br>')) : '';
  $('#zCards').innerHTML = card(`${fmt.esc(d.symbol)} price`,
      `${fmt.usd(d.spot)}<div class="cs">${d.at} ET · ${Math.floor(d.minutes_left / 60)}h ${d.minutes_left % 60}m left</div>`) +
    (f ? card(`${f.dte}DTE straddle (priced in)`, `±${fmt.usd(f.straddle)} <span class="muted">(${pctA(f.pct)})</span>`) : card('0DTE straddle', '—')) +
    card('Average move to close', h.count ? `±${fmt.usd(h.mean_abs * d.spot)} <span class="muted">(${pctA(h.mean_abs)})</span><div class="cs">80% of days under ${pctA(h.p80_abs)}</div>` : '<span class="muted">no bars yet</span>') +
    card('Move bigger than straddle', d.straddle_exceeded_hist == null ? '—' : `${pct0(d.straddle_exceeded_hist)} <span class="muted">of ${h.count} days</span>`) +
    others + vixCard();
  const filt = { all: 'all days', normal: 'normal days', events: 'event days' }[d.days_filter];
  $('#zBasis').textContent = h.count ? `history: ${h.count} ${filt}, ${h.first} to ${h.last}, from ${d.at} to the close` : 'history: none yet';
  const hp = (x, k) => x && x[k] != null ? pct0(x[k]) : '—';
  const dc = (x, k) => x.implied && x.historical && x.implied[k] != null && x.historical[k] != null &&
    Math.abs(x.implied[k] - x.historical[k]) >= 0.10 ? 'diff' : '';
  $('#zOdds').innerHTML = `<thead><tr><th class="l">Level</th><th>Price</th><th class="hide-sm">Move</th>
      <th>Close above<br><span class="muted">market · history</span></th><th class="hide-sm">Close below<br><span class="muted">market · history</span></th>
      <th>Touch before close<br><span class="muted">market · history</span></th></tr></thead><tbody>` +
    d.odds.map((x) => `<tr><td class="l">${fmt.esc(x.label)}</td><td>${fmt.num(x.target)}</td><td class="hide-sm"><span class="${x.distance >= 0 ? 'up' : 'down'}">${x.distance >= 0 ? '+' : ''}${pctA(x.distance)}</span></td>
      <td class="${dc(x, 'above')}">${hp(x.implied, 'above')} · ${hp(x.historical, 'above')}</td><td class="hide-sm ${dc(x, 'below')}">${hp(x.implied, 'below')} · ${hp(x.historical, 'below')}</td>
      <td class="${dc(x, 'touch')}">${hp(x.implied, 'touch')} · ${hp(x.historical, 'touch')}</td></tr>`).join('') + '</tbody>';
  if (d.record.length) {
    $('#zRecord').innerHTML = `<thead><tr><th class="l">Time (ET)</th><th>Days</th><th>Straddle cost<br><span class="muted">avg, % of price</span></th>
        <th>Actual move<br><span class="muted">avg, to the close</span></th><th>Price ÷ move</th>
        <th class="hide-sm">Move bigger than straddle</th><th class="hide-sm">…normal days only</th></tr></thead><tbody>` +
      d.record.map((r) => `<tr><td class="l">${r.slot}</td><td>${r.days}${r.event_days ? ` <span class="muted">(${r.event_days} event)</span>` : ''}</td>
        <td>${pctA(r.avg_priced)}</td><td>${pctA(r.avg_actual)}</td>
        <td>${priceTag(r.ratio ? 1 / r.ratio : null)}</td>
        <td class="hide-sm">${pct0(r.exceeded)}</td><td class="hide-sm">${pct0(r.exceeded_normal_days)}</td></tr>`).join('') + '</tbody>';
    $('#zRecordNote').textContent = 'Price ÷ move above 1: options at that time of day cost more than the moves they paid out (expensive, sellers did well). Below 1: cheap, buyers did well. A fairly priced straddle is beaten by the move about 42% of the time. Needs a few weeks of snapshots to mean much.';
  } else {
    $('#zRecord').innerHTML = '<tbody><tr><td class="muted l">No completed days of snapshots yet. They are taken every 15 minutes during market hours; the first results appear after the next close.</td></tr></tbody>';
    $('#zRecordNote').textContent = '';
  }
  const live = zData.in_session || !zData.chart_date;
  $('#zChartNote').textContent = live
    ? "Today's price. Lines: price ± the 0DTE straddle (the move priced in for the rest of today)."
    : `Market closed: showing the last session (${zData.chart_date}). Lines: price ± the current 0DTE straddle.`;
  $('#zTrend').innerHTML = zData.trend ? trendText(zData.symbol, zData.trend.summary, `${zData.trend.window_minutes}-minute`)
    : '<span class="muted">No intraday bars yet.</span>';
  drawZChart();
}

let zTrendCharts = [];
function drawZChart() {
  zTrendCharts.forEach((c) => c.remove()); zTrendCharts = [];
  if (zChart) { zChart.remove(); zChart = null; }
  const el = $('#zChart');
  if (!zData.chart.length || !window.LightweightCharts) { el.style.height = '0'; return; }
  el.style.height = '300px';
  zChart = LightweightCharts.createChart(el, { ...chartOpts(), timeScale: { timeVisible: true, secondsVisible: false } });
  const line = zChart.addLineSeries({ color: '#2f6fed', lineWidth: 2, title: zData.symbol });
  line.setData(zData.chart);
  const f = zData.front;
  if (f && f.straddle) {
    [[zData.spot + f.straddle, 'straddle high'], [zData.spot - f.straddle, 'straddle low']].forEach(([p, t]) =>
      line.createPriceLine({ price: p, color: '#e0a800', lineStyle: 2, lineWidth: 1, title: t }));
  }
  const t = zData.trend;
  if (t) {
    zTrendCharts = addTrendCharts(zChart, t, $('#zSpeedChart'), $('#zAccelChart'),
      { timeScale: { timeVisible: true, secondsVisible: false } });
  }
  zChart.timeScale().fitContent();
}

function renderCollector(st) {
  // Problems shouldn't hide behind the fold: open the section when there are errors.
  if (st.errors.length) document.querySelector('details.data-panel').open = true;
  const bars = st.stats.bars.filter((b) => zCfg.symbols.includes(b.symbol));
  const days = (sym, iv) => (bars.find((b) => b.symbol === sym && b.interval === iv) || {}).days || 0;
  const snaps = st.stats.snapshots;
  $('#zCollector').innerHTML = `<b>Intraday collector</b> ${st.enabled ? '' : '<span class="down">(off: STOCKS_INTRADAY=0)</span>'}<br>
    Option snapshots every ${zCfg.interval_minutes} min, 9:45am–3:55pm ET (0, 1 and 2 DTE), using ${fmt.esc(st.source)}. Next: ${fmt.esc(st.next_slot)}.
    1-minute bars saved after each close (4:10pm ET) for the symbols and VIX/VIX9D/VIX1D.<br>
    ${zCfg.symbols.map((s) => `${fmt.esc(s)}: ${days(s, '1m')} days of 1-min bars, ${days(s, '5m')} days of 5-min bars, ${(snaps.find((x) => x.symbol === s) || {}).count || 0} snapshots`).join('<br>')}
    ${st.last_snapshot ? `<br>Last snapshot: ${fmt.esc(st.last_snapshot)}` : ''}${st.last_bars ? ` · last bar save: ${fmt.esc(st.last_bars)}` : ''}
    ${st.errors.length ? `<br><span class="down">${st.errors.slice(-3).map(fmt.esc).join('<br>')}</span>` : ''}
    <div class="filters" style="margin-top:8px">
      <label>Symbols <input id="zCfgSyms" type="text" value="${fmt.esc(zCfg.symbols.join(', '))}"></label>
      <label>Every <select id="zCfgInt">${[5, 10, 15, 30].map((m) => `<option ${m === zCfg.interval_minutes ? 'selected' : ''}>${m}</option>`).join('')}</select> min</label>
      <button id="zCfgSave" class="ghost">Save</button>
      <button id="zSnapNow" class="ghost">Snapshot now</button>
      <button id="zBackfill" class="ghost">Reload bars</button>
    </div>`;
  $('#zCfgSave').onclick = async () => {
    try {
      zCfg = await api('/api/intraday/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbols: $('#zCfgSyms').value.split(/[\s,]+/).filter(Boolean), interval_minutes: +$('#zCfgInt').value }) });
      zInit();
    } catch (err) { alert(err.message); }
  };
  $('#zSnapNow').onclick = async () => { await api('/api/intraday/snapshot', { method: 'POST' }); setTimeout(zInit, 3000); };
  $('#zBackfill').onclick = async () => { await api('/api/intraday/backfill', { method: 'POST' }); setTimeout(zInit, 8000); };
}

async function loadEvents() {
  const d = await api('/api/events');
  const today = new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' });  // YYYY-MM-DD in ET
  const soon = Object.entries(d.events).filter(([k]) => k >= today).sort().slice(0, 8);
  if (d.warning) document.querySelector('details.data-panel').open = true;
  $('#zEvents').innerHTML = `<b>Event days</b> <span class="hint">(FOMC and jobs-report days built in; add CPI and others yourself)</span><br>
    ${d.warning ? `<div class="event-banner">${fmt.esc(d.warning)}</div>` : ''}
    Upcoming: ${soon.map(([k, v]) => `${k} ${fmt.esc(v)}`).join(' · ') || 'none listed'}
    <div class="filters" style="margin-top:8px">
      <input id="evDate" type="date"> <input id="evLabel" type="text" placeholder="Label, e.g. CPI" style="min-width:120px">
      <button id="evAdd" class="ghost">Add</button> <button id="evRemove" class="ghost">Remove date</button>
    </div>`;
  const save = async (fn) => {
    const u = d.user; fn(u);
    await api('/api/events', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(u) });
    loadEvents();
  };
  $('#evAdd').onclick = () => { const k = $('#evDate').value; if (k) save((u) => { u.add[k] = $('#evLabel').value || 'event'; u.remove = u.remove.filter((x) => x !== k); }); };
  $('#evRemove').onclick = () => { const k = $('#evDate').value; if (k) save((u) => { delete u.add[k]; if (!u.remove.includes(k)) u.remove.push(k); }); };
}

$('#zLoad').onclick = loadZ;
$('#zSym').onchange = () => { zTargets = []; loadZ(); };
$('#zDays').onchange = loadZ;
$('#zTrendWindow').onchange = () => loadZ();
$('#zAddTarget').onclick = () => { const v = parseFloat($('#zTarget').value); if (v > 0) { zTargets = [...zTargets, v].slice(-5); $('#zTarget').value = ''; loadZ(); } };
$('#zAuto').onchange = () => {
  clearInterval(zTimer); zTimer = null;
  try { localStorage.setItem('stocks-analyzer-zauto', $('#zAuto').checked ? '1' : '0'); } catch { /* ignore */ }
  if ($('#zAuto').checked) zTimer = setInterval(() => {
    if (!document.hidden && $('#tab-zerodte').classList.contains('active') && !$('#zAt').value) loadZ(true);
  }, 60000);
};
try { $('#zAuto').checked = localStorage.getItem('stocks-analyzer-zauto') !== '0'; } catch { $('#zAuto').checked = true; }
$('#zAuto').onchange();
// Flag stale numbers (no successful update in 3 minutes while the market is open).
setInterval(() => {
  const el = document.getElementById('zAge');
  if (el && zData && zData.in_session) el.classList.toggle('stale', Date.now() - zData.loadedAt > 180000);
}, 15000);
// Coming back to the tab after a while: refresh right away.
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && zData && $('#tab-zerodte').classList.contains('active') && Date.now() - zData.loadedAt > 60000) loadZ(true);
});

// ---- Journal ----
let jData = null, jSortBy = { key: 'group', desc: false }, jTradeSort = { key: 'open_time', desc: true };
const timeShort = (iso) => iso ? iso.slice(5, 16).replace('T', ' ') : '—';
const holdFmt = (m) => m == null ? '—' : m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${Math.round(m / 1440)}d`;

let jSeq = 0;
async function loadJournal(sync = false) {
  const seq = ++jSeq;
  $('#jInfo').textContent = sync ? 'Syncing…' : 'Loading…';
  try {
    const data = await api(`/api/journal${sync ? '?sync=1' : ''}`);
    if (seq !== jSeq) return;
    jData = data;
    const when = jData.synced_at ? new Date(jData.synced_at * 1000).toLocaleTimeString() : 'never';
    $('#jInfo').innerHTML = jData.connected
      ? `${jData.fills} fills · last sync ${when}${jData.error ? ` · <span class="down">${fmt.esc(jData.error)}</span>` : ''}` +
        ((jData.unmatched_closes || []).length ? ` · ${jData.unmatched_closes.length} closing fill(s) had no matching open (opened before your synced history), so they're left out` : '')
      : 'Robinhood is not connected: the timed journal needs it (see the Positions tab). The CSV grading below still works.';
    renderJournal();
  } catch (err) { $('#jInfo').textContent = err.message; }
}

function insightHtml(r) {
  return `<div class="insight"><div class="big">${fmt.esc(r.group)} <span class="muted" style="font-weight:400">· ${fmt.esc(r.dimension)}</span></div>
    ${r.trades} trades · ${pct0(r.win_rate)} win · avg ${money(r.avg_pl)} · total ${money(r.total_pl)}
    ${r.reliable ? '' : '<div class="weak">Could be chance: too few trades or too much variation to be sure.</div>'}</div>`;
}

function renderJournal() {
  const d = jData, o = d.overall;
  if (!o.trades) {
    $('#jSummary').innerHTML = '<p class="muted">No completed trades yet.</p>';
    ['#jGood', '#jBad', '#jBy', '#jTrades'].forEach((x) => $(x).innerHTML = '');
    $('#jInsightNote').textContent = '';
    renderJTrades();
    return;
  }
  $('#jSummary').innerHTML = card('Trades', o.trades) + card('Win rate', pct0(o.win_rate)) + card('Total P/L', money(o.total_pl)) +
    card('Avg P/L per trade', money(o.avg_pl)) + card('Avg win / loss', `${fmt.usd(o.avg_win)} / ${fmt.usd(o.avg_loss)}`) +
    card('Profit factor', fmt.num(o.profit_factor)) + card('Largest loss', money(o.largest_loss)) +
    card('Open', d.open.length);
  const ins = d.insights;
  $('#jGood').innerHTML = ins.working.map(insightHtml).join('') || '<p class="muted">Nothing stands out yet.</p>';
  $('#jBad').innerHTML = ins.not_working.map(insightHtml).join('') || '<p class="muted">Nothing stands out yet.</p>';
  $('#jInsightNote').textContent = `Conditions with at least ${ins.min_sample} trades, compared with your overall average of ${fmt.usd(o.avg_pl)} per trade. ` +
    'With many conditions checked, a few will look good or bad by luck alone; trust the ones without the "could be chance" note, and the ones that stay put as trades add up.';
  if (!$('#jDim').options.length) {
    $('#jDim').innerHTML = Object.entries(d.dimensions).map(([k, v]) => `<option value="${k}">${fmt.esc(v)}</option>`).join('');
    $('#jDim').value = 'time_bucket';
  }
  renderJBy();
  renderJTrades();
}

function renderJBy() {
  const cols = [
    { key: 'group', label: d0(jData.dimensions[$('#jDim').value]), f: (r) => fmt.esc(String(r.group).replace(/^\d /, '')) },
    { key: 'trades', label: 'Trades' }, { key: 'win_rate', label: 'Win rate', f: (r) => pct0(r.win_rate) },
    { key: 'avg_pl', label: 'Avg P/L', f: (r) => money(r.avg_pl) }, { key: 'total_pl', sm: false, label: 'Total', f: (r) => money(r.total_pl) },
    { key: 'avg_win', sm: false, label: 'Avg win', f: (r) => r.avg_win == null ? '—' : money(r.avg_win) },
    { key: 'avg_loss', sm: false, label: 'Avg loss', f: (r) => r.avg_loss == null ? '—' : money(r.avg_loss) },
    { key: 'profit_factor', sm: false, label: 'Profit factor', f: (r) => fmt.num(r.profit_factor) },
    { key: 'reliable', label: 'Reliable?', f: (r) => r.trades < 5 ? '<span class="muted">too few</span>' : r.reliable ? 'yes' : '<span class="muted">could be chance</span>' },
  ];
  renderTable($('#jBy'), cols, jData.by[$('#jDim').value] || [], jSortBy, (s) => { jSortBy = s; renderJBy(); });
}
const d0 = (s) => fmt.esc(s || '');

function legsText(t) {
  return t.legs.map((l) => `${l.side === 'short' ? '−' : '+'}${l.qty > 1 ? l.qty : ''}${fmt.num(l.strike, l.strike % 1 ? 1 : 0)}${l.type[0].toUpperCase()}`).join(' ');
}

function renderJTrades() {
  const f = $('#jFilter').value;
  const rows = (jData ? jData.trades : []).filter((t) => f === 'all' || (f === 'open' && t.status !== 'closed') ||
    (f === 'win' && t.pl > 0) || (f === 'loss' && t.pl != null && t.pl <= 0));
  const cols = [
    { key: 'open_time', label: 'Opened', f: (t) => timeShort(t.open_time) },
    { key: 'symbol', label: 'Trade', l: true, f: (t) => `<b>${fmt.esc(t.symbol)}</b> ${fmt.esc(t.strategy)}<br><span class="muted">${legsText(t)} · exp ${t.expiry.slice(5)}</span>` },
    { key: 'premium', sm: false, label: 'Premium', f: (t) => `${fmt.usd(t.premium)} <span class="muted">${t.direction}</span>` },
    { key: 'pl', label: 'P/L', f: (t) => t.pl != null ? `${money(t.pl)}<br><span class="muted">${fmt.pct(t.pl_pct)}</span>`
      : t.realized_pl != null ? `<span class="muted">${fmt.esc(t.status)}</span><br><span class="muted">realized ${fmt.usd(t.realized_pl)}</span>`
      : `<span class="muted">${fmt.esc(t.status)}</span>` },
    { key: 'hold_minutes', sm: false, label: 'Held', f: (t) => holdFmt(t.hold_minutes) },
    { key: 'outcome', sm: false, label: 'Outcome', l: true },
    { key: 'conditions', sm: false, label: 'At entry', l: true, f: (t) => {
      const c = t.conditions || {};
      return [c.dte_bucket, String(c.time_bucket || '').replace(/^\d /, ''), c.vix1d != null ? `VIX1D ${c.vix1d.toFixed(1)}` : null,
        c.straddle_ratio != null ? `options ${c.straddle_ratio.toFixed(2)}× ${c.straddle_ratio > 1.15 ? 'expensive' : c.straddle_ratio < 0.85 ? 'cheap' : 'fair'}` : null,
        c.day_move != null ? `day ${fmt.pct(c.day_move)}` : null, c.event !== 'normal day' ? `⚑ ${fmt.esc(c.event)}` : null]
        .filter(Boolean).map((x) => `<span class="chip">${x}</span>`).join(''); } },
    { key: 'note', sm: false, label: 'Note', l: true, f: (t) => `<textarea class="note" data-id="${fmt.esc(t.id)}" rows="1" placeholder="why / lesson">${fmt.esc(t.note || '')}</textarea>` },
  ];
  renderTable($('#jTrades'), cols, rows, jTradeSort, (s) => { jTradeSort = s; renderJTrades(); }, null, 300);
  $('#jTrades').querySelectorAll('textarea.note').forEach((ta) => {
    ta.onclick = (e) => e.stopPropagation();
    ta.onchange = () => api(`/api/journal/note/${encodeURIComponent(ta.dataset.id)}`, { method: 'PUT',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: ta.value }) })
      .then(() => { const t = jData.trades.find((x) => x.id === ta.dataset.id); if (t) t.note = ta.value; });
  });
}
$('#jSync').onclick = () => loadJournal(true);
$('#jDim').onchange = renderJBy;
$('#jFilter').onchange = renderJTrades;

setInterval(() => {
  if (!document.hidden && $('#tab-robinhood').classList.contains('active')) loadRobinhood();
}, 60000);

document.getElementById('glossary').innerHTML = GLOSSARY.map(([k, v]) => `<dt>${fmt.esc(k)}</dt><dd>${fmt.esc(v)}</dd>`).join('');

// ---- Status tab (diagnostics) ----
const ICONS = { ok: '✓', info: 'i', warn: '!', error: '✕' };
async function loadDiagnostics() {
  $('#diagInfo').textContent = 'Checking…';
  try {
    const d = await api('/api/diagnostics');
    const c = d.counts;
    $('#diagInfo').textContent = `Checked ${new Date(d.checked_at).toLocaleTimeString()}`;
    $('#diagSummary').innerHTML = `<div class="diag-summary ${d.worst === 'error' ? 'down' : ''}">` +
      (c.error ? `${c.error} problem${c.error > 1 ? 's' : ''}` : c.warn ? `${c.warn} warning${c.warn > 1 ? 's' : ''}` : 'Everything is working') +
      (c.error && c.warn ? `, ${c.warn} warning${c.warn > 1 ? 's' : ''}` : '') + '</div>';
    const order = { error: 0, warn: 1, info: 2, ok: 3 };
    $('#diagChecks').innerHTML = [...d.checks].sort((a, b) => order[a.level] - order[b.level]).map((k) =>
      `<div class="check ${k.level}"><div class="ic">${ICONS[k.level]}</div><div>
        <div class="area">${fmt.esc(k.area)}</div><div class="t">${fmt.esc(k.title)}</div>
        ${k.detail ? `<div class="d">${fmt.esc(k.detail)}</div>` : ''}
        ${k.fix ? `<div class="fix">Fix: ${/[./]\w|python|bin\//.test(k.fix) && !/ → /.test(k.fix) ? `<code>${fmt.esc(k.fix)}</code>` : fmt.esc(k.fix)}</div>` : ''}
      </div></div>`).join('');
    const s = d.storage;
    $('#diagStorage').innerHTML = `<thead><tr><th class="l">Data file</th><th>Size</th></tr></thead><tbody>` +
      Object.entries(s.files).map(([k, v]) => `<tr><td class="l">${fmt.esc(k)}</td><td>${(v / 1e6).toFixed(1)} MB</td></tr>`).join('') +
      `<tr><td class="l"><b>Free disk space</b></td><td><b>${(s.free_bytes / 1e9).toFixed(1)} GB</b></td></tr></tbody>`;
    $('#diagPackages').innerHTML = `<thead><tr><th class="l">Package</th><th>Pinned</th><th>Installed</th></tr></thead><tbody>` +
      d.packages.map((p) => `<tr><td class="l">${fmt.esc(p.package)}</td><td>${fmt.esc(p.pinned)}</td>
        <td class="${p.installed === p.pinned ? '' : 'down'}">${fmt.esc(p.installed || 'missing')}</td></tr>`).join('') + '</tbody>';
  } catch (err) { $('#diagInfo').textContent = err.message; }
}
$('#diagRun').onclick = () => { loadDiagnostics(); updateStatus(); };

// ---- Header status: market open/closed, data source ----
async function updateStatus() {
  try {
    const h = await api('/api/health');
    const src = { robinhood: 'Robinhood (live)', yfinance: 'Yahoo (delayed ~15 min)', demo: 'demo data' }[h.source] || h.source;
    const pill = $('#statusPill');
    const worst = h.status ? h.status.worst : 'ok';
    const problem = worst === 'warn' || worst === 'error';
    pill.className = `pill ${h.market_open ? 'open' : 'closed'} ${problem ? worst : ''}`;
    pill.innerHTML = problem
      ? `${worst === 'error' ? '✕' : '!'} ${fmt.esc(h.status.headline)}`
      : `<span class="dot"></span>${h.market_open ? 'Market open' : 'Market closed'} · ${fmt.esc(src)}`;
    pill.title = problem ? 'Click for details (Status tab)' : 'Market state and where live data comes from';
    pill.onclick = problem ? () => switchTab('status') : null;
  } catch { /* signed out or offline: leave as is */ }
}
setInterval(() => { if (!document.hidden) updateStatus(); }, 60000);

// Keyboard: 1-7 switch tabs, R refreshes the current tab (desktop convenience).
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || /input|select|textarea/i.test(e.target.tagName) || document.querySelector('dialog[open]')) return;
  const tabs = [...document.querySelectorAll('nav button')];
  if (/^[1-9]$/.test(e.key) && tabs[+e.key - 1]) { tabs[+e.key - 1].click(); return; }
  if (e.key === 'r' || e.key === 'R') {
    const active = document.querySelector('nav button.active');
    if (active) switchTab(active.dataset.tab);
  }
});
document.querySelectorAll('nav button').forEach((b, i) => { b.title = `${b.textContent} (${i + 1})`; });

// ---- Tabs & boot ----
const TAB_KEY = 'stocks-analyzer-tab';
function switchTab(name) {
  if (!document.getElementById(`tab-${name}`)) name = 'zerodte';
  try { localStorage.setItem(TAB_KEY, name); } catch { /* ignore */ }
  document.querySelectorAll('nav button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${name}`));
  if (name === 'sectors') loadSectors();
  if (name === 'portfolio') loadPortfolio();
  if (name === 'journal') { loadJournal(); loadOptions(); }
  if (name === 'status') loadDiagnostics();
  if (name === 'zerodte') zInit();
  if (name === 'odds') { loadIvLogStatus(); if (!odds) oddsExpirations(); }
  if (name === 'robinhood') loadRobinhood();
}
document.querySelectorAll('nav button').forEach((b) => b.onclick = () => switchTab(b.dataset.tab));
['#q', '#sector', '#signal', '#watchOnly'].forEach((s) => $(s).addEventListener('input', renderScreener));
$('#refresh').onclick = async () => { await api('/api/refresh', { method: 'POST' }); pollRefresh(); };

$('#signinForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setToken($('#tokenInput').value.trim());
  const res = await fetch('/api/auth/check', { headers: { Authorization: `Bearer ${getToken()}` } });
  if (!res.ok) {
    $('#signinErr').textContent = res.status === 429 ? 'Too many attempts; wait 10 minutes.' : 'Wrong token.';
    return;
  }
  $('#signinErr').textContent = '';
  $('#signin').close();
  signinWaiters.forEach((w) => w()); signinWaiters = [];
});
$('#signin').addEventListener('cancel', (e) => e.preventDefault()); // can't dismiss without signing in

(async () => {
  watchlist = new Set(await api('/api/watchlist'));
  pollRefresh();
  let last = 'zerodte';
  try { last = localStorage.getItem(TAB_KEY) || 'zerodte'; } catch { /* ignore */ }
  switchTab(last);
  updateStatus();
})();
