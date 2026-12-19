'use strict';

const $ = id => document.getElementById(id);
const tabs = ['live', 'alerts', 'settings'];
const timestamp = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const pageSize = 25;
let account, challenge, resendTimer, resendAt;
let events, video, retryEvents, retryVideo, frameUrl, lastFrame, lightPoll;
let tab = 'live', pageActive = true, historyRequest = 0, historyRows = [], currentEvent, dialogRequest = 0;
let activeAlarm, audioContext, alarmTimer;

function text(id, value) { if ($(id).textContent !== value) $(id).textContent = value; }
function message(id, value = '') { text(id, value); $(id).hidden = !value; }

async function api(path, { method = 'GET', body, checkSession = true } = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  let response, result;
  try {
    response = await fetch(path, {
      method, cache: 'no-store', credentials: 'same-origin', signal: controller.signal,
      ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    });
    result = await response.json().catch(() => null);
  } catch {
    throw new Error('Could not reach ElderCam. Check your connection and try again.');
  } finally { clearTimeout(timeout); }
  if (response.status === 401 && checkSession && account) endSession('Your session ended. Sign in to reconnect.');
  if (!response.ok || result === null) {
    throw Object.assign(new Error(typeof result?.detail === 'string' ? result.detail : 'ElderCam could not complete the request.'), { status: response.status });
  }
  return result;
}

function entry(view, feedback = '') {
  ['checking', 'entry-retry', 'email-form', 'code-form'].forEach(id => { $(id).hidden = id !== view; });
  $('entry').setAttribute('aria-busy', String(view === 'checking'));
  message('auth-message', feedback);
}

async function checkSession() {
  entry('checking');
  try { startSession(await api('/api/mobile/session', { checkSession: false })); }
  catch (error) {
    if (error.status === 401) entry('email-form');
    else {
      text('entry-error', error.status ? error.message : 'Check your connection and try again.');
      entry('entry-retry');
    }
  }
}

async function requestCode(button) {
  button.disabled = true;
  message('auth-message', 'Requesting a sign-in code…');
  try {
    const email = $('email').value.trim();
    const result = await api('/api/mobile/request-code', { method: 'POST', body: { email }, checkSession: false });
    challenge = result.challenge;
    text('sent-email', email);
    text('reference', result.reference);
    $('code').value = '';
    entry('code-form');
    $('code').focus();
    resendAt = Date.now() + result.resendIn * 1000;
    clearInterval(resendTimer);
    resendTimer = setInterval(updateResend, 1000);
    updateResend();
  } catch (error) { message('auth-message', error.message); }
  finally { button.disabled = false; if (button.id === 'resend') updateResend(); }
}

function updateResend() {
  const seconds = Math.max(0, Math.ceil((resendAt - Date.now()) / 1000));
  $('resend').disabled = seconds > 0;
  text('resend', seconds ? `Resend in ${seconds}s` : 'Resend code');
  if (!seconds) clearInterval(resendTimer);
}

$('retry-entry').onclick = checkSession;
$('email-form').onsubmit = event => { event.preventDefault(); requestCode(event.submitter); };
$('resend').onclick = event => requestCode(event.currentTarget);
$('change-email').onclick = () => { challenge = null; entry('email-form'); $('email').focus(); };
$('code-form').onsubmit = async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  message('auth-message', 'Verifying…');
  try {
    await api('/api/mobile/verify-code', { method: 'POST', body: { challenge, code: $('code').value }, checkSession: false });
    await checkSession();
  } catch (error) { message('auth-message', error.message); }
  finally { button.disabled = false; }
};

function startSession(identity) {
  account = identity;
  clearInterval(resendTimer);
  $('email').value = $('code').value = '';
  challenge = null;
  text('account', identity.email[0].toUpperCase());
  text('user-email', identity.email);
  text('user-role', identity.role === 'admin' ? 'Administrator' : 'Viewer');
  for (const id of ['zones-option', 'camera-option']) $(id).hidden = identity.role !== 'admin';
  $('entry').hidden = true;
  for (const id of ['app', 'navigation', 'account']) $(id).hidden = false;
  renderStatus({});
  showTab('live');
  syncConnections();
}

