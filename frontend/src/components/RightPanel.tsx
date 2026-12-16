import { Node } from 'reactflow';
import { WorkflowNodeData } from '../graph/types';
import { LogPanel } from './LogPanel';

interface RightPanelProps {
  node?: Node<WorkflowNodeData>;
  nodeLog?: string;
  isNodeLogLoading?: boolean;
}

export function RightPanel({ node, nodeLog, isNodeLogLoading }: RightPanelProps) {
  return (
    <div style={{
      boxSizing: 'border-box', height: '100%', minHeight: 0, overflow: 'hidden', padding: '10px 14px',
      display: 'grid', gridTemplateRows: node ? 'auto minmax(0, 1fr)' : 'minmax(0, 1fr)', gap: 10
    }}>
      {node && (
        <section aria-label="Wrappers for next run" style={{ maxHeight: '28vh', overflow: 'auto' }}>
          <h3>Wrappers for next run</h3>
          {node.data.wrapperChain?.length ? (
            <ol>
              {node.data.wrapperChain.map((entry, index) => (
                <li key={index}><code>{entry.wrapper_id}</code> <span>({entry.group_id})</span></li>
              ))}
            </ol>
          ) : <p>No wrappers assigned.</p>}
        </section>
      )}
      <LogPanel node={node} nodeLog={nodeLog} isLoading={isNodeLogLoading} />
    </div>
  );
}
