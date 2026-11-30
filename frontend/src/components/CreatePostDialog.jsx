import { useEffect, useRef, useState } from 'react';
import { createPhotoPost, getPost, postImageUrl } from '../services/posts';
import { initials } from '../utils/avatar';
import './CreatePostDialog.css';

const photoTypes = ['image/jpeg', 'image/png', 'image/webp'];
const photoAccept = photoTypes.join(',');

function PhotoIcon() {
  return (
    <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <rect x="3" y="3" width="18" height="18" rx="3" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <path d="m3 17 5-5 4 4 4-5 5 6" strokeLinejoin="round" />
    </svg>
  );
}

export function CreatePostDialog({ auth, username, avatarUrl, onDismiss, onPostChange }) {
  const dialogRef = useRef(null);
  const inputRef = useRef(null);
  const uploadRef = useRef(null);
  const keyRef = useRef(null);
  const [photo, setPhoto] = useState(null);
  const [preview, setPreview] = useState('');
  const [caption, setCaption] = useState('');
  const [location, setLocation] = useState('');
  const [locationOpen, setLocationOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');
  const [post, setPost] = useState(null);
  const [statusError, setStatusError] = useState('');
  const [statusAttempt, setStatusAttempt] = useState(0);
  const processing = post?.status === 'processing';
  const published = post?.status === 'published';
  const processingId = processing ? post.id : null;
  useEffect(() => {
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => {
      uploadRef.current?.abort();
      dialog.close();
    };
  }, []);

  useEffect(() => {
    if (!photo) return undefined;
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photo]);

  useEffect(() => {
    if (processingId === null) return undefined;
    const controller = new AbortController();
    const deadline = Date.now() + 45000;
    let timer;

    async function checkStatus() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
        const updatedPost = await getPost(auth, processingId, signal);
        if (controller.signal.aborted) return;
        if (updatedPost.status !== 'processing') {
          setPost(updatedPost);
          onPostChange(updatedPost);
          if (updatedPost.status !== 'published') {
            keyRef.current = null;
            setError('Your photo could not be prepared. Try again or choose another photo.');
          }
          return;
        }
        if (Date.now() < deadline) {
          timer = window.setTimeout(checkStatus, 2000);
          return;
        }
        setStatusError('Your photo is taking longer than usual. Check again for an update.');
      } catch {
        if (!controller.signal.aborted) setStatusError('Could not check your post. Try checking again.');
      }
    }

    checkStatus();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [auth, onPostChange, processingId, statusAttempt]);

  function selectPhoto(files) {
    if (!files.length) return;
    const [file] = files;
    if (files.length !== 1 || !(photoTypes.includes(file.type) || (!file.type && /\.(jpe?g|png|webp)$/i.test(file.name)))) {
      setError('Choose one JPEG, PNG, or WebP photo.');
      return;
    }
    keyRef.current = null;
    setPhoto(file);
    setError('');
  }

  function updateText(setValue, value) {
    keyRef.current = null;
    setError('');
    setValue(value);
  }

  async function publish(event) {
    event.preventDefault();
    if (!photo || uploadRef.current || processing || published) return;
    const controller = new AbortController();
    const timeout = AbortSignal.timeout(60000);
    uploadRef.current = controller;
    setUploading(true);
    setError('');
    setStatusError('');

    try {
      keyRef.current ??= Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
      const nextPost = await createPhotoPost(auth, {
        photo, caption, location, key: keyRef.current,
      }, AbortSignal.any([controller.signal, timeout]));
      if (!controller.signal.aborted) {
        setPost(nextPost);
        onPostChange(nextPost);
      }
    } catch (requestError) {
      if (!controller.signal.aborted) {
        const message = timeout.aborted ? 'The upload timed out. Try again to finish publishing.' : requestError.message;
        setError(message === 'Failed to fetch' ? 'Could not reach PixelBase. Check your connection and try again.' : message);
      }
    } finally {
      uploadRef.current = null;
      if (!controller.signal.aborted) setUploading(false);
    }
  }

  function dismiss() {
    if (!uploading) onDismiss();
  }

  const displayUrl = published && post.media[0]?.display_url;

  return (
    <dialog
      ref={dialogRef}
      className="create-post"
      aria-labelledby="create-post-title"
      onCancel={(event) => { event.preventDefault(); dismiss(); }}
    >
      <form className="create-post-form" onSubmit={publish}>
        <header className="create-post-header">
          <h2 id="create-post-title">Create post</h2>
          <button type="button" className="ui-button ui-button--ghost create-post-close" aria-label="Close" disabled={uploading} onClick={dismiss}>×</button>
        </header>

        <input
          ref={inputRef}
          type="file"
          accept={photoAccept}
          hidden
          onChange={(event) => {
            selectPhoto(event.target.files);
            event.target.value = '';
          }}
        />

        {processing || published ? (
          <div className="create-post-content create-post-status" role="status">
            <img src={displayUrl ? postImageUrl(displayUrl) : preview} alt="Your post photo" />
            <span className={published ? 'create-post-check' : 'create-post-spinner'} aria-hidden="true">{published ? '✓' : ''}</span>
            <h3>{published ? 'Post published' : 'Preparing your photo'}</h3>
            {processing && <p>{statusError || 'Your post will appear when your photo is ready.'}</p>}
          </div>
        ) : photo ? (
          <div className="create-post-content create-post-composer">
            <div className="create-post-media">
              <img src={preview || undefined} alt="Selected photo preview" />
              <button type="button" className="ui-button ui-button--ghost" disabled={uploading} onClick={() => inputRef.current.click()}>Change photo</button>
            </div>
            <div className="create-post-fields">
              {username && (
                <div className="create-post-author">
                  <span className="create-post-avatar" aria-hidden="true">{avatarUrl ? <img src={avatarUrl} alt="" /> : initials(username)}</span>
                  <strong>@{username}</strong>
                </div>
              )}
              <label className="ui-label" htmlFor="post-caption">Caption <span>(optional)</span></label>
              <textarea id="post-caption" className="ui-field" rows={4} maxLength={2200} placeholder="Write a caption…" value={caption} disabled={uploading} onChange={(event) => updateText(setCaption, event.target.value)} />
              {locationOpen ? (
                <>
                  <label className="ui-label" htmlFor="post-location">Location <span>(optional)</span></label>
                  <input id="post-location" className="ui-field" maxLength={100} value={location} disabled={uploading} onChange={(event) => updateText(setLocation, event.target.value)} />
                </>
              ) : (
                <button type="button" className="ui-button ui-button--ghost create-post-location" disabled={uploading} onClick={() => setLocationOpen(true)}>+ Add location</button>
              )}
              {error && <p className="ui-message" role="alert">{error}</p>}
            </div>
          </div>
        ) : (
          <div className="create-post-content">
            <div
              className="create-post-drop"
              onDragOver={(event) => event.preventDefault()}
              onDrop={(event) => { event.preventDefault(); selectPhoto(event.dataTransfer.files); }}
            >
              <PhotoIcon />
              <h3>Drop a photo here</h3>
              <p>JPEG, PNG, or WebP</p>
              <button type="button" className="ui-button ui-button--primary" onClick={() => inputRef.current.click()}>Choose photo</button>
              {error && <p className="ui-message" role="alert">{error}</p>}
            </div>
          </div>
        )}

        {photo && (
          <footer className="create-post-actions">
            {published ? (
              <a href={`#posts/${post.id}`} className="ui-button ui-button--primary" onClick={onDismiss}>View post</a>
            ) : processing ? (
              statusError && <button type="button" className="ui-button ui-button--primary" onClick={() => { setStatusError(''); setStatusAttempt((value) => value + 1); }}>Check status</button>
            ) : (
              <>
                <button type="button" className="ui-button ui-button--ghost create-post-cancel" disabled={uploading} onClick={dismiss}>Cancel</button>
                <button type="submit" className="ui-button ui-button--primary" disabled={uploading}>
                  {uploading ? 'Uploading…' : error ? 'Try again' : 'Publish post'}
                </button>
              </>
            )}
          </footer>
        )}
      </form>
    </dialog>
  );
}
