import { KeyboardEvent, MouseEvent, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import ReactFlow, {
  addEdge,
  Background,
  Connection,
  Controls,
  Edge,
  EdgeProps,
  getStraightPath,
  Handle,
  MarkerType,
  MiniMap,
  Node,
  NodeChange,
  NodeProps,
  OnConnectStart,
  Position,
  ReactFlowProvider,
  SelectionMode,
  useEdgesState,
  useNodesState,
  useOnSelectionChange,
  useReactFlow,
  useStore
} from 'reactflow';
import 'reactflow/dist/style.css';
import { adaptBackendGraph, statusColorMap } from './graph/adapters';
import { BackendNodeLinkGraph, WorkflowGroup, WorkflowNodeData, WorkforceStatus } from './graph/types';
import { RightPanel } from './components/RightPanel';
import { GroupEditor, WorkspaceInfo, WorkspaceInfoEditor, WrapperEditor } from './components/ConfigurationEditor';
import { CanvasContextMenu, ContextMenuItem } from './components/CanvasContextMenu';
import { WorkspacesIndex } from './components/WorkspacesIndex';
import { connectWorkspaceSocket, SocketLike } from './runtime/socketClient';
import { FrontendOperationQueue } from './runtime/operationQueue';


type GraphUpdatePayload = BackendNodeLinkGraph & {
  op?: string;
};

type NodeStatusPayload = {
  node_id?: string;
  status?: WorkforceStatus;
};

type RunCompletePayload = {
  ok: boolean;
  error?: string;
  failed?: Record<string, string>;
};

type GetNodeLogResult = {
  log?: string;
};

type OpenNodeWorkfilesResult = {
  workspaces: { url: string }[];
  errors?: string[];
};

const STATUS_MESSAGE_LIMIT = 160;

function formatRunStatus(result: RunCompletePayload): string {
  if (result.ok) return 'Execution complete.';
  if (result.error) return result.error;

  const details = Object.entries(result.failed ?? {})
    .filter(([, reason]) => reason !== 'skipped after upstream failure')
    .map(([node, reason]) => `${node}: ${reason}`);
  if (!details.length) return 'Execution failed.';

  const fullMessage = details.join(', ');
  if (Array.from(fullMessage).length <= STATUS_MESSAGE_LIMIT) return fullMessage;

  let summary = '';
  let remaining = details.length;
  for (const detail of details) {
    const withDetail = summary ? `${summary}, ${detail}` : detail;
    const suffix = remaining > 1 ? `, +${remaining - 1} more` : '';
    if (Array.from(withDetail + suffix).length <= STATUS_MESSAGE_LIMIT) {
      summary = withDetail;
      remaining -= 1;
    }
  }

  if (summary) return `${summary}, +${remaining} more`;
  return `Execution failed (${details.length} ${details.length === 1 ? 'node' : 'nodes'}).`;
}

function truncateStatusMessage(message: string): string {
  const characters = Array.from(message);
  if (characters.length <= STATUS_MESSAGE_LIMIT) return message;
  return characters.slice(0, STATUS_MESSAGE_LIMIT - 1).join('') + '…';
}

const seededGraph: BackendNodeLinkGraph = {
  nodes: [
    { id: 'n1', label: 'echo setup', x: 80, y: 80, status: 'ran', stdout: 'setup complete' },
    { id: 'n2', label: 'python job.py', x: 360, y: 200, status: 'running', stdout: 'epoch 1...' },
    { id: 'n3', label: 'echo done', x: 660, y: 80, status: 'run' }
  ],
  links: [
    { source: 'n1', target: 'n2', status: 'to_run' },
    { source: 'n2', target: 'n3' }
  ]
};

type BridgeRequest = { id: string; method: string; params: Record<string, unknown>; protocolVersion: string };
type BridgeResponse<T = Record<string, unknown>> = {
  id: string;
  ok: boolean;
  result?: T;
  error?: { type: string; message: string };
};

declare global {
  interface Window {
    __WORKSPACE_BASE_URL__?: string;
    workforceBridge?: {
      handleRequest?: (request: BridgeRequest) => Promise<BridgeResponse> | BridgeResponse;
    };
  }
}

function resolveWorkspaceBaseUrl(): string | null {
  console.log('[LaunchContext] Resolving base URL from:', {
    __WORKSPACE_BASE_URL__: window.__WORKSPACE_BASE_URL__,
    pathname: window.location.pathname
  });
  if (window.__WORKSPACE_BASE_URL__) {
    return window.__WORKSPACE_BASE_URL__.replace(/\/$/, '');
  }

  const pathMatch = window.location.pathname.match(/^\/workspace\/[^/]+/);
  if (pathMatch) {
    return pathMatch[0];
  }

  return null;
}

async function bridgeCall<T = Record<string, unknown>>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  console.log(`[Bridge] Calling method: ${method}`, params);
  
  const request: BridgeRequest = {
    id: `${method}-${Date.now()}`,
    method,
    params,
    protocolVersion: '1.0'
  };

  const handler = window.workforceBridge?.handleRequest;
  if (!handler) {
    const workspaceBaseUrl = resolveWorkspaceBaseUrl();
    if (!workspaceBaseUrl) {
      throw new Error('Bridge API is unavailable and workspace URL could not be derived.');
    }

    if (method === 'getGraph') {
      const response = await fetch(`${workspaceBaseUrl}/get-graph`);
      if (!response.ok) {
        throw new Error(`Graph fetch failed: ${response.status}`);
      }
      return (await response.json()) as T;
    }

    const fallbackEndpoints: Record<string, { path: string; httpMethod?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' }> = {
      addNode: { path: '/add-node' },
      removeNode: { path: '/remove-node' },
      openNodeWorkfiles: { path: '/open-node-workfiles' },
      addEdge: { path: '/add-edge' },
      removeEdge: { path: '/remove-edge' },
      updateNodePosition: { path: '/edit-node-position' },
      updateNodePositions: { path: '/edit-node-positions' },
      updateNodeCommand: { path: '/edit-node-command' },
      editEdgeType: { path: '/edit-edge-type' },
      updateStatus: { path: '/edit-status' },
      updateStatuses: { path: '/edit-statuses' },
      addWrapper: { path: '/wrappers' },
      updateWrapper: { path: `/wrappers/${encodeURIComponent(String(params.wrapper_id))}`, httpMethod: 'PUT' },
      removeWrapper: { path: `/wrappers/${encodeURIComponent(String(params.wrapper_id))}`, httpMethod: 'DELETE' },
      runWorkflow: { path: '/run' },
      stopRuns: { path: '/stop' },
      saveWorkflowAs: { path: '/save-as' },
      getWorkspaceInfo: { path: '/info', httpMethod: 'GET' },
      updateWorkspaceInfo: { path: '/info', httpMethod: 'PATCH' },
      clientConnect: { path: '/client-connect' },
      clientDisconnect: { path: '/client-disconnect' },
      getNodeLog: { path: `/get-node-log/${encodeURIComponent(String(params.node_id ?? ''))}`, httpMethod: 'GET' },
      addGroup: { path: '/groups' },
      updateGroup: { path: `/groups/${encodeURIComponent(String(params.group_id))}`, httpMethod: 'PATCH' },
      reorderGroups: { path: '/group-order', httpMethod: 'PUT' },
      removeGroup: { path: `/groups/${encodeURIComponent(String(params.group_id))}`, httpMethod: 'DELETE' },
      getClients: { path: '/clients', httpMethod: 'GET' },
      listWorkspaces: { path: '/workspaces', httpMethod: 'GET' }
    };

    const fallback = fallbackEndpoints[method];
    if (!fallback) {
      throw new Error('Bridge API is unavailable in this environment.');
    }

    if (fallback.httpMethod === 'GET') {
      const response = await fetch(`${workspaceBaseUrl}${fallback.path}`);
      console.log(`[Bridge] GET ${method} response:`, response.status);
      if (!response.ok) {
        throw new Error(`Bridge fallback failed for ${method}: ${response.status}`);
      }
      return (await response.json()) as T;
    }

    const response = await fetch(`${workspaceBaseUrl}${fallback.path}`, {
      method: fallback.httpMethod ?? 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params)
    });
    if (!response.ok) {
      const details = await response.json().catch(() => ({}));
      throw new Error(details.error ?? `Workspace request failed (${response.status})`);
    }
    return (await response.json()) as T;
  }

  const response = await Promise.resolve(handler(request));
  console.log(`[Bridge] ${method} bridge response:`, response);
  if (!response.ok) {
    throw new Error(response.error?.message ?? `Bridge request failed for ${method}`);
  }
  return (response.result ?? {}) as T;
}

