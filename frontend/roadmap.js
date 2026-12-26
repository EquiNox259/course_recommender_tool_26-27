/* Institute Roadmap Planner (1120px centered, 3-col wrapped grid).
   - Non-M completed courses default to ALC & are flagged as "Potential minor course" when
     listed in any minor basket. Each course counts toward at most ONE minor.
   - Red reserved strictly for conflicts (excluded from credit totals).
   - Ghost suggestions rotate smoothly across Top 5 high-PS candidates every 3.8s (no rotate icon). */
'use strict';

(function () {

const API_BASE = (() => {
  const stored = localStorage.getItem('API_BASE');
  if (stored) return stored;
  const loc = window.location;
  if (loc.hostname === 'localhost' || loc.hostname === '127.0.0.1' || loc.protocol === 'file:') {
    return 'http://127.0.0.1:5000';
  }
  return 'https://course-recommender-tool-26-27-829419250007.asia-south1.run.app';
})();
const AUTH_LIFETIME_MS = 7 * 24 * 60 * 60 * 1000;
const IDLE_MS = 15000;
const ROTATE_MS = 3800;
const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const DEGREES = ['B.Tech.', 'Dual Degree (B.Tech. + M.Tech.)', 'B.S.'];
const DEPARTMENTS = [
  'Aerospace Engineering', 'Biosciences and Bioengineering', 'Chemical Engineering', 'Chemistry',
  'Civil Engineering', 'Computer Science and Engineering', 'Earth Sciences', 'Economics',
  'Electrical Engineering', 'Energy Science and Engineering', 'Engineering Physics',
  'Environmental Science and Engineering', 'Humanities and Social Sciences',
  'Industrial Engineering and Operations Research', 'Mathematics', 'Mechanical Engineering',
  'Metallurgical Engineering and Materials Science',
];
const DEPT_TO_PREFIXES = {
  'Aerospace Engineering': ['AE', 'AES'],
  'Biosciences and Bioengineering': ['BB', 'BBS', 'BS', 'BT', 'BM'],
  'Chemical Engineering': ['CL', 'CLS'],
  'Chemistry': ['CH', 'CHS'],
  'Civil Engineering': ['CE', 'CES'],
  'Computer Science and Engineering': ['CS', 'CSS'],
  'Earth Sciences': ['GP', 'GS', 'GSS'],
  'Economics': ['EC'],
  'Electrical Engineering': ['EE', 'EES'],
  'Energy Science and Engineering': ['EN', 'ENS'],
  'Engineering Physics': ['EP', 'PH', 'PHS'],
  'Environmental Science and Engineering': ['ES', 'ESE', 'ESS'],
  'Humanities and Social Sciences': ['HS', 'HSS'],
  'Industrial Engineering and Operations Research': ['IE', 'IEOR', 'IES'],
  'Mathematics': ['MA', 'SI', 'MAS'],
  'Mechanical Engineering': ['ME', 'MES'],
  'Metallurgical Engineering and Materials Science': ['MM', 'MEMS', 'MMS', 'MMM'],
};
const HASMED_PREFIXES = new Set(['HS', 'DE', 'ENT', 'MG', 'SOM', 'EC']);
const MAX_MINORS = 4;
const ACADEMIC_CATS = [
  { key: 'cat1', label: 'Standard / Cat I (max 54 cr)' },
  { key: 'cat2', label: 'Cat II / III / IV (max 48 cr)' },
  { key: 'cat5', label: 'Cat V (max 36 cr)' },
  { key: 'cat6', label: 'Cat VI / ARP (max 24 cr)' },
];

function isOwnMinorBranch(branch, dept) {
  if (!branch || !dept) return false;
  if (branch === dept) return true;
  if (dept === 'Engineering Physics' && branch === 'Physics') return true;
  return false;
}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const norm = (s) => String(s || '').replace(/\s+/g, '').toUpperCase();

/* ── Theme ─────────────────────────────────────────────────────── */
function applyTheme(dark) {
  document.documentElement.classList.toggle('dark', dark);
  $('theme-btn').textContent = dark ? '🌙' : '☀️';
}
$('theme-btn').addEventListener('click', () => {
  const dark = !document.documentElement.classList.contains('dark');
  localStorage.setItem('cr-theme', dark ? 'dark' : 'light');
  applyTheme(dark);
});
applyTheme(document.documentElement.classList.contains('dark'));

/* ── Auth & Storage Helpers ────────────────────────────────────── */
function readSession() {
  const token = sessionStorage.getItem('dav_token');
  const sid = sessionStorage.getItem('dav_sid') || '';
  const ts = Number(sessionStorage.getItem('dav_token_ts') || 0);
  if (!token || !/^\d\d[bB]/.test(sid) || !ts || Date.now() - ts > AUTH_LIFETIME_MS) return null;
  return { token, sid };
}

function readProfile(activeSid) {
  try {
    const raw = JSON.parse(sessionStorage.getItem('dav_profile') || 'null');
    if (raw && activeSid && String(raw.sid || '').toLowerCase() === String(activeSid).toLowerCase()) {
      return { degree: raw.degree || 'B.Tech.', department: raw.department || '' };
    }
  } catch (e) { /* ignore */ }
  return { degree: 'B.Tech.', department: '' };
}

function saveScopedProfile() {
  if (!session) return;
  try {
    sessionStorage.setItem('dav_profile', JSON.stringify({
      sid: session.sid,
      degree: STATE.degree,
      department: STATE.department,
    }));
  } catch (e) { /* ignore */ }
}

function readFavourites() {
  const sid = sessionStorage.getItem('dav_sid') || '';
  const keys = sid ? [`fav_courses_${sid}`, 'fav_courses'] : ['fav_courses'];
  for (const k of keys) {
    try {
      const arr = JSON.parse(localStorage.getItem(k) || '[]');
      if (Array.isArray(arr) && arr.length) return arr.map(f => norm(f.code || f.id || f));
    } catch (e) { /* ignore */ }
  }
  return [];
}

function toast(msg, kind) {
  const t = document.createElement('div');
  t.className = 'toast ' + (kind === 'ok' ? 'toast-success' : 'toast-error');
  t.textContent = msg;
  $('toast-stack').appendChild(t);
  setTimeout(() => { t.classList.add('toast-hide'); setTimeout(() => t.remove(), 400); }, 3200);
}

async function postJSON(path, body) {
  const res = await fetch(API_BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + session.token },
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (res.status === 401) {
    ['dav_token', 'dav_sid', 'dav_token_ts'].forEach(k => sessionStorage.removeItem(k));
    const err = new Error((data && data.error) || 'Session expired. Please sign in again.');
    err.auth = true;
    throw err;
  }
  if (!res.ok) throw new Error((data && data.error) || `Server error (${res.status})`);
  return data;
}

/* ── Tag Helpers ───────────────────────────────────────────────── */
function tagOptionsList() {
  const opts = [
    { key: 'de', label: 'Dept' },
    { key: 'stem', label: 'STEM' },
    { key: 'hasmed', label: 'HASMED' },
    { key: 'ie', label: 'Open' },
  ];
  STATE.minors.forEach((br, idx) => {
    if (br) opts.push({ key: `minor${idx + 1}`, label: (MINORS_BY_BRANCH[br] || {}).short || `Minor ${idx + 1}` });
  });
  if (!STATE.minors.length) opts.push({ key: 'minor', label: 'Minor' });
  opts.push({ key: 'honours', label: 'Honours' });
  opts.push({ key: 'alc', label: 'ALC' });
  return opts;
}

function renderPlannedTagSelectHTML(selectedTag, attrVal) {
  const opts = tagOptionsList();
  const cur = opts.some(o => o.key === selectedTag) ? selectedTag : 'ie';
  return `<select class="rm-tag-sel" data-tag-plan="${esc(attrVal)}" aria-label="Change tag">` +
    opts.map(o => `<option value="${esc(o.key)}"${o.key === cur ? ' selected' : ''}>${esc(o.label)} ▾</option>`).join('') +
    `</select>`;
}

function renderCompletedTagSelectHTML(c) {
  // Exclusive single-minor assignment options for any matching minor branches!
  const branches = c.potential_minor_branches || [];
  const shorts = c.potential_minor_shorts || [];
  const assignedBranch = c.assigned_minor_branch || '';

  const opts = [];
  const baseCur = assignedBranch ? `mb:${assignedBranch}` : (c.tag || 'alc');

  opts.push({ val: 'alc', label: 'ALC' });
  branches.forEach((br, idx) => {
    opts.push({ val: `mb:${br}`, label: `${shorts[idx] || br} Minor` });
  });
  if (!branches.length && (c.tag === 'minor' || c.is_m_tag)) {
    opts.push({ val: 'minor', label: 'Minor' });
  }
  opts.push({ val: 'de', label: 'Dept' });
  opts.push({ val: 'stem', label: 'STEM' });
  opts.push({ val: 'hasmed', label: 'HASMED' });
  opts.push({ val: 'ie', label: 'Open' });
  opts.push({ val: 'honours', label: 'Honours' });

  return `<select class="rm-tag-sel" data-tag-done-card="${esc(c.id)}" aria-label="Change tag for ${esc(c.code)}">` +
    opts.map(o => `<option value="${esc(o.val)}"${o.val === baseCur ? ' selected' : ''}>${esc(o.label)} ▾</option>`).join('') +
    `</select>`;
}

function shortBucketLabel(b) {
  const map = { de: 'Dept', stem: 'STEM', hasmed: 'HASMED', ie: 'Open', honours: 'Honours', alc: 'ALC' };
  return map[b.key] || b.label;
}

function catKey(tag) {
  const t = String(tag || '').toLowerCase();
  if (t.startsWith('minor')) return 'minor';
  if (['core', 'de', 'stem', 'hasmed', 'ie', 'honours', 'alc'].includes(t)) return t;
  return 'ie';
}

function catColorVar(tag) {
  return `var(--cat-${catKey(tag)})`;
}

function renderMinorDots(doneCnt, planCnt, totalCnt) {
  const total = Math.max(1, Number(totalCnt) || 5);
  const done = Math.max(0, Number(doneCnt) || 0);
  const plan = Math.max(0, Number(planCnt) || 0);
  const dots = [];
  for (let i = 0; i < total; i++) {
    const cls = i < done ? 'is-done' : (i < done + plan ? 'is-plan' : 'is-empty');
    dots.push(`<span class="rm-dot ${cls}"></span>`);
  }
  return `<span class="rm-dots" aria-hidden="true">${dots.join('')}</span>`;
}

/* ── State ─────────────────────────────────────────────────────── */
const session = readSession();
const savedLocalProfile = readProfile(session && session.sid);

let MINORS_LIST = [];
let MINORS_BY_BRANCH = {};
let ALL_COURSES = [];
let COURSE_BY_ID = {};
let KNOWN_DEPTS = new Set();
let FAV_IDS = new Set();

const STATE = {
  degree: savedLocalProfile.degree || 'B.Tech.',
  department: savedLocalProfile.department || '',
  minors: [],
  academic_category: 'cat1',
  credit_targets: {},
  semesters_plan: {},
  extra_completed: [],
  completed_assignments: {},
  completed_tags: {},
  completed_minor_target: {},  // id -> single minor branch name
  start_sem: null,
};
let EVAL = null;
let ACTIVE_BANK_TAB = 'electives';
let SHOW_BREAKDOWN = false;
let SHOW_CORES_DONE = false;
let OPEN_SEM_CORES = {};
let DRAWER_OPEN = false;
let DRAG_PAYLOAD = null;
let autoSaveTimer = null;
let evalSeq = 0;

/* Ghost suggestion state */
let GHOST_ACTIVE = false;
let GHOST_DISMISSED = false;
let GHOST_ROT_IDX = 0;
let GHOST_REVEALED = new Set();
let idleTimer = null;
let rotateTimer = null;
let cursorSeq = 0;

/* Mini Timetable state */
let PINNED_TT_SEM = null;
let HOVER_TT_SEM = null;
let ttHoverTimer = null;
const DAY_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'];

/* ── Boot ──────────────────────────────────────────────────────── */
async function init() {
  if (!session) {
    $('rm-signin').hidden = false;
    return;
  }
  $('rm-loading').hidden = false;
  FAV_IDS = new Set(readFavourites());

  try {
    const data = await postJSON('/api/roadmap/bootstrap', {
      degree: STATE.degree,
      department: STATE.department,
    });
    MINORS_LIST = data.minors_list || [];
    MINORS_BY_BRANCH = Object.fromEntries(MINORS_LIST.map(m => [m.branch, m]));
    ALL_COURSES = data.courses || [];
    COURSE_BY_ID = Object.fromEntries(ALL_COURSES.map(c => [c.id, c]));
    KNOWN_DEPTS = new Set(ALL_COURSES.map(c => String(c.dept || '').toUpperCase()).filter(Boolean));

    const saved = data.saved_roadmap;
    if (saved) {
      if (saved.degree) STATE.degree = saved.degree;
      if (saved.department) STATE.department = saved.department;
      const mins = ((saved.goals && saved.goals.minors) || []).filter(b => b && !isOwnMinorBranch(b, STATE.department));
      STATE.minors = mins.slice(0, MAX_MINORS);
      STATE.academic_category = saved.academic_category || 'cat1';
      STATE.credit_targets = (saved.credit_targets && typeof saved.credit_targets === 'object') ? saved.credit_targets : {};
      STATE.semesters_plan = saved.semesters_plan || {};
      STATE.extra_completed = saved.extra_completed || [];
      STATE.completed_assignments = saved.completed_assignments || {};
      STATE.completed_tags = saved.completed_tags || {};
      STATE.completed_minor_target = saved.completed_minor_target || {};
      STATE.start_sem = saved.start_sem || null;
      $('rm-save-state').textContent = 'Saved';
    } else if (data.profile) {
      STATE.degree = data.profile.degree || STATE.degree;
      STATE.department = data.profile.department || STATE.department;
      $('rm-save-state').textContent = '';
    }

    if (STATE.minors.length) ACTIVE_BANK_TAB = 'minor1';
    EVAL = data.evaluation || null;

    populateControls();
    wireEvents();
    wireIdleTracker();
    $('rm-loading').hidden = true;
    $('rm-app').classList.add('is-entering');
    $('rm-app').hidden = false;
    renderAll();
    setTimeout(() => $('rm-app').classList.remove('is-entering'), 650);

    maybeStartTourOrGhosts();
  } catch (e) {
    $('rm-loading').hidden = true;
    if (e.auth) $('rm-signin').hidden = false;
    else toast(e.message || 'Could not load roadmap planner.');
  }
}

let _tourAutoStarted = false;

function maybeIntroGhosts() {
  if (EVAL && (EVAL.suggestions || []).length && !localStorage.getItem('rm_intro_ghost_seen')) {
    localStorage.setItem('rm_intro_ghost_seen', '1');
    setTimeout(() => startGhostSuggestions(true), 500);
  } else {
    resetIdleTimer();
  }
}

function maybeStartTourOrGhosts() {
  if (!EVAL || !STATE.department || !session || !session.sid) return;
  const tourKey = 'rm_tour_seen_v1_' + session.sid;
  if (!_tourAutoStarted && !localStorage.getItem(tourKey)) {
    _tourAutoStarted = true;
    closePopovers();
    setTimeout(() => startRoadmapTour(true, maybeIntroGhosts), 450);
  } else if (!_rmTour) {
    maybeIntroGhosts();
  }
}

function populateControls() {
  $('rm-pop-sid').textContent = session.sid;
  $('rm-degree').innerHTML = DEGREES.map(d => `<option value="${esc(d)}"${d === STATE.degree ? ' selected' : ''}>${esc(d)}</option>`).join('');
  $('rm-dept').innerHTML = `<option value="">Select department...</option>` +
    DEPARTMENTS.map(d => `<option value="${esc(d)}"${d === STATE.department ? ' selected' : ''}>${esc(d)}</option>`).join('');
  $('rm-acad-cat').innerHTML = ACADEMIC_CATS.map(c => `<option value="${esc(c.key)}"${c.key === STATE.academic_category ? ' selected' : ''}>${esc(c.label)}</option>`).join('');
  renderMinorDropdowns();
}

function renderMinorDropdowns() {
  // Exclude own major discipline (Sec. 2.5.1) and allow up to 4 minors (Sec. 2.5.3)
  STATE.minors = STATE.minors.filter(b => b && !isOwnMinorBranch(b, STATE.department)).slice(0, MAX_MINORS);
  const availMinors = MINORS_LIST.filter(m => !isOwnMinorBranch(m.branch, STATE.department));

  const fields = $('rm-minors-fields');
  const rows = [];
  const showCount = Math.min(MAX_MINORS, Math.max(1, STATE.minors.length === 0 ? 1 : (STATE.minors.length === 1 ? 2 : STATE.minors.length)));

  for (let i = 0; i < showCount; i++) {
    const curVal = STATE.minors[i] || '';
    const otherChosen = new Set(STATE.minors.filter((_, j) => j !== i));
    const opts = availMinors.filter(m => !otherChosen.has(m.branch));
    const labelTxt = i === 0 ? 'Minor 1' : (i === 1 ? 'Minor 2 (optional dual minor)' : `Minor ${i + 1}`);
    const emptyTxt = i === 0 ? 'None (Electives only)' : 'None';
    const delBtn = i >= 2
      ? `<button type="button" class="rm-minor-del" data-rm-minor-del="${i}" aria-label="Remove Minor ${i + 1}">&times;</button>`
      : '';
    rows.push(`
      <label>${esc(labelTxt)}
        <div class="rm-minor-row">
          <select data-minor-idx="${i}" aria-label="${esc(labelTxt)}">
            <option value="">${esc(emptyTxt)}</option>
            ${opts.map(m => `<option value="${esc(m.branch)}"${m.branch === curVal ? ' selected' : ''}>${esc(m.short)} - ${esc(m.branch)}</option>`).join('')}
          </select>
          ${delBtn}
        </div>
      </label>`);
  }

  if (STATE.minors.length >= 2 && STATE.minors.length < MAX_MINORS) {
    rows.push(`<button type="button" class="rm-add-minor-btn" id="rm-add-minor-btn">+ Add another minor</button>`);
  }
  if (STATE.minors.length >= 2) {
    rows.push(`<div class="rm-minor-overload-note">2+ minors involve significant overload; discuss with your Faculty Adviser (Sec. 2.5.3).</div>`);
  }
  fields.innerHTML = rows.join('');

  fields.querySelectorAll('[data-minor-idx]').forEach(sel => {
    sel.addEventListener('change', () => {
      const idx = Number(sel.dataset.minorIdx);
      const val = sel.value;
      const next = STATE.minors.slice();
      if (val) next[idx] = val;
      else next.splice(idx, 1);
      STATE.minors = next.filter(Boolean).slice(0, MAX_MINORS);
      if (STATE.minors.length && ACTIVE_BANK_TAB === 'electives') ACTIVE_BANK_TAB = 'minor1';
      if (ACTIVE_BANK_TAB.startsWith('minor')) {
        const num = Number(ACTIVE_BANK_TAB.slice(5));
        if (!STATE.minors[num - 1]) ACTIVE_BANK_TAB = STATE.minors.length ? 'minor1' : 'electives';
      }
      renderMinorDropdowns();
      evaluateAndSave(true);
    });
  });
  fields.querySelectorAll('[data-rm-minor-del]').forEach(btn => {
    btn.addEventListener('click', () => {
      const idx = Number(btn.dataset.rmMinorDel);
      STATE.minors.splice(idx, 1);
      if (ACTIVE_BANK_TAB.startsWith('minor')) {
        const num = Number(ACTIVE_BANK_TAB.slice(5));
        if (!STATE.minors[num - 1]) ACTIVE_BANK_TAB = STATE.minors.length ? 'minor1' : 'electives';
      }
      renderMinorDropdowns();
      evaluateAndSave(true);
    });
  });
  const addBtn = $('rm-add-minor-btn');
  if (addBtn) {
    addBtn.addEventListener('click', () => {
      const nextUnused = availMinors.find(m => !STATE.minors.includes(m.branch));
      if (!nextUnused) return;
      STATE.minors.push(nextUnused.branch);
      renderMinorDropdowns();
      evaluateAndSave(true);
    });
  }

  const sel = $('rm-add-done-tag');
  const prev = sel.value || '';
  sel.innerHTML = `<option value="">Auto</option>` +
    tagOptionsList().map(o => `<option value="${esc(o.key)}"${o.key === prev ? ' selected' : ''}>${esc(o.label)}</option>`).join('');

  const mNames = STATE.minors.filter(Boolean).map(b => (MINORS_BY_BRANCH[b] || {}).short || b);
  $('rm-minors-label').textContent = mNames.length ? mNames.join(' + ') : 'Minors';
}

/* ── Popovers & Drawer ─────────────────────────────────────────── */
function closePopovers() {
  ['rm-profile-pop', 'rm-minors-pop', 'rm-more-pop'].forEach(id => { $(id).hidden = true; });
  ['rm-profile-btn', 'rm-minors-btn', 'rm-more-btn'].forEach(id => $(id).setAttribute('aria-expanded', 'false'));
}

function togglePopover(popId, btnId) {
  const willOpen = $(popId).hidden;
  closePopovers();
  if (willOpen) {
    $(popId).hidden = false;
    $(btnId).setAttribute('aria-expanded', 'true');
  }
}

function setDrawerOpen(open) {
  DRAWER_OPEN = open;
  $('rm-drawer').hidden = !open;
  document.body.classList.toggle('rm-drawer-open', open);
  if (open) {
    closePopovers();
    stopGhostSuggestions(false);
    renderBankTabs();
    renderBankList();
  }
}

function wireEvents() {
  $('rm-profile-btn').addEventListener('click', (e) => { e.stopPropagation(); togglePopover('rm-profile-pop', 'rm-profile-btn'); });
  $('rm-minors-btn').addEventListener('click', (e) => { e.stopPropagation(); togglePopover('rm-minors-pop', 'rm-minors-btn'); });
  $('rm-more-btn').addEventListener('click', (e) => { e.stopPropagation(); togglePopover('rm-more-pop', 'rm-more-btn'); });
  ['rm-profile-pop', 'rm-minors-pop', 'rm-more-pop'].forEach(id => {
    $(id).addEventListener('click', (e) => e.stopPropagation());
  });
  document.addEventListener('click', () => closePopovers());

  $('rm-drawer-btn').addEventListener('click', () => setDrawerOpen(!DRAWER_OPEN));
  $('rm-drawer-close').addEventListener('click', () => setDrawerOpen(false));
  $('rm-dept-prompt-btn').addEventListener('click', (e) => { e.stopPropagation(); togglePopover('rm-profile-pop', 'rm-profile-btn'); });

  $('rm-act-profile').addEventListener('click', () => { closePopovers(); $('rm-profile-pop').hidden = false; $('rm-profile-btn').setAttribute('aria-expanded', 'true'); });
  $('rm-act-tour').addEventListener('click', () => {
    closePopovers();
    if (DRAWER_OPEN) setDrawerOpen(false);
    startRoadmapTour(false);
  });
  $('rm-act-suggest').addEventListener('click', () => {
    closePopovers();
    GHOST_DISMISSED = false;
    if (DRAWER_OPEN) setDrawerOpen(false);
    startGhostSuggestions(true);
  });
  $('rm-act-reset').addEventListener('click', () => {
    closePopovers();
    if (!confirm('Clear all planned courses from future semesters? Your completed history stays untouched.')) return;
    STATE.semesters_plan = {};
    evaluateAndSave(true);
  });

  $('rm-degree').addEventListener('change', () => {
    STATE.degree = $('rm-degree').value;
    saveScopedProfile();
    evaluateAndSave(true);
  });
  $('rm-dept').addEventListener('change', () => {
    STATE.department = $('rm-dept').value;
    STATE.minors = STATE.minors.filter(b => !isOwnMinorBranch(b, STATE.department));
    saveScopedProfile();
    renderMinorDropdowns();
    evaluateAndSave(true);
  });
  $('rm-acad-cat').addEventListener('change', () => {
    STATE.academic_category = $('rm-acad-cat').value || 'cat2';
    evaluateAndSave(true);
  });

  $('rm-add-done-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const cid = norm($('rm-add-done-input').value.trim());
    if (!cid) return;
    const tag = $('rm-add-done-tag').value || '';
    const idx = STATE.extra_completed.findIndex(x => norm(typeof x === 'object' ? (x.code || x.id) : x) === cid);
    if (idx >= 0) STATE.extra_completed[idx] = tag ? { code: cid, tag } : cid;
    else STATE.extra_completed.push(tag ? { code: cid, tag } : cid);
    if (tag) STATE.completed_tags[cid] = tag;
    $('rm-add-done-input').value = '';
    evaluateAndSave(true);
  });

  $('rm-toggle-cores').addEventListener('click', () => {
    SHOW_CORES_DONE = !SHOW_CORES_DONE;
    renderProfileCoresList();
  });

  $('rm-disc-toggle').addEventListener('click', () => {
    const open = !$('rm-disc-more').hidden;
    $('rm-disc-more').hidden = open;
    $('rm-disc-toggle').textContent = open ? 'Details' : 'Hide details';
  });

  ['rm-bank-q', 'rm-bank-term'].forEach(id => {
    $(id).addEventListener('input', renderBankList);
    $(id).addEventListener('change', renderBankList);
  });
}

/* ── API: Evaluate & Autosave ──────────────────────────────────── */
function activeGoals() {
  return { minors: STATE.minors.filter(Boolean).slice(0, MAX_MINORS) };
}

function buildPayload() {
  return {
    degree: STATE.degree,
    department: STATE.department,
    goals: activeGoals(),
    academic_category: STATE.academic_category,
    credit_targets: STATE.credit_targets,
    semesters_plan: STATE.semesters_plan,
    extra_completed: STATE.extra_completed,
    completed_assignments: STATE.completed_assignments,
    completed_tags: STATE.completed_tags,
    completed_minor_target: STATE.completed_minor_target,
    start_sem: STATE.start_sem,
  };
}

async function evaluateAndSave(triggerSave) {
  if (!STATE.department) {
    EVAL = null;
    renderAll();
    return;
  }
  const seq = ++evalSeq;
  try {
    const res = await postJSON('/api/roadmap/evaluate', buildPayload());
    if (seq !== evalSeq) return;
    EVAL = res;
    renderAll();
    maybeStartTourOrGhosts();
    if (triggerSave) scheduleAutoSave();
  } catch (e) {
    if (seq !== evalSeq) return;
    toast(e.message || 'Could not evaluate roadmap.');
  }
}

function scheduleAutoSave() {
  $('rm-save-state').textContent = 'Saving...';
  clearTimeout(autoSaveTimer);
  autoSaveTimer = setTimeout(saveRoadmap, 900);
}

async function saveRoadmap() {
  clearTimeout(autoSaveTimer);
  if (!STATE.department) return;
  try {
    await postJSON('/api/roadmap/save', buildPayload());
    $('rm-save-state').textContent = 'Saved';
  } catch (e) {
    $('rm-save-state').textContent = 'Not saved';
  }
}

/* ── Plan Mutations ────────────────────────────────────────────── */
function addCourseToSem(semKey, cid, tag) {
  if (!STATE.semesters_plan[semKey]) STATE.semesters_plan[semKey] = [];
  if (STATE.semesters_plan[semKey].some(x => norm(x.id || x.code) === cid)) {
    toast(`${cid} is already in Sem ${semKey}`);
    return;
  }
  let cleanTag = tag || '';
  if (/^minor\d+$/.test(cleanTag)) {
    const idx = Number(cleanTag.slice(5)) - 1;
    if (!STATE.minors[idx]) cleanTag = '';
  }
  STATE.semesters_plan[semKey].push({ id: cid, code: cid, tag: cleanTag });
  stopGhostSuggestions(false);
  evaluateAndSave(true);
}

function moveCourse(fromSem, toSem, cid, tag) {
  if (fromSem === toSem) return;
  if (fromSem && STATE.semesters_plan[fromSem]) {
    STATE.semesters_plan[fromSem] = STATE.semesters_plan[fromSem].filter(x => norm(x.id || x.code) !== cid);
  }
  if (!STATE.semesters_plan[toSem]) STATE.semesters_plan[toSem] = [];
  if (!STATE.semesters_plan[toSem].some(x => norm(x.id || x.code) === cid)) {
    STATE.semesters_plan[toSem].push({ id: cid, code: cid, tag: tag || '' });
  }
  evaluateAndSave(true);
}

function removeCourseFromSem(semKey, cid) {
  if (!STATE.semesters_plan[semKey]) return;
  STATE.semesters_plan[semKey] = STATE.semesters_plan[semKey].filter(x => norm(x.id || x.code) !== cid);
  evaluateAndSave(true);
}

function setPlannedCourseTag(semKey, cid, newTag) {
  const item = (STATE.semesters_plan[semKey] || []).find(x => norm(x.id || x.code) === cid);
  if (!item) return;
  item.tag = newTag;
  evaluateAndSave(true);
}

function setCompletedCourseChoice(cid, val) {
  if (val.startsWith('mb:')) {
    const branch = val.slice(3);
    STATE.completed_minor_target[cid] = branch;
    delete STATE.completed_tags[cid];
  } else {
    delete STATE.completed_minor_target[cid];
    STATE.completed_tags[cid] = val;
  }
  evaluateAndSave(true);
}

function assignDetectedMinor(branch) {
  if (!branch || isOwnMinorBranch(branch, STATE.department)) return;
  if (STATE.minors.includes(branch)) return;
  if (STATE.minors.length >= MAX_MINORS) {
    toast(`Up to ${MAX_MINORS} minors can be tracked at once.`);
    return;
  }
  STATE.minors.push(branch);
  renderMinorDropdowns();
  evaluateAndSave(true);
}

/* ── Strict 2-Method Search ────────────────────────────────────── */
function matchesSearch(c, rawQuery) {
  const q = rawQuery.trim();
  if (!q) return true;
  const qUpper = q.toUpperCase();
  const qNoSpace = qUpper.replace(/\s+/g, '');
  if (/^[A-Z]{2,4}$/.test(qUpper) && KNOWN_DEPTS.has(qUpper)) {
    return (c.dept || '').toUpperCase() === qUpper;
  }
  if (/^[A-Z]{2,5}\d/.test(qNoSpace)) {
    return (c.id || '').startsWith(qNoSpace);
  }
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const nameLower = String(c.name || '').toLowerCase();
  return words.every(w => nameLower.includes(w));
}

/* ── Rendering ─────────────────────────────────────────────────── */
function renderAll() {
  renderToolbarProfile();
  renderMinorDetailPop();
  const hasDept = Boolean(STATE.department && EVAL);
  $('rm-dept-prompt').hidden = hasDept;
  $('rm-strip').hidden = !hasDept;
  $('rm-spine').hidden = !hasDept;
  $('rm-board-scroll').hidden = !hasDept;
  if (!hasDept) {
    $('rm-detected-bar').hidden = true;
    hideMiniTimetable();
    return;
  }

  renderProfileCoresList();
  renderStrip();
  renderDetectedBar();
  renderSpine();
  renderTimeline();
  if (PINNED_TT_SEM) {
    renderMiniTimetable(PINNED_TT_SEM, true);
  } else if (HOVER_TT_SEM) {
    renderMiniTimetable(HOVER_TT_SEM, false);
  } else {
    hideMiniTimetable();
  }
  if (DRAWER_OPEN) {
    renderBankTabs();
    renderBankList();
  }
}

function renderDetectedBar() {
  const bar = $('rm-detected-bar');
  const detected = (EVAL && EVAL.detected_minors || []).filter(d => !d.is_selected);
  if (!detected.length) {
    bar.hidden = true;
    bar.innerHTML = '';
    return;
  }
  const canSet = STATE.minors.length < MAX_MINORS;
  const items = detected.map(d => {
    const potTxt = d.potential_count ? ` (+${d.potential_count} pot.)` : '';
    const dots = renderMinorDots(d.confirmed_count, d.planned_count, d.min_courses);
    const btn = canSet
      ? `<button type="button" class="rm-det-btn" data-set-minor="${esc(d.branch)}">Add as minor →</button>`
      : '';
    return `<span class="rm-det-item"><strong>${esc(d.short)}</strong> ${dots} <span>${d.confirmed_count}/${d.min_courses}${esc(potTxt)}</span> ${btn}</span>`;
  }).join('<span class="rm-det-sep">·</span>');
  bar.innerHTML = `<span class="rm-det-label">Detected minors:</span> ${items}`;
  bar.hidden = false;
  bar.querySelectorAll('[data-set-minor]').forEach(btn => {
    btn.addEventListener('click', () => assignDetectedMinor(btn.dataset.setMinor));
  });
}

function renderSpine() {
  const spine = $('rm-spine');
  const sems = (EVAL && EVAL.semesters) || [];
  if (!sems.length) { spine.hidden = true; return; }
  const firstFutureNum = (sems.find(s => !s.is_completed) || {}).num;
  spine.innerHTML = sems.map(sem => {
    const isDone = !!sem.is_completed;
    const isNow = !isDone && sem.num === firstFutureNum;
    const cls = isDone ? 'is-done' : (isNow ? 'is-now' : 'is-future');
    const selCls = PINNED_TT_SEM === sem.key ? ' is-selected' : '';
    const dotContent = isDone ? '✓' : '';
    return `
      <button type="button" class="rm-spine-node ${cls}${selCls}" data-spine-sem="${esc(sem.key)}" title="Jump to ${esc(sem.label)} and view weekly slots">
        <span class="rm-spine-dot">${dotContent}</span>
        <span class="rm-spine-lbl">${esc(sem.label)}</span>
        ${isNow ? '<span class="rm-spine-sub">Now</span>' : ''}
      </button>`;
  }).join('');
  spine.hidden = false;
  spine.querySelectorAll('[data-spine-sem]').forEach(btn => {
    btn.addEventListener('click', () => {
      const sk = btn.dataset.spineSem;
      const col = $('rm-timeline').querySelector(`.rm-col[data-sem="${sk}"]`);
      if (col) col.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
      PINNED_TT_SEM = (PINNED_TT_SEM === sk) ? null : sk;
      HOVER_TT_SEM = null;
      renderSpine();
      renderTimeline();
      if (PINNED_TT_SEM) renderMiniTimetable(PINNED_TT_SEM, true);
      else hideMiniTimetable();
    });
  });
}

function renderToolbarProfile() {
  const yos = EVAL && EVAL.meta ? `Year ${EVAL.meta.year_of_study}` : '';
  const deptTxt = STATE.department || 'Choose department';
  $('rm-profile-summary').innerHTML = [
    `<span class="rm-prof-sid">${esc(session.sid)}</span>`,
    yos ? `<span class="rm-prof-dot">·</span><span>${esc(yos)} ${esc(STATE.degree)}</span>` : `<span class="rm-prof-dot">·</span><span>${esc(STATE.degree)}</span>`,
    `<span class="rm-prof-dot">·</span><span class="rm-prof-dept">${esc(deptTxt)}</span>`,
  ].join('');
}

function renderProfileCoresList() {
  const cores = (EVAL && EVAL.completed && EVAL.completed.cores) || [];
  const fy = (EVAL && EVAL.completed && EVAL.completed.first_year) || [];
  const total = cores.length + fy.length;
  $('rm-toggle-cores').textContent = SHOW_CORES_DONE
    ? `Hide cores & 1st-year (${total})`
    : `Show cores & 1st-year (${total})`;
  $('rm-done-cores').hidden = !SHOW_CORES_DONE;
  const rows = [];
  if (cores.length) rows.push(`<div><strong>Cores (${cores.length}):</strong> ${esc(cores.map(c => c.code).join(', '))}</div>`);
  if (fy.length) rows.push(`<div><strong>1st-year (${fy.length}, excluded from electives):</strong> ${esc(fy.map(c => c.code).join(', '))}</div>`);
  $('rm-done-cores').innerHTML = rows.join('') || '<div>None recorded yet.</div>';
}

function renderMinorDetailPop() {
  const list = (EVAL && EVAL.minor_progress) || [];
  if (!list.length) {
    $('rm-minor-detail').innerHTML = `<div class="rm-minor-mini">Electives-only mode. Pick up to two minors to track compulsory and basket requirements.</div>`;
    return;
  }
  $('rm-minor-detail').innerHTML = list.map(mp => {
    const errs = [];
    if (mp.double_counted && mp.double_counted.length) errs.push(`Double-count: ${mp.double_counted.join(', ')}`);
    (mp.exclusions_hit || []).forEach(e => errs.push(e));
    const doneC = mp.done_courses != null ? mp.done_courses : 0;
    const planC = mp.planned_courses != null ? mp.planned_courses : Math.max(0, mp.total_courses - doneC);
    const dots = renderMinorDots(doneC, planC, mp.min_courses);
    return `<div class="rm-minor-mini">
      <div class="rm-minor-mini-head"><span>${esc(mp.short)} Minor</span><span>${mp.total_credits}/${mp.min_credits} cr</span></div>
      <div style="display:flex;align-items:center;gap:8px;margin-top:3px;">${dots}<span>${mp.total_courses}/${mp.min_courses} courses · ${mp.remaining_courses} remaining</span></div>
      ${errs.map(e => `<div class="rm-minor-mini-err">${esc(e)}</div>`).join('')}
    </div>`;
  }).join('');
}

function renderStrip() {
  const buckets = EVAL.tag_dissection || [];
  const honoursMandatory = Boolean(EVAL.meta && EVAL.meta.honours_mandatory);
  const barBuckets = buckets.filter(b => {
    if (b.required_credits === null || b.required_credits <= 0) return false;
    if (b.key === 'honours') {
      return honoursMandatory || b.total_count > 0 || b.blocked_count > 0 || b.is_custom;
    }
    return true;
  });
  const alcBucket = buckets.find(b => b.key === 'alc' && (b.total_count > 0 || b.blocked_count > 0));
  const s = EVAL.summary || {};
  const hasCustomTargets = buckets.some(b => b.is_custom);

  const segBarHtml = barBuckets.length ? `
    <div class="rm-deg-bar" role="img" aria-label="Degree progress by elective and minor category">
      ${barBuckets.map(b => {
        const req = b.required_credits || 1;
        const pctDone = Math.min(100, (b.done_credits / req) * 100);
        const pctPlan = Math.min(100 - pctDone, (b.planned_credits / req) * 100);
        const tip = `${b.label}: ${b.done_credits} done, ${b.planned_credits} planned of ${req} required credits`;
        return `<button type="button" class="rm-deg-seg" data-bd-toggle style="flex:${req} 1 0;--seg-color:${catColorVar(b.key)}" title="${esc(tip)}">
          <span class="rm-deg-fill-done" style="width:${pctDone}%"></span><span class="rm-deg-fill-plan" style="width:${pctPlan}%"></span>
        </button>`;
      }).join('')}
    </div>` : '';

  const legendItems = barBuckets.map(b => {
    const req = b.required_credits;
    const isMet = Boolean(req !== null && b.total_credits >= req);
    return `<button type="button" class="rm-leg-item${isMet ? ' is-met' : ''}" data-bd-toggle style="--seg-color:${catColorVar(b.key)}" title="${esc(b.label)}">
      <span class="rm-leg-swatch"></span>
      <span>${esc(shortBucketLabel(b))}</span>
      <span class="rm-leg-val">${b.total_credits}/${req} cr</span>
    </button>`;
  });
  if (alcBucket) {
    legendItems.push(`<button type="button" class="rm-leg-item" data-bd-toggle style="--seg-color:${catColorVar('alc')}" title="Additional Learning Courses">
      <span class="rm-leg-swatch"></span>
      <span>ALC</span>
      <span class="rm-leg-val">${alcBucket.total_credits} cr</span>
    </button>`);
  }

  const mProg = EVAL.minor_progress || [];
  const minorTrackersHtml = mProg.length ? `
    <div class="rm-minor-trackers">
      ${mProg.map(mp => {
        const doneC = mp.done_courses != null ? mp.done_courses : 0;
        const planC = mp.planned_courses != null ? mp.planned_courses : Math.max(0, mp.total_courses - doneC);
        const dots = renderMinorDots(doneC, planC, mp.min_courses);
        return `<div class="rm-mtrack-item${mp.complete ? ' is-done' : ''}" title="${esc(mp.short)} Minor: ${doneC} done, ${planC} planned of ${mp.min_courses} courses">
          <span class="rm-mtrack-name">${esc(mp.short)} Minor</span>
          ${dots}
          <span class="rm-mtrack-count">${mp.total_courses}/${mp.min_courses}</span>
        </div>`;
      }).join('')}
    </div>` : '';

  const conflictBtn = s.error > 0
    ? `<button type="button" class="rm-conflict-pill" id="rm-jump-conflict">${s.error} ${s.error === 1 ? 'conflict' : 'conflicts'} →</button>`
    : '';
  const warnTxt = s.warn > 0
    ? `<span class="rm-warn-pill">${s.warn} ${s.warn === 1 ? 'warning' : 'warnings'}</span>`
    : '';

  const breakdownHtml = SHOW_BREAKDOWN ? `
    <div class="rm-breakdown">
      ${buckets.map(b => {
        const req = b.required_credits;
        const valHtml = b.editable
          ? `<span class="rm-bd-val">${b.total_credits} / <input type="number" class="rm-bd-target-in" min="0" max="120" step="1" value="${esc(req !== null ? req : '')}" data-target-key="${esc(b.key)}" aria-label="${esc(b.label)} target credits"> cr</span>`
          : `<span class="rm-bd-val">${esc(req !== null ? `${b.total_credits} / ${req} cr` : `${b.total_credits} cr`)}</span>`;
        const courseList = b.courses.map(c => `${c.code} (${c.source})`).join(', ');
        return `<div class="rm-bd-item${b.met ? ' is-met' : ''}">
          <div class="rm-bd-head"><span><span class="rm-cat-dot" style="background:${catColorVar(b.key)};margin-right:5px;"></span>${esc(b.label)}</span>${valHtml}</div>
          <div class="rm-bd-sub">${b.done_credits} done · ${b.planned_credits} planned${b.blocked_count ? ` · ${b.blocked_count} excluded` : ''}</div>
          ${courseList ? `<div class="rm-bd-list">${esc(courseList)}</div>` : ''}
        </div>`;
      }).join('')}
      <div class="rm-bd-actions">
        <span>Edit Dept, STEM, HASMED, Open, or Honours targets to match your department's Courses of Study bulletin.</span>
        ${hasCustomTargets ? `<button type="button" class="rm-strip-link" id="rm-reset-targets">Reset defaults</button>` : ''}
      </div>
    </div>` : '';

  $('rm-strip').innerHTML = `
    <div class="rm-strip-row">
      <div class="rm-strip-items">
        <span class="rm-strip-label">Degree progress</span>
        <span class="rm-deg-key">
          <span class="rm-key-chip"><span class="rm-key-swatch rm-key-solid"></span>Done</span>
          <span class="rm-key-chip"><span class="rm-key-swatch rm-key-striped"></span>Planned</span>
          <span class="rm-key-chip"><span class="rm-key-swatch rm-key-empty"></span>Remaining</span>
        </span>
      </div>
      <div class="rm-strip-right">
        <span class="rm-strip-meta">${s.total_planned_credits || 0} cr planned</span>
        ${warnTxt}
        ${conflictBtn}
        <button type="button" class="rm-strip-link" id="rm-bd-btn">${SHOW_BREAKDOWN ? 'Hide breakdown' : 'Breakdown'}</button>
      </div>
    </div>
    ${segBarHtml}
    <div class="rm-deg-legend">${legendItems.join('')}</div>
    ${minorTrackersHtml}
    ${breakdownHtml}`;

  $('rm-strip').querySelectorAll('#rm-bd-btn, [data-bd-toggle]').forEach(el => {
    el.addEventListener('click', () => { SHOW_BREAKDOWN = !SHOW_BREAKDOWN; renderStrip(); });
  });
  $('rm-strip').querySelectorAll('[data-target-key]').forEach(inp => {
    inp.addEventListener('change', () => {
      const k = inp.dataset.targetKey;
      const raw = inp.value.trim();
      if (raw === '') {
        delete STATE.credit_targets[k];
      } else {
        const n = Math.max(0, Math.min(120, Math.round(Number(raw))));
        if (Number.isFinite(n)) STATE.credit_targets[k] = n;
      }
      evaluateAndSave(true);
    });
  });
  const resetTargetsBtn = $('rm-reset-targets');
  if (resetTargetsBtn) {
    resetTargetsBtn.addEventListener('click', () => {
      STATE.credit_targets = {};
      evaluateAndSave(true);
    });
  }
  const jump = $('rm-jump-conflict');
  if (jump) jump.addEventListener('click', jumpToConflict);
}

function jumpToConflict() {
  const el = $('rm-timeline').querySelector('.rm-card.st-error');
  if (!el) return;
  el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
  el.classList.remove('flash-ring');
  void el.offsetWidth;
  el.classList.add('flash-ring');
}

function renderTimeline() {
  const sems = EVAL.semesters || [];
  const doneSems = sems.filter(s => s.is_completed);
  const firstFutureNum = (sems.find(s => !s.is_completed) || {}).num;
  const scaleMax = Math.max(54, (EVAL.meta && EVAL.meta.academic_category_max) || 54, ...sems.map(s => s.total_credits || 0));

  $('rm-timeline').innerHTML = sems.map(sem => {
    const isDone = !!sem.is_completed;
    const isUpNext = !isDone && sem.num === firstFutureNum && doneSems.length > 0;
    const coresOpen = !!OPEN_SEM_CORES[sem.key];
    const hasTtClash = (sem.timetable_clashes || []).length > 0;
    const ttActive = PINNED_TT_SEM === sem.key;
    const coreCr = sem.core_credits || 0;
    const minorCr = sem.minor_credits || 0;
    const elecCr = sem.elective_credits != null ? sem.elective_credits : Math.max(0, (sem.done_credits || 0) + (sem.planned_credits || 0) - minorCr);
    const corePct = Math.min(100, (coreCr / scaleMax) * 100);
    const elecPct = Math.min(100 - corePct, (elecCr / scaleMax) * 100);
    const minorPct = Math.min(100 - corePct - elecPct, (minorCr / scaleMax) * 100);
    const capPct = (!isDone && sem.max_allowed_credits) ? Math.min(100, (sem.max_allowed_credits / scaleMax) * 100) : null;
    const loadTip = `Core ${coreCr} cr · Elective ${elecCr} cr · Minor ${minorCr} cr (scale ${scaleMax} cr)`;
    const loadBarHtml = `
      <div class="rm-load-bar" title="${esc(loadTip)}">
        <div class="rm-load-track">
          <span class="rm-load-core" style="width:${corePct}%"></span>
          <span class="rm-load-elec" style="width:${elecPct}%"></span>
          <span class="rm-load-minor" style="width:${minorPct}%"></span>
        </div>
        ${capPct !== null ? `<span class="rm-load-cap-tick${sem.credit_status === 'overload' ? ' is-over' : ''}" style="left:${capPct}%" title="Max allowed: ${sem.max_allowed_credits} cr"></span>` : ''}
      </div>
      ${sem.total_credits > 0 ? `<div class="rm-load-meta"><span>${coreCr}C · ${elecCr}E · ${minorCr}M</span><span>${!isDone && sem.max_allowed_credits ? `cap ${sem.max_allowed_credits}` : ''}</span></div>` : ''}`;
    const crCls = sem.credit_status === 'overload'
      ? ' cr-overload'
      : (sem.credit_status === 'heavy' ? ' cr-heavy' : (sem.credit_status === 'underload' ? ' cr-under' : ''));
    const crLabel = sem.credit_status === 'overload'
      ? `${sem.total_credits} cr · max ${sem.max_allowed_credits}`
      : (sem.credit_status === 'heavy'
        ? `${sem.total_credits} cr · heavy`
        : (sem.credit_status === 'underload' ? `${sem.total_credits} cr · <18 min` : `${sem.total_credits} cr`));
    const crTitle = sem.credit_status === 'overload'
      ? `Exceeds maximum allowed load of ${sem.max_allowed_credits} cr (Sec. 5.2).`
      : (sem.credit_status === 'underload'
        ? 'Below 18 cr minimum semester load.'
        : (sem.credit_status === 'heavy'
          ? 'Above 36 credits (heavy semester load). Blocked courses are excluded.'
          : (sem.blocked_count ? `${sem.blocked_count} conflicting course(s) excluded from credit total` : 'Total semester credits')));
    const semWarningsHtml = (sem.warnings || []).map(w =>
      `<div class="rm-sem-warn${sem.credit_status === 'overload' && w.startsWith('Exceeds') ? ' is-err' : ''}">${esc(w)}</div>`
    ).join('');

    const coresHtml = sem.cores.length ? `
      <div>
        <button type="button" class="rm-cores-toggle" data-toggle-core="${esc(sem.key)}">
          <span>${sem.cores.length} core ${sem.cores.length === 1 ? 'course' : 'courses'} · ${sem.core_credits} cr</span>
          <i class="ti ti-chevron-${coresOpen ? 'up' : 'down'}"></i>
        </button>
        ${coresOpen ? `<div class="rm-cores-list">${sem.cores.map(c =>
          `<div class="rm-core-row" title="${esc(c.name)}">
            <span><span class="rm-core-code">${esc(c.code)}</span></span>
            <span class="rm-core-slot">${esc(c.slot)} · ${c.credits} cr</span>
          </div>`).join('')}</div>` : ''}
      </div>` : '';

    const doneCards = (sem.completed_courses || []).map(c => {
      let potNote = '';
      if (c.is_potential_minor && (c.potential_minor_shorts || []).length) {
        potNote = `<div class="rm-pot-note"><em>Potential minor course</em> · choose ${esc(c.potential_minor_shorts.join(' or '))}</div>`;
      }
      const tagWarn = c.tag_warning ? `<div class="rm-done-warn">${esc(c.tag_warning)}</div>` : '';
      const ck = catKey(c.tag);
      return `
        <div class="rm-done-card" data-cat="${ck}">
          <div class="rm-done-top">
            <span class="rm-done-code">${esc(c.code)}</span>
            <span class="rm-card-actions"><span class="rm-cat-dot" style="background:${catColorVar(ck)}"></span>${renderCompletedTagSelectHTML(c)}</span>
          </div>
          <div class="rm-done-name">${esc(c.name)}</div>
          ${potNote}${tagWarn}
        </div>`;
    }).join('');

    const openSems = (EVAL.semesters || []).filter(s => !s.is_completed);
    const planCards = (sem.planned || []).map(card => {
      const notes = (card.issues || []).map(iss =>
        `<div class="rm-card-note sev-${iss.severity}">${esc(iss.message)}</div>`
      ).join('');
      const exclNote = card.status === 'error'
        ? `<div class="rm-excluded-note">Excluded from credit total</div>`
        : '';
      const ck = catKey(card.tag);
      const moveOpts = openSems.length > 1
        ? `<select class="rm-card-move" data-move="${esc(sem.key)}|${esc(card.id)}|${esc(card.tag)}" aria-label="Move ${esc(card.code)} to semester" title="Move to another semester">
             <option value="">Move</option>
             ${openSems.filter(s => s.key !== sem.key).map(s => `<option value="${esc(s.key)}">Sem ${s.num}</option>`).join('')}
           </select>`
        : '';
      return `
        <div class="rm-card st-${card.status}" data-cat="${ck}" draggable="true" data-cid="${esc(card.id)}" data-tag="${esc(card.tag)}" data-from="${esc(sem.key)}">
          <div class="rm-card-top">
            <span class="rm-card-code">${esc(card.code)} <button type="button" class="rm-info-btn" data-info-code="${esc(card.id)}" data-info-sem="${esc(sem.rule_sem_key || '')}" title="View course details & grading stats" aria-label="Details for ${esc(card.code)}"><i class="ti ti-info-circle"></i></button></span>
            <span class="rm-card-actions">
              <span class="rm-cat-dot" style="background:${catColorVar(ck)}"></span>
              ${moveOpts}
              ${renderPlannedTagSelectHTML(card.tag || 'ie', `${sem.key}|${card.id}`)}
              <button type="button" class="rm-card-del" data-del="${esc(sem.key)}|${esc(card.id)}" aria-label="Remove ${esc(card.code)}">&times;</button>
            </span>
          </div>
          <div class="rm-card-name">${esc(card.name)}</div>
          <div class="rm-card-meta">${card.credits} cr · Slot ${esc(card.slot)}</div>
          ${notes}${exclNote}
        </div>`;
    }).join('');

    // Ghost suggestion cards (NO rotating icon; cycles smoothly through Top 5)
    const ghostCards = (GHOST_ACTIVE && !GHOST_DISMISSED)
      ? (EVAL.suggestions || [])
          .filter(g => g.sem_key === sem.key && GHOST_REVEALED.has(g.key))
          .map(g => {
            const cands = g.candidates || [];
            if (!cands.length) return '';
            const c = cands[GHOST_ROT_IDX % cands.length];
            const isMinor = Boolean(g.is_minor || String(g.key || '').startsWith('minor'));
            return `
              <div class="rm-ghost-card${isMinor ? ' is-minor' : ''}" data-ghost-key="${esc(g.key)}">
                <div class="rm-ghost-head">
                  <span>${esc(g.label)}</span>
                  <button type="button" class="rm-ghost-mini-btn" data-ghost-dismiss aria-label="Dismiss suggestions">&times;</button>
                </div>
                <div class="rm-ghost-code">${esc(c.code)}</div>
                <div class="rm-ghost-name">${esc(c.name)}</div>
                <div class="rm-ghost-foot">
                  <span>${c.credits} cr · Slot ${esc(c.slot)}</span>
                  <button type="button" class="rm-ghost-add" data-ghost-add="${esc(sem.key)}|${esc(c.id)}|${esc(c.tag)}">+ Add</button>
                </div>
              </div>`;
          }).join('')
      : '';

    const content = (doneCards + planCards + ghostCards) || (isDone ? '' : `<div class="rm-drop-empty">Drop courses here</div>`);

    return `
      <div class="rm-col${isDone ? ' rm-col-done' : ''}" data-sem="${esc(sem.key)}">
        <div class="rm-col-head" data-tt-hover="${esc(sem.key)}">
          <div>
            <div class="rm-col-title-row">
              <span class="rm-col-title">${esc(sem.label)}${isDone ? ' · Done' : ''}</span>
              ${isUpNext ? '<span class="rm-now-tag">Now</span>' : ''}
            </div>
            <div class="rm-col-sub">${esc(sem.sublabel)}</div>
          </div>
          <span class="rm-col-head-right">
            <span class="rm-col-cr${crCls}" title="${esc(crTitle)}">${esc(crLabel)}</span>
            <button type="button" class="rm-tt-btn${ttActive ? ' is-active' : ''}${hasTtClash ? ' has-clash' : ''}" data-tt-sem="${esc(sem.key)}" aria-label="Weekly timetable for ${esc(sem.label)}" title="${hasTtClash ? 'Slot clash detected! Click to pin weekly timetable' : 'Click to pin weekly timetable'}"><i class="ti ti-calendar-time"></i></button>
          </span>
        </div>
        ${loadBarHtml}
        ${semWarningsHtml}
        ${coresHtml}
        <div class="rm-dropzone" data-drop-sem="${esc(sem.key)}">${content}</div>
      </div>`;
  }).join('');

  wireBoardEvents();
}

function wireBoardEvents() {
  const root = $('rm-timeline');
  root.querySelectorAll('[data-toggle-core]').forEach(btn => {
    btn.addEventListener('click', () => {
      const k = btn.dataset.toggleCore;
      OPEN_SEM_CORES[k] = !OPEN_SEM_CORES[k];
      renderTimeline();
    });
  });
  root.querySelectorAll('[data-tag-done-card]').forEach(sel => {
    sel.addEventListener('change', (e) => {
      e.stopPropagation();
      setCompletedCourseChoice(sel.dataset.tagDoneCard, sel.value);
    });
  });
  root.querySelectorAll('[data-tag-plan]').forEach(sel => {
    sel.addEventListener('change', (e) => {
      e.stopPropagation();
      const [sk, cid] = sel.dataset.tagPlan.split('|');
      setPlannedCourseTag(sk, cid, sel.value);
    });
  });
  root.querySelectorAll('[data-del]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const [sk, cid] = btn.dataset.del.split('|');
      removeCourseFromSem(sk, cid);
    });
  });
  root.querySelectorAll('[data-ghost-add]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const [sk, cid, tag] = btn.dataset.ghostAdd.split('|');
      addCourseToSem(sk, cid, tag);
    });
  });
  root.querySelectorAll('[data-tt-sem]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const sk = btn.dataset.ttSem;
      PINNED_TT_SEM = (PINNED_TT_SEM === sk) ? null : sk;
      HOVER_TT_SEM = null;
      renderSpine();
      renderTimeline();
      if (PINNED_TT_SEM) renderMiniTimetable(PINNED_TT_SEM, true);
      else hideMiniTimetable();
    });
  });

  root.querySelectorAll('[data-tt-hover]').forEach(head => {
    const sk = head.dataset.ttHover;
    head.addEventListener('mouseenter', () => {
      if (DRAG_PAYLOAD || PINNED_TT_SEM) return;
      clearTimeout(ttHoverTimer);
      ttHoverTimer = setTimeout(() => {
        if (DRAG_PAYLOAD || PINNED_TT_SEM) return;
        HOVER_TT_SEM = sk;
        renderMiniTimetable(sk, false);
      }, 180);
    });
    head.addEventListener('mouseleave', () => {
      clearTimeout(ttHoverTimer);
      if (PINNED_TT_SEM) return;
      HOVER_TT_SEM = null;
      hideMiniTimetable();
    });
  });

  root.querySelectorAll('[data-ghost-dismiss]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      GHOST_DISMISSED = true;
      stopGhostSuggestions(false);
    });
  });

  root.querySelectorAll('[data-info-code]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      openCourseDetails(btn.dataset.infoCode, btn.dataset.infoSem || '');
    });
  });

  root.querySelectorAll('[data-move]').forEach(sel => {
    sel.addEventListener('change', (e) => {
      e.stopPropagation();
      const toSem = sel.value;
      if (!toSem) return;
      const [fromSem, cid, tag] = sel.dataset.move.split('|');
      sel.value = '';
      moveCourse(fromSem, toSem, cid, tag);
    });
  });

  root.querySelectorAll('.rm-card[draggable="true"]').forEach(el => {
    el.addEventListener('dragstart', (e) => {
      stopGhostSuggestions(false);
      DRAG_PAYLOAD = { id: el.dataset.cid, tag: el.dataset.tag, fromSem: el.dataset.from };
      el.classList.add('is-dragging');
      e.dataTransfer.setData('text/plain', JSON.stringify(DRAG_PAYLOAD));
      e.dataTransfer.effectAllowed = 'move';
    });
    el.addEventListener('dragend', () => el.classList.remove('is-dragging'));
  });

  root.querySelectorAll('.rm-col').forEach(col => {
    const semKey = col.dataset.sem;
    col.addEventListener('dragover', (e) => { e.preventDefault(); col.classList.add('is-drag-over'); });
    col.addEventListener('dragleave', (e) => { if (!col.contains(e.relatedTarget)) col.classList.remove('is-drag-over'); });
    col.addEventListener('drop', (e) => {
      e.preventDefault();
      col.classList.remove('is-drag-over');
      let payload = DRAG_PAYLOAD;
      if (!payload) {
        try { payload = JSON.parse(e.dataTransfer.getData('text/plain')); } catch (err) { return; }
      }
      DRAG_PAYLOAD = null;
      if (!payload || !payload.id) return;
      if (payload.fromSem) moveCourse(payload.fromSem, semKey, payload.id, payload.tag);
      else addCourseToSem(semKey, payload.id, payload.tag);
    });
  });
}

