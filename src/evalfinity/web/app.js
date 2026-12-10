// Evalfinity page: polls the run state, grades drafts card by card, and renders the popups
// Criteria stay out of the grading view on purpose, so verdicts are not steered by the list

const ICONS = {
  run: '<polygon points="7 4 20 12 7 20 7 4"/>',
  restart: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
  stop: '<rect x="5" y="5" width="14" height="14" rx="2"/>',
  table: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/><path d="M3 15h18"/><path d="M9 3v18"/>',
  settings: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
  export: '<path d="M12 15V3"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/>',
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  next: '<path d="m9 18 6-6-6-6"/>',
  flag: '<path d="M4 22V4a1 1 0 0 1 .4-.8A6 6 0 0 1 8 2c3 0 5 2 7.33 2q2 0 3.67-.67a1 1 0 0 1 1 .2V15a1 1 0 0 1-.4.8A6 6 0 0 1 16 17c-3 0-5-2-7.33-2q-2 0-3.67.67"/>',
  pin: '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>',
};

function icon(name, cls = '') {
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// The four verdicts, softest in the middle so the hard ones sit at the edges of the card
const VERDICTS = [
  { key: 'hardno', label: 'Hard no', verdict: false, hard: true, keys: 'Shift+&larr;' },
  { key: 'no', label: 'No', verdict: false, hard: false, keys: '&larr;' },
  { key: 'yes', label: 'Yes', verdict: true, hard: false, keys: '&rarr;' },
  { key: 'hardyes', label: 'Hard yes', verdict: true, hard: true, keys: 'Shift+&rarr;' },
];
const verdictKey = (s) => (s.verdict === null || s.verdict === undefined ? null : `${s.hard ? 'hard' : ''}${s.verdict ? 'yes' : 'no'}`);
const verdictLabel = (s) => VERDICTS.find((v) => v.key === verdictKey(s))?.label || '';
const svgUrl = (text) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`;

let S = { mode: 'design', run: null, busy: false, settings: [], past: [] };
let stateLoaded = false;
let modeChanging = false;
let modeEpoch = 0;
let pendingActions = 0;
let index = 0;
let gradingRound = null;
let gradeKey = null;
let leaving = false;
let pollTimer = null;
const rendering = new Set();
const gradesInFlight = new Set();
const promptDrafts = new Map();
const decisionMode = () => S.mode === 'decision';
const TASK_SETUP_KEY = 'evalfinity.task-setup';
const TASK_SCOPES = { one_time: 'One-time request', recurring: 'Recurring responsibility' };
const MAX_TASK_ACTIONS = 8;
const MAX_TASK_ACTION_WORDS = 6;
let taskSetupDraft = loadTaskSetup();

// ---------- Server ----------

async function api(path, body, method) {
  const options = { method: method || (body === undefined ? 'GET' : 'POST'), headers: {} };
  if (stateLoaded && !['GET', 'HEAD'].includes(options.method)) {
    options.headers['X-Evalfinity-Mode'] = S.mode;
  }
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  for (let attempt = 0; ; attempt++) {
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (response.ok) return data;
    if (response.status !== 409 || !data.retry || attempt === 5) {
      const error = new Error(data.detail || `${response.status} ${response.statusText}`);
      error.modeChanged = data.mode_changed;
      throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, 100 * (attempt + 1) + Math.random() * 200));
  }
}

async function act(path, body, method) {
  if (modeChanging) return false;
  beginAction();
  let refresh = false;
  try {
    apply(await api(path, body, method));
    return true;
  } catch (error) {
    toast(error.message, true);
    refresh = error.modeChanged || decisionMode();
    return false;
  } finally {
    endAction();
    // Read the server's state only once this action no longer counts as in flight
    if (refresh) poll();
  }
}

// Counts local changes sent to the server, so a state read that overlapped one is not applied
let mutations = 0;

function beginAction() {
  pendingActions++;
  mutations++;
  renderMode();
}

function endAction() {
  pendingActions--;
  mutations++;
  renderMode();
  if (!pendingActions) advanceRatedBatch();
}

function apply(state) {
  const mode = state.mode || 'design';
  const changedMode = mode !== S.mode;
  const changedRun = changedMode || state.run?.created_at !== S.run?.created_at;
  const selected = mode === 'decision' && !leaving ? currentDrafted()[index]?.id : undefined;
  if (changedMode) {
    document.querySelectorAll('dialog[open]:not(#about-dialog)').forEach((dialog) => dialog.close());
    closeMenu();
    const prompt = $('prompt');
    promptDrafts.set(S.mode, prompt.value);
    prompt.value = promptDrafts.get(mode) ?? state.run?.prompt ?? '';
    prompt.grow();
  }
  if (changedRun || state.run?.round !== S.run?.round) {
    gradingRound = null;
    gradeKey = null;
    leaving = false;
  }
  if (changedRun) rendering.clear();
  stateLoaded = true;
  S = { ...state, mode };
  if (!changedRun && gradingRound === S.run?.round) keepDecisionSelected(selected);
  render();
  rasterizeMissing();
  schedulePoll();
  advanceRatedBatch();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const phase = S.run && S.run.phase;
  if (S.busy || ['drafting', 'updating', 'finishing'].includes(phase)) pollTimer = setTimeout(poll, 1400);
}

// Rating a batch's last card starts the next batch on the server. A batch whose cards were all
// rated while it was still generating has no such rating, so it is advanced here, once
let advanceRequested = null;
let advanceRetry = null;
async function advanceRatedBatch() {
  const run = S.run;
  if (!decisionMode() || !run || S.busy || run.phase !== 'grading' || pendingActions || finishRequested) return;
  const drafted = currentDrafted();
  if (!drafted.length || drafted.some((s) => s.verdict === null)) return;
  const key = `${S.mode}:${run.created_at}:${run.round}`;
  if (advanceRequested === key) return;
  advanceRequested = key;
  if (await act('/api/submit', { round: run.round })) return;
  // A failed request is tried again after a pause, from fresh server state, if it still applies
  clearTimeout(advanceRetry);
  advanceRetry = setTimeout(() => {
    if (advanceRequested !== key) return;
    advanceRequested = null;
    if (key === `${S.mode}:${S.run?.created_at}:${S.run?.round}` && !modeChanging) poll();
  }, 3000);
}

async function poll() {
  const epoch = modeEpoch;
  const seen = mutations;
  try {
    const state = await api('/api/state');
    if (epoch !== modeEpoch || modeChanging) return;
    // In Decision Loop a read that overlapped a rating, a batch advance or I'm done may predate
    // it, and applying it would undo the new batch or finish and stop the polling they need
    if (decisionMode() && (seen !== mutations || pendingActions)) {
      if (!pendingActions) schedulePoll();
      return;
    }
    apply(state);
  } catch (error) {
    if (epoch === modeEpoch && !modeChanging) pollTimer = setTimeout(poll, 2000);
  }
}

async function switchMode(mode) {
  if (mode === S.mode || S.busy || modeChanging || pendingActions) return;
  modeChanging = true;
  modeEpoch++;
  clearTimeout(pollTimer);
  renderBar();
  let refresh = false;
  try {
    apply(await api('/api/mode', { mode }));
  } catch (error) {
    toast(error.message, true);
    refresh = true;
  } finally {
    modeChanging = false;
    renderBar();
    if (refresh) poll();
  }
}

let toastTimer = null;
function toast(message, error = false) {
  const el = $('toast');
  el.textContent = message;
  el.classList.toggle('error', error);
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 3500);
}

// ---------- SVG renders for the proposer and judge ----------

async function rasterize(text, size = 384) {
  const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
  const root = doc.documentElement;
  if (root.nodeName.toLowerCase() !== 'svg') throw new Error('not an svg');
  if (!root.getAttribute('viewBox')) {
    const w = parseFloat(root.getAttribute('width')) || size;
    const h = parseFloat(root.getAttribute('height')) || size;
    root.setAttribute('viewBox', `0 0 ${w} ${h}`);
  }
  root.setAttribute('width', size);
  root.setAttribute('height', size);
  const blob = new Blob([new XMLSerializer().serializeToString(root)], { type: 'image/svg+xml' });
  const url = URL.createObjectURL(blob);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, size, size);
    ctx.drawImage(img, 0, 0, size, size);
    return canvas.toDataURL('image/png');
  } finally {
    URL.revokeObjectURL(url);
  }
}

function rasterizeMissing() {
  const run = S.run;
  if (decisionMode() || !run || run.output_format !== 'svg') return;
  run.samples.filter((s) => !s.error && s.text && !s.has_render).forEach(async (s) => {
    const key = `${run.created_at}:${s.id}`;
    if (rendering.has(key)) return;
    rendering.add(key);
    try {
      const data = await rasterize(s.text);
      if (decisionMode() || modeChanging || S.run?.created_at !== run.created_at) return;
      await api('/api/render', { sample_id: s.id, data, run_created_at: run.created_at });
      if (S.run?.created_at !== run.created_at) return;
      const sample = S.run.samples.find((current) => current.id === s.id);
      if (sample) sample.has_render = true;
    } catch {
      // Let judging use SVG source when a browser preview cannot be uploaded.
    } finally {
      rendering.delete(key);
    }
  });
}

// ---------- Top bar ----------

function setupNavigation() {
  const choices = document.querySelectorAll('[data-theme-choice]');
  const root = document.documentElement;
  const setTheme = (theme) => {
    root.dataset.theme = theme;
    choices.forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.themeChoice === theme)));
  };
  setTheme(root.dataset.theme);
  choices.forEach((button) => button.addEventListener('click', () => {
    const theme = button.dataset.themeChoice;
    setTheme(theme);
    try { localStorage.setItem('evalfinity-theme', theme); } catch { /* Storage is optional. */ }
  }));
  $('about').addEventListener('click', () => $('about-dialog').showModal());
}

function setupBar() {
  ['run', 'restart', 'stop', 'table', 'settings', 'export'].forEach((id) => { $(id).innerHTML = icon(id); });
  document.querySelectorAll('[data-mode]').forEach((button) => {
    button.addEventListener('click', () => switchMode(button.dataset.mode));
  });
  document.querySelectorAll('[data-close]').forEach((b) => {
    if (!b.textContent.trim()) b.innerHTML = icon('close');
    b.addEventListener('click', () => b.closest('dialog').close());
  });

  const prompt = $('prompt');
  const grow = () => { prompt.style.height = 'auto'; prompt.style.height = `${prompt.scrollHeight}px`; };
  prompt.addEventListener('input', () => { grow(); renderBar(); });
  prompt.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); }
  });
  prompt.grow = grow;

  $('run').addEventListener('click', run);
  $('stop').addEventListener('click', () => act('/api/stop', {}));
  $('restart').addEventListener('click', () => {
    if (confirm('Discard this run and start over? Export it first to keep it.')) act('/api/restart', {});
  });
  $('table').addEventListener('click', openTable);
  $('settings').addEventListener('click', openSettings);
  $('export').addEventListener('click', () => { window.location.href = '/api/export'; });
}

function promptText() {
  return $('prompt').value.trim();
}

async function run() {
  const text = promptText();
  const current = S.run;
  if (!text || $('run').disabled || pendingActions) return;
  const promptChanged = Boolean(current && current.prompt !== text);
  const setupChanged = decisionMode() && taskSetupChanged();
  if (promptChanged || setupChanged) {
    const reason = setupChanged ? 'this task setup' : 'this prompt';
    if (!confirm(`Replace the current run with ${reason}? Export the current run first to keep its ratings.`)) return;
  }
  const body = { prompt: text };
  if (decisionMode() && (!current || promptChanged || setupChanged)) {
    const context = taskSetup();
    if (context) {
      const { scope, sources, actions = [] } = context;
      body.decision_context = { scope, sources, actions };
    }
    if (setupChanged && !promptChanged) body.new_run = true;
  }
  if (await act('/api/run', body) && body.decision_context && S.run?.decision_context) {
    rememberTaskSetup(S.run.decision_context);
    renderBar();
  }
}

function canRun() {
  const text = promptText();
  if (!text || S.busy) return false;
  const current = S.run;
  if (!current || current.prompt !== text || (decisionMode() && taskSetupChanged())) return true;
  return ['stopped', 'error', 'converged'].includes(current.phase);
}

function renderMode() {
  const locked = !stateLoaded || S.busy || modeChanging || pendingActions > 0;
  document.querySelectorAll('[data-mode]').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.mode === S.mode));
    button.disabled = locked;
    button.title = S.busy ? 'Stop or finish the current round to switch modes' : '';
  });
}

function renderBar() {
  const decision = decisionMode();
  const unavailable = !stateLoaded || modeChanging;
  const context = decision && taskSetup();
  const changedSetup = decision && taskSetupChanged();
  renderMode();
  $('mode-subtitle').textContent = decision ? 'Learn your preferences from hypothetical decisions' : 'Judge drafts until your criteria settle';
  $('prompt').placeholder = decision ? 'Give the agent a task' : 'Describe what to draw, then press run';
  $('prompt').setAttribute('aria-label', decision ? (context ? 'Decision task' : 'Decision domain') : 'Design prompt');
  $('prompt').readOnly = modeChanging;
  $('view').inert = modeChanging;
  $('bar').classList.toggle('has-task-setup', Boolean(context));
  $('task-setup').hidden = !context;
  $('task-setup').disabled = unavailable;
  $('task-setup').classList.toggle('pending', changedSetup);
  $('task-setup').title = changedSetup ? 'Setup edited for the next run' : (context ? TASK_SCOPES[context.scope] : '');
  $('run').disabled = unavailable || !canRun();
  $('stop').disabled = unavailable || !S.busy;
  $('restart').disabled = unavailable || !S.run;
  $('export').disabled = unavailable || !S.run;
  $('settings').disabled = unavailable;
  $('table').disabled = unavailable;
  const current = S.run;
  const samePrompt = current && current.prompt === promptText();
  $('run').title = changedSetup ? 'Run with the edited task setup' : samePrompt
    ? (current.phase === 'converged' ? (decision ? 'Keep rating' : 'Run one more round') : 'Resume (Ctrl+Enter)')
    : 'Run (Ctrl+Enter)';
}

// ---------- Decision task setup ----------

function loadTaskSetup() {
  try {
    const setup = JSON.parse(sessionStorage.getItem(TASK_SETUP_KEY));
    if (setup && TASK_SCOPES[setup.scope] && Array.isArray(setup.sources) &&
        (Array.isArray(setup.actions) || Array.isArray(setup.facts))) return setup;
  } catch {
    // Browser storage may be unavailable.
  }
  return null;
}

function rememberTaskSetup(setup) {
  taskSetupDraft = setup;
  try {
    sessionStorage.setItem(TASK_SETUP_KEY, JSON.stringify(setup));
  } catch {
    // The setup still applies in the current page.
  }
}

function taskSetup() {
  return taskSetupDraft || S.run?.decision_context || S.decision_context_defaults;
}

function taskSetupChanged() {
  if (!S.run || !taskSetupDraft) return false;
  const signature = (setup) => setup && JSON.stringify([
    setup.scope, setup.sources.map(({ name, fields }) => [name, fields]), setup.actions ?? [],
    (setup.facts ?? []).map(({ label, value }) => [label, value]),
  ]);
  return signature(taskSetupDraft) !== signature(S.run.decision_context);
}

function appendTaskInput(container, kind, fields) {
  const row = document.createElement('div');
  row.className = 'task-input-row';
  row.innerHTML = fields.map(({ label, value, placeholder }) => `
    <label><span>${label}</span><input type="text" value="${esc(value)}" placeholder="${placeholder}" required></label>
  `).join('') + `<button type="button" class="icon-btn" aria-label="Remove ${kind}">${icon('x')}</button>`;
  row.querySelectorAll('input').forEach((input) => input.addEventListener('input', () => input.setCustomValidity('')));
  row.querySelector('button').addEventListener('click', () => {
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    if (kind === 'source') $('task-sources-empty').hidden = !!container.children.length;
    if (kind === 'action') $('add-task-action').disabled = false;
    (next?.querySelector('input') || container.parentElement.querySelector('.task-inputs-head button')).focus();
  });
  container.append(row);
  return row.querySelector('input');
}

function addTaskSource({ name = '', fields = [] } = {}) {
  const input = appendTaskInput($('task-sources'), 'source', [
    { label: 'Source name', value: name, placeholder: 'DoorDash listings' },
    { label: 'Available fields', value: fields.join(', '), placeholder: 'Price, Delivery estimate' },
  ]);
  $('task-sources-empty').hidden = true;
  return input;
}

function addTaskAction(value = '') {
  const container = $('task-actions');
  const input = appendTaskInput(container, 'action', [
    { label: 'Action name', value, placeholder: 'Place an order' },
  ]);
  $('add-task-action').disabled = container.children.length >= MAX_TASK_ACTIONS;
  return input;
}

function setupTaskContext() {
  const dialog = $('task-setup-dialog');
  const form = $('task-setup-form');
  $('task-setup').addEventListener('click', () => {
    const setup = taskSetup();
    if (!setup) return;
    form.elements.scope.value = setup.scope;
    $('task-sources').replaceChildren();
    $('task-actions').replaceChildren();
    $('task-sources-empty').hidden = !!setup.sources.length;
    $('add-task-action').disabled = false;
    setup.sources.forEach(addTaskSource);
    (setup.actions ?? []).forEach(addTaskAction);
    $('task-setup-status').hidden = !S.run;
    dialog.showModal();
  });
  $('add-task-source').addEventListener('click', () => addTaskSource().focus());
  $('add-task-action').addEventListener('click', () => addTaskAction().focus());
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const rows = (id) => [...$(id).children].map((row) => [...row.querySelectorAll('input')]);
    const valueOf = (input) => input.value.trim().replace(/\s+/g, ' ');
    const sources = rows('task-sources').map(([name, available]) => {
      const fields = available.value.split(',').map((field) => field.trim().replace(/\s+/g, ' ')).filter(Boolean);
      name.setCustomValidity(valueOf(name) ? '' : 'Enter a source name.');
      available.setCustomValidity(fields.length ? '' : 'Enter at least one available field.');
      return { name: valueOf(name), fields };
    });
    const names = new Set();
    const actions = rows('task-actions').map(([input]) => {
      const name = valueOf(input);
      const key = name.toLowerCase();
      let error = '';
      if (!name) error = 'Enter an action name.';
      else if (name.includes(':')) error = 'Use an action name without a colon.';
      else if (name.split(' ').length > MAX_TASK_ACTION_WORDS) error = 'Use up to six words.';
      else if (names.has(key)) error = 'Enter a different action name.';
      input.setCustomValidity(error);
      names.add(key);
      return name;
    });
    if (!form.reportValidity()) return;
    rememberTaskSetup({ scope: form.elements.scope.value, sources, actions });
    dialog.close();
    renderBar();
    toast(taskSetupChanged() ? 'Setup saved for the next run' : 'Task setup saved');
  });
}

// ---------- Status ----------

// Long phases keep a visible clock so a slow model does not read as a hang
function elapsed(since) {
  if (!since) return '';
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - since));
  return `<span class="muted">${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}</span>`;
}

function renderStatus() {
  const run = S.run;
  const el = $('status');
  if (!run) { el.innerHTML = ''; return; }
  const live = run.criteria.filter((c) => c.status === 'active');
  const fine = live.filter((c) => c.level === 'fine').length;
  const rated = run.samples.filter((s) => s.usable).length;
  const summary = decisionMode()
    ? `<span><b>${rated}</b> ${rated === 1 ? 'decision' : 'decisions'} rated</span>`
    : `<span><b>${live.length - fine}</b> coarse, <b>${fine}</b> fine criteria</span>`;
  const where = decisionMode() ? `batch <b>${run.round}</b>` : `round <b>${run.round}</b>`;
  const parts = [`<span>Run <b>#${run.number}</b>, ${where}</span>`, summary];
  const p = run.progress || {};
  if (p.label) {
    const share = p.total ? (100 * p.done) / p.total : 0;
    parts.push(`<span>${esc(p.label)} ${p.total > 1 ? `${p.done}/${p.total}` : ''}</span><div class="meter"><span style="width:${share}%"></span></div>${elapsed(p.since)}`);
  } else if (run.phase === 'grading') {
    const drafted = currentDrafted();
    parts.push(`<span><b>${drafted.filter((s) => s.verdict !== null).length}</b> of ${drafted.length} graded</span>`);
  }
  if (!decisionMode() && (run.round > 1 || run.criteria.length)) {
    const r = setting('stable_rounds');
    parts.push(
      `<span title="Hard nos no coarse criterion explains"><b>${run.unexplained.length}</b> hard nos open</span>`,
      `<span title="Soft nos no criterion explains"><b>${run.nitpicks.length}</b> nitpicks open</span>`,
      `<span title="Rounds each level has gone without a change">coarse <b>${Math.min(run.stable, r)}</b>/${r}, fine <b>${Math.min(run.stable_fine, r)}</b>/${r}</span>`,
    );
  }
  if (run.phase === 'converged' && !decisionMode()) {
    const capped = run.events.some((e) => e.kind === 'max_rounds' && e.round === run.round);
    parts.push(`<span><b>${capped ? 'Round limit' : 'Converged'}</b></span>`);
  }
  el.innerHTML = parts.join('<span class="sep"></span>');
}

