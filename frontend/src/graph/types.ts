export type WorkforceStatus = '' | 'idle' | 'ready' | 'run' | 'running' | 'ran' | 'fail';

export interface BackendGraphNode {
  id: string;
  label: string;
  name?: string;
  x?: string | number;
  y?: string | number;
  status?: WorkforceStatus;
  command?: string;
  stdout?: string;
  stderr?: string;
  log?: string;
}

export interface BackendGraphLink {
  source: string;
  target: string;
  id?: string;
  status?: string;
  edge_type?: string;
}

export interface BackendNodeLinkGraph {
  nodes: BackendGraphNode[];
  links: BackendGraphLink[];
  link_status?: "unlinked" | "linked" | "broken";
  graph?: {
    wrapper?: string;
    groups?: Record<string, string[]>;
  };
}

export interface WorkflowNodeData {
  label: string;
  command: string;
  status: WorkforceStatus;
  stdout?: string;
  stderr?: string;
  log?: string;
  editRequestId?: number;
}
