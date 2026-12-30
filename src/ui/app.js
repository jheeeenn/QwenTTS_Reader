'use strict';
const $ = id => document.getElementById(id);
let closing = false, saveTimer = null;
const pendingCalls = new Set();

// Track requests until the bridge has delivered their replies, including
// background playback polls and preview work running during a close request.
function trackedAPI(bridge) {
  return new Proxy(bridge, {
    get(target, name) {
      return (...args) => {
        if (closing) return Promise.reject(cancelled);
        const request = target[name](...args);
        pendingCalls.add(request);
        return request.finally(() => pendingCalls.delete(request));
      };
    }
  });
}

let api, styles, documentName = '', paragraphs = [], sections = [];
let cursor = 0, anchor = null, epoch = 0, mode = 'idle', modelState = 'loading', serial = 0;
let documentId = 0, loadSerial = 0, loadingDocument = false, runId = 0;
let current = null, lookahead = null, runVoice = null, wanted = false, draggingSeek = false;
let activeJobs = new Set(), controlTail = Promise.resolve();
let referenceEntries = [], referenceBusy = false, referenceRefresh = 0;
let playRequest = null, gap = null, packetGap = null, playback = null;
let audioMsPerUnit = 75, estimatedRtf = 0.55;
let media = {position_ms: 0, audio_ms: 0, buffer_ms: 0, complete: false, underruns: 0, speed: 1};
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const cancelled = Symbol('cancelled');

