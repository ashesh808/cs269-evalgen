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
};

function icon(name, cls = '') {
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pct = (x) => (x === null || x === undefined ? 'n/a' : x.toFixed(2));
const svgUrl = (text) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`;

let S = { run: null, busy: false, settings: [] };
let index = 0;
let gradingRound = null;
let leaving = false;
let submitting = false;
let retryingCriteria = false;
let pollTimer = null;
const rendering = new Map();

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

async function act(path, body, method, onError = (message) => toast(message, true)) {
  try {
    apply(await api(path, body, method));
    return true;
  } catch (error) {
    onError(error.message);
    return false;
  }
}

function apply(state) {
  const previous = S.run;
  const changedRun = state.run?.created_at !== previous?.created_at;
  const changedTable = changedRun || state.run?.phase !== previous?.phase
    || state.run?.round !== previous?.round || state.run?.criteria.length !== previous?.criteria.length
    || state.busy !== S.busy;
  if (changedRun) gradingRound = null;
  S = state;
  render();
  if (changedTable && $('table-dialog').open) renderTable();
  rasterizeMissing();
  clearTimeout(pollTimer);
  const phase = S.run && S.run.phase;
  if (S.busy || phase === 'drafting' || phase === 'updating') pollTimer = setTimeout(poll, 800);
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
  if (!run || run.output_format !== 'svg') return [];
  return run.samples.filter((s) => !s.error && s.text && !s.has_render).map((s) => {
    const key = `${run.created_at}:${s.id}`;
    const pending = rendering.get(key);
    if (pending) return pending;
    const task = (async () => {
      try {
        const data = await rasterize(s.text);
        if (S.run?.created_at !== run.created_at) return;
        await api('/api/render', { run_created_at: run.created_at, sample_id: s.id, data });
        if (S.run?.created_at !== run.created_at) return;
        const sample = S.run.samples.find((current) => current.id === s.id);
        if (sample) sample.has_render = true;
      } catch {
        // The proposer and judge can fall back to SVG source if a render fails.
      } finally {
        rendering.delete(key);
      }
    })();
    rendering.set(key, task);
    return task;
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
  const active = run.criteria.filter((c) => c.status === 'active').length;
  const parts = [`<span>Round <b>${run.round}</b></span>`, `<span><b>${active}</b> active criteria</span>`];
  const p = run.progress || {};
  if (p.label) {
    const share = p.total ? (100 * p.done) / p.total : 0;
    parts.push(`<span>${esc(p.label)} ${p.total > 1 ? `${p.done}/${p.total}` : ''}</span><div class="meter"><span style="width:${share}%"></span></div>${elapsed(p.since)}`);
  } else if (run.phase === 'grading') {
    const drafted = currentDrafted();
    parts.push(`<span><b>${drafted.filter((s) => s.verdict !== null).length}</b> of ${drafted.length} graded</span>`);
  } else if (run.phase === 'converged') {
    const capped = run.events.some((e) => e.kind === 'max_rounds' && e.round === run.round);
    parts.push(`<span><b>${capped ? 'Round limit' : 'Converged'}</b></span>`);
  }
  el.innerHTML = parts.join('<span class="sep"></span>');
}

// ---------- Views ----------

function currentDrafted() {
  const run = S.run;
  return run ? run.samples.filter((s) => s.round === run.round && !s.error) : [];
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
  if (!run) return renderIntro();
  const views = { drafting: renderDrafting, grading: renderGrade, updating: renderUpdating, converged: renderResult, stopped: renderStopped, error: renderStopped };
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
  const samples = run.samples.filter((s) => s.round === run.round);
  const total = Math.max(samples.length, (run.progress && run.progress.total) || 0);
  const tiles = samples.map((s) => {
    if (s.error) return `<div class="slot failed">${esc(s.error)}</div>`;
    if (!s.text) return '<div class="slot pending"></div>';
    return sampleView(s);
  });
  while (tiles.length < total) tiles.push('<div class="slot pending"></div>');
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
  const done = drafted.every((s) => s.verdict !== null);
  const dots = drafted.map((s, i) => {
    const cls = s.verdict === true ? ' yes' : s.verdict === false ? ' no' : '';
    return `<button class="dot${cls}${i === index ? ' current' : ''}" data-i="${i}" aria-label="Draft ${i + 1}"></button>`;
  }).join('');
  const stamp = sample.verdict === null ? '' : `<span class="stamp ${sample.verdict ? 'yes' : 'no'}">${sample.verdict ? 'Accepted' : 'Rejected'}</span>`;

  $('view').innerHTML = `
    <section class="screen grade">
      <div class="grade-top">
        <div class="grade-meta"><span>Round <b>${run.round}</b></span><span>${index + 1} / ${drafted.length}</span></div>
        <div class="dots">${dots}</div>
      </div>
      <div class="stage" id="stage">
        ${sampleView(sample, 'card enter')}
        ${stamp}
      </div>
      <div class="choice">
        <button class="btn no${sample.verdict === false ? ' active' : ''}" data-grade="no">${icon('x')} Reject <span class="kbd">&larr;</span></button>
        <button class="btn yes${sample.verdict === true ? ' active' : ''}" data-grade="yes">${icon('check')} Accept <span class="kbd">&rarr;</span></button>
      </div>
      <div class="grade-foot">
        <button class="btn ghost" id="prev" ${index === 0 ? 'disabled' : ''}>${icon('back')} Back</button>
        ${done ? `<button class="btn primary" id="submit">Update criteria <span class="kbd">&#9166;</span></button>` : ''}
      </div>
    </section>`;

  $('view').querySelectorAll('[data-grade]').forEach((b) => b.addEventListener('click', () => choose(b.dataset.grade === 'yes')));
  $('view').querySelectorAll('.dot').forEach((d) => d.addEventListener('click', () => jump(Number(d.dataset.i))));
  $('prev').addEventListener('click', () => jump(index - 1));
  $('submit')?.addEventListener('click', submit);
  swipe($('stage'));
}

function leave(direction, then) {
  const card = document.querySelector('.card');
  if (!card) return then();
  leaving = true;
  card.classList.remove('enter');
  card.classList.add(`out-${direction}`);
  setTimeout(() => { leaving = false; then(); }, 200);
}

async function choose(accepted) {
  if (leaving || !S.run || S.run.phase !== 'grading') return;
  const drafted = currentDrafted();
  const sample = drafted[index];
  sample.verdict = accepted;
  leave(accepted ? 'right' : 'left', () => {
    const next = drafted.findIndex((s, i) => i > index && s.verdict === null);
    const wrap = drafted.findIndex((s) => s.verdict === null);
    index = next !== -1 ? next : wrap !== -1 ? wrap : index;
    render();
  });
  try {
    S = await api('/api/grade', { sample_id: sample.id, verdict: accepted });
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

async function submit() {
  const run = S.run;
  if (submitting || run?.phase !== 'grading' || !currentDrafted().every((s) => s.verdict !== null)) return;
  submitting = true;
  try {
    if (setting('sample_view') !== 'source') await Promise.all(rasterizeMissing());
    if (S.run?.created_at === run.created_at && S.run.phase === 'grading' && S.run.round === run.round) {
      await act('/api/submit', {});
    }
  } finally {
    submitting = false;
  }
}

function swipe(stage) {
  let start = null;
  stage.addEventListener('pointerdown', (e) => { start = e.clientX; });
  stage.addEventListener('pointerup', (e) => {
    if (start === null) return;
    const dx = e.clientX - start;
    start = null;
    if (Math.abs(dx) > 60) choose(dx > 0);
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
  const samples = run.samples.filter((s) => s.round === run.round);
  const tiles = samples.map((s) => (s.error ? `<div class="slot failed">${esc(s.error)}</div>` : s.text ? sampleView(s) : '<div class="slot pending"></div>'));
  $('view').innerHTML = `<section class="screen">${banner}<div class="grid">${tiles.join('')}</div></section>`;
}

function criterionRows(criteria) {
  const threshold = setting('stop_threshold');
  return criteria.map((c) => `
    <div class="row">
      <span class="chip ${c.kind}">${c.kind === 'must' ? 'Must' : 'Must not'}</span>
      <div class="row-body">
        <span>${esc(c.text)}</span>
        <div class="bar-line"><span style="width:${(c.score || 0) * 100}%"></span><i style="left:${threshold * 100}%"></i></div>
      </div>
      <div class="row-pct">${pct(c.score)}</div>
    </div>`).join('');
}

function renderResult() {
  const run = S.run;
  const active = run.criteria.filter((c) => c.status === 'active').sort((a, b) => (b.score || 0) - (a.score || 0));
  const capped = run.events.some((e) => e.kind === 'max_rounds' && e.round === run.round);
  const last = run.samples.filter((s) => s.round === run.round && s.usable);
  const thumbs = last.map((s) => sampleView(s, s.verdict ? 'yes' : 'no')).join('');
  $('view').innerHTML = `
    <section class="screen">
      <div class="box">
        <div class="result-head">
          <div>
            <h3>${capped ? 'Stopped at the round limit' : 'Your criteria converged'}</h3>
            <p class="muted small">Press run to keep judging, or export the run.</p>
          </div>
          <div class="score">
            <div class="score-num">${run.round}</div>
            <div class="score-label">rounds</div>
          </div>
        </div>
        <div class="rows">${active.length ? criterionRows(active) : '<p class="empty">No criterion survived.</p>'}</div>
        <div class="section-title">Last round</div>
        <div class="thumbs">${thumbs}</div>
      </div>
    </section>`;
}

// ---------- Criteria table ----------

function setting(name) {
  const row = S.settings.find((r) => r.name === name);
  return row ? (row.value ?? row.default) : null;
}

async function retryCriteria() {
  if (retryingCriteria) return;
  retryingCriteria = true;
  renderTable();
  let errorMessage = '';
  try {
    await act('/api/criteria/retry', {}, 'POST', (message) => { errorMessage = message; });
  } finally {
    retryingCriteria = false;
    if ($('table-dialog').open) {
      renderTable();
      if (errorMessage) $('criteria-empty-message')?.replaceChildren(errorMessage);
    } else if (errorMessage) {
      toast(errorMessage, true);
    }
  }
}

function renderTable() {
  const run = S.run;
  const body = $('table-body');
  if (!run || !run.criteria.length) {
    const earlierGrades = run?.samples.some((s) => s.usable && s.round < run.round);
    const submitted = earlierGrades || run?.events.some((e) => e.kind === 'graded');
    const canRetry = earlierGrades && run.phase === 'grading' && !S.busy && !retryingCriteria;
    let message = 'Grade the drafts, then select Update criteria.';
    if (retryingCriteria || run?.phase === 'updating') {
      message = 'Updating criteria from your grades…';
    } else if (run?.phase === 'error' && run.resume_phase === 'updating') {
      message = 'The criteria update failed. Close this table and select Run to retry.';
    } else if (submitted) {
      message = 'The submitted grades didn’t yield any criteria.';
    }
    body.innerHTML = `
      <div class="empty criteria-empty">
        <p id="criteria-empty-message" role="status">${message}</p>
        ${canRetry ? '<button class="btn ghost" type="button" id="retry-criteria">Retry from earlier grades</button>' : ''}
      </div>`;
    $('retry-criteria')?.addEventListener('click', retryCriteria);
  } else {
    const order = { active: 0, removed: 1, dropped: 2 };
    const criteria = [...run.criteria].sort((a, b) => order[a.status] - order[b.status] || (b.score || 0) - (a.score || 0));
    const samples = run.samples.filter((s) => s.usable);
    const head = samples.map((s) => {
      const cls = s.verdict ? 'yes' : 'no';
      const face = run.output_format === 'svg' ? `<div class="mini tile ${cls}"><img src="${svgUrl(s.text)}" alt=""></div>` : `<div class="mini ${cls}">${esc(s.id)}</div>`;
      return `<th class="sample" title="${esc(s.id)}, round ${s.round}, ${s.verdict ? 'accepted' : 'rejected'}">${face}<span class="round-tag">r${s.round}</span></th>`;
    }).join('');
    const rows = criteria.map((c) => {
      const column = run.cells[c.id] || {};
      const cells = samples.map((s) => {
        if (!(s.id in column)) return '<td class="cell u">&middot;</td>';
        const v = column[s.id];
        return v === null ? '<td class="cell u" title="judge failed">?</td>' : `<td class="cell ${v ? 'y' : 'n'}">${v ? '&#10003;' : '&#10007;'}</td>`;
      }).join('');
      const life = c.status === 'active' ? `added r${c.added_round}` : c.status === 'removed' ? `r${c.added_round} to r${c.removed_round}` : `dropped r${c.proposed_round}`;
      return `<tr class="${c.status === 'active' ? '' : 'retired'}">
        <td class="sticky"><span class="chip ${c.kind}">${c.kind === 'must' ? 'Must' : 'Must not'}</span></td>
        <td class="text">${esc(c.text)}</td>
        <td><span class="chip ${c.status === 'active' ? 'active' : ''}">${c.status}</span></td>
        <td class="muted">${life}</td>
        <td class="num">${pct(c.score)}</td>
        ${cells}
      </tr>`;
    }).join('');
    body.innerHTML = `
      <table class="ctable">
        <thead><tr><th class="sticky">Kind</th><th>Criterion</th><th>Status</th><th>Life</th><th class="num">Score</th>${head}</tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="muted small" style="margin-top:0.75rem">&#10003; follows, &#10007; violates, &middot; not judged, ? judge failed. Sample borders show your verdict.</p>`;
  }
  $('table-title').textContent = run ? `Criteria table, round ${run.round}` : 'Criteria table';
}

