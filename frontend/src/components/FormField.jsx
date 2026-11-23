import { PasswordToggle } from './PasswordToggle';

export function FormField({ id, label, hint, children }) {
  return (
    <>
      <label className="ui-label" htmlFor={id}>{label}{hint && <small>{hint}</small>}</label>
      {children}
    </>
  );
}

export function TextField({ id, label, hint, ...props }) {
  return <FormField id={id} label={label} hint={hint}><input className="ui-field" id={id} {...props} /></FormField>;
}

export function PasswordField({ id, label, value, onChange, visible, onToggle, ...props }) {
  return (
    <FormField id={id} label={label}>
      <div className="password-field">
        <input className="ui-field" id={id} type={visible ? 'text' : 'password'} value={value} onChange={onChange} {...props} />
        <PasswordToggle visible={value.length > 0} shown={visible} onClick={onToggle} label={label.toLowerCase()} />
      </div>
    </FormField>
  );
}

export function FormMessage({ children, success = false }) {
  return <p className={`ui-message ${success ? 'is-success' : ''}`} role="status">{children}</p>;
}

function ArrowIcon() {
  return <svg className="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}

export function SubmitButton({ busy, children, busyLabel }) {
  return <button className="ui-button ui-button--primary" type="submit" disabled={busy}>{busy ? busyLabel : children} <ArrowIcon /></button>;
}
