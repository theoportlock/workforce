"""OpenAPI description of the workspace lifecycle API."""

STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}
WORKSPACE = {"$ref": "#/components/schemas/Workspace"}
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
    "info": {"title": "Workforce Workspace API", "version": "1.0"},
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
                "summary": "Register an existing linked GraphML workfile",
                "requestBody": body({
                    "path": STRING,
                    "name": {"type": ["string", "null"]},
                    "autounload": BOOLEAN,
                    "reuse": {"type": "boolean", "default": True},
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
                "description": "Supply a name for an unlinked workspace or a path for a new GraphML workfile.",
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
                "requestBody": body({"new_path": STRING}, ("new_path",)),
                "responses": {
                    "200": response("Saved workspace with its original ID", WORKSPACE),
                    "400": response("The workfile could not be written", ERROR),
                    "404": response("Workspace not found", ERROR),
                    "409": response("Workspace has active runs or path is already linked", ERROR),
                },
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
