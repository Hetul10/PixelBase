import { useEffect, useState } from 'react';
import { Brand } from '../components/Brand';
import { getProfile } from '../services/profile';
import './HomePage.css';

function Avatar({ label = 'PB', image, large = false }) { return <div className={`avatar ${large ? 'avatar-large' : ''}`}>{image ? <img src={image} alt="" /> : label.slice(0, 2).toUpperCase()}</div>; }

export function HomePage({ auth, onLogout }) {
  const [profile, setProfile] = useState(null); const [settingsOpen, setSettingsOpen] = useState(false);
  useEffect(() => { getProfile(auth).then(setProfile).catch(() => undefined); }, [auth]);
  const username = profile?.username || auth.username || 'there';
  return <main className="app-shell"><header className="topbar"><Brand /><div className="topbar-actions"><div className="settings-menu"><button className="topbar-avatar" type="button" onClick={() => setSettingsOpen((open) => !open)} aria-label="Open account menu" aria-expanded={settingsOpen}><Avatar label={username} image={profile?.avatar_url} /></button>{settingsOpen && <div className="settings-dropdown"><a href="#profile" onClick={() => setSettingsOpen(false)}>Edit profile</a><button type="button" onClick={onLogout}>Log out</button></div>}</div></div></header><p className="phase-label">Phase 1 <span>·</span> Profile foundation</p><div className="app-layout"><aside className="sidebar"><p className="sidebar-label">Workspace</p><a className="nav-item active" href="#">⌂ <span>Home</span></a><a className="nav-item" href="#profile">◎ <span>My profile</span></a><p className="sidebar-note">PixelBase is your<br />space to share ideas.</p></aside><section className="home-content"><div className="welcome-row"><div><p className="eyebrow">Tuesday, September 29</p><h1>Make space for<br /><em>what matters.</em></h1><p className="home-subcopy">Welcome back, @{username}. Your creative corner is ready when you are.</p></div><a className="hero-avatar-link" href="#profile" aria-label="Open your profile"><Avatar label={username} image={profile?.avatar_url} large /></a></div><article className="activity-card"><div className="card-heading"><div><p className="card-kicker">At a glance</p><h2>Your space</h2></div><span className="status-dot">Live</span></div><div className="stat-row"><div><strong>01</strong><span>Profile</span></div><div><strong>00</strong><span>Posts</span></div><div><strong>00</strong><span>Followers</span></div></div><div className="empty-state">✦<p>Your first post will<br />live here.</p></div></article></section></div></main>;
}
