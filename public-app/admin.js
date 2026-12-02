const status = document.getElementById('status');
const list = document.getElementById('followups');

async function request(path, options = {}) {
  const response = await fetch(path, { ...options, cache: 'no-store' });
  if (!response.ok) throw new Error('Administration is unavailable or access was denied.');
  return response.json();
}

async function refresh() {
  const data = await request('/api/admin/overview');
  document.getElementById('overview').textContent = JSON.stringify(data.service, null, 2);
  list.replaceChildren();
  if (!data.followups) {
    const item = document.createElement('li');
    item.textContent = 'Follow-up storage is not configured.';
    list.append(item);
  } else if (!data.followups.length) {
    const item = document.createElement('li');
    item.textContent = 'No pending follow-ups.';
    list.append(item);
  }
  for (const followup of data.followups || []) {
    const item = document.createElement('li');
    item.textContent = `${followup.id} | ${followup.mode} | due ${followup.due_at} `;
    const button = document.createElement('button');
    button.textContent = 'Cancel';
    button.addEventListener('click', async () => {
      if (!confirm('Cancel this pending follow-up?')) return;
      button.disabled = true;
      try {
        await request('/api/admin/followups/cancel', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: followup.id, user_id: followup.user_id }),
        });
        await refresh();
        status.textContent = 'Follow-up cancelled.';
      } catch (error) {
        status.textContent = error.message;
      } finally { button.disabled = false; }
    });
    item.append(button); list.append(item);
  }
  status.textContent = 'Status loaded.';
}

refresh().catch(error => { status.textContent = error.message; });
