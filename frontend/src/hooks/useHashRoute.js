import { useEffect, useState } from 'react';

export function useHashRoute() {
  const [location, setLocation] = useState(() => ({ route: window.location.hash, previousRoute: null }));

  useEffect(() => {
    function updateHash() {
      const route = window.location.hash;
      setLocation((current) => current.route === route ? current : { route, previousRoute: current.route });
    }

    window.addEventListener('hashchange', updateHash);
    return () => window.removeEventListener('hashchange', updateHash);
  }, []);

  return location;
}
