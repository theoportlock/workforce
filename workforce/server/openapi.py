"""OpenAPI description of the workspace API."""

STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}
NODE_IDS = {"type": "array", "items": STRING}
WRAPPERS = {"type": "object", "additionalProperties": STRING}
GROUP = {"type": "object", "required": ["id", "wrappers"], "properties": {
    "id": STRING, "nodes": NODE_IDS, "wrappers": NODE_IDS,
}}
CHAIN = {"type": "array", "items": {"type": "object", "required": ["group_id", "wrapper_id"], "properties": {
    "group_id": STRING, "wrapper_id": STRING,
}}}
EDGE_TYPE = {"enum": ["blocking", "non-blocking"]}
SELECTION = {"nodes": NODE_IDS, "group": STRING}
RUN = {
    **SELECTION, "until": {"oneOf": [STRING, NODE_IDS]}, "from": NODE_IDS,
    "wrapper": {**STRING, "description": "Outer shell template with verbatim {} substitution."},
    "socketio_sid": STRING,
    "environment": {"type": "object", "additionalProperties": STRING},
    "output": {
        **STRING,
        "description": "Separate results workfile path relative to the server's working directory. Absolute paths also refer to the server filesystem.",
    },
}
WORKSPACE = {"$ref": "#/components/schemas/Workspace"}
INFO_FIELDS = {"name": {"type": ["string", "null"]}, "help": STRING}
INFO = {
    "type": "object", "required": ["name", "help", "workspace_id", "url"],
    "properties": {**INFO_FIELDS, "workspace_id": STRING, "url": STRING},
}
WORKSPACE_PATH = {
    "in": "path",
    "name": "workspace",
    "required": True,
    "description": "URL segment from the workspace URL returned by the server.",
    "schema": STRING,
}


def response(description, schema=None):
    result = {"description": description}
    if schema is not None:
        result["content"] = {"application/json": {"schema": schema}}
    return result


def body(properties, required=()):
    return {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"type": "object", "properties": properties, "required": list(required)}
            }
        },
    }


def query(name, description, schema=STRING):
    return {"in": "query", "name": name, "description": description, "schema": schema}


ERROR = {"type": "object", "required": ["error"], "properties": {"error": STRING}}


def operation(summary, success, *, schema=None, errors=None, **fields):
    code, description = success
    return {
        "summary": summary,
        "responses": {
            str(code): response(description, schema),
            **{str(status): response(message, ERROR) for status, message in (errors or {}).items()},
        },
        **fields,
    }


def workspace_path(**methods):
    return {"parameters": [WORKSPACE_PATH], **methods}


