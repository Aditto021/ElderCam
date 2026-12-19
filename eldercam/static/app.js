/* ElderCam dashboard. Plain JS, no build step. */
'use strict';

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const mobileDashboard = location.pathname === '/mobile/dashboard';
const signInPage = mobileDashboard ? '/mobile' : '/login';

const EVENT_TYPES = {
  fall: 'Fall', on_floor: 'Person on floor', help_gesture: 'Help gesture', inactivity: 'No movement',
  absence: 'Not seen', bed_exit: 'Left bed at night', door_night: 'Door at night', danger_zone: 'Danger area',
  camera_offline: 'Camera offline', camera_online: 'Camera online', recovered: 'Got up', visitor: 'Visitor',
  manual_test: 'Test alarm',
};
const POSTURE = {
  standing: { label: 'Standing', color: '--series-1' }, sitting: { label: 'Sitting', color: '--series-2' },
  lying: { label: 'Lying', color: '--series-3' }, unknown: { label: 'Detected', color: '--text-secondary' },
};
const SERIES = [
  { key: 'standing', label: 'Standing', color: '--series-1' },
  { key: 'sitting', label: 'Sitting', color: '--series-2' },
  { key: 'floor', label: 'Lying (not in bed)', color: '--series-3' },
  { key: 'in_bed', label: 'In bed', color: '--series-4' },
];
const SEV_ICON = { critical: '&#9888;', warning: '&#9888;', info: '&#8505;' };
const STATUS_LABEL = { open: 'Open', acknowledged: 'Handled', resolved: 'Resolved', false_alarm: 'False alarm' };

const state = { me: null, status: null, settings: null, tab: 'live', eventsOffset: 0, seenEvents: new Set() };

// ------------------------------------------------------------------ helpers
async function api(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const r = await fetch(url, opts);
  if (r.status === 401) { location.replace(signInPage); throw new Error('Signed out'); }
  const data = r.headers.get('content-type')?.includes('json') ? await r.json() : null;
  if (!r.ok) throw new Error(data?.detail || `Request failed (${r.status})`);
  return data;
}
function toast(msg, ms = 3500) {
  const t = document.createElement('div');
  t.className = 'toast';
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), ms);
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const fmtDateTime = (ts) => new Date(ts * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const fmtMinutes = (m) => m >= 60 ? `${Math.floor(m / 60)}h ${Math.round(m % 60)}m` : `${Math.round(m)}m`;
const isAdmin = () => state.me?.role === 'admin';
function setResult(el, ok, msg) { el.className = `result ${ok ? 'ok' : 'err'}`; el.textContent = msg; }

// ------------------------------------------------------------------ tabs & theme
function showTab(name) {
  if (name !== 'live') window.dispatchEvent(new Event('camera-audio-stop'));
  state.tab = name;
  $$('.tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === name)));
  $$('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== name; });
  if (name === 'events') loadEvents(true);
  if (name === 'reports') loadReports();
  if (name === 'zones') openZones();
  if (name === 'settings') loadSettings();
  syncVideo();
  history.replaceState(null, '', `#${name}`);
}
function initTheme() {
  const prefersDark = matchMedia('(prefers-color-scheme: dark)');
  const saved = localStorage.getItem('eldercam-theme');
  document.documentElement.dataset.theme = saved || (prefersDark.matches ? 'dark' : 'light');
  prefersDark.addEventListener('change', (event) => {
    if (!localStorage.getItem('eldercam-theme')) document.documentElement.dataset.theme = event.matches ? 'dark' : 'light';
  });
  $('#theme-btn').addEventListener('click', () => {
    const dark = document.documentElement.dataset.theme === 'dark';
    document.documentElement.dataset.theme = dark ? 'light' : 'dark';
    localStorage.setItem('eldercam-theme', document.documentElement.dataset.theme);
    if (state.tab === 'reports') loadReports();
  });
}

// ------------------------------------------------------------------ alarm sound & notifications
const alarm = { ctx: null, timer: null, on: false };
async function enableAlarms() {
  try {
    alarm.ctx ||= new (window.AudioContext || window.webkitAudioContext)();
    const resume = alarm.ctx.resume();
    if ('Notification' in window && Notification.permission === 'default') {
      Notification.requestPermission().catch(() => {});
    }
    await resume;
    if (alarm.ctx.state !== 'running') throw new Error('Alarm audio is suspended.');
    localStorage.setItem('eldercam-alarms', 'on');
    $('#sound-hint').hidden = true;
    if (alarm.on) beep(880);
  } catch {
    $('#sound-hint').hidden = false;
    toast('Alarm sound could not start. Tap Enable alarms to try again.');
  }
}
function beep(freq) {
  if (!alarm.ctx || alarm.ctx.state !== 'running') return;
  const o = alarm.ctx.createOscillator(), g = alarm.ctx.createGain();
  o.frequency.value = freq; o.type = 'square';
  g.gain.setValueAtTime(0.0001, alarm.ctx.currentTime);
  g.gain.exponentialRampToValueAtTime(0.25, alarm.ctx.currentTime + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0001, alarm.ctx.currentTime + 0.35);
  o.connect(g).connect(alarm.ctx.destination);
  o.start(); o.stop(alarm.ctx.currentTime + 0.4);
}
function setAlarm(active) {
  if (active === alarm.on) return;
  alarm.on = active;
  clearInterval(alarm.timer);
  if (active) {
    beep(880);
    let hi = false;
    alarm.timer = setInterval(() => { beep(hi ? 880 : 660); hi = !hi; }, 500);
  }
}
function notify(ev) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  try {
    const n = new Notification(`ElderCam: ${ev.title}`, { body: ev.message, tag: `ev-${ev.id}`, requireInteraction: ev.severity === 'critical', icon: '/static/icon.svg' });
    n.onclick = () => { window.focus(); openEvent(ev.id); };
  } catch (error) {
    console.debug('ElderCam notification unavailable', error);
  }
}

// ------------------------------------------------------------------ websockets
const wsUrl = (path) => `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${path}`;
let eventsWs = null, videoWs = null, videoTimer = 0, videoFps = null;

function connectEvents() {
  eventsWs = new WebSocket(wsUrl('/ws/events'));
  eventsWs.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.kind === 'status') renderStatus(msg.status);
    if (msg.kind === 'event') onEvent(msg.event);
    if (msg.kind === 'wifi_alarm_test') wifiAlarmTest(msg.id);
  };
  eventsWs.onclose = (e) => {
    if (e.code === 4401) { location.replace(signInPage); return; }
    setTimeout(connectEvents, 2000);
  };
}
function showLiveFrame(live) {
  const img = $('#live-img');
  if (!live) videoFps = null;
  if (img.hidden === !live) return;
  img.hidden = !live;
  $('.video-wrap').dataset.state = live ? 'live' : 'idle';
  $('#live-badge').hidden = !live;
  $('#snap-btn').disabled = !live;
  renderFollowTargets(live);
}
function syncVideo() {
  const want = state.tab === 'live' && !document.hidden;
  if (!want) {
    videoWs?.close();
    return;
  }
  if (videoWs) return;

  const ws = videoWs = new WebSocket(wsUrl('/ws/video?mode=pull'));
  const img = $('#live-img');
  const requestFrame = () => { if (ws.readyState === WebSocket.OPEN) ws.send('next'); };
  let frameUrl;
  let frames = 0, windowStart = 0;
  ws.onopen = requestFrame;
  ws.onmessage = async ({ data }) => {
    if (ws.readyState !== WebSocket.OPEN) return;
    if (data.size) {
      const url = URL.createObjectURL(data);
      img.src = url;
      try {
        await img.decode();
        if (ws.readyState !== WebSocket.OPEN) return;
        if (frameUrl) URL.revokeObjectURL(frameUrl);
        frameUrl = url;
        const now = performance.now();
        if (img.hidden) {
          frames = 0;
          windowStart = now;
        } else {
          frames += 1;
        }
        if (now - windowStart >= 2000) {
          videoFps = (frames * 1000 / (now - windowStart)).toFixed(1);
          frames = 0;
          windowStart = now;
        }
        showLiveFrame(true);
        clearTimeout(videoTimer);
        videoTimer = setTimeout(() => showLiveFrame(false), 2500);
      } catch {
        showLiveFrame(false);
      } finally {
        if (url !== frameUrl) URL.revokeObjectURL(url);
      }
    }
    requestFrame();
  };
  ws.onclose = () => {
    videoWs = null;
    clearTimeout(videoTimer);
    showLiveFrame(false);
    img.removeAttribute('src');
    if (frameUrl) URL.revokeObjectURL(frameUrl);
    setTimeout(syncVideo, 500);
  };
}