function pointerPosition(event: globalThis.MouseEvent | globalThis.TouchEvent) {
  if ('changedTouches' in event) {
    const touch = event.changedTouches[0] ?? event.touches[0];
    return { x: touch.clientX, y: touch.clientY };
  }
  return { x: event.clientX, y: event.clientY };
}

const RIGHT_DRAG_THRESHOLD = 5;

type RightDragState = {
  sourceNodeId: string;
  startX: number;
  startY: number;
  dragging: boolean;
};

// Match the minimum node size in base.css for placement before React Flow measures it.
const NODE_MIN_WIDTH = 150;
const NODE_MIN_HEIGHT = 48;

function getNodeIntersection(sourceNode: Node, targetNode: Node) {
  const sourceWidth = sourceNode.width ?? NODE_MIN_WIDTH;
  const sourceHeight = sourceNode.height ?? NODE_MIN_HEIGHT;
  const targetWidth = targetNode.width ?? NODE_MIN_WIDTH;
  const targetHeight = targetNode.height ?? NODE_MIN_HEIGHT;
  const sourceCenter = {
    x: sourceNode.position.x + sourceWidth / 2,
    y: sourceNode.position.y + sourceHeight / 2
  };
  const targetCenter = {
    x: targetNode.position.x + targetWidth / 2,
    y: targetNode.position.y + targetHeight / 2
  };
  const dx = targetCenter.x - sourceCenter.x;
  const dy = targetCenter.y - sourceCenter.y;

  if (Math.abs(dx) * sourceHeight > Math.abs(dy) * sourceWidth) {
    const x = dx > 0 ? sourceNode.position.x + sourceWidth : sourceNode.position.x;
    return {
      source: { x, y: sourceCenter.y + (dy / dx) * (x - sourceCenter.x) },
      sourcePosition: dx > 0 ? Position.Right : Position.Left
    };
  }

  const y = dy > 0 ? sourceNode.position.y + sourceHeight : sourceNode.position.y;
  return {
    source: { x: sourceCenter.x + (dx / dy) * (y - sourceCenter.y), y },
    sourcePosition: dy > 0 ? Position.Bottom : Position.Top
  };
}

function FloatingEdge({ id, source, target, style = {}, markerEnd, data }: EdgeProps) {
  const { sourceNode, targetNode } = useStore((state) => ({
    sourceNode: state.nodeInternals.get(source),
    targetNode: state.nodeInternals.get(target)
  }));

  if (!sourceNode || !targetNode) return null;

  const sourceIntersection = getNodeIntersection(sourceNode, targetNode);
  const targetIntersection = getNodeIntersection(targetNode, sourceNode);
  const [edgePath] = getStraightPath({
    sourceX: sourceIntersection.source.x,
    sourceY: sourceIntersection.source.y,
    targetX: targetIntersection.source.x,
    targetY: targetIntersection.source.y
  });
  const isNonBlocking = data?.edge_type === 'non-blocking';

  return (
    <path
      id={id}
      fill="none"
      style={{
        ...style,
        strokeWidth: 2,
        strokeDasharray: isNonBlocking ? '5,5' : undefined,
        stroke: isNonBlocking ? '#94a3b8' : '#64748b'
      }}
      d={edgePath}
      markerEnd={markerEnd}
    />
  );
}

function FloatingConnectionLine({
  fromX,
  fromY,
  toX,
  toY
}: {
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
}) {
  const [edgePath] = getStraightPath({
    sourceX: fromX,
    sourceY: fromY,
    targetX: toX,
    targetY: toY
  });

  return <path fill="none" stroke="#94a3b8" strokeWidth={2} strokeDasharray="5,5" d={edgePath} />;
}

