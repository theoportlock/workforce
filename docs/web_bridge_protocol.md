# Web Bridge Protocol

This document defines the request/response/event envelopes and bridge methods used by the web frontend bridge.

## Protocol versioning

- Current protocol version: `1.0`
- Backward compatibility behavior:
  - Requests without `protocolVersion` are treated as legacy v1 and accepted.
  - Requests with `protocolVersion` set must match an explicitly supported version (`"1"` or `"1.0"`).

## Request envelope

```json
{
  "id": "string-or-number",
  "method": "string",
  "params": {},
  "protocolVersion": "1.0"
}
```

Fields:

- `id`: request correlation ID, echoed in responses.
- `method`: bridge method name.
- `params`: method arguments.
- `protocolVersion`: protocol version for explicit compatibility checks.

## Response envelope

```json
{
  "id": "string-or-number",
  "ok": true,
  "result": {}
}
```

or

```json
{
  "id": "string-or-number",
  "ok": false,
  "error": {
    "type": "ErrorType",
    "message": "Human readable error"
  }
}
```

Fields:

- `id`: same as request ID.
- `ok`: `true` for success, `false` for failures.
- `result`: method result when `ok=true`.
- `error`: error details when `ok=false`.

## Event envelope (pushed to frontend)

```json
{
  "event": "string",
  "payload": {},
  "workspaceId": "ws_xxxxxxxx",
  "ts": 1735689600.123
}
```

Fields:

- `event`: event name.
- `payload`: event data.
- `workspaceId`: workspace identifier.
- `ts`: event timestamp (Unix seconds).

## Supported bridge methods

The bridge maps methods to existing workspace HTTP endpoints.

- `getGraph` → `GET /workspace/<id>/get-graph`
- `getWorkspaceInfo` → `GET /workspace/<id>/info`
- `updateWorkspaceInfo` → `PATCH /workspace/<id>/info`. Accepts `name` and `help` and returns both fields plus the current `workspace_id` and `url`. Connected clients receive the result in a `workspace_info` Socket.IO event.
- `clientConnect` → `POST /workspace/<id>/client-connect`
- `clientDisconnect` → `POST /workspace/<id>/client-disconnect`
- `getClients` → `GET /workspace/<id>/clients`
- `addNode` → `POST /workspace/<id>/add-node`
- `removeNode` → `POST /workspace/<id>/remove-node`
- `addEdge` → `POST /workspace/<id>/add-edge`
- `removeEdge` → `POST /workspace/<id>/remove-edge`
- `editEdgeType` → `POST /workspace/<id>/edit-edge-type`
- `updateNodePosition` → `POST /workspace/<id>/edit-node-position`
- `updateNodePositions` → `POST /workspace/<id>/edit-node-positions`
- `updateNodeLabel` → `POST /workspace/<id>/edit-node-label`
- `updateNodeCommand` → `POST /workspace/<id>/edit-node-command`
- `updateStatus` → `POST /workspace/<id>/edit-status`
- `updateStatuses` → `POST /workspace/<id>/edit-statuses`
- `removeNodeLogs` → `POST /workspace/<id>/remove-node-logs`
- `addWrapper` → `POST /workspace/<id>/wrappers`
- `updateWrapper` → `PUT /workspace/<id>/wrappers/<wrapper_id>`
- `removeWrapper` → `DELETE /workspace/<id>/wrappers/<wrapper_id>`
- `runWorkflow` → `POST /workspace/<id>/run`
- `getNodeLog` → `GET /workspace/<id>/get-node-log/<node_id>`. The formatted log uses the rendered shell text in `executed_command` when available.
- `saveWorkflowAs` → `POST /workspace/<id>/save-as`
- `saveWorkflowAsDialog` → returns `BridgeProtocolError` in web mode (`"unsupported in web mode; client must provide new_path"`)
- `openWorkflow` → `POST /workspace/register`
- `openWorkflowDialog` → returns `BridgeProtocolError` in web mode (`"unsupported in web mode; client must provide path"`)
- `stopRuns` → `POST /workspace/<id>/stop`
- `addGroup` → `POST /workspace/<id>/groups`
- `updateGroup` → `PATCH /workspace/<id>/groups/<group_id>`
- `reorderGroups` → `PUT /workspace/<id>/group-order`
- `removeGroup` → `DELETE /workspace/<id>/groups/<group_id>`
- `openNodeWorkfiles` → `POST /workspace/<id>/open-node-workfiles`. Send selected
  IDs in `node_ids`. The result includes `workspaces` and, when only some
  workfiles could be registered, `errors` describing registration failures.

A run action joins the workspace with its own Socket.IO subscription and
submits its `socketio_sid` with `runWorkflow`. Each `node_output` event for that
caller includes a sequence number, node ID, exit code, stdout, and stderr.
The final `run_complete` event includes `ok`, any node failures, and the
number of output events emitted for that subscription.

## Browser-driven file selection

In web mode, file selection must happen in the browser UI (React frontend), not on the server:

- Frontend chooses a path (for example via browser prompt/modal/native picker integrations).
- Frontend calls `openWorkflow` with `{ "path": "<resolved_path>" }`.
- Frontend calls `saveWorkflowAs` with `{ "new_path": "<resolved_path>" }`.

Bridge dialog methods are intentionally unsupported in web mode to avoid server-side Tk dialogs.
