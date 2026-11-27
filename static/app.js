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
function renderTable(el, cols, data, sortState, onSort, onClick) {
  const sorted = [...data].sort((a, b) => {
    const x = a[sortState.key], y = b[sortState.key];
    if (x == null) return 1; if (y == null) return -1;
    return (x > y ? 1 : x < y ? -1 : 0) * (sortState.desc ? -1 : 1);
  });
  el.innerHTML = `<thead><tr>${cols.map((c) =>
    `<th data-k="${c.key}" class="${c.l ? 'l' : ''}">${c.label}${sortState.key === c.key ? (sortState.desc ? ' ▾' : ' ▴') : ''}</th>`).join('')}</tr></thead>
    <tbody>${sorted.map((r, i) => `<tr data-i="${i}">${cols.map((c) =>
      `<td class="${c.l ? 'l' : ''}">${c.f ? c.f(r) : fmt.esc(r[c.key])}</td>`).join('')}</tr>`).join('')}</tbody>`;
  el.querySelectorAll('th').forEach((th) => th.onclick = () => {
    const k = th.dataset.k;
    onSort(sortState.key === k ? { key: k, desc: !sortState.desc } : { key: k, desc: true });
  });
  if (onClick) el.querySelectorAll('tbody tr').forEach((tr) => tr.onclick = () => onClick(sorted[tr.dataset.i]));
}

// ---- Screener ----
const screenerCols = [
  { key: 'symbol', label: 'Symbol', f: (r) => `${watchlist.has(r.symbol) ? '<span class="star">★</span> ' : ''}<b>${fmt.esc(r.symbol)}</b>` },
  { key: 'name', label: 'Name', l: true },
  { key: 'sector', label: 'Sector', l: true },
  { key: 'price', label: 'Price', f: (r) => fmt.num(r.price) },
  { key: 'chg_1d', label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'ret_1m', label: '1M', f: (r) => fmt.pct(r.ret_1m) },
  { key: 'ret_3m', label: '3M', f: (r) => fmt.pct(r.ret_3m) },
  { key: 'ret_ytd', label: 'YTD', f: (r) => fmt.pct(r.ret_ytd) },
  { key: 'ret_1y', label: '1Y', f: (r) => fmt.pct(r.ret_1y) },
  { key: 'rel_3m', label: 'vs SPY 3M', f: (r) => fmt.pct(r.rel_3m) },
  { key: 'rsi14', label: 'RSI', f: (r) => fmt.num(r.rsi14, 0) },
  { key: 'off_high', label: 'Off 52w hi', f: (r) => fmt.pct(r.off_high) },
  { key: 'vol_60d', label: 'Vol', f: (r) => fmt.num(r.vol_60d ? r.vol_60d * 100 : null, 0) + (r.vol_60d ? '%' : '') },
  { key: 'signals', label: 'Signals', l: true, f: (r) => (r.signals || []).map((s) => `<span class="chip">${s}</span>`).join('') },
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
  { key: 'ret_1w', label: '1W', f: (r) => fmt.pct(r.ret_1w) },
  { key: 'ret_1m', label: '1M', f: (r) => fmt.pct(r.ret_1m) },
  { key: 'ret_3m', label: '3M', f: (r) => fmt.pct(r.ret_3m) },
  { key: 'ret_ytd', label: 'YTD', f: (r) => fmt.pct(r.ret_ytd) },
  { key: 'ret_1y', label: '1Y', f: (r) => fmt.pct(r.ret_1y) },
  { key: 'pct_above_200d', label: '% above 200D', f: (r) => fmt.num(r.pct_above_200d * 100, 0) + '%' },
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
  { key: 'sector', label: 'Sector', l: true },
  { key: 'shares', label: 'Shares', f: (r) => fmt.num(r.shares, 4) },
  { key: 'avg_cost', label: 'Avg cost', f: (r) => fmt.usd(r.avg_cost) },
  { key: 'price', label: 'Price', f: (r) => fmt.usd(r.price) },
  { key: 'chg_1d', label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'value', label: 'Value', f: (r) => fmt.usd(r.value) },
  { key: 'pl', label: 'P/L', f: (r) => r.pl == null ? '—' : `<span class="${r.pl >= 0 ? 'up' : 'down'}">${fmt.usd(r.pl)}</span>` },
  { key: 'pl_pct', label: 'P/L %', f: (r) => fmt.pct(r.pl_pct) },
  { key: 'weight', label: 'Weight', f: (r) => r.weight == null ? '—' : (r.weight * 100).toFixed(1) + '%' },
];
const card = (k, v) => `<div class="card"><div class="k">${k}</div><div class="v">${v}</div></div>`;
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
async function openDetail(symbol) {
  const d = await api(`/api/stock/${encodeURIComponent(symbol)}`);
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
  $('#detail').showModal();
  drawCharts(d.chart);
}