function WorkflowNode({ id, data }: NodeProps<WorkflowNodeData>) {
  const statusColor = statusColorMap[data.status];
  const { setNodes } = useReactFlow<WorkflowNodeData>();
  const [isEditing, setIsEditing] = useState(false);
  const [draftLabel, setDraftLabel] = useState(data.command);
  const previousLabelRef = useRef(data.command);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const lastEditRequestRef = useRef<number | undefined>(data.editRequestId);

  const updateNodeLabelLocally = useCallback(
    (nextLabel: string) => {
      setNodes((existingNodes) =>
        existingNodes.map((node) =>
          node.id === id
            ? {
                ...node,
                data: { ...node.data, label: nextLabel, command: nextLabel }
              }
            : node
        )
      );
    },
    [id, setNodes]
  );

  const commitLabel = useCallback(() => {
    const nextLabel = draftLabel;
    const previousLabel = previousLabelRef.current;
    setIsEditing(false);

    if (nextLabel === previousLabel) return;

    updateNodeLabelLocally(nextLabel);
    previousLabelRef.current = nextLabel;

    void bridgeCall('updateNodeCommand', { node_id: id, command: nextLabel }).catch((error) => {
      updateNodeLabelLocally(previousLabel);
      previousLabelRef.current = previousLabel;
      setDraftLabel(previousLabel);
      console.error(`Label update failed for ${id}:`, error);
    });
  }, [draftLabel, id, updateNodeLabelLocally]);

  const cancelEdit = useCallback(() => {
    setDraftLabel(previousLabelRef.current);
    setIsEditing(false);
  }, []);

  useEffect(() => {
    if (typeof data.editRequestId === 'undefined' || data.editRequestId === lastEditRequestRef.current) return;
    lastEditRequestRef.current = data.editRequestId;
    setIsEditing(true);
  }, [data.editRequestId]);

  useEffect(() => {
    if (isEditing) return;
    previousLabelRef.current = data.command;
    setDraftLabel(data.command);
  }, [data.command, isEditing]);

  useEffect(() => {
    if (!isEditing) return;
    textareaRef.current?.focus();
    textareaRef.current?.select();
  }, [isEditing]);

  const handleStartEditing = (event: MouseEvent<HTMLElement>) => {
    event.stopPropagation();
    setIsEditing(true);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      cancelEdit();
      return;
    }

    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault();
      commitLabel();
    }
  };

  return (
    <div
      className="workflow-node"
      style={{ backgroundColor: statusColor }}
      onDoubleClick={handleStartEditing}
    >
      <Handle type="target" position={Position.Left} className="workflow-node__target-handle" />
      {isEditing ? (
        <div className="workflow-node__editor">
          <div className="workflow-node__label workflow-node__measure" aria-hidden="true">
            {draftLabel}
          </div>
          <textarea
            ref={textareaRef}
            className="workflow-node__input nodrag nowheel"
            value={draftLabel}
            aria-label="Node label"
            rows={1}
            wrap="off"
            spellCheck={false}
            onBlur={commitLabel}
            onChange={(event) => setDraftLabel(event.target.value)}
            onKeyDown={handleKeyDown}
            onMouseDown={(event) => event.stopPropagation()}
            onDoubleClick={(event) => event.stopPropagation()}
          />
        </div>
      ) : (
        <div
          role="button"
          tabIndex={0}
          title="Double click to edit node label"
          className="workflow-node__label"
          onDoubleClick={handleStartEditing}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              setIsEditing(true);
            }
          }}
        >
          {data.label.replace(/\r\n?/g, '\n')}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { workflowNode: WorkflowNode };
const edgeTypes = { floating: FloatingEdge };
const NODE_PANEL_DEFAULT_WIDTH = 320;
const NODE_PANEL_MIN_WIDTH = 240;
const NODE_PANEL_DIVIDER_WIDTH = 10;
const NODE_PANEL_KEYBOARD_STEP = 16;