// ------------------------------------------------------------------ status rendering
function pill(id, cls, text, title = '') {
  const p = $(id);
  p.querySelector('.dot').className = `dot ${cls}`;
  p.querySelector('span:last-child').textContent = text;
  p.title = title;
}
function renderStatus(s) {
  state.status = s;
  const cam = s.camera || {};
  pill('#pill-camera', cam.connected ? 'good' : 'critical', cam.connected ? 'Camera online' : 'Camera offline', cam.error || cam.source || '');
  const aiLabel = s.ai.loaded ? (cam.connected ? `YOLO ${s.ai.fps} fps` : 'YOLO ready') : (s.ai.error ? 'YOLO error' : 'YOLO loading');
  pill('#pill-ai', s.ai.loaded ? 'good' : (s.ai.error ? 'critical' : 'warning'), aiLabel,
    s.ai.error || (s.ai.device ? `Running on ${s.ai.device}` : ''));
  $('#pill-remote').hidden = !(s.remote && s.remote.running && s.remote.url);
  if (s.remote?.url) $('#pill-remote').title = s.remote.url;

  $('#camera-name').textContent = cam.name || 'Live view';
  const sourceLabel = {rtsp: 'RTSP', webcam: 'USB webcam', file: 'Video file'}[cam.active_source];
  const liveRate = videoFps === null ? '' : `${videoFps} playback fps`;
  $('#live-meta').textContent = cam.connected ? [sourceLabel, (cam.live_resolution ?? cam.resolution)?.join('×'), `${cam.fps} camera fps`, liveRate].filter(Boolean).join(' · ') : '';
  const live = !$('#live-img').hidden;
  const sourceMode = cam.mode ?? state.settings?.camera?.source;
  const audioControls = $('#camera-audio');
  if (audioControls) {
    const audioAvailable = cam.connected && (cam.active_source === 'rtsp' || (!cam.active_source && sourceMode === 'rtsp'));
    if (!audioAvailable && !audioControls.hidden) window.dispatchEvent(new Event('camera-audio-stop'));
    audioControls.hidden = !audioAvailable;
  }
  const resolution = $('#camera-resolution');
  if (resolution) {
    $('#camera-resolution-control').hidden = !['rtsp', 'auto'].includes(sourceMode) || !!state.settings?.camera?.rtsp_url;
    const subtype = cam.subtype ?? state.settings?.camera?.subtype ?? 0;
    if (!resolution.disabled) resolution.value = String(subtype);
    if (cam.connected && (cam.active_source === 'rtsp' || sourceMode === 'rtsp') && cam.resolution?.[0]) {
      const size = cam.resolution.join(' × ');
      const option = resolution.querySelector(`option[value="${Number(subtype)}"]`);
      if (option) option.textContent = `${subtype === 0 ? 'Main stream' : 'Substream'} · ${size}`;
    }
  }
  const needsLogin = !cam.connected && ['rtsp', 'auto'].includes(sourceMode) &&
    /password not set|username and password|could not open the video stream/i.test(cam.error || '');
  const setup = $('#cam-setup');
  if (setup) {
    setup.hidden = !needsLogin;
    const found = cam.search?.found?.find(camera => camera.ip === cam.host);
    const name = found?.model || 'Wi-Fi camera';
    $('#cs-found').textContent = `Enter the device password for ${name} at ${cam.host}. For Dahua, use the password set when you added the camera in DMSS.`;
  }
  $('#video-title').textContent = cam.error ? 'Camera offline' : 'Waiting for video';
  $('#video-msg').textContent = cam.connected ? 'Waiting for the next frame…' : cam.error || 'Connecting to the camera…';
  if (document.activeElement !== $('#privacy')) $('#privacy').value = s.privacy_mode;
  const follow = $('#follow');
  if (follow && !follow.dataset.saving) {
    follow.checked = !!s.ptz.follow;
    follow.disabled = !s.ptz.connected;
  }

  // People in the room.
  const people = s.people || [];
  $('#people-count').textContent = people.length === 1 ? '1 person' : `${people.length} people`;
  $('#people').innerHTML = people.length ? people.map(p => {
    const info = POSTURE[p.posture] || POSTURE.unknown;
    const where = p.zones.length ? ` · ${esc(p.zones.join(', '))}` : '';
    const status = p.alert ? '<span class="sev critical">&#9888; On the floor</span>' : (p.hands_up ? '<span class="sev warning">&#9888; Hands up</span>' : '');
    return `<div class="person"><span class="posture-swatch" style="background:var(${info.color})"></span>
      <div style="flex:1"><strong>Person ${p.id}: ${info.label}</strong> ${status}
      <div class="meta">for ${fmtMinutes(p.since / 60)}${where} · ${p.movement > 0.015 ? 'moving' : 'still'}</div></div></div>`;
  }).join('') : (s.person_down
    ? '<div class="person"><span class="posture-swatch" style="background:var(--critical)"></span><div><strong>Person may be on the floor</strong> <span class="sev critical">&#9888; Fall alert</span><div class="meta">Not clearly visible to the camera: please check the live view or go and check.</div></div></div>'
    : `<p class="muted small" style="margin:0">${cam.connected ? 'Nobody in view.' : 'No video.'}</p>`);

  // Pan / tilt.
  const ptz = s.ptz;
  const target = ptz.selected_track;
  const targetVisible = people.some(person => person.id === target);
  $('#ptz-status').textContent = ptz.connected
    ? (target != null && ptz.follow ? (targetVisible ? `Following person ${target}` : `Person ${target} is out of view`) : (ptz.info?.model || 'Connected'))
    : (ptz.error ? 'Unavailable' : 'Not connected');
  const clearTarget = $('#clear-follow');
  if (clearTarget) clearTarget.hidden = target == null;
  $('#ptz-status').title = ptz.error || '';
  const ptzHelp = $('#ptz-help');
  ptzHelp.hidden = !ptz.error;
  ptzHelp.textContent = ptz.error || '';
  const deviceButton = $('#device-options-btn');
  if (deviceButton) deviceButton.hidden = ptz.info?.transport !== 'Dahua local control';
  const wide = $('#ptz-wide');
  if (wide) wide.hidden = ptz.info?.transport !== 'Dahua local control';
  $$('#ptz-card .btn:not(#device-options-btn)').forEach(b => { b.disabled = !ptz.connected; });
  const presetsHtml = (ptz.presets || []).map(p => `<button class="btn small" data-preset="${esc(p.token)}">${esc(p.name)}</button>`).join('');
  if ($('#presets').dataset.html !== presetsHtml) { $('#presets').innerHTML = presetsHtml; $('#presets').dataset.html = presetsHtml; }

  renderFollowTargets(live);
  renderAlerts(s);
}

