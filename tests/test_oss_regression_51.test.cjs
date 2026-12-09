const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

test('claim evidence rows display flat citations returned by verify-claim', () => {
  const source = readFileSync(join(__dirname, '../gui/js/literature.js'), 'utf8');
  const app = { activeProject: { id: 'project' } };
  const component = runInNewContext(source + '\nliteratureComponent()', {
    Alpine: { store: () => app },
  });
  const row = component.render().match(
    /<template\b[^>]*x-for="([^"]+) in claimVerdict\.supporting_chunks"([^>]*)>([\s\S]*?)<\/template>/,
  );
  assert.ok(row, 'expected a row for each supporting citation');
  const [item, index] = row[1].replace(/[()]/g, '').split(',').map(name => name.trim());
  const key = row[2].match(/:key="([^"]+)"/)[1];
  const fields = Array.from(row[3].matchAll(/x-text="([^"]+)"/g), match => match[1]);
  const citations = [
    { id: 'cite-1', chunk_id: 'chunk-1', title: 'Estudio', page_number: 7,
      evidence_text: 'Texto del fragmento', abstract: 'Resumen' },
    { chunk_id: 'chunk-2', abstract: 'Solo el resumen' },
    {},
  ];
  const rows = [];
  assert.doesNotThrow(() => {
    citations.forEach((citation, position) => {
      const scope = { [item]: citation };
      if (index) scope[index] = position;
      rows.push([key, ...fields].map(expression => runInNewContext(expression, scope)));
    });
  }, 'flat citations must render without a nested chunk');
  assert.deepEqual(rows, [
    ['cite-1', 'Estudio', 'Pág. 7', 'Texto del fragmento'],
    ['chunk-2', 'Documento', 'Pág. 1', 'Solo el resumen'],
    [2, 'Documento', 'Pág. 1', ''],
  ]);
});
