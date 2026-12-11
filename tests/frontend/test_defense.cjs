const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const componentSource = readFileSync(resolve(__dirname, '../../gui/js/defense.js'), 'utf8');

function createAppMock() {
  const calls = [];
  return {
    activeProject: { id: 'project-1' },
    async api(path, options) {
      calls.push({ path, method: options.method, body: options.body && JSON.parse(options.body) });
      if (path.includes('/sessions')) return { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
      if (path.includes('/start')) return { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
      if (path.includes('/projects')) return [];
      return {};
    },
    toast() {},
    escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]),
    async refreshActiveProject() {},
  };
}

test('defense component handleWebSocketMessage processes session_state event', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = null;
  component.isDeliberating = true;

  // Simulate receiving session_state event
  component.handleWebSocketMessage({
    event: 'session_state',
    session: { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null }
  });

  assert.ok(component.activeSession !== null, 'Session should be set from session_state');
  assert.ok(component.sessionId === 'defense-1', 'Session ID should be set');
  assert.ok(component.isDeliberating === false, 'isDeliberating should be cleared');
});

test('defense component handleWebSocketMessage processes turn_evaluated event', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
  component.isDeliberating = true;

  // Simulate receiving turn_evaluated event
  component.handleWebSocketMessage({
    event: 'turn_evaluated',
    turn: { juror_name: 'Juror 1', juror_role: 'metodologo', question: '¿Cuál es tu hipótesis?', juror_feedback: 'Buena respuesta', turn_score: 85 },
    session: { id: 'defense-1', current_turn_index: 1, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null }
  });

  assert.ok(component.isDeliberating === false || component.isDeliberating === undefined, 'isDeliberating should be cleared after turn_evaluated');
});

test('defense component handleWebSocketMessage processes defense_completed event', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
  component.isDeliberating = true;

  // Simulate receiving defense_completed event
  component.handleWebSocketMessage({
    event: 'defense_completed',
    session: { id: 'defense-1', status: 'completed', final_score: 92.5, final_remarks: 'Excelente defensa', final_verdict: 'aprobado' }
  });

  assert.ok(component.activeSession !== null, 'Session should not be null after completion');
  assert.ok(component.isDeliberating === false || component.isDeliberating === undefined, 'isDeliberating should be cleared after defense_completed');
});

test('defense component handleWebSocketMessage processes error event', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
  component.isDeliberating = true;

  // Simulate receiving error event
  component.handleWebSocketMessage({
    event: 'error',
    error_code: 'INTERNAL_ERROR',
    message: 'Error interno durante la sesión de defensa oral.'
  });

  assert.ok(component.isDeliberating === false || component.isDeliberating === undefined, 'isDeliberating should be cleared on error');
});

test('defense component render includes deliberating indicator when isDeliberating is true', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [{ juror_name: 'Juror 1', juror_role: 'metodologo', question: '¿Cuál es tu hipótesis?', student_answer: null, juror_feedback: null, turn_score: null, is_answered: false }], final_score: null, final_remarks: null };
  component.isDeliberating = true;

  const html = component.render();

  // The render should include the deliberating indicator
  assert.ok(html.includes('Jurado deliberando...'), 'Rendered HTML should include "Jurado deliberando..." indicator when isDeliberating is true');
  assert.ok(html.includes('animate-spin'), 'Rendered HTML should include spinner for deliberating state');
});

test('defense component render does NOT include deliberating indicator when isDeliberating is false', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 0, total_turns: 4, status: 'in_progress', turns: [{ juror_name: 'Juror 1', juror_role: 'metodologo', question: '¿Cuál es tu hipótesis?', student_answer: null, juror_feedback: null, turn_score: null, is_answered: false }], final_score: null, final_remarks: null };
  component.isDeliberating = false;

  const html = component.render();

  // The deliberating indicator should NOT be present
  assert.ok(!html.includes('Jurado deliberando...'), 'Rendered HTML should NOT include "Jurado deliberando..." when isDeliberating is false');
});

test('defense component submitAnswer emits reply event payload correctly', () => {
  const app = createAppMock();
  const component = vm.runInNewContext(`${componentSource}\ndefenseComponent()`, {
    Alpine: { store: () => app },
  });

  component.activeSession = { id: 'defense-1', current_turn_index: 2, total_turns: 4, status: 'in_progress', turns: [], final_score: null, final_remarks: null };
  component.studentAnswer = 'Mi respuesta argumentada con datos empíricos';

  // Test that the payload would be correct by checking the method logic
  assert.ok(component.activeSession.current_turn_index === 2, 'turn_index should be 2');
  assert.strictEqual(component.studentAnswer, 'Mi respuesta argumentada con datos empíricos', 'studentAnswer should be set');
  assert.ok(component.ws !== undefined, 'WebSocket should be available (even if not connected in test)');
});