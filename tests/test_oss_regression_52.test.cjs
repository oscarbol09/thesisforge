'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const GUI_DIR = join(__dirname, '..', 'gui', 'js');

function loadAppStore() {
  let store;
  const context = vm.createContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: { matchMedia: () => ({ matches: false }), addEventListener() {} },
    document: {
      addEventListener(event, callback) {
        if (event === 'alpine:init') callback();
      },
    },
    Alpine: { store: (name, definition) => { store = definition; } },
    console,
  });
  vm.runInContext(readFileSync(join(GUI_DIR, 'app.js'), 'utf8'), context, { filename: 'app.js' });
  return store;
}

const appStore = loadAppStore();

function createApp(activeProject, overrides = {}) {
  return {
    activeProject,
    escapeHtml: (value) => appStore.escapeHtml(value),
    toast() {},
    async api() { return null; },
    async refreshActiveProject() {},
    ...overrides,
  };
}

function loadComponent(file, factory, app) {
  const context = vm.createContext({
    Alpine: { store: () => app },
    confirm: () => true,
  });
  vm.runInContext(readFileSync(join(GUI_DIR, file), 'utf8'), context, { filename: file });
  return vm.runInContext(`${factory}()`, context);
}

const SCRIPT = '<script>alert(1)</script>';
const IMG = '<img src=x onerror=alert(1)>';
const BREAKOUT = `"'><svg onload=alert(1)>`;

function assertNoExecutableMarkup(html) {
  assert.ok(!/<script\b/i.test(html), 'raw <script> tag rendered');
  assert.ok(!/<svg\b[^>]*\bonload\s*=/i.test(html), 'raw <svg onload> rendered');
  assert.ok(!/<img\b[^>]*\bonerror\s*=/i.test(html), 'raw <img onerror> rendered');
  assert.ok(!/<iframe\b/i.test(html), 'raw <iframe> rendered');
}

function assertPayloadsEscaped(html, payloads) {
  for (const payload of payloads) {
    assert.ok(!html.includes(payload), `payload leaked raw: ${payload}`);
  }
}

test('jury render escapes stored report fields while keeping Alpine bindings', () => {
  const app = createApp({ id: 'project-1' });
  const jury = loadComponent('jury.js', 'juryComponent', app);
  jury.latestReport = {
    id: BREAKOUT,
    verdict: IMG,
    overall_score: 87.5,
    summary_dictamen: SCRIPT,
    juror_evaluations: [{
      juror_role: BREAKOUT,
      juror_name: IMG,
      dimension_name: SCRIPT,
      score: 80,
      feedback: IMG,
      strengths: [SCRIPT],
      flaws: [BREAKOUT],
    }],
    issues: [{
      severity: IMG,
      chapter_or_section: BREAKOUT,
      title: SCRIPT,
      description: IMG,
      recommendation: BREAKOUT,
    }],
  };

  const html = jury.render();

  assertNoExecutableMarkup(html);
  assertPayloadsEscaped(html, [SCRIPT, IMG, BREAKOUT]);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /@click="runJuryAudit\(\)"/);
  assert.match(html, /:disabled="isAuditing"/);
  assert.match(html, /x-show="!isAuditing"/);
});

test('defense render escapes juror turns, answers and final remarks', () => {
  const app = createApp({ id: 'project-2' });
  const defense = loadComponent('defense.js', 'defenseComponent', app);
  defense.activeSession = {
    id: 'session-1',
    status: IMG,
    current_turn_index: 0,
    total_turns: 1,
    final_score: 81,
    final_remarks: SCRIPT,
    turns: [{
      juror_name: IMG,
      juror_role: BREAKOUT,
      focus_area: SCRIPT,
      question: IMG,
      student_answer: BREAKOUT,
      juror_feedback: SCRIPT,
      turn_score: 81,
      is_answered: true,
    }],
  };

  const html = defense.render();

  assertNoExecutableMarkup(html);
  assertPayloadsEscaped(html, [SCRIPT, IMG, BREAKOUT]);
  assert.match(html, /@click="startDefense\(\)"/);
  assert.match(html, /:disabled="isStarting"/);
  assert.match(html, /x-show="!isStarting"/);
});

test('drafting render escapes section metadata and selects through a data attribute', () => {
  const app = createApp({ id: 'project-3' });
  const drafting = loadComponent('drafting.js', 'draftingComponent', app);
  const sectionId = `sec_1_1" onclick="alert(1)`;
  drafting.sections = [{
    section_id: sectionId,
    title: IMG,
    chapter_number: 1,
    status: BREAKOUT,
    word_count: 12,
    content: '',
  }];
  drafting.selectSection(sectionId);

  const html = drafting.render();

  assertNoExecutableMarkup(html);
  assertPayloadsEscaped(html, [SCRIPT, IMG, BREAKOUT]);
  assert.ok(html.includes('@click="selectSection($el.dataset.sectionId)"'));
  assert.ok(html.includes(`data-section-id="${appStore.escapeHtml(sectionId)}"`));
  assert.match(html, /@click="saveDraftContent\(\)"/);
  assert.match(html, /x-model="editorContent"/);
});

test('literature render escapes citations and deletes by id from memory', async () => {
  const citationId = `cite"1' onclick=alert(1)`;
  const citation = {
    id: citationId,
    title: IMG,
    authors: [IMG, BREAKOUT],
    year: SCRIPT,
    source: BREAKOUT,
    apa_formatted: SCRIPT,
    journal: IMG,
    doi: `10.1/x"><img src=x onerror=alert(1)>`,
  };
  const requests = [];
  const app = createApp(
    { id: 'project-4', validated_citations: [citation] },
    {
      async api(path, options = {}) {
        requests.push({ path, method: options.method });
        return null;
      },
    },
  );
  const literature = loadComponent('literature.js', 'literatureComponent', app);

  const html = literature.render();

  assertNoExecutableMarkup(html);
  assertPayloadsEscaped(html, [SCRIPT, IMG, BREAKOUT]);
  assert.ok(html.includes('@click="deleteCitation($el.dataset.citationId)"'));
  assert.ok(html.includes(`data-citation-id="${appStore.escapeHtml(citationId)}"`));
  assert.match(html, /x-show="activeSubTab === 'search'"/);

  await literature.deleteCitation(citationId);
  assert.deepEqual(requests, [{
    path: `/api/literature/projects/project-4/citations/${encodeURIComponent(citationId)}`,
    method: 'DELETE',
  }]);

  await literature.deleteCitation('missing-id');
  assert.equal(requests.length, 1);
});

test('advisor render escapes project title, approach and audit text', () => {
  const app = createApp({
    id: 'project-5',
    title: IMG,
    methodology: { approach: BREAKOUT },
  });
  const advisor = loadComponent('advisor.js', 'advisorComponent', app);
  advisor.statusData = {
    progress_percentage: `100" onclick="alert(1)`,
    completed_steps: [],
    audit: { is_consistent: false, score: 40, issues: [SCRIPT, IMG] },
  };
  advisor.formData.methodology.approach = BREAKOUT;
  advisor.currentStep = 'consistency_audit';

  const html = advisor.render();

  assertNoExecutableMarkup(html);
  assertPayloadsEscaped(html, [SCRIPT, IMG, BREAKOUT]);
  assert.match(html, /style="width: 0%"/);
  assert.match(html, /@click="selectStep\('setup'\)"/);
  assert.match(html, /x-show="isProcessingStep"/);
  assert.match(html, /:disabled="isProcessingStep"/);
});
