const form = document.getElementById('connect-camera');
const status = document.getElementById('connection-status');
const submit = form.querySelector('button[type="submit"]');

form.addEventListener('submit', async event => {
  event.preventDefault();
  submit.disabled = true;
  status.className = 'result';
  status.textContent = 'Checking for live video…';
  try {
    const response = await fetch('/api/camera/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        host: document.getElementById('host').value.trim(),
        username: document.getElementById('username').value.trim(),
        password: document.getElementById('password').value,
      }),
    });
    if (response.status === 401) {
      location.replace('/login?next=connect');
      return;
    }
    if (!response.ok) throw new Error((await response.json()).detail || 'Camera connection failed.');
    location.replace('/dashboard#live');
  } catch (error) {
    status.className = 'result err';
    status.textContent = error.message;
    submit.disabled = false;
  }
});
