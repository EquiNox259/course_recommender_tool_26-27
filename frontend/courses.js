/* Browse Courses page.
   Loads the running-course catalogue, lets students filter and sort it, previews a course
   on hover (desktop) and opens full details on click / tap. If the student is signed in on
   the Recommender (same tab session), each course also shows their eligibility. */
'use strict';

(function () {

/* ── Config & helpers ──────────────────────────────────────────── */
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
const PAGE = 36;                              // cards rendered per batch
const IS_FAVS_PAGE = document.body.dataset.page === 'favourites';
const CAN_HOVER = window.matchMedia('(hover: hover) and (pointer: fine)');
const PHONE = window.matchMedia('(max-width: 640px)');

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const norm = (s) => String(s || '').toLowerCase();
const fmtInt = (n) => Number(n).toLocaleString('en-IN');

const STATUS = {
  ok:      { label: 'Eligible',        rank: 0 },
  consent: { label: 'Consent needed',  rank: 1 },
  clash:   { label: 'Slot clash',      rank: 2 },
  no:      { label: 'Not eligible',    rank: 3 },
  core:    { label: 'Core course',     rank: 4 },
  done:    { label: 'Completed',       rank: 5 },
  closed:  { label: 'Not open to you', rank: 6 },
};
const SORTS = [
  { id: 'code',    label: 'Course code' },
  { id: 'grading', label: 'Most AA/AB grades' },
  { id: 'size',    label: 'Largest class' },
  { id: 'credits', label: 'Most credits' },
  { id: 'slot',    label: 'Slot' },
  { id: 'level',   label: 'Level' },
];
const SORT_ELIG = { id: 'elig', label: 'Eligibility' };
const GRADE_STEPS = [0, 30, 50, 70];
const MIN_CLASS = 10;
const BANDS = ['AA', 'AB', 'BB', 'BC', 'CC', 'CD', 'DD', 'FF'];
const DEGREES = ['B.Tech.', 'Dual Degree (B.Tech. + M.Tech.)', 'B.S.'];
const DEPARTMENTS = [
  'Aerospace Engineering', 'Biosciences and Bioengineering', 'Chemical Engineering', 'Chemistry',
  'Civil Engineering', 'Computer Science and Engineering', 'Earth Sciences', 'Economics',
  'Electrical Engineering', 'Energy Science and Engineering', 'Engineering Physics',
  'Environmental Science and Engineering', 'Humanities and Social Sciences',
  'Industrial Engineering and Operations Research', 'Mathematics', 'Mechanical Engineering',
  'Metallurgical Engineering and Materials Science',
];

/* ── State ─────────────────────────────────────────────────────── */
let COURSES = [], BY_ID = {}, DEPTS = [], SLOTS = [], BATCH_YEARS = [], ONLY_DEPTS = [], MINOR_BRANCHES = [], DESC = null;
let SEMESTERS = [], CURRENT_SEM = '';
let STATUSES = null;                          // course id -> [status, reason] when signed in
const F = freshFilters();
let VIEW = [], shown = 0;
const session = readSession();
const profile = readProfile();

if (!IS_FAVS_PAGE) {
  const urlSem = new URLSearchParams(window.location.search).get('sem');
  CURRENT_SEM = urlSem || sessionStorage.getItem('cx-sem') || '';
}

function freshFilters(sort) {
  return { q: '', depts: new Set(), slots: new Set(), grade: 0, graded: false, levels: new Set(),
           openYears: new Set(), onlyDept: '', minorDept: '', minorM: false, minorBasket: false,
           credits: new Set(), types: new Set(), status: 'all', sort: sort || 'code' };
}

function readSession() {
  const token = sessionStorage.getItem('dav_token');
  const sid = sessionStorage.getItem('dav_sid') || '';
  const ts = Number(sessionStorage.getItem('dav_token_ts') || 0);
  if (!token || !/^\d\d[bB]/.test(sid) || !ts || Date.now() - ts > AUTH_LIFETIME_MS) return null;
  return { token, sid };
}

function readProfile() {
  const read = (store, key) => { try { return JSON.parse(store.getItem(key) || 'null'); } catch (e) { return null; } };
  return Object.assign({ degree: '', department: '' }, read(sessionStorage, 'dav_profile'), read(localStorage, 'cx-profile'));
}

async function getJSON(path) {
  const res = await fetch(API_BASE + path);
  if (!res.ok) throw new Error(`Server error (${res.status})`);
  return res.json();
}

async function postJSON(path, body) {
  const res = await fetch(API_BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + session.token },
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  if (res.status === 401) {
    ['dav_token', 'dav_sid', 'dav_token_ts'].forEach(k => sessionStorage.removeItem(k));
    const err = new Error((data && data.error) || 'Please sign in again'); err.auth = true; throw err;
  }
  if (!res.ok) throw new Error((data && data.error) || `Server error (${res.status})`);
  return data;
}

function toast(msg) {
  const t = document.createElement('div');
  t.className = 'toast toast-error';
  t.textContent = msg;
  $('toast-stack').appendChild(t);
  setTimeout(() => { t.classList.add('toast-hide'); setTimeout(() => t.remove(), 400); }, 3600);
}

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

/* ── Loading ───────────────────────────────────────────────────── */
function skeletons(n) {
  $('cx-grid').innerHTML = Array.from({ length: n }, () =>
    '<div class="cx-card cx-skel"><i></i><i></i><i></i><i></i></div>').join('');
}

function renderSemesterBar() {
  const bar = $('cx-sem-bar');
  if (!bar || IS_FAVS_PAGE || !SEMESTERS.length) return;
  bar.hidden = false;
  bar.innerHTML = SEMESTERS.map(s => `
    <button type="button" class="cx-sem-btn${s.key === CURRENT_SEM ? ' is-on' : ''}"
            data-sem="${esc(s.key)}" role="tab" aria-selected="${s.key === CURRENT_SEM}">
      ${esc(s.label)}${s.is_archive ? '<span class="cx-sem-tag">Archive</span>' : ''}
    </button>`).join('');
  bar.querySelectorAll('[data-sem]').forEach(btn => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.sem;
      if (!next || next === CURRENT_SEM) return;
      CURRENT_SEM = next;
      sessionStorage.setItem('cx-sem', next);
      const u = new URL(window.location.href);
      u.searchParams.set('sem', next);
      history.replaceState(null, '', u.toString());
      DESC = null;
      STATUSES = null;
      BY_ID = {};
      F.depts.clear(); F.slots.clear(); F.levels.clear(); F.openYears.clear();
      F.credits.clear(); F.types.clear(); F.onlyDept = ''; F.minorDept = ''; F.status = 'all';
      load();
    });
  });
}