function renderFollowTargets(live = !$('#live-img').hidden) {
  const layer = $('#follow-targets');
  const camera = state.status?.camera;
  const [width, height] = camera?.resolution || [];
  if (!layer) return;
  layer.hidden = !live || !width || !height;
  if (layer.hidden) return;
  const viewer = $('.video-wrap');
  const scale = Math.min(viewer.clientWidth / width, viewer.clientHeight / height);
  layer.style.width = `${width * scale}px`;
  layer.style.height = `${height * scale}px`;
  const selections = (state.status.people || []).filter(person => Array.isArray(person.box));
  const existing = new Map([...layer.children].map(button => [Number(button.dataset.track), button]));
  for (const person of selections) {
    const action = existing.get(person.id) || document.createElement('button');
    if (!action.parentElement) {
      action.type = 'button';
      action.className = 'follow-target';
      action.dataset.track = String(person.id);
      action.setAttribute('aria-label', `Follow person ${person.id}`);
      const label = document.createElement('span');
      label.textContent = `Follow person ${person.id}`;
      action.append(label);
      layer.append(action);
    }
    existing.delete(person.id);
    const [x1, y1, x2, y2] = person.box;
    action.style.left = `${Math.max(0, x1) * scale}px`;
    action.style.top = `${Math.max(0, y1) * scale}px`;
    action.style.width = `${(Math.min(width, x2) - Math.max(0, x1)) * scale}px`;
    action.style.height = `${(Math.min(height, y2) - Math.max(0, y1)) * scale}px`;
    const selected = state.status.ptz.selected_track === person.id;
    action.setAttribute('aria-pressed', String(selected));
    action.firstChild.textContent = `${selected ? 'Selected person' : 'Follow person'} ${person.id}`;
  }
  for (const button of existing.values()) button.remove();
}

function renderAlerts(s) {
  const open = s.open_alerts || [];
  const banner = $('#alert-banner');
  banner.hidden = !open.length;
  setAlarm(open.length > 0);
  if (!open.length) { banner.innerHTML = ''; return; }
  const esc_ = Object.fromEntries((s.escalations || []).map(e => [e.event_id, e]));
  const callOn = s.channels?.call;
  banner.innerHTML = open.map(ev => {
    const e = esc_[ev.id];
    let countdown = '';
    if (e && callOn) countdown = ` · Calling in ${Math.floor(e.seconds_left / 60)}:${String(e.seconds_left % 60).padStart(2, '0')}`;
    else if (ev.escalated) countdown = ' · Phone call made';
    return `<div class="alert-item"><strong>&#9888; ${esc(ev.title)}</strong>
      <span class="alert-msg" title="${esc(ev.message)}">${fmtTime(ev.ts)}${countdown} · ${esc(ev.message)}</span>
      <button class="btn small" data-ack="${ev.id}">I'm handling it</button>
      <button class="btn small ghost" data-false="${ev.id}">False alarm</button>
      <button class="btn small ghost" data-open="${ev.id}">View</button></div>`;
  }).join('');
}

function onEvent(ev) {
  const isNew = !state.seenEvents.has(ev.id);
  state.seenEvents.add(ev.id);
  if (isNew && ev.status === 'open' && ev.severity !== 'info') {
    if (ev.severity === 'critical') setAlarm(true);
    if (ev.severity === 'warning') { beep(740); setTimeout(() => beep(740), 400); }
    notify(ev);
  }
  loadRecent();
  if (state.tab === 'events') loadEvents(true);
  if ($('#event-modal').open && $('#event-modal').dataset.id == ev.id) fillModal(ev);
}

let wifiTestTimer = null;
function wifiAlarmTest(id) {
  toast('Wi-Fi fall alarm test received.', 6000);
  notify({ id: `wifi-test-${id}`, title: 'Wi-Fi fall alarm test', message: 'This phone received the ElderCam test.', severity: 'warning' });
  clearInterval(wifiTestTimer);
  if (alarm.ctx?.state !== 'running' || alarm.on) return;
  beep(880);
  let beats = 0;
  wifiTestTimer = setInterval(() => {
    if (alarm.on || ++beats >= 10) { clearInterval(wifiTestTimer); return; }
    beep(beats % 2 ? 660 : 880);
  }, 500);
}

// ------------------------------------------------------------------ live tab
function eventRow(ev, compact = false) {
  const img = ev.snapshot ? `<img loading="lazy" src="/media/${esc(ev.snapshot)}" alt="">` : '<div class="noimg"></div>';
  return `<div class="event ${compact ? 'compact' : ''}" data-open="${ev.id}" tabindex="0" role="button">
    ${compact ? '' : img}
    <div><div class="title"><span class="sev ${ev.severity}">${SEV_ICON[ev.severity]} ${esc(EVENT_TYPES[ev.type] || ev.type)}</span>${esc(ev.title)}</div>
    <div class="when">${fmtDateTime(ev.ts)}${compact ? '' : ' · ' + esc(ev.message)}</div></div>
    <span class="status-tag">${STATUS_LABEL[ev.status] || ''}${ev.clip ? ' · &#9654; clip' : ''}</span></div>`;
}
async function loadRecent() {
  const events = await api('GET', '/api/events?limit=6');
  events.forEach(e => state.seenEvents.add(e.id));
  $('#recent-events').innerHTML = events.length ? events.map(e => eventRow(e, true)).join('') : '<p class="muted small" style="margin:0">No events yet.</p>';
}
async function loadToday() {
  const r = await api('GET', `/api/report?day=${today()}`);
  const m = r.minutes;
  $('#today-tiles').innerHTML = [
    ['Falls / on floor', r.falls, ''], ['Alerts', r.alerts, ''],
    ['Active (standing)', fmtMinutes(m.standing), ''], ['In bed', fmtMinutes(m.in_bed), ''],
  ].map(([l, v]) => `<div class="tile"><div class="label">${l}</div><div class="value">${v}</div></div>`).join('');
}
function initLive() {
  async function chooseTarget(trackId) {
    try {
      await api('POST', '/api/ptz/follow-target', { track_id: trackId });
      toast(trackId == null ? 'Follow target cleared.' : state.status?.ptz?.connected
        ? `Following person ${trackId}.` : `Person ${trackId} selected. Pan and tilt are unavailable.`);
    } catch (err) { toast(err.message); }
  }
  $('#follow-targets')?.addEventListener('click', event => {
    const button = event.target.closest('[data-track]');
    if (button) chooseTarget(Number(button.dataset.track));
  });
  $('#clear-follow')?.addEventListener('click', () => chooseTarget(null));
  new ResizeObserver(() => renderFollowTargets()).observe($('.video-wrap'));
  $('#wifi-alarm')?.addEventListener('click', async () => {
    try { await api('POST', '/api/wifi-alarm-test'); }
    catch (err) { toast(err.message); }
  });
  $('#privacy').addEventListener('change', async (e) => {
    await api('PUT', '/api/settings', { privacy: { live_mode: e.target.value } }).catch(err => toast(err.message));
  });
  $('#follow')?.addEventListener('change', async (e) => {
    const input = e.currentTarget;
    const follow = input.checked;
    input.dataset.saving = 'true';
    input.disabled = true;
    try { state.settings = await api('PUT', '/api/settings', { ptz: { follow } }); }
    catch (err) { input.checked = !follow; toast(err.message); }
    finally { delete input.dataset.saving; input.disabled = !state.status?.ptz?.connected; }
  });
  $('#camera-resolution')?.addEventListener('change', async (e) => {
    const input = e.currentTarget;
    const subtype = Number(input.value);
    input.disabled = true;
    try { state.settings = await api('PUT', '/api/settings', { camera: { subtype } }); }
    catch (err) { toast(err.message); }
    finally {
      input.value = String(state.settings?.camera?.subtype ?? state.status?.camera?.subtype ?? 0);
      input.disabled = false;
    }
  });
  $('#snap-btn').addEventListener('click', () => {
    const a = document.createElement('a');
    a.href = $('#live-img').src; a.download = `eldercam-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.jpg`; a.click();
  });
  $('#full-btn').addEventListener('click', () => $('.video-wrap').requestFullscreen?.());
  $('#cam-setup')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const res = $('#cs-result'), btn = $('#cs-btn'), password = $('#cs-pass').value;
    btn.disabled = true;
    res.className = 'result'; res.textContent = 'Checking with the camera… (up to 15 seconds)';
    try {
      const r = await api('POST', '/api/camera/test', { source: 'rtsp', password });
      if (!r.ok) { setResult(res, false, r.error); return; }
      state.settings = await api('PUT', '/api/settings', { camera: { password } });
      $('#cs-pass').value = '';
      setResult(res, true, `Connected (${r.resolution.join('×')}). Live video is starting…`);
    } catch (err) { setResult(res, false, err.message); }
    finally { btn.disabled = false; }
  });
  $('#test-alarm')?.addEventListener('click', async () => {
    try { await api('POST', '/api/test-alarm'); toast('Test alarm sent. Press "I\'m handling it" in the red banner to stop it.'); }
    catch (e) { toast(e.message); }
  });
  let activeMove = null;
  const release = () => { if (activeMove) activeMove.held = false; };
  const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms));
  const move = async (pan, tilt, held) => {
    if (activeMove) return;
    const press = { held };
    activeMove = press;
    const speed = state.settings?.ptz?.speed ?? 0.5;
    let started = false;
    try {
      do {
        await api('POST', '/api/ptz/move', { pan: pan * speed, tilt: tilt * speed });
        started = true;
        // Give a quick tap enough time to nudge the camera before stopping.
        await delay(press.held ? 300 : 150);
      } while (press.held);
    } catch (err) {
      toast(err.message);
    } finally {
      if (started) await api('POST', '/api/ptz/stop').catch(err => toast(err.message));
      activeMove = null;
    }
  };
  $$('[data-ptz]').forEach(b => {
    const [pan, tilt] = b.dataset.ptz.split(',').map(Number);
    b.addEventListener('pointerdown', e => {
      if (e.button !== 0 || activeMove) return;
      b.setPointerCapture(e.pointerId);
      move(pan, tilt, true);
    });
    b.addEventListener('lostpointercapture', release);
    b.addEventListener('pointerup', release);
    b.addEventListener('pointercancel', release);
    b.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      e.preventDefault();
      if (!e.repeat) move(pan, tilt, true);
    });
    b.addEventListener('keyup', release);
    b.addEventListener('blur', release);
    b.addEventListener('click', e => { if (e.detail === 0) move(pan, tilt, false); });
  });
  window.addEventListener('blur', release);
  $('#ptz-home').addEventListener('click', () => api('POST', '/api/ptz/home').catch(err => toast(err.message)));
  $('#ptz-wide')?.addEventListener('click', async () => {
    try { await api('POST', '/api/ptz/wide'); toast('Widest camera view requested.'); }
    catch (err) { toast(err.message); }
  });
  $('#presets').addEventListener('click', (e) => {
    const t = e.target.closest('[data-preset]');
    if (t) api('POST', `/api/ptz/preset/${encodeURIComponent(t.dataset.preset)}`).catch(err => toast(err.message));
  });
  $('#preset-save').addEventListener('click', async () => {
    try { await api('POST', '/api/ptz/presets', { name: $('#preset-name').value || 'Preset' }); toast('Position saved'); $('#preset-name').value = ''; }
    catch (e) { toast(e.message); }
  });
}