// ---------- Views ----------

function currentDrafted() {
  const run = S.run;
  return run ? run.samples.filter((s) => s.round === run.round && s.ready) : [];
}

function keepDecisionSelected(sampleId) {
  if (!sampleId) return;
  const selected = currentDrafted().findIndex((sample) => sample.id === sampleId);
  if (selected !== -1) index = selected;
}

function decisionFacts(facts) {
  return facts.length ? `<dl class="decision-facts">${facts.map(({ label, value }) => `
    <div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>
  `).join('')}</dl>` : '';
}

function decisionOptions(options) {
  if (!options.length) return '';
  return `<table class="decision-options" aria-label="Options">
    <thead><tr><td></td>${options.map((option) => `<th scope="col">${esc(option.label)}</th>`).join('')}</tr></thead>
    <tbody>${options[0].facts.map(({ label }, i) => `<tr>
      <th scope="row">${esc(label)}</th>
      ${options.map((option) => `<td>${esc(option.facts[i]?.value ?? '—')}</td>`).join('')}
    </tr>`).join('')}</tbody>
  </table>`;
}

function compactDecision(sample, cls) {
  const { title, facts, options, unknown, action, detail } = sample.scenario;
  return `<div class="decision-card decision-compact ${cls}">
    <section class="decision-situation">
      <h2>${esc(title)}</h2>
      ${decisionFacts(facts)}
      ${decisionOptions(options)}
      ${unknown ? `<p class="decision-unknown"><strong>Unknown</strong> ${esc(unknown)}</p>` : ''}
    </section>
    <section class="decision-proposal">
      <h3>Proposed decision</h3>
      <p class="decision-action">${esc(action)}</p>
      ${detail ? `<details class="decision-detail" data-sample="${esc(sample.id)}">
        <summary>Action details</summary>
        <p>${esc(detail)}</p>
      </details>` : ''}
    </section>
  </div>`;
}

