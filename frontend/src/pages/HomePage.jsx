import { useEffect, useRef, useState } from 'react';
import { Brand } from '../components/Brand';
import { AppNavigation } from '../components/AppNavigation';
import './HomePage.css';

function Avatar({ label = 'PB', image, large = false }) {
  return (
    <div className={`avatar ${large ? 'avatar-large' : ''}`}>
      {image ? <img src={image} alt="" /> : label.slice(0, 2).toUpperCase()}
    </div>
  );
}

function SparkleIcon() {
  return <svg className="empty-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m12 3 1.6 6.4L20 11l-6.4 1.6L12 19l-1.6-6.4L4 11l6.4-1.6L12 3Z" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" /></svg>;
}

function formatToday() {
  return new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'long', day: 'numeric' }).format(new Date());
}

function ActivityCard({ stats }) {
  return (
    <article className="activity-card">
      <div className="card-heading">
        <div>
          <p className="card-kicker">At a glance</p>
          <h2>Your space</h2>
        </div>
        <span className="status-dot">Live</span>
      </div>
      <div className="stat-row">
        <strong>{stats?.post_count ?? '—'}</strong>
        <span>Posts</span>
      </div>
      {stats?.post_count === 0 && (
        <div className="empty-state">
          <SparkleIcon />
          <p>Your first post will<br />live here.</p>
        </div>
      )}
    </article>
  );
}

export function HomePage({ onLogout, onCreatePost, stats, profile, profileError }) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsMenuRef = useRef(null);
  const profileLoading = !profile && !profileError;

  useEffect(() => {
    if (!settingsOpen) return undefined;

    function dismissMenu(event) {
      if (!settingsMenuRef.current?.contains(event.target)) setSettingsOpen(false);
    }

    function dismissOnEscape(event) {
      if (event.key === 'Escape') setSettingsOpen(false);
    }

    document.addEventListener('pointerdown', dismissMenu);
    document.addEventListener('keydown', dismissOnEscape);
    return () => {
      document.removeEventListener('pointerdown', dismissMenu);
      document.removeEventListener('keydown', dismissOnEscape);
    };
  }, [settingsOpen]);

  const username = profile?.username;

  return (
    <main className="app-shell">
      <header className="topbar">
        <Brand />
        <div className="topbar-actions">
          <div className="settings-menu" ref={settingsMenuRef}>
            <button className="topbar-avatar" type="button" onClick={() => setSettingsOpen((open) => !open)} aria-label="Open account menu" aria-expanded={settingsOpen}>
              <Avatar label={username} image={profile?.avatar_url} />
            </button>
            {settingsOpen && (
              <div className="settings-dropdown">
                <a href="#profile" onClick={() => setSettingsOpen(false)}>Edit profile</a>
                <button type="button" onClick={onLogout}>Log out</button>
              </div>
            )}
          </div>
        </div>
      </header>

      <div className="app-layout">
        <aside className="sidebar">
          <p className="sidebar-label">Workspace</p>
          <AppNavigation current="home" onCreatePost={onCreatePost} />
          <p className="sidebar-note"><span aria-hidden="true">✦</span>Your place to share<br />what matters.</p>
        </aside>

        <section className="home-content">
          <div className="welcome-row">
            <div>
              <p className="eyebrow">{formatToday()}</p>
              <h1>Make space for<br /><em>what matters.</em></h1>
              {profileLoading && <p className="home-subcopy">Loading your profile...</p>}
              {profileError && <p className="home-subcopy">We could not load your profile.</p>}
              {!profileLoading && !profileError && <p className="home-subcopy">Welcome back, @{username}. Your creative corner is ready when you are.</p>}
            </div>
            <a className="hero-avatar-link" href="#profile" aria-label="Open your profile">
              <Avatar label={username} image={profile?.avatar_url} large />
            </a>
          </div>
          <ActivityCard stats={stats} />
        </section>
      </div>
    </main>
  );
}
