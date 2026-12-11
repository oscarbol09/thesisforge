'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

test('Step 6 controls update the fields sent when saving an advisor step', async () => {
  const project = {
    id: 'project-1',
    methodology: { approach: 'mixto' },
    operationalized_variables: [
      { name: 'Rendimiento', dimensions: ['Asistencia'], indicators: ['Asistencias al mes'] },
    ],
    qualitative_categories: [
      {
        name: 'Participación',
        subcategories: ['Individual'],
        coding_criteria: 'Criterio anterior',
        saturation_indicator: 'Indicador anterior',
      },
    ],
  };
  let submitted;
  const app = {
    activeProject: project,
    async api(url, options) {
      if (options) submitted = { url, ...JSON.parse(options.body) };
      return {};
    },
    toast() {},
    escapeHtml: (value) => String(value ?? '')
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;'),
    async refreshActiveProject() {
      this.activeProject = { ...project, ...submitted.form_data };
    },
  };

  const source = readFileSync(require.resolve('../gui/js/advisor.js'), 'utf8');
  const advisor = runInNewContext(`${source}\nadvisorComponent()`, { Alpine: { store: () => app } });
  await advisor.loadAdvisorStatus();
  advisor.selectStep('hypothesis');
  const markup = advisor.render();
  const [op] = advisor.formData.operationalized_variables;
  const [cat] = advisor.formData.qualitative_categories;

  const modelPattern = /<(?:input|textarea)\b[^>]*\sx-model="([^"]+)"/g;
  const clickPattern = /<button\b[^>]*\s@click="([^"]+)"/g;
  function binding(pattern, expression) {
    const match = Array.from(markup.matchAll(pattern)).find(([, value]) => value === expression);
    assert.ok(match, `Missing Step 6 control for ${expression}`);
    return match[1];
  }

  for (const [field, value] of [
    ['op.dimensions', 'Puntualidad'],
    ['op.indicators', 'Entregas a tiempo'],
    ['cat.subcategories', 'Colaborativa'],
  ]) {
    const model = binding(modelPattern, `${field}[itemIdx]`);
    assert.ok(markup.includes(`x-for="(item, itemIdx) in ${field}"`), `Missing list for ${field}`);
    runInNewContext(binding(clickPattern, `${field}.push('')`), { op, cat });
    runInNewContext(`${model} = value`, { op, cat, itemIdx: 1, value });
    runInNewContext(binding(clickPattern, `${field}.splice(itemIdx, 1)`), { op, cat, itemIdx: 0 });
  }

  for (const [field, value] of [
    ['cat.coding_criteria', 'Menciones de trabajo en equipo'],
    ['cat.saturation_indicator', 'Tres entrevistas sin nuevos temas'],
  ]) {
    const model = binding(modelPattern, field);
    runInNewContext(`${model} = value`, { cat, value });
  }

  await advisor.processCurrentStep();
  assert.equal(submitted.url, '/api/advisor/project-1/step');
  assert.equal(submitted.step, 'hypothesis');
  assert.deepEqual(submitted.form_data.operationalized_variables, [
    { name: 'Rendimiento', dimensions: ['Puntualidad'], indicators: ['Entregas a tiempo'] },
  ]);
  assert.deepEqual(submitted.form_data.qualitative_categories, [
    {
      name: 'Participación',
      subcategories: ['Colaborativa'],
      coding_criteria: 'Menciones de trabajo en equipo',
      saturation_indicator: 'Tres entrevistas sin nuevos temas',
    },
  ]);
});
