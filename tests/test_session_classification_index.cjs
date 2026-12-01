const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'board.html'), 'utf8');
const script = [
  ['const VIEWS =', 'const WAITS ='],
  ['function readView(', 'function manual('],
  ['function setView(', '// ---------------- 左栏'],
  ['function sameScope(', 'function scopeData('],
  ['function locate(', 'function backFromHistoricTask('],
  ['function goDone(', 'function foldProject('],
  ['function renderQueue(', 'function row('],
  ['function pick(key)', 'function move(step)'],
].map(([start, end]) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)))).join('\n');

function board() {
  const topic = { id: 1, name: 'Sample', project: 'Library', projectLabel: 'Library' };
  const archivedTopic = { ...topic, id: 2, name: 'Archived' };
  const session = (key, group, t, projectKey = 'Workspace') =>
    ({ key, group, topic: t, projectKey, project: projectKey, tool: key.split(':')[0], last: 100 });
  const state = {
    groups: [
      { id: 'ai', items: [session('claude:active', 'ai', topic), session('codex:other-tool', 'ai', topic)] },
      { id: 'need', items: [session('claude:inbox', 'need', null)] },
    ],
    hidden: [
      session('claude:done', 'hidden', topic),
      session('claude:archive', 'hidden', archivedTopic),
      session('claude:project-only', 'hidden', null, 'Completed'),
    ],
    classifiedHistory: [{ ...session('claude:older', undefined, topic), historical: true }],
    topics: [topic, archivedTopic], archivedTopics: { 2: 1 },
  };
  const nodes = Object.fromEntries(['tabs', 'qhint', 'qlist', 'qfoot', 'queue', 'detail'].map(id => [id, {
    classList: { toggle() {} }, innerHTML: '',
  }]));
  const saved = new Map([['ledger.view', 'hidden']]);
  const requests = [];
  const context = vm.createContext({
    state, scope: { t: 'all' }, view: 'hidden', src: 'claude', selKey: null, selIdx: 0, historicTask: null,
    tab: 'board', railFold: new Set(), archOpen: false, document: { getElementById: id => nodes[id] },
    window: { scrollY: 0, innerWidth: 1200 }, domId: String, setTab() {}, selecting: () => false, renderDetail() {},
    closeMenu() {}, store(key, value) { if (value !== undefined) saved.set(key, value); return saved.get(key); },
    render() { run('renderQueue()'); }, esc: String, num: String, face: () => '', btn: label => label,
    row: it => '[' + it.key + ']', faceOf: it => it.group === 'hidden' ? 'done' : 'inbox',
    pinned: () => false, doneDays: () => 30,
    async fetch(url) {
      requests.push(url);
      return { ok: true, json: async () => ({ item: { key: 'claude:older', title: 'Earlier discussion' } }) };
    },
  });
  vm.runInContext(script, context);
  function run(code) { return vm.runInContext(code, context); }
  function select(scope) { run('setScope({ dataset: { scope: ' + JSON.stringify(JSON.stringify(scope)) + ' } })'); }
  return { nodes, requests, run, select };
}

test('a topic opens all its sessions together, even from the completed view', () => {
  const { nodes, run, select } = board();
  select({ t: 't', id: 1 });
  assert.equal(run('view'), 'all');
  assert.deepEqual([...nodes.qlist.innerHTML.matchAll(/\[(.*?)\]/g)].map(match => match[1]),
    ['claude:active', 'claude:done', 'claude:older']);
  assert.match(nodes.tabs.innerHTML, /aria-selected="true"[^>]*><span>全部<\/span><span class="n">3<\/span>/);
  assert.equal(run('railData().projects.find(p => p.key === "Library").topics[0].c.n'), 3);
  assert.equal(run('railData().all.n'), 2);
  run('setView("hidden")');
  assert.match(nodes.qlist.innerHTML, /\[claude:done\]/);
  assert.doesNotMatch(nodes.qlist.innerHTML, /claude:(active|older|archive)/);
  select({ t: 't', id: 1 });
  assert.equal(run('view'), 'all');
});

test('a completed-only project stays in the index and global archive keeps its scope', () => {
  const { nodes, run, select } = board();
  assert.equal(run('railData().projects.find(p => p.key === "Completed").c.n'), 1);
  select({ t: 'p', p: 'Completed' });
  assert.match(nodes.qlist.innerHTML, /\[claude:project-only\]/);
  assert.doesNotMatch(nodes.qlist.innerHTML, /claude:(done|archive)/);
  run('goDone()');
  assert.equal(run('doneAll()'), true);
  assert.match(nodes.qlist.innerHTML, /\[claude:archive\]/);
  assert.doesNotMatch(nodes.qlist.innerHTML, /claude:older/);
  assert.doesNotMatch(nodes.tabs.innerHTML, /<span>全部<\/span>/);
  select({ t: 'all' });
  assert.equal(run('view'), 'you');
});

test('opening an older classified row loads its detail and keeps the same list', async () => {
  const { nodes, requests, run, select } = board();
  select({ t: 't', id: 1 });
  run('pick("claude:older")');
  await new Promise(setImmediate);
  assert.deepEqual(requests, ['/api/session-detail?key=claude%3Aolder']);
  assert.equal(run('findItem(selKey).title'), 'Earlier discussion');
  assert.match(nodes.qlist.innerHTML, /\[claude:active\].*\[claude:older\]/);
  run('pick("claude:active")');
  assert.equal(run('historicTask'), null);
});
