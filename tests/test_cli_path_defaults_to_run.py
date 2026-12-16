import pytest

from workforce import __main__ as cli


def test_bare_workfile_submits_detached_source_and_output(tmp_path, monkeypatch):
    calls = []

    class RecordingRunner:
        def __init__(self, client, workspace=None):
            assert workspace is None

        def start(self, payload):
            calls.append(payload)
            return 1

    monkeypatch.setattr("workforce.run.client.Runner", RecordingRunner)
    monkeypatch.setattr(cli.WorkspaceClient, "ensure_local_if_needed", lambda _: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PARAM", "a ' \nb")
    monkeypatch.setenv("ignored", "lowercase")
    assert cli.main(["workflow.wf", "-o", "out.wf", "--from", "A", "B", "--until", "C", "D"]) == 1
    payload = calls[0]
    assert payload["source"] == str(tmp_path / "workflow.wf")
    assert payload["output"] == str(tmp_path / "out.wf")
    assert payload["from"] == ["A", "B"]
    assert payload["until"] == ["C", "D"]
    assert payload["environment"]["PARAM"] == "a ' \nb"
    assert "ignored" not in payload["environment"]


def test_bare_registered_id_runs_through_shared_resolver(monkeypatch):
    requests, runs = [], []

    def list_workspaces(client, **options):
        requests.append((client.exact_id, options))
        return [{
            "workspace_id": "sample", "workfile_path": "/server/sample.wf",
            "url": "http://server:5049/workspace/~c2FtcGxl",
        }]

    class RecordingRunner:
        def __init__(self, client, workspace):
            runs.append(workspace["url"])

        def start(self, payload):
            runs.append(payload["nodes"])

    monkeypatch.setattr(cli.WorkspaceClient, "list", list_workspaces)
    monkeypatch.setattr("workforce.run.client.Runner", RecordingRunner)
    assert cli.main(["sample", "--server-url", "http://server:5049", "--nodes", "first"]) == 0
    assert requests == [("sample", {}), ("sample", {"target": True})]
    assert runs == ["http://server:5049/workspace/~c2FtcGxl", ["first"]]


def test_bare_help_has_no_side_effects(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("help should not connect to the server")

    monkeypatch.setattr(cli.WorkspaceClient, "request", unexpected)
    assert cli.main([]) == 0
    assert "usage:" in capsys.readouterr().out
