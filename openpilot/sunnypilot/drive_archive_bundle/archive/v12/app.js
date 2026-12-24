const $ = (id) => document.getElementById(id);
const form = $('preferences');
const fields = [...form.elements].filter(field => field.name);
const tileNames = {fcamera: 'Forward camera', dcamera: 'Driver camera', ecamera: 'Wide camera', telemetry: 'Telemetry'};
let gridOrder = null;
let gridEditable = false;
const positions = ['Top left', 'Top right', 'Bottom left', 'Bottom right'];
const choices = $('grid-choices');
const selectors = positions.map((position, index) => {
  const label = document.createElement('label');
  label.textContent = position;
  const select = document.createElement('select');
  for (const [tile, name] of Object.entries(tileNames)) {
    const option = document.createElement('option');
    option.value = tile;
    option.textContent = name;
    select.append(option);
  }
  label.append(select);
  choices.append(label);
  select.addEventListener('change', () => {
    const other = gridOrder.indexOf(select.value);
    if (other < 0) return;
    swapTiles(index, other);
  });
  return select;
});
const state = { homeConfigured: false, places: [], candidates: [], routes: [], selected: null, saved: null, dirty: false, polling: false,
  youtube: {}, uploads: [], generatedTitle: null, titleRoute: null, device: 'connecting', hardware: null, busy: false, reuploadAvailable: false, newUpload: false };
const driveList = $('drive-list');

function swapTiles(from, to) {
  if (from === to || from < 0 || to < 0 || !gridOrder) return;
  [gridOrder[from], gridOrder[to]] = [gridOrder[to], gridOrder[from]];
  state.dirty = true;
  $('save').disabled = false;
  $('save-status').textContent = 'Unsaved changes';
  renderPreferences();
}

const layoutPreview = $('layout-preview');
let drag = null;

function dropTileAt(x, y) {
  const tile = document.elementFromPoint(x, y)?.closest('[data-tile]');
  return tile && layoutPreview.contains(tile) ? tile : null;
}

function clearDrag() {
  if (!drag) return;
  drag.tile.classList.remove('tile-dragging');
  drag.target?.classList.remove('tile-drop-target');
  drag = null;
}

layoutPreview.addEventListener('pointerdown', event => {
  if (drag || !gridEditable || !gridOrder || layoutPreview.dataset.layout !== 'grid' || event.button !== 0) return;
  const tile = event.target.closest('[data-tile]');
  if (!tile || !layoutPreview.contains(tile)) return;
  event.preventDefault();
  drag = {tile, pointerId: event.pointerId, target: null, x: event.clientX, y: event.clientY, moved: false};
  tile.setPointerCapture(event.pointerId);
});

