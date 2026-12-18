import pytest

from workforce import __main__ as cli
from workforce.utils import RUN_LOCAL_ORIGIN_ENV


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
    monkeypatch.delenv("WORKFORCE_URL", raising=False)
    monkeypatch.delenv("WORKFORCE_SERVER_URL", raising=False)
    monkeypatch.setenv("PARAM", "from client environment")
    assert cli.main([
        "workflow.wf", "--name", "direct", "-o", "out.wf", "--from", "A", "B",
        "--until", "C", "D", "--PARAM", "a ' \nb",
    ]) == 1
    payload = calls[0]
    assert payload["name"] == "direct"
    assert payload["source"] == str(tmp_path / "workflow.wf")
    assert payload["output"] == str(tmp_path / "out.wf")
    assert payload["from"] == ["A", "B"]
    assert payload["until"] == ["C", "D"]
    assert payload["environment"] == {"PARAM": "a ' \nb"}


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
    assert requests == [("sample", {}), ("sample", {"target": True, "run_paths": True})]
    assert runs == ["http://server:5049/workspace/~c2FtcGxl", ["first"]]


def test_bare_help_has_no_side_effects(tmp_path, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("help should not connect to the server")

    monkeypatch.setattr(cli.WorkspaceClient, "request", unexpected)
    assert cli.main([]) == 0
    general_help = capsys.readouterr().out
    assert "usage:" in general_help and "convert" not in general_help
    path = tmp_path / "analysis.wf"
    path.write_text("help: |\n  Workflow details.\n    Indented example.\n", encoding="utf-8")
    with pytest.raises(SystemExit) as result:
        cli.main([str(path), "--help"])
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "Workflow details.\n  Indented example." in help_text and "--name ID" in help_text


def test_explicit_loopback_preserves_server_paths_and_sends_only_flags(tmp_path, monkeypatch):
    calls = []

    class RecordingRunner:
        def __init__(self, client, workspace=None):
            assert workspace is None

        def start(self, payload):
            calls.append(payload)

    monkeypatch.setattr("workforce.run.client.Runner", RecordingRunner)
    monkeypatch.setattr(cli.WorkspaceClient, "ensure_local_if_needed", lambda _: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INPUT", "exported")
    monkeypatch.setenv("CLIENT_ONLY", "exported")
    assert cli.main([
        "./analysis.wf", "--server-url", cli.DEFAULT_SERVER,
        "--nodes", "prepare", "analyse", "--INPUT", "old",
        "--INPUT", "a ' \nb", "--WORK=-literal", "-o", "results/analysis.out.wf",
    ]) == 0
    payload = calls[0]
    assert payload["source"] == "./analysis.wf"
    assert payload["output"] == "results/analysis.out.wf"
    assert payload["nodes"] == ["prepare", "analyse"]
    assert payload["environment"] == {"INPUT": "a ' \nb", "WORK": "-literal"}


def test_missing_uppercase_argument_value_is_a_cli_error(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["space", "run", "--INPUT"])
    assert error.value.code == 2
    assert "expected one argument" in capsys.readouterr().err


def test_nested_run_uses_caller_path_for_its_own_server(tmp_path, monkeypatch):
    endpoint = "http://workforce.example"
    monkeypatch.setenv(RUN_LOCAL_ORIGIN_ENV, endpoint)
    monkeypatch.chdir(tmp_path)
    assert cli.WorkspaceClient(endpoint).run_path("child.wf") == str(tmp_path / "child.wf")
    assert cli.WorkspaceClient("http://other.example").run_path("child.wf") == "child.wf"


@pytest.mark.parametrize("selection", ["flag", "WORKFORCE_URL", "WORKFORCE_SERVER_URL", "workspace URL", "default"])
def test_only_implicit_default_can_start_server(selection, monkeypatch, capsys):
    monkeypatch.delenv("WORKFORCE_URL", raising=False)
    monkeypatch.delenv("WORKFORCE_SERVER_URL", raising=False)
    command = ["space", "run"]
    if selection == "flag":
        command += ["--server-url", cli.DEFAULT_SERVER]
    elif selection == "workspace URL":
        command += [f"{cli.DEFAULT_SERVER}/workspace/~ZXhhbXBsZQ"]
    elif selection != "default":
        monkeypatch.setenv(selection, cli.DEFAULT_SERVER)

    starts = []

    def list_workspaces(client, **options):
        if not starts:
            raise cli.EndpointUnavailable(f"Cannot connect to Workforce server at {client.origin}")
        return [{"workspace_id": "example"}]

    class Runner:
        def __init__(self, client, workspace):
            assert workspace["workspace_id"] == "example"

        def start(self, payload):
            return 0

    monkeypatch.setattr(cli.WorkspaceClient, "list", list_workspaces)
    monkeypatch.setattr("workforce.server.start_server", lambda **kwargs: starts.append(kwargs))
    monkeypatch.setattr("workforce.run.client.Runner", Runner)

    if selection == "default":
        assert cli.main(command) == 0
        assert starts == [{"host": "127.0.0.1", "port": 5049, "on_demand": True}]
    else:
        assert cli.main(command) == 1
        assert f"Cannot connect to Workforce server at {cli.DEFAULT_SERVER}" in capsys.readouterr().err
        assert starts == []
