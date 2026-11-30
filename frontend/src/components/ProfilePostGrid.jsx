import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { getPost, listUserPosts, postImageUrl } from '../services/posts';
import './ProfilePostGrid.css';

const MAX_PAGE_SIZE = 50;
const SLOW_THUMBNAIL_MS = 1500;
const REQUEST_TIMEOUT_MS = 12000;

function isTransient(error) {
  return error instanceof TypeError || error.name === 'TimeoutError'
    || error.status === 408 || error.status >= 500;
}

function usePostPages(auth, username) {
  const [page, setPage] = useState({ posts: [], cursor: null });
  const [status, setStatus] = useState('idle');
  const active = useRef(null);
  const pending = useRef(null);

  const loadPage = useCallback(async (params) => {
    if (active.current) return;
    pending.current = params;
    if (!navigator.onLine) {
      setStatus('offline');
      return;
    }

    const controller = new AbortController();
    const { signal } = controller;
    active.current = controller;
    setStatus('loading');
    const request = () => listUserPosts(auth, username, params,
      AbortSignal.any([signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]));

    try {
      let result;
      try {
        result = await request();
      } catch (error) {
        if (signal.aborted || !navigator.onLine || !isTransient(error)) throw error;
        await new Promise((resolve) => window.setTimeout(resolve, 700));
        if (signal.aborted || !navigator.onLine) throw error;
        result = await request();
      }
      if (signal.aborted) return;
      setPage((current) => {
        const posts = new Map(current.posts.map((post) => [post.id, post]));
        for (const post of result.items) posts.set(post.id, post);
        return { posts: [...posts.values()], cursor: result.next_cursor };
      });
      pending.current = null;
      setStatus('ready');
    } catch {
      if (!signal.aborted) setStatus(navigator.onLine ? 'error' : 'offline');
    } finally {
      if (active.current === controller) active.current = null;
    }
  }, [auth, username]);

  useEffect(() => {
    function pause() {
      if (!active.current) return;
      active.current.abort();
      active.current = null;
      setStatus('offline');
    }

    function resume() {
      if (pending.current) loadPage(pending.current);
    }

    window.addEventListener('offline', pause);
    window.addEventListener('online', resume);
    resume();
    return () => {
      window.removeEventListener('offline', pause);
      window.removeEventListener('online', resume);
      active.current?.abort();
      active.current = null;
    };
  }, [loadPage]);

  return { ...page, status, loadPage, retry: () => pending.current && loadPage(pending.current), setPage };
}

function useGridSize(gridRef) {
  const [size, setSize] = useState(null);
  useLayoutEffect(() => {
    const grid = gridRef.current;
    const viewport = window.visualViewport;
    function measure() {
      const { width } = grid.getBoundingClientRect();
      if (!width) return;
      const styles = getComputedStyle(grid);
      const columns = Number(styles.getPropertyValue('--post-columns'));
      const gap = Number.parseFloat(styles.columnGap);
      const tileWidth = (width - (columns - 1) * gap) / columns;
      const navHeight = document.querySelector('.mobile-navigation')?.getBoundingClientRect().height ?? 0;
      const viewportHeight = viewport?.height ?? window.innerHeight;
      const height = Math.max(1, viewportHeight - navHeight);
      const bottomInset = window.innerHeight - height;
      const rowHeight = tileWidth + gap;
      const count = Math.max(1, Math.ceil((height + gap) / rowHeight)) * columns;
      setSize((current) => current && current.count === count && current.height === height
        && current.bottomInset === bottomInset && current.rowHeight === rowHeight
        ? current : { count, height, bottomInset, rowHeight });
    }

    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(grid);
    window.addEventListener('resize', measure);
    viewport?.addEventListener('resize', measure);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', measure);
      viewport?.removeEventListener('resize', measure);
    };
  }, [gridRef]);

  return size;
}

function PhotoTile({ auth, post, imageRequested, onImageLoad, onStatusChange }) {
  const [failedUrl, setFailedUrl] = useState(null);
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);

  const thumbnail = post.media[0]?.thumbnail_url;
  const label = post.status === 'processing' ? 'Processing' : post.status === 'failed' ? 'Upload failed' : null;

  async function checkStatus() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    setError('');
    try {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]);
      const updated = await getPost(auth, post.id, signal);
      if (!controller.signal.aborted) onStatusChange(updated);
    } catch {
      if (!controller.signal.aborted) setError('Could not check this post. Try again.');
    } finally {
      if (!controller.signal.aborted) setChecking(false);
      request.current = null;
    }
  }

  return (
    <li className="profile-post-item">
      <a
        className="profile-post-tile"
        href={`#posts/${post.id}`}
        aria-label={label ? `${label}, open post` : post.caption ? `Open photo, ${post.caption.slice(0, 80)}` : 'Open photo'}
        data-post-thumbnail={thumbnail && !imageRequested ? post.id : undefined}
      >
        {label ? <span className="profile-post-placeholder">{label}</span>
          : !thumbnail || failedUrl === thumbnail ? <span className="profile-post-placeholder">Photo unavailable</span>
          : imageRequested ? (
            <img
              src={postImageUrl(thumbnail)}
              alt=""
              decoding="async"
              onLoad={onImageLoad}
              onError={() => setFailedUrl(thumbnail)}
            />
          ) : null}
      </a>
      {post.status === 'processing' && (
        <button className="profile-post-check" type="button" onClick={checkStatus} disabled={checking}>
          {checking ? 'Checking…' : 'Check status'}
        </button>
      )}
      {error && <span className="profile-post-check-error" role="alert">{error}</span>}
    </li>
  );
}

