'use strict';
const $ = id => document.getElementById(id);
const audio = $('audio');
let api, settings, styles, documentName = '', paragraphs = [], chunks = [];
let cursor = 0, epoch = 0, mode = 'idle', modelState = 'loading', serial = 0;
let activeJobs = new Set(), prefetched = new Map(), objectURL = null;
let documentId = 0, loadSerial = 0, loadingDocument = false, runId = 0;
let playback = null, playRequest = null, gap = null;
let anchor = null, runVoice = null;
let audioMsPerUnit = 75, estimatedRtf = 0.65;
const MAX_PREFETCH = 3;

function currentParagraph() {
  return anchor ?? chunks[cursor]?.paragraph;
}
function resetEstimates() {
  audioMsPerUnit = 75;
  estimatedRtf = 0.65;
}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const cancelled = Symbol('cancelled');

function trace(event, fields = {}) {
  api.trace(event, {...fields, client_monotonic_ms: performance.now(), client_epoch_ms: Date.now()}).catch(() => {});
}
function chunkContext(index, purpose = 'demand', paragraph = chunks[index]?.paragraph ?? 0) {
  return {document_id: documentId, chunk_index: index, paragraph_index: paragraph, run_id: runId, purpose};
}
function beginPlayRequest(reason) {
  playRequest = {time: performance.now(), reason, context: chunkContext(cursor, 'demand', currentParagraph())};
  trace('play_request', {...playRequest.context, reason});
}
function cancelPlayRequest(reason) {
  if (playRequest) trace('play_request_cancelled', {...playRequest.context, reason, duration_ms: performance.now() - playRequest.time});
  playRequest = null;
}
function mediaFields() {
  return {position_ms: audio.currentTime * 1000, audio_ms: Number.isFinite(audio.duration) ? audio.duration * 1000 : 0, speed: audio.playbackRate};
}
function accountPlayback() {
  if (playback && playback.playingSince !== null) {
    playback.playedMs += performance.now() - playback.playingSince;
    playback.playingSince = null;
  }
}
function finishPlayback(reason) {
  if (!playback) return;
  accountPlayback();
  if (playback.started) trace('playback_end', {...playback.context, ...mediaFields(), reason, duration_ms: playback.playedMs});
  playback = null;
}
function onPlaying() {
  if (mode !== 'playing' || !playback || playback.token !== epoch || playback.playingSince !== null) return;
  const now = performance.now();
  playback.playingSince = now;
  playback.started = true;
  const fields = {...playback.context, ...mediaFields()};
  if (playRequest) {
    fields.ttfa_ms = now - playRequest.time;
    fields.reason = playRequest.reason;
    playRequest = null;
  }
  if (gap !== null) {
    trace('inter_chunk_buffer', {...playback.context, buffer_ms: now - gap});
    gap = null;
  }
  trace('playback_start', fields);
  fillBuffer();
}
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
  const available = !loadingDocument && chunks.length > 0 && !['loading', 'error', 'closing'].includes(modelState);
  const exporting = mode === 'exporting';
  $('play').disabled = !available || exporting;
  $('previous').disabled = !available || exporting || currentParagraph() === 0;
  $('next').disabled = !available || exporting || currentParagraph() === paragraphs.length - 1;
  $('stop').disabled = mode === 'idle';
  $('export').disabled = !available || exporting;
  $('play').textContent = ['playing', 'buffering'].includes(mode) ? 'Ⅱ' : '▶';
  $('play').setAttribute('aria-label', ['playing', 'buffering'].includes(mode) ? 'Pause' : 'Play');
  $('seek').disabled = !Number.isFinite(audio.duration) || !audio.src;
}
function markPosition(scroll = true) {
  const paragraph = currentParagraph();
  const last = chunks[cursor]?.end_paragraph;
  $('document').querySelectorAll('[data-paragraph]').forEach(node => {
    const index = Number(node.dataset.paragraph);
    node.classList.toggle('current', index >= paragraph && index <= last);
  });
  if (scroll && paragraph !== undefined) $('document').querySelector(`[data-paragraph="${paragraph}"]`)?.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  const range = paragraph === last ? `${paragraph + 1}` : `${paragraph + 1}–${last + 1}`;
  $('position').textContent = paragraph === undefined ? '—' : `Paragraph ${range} of ${paragraphs.length} · Chunk ${cursor + 1} of ${chunks.length}`;
  updateControls();
}
function playbackStatus(text) { $('playback-status').textContent = text; updateControls(); }
function clearAudio(reason = 'stop') {
  finishPlayback(reason);
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
  if (objectURL) URL.revokeObjectURL(objectURL);
  objectURL = null;
  $('seek').value = 0;
  $('time-current').textContent = $('time-total').textContent = '0:00';
}
function stop(reset = false, reason = 'stop') {
  if (mode !== 'idle') trace('playback_stop', {...chunkContext(cursor), reason});
  cancelPlayRequest(reason);
  gap = null;
  epoch++;
  mode = 'idle';
  const ids = [...activeJobs];
  activeJobs.clear();
  prefetched.clear();
  if (ids.length) api.cancel(ids, reason).catch(() => {});
  clearAudio(reason);
  if (reset) { cursor = 0; anchor = null; }
  markPosition(false);
  playbackStatus(chunks.length ? 'Ready to play' : 'No document');
}
async function loadDocument(name, text) {
  const nextDocument = ++loadSerial;
  loadingDocument = true;
  stop(true, 'document');
  playbackStatus('Opening document…');
  try {
    const parsed = await api.parse(text, nextDocument);
    if (nextDocument !== loadSerial || parsed.cancelled) return;
    documentId = nextDocument;
    documentName = name;
    paragraphs = parsed.paragraphs;
    chunks = parsed.chunks;
    anchor = null;
    resetEstimates();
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
  } finally {
    if (nextDocument === loadSerial) {
      loadingDocument = false;
      if ($('playback-status').textContent === 'Opening document…') playbackStatus(chunks.length ? 'Ready to play' : 'No document');
      updateControls();
    }
  }
}
async function openFile() {
  try {
    const file = await api.open_markdown();
    if (file) await loadDocument(file.name, file.text);
  } catch (error) { showMessage(String(error)); }
}
async function requestChunk(index, token, selectedVoice, purpose, paragraph = chunks[index].paragraph) {
  const id = String(++serial);
  const context = {...chunkContext(index, purpose, paragraph), job_id: id};
  const speech = chunks[index].anchors[paragraph];
  const started = performance.now();
  if (purpose === 'prefetch') trace('prefetch_start', context);
  activeJobs.add(id);
  try {
    const response = await api.generate(id, speech.text, selectedVoice, context);
    if (token !== epoch || response.cancelled) {
      await api.cancel([id], 'stop');
      throw cancelled;
    }
    for (;;) {
      if (token !== epoch) throw cancelled;
      const transferStarted = performance.now();
      const job = await api.job(id);
      const transferMs = performance.now() - transferStarted;
      if (token !== epoch) throw cancelled;
      if (job.state === 'done') {
        const completion = {...context, cache_hit: job.cache_hit};
        if (job.audio) {
          const bytes = job.audio.length * 3 / 4 - (job.audio.endsWith('==') ? 2 : job.audio.endsWith('=') ? 1 : 0);
          trace('audio_transfer', {...completion, transfer_ms: transferMs, bytes});
        }
        if (purpose === 'prefetch') trace('prefetch_complete', {...completion, prefetch_ms: performance.now() - started});
        if (purpose !== 'export' && job.audio_ms > 0 && speech.units > 0) {
          audioMsPerUnit = .7 * audioMsPerUnit + .3 * job.audio_ms / speech.units;
          if (!job.cache_hit && job.inference_ms > 0) estimatedRtf = .7 * estimatedRtf + .3 * job.inference_ms / job.audio_ms;
        }
        return {audio: job.audio, key: response.key, context: completion, audioMs: job.audio_ms};
      }
      if (job.state === 'error') throw Error(job.error);
      if (job.state === 'cancelled') throw cancelled;
      await delay(200);
    }
  } catch (error) {
    if (purpose === 'prefetch' && error === cancelled) trace('prefetch_cancelled', {...context, duration_ms: performance.now() - started});
    throw error;
  } finally { activeJobs.delete(id); }
}
function prefetch(index, token, selectedVoice, purpose, paragraph = chunks[index]?.paragraph) {
  if (index >= chunks.length || prefetched.has(index)) return;
  const entry = {result: null};
  // Keep only one synthesis outstanding; completed results contribute actual audio duration.
  entry.promise = requestChunk(index, token, selectedVoice, purpose, paragraph)
    .then(value => ({value}), error => ({error}))
    .then(result => {
      entry.result = result;
      if (token === epoch) fillBuffer();
      return result;
    });
  prefetched.set(index, entry);
}
function fillBuffer() {
  if (mode !== 'playing' || !playback?.started || !runVoice || !Number.isFinite(audio.duration)) return;
  const speed = Math.max(.5, audio.playbackRate);
  let bufferedMs = Math.max(0, audio.duration - audio.currentTime) * 1000 / speed;
  let index = cursor + 1;
  while (index < chunks.length && prefetched.has(index)) {
    const ready = prefetched.get(index).result;
    if (!ready?.value) return;
    bufferedMs += ready.value.audioMs / speed;
    index++;
  }
  const readyChunks = index - cursor - 1;
  if (index >= chunks.length || readyChunks >= MAX_PREFETCH) return;
  const predictedAudio = chunks[index].units * audioMsPerUnit;
  const predictedInference = predictedAudio * estimatedRtf;
  const targetMs = Math.min(22000, Math.max(8000, predictedInference * 1.5 + 2000));
  if (readyChunks > 0 && bufferedMs >= targetMs) return;
  trace('prefetch_plan', {...chunkContext(index, 'prefetch'), buffered_ms: bufferedMs,
    target_buffer_ms: targetMs, estimated_inference_ms: predictedInference,
    estimated_next_audio_ms: predictedAudio, ready_chunks: readyChunks, rtf: estimatedRtf});
  prefetch(index, epoch, runVoice, 'prefetch');
}
function loadAudio(result, token) {
  clearAudio('ended');
  const started = performance.now();
  const binary = atob(result.audio);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  objectURL = URL.createObjectURL(new Blob([bytes], {type: 'audio/wav'}));
  audio.src = objectURL;
  audio.playbackRate = Number($('speed').value);
  playback = {context: result.context, token, started: false, playingSince: null, playedMs: 0};
  trace('audio_decode', {...result.context, decode_ms: performance.now() - started, bytes: bytes.length});
}
async function playChunk(index, token, selectedVoice, paragraph = chunks[index]?.paragraph) {
  if (token !== epoch) return;
  if (index >= chunks.length) {
    stop(true, 'ended');
    playbackStatus('Finished');
    return;
  }
  cursor = index;
  anchor = paragraph;
  mode = 'buffering';
  markPosition();
  playbackStatus('Generating audio…');
  prefetch(index, token, selectedVoice, 'demand', paragraph);
  try {
    const result = await prefetched.get(index).promise;
    if (token !== epoch) return;
    prefetched.delete(index);
    if (result.error) throw result.error;
    loadAudio(result.value, token);
    if (mode === 'paused-buffering') { mode = 'paused'; playbackStatus('Paused'); return; }
    mode = 'playing';
    await audio.play();
    if (token === epoch && mode === 'playing') playbackStatus('Playing');
  } catch (error) {
    if (token === epoch) {
      if (error === cancelled) { stop(); return; }
      if (error.name === 'NotAllowedError') { cancelPlayRequest('error'); mode = 'paused'; playbackStatus('Press play to begin'); return; }
      stop(false, 'error');
      showMessage(String(error));
    }
  }
}
function startAt(index, reason = 'play', paragraph = currentParagraph()) {
  stop(false, reason);
  cursor = index;
  anchor = paragraph;
  runVoice = voice();
  runId++;
  beginPlayRequest(reason);
  showMessage();
  playChunk(index, epoch, runVoice, paragraph);
}
async function togglePlay() {
  if (mode === 'playing' || mode === 'buffering') {
    if (mode === 'playing') { accountPlayback(); audio.pause(); mode = 'paused'; }
    else mode = 'paused-buffering';
    trace('playback_pause', {...(playback?.context ?? chunkContext(cursor)), ...mediaFields(), reason: 'pause'});
    cancelPlayRequest('pause');
    gap = null;
    playbackStatus(mode === 'paused' ? 'Paused' : 'Paused · preparing audio');
  } else if (mode === 'paused-buffering') {
    beginPlayRequest('resume'); mode = 'buffering'; playbackStatus('Generating audio…');
  } else if (mode === 'paused') {
    beginPlayRequest('resume');
    try { mode = 'playing'; await audio.play(); if (mode === 'playing') playbackStatus('Playing'); }
    catch (error) { cancelPlayRequest('error'); mode = 'paused'; playbackStatus('Paused'); showMessage(String(error)); }
  } else if (mode === 'idle' && !loadingDocument) startAt(cursor);
}
function goParagraph(paragraph) {
  if (loadingDocument) return;
  const index = chunks.findIndex(chunk => chunk.paragraph <= paragraph && chunk.end_paragraph >= paragraph);
  if (index < 0) return;
  const wasActive = mode !== 'idle';
  stop(false, 'navigation');
  cursor = index;
  anchor = paragraph;
  markPosition();
  if (wasActive) startAt(index, 'navigation', paragraph);
}
async function exportAudio() {
  stop();
  mode = 'exporting';
  runId++;
  const token = epoch, selectedVoice = voice(), keys = [], total = chunks.length, exportDocument = documentId;
  try {
    for (let index = 0; index < total; index++) {
      playbackStatus(`Preparing export ${index + 1} / ${total}`);
      const result = await requestChunk(index, token, selectedVoice, 'export');
      if (token !== epoch) return;
      keys.push(result.key);
    }
    if (token !== epoch) return;
    const saved = await api.export(keys, documentName, exportDocument);
    if (token !== epoch) return;
    stop();
    playbackStatus(saved ? 'Audio exported' : 'Ready to play');
  } catch (error) { if (token === epoch) { stop(false, 'error'); if (error !== cancelled) showMessage(String(error)); } }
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
  fillBuffer();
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
  function changed() { stop(false, 'settings'); resetEstimates(); save(); }
  $('speaker').addEventListener('change', () => { describe(); changed(); });
  $('language').addEventListener('change', changed);
  $('style').addEventListener('change', () => { if ($('style').value !== 'custom') $('instruct').value = styles[$('style').value]; changed(); });
  $('instruct').addEventListener('input', () => { $('style').value = 'custom'; changed(); });
  $('speed').addEventListener('change', () => { audio.playbackRate = Number($('speed').value); save(); });
  $('open').onclick = $('empty-open').onclick = openFile;
  $('play').onclick = togglePlay;
  $('stop').onclick = () => stop(true);
  $('previous').onclick = () => goParagraph(currentParagraph() - 1);
  $('next').onclick = () => goParagraph(currentParagraph() + 1);
  $('export').onclick = exportAudio;
  $('document').addEventListener('click', event => { const node = event.target.closest('[data-paragraph]'); if (node && mode !== 'exporting') goParagraph(Number(node.dataset.paragraph)); });
  $('seek').addEventListener('input', () => { if (Number.isFinite(audio.duration)) audio.currentTime = Number($('seek').value) / 1000 * audio.duration; });
  audio.addEventListener('timeupdate', refreshTime);
  audio.addEventListener('loadedmetadata', refreshTime);
  audio.addEventListener('playing', onPlaying);
  audio.addEventListener('ended', () => {
    if (mode === 'playing') {
      finishPlayback('ended');
      gap = performance.now();
      playChunk(cursor + 1, epoch, runVoice);
    }
  });
  audio.addEventListener('error', () => { if (audio.src && mode !== 'idle') { stop(false, 'error'); showMessage('Unable to play the generated WAV audio.'); } });
  document.addEventListener('dragover', event => { event.preventDefault(); $('reader').classList.add('dragging'); });
  document.addEventListener('dragleave', event => { if (!event.relatedTarget) $('reader').classList.remove('dragging'); });
  document.addEventListener('drop', async event => {
    event.preventDefault(); $('reader').classList.remove('dragging');
    try { const file = event.dataTransfer.files[0]; if (!file) return; if (file.size > 5000000) throw Error('Markdown files must be under 5 MB'); await loadDocument(file.name, await file.text()); }
    catch (error) { showMessage(String(error)); }
  });
  trace('ui_ready');
  pollStatus();
}
window.addEventListener('pywebviewready', () => init().catch(error => showMessage(String(error))));
