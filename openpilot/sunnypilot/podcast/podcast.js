const episodes = document.getElementById('episodes');
const connection = document.getElementById('connection');

async function refresh() {
  try {
    const response = await fetch('/queue', {cache: 'no-store'});
    if (!response.ok) throw new Error('Queue unavailable');
    const rows = await response.text();
    if (!episodes.contains(document.activeElement) && episodes.innerHTML !== rows) {
      episodes.innerHTML = rows;
    }
    connection.hidden = true;
  } catch {
    connection.hidden = false;
  } finally {
    setTimeout(refresh, 1500);
  }
}

document.addEventListener('submit', event => {
  const form = event.target;
  if (!form.dataset.confirm) return;
  if (!window.confirm(form.dataset.confirm)) {
    event.preventDefault();
    return;
  }
  const confirmed = document.createElement('input');
  confirmed.type = 'hidden';
  confirmed.name = 'confirmed';
  confirmed.value = 'yes';
  form.append(confirmed);
});

setTimeout(refresh, 1500);
