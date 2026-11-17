const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const html = fs.readFileSync(path.join(__dirname, '..', 'board.html'), 'utf8');
const source = [
  ['function esc(', 'function clip('],
  ['function btn(', 'function tagChip('],
  ['let popInit', 'function openPop('],
  ['function labelGroups(', 'function labelSec('],
  ['function outputLabels(', 'function toggleOutFav(']
].map(([start, end]) => html.slice(html.indexOf(start), html.indexOf(end))).join('\n');

function setupPicker() {
  const input = { value: '', addEventListener(name, handler) { this[name] = handler; }, focus() {}, setSelectionRange() {} };
  const options = { buttons: [], querySelectorAll() { return this.buttons; } };
  const current = {}, nodes = {};
  const state = {
    labeled: [{ labels: ['Review'] }, { labels: ['Pricing'], onBoard: false }],
    outputLabels: { example: ['Release Notes'] },
    outFavs: [{ key: 'example', labels: ['Source label'] }]
  };
  let markup, saved, save;
  const context = vm.createContext({
    state, tagEdit: null, tab: 'board', historicTask: null, hLoaded: true,
    document: { getElementById: id => nodes[id], querySelector: () => input, querySelectorAll: selector => selector === '.out-label-choices button' ? options.buttons : [] },
    findItem: key => ({ key, labels: ['Review'] }),
    openPop: (anchor, content, onEnter) => {
      markup = content;
      save = onEnter;
      const [, id, attrs] = content.match(/<input id="([^"]+)"([^>]*)>/);
      input.value = attrs.match(/\bvalue="([^"]*)"/)?.[1] || '';
      nodes[id] = input;
      for (const kind of ['choices', 'current']) {
        const match = content.match(new RegExp(`id="([^"]+-${kind})"`));
        if (match) nodes[match[1]] = kind === 'choices' ? options : current;
      }
      options.buttons = Array.from(content.matchAll(/class="btn sec xs" data-label="([^"]+)"([^>]*)>/g), ([, label, attrs]) => ({
        dataset: { label }, hidden: /\bhidden\b/.test(attrs), setAttribute() {},
        click() {
          const handler = vm.runInContext('(function(event) {' + attrs.match(/onclick="([^"]+)"/)[1] + '})', context);
          handler.call(this, { stopPropagation() {} });
        }
      }));
      return input;
    },
    post: async (action, key, arg) => {
      saved = [action, key, JSON.parse(JSON.stringify(arg))];
      return { ok: true };
    },
    closeTag() {}, closeMenu() {}, load: async () => {}, ico: () => '', toast() {},
    refreshOutputViews: async () => {}, listLabelChips: labels => labels.join(', ')
  });
  vm.runInContext(source, context);
  return {
    input, options, current, get markup() { return markup; }, get saved() { return saved; },
    run: code => vm.runInContext(code, context), save: () => save()
  };
}

test('the session label picker adds saved labels and typed labels alongside the existing ones', async () => {
  const picker = setupPicker(), { input, options, current } = picker;
  picker.run('editSessionLabels("codex:sample", {})');

  assert.match(picker.markup, /移除标签「Review」/);
  assert.equal(input.value, '');
  input.value = '#pri';
  input.input();
  const matches = options.buttons.filter(button => !button.hidden);
  assert.deepEqual(matches.map(button => button.dataset.label), ['Pricing']);

  matches[0].click();
  assert.match(current.innerHTML, /#Review.*#Pricing/);
  assert.equal(input.value, '');
  assert.equal(picker.run('popDirty()'), true);

  input.value = 'release notes，New label';
  await picker.save();
  assert.deepEqual(picker.saved, [
    'session_labels_edit', 'codex:sample', { add: ['Pricing', 'Release Notes', 'New label'], remove: [] }
  ]);
});

test('the output label picker appends typed and reused labels and keeps the old label spelling', async () => {
  const picker = setupPicker(), { input, options, current } = picker;
  picker.run('editOutputLabels("example", {})');

  assert.equal(input.value, '');
  assert.match(picker.markup, /移除标签「Release Notes」/);
  assert.match(picker.markup, /来源会话标签.*Source label/);

  input.value = 'Pri';
  input.input();
  const matches = options.buttons.filter(button => !button.hidden);
  assert.deepEqual(matches.map(button => button.dataset.label), ['Pricing']);
  matches[0].click();
  assert.match(current.innerHTML, /#Release Notes.*#Pricing/);

  input.value = 'release notes，新标签';
  await picker.save();
  assert.deepEqual(picker.saved, [
    'out_labels', 'example', { labels: ['Release Notes', 'Pricing', '新标签'], previous: ['Release Notes'] }
  ]);
});

test('typing a second output label alone keeps the first label', async () => {
  const picker = setupPicker();
  picker.run('editOutputLabels("example", {})');
  picker.input.value = '新标签';
  await picker.save();
  assert.deepEqual(picker.saved, [
    'out_labels', 'example', { labels: ['Release Notes', '新标签'], previous: ['Release Notes'] }
  ]);
});
