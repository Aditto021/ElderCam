export async function authConfig() {
  const response = await fetch('/api/auth/config', { cache: 'no-store' });
  if (!response.ok) throw new Error('Could not load sign-in settings. Refresh to try again.');
  return response.json();
}

export async function googleClient(config) {
  const [{ initializeApp }, { getAuth, GoogleAuthProvider, signInWithPopup, signOut }] = await Promise.all([
    import('https://www.gstatic.com/firebasejs/13.5.1/firebase-app.js'),
    import('https://www.gstatic.com/firebasejs/13.5.1/firebase-auth.js'),
  ]);
  const auth = getAuth(initializeApp(config));
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: 'select_account' });
  return { auth, signIn: () => signInWithPopup(auth, provider), signOut: () => signOut(auth) };
}

export async function exchangeGoogleSession(user) {
  const response = await fetch('/api/auth/google', {
    method: 'POST',
    headers: { Authorization: `Bearer ${await user.getIdToken()}` },
  });
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.detail || 'Google sign-in failed.');
    error.status = response.status;
    throw error;
  }
  return body;
}

export async function maintainGoogleSession(email, role) {
  const { firebase } = await authConfig();
  if (!firebase) throw new Error('Google sign-in is unavailable.');
  const client = await googleClient(firebase);
  await client.auth.authStateReady();
  let stopped = false;
  let pending, timer, due;

  function schedule(seconds) {
    clearTimeout(timer);
    due = Date.now() + seconds * 1000;
    if (!stopped) timer = setTimeout(refresh, seconds * 1000);
  }

  async function renew() {
    const user = client.auth.currentUser;
    try {
      if (!user || user.email?.toLowerCase() !== email) {
        await fetch('/api/logout', { method: 'POST' });
        if (!stopped) location.replace('/login');
        return;
      }
      const session = await exchangeGoogleSession(user);
      if (stopped) return;
      if (session.role !== role) location.reload();
      else schedule(Math.max(5, session.expiresIn - 60));
    } catch (error) {
      if (stopped) return;
      if (error.status === 401 || error.status === 403) {
        await client.signOut().catch(() => {});
        location.replace('/login');
      } else {
        schedule(15);
      }
    }
  }

  function refresh() {
    if (stopped || pending) return;
    pending = renew().finally(() => { pending = null; });
  }
  function onVisible() {
    if (!document.hidden && Date.now() >= due) refresh();
  }
  document.addEventListener('visibilitychange', onVisible);
  refresh();
  return async () => {
    stopped = true;
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', onVisible);
    await pending;
    await client.signOut();
  };
}