function sampleView(sample, cls = '') {
  if (decisionMode()) {
    if (sample.scenario?.title && sample.scenario?.action) return compactDecision(sample, cls);
    return `<div class="decision-card ${cls}">
      <section class="decision-situation">
        <h3>Situation</h3>
        <p>${esc(sample.situation)}</p>
      </section>
      <section class="decision-proposal">
        <h3>Proposed decision</h3>
        <p>${esc(sample.decision)}</p>
      </section>
    </div>`;
  }
  if (S.run.output_format === 'svg') {
    return `<div class="tile ${cls}"><img src="${svgUrl(sample.text)}" alt="Draft ${esc(sample.id)}" draggable="false"></div>`;
  }
  return `<div class="text-card ${cls}">${esc(sample.text)}</div>`;
}

function render() {
  renderBar();
  renderStatus();
  const run = S.run;
  const prompt = $('prompt');
  if (run && !prompt.value && document.activeElement !== prompt) { prompt.value = run.prompt; prompt.grow(); renderBar(); }
  if (!run) { gradeKey = null; return renderIntro(); }
  if (!['drafting', 'grading'].includes(run.phase)) gradeKey = null;
  const views = { ended: renderResult, drafting: currentDrafted().length ? renderGrade : renderDrafting, grading: renderGrade, updating: renderUpdating, finishing: renderFinishing, converged: renderResult, stopped: renderStopped, error: renderStopped };
  (views[run.phase] || renderIntro)();
}