/* ── Floating Weekly Mini Timetable ────────────────────────────── */
function hideMiniTimetable() {
  const panel = $('rm-tt-panel');
  if (panel) {
    panel.hidden = true;
    panel.classList.remove('is-pinned', 'is-hover-only');
  }
}

function layoutDayBlocks(blocks) {
  const sorted = blocks.slice().sort((a, b) => a.start - b.start || a.end - b.end);
  const clusters = [];
  let curCluster = [];
  let clusterEnd = -1;
  for (const b of sorted) {
    if (!curCluster.length || b.start < clusterEnd) {
      curCluster.push(b);
      clusterEnd = Math.max(clusterEnd, b.end);
    } else {
      clusters.push(curCluster);
      curCluster = [b];
      clusterEnd = b.end;
    }
  }
  if (curCluster.length) clusters.push(curCluster);

  for (const cl of clusters) {
    const colEnds = [];
    for (const b of cl) {
      let idx = colEnds.findIndex(endT => endT <= b.start);
      if (idx === -1) {
        idx = colEnds.length;
        colEnds.push(b.end);
      } else {
        colEnds[idx] = b.end;
      }
      b._col = idx;
    }
    const cols = Math.max(1, colEnds.length);
    for (const b of cl) b._cols = cols;
  }
  return sorted;
}

