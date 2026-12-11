'use strict';

const assert = require('node:assert/strict');
const { readdirSync, readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

const guiRoot = join(__dirname, '..', 'gui');
const readGui = (file) => readFileSync(join(guiRoot, file), 'utf8');

test('the settings view never calls a render method settingsComponent does not define', () => {
  const html = readGui('index.html');
  const settings = runInNewContext(`${readGui('js/settings.js')}\nsettingsComponent()`, {});
  const start = html.indexOf("activeTab === 'settings'");
  const settingsView = start === -1 ? '' : html.slice(start).split('</main>')[0];

  assert.equal(settings.render, undefined);
  assert.ok(
    !settingsView.includes('x-html="render()"'),
    'the settings tab must not bind a render() that settingsComponent() does not implement',
  );
});

test('tailwind-config.js is loaded once from the document head', () => {
  const html = readGui('index.html');
  const loads = [...html.matchAll(/<script[^>]*src="js\/tailwind-config\.js"[^>]*><\/script>/g)];

  assert.equal(loads.length, 1, 'tailwind-config.js must be included exactly once');
  assert.ok(loads[0].index < html.indexOf('</head>'), 'the single load belongs in the head');
});

test('every toast type raised by the GUI has an icon branch', () => {
  const html = readGui('index.html');
  const types = new Set();

  for (const file of readdirSync(join(guiRoot, 'js')).filter((name) => name.endsWith('.js'))) {
    const source = readFileSync(join(guiRoot, 'js', file), 'utf8');
    for (const [, type] of source.matchAll(/\.toast\('([a-z]+)'/g)) types.add(type);
  }

  assert.ok(types.has('warning'), 'advisor warnings must keep using the warning toast');
  assert.match(
    html,
    /<svg[^>]*x-show="t\.type === 'warning'"[^>]*text-amber-500/,
    'warning toasts need an amber icon branch',
  );
  for (const type of types) {
    assert.ok(
      html.includes(`x-show="t.type === '${type}'"`),
      `missing toast icon for the "${type}" type`,
    );
  }
});

test('exportComponent starts with every export flag idle', () => {
  const component = runInNewContext(`${readGui('js/export.js')}\nexportComponent()`, {});

  assert.equal(component.isExporting, false);
  assert.equal(component.isExportingBib, false);
  assert.equal(component.isExportingLatex, false);
  assert.equal(typeof component.downloadBibtex, 'function');
});