function renderIntro() {
  if (decisionMode()) {
    $('view').innerHTML = `
      <section class="screen intro">
        <p>Give the agent a task, such as ordering lunch. Use Task setup to choose its scope, data sources, and available actions.</p>
        <ol>
          <li>Review a hypothetical situation and the agent's proposed decision.</li>
          <li>Rate how strongly you agree or disagree with each decision. New decisions keep coming after each batch.</li>
          <li>Press I'm done at any point to get a decision policy inferred from the decisions you rated.</li>
        </ol>
      </section>`;
    return;
  }
  $('view').innerHTML = `
    <section class="screen intro">
      <p>Write a prompt and press run. Each round drafts a batch of outputs, and you only accept or reject them.</p>
      <ol>
        <li>The model drafts outputs under the current must and must-not criteria.</li>
        <li>You grade every draft, nothing else.</li>
        <li>It proposes new criteria, judges every graded draft against them, keeps those that agree with your verdicts and drops those that stop agreeing.</li>
        <li>It stops once every criterion agrees with you above the threshold in settings.</li>
      </ol>
    </section>`;
}

// I'm done stops a Decision Loop at any point and infers its policy from the ratings so far
function doneButton() {
  return `<button type="button" class="btn ghost decision-done" id="im-done">I'm done</button>`;
}

let finishRequested = false;
function wireDone() {
  $('im-done')?.addEventListener('click', finishDecisions);
}

async function finishDecisions() {
  if (finishRequested || modeChanging || !S.run || ['finishing', 'ended'].includes(S.run.phase)) return;
  finishRequested = true;
  const { created_at } = S.run;
  const button = $('im-done');
  if (button) button.disabled = true;
  try {
    // A rating still on its way must count, so it lands before the loop stops
    const ratings = await Promise.allSettled([...gradesInFlight]);
    if (ratings.some((result) => result.status === 'rejected')) {
      // Its verdict shows on screen but never saved, so the person checks it before finishing
      toast('A rating did not save. Check your ratings, then press I\'m done again.', true);
      return;
    }
    if (!decisionMode() || modeChanging || S.run?.created_at !== created_at) return;
    await act('/api/end', { outcome: 'converged', note: '' });
  } finally {
    finishRequested = false;
    if ($('im-done')) $('im-done').disabled = false;
  }
}

function renderDrafting() {
  if (decisionMode()) {
    const p = S.run.progress || {};
    const rated = S.run.samples.some((s) => s.usable);
    const title = p.label === 'Preparing starter criteria' ? 'Preparing the first decisions' : rated ? 'Generating new decisions' : 'Generating hypothetical decisions';
    $('view').innerHTML = `
      <section class="screen box working" aria-live="polite">
        <div class="spinner"></div>
        <span class="box-title">${title}</span>
        <span class="muted small">${rated ? 'Your ratings so far are saved. Press I\'m done to stop here.' : 'The first batch is on its way.'}</span>
        <div class="decision-policy-actions">${doneButton()}</div>
      </section>`;
    wireDone();
    return;
  }
  const tiles = currentDrafted().map((s) => sampleView(s));
  while (tiles.length < setting('num_samples')) tiles.push('<div class="slot pending"></div>');
  $('view').innerHTML = `<section class="screen"><div class="grid">${tiles.join('')}</div></section>`;
}

function renderGrade() {
  const run = S.run;
  const drafted = currentDrafted();
  if (gradingRound !== run.round) {
    gradingRound = run.round;
    index = Math.max(0, drafted.findIndex((s) => s.verdict === null));
  }
  index = Math.min(index, drafted.length - 1);
  const sample = drafted[index];
  const decision = decisionMode();
  const scope = decision && run.decision_context?.scope;
  const total = (decision && run.progress?.total) || setting('num_samples');
  const pending = run.phase === 'drafting' ? Math.max(0, total - drafted.length) : 0;
  const done = run.phase === 'grading' && drafted.every((s) => s.verdict !== null);
  // Polling re-renders while drafts stream in, so skip when nothing on the card changed
  const key = JSON.stringify([run.round, run.phase, index, pending, drafted.map((s) => [s.id, s.verdict, s.hard, s.pinned])]);
  if (key === gradeKey && document.querySelector('.grade')) return;
  gradeKey = key;
  const disclosure = $('stage')?.querySelector('.decision-detail');
  const sameDetail = disclosure?.dataset.sample === sample.id;
  const detailOpen = sameDetail && disclosure.open;
  const detailFocused = sameDetail && document.activeElement === disclosure.querySelector('summary');
  const dots = drafted.map((s, i) => {
    const cls = s.verdict === true ? ' yes' : s.verdict === false ? ' no' : '';
    return `<button class="dot${cls}${s.hard ? ' hard' : ''}${i === index ? ' current' : ''}" data-i="${i}" aria-label="${decision ? 'Decision' : 'Draft'} ${i + 1}" ${i === index ? 'aria-current="true"' : ''}></button>`;
  }).join('') + '<span class="dot pending"></span>'.repeat(pending);
  const allRated = drafted.every((s) => s.verdict !== null);
  const waiting = pending && allRated ? `<span class="muted small">${pending} still ${decision ? 'generating' : 'drafting'}</span>` : '';
  const next = done ? '<span class="muted small" role="status">Batch rated. Starting the next one…</span>' : waiting;
  const foot = decision ? `${next}${doneButton()}` : done ? `<button class="btn primary" id="submit">Update criteria <span class="kbd">&#9166;</span></button>` : waiting;
  const stamp = decision || sample.verdict === null ? '' : `<span class="stamp ${sample.verdict ? 'yes' : 'no'}${sample.hard ? ' hard' : ''}">${verdictLabel(sample)}</span>`;
  const pin = `<button class="pin-toggle${sample.pinned ? ' on' : ''}" id="pin" title="${sample.pinned ? 'Pinned: its verdict never expires. Click to unpin' : 'Pin: keep its verdict for the whole run'}" ${sample.verdict === null ? 'disabled' : ''}>${icon('pin')}</button>`;
  const now = verdictKey(sample);
  const verdictButton = (v) => `<button class="btn verdict ${v.key}${v.key === now ? ' active' : ''}" data-grade="${v.key}" aria-pressed="${v.key === now}">${v.label} <span class="kbd" aria-hidden="true">${v.keys}</span></button>`;
  const buttons = VERDICTS.map(verdictButton).join('');
  const side = `
    <button class="side-btn back" id="prev" title="Back to the previous ${decision ? 'scenario' : 'draft'} (Backspace)" aria-label="Back" ${index === 0 ? 'disabled' : ''}>${icon('back')}</button>
    ${decision ? '' : `<button class="side-btn done" id="done" title="Done: end the run" aria-label="Done, end the run">${icon('flag')}</button>`}`;

  $('view').innerHTML = `
    <section class="screen grade${decision ? ' decision-grade' : ''}">
      <div class="grade-top">
        <div class="grade-meta">${decision
          ? `<span>Batch <b>${run.round}</b> · Decision <b>${index + 1} of ${drafted.length + pending}</b></span>${scope ? `<span class="decision-scope">${esc(TASK_SCOPES[scope])}</span>` : ''}`
          : `<span>Round <b>${run.round}</b></span><span>${index + 1} / ${drafted.length}</span>`}</div>
        <div class="dots">${dots}</div>
      </div>
      <div class="stage" id="stage">
        ${sampleView(sample, 'card enter')}
        ${stamp}
        ${pin}
      </div>
      ${decision ? '<p id="decision-grade-label" class="muted small">How much do you agree with this decision?</p>' : ''}
      <div class="grade-actions"><span></span><div class="choice six" ${decision ? 'role="group" aria-labelledby="decision-grade-label"' : ''}>${buttons}</div><div class="side">${side}</div></div>
      <div class="grade-foot${decision ? ' decision-foot' : ''}">${foot}</div>
    </section>`;

  $('view').querySelectorAll('[data-grade]').forEach((b) => b.addEventListener('click', () => {
    const v = VERDICTS.find((x) => x.key === b.dataset.grade);
    choose(v.verdict, v.hard);
  }));
  $('pin').addEventListener('click', () => togglePin(sample));
  $('view').querySelectorAll('.dot').forEach((d) => d.addEventListener('click', () => jump(Number(d.dataset.i))));
  $('prev').addEventListener('click', () => jump(index - 1));
  $('done')?.addEventListener('click', openEnd);
  $('submit')?.addEventListener('click', submit);
  wireDone();
  swipe($('stage'));
  const newDisclosure = $('stage').querySelector('.decision-detail');
  if (newDisclosure && detailOpen) newDisclosure.open = true;
  if (newDisclosure && detailFocused) newDisclosure.querySelector('summary').focus({ preventScroll: true });
}