function AppContent() {
  const workspaceBaseUrl = resolveWorkspaceBaseUrl();
  const isHomeView = !workspaceBaseUrl;

  const initial = useMemo(() => adaptBackendGraph(seededGraph), []);
  const [nodes, setNodes, onNodesChange] = useNodesState<WorkflowNodeData>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(initial.edges);
  const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([]);
  const [contextMenu, setContextMenu] = useState<{ x: number; y: number; nodeId?: string; edgeId?: string } | null>(null);
  const [linkStatus, setLinkStatus] = useState(window.workforceLaunchContext?.linkStatus);
  const [statusMessage, setStatusMessage] = useState<string>('');
  const [currentPath, setCurrentPath] = useState<string | undefined>();
  const [selectedNodeLog, setSelectedNodeLog] = useState<string>();
  const [isSelectedNodeLogLoading, setIsSelectedNodeLogLoading] = useState(false);
  const [preferredNodePanelWidth, setPreferredNodePanelWidth] = useState(NODE_PANEL_DEFAULT_WIDTH);
  const [workspaceWidth, setWorkspaceWidth] = useState(0);
  const [wrappers, setWrappers] = useState<Record<string, string>>({});
  const [editor, setEditor] = useState<'wrappers' | 'groups' | 'info' | null>(null);
  const [groups, setGroups] = useState<WorkflowGroup[]>([]);
  const [selectedGroup, setSelectedGroup] = useState('');
  const workspaceRef = useRef<HTMLElement>(null);
  const nodePanelDrag = useRef<{ pointerId: number; x: number; width: number } | null>(null);
  const runSockets = useRef(new Set<SocketLike>());
  const workspaceInfoEvents = useRef(0);
  const { screenToFlowPosition } = useReactFlow();
  const cursorFlowPosRef = useRef<{ x: number; y: number }>({ x: 200, y: 180 });
  const dragStartPositionsRef = useRef<Record<string, { x: number; y: number }>>({});
  const connectionStartRef = useRef<{ nodeId: string; handleId: string | null } | null>(null);
  const rightDragRef = useRef<RightDragState | null>(null);
  const suppressNextContextMenuRef = useRef<number | null>(null);
  const editRequestCounterRef = useRef(0);
  const opQueueRef = useRef(
    new FrontendOperationQueue(
      {
        flushPositions: async (positions) => {
          await bridgeCall('updateNodePositions', { positions });
        },
        flushStatuses: async (updates) => {
          await bridgeCall('updateStatuses', { updates });
        },
        onFlushError: (message) => setStatusMessage(message)
      },
      100
    )
  );

  useLayoutEffect(() => {
    const workspace = workspaceRef.current;
    if (!workspace) return;

    const measureWidth = () => setWorkspaceWidth(workspace.clientWidth);
    const observer = new ResizeObserver(measureWidth);
    observer.observe(workspace);
    measureWidth();
    return () => observer.disconnect();
  }, [isHomeView]);

  const maxNodePanelWidth = Math.floor(Math.max(0, workspaceWidth - NODE_PANEL_DIVIDER_WIDTH) * 0.75);
  const minNodePanelWidth = Math.min(NODE_PANEL_MIN_WIDTH, maxNodePanelWidth);
  const clampNodePanelWidth = (width: number) => Math.min(maxNodePanelWidth, Math.max(minNodePanelWidth, width));
  const nodePanelWidth = clampNodePanelWidth(preferredNodePanelWidth);
  const hasSelectedNodes = selectedNodeIds.length > 0;

  const refreshGraph = useCallback(async () => {
    try {
      const graph = await bridgeCall<BackendNodeLinkGraph>('getGraph');
      const adapted = adaptBackendGraph(graph);
      setNodes((existing) => {
        const selected = new Set(existing.filter((node) => node.selected).map((node) => node.id));
        return adapted.nodes.map((node) => ({ ...node, selected: selected.has(node.id) }));
      });
      setEdges(adapted.edges);
      if (graph.graph?.wrappers) setWrappers(graph.graph.wrappers);
      if (graph.graph?.groups) setGroups(graph.graph.groups);
    } catch {
      // Ignore bridge fetch in dev mode; seeded graph remains visible.
    }
  }, [setEdges, setNodes]);

  useEffect(() => {
    void refreshGraph();
  }, [refreshGraph]);

  useEffect(
    () => () => {
      opQueueRef.current.dispose();
    },
    []
  );

  const selectedGroupRecord = groups.find((group) => group.id === selectedGroup);
  useEffect(() => {
    if (!selectedGroup) return;
    if (!selectedGroupRecord) {
      setSelectedGroup('');
      return;
    }
    const members = new Set(selectedGroup === 'all' ? nodes.map((node) => node.id) : selectedGroupRecord.nodes);
    if (nodes.some((node) => Boolean(node.selected) !== members.has(node.id))) {
      setNodes((current) => current.map((node) => ({ ...node, selected: members.has(node.id) })));
    }
    setSelectedNodeIds((current) => (
      current.length === members.size && current.every((id) => members.has(id)) ? current : [...members]
    ));
  }, [nodes, selectedGroup, selectedGroupRecord, setNodes]);

  const handleCanvasNodesChange = useCallback((changes: NodeChange[]) => {
    if (changes.some((change) => change.type === 'select')) setSelectedGroup('');
    onNodesChange(changes);
  }, [onNodesChange]);

  const selectedNode = useMemo(
    () => nodes.find((node) => node.id === selectedNodeIds[0]),
    [nodes, selectedNodeIds]
  );

  useOnSelectionChange({
    onChange: ({ nodes: selectedNodes }) => {
      const nextSelectedNodeIds = selectedNodes.map((node) => node.id);
      setSelectedNodeIds((currentSelectedNodeIds) => {
        if (
          currentSelectedNodeIds.length === nextSelectedNodeIds.length &&
          currentSelectedNodeIds.every((nodeId, idx) => nodeId === nextSelectedNodeIds[idx])
        ) {
          return currentSelectedNodeIds;
        }
        return nextSelectedNodeIds;
      });
    }
  });

  useEffect(() => {
    const selectedNodeId = selectedNodeIds[0];
    if (!selectedNodeId) {
      setSelectedNodeLog(undefined);
      setIsSelectedNodeLogLoading(false);
      return;
    }

    let ignore = false;
    setIsSelectedNodeLogLoading(true);

    void bridgeCall<GetNodeLogResult>('getNodeLog', { node_id: selectedNodeId })
      .then((result) => {
        if (ignore) return;
        setSelectedNodeLog(result.log ?? '[No log available for this node]');
      })
      .catch(() => {
        if (ignore) return;
        setSelectedNodeLog('[Failed to load node output]');
      })
      .finally(() => {
        if (ignore) return;
        setIsSelectedNodeLogLoading(false);
      });

    return () => {
      ignore = true;
    };
  }, [selectedNodeIds[0], selectedNode?.data.status, selectedNode?.data.command]);

  const onConnect = useCallback(
    (connection: Connection) => {
      connectionStartRef.current = null;
      if (!connection.source || !connection.target) return;
      const optimisticEdge: Edge = {
        id: `${connection.source}-${connection.target}`,
        source: connection.source,
        target: connection.target,
        sourceHandle: connection.sourceHandle,
        targetHandle: connection.targetHandle,
        animated: false,
        type: 'floating',
        markerEnd: { type: MarkerType.ArrowClosed }
      };
      setEdges((existing) => addEdge(optimisticEdge, existing));
      void bridgeCall('addEdge', { source: connection.source, target: connection.target }).catch((error) => {
        setEdges((existing) => existing.filter((edge) => !(edge.source === optimisticEdge.source && edge.target === optimisticEdge.target)));
        setStatusMessage(`Connect failed: ${error instanceof Error ? error.message : 'unknown error'}`);
      });
    },
    [setEdges]
  );

  const onRightDragMouseDown = useCallback((event: globalThis.MouseEvent) => {
    if (event.button !== 2) return;

    const sourceNode = (event.target as HTMLElement | null)?.closest<HTMLElement>('.react-flow__node');
    const sourceNodeId = sourceNode?.dataset.id;
    if (!sourceNodeId) return;

    rightDragRef.current = {
      sourceNodeId,
      startX: event.clientX,
      startY: event.clientY,
      dragging: false
    };
  }, []);

  const onRightDragMouseMove = useCallback((event: globalThis.MouseEvent) => {
    const rightDrag = rightDragRef.current;
    if (!rightDrag) return;

    if (!rightDrag.dragging) {
      const distance = Math.hypot(event.clientX - rightDrag.startX, event.clientY - rightDrag.startY);
      if (distance < RIGHT_DRAG_THRESHOLD) return;
      rightDrag.dragging = true;
    }

    event.preventDefault();
  }, []);

  const onRightDragMouseUp = useCallback(
    (event: globalThis.MouseEvent) => {
      if (event.button !== 2) return;

      const rightDrag = rightDragRef.current;
      rightDragRef.current = null;
      if (!rightDrag?.dragging) return;

      suppressNextContextMenuRef.current = Date.now();
      const targetNode = document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>('.react-flow__node');
      const targetNodeId = targetNode?.dataset.id;
      if (!targetNodeId || targetNodeId === rightDrag.sourceNodeId) return;

      onConnect({
        source: rightDrag.sourceNodeId,
        sourceHandle: null,
        target: targetNodeId,
        targetHandle: null
      });
    },
    [onConnect]
  );

  useEffect(() => {
    window.addEventListener('mousemove', onRightDragMouseMove);
    window.addEventListener('mouseup', onRightDragMouseUp);
    return () => {
      window.removeEventListener('mousemove', onRightDragMouseMove);
      window.removeEventListener('mouseup', onRightDragMouseUp);
    };
  }, [onRightDragMouseMove, onRightDragMouseUp]);

  const onConnectStart = useCallback<OnConnectStart>(
    (_event, { nodeId, handleId, handleType }) => {
      connectionStartRef.current = handleType === 'source' && nodeId ? { nodeId, handleId } : null;
    },
    []
  );

  const onConnectEnd = useCallback(
    (event: globalThis.MouseEvent | globalThis.TouchEvent) => {
      const connectionStart = connectionStartRef.current;
      connectionStartRef.current = null;
      if (!connectionStart) return;

      const { x, y } = pointerPosition(event);
      const targetElement = document.elementFromPoint(x, y)?.closest<HTMLElement>('.react-flow__node');
      const target = targetElement?.dataset.id;
      if (!target || target === connectionStart.nodeId) return;

      onConnect({
        source: connectionStart.nodeId,
        sourceHandle: connectionStart.handleId,
        target,
        targetHandle: null
      });
    },
    [onConnect]
  );

  const onEdgesDelete = useCallback(
    (deletedEdges: Edge[]) => {
      deletedEdges.forEach((edge) => {
        void bridgeCall('removeEdge', { source: edge.source, target: edge.target }).catch((error) => {
          setEdges((existing) => addEdge({ ...edge, animated: false }, existing));
          setStatusMessage(`Disconnect failed: ${error instanceof Error ? error.message : 'unknown error'}`);
        });
      });
    },
    [setEdges]
  );

  const onNodesDelete = useCallback(
    (deletedNodes: Node<WorkflowNodeData>[]) => {
      const removed = new Set(deletedNodes.map((node) => node.id));
      if (removed.size === 0) return;
      setSelectedNodeIds((selected) => selected.filter((node) => !removed.has(node)));
      void bridgeCall('removeNode', { node_ids: [...removed] }).catch((error) => {
        void refreshGraph();
        setStatusMessage(`Delete failed: ${error instanceof Error ? error.message : 'unknown error'}`);
      });
    },
    [refreshGraph]
  );

  const onNodeContextMenu = useCallback((event: MouseEvent, node: Node<WorkflowNodeData>) => {
    event.preventDefault();
    const rightDragEndedAt = suppressNextContextMenuRef.current;
    suppressNextContextMenuRef.current = null;
    if (rightDragEndedAt !== null && Date.now() - rightDragEndedAt < 500) {
      return;
    }
    setSelectedGroup('');
    setSelectedNodeIds([node.id]);
    setContextMenu({ x: event.clientX, y: event.clientY, nodeId: node.id });
  }, []);

  const onEdgeContextMenu = useCallback((event: MouseEvent, edge: Edge) => {
    event.preventDefault();
    suppressNextContextMenuRef.current = null;
    setContextMenu({ x: event.clientX, y: event.clientY, edgeId: edge.id });
  }, []);

  const onPaneContextMenu = useCallback((event: MouseEvent) => {
    event.preventDefault();
    const rightDragEndedAt = suppressNextContextMenuRef.current;
    suppressNextContextMenuRef.current = null;
    if (rightDragEndedAt !== null && Date.now() - rightDragEndedAt < 500) {
      return;
    }
    setContextMenu({ x: event.clientX, y: event.clientY });
  }, []);

  const onNodeDragStart = useCallback((_: MouseEvent, node: Node<WorkflowNodeData>) => {
    dragStartPositionsRef.current[node.id] = { x: node.position.x, y: node.position.y };
    setSelectedGroup('');
    setSelectedNodeIds([node.id]);
  }, []);

  const onNodeDragStop = useCallback(
    (_: MouseEvent, node: Node<WorkflowNodeData>) => {
      opQueueRef.current.enqueuePosition({ node_id: node.id, x: node.position.x, y: node.position.y });
    },
    []
  );

  const onSelectionDragStart = useCallback((_: MouseEvent, draggedNodes: Node<WorkflowNodeData>[]) => {
    draggedNodes.forEach((node) => {
      dragStartPositionsRef.current[node.id] = { x: node.position.x, y: node.position.y };
    });
  }, []);

  const onSelectionDragStop = useCallback(
    (_: MouseEvent, draggedNodes: Node<WorkflowNodeData>[]) => {
      draggedNodes.forEach((node) => {
        opQueueRef.current.enqueuePosition({ node_id: node.id, x: node.position.x, y: node.position.y });
      });
    },
    []
  );

  const handleSelectWorkspace = useCallback((url: string) => {
    window.location.href = url;
  }, []);

  const applyGraphUpdate = useCallback(
    (payload: GraphUpdatePayload) => {
      if (payload.link_status) setLinkStatus(payload.link_status);
      if (payload.graph?.wrappers) setWrappers(payload.graph.wrappers);
      if (payload.graph?.groups) setGroups(payload.graph.groups);
      payload.nodes?.forEach((node) => {
        if (typeof node.x !== 'undefined' && typeof node.y !== 'undefined') {
          opQueueRef.current.clearPendingPosition(node.id);
        }
        if (typeof node.status === 'string') {
          opQueueRef.current.clearPendingStatus('node', node.id);
        }
      });

      if (payload.links) {
        console.log('[App] Processing links update, nodes count:', payload.nodes?.length);
        const adapted = adaptBackendGraph(payload);
        setNodes((existing) => {
          const selected = new Set(existing.filter((node) => node.selected).map((node) => node.id));
          return adapted.nodes.map((node) => ({ ...node, selected: selected.has(node.id) }));
        });
        setEdges(adapted.edges);
        return;
      }

      if (payload.nodes?.length) {
        console.log('[App] Processing nodes update, count:', payload.nodes.length);
        setNodes((existing) =>
          existing.map((node) => {
            const update = payload.nodes.find((entry) => entry.id === node.id);
            if (!update) return node;
            return {
              ...node,
              position: {
                x: typeof update.x === 'undefined' ? node.position.x : Number(update.x),
                y: typeof update.y === 'undefined' ? node.position.y : Number(update.y)
              },
              data: {
                ...node.data,
                label: update.label ?? node.data.label,
                command: update.command ?? node.data.command,
                status: update.status ?? node.data.status,
                stdout: update.stdout ?? node.data.stdout,
                stderr: update.stderr ?? node.data.stderr,
                log: update.log ?? node.data.log
              }
            };
          })
        );
      }
    },
    [setEdges, setNodes]
  );

  const applyWorkspaceInfo = useCallback((info: WorkspaceInfo) => {
    const path = new URL(info.url).pathname;
    window.__WORKSPACE_ID__ = info.workspace_id;
    window.__WORKSPACE_BASE_URL__ = path;
    if (window.workforceLaunchContext) {
      window.workforceLaunchContext.workspaceId = info.workspace_id;
      window.workforceLaunchContext.baseUrl = path;
    }
    if (window.location.pathname !== path) {
      window.history.replaceState(window.history.state, '', path + window.location.search + window.location.hash);
    }
  }, []);

  useEffect(() => {
    if (isHomeView) return;
    let mounted = true;
    let subscription: SocketLike | undefined;
    const executions = runSockets.current;
    void connectWorkspaceSocket('web', (socket) => {
      subscription = socket;
      socket.on('initial_state', applyGraphUpdate);
      socket.on('graph_update', applyGraphUpdate);
      socket.on('workspace_info', (info: WorkspaceInfo) => {
        workspaceInfoEvents.current += 1;
        applyWorkspaceInfo(info);
      });
      socket.on('edge_readiness', (payload: { edges: string[] }) => {
        const ready = new Set(payload.edges);
        setEdges((existing) => existing.map((edge) => ({ ...edge, animated: ready.has(edge.id) })));
      });
      socket.on('status_change', (payload: NodeStatusPayload) => {
        if (!payload.node_id || !payload.status) return;
        setNodes((existing) => existing.map((node) =>
          node.id === payload.node_id
            ? { ...node, data: { ...node.data, status: payload.status ?? node.data.status } }
            : node
        ));
      });
    }).then((socket) => {
      if (!mounted) socket.disconnect();
    }).catch((error: Error) => {
      if (mounted) setStatusMessage(error.message);
    });
    return () => {
      mounted = false;
      subscription?.disconnect();
      executions.forEach((socket) => socket.disconnect());
      executions.clear();
    };
  }, [applyGraphUpdate, applyWorkspaceInfo, isHomeView, setEdges, setNodes]);

  const handleStopRuns = useCallback(async () => {
    try {
      await opQueueRef.current.flush();
      const selection = selectedGroup ? { group: selectedGroup } : selectedNodeIds.length ? { nodes: selectedNodeIds } : {};
      const result = await bridgeCall<{ killed: number; errors: string[] }>('stopRuns', selection);
      setStatusMessage(result.errors.length ? result.errors.join(', ') : `Stopped ${result.killed} subprocesses.`);
    } catch (error) {
      setStatusMessage(`Stop failed: ${error instanceof Error ? error.message : 'unknown error'}`);
    }
  }, [selectedGroup, selectedNodeIds]);

  const handleRunWorkflow = useCallback(async () => {
    let subscription: SocketLike | undefined;
    try {
      await opQueueRef.current.flush();
      subscription = await connectWorkspaceSocket('runner', (socket) => {
        runSockets.current.add(socket);
        socket.on('run_complete', (result: RunCompletePayload) => {
          setStatusMessage(formatRunStatus(result));
          runSockets.current.delete(socket);
          socket.disconnect();
          void refreshGraph();
        });
        socket.on('disconnect', () => {
          if (runSockets.current.delete(socket)) setStatusMessage('Execution result connection closed.');
        });
      });
      setStatusMessage('Execution requested.');
      const selection = selectedGroup ? { group: selectedGroup } : selectedNodeIds.length ? { nodes: selectedNodeIds } : {};
      await bridgeCall('runWorkflow', { ...selection, socketio_sid: subscription.id });
    } catch (error) {
      if (subscription) {
        runSockets.current.delete(subscription);
        subscription.disconnect();
      }
      setStatusMessage(`Run failed: ${error instanceof Error ? error.message : 'unknown error'}`);
    }
  }, [refreshGraph, selectedGroup, selectedNodeIds]);

  const saveConfiguration = useCallback(async (method: string, params: Record<string, unknown>) => {
    await bridgeCall(method, params);
    await refreshGraph();
  }, [refreshGraph]);

  const loadWorkspaceInfo = useCallback(() => bridgeCall<WorkspaceInfo>('getWorkspaceInfo'), []);

  const saveWorkspaceInfo = useCallback(async (method: string, params: Record<string, unknown>) => {
    await opQueueRef.current.flush();
    const eventsBeforeSave = workspaceInfoEvents.current;
    const result = await bridgeCall<WorkspaceInfo>(method, params);
    if (workspaceInfoEvents.current === eventsBeforeSave) applyWorkspaceInfo(result);
  }, [applyWorkspaceInfo]);

  const handleClearStatus = useCallback(async () => {
    const nodeIds = selectedNodeIds.length ? selectedNodeIds : nodes.map((node) => node.id);
    if (nodeIds.length === 0) return;
    try {
      await opQueueRef.current.flush();
      await bridgeCall('updateStatuses', {
        updates: nodeIds.map((id) => ({ element_type: 'node', element_id: id, value: 'idle' }))
      });
      setStatusMessage(`Set ${nodeIds.length} ${nodeIds.length === 1 ? 'node' : 'nodes'} to idle.`);
    } catch (error) {
      setStatusMessage(`Clear failed: ${error instanceof Error ? error.message : 'unknown error'}`);
    }
  }, [nodes, selectedNodeIds]);

  const handleOpenNodeWorkfiles = useCallback(async () => {
    try {
      const result = await bridgeCall<OpenNodeWorkfilesResult>(
        'openNodeWorkfiles', { node_ids: selectedNodeIds }
      );
      setStatusMessage(result.errors?.join(' · ') ?? '');
      result.workspaces.forEach(({ url }) => window.open(url, '_blank', 'noopener'));
    } catch (error) {
      setStatusMessage(error instanceof Error ? error.message : 'Could not open workfiles');
    }
  }, [selectedNodeIds]);

  useEffect(() => {
    if (isHomeView || editor) return;

    const shortcuts = new Map([
      ['r', handleRunWorkflow],
      ['s', handleStopRuns],
      ['c', handleClearStatus]
    ]);
    if (selectedNodeIds.length) shortcuts.set('o', handleOpenNodeWorkfiles);
    const onWorkspaceShortcut = (event: globalThis.KeyboardEvent) => {
      const action = shortcuts.get(event.key.toLowerCase());
      if (
        !action || event.defaultPrevented || event.repeat
        || event.ctrlKey || event.metaKey || event.altKey
      ) return;
      if (event.target instanceof HTMLElement && (
        event.target.isContentEditable || event.target.closest('input, textarea, select')
      )) return;
      event.preventDefault();
      void action();
    };

    window.addEventListener('keydown', onWorkspaceShortcut);
    return () => window.removeEventListener('keydown', onWorkspaceShortcut);
  }, [handleClearStatus, handleOpenNodeWorkfiles, handleRunWorkflow, handleStopRuns, isHomeView, editor, selectedNodeIds.length]);

  const handleAddNodeAtPosition = useCallback(
    (position: { x: number; y: number }) => {
      const id = `node-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const node = {
        id,
        type: 'workflowNode',
        position: { x: position.x - NODE_MIN_WIDTH / 2, y: position.y - NODE_MIN_HEIGHT / 2 },
        data: { label: `node-${nodes.length + 1}`, command: '', status: '' as WorkforceStatus }
      };
      setNodes((existing) => [...existing, node]);
      void bridgeCall('addNode', {
        node_id: id,
        label: node.data.label,
        x: node.position.x,
        y: node.position.y
      }).catch((error) => {
        setNodes((existing) => existing.filter((entry) => entry.id !== id));
        setStatusMessage(`Add node failed: ${error instanceof Error ? error.message : 'unknown error'}`);
      });
    },
    [nodes.length, setNodes]
  );

  const startInlineEditingNode = useCallback(
    (nodeId: string) => {
      editRequestCounterRef.current += 1;
      const editRequestId = editRequestCounterRef.current;
      setSelectedGroup('');
      setSelectedNodeIds([nodeId]);
      setNodes((existing) =>
        existing.map((node) =>
          node.id === nodeId ? { ...node, data: { ...node.data, editRequestId } } : node
        )
      );
    },
    [setNodes]
  );

  const menuItems: ContextMenuItem[] = useMemo(() => {
    if (!contextMenu) return [];

    if (contextMenu.nodeId) {
      const setNodeStatus = (status: WorkforceStatus) => {
        const nodeId = contextMenu.nodeId;
        if (!nodeId) return;
        setNodes((existing) =>
          existing.map((node) =>
            node.id === nodeId ? { ...node, data: { ...node.data, status } } : node
          )
        );
        opQueueRef.current.enqueueStatus({ element_type: 'node', element_id: nodeId, value: status });
      };

      return [
        { id: 'queued', label: 'Set status: queued', onSelect: () => setNodeStatus('run') },
        { id: 'complete', label: 'Set status: complete', onSelect: () => setNodeStatus('ran') },
        { id: 'failed', label: 'Set status: failed', onSelect: () => setNodeStatus('fail') },
        { id: 'clear-status', label: 'Clear status', onSelect: () => setNodeStatus('idle') },
        {
          id: 'delete-node',
          label: 'Delete node',
          onSelect: () => {
            const previousNodes = nodes;
            const previousEdges = edges;
            setNodes((existing) => existing.filter((node) => node.id !== contextMenu.nodeId));
            setEdges((existing) =>
              existing.filter((edge) => edge.source !== contextMenu.nodeId && edge.target !== contextMenu.nodeId)
            );
            if (contextMenu.nodeId && selectedNodeIds.includes(contextMenu.nodeId)) setSelectedNodeIds([]);
            void bridgeCall('removeNode', { node_id: contextMenu.nodeId }).catch((error) => {
              setNodes(previousNodes);
              setEdges(previousEdges);
              setStatusMessage(`Delete failed: ${error instanceof Error ? error.message : 'unknown error'}`);
            });
          }
        }
      ];
    }

    if (contextMenu.edgeId) {
      const edge = edges.find((e) => e.id === contextMenu.edgeId);
      if (!edge) return [];
      
      const currentType = (edge.data?.edge_type as string) || 'blocking';
      const nextType = currentType === 'blocking' ? 'non-blocking' : 'blocking';

      return [
        {
          id: 'toggle-edge-type',
          label: `Edge type: ${currentType === 'blocking' ? 'Blocking' : 'Non-blocking'}`,
          onSelect: () => {
            setEdges((existing) =>
              existing.map((e) =>
                e.id === edge.id ? { ...e, data: { ...e.data, edge_type: nextType } } : e
              )
            );
            void bridgeCall('editEdgeType', { 
              source: edge.source, 
              target: edge.target, 
              edge_type: nextType 
            }).catch((error) => {
              setEdges((existing) =>
                existing.map((e) =>
                  e.id === edge.id ? { ...e, data: { ...e.data, edge_type: currentType } } : e
                )
              );
              setStatusMessage(`Edge type update failed: ${error instanceof Error ? error.message : 'unknown error'}`);
            });
          }
        }
      ];
    }

    return [
      {
        id: 'add-node',
        label: 'Add node',
        onSelect: () => handleAddNodeAtPosition(cursorFlowPosRef.current)
      },
      { id: 'clear-selection', label: 'Clear selection', onSelect: () => { setSelectedGroup(''); setSelectedNodeIds([]); } }
    ];
  }, [contextMenu, edges, handleAddNodeAtPosition, nodes, selectedNodeIds, setEdges, setNodes]);

    if (isHomeView) {
      return (
        <WorkspacesIndex 
          onSelectWorkspace={handleSelectWorkspace} 
          fetchWorkspaces={() => bridgeCall('listWorkspaces')} 
        />
      );
    }

    const displayedStatus = truncateStatusMessage(statusMessage);

    return (
      <div style={{ width: '100vw', height: '100vh', display: 'grid', gridTemplate: '52px 1fr / minmax(0, 1fr)', background: '#0f172a' }}>
      <header
        style={{
          borderBottom: '1px solid #1e293b',
          color: '#f8fafc',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          padding: '0 16px',
          overflowX: 'auto'
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
           <button
             onClick={() => { window.location.href = '/'; }}
             style={{
               background: '#334155',
               border: 'none',
               color: '#e2e8f0',
               cursor: 'pointer',
               padding: '4px 12px',
               borderRadius: 4,
               fontSize: 13,
               fontFamily: 'inherit'
             }}
           >
             Home
           </button>
            <div style={{ display: 'flex', gap: 8 }}>
            <button className="canvas-editor-button" onClick={() => setEditor('info')}>Info</button>
            <button className="canvas-editor-button" onClick={() => setEditor('groups')}>Groups</button>
            <button
              onClick={() => void handleRunWorkflow()}
              title="Run selected nodes or the whole workspace (R)"
              aria-keyshortcuts="R"
              style={{
                background: '#334155',
                border: 'none',
                color: '#e2e8f0',
                cursor: 'pointer',
                padding: '4px 12px',
                borderRadius: 4,
                fontSize: 13,
                fontFamily: 'inherit'
              }}
            >
              Run
            </button>
            <button
              onClick={() => void handleStopRuns()}
              title="Stop selected nodes or the whole workspace (S)"
              aria-keyshortcuts="S"
              style={{
                background: '#334155',
                border: 'none',
                color: '#e2e8f0',
                cursor: 'pointer',
                padding: '4px 12px',
                borderRadius: 4,
                fontSize: 13,
                fontFamily: 'inherit'
              }}
            >
              Stop
            </button>
            <button
              onClick={() => void handleClearStatus()}
              title="Set node status to idle (C)"
              aria-keyshortcuts="C"
              style={{
                background: '#334155',
                border: 'none',
                color: '#e2e8f0',
                cursor: 'pointer',
                padding: '4px 12px',
                borderRadius: 4,
                fontSize: 13,
                fontFamily: 'inherit'
              }}
            >
              Clear
            </button>
            <button className="canvas-editor-button" onClick={() => setEditor('wrappers')}>Wrappers</button>
          </div>


        </div>
        {linkStatus === 'broken' && (
          <span role="status" style={{ color: '#f87171', fontSize: 12 }}>Broken workfile link</span>
        )}
        <span role="status" className="workspace-status" title={displayedStatus || undefined}>
          {displayedStatus || 'Double click to add • Drag • Connect • Right click • Multi-select'}
        </span>
      </header>

      <main
        ref={workspaceRef}
        style={{
          display: 'grid',
          gridTemplateColumns: hasSelectedNodes
            ? `minmax(0, 1fr) ${NODE_PANEL_DIVIDER_WIDTH}px ${nodePanelWidth}px`
            : 'minmax(0, 1fr)',
          minHeight: 0,
          overflow: 'hidden'
        }}
      >
        <section
          style={{ minHeight: 0, overflow: 'hidden' }}
          onMouseDownCapture={(event) => onRightDragMouseDown(event.nativeEvent)}
          onDoubleClick={(event) => {
            const target = event.target as HTMLElement;
            if (target.closest('.react-flow__node') || target.closest('.react-flow__edge')) return;
            const flowPos = screenToFlowPosition({ x: event.clientX, y: event.clientY });
            handleAddNodeAtPosition(flowPos);
          }}
        >
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={handleCanvasNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onConnectStart={onConnectStart}
            onConnectEnd={onConnectEnd}
            onEdgesDelete={onEdgesDelete}
            onNodesDelete={onNodesDelete}
            onNodeDragStart={onNodeDragStart}
            onNodeDragStop={onNodeDragStop}
            onSelectionDragStart={onSelectionDragStart}
            onSelectionDragStop={onSelectionDragStop}
            onNodeClick={() => setSelectedGroup('')}
            onNodeDoubleClick={(event, node) => {
              event.stopPropagation();
              startInlineEditingNode(node.id);
            }}
            nodeDragThreshold={0}
            onPaneClick={() => { setSelectedGroup(''); setSelectedNodeIds([]); }}
            onNodeContextMenu={onNodeContextMenu}
            onEdgeContextMenu={onEdgeContextMenu}
            onPaneContextMenu={onPaneContextMenu}
            edgeTypes={edgeTypes}
            connectionLineComponent={FloatingConnectionLine}
            onMouseMove={(event) => {
              if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) return;
              const flowPos = screenToFlowPosition({ x: event.clientX, y: event.clientY });
              cursorFlowPosRef.current = flowPos;
            }}
            onKeyDown={(event) => {
              if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) return;
              switch (event.key.toLowerCase()) {
                case 'd':
                  event.preventDefault();
                  onNodesDelete(nodes.filter((node) => selectedNodeIds.includes(node.id)));
                  break;
                case 'w':
                  event.preventDefault();
                  setEditor('wrappers');
                  break;
                case 'e':
                  if (selectedNodeIds[0]) startInlineEditingNode(selectedNodeIds[0]);
                  break;
              }
            }}
            fitView
            nodeTypes={nodeTypes}
            panOnDrag
            zoomOnScroll
            zoomOnDoubleClick={false}
            minZoom={0.01}
            maxZoom={10}
            selectionOnDrag
            selectionMode={SelectionMode.Partial}
            multiSelectionKeyCode={['Meta', 'Control']}
          >
            <Background gap={18} color="#334155" />
            <Controls />
	    <MiniMap pannable zoomable position="bottom-left" style={{ background: '#0f172a' }} />
          </ReactFlow>
        </section>

        {hasSelectedNodes && (
          <>
            <div
              className="node-panel-divider"
              role="separator"
              tabIndex={0}
              aria-label="Node details width"
              aria-orientation="vertical"
              aria-controls="node-details-panel"
              aria-valuemin={minNodePanelWidth}
              aria-valuemax={maxNodePanelWidth}
              aria-valuenow={nodePanelWidth}
              aria-valuetext={`${nodePanelWidth} pixels`}
              onPointerDown={(event) => {
                if (!event.isPrimary || event.button !== 0) return;

                event.preventDefault();
                event.currentTarget.focus();
                event.currentTarget.setPointerCapture(event.pointerId);
                nodePanelDrag.current = { pointerId: event.pointerId, x: event.clientX, width: nodePanelWidth };
              }}
              onPointerMove={(event) => {
                const drag = nodePanelDrag.current;
                if (drag?.pointerId !== event.pointerId || !event.currentTarget.hasPointerCapture(event.pointerId)) return;

                setPreferredNodePanelWidth(clampNodePanelWidth(drag.width + drag.x - event.clientX));
              }}
              onLostPointerCapture={(event) => {
                if (nodePanelDrag.current?.pointerId === event.pointerId) nodePanelDrag.current = null;
              }}
              onKeyDown={(event) => {
                let width: number;
                switch (event.key) {
                  case 'ArrowLeft': width = nodePanelWidth + NODE_PANEL_KEYBOARD_STEP; break;
                  case 'ArrowRight': width = nodePanelWidth - NODE_PANEL_KEYBOARD_STEP; break;
                  case 'Home': width = minNodePanelWidth; break;
                  case 'End': width = maxNodePanelWidth; break;
                  default: return;
                }
                event.preventDefault();
                setPreferredNodePanelWidth(clampNodePanelWidth(width));
              }}
            />
            <aside id="node-details-panel" style={{ color: '#e2e8f0', minHeight: 0, overflow: 'hidden' }}>
              <RightPanel
                node={selectedNode}
                nodeLog={selectedNodeLog}
                isNodeLogLoading={isSelectedNodeLogLoading}
              />
            </aside>
          </>
        )}
      </main>

       {contextMenu && <CanvasContextMenu x={contextMenu.x} y={contextMenu.y} items={menuItems} onClose={() => setContextMenu(null)} />}
      {editor === 'wrappers' && (
        <WrapperEditor wrappers={wrappers} saveEdit={saveConfiguration} close={() => setEditor(null)} />
      )}
      {editor === 'info' && (
        <WorkspaceInfoEditor load={loadWorkspaceInfo} saveEdit={saveWorkspaceInfo} close={() => setEditor(null)} />
      )}
      {editor === 'groups' && (
        <GroupEditor wrappers={wrappers} groups={groups} nodes={nodes.map((node) => ({ id: node.id, label: node.data.label }))}
          selectedNodes={selectedNodeIds} selectedGroup={selectedGroup} onSelectGroup={setSelectedGroup}
          saveEdit={saveConfiguration} close={() => setEditor(null)} />
      )}
     </div>
   );
 }


export default function App() {
  return (
    <ReactFlowProvider>
      <AppContent />
    </ReactFlowProvider>
  );
}
