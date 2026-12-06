/* ushi - prompts page. ?project=<transcript>: its Beautify prompts (saved in the transcript's
 * prompts/beautify/<name>.txt) and its project's Facts / Summary prompts; ?folder=<id>: only the
 * project's (saved in <folder>/ushi/prompts/<name>.txt). A prompt without its own copy uses the
 * built-in default. {name} is a placeholder the app fills in on every run. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function api(method, url, body) {
  const res = await fetch(url, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) {
    const msg = (data && (data.detail || data.error)) || `${res.status} ${res.statusText}`;
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data;
}
function toast(text, level = 'info', ms = 4200) {
  const el = document.createElement('div');
  el.className = `toast ${level}`;
  el.innerHTML = `<span>${esc(text)}</span>`;
  $('#toasts').appendChild(el);
  setTimeout(() => { el.style.transition = 'opacity .3s'; el.style.opacity = '0'; setTimeout(() => el.remove(), 300); }, ms);
}
const fail = e => toast(e.message || String(e), 'error', 7000);

// Theme: same switch and storage as the main window
function applyTheme(t) { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; }
try { applyTheme(localStorage.getItem('vr-theme')); } catch (_) { /* */ }
$('#themeBtn').onclick = () => {
  const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  const t = dark ? 'light' : 'dark';
  applyTheme(t);
  try { localStorage.setItem('vr-theme', t); } catch (_) { /* */ }
};

const qs = new URLSearchParams(location.search);
const project = qs.get('project') || '';
// Each prompt has an id "<scope>:<name>": scope t = the transcript's Beautify prompts, p = the project's
const st = { prompts: [], sel: '', drafts: {}, folder: qs.get('folder') || '', folderName: '' };
const cur = () => st.prompts.find(p => p.id === st.sel) || st.prompts[0];
const textOf = p => (p.id in st.drafts ? st.drafts[p.id] : p.text);
const dirty = p => p.id in st.drafts && st.drafts[p.id] !== p.text;
const tag = (list, scope) => list.map(p => ({ ...p, scope, id: `${scope}:${p.name}` }));
const usedIn = text => new Set([...text.matchAll(/\{(\w+)\}/g)].map(m => m[1]));

function renderNav() {
  const item = p => `<button class="p-item ${p.id === (cur() || {}).id ? 'sel' : ''}" data-name="${esc(p.id)}">
      <span class="p-name">${esc(p.title)}${dirty(p) ? '<span class="p-tag dirty">unsaved</span>' : p.custom ? '<span class="p-tag">own</span>' : ''}</span>
      <span class="p-help">${esc(p.help)}</span></button>`;
  const t = st.prompts.filter(p => p.scope === 't'), f = st.prompts.filter(p => p.scope === 'p');
  $('#nav').innerHTML = (t.length ? `<div class="p-group">Beautify · transcript <b data-no-i18n>${esc(project)}</b></div>${t.map(item).join('')}` : '')
    + (f.length ? `<div class="p-group">Facts, summary &amp; key frames · project <b data-no-i18n>${esc(st.folderName)}</b></div>${f.map(item).join('')}` : '')
    + `<div class="p-nav-foot">Beautify prompts apply to this transcript only (its <code>prompts/beautify/</code> folder); Facts, Summary and Key frames prompts to every transcript of the project (<code>ushi/prompts/</code>).
       Marked <span class="p-tag">own</span>: changed from the built-in one.</div>`;
}

// The text area is built once per prompt (so typing keeps the cursor); the rest follows the text.
function renderEdit() {
  const p = cur();
  if (!p) return;
  $('#edit').innerHTML = `<div id="pMeta" style="display:contents"></div>
    <textarea class="p-text" id="pText" spellcheck="false"></textarea>
    <div class="p-note" id="pNote"></div>`;
  const ta = $('#pText');
  ta.value = textOf(p);
  ta.oninput = () => { st.drafts[p.id] = ta.value; renderNav(); renderMeta(); };
  renderMeta();
}

