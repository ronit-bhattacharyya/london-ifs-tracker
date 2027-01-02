const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup(boroughs = []) {
  const html = fs.readFileSync('web/standalone.html', 'utf8');
  const source = html.match(/<script>\s*([\s\S]*?)<\/script>/i)[1];
  const script = source.slice(0, source.lastIndexOf('    (async () => {'));
  const elements = {};
  const warnings = [];
  const get = (id) => (elements[id] ||= {
    value: '', innerHTML: '', textContent: '', dataset: {}, hidden: false, events: {},
    addEventListener(type, fn) { (this.events[type] ||= []).push(fn); },
  });
  const context = vm.createContext({
    document: { getElementById: get, createElement: () => get(`created-${Object.keys(elements).length}`), querySelectorAll: () => [] },
    fetch: async () => ({ ok: true, json: async () => ({ runs: [] }) }),
    navigator: {}, window: { location: { origin: 'http://localhost' } }, setTimeout,
    console: { warn: (...args) => warnings.push(args) },
  });
  vm.runInContext(script, context);
  vm.runInContext(`state.boroughs = ${JSON.stringify(boroughs)};`, context);
  return { context, get, warnings, run: (code) => vm.runInContext(code, context) };
}

test('renders generic borough changes and current evidence links without claiming council activity', () => {
  const ui = setup([
    { lpa_code: 'E09000028', lpa_name: 'Southwark', source_url: 'https://southwark.gov.uk/ifs.pdf' },
    { lpa_code: 'E09000002', lpa_name: 'Barking and Dagenham', source_url: 'https://lbbd.gov.uk/ifs.pdf' },
  ]);
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2027-01-02T06:00:00+00:00', outcome: 'completed', gates_passed: true,
    parsed_source: 'internal/parsed',
    diff: {
      events: [
        { lpa_code: 'E09000028', kind: 'index_details_changed' },
        { lpa_code: 'E09000002', kind: 'compliance_changed' },
        { lpa_code: 'E09000028', kind: 'coverage_changed' },
      ],
      compliance_transitions: [{ lpa_code: 'E09000002', from: 'missing_2025_26', to: 'published_on_time' }],
      identity_comparison_incomplete_lpas: ['E09000028'],
    },
  }])}; renderChangelog();`);

  const body = ui.get('changelogBody').innerHTML;
  assert.match(body, /Southwark/);
  assert.match(body, /Indexed record details changed/);
  assert.match(body, /Tracker evidence coverage changed/);
  assert.match(body, /Record-level additions or removals are not verified/);
  assert.match(body, /Barking and Dagenham/);
  assert.match(body, /not verified for 2025\/26 to published on time/);
  assert.match(body, /This describes tracker coverage, not council activity/);
  assert.match(body, /Check the current authority source/);
  assert.doesNotMatch(body, /internal\/parsed/);
  assert.doesNotMatch(body, /amount_gbp|new_pot_ids/);

  const filter = ui.get('changelogBoroughFilter');
  filter.value = 'E09000028';
  ui.run('renderChangelog();');
  assert.match(ui.get('changelogBody').innerHTML, /Southwark/);
  assert.doesNotMatch(ui.get('changelogBody').innerHTML, /Barking and Dagenham/);
});

test('warns about events whose authority code cannot be mapped by the selected borough filter', () => {
  const ui = setup([{ lpa_code: 'E09000028', lpa_name: 'Southwark' }]);
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2027-01-02T06:00:00+00:00', outcome: 'completed', gates_passed: true,
    diff: { events: [{ lpa_code: 'E09000999', kind: 'coverage_changed' }] },
  }])}; renderChangelog();`);
  ui.get('changelogBoroughFilter').value = 'E09000028';
  ui.run('renderChangelog();');

  assert.match(ui.get('changelogBody').innerHTML, /not in the current borough list/);
  assert.match(ui.get('changelogBody').innerHTML, /Review the unfiltered feed/);
  assert.doesNotMatch(ui.get('changelogBody').innerHTML, /Tracker evidence coverage changed/);
});

test('separates an interrupted refresh from a completed no-change run', () => {
  const ui = setup();
  ui.run(`state.changelog = ${JSON.stringify([
    { run_at_utc: '2027-01-02T06:00:00+00:00', outcome: 'interrupted', gates_passed: false, diff: {} },
    { run_at_utc: '2027-01-01T06:00:00+00:00', outcome: 'completed', gates_passed: true,
      diff: { new_pots_count: 0, removed_pots_count: 0, events: [], compliance_transitions: [], identity_comparison_incomplete_lpas: [] } },
  ])}; renderChangelog();`);

  assert.match(ui.get('changelogSummary').innerHTML, /did not complete or pass its gates/);
  assert.match(ui.get('changelogSummary').innerHTML, /Last completed refresh/);
  assert.match(ui.get('changelogBody').innerHTML, /Refresh not verified/);
  assert.match(ui.get('routineChecksBody').innerHTML, /Completed; no material change recorded/);
  assert.match(ui.get('technicalHistoryBody').innerHTML, /interrupted/);
  assert.doesNotMatch(ui.get('technicalHistoryBody').innerHTML, /parsed_source|source: parsed/);
});