function renderMiniTimetable(semKey, isPinned) {
  const panel = $('rm-tt-panel');
  const sem = ((EVAL && EVAL.semesters) || []).find(s => s.key === semKey);
  if (!panel || !sem) { hideMiniTimetable(); return; }

  const entries = sem.timetable || [];
  const tbd = [];
  const byDay = [[], [], [], [], []];
  let minMin = 480;   // 8:00
  let maxMin = 1080;  // 18:00

  for (const e of entries) {
    const ms = e.meetings || [];
    if (!ms.length) {
      tbd.push(e.code);
      continue;
    }
    for (const m of ms) {
      if (m.day >= 0 && m.day < 5) {
        minMin = Math.min(minMin, m.start);
        maxMin = Math.max(maxMin, m.end);
        byDay[m.day].push({
          code: e.code,
          name: e.name,
          category: e.category,
          slot: e.slot,
          start: m.start,
          end: m.end,
          clash: !!m.clash,
        });
      }
    }
  }

  const span = Math.max(60, maxMin - minMin);
  const ticks = [];
  for (let t = Math.ceil(minMin / 120) * 120; t <= maxMin; t += 120) {
    const pct = ((t - minMin) / span) * 100;
    const hr = Math.floor(t / 60);
    const lbl = hr === 12 ? '12p' : (hr > 12 ? `${hr - 12}p` : `${hr}a`);
    ticks.push(`<span class="rm-tt-tick" style="top:${pct}%">${lbl}</span>`);
  }

  const dayColsHtml = byDay.map(dayBlocks => {
    const laid = layoutDayBlocks(dayBlocks);
    const blocksHtml = laid.map(b => {
      const top = ((b.start - minMin) / span) * 100;
      const height = Math.max(7, ((b.end - b.start) / span) * 100);
      const w = 100 / b._cols;
      const left = b._col * w;
      const shortCode = b.code.replace(/\s+/g, '');
      const tip = `${b.code}: ${b.name} (Slot ${b.slot}${b.clash ? ', CLASH' : ''})`;
      return `<div class="rm-tt-block${b.clash ? ' is-clash' : ''}" style="top:${top}%;height:${height}%;left:${left}%;width:calc(${w}% - 1px);--blk-color:${catColorVar(b.category)}" title="${esc(tip)}">${esc(shortCode)}</div>`;
    }).join('');
    return `<div class="rm-tt-col">${blocksHtml}</div>`;
  }).join('');

  const clashes = sem.timetable_clashes || [];
  const clashHtml = clashes.length
    ? `<div class="rm-tt-clashes"><strong>Clashes:</strong> ${esc(clashes.map(c => `${c.a} / ${c.b} (${DAY_SHORT[c.day]})`).join(', '))}</div>`
    : '';
  const tbdHtml = tbd.length
    ? `<div class="rm-tt-tbd">No slot / TBD: ${esc(tbd.join(', '))}</div>`
    : '';
  const totalScheduled = byDay.reduce((acc, d) => acc + d.length, 0);

  panel.classList.toggle('is-pinned', isPinned);
  panel.classList.toggle('is-hover-only', !isPinned);
  panel.innerHTML = `
    <div class="rm-tt-head">
      <div><span class="rm-tt-title">${esc(sem.label)} timetable</span><span class="rm-tt-sub">${esc(sem.sublabel)}</span></div>
      ${isPinned ? `<button type="button" class="rm-tt-close" id="rm-tt-close" aria-label="Close timetable">&times;</button>` : ''}
    </div>
    ${totalScheduled ? `
      <div class="rm-tt-days"><span></span>${DAY_SHORT.map(d => `<span>${d}</span>`).join('')}</div>
      <div class="rm-tt-grid">
        <div class="rm-tt-axis">${ticks.join('')}</div>
        ${dayColsHtml}
      </div>` : `<div class="rm-tt-empty">No scheduled slots in ${esc(sem.label)} yet.</div>`}
    ${clashHtml}
    ${tbdHtml}`;
  panel.hidden = false;

  const closeBtn = $('rm-tt-close');
  if (closeBtn) {
    closeBtn.addEventListener('click', () => {
      PINNED_TT_SEM = null;
      HOVER_TT_SEM = null;
      hideMiniTimetable();
      renderSpine();
      renderTimeline();
    });
  }
}