function openTable() {
  renderTable();
  $('table-dialog').showModal();
}

// ---------- Settings ----------

let gatewayCatalog = null;

function setupModelPicker() {
  const input = $('f-model');
  const toggle = $('model-browse');
  const panel = $('model-picker');
  const search = $('model-search');
  const results = $('model-results');
  const status = $('model-status');
  const help = $('model-help');
  let models = [];

  function updateHelp() {
    const model = models.find(({ id }) => id === (input.value.trim() || input.placeholder));
    help.textContent = model && !model.vision
      ? 'For SVG runs with this model, set Judge → SVG shown as to source.'
      : 'Enter a model ID in the form provider/model-name, or browse the Gateway catalog.';
  }

  function renderMatches() {
    const terms = search.value.trim().toLowerCase().split(/\s+/);
    const current = input.value.trim() || input.placeholder;
    const matches = models.filter((model) => {
      const text = `${model.name} ${model.id}`.toLowerCase();
      return terms.every((term) => text.includes(term));
    });
    status.textContent = matches.length ? '' : 'No models match this search.';
    results.innerHTML = matches.map((model) => `
      <li><button type="button" data-model-id="${esc(model.id)}" aria-pressed="${model.id === current}">
        <span class="model-name">${esc(model.name)}</span>
        <code>${esc(model.id)}</code>
        <span class="model-support">${model.vision ? 'Image input' : 'Text input'}</span>
      </button></li>`).join('');
  }

  function closePicker() {
    panel.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
  }

  toggle.addEventListener('click', async () => {
    if (!panel.hidden) {
      closePicker();
      return;
    }
    panel.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
    search.focus();
    if (!gatewayCatalog) {
      gatewayCatalog = api('/api/models').catch((error) => {
        gatewayCatalog = null;
        throw error;
      });
    }
    status.textContent = 'Loading Gateway models…';
    try {
      ({ models } = await gatewayCatalog);
      renderMatches();
      updateHelp();
    } catch {
      status.textContent = 'The catalog is unavailable. You can still enter a model ID.';
    }
  });

  search.addEventListener('input', () => { if (models.length) renderMatches(); });
  search.addEventListener('keydown', (event) => {
    const first = results.querySelector('button');
    if (event.key === 'Enter') {
      event.preventDefault();
      first?.click();
    } else if (event.key === 'ArrowDown' && first) {
      event.preventDefault();
      first.focus();
    }
  });
  panel.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closePicker();
      toggle.focus();
    }
  });
  results.addEventListener('click', (event) => {
    const choice = event.target.closest('button[data-model-id]');
    if (!choice) return;
    input.value = choice.dataset.modelId;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    closePicker();
    input.focus();
  });
  input.addEventListener('input', updateHelp);
}

