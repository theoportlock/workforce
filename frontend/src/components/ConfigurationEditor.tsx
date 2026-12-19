import { ReactNode, useEffect, useRef, useState } from 'react';
import { WorkflowGroup } from '../graph/types';

type SaveEdit = (method: string, params: Record<string, unknown>) => Promise<void>;

interface EditorProps {
  wrappers: Record<string, string>;
  saveEdit: SaveEdit;
  close: () => void;
}

function EditorDialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return (
    <dialog ref={dialog} className="configuration-editor" aria-labelledby="configuration-title" onCancel={(event) => {
      event.preventDefault();
      close();
    }}>
      <header>
        <h2 id="configuration-title">{title}</h2>
        <button onClick={close}>Close</button>
      </header>
      {children}
    </dialog>
  );
}

function useConfigurationSave(saveEdit: SaveEdit) {
  const inFlight = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  async function save(method: string, params: Record<string, unknown>, onSaved?: () => void) {
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    setError('');
    try {
      await saveEdit(method, params);
      onSaved?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }
  return { saving, error, setError, save };
}

export interface WorkspaceInfo {
  name: string | null;
  help: string;
  workspace_id: string;
  url: string;
}

export function WorkspaceInfoEditor({ load, saveEdit, close }: {
  load: () => Promise<WorkspaceInfo>;
  saveEdit: SaveEdit;
  close: () => void;
}) {
  const [info, setInfo] = useState<WorkspaceInfo>();
  const [name, setName] = useState('');
  const [help, setHelp] = useState('');
  const { saving, error, setError, save } = useConfigurationSave(saveEdit);

  useEffect(() => {
    let mounted = true;
    void load().then((result) => {
      if (!mounted) return;
      setInfo(result);
      setName(result.name ?? '');
      setHelp(result.help);
    }).catch((reason: Error) => {
      if (mounted) setError(reason.message);
    });
    return () => { mounted = false; };
  }, [load, setError]);

  const changed = info && (name !== (info.name ?? '') || help !== info.help);
  return (
    <EditorDialog title="Info" close={close}>
      {!info && !error && <p role="status">Loading workflow info…</p>}
      {info && (
        <fieldset disabled={saving}>
          <form onSubmit={(event) => {
            event.preventDefault();
            if (!changed) return;
            const updates: Record<string, unknown> = {};
            if (name !== (info.name ?? '')) updates.name = name || null;
            if (help !== info.help) updates.help = help;
            void save('updateWorkspaceInfo', updates, close);
          }}>
            <label>Name <input value={name} onChange={(event) => setName(event.target.value)} /></label>
            {info.workspace_id !== info.name && <small>Workspace ID {info.workspace_id}</small>}
            <label>Help text <textarea rows={8} value={help} onChange={(event) => setHelp(event.target.value)} /></label>
            <div className="configuration-actions">
              <button type="submit" disabled={!changed}>Save</button>
            </div>
          </form>
        </fieldset>
      )}
      {error && <p role="alert">{error}</p>}
    </EditorDialog>
  );
}

export function WrapperEditor({ wrappers, saveEdit, close }: EditorProps) {
  const [editing, setEditing] = useState<string | null>(null);
  const [id, setId] = useState('');
  const [template, setTemplate] = useState('{}');
  const { saving, error, setError, save } = useConfigurationSave(saveEdit);
  const existing = editing !== null && Object.prototype.hasOwnProperty.call(wrappers, editing);

  function select(wrapper: string | null) {
    setEditing(wrapper);
    setId(wrapper ?? '');
    setTemplate(wrapper === null ? '{}' : wrappers[wrapper]);
    setError('');
  }

  return (
    <EditorDialog title="Wrappers" close={close}>
      <fieldset disabled={saving}>
        <label>
          Saved wrapper
          <select value={existing ? editing : ''} onChange={(event) => select(event.target.value || null)}>
            <option value="">New wrapper</option>
            {Object.keys(wrappers).map((key) => <option key={key}>{key}</option>)}
          </select>
        </label>
        <form onSubmit={(event) => {
          event.preventDefault();
          const wrapperId = editing ?? id.trim();
          void save(editing === null ? 'addWrapper' : 'updateWrapper', {
            wrapper_id: wrapperId, template
          }, () => setEditing(wrapperId));
        }}>
          <label>Wrapper ID <input value={id} onChange={(event) => setId(event.target.value)} required readOnly={editing !== null} /></label>
          <label>
            Shell template
            <textarea rows={8} value={template} onChange={(event) => setTemplate(event.target.value)} required />
          </label>
          <small>Each <code>{'{}'}</code> is replaced verbatim. Add shell quotes in the template where needed.</small>
          <div className="configuration-actions">
            {existing && <button type="button" onClick={() => void save('removeWrapper', { wrapper_id: editing }, () => select(null))}>Delete wrapper</button>}
            <button type="submit" disabled={!id.trim() || (editing !== null && !existing)}>Save wrapper</button>
          </div>
        </form>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </EditorDialog>
  );
}

function move<T>(items: T[], index: number, delta: number): T[] {
  const ordered = [...items];
  const [item] = ordered.splice(index, 1);
  ordered.splice(index + delta, 0, item);
  return ordered;
}

function OrderButtons({ label, index, count, onMove }: {
  label: string; index: number; count: number; onMove: (delta: number) => void;
}) {
  return (
    <>
      <button type="button" aria-label={'Move ' + label + ' up'} disabled={index === 0} onClick={() => onMove(-1)}>↑</button>
      <button type="button" aria-label={'Move ' + label + ' down'} disabled={index === count - 1} onClick={() => onMove(1)}>↓</button>
    </>
  );
}

const MAX_WRAPPER_PREVIEW_LENGTH = 65_536;

function composeGroupWrapper(assignments: string[], wrappers: Record<string, string>): { template: string } | { message: string } {
  if (!assignments.length) return { message: 'No wrappers assigned.' };

  let template = '{}';
  for (const id of assignments) {
    if (!Object.prototype.hasOwnProperty.call(wrappers, id)) {
      return { message: `Wrapper “${id}” is unavailable.` };
    }

    const outer = wrappers[id];
    // The inner template is at least as long as the placeholder it replaces.
    const parts = outer.length <= MAX_WRAPPER_PREVIEW_LENGTH ? outer.split('{}') : null;
    if (!parts || outer.length + (parts.length - 1) * (template.length - 2) > MAX_WRAPPER_PREVIEW_LENGTH) {
      return { message: 'Preview is too large to display.' };
    }
    template = parts.join(template);
  }
  return { template };
}

export function GroupEditor({ wrappers, groups, nodes, selectedNodes, selectedGroup, onSelectGroup, saveEdit, close }: EditorProps & {
  groups: WorkflowGroup[];
  nodes: { id: string; label: string }[];
  selectedNodes: string[];
  selectedGroup: string;
  onSelectGroup: (groupId: string) => void;
}) {
  const initialGroup = groups.find((group) => group.id === selectedGroup);
  const [editing, setEditing] = useState(initialGroup?.id ?? null);
  const [id, setId] = useState(initialGroup?.id ?? '');
  const [members, setMembers] = useState(initialGroup?.nodes ?? selectedNodes);
  const [assignments, setAssignments] = useState(initialGroup?.wrappers ?? []);
  const [wrapperToAdd, setWrapperToAdd] = useState('');
  const { saving, error, setError, save } = useConfigurationSave(saveEdit);
  const isAll = id === 'all';
  const existing = groups.some((group) => group.id === editing);
  const preview = composeGroupWrapper(assignments, wrappers);

  function select(group?: WorkflowGroup) {
    if (group) onSelectGroup(group.id);
    setEditing(group?.id ?? null);
    setId(group?.id ?? '');
    setMembers(group?.nodes ?? selectedNodes);
    setAssignments(group?.wrappers ?? []);
    setWrapperToAdd('');
    setError('');
  }

  return (
    <EditorDialog title="Groups" close={close}>
      <fieldset disabled={saving}>
        <section aria-labelledby="group-order-title">
          <h3 id="group-order-title">Group order <small>Inner to outer</small></h3>
          <button type="button" onClick={() => select()}>New group</button>
          <ol className="configuration-order">
            {groups.map((group, index) => (
              <li key={group.id}>
                <button type="button" aria-pressed={editing === group.id} onClick={() => select(group)}>{group.id}</button>
                <OrderButtons label={group.id} index={index} count={groups.length} onMove={(delta) => {
                  const order = move(groups, index, delta).map((entry) => entry.id);
                  void save('reorderGroups', { group_ids: order });
                }} />
              </li>
            ))}
          </ol>
        </section>
        <form onSubmit={(event) => {
          event.preventDefault();
          const groupId = editing ?? id;
          void save(editing === null ? 'addGroup' : 'updateGroup', {
            group_id: groupId,
            wrappers: assignments,
            ...(isAll ? {} : { node_ids: members.filter((member) => nodes.some((node) => node.id === member)) }),
          }, () => setEditing(groupId));
        }}>
          <label>
            Group ID
            <input value={id} onChange={(event) => setId(event.target.value)} required
              pattern={String.raw`\S+`} title="Use a group ID without whitespace." readOnly={editing !== null} />
          </label>
          {isAll ? <small>The all group includes every node.</small> : (
            <label>
              Nodes
              <select multiple value={members} onChange={(event) => setMembers(
                Array.from(event.target.selectedOptions, (option) => option.value)
              )}>
                {nodes.map((node) => <option value={node.id} key={node.id}>{node.label} ({node.id})</option>)}
              </select>
            </label>
          )}
          <h3>Assigned wrappers <small>Inner to outer</small></h3>
          <div className="configuration-actions">
            <select aria-label="Wrapper to assign" value={wrapperToAdd} onChange={(event) => setWrapperToAdd(event.target.value)}>
              <option value="">Choose a wrapper</option>
              {Object.keys(wrappers).map((key) => <option key={key}>{key}</option>)}
            </select>
            <button type="button" disabled={!Object.prototype.hasOwnProperty.call(wrappers, wrapperToAdd)} onClick={() => {
              setAssignments([...assignments, wrapperToAdd]);
            }}>Add wrapper</button>
          </div>
          <ol className="configuration-order">
            {assignments.map((wrapper, index) => (
              <li key={index}>
                <span>{wrapper}</span>
                <OrderButtons label={wrapper + ' assignment ' + (index + 1)} index={index} count={assignments.length}
                  onMove={(delta) => setAssignments(move(assignments, index, delta))} />
                <button type="button" onClick={() => setAssignments(assignments.filter((_, position) => position !== index))}>
                  Remove
                </button>
              </li>
            ))}
          </ol>
          <section className="configuration-preview" aria-labelledby="group-wrapper-preview-title">
            <h3 id="group-wrapper-preview-title">Group wrapper preview</h3>
            {'template' in preview ? (
              <pre tabIndex={0} aria-labelledby="group-wrapper-preview-title"><code>{preview.template}</code></pre>
            ) : <small>{preview.message}</small>}
          </section>
          <div className="configuration-actions">
            {existing && <button type="button" onClick={() => void save('removeGroup', { group_id: editing }, () => select())}>Delete group</button>}
            <button type="submit" disabled={!id.trim() || (editing !== null && !existing)}>Save group</button>
          </div>
        </form>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </EditorDialog>
  );
}