/* ── Course Picker Drawer ──────────────────────────────────────── */
function renderBankTabs() {
  const tabs = [];
  STATE.minors.forEach((br, idx) => {
    if (br) tabs.push({ id: `minor${idx + 1}`, label: (MINORS_BY_BRANCH[br] || {}).short || `Minor ${idx + 1}` });
  });
  if (STATE.department && DEPT_TO_PREFIXES[STATE.department]) {
    tabs.push({ id: 'dept', label: `Dept (${DEPT_TO_PREFIXES[STATE.department][0]})` });
  }
  tabs.push({ id: 'hasmed', label: 'HASMED' });
  tabs.push({ id: 'electives', label: 'All' });
  tabs.push({ id: 'favs', label: `Favs (${FAV_IDS.size})` });

  if (!tabs.some(t => t.id === ACTIVE_BANK_TAB)) ACTIVE_BANK_TAB = tabs[0].id;
  $('rm-bank-tabs').innerHTML = tabs.map(t =>
    `<button type="button" class="rm-btab${t.id === ACTIVE_BANK_TAB ? ' is-on' : ''}" data-btab="${t.id}" role="tab">${esc(t.label)}</button>`).join('');
  $('rm-bank-tabs').querySelectorAll('[data-btab]').forEach(btn => {
    btn.addEventListener('click', () => { ACTIVE_BANK_TAB = btn.dataset.btab; renderBankTabs(); renderBankList(); });
  });
}