function fieldInput(row) {
  const name = `f-${row.name}`;
  const value = row.value ?? '';
  if (row.type === 'bool' || row.options.length) {
    const options = row.type === 'bool' ? ['true', 'false'] : row.options;
    const opts = options.map((o) => `<option value="${o}" ${String(value) === o ? 'selected' : ''}>${o}</option>`).join('');
    return `<select id="${name}" name="${row.name}"><option value="">default (${esc(row.default)})</option>${opts}</select>`;
  }
  const type = row.type === 'str' ? 'text' : 'number';
  const step = row.type === 'int' ? '1' : 'any';
  const bounds = `${row.low !== null ? `min="${row.low}"` : ''} ${row.high !== null ? `max="${row.high}"` : ''}`;
  const input = `<input id="${name}" name="${row.name}" type="${type}" step="${step}" ${bounds} value="${esc(value)}" placeholder="${esc(row.default)}">`;
  if (row.name !== 'model' || S.model_catalog !== 'gateway') return input;
  return `<div class="model-control">
    ${input}
    <button type="button" class="btn ghost model-toggle" id="model-browse" aria-expanded="false" aria-controls="model-picker">Browse models</button>
  </div>
  <div class="model-picker" id="model-picker" hidden>
    <input id="model-search" type="search" aria-label="Search Gateway models" placeholder="Search by name or ID" autocomplete="off">
    <div id="model-status" role="status"></div>
    <ul id="model-results" aria-label="Gateway model results"></ul>
  </div>`;
}

