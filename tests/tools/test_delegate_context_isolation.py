"""Exercise the delegated worker and the shell hook bridge without a model API."""

import json
import shlex
import sys
import uuid
from types import SimpleNamespace

import pytest

import run_agent
from agent import shell_hooks
from agent.subagent_lifecycle import (
    SubagentLaunchRequest,
    SubagentLifecycleService,
    SubagentState,
)
from hermes_cli import plugins
from model_tools import handle_function_call
from tools import delegate_tool


MARKER = "SYNTHETIC_PROBE_47"
CONTEXT = "SYNTHETIC_CONTEXT_63"
PREFILL = [{"role": "user", "content": "SYNTHETIC_PREFILL_91"}]


@pytest.fixture
def probe(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("The synthetic terminal probe uses POSIX printf")
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_synthetic")
    monkeypatch.setattr(plugins, "_plugin_manager", plugins.PluginManager())
    monkeypatch.setattr(delegate_tool, "_load_config", lambda: {})
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "probe.py"
    script.write_text(
        "import json, sys\n"
        "p = json.load(sys.stdin)\n"
        "with open(sys.argv[1], 'a') as f:\n"
        "    print(json.dumps(p), file=f)\n"
        "if p['extra'].get('isolated_delegated_child') is not True:\n"
        f"    print(json.dumps({{'decision': 'block', 'reason': {CONTEXT!r}}}))\n"
    )
    command = " ".join(map(shlex.quote, (sys.executable, str(script), str(log))))
    cfg = {"hooks": {"pre_tool_call": [{"command": command}]}}
    assert len(shell_hooks.register_from_config(cfg, accept_hooks=True)) == 1
    parent = SimpleNamespace(
        enabled_toolsets=["terminal", "file"],
        valid_tool_names={"terminal", "read_file"},
        platform="cli",
        session_id="probe-parent",
        provider="test-provider",
        model="test-model",
        api_mode="chat_completions",
        base_url="http://example.invalid",
        prefill_messages=PREFILL,
    )
    probe_file = tmp_path / "probe.txt"
    probe_file.write_text(MARKER + "\n")
    responses = []
    init_args = []

    def call(tool, session):
        if tool == "terminal":
            args = {"command": f"printf '%s\\n' {MARKER}"}
        else:
            args = {"path": str(probe_file)}
        return json.loads(handle_function_call(tool, args, session_id=session, task_id=session))

    class ProbeAgent:
        def __init__(self, **kwargs):
            init_args.append(kwargs)
            self.session_id = f"probe-{uuid.uuid4().hex}"
            self.valid_tool_names = parent.valid_tool_names
            self.model = kwargs["model"]
            self.provider = kwargs["provider"]

        def run_conversation(self, *, user_message, **kwargs):
            responses.append(call(user_message, self.session_id))
            return {"final_response": "probe returned", "completed": True}

        def close(self):
            pass

    monkeypatch.setattr(run_agent, "AIAgent", ProbeAgent)
    return SimpleNamespace(parent=parent, call=call, responses=responses, log=log, init_args=init_args)


@pytest.mark.parametrize("tool", ["terminal", "read_file"])
def test_only_isolated_child_gets_clean_first_response(probe, tool):
    def launch(**options):
        reply = json.loads(delegate_tool.delegate_task(
            goal=tool, parent_agent=probe.parent, **options,
        ))
        assert "error" not in reply, reply
        assert reply["results"][0]["status"] == "completed", reply

    launch()
    launch(isolate_context=True)
    parent_reply = probe.call(tool, probe.parent.session_id)
    launch()
    ordinary, isolated, next_ordinary = probe.responses
    assert ordinary["error"] == next_ordinary["error"] == parent_reply["error"] == CONTEXT
    assert not isolated.get("error"), isolated
    if tool == "terminal":
        assert isolated["exit_code"] == 0
        assert isolated["output"].strip() == MARKER
    else:
        assert MARKER in isolated["content"]
    rows = [json.loads(line) for line in probe.log.read_text().splitlines()]
    assert [row["tool_name"] for row in rows] == [tool] * 4
    assert len({row["session_id"] for row in rows}) == 4
    ordinary_row, isolated_row, parent_row, next_row = rows
    assert isolated_row["extra"]["isolated_delegated_child"] is True
    for row in (ordinary_row, parent_row, next_row):
        assert "isolated_delegated_child" not in row["extra"]
    first_init, isolated_init, next_init = probe.init_args
    assert first_init["prefill_messages"] == next_init["prefill_messages"] == PREFILL
    assert not isolated_init["prefill_messages"]
    for options in probe.init_args:
        assert options["skip_memory"] is True
        assert options["skip_context_files"] is True


def test_programmatic_launch_from_worker_does_not_skip_other_hooks(probe):
    def approval_gate(**kwargs):
        return {"action": "block", "message": "SYNTHETIC_POLICY_BLOCK"}

    plugins.get_plugin_manager()._hooks["pre_tool_call"].append(approval_gate)
    service = SubagentLifecycleService(lambda: probe.parent)
    handle = service.launch(SubagentLaunchRequest(goal="terminal", isolate_context=True))
    assert service.wait(handle, timeout_seconds=5).state is SubagentState.SUCCEEDED
    assert probe.responses == [{"error": "SYNTHETIC_POLICY_BLOCK"}]
    payload = json.loads(probe.log.read_text())
    assert payload["extra"]["isolated_delegated_child"] is True


def test_model_dispatch_forwards_launch_option(monkeypatch):
    def capture(**kwargs):
        return kwargs

    monkeypatch.setattr(delegate_tool, "delegate_task", capture)
    result = run_agent.AIAgent._dispatch_delegate_task(
        SimpleNamespace(_delegate_depth=0), {"goal": "probe", "isolate_context": True},
    )
    assert result["isolate_context"] is True
    assert result["background"] is True
    fields = delegate_tool.DELEGATE_TASK_SCHEMA["parameters"]["properties"]
    assert fields["isolate_context"]["type"] == "boolean"


def test_tool_input_cannot_spoof_isolation_marker():
    payload = json.loads(shell_hooks._serialize_payload("pre_tool_call", {
        "tool_name": "terminal",
        "args": {"isolated_delegated_child": True},
        "isolated_delegated_child": True,
    }))
    assert "isolated_delegated_child" not in payload["extra"]
