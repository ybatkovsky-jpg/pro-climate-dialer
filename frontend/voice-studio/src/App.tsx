import { useEffect, useState } from 'react';
import { api, errorText, type Health } from './api';
export function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { const ctl = new AbortController(); api<Health>('/health', {signal:ctl.signal}).then(setHealth).catch(e => {if (!ctl.signal.aborted) setError(errorText(e));}); return () => ctl.abort(); }, []);
  return <div className="shell"><aside className="sidebar"><div className="brand"><span className="brand-mark">П</span><div>Про Климат<small>Студия сценариев</small></div></div></aside><main id="main" className="main"><header className="page-header"><div><p className="eyebrow">Рабочее пространство</p><h1>Студия сценариев</h1></div><span className="pill">Без звонков</span></header><section className="panel"><h2>Подключение</h2>{error ? <p role="alert">{error}</p> : <p role="status">{health?.status === 'ok' ? 'Сервер доступен' : 'Проверяем подключение…'}</p>}<p className="muted">Офлайн-режим. Управление сценариями и голосовыми материалами будет доступно поэтапно.</p></section></main></div>;
}
