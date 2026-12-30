'use strict';

// The editable draft, saved version and active narration can all differ.
let editor, draft = '', savedText = '', narrationText = '', previewCount = 0;
let hasSavedFile = false;
let pendingParagraph = null, previewTimer, revision = 0, busy = false, hasDocument = false, view = 'reader';
const draftChanged = () => draft !== narrationText;

function titleChanged() {
  const dirty = draft !== savedText;
  const saved = hasSavedFile && !dirty;
  const status = $('save-status');
  status.hidden = !hasDocument;
  status.disabled = saved;
  status.textContent = saved ? 'Saved' : 'Not saved';
  status.title = saved ? 'All changes saved' : 'Save document (⌘S)';
  $('filename').textContent = documentName + (dirty ? ' •' : '');
  const title = hasDocument ? $('filename').textContent + ' — QwenTTS Reader' : 'QwenTTS Reader';
  if (title === document.title) return;
  document.title = title;
  api.document_title(document.title, dirty).catch(error => showMessage(String(error)));
}

function setSource(text) {
  clearTimeout(previewTimer);
  revision++;
  pendingParagraph = null;
  savedText = draft = text;
  editor.setState(CM.EditorState.create({
    doc: text,
    extensions: [
      CM.basicSetup, CM.markdown(), CM.oneDark, CM.EditorView.lineWrapping,
      CM.keymap.of([CM.indentWithTab]),
      CM.EditorView.contentAttributes.of({'aria-label': 'Markdown source', spellcheck: 'false'}),
      CM.EditorView.updateListener.of(update => {
        if (!update.docChanged) return;
        pendingParagraph = null;
        draft = update.state.doc.toString();
        titleChanged();
        const version = ++revision;
        clearTimeout(previewTimer);
        previewCount = draft.trim() ? 1 : 0;
        if (mode === 'idle') playbackStatus(draft.trim() ? 'Ready to play' : 'No spoken text');
        markPosition(false);
        previewTimer = setTimeout(() => refreshPreview(version), 220);
      })
    ]
  }));
}

async function refreshPreview(version) {
  try {
    const parsed = await api.preview(draft);
    if (version !== revision) return;
    previewCount = parsed.count;
    $('document').innerHTML = parsed.html;
    $('paragraph-count').textContent = previewCount + ' paragraphs';
    markPosition(false);
  } catch (error) {
    if (version === revision) showMessage(String(error));
  }
}

function changeView(next) {
  view = next;
  $('source').hidden = view === 'reader';
  $('reader').hidden = view === 'source';
  $('views').hidden = !hasDocument;
  for (const button of $('views').children) {
    button.setAttribute('aria-pressed', String(button.dataset.view === view));
  }
  if (view === 'reader') {
    $('sidebar').hidden = false;
  } else {
    $('sidebar').hidden = true;
    editor.requestMeasure();
    editor.focus();
  }
}

async function saveDraft(saveAs = false) {
  const text = draft;
  const name = await api.save_markdown(text, saveAs);
  if (!name) return false;
  documentName = name;
  hasSavedFile = true;
  savedText = text;
  titleChanged();
  showMessage();
  return draft === savedText;
}

async function mayReplace() {
  if (draft === savedText) return true;
  const choice = await api.confirm_changes(documentName);
  if (choice === 'save') return saveDraft();
  return choice === 'discard';
}

// WebKit awaits this decision while the native window can still serve replies.
async function prepareClose(documentOnly) {
  if (documentOnly && hasDocument) {
    await documentCommand('close');
    return false;
  }
  if (busy || loadingDocument) return false;
  busy = true;
  document.body.inert = true;
  try {
    if (!await mayReplace()) return false;
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
      await api.preferences(preferences());
    }
    clearTimeout(previewTimer);
    closing = true;
    await Promise.allSettled([...pendingCalls]);
    return true;
  } catch (error) {
    showMessage(String(error));
    return false;
  } finally {
    if (!closing) {
      busy = false;
      document.body.inert = false;
      if (view !== 'reader') editor.focus();
    }
  }
}

async function replaceDocument(command, dropped) {
  if (!await mayReplace()) return;
  const file = await api.open_markdown(command, dropped);
  if (!file) return;
  await loadDocument(file.name, file.text);
  await api.commit_document();
  hasDocument = command !== 'close';
  hasSavedFile = hasDocument && command !== 'new';
  $('empty').hidden = hasDocument;
  $('document-meta').hidden = !hasDocument;
  changeView(command === 'new' ? 'split' : 'reader');
  titleChanged();
  if (!hasDocument) playbackStatus('No document');
}