layoutPreview.addEventListener('pointermove', event => {
  if (!drag || drag.pointerId !== event.pointerId) return;
  if (!drag.moved && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return;
  drag.moved = true;
  drag.tile.classList.add('tile-dragging');
  const target = dropTileAt(event.clientX, event.clientY);
  drag.target?.classList.remove('tile-drop-target');
  drag.target = target !== drag.tile ? target : null;
  drag.target?.classList.add('tile-drop-target');
});

layoutPreview.addEventListener('pointerup', event => {
  if (!drag || drag.pointerId !== event.pointerId) return;
  const target = drag.moved ? dropTileAt(event.clientX, event.clientY) : null;
  const from = gridOrder.indexOf(drag.tile.dataset.tile);
  const to = target ? gridOrder.indexOf(target.dataset.tile) : -1;
  clearDrag();
  swapTiles(from, to);
});

for (const eventName of ['pointercancel', 'lostpointercapture']) {
  layoutPreview.addEventListener(eventName, event => {
    if (drag?.pointerId === event.pointerId) clearDrag();
  });
}


function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function duration(seconds) {
  if (seconds === null) return 'Unknown duration';
  const minutes = Math.floor(seconds / 60);
  if (!minutes) return Math.round(seconds) + ' sec';
  if (minutes < 2) return minutes + ' min' + (Math.floor(seconds % 60) ? ' ' + Math.floor(seconds % 60) + ' sec' : '');
  const hours = Math.floor(minutes / 60);
  return [hours ? hours + ' hr' : '', minutes % 60 ? minutes % 60 + ' min' : ''].filter(Boolean).join(' ');
}

function place(location) {
  return location?.name || 'Unknown area';
}

function sameArea(start, end) {
  if (!start || !end) return false;
  const normalize = (location, key) => (location[key] || '').trim().toLowerCase();
  return !!normalize(start, 'name') && ['name', 'region'].every(key =>
    normalize(start, key) === normalize(end, key));
}

function timeRange(route) {
  if (!route.start || !route.end) return 'Recording time unavailable';
  const start = route.start, end = route.end;
  const date = start.label + ', ' + start.date.slice(0, 4);
  const endDate = start.date === end.date ? '' : end.date + ' ';
  const zoneLabel = zone => zone === 'America/Winnipeg' ? 'Winnipeg' : zone;
  const zone = start.zone === end.zone ? '' : ' ' + zoneLabel(start.zone);
  const endZone = ' ' + zoneLabel(end.zone);
  return date + ' · ' + start.time.slice(0, 5) + zone + '–' + endDate + end.time.slice(0, 5) + endZone;
}

function selectedRoute() {
  return state.routes.find(route => route.id === state.selected);
}

function driveStatus(route) {
  if (route.cruise_pending) return 'Naming cruise';
  return route.state === 'complete' ? 'Complete' : route.state === 'incomplete' ? 'Incomplete' : route.state === 'open' ? 'Open trip' : 'Review footage';
}

function renderRoutes(routes) {
  const old = state.selected;
  state.routes = routes;
  state.selected = routes.some(route => route.id === old) ? old : routes[0]?.id ?? null;
  const scroll = driveList.scrollTop;
  const fragment = document.createDocumentFragment();
  for (const route of routes) {
    const button = element('button', undefined, 'drive');
    button.type = 'button';
    button.dataset.route = route.id;
    button.setAttribute('aria-pressed', String(route.id === state.selected));
    const meta = element('span', undefined, 'drive-meta');
    meta.append(element('span', timeRange(route)), element('strong', duration(route.duration_seconds)));
    const title = element('span', route.display_title || route.title, 'drive-route');
    const detail = element('span', undefined, 'drive-footer');
    detail.append(element('span', route.leg_count + (route.leg_count === 1 ? ' leg' : ' legs') + ' · ' + route.segment_count + ' segments'));
    const status = element('span', driveStatus(route), 'route-state');
    status.dataset.state = route.state;
    detail.append(status);
    button.append(meta, title, detail);
    fragment.append(button);
  }
  driveList.replaceChildren(fragment);
  driveList.scrollTop = scroll;
  $('empty').hidden = routes.length > 0;
  $('empty').textContent = state.homeConfigured ? 'No trips found in the catalog.' : 'Set and save your home location to group your recordings.';
  renderSelection();
}

function currentSettings() {
  const settings = Object.fromEntries(fields.map(field => [field.name, field.type === 'checkbox' ? field.checked : field.value]));
  if (gridEditable && gridOrder) settings.grid_order = [...gridOrder];
  return settings;
}

function applySettings(settings) {
  gridOrder = settings.grid_order ? [...settings.grid_order] : null;
  for (const field of fields) {
    if (field.type === 'checkbox') field.checked = settings[field.name];
    else field.value = settings[field.name];
  }
  state.saved = settings;
  state.dirty = false;
  $('save').disabled = true;
  renderPreferences();
}

function makeTitle(route) {
  return route.title;
}

function renderPreferences() {
  const settings = currentSettings();
  $('layout-preview').dataset.layout = settings.layout;
  $('grid-editor').hidden = settings.layout !== 'grid' || !gridEditable || !gridOrder;
  const preview = $('layout-preview');
  const canDrag = settings.layout === 'grid' && gridEditable && !!gridOrder;
  preview.classList.toggle('grid-draggable', canDrag);
  $('grid-drag-hint').hidden = !canDrag;
  if (!canDrag) clearDrag();
  if (gridOrder) {
    gridOrder.forEach((tile, i) => {
      selectors[i].value = tile;
      const element = preview.querySelector('[data-tile="' + tile + '"]');
      element.style.gridArea = settings.layout === 'grid' ? (Math.floor(i / 2) + 1) + '/' + (i % 2 + 1) : '';
    });
  }
  const layers = [];
  for (const item of document.querySelectorAll('[data-overlay]')) {
    item.hidden = !settings[item.dataset.overlay];
    if (!item.hidden) layers.push(item.dataset.overlay);
  }
  $('layout-preview').setAttribute('aria-label', settings.layout + ' layout, overlays: ' + layers.join(', '));
  const route = selectedRoute();
  const title = route ? makeTitle(route, settings.title_template) : '';
  $('title-preview').textContent = title || 'Select a trip';
  const descriptionValues = route ? {
    date: route.start?.date || 'Unknown', time: route.start ? route.start.time + ' ' + route.start.zone : 'Unknown',
    start: route.start_location?.name || 'Unknown', end: route.end_location?.name || 'Unknown',
    route: route.number, stops: route.stops.join(' + ') || route.display_title || route.title, legs: String(route.leg_count), duration: route.duration_seconds == null ? 'Unknown' : Math.floor(route.duration_seconds / 60) + ' min ' + Math.round(route.duration_seconds % 60) + ' sec',
    distance: '[from recording]', average_speed: '[from recording]', max_speed: '[from recording]',
    version: '[from recording]', branch: '[from recording]', commit: '[from recording]', commit_date: '[from recording]', model: '[from recording]'
  } : {};
  $('description-preview').textContent = route ? settings.description_template.replace(/\{\{|\}\}|\{(\w+)\}/g, (match, key) =>
    key ? descriptionValues[key] ?? match : match[0]) : 'Select a trip';
  $('title-length').textContent = title.length > 100 ? 'Title exceeds YouTube’s 100-character limit' : '';
  if (state.generatedTitle !== title || state.titleRoute !== route?.id) {
    $('upload-title').value = title;
    state.generatedTitle = title;
    state.titleRoute = route?.id;
  }
  renderUpload();
}

function renderSelection() {
  const route = selectedRoute();
  for (const button of driveList.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.route === state.selected));
  }
  const details = $('detail-list');
  details.replaceChildren();
  $('detail-status').textContent = route ? driveStatus(route) : '';
  $('detail-status').dataset.state = route?.state || '';
  $('detail-note').textContent = '';
  $('trip-legs').replaceChildren();
  if (route) {
    const ranges = route.leg_count + ' legs · ' + route.segment_count + ' segments';
    const fields = [
      ['Trip ID', route.id],
      ['Recording', timeRange(route)],
      ['Duration', duration(route.duration_seconds)],
      ['Recordings', ranges],
      ['Camera storage', (route.video_bytes / 1024 ** 3).toFixed(2) + ' GiB'],
      ['Audio files', (route.segment_count - route.missing_files['qcamera.ts']) + ' / ' + route.segment_count],
    ];
    for (const [label, value] of fields) details.append(element('dt', label), element('dd', value));
    $('detail-note').textContent = route.issues.length
      ? route.issues.join(' · ') + '. Times and locations refer to retained recordings. Missing recording intervals are omitted.'
      : 'Start and end markers present · camera files present for all segments.';
    if (route.clock_note) $('detail-note').textContent += ' ' + route.clock_note;
    const list = $('trip-legs');
    list.replaceChildren();
    for (const leg of route.legs) {
      const names = sameArea(leg.start_location, leg.end_location) ? place(leg.start_location) :
        place(leg.start_location) + ' → ' + place(leg.end_location);
      list.append(element('li', leg.number + ' · ' + names + ' · ' + duration(leg.duration_seconds), 'trip-leg'));
    }
  }
  renderPreferences();
}

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed');
  return result;
}