function endSession(feedback) {
  account = null;
  activeAlarm = null;
  historyRows = [];
  historyRequest++;
  closeConnections();
  closeEvent();
  syncAlarm();
  if (audioContext) { audioContext.close().catch(() => {}); audioContext = null; }
  $('alarm-sound').setAttribute('aria-pressed', 'false');
  text('alarm-sound', 'Enable in-app alarm sound');
  $('recent').replaceChildren();
  $('history').replaceChildren();
  for (const id of ['app', 'navigation', 'account']) $(id).hidden = true;
  $('entry').hidden = false;
  entry('email-form', feedback);
}

$('sign-out').onclick = async () => {
  try { await api('/api/mobile/logout', { method: 'POST' }); endSession('Signed out.'); }
  catch (error) { message('account-message', error.message); }
};

function showTab(next) {
  tab = next;
  for (const name of tabs) {
    $(name).hidden = name !== next;
    const button = document.querySelector(`[data-tab="${name}"]`);
    if (name === next) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  if (next === 'alerts') loadHistory();
  if (next !== 'live') stopVideo();
  else syncConnections();
  window.scrollTo(0, 0);
}

document.querySelectorAll('[data-tab]').forEach(button => { button.onclick = () => showTab(button.dataset.tab); });
$('account').onclick = () => showTab('settings');
$('all-alerts').onclick = () => showTab('alerts');

function socket(path) {
  const url = new URL(path, location.href);
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return new WebSocket(url);
}

function syncConnections() {
  if (!account || !pageActive || document.hidden) return;
  if (!events) connectEvents();
  if (tab === 'live' && !video) connectVideo();
}

function connectEvents() {
  clearTimeout(retryEvents);
  const ws = events = socket('/ws/events');
  ws.onopen = () => {
    if (ws !== events) return;
    refreshRecent();
    if (tab === 'alerts') loadHistory();
  };
  ws.onmessage = ({ data }) => {
    if (ws !== events) return;
    const update = JSON.parse(data);
    if (update.kind === 'status') {
      message('connection');
      renderStatus(update.status);
    }
    if (update.kind === 'event') {
      const event = update.event;
      if (event.severity === 'critical' && event.status === 'open') {
        activeAlarm = event;
        renderAlarm();
      }
      refreshRecent();
      if (tab === 'alerts') loadHistory();
    }
    if (update.kind === 'wifi_alarm_test') {
      if (audioContext?.state === 'running') tone(880);
      toastConnection('Wi-Fi alarm test received.');
    }
  };
  ws.onclose = async ({ code }) => {
    if (ws !== events) return;
    events = null;
    if (code === 4401) { endSession('Your session ended. Sign in to reconnect.'); return; }
    message('connection', 'Connection lost. Reconnecting…');
    renderStatus({});
    stopVideo();
    try { await api('/api/mobile/session'); } catch { /* Retry after the network returns. */ }
    if (account) retryEvents = setTimeout(syncConnections, 1500);
  };
}

function toastConnection(value) {
  message('connection', value);
  setTimeout(() => { if ($('connection').textContent === value) message('connection'); }, 3500);
}

function renderStatus(next) {
  const camera = next.camera || {};
  const ai = next.ai || {};
  const fallback = camera.connected ? 'Waiting for live video…' : camera.name ? 'Camera is offline' : 'Connecting to camera…';
  text('camera-name', camera.name || 'Home camera');
  text('preview-message', fallback);
  chip('camera-status', camera.connected ? 'Online' : camera.name ? 'Offline' : 'Connecting', camera.connected, !!camera.name);
  if (!camera.connected) clearFrame();
  const monitoring = camera.connected && (ai.active ?? (ai.loaded && ai.fps > 0));
  chip('ai-state', monitoring ? 'Active' : ai.error || !camera.connected && camera.name ? 'Paused' : 'Waiting', monitoring, !!ai.error || !!camera.name && !camera.connected);
  text('ai-detail', monitoring ? 'YOLO pose monitoring' : ai.error ? 'The detection service needs attention.' : 'Waiting for camera and detection service');
  const controls = account?.role === 'admin' && camera.connected && camera.active_source === 'rtsp';
  if (!controls && !$('camera-actions').hidden) stopAudio();
  $('camera-actions').hidden = !controls;
  if (!controls) { $('camera-light').hidden = true; lightPoll = 0; }
  else if (tab === 'live' && Date.now() >= (lightPoll || 0)) {
    lightPoll = Date.now() + 15000;
    refreshLight();
  }
  activeAlarm = next.open_alerts?.[0] || null;
  renderAlarm();
}

function chip(id, label, good, bad) {
  text(id, label);
  $(id).dataset.state = good ? 'good' : bad ? 'bad' : '';
}

function connectVideo() {
  clearTimeout(retryVideo);
  const ws = video = socket('/ws/video?mode=pull');
  const requestFrame = () => { if (video === ws && ws.readyState === WebSocket.OPEN) ws.send('next'); };
  ws.onopen = requestFrame;
  ws.onmessage = async ({ data }) => {
    if (video !== ws) return;
    if (data.size) {
      const url = URL.createObjectURL(data);
      const frame = $('frame');
      frame.src = url;
      try {
        await frame.decode();
        if (video !== ws) return;
        if (frameUrl) URL.revokeObjectURL(frameUrl);
        frameUrl = url;
        frame.hidden = false;
        $('preview-empty').hidden = true;
        $('live-badge').hidden = $('expand').hidden = false;
        clearTimeout(lastFrame);
        lastFrame = setTimeout(clearFrame, 2800);
      } catch { if (video === ws) clearFrame(); }
      finally { if (url !== frameUrl) URL.revokeObjectURL(url); }
    }
    requestFrame();
  };
  ws.onclose = ({ code }) => {
    if (video !== ws) return;
    video = null;
    clearFrame();
    if (code === 4401) endSession('Your session ended. Sign in to reconnect.');
    else retryVideo = setTimeout(syncConnections, 1000);
  };
}

function clearFrame() {
  clearTimeout(lastFrame);
  if (frameUrl) URL.revokeObjectURL(frameUrl);
  frameUrl = null;
  $('frame').removeAttribute('src');
  $('frame').hidden = $('live-badge').hidden = true;
  $('preview-empty').hidden = false;
  $('expand').hidden = !$('preview').classList.contains('expanded');
}

function stopAudio() { window.dispatchEvent(new Event('camera-audio-stop')); }
function stopVideo() {
  clearTimeout(retryVideo);
  const ws = video;
  video = null;
  ws?.close();
  expand(false);
  clearFrame();
  stopAudio();
}

function closeConnections() {
  clearTimeout(retryEvents);
  const ws = events;
  events = null;
  ws?.close();
  stopVideo();
}

function suspend() { pageActive = false; closeConnections(); syncAlarm(); }
function resume() { pageActive = true; syncConnections(); syncAlarm(); }
window.addEventListener('pagehide', suspend);
window.addEventListener('pageshow', resume);
window.addEventListener('eldercam-pause', suspend);
window.addEventListener('eldercam-resume', resume);
document.addEventListener('visibilitychange', () => document.hidden ? suspend() : resume());

function expand(open) {
  $('preview').classList.toggle('expanded', open);
  $('expand').setAttribute('aria-label', open ? 'Reduce live camera' : 'Expand live camera');
  $('expand').hidden = !open && $('frame').hidden;
}
$('expand').onclick = () => expand(!$('preview').classList.contains('expanded'));

function showLight(enabled) {
  const light = $('camera-light');
  light.hidden = typeof enabled !== 'boolean';
  light.setAttribute('aria-pressed', String(enabled === true));
  light.querySelector('span').textContent = enabled === true ? 'Light on' : 'Camera light';
}

async function refreshLight() {
  if ($('camera-light').disabled) return;
  try {
    const result = await api('/api/camera/light');
    if (!$('camera-actions').hidden && !$('camera-light').disabled) showLight(result.enabled);
  } catch { /* A camera without light capabilities keeps this control hidden. */ }
}

$('camera-light').onclick = async () => {
  const light = $('camera-light');
  light.disabled = true;
  message('light-status', 'Changing camera light…');
  try {
    const result = await api('/api/camera/light', { method: 'PUT', body: { enabled: light.getAttribute('aria-pressed') !== 'true' } });
    showLight(result.enabled);
    message('light-status');
  } catch (error) { message('light-status', error.message); }
  finally { light.disabled = false; }
};

function renderAlarm() {
  $('open-alert').hidden = !activeAlarm;
  if (activeAlarm) {
    text('open-title', activeAlarm.title);
    text('open-message', activeAlarm.message);
  }
  syncAlarm();
}

function tone(hertz) {
  const note = audioContext.createOscillator();
  const volume = audioContext.createGain();
  const now = audioContext.currentTime;
  note.frequency.value = hertz;
  volume.gain.setValueAtTime(.2, now);
  volume.gain.exponentialRampToValueAtTime(.001, now + .3);
  note.connect(volume).connect(audioContext.destination);
  note.start(); note.stop(now + .32);
}

function syncAlarm() {
  const ring = activeAlarm && pageActive && !document.hidden && audioContext?.state === 'running';
  if (ring && !alarmTimer) {
    tone(880);
    alarmTimer = setInterval(() => tone(740), 1000);
  } else if (!ring && alarmTimer) {
    clearInterval(alarmTimer);
    alarmTimer = null;
  }
}

$('alarm-sound').onclick = async () => {
  const enable = $('alarm-sound').getAttribute('aria-pressed') !== 'true';
  try {
    if (enable) {
      audioContext ||= new (window.AudioContext || window.webkitAudioContext)();
      await audioContext.resume();
      if (audioContext.state !== 'running') throw new Error('Alarm audio is suspended.');
    } else if (audioContext) {
      await audioContext.close();
      audioContext = null;
    }
    $('alarm-sound').setAttribute('aria-pressed', String(enable));
    text('alarm-sound', enable ? 'Disable in-app alarm sound' : 'Enable in-app alarm sound');
    message('account-message', enable ? 'Alarm sound is on while ElderCam is open.' : 'Alarm sound is off.');
    syncAlarm();
  } catch { message('account-message', 'ElderCam could not enable audio on this device.'); }
};

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value) node.textContent = value;
  return node;
}