function leave(direction, then) {
  const card = document.querySelector('.card');
  if (!card) return then();
  leaving = true;
  const { created_at, round } = S.run;
  card.classList.remove('enter');
  card.classList.add(`out-${direction}`);
  setTimeout(() => {
    if (S.run?.created_at !== created_at || S.run.round !== round) return;
    leaving = false;
    then();
  }, 200);
}

async function togglePin(sample) {
  if (await act('/api/pin', { sample_id: sample.id, pinned: !sample.pinned })) {
    toast(sample.pinned ? `${sample.id} unpinned` : `${sample.id} pinned for the whole run`);
  }
}

async function choose(accepted, hard = false) {
  if (modeChanging || leaving || !S.run || !['drafting', 'grading'].includes(S.run.phase)) return;
  const { created_at, round } = S.run;
  const drafted = currentDrafted();
  const sample = drafted[index];
  sample.verdict = accepted;
  sample.hard = hard;
  leave(accepted ? 'right' : 'left', () => {
    if (decisionMode()) keepDecisionSelected(sample.id);
    const available = decisionMode() ? currentDrafted() : drafted;
    const next = available.findIndex((s, i) => i > index && s.verdict === null);
    const wrap = available.findIndex((s) => s.id !== sample.id && s.verdict === null);
    index = next !== -1 ? next : wrap !== -1 ? wrap : index;
    render();
  });
  beginAction();
  let failed = false;
  const request = api('/api/grade', { sample_id: sample.id, verdict: accepted, hard });
  gradesInFlight.add(request);
  try {
    const state = await request;
    if (S.run?.created_at !== created_at || S.run.round !== round) return;
    // The last rating of a Decision batch starts the next one, which apply() follows
    if (state.run?.created_at !== created_at || state.run.round !== round) {
      apply(state);
      return;
    }
    const selected = decisionMode() && !leaving ? currentDrafted()[index]?.id : undefined;
    S = { ...state, mode: state.mode || S.mode };
    keepDecisionSelected(selected);
    if (!leaving) render();
    schedulePoll();
  } catch (error) {
    toast(error.message, true);
    failed = true;
  } finally {
    gradesInFlight.delete(request);
    endAction();
    // The optimistic verdict did not save, so the server's state replaces it
    if (failed) poll();
  }
}

function jump(target) {
  const drafted = currentDrafted();
  if (leaving || target < 0 || target >= drafted.length || target === index) return;
  leave('back', () => {
    index = target;
    if (decisionMode()) keepDecisionSelected(drafted[target].id);
    render();
  });
}

function submit() {
  // A Decision batch advances by itself, so Enter has nothing to submit there
  if (decisionMode()) return;
  if (S.run.phase === 'grading' && currentDrafted().every((s) => s.verdict !== null)) act('/api/submit', {});
}

function swipe(stage) {
  let start = null;
  stage.addEventListener('pointerdown', (e) => {
    start = e.target instanceof Element && e.target.closest('.decision-detail') ? null : e.clientX;
  });
  stage.addEventListener('pointerup', (e) => {
    if (start === null) return;
    const dx = e.clientX - start;
    start = null;
    // A long swipe is a hard verdict
    if (Math.abs(dx) > 60) choose(dx > 0, Math.abs(dx) > Math.min(220, stage.clientWidth * 0.45));
  });
  stage.addEventListener('pointercancel', () => { start = null; });
}

function renderUpdating() {
  const p = S.run.progress || {};
  const share = p.total ? (100 * p.done) / p.total : 0;
  $('view').innerHTML = `
    <section class="screen box working">
      <div class="spinner"></div>
      <span class="box-title">${esc(p.label || 'Updating criteria')}</span>
      <span class="muted small">${p.label === 'Judging' ? `${p.done} of ${p.total} judge calls` : 'Reading your verdicts'}</span>
      <div class="meter"><span style="width:${share}%"></span></div>
    </section>`;
}

function renderStopped() {
  const run = S.run;
  const decision = decisionMode();
  const finishing = decision && run.resume_phase === 'finishing';
  const generation = decision ? 'generating decisions' : 'drafting';
  const updating = decision ? 'between batches' : 'updating criteria';
  const what = finishing ? 'building your decision policy' : run.resume_phase === 'updating' ? updating : run.resume_phase === 'drafting' ? generation : 'grading';
  const retry = finishing ? 'Press I\'m done to try again' : 'Press run to retry';
  const banner = run.phase === 'error'
    ? `<div class="banner error">${esc((run.error || 'Something failed').replace(/\.+$/, ''))}. ${retry}.</div>`
    : `<div class="banner">Stopped while ${what}. ${finishing ? 'Press I\'m done to finish.' : 'Press run to resume.'}</div>`;
  const tiles = currentDrafted().map((s) => sampleView(s));
  const done = decision ? `<div class="decision-policy-actions">${doneButton()}</div>` : '';
  $('view').innerHTML = `<section class="screen">${banner}${done}<div class="grid${decision ? ' decision-compact-grid' : ''}">${tiles.join('')}</div></section>`;
  wireDone();
}

function renderFinishing() {
  const p = S.run.progress || {};
  const share = p.total ? (100 * p.done) / p.total : 0;
  const rated = S.run.samples.filter((s) => s.usable).length;
  $('view').innerHTML = `
    <section class="screen box working" aria-live="polite">
      <div class="spinner"></div>
      <span class="box-title">Building your decision policy</span>
      <span class="muted small">${esc(p.label || 'Reading your ratings')} · from ${rated} rated ${rated === 1 ? 'decision' : 'decisions'}</span>
      <div class="meter"><span style="width:${share}%"></span></div>
    </section>`;
}

function latest(c) {
  return c.history.length ? c.history[c.history.length - 1] : null;
}

function kindLabel(c) {
  const kind = c.kind === 'must' ? 'must' : 'must not';
  if (decisionMode()) return c.kind === 'must' ? 'Must' : 'Must not';
  return `${c.level === 'fine' ? 'Fine' : 'Coarse'} ${kind}`;
}

function counts(c) {
  const h = latest(c);
  return h ? `explains ${h.explains}/${h.negatives} rejected, breaks ${h.violations}/${h.positives} accepted` : '';
}

function criterionRows(criteria) {
  return criteria.map((c) => `
    <div class="row">
      <span class="chip ${c.kind}">${kindLabel(c)}</span>
      <div class="row-body">
        <span>${esc(c.text)}</span>
        <span class="muted small">${c.source === 'user' ? 'from your note' : counts(c)}</span>
      </div>
      <div class="row-pct">r${c.added_round}</div>
    </div>`).join('');
}

function renderResult() {
  if (decisionMode()) return renderDecisionResult();
  const run = S.run;
  const active = run.criteria.filter((c) => c.status === 'active').sort((a, b) => (a.added_round || 0) - (b.added_round || 0));
  const capped = run.events.some((e) => e.kind === 'max_rounds' && e.round === run.round);
  const ended = run.phase === 'ended';
  const last = run.samples.filter((s) => s.round === run.round && s.usable);
  const thumbs = last.map((s) => sampleView(s, s.verdict ? 'yes' : 'no')).join('');
  const title = ended ? `Run #${run.number} ended: converged` : capped ? 'Stopped at the round limit' : 'Both levels settled';
  const sub = ended
    ? (run.ending.note ? `Your note: &ldquo;${esc(run.ending.note)}&rdquo;` : 'Ended without a note.')
    : 'Press run to keep judging, Done to end the run with a note, or export it.';
  const earlier = S.past.length
    ? `<div class="section-title">Earlier runs</div><ul class="past">${S.past.map((p) => `<li><b>#${p.number}</b>, ${p.rounds} rounds, ended as not converging${p.ending && p.ending.note ? `: &ldquo;${esc(p.ending.note)}&rdquo;` : ''}</li>`).join('')}</ul>`
    : '';
  $('view').innerHTML = `
    <section class="screen">
      <div class="box">
        <div class="result-head">
          <div>
            <h3>${title}</h3>
            <p class="muted small">${sub}</p>
          </div>
          <div class="score">
            <div class="score-num">${run.round}</div>
            <div class="score-label">rounds</div>
          </div>
        </div>
        <div class="rows">${active.length ? criterionRows(active) : '<p class="empty">No criterion survived.</p>'}</div>
        ${ended ? '' : '<div class="result-actions"><button class="btn verdict done" id="done">Done, end the run</button></div>'}
        ${earlier}
        <div class="section-title">Last round</div>
        <div class="thumbs">${thumbs}</div>
      </div>
    </section>`;
  $('done')?.addEventListener('click', openEnd);
}

