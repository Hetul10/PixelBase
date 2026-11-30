import { useEffect, useRef, useState } from 'react';
import { ProfilePostGrid } from '../components/ProfilePostGrid';
import { getDefaultAvatar, updateProfile, uploadAvatar } from '../services/profile';
import { clampCropOffset, createInitialsAvatar, getCropSourceRect, initials } from '../utils/avatar';
import './ProfilePage.css';
import './CropAvatar.css';
import './AvatarOptions.css';

const DEFAULT_AVATARS = ['cat', 'fox', 'bear', 'dog'];

function CloseIcon() {
  return <svg className="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>;
}

function EditIcon() {
  return <svg className="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16.8-.7 3.9 3.9-.7L18.8 8.4a2.3 2.3 0 0 0-3.2-3.2L4 16.8Z" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" /><path d="m14.5 6.5 3 3" fill="none" stroke="currentColor" strokeWidth="1.8" /></svg>;
}

function ArrowIcon() {
  return <svg className="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}

function AvatarEditor({ avatar, username, busy, dialogRef, onClose, onChooseInitials, onChooseDefault, onSelectFile }) {
  return (
    <div className="crop-overlay" role="dialog" aria-modal="true" aria-labelledby="avatar-dialog-title">
      <div className="crop-dialog avatar-editor-dialog" ref={dialogRef} tabIndex="-1" data-dialog="avatar">
        <div className="crop-heading">
          <div><p className="card-kicker">Profile photo</p><h2 id="avatar-dialog-title">Your avatar.</h2></div>
          <button className="crop-close" type="button" onClick={onClose} aria-label="Close avatar editor"><CloseIcon /></button>
        </div>
        <div className="current-avatar-preview">{avatar ? <img src={avatar} alt="Current avatar" /> : initials(username)}</div>
        <p className="editor-copy">Choose a photo or a default avatar.</p>
        <div className="default-avatar-grid">
          <button className="default-avatar-option default-avatar-initials" type="button" onClick={onChooseInitials} disabled={busy}><span>{initials(username)}</span></button>
          {DEFAULT_AVATARS.map((name) => <button className="default-avatar-option" type="button" key={name} onClick={() => onChooseDefault(name)} disabled={busy}><img src={`/api/v1/profile/avatar/defaults/${name}.svg`} alt={`Use ${name} avatar`} /></button>)}
        </div>
        <label className="ui-button ui-button--primary choose-photo" htmlFor="avatar-file">Choose new photo<input id="avatar-file" type="file" accept="image/jpeg,image/png,image/webp,image/gif" onChange={onSelectFile} disabled={busy} /></label>
      </div>
    </div>
  );
}

function CropDialog({ source, zoom, offset, busy, dialogRef, imageRef, onClose, onImageLoad, onZoomIn, onZoomOut, onPointerDown, onPointerMove, onPointerUp, onWheel, onConfirm }) {
  return (
    <div className="crop-overlay" role="dialog" aria-modal="true" aria-labelledby="crop-dialog-title">
      <div className="crop-dialog" ref={dialogRef} tabIndex="-1" data-dialog="crop">
        <div className="crop-heading">
          <div><p className="card-kicker">Profile photo</p><h2 id="crop-dialog-title">Crop photo</h2></div>
          <button className="crop-close" type="button" onClick={onClose} aria-label="Cancel crop"><CloseIcon /></button>
        </div>
        <div className="crop-viewport" aria-label="Photo crop area. Drag to reposition and use the zoom controls or mouse wheel to change scale." onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp} onWheel={onWheel}>
          <img ref={imageRef} src={source} onLoad={onImageLoad} style={{ transform: `translate3d(${offset.x}px, ${offset.y}px, 0) scale(${zoom})` }} alt="Crop preview" draggable="false" />
          <div className="crop-zoom-actions" aria-label="Zoom controls">
            <button type="button" onPointerDown={(event) => event.stopPropagation()} onClick={onZoomOut} aria-label="Zoom out">−</button>
            <button type="button" onPointerDown={(event) => event.stopPropagation()} onClick={onZoomIn} aria-label="Zoom in">+</button>
          </div>
        </div>
        <div className="crop-actions"><button className="ui-button ui-button--ghost" type="button" onClick={onClose}>Cancel</button><button className="ui-button ui-button--primary" type="button" onClick={onConfirm} disabled={busy}>{busy ? 'Uploading...' : 'Use this photo'}</button></div>
      </div>
    </div>
  );
}

