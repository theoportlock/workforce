import { useEffect, useState } from 'react';
import './HomePage.css';

type Workspace = {
  workspace_id: string;
  workfile_path: string | null;
  link_status: string;
  url: string;
};

export type HomeProps = { items: Workspace[]; onDemand: boolean };

async function workspaceRequest(url: string, data?: Record<string, string>) {
  try {
    const response = await fetch(url, data ? {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    } : { method: 'DELETE' });
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || `Request failed (${response.status})`);
    }
    location.reload();
  } catch (error) {
    alert(error instanceof Error ? error.message : String(error));
  }
}

function addWorkspace(create: boolean) {
  const path = prompt(create ? 'Path for the new YAML workfile:' : 'Path to an existing YAML workfile:');
  if (path) void workspaceRequest(create ? '/workspace/new' : '/workspace/register', { path });
}

export default function HomePage({ items = [], onDemand }: HomeProps) {
  const [menu, setMenu] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!onDemand) return;
    const timer = window.setInterval(() => {
      fetch('/workspaces', { method: 'HEAD' }).catch(() => {});
    }, 4000);
    const stop = () => window.clearInterval(timer);
    window.addEventListener('pagehide', stop);
    return () => {
      stop();
      window.removeEventListener('pagehide', stop);
    };
  }, [onDemand]);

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

  async function copyId(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      setCopied(id);
    } catch {
      alert('Could not copy the workspace ID.');
    }
  }

  return (
    <div className="container">
      <h1>Workforce Server</h1>
      <p className="muted">Active sessions currently running on this server.</p>
      <button className="btn-primary" onClick={() => addWorkspace(true)}>New</button>{' '}
      <button className="btn-primary" onClick={() => addWorkspace(false)}>Load</button>
      <h2 style={{ marginTop: 0 }}>Active Workspaces</h2>
      <ul>
        {items.map(({ workspace_id: id, url, workfile_path, link_status }) => (
          <li key={id} className="workspace-item" data-url={url}>
            <div className="item-content">
              <a className="item-url" href={url}>{url}</a>
              <div className="item-details">
                <span>Path: <code>{workfile_path || 'Unlinked'}</code></span>
                {link_status === 'broken' && <span style={{ color: '#f87171' }}>Broken workfile link</span>}
                <span>Workspace ID: <code className="workspace-id">{id}</code></span>
              </div>
            </div>
            <button className="menu-trigger" aria-label="Workspace actions" aria-expanded={menu === id}
              onClick={event => {
                event.stopPropagation();
                setMenu(menu === id ? null : id);
              }}>⋮</button>
            <div className={menu === id ? 'dropdown-menu show' : 'dropdown-menu'}>
              <a className="dropdown-item" href={url}>Open Workspace</a>
              <button className="dropdown-item" onClick={() => copyId(id)}>
                {copied === id ? 'Copied!' : 'Copy Workspace ID'}
              </button>
              <button className="dropdown-item" onClick={() => {
                const path = prompt('Path to save the YAML workfile:');
                if (path) void workspaceRequest(`${url}/save-as`, { new_path: path });
              }}>Save As...</button>
              <button className="dropdown-item danger" onClick={() => {
                if (confirm('Unload this workspace from the server?')) void workspaceRequest(url);
              }}>Remove from Server</button>
            </div>
          </li>
        ))}
        {!items.length && <li style={{ color: 'var(--muted-text)' }}>No active workspaces found.</li>}
      </ul>
    </div>
  );
}