let decisionPolicy = null;

function decisionResultKey() {
  const run = S.run;
  // A run an older version left converged keeps its policy until it is resumed
  if (decisionMode() && ['ended', 'converged'].includes(run?.phase)) return `${run.created_at}:${run.round}:${run.phase}`;
  return null;
}

async function loadDecisionPolicy(key) {
  const policy = { key, text: null, error: false };
  decisionPolicy = policy;
  try {
    const response = await fetch('/api/decision-policy', { cache: 'no-store' });
    if (!response.ok) throw new Error('Policy unavailable');
    policy.text = await response.text();
  } catch {
    policy.error = true;
  }
  if (decisionPolicy === policy && decisionResultKey() === key) renderDecisionResult();
}

function renderDecisionResult() {
  const run = S.run;
  const key = decisionResultKey();
  if (decisionPolicy?.key !== key) loadDecisionPolicy(key);
  const { text, error } = decisionPolicy;
  const rated = run.samples.filter((s) => s.usable).length;
  const legacy = run.phase === 'converged';
  const title = legacy
    ? 'Saved by an earlier version. Press run to keep rating, or I\'m done to finish.'
    : `Completed from ${rated} rated ${rated === 1 ? 'decision' : 'decisions'}`;
  const note = run.ending?.note ? `<p class="muted small">${esc(run.ending.note)}</p>` : '';
  const policy = text !== null
    ? `<pre id="policy-text" class="decision-policy-text" tabindex="0" role="region" aria-label="Decision Policy">${esc(text)}</pre>`
    : `<p class="muted small" role="status">${error ? 'Could not load the decision policy.' : 'Loading the decision policy…'}</p>`;
  const retry = error ? '<button class="btn ghost" id="retry-policy">Retry</button>' : '';
  $('view').innerHTML = `
    <section class="screen box decision-result">
      <div class="result-head">
        <div><h3>Decision Policy</h3><p class="muted small">${title}</p>${note}</div>
        <div class="score"><div class="score-num">${run.round}</div><div class="score-label">${run.round === 1 ? 'batch' : 'batches'}</div></div>
      </div>
      ${policy}
      <div class="decision-policy-actions">
        ${legacy ? doneButton() : ''}
        ${retry}
        <button class="btn" id="copy-policy" ${text === null ? 'disabled' : ''}>Copy Decision Policy</button>
        <a class="btn primary" href="/api/decision-policy?download=true" download>${icon('export')}Export Decision Policy</a>
      </div>
    </section>`;
  $('retry-policy')?.addEventListener('click', () => { loadDecisionPolicy(key); renderDecisionResult(); });
  wireDone();
  $('copy-policy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast('Decision policy copied');
    } catch {
      const preview = $('policy-text');
      const selection = window.getSelection();
      if (!preview || !selection) return toast('Could not copy the decision policy', true);
      const range = document.createRange();
      range.selectNodeContents(preview);
      preview.focus();
      selection.removeAllRanges();
      selection.addRange(range);
      toast('Clipboard unavailable. The policy text is selected.', true);
    }
  });
}

// ---------- Criteria table ----------

function setting(name) {
  const row = S.settings.find((r) => r.name === name);
  return row ? (row.value ?? row.default) : null;
}

// The table dialog has two views, remembered per browser: criteria x samples, or rounds x samples
let tableView = 'criteria';
try { tableView = localStorage.getItem('evalfinity-table-view') || 'criteria'; } catch (error) { /* storage blocked */ }

function setTableView(view) {
  tableView = view;
  try { localStorage.setItem('evalfinity-table-view', view); } catch (error) { /* storage blocked */ }
  openTable();
}

