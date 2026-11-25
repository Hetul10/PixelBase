import { useEffect, useState } from 'react';
import { AppNavigation } from './components/AppNavigation';
import { CreatePostDialog } from './components/CreatePostDialog';
import { useAuth } from './hooks/useAuth';
import { useHashRoute } from './hooks/useHashRoute';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import { SignupPage } from './pages/SignupPage';
import { ProfilePage } from './pages/ProfilePage';
import { PostPage } from './pages/PostPage';
import { getProfile } from './services/profile';

function AuthenticatedApp({ auth, route, onLogout }) {
  const [composerProfile, setComposerProfile] = useState(null);
  const profileRoute = route === '#profile';
  const postRoute = /^#posts\/([1-9]\d*)$/.exec(route);
  const current = profileRoute ? 'profile' : postRoute ? undefined : 'home';
  const needsComposerProfile = composerProfile !== null && !composerProfile.username;

  useEffect(() => {
    if (!needsComposerProfile) return undefined;
    let active = true;
    getProfile(auth).then((profile) => {
      if (active) setComposerProfile(profile);
    }).catch(() => {});
    return () => { active = false; };
  }, [auth, needsComposerProfile]);

  function openComposer(profile) {
    setComposerProfile(profile || {});
  }

  return (
    <div className="authenticated-app">
      {profileRoute ? (
        <ProfilePage auth={auth} onLogout={onLogout} />
      ) : postRoute ? (
        <PostPage key={postRoute[1]} auth={auth} postId={postRoute[1]} />
      ) : (
        <HomePage auth={auth} onLogout={onLogout} onCreatePost={openComposer} />
      )}
      <AppNavigation mobile current={current} onCreatePost={() => openComposer()} />
      {composerProfile && (
        <CreatePostDialog
          auth={auth}
          username={composerProfile.username || auth.username}
          avatarUrl={composerProfile.avatar_url}
          onDismiss={() => setComposerProfile(null)}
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
