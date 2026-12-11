const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

test('switching projects replaces view state and shows the selected project audit', async () => {
  const responses = {
    '/api/advisor/a/status': { current_step: 'objectives' },
    '/api/advisor/b/status': {
      current_step: 'consistency_audit',
      audit: { is_consistent: false, score: 60, issues: ['Revisa la muestra si n < 30.'] },
    },
    '/api/drafting/projects/a/sections': [{ section_id: 'intro', content: 'Borrador A' }],
    '/api/drafting/projects/b/sections': [{ section_id: 'intro', content: 'Borrador B' }],
    '/api/jury/projects/a/evaluations/latest': { id: 'report-a' },
    '/api/jury/projects/b/evaluations/latest': null,
    '/api/defense/projects/a/sessions': [{ id: 'session-a' }],
    '/api/defense/projects/b/sessions': [],
  };
  const app = {
    activeProject: { id: 'a', research_problem: 'Problema A' },
    api: async (path) => responses[path],
    escapeHtml: (value) => String(value ?? '')
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;'),
  };
  const switches = [];
  const [advisor, drafting, jury, defense] = ['advisor', 'drafting', 'jury', 'defense'].map((name) => {
    const source = readFileSync(join(__dirname, '..', 'gui', 'js', `${name}.js`), 'utf8');
    const view = runInNewContext(`${source}\n${name}Component()`, { Alpine: { store: () => app } });
    view.$watch = (expression, callback) => {
      switches.push((current, previous) => callback(
        ...[current, previous].map((activeProject) =>
          runInNewContext(expression, { $store: { app: { activeProject } } })),
      ));
    };
    return view;
  });
  await Promise.all([advisor, drafting, jury, defense].map((view) => view.init()));

  let resolveOld;
  responses['/api/jury/projects/a/evaluations/latest'] = new Promise((resolve) => { resolveOld = resolve; });
  const oldLoad = jury.loadLatestReport();
  const previous = app.activeProject;
  app.activeProject = { id: 'b' };
  await Promise.all(switches.map((notify) => notify(app.activeProject, previous)));
  resolveOld({ id: 'late-report-a' });
  await oldLoad;

  assert.equal(advisor.formData.research_problem, '');
  assert.equal(drafting.editorContent, 'Borrador B');
  assert.equal(jury.latestReport, null);
  assert.equal(defense.activeSession, null);
  assert.match(advisor.render(), /Requiere revisión[\s\S]*60\/100[\s\S]*Revisa la muestra si n &lt; 30\./);
  advisor.selectStep('objectives');
  assert.match(advisor.render(), /OG ≡ PG/);
});
