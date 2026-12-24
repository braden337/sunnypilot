const $ = (id) => document.getElementById(id);
const form = $('preferences');
const fields = [...form.elements].filter(field => field.name);
const state = { routes: [], selected: null, saved: null, dirty: false, polling: false };
const driveList = $('drive-list');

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
  const hours = Math.floor(minutes / 60);
  return [hours ? hours + ' hr' : '', minutes % 60 ? minutes % 60 + ' min' : ''].filter(Boolean).join(' ');
}

function place(location) {
  return location?.name || 'Unknown area';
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
    const title = element('span', undefined, 'drive-route');
    title.append(document.createTextNode(place(route.start_location) + ' '),
      element('span', '→', 'arrow'), document.createTextNode(' ' + place(route.end_location)));
    const detail = element('span', undefined, 'drive-footer');
    const regions = [...new Set([route.start_location?.region, route.end_location?.region].filter(Boolean))];
    detail.append(element('span', regions.join(' → ') || 'Location unavailable'));
    const status = element('span', route.state === 'complete' ? 'Complete' : 'Review footage', 'route-state');
    status.dataset.state = route.state;
    detail.append(status);
    button.append(meta, title, detail);
    fragment.append(button);
  }
  driveList.replaceChildren(fragment);
  driveList.scrollTop = scroll;
  $('empty').hidden = routes.length > 0;
  $('empty').textContent = 'No recordings found in the catalog.';
  renderSelection();
}

function currentSettings() {
  return Object.fromEntries(fields.map(field => [field.name, field.type === 'checkbox' ? field.checked : field.value]));
}

function applySettings(settings) {
  for (const field of fields) {
    if (field.type === 'checkbox') field.checked = settings[field.name];
    else field.value = settings[field.name];
  }
  state.saved = settings;
  state.dirty = false;
  $('save').disabled = true;
  renderPreferences();
}

function makeTitle(route, template) {
  const replacements = {
    date: route.start?.date || 'Date unknown',
    start: place(route.start_location),
    end: place(route.end_location),
    route: route.number,
  };
  if ((!route.start_location || !route.end_location) && /\{(?:start|end)\}/.test(template)) {
    return 'Sunnypilot Drive ' + replacements.date + ' — Route ' + route.number;
  }
  return template.replace(/\{\{|\}\}|\{(date|start|end|route)\}/g, (match, key) =>
    key ? replacements[key] : match[0]);
}

function renderPreferences() {
  const settings = currentSettings();
  $('layout-preview').dataset.layout = settings.layout;
  const layers = [];
  for (const item of document.querySelectorAll('[data-overlay]')) {
    item.hidden = !settings[item.dataset.overlay];
    if (!item.hidden) layers.push(item.dataset.overlay);
  }
  $('layout-preview').setAttribute('aria-label', settings.layout + ' layout, overlays: ' + layers.join(', '));
  const route = selectedRoute();
  const title = route ? makeTitle(route, settings.title_template) : '';
  $('title-preview').textContent = title || 'Select a drive';
  $('title-length').textContent = title.length > 100 ? 'Title exceeds YouTube’s 100-character limit' : '';
}

function renderSelection() {
  const route = selectedRoute();
  for (const button of driveList.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.route === state.selected));
  }
  const details = $('detail-list');
  details.replaceChildren();
  $('detail-status').textContent = route ? (route.state === 'complete' ? 'Complete' : 'Needs review') : '';
  $('detail-status').dataset.state = route?.state || '';
  $('detail-note').textContent = '';
  if (route) {
    const ranges = route.ranges.map(([start, end]) => start === end ? start : start + '–' + end).join(', ');
    const fields = [
      ['Route ID', route.id],
      ['Recording', timeRange(route)],
      ['Duration', duration(route.duration_seconds)],
      ['Segments', ranges + ' (' + route.segment_count + ')'],
      ['Camera storage', (route.video_bytes / 1024 ** 3).toFixed(2) + ' GiB'],
      ['Audio files', (route.segment_count - route.missing_files['qcamera.ts']) + ' / ' + route.segment_count],
    ];
    for (const [label, value] of fields) details.append(element('dt', label), element('dd', value));
    $('detail-note').textContent = route.issues.length
      ? route.issues.join(' · ') + '. Times and locations refer to retained recordings.'
      : 'Start and end markers present · camera files present for all segments.';
    if (route.clock_note) $('detail-note').textContent += ' ' + route.clock_note;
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
    if (!state.saved || !state.dirty && JSON.stringify(snapshot.settings) !== JSON.stringify(state.saved)) {
      applySettings(snapshot.settings);
    }
    const total = snapshot.routes.reduce((sum, route) => sum + route.segment_count, 0);
    const review = snapshot.routes.filter(route => route.state === 'review').length;
    $('summary').textContent = snapshot.routes.length + ' drives · ' + total + ' segments' + (review ? ' · ' + review + ' to review' : '');
    const status = $('connection');
    status.dataset.state = snapshot.status;
    status.replaceChildren(element('span', undefined, 'dot'), document.createTextNode(snapshot.refreshing ?
      ' Discovering…' : snapshot.status === 'connected' ? ' Device connected' :
        snapshot.status === 'unavailable' ? ' Device unavailable' : ' Connecting'));
    $('scan-message').hidden = !snapshot.error;
    $('scan-message').textContent = snapshot.error ? snapshot.error + ' · Showing last cached catalog.' : '';
    $('updated').textContent = snapshot.updated ? 'Updated ' + new Date(snapshot.updated).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    if (JSON.stringify(snapshot.routes) !== JSON.stringify(state.routes) || !driveList.childElementCount) {
      renderRoutes(snapshot.routes);
    }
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

poll();
setInterval(poll, 3000);
