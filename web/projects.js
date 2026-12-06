/* ushi - Projects page: project folders (one per client, say), each with its transcripts and its
 * knowledge (ushi/knowledge/): the project's notes, facts extracted from each transcript, other
 * files. Beautify reads all of them for every transcript of the project. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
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

function applyTheme(t) { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; }
try { applyTheme(localStorage.getItem('vr-theme')); } catch (_) { /* */ }
$('#themeBtn').onclick = () => {
  const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  const t = dark ? 'light' : 'dark';
  applyTheme(t);
  try { localStorage.setItem('vr-theme', t); } catch (_) { /* */ }
};

const ICON = {
  folder: '<svg viewBox="0 0 20 20" class="ico"><path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h3.2l1.6 1.8h6.2A1.5 1.5 0 0 1 17 8.3v6.2a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5z"/></svg>',
  edit: '<svg viewBox="0 0 20 20" class="ico"><path d="M13.5 3.5l3 3L7 16H4v-3z"/><path d="M11.5 5.5l3 3"/></svg>',
  trash: '<svg viewBox="0 0 20 20" class="ico"><path d="M4 6h12M8 6V4.5h4V6M6 6l.7 10h6.6L14 6"/></svg>',
  doc: '<svg viewBox="0 0 20 20" class="ico"><path d="M6 3h6l3 3v11H6z"/><path d="M12 3v3h3M8.5 10h4M8.5 13h4"/></svg>',
  spark: '<svg viewBox="0 0 20 20" class="ico"><path d="M10 2.5l1.6 4.4 4.4 1.6-4.4 1.6L10 14.5l-1.6-4.4L4 8.5l4.4-1.6z"/><path d="M15.5 13l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/></svg>',
  notes: '<svg viewBox="0 0 20 20" class="ico"><path d="M5 3h10v14H5z"/><path d="M8 7h4M8 10h4M8 13h2"/></svg>',
  chat: '<svg viewBox="0 0 20 20" class="ico"><path d="M4 4h12v9H8l-4 3z"/></svg>',
};
const STATUS = {
  new: ['New', 'not extracted yet'], changed: ['Changed', 'new sessions or a new Beautified version since the extraction'],
  done: ['Extracted', 'facts are up to date'], edited: ['Edited', 'the facts file was changed by hand: Extract leaves it alone'],
  empty: ['Empty', 'no speech yet'],
};

const st = { folders: [], fid: null, data: null, renaming: false, voices: null, voiceEval: null, clips: { project: false, personal: false } };
const qs = new URLSearchParams(location.search);

