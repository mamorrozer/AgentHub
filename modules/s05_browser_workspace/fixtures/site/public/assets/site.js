async function refreshState() {
  const target = document.getElementById('state');
  if (!target) return;
  try {
    const res = await fetch('/api/state', { cache: 'no-store' });
    const json = await res.json();
    target.textContent = JSON.stringify({
      formSubmissions: json.formSubmissions.length,
      uploads: json.uploads.length,
      clicks: json.clicks,
      downloads: json.downloads,
      startedAt: json.startedAt
    }, null, 2);
  } catch (err) {
    target.textContent = 'state unavailable: ' + err;
  }
}

const button = document.getElementById('refresh');
if (button) button.addEventListener('click', refreshState);
refreshState();
