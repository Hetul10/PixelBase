import { useAuth } from './hooks/useAuth';
import { useHashRoute } from './hooks/useHashRoute';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import { SignupPage } from './pages/SignupPage';

function App() {
  const { auth, isLoading, signIn, signOut } = useAuth();
  const isSignup = useHashRoute() === '#signup';

  if (isLoading) return <main className="page-shell"><p>Loading…</p></main>;
  if (auth) return <HomePage auth={auth} onLogout={signOut} />;
  return isSignup ? <SignupPage onSignedIn={signIn} /> : <LoginPage onSignedIn={signIn} />;
}

export default App;
