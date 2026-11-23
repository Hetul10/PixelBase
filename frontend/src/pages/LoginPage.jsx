import { useState } from 'react';
import { AuthShell } from '../components/AuthShell';
import { FormMessage, PasswordField, SubmitButton, TextField } from '../components/FormField';
import { login } from '../services/auth';
import './AuthForm.css';

export function LoginPage({ onSignedIn }) {
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);

  function updateIdentifier(event) {
    setIdentifier(event.target.value);
    setStatus('');
  }

  function updatePassword(event) {
    setPassword(event.target.value);
    setStatus('');
  }

  async function submit(event) {
    event.preventDefault();
    setStatus('');
    setBusy(true);

    try {
      onSignedIn(await login(identifier, password));
    } catch (error) {
      setStatus(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell variant="compact" eyebrow="Welcome back" title={<>Sign in to<br /><em>PixelBase.</em></>} subcopy="Keep sharing the moments that matter.">
      <form className="login-form" onSubmit={submit}>
        <TextField id="identifier" label="Email or username" type="text" autoComplete="username" placeholder="you@example.com or username" value={identifier} onChange={updateIdentifier} required />
        <PasswordField id="password" label="Password" autoComplete="current-password" placeholder="Enter your password" value={password} onChange={updatePassword} visible={showPassword} onToggle={() => setShowPassword((shown) => !shown)} required />
        <SubmitButton busy={busy} busyLabel="Signing in...">Sign in</SubmitButton>
        <FormMessage>{status}</FormMessage>
      </form>
      <p className="signup">New to PixelBase? <a href="#signup">Create an account</a></p>
    </AuthShell>
  );
}
