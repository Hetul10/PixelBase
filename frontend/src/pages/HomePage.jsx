import { Brand } from '../components/Brand';
import './HomePage.css';

function Avatar({ label = 'PB', large = false }) {
  return <div className={`avatar ${large ? 'avatar-large' : ''}`} aria-hidden="true">{label.slice(0, 2).toUpperCase()}</div>;
}

export function HomePage({ auth, onLogout }) {
  return <main className="app-shell">
    <header className="topbar"><Brand /><div className="topbar-actions"><a className="icon-link" href="#profile" aria-label="Open profile">Profile</a><button className="text-button" type="button" onClick={onLogout}>Log out</button><Avatar /></div></header>
    <div className="app-layout">
      <aside className="sidebar"><p className="sidebar-label">Workspace</p><a className="nav-item nav-item-active" href="#"><span>⌂</span> Home</a><a className="nav-item" href="#profile"><span>◎</span> My profile</a><div className="sidebar-spacer" /><p className="sidebar-note">PixelBase is your<br />space to share ideas.</p></aside>
      <section className="home-content"><div className="welcome-row"><div><p className="eyebrow">Tuesday, September 29</p><h1>Make space for<br /><em>what matters.</em></h1><p className="home-subcopy">Your creative corner is ready when you are.</p></div><Avatar label={auth.username || 'PB'} large /></div>
        <div className="home-grid"><article className="feature-card"><div className="feature-icon">✦</div><p className="card-kicker">Your profile</p><h2>Tell people<br />your story.</h2><p>Keep your username and bio up to date so your space feels like you.</p><a className="primary-link" href="#profile">Edit profile <span>→</span></a></article><article className="activity-card"><div className="card-heading"><div><p className="card-kicker">At a glance</p><h2>Your space</h2></div><span className="status-dot">Live</span></div><div className="stat-row"><div><strong>01</strong><span>Profile</span></div><div><strong>00</strong><span>Posts</span></div><div><strong>00</strong><span>Followers</span></div></div><div className="empty-state"><span>✦</span><p>Your first post will<br />live here.</p></div></article></div>
      </section>
    </div>
  </main>;
}
