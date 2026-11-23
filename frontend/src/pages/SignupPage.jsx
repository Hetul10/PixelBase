import { useState } from 'react';
import { AuthShell } from '../components/AuthShell';
import { FormMessage, PasswordField, SubmitButton, TextField } from '../components/FormField';
import { register } from '../services/auth';
import './AuthForm.css';

const INITIAL_FORM = { email: '', username: '', password: '', confirmPassword: '' };

export function SignupPage({ onSignedIn }) {
  const [form, setForm] = useState(INITIAL_FORM);
  const [visible, setVisible] = useState({ password: false, confirmPassword: false });
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);

  function update(event) {
    setForm((current) => ({ ...current, [event.target.name]: event.target.value }));
    setStatus('');
  }

  async function submit(event) {
    event.preventDefault();
    setStatus('');

    if (form.password !== form.confirmPassword) {
      setStatus('Passwords do not match.');
      return;
    }

    setBusy(true);
    try {
      onSignedIn(await register(form));
    } catch (error) {
      setStatus(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell eyebrow="Join the community" title={<>Make space for<br /><em>your story.</em></>} subcopy="Create your PixelBase account and start sharing.">
      <form className="login-form" onSubmit={submit}>
        <TextField id="signup-email" name="email" label="Email address" type="email" autoComplete="email" value={form.email} onChange={update} required />
        <TextField id="username" name="username" label="Username" type="text" autoComplete="username" minLength="3" maxLength="30" pattern="[a-zA-Z0-9_.]+" value={form.username} onChange={update} required />
        <PasswordField id="signup-password" name="password" label="Password" autoComplete="new-password" minLength="8" value={form.password} onChange={update} visible={visible.password} onToggle={() => setVisible((current) => ({ ...current, password: !current.password }))} required />
        <PasswordField id="confirm-password" name="confirmPassword" label="Confirm password" autoComplete="new-password" minLength="8" value={form.confirmPassword} onChange={update} visible={visible.confirmPassword} onToggle={() => setVisible((current) => ({ ...current, confirmPassword: !current.confirmPassword }))} required />
        <SubmitButton busy={busy} busyLabel="Creating account...">Create account</SubmitButton>
        <FormMessage>{status}</FormMessage>
      </form>
      <p className="signup">Already have an account? <a href="#">Sign in</a></p>
    </AuthShell>
  );
}
