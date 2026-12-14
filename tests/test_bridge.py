import importlib.util
import base64
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from e2b import SandboxState

spec = importlib.util.spec_from_file_location("bridge", Path(__file__).parents[1] / "src/e2b_bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

IMAGE = "registry.example/magic@sha256:" + "a" * 64
SESSION = "cee98b1a-b843-40f1-97d2-1bfc96c9c676"
RECORD = {
    "provider_id": "abc123",
    "metadata": {"provider": "e2b", "session": SESSION, "image": IMAGE, "template_id": "tmpl123"},
}


def info(state=SandboxState.RUNNING):
    return SimpleNamespace(
        sandbox_id="abc123", template_id="tmpl123", state=state,
        metadata={
            "magicmtn_provider": "e2b", "magicmtn_session": SESSION,
            "magicmtn_image": IMAGE, "magicmtn_template": "tmpl123",
        },
    )


class BridgeTests(TestCase):
    @mock.patch.object(bridge.httpx, "get")
    def test_setup_and_rotation_verify_team_without_storing_key(self, get):
        options = {"team_id": SESSION, "templates": json.dumps({IMAGE: "tmpl123"}),
                   "inference_sandbox": "abc123"}
        result = bridge.dispatch({"operation": "configure", "options": options,
                                  "credential": {"E2B_API_KEY": "fixture"}})
        self.assertEqual(result["account"], SESSION)
        self.assertNotIn("fixture", json.dumps(result))
        self.assertEqual(result["configuration"]["MAGICMTN_E2B_INFERENCE_PORT"], "8000")
        self.assertEqual(get.call_args.args[0], f"https://api.e2b.app/teams/{SESSION}/metrics")
        with mock.patch.dict(os.environ, result["configuration"]):
            self.assertEqual(bridge.template_for(IMAGE), "tmpl123")
            get.return_value.status_code = 403
            with self.assertRaises(bridge.ConfigurationError):
                bridge.dispatch({"operation": "verify_account", "credential": {"E2B_API_KEY": "other"}})
            self.assertEqual(get.call_args.kwargs["headers"], {"X-API-Key": "other"})

    @mock.patch.object(bridge.httpx, "get")
    def test_invalid_setup_stops_before_network(self, get):
        for options in [{}, {"templates": '{"ubuntu:latest":"tmpl123"}'},
                        {"inference_port": "8000"}, {"inference_sandbox": "abc", "inference_port": "0"}]:
            with self.assertRaises(bridge.ConfigurationError):
                bridge.configure({"team_id": SESSION, **options}, "fixture")
        get.assert_not_called()

    def test_elected_shape_matches_native_info_and_filesystem(self):
        sb = mock.Mock(sandbox_id="abc123", traffic_access_token="private")
        native = info()
        native.started_at = datetime.now(timezone.utc)
        sb.get_info.return_value = native
        with mock.patch.dict(os.environ, {"MAGICMTN_E2B_TEMPLATES": json.dumps({IMAGE: "tmpl123"})}), mock.patch.object(bridge.Sandbox, "create", return_value=sb) as create:
            for cpu, ram, disk, allowed in [(2, 1024, "11", True), (1, 1024, "11", False), (2, 512, "11", False), (2, 1024, "4", False)]:
                with self.subTest(cpu=cpu, ram=ram, disk=disk):
                    native.cpu_count, native.memory_mb = cpu, ram
                    sb.commands.run.return_value.stdout = disk
                    sb.kill.reset_mock()
                    args = {"allow_internet_access": False, "image": IMAGE, "session": SESSION, "ttl_seconds": 60, "check_shape": True}
                    if allowed:
                        self.assertEqual(bridge.create(args, "fixture")["provider_id"], "abc123")
                        self.assertFalse(create.call_args.kwargs["allow_internet_access"])
                        sb.kill.assert_not_called()
                    else:
                        with self.assertRaises(bridge.ConfigurationError):
                            bridge.create(args, "fixture")
                        sb.kill.assert_called_once_with(retries=0)

    def test_create_uses_template_ttl_metadata_and_idempotency_key(self):
        sandbox = SimpleNamespace(
            sandbox_id="abc123", traffic_access_token="private-traffic-token",
            commands=SimpleNamespace(run=mock.Mock(return_value=SimpleNamespace(exit_code=0))),
            get_info=mock.Mock(return_value=SimpleNamespace(
                sandbox_id="abc123", template_id="tmpl123", started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                metadata={"magicmtn_provider": "e2b", "magicmtn_session": SESSION,
                          "magicmtn_image": IMAGE, "magicmtn_template": "tmpl123"},
            )),
        )
        with mock.patch.dict(os.environ, {"MAGICMTN_E2B_TEMPLATES": json.dumps({IMAGE: "tmpl123"})}), \
             mock.patch.object(bridge.Sandbox, "create", return_value=sandbox) as create:
            result = bridge.create({"image": IMAGE, "session": SESSION, "ttl_seconds": 120, "allow_internet_access": True}, "fixture")
        self.assertEqual(result["provider_id"], "abc123")
        self.assertEqual(create.call_args.kwargs["template"], "tmpl123")
        self.assertEqual(create.call_args.kwargs["api_key"], "fixture")
        self.assertTrue(create.call_args.kwargs["allow_internet_access"])
        self.assertEqual(create.call_args.kwargs["timeout"], 120)
        self.assertEqual(create.call_args.kwargs["network"], {"allow_public_traffic": False})
        self.assertNotIn(sandbox.traffic_access_token, json.dumps(result))
        self.assertEqual(create.call_args.kwargs["api_headers"]["Idempotency-Key"], SESSION.replace("-", ""))
        self.assertEqual(create.call_args.kwargs["metadata"]["magicmtn_image"], IMAGE)

    def test_missing_private_traffic_credential_kills_sandbox_before_running_commands(self):
        sandbox = mock.Mock(traffic_access_token=None)
        with mock.patch.dict(os.environ, {"MAGICMTN_E2B_TEMPLATES": json.dumps({IMAGE: "tmpl123"})}), \
             mock.patch.object(bridge.Sandbox, "create", return_value=sandbox):
            with self.assertRaisesRegex(bridge.ConfigurationError, "private traffic credential"):
                bridge.create({"image": IMAGE, "session": SESSION, "ttl_seconds": 120, "allow_internet_access": True}, "fixture")
        sandbox.kill.assert_called_once_with(retries=0)
        sandbox.commands.run.assert_not_called()

    def test_status_pages_and_validates_identity(self):
        paginator = SimpleNamespace(next_items=mock.Mock(return_value=[info()]), has_next=False)
        with mock.patch.object(bridge.Sandbox, "list", return_value=paginator):
            self.assertEqual(bridge.status({"sandbox": RECORD}, "fixture"), "running")
        paginator.next_items.return_value = [info(SandboxState.PAUSED)]
        with mock.patch.object(bridge.Sandbox, "list", return_value=paginator):
            self.assertEqual(bridge.status({"sandbox": RECORD}, "fixture"), "stopped")
        paginator.next_items.return_value = []
        with mock.patch.object(bridge.Sandbox, "list", return_value=paginator):
            self.assertEqual(bridge.status({"sandbox": RECORD}, "fixture"), "missing")

    def test_exec_quotes_arguments_and_bounds_output(self):
        result = SimpleNamespace(stdout=json.dumps({"stdout": "abc", "stderr": "", "exit_code": 0,
                                                    "elapsed_ms": 1, "timed_out": False, "truncated": True}))
        sandbox = SimpleNamespace(commands=SimpleNamespace(run=mock.Mock(return_value=result)))
        with mock.patch.object(bridge.Sandbox, "get_info", return_value=info()), \
             mock.patch.object(bridge.Sandbox, "connect", return_value=sandbox):
            output = bridge.execute({"sandbox": RECORD, "command": "echo", "args": ["a; id"],
                                     "timeout_ms": 1000, "max_output_bytes": 3}, "fixture")
        argv = shlex.split(sandbox.commands.run.call_args.args[0])
        self.assertEqual(argv[:2], ["python3", "-c"])
        self.assertEqual(json.loads(base64.b64decode(argv[3])), ["echo", "a; id"])
        self.assertEqual(output["stdout"], "abc")
        self.assertTrue(output["truncated"])

    def test_remote_exec_wrapper_limits_output_and_reports_timeout(self):
        def run(argv, timeout_ms, limit):
            payload = base64.b64encode(json.dumps(argv).encode()).decode()
            script = bridge.EXEC_SCRIPT.replace("cwd='/workspace'", "cwd=" + repr(os.getcwd()))
            completed = subprocess.run([sys.executable, "-c", script, payload,
                                        str(timeout_ms), str(limit)], capture_output=True, text=True, check=True)
            return json.loads(completed.stdout)
        noisy = run([sys.executable, "-c", "import sys;print('x'*10000);print('y'*10000,file=sys.stderr)"], 3000, 64)
        self.assertEqual(noisy["stdout"], "x" * 64)
        self.assertEqual(noisy["stderr"], "y" * 64)
        self.assertTrue(noisy["truncated"])
        self.assertEqual(noisy["exit_code"], 0)
        slow = run([sys.executable, "-c", "import time;time.sleep(2)"], 30, 64)
        self.assertTrue(slow["timed_out"])
        self.assertIsNone(slow["exit_code"])

    def test_inference_returns_magicmtn_chat_shape(self):
        result = SimpleNamespace(stdout=json.dumps({"model": "served", "choices": [{
            "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}], "usage": {"total_tokens": 3}}))
        handle = SimpleNamespace(pid=123, wait=mock.Mock(return_value=result))
        sandbox = SimpleNamespace(commands=SimpleNamespace(
            run=mock.Mock(return_value=handle), stream_input=mock.Mock(), close_stdin=mock.Mock(), kill=mock.Mock()))
        tagged = info()
        tagged.metadata["magicmtn_inference"] = "e2b"
        with mock.patch.dict(os.environ, {"MAGICMTN_E2B_INFERENCE_SANDBOX": "abc123"}), \
             mock.patch.object(bridge.Sandbox, "get_info", return_value=tagged), \
             mock.patch.object(bridge.Sandbox, "connect", return_value=sandbox):
            output = bridge.infer({"model": "sample", "input": {"messages": [{"role": "user", "content": "hi"}]}, "parameters": {}}, "fixture")
        self.assertEqual(output["model"], "served")
        self.assertEqual(output["output"]["message"]["content"], "hello")
        self.assertEqual(output["output"]["usage"]["total_tokens"], 3)
        self.assertEqual(sandbox.commands.run.call_args.kwargs["stdin"], True)
        sent = sandbox.commands.stream_input.call_args.args[1][0]
        self.assertEqual(json.loads(sent)["messages"][0]["content"], "hi")
        sandbox.commands.close_stdin.assert_called_once_with(123)