function initDeviceControls() {
  const dialog = $('#device-options');
  const result = $('#device-options-status');
  const fields = $('#device-options-fields');
  const choices = [
    ['video_profile', 'Main stream resolution', [['720p', '720p'], ['1080p', '1080p'], ['3K', '3K (2880 × 1620)']]],
    ['frame_rate', 'Main stream frame rate', 'fps'],
    ['night_vision', 'Night vision', [['auto', 'Automatic'], ['day', 'Day'], ['night', 'Night']]],
    ['mic_volume', 'Camera microphone volume', 'number'],
    ['speaker_volume', 'Camera speaker volume', 'number'],
    ['privacy_shutter', 'Close the privacy shutter', 'switch'],
    ['mirror', 'Mirror image', 'switch'], ['flip', 'Flip image', 'switch'],
    ['motion_detection', 'Camera motion detection', 'switch'],
    ['human_detection', 'Camera person detection', 'switch'], ['pet_detection', 'Camera pet detection', 'switch'],
    ['camera_tracking', 'Camera’s own automatic tracking', 'switch'],
    ['sound_detection', 'Camera sound detection', 'switch'],
    ['audio_denoise', 'Microphone noise reduction', 'switch'],
    ['stream_audio', 'Camera audio in streams', 'switch'], ['siren', 'Camera siren', 'switch'],
  ];

  function render(options) {
    const sizes = {720: '720p', 1080: '1080p', 1620: '3K'};
    if (options.encoder) options.video_profile = sizes[options.encoder.Height] || '';
    const encoder = options.encoder;
    const storage = options.storage?.present ? `microSD ${options.storage.used_percent}% used`
      : options.storage ? 'No microSD detected' : '';
    result.textContent = [encoder && `${encoder.Width} × ${encoder.Height} · ${encoder.FPS} fps`, storage].filter(Boolean).join(' · ');
    fields.innerHTML = choices.filter(([key]) => key in options).map(([key, label, type]) => {
      const current = options[key], id = `device-${key}`;
      if (type === 'switch') return `<div class="device-field"><label class="check"><input type="checkbox" id="${id}" data-device="${key}" ${current ? 'checked' : ''}>${label}</label></div>`;
      const input = type === 'number' || type === 'fps'
        ? `<input type="number" min="${type === 'fps' ? 1 : 0}" max="${type === 'fps' ? 30 : 100}" step="1" id="${id}" data-device="${key}" value="${esc(current)}">`
        : `<select id="${id}" data-device="${key}">${current === '' ? '<option value="" disabled selected>Current native mode</option>' : ''}${type.map(([value, text]) => `<option value="${value}" ${current === value ? 'selected' : ''}>${text}</option>`).join('')}</select>`;
      return `<div class="device-field"><label for="${id}">${label}</label>${input}</div>`;
    }).join('');
  }

  async function load() {
    result.textContent = 'Reading settings from the camera…';
    const response = await api('GET', '/api/camera/device-options');
    render(response.result);
  }

  $('#device-options-btn').addEventListener('click', async () => {
    fields.replaceChildren();
    dialog.showModal();
    try { await load(); }
    catch (err) { result.textContent = err.message; }
  });
  $('#device-options-close').addEventListener('click', () => dialog.close());
  fields.addEventListener('change', async event => {
    const input = event.target.closest('[data-device]');
    if (!input || !input.reportValidity()) return;
    const value = input.type === 'checkbox' ? input.checked : input.type === 'number' ? input.valueAsNumber : input.value;
    input.disabled = true;
    try {
      await api('PUT', '/api/camera/device-options', { name: input.dataset.device, value });
      await load();
    } catch (err) {
      await load().catch(() => {});
      result.textContent = err.message;
    } finally {
      input.disabled = false;
    }
  });
}

