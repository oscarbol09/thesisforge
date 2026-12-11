const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('the drafting audit control requests the selected saved section and discards stale results', async () => {
  const report = {
    score: 45, word_count: 200, slop_density_per_1k: 5,
    slop_occurrences: [{ matched_text: 'pieza fundamental', explanation: 'Precise el mecanismo.' }],
    recommendations: ['Varíe la cadencia de las oraciones.'],
  };
  let respond;
  const requests = [];
  const app = {
    activeProject: { id: 'thesis' },
    api(path, options = {}) {
      requests.push([options.method || 'GET', path]);
      return new Promise(resolve => { respond = resolve; });
    },
    escapeHtml: (value) => String(value ?? '')
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;'),
  };
  const context = vm.createContext({ Alpine: { store: () => app } });
  vm.runInContext(readFileSync(join(__dirname, '../gui/js/drafting.js'), 'utf8'), context);
  const editor = context.draftingComponent();
  editor.sections = ['intro', 'results'].map(section_id => ({ section_id, content: 'Texto guardado.' }));
  editor.selectSection('intro');

  const buttons = editor.render().match(/<button\b[^>]*>[\s\S]*?<\/button>/g);
  const control = buttons.find(button => button.includes('Auditar Estilo'));
  assert.ok(control, 'the section editor must offer a style audit');
  const [, handler] = control.match(/@click="(\w+)\(\)"/);
  const pending = editor[handler]();
  assert.deepEqual(requests, [['GET', '/api/drafting/projects/thesis/sections/intro/quality-audit']]);
  editor.selectSection('results');
  respond(report);
  await pending;
  assert.equal(editor.qualityAudit, null);

  const current = editor[handler]();
  respond(report);
  await current;
  assert.deepEqual(requests[1], ['GET', '/api/drafting/projects/thesis/sections/results/quality-audit']);
  assert.equal(editor.qualityAudit, report);
  await editor[handler]();
  assert.equal(editor.qualityAudit, null);
  assert.equal(requests.length, 2);
});
