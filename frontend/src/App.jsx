import { useCallback, useEffect, useState } from 'react';
import { AppNavigation } from './components/AppNavigation';
import { CreatePostDialog } from './components/CreatePostDialog';
import { useAuth } from './hooks/useAuth';
import { useHashRoute } from './hooks/useHashRoute';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import { SignupPage } from './pages/SignupPage';
import { ProfilePage } from './pages/ProfilePage';
import { PostPage } from './pages/PostPage';
import { getProfile, getProfileStats } from './services/profile';

function AuthenticatedApp({ auth, route, onLogout }) {
  const [composerOpen, setComposerOpen] = useState(false);
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [stats, setStats] = useState(null);
  const [statsVersion, setStatsVersion] = useState(0);
  const refreshStats = useCallback(() => setStatsVersion((version) => version + 1), []);
  const profileRoute = route === '#profile';
  const postRoute = /^#posts\/([1-9]\d*)$/.exec(route);
  const current = profileRoute ? 'profile' : postRoute ? undefined : 'home';

  useEffect(() => {
    const controller = new AbortController();
    getProfileStats(auth, controller.signal)
      .then((profileStats) => { if (!controller.signal.aborted) setStats(profileStats); })
      .catch(() => { if (!controller.signal.aborted) setStats(null); });
    return () => controller.abort();
  }, [auth, route, statsVersion]);

  useEffect(() => {
    const controller = new AbortController();
    getProfile(auth, controller.signal)
      .then((next) => { if (!controller.signal.aborted) setProfile(next); })
      .catch((error) => { if (!controller.signal.aborted) setProfileError(error.message); });
    return () => controller.abort();
  }, [auth]);

  const openComposer = () => setComposerOpen(true);

  return (
    <div className="authenticated-app">
      {profileRoute ? (
        <ProfilePage auth={auth} onLogout={onLogout} stats={stats} profile={profile} profileError={profileError} onProfileChange={setProfile} />
      ) : postRoute ? (
        <PostPage key={postRoute[1]} auth={auth} postId={postRoute[1]} />
      ) : (
        <HomePage onLogout={onLogout} onCreatePost={openComposer} stats={stats} profile={profile} profileError={profileError} />
      )}
      <AppNavigation mobile current={current} onCreatePost={openComposer} />
      {composerOpen && (
        <CreatePostDialog
          auth={auth}
          username={profile?.username}
          avatarUrl={profile?.avatar_url}
          onPublished={refreshStats}
          onDismiss={() => setComposerOpen(false)}
        />
      )}
    </div>
  );
}

function App() {
  const { auth, isLoading, signIn, signOut } = useAuth();
  const route = useHashRoute();
  const isSignup = route === '#signup';

  if (isLoading) return <main className="page-shell"><p>Loading…</p></main>;
  if (auth) return <AuthenticatedApp auth={auth} route={route} onLogout={signOut} />;
  return isSignup ? <SignupPage onSignedIn={signIn} /> : <LoginPage onSignedIn={signIn} />;
}

export default App;