function trace(event, fields = {}) {
  api.trace(event, {...fields, client_monotonic_ms: performance.now(), client_epoch_ms: Date.now()}).catch(() => {});
}
function currentParagraph() { return anchor ?? sections[cursor]?.paragraph; }
function chunkContext(index, purpose = 'demand', paragraph = sections[index]?.paragraph ?? 0) {
  return {document_id: documentId, chunk_index: index, section_index: index, paragraph_index: paragraph, run_id: runId, purpose};
}
function mediaFields() {
  return {position_ms: media.position_ms, audio_ms: media.audio_ms, speed: media.speed, buffer_ms: media.buffer_ms};
}
function resetEstimates() { audioMsPerUnit = 75; estimatedRtf = 0.55; }
function beginPlayRequest(reason) {
  playRequest = {time: performance.now(), reason, context: chunkContext(cursor, 'demand', currentParagraph())};
  trace('play_request', {...playRequest.context, reason});
}
function cancelPlayRequest(reason) {
  if (playRequest) trace('play_request_cancelled', {...playRequest.context, reason, duration_ms: performance.now() - playRequest.time});
  playRequest = null;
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
  if (!playback || playback.playingSince !== null) return;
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
  if (packetGap !== null) {
    trace('inter_packet_buffer', {...playback.context, buffer_ms: now - packetGap});
    packetGap = null;
  }
  trace('playback_start', fields);
}
function showMessage(message = '') {
  $('message').textContent = message;
  $('message').hidden = !message;
}
function voice() {
  return {speaker: $('speaker').value, language: $('language').value, instruct: $('instruct').value,
          synthesis_mode: $('synthesis_mode').value || 'custom', reference_id: $('reference').value || null};
}
function preferences() {
  return {...voice(), style: $('style').value, speed: Number($('speed').value)};
}
function setOptions(select, entries) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}
function updateControls() {
  const referenceReady = $('synthesis_mode').value === 'custom' || referenceEntries.some(item => item.id === $('reference').value && item.approved);
  const pendingDraft = mode === 'idle' && draftChanged();
  const hasSpeech = pendingDraft ? previewCount > 0 : sections.length > 0;
  const available = referenceReady && !referenceBusy && !loadingDocument && hasSpeech &&
    !['loading', 'error', 'closing'].includes(modelState);
  const exporting = mode === 'exporting';
  $('play').disabled = !available || exporting;
  $('previous').disabled = !available || exporting || pendingDraft || currentParagraph() === 0;
  $('next').disabled = !available || exporting || pendingDraft || currentParagraph() === paragraphs.length - 1;
  $('stop').disabled = mode === 'idle' && !referenceBusy;
  $('export').disabled = !available || exporting;
  $('play').textContent = wanted ? 'Ⅱ' : '▶';
  $('play').setAttribute('aria-label', wanted ? 'Pause' : 'Play');
  $('seek').disabled = !current?.selected || media.audio_ms <= 0;
}
function markPosition(scroll = true) {
  const paragraph = currentParagraph();
  const last = sections[cursor]?.end_paragraph;
  const changed = draftChanged();
  $('document').querySelectorAll('[data-paragraph]').forEach(node => {
    const index = Number(node.dataset.paragraph);
    node.classList.toggle('current', !changed && index >= paragraph && index <= last);
  });
  if (scroll && !changed && paragraph !== undefined) $('document').querySelector(`[data-paragraph="${paragraph}"]`)?.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  const range = paragraph === last ? `${paragraph + 1}` : `${paragraph + 1}–${last + 1}`;
  if (changed) {
    $('position').textContent = mode === 'idle' ? 'Play to read latest edits' : 'Reading earlier version';
  } else {
    $('position').textContent = paragraph === undefined ? '—' :
      `Paragraph ${range} of ${paragraphs.length} · Section ${cursor + 1} of ${sections.length}`;
  }
  updateControls();
}
function playbackStatus(text) { $('playback-status').textContent = text; updateControls(); }
function formatTime(ms) {
  const seconds = Math.floor(Math.max(0, ms || 0) / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}
function refreshTime() {
  $('time-current').textContent = formatTime(media.position_ms);
  $('time-total').textContent = `${formatTime(media.audio_ms)}${current?.selected && !media.complete ? '+' : ''}`;
  if (!draggingSeek) $('seek').value = media.audio_ms ? Math.min(1000, Math.round(media.position_ms / media.audio_ms * 1000)) : 0;
  updateControls();
}
function resetMedia() {
  media = {position_ms: 0, audio_ms: 0, buffer_ms: 0, complete: false, underruns: 0, speed: Number($('speed').value)};
  refreshTime();
}
function stop(reset = false, reason = 'stop') {
  if (referenceBusy) showMessage();
  if (mode !== 'idle') trace('playback_stop', {...chunkContext(cursor), reason});
  cancelPlayRequest(reason);
  finishPlayback(reason);
  gap = packetGap = null;
  epoch++;
  mode = 'idle';
  wanted = false;
  const ids = [...activeJobs];
  activeJobs.clear();
  current = lookahead = null;
  if (ids.length) api.cancel(ids, reason).catch(() => {});
  resetMedia();
  if (reset) { cursor = 0; anchor = null; }
  markPosition(false);
  playbackStatus(sections.length ? 'Ready to play' : 'No document');
}
async function loadDocument(name, text, refresh = false) {
  const nextDocument = ++loadSerial;
  loadingDocument = true;
  stop(true, 'document');
  playbackStatus('Opening document…');
  try {
    const parsed = await api.parse(text, nextDocument);
    if (nextDocument !== loadSerial || parsed.cancelled) throw Error('Document change cancelled.');
    documentId = nextDocument;
    documentName = name;
    narrationText = text;
    if (!refresh) setSource(text);
    previewCount = parsed.paragraphs.length;
    paragraphs = parsed.paragraphs;
    sections = parsed.sections;
    anchor = null;
    resetEstimates();
    $('document').innerHTML = parsed.html;
    $('empty').hidden = true;
    $('document-meta').hidden = false;
    if (!refresh) $('filename').textContent = name;
    $('paragraph-count').textContent = `${paragraphs.length} paragraphs`;
    if (!refresh) $('reader').scrollTop = 0;
    cursor = 0;
    markPosition(false);
    playbackStatus(sections.length ? 'Ready to play' : 'No spoken text');
    showMessage();
  } finally {
    if (nextDocument === loadSerial) {
      loadingDocument = false;
      if ($('playback-status').textContent === 'Opening document…') playbackStatus(sections.length ? 'Ready to play' : 'No document');
      updateControls();
    }
  }
}
function enqueueSection(index, token, selectedVoice, purpose, paragraph = sections[index].paragraph) {
  const id = String(++serial);
  const context = {...chunkContext(index, purpose, paragraph), job_id: id};
  const speech = sections[index].anchors[paragraph];
  const entry = {id, token, index, paragraph, context, units: speech.units, started: performance.now(), selected: false, finished: false};
  activeJobs.add(id);
  if (purpose === 'prefetch') trace('prefetch_start', context);
  entry.promise = api.generate(id, speech.text, selectedVoice, context).then(async result => {
    if (token !== epoch || result.cancelled) {
      await api.cancel([id], 'stop');
      throw cancelled;
    }
    entry.key = result.key;
    return entry;
  }).catch(error => {
    entry.error = error;
    return entry;
  });
  return entry;
}
function observeGeneration(entry, info) {
  if (!entry || entry.finished || info.state !== 'done') return;
  entry.finished = true;
  entry.context.cache_hit = !!info.cache_hit;
  if (info.audio_ms > 0 && entry.units > 0) audioMsPerUnit = .7 * audioMsPerUnit + .3 * info.audio_ms / entry.units;
  if (!info.cache_hit && info.inference_ms > 0 && info.audio_ms > 0) estimatedRtf = .7 * estimatedRtf + .3 * info.inference_ms / info.audio_ms;
  if (entry.context.purpose === 'prefetch') trace('prefetch_complete', {...entry.context, audio_ms: info.audio_ms, prefetch_ms: performance.now() - entry.started});
}
function fillBuffer() {
  if (mode !== 'playing' || !playback?.started || !runVoice || !media.complete || !wanted || lookahead || cursor + 1 >= sections.length) return;
  // A section's first packets, rather than the entire section, must be ready at the boundary.
  const index = cursor + 1;
  const estimatedAudio = sections[index].units * audioMsPerUnit;
  const predicted = estimatedAudio * estimatedRtf;
  const target = Math.min(20000, Math.max(6000, predicted * .5 + 2000));
  if (media.buffer_ms > target) return;
  trace('prefetch_plan', {...chunkContext(index, 'prefetch'), buffered_ms: media.buffer_ms,
    target_buffer_ms: target, estimated_inference_ms: predicted, estimated_next_audio_ms: estimatedAudio, rtf: estimatedRtf});
  lookahead = enqueueSection(index, epoch, runVoice, 'prefetch');
}
function control(entry, action, value = null) {
  const command = controlTail.catch(() => {}).then(() => {
    if (current !== entry || !entry.selected || entry.token !== epoch) return {state: 'cancelled'};
    return api.stream_control(entry.id, action, value);
  });
  controlTail = command.catch(() => {});
  return command;
}
async function applyStatus(entry, status) {
  if (current !== entry || entry.token !== epoch || status.state === 'cancelled') return;
  if (status.state === 'error') throw Error(status.error || 'Audio playback failed');
  const previousUnderruns = media.underruns;
  media = status;
  refreshTime();
  if (status.underruns > previousUnderruns) {
    trace('audio_underrun', {...entry.context, buffer_ms: status.buffer_ms, underruns: status.underruns});
    if (wanted && packetGap === null) packetGap = performance.now();
    accountPlayback();
  }
  if (status.state === 'ended') {
    if (!wanted) return;
    finishPlayback('ended');
    gap = performance.now();
    packetGap = null;
    const next = lookahead;
    lookahead = null;
    current = null;
    activeJobs.delete(entry.id);
    await api.cancel([entry.id], 'ended');
    if (entry.token === epoch) await playSection(entry.index + 1, epoch, runVoice, undefined, next);
    return;
  }
  if (!wanted) { mode = 'paused'; playbackStatus('Paused'); return; }
  if (status.state === 'playing') {
    mode = 'playing';
    onPlaying();
    playbackStatus('Playing');
  } else {
    if (mode === 'playing') {
      accountPlayback();
      if (packetGap === null) packetGap = performance.now();
    }
    mode = 'buffering';
    playbackStatus(status.audio_ms > 0 ? 'Buffering audio…' : 'Generating audio…');
  }
}
async function playSection(index, token, selectedVoice, paragraph = sections[index]?.paragraph, prepared = null) {
  if (token !== epoch) return;
  if (index >= sections.length) {
    stop(true, 'ended');
    playbackStatus('Finished');
    return;
  }
  cursor = index;
  anchor = paragraph;
  mode = wanted ? 'buffering' : 'paused';
  resetMedia();
  markPosition();
  playbackStatus(wanted ? 'Generating audio…' : 'Paused');
  const entry = prepared && prepared.index === index ? prepared : enqueueSection(index, token, selectedVoice, 'demand', paragraph);
  current = entry;
  try {
    await entry.promise;
    if (token !== epoch || current !== entry) return;
    if (entry.error) throw entry.error;
    playback = {context: entry.context, started: false, playingSince: null, playedMs: 0};
    const selectedWanted = wanted;
    const speed = Number($('speed').value);
    const status = await api.select_stream(entry.id, speed, selectedWanted);
    if (token !== epoch || current !== entry) {
      await api.cancel([entry.id], 'stop');
      return;
    }
    entry.selected = true;
    if (selectedWanted !== wanted) await control(entry, wanted ? 'resume' : 'pause');
    if (speed !== Number($('speed').value)) await control(entry, 'speed', Number($('speed').value));
    await applyStatus(entry, status);
  } catch (error) {
    if (token === epoch && error !== cancelled) {
      stop(false, 'error');
      showMessage(String(error));
    }
  }
}
async function pollPlayback() {
  if (closing) return;
  const entry = current;
  try {
    if (entry?.selected && entry.token === epoch) {
      const status = await control(entry, 'status');
      if (current === entry && entry.token === epoch) {
        await applyStatus(entry, status);
        if (current === entry && status.complete && !entry.finished) observeGeneration(entry, await api.stream_info(entry.id));
        if (current === entry && lookahead?.key && !lookahead.finished) {
          const next = lookahead;
          const info = await api.stream_info(next.id);
          if (next === lookahead && next.token === epoch) observeGeneration(next, info);
        }
        fillBuffer();
      }
    }
  } catch (error) {
    if (entry?.token === epoch) { stop(false, 'error'); showMessage(String(error)); }
  } finally { setTimeout(pollPlayback, 80); }
}
function startAt(index, reason = 'play', paragraph = currentParagraph()) {
  $('reference-player').pause();
  stop(false, reason);
  cursor = index;
  anchor = paragraph;
  runVoice = voice();
  runId++;
  wanted = true;
  beginPlayRequest(reason);
  showMessage();
  playSection(index, epoch, runVoice, paragraph);
}
async function togglePlay() {
  if (mode === 'playing' || mode === 'buffering' || mode === 'paused') {
    wanted = !wanted;
    if (wanted) {
      beginPlayRequest('resume');
      mode = 'buffering';
      playbackStatus('Buffering audio…');
    } else {
      accountPlayback();
      cancelPlayRequest('pause');
      gap = packetGap = null;
      trace('playback_pause', {...(playback?.context ?? chunkContext(cursor)), ...mediaFields(), reason: 'pause'});
      mode = 'paused';
      playbackStatus('Paused');
    }
    const entry = current;
    if (entry?.selected) {
      try { await applyStatus(entry, await control(entry, wanted ? 'resume' : 'pause')); }
      catch (error) { if (entry.token === epoch) { stop(false, 'error'); showMessage(String(error)); } }
    }
  } else if (mode === 'idle' && !loadingDocument) startAt(cursor);
}
function goParagraph(paragraph) {
  if (loadingDocument) return;
  const index = sections.findIndex(section => section.paragraph <= paragraph && section.end_paragraph >= paragraph);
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
  const token = epoch, selectedVoice = voice(), keys = [], total = sections.length, exportDocument = documentId;
  try {
    for (let index = 0; index < total; index++) {
      playbackStatus(`Preparing export ${index + 1} / ${total}`);
      const entry = enqueueSection(index, token, selectedVoice, 'export');
      await entry.promise;
      if (entry.error) throw entry.error;
      for (;;) {
        if (token !== epoch) throw cancelled;
        const job = await api.job(entry.id);
        if (token !== epoch) throw cancelled;
        if (job.state === 'done') { keys.push(entry.key); activeJobs.delete(entry.id); break; }
        if (job.state === 'error') throw Error(job.error);
        if (job.state === 'cancelled') throw cancelled;
        await delay(200);
      }
    }
    if (token !== epoch) return;
    const saved = await api.export(keys, documentName, exportDocument);
    if (token !== epoch) return;
    stop();
    playbackStatus(saved ? 'Audio exported' : 'Ready to play');
  } catch (error) { if (token === epoch) { stop(false, 'error'); if (error !== cancelled) showMessage(String(error)); } }
}
async function pollStatus() {
  if (closing) return;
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
  api = trackedAPI(window.pywebview.api);
  const config = await api.initialize();
  styles = config.styles;
  setOptions($('synthesis_mode'), Object.entries(config.synthesis_modes));
  setOptions($('speaker'), Object.entries(config.speakers).map(([value, label]) => [value, label.split(' · ')[0]]));
  setOptions($('language'), config.languages.map(value => [value, value]));
  setOptions($('style'), Object.keys(styles).map(value => [value, value[0].toUpperCase() + value.slice(1)]));
  for (const key of ['speaker', 'language', 'style', 'instruct', 'speed', 'synthesis_mode']) $(key).value = config.preferences[key];
  if (!$('speed').value) $('speed').value = '1';
  const describe = () => { $('speaker-description').textContent = config.speakers[$('speaker').value].split(' · ')[1]; };
  describe();
  function save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      saveTimer = null;
      api.preferences(preferences()).catch(error => showMessage(String(error)));
    }, 100);
  }
  function resetPreview() {
    const player = $('reference-player');
    player.pause();
    player.removeAttribute('src');
    player.hidden = true;
  }
  function showReference() {
    const selected = referenceEntries.find(item => item.id === $('reference').value);
    const supported = config.reference_languages.includes($('language').value);
    $('reference-panel').hidden = $('synthesis_mode').value === 'custom';
    $('reference-hint').textContent = !supported ? 'Select English or Chinese.' :
      selected ? (selected.approved ? 'Approved · fixed for each reading' : 'Listen and verify the transcript before approving.') :
      'Generate a reference with the selected voice and instruction.';
    $('preview-reference').disabled = !selected || referenceBusy;
    $('approve-reference').disabled = !selected || selected.approved || referenceBusy;
    $('regenerate-reference').disabled = !supported || referenceBusy;
    $('reference').disabled = referenceBusy;
    $('reference-details').hidden = !selected;
    $('reference-transcript').textContent = selected?.transcript ?? '';
    updateControls();
  }
  async function refreshReferences(preferred = null) {
    const token = ++referenceRefresh;
    const selectedVoice = voice();
    const previous = preferred || selectedVoice.reference_id;
    referenceEntries = [];
    showReference();
    try {
      const entries = selectedVoice.synthesis_mode === 'custom' ? [] : await api.references(selectedVoice);
      if (token !== referenceRefresh) return;
      referenceEntries = entries;
      setOptions($('reference'), entries.length ? entries.map(item =>
        [item.id, (item.approved ? 'Approved · ' : 'Candidate · ') + new Date(item.created * 1000).toLocaleString()]) :
        [['', 'No reference']]);
      $('reference').value = entries.some(item => item.id === previous) ? previous :
        (entries.find(item => item.approved)?.id || entries[0]?.id || '');
      showReference();
    } catch (error) { showMessage(String(error)); }
  }
  function changed() { stop(false, 'settings'); resetEstimates(); resetPreview(); save(); refreshReferences(); }
  $('synthesis_mode').addEventListener('change', changed);
  $('reference').addEventListener('change', () => { stop(false, 'settings'); resetPreview(); resetEstimates(); showReference(); });
  $('preview-reference').onclick = async () => {
    const selected = voice();
    stop(false, 'settings');
    try {
      const encoded = await api.preview_reference(selected.reference_id, selected);
      if (voice().reference_id !== selected.reference_id) return;
      const player = $('reference-player');
      player.src = 'data:audio/wav;base64,' + encoded;
      player.hidden = false;
      player.playbackRate = Number($('speed').value);
      await player.play();
    } catch (error) { showMessage(String(error)); }
  };
  $('approve-reference').onclick = async () => {
    const selected = voice();
    try { await api.approve_reference(selected.reference_id, selected); await refreshReferences(selected.reference_id); }
    catch (error) { showMessage(String(error)); }
  };
  $('regenerate-reference').onclick = async () => {
    stop(false, 'settings');
    resetPreview();
    const selected = voice(), id = String(++serial), token = epoch;
    referenceBusy = true;
    activeJobs.add(id);
    showReference();
    showMessage('Generating reference…');
    try {
      const result = await api.generate_reference(id, selected);
      if (result.cancelled || token !== epoch) { await api.cancel([id], 'settings'); throw cancelled; }
      while (token === epoch) {
        const job = await api.stream_info(id);
        if (job.state === 'done') {
          const candidate = await api.save_reference(id);
          activeJobs.delete(id);
          if (token === epoch) { showMessage(); await refreshReferences(candidate.id); }
          break;
        }
        if (job.state === 'error') throw Error(job.error);
        if (job.state === 'cancelled') throw cancelled;
        await delay(200);
      }
    } catch (error) { if (error !== cancelled && token === epoch) showMessage(String(error)); }
    finally {
      activeJobs.delete(id);
      referenceBusy = false;
      showReference();
    }
  };
  await refreshReferences();
  $('speaker').addEventListener('change', () => { describe(); changed(); });
  $('language').addEventListener('change', changed);
  $('style').addEventListener('change', () => { if ($('style').value !== 'custom') $('instruct').value = styles[$('style').value]; changed(); });
  $('instruct').addEventListener('input', () => { $('style').value = 'custom'; changed(); });
  $('speed').addEventListener('change', async () => {
    const entry = current;
    if (entry?.selected) {
      try { await applyStatus(entry, await control(entry, 'speed', Number($('speed').value))); }
      catch (error) { showMessage(String(error)); }
    }
    $('reference-player').playbackRate = Number($('speed').value);
    save();
  });
  await setupEditor();
  $('play').onclick = () => playLatest(false);
  $('stop').onclick = () => { pendingParagraph = null; stop(true); };
  $('previous').onclick = () => goParagraph(currentParagraph() - 1);
  $('next').onclick = () => goParagraph(currentParagraph() + 1);
  $('export').onclick = () => playLatest(true);
  $('document').addEventListener('click', event => { const node = event.target.closest('[data-paragraph]'); if (node && mode !== 'exporting') chooseParagraph(Number(node.dataset.paragraph)); });
  $('seek').addEventListener('pointerdown', () => { draggingSeek = true; });
  $('seek').addEventListener('pointerup', () => { draggingSeek = false; });
  $('seek').addEventListener('pointercancel', () => { draggingSeek = false; });
  $('seek').addEventListener('change', async () => {
    const entry = current;
    if (entry?.selected) {
      const position = media.audio_ms * Number($('seek').value) / 1000;
      accountPlayback();
      packetGap = null;
      if (wanted) mode = 'buffering';
      try { await applyStatus(entry, await control(entry, 'seek', position)); }
      catch (error) { showMessage(String(error)); }
    }
  });
  trace('ui_ready');
  pollStatus();
  pollPlayback();
}
window.addEventListener('pywebviewready', () => init().catch(error => showMessage(String(error))));
