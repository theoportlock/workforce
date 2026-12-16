import { Edge, MarkerType, Node } from 'reactflow';
import { BackendNodeLinkGraph, WorkforceStatus, WorkflowNodeData } from './types';

const statusLabelMap: Record<WorkforceStatus, string> = {
  '': 'idle',
  idle: 'idle',
  ready: 'waiting',
  run: 'queued',
  running: 'running',
  ran: 'complete',
  fail: 'failed'
};

export const statusColorMap: Record<WorkforceStatus, string> = {
  '': '#B0BEC5',
  idle: '#B0BEC5',
  ready: '#CBD5E1',
  run: '#BBDEFB',
  running: '#BBDEFB',
  ran: '#C8E6C9',
  fail: '#FFCDD2'
};

const toNum = (value: string | number | undefined) => {
  if (typeof value === 'number') return value;
  if (typeof value === 'string') {
    const parsed = parseFloat(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }
  return 0;
};

export function adaptBackendGraph(data: BackendNodeLinkGraph): {
  nodes: Node<WorkflowNodeData>[];
  edges: Edge[];
} {
  return {
    nodes: data.nodes.map((node) => {
      const label = node.name ?? node.command ?? node.label ?? node.id;
      return {
        id: node.id,
        type: 'workflowNode',
        position: { x: toNum(node.x), y: toNum(node.y) },
        data: {
          label,
          command: node.command ?? node.label ?? '',
          status: node.status ?? '',
          stdout: node.stdout,
          stderr: node.stderr,
          wrapperChain: node.wrapper_chain,
          log: node.log
        }
      };
    }),
    edges: data.links.map((link, index) => ({
      id: link.id ?? `${link.source}-${link.target}-${index}`,
      source: String(link.source),
      target: String(link.target),
      animated: link.status === 'to_run',
      type: 'floating',
      markerEnd: { type: MarkerType.ArrowClosed },
      data: { edge_type: link.edge_type ?? 'blocking' }
    }))
  };
}

export function workforceStatusLabel(status: WorkforceStatus): string {
  return statusLabelMap[status];
}