const bellIcon = '<svg aria-hidden="true"><use href="#bell"/></svg>';
const arrowIcon = '<svg class="arrow" aria-hidden="true"><use href="#arrow"/></svg>';

function renderFeed(container, rows, empty) {
  const content = rows.map(event => {
    const button = element('button');
    button.type = 'button';
    button.dataset.severity = event.severity;
    const icon = element('div', 'section-icon');
    icon.innerHTML = bellIcon;
    const copy = element('div');
    copy.append(element('strong', '', event.title), element('time', '', timestamp.format(event.ts * 1000)));
    button.append(icon, copy);
    button.insertAdjacentHTML('beforeend', arrowIcon);
    button.onclick = () => openEvent(event.id);
    return button;
  });
  $(container).replaceChildren(...(content.length ? content : [element('p', 'soft-panel', empty)]));
  $(container).setAttribute('aria-busy', 'false');
}

async function refreshRecent() {
  const identity = account;
  try {
    const rows = await api('/api/events?limit=4');
    if (account === identity) renderFeed('recent', rows, 'No activity recorded yet.');
  } catch { if (account === identity) renderFeed('recent', [], 'Activity is temporarily unavailable.'); }
}

async function loadHistory(append = false) {
  const id = ++historyRequest;
  const filter = $('filter').value;
  const query = new URLSearchParams({ limit: pageSize, offset: append ? historyRows.length : 0 });
  if (filter !== 'all') query.set(filter === 'critical' ? 'severity' : 'type', filter);
  $('more-events').disabled = true;
  $('history').setAttribute('aria-busy', 'true');
  try {
    const rows = await api(`/api/events?${query}`);
    if (id !== historyRequest) return;
    historyRows = append ? [...historyRows, ...rows] : rows;
    renderFeed('history', historyRows, 'No events match this view.');
    $('more-events').hidden = rows.length < pageSize;
  } catch {
    if (id !== historyRequest) return;
    renderFeed('history', [], 'Event history is temporarily unavailable.');
    $('more-events').hidden = true;
  } finally { if (id === historyRequest) $('more-events').disabled = false; }
}
$('filter').onchange = () => loadHistory();
$('more-events').onclick = () => loadHistory(true);
$('review-alert').onclick = () => { if (activeAlarm) openEvent(activeAlarm.id); };