function openTable() {
  const run = S.run;
  const body = $('table-body');
  document.querySelectorAll('#table-dialog [data-view]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.view === tableView)));
  if (tableView === 'samples') {
    renderSamplesView(run, body);
  } else if (!run || !run.criteria.length) {
    const detail = decisionMode()
      ? 'Your decision policy is inferred from your ratings when you press I\'m done.'
      : run && (run.round > 1 || ['ended', 'converged'].includes(run.phase))
        ? 'Criteria appear when the loop finds a rule supported by your ratings.'
        : 'Criteria can appear after the first round is graded.';
    body.innerHTML = `<p class="empty">No criteria yet. ${detail}</p>`;
  } else {
    const order = { active: 0, pending: 1, removed: 2, dropped: 3 };
    const criteria = [...run.criteria].sort((a, b) => order[a.status] - order[b.status] || a.proposed_round - b.proposed_round);
    const samples = run.samples.filter((s) => s.usable);
    const head = samples.map((s) => {
      const cls = s.verdict ? 'yes' : 'no';
      const face = run.output_format === 'svg' ? `<div class="mini tile ${cls}"><img src="${svgUrl(s.text)}" alt=""></div>` : `<div class="mini ${cls}">${esc(s.id)}</div>`;
      const inside = insideWindow(s);
      const open = ratingsOpen();
      const title = `${s.id}, round ${s.round}, ${verdictLabel(s).toLowerCase()}${s.pinned ? ', pinned' : ''}${open ? ', click to change' : ''}${inside ? '' : ', outside the window'}`;
      const tag = s.hard ? `<span class="pin-tag ${s.verdict ? 'yes' : 'no'}">${verdictLabel(s).toLowerCase()}</span>` : `<span class="round-tag">r${s.round}</span>`;
      const pinBox = `<button type="button" class="pin-check${s.pinned ? ' on' : ''}" data-pin="${esc(s.id)}" title="${s.pinned ? 'Pinned, click to unpin' : 'Pin: keep this verdict for the whole run'}" ${open ? '' : 'disabled'}>${icon('pin')}</button>`;
      return `<th class="sample${open ? ' flip' : ''}${inside ? '' : ' stale'}${s.hard ? ' hard' : ''}" data-sample="${esc(s.id)}" title="${esc(title)}">${face}${tag}${pinBox}</th>`;
    }).join('');
    const rows = criteria.map((c) => {
      const column = run.cells[c.id] || {};
      const cells = samples.map((s) => {
        if (!(s.id in column)) return '<td class="cell u">&middot;</td>';
        if (column[s.id] === null) return '<td class="cell u" title="judge failed">?</td>';
        const v = c.kind === 'must' ? column[s.id] : !column[s.id];
        return `<td class="cell ${v ? 'y' : 'n'}">${v ? '&#10003;' : '&#10007;'}</td>`;
      }).join('');
      const starter = c.source === 'starter' && c.status === 'active' && run.phase !== 'ended';
      const life = starter ? 'starter hypothesis, tested when you finish' : c.status === 'active' ? `added r${c.added_round}, probed ${c.probes}x` : c.status === 'removed' ? `r${c.added_round} to r${c.removed_round}` : `dropped r${c.proposed_round}: ${esc(c.reason || '')}`;
      return `<tr class="${c.status === 'active' ? '' : 'retired'}">
        <td class="sticky"><span class="chip ${c.kind}">${kindLabel(c)}</span></td>
        <td class="text">${esc(c.text)}</td>
        <td><span class="chip ${c.status === 'active' ? 'active' : ''}">${c.status}</span></td>
        <td class="muted">${life}</td>
        <td class="muted">${counts(c)}</td>
        ${cells}
      </tr>`;
    }).join('');
    body.innerHTML = `
      <table class="ctable">
        <thead><tr><th class="sticky">Kind</th><th>Criterion</th><th>Status</th><th>Life</th><th>Window</th>${head}</tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="muted small" style="margin-top:0.75rem">&#10003; follows, &#10007; breaks, &middot; not judged, ? judge failed. Sample borders show your verdict. Click a sample to change its verdict, and its pin to keep that verdict for the whole run. ${decisionMode() ? 'Both No and Hard no count as disagreement with the proposed decision. Starter hypotheses only steer which decisions are generated. When you press I\'m done, every rating so far decides which criteria enter the policy.' : 'A hard no must be explained by a coarse criterion, a no by a fine one; no criterion may break a hard or pinned yes, and the drafter sees those as examples. Changes count from the next update. Window counts are from the last update.'}</p>`;
  }
  body.querySelectorAll('th.flip').forEach((th) => th.addEventListener('click', (e) => { e.stopPropagation(); verdictMenu(th); }));
  body.querySelectorAll('[data-pin]').forEach((b) => b.addEventListener('click', async (e) => {
    e.stopPropagation();
    const sample = S.run.samples.find((s) => s.id === b.dataset.pin);
    if (await act('/api/pin', { sample_id: sample.id, pinned: !sample.pinned })) openTable();
  }));
  body.querySelectorAll('[data-pick]').forEach((el) => el.addEventListener('click', (e) => { e.stopPropagation(); verdictMenu(el); }));
  $('table-title').textContent = run ? `Round ${run.round}` : 'Criteria table';
  if (!$('table-dialog').open) $('table-dialog').showModal();
}

// A Decision run counts every rating, so only Design Loop verdicts age out of a window
function insideWindow(sample) {
  return decisionMode() || sample.pinned || sample.round >= S.run.round - setting('coarse_window');
}

function ratingsOpen() {
  const run = S.run;
  return !['updating', 'finishing', 'ended'].includes(run.phase) && !(decisionMode() && run.ending?.outcome);
}

function renderSamplesView(run, body) {
  const shown = run ? run.samples.filter((s) => s.ready) : [];
  if (!shown.length) {
    body.innerHTML = '<p class="empty">No samples yet.</p>';
    return;
  }
  const open = ratingsOpen();
  const rounds = [...new Set(shown.map((s) => s.round))].sort((a, b) => a - b);
  const rows = rounds.map((r) => {
    const own = shown.filter((s) => s.round === r);
    const count = (key) => own.filter((s) => verdictKey(s) === key).length;
    const tally = VERDICTS.map((v) => `<span class="tally ${v.key}" title="${v.label}">${count(v.key)}</span>`).join('');
    const tiles = own.map((s) => {
      const key = verdictKey(s) || 'none';
      const inside = insideWindow(s);
      const snippet = (decisionMode() ? (s.scenario?.action ?? s.decision) : s.text) || '';
      const face = run.output_format === 'svg' ? `<img src="${svgUrl(s.text)}" alt="">` : `<span class="snippet">${esc(snippet.slice(0, 160))}</span>`;
      const title = `${s.id}, round ${s.round}, ${verdictLabel(s).toLowerCase() || 'not graded'}${s.pinned ? ', pinned' : ''}${s.probe ? `, probe of ${s.probe}` : ''}${open ? ', click to change' : ''}`;
      const pinBox = `<button type="button" class="pin-check tile-pin${s.pinned ? ' on' : ''}" data-pin="${esc(s.id)}" title="${s.pinned ? 'Pinned, click to unpin' : 'Pin: keep this verdict for the whole run'}" ${open && s.verdict !== null ? '' : 'disabled'}>${icon('pin')}</button>`;
      return `<div class="evo-tile v-${key}${inside ? '' : ' stale'}${open && s.verdict !== null ? ' flip' : ''}" ${open && s.verdict !== null ? `data-pick data-sample="${esc(s.id)}"` : ''} title="${esc(title)}">${face}${pinBox}</div>`;
    }).join('');
    return `<div class="evo-row"><div class="evo-label"><b>r${r}</b><div class="tallies">${tally}</div></div><div class="evo-tiles">${tiles}</div></div>`;
  }).join('');
  const columns = Math.max(...rounds.map((r) => shown.filter((s) => s.round === r).length));
  body.innerHTML = `<div class="evo" style="--columns:${columns}">${rows}</div>`;
}

function closeMenu() {
  document.querySelectorAll('.verdict-menu').forEach((m) => m.remove());
}

// A small menu at the clicked sample; outside the window only the hard verdicts apply
function verdictMenu(th) {
  closeMenu();
  const run = S.run;
  const sample = run.samples.find((s) => s.id === th.dataset.sample);
  if (!sample) return;
  const inside = insideWindow(sample);
  const now = verdictKey(sample);
  const menu = document.createElement('div');
  menu.className = 'verdict-menu';
  menu.innerHTML = VERDICTS.map((v) => {
    return `<button type="button" class="${v.key}${v.key === now ? ' active' : ''}" data-key="${v.key}" ${inside ? '' : 'disabled title="Outside the window; pin it first to bring it back"'}>${v.label}</button>`;
  }).join('');
  const box = th.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(box.left, window.innerWidth - 240))}px`;
  menu.style.top = `${box.bottom + 4}px`;
  $('table-dialog').appendChild(menu);
  menu.querySelectorAll('button').forEach((b) => b.addEventListener('click', async (e) => {
    e.stopPropagation();
    const v = VERDICTS.find((x) => x.key === b.dataset.key);
    closeMenu();
    if (v.key === now) return;
    if (await act('/api/grade', { sample_id: sample.id, verdict: v.verdict, hard: v.hard })) {
      openTable();
      toast(`${sample.id} is now ${v.label.toLowerCase()}`);
    }
  }));
}

document.addEventListener('click', closeMenu);

// ---------- End run ----------

// Design Loop only: a Decision Loop ends with I'm done, which needs no note
function openEnd() {
  if (modeChanging || decisionMode() || !S.run || S.run.phase === 'ended') return;
  $('end-status').textContent = '';
  $('end-submit').disabled = false;
  syncEnd();
  $('end-dialog').showModal();
  $('end-note').focus();
}

function syncEnd() {
  const outcome = new FormData($('end-form')).get('outcome');
  $('end-submit').textContent = outcome === 'diverged' ? `End and start run #${S.run.number + 1}` : 'End run';
}

function setupEnd() {
  $('end-form').addEventListener('change', syncEnd);
  $('end-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const outcome = new FormData($('end-form')).get('outcome');
    const note = $('end-note').value;
    $('end-submit').disabled = true;
    $('end-status').textContent = note.trim() ? 'Turning your note into criteria...' : 'Ending...';
    if (await act('/api/end', { outcome, note })) {
      $('end-dialog').close();
      $('end-note').value = '';
      toast(outcome === 'diverged' ? `Run #${S.run.number} started` : 'Run ended');
    } else {
      $('end-submit').disabled = false;
      $('end-status').textContent = '';
    }
  });
}

// ---------- Settings ----------

let models = null;
// A Decision run counts every rating and never stops by itself, so windows and stopping rules
// apply only to Design Loop
const DESIGN_ONLY_SETTINGS = new Set(['output_format', 'sample_view', 'filter_extra', 'probe', 'fine_window', 'yes_window', 'fine_support', 'coarse_window', 'stable_rounds', 'max_rounds']);
const DECISION_SETTING_COPY = {
  draft_temperature: { label: 'Scenario temperature', help: 'Default sampling temperature for scenario generation.' },
  judge_temperature: { label: 'Criteria temperature', help: 'Default sampling temperature for criteria inference and evaluation.' },
  draft_max_tokens: { label: 'Max output tokens', help: 'Token limit for the model when generating scenarios.' },
  num_samples: { label: 'Decisions per batch', help: 'Rating every decision in a batch starts generating the next batch.' },
  num_new_criteria: { label: 'New criteria when done', help: 'Most criteria proposed from your ratings when you press I\'m done.' },
  coarse_support: { label: 'Minimum disagreements', help: 'No or Hard no ratings a criterion must explain to enter the policy.' },
  min_positives: { label: 'Minimum agreements', help: 'Yes or Hard yes ratings needed before the policy can include criteria.' },
  tolerance: { help: 'Share of Yes ratings a policy criterion may contradict; Hard yes and pinned ratings allow none.' },
};

// Every provider's models, fetched once per page and offered as a searchable list
async function loadModels() {
  if (models) return models;
  try {
    models = await api('/api/models');
  } catch (error) {
    models = [];
  }
  return models;
}