async function playLatest(exporting) {
  if (busy || loadingDocument) return;
  if (!exporting && mode !== 'idle') return togglePlay();
  try {
    if (draftChanged()) {
      const snapshot = draft;
      const paragraph = pendingParagraph;
      pendingParagraph = null;
      await loadDocument(documentName, snapshot, true);
      titleChanged();
      if (draftChanged()) await refreshPreview(revision);
      if (!sections.length) return;
      if (paragraph !== null) goParagraph(paragraph);
    }
    if (exporting) return exportAudio();
    return togglePlay();
  } catch (error) { showMessage(String(error)); }
}

function chooseParagraph(number) {
  if (!draftChanged()) return goParagraph(number);
  if (mode !== 'idle') return;
  pendingParagraph = number;
  for (const node of $('document').querySelectorAll('[data-paragraph]')) {
    node.classList.toggle('current', Number(node.dataset.paragraph) === number);
  }
  $('position').textContent = 'Paragraph ' + (number + 1) + ' of ' + previewCount;
}

const wrappers = {
  bold: ['**','**'], italic: ['*','*'], strike: ['~~','~~'], code: ['`','`'],
  link: ['[','](https://)'], fence: ['```\n','\n```']
};
const prefixes = {h1: '# ', heading: '## ', h3: '### ', quote: '> ', bullet: '- ', numbered: '1. '};

function editMarkdown(command) {
  if (view === 'reader') changeView('split');
  if (['undo','redo','openSearchPanel','findNext','findPrevious'].includes(command)) {
    CM[command](editor);
    return;
  }
  const {from, to} = editor.state.selection.main;
  const doc = editor.state.doc;
  if (Object.hasOwn(wrappers, command)) {
    const [left, right] = wrappers[command];
    const selected = doc.sliceString(from, to);
    const anchor = from + left.length;
    editor.dispatch({annotations: CM.isolateHistory.of('full'), changes: {from, to, insert: left + selected + right},
                     selection: {anchor, head: anchor + selected.length}});
  } else if (Object.hasOwn(prefixes, command)) {
    const first = doc.lineAt(from).number;
    const last = doc.lineAt(Math.max(from, to - 1)).number;
    const changes = [];
    for (let i = first; i <= last; i++) {
      const insert = command === 'numbered' ? (i - first + 1) + '. ' : prefixes[command];
      const line = doc.line(i);
      const heading = insert.startsWith('#') && line.text.match(/^#{1,6} +/);
      const previous = heading ? heading[0] : '';
      changes.push({from: line.from, to: line.from + previous.length,
                    insert: previous === insert ? '' : insert});
    }
    editor.dispatch({changes, annotations: CM.isolateHistory.of('full')});
  }
  editor.focus();
}

async function documentCommand(command, dropped = null) {
  if (busy || loadingDocument) return;
  if (['play','stop','previous','next','export'].includes(command)) return $(command).click();
  if (command === 'help') return $('help').showModal();
  if (command === 'settings' || command === 'sidebar') {
    $('sidebar').hidden = command === 'sidebar' && !$('sidebar').hidden;
    if (!$('sidebar').hidden) $('synthesis_mode').focus();
    return;
  }
  if (command === 'clearRecent') return api.clear_recent();
  if (['reader','split','source'].includes(command) && hasDocument) return changeView(command);
  if (['undo','redo'].includes(command) && (view === 'reader' || document.activeElement.matches('input,textarea'))) {
    document.execCommand(command);
    return;
  }
  if (command.startsWith('recent:') || ['new','open','drop','finder','close','revert','save','saveAs'].includes(command)) {
    if (!hasDocument && ['save','saveAs','revert'].includes(command)) return;
    busy = true;
    $('workspace').inert = true;
    try {
      if (command === 'save' || command === 'saveAs') await saveDraft(command === 'saveAs');
      else await replaceDocument(command, dropped);
    } catch (error) { showMessage(String(error)); }
    finally {
      busy = false;
      $('workspace').inert = false;
      if (view !== 'reader') editor.focus();
    }
    return;
  }
  if (hasDocument) editMarkdown(command);
}

async function setupEditor() {
  editor = new CM.EditorView({parent: $('editor')});
  $('open').onclick = $('empty-open').onclick = () => documentCommand('open');
  $('new').onclick = () => documentCommand('new');
  $('save-status').onclick = () => documentCommand('save');
  for (const button of $('format').querySelectorAll('button')) {
    button.setAttribute('aria-label', button.title);
    button.onmousedown = event => event.preventDefault();
    button.onclick = () => documentCommand(button.dataset.command);
  }
  $('settings').onclick = () => documentCommand('sidebar');
  for (const button of $('views').children) {
    button.onclick = () => documentCommand(button.dataset.view);
  }
  document.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    $('reader').classList.add('dragging');
  }, true);
  document.addEventListener('dragleave', () => $('reader').classList.remove('dragging'));
  document.addEventListener('drop', event => {
    const file = event.dataTransfer.files[0];
    if (!file) return;
    event.preventDefault();
    event.stopPropagation();
    $('reader').classList.remove('dragging');
    documentCommand('drop', file.name);
  }, true);
  await api.install_menu();
}
