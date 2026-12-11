const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

test('renders streamed drafting text and the completed section word count', async () => {
  const toasts = [];
  const app = {
    activeProject: { id: 'project-1' },
    api: async () => [],
    toast: (...args) => toasts.push(args),
  };
  const filename = join(__dirname, '..', 'gui', 'js', 'drafting.js');
  const source = readFileSync(filename, 'utf8');
  const editor = runInNewContext(source + '\ndraftingComponent();', {
    Alpine: { store: () => app },
    window: { location: { protocol: 'http:', host: 'localhost' } },
    localStorage: { getItem: () => null },
    WebSocket: class {},
  }, { filename });
  editor.selectedSectionId = 'sec_1_1';
  await editor.generateWithWebSocket();

  const socket = editor.wsSocket;
  const receive = (payload) => socket.onmessage({ data: JSON.stringify(payload) });
  receive({ event: 'token', data: '  Texto' });
  const firstChunk = editor.editorContent;
  receive({ event: 'token', data: ' de prueba  ' });
  const streamed = editor.editorContent;
  receive({ event: 'complete', section: { content: 'Texto de prueba', word_count: 3 } });

  assert.deepEqual(
    { firstChunk, streamed, final: editor.editorContent, toasts, streaming: editor.isStreaming },
    {
      firstChunk: '  Texto',
      streamed: '  Texto de prueba  ',
      final: 'Texto de prueba',
      toasts: [['success', 'Generación Completada', 'Se redactaron 3 palabras.']],
      streaming: false,
    },
  );
});