function drawCharts(c) {
  charts.forEach((ch) => ch.remove()); charts = [];
  if (!window.LightweightCharts) { $('#chart').textContent = 'Chart library failed to load.'; return; }
  const dark = matchMedia('(prefers-color-scheme: dark)').matches;
  const opts = { layout: { background: { color: 'transparent' }, textColor: dark ? '#9399a6' : '#6b6f7a' },
    grid: { vertLines: { visible: false }, horzLines: { color: dark ? '#2a2e36' : '#e3e4e8' } }, autoSize: true };
  const main = LightweightCharts.createChart($('#chart'), opts);
  main.addCandlestickSeries().setData(c.candles);
  main.addLineSeries({ color: '#2f6fed', lineWidth: 1, title: 'SMA50' }).setData(c.sma50);
  main.addLineSeries({ color: '#e0a800', lineWidth: 1, title: 'SMA200' }).setData(c.sma200);
  const rsi = LightweightCharts.createChart($('#rsiChart'), opts);
  const r = rsi.addLineSeries({ color: '#8b5cf6', lineWidth: 1, title: 'RSI' });
  r.setData(c.rsi14);
  [30, 70].forEach((p) => r.createPriceLine({ price: p, color: '#888', lineStyle: 2, lineWidth: 1 }));
  main.timeScale().subscribeVisibleLogicalRangeChange((range) => range && rsi.timeScale().setVisibleLogicalRange(range));
  charts = [main, rsi];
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
  { key: 'avg_win', label: 'Avg win', f: (r) => money(r.avg_win) },
  { key: 'avg_loss', label: 'Avg loss', f: (r) => money(r.avg_loss) },
  { key: 'profit_factor', label: 'Profit factor', f: (r) => fmt.num(r.profit_factor) },
  { key: 'largest_loss', label: 'Largest loss', f: (r) => money(r.largest_loss) },
];
const contract = (r) => `<b>${fmt.esc(r.underlying)}</b> ${fmt.esc(r.expiry)} ${fmt.num(r.strike)} ${fmt.esc(r.type)}`;
const tripCols = [
  { key: 'close_date', label: 'Closed', f: (r) => fmt.esc(r.close_date) },
  { key: 'underlying', label: 'Contract', l: true, f: contract },
  { key: 'side', label: 'Side', l: true },
  { key: 'qty', label: 'Qty', f: (r) => fmt.num(r.qty, 0) },
  { key: 'dte_at_open', label: 'DTE at open', f: (r) => r.dte_at_open ?? '—' },
  { key: 'hold_days', label: 'Held (days)', f: (r) => r.hold_days ?? '—' },
  { key: 'premium', label: 'Premium', f: (r) => fmt.usd(r.premium) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
  { key: 'pl_pct', label: 'P/L % of premium', f: (r) => fmt.pct(r.pl_pct) },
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
const rhOptCols = [
  { key: 'expiry', label: 'Contract', f: contract },
  { key: 'dte', label: 'DTE' },
  { key: 'side', label: 'Side', l: true },
  { key: 'qty', label: 'Qty', f: (r) => fmt.num(r.qty, 0) },
  { key: 'avg_price', label: 'Avg price', f: (r) => fmt.num(r.avg_price) },
  { key: 'mark', label: 'Mark', f: (r) => fmt.num(r.mark) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
  { key: 'pl_pct', label: 'P/L %', f: (r) => fmt.pct(r.pl_pct) },
  { key: 'implied_volatility', label: 'IV', f: (r) => pctPlain(r.implied_volatility) },
  { key: 'delta', label: 'Delta', f: (r) => greek(r.delta) },
  { key: 'theta', label: 'Theta/day', f: (r) => greek(r.theta, 3) },
];
const rhStockCols = [
  { key: 'symbol', label: 'Symbol', f: (r) => `<b>${fmt.esc(r.symbol)}</b>` },
  { key: 'name', label: 'Name', l: true },
  { key: 'shares', label: 'Shares', f: (r) => fmt.num(r.shares, 4) },
  { key: 'avg_cost', label: 'Avg cost', f: (r) => fmt.usd(r.avg_cost) },
  { key: 'price', label: 'Price', f: (r) => fmt.usd(r.price) },
  { key: 'chg_1d', label: '1D', f: (r) => fmt.pct(r.chg_1d) },
  { key: 'value', label: 'Value', f: (r) => fmt.usd(r.value) },
  { key: 'pl', label: 'P/L', f: (r) => money(r.pl) },
];
const LOGIN_HELP = `<p>To connect, open a terminal on the server, go to the Stocks_Analyzer folder
  (inside the manager's <code>projects/</code> folder), and run:</p>
  <p><code>.venv/bin/python -m app.rh_login</code></p>
  <p class="muted">Enter your Robinhood login there and approve the push notification in the Robinhood app.
  Your password is never stored, and this app has no code that can place trades. Then reload this tab.</p>`;
async function loadRobinhood() {
  const st = await api('/api/robinhood/status');
  const body = $('#rhBody');
  if (!st.connected) {
    body.hidden = true;
    const why = st.reason === 'expired' ? '<p><b>Your Robinhood session expired.</b></p>'
      : st.reason === 'error' ? `<p><b>${fmt.esc(st.error)}</b></p>` : '<p><b>Not connected to Robinhood.</b></p>';
    $('#rhStatus').innerHTML = why + LOGIN_HELP;
    return;
  }
  $('#rhStatus').innerHTML = `Connected to Robinhood (read-only use). Session expires in ${st.expires_in_hours} h.
    <button id="rhDisconnect" class="ghost">Disconnect</button>`;
  $('#rhDisconnect').onclick = async () => {
    if (confirm('Delete the saved Robinhood session from this server?')) {
      await api('/api/robinhood/session', { method: 'DELETE' }); loadRobinhood();
    }
  };
  body.hidden = false;
  try {
    const pos = await api('/api/robinhood/positions');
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
    $('#chainExp').innerHTML = d.expirations.slice(0, 40).map((e) => `<option>${e}</option>`).join('');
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

// ---- Tabs & boot ----
function switchTab(name) {
  document.querySelectorAll('nav button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${name}`));
  if (name === 'sectors') loadSectors();
  if (name === 'portfolio') loadPortfolio();
  if (name === 'options') loadOptions();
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
})();
