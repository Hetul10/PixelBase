import { useEffect, useState } from 'react';
import { Brand } from '../components/Brand';
import { getProfile, updateProfile } from '../services/profile';
import './ProfilePage.css';

function initials(username) { return (username || 'PB').slice(0, 2).toUpperCase(); }

export function ProfilePage({ auth }) {
  const [profile, setProfile] = useState(null);
  const [form, setForm] = useState({ username: '', bio: '' });
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getProfile(auth).then((nextProfile) => {
      setProfile(nextProfile);
      setForm({ username: nextProfile.username, bio: nextProfile.bio || '' });
    }).catch((error) => setStatus(error.message));
  }, [auth]);

  function updateField(event) {
    setForm((current) => ({ ...current, [event.target.name]: event.target.value }));
    setStatus('');
  }

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setStatus('');
    try {
      const nextProfile = await updateProfile(auth, form);
      setProfile(nextProfile);
      setForm({ username: nextProfile.username, bio: nextProfile.bio || '' });
      setStatus('Profile saved.');
    } catch (error) { setStatus(error.message); } finally { setBusy(false); }
  }

  return <main className="app-shell profile-app"><header className="topbar"><Brand /><a className="profile-home-link" href="#">Back to home <span>→</span></a></header><div className="profile-layout"><section className="profile-hero"><div className="profile-avatar">{initials(profile?.username)}</div><p className="eyebrow">Public profile</p><h1>{profile?.username ? `@${profile.username}` : 'Your profile'}</h1><p className="profile-intro">A little corner of PixelBase that is entirely yours.</p><div className="profile-stats"><div><strong>01</strong><span>Profile</span></div><div><strong>00</strong><span>Posts</span></div><div><strong>00</strong><span>Followers</span></div></div></section><section className="edit-panel"><div className="panel-heading"><div><p className="card-kicker">Profile settings</p><h2>Make it yours.</h2></div><span className="edit-mark">✦</span></div>{profile ? <form className="profile-form" onSubmit={submit}><label htmlFor="profile-username">Username</label><div className="input-prefix"><span>@</span><input id="profile-username" name="username" value={form.username} onChange={updateField} minLength="3" maxLength="30" pattern="[a-zA-Z0-9_.]+" required /></div><label htmlFor="profile-bio">Bio <small>Optional</small></label><textarea id="profile-bio" name="bio" value={form.bio} onChange={updateField} maxLength="150" rows="5" placeholder="What are you making space for?" /><p className="bio-count">{form.bio.length} / 150</p><button type="submit" disabled={busy}>{busy ? 'Saving...' : 'Save changes'} <span>→</span></button><p className={`form-message ${status === 'Profile saved.' ? 'success' : ''}`} role="status">{status}</p></form> : <p className="profile-status">{status || 'Loading profile...'}</p>}</section></div></main>;
}