function renderMeta() {
  const p = cur();
  const text = textOf(p);
  const used = usedIn(text);
  const known = Object.keys(p.placeholders);
  const missing = known.filter(k => !used.has(k) && p.default.includes(`{${k}}`));
  const unknown = [...used].filter(k => !known.includes(k));
  $('#pMeta').innerHTML = `
    <div class="p-head">
      <div><h2>${esc(p.title)}</h2><p>${esc(p.help)}</p></div>
      <div class="spacer"></div>
      <div class="p-actions">
        <button class="ghost-btn small" id="pReset" ${text === p.default ? 'disabled' : ''} title="Put the built-in prompt back (saved when you press Save)">Reset to default</button>
        <button class="ghost-btn small" id="pRevert" ${dirty(p) ? '' : 'disabled'} title="Throw away the unsaved changes">Revert</button>
        <button class="primary-btn" id="pSave" ${dirty(p) ? '' : 'disabled'} title="⌘S">Save</button>
      </div>
    </div>
    ${known.length ? `<div class="p-ph"><span class="p-ph-label">Placeholders</span>${known.map(k =>
      `<button class="p-chip ${missing.includes(k) ? 'missing' : ''}" data-ph="${k}" title="${esc(p.placeholders[k])}${missing.includes(k) ? ' - not in the prompt; click to insert' : ' - click to insert'}">{${k}}</button>`).join('')}</div>` : ''}
    ${missing.length ? `<div class="p-warn">Not used: ${missing.map(k => `<b>{${esc(k)}}</b>`).join(', ')}. The model won't get that part of the input.</div>` : ''}
    ${unknown.length ? `<div class="p-warn">Unknown: ${unknown.map(k => `<b>{${esc(k)}}</b>`).join(', ')}. They are sent as they are, not filled in.</div>` : ''}`;
  $('#pNote').innerHTML = `${p.custom ? 'Its own version of this prompt is used.' : 'The built-in prompt is used.'}
    Text in <code>{braces}</code> that isn't a placeholder above is sent as is.`;
  const setText = t => { const ta = $('#pText'); ta.value = t; st.drafts[p.id] = t; renderNav(); renderMeta(); };
  $('#pSave').onclick = save;
  $('#pRevert').onclick = () => { delete st.drafts[p.id]; setText(p.text); delete st.drafts[p.id]; renderNav(); renderMeta(); };
  $('#pReset').onclick = () => setText(p.default);
  $('#pMeta').querySelectorAll('[data-ph]').forEach(b => b.onclick = () => {
    const t = $('#pText');
    t.focus();
    t.setRangeText(`{${b.dataset.ph}}`, t.selectionStart, t.selectionEnd, 'end');
    t.dispatchEvent(new Event('input'));
  });
}

function renderAll() { renderNav(); renderEdit(); }

async function save() {
  const p = cur();
  if (!dirty(p)) return;
  try {
    const body = { [p.name]: st.drafts[p.id] };
    if (p.scope === 't') {
      const d = await api('PUT', `/api/projects/${encodeURIComponent(project)}/prompts`, body);
      st.prompts = [...tag(d.prompts, 't'), ...st.prompts.filter(x => x.scope === 'p')];
    } else {
      const d = await api('PUT', `/api/folders/${encodeURIComponent(st.folder)}/prompts`, body);
      st.prompts = [...st.prompts.filter(x => x.scope === 't'), ...tag(d.prompts, 'p')];
    }
    delete st.drafts[p.id];
    renderNav(); renderMeta();
    toast(p.scope === 't' ? 'Saved. The next Beautify run of this transcript uses it.' : 'Saved. The project\'s next facts / summaries use it.', 'ok');
  } catch (e) { fail(e); }
}

$('#nav').onclick = e => {
  const b = e.target.closest('[data-name]');
  if (!b) return;
  st.sel = b.dataset.name;
  renderAll();
};
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key === 's') { e.preventDefault(); save(); }
});
window.addEventListener('beforeunload', e => {
  if (st.prompts.some(dirty)) { e.preventDefault(); e.returnValue = ''; }
});

(async () => {
  if (!project && !st.folder) { $('#edit').innerHTML = '<div class="empty"><h3>Nothing to edit</h3><p>Open this page from the Beautify menu or the Projects page.</p></div>'; return; }
  try {
    let list = [];
    if (project) {
      const [d, all] = await Promise.all([api('GET', `/api/projects/${encodeURIComponent(project)}/prompts`), api('GET', '/api/projects')]);
      list = tag(d.prompts, 't');
      st.folder = (all.find(x => x.name === project) || {}).folder || 'default';
    }
    const f = await api('GET', `/api/folders/${encodeURIComponent(st.folder)}/prompts`);
    st.folderName = f.name;
    st.prompts = [...list, ...tag(f.prompts, 'p')];
    $('#projSub').textContent = project ? `${project} · ${f.name}` : f.name;
    const want = qs.get('prompt');
    st.sel = (st.prompts.find(p => p.name === want) || st.prompts[0]).id;
    renderAll();
  } catch (e) { fail(e); }
})();