WORKSPACE_API = {
    "openapi": "3.1.0",
    "info": {"title": "Workforce Workspace API", "version": "2.1"},
    "paths": {
        "/workspaces": {"get": operation(
            "List or resolve registered workspaces", (200, "Workspace list"),
            parameters=[
                query("path", "Workfile path on the server filesystem."),
                query("id", "Workspace ID. Used as a fallback if a supplied path is unlinked."),
                query("processes", "Include queued and running nodes when set to 1.", {"enum": ["1"]}),
            ],
            schema={"type": "object", "properties": {
                "server": {"type": "object"}, "workspaces": {"type": "array", "items": WORKSPACE},
            }},
            errors={404: "The requested workspace is unloaded."},
        )},
        "/workspace/register": {"post": operation(
            "Register an existing linked YAML workfile", (200, "Registered workspace"),
            description="Use the supplied name, the YAML name, or an ID derived from the workfile path.",
            requestBody=body({
                "path": STRING, "name": {"type": ["string", "null"]}, "autounload": BOOLEAN,
                "reuse": {"type": "boolean", "default": False},
            }, ("path",)),
            schema=WORKSPACE,
            errors={
                400: "Invalid workfile or workspace ID", 404: "Workfile not found",
                409: "The workfile or workspace ID is already registered",
            },
        )},
        "/workspace/new": {"post": operation(
            "Create an empty workspace", (201, "Created workspace"),
            description="Supply a name for an unlinked workspace or a path for a new YAML workfile with an optional name.",
            requestBody=body({"name": STRING, "path": STRING}),
            schema=WORKSPACE,
            errors={400: "Invalid name or path", 409: "Workspace ID or workfile already exists"},
        )},
        "/workspace/{workspace}": workspace_path(delete=operation(
            "Unload an idle workspace", (200, "Workspace unloaded"),
            errors={404: "Workspace not found", 409: "Workspace has active runs"},
        )),
        "/workspace/{workspace}/save-as": workspace_path(post=operation(
            "Save and relink a workspace", (200, "Saved workspace with its original ID"),
            requestBody=body({"new_path": STRING, "force": BOOLEAN}, ("new_path",)),
            schema=WORKSPACE,
            errors={
                400: "The workfile could not be written", 404: "Workspace not found",
                409: "Path is already linked or the file exists and force is false",
            },
        )),
        "/workspace/{workspace}/info": workspace_path(
            get=operation(
                "Read workspace metadata and its current ID", (200, "Workspace info"),
                schema=INFO, errors={404: "Workspace not found"},
            ),
            patch=operation(
                "Save workflow name and help", (200, "Saved workspace info"),
                description=(
                    "Send either or both fields. Null clears a linked workfile name and restores its path-based ID. "
                    "An empty help string clears the help text. A name change takes effect immediately."
                ),
                requestBody=body(INFO_FIELDS),
                schema=INFO,
                errors={
                    400: "Invalid metadata or unwritable workfile", 404: "Workspace not found",
                    409: "Workspace ID already loaded or workspace is detached",
                },
            ),
        ),
        "/workspace/{workspace}/run": workspace_path(post=operation(
            "Enrol a linked workspace selection", (202, "Selection accepted"),
            description=(
                "Use nodes, group, or the intersection of the supplied from and until boundaries. "
                "Supply the Socket.IO SID of a joined subscriber to receive node_output and run_complete."
            ),
            requestBody=body(RUN),
            errors={
                400: "Invalid selection, settings, output path, or subscription",
                404: "Workspace not found", 409: "This subscriber already awaits a result",
            },
        )),
        "/workspace/detached/run": {"post": operation(
            "Run a YAML workfile in a temporary workspace", (202, "Detached selection accepted"),
            description=(
                "Source and output paths refer to the server filesystem. "
                "The workspace ID uses the supplied name or the ID derived from the canonical output path, "
                "in that order. Otherwise, the server generates a short temporary ID such as detached-8f2a91c4."
            ),
            requestBody=body({**RUN, "source": STRING, "name": STRING}, ("source", "socketio_sid")),
            errors={
                400: "Invalid source, selection, output path, or subscription",
                404: "Source workfile not found", 409: "Supplied name or output-derived workspace ID already loaded",
            },
        )},
        "/workspace/{workspace}/stop": workspace_path(post=operation(
            "Stop subprocesses and optionally cancel queued work for selected nodes", (200, "Stop results"),
            requestBody=body({**SELECTION, "cancel_queued": BOOLEAN}),
            errors={400: "Invalid selection"},
        )),
        "/server/shutdown": {"post": operation(
            "Request shutdown of the selected server", (202, "Shutdown accepted"),
            errors={503: "The current server does not support shutdown"},
        )},
    },
    "components": {
        "schemas": {
            "Workspace": {
                "type": "object",
                "required": ["workspace_id", "url", "workfile_path", "link_status"],
                "properties": {
                    "workspace_id": STRING,
                    "url": {"type": "string", "format": "uri"},
                    "workfile_path": {"type": ["string", "null"]},
                    "link_status": {"enum": ["unlinked", "linked", "broken"]},
                    "detached": BOOLEAN,
                    "nodes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "node_id": STRING,
                                "status": {"enum": ["ready", "run", "running"]},
                            },
                        },
                    },
                },
            }
        }
    },
}

for suffix, summary in {
    "get-graph": "Get the current graph and saved wrapper chains",
    "list-nodes": "List workspace nodes",
    "list-edges": "List workspace edges",
    "groups": "List groups and the edges between their nodes",
    "clients": "Count workspace subscribers",
    "get-node-log/{node_id}": "Get node status, latest result, and active PID",
}.items():
    parameters = [WORKSPACE_PATH]
    if "{node_id}" in suffix:
        parameters = [*parameters, {"in": "path", "name": "node_id", "required": True, "schema": STRING}]
    WORKSPACE_API["paths"][f"/workspace/{{workspace}}/{suffix}"] = {
        "parameters": parameters,
        "get": operation(summary, (200, summary), errors={404: "Workspace or node not found"}),
    }

