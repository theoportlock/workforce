export type WrapperChainEntry = { group_id: string; wrapper_id: string };

export interface WorkflowGroup {
  id: string;
  nodes?: string[];
  wrappers: string[];
}

export type WorkforceStatus = '' | 'idle' | 'ready' | 'run' | 'running' | 'ran' | 'fail';

export interface BackendGraphNode {
  id: string;
  label: string;
  name?: string;
  x?: string | number;
  y?: string | number;
  status?: WorkforceStatus;
  command?: string;
  wrapper_chain?: WrapperChainEntry[];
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
    wrappers?: Record<string, string>;
    groups?: WorkflowGroup[];
  };
}

export interface WorkflowNodeData {
  label: string;
  command: string;
  status: WorkforceStatus;
  stdout?: string;
  stderr?: string;
  log?: string;
  wrapperChain?: WrapperChainEntry[];
  editRequestId?: number;
}
