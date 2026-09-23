import { Brand } from './Brand';
import './AuthShell.css';
export function AuthShell({ eyebrow, title, subcopy, variant = 'default', children }) { return <main className={`page-shell ${variant}-shell`}><section className="login-card"><Brand /><div className="intro"><p className="eyebrow">{eyebrow}</p><h1>{title}</h1><p className="subcopy">{subcopy}</p></div>{children}</section></main>; }
