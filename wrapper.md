# Workforce wrappers and groups

## Scope

Add reusable shell wrappers to workfiles and use the existing groups to assign them to nodes. The browser exposes two editors, **Wrappers** and **Groups**, and shows the saved wrapper chain for the selected node. The server resolves the current saved chain and command when it dispatches the node.

Adopt the new workfile schema directly. Update bundled workfiles, fixtures, and active documentation in the same change. Defer rendered-command previews, syntax highlighting, drag-and-drop, and canvas decorations.

## Workfile and execution contract

```yaml
wrappers:
  container: |-
    apptainer exec biobakery.sif bash -s <<'CONTAINER_COMMAND'
    {}
    CONTAINER_COMMAND
  slurm: |-
    srun --cpus-per-task=16 bash -s <<'SLURM_COMMAND'
    {}
    SLURM_COMMAND
  tail: |-
    set -o pipefail
    (
    {}
    ) 2>&1 | tail -n 20
  workdir: |-
    cd ~/work && (
    {}
    )
groups:
  - id: preprocessing
    nodes: [kneaddata, metaphlan]
    wrappers: [container]
  - id: heavy
    nodes: [metaphlan]
    wrappers: [slurm, tail]
  - id: all
    wrappers: [workdir]
```

- Store definitions as a mapping from wrapper ID to template string. Store groups as an ordered list of records. Either top-level field may be omitted and defaults to an empty collection.
- Group IDs cannot contain whitespace. An ordinary group requires a `nodes` list and may be empty. A group may omit `wrappers` to serve as a named node selection. Omitting node IDs when creating an ordinary group through the CLI or API creates an empty group. The reserved `all` group omits `nodes` and includes every current node, including nodes added later. It follows the same ordering rules as any group and can be selected only when explicitly defined.
- Apply matching groups and each group's wrappers in their listed order, from innermost to outermost. Every occurrence applies, even if two matching groups reference the same wrapper. In the example, the chain for `metaphlan` is `container → slurm → tail → workdir`.
- Each template requires at least one literal `{}`. For each layer, replace every occurrence with the accumulated command verbatim, starting with the raw node command. Leave all other braces literal. The template supplies any shell quotes. Evaluate the outer command with Bash so outermost templates can use Bash features such as `pipefail`. Use the existing Bash execution behavior for a node with an empty chain.
- Retain the existing per-run `--wrapper TEMPLATE` option as a transient outermost layer for linked and detached runs. Apply the same `{}` contract and validate it before enrollment. The workfile and the saved-chain readout contain only configured group assignments.
- All CLI run forms accept uppercase parameters such as `--INPUT results/test.tsv` and `--WORK=results/work`. They override matching exported values in the run request’s environment. With remote endpoints, relative workfile paths and `-o` are resolved from the server’s working directory. Loopback connections use the caller’s working directory for those paths.

## Implementation

1. **Workfile model and edits.** Update the loader and saver in `workforce/workfile.py` to share validation with graph mutations. Validate unique IDs, template strings, group membership, and wrapper references. Reject duplicate node IDs within a group and reject a `nodes` field on `all`. Reject the old singular `wrapper` and mapping-shaped `groups` with a message naming the replacement fields. Initialize new workspaces with empty definitions and groups. Have the GraphML converter emit the new schema for wrapper-free inputs and fail with instructions to rewrite any GraphML wrapper as a named `{}` template assigned to `all`.
2. **Group membership and scheduling.** Centralize the group membership lookup and use it for both named run selection and wrapper resolution. Route node deletion through the same group cleanup for local edits and workspace mutations. Remove deleted node IDs from ordinary groups, keeping the group and its assignments. Use a shared server resolver to produce ordered `{group_id, wrapper_id}` entries and render their templates. Keep the first enrollment's environment, directory, and transient wrapper for overlapping requests. At dispatch, render the latest saved node command and chain for linked, detached, and forced runs. Clear the captured request settings through the existing scheduler cleanup.
3. **Workspace API and clients.** Expose `graph.wrappers` and ordered `graph.groups` in full graph responses and updates. Include a derived `wrapper_chain` on each node in those responses using the same resolver that dispatch uses. Keep position-only updates independent of the chain. Replace the singular edit endpoint with `POST /wrappers` to create a definition, `PUT /wrappers/{id}` to update its template, and `DELETE /wrappers/{id}` to delete it. Read definitions from the graph response. Keep IDs fixed after creation and return a conflict if a group still references a definition being deleted. Extend `POST /groups` to accept an ordered `wrappers` list alongside `group_id` and `node_ids`. Add `PATCH /groups/{id}` for membership and wrapper edits and `PUT /group-order` with `{group_ids: [...]}` to reorder the full list. Reject stale reorders whose IDs differ from the current set. Keep group listing and deletion, with listings in execution order and with resolved members for `all`. These paths are relative to the existing workspace URL.
4. **Persistence and CLI.** Run each edit through the existing serialized workspace mutation path. Validate before replacing graph configuration, publish the updated graph, and use the existing linked-workfile persistence and link status. Copy or replace nested configuration during mutations so an invalid edit cannot leak into the current graph. Update the OpenAPI and desktop bridge for the new operations. Change the CLI to `wrapper ls`, `wrapper add ID TEMPLATE`, `wrapper edit ID TEMPLATE`, and `wrapper rm ID`. Keep CLI group listing, adding, removing, and run selection available. Support wrapper assignment and group reordering through the browser and workfile in this version.
5. **Browser editor.** Replace the singular wrapper modal with a **Wrappers** editor containing a list and multiline template input. The **Groups** editor selects a group’s saved nodes on the canvas when you choose it. It supports membership edits, ordered wrapper assignment, and up/down buttons for both ordering levels. Save group order immediately. Save membership and assignment order with the group form. Allow overlap, show group order as inner to outer, and hide membership controls for `all`. Use the current canvas selection when starting a new ordinary group. Show save failures beside the editor and refresh saved data through the existing graph update flow. Show the server-provided chain with group names in the node inspector under **Wrappers**. Rebuild and package the frontend using `build-frontend.sh`.

## Acceptance checks

- Round-trip overlapping groups, empty groups, multiline templates, an omitted configuration, and reordered groups. Verify clear errors for the old schema, duplicate IDs, missing references, and invalid placeholders. Verify node deletion and wrapper deletion leave valid configuration and that failed edits leave the graph intact.
- Run local Bash integration tests for nested wrapper order, single and double quotes, dollar expansions, literal braces and newlines, and failure propagation through the outermost `tail` wrapper. Cover an empty chain and the transient run wrapper. Use local commands to model the container and scheduler layers.
- Block a downstream node behind an upstream node. Change the downstream node's command, group membership, and template before dispatch, then join with an overlapping request. Verify queued nodes use current saved commands and assignments with the first enrollment’s run arguments. Exercise linked, detached, and forced execution, including `--group all` and a detached output workfile.
- In the packaged browser, create and edit wrappers, assign overlapping groups, reorder both lists, and confirm that selecting a group in the editor and opening the inspector use the saved data after a reload. Verify that a referenced wrapper cannot be deleted and that a new node is included in `all`.
- Run the Python test suite and frontend build. Update the existing API, CLI, and packaging tests for the new schema and editor entry points.