// ------------------------------------------------------------------ events tab & modal
async function loadEvents(reset) {
  if (reset) state.eventsOffset = 0;
  const q = new URLSearchParams({ limit: 30, offset: state.eventsOffset });
  if ($('#f-day').value) q.set('day', $('#f-day').value);
  if ($('#f-sev').value) q.set('severity', $('#f-sev').value);
  if ($('#f-type').value) q.set('type', $('#f-type').value);
  if ($('#f-status').value) q.set('status', $('#f-status').value);
  const events = await api('GET', `/api/events?${q}`);
  const html = events.map(e => eventRow(e)).join('');
  if (reset) $('#event-list').innerHTML = html || '<p class="muted">No events match.</p>';
  else $('#event-list').insertAdjacentHTML('beforeend', html);
  state.eventsOffset += events.length;
  $('#more-events').hidden = events.length < 30;
}
function initEvents() {
  $('#f-type').insertAdjacentHTML('beforeend', Object.entries(EVENT_TYPES).map(([k, v]) => `<option value="${k}">${v}</option>`).join(''));
  ['#f-day', '#f-sev', '#f-type', '#f-status'].forEach(s => $(s).addEventListener('change', () => loadEvents(true)));
  $('#f-clear').addEventListener('click', () => { ['#f-day', '#f-sev', '#f-type', '#f-status'].forEach(s => { $(s).value = ''; }); loadEvents(true); });
  $('#more-events').addEventListener('click', () => loadEvents(false));
  document.addEventListener('click', (e) => {
    const ack = e.target.closest('[data-ack]'), fa = e.target.closest('[data-false]'), open = e.target.closest('[data-open]');
    if (ack) acknowledge(+ack.dataset.ack, false);
    else if (fa) acknowledge(+fa.dataset.false, true);
    else if (open) openEvent(+open.dataset.open);
    const goto = e.target.closest('[data-goto]');
    if (goto) { e.preventDefault(); showTab(goto.dataset.goto); }
  });
  document.addEventListener('keydown', (e) => {
    const open = e.target.closest?.('.event[data-open]');
    if (open && e.key === 'Enter') openEvent(+open.dataset.open);
  });
  $('#m-close').addEventListener('click', () => $('#event-modal').close());
  $('#event-modal').addEventListener('close', () => { $('#m-media').innerHTML = ''; });
  $('#m-ack').addEventListener('click', () => acknowledge(+$('#event-modal').dataset.id, false));
  $('#m-false').addEventListener('click', () => acknowledge(+$('#event-modal').dataset.id, true));
  $('#m-save-notes').addEventListener('click', async () => {
    await api('POST', `/api/events/${$('#event-modal').dataset.id}/notes`, { notes: $('#m-notes').value });
    toast('Notes saved');
  });
}
async function acknowledge(id, falseAlarm) {
  try {
    const r = await api('POST', `/api/events/${id}/ack`, { false_alarm: falseAlarm });
    toast(r.message);
    if ($('#event-modal').open) fillModal(await api('GET', `/api/events/${id}`));
  } catch (e) { toast(e.message); }
}
async function openEvent(id) {
  const ev = await api('GET', `/api/events/${id}`);
  const m = $('#event-modal');
  m.dataset.id = id;
  fillModal(ev);
  if (!m.open) m.showModal();
}
function fillModal(ev) {
  $('#m-title').textContent = ev.title;
  $('#m-message').textContent = ev.message;
  const handled = ev.handled_by ? ` · ${STATUS_LABEL[ev.status]} by ${ev.handled_by} at ${fmtTime(ev.handled_ts)}` : ` · ${STATUS_LABEL[ev.status]}`;
  $('#m-meta').textContent = `${fmtDateTime(ev.ts)} · ${EVENT_TYPES[ev.type] || ev.type} · ${ev.severity}${handled}${ev.escalated ? ` · ${ev.escalated} call(s) made` : ''}`;
  const media = $('#m-media');
  const want = ev.clip ? `clip:${ev.clip}` : `snap:${ev.snapshot}`;
  if (media.dataset.src !== want) {
    media.dataset.src = want;
    media.innerHTML = ev.clip
      ? `<video src="/media/${esc(ev.clip)}" controls autoplay muted playsinline poster="${ev.snapshot ? '/media/' + esc(ev.snapshot) : ''}"></video>`
      : (ev.snapshot ? `<img src="/media/${esc(ev.snapshot)}" alt="Event snapshot">${ev.severity !== 'info' && ev.ts > Date.now() / 1000 - 30 ? '<p class="small muted">Video clip is being saved…</p>' : ''}` : '');
  }
  if (document.activeElement !== $('#m-notes')) $('#m-notes').value = ev.notes || '';
  $('#m-ack').hidden = $('#m-false').hidden = ev.status !== 'open';
  $('#m-download').hidden = !ev.clip;
  if (ev.clip) $('#m-download').href = `/media/${ev.clip}`;
}

// ------------------------------------------------------------------ reports
async function loadReports() {
  const day = $('#r-day').value || today();
  $('#r-day').value = day;
  const [r, week] = await Promise.all([api('GET', `/api/report?day=${day}`), api('GET', '/api/report/range?days=7')]);
  const m = r.minutes;
  $('#report-tiles').innerHTML = [
    ['Monitored', fmtMinutes(m.seconds)], ['Person in view', fmtMinutes(m.present)],
    ['Standing / walking', fmtMinutes(m.standing)], ['Sitting', fmtMinutes(m.sitting)],
    ['In bed', fmtMinutes(m.in_bed)], ['Lying outside bed', fmtMinutes(r.lying_outside_bed)],
    ['Falls / on floor', r.falls], ['Alerts', r.alerts],
    ['First activity', r.first_active || '–'], ['Last activity', r.last_active || '–'],
  ].map(([l, v]) => `<div class="tile"><div class="label">${l}</div><div class="value">${v}</div></div>`).join('');

  const hourRows = r.hours.map(h => ({
    label: `${String(h.hour).padStart(2, '0')}:00–${String(h.hour + 1).padStart(2, '0')}:00`, short: String(h.hour),
    values: { standing: h.standing, sitting: h.sitting, floor: Math.max(h.lying - h.in_bed, 0), in_bed: h.in_bed },
  }));
  Charts.legend($('#hour-legend'), SERIES);
  Charts.stackedBars($('#hour-chart'), hourRows, SERIES, { unit: 'min', minMax: 10, labelEvery: 2, label: 'Minutes in view per hour by posture' });
  Charts.table($('#hour-table'), hourRows, SERIES, 'Hour', 'minutes');

  const weekRows = week.map(d => ({
    label: new Date(d.date + 'T12:00').toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'short' }),
    short: new Date(d.date + 'T12:00').toLocaleDateString([], { weekday: 'short' }),
    values: { standing: d.minutes.standing / 60, sitting: d.minutes.sitting / 60,
      floor: d.lying_outside_bed / 60, in_bed: d.minutes.in_bed / 60 },
  }));
  Charts.legend($('#week-legend'), SERIES);
  Charts.stackedBars($('#week-chart'), weekRows, SERIES, { unit: 'h', minMax: 1, format: v => v.toFixed(1), label: 'Hours in view per day by posture' });
  Charts.table($('#week-table'), weekRows, SERIES, 'Day', 'hours', v => v.toFixed(1));
}