function renderBankList() {
  const qRaw = $('rm-bank-q').value;
  const termF = $('rm-bank-term').value;
  const doneSet = new Set([
    ...((EVAL && EVAL.completed && EVAL.completed.cores) || []).map(c => c.id),
    ...((EVAL && EVAL.completed && EVAL.completed.first_year) || []).map(c => c.id),
    ...((EVAL && EVAL.completed && EVAL.completed.electives_and_minors) || []).map(c => c.id),
  ]);
  const coreSet = new Set([
    ...((EVAL && EVAL.completed && EVAL.completed.cores) || []).map(c => c.id),
    ...((EVAL && EVAL.semesters) || []).flatMap(s => (s.cores || []).map(c => c.id)),
  ]);
  const placedIn = {};
  Object.entries(STATE.semesters_plan).forEach(([sk, arr]) => {
    (arr || []).forEach(it => { placedIn[norm(it.id || it.code)] = sk; });
  });

  let items = [];
  let defaultTag = '';
  const minorTabMatch = /^minor(\d+)$/.exec(ACTIVE_BANK_TAB);
  if (minorTabMatch && STATE.minors[Number(minorTabMatch[1]) - 1]) {
    const br = STATE.minors[Number(minorTabMatch[1]) - 1];
    defaultTag = ACTIVE_BANK_TAB;
    items = ((MINORS_BY_BRANCH[br] || {}).courses || []).map(x => Object.assign({}, COURSE_BY_ID[x.id] || {}, x));
  } else if (ACTIVE_BANK_TAB === 'dept' && STATE.department && DEPT_TO_PREFIXES[STATE.department]) {
    defaultTag = 'de';
    const prefs = new Set(DEPT_TO_PREFIXES[STATE.department]);
    items = ALL_COURSES.filter(c => prefs.has(String(c.dept || '').toUpperCase()) && !coreSet.has(c.id));
  } else if (ACTIVE_BANK_TAB === 'hasmed') {
    defaultTag = 'hasmed';
    items = ALL_COURSES.filter(c => c.category === 'hasmed' || HASMED_PREFIXES.has(String(c.dept || '').toUpperCase()));
  } else if (ACTIVE_BANK_TAB === 'favs') {
    items = ALL_COURSES.filter(c => FAV_IDS.has(c.id));
  } else {
    items = ALL_COURSES;
  }

  items = items.filter(c => {
    const terms = c.terms || c.terms_offered || [];
    if (termF !== 'all' && !terms.includes(termF)) return false;
    return matchesSearch(c, qRaw);
  });

  $('rm-bank-count').textContent = `${items.length}`;
  const shown = items.slice(0, 120);
  const sems = ((EVAL && EVAL.meta && EVAL.meta.semesters) || []).filter(s => !s.is_completed);
  const semOpts = `<option value="">+ Sem</option>` + sems.map(s => `<option value="${s.key}">Sem ${s.num}</option>`).join('');

  if (!shown.length) {
    $('rm-bank-list').innerHTML = `<div class="rm-bank-empty">No matching courses. Try a dept code (CS) or course name.</div>`;
    return;
  }

  $('rm-bank-list').innerHTML = shown.map(c => {
    const isDone = doneSet.has(c.id);
    const placedSem = placedIn[c.id];
    const terms = c.terms || c.terms_offered || [];
    const termTxt = terms.includes('Autumn') && terms.includes('Spring') ? 'Both' : (terms[0] ? terms[0].slice(0, 3) : '');
    const slotTxt = [c.aut_slot ? `A:${c.aut_slot}` : '', c.spr_slot ? `S:${c.spr_slot}` : ''].filter(Boolean).join(' ');
    const state = isDone ? ' · Done' : (placedSem ? ` · Sem ${placedSem}` : '');
    return `<div class="rm-bitem${isDone ? ' is-done' : ''}" draggable="true" data-cid="${esc(c.id)}" data-tag="${defaultTag}">
      <div class="rm-bitem-top">
        <span class="rm-bitem-code">${esc(c.code)} <button type="button" class="rm-info-btn" data-info-code="${esc(c.id)}" data-info-sem="${terms.includes('Spring') ? '2026-spring' : (terms.includes('Autumn') ? '2026-autumn' : '')}" title="View course details & grading stats" aria-label="Details for ${esc(c.code)}"><i class="ti ti-info-circle"></i></button></span>
        <select class="rm-bitem-add" data-add-cid="${esc(c.id)}" data-add-tag="${defaultTag}" aria-label="Add ${esc(c.code)}">${semOpts}</select>
      </div>
      <div class="rm-bitem-name">${esc(c.name)}</div>
      <div class="rm-bitem-meta">${c.credits || 6} cr${termTxt ? ` · ${termTxt}` : ''}${slotTxt ? ` · ${esc(slotTxt)}` : ''}${state}</div>
    </div>`;
  }).join('') + (items.length > 120 ? `<div class="rm-bank-empty">Showing 120 of ${items.length}. Narrow search to see more.</div>` : '');

  $('rm-bank-list').querySelectorAll('[draggable="true"]').forEach(el => {
    el.addEventListener('dragstart', (e) => {
      DRAG_PAYLOAD = { id: el.dataset.cid, tag: el.dataset.tag, fromSem: null };
      e.dataTransfer.setData('text/plain', JSON.stringify(DRAG_PAYLOAD));
      e.dataTransfer.effectAllowed = 'copyMove';
    });
  });
  $('rm-bank-list').querySelectorAll('[data-info-code]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      openCourseDetails(btn.dataset.infoCode, btn.dataset.infoSem || '');
    });
  });
  $('rm-bank-list').querySelectorAll('[data-add-cid]').forEach(sel => {
    sel.addEventListener('change', () => {
      if (!sel.value) return;
      addCourseToSem(sel.value, sel.dataset.addCid, sel.dataset.addTag);
      sel.value = '';
    });
  });
}

