import { useState } from 'react';
import { AuthShell } from '../components/AuthShell';
import { PasswordToggle } from '../components/PasswordToggle';
import { login } from '../services/auth';
import './AuthForm.css';
export function LoginPage({ onSignedIn }) {
  const [identifier, setIdentifier] = useState(''); const [password, setPassword] = useState(''); const [showPassword, setShowPassword] = useState(false); const [status, setStatus] = useState(''); const [busy, setBusy] = useState(false);
  async function submit(event) { event.preventDefault(); setStatus(''); setBusy(true); try { onSignedIn(await login(identifier, password)); } catch (error) { setStatus(error.message); } finally { setBusy(false); } }
  return <AuthShell variant="compact" eyebrow="Welcome back" title={<>Sign in to<br /><em>PixelBase.</em></>} subcopy="Keep sharing the moments that matter."><form className="login-form" onSubmit={submit}><label htmlFor="identifier">Email or username</label><input id="identifier" type="text" autoComplete="username" placeholder="you@example.com or username" value={identifier} onChange={(event) => setIdentifier(event.target.value)} required /><label htmlFor="password">Password</label><div className="password-field"><input id="password" type={showPassword ? 'text' : 'password'} autoComplete="current-password" placeholder="Enter your password" value={password} onChange={(event) => setPassword(event.target.value)} required /><PasswordToggle visible={password.length > 0} shown={showPassword} onClick={() => setShowPassword(!showPassword)} label="password" /></div><button type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'} <span aria-hidden="true">↗</span></button><p className="form-message" role="status">{status}</p></form><p className="signup">New to PixelBase? <a href="#signup">Create an account</a></p></AuthShell>;
}