export function ProfilePostGrid({ revision, ...props }) {
  return <PostGrid key={`${props.username}:${revision}`} {...props} />;
}

function PostGrid({ auth, username, onPublished }) {
  const { posts, cursor, status, loadPage, retry, setPage } = usePostPages(auth, username);
  const grid = useRef(null);
  const sentinel = useRef(null);
  const prefetched = useRef(false);
  const requestedImages = useRef(new Set());
  const [imageIds, setImageIds] = useState(() => new Set());
  const [connection, setConnection] = useState(() => navigator.connection?.saveData ? 'slow' : 'checking');
  const [hasScrolled, setHasScrolled] = useState(false);
  const size = useGridSize(grid);
  const hasRequestedImages = imageIds.size > 0;
  const hasThumbnails = posts.some((post) => Boolean(post.media[0]?.thumbnail_url));

  useEffect(() => {
    if (size && status === 'idle') loadPage({ limit: Math.min(size.count, MAX_PAGE_SIZE) });
  }, [loadPage, size, status]);

  useEffect(() => {
    if (hasScrolled) return undefined;
    function noteScroll() {
      if (window.scrollY > 0) setHasScrolled(true);
    }
    window.addEventListener('scroll', noteScroll, { passive: true });
    return () => window.removeEventListener('scroll', noteScroll);
  }, [hasScrolled]);

  const onImageLoad = useCallback(() => {
    setConnection((current) => current === 'checking' ? 'normal' : current);
  }, []);

  useEffect(() => {
    if (connection !== 'checking' || !hasRequestedImages) return undefined;
    const timer = window.setTimeout(() => setConnection('slow'), SLOW_THUMBNAIL_MS);
    return () => window.clearTimeout(timer);
  }, [connection, hasRequestedImages]);

  useEffect(() => {
    if (!size || posts.length === 0) return undefined;
    const distance = connection === 'normal' ? size.height : connection === 'slow' ? size.rowHeight : 0;
    const observer = new IntersectionObserver((entries) => {
      let changed = false;
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        observer.unobserve(entry.target);
        const id = Number(entry.target.dataset.postThumbnail);
        if (!id) continue;
        requestedImages.current.add(id);
        changed = true;
      }
      if (changed) setImageIds(new Set(requestedImages.current));
    }, { rootMargin: `0px 0px ${distance - size.bottomInset}px 0px` });

    for (const tile of grid.current.querySelectorAll('[data-post-thumbnail]')) observer.observe(tile);
    return () => observer.disconnect();
  }, [connection, posts, size]);

  useEffect(() => {
    const canPrefetch = connection === 'normal' || (connection === 'checking' && !hasThumbnails);
    if (status !== 'ready' || !cursor || !size || prefetched.current || !canPrefetch) return;
    prefetched.current = true;
    loadPage({ cursor, limit: Math.min(2 * size.count, MAX_PAGE_SIZE) });
  }, [connection, cursor, hasThumbnails, loadPage, size, status]);

  useEffect(() => {
    if (status !== 'ready' || !cursor || !size || !sentinel.current) return undefined;
    const distance = connection === 'normal' ? size.height : connection === 'slow' && hasScrolled ? size.height / 2 : 0;
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      loadPage({ cursor, limit: Math.min((connection === 'normal' ? 2 : 1) * size.count, MAX_PAGE_SIZE) });
    }, { rootMargin: `0px 0px ${distance - size.bottomInset}px 0px` });
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [connection, cursor, hasScrolled, loadPage, size, status]);

  function handlePostStatus(updated) {
    setPage((current) => ({
      ...current,
      posts: current.posts.map((post) => post.id === updated.id ? updated : post),
    }));
    if (updated.status === 'published') onPublished?.();
  }

  return (
    <section className="profile-posts" aria-labelledby="profile-posts-title">
      <h2 className="profile-posts-heading" id="profile-posts-title">Posts</h2>
      <ul className="profile-post-grid" ref={grid}>
        {posts.map((post) => (
          <PhotoTile
            key={post.id}
            auth={auth}
            post={post}
            imageRequested={imageIds.has(post.id)}
            onImageLoad={onImageLoad}
            onStatusChange={handlePostStatus}
          />
        ))}
      </ul>
      {cursor && <div className="profile-post-sentinel" ref={sentinel} aria-hidden="true" />}
      {(status === 'idle' || status === 'loading') && (
        <p className="profile-post-loading" role="status">{posts.length ? 'Loading more photos…' : 'Loading your photos…'}</p>
      )}
      {status === 'ready' && !posts.length && (
        <div className="profile-posts-empty">
          <p>No posts yet.</p>
        </div>
      )}
      {status === 'offline' && <p className="profile-post-loading" role="status">You’re offline. Photos will resume when you reconnect.</p>}
      {status === 'error' && (
        <div className="profile-post-retry">
          <p role="alert">{posts.length ? 'Could not load more photos.' : 'Could not load your photos.'}</p>
          <button type="button" className="ui-button ui-button--ghost" onClick={retry}>Retry</button>
        </div>
      )}
    </section>
  );
}

