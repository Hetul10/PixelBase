import { useEffect, useState } from 'react';

const TOKEN_KEY = 'pixelbase.auth';
const readAuth = () => { try { return JSON.parse(sessionStorage.getItem(TOKEN_KEY)) || null; } catch { return null; } };
const saveAuth = (auth) => sessionStorage.setItem(TOKEN_KEY, JSON.stringify(auth));
const clearAuth = () => sessionStorage.removeItem(TOKEN_KEY);

async function parseError(response, fallback) {
  const contentType = response.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    const body = await response.json().catch(() => ({}));
    return body.detail || fallback;
  }
  return fallback;
}

async function refreshAccessToken(refreshToken) {
  const response = await fetch('/api/v1/auth/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ refresh_token: refreshToken }) });
  if (!response.ok) throw new Error(await parseError(response, 'Your session has expired.'));
  return response.json();
}

function App() {
  const [auth, setAuth] = useState(readAuth);
  const [isLoading, setIsLoading] = useState(Boolean(readAuth()));
  const [isSignup, setIsSignup] = useState(window.location.hash === '#signup');

  useEffect(() => { const listener = () => setIsSignup(window.location.hash === '#signup'); window.addEventListener('hashchange', listener); return () => window.removeEventListener('hashchange', listener); }, []);
  useEffect(() => { const saved = readAuth(); if (!saved) return; refreshAccessToken(saved.refresh_token).then((next) => { saveAuth(next); setAuth(next); }).catch(() => { clearAuth(); setAuth(null); }).finally(() => setIsLoading(false)); }, []);
  const signedIn = (next) => { saveAuth(next); setAuth(next); window.location.hash = ''; };
  async function logout() { const saved = readAuth(); if (saved) await fetch('/api/v1/auth/logout', { method: 'POST', headers: { Authorization: `Bearer ${saved.access_token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ refresh_token: saved.refresh_token }) }).catch(() => {}); clearAuth(); setAuth(null); }
  if (isLoading) return <main className="page-shell"><p>Loading…</p></main>;
  if (auth) return <HomePage auth={auth} onLogout={logout} />;
  return isSignup ? <SignupPage onSignedIn={signedIn} /> : <LoginPage onSignedIn={signedIn} />;
}

function LoginPage({ onSignedIn }) {
  const [email, setEmail] = useState(''); const [password, setPassword] = useState(''); const [showPassword, setShowPassword] = useState(false); const [status, setStatus] = useState(''); const [busy, setBusy] = useState(false);
  async function submit(event) { event.preventDefault(); setStatus(''); setBusy(true); try { const response = await fetch('/api/v1/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ username: email, password }) }); if (!response.ok) throw new Error(await parseError(response, 'Unable to sign in right now.')); onSignedIn(await response.json()); } catch (error) { setStatus(error.message || 'Something went wrong. Please try again.'); } finally { setBusy(false); } }
  return <AuthShell eyebrow="Welcome back" title={<>Sign in to<br /><em>PixelBase.</em></>} subcopy="Keep sharing the moments that matter."><form className="login-form" onSubmit={submit}><label htmlFor="email">Email address</label><input id="email" type="email" autoComplete="email" placeholder="you@example.com" value={email} onChange={(e) => setEmail(e.target.value)} required /><label htmlFor="password">Password</label><div className="password-field"><input id="password" type={showPassword ? 'text' : 'password'} autoComplete="current-password" placeholder="Enter your password" value={password} onChange={(e) => setPassword(e.target.value)} required /><button className="password-toggle" type="button" onClick={() => setShowPassword(!showPassword)} aria-label={showPassword ? 'Hide password' : 'Show password'}>{showPassword ? 'Hide' : 'Show'}</button></div><button type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'} <span aria-hidden="true">↗</span></button><p className="form-message" role="status">{status}</p></form><p className="signup">New to PixelBase? <a href="#signup">Create an account</a></p></AuthShell>;
}

function SignupPage({ onSignedIn }) {
  const [form, setForm] = useState({ email: '', username: '', password: '', confirmPassword: '' }); const [showPassword, setShowPassword] = useState(false); const [showConfirmPassword, setShowConfirmPassword] = useState(false); const [status, setStatus] = useState(''); const [busy, setBusy] = useState(false); const update = (e) => setForm({ ...form, [e.target.name]: e.target.value });
  async function submit(event) { event.preventDefault(); setStatus(''); if (form.password !== form.confirmPassword) { setStatus('Passwords do not match.'); return; } setBusy(true); try { const response = await fetch('/api/v1/auth/register', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(form) }); if (!response.ok) throw new Error(await parseError(response, 'Unable to create your account.')); const login = await fetch('/api/v1/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ username: form.email, password: form.password }) }); if (!login.ok) throw new Error(await parseError(login, 'Account created, but automatic sign-in failed.')); onSignedIn(await login.json()); } catch (error) { setStatus(error.message || 'Something went wrong. Please try again.'); } finally { setBusy(false); } }
  return <AuthShell eyebrow="Join the community" title={<>Make space for<br /><em>your story.</em></>} subcopy="Create your PixelBase account and start sharing."><form className="login-form" onSubmit={submit}><label htmlFor="signup-email">Email address</label><input id="signup-email" name="email" type="email" autoComplete="email" value={form.email} onChange={update} required /><label htmlFor="username">Username</label><input id="username" name="username" type="text" autoComplete="username" value={form.username} onChange={update} required /><label htmlFor="signup-password">Password</label><div className="password-field"><input id="signup-password" name="password" type={showPassword ? 'text' : 'password'} autoComplete="new-password" minLength="8" value={form.password} onChange={update} required /><button className="password-toggle" type="button" onClick={() => setShowPassword(!showPassword)} aria-label={showPassword ? 'Hide password' : 'Show password'}>{showPassword ? 'Hide' : 'Show'}</button></div><label htmlFor="confirm-password">Confirm password</label><div className="password-field"><input id="confirm-password" name="confirmPassword" type={showConfirmPassword ? 'text' : 'password'} autoComplete="new-password" minLength="8" value={form.confirmPassword} onChange={update} required /><button className="password-toggle" type="button" onClick={() => setShowConfirmPassword(!showConfirmPassword)} aria-label={showConfirmPassword ? 'Hide password confirmation' : 'Show password confirmation'}>{showConfirmPassword ? 'Hide' : 'Show'}</button></div><button type="submit" disabled={busy}>{busy ? 'Creating account…' : 'Create account'} <span aria-hidden="true">↗</span></button><p className="form-message" role="status">{status}</p></form><p className="signup">Already have an account? <a href="#">Sign in</a></p></AuthShell>;
}

function AuthShell({ eyebrow, title, subcopy, children }) { return <main className="page-shell"><section className="login-card"><a className="brand" href="#"><img src="/PixelBase-logo-icon.svg" alt="" /><span>PixelBase</span></a><div className="intro"><p className="eyebrow">{eyebrow}</p><h1>{title}</h1><p className="subcopy">{subcopy}</p></div>{children}</section></main>; }
function HomePage({ auth, onLogout }) { return <main className="home-shell"><div className="home-card"><a className="brand" href="#"><img src="/PixelBase-logo-icon.svg" alt="" /><span>PixelBase</span></a><p className="eyebrow">Home</p><h1>Hello, <em>{auth.username || 'there'}.</em></h1><p className="subcopy">Your PixelBase space is ready.</p><button type="button" onClick={onLogout}>Log out</button></div></main>; }
export default App;
