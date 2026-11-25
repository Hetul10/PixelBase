import { useEffect, useState } from 'react';
import { Brand } from '../components/Brand';
import { getPost, postImageUrl } from '../services/posts';
import './PostPage.css';

export function PostPage({ auth, postId }) {
  const [post, setPost] = useState(null);
  const [error, setError] = useState('');
  const [imageFailed, setImageFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    getPost(auth, postId, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setPost(result); })
      .catch((requestError) => { if (!controller.signal.aborted) setError(requestError.message); });
    return () => controller.abort();
  }, [auth, postId, attempt]);

  const media = post?.media[0];

  return (
    <main className="post-page">
      <header className="post-page-header">
        <Brand />
        <a href="#">Back to Home</a>
      </header>
      {error ? (
        <div>
          <p className="ui-message" role="alert">{error}</p>
          <button type="button" className="ui-button ui-button--ghost" onClick={() => { setError(''); setAttempt((value) => value + 1); }}>Try again</button>
        </div>
      ) : post ? (
        <article className="post-page-card">
          <header>
            <h1>@{post.author.username}</h1>
            {post.location_name && <p>{post.location_name}</p>}
          </header>
          {media && !imageFailed ? (
            <img src={postImageUrl(media.display_url)} alt={`Photo posted by @${post.author.username}`} onError={() => setImageFailed(true)} />
          ) : (
            <p className="post-page-media-message" role="status">
              {post.status === 'processing' ? 'Preparing your photo…' : 'This photo could not be displayed.'}
            </p>
          )}
          {post.caption && <p className="post-page-caption">{post.caption}</p>}
        </article>
      ) : (
        <p role="status">Loading post…</p>
      )}
    </main>
  );
}
