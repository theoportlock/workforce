import pytest

from workforce import __main__ as cli


def test_bare_workfile_requires_linked_run(tmp_path, capsys):
    path = tmp_path / "workflow.wf"
    with pytest.raises(SystemExit) as exit_info:
        cli.main([str(path)])
    assert exit_info.value.code == 2
    assert "space run" in capsys.readouterr().err


def test_bare_registered_id_runs_through_shared_resolver(monkeypatch):
    requests = []
    runs = []

    def list_workspaces(client, **options):
        requests.append((client.exact_id, options))
        return [{
            "workspace_id": "sample",
            "workfile_path": "/server/sample.graphml",
            "url": "http://server:5049/workspace/~c2FtcGxl",
        }]

    class RecordingRunner:
        def __init__(self, url, **kwargs):
            runs.append((url, kwargs))

        def start(self, initial_nodes):
            runs.append(initial_nodes)

    monkeypatch.setattr(cli.WorkspaceClient, "list", list_workspaces)
    monkeypatch.setattr("workforce.run.client.Runner", RecordingRunner)

    assert cli.main(["sample", "--server-url", "http://server:5049", "--nodes", "first"]) == 0
    assert requests == [("sample", {"target": True})]
    assert runs[0][0].startswith("http://server:5049/workspace/~")
    assert runs[1] == ["first"]


def test_bare_help_has_no_side_effects(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("help should not connect to the server")

    monkeypatch.setattr(cli.WorkspaceClient, "request", unexpected)
    assert cli.main([]) == 0
    assert "usage:" in capsys.readouterr().out