// ------------------------------------------------------------------ zones
const zones = { list: [], points: [], ready: false };
async function openZones() {
  if (!state.settings) state.settings = await api('GET', '/api/settings');
  zones.list = structuredClone(state.settings.zones || []);
  zones.points = [];
  refreshZoneImage();
  renderZoneList();
}
function refreshZoneImage() {
  const img = $('#z-img');
  img.onload = drawZones;
  img.onerror = () => { $('#z-result').textContent = 'No camera picture yet. Connect the camera first.'; };
  img.src = `/api/snapshot.jpg?raw=1&t=${Date.now()}`;
}
const ZONE_COLORS = { bed: '#3b82f6', sofa: '#8b5cf6', door: '#f59e0b', danger: '#ef4444' };
function drawZones() {
  const img = $('#z-img'), c = $('#z-canvas');
  const dpr = window.devicePixelRatio || 1;
  c.width = img.clientWidth * dpr; c.height = img.clientHeight * dpr;
  const ctx = c.getContext('2d');
  ctx.scale(dpr, dpr);
  const W = img.clientWidth, H = img.clientHeight;
  const poly = (pts, color, closed, label) => {
    if (!pts.length) return;
    ctx.beginPath();
    pts.forEach(([x, y], i) => (i ? ctx.lineTo(x * W, y * H) : ctx.moveTo(x * W, y * H)));
    if (closed) { ctx.closePath(); ctx.fillStyle = color + '40'; ctx.fill(); }
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
    pts.forEach(([x, y]) => { ctx.beginPath(); ctx.arc(x * W, y * H, 4, 0, 7); ctx.fillStyle = color; ctx.fill(); });
    if (label) {
      ctx.font = '600 13px system-ui'; ctx.fillStyle = '#fff'; ctx.strokeStyle = '#000'; ctx.lineWidth = 3;
      ctx.strokeText(label, pts[0][0] * W + 6, pts[0][1] * H + 16); ctx.fillText(label, pts[0][0] * W + 6, pts[0][1] * H + 16);
    }
  };
  zones.list.forEach(z => poly(z.points, ZONE_COLORS[z.type] || '#999', true, z.name + (z.enabled === false ? ' (off)' : '')));
  poly(zones.points, ZONE_COLORS[$('#z-type').value], false);
  $('#z-finish').disabled = zones.points.length < 3;
  $('#z-undo').disabled = !zones.points.length;
}
function renderZoneList() {
  $('#z-list').innerHTML = zones.list.length ? zones.list.map((z, i) => `
    <div class="zone-row">
      <span class="dot" style="background:${ZONE_COLORS[z.type]}"></span>
      <input type="text" value="${esc(z.name)}" data-zname="${i}" aria-label="Zone name">
      <select data-ztype="${i}" aria-label="Zone type">${['bed', 'sofa', 'door', 'danger'].map(t => `<option ${t === z.type ? 'selected' : ''}>${t}</option>`).join('')}</select>
      <label class="check small" style="margin:0"><input type="checkbox" data-zon="${i}" ${z.enabled !== false ? 'checked' : ''}>On</label>
      <button class="btn small ghost" data-zdel="${i}" aria-label="Delete zone">&#10005;</button>
    </div>`).join('') : '<p class="muted small">No zones yet. Draw a bed zone first: it prevents false alarms when the person lies down to rest.</p>';
  drawZones();
}
function initZones() {
  $('#z-canvas').addEventListener('click', (e) => {
    const r = e.target.getBoundingClientRect();
    zones.points.push([+((e.clientX - r.left) / r.width).toFixed(4), +((e.clientY - r.top) / r.height).toFixed(4)]);
    drawZones();
  });
  $('#z-type').addEventListener('change', () => { if (!$('#z-name').value || ['Bed', 'Sofa', 'Door', 'Danger area'].includes($('#z-name').value)) $('#z-name').value = { bed: 'Bed', sofa: 'Sofa', door: 'Door', danger: 'Danger area' }[$('#z-type').value]; drawZones(); });
  $('#z-undo').addEventListener('click', () => { zones.points.pop(); drawZones(); });
  $('#z-cancel').addEventListener('click', () => { zones.points = []; drawZones(); });
  $('#z-finish').addEventListener('click', () => {
    const type = $('#z-type').value;
    zones.list.push({ id: `z${Date.now()}`, name: $('#z-name').value || type, type, points: zones.points, enabled: true });
    zones.points = [];
    $('#z-result').textContent = 'Zone added. Press Save zones to start using it.';
    renderZoneList();
  });
  $('#z-list').addEventListener('input', (e) => {
    const t = e.target;
    if (t.dataset.zname) zones.list[t.dataset.zname].name = t.value;
    if (t.dataset.ztype) zones.list[t.dataset.ztype].type = t.value;
    if (t.dataset.zon) zones.list[t.dataset.zon].enabled = t.checked;
    drawZones();
  });
  $('#z-list').addEventListener('click', (e) => {
    const d = e.target.closest('[data-zdel]');
    if (d) { zones.list.splice(+d.dataset.zdel, 1); renderZoneList(); }
  });
  $('#z-save').addEventListener('click', async () => {
    try {
      state.settings = await api('PUT', '/api/settings', { zones: zones.list });
      setResult($('#z-result'), true, 'Zones saved and active.');
    } catch (e) { setResult($('#z-result'), false, e.message); }
  });
  $('#z-refresh').addEventListener('click', refreshZoneImage);
  window.addEventListener('resize', () => { if (state.tab === 'zones') drawZones(); });
}

// ------------------------------------------------------------------ settings
const SECTIONS = [
  { id: 'camera', title: 'Camera', desc: 'Use Wi-Fi / IP camera for a Dahua connected to your network. Choose USB with Wi-Fi fallback only if Windows recognizes the USB camera as a webcam. Keep the Wi-Fi camera on its own power adapter.', fields: [
    ['camera.name', 'Room name', 'text'],
    ['camera.source', 'Video source', 'select', [['rtsp', 'Wi-Fi / IP camera (RTSP)'], ['webcam', 'USB webcam'], ['auto', 'USB with Wi-Fi fallback'], ['file', 'Video file (testing)']]],
    ['camera.host', 'Camera IP address', 'text', 'Tip: reserve this address for the camera in your router so it never changes.'],
    ['camera.username', 'Username', 'text', 'Usually admin'],
    ['camera.password', 'Device password', 'password', 'The password set when the camera was added in DMSS (or after a reset).'],
    ['camera.subtype', 'Stream', 'select', [[0, 'Main stream (highest native resolution)'], [1, 'Substream (lower bandwidth)']]],
    ['camera.preview_height', 'Dashboard video resolution', 'select', [[0, 'Native stream'], [1080, 'Up to 1080p'], [720, 'Up to 720p']]],
    ['camera.rtsp_port', 'RTSP port', 'number'], ['camera.onvif_port', 'ONVIF port (pan/tilt)', 'number'],
    ['camera.onvif_username', 'ONVIF username (optional)', 'text', 'Uses the camera username when left blank.'],
    ['camera.onvif_password', 'ONVIF password (optional)', 'password', 'Enter the camera’s ONVIF account password if it differs from the video password.'],
    ['camera.rtsp_url', 'Custom RTSP address (optional)', 'text', 'Only for other camera brands. Leave empty for Dahua.'],
    ['camera.file', 'Video file path (testing)', 'text'], ['camera.webcam_index', 'Webcam index', 'number', 'Use the index of the intended webcam. On a laptop, index 0 may be the built-in camera.'],
  ], actions: [['Test video', 'cam-test'], ['Test pan and tilt login', 'ptz-test'], ['Find cameras on Wi-Fi', 'cam-find']] },
  { id: 'detection', title: 'AI detection', desc: 'YOLO26 pose model, converted for Intel hardware with OpenVINO.', fields: [
    ['detection.device', 'Run AI on', 'select', [['xpu', 'Intel graphics chip (fast)'], ['cpu', 'Processor (slower)']]],
    ['detection.imgsz', 'Model input size', 'select', [[320, '320: fastest'], [480, '480: balanced (recommended)'], [640, '640: most accurate, slowest']]],
    ['detection.conf', 'Detection confidence (0.1 to 0.9)', 'number', 'Lower finds people more easily (also lying people) but may add false detections.', 0.05],
    ['detection.max_fps', 'Max frames analysed per second', 'number'],
  ] },
  { id: 'fall', title: 'Fall detection', desc: 'A fall is a fast drop from standing to lying, outside a bed or sofa zone, that lasts. A person lying outside a rest zone for a long time also raises an alert.', fields: [
    ['fall.drop_ratio', 'Head drop (fraction of body height)', 'number', 'Default 0.30. Higher means fewer alerts, but some falls may be missed.', 0.05],
    ['fall.drop_window_s', 'Drop must happen within (s)', 'number', '', 0.5],
    ['fall.confirm_s', 'Stays down for (s) before alerting', 'number', '', 0.5],
    ['fall.floor_alert_s', '"Lying on floor" alert after (s)', 'number'],
    ['fall.recover_s', 'Counts as got up after upright for (s)', 'number'],
    ['help_gesture.enabled', 'Help gesture: both hands above head raises an emergency', 'checkbox'],
    ['help_gesture.hold_s', 'Hold hands up for (s)', 'number'],
  ] },
  { id: 'activity', title: 'Inactivity, absence & visitors', fields: [
    ['inactivity.enabled', 'Alert when there is no movement for a long time (outside bed)', 'checkbox'],
    ['inactivity.minutes', 'No movement for (minutes)', 'number'],
    ['inactivity.motion_threshold', 'Movement sensitivity', 'number', 'Lower means even small movements count as active.', 0.005],
    ['absence.enabled', 'Alert when nobody is seen in the room for a long time', 'checkbox'],
    ['absence.minutes', 'Not seen for (minutes)', 'number'],
    ['absence.start', 'Only between', 'time'], ['absence.end', 'and', 'time'],
    ['visitors.enabled', 'Log visitors (2 or more people)', 'checkbox'],
  ] },
  { id: 'night', title: 'Night rules', fields: [
    ['night.start', 'Night starts', 'time'], ['night.end', 'Night ends', 'time'],
    ['night.bed_exit_alert', 'Alert when the person gets out of bed at night', 'checkbox'],
    ['night.door_alert', 'Alert when the person is at a door zone at night', 'checkbox'],
  ] },
  { id: 'alerts', title: 'Alerts & escalation', desc: 'Critical alerts (fall, on floor, help gesture) go to every channel. If nobody presses "I\'m handling it" in time, ElderCam phones the carers.', fields: [
    ['alerts.escalation_s', 'Call if no response within (seconds)', 'number'],
    ['alerts.call_repeats', 'Number of calls if still no response', 'number'],
    ['alerts.cooldown_s', 'Minimum seconds between repeated warnings of the same kind', 'number'],
  ] },
  { id: 'telegram', title: 'Telegram', desc: '1) In Telegram, message @BotFather and send /newbot. 2) Paste the token here and save. 3) Every family member opens the bot and presses Start. 4) Press "Find chats" and add their IDs.', fields: [
    ['alerts.telegram.enabled', 'Send alerts to Telegram', 'checkbox'],
    ['alerts.telegram.bot_token', 'Bot token', 'password'],
    ['alerts.telegram.chat_ids', 'Chat IDs (comma separated)', 'list'],
  ], actions: [['Find chats', 'tg-find'], ['Send test', 'tg-test']] },
  { id: 'email', title: 'Email', desc: 'For Gmail: turn on 2-step verification, create an App Password (Google Account > Security > App passwords) and use it below.', fields: [
    ['alerts.email.enabled', 'Send alerts by email', 'checkbox'],
    ['alerts.email.smtp_host', 'SMTP server', 'text'], ['alerts.email.smtp_port', 'Port', 'number'],
    ['alerts.email.username', 'Username (email address)', 'text'], ['alerts.email.password', 'App password', 'password'],
    ['alerts.email.sender', 'From address (optional)', 'text'], ['alerts.email.recipients', 'Send to (comma separated)', 'list'],
  ], actions: [['Send test', 'em-test']] },
  { id: 'call', title: 'Emergency phone call', desc: 'CallMeBot (free): each carer sends /start to @CallMeBot_txtbot on Telegram once, then enters their @username here; they get a Telegram voice call. Twilio (paid, real phone call to any number): enter the account details.', fields: [
    ['alerts.call.enabled', 'Phone carers when nobody responds', 'checkbox'],
    ['alerts.call.provider', 'Provider', 'select', [['callmebot', 'CallMeBot (free Telegram voice call)'], ['twilio', 'Twilio (phone call, paid)']]],
    ['alerts.call.callmebot_users', 'Telegram usernames for CallMeBot (comma separated, e.g. @name)', 'list'],
    ['alerts.call.twilio_sid', 'Twilio Account SID', 'text'], ['alerts.call.twilio_token', 'Twilio Auth Token', 'password'],
    ['alerts.call.twilio_from', 'Twilio phone number', 'text'], ['alerts.call.twilio_to', 'Numbers to call (comma separated, +country code)', 'list'],
  ], actions: [['Test call', 'call-test']] },
  { id: 'recording', title: 'Recording & privacy', desc: 'Clips and pictures are stored only on this computer.', fields: [
    ['recording.clips', 'Save a video clip for each warning or emergency', 'checkbox'],
    ['recording.pre_s', 'Seconds before the event', 'number'], ['recording.post_s', 'Seconds after the event', 'number'],
    ['recording.retention_days', 'Delete pictures and clips after (days)', 'number'],
    ['ptz.speed', 'Pan/tilt speed (0.1 to 1)', 'number', '', 0.1],
  ] },
  { id: 'report', title: 'Daily report', fields: [
    ['report.daily_telegram', 'Send a daily activity summary to Telegram', 'checkbox'],
    ['report.time', 'Send at', 'time'],
  ] },
  { id: 'remote', title: 'Remote access (internet)', desc: 'Uses a Cloudflare Tunnel: secure HTTPS, no router changes. Without a token you get a free random address that is sent to Telegram each time it starts. For a permanent address such as app.eldercam.live, create a tunnel in the Cloudflare dashboard and paste its token.', fields: [
    ['remote.tunnel', 'Allow access from the internet', 'checkbox'],
    ['remote.tunnel_token', 'Cloudflare tunnel token (optional)', 'password'],
    ['remote.public_url', 'Permanent address (when using a token)', 'text', 'e.g. https://app.eldercam.live'],
  ], actions: [['Show status', 'remote-status']] },
];