async function poll() {
  if (state.polling) return;
  state.polling = true;
  try {
    const snapshot = await request('/api/archive');
    gridEditable = snapshot.grid_editable === true;
    state.homeConfigured = snapshot.home_configured;
    state.places = snapshot.places || [];
    state.candidates = snapshot.home_candidates || [];
    if (!state.saved || !state.dirty && JSON.stringify(snapshot.settings) !== JSON.stringify(state.saved)) {
      applySettings(snapshot.settings);
    }
    const total = snapshot.routes.reduce((sum, route) => sum + route.segment_count, 0);
    const review = snapshot.routes.filter(route => route.state === 'review').length;
    const incomplete = snapshot.routes.filter(route => route.state === 'incomplete').length;
    $('summary').textContent = snapshot.routes.length + ' trips · ' + snapshot.leg_count + ' legs · ' + total + ' segments' + (incomplete ? ' · ' + incomplete + ' incomplete' : '') + (review ? ' · ' + review + ' to review' : '');
    const status = $('connection');
    status.dataset.state = snapshot.status;
    state.device = snapshot.status;
    state.hardware = snapshot.hardware_ready;
    state.reuploadAvailable = snapshot.reupload_available === true;
    $('hardware-message').hidden = snapshot.hardware_ready !== false;
    $('hardware-message').textContent = snapshot.hardware_ready === false
      ? 'VideoToolbox is unavailable in this process. Start v12 from regular macOS Terminal to upload.' : '';
    state.youtube = snapshot.youtube || {};
    state.uploads = snapshot.uploads || [];
    updateMap(snapshot.settings);
    $('home-status').textContent = snapshot.home_configured ? 'Home: ' + snapshot.home_name + ' · Trips regroup when the location changes.' : 'Set and save home before uploading.';
    $('auto-status').textContent = !snapshot.home_configured ? 'Set home before automatic archival.' : !snapshot.settings.auto_archive ? 'Automatic archive is off.' :
      !snapshot.youtube?.connected ? 'Waiting for YouTube sign-in.' :
      snapshot.status !== 'connected' ? 'Waiting for the comma.' :
      !snapshot.hardware_ready ? 'Waiting for VideoToolbox.' :
      snapshot.cruise_pending_count ? 'Reading recorded GPS for ' + snapshot.cruise_pending_count + ' cruise(s).' :
      snapshot.auto_pending ? snapshot.auto_pending + ' eligible trip(s) remaining · Next: ' + snapshot.auto_next :
      'All eligible trips are accounted for. Open trips wait for a return home or another trip boundary.';
    status.replaceChildren(element('span', undefined, 'dot'), document.createTextNode(snapshot.refreshing ?
      ' Discovering…' : snapshot.status === 'connected' ? ' Device connected' :
        snapshot.status === 'unavailable' ? ' Device unavailable' : ' Connecting'));
    $('scan-message').hidden = !snapshot.error;
    $('scan-message').textContent = snapshot.error ? snapshot.error + ' · Showing last cached catalog.' : '';
    $('updated').textContent = snapshot.updated ? 'Updated ' + new Date(snapshot.updated).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    if (JSON.stringify(snapshot.routes) !== JSON.stringify(state.routes) || !driveList.childElementCount) {
      renderRoutes(snapshot.routes);
    }
    renderUpload();
  } catch (error) {
    $('scan-message').hidden = false;
    $('scan-message').textContent = 'Archive server unavailable: ' + error.message;
  } finally {
    state.polling = false;
  }
}

