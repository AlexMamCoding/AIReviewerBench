import json

from aireviewarena.cli import main


def test_public_cli_commands_share_frozen_run(prepared, capsys):
    workspace, config = prepared
    args = ["--workspace", str(workspace)]
    assert main([*args, "preflight", "--config", str(config)]) == 0
    capsys.readouterr()
    assert main([*args, "plan", "--config", str(config)]) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    for command in ("probe", "run", "resume", "analyze", "export"):
        assert main([*args, command, "--run-id", run_id]) == 0
        assert json.loads(capsys.readouterr().out)["run_id"] == run_id
    assert main([*args, "variants", "validate", "--paper-id", "synthetic001"]) == 0
    capsys.readouterr()
    assert (
        main([*args, "variants", "build", "--paper-id", "synthetic001", "--config", str(config)])
        == 0
    )
    capsys.readouterr()
    approval = workspace / "demo_setup/approval.fixture.json"
    assert (
        main(
            [
                *args,
                "variants",
                "annotate",
                "--paper-id",
                "synthetic001",
                "--annotation-file",
                str(approval),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main([*args, "resume", "--run-id", "missing-run"]) == 2
    assert "error" in json.loads(capsys.readouterr().err)
