import { Brand } from '../components/Brand';
import './HomePage.css';
export function HomePage({ auth, onLogout }) { return <main className="home-shell"><div className="home-card"><Brand /><p className="eyebrow">Home</p><h1>Hello, <em>{auth.username || 'there'}.</em></h1><p className="subcopy">Your PixelBase space is ready.</p><button type="button" onClick={onLogout}>Log out</button></div></main>; }
