import { authConfig, googleClient, exchangeGoogleSession } from './firebase-auth.js';

const form = document.getElementById('form');
const button = document.getElementById('google-sign-in');
const error = document.getElementById('err');
const destination = new URLSearchParams(location.search).get('next') === 'connect' ? '/connect' : '/dashboard#live';

form.addEventListener('submit', async event => {
  event.preventDefault();
  error.textContent = '';
  try {
    const response = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: document.getElementById('u').value, password: document.getElementById('p').value }),
    });
    if (!response.ok) throw new Error((await response.json()).detail || 'Sign-in failed.');
    location.replace(destination);
  } catch (err) {
    error.textContent = err.message;
  }
});

async function init() {
  const config = await authConfig();
  if (!config.googleOnly) {
    form.hidden = false;
    document.getElementById('u').focus();
    return;
  }
  document.getElementById('sign-in-hint').textContent = 'Use the Google account approved for this camera.';
  if (!config.firebase) throw new Error('Google sign-in is being set up.');
  if (!window.isSecureContext) throw new Error('Open ElderCam over HTTPS to continue with Google.');

  const client = await googleClient(config.firebase);
  await client.auth.authStateReady();
  async function signIn(existing) {
    button.disabled = true;
    error.textContent = '';
    try {
      const user = existing || (await client.signIn()).user;
      await exchangeGoogleSession(user);
      location.replace(destination);
    } catch (err) {
      if (err.status === 401 || err.status === 403) await client.signOut().catch(() => {});
      error.textContent = err.code === 'auth/popup-blocked'
        ? 'Allow the Google sign-in popup, then try again.'
        : err.code === 'auth/popup-closed-by-user' ? 'Google sign-in was closed.' : err.message;
      button.disabled = false;
    }
  }
  button.addEventListener('click', () => signIn());
  button.hidden = false;
  if (client.auth.currentUser) await signIn(client.auth.currentUser);
}

init().catch(err => { error.textContent = err.message; });
