import pytest

from workforce import __main__ as cli, utils


def test_open_links_unloaded_workfile_and_opens_server_url(tmp_path, monkeypatch):
    path = tmp_path / "demo.graphml"
    calls = []

    def request(client, method, endpoint, **kwargs):
        calls.append((client.origin, method, endpoint, kwargs))
        if method == "GET":
            if kwargs.get("params"):
                raise cli.ClientError("Workspace is not loaded", 404)
            return {"workspaces": []}
        return {
            "workspace_id": str(path),
            "workfile_path": str(path),
            "url": f"{client.origin}/workspace/{utils.workspace_url_segment(str(path))}",
        }

    opened = []
    monkeypatch.setattr(cli.WorkspaceClient, "request", request)
    monkeypatch.setattr(cli, "_launch_browser", opened.append)

    assert cli.main(["open", str(path), "--server-url", "http://server:6500"]) == 0
    assert calls[-1] == (
        "http://server:6500", "POST", "/workspace/register", {"json": {"path": str(path), "reuse": True}}
    )
    assert opened == ["http://server:6500/workspace/" + utils.workspace_url_segment(str(path))]


def test_open_url_selects_its_server_and_does_not_register(monkeypatch):
    workspace_id = "a workspace / β"
    url = "http://server:6500/workspace/" + utils.workspace_url_segment(workspace_id)
    opened = []

    def request(client, method, endpoint, **kwargs):
        assert client.origin == "http://server:6500"
        assert method == "GET"
        return {"workspaces": [{"workspace_id": workspace_id, "url": url}]}

    monkeypatch.setenv("WORKFORCE_URL", "http://ignored:6500")
    monkeypatch.setattr(cli.WorkspaceClient, "request", request)
    monkeypatch.setattr(cli, "_launch_browser", opened.append)

    assert cli.main(["open", url]) == 0
    assert opened == [url]
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["open", url, "--server-url", "http://different:6500"])
    assert exit_info.value.code == 2
