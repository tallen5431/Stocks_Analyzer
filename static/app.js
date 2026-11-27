// Stocks Analyzer UI — plain JS, no build step.
const $ = (s) => document.querySelector(s);
const api = async (path, opts) => {
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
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

// ---- Tabs & boot ----
function switchTab(name) {
  document.querySelectorAll('nav button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${name}`));
  if (name === 'sectors') loadSectors();
  if (name === 'portfolio') loadPortfolio();
}
document.querySelectorAll('nav button').forEach((b) => b.onclick = () => switchTab(b.dataset.tab));
['#q', '#sector', '#signal', '#watchOnly'].forEach((s) => $(s).addEventListener('input', renderScreener));
$('#refresh').onclick = async () => { await api('/api/refresh', { method: 'POST' }); pollRefresh(); };

(async () => {
  watchlist = new Set(await api('/api/watchlist'));
  pollRefresh();
})();
