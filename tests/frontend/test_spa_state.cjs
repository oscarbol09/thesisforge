const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

function load(file, factory, globals) {
  const source = readFileSync(resolve(__dirname, '../../gui/js', file), 'utf8');
  const context = vm.createContext(globals);
  vm.runInContext(source, context);
  return vm.runInContext(`${factory}()`, context);
}

test('downloadDocx sends a null year and 11 pt for Calibri', async () => {
  let body;
  const app = { activeProject: { id: 'p1' }, toast() {} };
  const component = load('export.js', 'exportComponent', {
    Alpine: { store: () => app },
    localStorage: { getItem: () => null },
    fetch: async (path, options) => {
      body = JSON.parse(options.body);
      return { ok: false, status: 500, json: async () => ({}) };
    },
  });
  component.options.year = '';
  component.options.font_name = 'Calibri';

  await component.downloadDocx();

  assert.equal(body.year, null);
  assert.equal(body.font_size_pt, 11);
});

test('export component defaults to APA 7 and sends the selected citation style', async () => {
  const plain = load('export.js', 'exportComponent', {});
  assert.equal(plain.options.citation_style, 'apa7');

  let body;
  const app = { activeProject: { id: 'p1' }, toast() {} };
  const component = load('export.js', 'exportComponent', {
    Alpine: { store: () => app },
    localStorage: { getItem: () => null },
    fetch: async (path, options) => {
      body = JSON.parse(options.body);
      return { ok: false, status: 500, json: async () => ({}) };
    },
  });
  component.options.citation_style = 'vancouver';

  await component.downloadDocx();

  assert.equal(body.citation_style, 'vancouver');
});

test('a saved custom model survives sync and is replaced only on return to the catalog', () => {
  const settings = { default_provider: 'openai', default_model: 'my/custom-model' };
  const catalog = [{ id: 'listed', recommended: true }];
  const component = load('settings.js', 'settingsComponent', {
    Alpine: { store: () => ({ settings }) },
    getModelsForProvider: () => catalog,
    findModelDetails: (provider, id) => catalog.find((m) => m.id === id) || null,
    getRecommendedModelForProvider: () => 'listed',
  });

  component.syncModelSelection();
  assert.equal(settings.default_model, 'my/custom-model');
  assert.equal(component.isCustomModel, true);

  component.toggleCustomModel();
  assert.equal(settings.default_model, 'listed');
  assert.equal(component.isCustomModel, false);
});

test('saveSettings sends the selected provider and model to the backend', async () => {
  const settings = { default_provider: 'gemini', default_model: 'gemini-2.0-flash' };
  const calls = [];
  const app = {
    settings,
    api: async (path, options) => {
      calls.push({ path, options });
      return { configured_providers: [] };
    },
    toast() {},
    showSettingsModal: true,
  };
  const component = load('settings.js', 'settingsComponent', {
    Alpine: { store: () => app },
    localStorage: { setItem() {} },
  });

  await component.saveSettings();

  const preferences = calls.find((call) => call.path === '/api/settings/preferences');
  assert.equal(preferences.options.method, 'PUT');
  assert.deepEqual(JSON.parse(preferences.options.body), settings);
  assert.equal(app.showSettingsModal, false);
});

test('clearing every instrument empties the instruments list', () => {
  const component = load('advisor.js', 'advisorComponent', {});
  component.formData.methodology.instruments = ['Encuesta: old'];
  component.formData.methodology.technique_instrument_pairs = [{ technique: 'Encuesta', instrument: '' }];

  component.syncInstrumentsFromPairs();

  assert.equal(component.formData.methodology.instruments.length, 0);
});