/* ── Ghost Suggestions & Animated Cursor Drop (Top-5, 3.8s cycle) ─ */
function wireIdleTracker() {
  const onActivity = (e) => {
    if (e && e.target && e.target.closest && e.target.closest('.rm-ghost-card')) return;
    resetIdleTimer();
  };
  ['pointerdown', 'keydown', 'input', 'change'].forEach(ev => {
    document.addEventListener(ev, onActivity, { passive: true });
  });
}

function resetIdleTimer() {
  clearTimeout(idleTimer);
  if (GHOST_DISMISSED || DRAWER_OPEN || !STATE.department) return;
  idleTimer = setTimeout(() => {
    if (!DRAWER_OPEN && !GHOST_DISMISSED && EVAL && (EVAL.suggestions || []).length) {
      startGhostSuggestions(true);
    }
  }, IDLE_MS);
}

function stopGhostSuggestions(keepDismissed) {
  cursorSeq++;
  clearTimeout(rotateTimer);
  GHOST_ACTIVE = false;
  GHOST_REVEALED.clear();
  if (keepDismissed) GHOST_DISMISSED = true;
  const cur = $('rm-ghost-cursor');
  if (cur) cur.hidden = true;
  if (EVAL && STATE.department) renderTimeline();
  resetIdleTimer();
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

async function startGhostSuggestions(animateCursor) {
  const groups = (EVAL && EVAL.suggestions) || [];
  if (!groups.length || DRAWER_OPEN) return;

  const mySeq = ++cursorSeq;
  GHOST_ACTIVE = true;
  GHOST_REVEALED.clear();
  clearTimeout(rotateTimer);
  renderTimeline();

  const cur = $('rm-ghost-cursor');
  const chip = $('rm-ghost-cursor-chip');
  const startEl = $('rm-drawer-btn');

  if (!animateCursor || REDUCED_MOTION || !startEl) {
    groups.forEach(g => GHOST_REVEALED.add(g.key));
    renderTimeline();
  } else {
    const startRect = startEl.getBoundingClientRect();
    const sx = startRect.left + startRect.width / 2;
    const sy = startRect.top + startRect.height / 2;

    for (const g of groups) {
      if (mySeq !== cursorSeq) return;
      const cand = (g.candidates || [])[GHOST_ROT_IDX % (g.candidates || [1]).length];
      if (!cand) continue;
      const col = $('rm-timeline').querySelector(`.rm-col[data-sem="${g.sem_key}"]`);
      if (!col) { GHOST_REVEALED.add(g.key); renderTimeline(); continue; }

      const dz = col.querySelector('.rm-dropzone') || col;
      const tr = dz.getBoundingClientRect();
      const tx = tr.left + tr.width * 0.48;
      const ty = tr.top + Math.min(110, Math.max(36, tr.height * 0.35));

      chip.textContent = cand.code;
      cur.style.transition = 'none';
      cur.style.transform = `translate(${sx}px, ${sy}px)`;
      cur.style.opacity = '1';
      cur.hidden = false;
      void cur.offsetWidth;

      cur.style.transition = 'transform 680ms cubic-bezier(0.22, 1, 0.36, 1), opacity 250ms ease';
      cur.style.transform = `translate(${tx}px, ${ty}px)`;
      await sleep(720);
      if (mySeq !== cursorSeq) return;

      GHOST_REVEALED.add(g.key);
      renderTimeline();
      cur.style.opacity = '0';
      await sleep(220);
    }
    cur.hidden = true;
  }

  const scheduleRotate = () => {
    clearTimeout(rotateTimer);
    rotateTimer = setTimeout(() => {
      if (!GHOST_ACTIVE || GHOST_DISMISSED || mySeq !== cursorSeq) return;
      GHOST_ROT_IDX = (GHOST_ROT_IDX + 1) % 5;
      renderTimeline();
      scheduleRotate();
    }, ROTATE_MS);
  };
  scheduleRotate();
}

/* ── Roadmap Animated Spotlight Tour (matches Recommender style) ─ */
const RM_TOUR_STEPS = [
  {
    target: null,
    title: 'Welcome to the Roadmap Planner',
    text: 'Plan minors, electives, and future semesters in one calm board. Everything checks prerequisites, restrictions, and clashes automatically and saves to your roll number.',
  },
  {
    target: '#rm-profile-btn',
    title: 'Profile & credit cap',
    text: 'Switch your degree, department, or academic standing cap (54 cr standard), view past cores, or manually add completed electives.',
  },
  {
    target: '#rm-strip',
    title: 'Degree progress & minor steps',
    text: 'One segmented bar tracks every category (solid = done, striped = planned, empty = remaining), plus 5-dot minor step trackers. Click Breakdown to edit your department credit targets.',
  },
  {
    target: '#rm-spine',
    title: 'Semester timeline',
    text: 'Checkmarks mark completed semesters, the highlighted dot shows Now, and hollow circles are future terms. Click any semester to jump straight to it and pin its weekly slots.',
  },
  {
    target: '#rm-minors-btn',
    title: 'Single or multiple minors',
    text: 'Pick your specific minor(s) outside your major discipline (or click "Add as minor") so courses track separately under each minor with basket and double-counting rules.',
  },
  {
    target: '#rm-drawer-btn',
    title: 'Add courses your way',
    text: 'Open the course picker to filter by Minor, your Dept, HASMED, All, or Favourites. Tap + Sem or Move on mobile, or drag courses straight into any semester on desktop.',
  },
  {
    target: '.rm-tt-btn',
    title: 'Weekly slot timetable',
    text: 'Hover any semester header or click the calendar icon to preview the Mon to Fri slot grid and spot clashes immediately.',
  },
];

let _rmTour = null;

function startRoadmapTour(markSeenOnClose, onDone) {
  if (_rmTour) return;
  const appEl = $('rm-app');
  if (!appEl || appEl.hidden) { if (onDone) onDone(); return; }

  const steps = RM_TOUR_STEPS.filter(s => {
    if (!s.target) return true;
    const el = document.querySelector(s.target);
    const r = el && el.getBoundingClientRect();
    return r && r.width > 0 && r.height > 0;
  });
  if (!steps.length) { if (onDone) onDone(); return; }

  stopGhostSuggestions(false);
  closePopovers();

  const shield = document.createElement('div'); shield.className = 'tour-shield';
  const spot = document.createElement('div'); spot.className = 'tour-spot';
  const pop = document.createElement('div'); pop.className = 'tour-pop';
  pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-modal', 'true');
  pop.setAttribute('aria-labelledby', 'rm-tour-title'); pop.setAttribute('aria-describedby', 'rm-tour-text');
  pop.innerHTML =
    '<div class="tour-arrow"></div>' +
    '<h3 id="rm-tour-title"></h3><p id="rm-tour-text"></p>' +
    '<div class="tour-foot"><span class="tour-count"></span>' +
    '<div class="tour-btns"><button type="button" class="tour-skip">Skip tour</button>' +
    '<button type="button" class="tour-btn tour-back">Back</button>' +
    '<button type="button" class="tour-btn tour-next">Next</button></div></div>';
  document.body.append(shield, spot, pop);

  const q = sel => pop.querySelector(sel);
  const t = _rmTour = { i: 0, steps, shield, spot, pop, ro: null };

  function place() {
    const step = steps[t.i];
    const el = step.target ? document.querySelector(step.target) : null;
    const vw = window.innerWidth, vh = window.innerHeight, pw = pop.offsetWidth, ph = pop.offsetHeight;
    let left, top, mode = 'mid', ax = 0;
    if (el) {
      const r = el.getBoundingClientRect(), pad = 6;
      const sx = r.left - pad, sy = r.top - pad, sw = r.width + 2 * pad, sh = r.height + 2 * pad;
      spot.classList.remove('tour-spot-none');
      spot.style.cssText = `left:${sx}px;top:${sy}px;width:${sw}px;height:${sh}px`;
      const cx = sx + sw / 2;
      left = Math.min(Math.max(cx - pw / 2, 12), vw - pw - 12);
      ax = Math.min(Math.max(cx - left - 8, 18), pw - 34);
      if (vh - (sy + sh) >= ph + 18) { mode = 'below'; top = sy + sh + 14; }
      else if (sy >= ph + 18) { mode = 'above'; top = sy - ph - 14; }
      else { mode = 'mid'; top = Math.max(12, vh - ph - 12); }
    } else {
      spot.classList.add('tour-spot-none');
      spot.style.cssText = 'left:0;top:0;width:0;height:0';
      left = (vw - pw) / 2; top = Math.max(12, (vh - ph) / 2);
    }
    pop.classList.remove('tour-below', 'tour-above', 'tour-mid');
    pop.classList.add('tour-' + mode);
    pop.style.left = left + 'px'; pop.style.top = top + 'px';
    const arrow = q('.tour-arrow'); if (arrow) arrow.style.left = ax + 'px';
  }

  function show(i) {
    t.i = i;
    const step = steps[i], last = i === steps.length - 1;
    q('#rm-tour-title').textContent = step.title;
    q('#rm-tour-text').textContent = step.text;
    q('.tour-count').textContent = (i + 1) + ' of ' + steps.length;
    q('.tour-back').style.visibility = i === 0 ? 'hidden' : 'visible';
    q('.tour-next').textContent = last ? 'Finish' : 'Next';
    q('.tour-skip').style.display = last ? 'none' : '';
    const el = step.target ? document.querySelector(step.target) : null;
    if (el && !el.closest('.navbar')) el.scrollIntoView({ block: 'center' });
    place();
    q('.tour-next').focus({ preventScroll: true });
  }

  function end() {
    if (!_rmTour) return;
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', place);
    window.removeEventListener('scroll', place, true);
    if (t.ro) t.ro.disconnect();
    shield.remove(); spot.remove(); pop.remove();
    _rmTour = null;
    if (markSeenOnClose && session && session.sid) {
      localStorage.setItem('rm_tour_seen_v1_' + session.sid, '1');
    }
    window.scrollTo({ top: 0 });
    if (onDone) onDone();
  }

  function next() { t.i === steps.length - 1 ? end() : show(t.i + 1); }
  function back() { if (t.i > 0) show(t.i - 1); }

  function onKey(e) {
    if (e.key === 'ArrowRight') { e.preventDefault(); next(); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); back(); }
    else if (e.key === 'Escape') { e.preventDefault(); end(); }
    else if (e.key === 'Tab') {
      const f = Array.from(pop.querySelectorAll('button')).filter(b => b.offsetParent !== null && b.style.visibility !== 'hidden');
      if (!f.length) return;
      const first = f[0], lastB = f[f.length - 1];
      if (!pop.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
      else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); lastB.focus(); }
      else if (!e.shiftKey && document.activeElement === lastB) { e.preventDefault(); first.focus(); }
    }
  }

  q('.tour-next').addEventListener('click', next);
  q('.tour-back').addEventListener('click', back);
  q('.tour-skip').addEventListener('click', end);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', place);
  window.addEventListener('scroll', place, true);
  if (window.ResizeObserver) {
    t.ro = new ResizeObserver(place);
    t.ro.observe(appEl);
  }
  show(0);
}

