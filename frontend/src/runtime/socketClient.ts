export interface LaunchContext {
  workspaceId?: string;
  serverRoot: string;
  workfilePath?: string;
}

export interface SocketLike {
  id?: string;
  connect: () => void;
  on: (event: string, handler: (...args: any[]) => void) => void;
  off: (event: string, handler?: (...args: any[]) => void) => void;
  emit: (event: string, payload?: unknown, ack?: (accepted: boolean) => void) => void;
  disconnect: () => void;
}

declare global {
  interface Window {
    io?: (url: string, options?: Record<string, unknown>) => SocketLike;
    __WORKSPACE_ID__?: string;
    __WORKSPACE_BASE_URL__?: string;
    workforceLaunchContext?: {
      workspaceId?: string;
      workspace_id?: string;
      workfilePath?: string;
      linkStatus?: "unlinked" | "linked" | "broken";
      workfile_path?: string;
      serverRoot?: string;
      server_root?: string;
      baseUrl?: string;
      base_url?: string;
    };
  }
}

const SOCKET_IO_SCRIPT_PATH = 'https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.4/socket.io.min.js';

function tryParseWorkspaceId(urlOrPath?: string): string | undefined {
  if (!urlOrPath) return undefined;

  try {
    const asUrl = new URL(urlOrPath, window.location.href);
    const parts = asUrl.pathname.split('/').filter(Boolean);
    const workspaceIndex = parts.findIndex((part) => part === 'workspace');
    if (workspaceIndex >= 0 && parts[workspaceIndex + 1]) {
      return parts[workspaceIndex + 1];
    }
  } catch {
    // Ignore parse errors and fall through.
  }

  const match = urlOrPath.match(/\/workspace\/([^/?#]+)/);
  return match?.[1];
}

export function getLaunchContext(): LaunchContext {
  const launch = window.workforceLaunchContext;
  const shellWorkspaceId = window.__WORKSPACE_ID__;
  const shellBaseUrl = window.__WORKSPACE_BASE_URL__;
  const baseUrl = launch?.baseUrl ?? launch?.base_url ?? shellBaseUrl;
  const explicitRoot = launch?.serverRoot ?? launch?.server_root;
  const queryWorkspace = new URLSearchParams(window.location.search).get('workspace_id') ?? undefined;
  const workfilePath = launch?.workfilePath ?? launch?.workfile_path;

  const workspaceId =
    launch?.workspaceId ??
    launch?.workspace_id ??
    shellWorkspaceId ??
    tryParseWorkspaceId(baseUrl) ??
    tryParseWorkspaceId(window.location.pathname) ??
    queryWorkspace;

  const serverRoot = (() => {
    if (explicitRoot) return explicitRoot.replace(/\/$/, '');
    if (baseUrl) return new URL(baseUrl, window.location.href).origin;
    return window.location.origin;
  })();

  return { workspaceId, serverRoot, workfilePath };
}

let ioLibraryPromise: Promise<Window['io']> | null = null;

async function loadIoLibrary(serverRoot: string): Promise<Window['io']> {
  if (window.io) return window.io;
  if (!ioLibraryPromise) {
    ioLibraryPromise = new Promise((resolve, reject) => {
      const existing = document.querySelector<HTMLScriptElement>(`script[src="${SOCKET_IO_SCRIPT_PATH}"]`);
      if (existing) {
        existing.addEventListener('load', () => resolve(window.io), { once: true });
        existing.addEventListener('error', () => reject(new Error('Unable to load socket.io-client runtime.')), {
          once: true
        });
        return;
      }

      const script = document.createElement('script');
      script.src = new URL(SOCKET_IO_SCRIPT_PATH, serverRoot).toString();
      script.async = true;
      script.onload = () => resolve(window.io);
      script.onerror = () => reject(new Error('Unable to load socket.io-client runtime.'));
      document.head.appendChild(script);
    });
  }

  return ioLibraryPromise;
}

export async function connectWorkspaceSocket(
  kind: 'web' | 'runner',
  configure: (socket: SocketLike) => void
): Promise<SocketLike> {
  const { serverRoot, workspaceId } = getLaunchContext();
  if (!workspaceId) throw new Error('Workspace is unavailable');
  const io = await loadIoLibrary(serverRoot);
  if (!io) throw new Error('Socket.IO is unavailable');
  const socket = io(serverRoot, {
    autoConnect: false,
    forceNew: kind === 'runner',
    reconnection: kind === 'web',
    transports: ['websocket', 'polling']
  });
  configure(socket);

  return new Promise((resolve, reject) => {
    const fail = (error: Error) => {
      clearTimeout(timer);
      socket.disconnect();
      reject(error);
    };
    const timer = window.setTimeout(() => fail(new Error('Workspace subscription timed out')), 10000);
    socket.on('connect', () => {
      socket.emit('join_room', { room: `ws:${getLaunchContext().workspaceId}`, kind }, (accepted) => {
        clearTimeout(timer);
        socket.off('connect_error', fail);
        if (accepted) resolve(socket);
        else fail(new Error('Workspace is unavailable'));
      });
    });
    socket.on('connect_error', fail);
    socket.connect();
  });
}
