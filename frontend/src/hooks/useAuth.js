import { useCallback, useEffect, useState } from 'react';
import { clearAuth, logout, readAuth, refreshAccessToken, saveAuth } from '../services/auth';
export function useAuth() {
  const [auth, setAuth] = useState(readAuth); const [isLoading, setIsLoading] = useState(() => Boolean(readAuth()));
  useEffect(() => { const savedAuth = readAuth(); if (!savedAuth) return; refreshAccessToken(savedAuth.refresh_token).then((nextAuth) => { saveAuth(nextAuth); setAuth(nextAuth); }).catch(() => { clearAuth(); setAuth(null); }).finally(() => setIsLoading(false)); }, []);
  const signIn = useCallback((nextAuth) => { saveAuth(nextAuth); setAuth(nextAuth); window.location.hash = ''; }, []);
  const signOut = useCallback(async () => { const savedAuth = readAuth(); if (savedAuth) await logout(savedAuth); clearAuth(); setAuth(null); }, []);
  return { auth, isLoading, signIn, signOut };
}
