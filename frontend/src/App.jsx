import { useCallback, useEffect, useLayoutEffect, useState } from 'react';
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

function AuthenticatedApp({ auth, route, previousRoute, onLogout }) {
  const [composerOpen, setComposerOpen] = useState(false);
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [stats, setStats] = useState(null);
  const [statsVersion, setStatsVersion] = useState(0);
  const [postsVersion, setPostsVersion] = useState(0);
  const refreshStats = useCallback(() => setStatsVersion((version) => version + 1), []);
  const refreshPosts = useCallback(() => setPostsVersion((version) => version + 1), []);
  const profileRoute = route === '#profile';
  const postRoute = /^#posts\/([1-9]\d*)$/.exec(route);
  const current = profileRoute ? 'profile' : postRoute ? undefined : 'home';

  useLayoutEffect(() => {
    window.scrollTo(0, 0);
  }, [route]);

  useEffect(() => {
    if (!profileRoute) return undefined;
    const controller = new AbortController();
    getProfileStats(auth, controller.signal)
      .then((profileStats) => { if (!controller.signal.aborted) setStats(profileStats); })
      .catch(() => { if (!controller.signal.aborted) setStats(null); });
    return () => controller.abort();
  }, [auth, profileRoute, statsVersion]);

  useEffect(() => {
    const controller = new AbortController();
    getProfile(auth, controller.signal)
      .then((next) => { if (!controller.signal.aborted) setProfile(next); })
      .catch((error) => { if (!controller.signal.aborted) setProfileError(error.message); });
    return () => controller.abort();
  }, [auth]);

  const openComposer = () => setComposerOpen(true);

  const handlePostChange = useCallback((post) => {
    refreshPosts();
    if (post.status === 'published') refreshStats();
  }, [refreshPosts, refreshStats]);

  function handlePostDeleted() {
    refreshPosts();
    refreshStats();
    window.location.hash = '#profile';
  }

  return (
    <div className="authenticated-app">
      <AppNavigation current={current} onCreatePost={openComposer} onLogout={onLogout} />
      {profileRoute ? (
        <ProfilePage
          auth={auth}
          onLogout={onLogout}
          stats={stats}
          profile={profile}
          profileError={profileError}
          onProfileChange={setProfile}
          postsVersion={postsVersion}
          onPostPublished={refreshStats}
        />
      ) : postRoute ? (
        <PostPage
          key={postRoute[1]}
          auth={auth}
          postId={postRoute[1]}
          ownerId={profile?.id}
          fromProfile={previousRoute === '#profile'}
          onDeleted={handlePostDeleted}
        />
      ) : (
        <HomePage />
      )}
      <AppNavigation mobile current={current} onCreatePost={openComposer} />
      {composerOpen && (
        <CreatePostDialog
          auth={auth}
          username={profile?.username}
          avatarUrl={profile?.avatar_url}
          onPostChange={handlePostChange}
          onDismiss={() => setComposerOpen(false)}
        />
      )}
    </div>
  );
}

function App() {
  const { auth, isLoading, restoreError, retryRestore, signIn, signOut } = useAuth();
  const { route, previousRoute } = useHashRoute();
  const isSignup = route === '#signup';

  if (isLoading) return <main className="page-shell"><p role="status">Loading…</p></main>;
  if (restoreError) {
    return (
      <main className="page-shell">
        <p role="alert">Could not restore your session. Try again to reconnect.</p>
        <button className="ui-button ui-button--primary" type="button" onClick={retryRestore}>Try again</button>
      </main>
    );
  }
  if (auth) return <AuthenticatedApp auth={auth} route={route} previousRoute={previousRoute} onLogout={signOut} />;
  return isSignup ? <SignupPage onSignedIn={signIn} /> : <LoginPage onSignedIn={signIn} />;
}

export default App;