for suffix, summary, properties in (
    ("add-node", "Create a command node", {
        "command": STRING, "node_id": STRING, "after": STRING,
        "x": {"type": "number"}, "y": {"type": "number"},
    }),
    ("remove-node", "Remove nodes and their incident edges", {"node_ids": NODE_IDS, "all": BOOLEAN}),
    ("edit-node-command", "Edit a shell command and clear its output", {"node_id": STRING, "command": STRING}),
    ("edit-node-label", "Edit a node display name", {"node_id": STRING, "label": STRING}),
    ("edit-node-position", "Move a node", {"node_id": STRING, "x": {"type": "number"}, "y": {"type": "number"}}),
    ("edit-node-positions", "Move multiple nodes", {"positions": {"type": "array", "items": {"type": "object"}}}),
    ("edit-status", "Edit a node status or request dispatch", {
        "element_type": STRING, "element_id": STRING, "value": STRING,
    }),
    ("edit-statuses", "Apply a status batch", {"updates": {"type": "array", "items": {"type": "object"}}}),
    ("edit-nodes", "Apply one edit to selected nodes or all nodes", {
        "field": {"enum": ["status", "command", "name", "position", "reset"]},
        "value": {"oneOf": [STRING, {
            "type": "array", "items": {"type": ["number", "string"]}, "minItems": 2, "maxItems": 2,
        }]},
        "node_ids": NODE_IDS,
    }),
    ("node-statuses", "Get the latest results for selected nodes or all nodes", {"node_ids": NODE_IDS}),
    ("remove-node-logs", "Clear node results", {"node_ids": NODE_IDS}),
    ("add-edge", "Create a dependency", {"source": STRING, "target": STRING, "edge_type": EDGE_TYPE}),
    ("edit-edge-type", "Change a dependency type", {"edge_id": STRING, "edge_type": EDGE_TYPE}),
    ("remove-edge", "Remove a dependency", {"edge_id": STRING}),
    ("wrappers", "Create a named wrapper", {"wrapper_id": STRING, "template": STRING}),
    ("groups", "Create a group", {"group_id": STRING, "node_ids": NODE_IDS, "wrappers": NODE_IDS}),
):
    route = WORKSPACE_API["paths"].setdefault(
        f"/workspace/{{workspace}}/{suffix}", {"parameters": [WORKSPACE_PATH]},
    )
    route["post"] = operation(
        summary, (200, "Request completed"), requestBody=body(properties),
        errors={400: "Invalid input", 404: "Workspace or graph element not found", 409: "ID or edge already exists"},
    )


WORKSPACE_API["paths"]["/workspace/{workspace}/open-node-workfiles"] = workspace_path(post=operation(
    "Open workfiles named in selected node commands", (200, "Opened workspaces"),
    requestBody=body({"node_id": STRING, "node_ids": NODE_IDS}),
    schema={"type": "object", "required": ["workspaces"], "properties": {
        "workspaces": {"type": "array", "items": WORKSPACE},
        "errors": {"type": "array", "items": STRING, "description": "Registration errors when some workfiles opened."},
    }},
    errors={400: "Invalid input or workfile", 404: "Workspace, node, or referenced workfile not found", 409: "Workspace ID conflict"},
))


WORKSPACE_API["paths"]["/workspace/{workspace}/groups/{group_id}"] = {
    "parameters": [WORKSPACE_PATH, {"in": "path", "name": "group_id", "required": True, "schema": STRING}],
    "delete": {"summary": "Remove a group", "responses": {
        "200": response("Group removed"), "404": response("Group or workspace not found", ERROR),
    }},
}


def configuration_operation(summary, properties=None, required=()):
    fields = {} if properties is None else {"requestBody": body(properties, required)}
    return operation(
        summary, (200, "Request completed"),
        errors={400: "Invalid input", 404: "Workspace or graph element not found", 409: "Configuration conflict"},
        **fields,
    )


paths = WORKSPACE_API["paths"]
paths["/workspace/{workspace}/wrappers"]["post"]["requestBody"] = body(
    {"wrapper_id": STRING, "template": STRING}, ("wrapper_id", "template"),
)
paths["/workspace/{workspace}/wrappers/{wrapper_id}"] = {
    "parameters": [WORKSPACE_PATH, {"in": "path", "name": "wrapper_id", "required": True, "schema": STRING}],
    "put": configuration_operation("Update a named wrapper", {"template": STRING}, ("template",)),
    "delete": configuration_operation("Remove an unreferenced wrapper"),
}
paths["/workspace/{workspace}/groups/{group_id}"]["patch"] = configuration_operation(
    "Change group membership or ordered wrapper assignments", {"node_ids": NODE_IDS, "wrappers": NODE_IDS},
)
paths["/workspace/{workspace}/group-order"] = {
    "parameters": [WORKSPACE_PATH],
    "put": configuration_operation("Set group execution order", {"group_ids": NODE_IDS}, ("group_ids",)),
}
paths["/workspace/{workspace}/get-graph"]["get"]["responses"]["200"] = response("Current graph", {
    "type": "object", "properties": {
        "graph": {"type": "object", "properties": {
            "wrappers": WRAPPERS, "groups": {"type": "array", "items": GROUP},
        }},
        "nodes": {"type": "array", "items": {"type": "object", "properties": {
            "id": STRING, "wrapper_chain": CHAIN,
        }}},
        "links": {"type": "array"},
    },
})
paths["/workspace/{workspace}/groups"]["get"]["responses"]["200"] = response("Groups in execution order", {
    "type": "object", "properties": {"groups": {"type": "array", "items": {
        **GROUP, "properties": {**GROUP["properties"], "edges": NODE_IDS},
    }}},
})

paths["/workspace/{workspace}/get-node-log/{node_id}"]["get"]["responses"]["200"] = response("Node log", {
    "type": "object", "properties": {
        "node_id": STRING,
        "command": {**STRING, "description": "Saved node command."},
        "executed_command": {**STRING, "description": "Shell text after all wrapper substitutions, when available."},
        "log": STRING,
    },
})
