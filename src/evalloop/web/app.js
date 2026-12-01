// EvalLoop page: polls the run state, grades drafts card by card, and renders the popups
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

let S = { run: null, busy: false, settings: [], past: [] };
let index = 0;
let gradingRound = null;
let gradeKey = null;
let leaving = false;
let pollTimer = null;
const rendering = new Set();

// ---------- Server ----------

async function api(path, body, method) {
  const options = { method: method || (body === undefined ? 'GET' : 'POST'), headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  for (let attempt = 0; ; attempt++) {
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (response.ok) return data;
    if (response.status !== 409 || !data.retry || attempt === 5) {
      throw new Error(data.detail || `${response.status} ${response.statusText}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 100 * (attempt + 1) + Math.random() * 200));
  }
}

async function act(path, body, method) {
  try {
    apply(await api(path, body, method));
    return true;
  } catch (error) {
    toast(error.message, true);
    return false;
  }
}

function apply(state) {
  const changedRun = state.run?.created_at !== S.run?.created_at;
  if (changedRun || state.run?.round !== S.run?.round) {
    gradingRound = null;
    gradeKey = null;
    leaving = false;
  }
  if (changedRun) rendering.clear();
  S = state;
  render();
  rasterizeMissing();
  clearTimeout(pollTimer);
  const phase = S.run && S.run.phase;
  if (S.busy || phase === 'drafting' || phase === 'updating') pollTimer = setTimeout(poll, 1400);
}

async function poll() {
  try {
    apply(await api('/api/state'));
  } catch (error) {
    pollTimer = setTimeout(poll, 2000);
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
  if (!run || run.output_format !== 'svg') return;
  run.samples.filter((s) => !s.error && s.text && !s.has_render).forEach(async (s) => {
    const key = `${run.created_at}:${s.id}`;
    if (rendering.has(key)) return;
    rendering.add(key);
    try {
      const data = await rasterize(s.text);
      if (S.run?.created_at !== run.created_at) return;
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

function setupBar() {
  ['run', 'restart', 'stop', 'table', 'settings', 'export'].forEach((id) => { $(id).innerHTML = icon(id); });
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

function run() {
  const text = promptText();
  const current = S.run;
  if (!text || $('run').disabled) return;
  if (current && current.prompt !== text && !confirm('Start a new run with this prompt? The current run is discarded unless exported.')) return;
  act('/api/run', { prompt: text });
}

function canRun() {
  const text = promptText();
  if (!text || S.busy) return false;
  const current = S.run;
  if (!current || current.prompt !== text) return true;
  return ['stopped', 'error', 'converged'].includes(current.phase);
}

function renderBar() {
  $('run').disabled = !canRun();
  $('stop').disabled = !S.busy;
  $('restart').disabled = !S.run;
  $('export').disabled = !S.run;
  const current = S.run;
  $('run').title = current && current.prompt === promptText() && current.phase === 'converged'
    ? 'Run one more round' : current && current.prompt === promptText() ? 'Resume (Ctrl+Enter)' : 'Run (Ctrl+Enter)';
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
  const parts = [`<span>Run <b>#${run.number}</b>, round <b>${run.round}</b></span>`, `<span><b>${live.length - fine}</b> coarse, <b>${fine}</b> fine criteria</span>`];
  const p = run.progress || {};
  if (p.label) {
    const share = p.total ? (100 * p.done) / p.total : 0;
    parts.push(`<span>${esc(p.label)} ${p.total > 1 ? `${p.done}/${p.total}` : ''}</span><div class="meter"><span style="width:${share}%"></span></div>${elapsed(p.since)}`);
  } else if (run.phase === 'grading') {
    const drafted = currentDrafted();
    parts.push(`<span><b>${drafted.filter((s) => s.verdict !== null).length}</b> of ${drafted.length} graded</span>`);
  }
  if (run.round > 1 || run.criteria.length) {
    const r = setting('stable_rounds');
    parts.push(
      `<span title="Hard nos no coarse criterion explains"><b>${run.unexplained.length}</b> hard nos open</span>`,
      `<span title="Soft nos no criterion explains"><b>${run.nitpicks.length}</b> nitpicks open</span>`,
      `<span title="Rounds each level has gone without a change">coarse <b>${Math.min(run.stable, r)}</b>/${r}, fine <b>${Math.min(run.stable_fine, r)}</b>/${r}</span>`,
    );
  }
  if (run.phase === 'converged') {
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

function sampleView(sample, cls = '') {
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
  const views = { ended: renderResult, drafting: currentDrafted().length ? renderGrade : renderDrafting, grading: renderGrade, updating: renderUpdating, converged: renderResult, stopped: renderStopped, error: renderStopped };
  (views[run.phase] || renderIntro)();
}

function renderIntro() {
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

function renderDrafting() {
  const run = S.run;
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
  const pending = run.phase === 'drafting' ? Math.max(0, setting('num_samples') - drafted.length) : 0;
  const done = run.phase === 'grading' && drafted.every((s) => s.verdict !== null);
  // Polling re-renders while drafts stream in, so skip when nothing on the card changed
  const key = JSON.stringify([run.round, run.phase, index, pending, drafted.map((s) => [s.id, s.verdict, s.hard, s.pinned])]);
  if (key === gradeKey && document.querySelector('.grade')) return;
  gradeKey = key;
  const dots = drafted.map((s, i) => {
    const cls = s.verdict === true ? ' yes' : s.verdict === false ? ' no' : '';
    return `<button class="dot${cls}${s.hard ? ' hard' : ''}${i === index ? ' current' : ''}" data-i="${i}" aria-label="Draft ${i + 1}"></button>`;
  }).join('') + '<span class="dot pending"></span>'.repeat(pending);
  const waiting = pending && drafted.every((s) => s.verdict !== null) ? `<span class="muted small">${pending} still drafting</span>` : '';
  const stamp = sample.verdict === null ? '' : `<span class="stamp ${sample.verdict ? 'yes' : 'no'}${sample.hard ? ' hard' : ''}">${verdictLabel(sample)}</span>`;
  const pin = `<button class="pin-toggle${sample.pinned ? ' on' : ''}" id="pin" title="${sample.pinned ? 'Pinned: its verdict never expires. Click to unpin' : 'Pin: keep its verdict for the whole run'}" ${sample.verdict === null ? 'disabled' : ''}>${icon('pin')}</button>`;
  const now = verdictKey(sample);
  const verdictButton = (v) => `<button class="btn verdict ${v.key}${v.key === now ? ' active' : ''}" data-grade="${v.key}">${v.label} <span class="kbd">${v.keys}</span></button>`;
  const buttons = VERDICTS.map(verdictButton).join('');
  const side = `
    <button class="side-btn back" id="prev" title="Back to the previous draft (Backspace)" aria-label="Back" ${index === 0 ? 'disabled' : ''}>${icon('back')}</button>
    <button class="side-btn done" id="done" title="Done: end the run" aria-label="Done, end the run">${icon('flag')}</button>`;

  $('view').innerHTML = `
    <section class="screen grade">
      <div class="grade-top">
        <div class="grade-meta"><span>Round <b>${run.round}</b></span><span>${index + 1} / ${drafted.length}</span></div>
        <div class="dots">${dots}</div>
      </div>
      <div class="stage" id="stage">
        ${sampleView(sample, 'card enter')}
        ${stamp}
        ${pin}
      </div>
      <div class="grade-actions"><span></span><div class="choice six">${buttons}</div><div class="side">${side}</div></div>
      <div class="grade-foot">
        ${done ? `<button class="btn primary" id="submit">Update criteria <span class="kbd">&#9166;</span></button>` : waiting}
      </div>
    </section>`;

  $('view').querySelectorAll('[data-grade]').forEach((b) => b.addEventListener('click', () => {
    const v = VERDICTS.find((x) => x.key === b.dataset.grade);
    choose(v.verdict, v.hard);
  }));
  $('pin').addEventListener('click', () => togglePin(sample));
  $('view').querySelectorAll('.dot').forEach((d) => d.addEventListener('click', () => jump(Number(d.dataset.i))));
  $('prev').addEventListener('click', () => jump(index - 1));
  $('done').addEventListener('click', openEnd);
  $('submit')?.addEventListener('click', submit);
  swipe($('stage'));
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
  if (leaving || !S.run || !['drafting', 'grading'].includes(S.run.phase)) return;
  const { created_at, round } = S.run;
  const drafted = currentDrafted();
  const sample = drafted[index];
  sample.verdict = accepted;
  sample.hard = hard;
  leave(accepted ? 'right' : 'left', () => {
    const next = drafted.findIndex((s, i) => i > index && s.verdict === null);
    const wrap = drafted.findIndex((s) => s.verdict === null);
    index = next !== -1 ? next : wrap !== -1 ? wrap : index;
    render();
  });
  try {
    const state = await api('/api/grade', { sample_id: sample.id, verdict: accepted, hard });
    if (S.run?.created_at !== created_at || S.run.round !== round) return;
    S = state;
    if (!leaving) render();
  } catch (error) {
    toast(error.message, true);
    poll();
  }
}

function jump(target) {
  const drafted = currentDrafted();
  if (leaving || target < 0 || target >= drafted.length || target === index) return;
  leave('back', () => { index = target; render(); });
}

function submit() {
  if (S.run.phase === 'grading' && currentDrafted().every((s) => s.verdict !== null)) act('/api/submit', {});
}

function swipe(stage) {
  let start = null;
  stage.addEventListener('pointerdown', (e) => { start = e.clientX; });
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
  const what = run.resume_phase === 'updating' ? 'updating criteria' : run.resume_phase === 'drafting' ? 'drafting' : 'grading';
  const banner = run.phase === 'error'
    ? `<div class="banner error">${esc((run.error || 'Something failed').replace(/\.+$/, ''))}. Press run to retry.</div>`
    : `<div class="banner">Stopped while ${what}. Press run to resume.</div>`;
  const tiles = currentDrafted().map((s) => sampleView(s));
  $('view').innerHTML = `<section class="screen">${banner}<div class="grid">${tiles.join('')}</div></section>`;
}

function latest(c) {
  return c.history.length ? c.history[c.history.length - 1] : null;
}

function kindLabel(c) {
  return `${c.level === 'fine' ? 'Fine' : 'Coarse'} ${c.kind === 'must' ? 'must' : 'must not'}`;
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

// ---------- Criteria table ----------

function setting(name) {
  const row = S.settings.find((r) => r.name === name);
  return row ? (row.value ?? row.default) : null;
}

// The table dialog has two views, remembered per browser: criteria x samples, or rounds x samples
let tableView = 'criteria';
try { tableView = localStorage.getItem('evalloop-table-view') || 'criteria'; } catch (error) { /* storage blocked */ }

function setTableView(view) {
  tableView = view;
  try { localStorage.setItem('evalloop-table-view', view); } catch (error) { /* storage blocked */ }
  openTable();
}

function openTable() {
  const run = S.run;
  const body = $('table-body');
  document.querySelectorAll('#table-dialog [data-view]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.view === tableView)));
  if (tableView === 'samples') {
    renderSamplesView(run, body);
  } else if (!run || !run.criteria.length) {
    body.innerHTML = '<p class="empty">No criteria yet. They appear after the first round is graded.</p>';
  } else {
    const order = { active: 0, pending: 1, removed: 2, dropped: 3 };
    const criteria = [...run.criteria].sort((a, b) => order[a.status] - order[b.status] || a.proposed_round - b.proposed_round);
    const samples = run.samples.filter((s) => s.usable);
    const oldest = run.round - setting('coarse_window');
    const head = samples.map((s) => {
      const cls = s.verdict ? 'yes' : 'no';
      const face = run.output_format === 'svg' ? `<div class="mini tile ${cls}"><img src="${svgUrl(s.text)}" alt=""></div>` : `<div class="mini ${cls}">${esc(s.id)}</div>`;
      const inside = s.pinned || s.round >= oldest;
      const open = run.phase !== 'updating';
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
      const life = c.status === 'active' ? `added r${c.added_round}, probed ${c.probes}x` : c.status === 'removed' ? `r${c.added_round} to r${c.removed_round}` : `dropped r${c.proposed_round}: ${esc(c.reason || '')}`;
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
      <p class="muted small" style="margin-top:0.75rem">&#10003; follows, &#10007; breaks, &middot; not judged, ? judge failed. Sample borders show your verdict. Click a sample to change its verdict, and its pin to keep that verdict for the whole run. A hard no must be explained by a coarse criterion, a no by a fine one; no criterion may break a hard or pinned yes, and the drafter sees those as examples. Changes count from the next update. Window counts are from the last update.</p>`;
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

function renderSamplesView(run, body) {
  const shown = run ? run.samples.filter((s) => s.ready) : [];
  if (!shown.length) {
    body.innerHTML = '<p class="empty">No samples yet.</p>';
    return;
  }
  const oldest = run.round - setting('coarse_window');
  const open = run.phase !== 'updating';
  const rounds = [...new Set(shown.map((s) => s.round))].sort((a, b) => a - b);
  const rows = rounds.map((r) => {
    const own = shown.filter((s) => s.round === r);
    const count = (key) => own.filter((s) => verdictKey(s) === key).length;
    const tally = VERDICTS.map((v) => `<span class="tally ${v.key}" title="${v.label}">${count(v.key)}</span>`).join('');
    const tiles = own.map((s) => {
      const key = verdictKey(s) || 'none';
      const inside = s.pinned || s.round >= oldest;
      const face = run.output_format === 'svg' ? `<img src="${svgUrl(s.text)}" alt="">` : `<span class="snippet">${esc(s.text.slice(0, 160))}</span>`;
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
  const inside = sample.pinned || sample.round >= run.round - setting('coarse_window');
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

function openEnd() {
  if (!S.run || S.run.phase === 'ended') return;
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
  return `<div class="combo">
    <input id="${name}" name="${row.name}" type="text" role="combobox" aria-expanded="false" aria-controls="model-menu" aria-autocomplete="list" autocomplete="off" spellcheck="false" value="${esc(value)}" placeholder="${esc(row.default)}">
    <ul class="combo-menu" id="model-menu" role="listbox" hidden></ul>
  </div>${note}`;
}

const COMBO_LIMIT = 200;

// A searchable model list: every word typed must appear in the id, and focus alone lists everything
function setupModelCombo(input) {
  const menu = $('model-menu');
  const ids = (models || []).filter((m) => m.id);
  let shown = [];
  let active = -1;
  let typed = false;

  const close = () => { menu.hidden = true; input.setAttribute('aria-expanded', 'false'); active = -1; };
  const pick = (id) => {
    input.value = id;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    typed = false;
    close();
  };
  const highlight = (i) => {
    active = i;
    menu.querySelectorAll('li[data-id]').forEach((li, j) => li.classList.toggle('active', j === i));
    const li = menu.querySelectorAll('li[data-id]')[i];
    if (li) li.scrollIntoView({ block: 'nearest' });
  };
  const open = () => {
    const words = typed ? input.value.toLowerCase().split(/\s+/).filter(Boolean) : [];
    const current = input.value || input.placeholder;
    shown = ids.filter((m) => words.every((w) => m.id.toLowerCase().includes(w)));
    // Before any typing, the model in use leads the list
    if (!typed) shown.sort((a, b) => (b.id === current) - (a.id === current));
    const rows = shown.slice(0, COMBO_LIMIT).map((m) => {
      const tag = m.image === false ? '<span class="combo-tag">text only</span>' : '';
      const mark = m.id === current ? ' current' : '';
      return `<li role="option" data-id="${esc(m.id)}" class="${mark}"><span class="combo-id">${esc(m.id)}</span>${tag}</li>`;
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
  if (row.name === 'model') return modelInput(row, name, value);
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
  await loadModels();
  const groups = {};
  S.settings.forEach((row) => { (groups[row.group] = groups[row.group] || []).push(row); });
  $('settings-body').innerHTML = Object.entries(groups).map(([group, rows]) => `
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
  const model = $('settings-body').querySelector('[role="combobox"]');
  if (model) setupModelCombo(model);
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
  if (!S.run || !['drafting', 'grading'].includes(S.run.phase) || e.metaKey || e.ctrlKey || e.altKey) return;
  if (document.querySelector('dialog[open]') || (e.target instanceof Element && e.target.matches('textarea, input, select'))) return;
  const key = e.key.toLowerCase();
  if (key === 'arrowright' || key === 'y') { e.preventDefault(); choose(true, e.shiftKey); }
  else if (key === 'arrowleft' || key === 'n') { e.preventDefault(); choose(false, e.shiftKey); }
  else if (['1', '2', '3', '4'].includes(key)) { e.preventDefault(); const v = VERDICTS[Number(key) - 1]; choose(v.verdict, v.hard); }
  else if (key === 'p') { e.preventDefault(); const s = currentDrafted()[index]; if (s && s.verdict !== null) togglePin(s); }
  else if (key === 'backspace' || key === 'arrowup') { e.preventDefault(); jump(index - 1); }
  else if (key === 'enter') { e.preventDefault(); submit(); }
});

document.querySelectorAll('#table-dialog [data-view]').forEach((b) => b.addEventListener('click', () => setTableView(b.dataset.view)));
setupBar();
setupSettings();
setupEnd();
poll();
