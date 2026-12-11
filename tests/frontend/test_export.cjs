const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

function load(calls, toasts, response) {
  const source = readFileSync(resolve(__dirname, '../../gui/js/export.js'), 'utf8');
  const app = {
    activeProject: { id: 'p1', title: 'Tesis', sections: [], validated_citations: [] },
    toast: (...args) => toasts.push(args),
  };
  const anchor = { style: {}, click() {}, remove() {} };
  const context = vm.createContext({
    Alpine: { store: () => app },
    localStorage: { getItem: () => null },
    fetch: async (url, options) => {
      calls.push({ url, options });
      return response;
    },
    window: { URL: { createObjectURL: () => 'blob:test', revokeObjectURL() {} } },
    document: {
      createElement: () => anchor,
      body: { appendChild() {}, removeChild() {} },
    },
  });
  vm.runInContext(source, context);
  return { component: vm.runInContext('exportComponent()', context), anchor };
}

function successfulResponse() {
  return {
    ok: true,
    status: 200,
    blob: async () => ({ size: 42 }),
    headers: { get: () => 'attachment; filename="tesis_p1_latex.zip"' },
  };
}

test('downloadLatex posts the latex format and downloads the ZIP', async () => {
  const calls = [];
  const toasts = [];
  const { component, anchor } = load(calls, toasts, successfulResponse());

  await component.downloadLatex();

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/export/projects/p1/latex');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(JSON.parse(calls[0].options.body).format, 'latex');
  assert.equal(anchor.download, 'tesis_p1_latex.zip');
  assert.equal(component.isExportingLatex, false);
  assert.equal(toasts[0][0], 'success');
});

test('downloadLatex reports HTTP errors without leaving the busy flag set', async () => {
  const calls = [];
  const toasts = [];
  const { component } = load(calls, toasts, {
    ok: false,
    status: 500,
    json: async () => ({ message: 'compile failed' }),
  });

  await component.downloadLatex();

  assert.equal(toasts[0][0], 'error');
  assert.equal(component.isExportingLatex, false);
});

test('export view offers the LaTeX / Overleaf card and format choice', () => {
  const { component } = load([], [], successfulResponse());

  const html = component.render();

  assert.match(html, /LaTeX \/ Overleaf/);
  assert.match(html, /value="latex"/);
  assert.match(html, /downloadLatex\(\)/);
});