driveList.addEventListener('click', event => {
  const button = event.target.closest('button[data-route]');
  if (!button) return;
  state.selected = button.dataset.route;
  renderSelection();
});

form.addEventListener('input', () => {
  state.dirty = true;
  $('save').disabled = false;
  $('save-status').textContent = 'Unsaved changes';
  renderPreferences();
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  $('save').disabled = true;
  try {
    const values = currentSettings();
    const { settings } = await request('/api/settings', values);
    if (JSON.stringify(currentSettings()) === JSON.stringify(values)) {
      applySettings(settings);
      $('save-status').textContent = 'Saved on this Mac';
      await poll();
    } else {
      state.saved = settings;
      $('save').disabled = false;
      $('save-status').textContent = 'Unsaved changes';
    }
  } catch (error) {
    $('save-status').textContent = error.message;
    $('save').disabled = false;
  }
});

$('refresh').addEventListener('click', async () => {
  const button = $('refresh');
  button.disabled = true;
  try {
    await request('/api/refresh', {});
    await poll();
  } catch (error) {
    $('scan-message').hidden = false;
    $('scan-message').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

const activeStates = new Set(['queued', 'preflight', 'audio', 'rendering', 'uploading', 'recovering', 'waiting', 'finalizing']);

function renderUpload() {
  const route = selectedRoute();
  const youtube = state.youtube;
  const jobs = state.uploads;
  const running = jobs.find(job => job.source && activeStates.has(job.state));
  const job = jobs.slice().reverse().find(job => job.route === route?.id) || running;
  const connected = youtube.connected;
  for (const button of driveList.querySelectorAll('button[data-route]')) {
    const source = state.routes.find(item => item.id === button.dataset.route);
    if (!source) continue;
    const latest = jobs.slice().reverse().find(item => item.route === source.id &&
      item.channel.id === youtube.channel?.id);
    const status = button.querySelector('.route-state');
    const labels = {uploaded: 'Uploaded', failed: 'Upload failed', uncertain: 'Review upload', interrupted: 'Review upload', paused: 'Paused', expired: 'Review upload', canceled: 'Canceled'};
    if (latest && activeStates.has(latest.state)) {
      status.textContent = latest.state === 'queued' ? 'Queued' : latest.state === 'waiting' ? 'Waiting to retry' : 'Uploading';
      status.dataset.state = 'uploading';
    } else if (latest && labels[latest.state]) {
      status.textContent = labels[latest.state];
      status.dataset.state = latest.state === 'uploaded' ? 'uploaded' : 'review';
    } else {
      status.textContent = driveStatus(source);
      status.dataset.state = source.state;
    }
    if (source.state === 'incomplete' && latest && (activeStates.has(latest.state) || labels[latest.state])) {
      status.textContent = 'Incomplete · ' + status.textContent;
    }
  }
  $('youtube-connect').disabled = !youtube.configured || !!(running && !['waiting','queued'].includes(running.state)) || state.busy;
  $('youtube-connect').hidden = !!connected;
  $('youtube-disconnect').hidden = !connected;
  $('youtube-disconnect').disabled = !!(running && !['waiting','queued'].includes(running.state)) || state.busy;
  $('youtube-status').textContent = connected
    ? 'Connected to ' + youtube.channel.name + (youtube.persistent ? ' · Saved in Keychain' : ' · Session only') +
      (youtube.message && youtube.message !== 'YouTube connected.' ? ' · ' + youtube.message : '')
    : youtube.message || (youtube.configured === false ? 'Desktop OAuth client JSON not found.' : 'Connect your channel to upload private videos.');
  const routeJobs = jobs.filter(job => job.route === route?.id &&
    (!youtube.channel || job.channel.id === youtube.channel.id));
  const uploadedVersions = routeJobs.filter(job => job.state === 'uploaded' && job.video_id);
  const needsReview = routeJobs.some(job => ['interrupted', 'uncertain'].includes(job.state));
  state.newUpload = uploadedVersions.length > 0 || needsReview;
  $('upload-selected').textContent = state.newUpload ? 'Upload again' : 'Upload selected trip';
  const title = $('upload-title').value.trim();
  let reason = '';
  if (!state.homeConfigured) reason = 'Set and save your home location first.';
  else if (jobs.some(j => j.source && j.route === route?.id && (activeStates.has(j.state) || ['paused','expired'].includes(j.state)))) reason = 'This drive has an unfinished upload. Use the job controls below.';
  else if (state.device !== 'connected') reason = 'Connect the comma and refresh the catalog.';
  else if (state.hardware === false) reason = 'Start v12 in regular macOS Terminal to use VideoToolbox.';
  else if (route?.cruise_pending) reason = 'Wait for the recorded GPS path to be scanned.';
  else if (!route || !route.closed || !['complete', 'incomplete'].includes(route.state) || route.duration_seconds < 60 || route.duration_seconds > 43200) reason = 'Select a closed eligible trip.';
  else if (!connected) reason = 'Connect YouTube first.';
  else if (state.newUpload && !state.reuploadAvailable) reason = 'Restart v12 to enable Upload again.';
  else if (state.dirty) reason = 'Save your archive defaults first.';
  else if (!title || title.length > 100 || /[<>]/.test(title)) reason = 'Enter a valid video title of up to 100 characters.';
  $('upload-selected').disabled = !!reason || state.busy;
  $('upload-reason').textContent = reason || (state.newUpload
    ? needsReview
      ? 'Creates a new private video. A previous attempt has an unconfirmed outcome; check YouTube Studio before proceeding.'
      : 'Creates a separate private video using your saved settings. Previous uploads remain available.'
    : 'Render and stream this drive directly to your private YouTube channel.');
  renderUploadHistory(uploadedVersions);
  renderLocalRecords(jobs);

  $('upload-state').hidden = !job;
  $('job-actions').replaceChildren();
  if (job) {
    $('job-state').textContent = job.state === 'uploaded' ? 'Private upload accepted' : job.state;
    $('job-title').textContent = job.title + (job.automatic ? ' · Automatic archive' : '');
    $('job-message').textContent = job.message || '';
    $('job-progress').hidden = !job.total_frames && !job.total_segments;
    $('job-progress').max = job.total_segments || job.total_frames || 1;
    $('job-progress').value = job.total_segments ? (job.state === 'uploaded' ? job.total_segments : Math.min(job.acknowledged_segments || 0, job.total_segments - .01)) : job.frames || 0;
    $('job-bytes').textContent = (job.bytes_uploaded / 1048576).toFixed(1) + ' MiB acknowledged by YouTube';
    $('job-notes').textContent = (job.notes || []).join(' ');
    if (job.total_segments) $('job-bytes').textContent += ' · ' + (job.completed_segments || 0) + ' / ' + job.total_segments + ' encoded · ' + (job.acknowledged_segments || 0) + ' acknowledged';
    const actions = !job.source ? [] : activeStates.has(job.state) ? ['pause'] : job.state === 'paused' ? ['resume','cancel'] : job.state === 'expired' ? ['restart','cancel'] : [];
    for (const action of actions) {
      const button = element('button',action[0].toUpperCase()+action.slice(1));
      button.type='button';
      button.disabled=!!job.pause_requested && action==='pause';
      button.addEventListener('click',async()=>{
        if (['restart','cancel'].includes(action) && !confirm(action==='restart'?'Start from the beginning with a new YouTube session? Check YouTube Studio first.':'Cancel and discard buffered progress?')) return;
        try { await request('/api/upload/action',{job:job.id,action}); await poll(); }
        catch(error){ $('job-message').textContent=error.message; }
      });
      $('job-actions').append(button);
    }

    $('job-link').hidden = !job.video_id;
    if (job.video_id) $('job-link').href = 'https://www.youtube.com/watch?v=' + encodeURIComponent(job.video_id);
    else $('job-link').removeAttribute('href');
  }
}

function renderLocalRecords(jobs) {
  const list=$('local-record-list');
  const key=JSON.stringify(jobs.map(j=>[j.id,j.state,j.title,j.video_id]));
  if(list.dataset.signature===key)return;
  list.dataset.signature=key;list.replaceChildren();
  for(const job of jobs.slice().reverse()){
    const row=element('li',undefined,'history-row');
    const info=element('div');
    info.append(element('strong',job.title),element('p',job.state+' · '+(job.source?.leg_ids || [job.route]).join(' / '),'hint'));
    if(job.video_id){
      const link=element('a','View on YouTube');link.href='https://www.youtube.com/watch?v='+encodeURIComponent(job.video_id);
      link.target='_blank';link.rel='noreferrer';info.append(link);
    }
    const button=element('button','Forget');button.type='button';
    button.disabled=activeStates.has(job.state)&&!['queued','waiting'].includes(job.state);
    button.addEventListener('click',async()=>{
      if(!confirm('Forget this local upload and discard any saved progress? Automatic archival will stop scheduling new trips. Any YouTube video will need to be removed separately.'))return;
      try{
        await request('/api/upload/action',{job:job.id,action:'forget'});
        $('forget-status').textContent='Local upload forgotten. Automatic archival is off.';
        if(state.dirty){form.elements.auto_archive.checked=false;state.saved={...state.saved,auto_archive:false};}
        await poll();
      }catch(error){$('forget-status').textContent=error.message;}
    });
    row.append(info,button);list.append(row);
  }
  if(!jobs.length)list.append(element('li','No local upload records.','hint'));
}

function renderUploadHistory(versions) {
  const history = $('upload-history');
  history.hidden = versions.length === 0;
  $('upload-history-count').textContent = versions.length + (versions.length === 1 ? ' video' : ' videos');
  const list = $('upload-history-list');
  const key = JSON.stringify(versions.map(item => [item.video_id, item.title, item.completed]));
  if (list.dataset.signature === key) return;
  list.dataset.signature = key;
  list.replaceChildren();
  for (const item of versions.slice().reverse()) {
    const row = element('li', undefined, 'history-row');
    const link = element('a', item.title || 'Private video');
    link.href = 'https://www.youtube.com/watch?v=' + encodeURIComponent(item.video_id);
    link.target = '_blank';
    link.rel = 'noreferrer';
    const stamp = new Date(item.completed || item.created);
    const date = Number.isNaN(stamp.getTime()) ? 'Private' : stamp.toLocaleString([], {
      dateStyle: 'medium', timeStyle: 'short'
    }) + ' · Private';
    row.append(link, element('span', date, 'muted'));
    list.append(row);
  }
}

$('upload-title').addEventListener('input', renderUpload);
$('youtube-connect').addEventListener('click', async () => {
  state.busy = true;
  renderUpload();
  try {
    const result = await request('/api/youtube/connect', {});
    window.location.assign(result.url);
  } catch (error) {
    $('youtube-status').textContent = error.message;
    state.busy = false;
    $('youtube-connect').disabled = false;
  }
});
$('youtube-disconnect').addEventListener('click', async () => {
  state.busy = true;
  renderUpload();
  try {
    const result = await request('/api/youtube/disconnect', {});
    state.youtube = result.youtube;
  } catch (error) {
    state.youtube.message = error.message;
  } finally {
    state.busy = false;
    renderUpload();
  }
});
$('upload-selected').addEventListener('click', async () => {
  const route = selectedRoute();
  if (!route || $('upload-selected').disabled) return;
  state.busy = true;
  renderUpload();
  try {
    const payload = {route: route.id, title: $('upload-title').value.trim()};
    if (state.newUpload) payload.new_upload = true;
    const result = await request('/api/upload', payload);
    state.uploads.push(result.job);
  } catch (error) {
    state.busy = false;
    renderUpload();
    $('upload-reason').textContent = error.message;
    return;
  }
  state.busy = false;
  renderUpload();
});

poll();
setInterval(poll, 3000);

let map, mapLayer, previewCircle, mapKey = '', mapInitialized = false, editingPlace = '';
function previewPlace() {
  if (!map) return;
  if (previewCircle) previewCircle.remove();
  const lat=Number($('place-lat').value), lon=Number($('place-lon').value), radius=Number($('place-radius').value);
  if (!$('place-lat').value || !$('place-lon').value || !Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat)>90 || Math.abs(lon)>180 || radius < 10 || radius > 2000) return;
  previewCircle=L.circle([lat,lon],{radius,color:$('place-home').checked?'#3866a5':'#c17a27',fillOpacity:.22,weight:3,dashArray:'6 4'}).addTo(map);
}
function chooseMapPoint(lat, lon) {
  $('place-lat').value=lat.toFixed(6);$('place-lon').value=lon.toFixed(6);
  previewPlace();
  map?.panTo([lat,lon]);
}
function editPlace(saved) {
  editingPlace=saved.id;$('place-name').value=saved.name;$('place-radius').value=saved.radius;
  $('place-home').checked=!!saved.is_home;$('save-place').textContent='Save changes';
  chooseMapPoint(saved.lat,saved.lon);
  if(map)map.fitBounds(previewCircle.getBounds(),{maxZoom:17,padding:[25,25]});
}
function newPlace() {
  editingPlace='';$('place-name').value='';$('place-lat').value='';$('place-lon').value='';
  $('place-radius').value=100;$('place-home').checked=false;$('save-place').textContent='Save place';
  if(previewCircle)previewCircle.remove();
}
function updateMap(settings) {
  const key=JSON.stringify([state.candidates,state.places]);
  if(key===mapKey)return;
  mapKey=key;
  const select=$('home-point'), old=select.value;
  select.replaceChildren(new Option('Choose an endpoint',''));
  state.candidates.forEach((p,i)=>select.append(new Option(p.label,String(i))));
  if(old&&Number(old)<state.candidates.length)select.value=old;
  const list=$('place-list');list.replaceChildren();
  for(const saved of state.places){
    const row=element('li',undefined,'upload-history-item');
    row.append(element('span',saved.name+(saved.is_home?' · Home':'')+' · '+saved.radius+' m'));
    const edit=element('button','Edit');edit.type='button';edit.addEventListener('click',()=>editPlace(saved));
    const remove=element('button','Remove');remove.type='button';remove.addEventListener('click',async()=>{
      if(!confirm('Remove '+saved.name+'?'))return;
      try{await request('/api/places',{delete:saved.id});if(editingPlace===saved.id)newPlace();await poll();}
      catch(error){$('place-message').textContent=error.message;}
    });
    row.append(edit,remove);list.append(row);
  }
  if(!window.L)return;
  if(!mapInitialized){
    mapInitialized=true;map=L.map('places-map').setView([49.9,-97.14],11);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'}).addTo(map);
    mapLayer=L.layerGroup().addTo(map);
    map.on('click',e=>chooseMapPoint(e.latlng.lat,e.latlng.lng));
    const first=state.places.find(p=>p.is_home)||state.candidates[0];if(first)map.setView([first.lat,first.lon],13);
  }
  mapLayer.clearLayers();
  for(const point of state.candidates){
    const marker=L.circleMarker([point.lat,point.lon],{radius:4,color:'#4b7860',fillOpacity:.75});
    marker.bindTooltip(element('span',point.label));
    marker.on('click',e=>{L.DomEvent.stopPropagation(e);chooseMapPoint(point.lat,point.lon);});marker.addTo(mapLayer);
  }
  for(const saved of state.places){
    const circle=L.circle([saved.lat,saved.lon],{radius:saved.radius,color:saved.is_home?'#3866a5':'#c17a27',fillOpacity:.18});
    circle.bindTooltip(element('span',saved.name+(saved.is_home?' · Home':'')));
    circle.on('click',e=>{L.DomEvent.stopPropagation(e);editPlace(saved);});circle.addTo(mapLayer);
  }
  previewPlace();
}
$('home-point').addEventListener('change',()=>{
  const point=state.candidates[Number($('home-point').value)];
  if($('home-point').value!==''&&point)chooseMapPoint(point.lat,point.lon);
});
for(const id of ['place-radius','place-lat','place-lon','place-home'])$(id).addEventListener('input',previewPlace);
$('place-home').addEventListener('change',()=>{if(!editingPlace&&$('place-home').checked&&Number($('place-radius').value)===100){$('place-radius').value=250;previewPlace();}});
$('new-place').addEventListener('click',newPlace);
$('save-place').addEventListener('click',async()=>{
  try{
    await request('/api/places',{id:editingPlace,name:$('place-name').value,lat:$('place-lat').value,lon:$('place-lon').value,radius:$('place-radius').value,is_home:$('place-home').checked});
    $('place-message').textContent='Saved place.';newPlace();await poll();
  }catch(error){$('place-message').textContent=error.message;}
});