function eventMedia(id, path) {
  const node = $(id);
  node.hidden = !path;
  if (path) node.src = `/media/${path.split('/').map(encodeURIComponent).join('/')}`;
  else node.removeAttribute('src');
  if (node instanceof HTMLVideoElement) node.load();
}

async function openEvent(id) {
  const request = ++dialogRequest;
  currentEvent = null;
  if (!$('event-dialog').open) $('event-dialog').showModal();
  text('event-title', 'Loading event…');
  text('event-time', '');
  text('event-message', '');
  message('event-feedback');
  eventMedia('event-image'); eventMedia('event-video');
  $('event-note').value = '';
  setEventBusy(true);
  try {
    const event = await api(`/api/events/${id}`);
    if (request !== dialogRequest) return;
    currentEvent = event;
    text('event-title', event.title);
    text('event-time', timestamp.format(event.ts * 1000));
    text('event-message', event.message);
    $('event-note').value = event.notes || '';
    eventMedia('event-image', event.snapshot);
    eventMedia('event-video', event.clip);
    $('acknowledge').hidden = $('false-alarm').hidden = event.status !== 'open';
    setEventBusy(false);
  } catch (error) { if (request === dialogRequest) message('event-feedback', error.message); }
}

function setEventBusy(busy) {
  for (const id of ['event-note', 'save-note', 'acknowledge', 'false-alarm']) $(id).disabled = busy;
}

function closeEvent() { if ($('event-dialog').open) $('event-dialog').close(); }
$('close-event').onclick = closeEvent;
$('event-dialog').onclose = () => {
  ++dialogRequest;
  currentEvent = null;
  eventMedia('event-image'); eventMedia('event-video');
};

async function updateEvent(action, body) {
  if (!currentEvent) return;
  const id = currentEvent.id;
  setEventBusy(true);
  try {
    const response = await api(`/api/events/${id}/${action}`, { method: 'POST', body });
    if (currentEvent?.id !== id) return;
    await openEvent(id);
    if (currentEvent?.id === id) message('event-feedback', response.message || 'Care note saved.');
    refreshRecent();
    if (tab === 'alerts') loadHistory();
  } catch (error) { if (currentEvent?.id === id) message('event-feedback', error.message); }
  finally { if (currentEvent?.id === id) setEventBusy(false); }
}
$('save-note').onclick = () => updateEvent('notes', { notes: $('event-note').value });
$('acknowledge').onclick = () => updateEvent('ack', { false_alarm: false });
$('false-alarm').onclick = () => updateEvent('ack', { false_alarm: true });

checkSession();