/* ── Course Details Sheet (lazy-loads /api/catalogue + descriptions) ── */
const _catCache = {};
const _descCache = {};

async function _loadCatSem(semKey) {
  if (!_catCache[semKey]) {
    const res = await fetch(`${API_BASE}/api/catalogue?sem=${encodeURIComponent(semKey)}`);
    if (!res.ok) throw new Error(`Failed to load ${semKey}`);
    const data = await res.json();
    const map = {};
    (data.courses || []).forEach(c => { map[norm(c.id || c.code)] = c; });
    _catCache[semKey] = { label: data.label || semKey, map };
  }
  if (!_descCache[semKey]) {
    const res = await fetch(`${API_BASE}/api/catalogue/descriptions?sem=${encodeURIComponent(semKey)}`);
    _descCache[semKey] = res.ok ? ((await res.json()).descriptions || {}) : {};
  }
  return { cat: _catCache[semKey], descs: _descCache[semKey] };
}

function closeCourseDetails() {
  const scrim = $('rm-detail-scrim');
  const sheet = $('rm-detail-sheet');
  if (scrim) scrim.hidden = true;
  if (sheet) { sheet.hidden = true; sheet.innerHTML = ''; }
}

async function openCourseDetails(codeId, preferredSem) {
  const cid = norm(codeId);
  const scrim = $('rm-detail-scrim');
  const sheet = $('rm-detail-sheet');
  if (!scrim || !sheet) return;

  scrim.hidden = false;
  sheet.hidden = false;
  sheet.innerHTML = `<div class="rm-detail-head"><div><div class="rm-detail-code">${esc(codeId)}</div><h3 class="rm-detail-title" id="rm-detail-title">Loading details…</h3></div><button type="button" class="rm-icon-btn" id="rm-detail-close" aria-label="Close details"><i class="ti ti-x"></i></button></div>`;
  $('rm-detail-close').onclick = closeCourseDetails;
  scrim.onclick = closeCourseDetails;

  const trySems = [];
  if (preferredSem) trySems.push(preferredSem);
  ['2026-spring', '2026-autumn', '2025-spring', '2025-autumn'].forEach(s => {
    if (!trySems.includes(s)) trySems.push(s);
  });

  let found = null, foundSem = '', desc = '';
  for (const sk of trySems) {
    try {
      const { cat, descs } = await _loadCatSem(sk);
      if (cat.map[cid]) {
        found = cat.map[cid];
        foundSem = sk;
        desc = descs[cid] || '';
        break;
      }
    } catch (e) { /* try next semester */ }
  }

  if (!found) {
    sheet.innerHTML = `<div class="rm-detail-head"><div><div class="rm-detail-code">${esc(codeId)}</div><h3 class="rm-detail-title" id="rm-detail-title">Course details unavailable</h3></div><button type="button" class="rm-icon-btn" id="rm-detail-close" aria-label="Close details"><i class="ti ti-x"></i></button></div><p class="rm-detail-desc">No running-catalogue record was found for this course in 2025–27.</p>`;
    $('rm-detail-close').onclick = closeCourseDetails;
    return;
  }

  const pills = [
    `${found.credits || 0} credits`,
    found.type || '',
    found.category || '',
    found.hd ? 'High Demand' : '',
    found.minor_m ? 'Minor (M-tag)' : (found.minor_basket ? 'Minor Basket' : ''),
    found.aa_ab != null ? `AA+AB: ${found.aa_ab}%` : '',
    found.size != null ? `Class size: ${found.size}` : '',
  ].filter(Boolean);

  const gradeOrder = ['AA', 'AB', 'BB', 'BC', 'CC', 'CD', 'DD', 'FF', 'FR', 'AP', 'AU', 'II', 'PP', 'NP'];
  const termsHtml = (found.terms || []).slice().reverse().map(t => {
    const gMap = t.grades || {};
    const chips = gradeOrder.filter(g => gMap[g]).map(g => `<span class="rm-grade-chip">${g}: ${gMap[g]}</span>`).join('');
    return `<div class="rm-grade-term">
      <div class="rm-grade-top"><strong>${esc(t.label || t.term || 'Past offering')}</strong><span>AA+AB: <strong>${t.aa_ab != null ? t.aa_ab + '%' : '—'}</strong> · ${t.total || 0} students</span></div>
      ${chips ? `<div class="rm-grade-bars">${chips}</div>` : ''}
    </div>`;
  }).join('') || `<p class="rm-detail-desc" style="color:var(--ts)">No historical grade data available.</p>`;

  const divsHtml = (found.divisions || []).map(d => {
    const lbl = d.label || d.div || (d.is_minor ? 'Minor' : 'Main');
    const slotTxt = d.slot ? `Slot ${d.slot}${d.time ? ' (' + d.time + ')' : ''}` : 'No fixed slot';
    const instrTxt = (Array.isArray(d.instructors) ? d.instructors.join(', ') : (d.instructor || '')).trim();
    const restTxt = d.restriction || '';
    return `<div class="rm-div-row"><strong>${esc(lbl)}</strong> · ${esc(slotTxt)}${instrTxt ? `<br><span style="color:var(--ts)">Instructor: ${esc(instrTxt)}</span>` : ''}${restTxt && restTxt !== 'No restrictions' ? `<br><span style="color:var(--ts)">${esc(restTxt)}</span>` : ''}</div>`;
  }).join('') || `<p class="rm-detail-desc" style="color:var(--ts)">No division schedule listed.</p>`;

  sheet.innerHTML = `
    <div class="rm-detail-head">
      <div>
        <div class="rm-detail-code">${esc(found.code)} · ${esc(_catCache[foundSem].label)}</div>
        <h3 class="rm-detail-title" id="rm-detail-title">${esc(found.name)}</h3>
      </div>
      <button type="button" class="rm-icon-btn" id="rm-detail-close" aria-label="Close details"><i class="ti ti-x"></i></button>
    </div>
    <div class="rm-detail-pills">${pills.map(p => `<span class="rm-detail-pill">${esc(p)}</span>`).join('')}</div>
    ${desc ? `<div class="rm-detail-sec"><h4>Description</h4><p class="rm-detail-desc">${esc(desc)}</p></div>` : ''}
    <div class="rm-detail-sec"><h4>Grading History</h4>${termsHtml}</div>
    <div class="rm-detail-sec"><h4>Slots &amp; Instructors</h4>${divsHtml}</div>
    <a class="rm-detail-meta-link" href="/courses.html?sem=${encodeURIComponent(foundSem)}" target="_blank" rel="noopener">Open in Browse Courses &rarr;</a>
  `;
  $('rm-detail-close').onclick = closeCourseDetails;
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && $('rm-detail-sheet') && !$('rm-detail-sheet').hidden) {
    closeCourseDetails();
  }
});

init();

})();
