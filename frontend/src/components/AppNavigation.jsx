import { Brand } from './Brand';
import './AppNavigation.css';

const iconPaths = {
  home: 'm4 11 8-7 8 7v9H4z M9 20v-5h6v5',
  create: 'M8 3.5h8A4.5 4.5 0 0 1 20.5 8v8a4.5 4.5 0 0 1-4.5 4.5H8A4.5 4.5 0 0 1 3.5 16V8A4.5 4.5 0 0 1 8 3.5Z M12 8v8 M8 12h8',
  profile: 'M15.2 8a3.2 3.2 0 1 1-6.4 0 3.2 3.2 0 0 1 6.4 0 M5.5 20c.7-3.5 2.8-5.2 6.5-5.2s5.8 1.7 6.5 5.2',
  logout: 'M10 4H5v16h5 M10 12h10m-4-4 4 4-4 4',
};

function NavigationIcon({ name }) {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={iconPaths[name]} />
    </svg>
  );
}

export function AppNavigation({ mobile = false, current, onCreatePost, onLogout }) {
  const itemClass = mobile ? 'mobile-nav-item' : 'nav-item';
  const profileLabel = mobile ? 'Profile' : 'My profile';

  const navigation = (
    <nav className={mobile ? 'mobile-navigation' : 'sidebar-navigation'} aria-label={mobile ? 'Mobile navigation' : 'Workspace navigation'}>
      <a className={itemClass} href="#" aria-label="Home" aria-current={current === 'home' ? 'page' : undefined}>
        <NavigationIcon name="home" /><span>Home</span>
      </a>
      <button className={itemClass} type="button" aria-label="Create post" onClick={onCreatePost}>
        <NavigationIcon name="create" /><span>Create post</span>
      </button>
      <a className={itemClass} href="#profile" aria-label={profileLabel} aria-current={current === 'profile' ? 'page' : undefined}>
        <NavigationIcon name="profile" /><span>{profileLabel}</span>
      </a>
    </nav>
  );

  if (mobile) return navigation;

  return (
    <aside className="app-sidebar">
      <Brand />
      {navigation}
      <button className="nav-item sidebar-logout" type="button" aria-label="Log out" onClick={onLogout}>
        <NavigationIcon name="logout" /><span>Log out</span>
      </button>
    </aside>
  );
}
