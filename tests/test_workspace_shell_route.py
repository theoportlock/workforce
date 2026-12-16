import re

from workforce import workfile

from flask import Flask, g, request
from types import SimpleNamespace

import networkx as nx
from workforce.server import destroy_context, get_context

from workforce.server import routes
from workforce.utils import compute_workspace_id


def build_test_app(ctx_map=None):
    app = Flask(__name__)
    app.config["TESTING"] = True
    routes.register_routes(app)
    app.test_ctx_map = ctx_map or {}

    @app.before_request
    def _inject_test_ctx():
        if request.path.startswith("/workspace/"):
            parts = request.path.strip("/").split("/")
            if len(parts) >= 2:
                ws_id = parts[1]
                g.ctx = app.test_ctx_map.get(ws_id)

    return app


def test_workspace_shell_returns_html_for_known_workspace():
    workspace_id = "ws_abc12345"
    app = build_test_app(ctx_map={workspace_id: SimpleNamespace(workfile_path=None, link_status=lambda: "unlinked")})

    with app.test_client() as client:
        response = client.get(f"/workspace/{workspace_id}")

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    html = response.get_data(as_text=True)
    assert '<div id="app"></div>' in html or '<div id="root"></div>' in html
    assert f'window.__WORKSPACE_ID__ = "{workspace_id}"' in html
    assert f'window.__WORKSPACE_BASE_URL__ = "/workspace/{workspace_id}"' in html
    assert 'window.workforceLaunchContext' in html
    assert f'/workspace/{workspace_id}/static/assets/index-' in html
    assert '<script src="./static/app.js"></script>' not in html


def test_workspace_shell_returns_404_for_invalid_workspace_id():
    app = build_test_app()

    with app.test_client() as client:
        response = client.get("/workspace/not-a-valid-id")

    assert response.status_code == 404
    data = response.get_json()
    assert data["error"] == "Invalid workspace ID format"


def test_workspace_shell_returns_404_for_unknown_workspace():
    app = build_test_app()

    with app.test_client() as client:
        response = client.get("/workspace/ws_deadbeef")

    assert response.status_code == 404
    data = response.get_json()
    assert data["error"] == "Workspace not found"


def test_workspace_static_asset_route_serves_loader_for_known_workspace():
    workspace_id = "ws_abc12345"
    app = build_test_app(ctx_map={workspace_id: SimpleNamespace(workfile_path=None, link_status=lambda: "unlinked")})

    with app.test_client() as client:
        response = client.get(f"/workspace/{workspace_id}/static/app.js")

    assert response.status_code == 200
    assert response.mimetype in {"text/javascript", "application/javascript"}
    body = response.get_data(as_text=True)
    assert 'assets/manifest.json' in body


def test_workspace_static_asset_route_rejects_unknown_workspace():
    app = build_test_app()

    with app.test_client() as client:
        response = client.get('/workspace/ws_deadbeef/static/app.js')

    assert response.status_code == 404
    data = response.get_json()
    assert data['error'] == 'Workspace not found'


def test_existing_workfile_bookmark_redirects_to_canonical_workspace(tmp_path):
    workfile_path = tmp_path / "example.wf"
    workfile.save(nx.DiGraph(), workfile_path)
    old_workspace_id = compute_workspace_id(str(workfile_path), hash_length=8)
    workspace_id = compute_workspace_id(str(workfile_path))
    app = build_test_app()

    try:
        with app.test_client() as client:
            response = client.get(
                f"/workspace/{old_workspace_id}", query_string={"workfile_path": str(workfile_path)}
            )
            assert response.status_code == 302
            assert response.location.endswith(f"/workspace/{workspace_id}")
            assert get_context(workspace_id) is not None
    finally:
        destroy_context(workspace_id)

def test_home_shell_serves_its_own_assets_and_on_demand_setting():
    app = build_test_app()
    with app.test_client() as client:
        html = client.get("/").get_data(as_text=True)
        assert "window.workforceHome =" in html
        assert '"onDemand": false' in html
        assert "window.workforceLaunchContext" not in html
        assets = re.findall(r'(?:src|href)="([^"]+)"', html)
        assert any("/assets/home-" in path and path.endswith(".js") for path in assets)
        assert any(path.endswith(".css") for path in assets)
        for path in assets:
            assert path.startswith("/frontend/")
            assert client.get(path).status_code == 200
        app.config["WORKFORCE_LAST_REQUEST"] = 0
        assert b'"onDemand": true' in client.get("/").data