function getPath(obj, path) { return path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj); }
function setPath(obj, path, val) {
  const parts = path.split('.');
  let o = obj;
  parts.slice(0, -1).forEach(k => { o = o[k] = o[k] || {}; });
  o[parts.at(-1)] = val;
}
function fieldHtml([path, label, type, opts, step]) {
  const id = `s-${path.replace(/\./g, '-')}`;
  const help = typeof opts === 'string' && opts ? `<div class="help">${esc(opts)}</div>` : '';
  if (type === 'checkbox') return `<div class="field" style="grid-column:1/-1"><label class="check"><input type="checkbox" id="${id}" data-path="${path}" data-type="checkbox">${esc(label)}</label>${help}</div>`;
  if (type === 'select') return `<div class="field"><label for="${id}">${esc(label)}</label><select id="${id}" data-path="${path}" data-type="select">${opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join('')}</select></div>`;
  const inputType = { password: 'password', number: 'number', time: 'time' }[type] || 'text';
  const stepAttr = type === 'number' ? ` step="${step || 1}"` : '';
  return `<div class="field"><label for="${id}">${esc(label)}</label><input id="${id}" type="${inputType}"${stepAttr} data-path="${path}" data-type="${type}" ${type === 'password' ? 'autocomplete="new-password"' : ''}>${help}</div>`;
}
function buildSettingsForm() {
  $('#settings-nav').innerHTML = SECTIONS.map(s => `<a href="#sec-${s.id}">${s.title}</a>`).join('') + '<a href="#sec-users">Accounts</a>';
  $('#settings-form').innerHTML = SECTIONS.map(s => `
    <div class="card settings-section" id="sec-${s.id}">
      <h2>${s.title}</h2>${s.desc ? `<p class="muted small">${esc(s.desc)}</p>` : '<p></p>'}
      <div class="grid-2">${s.fields.map(fieldHtml).join('')}</div>
      ${s.actions ? `<div class="row">${s.actions.map(([l, a]) => `<button type="button" class="btn" data-action="${a}">${l}</button>`).join('')}<span class="result" id="res-${s.id}"></span></div>` : ''}
    </div>`).join('') + `<div class="card save-bar"><span class="result" id="save-result"></span><button class="btn primary">Save settings</button></div>`;
  const host = $('#s-camera-host');
  host.setAttribute('list', 'camera-choices');
  const choices = document.createElement('datalist');
  choices.id = 'camera-choices';
  host.after(choices);
  $('#settings-nav').addEventListener('click', (e) => {
    const a = e.target.closest('a');
    if (a) { e.preventDefault(); document.querySelector(a.getAttribute('href')).scrollIntoView({ behavior: 'smooth' }); }
  });
  $('#settings-form').addEventListener('submit', saveSettings);
  $('#settings-form').addEventListener('click', onSettingsAction);
}
async function loadSettings() {
  state.settings = await api('GET', '/api/settings');
  $$('#settings-form [data-path]').forEach(inp => {
    const v = getPath(state.settings, inp.dataset.path);
    if (inp.dataset.type === 'checkbox') inp.checked = !!v;
    else if (inp.dataset.type === 'list') inp.value = (v || []).join(', ');
    else inp.value = v ?? '';
  });
  if (!state.me.google && !state.me.mobile) loadUsers();
}
function collectSettings() {
  const out = {};
  $$('#settings-form [data-path]').forEach(inp => {
    const orig = getPath(state.settings, inp.dataset.path);
    let v;
    if (inp.dataset.type === 'checkbox') v = inp.checked;
    else if (inp.dataset.type === 'list') v = inp.value.split(',').map(x => x.trim()).filter(Boolean);
    else if (inp.dataset.type === 'number' || typeof orig === 'number') v = inp.value === '' ? orig : Number(inp.value);
    else v = inp.value.trim();
    setPath(out, inp.dataset.path, v);
  });
  out.detection.model = `models/yolo26n-pose_${out.detection.imgsz}_openvino_model`;
  return out;
}
async function saveSettings(e) {
  e.preventDefault();
  try {
    state.settings = await api('PUT', '/api/settings', collectSettings());
    setResult($('#save-result'), true, `Saved at ${new Date().toLocaleTimeString()}`);
    loadSettings();
  } catch (err) { setResult($('#save-result'), false, err.message); }
}
async function onSettingsAction(e) {
  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  const section = btn.closest('.settings-section').id.replace('sec-', '');
  const res = $(`#res-${section}`);
  res.className = 'result'; res.textContent = 'Working…';
  btn.disabled = true;
  try {
    const a = btn.dataset.action;
    if (a === 'ptz-test') {
      const r = await api('POST', '/api/camera/ptz-test', collectSettings().camera);
      setResult(res, r.ok, r.ok ? `${r.transport} authenticated. Press Save settings to enable pan and tilt.` : r.error);
    } else if (a === 'cam-test') {
      const r = await api('POST', '/api/camera/test', collectSettings().camera);
      if (r.checks) {
        const details = [['webcam', 'USB'], ['rtsp', 'Wi-Fi']].map(([key, label]) => {
          const result = r.checks[key];
          return `${label} — ${result.ok ? result.resolution.join('×') : result.error}`;
        });
        setResult(res, r.ok, details.join(' · ') + (r.ok ? ' · Press Save settings to use both.' : ''));
      } else {
        setResult(res, r.ok, r.ok ? `Connected at ${r.resolution.join('×')}. Press Save settings to use it.` : r.error);
      }
    } else if (a === 'cam-find') {
      const list = await api('POST', '/api/camera/discover');
      const choices = $('#camera-choices');
      choices.replaceChildren(...list.map(camera => {
        const option = document.createElement('option');
        option.value = camera.ip;
        option.label = [camera.brand, camera.model].filter(Boolean).join(' ');
        return option;
      }));
      const match = list.find(c => c.model && c.model === state.settings?.camera?.model);
      if (match && !$('#s-camera-rtsp_url').value) $('#s-camera-host').value = match.ip;
      setResult(res, list.length > 0, match ? `Found ${match.model} at ${match.ip}. Test the connection to check for video.`
        : list.length ? `Found ${list.length} camera(s). Choose the camera IP address before testing.` : 'No ONVIF cameras answered on this Wi-Fi network.');
    } else if (a === 'tg-find') {
      const chats = await api('GET', '/api/telegram/pending');
      setResult(res, true, chats.length ? 'Found: ' + chats.map(c => `${c.name} = ${c.chat_id}`).join(' · ') + '. Add the IDs above and save.'
        : 'No new chats yet. Save the token first, open your bot in Telegram, press Start, then try again in a few seconds.');
    } else {
      const channel = { 'tg-test': 'telegram', 'em-test': 'email', 'call-test': 'call' }[a];
      if (channel) {
        await api('PUT', '/api/settings', collectSettings());
        const r = await api('POST', `/api/alerts/test/${channel}`);
        setResult(res, r.ok, r.ok ? 'Test sent. Check your phone.' : r.error);
      }
      if (a === 'remote-status') {
        const r = state.status?.remote || {};
        setResult(res, !r.error, !r.installed ? 'cloudflared is not installed yet (see README).'
          : r.running ? (r.url ? `Online at ${r.url}` : 'Starting…') : (r.error || 'Off'));
      }
    }
  } catch (err) { setResult(res, false, err.message); }
  btn.disabled = false;
}
async function loadUsers() {
  const users = await api('GET', '/api/users');
  $('#user-list').innerHTML = users.map(u => `<div class="zone-row"><strong style="flex:1">${esc(u.username)}</strong><span class="muted small">${u.role}</span>
    ${u.username === state.me.username ? '<span class="muted small">(you)</span>' : `<button class="btn small ghost" data-deluser="${esc(u.username)}">Remove</button>`}</div>`).join('');
}
function initUsers() {
  $('#nu-add').addEventListener('click', async () => {
    try {
      await api('POST', '/api/users', { username: $('#nu-name').value, password: $('#nu-pass').value, role: $('#nu-role').value });
      setResult($('#nu-result'), true, 'Account added');
      $('#nu-name').value = $('#nu-pass').value = '';
      loadUsers();
    } catch (e) { setResult($('#nu-result'), false, e.message); }
  });
  $('#user-list').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-deluser]');
    if (b && confirm(`Remove account ${b.dataset.deluser}?`)) {
      try { await api('DELETE', `/api/users/${encodeURIComponent(b.dataset.deluser)}`); loadUsers(); } catch (err) { toast(err.message); }
    }
  });
}

