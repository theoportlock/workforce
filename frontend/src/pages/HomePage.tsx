import { useEffect, useState } from 'react';
import './HomePage.css';

type Workspace = {
  workspace_id: string;
  workfile_path: string | null;
  link_status: string;
  url: string;
};

export type HomeProps = { items: Workspace[]; onDemand: boolean };

export default function HomePage({ items = [], onDemand }: HomeProps) {
  const [workspaces, setWorkspaces] = useState(items);
  const [pending, setPending] = useState(false);
  const [shutdownAccepted, setShutdownAccepted] = useState(false);
  const [error, setError] = useState('');
  const [menu, setMenu] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!onDemand || shutdownAccepted) return;
    const timer = window.setInterval(() => {
      fetch('/workspaces', { method: 'HEAD' }).catch(() => {});
    }, 4000);
    const stop = () => window.clearInterval(timer);
    window.addEventListener('pagehide', stop);
    return () => {
      stop();
      window.removeEventListener('pagehide', stop);
    };
  }, [onDemand, shutdownAccepted]);

  useEffect(() => {
    const close = () => setMenu(null);
    window.addEventListener('click', close);
    return () => window.removeEventListener('click', close);
  }, []);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(null), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function request(url: string, options: RequestInit, onSuccess: () => void) {
    if (pending) return;
    setPending(true);
    setError('');
    try {
      const response = await fetch(url, options);
      if (!response.ok) {
        const result = await response.json().catch(() => null);
        throw new Error(result?.error || `Request failed (${response.status})`);
      }
      onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(false);
    }
  }

  function saveWorkspace(url: string, data: Record<string, string>) {
    void request(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }, () => location.reload());
  }

  function addWorkspace(create: boolean) {
    const path = prompt(create ? 'Path for the new YAML workfile:' : 'Path to an existing YAML workfile:');
    if (path) saveWorkspace(create ? '/workspace/new' : '/workspace/register', { path });
  }

  function shutdown() {
    if (!confirm('Shut down the server? This will close all workspaces for everyone and may interrupt running jobs.')) return;
    void request('/server/shutdown', { method: 'POST' }, () => setShutdownAccepted(true));
  }

  function unload(url: string, id: string) {
    void request(url, { method: 'DELETE' }, () => {
      setWorkspaces(current => current.filter(item => item.workspace_id !== id));
    });
  }

  async function copyId(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      setCopied(id);
    } catch {
      setError('Could not copy the workspace ID.');
    }
  }

  if (shutdownAccepted) {
    return (
      <main className="container">
        <h1>Workforce Server</h1>
        <p role="status">Shutdown requested. You can close this tab.</p>
      </main>
    );
  }

  return (
    <main className="container">
      <header>
        <h1>Workforce Server</h1>
        <button className="shutdown" disabled={pending} onClick={shutdown}>Shut down server</button>
      </header>
      <p className="muted">Active sessions currently running on this server.</p>
      <button className="btn-primary" disabled={pending} onClick={() => addWorkspace(true)}>New</button>{' '}
      <button className="btn-primary" disabled={pending} onClick={() => addWorkspace(false)}>Load</button>
      {error && <p role="alert">{error}</p>}
      <h2 style={{ marginTop: 0 }}>Active Workspaces ({workspaces.length})</h2>
      <ul>
        {workspaces.map(({ workspace_id: id, url, workfile_path, link_status }) => (
          <li key={id} className="workspace-item" data-url={url}>
            <div className="item-content">
              <a className="item-url" href={url}>{url}</a>
              <div className="item-details">
                <span>Path: <code>{workfile_path || 'Unlinked'}</code></span>
                {link_status === 'broken' && <span style={{ color: '#f87171' }}>Broken workfile link</span>}
                <span>Workspace ID: <code className="workspace-id">{id}</code></span>
              </div>
            </div>
            <button className="menu-trigger" disabled={pending} aria-label="Workspace actions" aria-expanded={menu === id}
              onClick={event => {
                event.stopPropagation();
                setMenu(menu === id ? null : id);
              }}>⋮</button>
            <button className="unload" disabled={pending} title="Unload workspace"
              aria-label={`Unload workspace ${workfile_path || id}`} onClick={() => unload(url, id)}>×</button>
            <div className={menu === id ? 'dropdown-menu show' : 'dropdown-menu'}>
              <a className="dropdown-item" href={url}>Open Workspace</a>
              <button className="dropdown-item" disabled={pending} onClick={() => copyId(id)}>
                {copied === id ? 'Copied!' : 'Copy Workspace ID'}
              </button>
              <button className="dropdown-item" disabled={pending} onClick={() => {
                const path = prompt('Path to save the YAML workfile:');
                if (path) saveWorkspace(`${url}/save-as`, { new_path: path });
              }}>Save As...</button>
            </div>
          </li>
        ))}
        {!workspaces.length && <li style={{ color: 'var(--muted-text)' }}>No active workspaces found.</li>}
      </ul>
    </main>
  );
}