function modelInput(row, name, value) {
  const failed = (models || []).some((m) => m.error);
  const note = failed ? '<small class="error-text">Could not list the provider\'s models</small>' : '';
  const menuId = `${name}-menu`;
  return `<div class="combo">
    <input id="${name}" name="${row.name}" type="text" role="combobox" aria-expanded="false" aria-controls="${menuId}" aria-autocomplete="list" autocomplete="off" spellcheck="false" value="${esc(value)}" placeholder="${esc(row.default)}">
    <ul class="combo-menu" id="${menuId}" role="listbox" aria-label="Available models" hidden></ul>
  </div>${note}`;
}

const COMBO_LIMIT = 200;

// A searchable model list: every word typed must appear in the id, and focus alone lists everything
function setupModelCombo(input) {
  const menu = $(input.getAttribute('aria-controls'));
  const ids = (models || []).filter((m) => m.id);
  let shown = [];
  let active = -1;
  let typed = false;

  const close = () => {
    menu.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    active = -1;
  };
  const pick = (id) => {
    input.value = id;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    typed = false;
    close();
  };
  const highlight = (i) => {
    active = i;
    const rows = menu.querySelectorAll('[role="option"]');
    rows.forEach((li, j) => {
      li.classList.toggle('active', j === i);
      li.setAttribute('aria-selected', String(j === i));
    });
    const li = rows[i];
    if (li) {
      input.setAttribute('aria-activedescendant', li.id);
      li.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  };
  const open = () => {
    const words = typed ? input.value.toLowerCase().split(/\s+/).filter(Boolean) : [];
    const current = input.value || input.placeholder;
    shown = ids.filter((m) => words.every((w) => m.id.toLowerCase().includes(w)));
    // Before any typing, the model in use leads the list
    if (!typed) shown.sort((a, b) => (b.id === current) - (a.id === current));
    const rows = shown.slice(0, COMBO_LIMIT).map((m, i) => {
      const tag = m.image === false ? '<span class="combo-tag">text only</span>' : '';
      const mark = m.id === current ? ' current' : '';
      return `<li id="${menu.id}-${i}" role="option" data-id="${esc(m.id)}" class="${mark}"><span class="combo-id">${esc(m.id)}</span>${tag}</li>`;
    });
    const more = shown.length > COMBO_LIMIT ? `<li class="combo-more">${shown.length - COMBO_LIMIT} more, type to narrow</li>` : '';
    const empty = ids.length ? 'No model matches' : 'The provider listed no models';
    menu.innerHTML = rows.join('') + more || `<li class="combo-more">${empty}</li>`;
    menu.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    const at = shown.slice(0, COMBO_LIMIT).findIndex((m) => m.id === current);
    highlight(typed ? (shown.length ? 0 : -1) : at);
  };

  input.addEventListener('focus', () => { typed = false; open(); });
  input.addEventListener('click', () => { if (menu.hidden) open(); });
  input.addEventListener('input', (e) => { if (e.isTrusted) { typed = true; open(); } });
  input.addEventListener('blur', close);
  menu.addEventListener('mousedown', (e) => {
    e.preventDefault();
    const li = e.target.closest('li[data-id]');
    if (li) pick(li.dataset.id);
  });
  input.addEventListener('keydown', (e) => {
    const count = Math.min(shown.length, COMBO_LIMIT);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (menu.hidden) { open(); return; }
      if (count) highlight((active + (e.key === 'ArrowDown' ? 1 : count - 1)) % count);
    } else if (e.key === 'Enter' && !menu.hidden) {
      e.preventDefault();
      if (active >= 0) pick(shown[active].id); else close();
    } else if (e.key === 'Escape' && !menu.hidden) {
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  });
}

function fieldInput(row) {
  const name = `f-${row.name}`;
  const value = row.value ?? '';
  if (row.name === 'model' || (row.decision_role && row.name.endsWith('_model'))) return modelInput(row, name, value);
  if (row.type === 'bool' || row.options.length) {
    const options = row.type === 'bool' ? ['true', 'false'] : row.options;
    const opts = options.map((o) => `<option value="${o}" ${String(value) === o ? 'selected' : ''}>${o}</option>`).join('');
    return `<select id="${name}" name="${row.name}"><option value="">default (${esc(row.default)})</option>${opts}</select>`;
  }
  const type = row.type === 'str' ? 'text' : 'number';
  const step = row.type === 'int' ? '1' : 'any';
  const bounds = `${row.low !== null ? `min="${row.low}"` : ''} ${row.high !== null ? `max="${row.high}"` : ''}`;
  return `<input id="${name}" name="${row.name}" type="${type}" step="${step}" ${bounds} value="${esc(value)}" placeholder="${esc(row.default)}">`;
}

async function openSettings() {
  const epoch = modeEpoch;
  const mode = S.mode;
  await loadModels();
  if (modeChanging || epoch !== modeEpoch || mode !== S.mode) return;
  const decision = decisionMode();
  const visible = S.settings.filter((row) => decision ? !DESIGN_ONLY_SETTINGS.has(row.name) : !row.decision_role);
  const groups = {};
  visible.forEach((row) => {
    const group = decision && row.group === 'Model' ? 'Shared model defaults' : row.group;
    const field = decision ? { ...row, ...DECISION_SETTING_COPY[row.name] } : row;
    (groups[group] = groups[group] || []).push(field);
  });
  const sections = Object.entries(groups);
  if (decision) {
    const modelGroup = (rows) => rows[0].group === 'Model' || Boolean(rows[0].decision_role);
    sections.sort((a, b) => Number(modelGroup(b[1])) - Number(modelGroup(a[1])));
  }
  $('settings-body').innerHTML = sections.map(([group, rows]) => `
    <div class="settings-group">
      <h4>${esc(group)}</h4>
      ${rows.map((row) => `
        <div class="field${row.value !== null ? ' set' : ''}">
          <label for="f-${row.name}">${esc(row.label)}</label>
          ${fieldInput(row)}
          <small>${esc(row.help)}</small>
        </div>`).join('')}
    </div>`).join('');
  $('settings-body').querySelectorAll('input, select').forEach((el) => el.addEventListener('input', () => {
    el.closest('.field').classList.toggle('set', el.value !== '');
  }));
  $('settings-body').querySelectorAll('[role="combobox"]').forEach(setupModelCombo);
  $('settings-dialog').showModal();
}

function setupSettings() {
  $('settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const values = {};
    $('settings-body').querySelectorAll('input, select').forEach((el) => { values[el.name] = el.value === '' ? null : el.value; });
    if (await act('/api/settings', { values }, 'PUT')) {
      $('settings-dialog').close();
      toast('Settings saved');
    }
  });
  $('settings-reset').addEventListener('click', async () => {
    if (await act('/api/settings/reset', {})) { openSettings(); toast('All settings back to default'); }
  });
}

// ---------- Keys ----------

document.addEventListener('keydown', (e) => {
  if (modeChanging || !S.run || !['drafting', 'grading'].includes(S.run.phase) || e.metaKey || e.ctrlKey || e.altKey) return;
  const focusedControl = e.target instanceof Element &&
    e.target.closest('textarea, input, select, .site-nav, [data-mode], #task-setup, .decision-detail');
  if (document.querySelector('dialog[open]') || focusedControl) return;
  const key = e.key.toLowerCase();
  if (key === 'enter' && e.target instanceof HTMLButtonElement) return;
  if (key === 'arrowright' || key === 'y') { e.preventDefault(); choose(true, e.shiftKey); }
  else if (key === 'arrowleft' || key === 'n') { e.preventDefault(); choose(false, e.shiftKey); }
  else if (['1', '2', '3', '4'].includes(key)) { e.preventDefault(); const v = VERDICTS[Number(key) - 1]; choose(v.verdict, v.hard); }
  else if (key === 'p') { e.preventDefault(); const s = currentDrafted()[index]; if (s && s.verdict !== null) togglePin(s); }
  else if (key === 'backspace' || key === 'arrowup') { e.preventDefault(); jump(index - 1); }
  else if (key === 'enter') { e.preventDefault(); submit(); }
});

document.querySelectorAll('#table-dialog [data-view]').forEach((b) => b.addEventListener('click', () => setTableView(b.dataset.view)));
setupNavigation();
setupBar();
setupTaskContext();
setupSettings();
setupEnd();
poll();