let loadSeq = 0;
async function load() {
  const seq = ++loadSeq;
  $('cx-error').hidden = true;
  if (IS_FAVS_PAGE && !session) {
    $('cx-grid').setAttribute('aria-busy', 'false');
    $('cx-grid').innerHTML = '';
    $('cx-signin').hidden = false;
    if ($('cx-bar')) $('cx-bar').hidden = true;
    if ($('cx-meta')) $('cx-meta').hidden = true;
    if ($('cx-me')) $('cx-me').hidden = true;
    if ($('cx-no-favs')) $('cx-no-favs').hidden = true;
    return;
  }
  skeletons(IS_FAVS_PAGE ? 6 : 9);
  try {
    const qs = (!IS_FAVS_PAGE && CURRENT_SEM) ? `?sem=${encodeURIComponent(CURRENT_SEM)}&v=3` : '?v=3';
    const cat = await getJSON('/api/catalogue' + qs);
    if (seq !== loadSeq) return;
    CURRENT_SEM = cat.sem_key || CURRENT_SEM;
    SEMESTERS = cat.semesters || [];
    DEPTS = cat.departments;
    SLOTS = cat.slots;
    BATCH_YEARS = cat.batch_years || ['2025', '2024', '2023', '2022'];
    ONLY_DEPTS = cat.only_depts || [];
    MINOR_BRANCHES = cat.minor_branches || [];
    BY_ID = {};
    const deptName = Object.fromEntries(DEPTS.map(d => [d.id, d.name]));
    cat.courses.forEach(c => {
      BY_ID[c.id] = c;
      c.deptName = deptName[c.dept] || '';
      const people = c.divisions.flatMap(d => d.instructors);
      c.people = [...new Set(people)];
      c.hay = norm([c.id, c.code, c.name, c.dept, c.deptName, c.people.join(' ')].join(' '));
    });
    if (IS_FAVS_PAGE) {
      const favIds = new Set(favs().map(f => String(f.code || '').replace(/\s+/g, '').toUpperCase()));
      COURSES = cat.courses.filter(c => favIds.has(c.id));
      $('cx-sub').textContent = COURSES.length
        ? `${fmtInt(COURSES.length)} saved ${COURSES.length === 1 ? 'course' : 'courses'} for ${cat.semester} ${cat.year}.`
        : 'Your saved courses, with eligibility and mutual slot-clash checks.';
      if ($('cx-bar')) $('cx-bar').hidden = COURSES.length === 0;
      if ($('cx-meta')) $('cx-meta').hidden = COURSES.length === 0;
      if ($('cx-no-favs')) $('cx-no-favs').hidden = COURSES.length > 0;
    } else {
      COURSES = cat.courses;
      const archiveBadge = cat.is_archive
        ? ' <span class="cx-archive-pill"><i class="ti ti-archive"></i>Archive · pre-reg tags are 2026–27 only</span>'
        : '';
      $('cx-sub').innerHTML = `${fmtInt(COURSES.length)} courses running in ${esc(cat.semester)} ${esc(cat.year)}.${archiveBadge}`;
      renderSemesterBar();
    }
    $('cx-grid').setAttribute('aria-busy', 'false');
    renderPills();
    renderMe();
    apply();
    const dqs = (!IS_FAVS_PAGE && CURRENT_SEM) ? `?sem=${encodeURIComponent(CURRENT_SEM)}` : '';
    getJSON('/api/catalogue/descriptions' + dqs).then(d => { if (seq === loadSeq) DESC = d; }).catch(() => { if (seq === loadSeq) DESC = {}; });
    if (session) loadEligibility();
  } catch (e) {
    if (seq !== loadSeq) return;
    $('cx-grid').innerHTML = '';
    $('cx-error-msg').textContent = 'Check your connection and try again.';
    $('cx-error').hidden = false;
  }
}
$('cx-retry').addEventListener('click', load);

/* ── Eligibility (signed in) ───────────────────────────────────── */
let eligLoading = false, eligSeq = 0;
function getSavedCoreSlots() {
  if (!session) return {};
  try { return JSON.parse(localStorage.getItem(`core_slots_${session.sid}`) || '{}') || {}; }
  catch (e) { return {}; }
}

async function loadEligibility() {
  if (!session || !profile.degree || !profile.department) { renderMe(); return; }
  if (IS_FAVS_PAGE && !COURSES.length) { STATUSES = {}; renderMe(); return; }
  const seq = ++eligSeq;
  eligLoading = true; renderMe();
  try {
    if (IS_FAVS_PAGE) {
      const yr = '20' + session.sid.slice(0, 2);
      const data = await postJSON('/api/favourites-info', {
        codes: COURSES.map(c => c.code),
        degree: profile.degree,
        year: yr,
        department: profile.department,
        manual_history: '',
        core_slot_choices: getSavedCoreSlots(),
      });
      if (seq !== eligSeq) return;
      const map = {};
      const normId = (s) => String(s || '').replace(/\s+/g, '').toUpperCase();
      (data.eligible || []).forEach(c => {
        const msg = c.mutual_clash_warning || '';
        map[normId(c.code)] = [msg ? 'clash' : 'ok', msg];
      });
      (data.i_a_r || []).forEach(c => {
        const parts = [c.reason, c.mutual_clash_warning].filter(Boolean);
        map[normId(c.code)] = ['consent', parts.join(' · ')];
      });
      (data.t_s_c || []).forEach(c => {
        const core = (c.clashing_with || []).join(', ');
        const parts = [core ? `Slot clash with ${core}` : '', c.mutual_clash_warning].filter(Boolean);
        map[normId(c.code)] = ['clash', parts.join(' · ')];
      });
      (data.rejected || []).forEach(c => {
        map[normId(c.code)] = ['no', c.reason || ''];
      });
      STATUSES = map;
      if (F.sort === 'code') F.sort = 'elig';
    } else {
      const data = await postJSON('/api/catalogue/eligibility', {
        degree: profile.degree,
        department: profile.department,
        semester: CURRENT_SEM || undefined,
      });
      if (seq !== eligSeq) return;
      STATUSES = data.statuses || {};
      if (F.sort === 'code') F.sort = 'elig';
    }
  } catch (e) {
    if (seq !== eligSeq) return;
    STATUSES = null;
    if (e.auth) {
      if (IS_FAVS_PAGE) {
        $('cx-grid').innerHTML = '';
        if ($('cx-bar')) $('cx-bar').hidden = true;
        if ($('cx-meta')) $('cx-meta').hidden = true;
        if ($('cx-me')) $('cx-me').hidden = true;
        if ($('cx-no-favs')) $('cx-no-favs').hidden = true;
        if ($('cx-signin')) $('cx-signin').hidden = false;
        eligLoading = false;
        return;
      }
      renderMe(true); eligLoading = false; apply(); return;
    }
    toast(e.message);
  }
  eligLoading = false;
  renderMe(); renderPills(); apply();
}

