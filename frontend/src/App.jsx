import { useAuth } from './hooks/useAuth';
import { useHashRoute } from './hooks/useHashRoute';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import { SignupPage } from './pages/SignupPage';
import { ProfilePage } from './pages/ProfilePage';

function App() {
  const { auth, isLoading, signIn, signOut } = useAuth();
  const route = useHashRoute();
  const isSignup = route === '#signup';

  if (isLoading) return <main className="page-shell"><p>Loading…</p></main>;
  if (auth) return route === '#profile' ? <ProfilePage auth={auth} /> : <HomePage auth={auth} onLogout={signOut} />;
  return isSignup ? <SignupPage onSignedIn={signIn} /> : <LoginPage onSignedIn={signIn} />;
}

export default App;
