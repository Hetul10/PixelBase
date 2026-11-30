import { useEffect, useRef, useState } from 'react';
import { deletePost, getPost, postImageUrl } from '../services/posts';
import './PostPage.css';

export function PostPage({ auth, postId, ownerId, fromProfile = false, onDeleted }) {
  const [post, setPost] = useState(null);
  const [error, setError] = useState('');
  const [errorStatus, setErrorStatus] = useState(null);
  const [imageFailed, setImageFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const confirmRef = useRef(null);
  const deleteControllerRef = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    setPost(null);
    setError('');
    setErrorStatus(null);
    setImageFailed(false);
    getPost(auth, postId, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setPost(result); })
      .catch((requestError) => {
        if (!controller.signal.aborted) {
          setError(requestError.message);
          setErrorStatus(requestError.status ?? null);
        }
      });
    return () => controller.abort();
  }, [auth, postId, attempt]);

  useEffect(() => () => deleteControllerRef.current?.abort(), []);

  useEffect(() => {
    if (!confirmOpen) return undefined;
    const dialog = confirmRef.current;
    dialog?.showModal();
    return () => {
      if (dialog?.open) dialog.close();
    };
  }, [confirmOpen]);

  async function confirmDelete() {
    if (deleteControllerRef.current) return;
    const controller = new AbortController();
    deleteControllerRef.current = controller;
    setDeleting(true);
    setDeleteError('');
    try {
      await deletePost(auth, postId, controller.signal);
      if (controller.signal.aborted) return;
      setConfirmOpen(false);
      onDeleted?.();
    } catch (requestError) {
      if (controller.signal.aborted) return;
      setDeleteError(requestError.status === 404
        ? 'This post is no longer available.'
        : requestError.message || 'Could not delete this post. Try again.');
      if (requestError.status === 404) {
        setPost(null);
        setConfirmOpen(false);
      }
    } finally {
      if (!controller.signal.aborted) setDeleting(false);
      deleteControllerRef.current = null;
    }
  }

  const media = post?.media[0];
  const unavailable = errorStatus === 404 || (deleteError && post === null);
  const isOwner = ownerId != null && post?.author?.id === ownerId;
  const canDelete = isOwner && ['published', 'failed'].includes(post?.status);
  return (
    <main className="post-page">
      {fromProfile && <header className="post-page-header"><a href="#profile">Back to Profile</a></header>}
      {error && !unavailable ? (
        <section className="post-page-state">
          <p className="ui-message" role="alert">{error}</p>
          <button type="button" className="ui-button ui-button--ghost" onClick={() => { setError(''); setAttempt((value) => value + 1); }}>Try again</button>
        </section>
      ) : unavailable ? (
        <section className="post-page-state">
          <h1>Post unavailable</h1>
          <p>This post may have been deleted or is no longer available.</p>
          <a className="ui-button ui-button--primary" href="#profile">Back to Profile</a>
        </section>
      ) : post ? (
        <article className="post-page-card">
          <header className="post-page-card-header">
            <div>
              <h1>@{post.author.username}</h1>
              {post.location_name && <p>{post.location_name}</p>}
            </div>
            {canDelete && <button type="button" className="ui-button ui-button--ghost post-page-delete" onClick={() => { setDeleteError(''); setConfirmOpen(true); }}>Delete post</button>}
          </header>
          {post.status === 'processing' ? (
            <p className="post-page-media-message" role="status">Preparing your photo. It will appear here when it is ready.</p>
          ) : post.status === 'failed' ? (
            <p className="post-page-media-message post-page-media-message--failed" role="status">This photo could not be prepared.</p>
          ) : media && !imageFailed ? (
            <img src={postImageUrl(media.display_url)} alt={`Photo posted by @${post.author.username}`} onError={() => setImageFailed(true)} />
          ) : (
            <p className="post-page-media-message" role="status">This photo could not be displayed.</p>
          )}
          {post.caption && <p className="post-page-caption">{post.caption}</p>}
          {deleteError && <p className="ui-message post-page-feedback" role="alert">{deleteError}</p>}
        </article>
      ) : (
        <p className="post-page-loading" role="status">Loading post…</p>
      )}
      {confirmOpen && (
        <dialog ref={confirmRef} className="post-delete-dialog" aria-labelledby="post-delete-title" aria-describedby="post-delete-description" onCancel={(event) => { event.preventDefault(); if (!deleting) setConfirmOpen(false); }}>
          <h2 id="post-delete-title">Delete this post?</h2>
          <p id="post-delete-description">This will remove the photo from your profile.</p>
          {deleteError && <p className="ui-message" role="alert">{deleteError}</p>}
          <div className="post-delete-actions">
            <button type="button" className="ui-button ui-button--ghost" disabled={deleting} onClick={() => setConfirmOpen(false)}>Cancel</button>
            <button type="button" className="ui-button post-delete-confirm" disabled={deleting} onClick={confirmDelete}>{deleting ? 'Deleting…' : 'Delete post'}</button>
          </div>
        </dialog>
      )}
    </main>
  );
}