// ------------------------------------------------------------------ account
function initAccount() {
  $('#user-btn').textContent = state.me.username;
  $('#user-btn').addEventListener('click', () => { $('#acct-who').textContent = `Signed in as ${state.me.username} (${state.me.role}) · ElderCam ${state.me.version}`; $('#account-modal').showModal(); });
  $('#account-modal [data-close]').addEventListener('click', () => $('#account-modal').close());
  const googleSession = state.me.google
    ? import('/static/firebase-auth.js').then(module => module.maintainGoogleSession(state.me.username, state.me.role))
      .catch(error => { toast(error.message); })
    : null;
  $('#password-controls').hidden = state.me.google || state.me.mobile;
  $('#logout').addEventListener('click', async () => {
    const signOut = await googleSession;
    if (signOut) await signOut().catch(() => {});
    await api('POST', '/api/logout');
    location.replace(signInPage);
  });
  $('#pw-save').addEventListener('click', async () => {
    try { await api('POST', '/api/account/password', { current: $('#pw-cur').value, new: $('#pw-new').value }); setResult($('#pw-result'), true, 'Password changed'); }
    catch (e) { setResult($('#pw-result'), false, e.message); }
  });
}

// ------------------------------------------------------------------ start
async function main() {
  state.me = await api('GET', '/api/me');
  if (!isAdmin()) $$('.admin-only').forEach(e => e.remove());
  initTheme();
  initAccount();
  initLive();
  initEvents();
  if (isAdmin()) {
    initZones();
    buildSettingsForm();
    $('#password-users').hidden = state.me.google || state.me.mobile;
    $('#google-users').hidden = !state.me.google;
    if (!state.me.google && !state.me.mobile) initUsers();
    initDeviceControls();
    state.settings = await api('GET', '/api/settings');
  }
  if (mobileDashboard) $('#return-to-mobile').hidden = false;
  $$('.tab').forEach(t => t.addEventListener('click', () => showTab(t.dataset.tab)));
  $('#sound-btn').addEventListener('click', enableAlarms);
  $('#pill-remote').addEventListener('click', async () => {
    const url = state.status?.remote?.url;
    if (!url) return;
    try { await navigator.clipboard.writeText(url); toast(`Internet address copied: ${url}`, 6000); }
    catch { toast(`Internet address: ${url}`, 8000); }
  });
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (Audio && localStorage.getItem('eldercam-alarms') === 'on') {
    alarm.ctx = new Audio();
    $('#sound-hint').hidden = alarm.ctx.state === 'running';
    if (!$('#sound-hint').hidden) $('#sound-btn').textContent = 'Re-enable alarm sound';
    document.addEventListener('pointerdown', () => {
      if (alarm.ctx.state !== 'suspended') return;
      alarm.ctx.resume().then(() => {
        if (alarm.ctx.state !== 'running') return;
        $('#sound-hint').hidden = true;
        if (alarm.on) beep(880);
      }).catch(() => {});
    });
  }
  document.addEventListener('visibilitychange', syncVideo);
  if (mobileDashboard) {
    window.addEventListener('eldercam-pause', () => window.dispatchEvent(new Event('camera-audio-stop')));
  }
  window.addEventListener('hashchange', () => {
    const t = location.hash.slice(1);
    if (t !== state.tab && $(`.tab[data-tab="${t}"]`)) showTab(t);
  });
  connectEvents();
  loadRecent();
  loadToday();
  setInterval(loadToday, 60000);
  const start = location.hash.slice(1);
  showTab($(`.tab[data-tab="${start}"]`) ? start : 'live');
}
main().catch(e => console.error(e));