function openSettings() {
  const groups = {};
  S.settings.forEach((row) => { (groups[row.group] = groups[row.group] || []).push(row); });
  $('settings-body').innerHTML = Object.entries(groups).map(([group, rows]) => `
    <div class="settings-group">
      <h4>${esc(group)}</h4>
      ${rows.map((row) => `
        <div class="field${row.value !== null ? ' set' : ''}">
          <label for="f-${row.name}">${esc(row.label)}</label>
          ${fieldInput(row)}
          ${row.name === 'model' && S.model_catalog === 'gateway'
            ? '<small id="model-help">Enter a model ID in the form provider/model-name, or browse the Gateway catalog.</small>'
            : `<small>${esc(row.help)}</small>`}
        </div>`).join('')}
    </div>`).join('');
  $('settings-body').querySelectorAll('input[name], select[name]').forEach((el) => el.addEventListener('input', () => {
    el.closest('.field').classList.toggle('set', el.value !== '');
  }));
  if ($('model-browse')) setupModelPicker();
  $('settings-dialog').showModal();
}

function setupSettings() {
  $('settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const values = {};
    $('settings-body').querySelectorAll('input[name], select[name]').forEach((el) => {
      const value = el.name === 'model' ? el.value.trim() : el.value;
      values[el.name] = value === '' ? null : value;
    });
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
  if (!S.run || S.run.phase !== 'grading' || e.metaKey || e.ctrlKey || e.altKey) return;
  if (document.querySelector('dialog[open]') || (e.target instanceof Element && e.target.matches('textarea, input, select'))) return;
  const key = e.key.toLowerCase();
  if (key === 'arrowright' || key === 'y') { e.preventDefault(); choose(true); }
  else if (key === 'arrowleft' || key === 'n') { e.preventDefault(); choose(false); }
  else if (key === 'backspace' || key === 'arrowup') { e.preventDefault(); jump(index - 1); }
  else if (key === 'enter') { e.preventDefault(); submit(); }
});

setupBar();
setupSettings();
poll();
