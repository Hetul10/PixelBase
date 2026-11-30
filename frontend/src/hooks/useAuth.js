import { useCallback, useEffect, useState } from 'react';
import { clearAuth, logout, readAuth, restoreAuth, saveAuth } from '../services/auth';

export function useAuth() {
  const [auth, setAuth] = useState(readAuth);
  const [isLoading, setIsLoading] = useState(() => Boolean(auth));
  const [restoreError, setRestoreError] = useState(false);
  const [restoreAttempt, setRestoreAttempt] = useState(0);

  useEffect(() => {
    const savedAuth = readAuth();
    if (!savedAuth) {
      setIsLoading(false);
      return undefined;
    }

    let active = true;
    restoreAuth(savedAuth)
      .then((nextAuth) => {
        if (!active) return;
        saveAuth(nextAuth);
        setAuth(nextAuth);
      })
      .catch((error) => {
        if (!active) return;
        if (error.status === 401) {
          clearAuth();
          setAuth(null);
        } else {
          setRestoreError(true);
        }
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });

    return () => { active = false; };
  }, [restoreAttempt]);

  const retryRestore = useCallback(() => {
    setRestoreError(false);
    setIsLoading(true);
    setRestoreAttempt((attempt) => attempt + 1);
  }, []);

  const signIn = useCallback((nextAuth) => { saveAuth(nextAuth); setAuth(nextAuth); window.location.hash = ''; }, []);
  const signOut = useCallback(async () => { const savedAuth = readAuth(); if (savedAuth) await logout(savedAuth); clearAuth(); setAuth(null); }, []);
  return { auth, isLoading, restoreError, retryRestore, signIn, signOut };
}