const fmtTime = t => (t ? new Date(t * 1000).toLocaleString('en', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
const fmtSize = b => (b >= 1024 ? `${(b / 1024).toFixed(b >= 10240 ? 0 : 1)} KB` : `${b} B`);
const cur = () => st.folders.find(f => f.id === st.fid);

// ── Folder list ─────────────────────────────────────────────────────────────
function renderFolders() {
  $('#folders').innerHTML = st.folders.map(f => `
    <button class="pf-item ${f.id === st.fid ? 'on' : ''}" data-f="${esc(f.id)}">
      <span class="pf-item-name">${esc(f.name)}${f.default ? ' <span class="pf-tag">default</span>' : ''}</span>
      <span class="pf-item-sub">${f.count} transcript${f.count === 1 ? '' : 's'}${f.exists ? '' : ' · <span class="b-bad">folder missing</span>'}</span>
      <span class="pf-item-path mono" data-no-i18n>${esc(f.path)}</span>
    </button>`).join('');
}
$('#folders').addEventListener('click', e => {
  const b = e.target.closest('[data-f]'); if (!b) return;
  select(b.dataset.f);
});

async function loadFolders() {
  st.folders = await api('GET', '/api/folders');
  if (!cur()) st.fid = (st.folders.find(f => f.id === qs.get('folder')) || st.folders[0] || {}).id;
  renderFolders();
}

async function select(fid) {
  st.fid = fid; st.renaming = false;
  history.replaceState(null, '', `/projects?folder=${encodeURIComponent(fid)}`);
  renderFolders();
  await loadDetail();
}

async function loadDetail() {
  if (!st.fid) { $('#detail').innerHTML = ''; return; }
  try {
    const fid = st.fid;
    const [data, voices] = await Promise.all([
      api('GET', `/api/folders/${encodeURIComponent(fid)}/knowledge`),
      api('GET', `/api/voices?folder=${encodeURIComponent(fid)}`).catch(() => null)]);
    if (fid !== st.fid) return;
    if (st.data && st.data.folder && st.data.folder.id !== fid) st.voiceEval = null;
    st.data = data; st.voices = voices;
    renderDetail();
  } catch (e) { fail(e); }
}

// ── Detail: header, knowledge, transcripts ──────────────────────────────────
function jobLine(job) {
  if (!job) return '';
  if (job.status === 'running') {
    const n = job.todo.length, k = job.done.length + Object.keys(job.errors).length;
    return `<div class="pf-job running"><span class="spinner"></span>
      <div class="pf-job-main"><b>Extracting facts</b> · ${k + 1} of ${n}: <span class="mono">${esc(job.current || '…')}</span>${job.step ? ` <span class="pf-muted">(${esc(job.step)})</span>` : ''}
        <div class="pf-bar"><i style="width:${n ? Math.round(100 * k / n) : 0}%"></i></div></div>
      <button class="ghost-btn small" id="stopBtn" ${job.stop ? 'disabled' : ''}>${job.stop ? 'Stopping…' : 'Stop after this one'}</button></div>`;
  }
  const errs = Object.entries(job.errors || {});
  const what = job.status === 'stopped' ? 'Stopped' : job.todo.length ? 'Done' : 'Nothing new to extract';
  return `<div class="pf-job ${errs.length ? 'bad' : 'ok'}"><div class="pf-job-main"><b>${what}</b>${job.done.length ? ` · ${job.done.length} transcript${job.done.length === 1 ? '' : 's'} extracted` : ''}
    ${errs.map(([n, m]) => `<div class="pf-err"><span class="mono">${esc(n)}</span>: ${esc(m)}</div>`).join('')}</div></div>`;
}

function fileRow(f) {
  const kind = f.kind === 'notes' ? `<span class="pf-badge notes">Project notes</span>`
    : f.kind === 'facts' ? `<span class="pf-badge facts" title="Extracted from the transcript “${esc(f.transcript)}”">Facts</span>` : '<span class="pf-badge">File</span>';
  return `<div class="pf-file" data-file="${esc(f.name)}">
    <span class="pf-ficon">${f.kind === 'notes' ? ICON.notes : ICON.doc}</span>
    <button class="pf-fname mono" data-edit title="Open to read or edit" data-no-i18n>${esc(f.name)}</button>
    ${kind}${f.edited ? '<span class="pf-badge edited" title="Changed by hand since the extraction: Extract facts leaves it alone">edited</span>' : ''}
    <span class="pf-fmeta">${fmtSize(f.size)} · ${esc(fmtTime(f.mtime))}</span>
    <span class="pf-factions">
      ${f.kind === 'facts' ? `<button class="ghost-btn small" data-reextract="${esc(f.transcript)}" title="Extract the facts of “${esc(f.transcript)}” again (replaces this file)">Re-extract</button>` : ''}
      <button class="ghost-btn small" data-edit>${ICON.edit}Edit</button>
      <button class="ghost-btn small pm-del" data-delete>${ICON.trash}</button>
    </span></div>`;
}

function transcriptRow(t) {
  const [label, help] = STATUS[t.status] || [t.status, ''];
  return `<div class="pf-tr">
    <a class="pf-tname" href="/?${new URLSearchParams({ project: t.name })}" title="Open in the main window" data-no-i18n>${esc(t.name)}</a>
    <span class="pf-muted">${t.sessions} session${t.sessions === 1 ? '' : 's'}</span>
    <span class="pf-status ${t.status}" title="${esc(help)}">${label}</span>
    <span class="pf-muted pf-when">${t.extracted ? `extracted ${esc(t.extracted)}` : ''}</span>
    ${t.status !== 'empty' && t.status !== 'new' ? `<button class="link-btn" data-reextract="${esc(t.name)}">Re-extract</button>` : '<span></span>'}
  </div>`;
}

function renderDetail() {
  const d = st.data, f = d.folder, job = d.job;
  const running = job && job.status === 'running';
  const todo = d.transcripts.filter(t => t.status === 'new' || t.status === 'changed').length;
  const head = st.renaming
    ? `<form class="pm-rename" id="renameForm"><input class="field" name="name" value="${esc(f.name)}" autocomplete="off">
         <button class="primary-btn small" type="submit">Rename</button><button class="ghost-btn small" type="button" id="renameCancel">Cancel</button></form>`
    : `<h1 class="pf-h1">${esc(f.name)}</h1>`;
  $('#detail').innerHTML = `
    <div class="panel pf-card pf-head">
      <div class="pf-head-row">
        <div class="pf-names">${head}
          <div class="pf-path mono" data-no-i18n title="The project folder">${esc(f.path)}</div>
          <div class="pf-muted">Transcripts: <span class="mono" data-no-i18n>${esc(f.transcripts)}</span></div></div>
        <div class="pm-actions">
          <button class="ghost-btn small" data-reveal="folder">${ICON.folder}Open</button>
          <button class="ghost-btn small" id="renameBtn">${ICON.edit}Rename</button>
          ${f.default ? '' : `<button class="ghost-btn small pm-del" id="removeBtn" title="Forget this project here; nothing on disk is deleted">${ICON.trash}Remove from list</button>`}
        </div>
      </div>
      <div class="pf-links"><a class="link-btn" href="/?folder=${encodeURIComponent(f.id)}">Open in the main window</a>
        <a class="link-btn" href="/manage?folder=${encodeURIComponent(f.id)}">Manage its transcripts</a>
        <a class="link-btn" href="/batch?folder=${encodeURIComponent(f.id)}">Batch into it</a></div>
    </div>

    <div class="panel pf-card pf-soon">${ICON.chat}<div><b>Ask the project</b> <span class="pf-muted">- coming soon: a chat about everything in this project, built on the knowledge below.</span></div></div>

    <div class="panel pf-card">
      <div class="pf-sec-head"><h2>Knowledge</h2>
        <span class="pf-muted">Every Beautify in this project reads all of these files: names, terms, what was said before.</span>
        <div class="spacer"></div>
        <button class="ghost-btn small" data-reveal="knowledge">${ICON.folder}Open folder</button>
        <button class="ghost-btn small" id="newFileBtn">+ New file</button>
        <a class="ghost-btn small" href="/prompts?folder=${encodeURIComponent(f.id)}" target="ushi-prompts" title="The prompts facts and summaries are made with, in this project">Prompts…</a>
        <button class="primary-btn small" id="extractBtn" ${running ? 'disabled' : ''} title="Visit the transcripts not extracted yet (or changed since) and write a facts file for each">${ICON.spark}Extract facts${todo ? ` (${todo})` : ''}</button>
      </div>
      ${jobLine(job)}
      <div class="pf-files">${d.files.length ? d.files.map(fileRow).join('')
        : '<div class="pf-empty">No knowledge yet. <b>Extract facts</b> writes one file per transcript; Notes → <b>Send to project knowledge</b> fills the project notes.</div>'}</div>
    </div>

    <div class="panel pf-card">
      <div class="pf-sec-head"><h2>Transcripts</h2><span class="pf-muted">${d.transcripts.length} in this project</span><div class="spacer"></div>
        <a class="ghost-btn small" id="addTaskBtn" href="/batch?folder=${encodeURIComponent(f.id)}" target="ushi-batch" title="Videos, YouTube links or audio files to transcribe into this project (Batch)">Add transcription task…</a>
        <button class="ghost-btn small" id="importBtn" title="Existing meeting transcripts (.vtt, .srt, Teams .docx / .txt): a transcript each, ready to beautify">Import transcripts…</button>
        <input type="file" id="importFile" accept=".vtt,.srt,.docx,.txt" multiple hidden></div>
      <div class="pf-trs">${d.transcripts.length ? d.transcripts.map(transcriptRow).join('')
        : '<div class="pf-empty">No transcripts yet. Create one in the main window (Transcript → New transcript…) or with Batch.</div>'}</div>
    </div>

    <div class="panel pf-card" id="voicesCard"></div>`;
  renderVoices();
  const inp = $('#renameForm input'); if (inp) { inp.focus(); inp.select(); }
}

$('#detail').addEventListener('click', async e => {
  const t = e.target;
  const f = cur(); if (!f) return;
  const fid = encodeURIComponent(f.id);
  const rv = t.closest('[data-reveal]');
  if (rv) return api('POST', `/api/folders/${fid}/reveal`, { what: rv.dataset.reveal }).catch(fail);
  if (t.closest('#renameBtn')) { st.renaming = true; return renderDetail(); }
  if (t.closest('#renameCancel')) { st.renaming = false; return renderDetail(); }
  if (t.closest('#removeBtn')) return confirmRemove(f);
  if (t.closest('#extractBtn')) return extract([]);
  if (t.closest('#stopBtn')) return api('POST', `/api/folders/${fid}/extract/stop`).catch(fail);
  if (t.closest('#importBtn')) return $('#importFile').click();
  if (t.closest('#newFileBtn')) return editFile(null);
  const re = t.closest('[data-reextract]');
  if (re) return extract([re.dataset.reextract]);
  const row = t.closest('[data-file]');
  if (row && t.closest('[data-edit]')) return editFile(row.dataset.file);
  if (row && t.closest('[data-delete]')) return confirmDeleteFile(row.dataset.file);
});
$('#detail').addEventListener('submit', async e => {
  if (e.target.id !== 'renameForm') return;
  e.preventDefault();
  try {
    await api('POST', `/api/folders/${encodeURIComponent(st.fid)}`, { name: e.target.elements.name.value });
    st.renaming = false;
    await loadFolders(); await loadDetail();
  } catch (err) { fail(err); }
});

async function extract(force) {
  try {
    const job = await api('POST', `/api/folders/${encodeURIComponent(st.fid)}/extract`, { force });
    st.data.job = job;
    if (!job.todo.length) toast('Every transcript is extracted already. Re-extract one to do it again.');
    renderDetail();
  } catch (e) { fail(e); }
}

// ── Modals ──────────────────────────────────────────────────────────────────
function openModal(html, onMount, wide) {
  $('#modalBody').innerHTML = html;
  $('#modalBody').classList.toggle('pf-wide', !!wide);
  $('#modal').classList.remove('hidden');
  $$('[data-close]', $('#modalBody')).forEach(b => { b.onclick = closeModal; });
  if (onMount) onMount($('#modalBody'));
}
function closeModal() { $('#modal').classList.add('hidden'); }
$('#modal').addEventListener('mousedown', e => { if (e.target.id === 'modal') closeModal(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });

async function editFile(name) {
  const fid = encodeURIComponent(st.fid);
  let text = '';
  if (name) {
    try { text = (await api('GET', `/api/folders/${fid}/knowledge/${encodeURIComponent(name)}`)).text; } catch (e) { fail(e); return; }
  }
  const info = name && (st.data.files.find(f => f.name === name) || {});
  openModal(`
    <div class="modal-head"><h2>${name ? esc(name) : 'New knowledge file'}</h2>
      <p>${!name ? 'A Markdown or text file in the project knowledge: every Beautify in this project reads it.'
        : info.kind === 'notes' ? 'The project notes: corrections and who\'s who for every transcript of the project. New transcripts start with a copy.'
          : info.kind === 'facts' ? `Facts extracted from “${esc(info.transcript)}”. Once you change it, Extract facts leaves it alone (Re-extract replaces it).` : 'A file of the project knowledge.'}</p></div>
    <div class="modal-body">
      ${name ? '' : '<div class="frow"><label for="kfName">File name</label><input class="field" id="kfName" placeholder="e.g. glossary.md" autocomplete="off"></div>'}
      <textarea class="field pf-editor" id="kfText" spellcheck="true" data-no-i18n>${esc(text)}</textarea></div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="kfSave">Save</button></div>`,
  root => {
    (name ? $('#kfText', root) : $('#kfName', root)).focus();
    $('#kfSave', root).onclick = async () => {
      let n = name || $('#kfName', root).value.trim();
      if (!n) { toast('Give the file a name', 'error'); return; }
      if (!/\.(md|txt)$/i.test(n)) n += '.md';
      try {
        await api('PUT', `/api/folders/${fid}/knowledge/${encodeURIComponent(n)}`, { text: $('#kfText', root).value });
        closeModal();
        toast(`${n} saved`, 'ok');
        loadDetail();
      } catch (e) { fail(e); }
    };
  }, true);
}

function confirmDeleteFile(name) {
  const info = st.data.files.find(f => f.name === name) || {};
  openModal(`<div class="modal-head"><h2>Delete ${esc(name)}?</h2>
      <p>${info.kind === 'facts' ? `Its transcript “${esc(info.transcript)}” counts as not extracted again: the next Extract facts writes it anew.` : 'Beautify stops reading it. This can\'t be undone.'}</p></div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="danger-btn" id="delGo">Delete</button></div>`,
  root => {
    $('#delGo', root).focus();
    $('#delGo', root).onclick = async () => {
      try {
        await api('DELETE', `/api/folders/${encodeURIComponent(st.fid)}/knowledge/${encodeURIComponent(name)}`);
        closeModal(); loadDetail();
      } catch (e) { fail(e); }
    };
  });
}

// ── Import meeting transcripts ──────────────────────────────────────────────
$('#detail').addEventListener('change', e => {
  if (e.target.id !== 'importFile' || !e.target.files.length) return;
  importDialog([...e.target.files]);
  e.target.value = '';
});

function importDialog(files) {
  const f = cur();
  openModal(`
    <div class="modal-head"><h2>Import ${files.length} transcript${files.length === 1 ? '' : 's'}</h2>
      <p>Into the project <b>${esc(f.name)}</b>: each file becomes a transcript with its speakers and times (the meeting date from the file name when it has one).</p></div>
    <div class="modal-body">
      <div class="pf-imp-list mono" data-no-i18n>${files.map(x => esc(x.name)).join('<br>')}</div>
      <label class="switch pf-imp-opt"><input type="checkbox" id="impB" checked><span class="knob"></span>Beautify each one (final version)</label>
      <label class="switch pf-imp-opt"><input type="checkbox" id="impF" checked><span class="knob"></span>Extract facts (into the project knowledge)</label>
      <div class="pf-muted">Beautify and facts run one transcript at a time in the <a href="/batch" target="ushi-batch">Batch</a> queue.</div>
    </div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="impGo">Import</button></div>`,
  root => {
    $('#impGo', root).onclick = async () => {
      const go = $('#impGo', root); go.disabled = true;
      const beautify = $('#impB', root).checked, facts = $('#impF', root).checked;
      const done = [], errors = [];
      for (const [i, file] of files.entries()) {
        go.textContent = `Importing ${i + 1} of ${files.length}…`;
        try {
          const res = await fetch(`/api/folders/${encodeURIComponent(f.id)}/import?${new URLSearchParams({ name: file.name, mtime: String(file.lastModified / 1000) })}`,
            { method: 'PUT', body: file });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.detail || res.statusText);
          done.push({ ...data, title: file.name });
        } catch (e) { errors.push(`${file.name}: ${e.message}`); }
      }
      if (done.length && (beautify || facts)) {
        try { await api('POST', `/api/folders/${encodeURIComponent(f.id)}/import/queue`, { items: done, beautify, facts }); }
        catch (e) { errors.push(e.message); }
      }
      closeModal();
      if (done.length) toast(`${done.length} transcript${done.length === 1 ? '' : 's'} imported${beautify || facts ? ': Beautify / facts are queued in Batch' : ''}`, 'ok', 6000);
      errors.forEach(m => toast(m, 'error', 9000));
      await loadFolders(); await loadDetail();
    };
  });
}

function newFolderDialog() {
  openModal(`
    <div class="modal-head"><h2>New project</h2><p>A project is a folder, anywhere you like (one per client, say). Its transcripts go to <code>&lt;folder&gt;/ushi/transcripts/</code>, what is known across them to <code>&lt;folder&gt;/ushi/knowledge/</code>. A folder that already has an <code>ushi/</code> folder is picked up with everything in it.</p></div>
    <div class="modal-body">
      <div class="frow"><label for="nfName">Name</label><input class="field" id="nfName" placeholder="e.g. Acme" autocomplete="off"></div>
      <div class="frow"><label for="nfPath">Folder</label><div class="pf-pathrow"><input class="field mono" id="nfPath" placeholder="/Users/me/Clients/Acme" autocomplete="off" data-no-i18n><button class="ghost-btn" id="nfPick">Choose…</button></div></div>
    </div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="nfCreate">Create project</button></div>`,
  root => {
    $('#nfName', root).focus();
    $('#nfPick', root).onclick = async () => {
      try {
        const r = await api('POST', '/api/folders/pick');
        if (r.path) {
          $('#nfPath', root).value = r.path;
          if (!$('#nfName', root).value.trim()) $('#nfName', root).value = r.path.split(/[\\/]/).filter(Boolean).pop() || '';
        }
      } catch (e) { fail(e); }
    };
    const go = async () => {
      try {
        const f = await api('POST', '/api/folders', { name: $('#nfName', root).value, path: $('#nfPath', root).value });
        closeModal();
        if (f.shadowed && f.shadowed.length) toast(`Transcripts with the same names exist elsewhere, so these stay hidden: ${f.shadowed.join(', ')}`, 'error', 9000);
        else toast(`Project “${f.name}” created`, 'ok');
        await loadFolders(); await select(f.id);
      } catch (e) { fail(e); }
    };
    $('#nfCreate', root).onclick = go;
    $$('input', root).forEach(i => { i.onkeydown = e => { if (e.key === 'Enter') go(); }; });
  });
}
$('#addBtn').onclick = newFolderDialog;

function confirmRemove(f) {
  openModal(`<div class="modal-head"><h2>Remove “${esc(f.name)}” from the list?</h2>
      <p>ushi forgets this project. Nothing on disk is deleted: its ${f.count} transcript${f.count === 1 ? '' : 's'} and knowledge stay in <code>${esc(f.path)}</code>, and adding the folder again brings everything back.</p></div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="danger-btn" id="rmGo">Remove from list</button></div>`,
  root => {
    $('#rmGo', root).onclick = async () => {
      try {
        await api('DELETE', `/api/folders/${encodeURIComponent(f.id)}`);
        closeModal(); st.fid = null;
        await loadFolders(); await select(st.fid);
      } catch (e) { fail(e); }
    };
  });
}

// ── Voices: the project's voice bank and the personal one ───────────────────
const vq = (extra = {}) => new URLSearchParams({ folder: st.fid, ...extra }).toString();
const fmtMin = sec => (sec >= 60 ? `${(sec / 60).toFixed(sec >= 600 ? 0 : 1)} min` : `${Math.round(sec || 0)} s`);

function voicesJobLine(job) {
  if (!job) return '';
  const what = job.mode === 'identify' ? 'Re-identifying speakers' : 'Learning voices from old meetings';
  if (job.status === 'running') {
    return `<div class="pf-job running"><span class="spinner"></span><div class="pf-job-main"><b>${what}</b> · ${job.done} of ${job.total}
      <div class="pf-bar"><i style="width:${job.total ? Math.round(100 * job.done / job.total) : 0}%"></i></div></div></div>`;
  }
  const errs = job.errors || [];
  return `<div class="pf-job ${errs.length ? 'bad' : 'ok'}"><div class="pf-job-main"><b>${job.mode === 'identify' ? 'Speakers re-identified' : 'Voices learned'}</b> · ${job.total} meeting${job.total === 1 ? '' : 's'}
    ${errs.slice(0, 5).map(m => `<div class="pf-err mono">${esc(m)}</div>`).join('')}</div></div>`;
}

function personRow(p, bank) {
  const manual = p.samples ? Math.round(100 * p.manual / p.samples) : 0;
  const other = bank === 'project' ? 'personal' : 'project';
  return `<div class="pv-row" data-person="${esc(p.id)}" data-bank="${bank}">
    <span class="pv-name"><b data-no-i18n>${esc(p.name)}</b>${p.me ? '<span class="pf-badge notes">me</span>' : ''}
      ${p.aliases && p.aliases.length ? `<span class="pv-alias" data-no-i18n>${esc(p.aliases.join(', '))}</span>` : ''}</span>
    <span class="pf-muted" title="Speech in the voice bank">${fmtMin(p.seconds)}</span>
    <span class="pf-muted">${p.sessions || 0} meeting${p.sessions === 1 ? '' : 's'}</span>
    <span class="pf-muted" title="Samples you confirmed (the rest were learned automatically)">${manual}% confirmed</span>
    <span class="pv-act">
      ${playBtn(p)}<button class="ghost-btn small" data-said title="What this voice said in the meetings">Said…</button>
      <select class="field pv-sel" data-action><option value="">Actions…</option>
        <option value="rename">Rename…</option><option value="merge">Merge into…</option>
        ${p.prototypes > 1 && p.samples >= 6 ? '<option value="split">Split in two</option>' : ''}
        ${p.me ? '' : '<option value="me">This is me</option>'}
        <option value="move">Move to the ${other} bank</option>
        <option value="delete">Delete…</option></select></span>
  </div>`;
}

// ▶ only where the voice can be heard: a clip in the bank, or a meeting whose recording still exists
function playBtn(p) {
  return p.listen || p.clips ? `<button class="ghost-btn small" data-play title="Listen">${ICON_PLAY}</button>`
    : `<button class="ghost-btn small" disabled title="No recording: its meetings were recorded without saving the audio. See what it said instead.">${ICON_PLAY}</button>`;
}

// One clip at a time; its button turns into Stop while it plays
let voiceAudio = null, voiceBtn = null;
function stopVoice() {
  if (voiceAudio) { voiceAudio.onpause = voiceAudio.onended = voiceAudio.onerror = null; voiceAudio.pause(); }
  if (voiceBtn) { voiceBtn.innerHTML = ICON_PLAY; voiceBtn.title = 'Listen'; voiceBtn.classList.remove('on'); }
  voiceAudio = voiceBtn = null;
}
function playVoice(row, btn) {
  if (voiceBtn === btn) return stopVoice();
  stopVoice();
  const url = `/api/voices/clip?${vq({ bank: row.dataset.bank, person: row.dataset.person })}`;
  const a = new Audio(url);
  voiceAudio = a; voiceBtn = btn;
  btn.innerHTML = ICON_STOP; btn.title = 'Stop'; btn.classList.add('on');
  a.onended = a.onpause = () => { if (voiceAudio === a) stopVoice(); };
  a.onerror = async () => {
    if (voiceAudio === a) stopVoice();
    let msg = 'Could not play this voice';
    try { msg = (await (await fetch(url)).json()).detail || msg; } catch { /* keep the generic message */ }
    fail(new Error(msg));
  };
  a.play().catch(() => {});
}

async function toggleSaid(row) {
  const next = row.nextElementSibling;
  if (next && next.classList.contains('pv-said')) { next.remove(); return; }
  const box = document.createElement('div');
  box.className = 'pv-said';
  box.innerHTML = '<div class="pf-muted">Loading…</div>';
  row.after(box);
  try {
    const d = await api('GET', `/api/voices/person?${vq({ bank: row.dataset.bank, person: row.dataset.person })}`);
    const meet = d.meetings.map(m => `<span data-no-i18n>${esc(m.meeting)}</span> (${fmtMin(m.seconds)})`).join(', ');
    box.innerHTML = (d.examples.length
      ? d.examples.map(e => `<div class="pv-quote"><span class="pf-muted mono" data-no-i18n>${esc(e.meeting)} · ${esc(e.time)}</span><span data-no-i18n>“${esc(e.text)}”</span></div>`).join('')
      : '<div class="pf-muted">No transcript lines found for this voice.</div>')
      + (meet ? `<div class="pf-muted pv-said-foot">Heard in: ${meet}${d.listen ? '' : ' · no recording to listen to'}</div>` : '');
  } catch (err) { box.remove(); fail(err); }
}

function anonRow(p, bank) {
  return `<div class="pv-row pv-anon" data-person="${esc(p.id)}" data-bank="${bank}">
    <span class="pv-name"><b class="pf-muted" data-no-i18n>${esc(p.name)}</b></span>
    <span class="pf-muted">${fmtMin(p.seconds)}</span>
    <span class="pf-muted">${p.sessions || 0} meeting${p.sessions === 1 ? '' : 's'}</span><span></span>
    <span class="pv-act">${playBtn(p)}<button class="ghost-btn small" data-said title="What this voice said in the meetings">Said…</button>
      <button class="ghost-btn small" data-name>Name…</button>
      <select class="field pv-sel" data-action><option value="">Actions…</option><option value="merge">Merge into…</option><option value="delete">Delete…</option></select></span>
  </div>`;
}

function bankBlock(b, kind) {
  const title = kind === 'project' ? 'Project voices' : 'Personal voices';
  const sub = kind === 'project' ? 'the people of this project' : 'you and the people you meet everywhere: shared by all your projects';
  const sim = (b.similar || []).filter(x => x.similarity >= 0.6);
  return `<div class="pv-bank">
    <div class="pv-bank-head"><h3>${title}</h3><span class="pf-muted">${sub} · ${b.people.length} ${b.people.length === 1 ? 'person' : 'people'}</span><div class="spacer"></div>
      <label class="pv-chk" title="Also put the short voice recordings into the file"><input type="checkbox" data-clips="${kind}" ${st.clips[kind] ? 'checked' : ''}> with audio clips</label>
      <button class="ghost-btn small" data-export="${kind}" ${b.people.length ? '' : 'disabled'} title="A .ushivoices file to give a colleague or load in another project">Export</button>
      <button class="ghost-btn small" data-import="${kind}" title="Load a .ushivoices file: merged with these voices, nothing is replaced">Import…</button></div>
    ${sim.length ? `<div class="pv-warn">Similar voices: ${sim.map(x => `<span data-no-i18n>${esc(x.a_name)} ↔ ${esc(x.b_name)}</span> (${x.similarity.toFixed(2)})`).join(', ')}. Mix-ups are possible; merge them if they are the same person.</div>` : ''}
    <div class="pv-list">${b.people.length ? b.people.map(p => personRow(p, kind)).join('')
      : `<div class="pf-empty">${kind === 'project' ? 'Nobody yet. Name the speakers of a recorded meeting (click a speaker in the transcript), upload its Teams transcript, or press <b>Learn from old meetings</b>.' : 'Nobody yet. Click your own voice in a transcript and choose <b>This is me</b>.'}</div>`}</div>
    ${b.anonymous && b.anonymous.length ? `<div class="pv-sub-head">Unnamed voices <span class="pf-muted">heard in several meetings; name one and every meeting gets the name</span></div>
      <div class="pv-list">${b.anonymous.map(p => anonRow(p, kind)).join('')}</div>` : ''}
  </div>`;
}

function renderVoices() {
  const box = $('#voicesCard');
  if (!box) return;
  const v = st.voices;
  if (!v) { box.innerHTML = '<div class="pf-sec-head"><h2>Voices</h2><span class="pf-muted">Not available</span></div>'; return; }
  const running = v.job && v.job.status === 'running';
  const ev = st.voiceEval;
  const cal = v.project.calibration || {};
  box.innerHTML = `
    <div class="pf-sec-head"><h2>Voices</h2>
      <span class="pf-muted">Recordings with Speakers on are named by voice; every confirmed meeting teaches the bank.</span>
      <div class="spacer"></div>
      <button class="ghost-btn small" id="vEval" title="Test the bank on its own meetings and tune how sure it must be">Check quality</button>
      <button class="ghost-btn small" id="vIdentify" ${running ? 'disabled' : ''} title="Name the speakers of every recorded meeting of this project again, with the current voices (learns nothing)">Re-identify all meetings</button>
      <button class="primary-btn small" id="vLearn" ${running ? 'disabled' : ''} title="Go through the recorded meetings: names from Teams transcripts and Who said it notes, known voices, unnamed voices that repeat">${ICON.spark}Learn from old meetings</button>
    </div>
    <label class="pv-chk pv-trust" title="Off: names that Beautify works out from the content are offered on the speakers and teach the bank when you press Confirm all (or when the speech or a Who said it note says the same). On: they teach the bank right away."><input type="checkbox" id="vTrustBeautify" ${v.learn_beautify ? 'checked' : ''}> Learn from Beautify's speaker names without asking</label>
    ${voicesJobLine(v.job)}
    ${ev ? `<div class="pf-job ok"><div class="pf-job-main"><b>Quality</b> · ${ev.trials ? `${Math.round(100 * (ev.top1 || 0))}% of ${ev.trials} known voices recognized in meetings left out` : 'no confirmed meetings to test on yet'}${ev.sure_recall != null ? ` · ${Math.round(100 * ev.sure_recall)}% named with confidence` : ''}
      ${ev.calibration ? `<div class="pf-err">Thresholds tuned: sure ≥ ${ev.calibration.sure.toFixed(2)}, maybe ≥ ${ev.calibration.maybe.toFixed(2)}</div>` : `<div class="pf-err">${esc(ev.note || '')}</div>`}</div></div>` : ''}
    ${bankBlock(v.project, 'project')}
    ${bankBlock(v.personal, 'personal')}
    <div class="pv-foot pf-muted">Thresholds: sure ≥ ${(cal.sure ?? 0.55).toFixed(2)}${cal.trials ? ` (tuned on ${cal.trials} tests)` : ' (defaults)'} · <span class="mono" data-no-i18n>${esc(v.project.path)}</span></div>
    <input type="file" id="voicesFile" accept=".ushivoices,.zip" hidden>`;
}

const ICON_PLAY = '<svg viewBox="0 0 20 20" class="ico"><path d="M7 5l8 5-8 5z"/></svg>';
const ICON_STOP = '<svg viewBox="0 0 20 20" class="ico"><rect x="6" y="6" width="8" height="8" rx="1"/></svg>';
let importBank = 'project';

async function voicesPeople(bank, body) {
  try {
    const r = await api('POST', `/api/voices/people?${vq()}`, { bank, ...body });
    st.voices = { ...st.voices, project: r.project, personal: r.personal };
    renderVoices();
  } catch (e) { fail(e); }
}

function promptName(title, value, onOk) {
  openModal(`<div class="modal-head"><h2>${title}</h2><input class="field" id="pvName" value="${esc(value)}" autocomplete="off" style="width:100%"></div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="pvOk">Save</button></div>`, root => {
    const inp = $('#pvName', root); inp.focus(); inp.select();
    const ok = () => { const v = inp.value.replace(/\s+/g, ' ').trim(); if (v) { closeModal(); onOk(v); } };
    $('#pvOk', root).onclick = ok;
    inp.onkeydown = e => { if (e.key === 'Enter') ok(); };
  });
}

function personAction(row, action) {
  const bank = row.dataset.bank, pid = row.dataset.person;
  const b = st.voices[bank];
  const p = [...b.people, ...b.anonymous].find(x => x.id === pid);
  if (!p) return;
  if (action === 'rename' || action === 'name') return promptName(action === 'name' ? 'Who is this voice?' : 'Rename', action === 'name' ? '' : p.name, name => voicesPeople(bank, { op: 'rename', person: pid, name }));
  if (action === 'me') return voicesPeople(bank, { op: 'me', person: pid });
  if (action === 'split') return voicesPeople(bank, { op: 'split', person: pid });
  if (action === 'move') return voicesPeople(bank, { op: 'move', person: pid });
  if (action === 'merge') {
    const others = b.people.filter(x => x.id !== pid);
    if (!others.length) return toast('Nobody else in this bank to merge with');
    return openModal(`<div class="modal-head"><h2>Merge <span data-no-i18n>${esc(p.name)}</span> into…</h2><p>Its samples move to the chosen person; the name becomes an alias.</p>
      <select class="field" id="pvInto" style="width:100%">${others.map(x => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('')}</select></div>
      <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="pvOk">Merge</button></div>`, root => {
      $('#pvOk', root).onclick = () => { closeModal(); voicesPeople(bank, { op: 'merge', person: pid, into: $('#pvInto', root).value }); };
    });
  }
  if (action === 'delete') {
    return openModal(`<div class="modal-head"><h2>Delete <span data-no-i18n>${esc(p.name)}</span>?</h2><p>The voice samples and clips are removed from the bank. Transcripts keep their text; their speaker names come back as “Speaker N” after re-identifying.</p></div>
      <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="danger-btn" id="pvOk">Delete</button></div>`, root => {
      $('#pvOk', root).onclick = () => { closeModal(); voicesPeople(bank, { op: 'delete', person: pid }); };
    });
  }
}

async function voicesImport(file) {
  const bank = importBank;
  let plan;
  try {
    const res = await fetch(`/api/voices/import?${vq({ bank })}`, { method: 'PUT', body: file });
    plan = await res.json();
    if (!res.ok) throw new Error(plan.detail || res.statusText);
  } catch (e) { return fail(e); }
  const people = st.voices[bank].people;
  const m = plan.manifest || {};
  openModal(`<div class="modal-head"><h2>Import voices</h2>
    <p>${plan.people.length} ${plan.people.length === 1 ? 'person' : 'people'} from <span data-no-i18n>${esc(m.exported_by || 'another bank')}</span>${m.exported_at ? `, exported ${esc(m.exported_at.slice(0, 10))}` : ''}. Nothing here is replaced: voices are added or merged.</p>
    <div class="pv-plan">${plan.people.map(e => `<div class="pv-plan-row" data-id="${esc(e.id)}">
      <span><b data-no-i18n>${esc(e.name)}</b> <span class="pf-muted">${e.samples} samples</span>${e.reason ? `<div class="pf-muted pv-reason">${esc(e.reason)}</div>` : ''}</span>
      <select class="field"><option value="add" ${e.action === 'add' ? 'selected' : ''}>Add as a new person</option>
        ${people.map(p => `<option value="merge:${esc(p.id)}" ${e.action === 'merge' && e.target === p.id ? 'selected' : ''}>Same as ${esc(p.name)}</option>`).join('')}
        <option value="skip">Skip</option></select></div>`).join('')}</div></div>
    <div class="modal-foot"><button class="ghost-btn" data-close>Cancel</button><button class="primary-btn" id="pvOk">Import</button></div>`, root => {
    $('#pvOk', root).onclick = async () => {
      const decisions = {};
      $$('.pv-plan-row', root).forEach(r => { decisions[r.dataset.id] = $('select', r).value; });
      try {
        const r = await api('POST', '/api/voices/import/apply', { token: plan.token, decisions });
        closeModal();
        toast(`Imported: ${r.added} added, ${r.merged} merged, ${r.samples} samples`, 'ok');
        await loadDetail();
      } catch (e) { fail(e); }
    };
  }, true);
}

async function voicesRebuild(mode) {
  try {
    const job = await api('POST', `/api/voices/rebuild?${vq()}`, { mode });
    st.voices.job = job;
    renderVoices();
    if (!job.total) toast('No recorded meetings with speaker data in this project');
  } catch (e) { fail(e); }
}

$('#detail').addEventListener('click', async e => {
  const t = e.target;
  if (!t.closest('#voicesCard')) return;
  if (t.closest('#vLearn')) return voicesRebuild('learn');
  if (t.closest('#vIdentify')) return voicesRebuild('identify');
  if (t.closest('#vEval')) {
    try { st.voiceEval = await api('GET', `/api/voices/eval?${vq()}`); await loadDetail(); } catch (err) { fail(err); }
    return;
  }
  const ex = t.closest('[data-export]');
  if (ex) { location.href = `/api/voices/export?${vq({ bank: ex.dataset.export, clips: st.clips[ex.dataset.export] ? 1 : 0 })}`; return; }
  const im = t.closest('[data-import]');
  if (im) { importBank = im.dataset.import; $('#voicesFile').value = ''; return $('#voicesFile').click(); }
  const row = t.closest('.pv-row');
  if (row && t.closest('[data-play]')) return playVoice(row, t.closest('[data-play]'));
  if (row && t.closest('[data-said]')) return toggleSaid(row);
  if (row && t.closest('[data-name]')) return personAction(row, 'name');
});
$('#detail').addEventListener('change', e => {
  const t = e.target;
  if (t.id === 'voicesFile' && t.files[0]) return voicesImport(t.files[0]);
  if (t.id === 'vTrustBeautify') {
    api('POST', '/api/settings', { voice_learn_beautify: t.checked })
      .then(() => toast(t.checked ? 'Beautify’s speaker names will teach the voice bank' : 'Beautify’s speaker names will wait for your confirmation', 'ok'))
      .catch(err => { t.checked = !t.checked; fail(err); });
    return;
  }
  if (t.dataset.clips) { st.clips[t.dataset.clips] = t.checked; return; }
  if (t.matches('[data-action]') && t.value) {
    const action = t.value; t.value = '';
    personAction(t.closest('.pv-row'), action);
  }
});

// ── Live updates ────────────────────────────────────────────────────────────
let reloadTimer = 0;
const reloadSoon = () => { clearTimeout(reloadTimer); reloadTimer = setTimeout(loadDetail, 300); };
function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onmessage = ev => {
    let m; try { m = JSON.parse(ev.data); } catch (_) { return; }
    if (m.type === 'facts' && m.folder === st.fid && st.data) {
      const was = st.data.job && st.data.job.status;
      st.data.job = m.job;
      if (was === 'running' && m.job && m.job.status !== 'running') reloadSoon(); else renderDetail();
    } else if (m.type === 'knowledge' && m.folder === st.fid) reloadSoon();
    else if (m.type === 'voices_job' && m.folder === st.fid && st.voices) {
      const was = st.voices.job && st.voices.job.status;
      st.voices.job = m.job;
      if (was === 'running' && m.job.status !== 'running') reloadSoon(); else renderVoices();
    } else if (m.type === 'speakers' && st.voices) reloadSoon();
    else if (m.type === 'folders_changed' || m.type === 'projects_changed') loadFolders().then(reloadSoon).catch(() => {});
  };
  ws.onclose = () => setTimeout(connect, 2000);
}
// Back from the main window: new transcripts or sessions may be there (not while a dialog or rename is open)
document.addEventListener('visibilitychange', () => { if (!document.hidden && $('#modal').classList.contains('hidden') && !st.renaming) loadFolders().then(loadDetail).catch(() => {}); });

(async () => {
  try {
    await loadFolders();
    await select(st.fid);
  } catch (e) { fail(e); }
  if (qs.get('new')) newFolderDialog();
  connect();
})();
