const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('a completed jury audit displays the same report as the history view', async () => {
  const report = {
    id: 'report-1',
    overall_score: 84.5,
    verdict: 'aprobado',
    summary_dictamen: 'Dictamen del tribunal',
    juror_evaluations: ['metodologo', 'especialista_tematico', 'auditor_estadistico', 'abogado_del_diablo']
      .map(role => ({juror_role: role, juror_name: 'Juror ' + role, score: 85})),
    issues: [{title: 'Missing sample size', severity: 'major'}],
  };
  let toastMessage;
  const app = {
    activeProject: {id: 'project-1'},
    async api(path, options) {
      if (path === '/api/jury/projects/project-1/audit' && options.method === 'POST') {
        return {success: true, project_id: this.activeProject.id, report};
      }
      assert.equal(path, '/api/jury/projects/project-1/evaluations/latest');
      return report;
    },
    escapeHtml: (value) => String(value ?? '')
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;'),
    toast(type, title, message) { toastMessage = message; },
    async refreshActiveProject() {},
  };
  const context = vm.createContext({Alpine: {store: () => app}});
  vm.runInContext(readFileSync(join(__dirname, '../../gui/js/jury.js'), 'utf8'), context);
  const component = context.juryComponent();

  await component.runJuryAudit();
  const html = component.render();
  assert.match(html, /84\.5 \/ 100/);
  for (const juror of report.juror_evaluations) assert.ok(html.includes(juror.juror_name));
  assert.ok(html.includes(report.issues[0].title));
  assert.match(toastMessage, /Aprobado/);

  component.latestReport = null;
  await component.loadLatestReport();
  assert.equal(component.render(), html);
});
