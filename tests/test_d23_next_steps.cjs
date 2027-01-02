const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const INLINE_SCRIPT_RE = /<script>\s*([\s\S]*?)<\/script>/i;
class El {
  constructor() { this.value = ''; this.textContent = ''; this.html = ''; this.children = []; this.events = {}; this.dataset = {}; this.bySel = {}; }
  set innerHTML(v) { this.html = String(v); this.children = []; this.bySel = {}; }
  get innerHTML() { return this.html + this.children.map((c) => c.innerHTML).join(''); }
  appendChild(c) { this.children.push(c); }
  replaceChildren(...nodes) { this.html = ''; this.children = nodes; this.bySel = {}; }
  addEventListener(t, fn) { (this.events[t] ||= []).push(fn); }
  dispatch(t) { return Promise.all((this.events[t] || []).map((fn) => fn({ target: this, preventDefault() {} }))); }
  querySelector(sel) {
    if (this.bySel[sel]) return this.bySel[sel];
    for (const c of this.children) { if (c.bySel[sel]) return c.bySel[sel]; }
    return (this.bySel[sel] = new El());
  }
  querySelectorAll() { return []; }
}
function setup(boroughs = []) {
  const script = fs.readFileSync('web/standalone.html', 'utf8').match(INLINE_SCRIPT_RE)[1];
  const src = script.slice(0, script.lastIndexOf('    (async () => {'));
  const els = {}, get = (id) => (els[id] ||= new El()), reqs = [];
  const ctx = vm.createContext({
    document: { getElementById: get, createElement: () => new El(), querySelectorAll: () => [] },
    fetch: (url, opts) => new Promise((resolve) => reqs.push({ url, opts, resolve })),
    navigator: {}, window: { location: { origin: 'http://localhost' } }, setTimeout, console,
  });
  vm.runInContext(`${src}\nstate.boroughs = ${JSON.stringify(boroughs)};`, ctx);
  const finish = async (i, data, ok = true, status = ok ? 200 : 503) => {
    reqs[i].resolve({ ok, status, json: async () => data });
    await new Promise((r) => setImmediate(r));
  };
  return { ctx, get, reqs, finish };
}
test('distinguishes all six coverage/search states without unsupported claims', async () => {
  const ui = setup([
    { lpa_code: 'E09000009', lpa_name: 'Ealing', compliance_status: 'missing_2025_26', unspent_borough_cil_gbp: null, retained_s106_gbp: null },
    { lpa_code: 'E09000027', lpa_name: 'Richmond', compliance_status: 'published_on_time', needs_human_review: true, unspent_borough_cil_gbp: 99, retained_s106_gbp: 88 },
    { lpa_code: 'E09000028', lpa_name: 'Southwark', compliance_status: 'published_on_time', unspent_borough_cil_gbp: null, retained_s106_gbp: 500000 },
    { lpa_code: 'MDC-LLDC', lpa_name: 'LLDC', compliance_status: 'legacy_transition', unspent_borough_cil_gbp: null, retained_s106_gbp: null },
  ]);
  const fb = ui.get('searchFeedback'), box = ui.get('resultsContainer');
  ui.ctx.renderSearchResults({ abstained: true, lpa_code: 'E09000009', borough_filter: 'Ealing', compliance_status: 'missing_2025_26' });
  assert.match(fb.innerHTML, /data-state="not_verified".*Ealing.*2025\/26.*Ask the council for this information/s);
  assert.doesNotMatch(fb.innerHTML + box.innerHTML, /Zero Figures Fabricated|Abstained safely|has not published/);
  assert.match(box.innerHTML, /Unknown/);
  ui.ctx.renderSearchResults({ abstained: true, quarantined: true, lpa_code: 'E09000027', borough_filter: 'Richmond', compliance_status: 'published_on_time', reconciliation_flags: ['CIL drift'] });
  assert.match(fb.innerHTML, /data-state="under_review".*Richmond.*2025\/26.*CIL drift/s);
  assert.match(box.innerHTML, /Unknown/);
  ui.ctx.renderSearchResults({ abstained: true, quarantined: true, lpa_code: 'MDC-LLDC', borough_filter: 'LLDC', compliance_status: 'legacy_transition' });
  assert.match(fb.innerHTML, /data-state="legacy_authority".*LLDC.*2025\/26.*Hackney, Newham, Tower Hamlets, and Waltham Forest/s);
  fb.innerHTML = '';
  ui.ctx.renderSearchResults({ abstained: false, lpa_code: 'E09000028', borough_filter: 'Southwark', results: [{ pot_id: 'P1', lpa_code: 'E09000028', lpa_name: 'Southwark', funding_stream: 'S106', status: 'unallocated', amount_gbp: 250000, description: 'Cycle', citation: { source_url: 'https://southwark.gov.uk/ifs', page_number: 5, verbatim_row_label: 'Cycle' } }] });
  assert.match(fb.innerHTML, /data-state="partial_coverage".*Southwark.*Unspent Borough CIL: Unknown/s);
  assert.match(box.innerHTML, /£250,000/);
  fb.innerHTML = '';
  ui.ctx.renderSearchResults({ abstained: false, lpa_code: 'E09000028', borough_filter: 'Southwark', results: [] });
  assert.match(box.innerHTML, /data-state="no_matches".*Southwark.*2025\/26/s);
  ui.get('boroughSelect').value = 'Ealing'; ui.get('queryInput').value = 'cycling';
  const p = ui.get('searchForm').dispatch('submit');
  await ui.finish(0, {}, false, 503); await p;
  assert.match(fb.innerHTML, /data-state="service_failure".*Try again/s);
  assert.equal(vm.runInContext('gbp(null)', ui.ctx), 'Unknown'); assert.equal(vm.runInContext('gbp("")', ui.ctx), 'Unknown'); assert.equal(vm.runInContext('gbp(false)', ui.ctx), 'Unknown'); assert.equal(vm.runInContext('gbp(0)', ui.ctx), '£0');
  assert.equal(vm.runInContext('formatHeadline({compliance_status:"legacy_transition"}, 500)', ui.ctx), 'Unknown');
});
test('draft preserves legal text, edits sender locally, has manual fallback, and clears on borough switch', async () => {
  const ui = setup([{ lpa_code: 'E09000009', lpa_name: 'Ealing', compliance_status: 'missing_2025_26' }, { lpa_code: 'E09000007', lpa_name: 'Camden', compliance_status: 'missing_2025_26' }]);
  const area = ui.get('scorecardFoiArea');
  const first = ui.ctx.loadFoiInto('E09000009', area, { missingLabel: '2025/26 IFS' });
  await ui.finish(0, { lpa_code: 'E09000009', lpa_name: 'Ealing', foi_draft: 'Under FOIA 2000 and EIR 2004, Ealing please reply.\n[Local LCC Borough Group Coordinator — Ealing]' });
  await first;
  assert.match(area.innerHTML, /Ealing \(E09000009\).*Missing evidence: 2025\/26 IFS.*nothing is sent automatically.*foi-manual/s);
  const wrap = area.children[0];
  wrap.querySelector('.foi-sender-name').value = 'Alex Smith'; wrap.querySelector('.foi-sender-org').value = 'Ealing Cycling';
  await wrap.querySelector('.foi-sender-name').dispatch('input');
  assert.match(wrap.querySelector('#foiPreview').textContent, /FOIA 2000 and EIR 2004.*Alex Smith, Ealing Cycling.*Specific evidence requested: 2025\/26 IFS/s);
  assert.equal(wrap.querySelector('.foi-manual').value, wrap.querySelector('#foiPreview').textContent);
  ui.get('boroughSelect').value = 'Camden'; await ui.get('boroughSelect').dispatch('change');
  assert.equal(area.innerHTML, '');
  const second = ui.ctx.loadFoiInto('E09000007', area, { missingLabel: '2025/26 IFS' });
  ui.reqs[1].resolve({ ok: true, status: 200, json: async () => { throw new SyntaxError('bad json'); } });
  await second;
  assert.match(area.innerHTML, /could not be loaded right now/);
});