test('shows persisted refresh failure even when no completed run is available', () => {
  const ui = setup();
  ui.run(`state.refreshStatus = ${JSON.stringify({
    status: 'failed', started_at_utc: '2027-01-02T06:00:00+00:00',
    finished_at_utc: '2027-01-02T06:02:00+00:00', failure_type: 'RuntimeError',
  })}; renderChangelog();`);

  assert.match(ui.get('changelogSummary').innerHTML, /latest refresh failed/);
  assert.match(ui.get('changelogSummary').innerHTML, /No change from that refresh has been verified/);
  assert.match(ui.get('technicalHistoryBody').innerHTML, /failure type: RuntimeError/);
  assert.doesNotMatch(ui.get('changelogSummary').innerHTML, /No material change was recorded/);
});

test('does not call a refresh unchanged when its persisted status is unavailable', () => {
  const ui = setup();
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2027-01-02T06:00:00+00:00', outcome: 'completed', gates_passed: true,
    diff: { events: [], compliance_transitions: [], identity_comparison_incomplete_lpas: [] },
  }])}; state.refreshStatus = { status: 'unknown' }; renderChangelog();`);

  assert.match(ui.get('changelogSummary').innerHTML, /Refresh status is unavailable/);
  assert.doesNotMatch(ui.get('changelogSummary').innerHTML, /No material change was recorded/);
});

test('does not infer no material change from a scheduled refresh without its change details', () => {
  const ui = setup();
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2027-01-01T06:00:00+00:00', outcome: 'completed', gates_passed: true,
    diff: { events: [], compliance_transitions: [], identity_comparison_incomplete_lpas: [] },
  }])}; state.refreshStatus = {
    status: 'completed', source: 'scheduled_workflow', finished_at_utc: '2027-01-02T06:05:00+00:00'
  }; renderChangelog();`);

  assert.match(ui.get('changelogSummary').innerHTML, /latest scheduled refresh completed/);
  assert.match(ui.get('changelogSummary').innerHTML, /no conclusion about its material changes can be made/);
  assert.doesNotMatch(ui.get('changelogSummary').innerHTML, /No material change was recorded/);
});

test('shows that a compliance change has no verified transition when details are missing', () => {
  const ui = setup([{ lpa_code: 'E09000028', lpa_name: 'Southwark' }]);
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2027-01-02T06:00:00+00:00', outcome: 'completed', gates_passed: true,
    diff: { events: [{ lpa_code: 'E09000028', kind: 'compliance_changed' }], compliance_transitions: [] },
  }])}; renderChangelog();`);

  assert.match(ui.get('changelogBody').innerHTML, /before-and-after coverage status is not available/);
});

test('logs fetch failures but lets rendering failures reach the operator console', async () => {
  const ui = setup();
  ui.context.fetch = async () => { throw new Error('network unavailable'); };
  await ui.run('fetchChangelog()');
  assert.match(ui.get('changelogSummary').textContent, /could not be loaded/);
  assert.equal(ui.warnings.length, 1);
  assert.match(ui.warnings[0][0], /Could not load change-feed data/);

  ui.context.fetch = async () => ({ ok: true, json: async () => ({ runs: [] }) });
  ui.run('renderChangelog = () => { throw new Error("render bug"); };');
  await assert.rejects(ui.run('fetchChangelog()'), /render bug/);
});

test('shows legacy aggregate counts without assigning them to a borough or source row', () => {
  const ui = setup([{ lpa_code: 'E09000028', lpa_name: 'Southwark' }]);
  ui.run(`state.changelog = ${JSON.stringify([{
    run_at_utc: '2026-12-30T18:24:02+00:00', gates_passed: true,
    parsed_source: 'parsed',
    diff: { new_pots_count: 12, removed_pots_count: 3, new_pot_ids: ['E09000028-POT-001'] },
  }])}; renderChangelog();`);

  assert.match(ui.get('changelogBody').innerHTML, /12 indexed rows added/);
  assert.match(ui.get('changelogBody').innerHTML, /3 indexed rows removed/);
  assert.match(ui.get('changelogBody').innerHTML, /does not identify stable source rows/);
  assert.doesNotMatch(ui.get('changelogBody').innerHTML, /E09000028-POT-001|parsed/);

  ui.get('changelogBoroughFilter').value = 'E09000028';
  ui.run('renderChangelog();');
  assert.match(ui.get('changelogBody').innerHTML, /older aggregate-only entry is hidden/);
  assert.doesNotMatch(ui.get('changelogBody').innerHTML, /12 indexed rows/);
});
