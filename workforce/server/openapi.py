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
WORKSPACE_API = {
    "openapi": "3.1.0",
    "info": {"title": "Workforce Workspace API", "version": "2.1"},
    "paths": {
        "/workspaces": {
            "get": {
                "summary": "List or resolve registered workspaces",
                "parameters": [
                    query("path", "Workfile path on the server filesystem."),
                    query("id", "Workspace ID. Used as a fallback if a supplied path is unlinked."),
                    query("processes", "Include queued and running nodes when set to 1.", {"enum": ["1"]}),
                ],
                "responses": {
                    "200": response("Workspace list", {
                        "type": "object",
                        "properties": {
                            "server": {"type": "object"},
                            "workspaces": {"type": "array", "items": WORKSPACE},
                        },
                    }),
                    "404": response("The requested workspace is unloaded.", ERROR),
                },
            }
        },
        "/workspace/register": {
            "post": {
                "summary": "Register an existing linked YAML workfile",
                "description": "Use the supplied name, the YAML name, or an ID derived from the workfile path.",
                "requestBody": body({
                    "path": STRING,
                    "name": {"type": ["string", "null"]},
                    "autounload": BOOLEAN,
                    "reuse": {"type": "boolean", "default": False},
                }, ("path",)),
                "responses": {
                    "200": response("Registered workspace", WORKSPACE),
                    "400": response("Invalid workfile or workspace ID", ERROR),
                    "404": response("Workfile not found", ERROR),
                    "409": response("The workfile or workspace ID is already registered", ERROR),
                },
            }
        },
        "/workspace/new": {
            "post": {
                "summary": "Create an empty workspace",
                "description": "Supply a name for an unlinked workspace or a path for a new YAML workfile with an optional name.",
                "requestBody": body({"name": STRING, "path": STRING}),
                "responses": {
                    "201": response("Created workspace", WORKSPACE),
                    "400": response("Invalid name or path", ERROR),
                    "409": response("Workspace ID or workfile already exists", ERROR),
                },
            }
        },
        "/workspace/{workspace}": {
            "parameters": [WORKSPACE_PATH],
            "delete": {
                "summary": "Unload an idle workspace",
                "responses": {
                    "200": response("Workspace unloaded"),
                    "404": response("Workspace not found", ERROR),
                    "409": response("Workspace has active runs", ERROR),
                },
            },
        },
        "/workspace/{workspace}/save-as": {
            "parameters": [WORKSPACE_PATH],
            "post": {
                "summary": "Save and relink a workspace",
                "requestBody": body({"new_path": STRING, "force": BOOLEAN}, ("new_path",)),
                "responses": {
                    "200": response("Saved workspace with its original ID", WORKSPACE),
                    "400": response("The workfile could not be written", ERROR),
                    "404": response("Workspace not found", ERROR),
                    "409": response("Path is already linked or the file exists and force is false", ERROR),
                },
            },
        },
        "/workspace/{workspace}/info": {
            "parameters": [WORKSPACE_PATH],
            "get": {
                "summary": "Read workspace metadata and its current ID",
                "responses": {
                    "200": response("Workspace info", INFO),
                    "404": response("Workspace not found", ERROR),
                },
            },
            "patch": {
                "summary": "Save workflow name and help",
                "description": (
                    "Send either or both fields. Null clears a linked workfile name and restores its path-based ID. "
                    "An empty help string clears the help text. A name change takes effect immediately."
                ),
                "requestBody": body(INFO_FIELDS),
                "responses": {
                    "200": response("Saved workspace info", INFO),
                    "400": response("Invalid metadata or unwritable workfile", ERROR),
                    "404": response("Workspace not found", ERROR),
                    "409": response("Workspace ID already loaded or workspace is detached", ERROR),
                },
            },
        },
        "/workspace/{workspace}/run": {
            "parameters": [WORKSPACE_PATH],
            "post": {
                "summary": "Enrol a linked workspace selection",
                "description": (
                    "Use nodes, group, or the intersection of the supplied from and until boundaries. "
                    "Supply the Socket.IO SID of a joined subscriber to receive node_output and run_complete."
                ),
                "requestBody": body(RUN),
                "responses": {
                    "202": response("Selection accepted"),
                    "400": response("Invalid selection, settings, output path, or subscription", ERROR),
                    "404": response("Workspace not found", ERROR),
                    "409": response("This subscriber already awaits a result", ERROR),
                },
            },
        },
        "/workspace/detached/run": {
            "post": {
                "summary": "Run a YAML workfile in a temporary workspace",
                "description": (
                    "Source and output paths refer to the server filesystem. "
                    "Use the supplied name, the YAML name, or a temporary ID."
                ),
                "requestBody": body({**RUN, "source": STRING, "name": STRING},
                                    ("source", "socketio_sid")),
                "responses": {
                    "202": response("Detached selection accepted"),
                    "400": response("Invalid source, selection, output path, or subscription", ERROR),
                    "404": response("Source workfile not found", ERROR),
                    "409": response("Workspace ID already loaded", ERROR),
                },
            },
        },
        "/workspace/{workspace}/stop": {
            "parameters": [WORKSPACE_PATH],
            "post": {
                "summary": "Stop subprocesses and optionally cancel queued work for selected nodes",
                "requestBody": body({**SELECTION, "cancel_queued": BOOLEAN}),
                "responses": {"200": response("Stop results"), "400": response("Invalid selection", ERROR)},
            },
        },
        "/server/shutdown": {
            "post": {
                "summary": "Request shutdown of the selected server",
                "responses": {
                    "202": response("Shutdown accepted"),
                    "503": response("The current server does not support shutdown", ERROR),
                },
            }
        },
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
        "get": {"summary": summary, "responses": {
            "200": response(summary), "404": response("Workspace or node not found", ERROR),
        }},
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
    ("open-node-workfiles", "Open workfiles named in selected node commands", {"node_id": STRING, "node_ids": NODE_IDS}),
):
    route = WORKSPACE_API["paths"].setdefault(
        f"/workspace/{{workspace}}/{suffix}", {"parameters": [WORKSPACE_PATH]},
    )
    route["post"] = {
        "summary": summary,
        "requestBody": body(properties),
        "responses": {
            "200": response("Request completed"),
            "400": response("Invalid input", ERROR),
            "404": response("Workspace or graph element not found", ERROR),
            "409": response("ID or edge already exists", ERROR),
        },
    }

WORKSPACE_API["paths"]["/workspace/{workspace}/groups/{group_id}"] = {
    "parameters": [WORKSPACE_PATH, {"in": "path", "name": "group_id", "required": True, "schema": STRING}],
    "delete": {"summary": "Remove a group", "responses": {
        "200": response("Group removed"), "404": response("Group or workspace not found", ERROR),
    }},
}


def configuration_operation(summary, properties=None, required=()):
    operation = {"summary": summary, "responses": {
        "200": response("Request completed"),
        "400": response("Invalid input", ERROR),
        "404": response("Workspace or graph element not found", ERROR),
        "409": response("Configuration conflict", ERROR),
    }}
    if properties is not None:
        operation["requestBody"] = body(properties, required)
    return operation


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
