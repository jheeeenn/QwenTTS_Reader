'use strict';
const $ = id => document.getElementById(id);
const audio = $('audio');
let api, settings, styles, documentName = '', paragraphs = [], chunks = [];
let cursor = 0, epoch = 0, mode = 'idle', modelState = 'loading', serial = 0;
let activeJobs = new Set(), prefetched = new Map(), objectURL = null;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const cancelled = Symbol('cancelled');

function showMessage(message = '') {
  $('message').textContent = message;
  $('message').hidden = !message;
}
function voice() {
  return {speaker: $('speaker').value, language: $('language').value, instruct: $('instruct').value};
}
function preferences() {
  return {...voice(), style: $('style').value, speed: Number($('speed').value)};
}
function setOptions(select, entries) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}
function updateControls() {
  const available = chunks.length > 0 && !['loading', 'error', 'closing'].includes(modelState);
  const exporting = mode === 'exporting';
  $('play').disabled = !available || exporting;
  $('previous').disabled = !available || exporting || chunks[cursor]?.paragraph === 0;
  $('next').disabled = !available || exporting || chunks[cursor]?.paragraph === paragraphs.length - 1;
  $('stop').disabled = mode === 'idle';
  $('export').disabled = !available || exporting;
  $('play').textContent = ['playing', 'buffering'].includes(mode) ? 'Ⅱ' : '▶';
  $('play').setAttribute('aria-label', ['playing', 'buffering'].includes(mode) ? 'Pause' : 'Play');
  $('seek').disabled = !Number.isFinite(audio.duration) || !audio.src;
}
function markPosition(scroll = true) {
  const paragraph = chunks[cursor]?.paragraph;
  $('document').querySelectorAll('[data-paragraph]').forEach(node => node.classList.toggle('current', Number(node.dataset.paragraph) === paragraph));
  if (scroll && paragraph !== undefined) $('document').querySelector(`[data-paragraph="${paragraph}"]`)?.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  $('position').textContent = paragraph === undefined ? '—' : `Paragraph ${paragraph + 1} of ${paragraphs.length} · Chunk ${chunks[cursor].part + 1} of ${paragraphs[paragraph].chunks.length}`;
  updateControls();
}
function playbackStatus(text) { $('playback-status').textContent = text; updateControls(); }
function clearAudio() {
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
  if (objectURL) URL.revokeObjectURL(objectURL);
  objectURL = null;
  $('seek').value = 0;
  $('time-current').textContent = $('time-total').textContent = '0:00';
}
function stop(reset = false) {
  epoch++;
  mode = 'idle';
  const ids = [...activeJobs];
  activeJobs.clear();
  prefetched.clear();
  if (ids.length) api.cancel(ids).catch(() => {});
  clearAudio();
  if (reset) cursor = 0;
  markPosition(false);
  playbackStatus(chunks.length ? 'Ready to play' : 'No document');
}
async function loadDocument(name, text) {
  stop(true);
  const loadEpoch = epoch;
  const parsed = await api.parse(text);
  if (loadEpoch !== epoch) return;
  documentName = name;
  paragraphs = parsed.paragraphs;
  chunks = paragraphs.flatMap((paragraph, index) => paragraph.chunks.map((text, part) => ({text, paragraph: index, part})));
  $('document').innerHTML = parsed.html;
  $('empty').hidden = true;
  $('document-meta').hidden = false;
  $('filename').textContent = name;
  $('paragraph-count').textContent = `${paragraphs.length} paragraphs`;
  $('reader').scrollTop = 0;
  cursor = 0;
  markPosition(false);
  playbackStatus(chunks.length ? 'Ready to play' : 'No spoken text');
  showMessage();
}
async function openFile() {
  try {
    const file = await api.open_markdown();
    if (file) await loadDocument(file.name, file.text);
  } catch (error) { showMessage(String(error)); }
}
async function requestChunk(index, token, selectedVoice) {
  const id = `${Date.now()}-${++serial}`;
  activeJobs.add(id);
  try {
    const response = await api.generate(id, chunks[index].text, selectedVoice);
    if (token !== epoch) { await api.cancel([id]); throw cancelled; }
    for (;;) {
      if (token !== epoch) throw cancelled;
      const job = await api.job(id);
      if (token !== epoch) throw cancelled;
      if (job.state === 'done') return {audio: job.audio, key: response.key};
      if (job.state === 'error') throw Error(job.error);
      if (job.state === 'cancelled') throw cancelled;
      await delay(200);
    }
  } finally { activeJobs.delete(id); }
}
function prefetch(index, token, selectedVoice) {
  if (index >= chunks.length || prefetched.has(index)) return;
  // Wrap rejection immediately so a cancelled or failed prefetch cannot become unhandled.
  prefetched.set(index, requestChunk(index, token, selectedVoice).then(value => ({value}), error => ({error})));
}
function loadAudio(base64) {
  clearAudio();
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  objectURL = URL.createObjectURL(new Blob([bytes], {type: 'audio/wav'}));
  audio.src = objectURL;
  audio.playbackRate = Number($('speed').value);
}
async function playChunk(index, token, selectedVoice) {
  if (token !== epoch) return;
  if (index >= chunks.length) {
    stop(true);
    playbackStatus('Finished');
    return;
  }
  cursor = index;
  mode = 'buffering';
  markPosition();
  playbackStatus('Generating audio…');
  prefetch(index, token, selectedVoice);
  try {
    const result = await prefetched.get(index);
    if (token !== epoch) return;
    prefetched.delete(index);
    if (result.error) throw result.error;
    loadAudio(result.value.audio);
    prefetch(index + 1, token, selectedVoice);
    if (mode === 'paused-buffering') { mode = 'paused'; playbackStatus('Paused'); return; }
    mode = 'playing';
    await audio.play();
    if (token === epoch && mode === 'playing') playbackStatus('Playing');
  } catch (error) {
    if (token === epoch && error !== cancelled) {
      if (error.name === 'NotAllowedError') { mode = 'paused'; playbackStatus('Press play to begin'); return; }
      stop();
      showMessage(String(error));
    }
  }
}
function startAt(index) {
  stop();
  cursor = index;
  showMessage();
  playChunk(index, epoch, voice());
}
async function togglePlay() {
  if (mode === 'playing') { audio.pause(); mode = 'paused'; playbackStatus('Paused'); }
  else if (mode === 'buffering') { mode = 'paused-buffering'; playbackStatus('Paused · preparing audio'); }
  else if (mode === 'paused-buffering') { mode = 'buffering'; playbackStatus('Generating audio…'); }
  else if (mode === 'paused') {
    try { mode = 'playing'; await audio.play(); if (mode === 'playing') playbackStatus('Playing'); }
    catch (error) { mode = 'paused'; playbackStatus('Paused'); showMessage(String(error)); }
  } else if (mode === 'idle') startAt(cursor);
}
function goParagraph(paragraph) {
  const index = chunks.findIndex(chunk => chunk.paragraph === paragraph);
  if (index < 0) return;
  const wasActive = mode !== 'idle';
  stop();
  cursor = index;
  markPosition();
  if (wasActive) startAt(index);
}
async function exportAudio() {
  stop();
  mode = 'exporting';
  const token = epoch, selectedVoice = voice(), keys = [], total = chunks.length;
  try {
    for (let index = 0; index < total; index++) {
      playbackStatus(`Preparing export ${index + 1} / ${total}`);
      const result = await requestChunk(index, token, selectedVoice);
      if (token !== epoch) return;
      keys.push(result.key);
    }
    if (token !== epoch) return;
    const saved = await api.export(keys, documentName);
    if (token !== epoch) return;
    stop();
    playbackStatus(saved ? 'Audio exported' : 'Ready to play');
  } catch (error) { if (token === epoch) { stop(); if (error !== cancelled) showMessage(String(error)); } }
}
function formatTime(seconds) {
  if (!Number.isFinite(seconds)) return '0:00';
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}
function refreshTime() {
  $('time-current').textContent = formatTime(audio.currentTime);
  $('time-total').textContent = formatTime(audio.duration);
  $('seek').value = audio.duration ? Math.round(audio.currentTime / audio.duration * 1000) : 0;
  updateControls();
}
async function pollStatus() {
  try {
    const result = await api.status();
    modelState = result.state;
    $('status-dot').className = `dot ${modelState}`;
    $('model-status').textContent = ({loading: 'Loading model…', ready: 'Model ready', generating: 'Generating speech', error: 'Model error', closing: 'Closing…'})[modelState];
    if (modelState === 'error') showMessage(result.error);
    updateControls();
  } catch (error) { showMessage(String(error)); }
  setTimeout(pollStatus, 700);
}
async function init() {
  api = window.pywebview.api;
  const config = await api.initialize();
  styles = config.styles;
  settings = config.preferences;
  setOptions($('speaker'), Object.entries(config.speakers).map(([value, label]) => [value, label.split(' · ')[0]]));
  setOptions($('language'), config.languages.map(value => [value, value]));
  setOptions($('style'), Object.keys(styles).map(value => [value, value[0].toUpperCase() + value.slice(1)]));
  for (const key of ['speaker', 'language', 'style', 'instruct', 'speed']) $(key).value = settings[key];
  if (!$('speed').value) $('speed').value = '1';
  const describe = () => { $('speaker-description').textContent = config.speakers[$('speaker').value].split(' · ')[1]; };
  describe();
  let saveTimer;
  function save() { clearTimeout(saveTimer); saveTimer = setTimeout(() => api.preferences(preferences()).catch(error => showMessage(String(error))), 100); }
  function changed() { stop(); save(); }
  $('speaker').addEventListener('change', () => { describe(); changed(); });
  $('language').addEventListener('change', changed);
  $('style').addEventListener('change', () => { if ($('style').value !== 'custom') $('instruct').value = styles[$('style').value]; changed(); });
  $('instruct').addEventListener('input', () => { $('style').value = 'custom'; changed(); });
  $('speed').addEventListener('change', () => { audio.playbackRate = Number($('speed').value); save(); });
  $('open').onclick = $('empty-open').onclick = openFile;
  $('play').onclick = togglePlay;
  $('stop').onclick = () => stop(true);
  $('previous').onclick = () => goParagraph(chunks[cursor].paragraph - 1);
  $('next').onclick = () => goParagraph(chunks[cursor].paragraph + 1);
  $('export').onclick = exportAudio;
  $('document').addEventListener('click', event => { const node = event.target.closest('[data-paragraph]'); if (node && mode !== 'exporting') goParagraph(Number(node.dataset.paragraph)); });
  $('seek').addEventListener('input', () => { if (Number.isFinite(audio.duration)) audio.currentTime = Number($('seek').value) / 1000 * audio.duration; });
  audio.addEventListener('timeupdate', refreshTime);
  audio.addEventListener('loadedmetadata', refreshTime);
  audio.addEventListener('ended', () => { if (mode === 'playing') playChunk(cursor + 1, epoch, voice()); });
  audio.addEventListener('error', () => { if (audio.src && mode !== 'idle') { stop(); showMessage('Unable to play the generated WAV audio.'); } });
  document.addEventListener('dragover', event => { event.preventDefault(); $('reader').classList.add('dragging'); });
  document.addEventListener('dragleave', event => { if (!event.relatedTarget) $('reader').classList.remove('dragging'); });
  document.addEventListener('drop', async event => {
    event.preventDefault(); $('reader').classList.remove('dragging');
    try { const file = event.dataTransfer.files[0]; if (!file) return; if (file.size > 5000000) throw Error('Markdown files must be under 5 MB'); await loadDocument(file.name, await file.text()); }
    catch (error) { showMessage(String(error)); }
  });
  pollStatus();
}
window.addEventListener('pywebviewready', () => init().catch(error => showMessage(String(error))));