export function ProfilePage({ auth, onLogout, stats, profile, profileError, onProfileChange, postsVersion, onPostPublished }) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [draft, setDraft] = useState(null);
  const form = draft ?? { username: profile?.username ?? '', bio: profile?.bio ?? '' };
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [avatarBusy, setAvatarBusy] = useState(false);
  const [avatarEditorOpen, setAvatarEditorOpen] = useState(false);
  const [cropSource, setCropSource] = useState('');
  const [cropZoom, setCropZoom] = useState(1);
  const [cropOffset, setCropOffset] = useState({ x: 0, y: 0 });
  const dragRef = useRef(null);
  const dialogRef = useRef(null);
  const cropImageRef = useRef(null);
  const cropOffsetRef = useRef({ x: 0, y: 0 });
  const cropZoomRef = useRef(1);
  const cropFrameRef = useRef(null);

  useEffect(() => {
    if (!avatarEditorOpen && !cropSource) return undefined;
    requestAnimationFrame(() => dialogRef.current?.focus());
    function closeOnEscape(event) {
      if (event.key === 'Escape') { setAvatarEditorOpen(false); setCropSource(''); }
    }
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [avatarEditorOpen, cropSource]);

  useEffect(() => () => {
    if (cropFrameRef.current) cancelAnimationFrame(cropFrameRef.current);
  }, []);

  function updateField(event) {
    const { name, value } = event.target;
    setDraft((current) => ({ ...(current ?? form), [name]: value }));
    setStatus('');
  }

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setStatus('');
    try {
      const next = await updateProfile(auth, form);
      onProfileChange(next);
      setDraft(null);
      setStatus('Profile saved.');
    } catch (error) { setStatus(error.message); } finally { setBusy(false); }
  }

  function openCrop(source) {
    setAvatarEditorOpen(false);
    setCropSource(source);
    setCropZoom(1);
    setCropOffset({ x: 0, y: 0 });
    cropOffsetRef.current = { x: 0, y: 0 };
    cropZoomRef.current = 1;
  }

  function selectAvatar(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => openCrop(reader.result);
    reader.readAsDataURL(file);
    event.target.value = '';
  }

  async function chooseDefault(name) {
    setAvatarBusy(true);
    setStatus('');
    try {
      const response = await getDefaultAvatar(name);
      if (!response.ok) throw new Error('Default avatar is unavailable.');
      const reader = new FileReader();
      reader.onload = () => { setAvatarBusy(false); openCrop(reader.result); };
      reader.readAsDataURL(await response.blob());
    } catch (error) { setAvatarBusy(false); setStatus(error.message); }
  }

  function renderCropPreview(nextOffset, nextZoom = cropZoomRef.current) {
    if (cropFrameRef.current) cancelAnimationFrame(cropFrameRef.current);
    cropFrameRef.current = requestAnimationFrame(() => {
      if (cropImageRef.current) cropImageRef.current.style.transform = `translate3d(${nextOffset.x}px, ${nextOffset.y}px, 0) scale(${nextZoom})`;
      cropFrameRef.current = null;
    });
  }

  function setCropZoomAndOffset(nextZoom) {
    const clampedZoom = Math.max(1, Math.min(3, nextZoom));
    const image = cropImageRef.current;
    const nextOffset = image ? clampCropOffset(image, clampedZoom, cropOffsetRef.current) : cropOffsetRef.current;
    cropOffsetRef.current = nextOffset;
    cropZoomRef.current = clampedZoom;
    renderCropPreview(nextOffset, clampedZoom);
    setCropZoom(clampedZoom);
    setCropOffset(nextOffset);
  }

  function startDrag(event) {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { x: event.clientX, y: event.clientY, origin: cropOffsetRef.current };
  }

  function moveDrag(event) {
    if (!dragRef.current || !cropImageRef.current) return;
    const next = clampCropOffset(cropImageRef.current, cropZoomRef.current, {
      x: dragRef.current.origin.x + event.clientX - dragRef.current.x,
      y: dragRef.current.origin.y + event.clientY - dragRef.current.y,
    });
    cropOffsetRef.current = next;
    renderCropPreview(next);
  }

  function endDrag() {
    if (!dragRef.current) return;
    dragRef.current = null;
    setCropOffset(cropOffsetRef.current);
  }

  function handleCropWheel(event) {
    event.preventDefault();
    setCropZoomAndOffset(cropZoomRef.current + (event.deltaY < 0 ? .1 : -.1));
  }

  function handleCropImageLoad() {
    const image = cropImageRef.current;
    if (!image) return;
    const nextOffset = clampCropOffset(image, cropZoomRef.current, cropOffsetRef.current);
    cropOffsetRef.current = nextOffset;
    setCropOffset(nextOffset);
  }

  function confirmCrop() {
    const image = new Image();
    image.onload = () => {
      const { x, y, side } = getCropSourceRect(image, cropZoomRef.current, cropOffsetRef.current);
      const canvas = document.createElement('canvas');
      canvas.width = 512;
      canvas.height = 512;
      canvas.getContext('2d').drawImage(image, Math.max(0, x), Math.max(0, y), side, side, 0, 0, 512, 512);
      canvas.toBlob(async (blob) => {
        if (!blob) return;
        setAvatarBusy(true);
        try {
          const next = await uploadAvatar(auth, new File([blob], 'avatar.jpg', { type: 'image/jpeg' }));
          onProfileChange(next);
          setCropSource('');
          setStatus('Avatar updated.');
        } catch (error) { setStatus(error.message); } finally { setAvatarBusy(false); }
      }, 'image/jpeg', .92);
    };
    image.src = cropSource;
  }

  const avatar = profile?.avatar_url;
  const dirty = profile && (form.username !== profile.username || form.bio !== (profile.bio || ''));

  return (
    <main>
      <div className="profile-layout">
        <section className="profile-hero">
          <button className={`avatar-button ${avatarBusy ? 'is-uploading' : ''}`} type="button" onClick={() => setAvatarEditorOpen(true)} title="Edit avatar">
            <div className={`profile-avatar ${avatar ? 'has-avatar' : ''}`}>{avatar ? <img src={avatar} alt={`${profile.username} avatar`} /> : initials(profile?.username)}</div>
            <span className="avatar-edit-indicator" aria-hidden="true"><EditIcon /></span>
          </button>
          <div className="profile-identity">
            <h1>{profile?.username ? `@${profile.username}` : 'Your profile'}</h1>
            <dl className="profile-stats">
              <div><dt>Posts</dt><dd>{stats?.post_count ?? '—'}</dd></div>
              <div><dt>Followers</dt><dd>{stats?.follower_count ?? '—'}</dd></div>
              <div><dt>Following</dt><dd>{stats?.following_count ?? '—'}</dd></div>
            </dl>
            {profile?.bio && <p className="profile-intro">{profile.bio}</p>}
          </div>
        </section>
        <section className={`edit-panel${settingsOpen ? ' is-open' : ''}`}>
          <div className="panel-heading"><h2>Profile settings</h2></div>
          <button
            className="ui-button ui-button--ghost profile-settings-toggle"
            type="button"
            aria-controls="profile-settings-content"
            aria-expanded={settingsOpen}
            onClick={() => setSettingsOpen((open) => !open)}
          >
            Profile settings
          </button>
          <div className="profile-settings-content" id="profile-settings-content">
            {profile ? (
              <form className="profile-form" onSubmit={submit}>
                <label className="ui-label" htmlFor="profile-username">Username</label>
                <div className="input-prefix"><span>@</span><input className="ui-field" id="profile-username" name="username" value={form.username} onChange={updateField} minLength="3" maxLength="30" pattern="[a-zA-Z0-9_.]+" required /></div>
                <label className="ui-label" htmlFor="profile-bio">Bio <small>Optional</small></label>
                <textarea className="ui-field" id="profile-bio" name="bio" value={form.bio} onChange={updateField} maxLength="150" rows="5" placeholder="What are you making space for?" />
                <p className="bio-count">{form.bio.length} / 150</p>
                <button className="ui-button ui-button--primary" type="submit" disabled={busy || !dirty}>{busy ? 'Saving...' : dirty ? 'Save changes' : 'Saved'}{dirty && <ArrowIcon />}</button>
                <p className={`ui-message ${status === 'Profile saved.' || status === 'Avatar updated.' ? 'is-success' : ''}`} role="status" aria-live="polite" aria-atomic="true">{status}</p>
              </form>
            ) : <p className="profile-status" role="status" aria-live="polite">{profileError || 'Loading profile...'}</p>}
            <button type="button" className="ui-button ui-button--ghost mobile-profile-logout" onClick={onLogout}>Log out</button>
          </div>
        </section>
        {profile && (
          <div className="profile-gallery">
            <ProfilePostGrid
              auth={auth}
              username={profile.username}
              revision={postsVersion}
              onPublished={onPostPublished}
            />
          </div>
        )}
      </div>
      {avatarEditorOpen && <AvatarEditor avatar={avatar} username={profile?.username} busy={avatarBusy} dialogRef={dialogRef} onClose={() => setAvatarEditorOpen(false)} onChooseInitials={() => openCrop(createInitialsAvatar(profile?.username))} onChooseDefault={chooseDefault} onSelectFile={selectAvatar} />}
      {cropSource && <CropDialog source={cropSource} zoom={cropZoom} offset={cropOffset} busy={avatarBusy} dialogRef={dialogRef} imageRef={cropImageRef} onClose={() => setCropSource('')} onImageLoad={handleCropImageLoad} onZoomIn={() => setCropZoomAndOffset(cropZoomRef.current + .15)} onZoomOut={() => setCropZoomAndOffset(cropZoomRef.current - .15)} onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={endDrag} onWheel={handleCropWheel} onConfirm={confirmCrop} />}
    </main>
  );
}