function renderMe(expired) {
  const box = $('cx-me');
  if (!COURSES.length) return;
  box.hidden = false;
  if (!session || expired) {
    box.innerHTML = `<span class="cx-me-who"><i class="ti ti-user-check"></i>See what you can take</span>
      <span><a href="/">Sign in on the Recommender</a> and come back here to see your eligibility for every course.</span>`;
    return;
  }
  const opt = (list, cur) => list.map(v => `<option${v === cur ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const seg = STATUSES ? `
    <div class="cx-seg" role="tablist" aria-label="Show">
      ${[['all', 'All'], ['ok', 'Eligible'], ['consent', 'Consent'], ['clash', 'Clash'], ['no', 'Not eligible']].map(([k, l]) =>
        `<button type="button" data-st="${k}" class="st-${k}${F.status === k ? ' is-on' : ''}" role="tab" aria-selected="${F.status === k}">
           ${k !== 'all' ? '<i class="cx-dot"></i>' : ''}${l}</button>`).join('')}
    </div>` : '';
  box.innerHTML = `
    <span class="cx-me-who"><i class="ti ti-user-check"></i>${esc(session.sid)}</span>
    <select id="cx-deg" aria-label="Degree"><option value="">Degree</option>${opt(DEGREES, profile.degree)}</select>
    <select id="cx-dep" aria-label="Department"><option value="">Department</option>${opt(DEPARTMENTS, profile.department)}</select>
    ${eligLoading ? '<span class="cx-me-loading"><span class="cx-spin"></span>Checking eligibility…</span>' : seg}
    ${!profile.degree || !profile.department ? '<span class="cx-me-note">Choose your degree and department to see which courses you can take.</span>' : ''}`;
  const onProfile = () => {
    profile.degree = $('cx-deg').value;
    profile.department = $('cx-dep').value;
    localStorage.setItem('cx-profile', JSON.stringify({ degree: profile.degree, department: profile.department }));
    STATUSES = null; F.status = 'all';
    loadEligibility();
  };
  $('cx-deg').addEventListener('change', onProfile);
  $('cx-dep').addEventListener('change', onProfile);
  box.querySelectorAll('[data-st]').forEach(b => b.addEventListener('click', () => {
    F.status = b.dataset.st; renderMe(); apply();
  }));
}

/* ── Filtering & sorting ───────────────────────────────────────── */
function statusOf(c) { return STATUSES ? (STATUSES[c.id] || null) : null; }

function matches(c, skip) {
  if (F.q) {
    const terms = F.q.split(/\s+/).filter(Boolean);
    const compact = F.q.replace(/\s+/g, '');
    if (!(c.id.toLowerCase().startsWith(compact) || terms.every(t => c.hay.includes(t)))) return false;
  }
  if (skip !== 'dept' && F.depts.size && !F.depts.has(c.dept)) return false;
  if (skip !== 'slot' && F.slots.size && !c.slots.some(s => F.slots.has(s))) return false;
  if (skip !== 'grade') {
    if (F.grade && !(c.aa_ab >= F.grade)) return false;
    if (F.graded && c.aa_ab == null) return false;
  }
  if (skip !== 'level' && F.levels.size && !F.levels.has(c.level >= 700 ? 700 : c.level)) return false;
  if (skip !== 'open') {
    if (F.openYears.size && !(c.open_years || []).some(y => F.openYears.has(y))) return false;
    if (F.onlyDept) {
      const targetDept = F.onlyDept === '__MY__' ? canonDept(profile.department) : F.onlyDept;
      if (!targetDept || !(c.only_depts || []).includes(targetDept)) return false;
    }
  }
  if (skip !== 'minor') {
    const anyMinorFilter = F.minorDept || F.minorM || F.minorBasket;
    if (anyMinorFilter) {
      if (F.minorDept && !(c.minor_branches || []).includes(F.minorDept)) return false;
      if (F.minorM && F.minorBasket) {
        if (!c.minor_m && !c.minor_basket) return false;
      } else if (F.minorM) {
        if (!c.minor_m) return false;
      } else if (F.minorBasket) {
        if (!c.minor_basket) return false;
      } else if (!c.minor) {
        return false;
      }
    }
  }
  if (skip !== 'more') {
    if (F.credits.size && !F.credits.has(creditBucket(c.credits))) return false;
    if (F.types.size && !F.types.has(c.type)) return false;
  }
  if (F.status !== 'all') {
    const st = statusOf(c);
    if (!st || st[0] !== F.status) return false;
  }
  return true;
}
const creditBucket = (n) => (n > 8 ? '9+' : String(n));
const slotRank = (c) => {
  const order = SLOTS.map(s => s.id);
  const ranks = c.slots.map(s => { const i = order.indexOf(s); return i < 0 ? 99 : i; });
  return ranks.length ? Math.min(...ranks) : 99;
};
const nullsLast = (a, b) => (a == null) - (b == null);

function sorter() {
  const byCode = (a, b) => a.id.localeCompare(b.id, 'en', { numeric: true });
  switch (F.sort) {
    // classes graded with fewer than MIN_CLASS students rank after the rest: tiny samples are noise
    case 'grading': return (a, b) => nullsLast(a.aa_ab, b.aa_ab) || ((a.size < MIN_CLASS) - (b.size < MIN_CLASS)) ||
                                     (b.aa_ab - a.aa_ab) || byCode(a, b);
    case 'size':    return (a, b) => nullsLast(a.size, b.size) || (b.size - a.size) || byCode(a, b);
    case 'credits': return (a, b) => (b.credits - a.credits) || byCode(a, b);
    case 'slot':    return (a, b) => (slotRank(a) - slotRank(b)) || byCode(a, b);
    case 'level':   return (a, b) => (a.level - b.level) || byCode(a, b);
    case 'elig':    return (a, b) => {
      const ra = statusOf(a) ? STATUS[statusOf(a)[0]].rank : 9, rb = statusOf(b) ? STATUS[statusOf(b)[0]].rank : 9;
      return (ra - rb) || byCode(a, b);
    };
    default:        return byCode;
  }
}

function apply() {
  VIEW = COURSES.filter(c => matches(c)).sort(sorter());
  shown = 0;
  $('cx-grid').innerHTML = '';
  hidePeek();
  more();
  const active = activeCount() + (F.q ? 1 : 0);
  $('cx-count').innerHTML = `<b>${fmtInt(VIEW.length)}</b> ${VIEW.length === 1 ? 'course' : 'courses'}` +
    (VIEW.length !== COURSES.length ? ` of ${fmtInt(COURSES.length)}` : '');
  $('cx-clear').hidden = !active;
  $('cx-empty').hidden = (IS_FAVS_PAGE && COURSES.length === 0) || VIEW.length > 0;
  if (IS_FAVS_PAGE) {
    if ($('cx-bar')) $('cx-bar').hidden = COURSES.length === 0;
    if ($('cx-meta')) $('cx-meta').hidden = COURSES.length === 0;
    if ($('cx-no-favs')) $('cx-no-favs').hidden = COURSES.length > 0;
  }
}

function canonDept(d) {
  if (!d) return '';
  if (d === 'Humanities & Social Science' || d === 'Humanities and Social Science') return 'Humanities and Social Sciences';
  if (d === 'Applied Geophysics') return 'Earth Sciences';
  return d;
}

function activeCount() {
  return F.depts.size + F.slots.size + (F.grade ? 1 : 0) + (F.graded ? 1 : 0) + F.levels.size +
         F.openYears.size + (F.onlyDept ? 1 : 0) + (F.minorDept ? 1 : 0) + (F.minorM ? 1 : 0) + (F.minorBasket ? 1 : 0) +
         F.credits.size + F.types.size + (F.status !== 'all' ? 1 : 0);
}

function more() {
  const grid = $('cx-grid');
  const frag = document.createDocumentFragment();
  const end = Math.min(shown + PAGE, VIEW.length);
  for (let i = shown; i < end; i++) frag.appendChild(card(VIEW[i], i - shown));
  grid.appendChild(frag);
  shown = end;
}
new IntersectionObserver((entries) => {
  if (entries[0].isIntersecting && shown < VIEW.length) more();
}, { rootMargin: '600px 0px' }).observe($('cx-sentinel'));

/* ── Cards ─────────────────────────────────────────────────────── */
function slotText(c) {
  const ids = c.slots.filter(Boolean);
  if (!ids.length) return 'No fixed slot';
  return (ids.length > 1 ? 'Slots ' : 'Slot ') + ids.map(s => (s === 'L' ? 'Lab' : s)).join(', ');
}

function meter(c, i) {
  if (c.aa_ab == null) return '<span class="cx-meter cx-meter-none" title="No past grade data">No grades yet</span>';
  return `<span class="cx-meter" title="${c.aa_ab}% AA or AB in ${esc(c.terms[c.terms.length - 1].term)}">
      <span class="cx-meter-bar" style="--i:${i}"><i style="--w:${Math.min(100, c.aa_ab)}%"></i></span>
      <span class="cx-meter-val">${Math.round(c.aa_ab)}%</span></span>`;
}

function statusChip(c) {
  const st = statusOf(c);
  if (!st) return '';
  return `<span class="cx-status"><i class="cx-dot"></i>${STATUS[st[0]].label}</span>`;
}

function isFavId(id) {
  return favs().some(f => String(f.code || '').replace(/\s+/g, '').toUpperCase() === id);
}

function card(c, i) {
  const el = document.createElement('div');
  const st = statusOf(c);
  const faved = isFavId(c.id);
  el.className = 'cx-card' + (st ? ' st-' + st[0] : '');
  el.style.setProperty('--i', Math.min(i, 18));
  el.tabIndex = 0;
  el.setAttribute('role', 'button');
  el.setAttribute('aria-label', `${c.code} ${c.name}`);
  el.dataset.id = c.id;
  el.innerHTML = `
    <div class="cx-card-top">
      <span class="cx-code">${esc(c.code)}</span>
      <span class="cx-card-top-right">
        ${statusChip(c)}
        <button type="button" class="cx-card-star${faved ? ' is-fav' : ''}" data-fav-id="${esc(c.id)}" aria-pressed="${faved}" aria-label="${faved ? 'Remove from favourites' : 'Add to favourites'}" title="${faved ? 'Remove from favourites' : 'Add to favourites'}">
          <i class="ti ${faved ? 'ti-star-filled' : 'ti-star'}"></i>
        </button>
      </span>
    </div>
    <div class="cx-name">${esc(c.name)}</div>
    <div class="cx-card-foot">
      <span class="cx-facts"><span class="cx-tag">${esc(c.dept)}</span><span>${esc(slotText(c))}</span><span>${c.credits} cr</span>${c.size != null ? `<span title="Class size in last offering">${fmtInt(c.size)} students</span>` : ''}</span>
      ${meter(c, i)}
    </div>`;
  return el;
}

const grid = $('cx-grid');
grid.addEventListener('click', (e) => {
  const star = e.target.closest('.cx-card-star');
  if (star) {
    e.stopPropagation();
    const c = BY_ID[star.dataset.favId];
    if (c) toggleFav(c);
    return;
  }
  const el = e.target.closest('.cx-card'); if (!el || el.classList.contains('cx-skel')) return;
  openSheet(el.dataset.id, el);
});
grid.addEventListener('keydown', (e) => {
  if (e.target.closest('.cx-card-star')) return;
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const el = e.target.closest('.cx-card'); if (!el) return;
  e.preventDefault(); openSheet(el.dataset.id, el);
});

/* ── Detail blocks (shared by preview and sheet) ───────────────── */
function divisionsHTML(c, full) {
  const divs = full ? c.divisions : c.divisions.slice(0, 3);
  const rows = divs.map(d => `
    <div class="cx-div">
      <span class="cx-div-label">${esc(d.label)}</span>
      <span class="cx-div-line"><i class="ti ti-clock"></i>${d.slot ? 'Slot ' + esc(d.slot) + (d.time ? ' · ' + esc(d.time) : '') : 'No fixed slot'}</span>
      <span class="cx-div-line"><i class="ti ti-user"></i>${esc(d.instructors.join(', ') || 'Instructor not listed')}</span>
    </div>`).join('');
  const extra = !full && c.divisions.length > 3 ? `<div class="cx-d-sub">+ ${c.divisions.length - 3} more divisions</div>` : '';
  return rows + extra;
}

function gradesHTML(c, full) {
  if (!c.terms.length) return '<div class="cx-d-text cx-d-muted">No grade data from past offerings.</div>';
  const terms = full ? c.terms.slice().reverse() : [c.terms[c.terms.length - 1]];
  return terms.map(t => {
    const parts = BANDS.filter(g => t.dist[g]).map(g => [g, t.dist[g]]);
    if (t.other) parts.push(['OT', t.other]);
    const bar = parts.map(([g, n], k) =>
      `<span class="g-${g}" style="width:${(n / t.total * 100).toFixed(2)}%;animation-delay:${k * 40}ms" title="${g === 'OT' ? 'Other' : g}: ${n}"></span>`).join('');
    const legend = full ? `<div class="cx-glegend">${parts.map(([g, n]) =>
      `<span><i class="g-${g}"></i>${g === 'OT' ? 'Other' : g} ${n}</span>`).join('')}</div>` : '';
    return `<div class="cx-gterm">
        <div class="cx-gterm-head"><span>${esc(t.term)} · ${fmtInt(t.total)} ${t.total === 1 ? 'student' : 'students'}</span><span><b>${Math.round(t.aa_ab)}%</b> AA/AB</span></div>
        <div class="cx-gbar">${bar}</div>${legend}</div>`;
  }).join('');
}

function callout(c) {
  const st = statusOf(c);
  if (!st) return '';
  const reason = st[1] && st[1] !== STATUS[st[0]].label ? ' - ' + esc(st[1]) : '';
  return `<div class="cx-callout st-${st[0]}"><i class="cx-dot"></i><span><b>${STATUS[st[0]].label}</b>${reason}</span></div>`;
}

function factsHTML(c) {
  const facts = [
    `${c.credits} credits`,
    c.type,
    c.level ? `${c.level}-level` : '',
    c.size != null ? `${fmtInt(c.size)} students` : '',
    c.minor_m ? 'Pure M-tag' : '',
    c.minor_basket ? 'Minor basket' : '',
    c.hd ? 'High demand' : '',
  ].filter(Boolean).map(f => `<span class="cx-tag">${esc(f)}</span>`).join('');
  return `<div class="cx-d-facts">${facts}</div>`;
}

/* ── Hover preview (desktop only) ──────────────────────────────── */
const peek = $('cx-peek');
let peekTimer = 0, peekCard = null;

function showPeek(el) {
  const c = BY_ID[el.dataset.id]; if (!c) return;
  const desc = DESC && DESC[c.id];
  peek.innerHTML = `
    <span class="cx-code">${esc(c.code)}</span>
    <div class="cx-name">${esc(c.name)}</div>
    ${c.deptName ? `<div class="cx-d-sub">${esc(c.deptName)}</div>` : ''}
    ${factsHTML(c)}
    ${callout(c)}
    <div class="cx-d-sec">${divisionsHTML(c, false)}</div>
    <div class="cx-d-sec"><div class="cx-d-label">Grading</div>${gradesHTML(c, false)}</div>
    ${desc ? `<div class="cx-d-sec"><div class="cx-d-label">About</div><div class="cx-d-text cx-d-muted cx-d-clamp">${esc(desc)}</div></div>` : ''}
    <div class="cx-peek-hint">Click for full details</div>`;
  const r = el.getBoundingClientRect();
  const w = peek.offsetWidth || 372, h = peek.offsetHeight, gap = 12;
  const vw = window.innerWidth, vh = window.innerHeight;
  let left = r.right + gap, ox = 'left';
  if (left + w > vw - 12) { left = r.left - gap - w; ox = 'right'; }
  if (left < 12) { left = Math.max(12, Math.min(vw - w - 12, r.left)); ox = 'center'; }
  const top = Math.max(68, Math.min(r.top, vh - h - 12));
  peek.style.left = left + 'px';
  peek.style.top = top + 'px';
  peek.style.setProperty('--ox', ox);
  peek.classList.add('is-on');
  if (peekCard) peekCard.classList.remove('is-peeked');
  peekCard = el; el.classList.add('is-peeked');
}
function hidePeek() {
  clearTimeout(peekTimer);
  peek.classList.remove('is-on');
  if (peekCard) { peekCard.classList.remove('is-peeked'); peekCard = null; }
}
grid.addEventListener('mouseover', (e) => {
  if (!CAN_HOVER.matches || !$('cx-sheet').hidden || popKind) return;
  const el = e.target.closest('.cx-card');
  if (!el || el.classList.contains('cx-skel')) return;
  clearTimeout(peekTimer);
  if (el === peekCard) return;
  peekTimer = setTimeout(() => showPeek(el), peekCard ? 90 : 320);   // quicker once a preview is open
});
grid.addEventListener('mouseout', (e) => {
  const from = e.target.closest('.cx-card');
  const to = e.relatedTarget && e.relatedTarget.closest ? e.relatedTarget.closest('.cx-card') : null;
  if (from && to === from) return;                                     // still inside the same card
  if (!to) { clearTimeout(peekTimer); peekTimer = setTimeout(hidePeek, 140); }
});
window.addEventListener('scroll', hidePeek, { passive: true });

/* ── Details sheet ─────────────────────────────────────────────── */
const sheet = $('cx-sheet'), scrim = $('cx-scrim');
let sheetReturn = null, scrimOwner = null;

function favKey() { return session ? `fav_courses_${session.sid}` : 'fav_courses'; }
function favs() { try { return JSON.parse(localStorage.getItem(favKey()) || '[]'); } catch (e) { return []; } }

function showScrim(owner) {
  scrimOwner = owner;
  scrim.hidden = false;
  requestAnimationFrame(() => scrim.classList.add('is-on'));
}
function hideScrim() {
  scrim.classList.remove('is-on');
  scrimOwner = null;
  setTimeout(() => { if (!scrimOwner) scrim.hidden = true; }, 220);
}

function openSheet(id, from) {
  const c = BY_ID[id]; if (!c) return;
  hidePeek(); closePop();
  sheetReturn = from || null;
  const isFav = favs().some(f => f.code === c.id);
  const desc = DESC ? (DESC[c.id] || '') : null;
  sheet.innerHTML = `
    <div class="cx-handle" aria-hidden="true"></div>
    <div class="cx-sheet-head">
      <div class="cx-sheet-titles">
        <span class="cx-code">${esc(c.code)}</span>
        <div class="cx-name" id="cx-sheet-title">${esc(c.name)}</div>
        ${c.deptName ? `<div class="cx-d-sub">${esc(c.deptName)}</div>` : ''}
      </div>
      <button type="button" class="cx-icon-btn${isFav ? ' is-fav' : ''}" id="cx-fav" aria-pressed="${isFav}" title="Favourite">
        <i class="ti ${isFav ? 'ti-star-filled' : 'ti-star'}"></i></button>
      <button type="button" class="cx-icon-btn" id="cx-sheet-close" aria-label="Close"><i class="ti ti-x"></i></button>
    </div>
    <div class="cx-sheet-body">
      ${factsHTML(c)}
      ${callout(c)}
      <div class="cx-d-sec"><div class="cx-d-label">${c.divisions.length > 1 ? 'Divisions' : 'Schedule'}</div>${divisionsHTML(c, true)}</div>
      <div class="cx-d-sec"><div class="cx-d-label">Grading in past offerings</div>${gradesHTML(c, true)}</div>
      ${(c.minor_branches || []).length ? `<div class="cx-d-sec"><div class="cx-d-label">Minor basket</div><div class="cx-d-text">${esc(c.minor_branches.join(', '))}</div></div>` : ''}
      <div class="cx-d-sec"><div class="cx-d-label">About the course</div>
        <div class="cx-d-text cx-d-muted" id="cx-sheet-desc">${desc === null ? 'Loading…' : esc(desc || 'No description available.')}</div></div>
      ${c.category ? `<div class="cx-d-sec"><div class="cx-d-label">Category</div><div class="cx-d-text">${esc(c.category)}</div></div>` : ''}
    </div>`;
  sheet.hidden = false;
  showScrim('sheet');
  requestAnimationFrame(() => sheet.classList.add('is-on'));
  document.body.style.overflow = 'hidden';
  $('cx-sheet-close').addEventListener('click', closeSheet);
  $('cx-fav').addEventListener('click', () => toggleFav(c));
  $('cx-sheet-close').focus({ preventScroll: true });
  if (desc === null) {
    getJSON('/api/catalogue/descriptions').then(d => {
      DESC = d;
      const box = $('cx-sheet-desc');
      if (box && !sheet.hidden) box.textContent = d[c.id] || 'No description available.';
    }).catch(() => { const box = $('cx-sheet-desc'); if (box) box.textContent = 'Could not load the description.'; });
  }
}

function closeSheet() {
  if (sheet.hidden) return;
  sheet.classList.remove('is-on');
  hideScrim();
  document.body.style.overflow = '';
  setTimeout(() => { if (!sheet.classList.contains('is-on')) sheet.hidden = true; }, 280);
  if (sheetReturn) sheetReturn.focus({ preventScroll: true });
}

function toggleFav(c) {
  const list = favs();
  const normId = (s) => String(s || '').replace(/\s+/g, '').toUpperCase();
  const i = list.findIndex(f => normId(f.code) === c.id);
  if (i > -1) list.splice(i, 1); else list.push({ code: c.id, name: c.name });
  localStorage.setItem(favKey(), JSON.stringify(list));
  const on = i === -1;
  const sheetBtn = $('cx-fav');
  if (sheetBtn && !sheet.hidden) {
    sheetBtn.classList.toggle('is-fav', on);
    sheetBtn.setAttribute('aria-pressed', on);
    sheetBtn.innerHTML = `<i class="ti ${on ? 'ti-star-filled' : 'ti-star'}"></i>`;
  }
  const cardBtn = grid.querySelector(`.cx-card-star[data-fav-id="${c.id}"]`);
  if (cardBtn) {
    cardBtn.classList.toggle('is-fav', on);
    cardBtn.setAttribute('aria-pressed', on);
    cardBtn.setAttribute('aria-label', on ? 'Remove from favourites' : 'Add to favourites');
    cardBtn.title = on ? 'Remove from favourites' : 'Add to favourites';
    cardBtn.innerHTML = `<i class="ti ${on ? 'ti-star-filled' : 'ti-star'}"></i>`;
  }
  if (IS_FAVS_PAGE && !on) {
    COURSES = COURSES.filter(x => x.id !== c.id);
    if (!sheet.hidden) closeSheet();
    $('cx-sub').textContent = COURSES.length
      ? `${fmtInt(COURSES.length)} saved ${COURSES.length === 1 ? 'course' : 'courses'}.`
      : 'Your saved courses, with eligibility and mutual slot-clash checks.';
    apply();
    if (session && profile.degree && profile.department) loadEligibility();
  }
}

/* touch: drag the sheet down to close */
(() => {
  let y0 = null, dy = 0;
  sheet.addEventListener('touchstart', (e) => {
    const body = sheet.querySelector('.cx-sheet-body');
    if (body && body.contains(e.target) && body.scrollTop > 0) { y0 = null; return; }
    y0 = e.touches[0].clientY; dy = 0; sheet.style.transition = 'none';
  }, { passive: true });
  sheet.addEventListener('touchmove', (e) => {
    if (y0 === null || !PHONE.matches) return;
    dy = Math.max(0, e.touches[0].clientY - y0);
    sheet.style.transform = `translateY(${dy}px)`;
  }, { passive: true });
  sheet.addEventListener('touchend', () => {
    if (y0 === null) return;
    sheet.style.transition = ''; sheet.style.transform = '';
    if (dy > 110) closeSheet();
    y0 = null;
  });
})();

/* ── Filter pills & popovers ───────────────────────────────────── */
const pop = $('cx-pop');
let popKind = null, popAnchor = null;

function pillDefs() {
  const sortList = STATUSES ? [SORT_ELIG, ...SORTS] : SORTS;
  const sortLabel = (sortList.find(s => s.id === F.sort) || SORTS[0]).label;
  const openN = F.openYears.size + (F.onlyDept ? 1 : 0);
  const minorN = (F.minorDept ? 1 : 0) + (F.minorM ? 1 : 0) + (F.minorBasket ? 1 : 0);
  const minorLabel = (F.minorM && !F.minorBasket && !F.minorDept) ? 'Pure M-tag'
    : (F.minorBasket && !F.minorM && !F.minorDept) ? 'Minor basket' : 'Minor';
  return [
    { kind: 'dept',  icon: 'ti-building',  label: 'Department', n: F.depts.size },
    { kind: 'open',  icon: 'ti-users',     label: 'Open to',    n: openN },
    { kind: 'minor', icon: 'ti-certificate', label: minorLabel, n: minorN, hideN: minorN === 1 && minorLabel !== 'Minor' },
    { kind: 'slot',  icon: 'ti-clock',     label: 'Slot',       n: F.slots.size },
    { kind: 'grade', icon: 'ti-chart-bar', label: F.grade ? `${F.grade}%+ AA/AB` : 'Grading', n: (F.grade ? 1 : 0) + (F.graded ? 1 : 0), hideN: !!F.grade && !F.graded },
    { kind: 'level', icon: 'ti-stairs',    label: 'Level',      n: F.levels.size },
    { kind: 'more',  icon: 'ti-adjustments-horizontal', label: 'More', n: F.credits.size + F.types.size },
    { kind: 'sort',  icon: 'ti-arrows-sort', label: 'Sort', value: sortLabel, sort: true },
  ];
}

function renderPills() {
  $('cx-pills').innerHTML = pillDefs().map(p => `
    <button type="button" class="cx-pill${p.n ? ' is-on' : ''}${p.sort ? ' cx-pill-sort' : ''}" data-kind="${p.kind}"
            aria-haspopup="dialog" aria-expanded="${popKind === p.kind}">
      <i class="ti ${p.icon}" aria-hidden="true"></i>${esc(p.label)}${p.value ? `<span class="cx-sort-val">· ${esc(p.value)}</span>` : ''}
      ${p.n && !p.hideN ? `<span class="cx-pill-count">${p.n}</span>` : ''}
      <i class="ti ti-chevron-down" aria-hidden="true"></i>
    </button>`).join('');
}
$('cx-pills').addEventListener('click', (e) => {
  const b = e.target.closest('.cx-pill'); if (!b) return;
  if (popKind === b.dataset.kind) { closePop(); return; }
  openPop(b.dataset.kind, b);
});

const POP_TITLES = { dept: 'Department', open: 'Open to', minor: 'Minor courses', slot: 'Slot', grade: 'Grading', level: 'Level', more: 'More filters', sort: 'Sort by' };

function openPop(kind, anchor) {
  hidePeek();
  popKind = kind; popAnchor = anchor;
  renderPop();
  pop.hidden = false;
  if (PHONE.matches) { showScrim('pop'); document.body.style.overflow = 'hidden'; }
  placePop();
  requestAnimationFrame(() => pop.classList.add('is-on'));
  renderPills();
  const s = pop.querySelector('.cx-pop-search');
  if (s && !PHONE.matches) s.focus({ preventScroll: true });
}

function placePop() {
  if (PHONE.matches || !popAnchor) return;
  const anchor = document.querySelector(`.cx-pill[data-kind="${popKind}"]`) || popAnchor;
  const r = anchor.getBoundingClientRect();
  const w = pop.offsetWidth;
  let left = Math.min(r.left, window.innerWidth - w - 12);
  pop.style.left = Math.max(12, left) + 'px';
  pop.style.top = (r.bottom + 8) + 'px';
  pop.style.transformOrigin = (left < r.left ? 'top right' : 'top left');
}

function closePop() {
  if (!popKind) return;
  pop.classList.remove('is-on');
  popKind = null;
  if (scrimOwner === 'pop') hideScrim();
  if (sheet.hidden) document.body.style.overflow = '';
  setTimeout(() => { if (!popKind) pop.hidden = true; }, 220);
  renderPills();
}

function countFor(skip, test) {
  let n = 0;
  for (const c of COURSES) if (test(c) && matches(c, skip)) n++;
  return n;
}

function opt(on, main, sub, n, radio, data) {
  return `<button type="button" class="cx-opt${on ? ' is-on' : ''}" ${data}>
      <span class="cx-check${radio ? ' is-radio' : ''}"></span>
      <span class="cx-opt-main">${esc(main)}${sub ? `<span class="cx-opt-sub">${esc(sub)}</span>` : ''}</span>
      ${n != null ? `<span class="cx-opt-n">${fmtInt(n)}</span>` : ''}
    </button>`;
}

function renderPop(keepSearch) {
  const kind = popKind;
  pop.dataset.kind = kind;
  let body = '', search = keepSearch || '';
  if (kind === 'dept') {
    const q = norm(search);
    // Rows are ordered by the count they show (which follows the other filters), so the
    // departments that still have matching courses come first.
    const list = DEPTS.filter(d => !q || norm(d.id + ' ' + d.name).includes(q))
      .map(d => ({ d, n: countFor('dept', c => c.dept === d.id) }))
      .sort((a, b) => b.n - a.n || a.d.id.localeCompare(b.d.id));
    body = `<input class="cx-pop-search" id="cx-pop-q" type="search" placeholder="Find a department" value="${esc(search)}" autocomplete="off">
      <div class="cx-opts">${list.map(({ d, n }) => opt(F.depts.has(d.id), d.id + (d.name ? ' · ' + d.name : ''), '',
        n, false, `data-dept="${esc(d.id)}"${n ? '' : ' data-empty'}`)).join('') ||
        '<div class="cx-d-text cx-d-muted" style="padding:8px">No department matches.</div>'}</div>`;
  } else if (kind === 'open') {
    const myDept = canonDept(profile.department);
    const yearOpts = BATCH_YEARS.map(y =>
      opt(F.openYears.has(y), `Open to ${y} students`, '', countFor('open', c => (c.open_years || []).includes(y)), false, `data-open-year="${esc(y)}"`)
    ).join('');
    const myCount = myDept ? countFor('open', c => (c.only_depts || []).includes(myDept)) : null;
    const myDeptPicker = `<div style="margin-top:8px">
      <select id="cx-my-dept" class="cx-pop-select" aria-label="My department">
        <option value="">Pick your department…</option>
        ${DEPARTMENTS.map(d => `<option${d === myDept ? ' selected' : ''}>${esc(d)}</option>`).join('')}
      </select></div>`;
    body = `<div class="cx-group"><div class="cx-d-label">Batch year</div><div class="cx-opts">${yearOpts}</div></div>
      <div class="cx-group"><div class="cx-d-label">Department-only courses</div><div class="cx-opts">
        ${opt(F.onlyDept === '__MY__', 'Open to my department students only', myDept || 'Choose your department below', myCount, true, 'data-only-dept="__MY__"')}
      </div>${!myDept || F.onlyDept === '__MY__' ? myDeptPicker : ''}
      ${ONLY_DEPTS.length ? `<details style="margin-top:10px"><summary class="cx-d-label" style="cursor:pointer">Other departments only</summary>
        <div class="cx-opts" style="margin-top:6px">${ONLY_DEPTS.map(d =>
          opt(F.onlyDept === d.name, `Open to ${d.name} only`, '', countFor('open', c => (c.only_depts || []).includes(d.name)), true, `data-only-dept="${esc(d.name)}"`)
        ).join('')}</div></details>` : ''}
      </div>`;
  } else if (kind === 'minor') {
    const deptMatch = (c) => !F.minorDept || (c.minor_branches || []).includes(F.minorDept);
    const deptOpts = MINOR_BRANCHES
      .map(b => ({
        name: b.name,
        n: countFor('minor', c => {
          if (!(c.minor_branches || []).includes(b.name)) return false;
          if (F.minorM && F.minorBasket) return c.minor_m || c.minor_basket;
          if (F.minorM) return c.minor_m;
          if (F.minorBasket) return c.minor_basket;
          return c.minor;
        }),
      }))
      .sort((a, b) => a.name.localeCompare(b.name));
    const mCount = countFor('minor', c => deptMatch(c) && c.minor_m);
    const bCount = countFor('minor', c => deptMatch(c) && c.minor_basket);
    body = `<div class="cx-group"><div class="cx-d-label">1. Department of minor</div>
      <select id="cx-minor-dept" class="cx-pop-select" aria-label="Department of minor">
        <option value="">All minor departments</option>
        ${deptOpts.map(d => `<option value="${esc(d.name)}"${d.name === F.minorDept ? ' selected' : ''}>${esc(d.name)} (${fmtInt(d.n)})</option>`).join('')}
      </select></div>
      <div class="cx-group"><div class="cx-d-label">2. Course category</div><div class="cx-opts">
        ${opt(F.minorM, 'Pure M-tag', 'Dedicated M division courses', mCount, false, 'data-minor-m')}
        ${opt(F.minorBasket, 'Minor basket electives', 'Electives that count toward this minor', bCount, false, 'data-minor-basket')}
      </div></div>`;
  } else if (kind === 'slot') {
    body = `<div class="cx-chips cx-chips-slot">${SLOTS.map(s => `
      <button type="button" class="cx-chip${F.slots.has(s.id) ? ' is-on' : ''}" data-slot="${esc(s.id)}">
        ${esc(s.label)}<small>${esc(s.time || (s.id === 'L' ? 'Afternoon labs' : 'Not in the timetable'))}</small></button>`).join('')}</div>`;
  } else if (kind === 'grade') {
    body = `<div class="cx-d-label">Share of AA and AB grades last time</div>
      <div class="cx-opts">${GRADE_STEPS.map(g => opt(F.grade === g, g ? `At least ${g}%` : 'Any',
        '', countFor('grade', c => !g || c.aa_ab >= g), true, `data-grade="${g}"`)).join('')}</div>
      <div class="cx-group"><button type="button" class="cx-switch${F.graded ? ' is-on' : ''}" data-graded>
        Only courses with past grade data<span class="cx-switch-track"></span></button></div>`;
  } else if (kind === 'level') {
    const levels = [100, 200, 300, 400, 500, 600, 700];
    body = `<div class="cx-chips">${levels.map(l => {
      const n = countFor('level', c => (c.level >= 700 ? 700 : c.level) === l);
      return `<button type="button" class="cx-chip${F.levels.has(l) ? ' is-on' : ''}" data-level="${l}">
        ${l === 700 ? '700+' : l}<small>${fmtInt(n)} courses</small></button>`;
    }).join('')}</div>`;
  } else if (kind === 'more') {
    const credits = [...new Set(COURSES.map(c => creditBucket(c.credits)))]
      .sort((a, b) => parseInt(a, 10) - parseInt(b, 10));
    const badType = (t) => !t || t.startsWith('[') || t.length > 40 || ['[]', 'M', 'S1', 'S2', 'S3', 'S4', 'D1', 'D2'].includes(t);
    const types = [...new Set(COURSES.map(c => c.type).filter(t => !badType(t)))]
      .sort((a, b) => COURSES.filter(c => c.type === b).length - COURSES.filter(c => c.type === a).length);
    body = `<div class="cx-group"><div class="cx-d-label">Credits</div><div class="cx-chips-row">${credits.map(cr =>
        `<button type="button" class="cx-chip${F.credits.has(cr) ? ' is-on' : ''}" data-credits="${esc(cr)}">${esc(cr)}</button>`).join('')}</div></div>
      <div class="cx-group"><div class="cx-d-label">Course type</div><div class="cx-chips-row">${types.map(t =>
        `<button type="button" class="cx-chip${F.types.has(t) ? ' is-on' : ''}" data-type="${esc(t)}">${esc(t)}</button>`).join('')}</div></div>`;
  } else if (kind === 'sort') {
    const list = STATUSES ? [SORT_ELIG, ...SORTS] : SORTS;
    body = `<div class="cx-opts">${list.map(s => opt(F.sort === s.id, s.label, '', null, true, `data-sort="${s.id}"`)).join('')}</div>`;
  }
  const n = VIEW.length;
  pop.innerHTML = `
    <div class="cx-pop-head"><span class="cx-pop-title">${POP_TITLES[kind]}</span>
      ${kind !== 'sort' ? '<button type="button" class="cx-link" data-reset>Reset</button>' : ''}</div>
    <div class="cx-pop-body">${body}</div>
    ${kind !== 'sort' ? `<div class="cx-pop-foot">
      <button type="button" class="cx-link" data-reset>Reset</button>
      <button type="button" class="cx-btn" data-done>Show ${fmtInt(n)} ${n === 1 ? 'course' : 'courses'}</button></div>` : ''}`;
  if (PHONE.matches) pop.querySelector('.cx-pop-foot .cx-link') && pop.querySelector('.cx-pop-foot .cx-link').remove();
  else pop.querySelector('.cx-pop-head .cx-link') && pop.querySelector('.cx-pop-head .cx-link').remove();
  const s = $('cx-pop-q');
  if (s) s.addEventListener('input', () => {
    const pos = s.selectionStart;
    renderPop(s.value);
    const s2 = $('cx-pop-q'); s2.focus(); s2.setSelectionRange(pos, pos);
  });
  const myDepSel = $('cx-my-dept');
  if (myDepSel) myDepSel.addEventListener('change', () => {
    profile.department = myDepSel.value;
    localStorage.setItem('cx-profile', JSON.stringify({ degree: profile.degree, department: profile.department }));
    if (profile.department) F.onlyDept = '__MY__';
    apply(); renderPop(); renderPills();
    if (session && profile.degree && profile.department) loadEligibility();
  });
  const minorDepSel = $('cx-minor-dept');
  if (minorDepSel) minorDepSel.addEventListener('change', () => {
    F.minorDept = minorDepSel.value;
    apply(); renderPop(); renderPills();
  });
}

function toggleIn(set, v) { set.has(v) ? set.delete(v) : set.add(v); }

pop.addEventListener('click', (e) => {
  const t = e.target.closest('button'); if (!t) return;
  const d = t.dataset;
  if ('done' in d) { closePop(); return; }
  if ('reset' in d) {
    if (popKind === 'dept') F.depts.clear();
    if (popKind === 'open') { F.openYears.clear(); F.onlyDept = ''; }
    if (popKind === 'minor') { F.minorDept = ''; F.minorM = false; F.minorBasket = false; }
    if (popKind === 'slot') F.slots.clear();
    if (popKind === 'grade') { F.grade = 0; F.graded = false; }
    if (popKind === 'level') F.levels.clear();
    if (popKind === 'more') { F.credits.clear(); F.types.clear(); }
  }
  else if (d.dept) toggleIn(F.depts, d.dept);
  else if (d.openYear) toggleIn(F.openYears, d.openYear);
  else if (d.onlyDept !== undefined) F.onlyDept = (F.onlyDept === d.onlyDept ? '' : d.onlyDept);
  else if ('minorM' in d) F.minorM = !F.minorM;
  else if ('minorBasket' in d) F.minorBasket = !F.minorBasket;
  else if (d.slot !== undefined) toggleIn(F.slots, d.slot);
  else if (d.grade !== undefined) F.grade = Number(d.grade);
  else if ('graded' in d) F.graded = !F.graded;
  else if (d.level) toggleIn(F.levels, Number(d.level));
  else if (d.credits) toggleIn(F.credits, d.credits);
  else if (d.type) toggleIn(F.types, d.type);
  else if (d.sort) { F.sort = d.sort; apply(); closePop(); window.scrollTo({ top: Math.min(window.scrollY, gridTop()), behavior: 'smooth' }); return; }
  else return;
  apply();
  const q = $('cx-pop-q');
  renderPop(q ? q.value : '');
  renderPills();
});

scrim.addEventListener('click', () => { if (scrimOwner === 'sheet') closeSheet(); else closePop(); });
// desktop: a click anywhere outside the popover and the pills closes it (another pill switches to it)
document.addEventListener('pointerdown', (e) => {
  if (!popKind || PHONE.matches) return;
  if (pop.contains(e.target) || e.target.closest('.cx-pill')) return;
  closePop();
});
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (!sheet.hidden) closeSheet(); else if (popKind) closePop();
});
window.addEventListener('resize', () => { if (popKind) placePop(); hidePeek(); });

/* ── Search, clear, sticky bar ─────────────────────────────────── */
const qInput = $('cx-q');
let qTimer = 0;
qInput.addEventListener('input', () => {
  $('cx-q-clear').hidden = !qInput.value;
  clearTimeout(qTimer);
  qTimer = setTimeout(() => { F.q = norm(qInput.value.trim()); apply(); }, 120);
});
$('cx-q-clear').addEventListener('click', () => {
  qInput.value = ''; $('cx-q-clear').hidden = true; F.q = ''; apply(); qInput.focus();
});

function clearAll() {
  Object.assign(F, freshFilters(F.sort));
  qInput.value = ''; $('cx-q-clear').hidden = true;
  renderPills(); renderMe(); apply();
}
$('cx-clear').addEventListener('click', clearAll);
$('cx-empty-clear').addEventListener('click', clearAll);

function gridTop() { return $('cx-grid').getBoundingClientRect().top + window.scrollY - 200; }

const bar = $('cx-bar');
new IntersectionObserver(([e]) => bar.classList.toggle('is-stuck', e.intersectionRatio < 1),
  { rootMargin: '-57px 0px 0px 0px', threshold: [1] }).observe(bar);

load();
})();
