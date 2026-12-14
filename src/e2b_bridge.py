"""Embedded E2B SDK adapter. Exactly one JSON request and response per process."""
import base64
import json
import os
import re
import shlex
import sys
import time
import uuid

import httpx
from e2b import CommandExitException, Sandbox, SandboxQuery, SandboxState
from e2b import SandboxNotFoundException, NotFoundException


class ConfigurationError(ValueError):
    pass


def verify_team(team_id, key):
    try:
        team = str(uuid.UUID(team_id))
    except ValueError:
        raise ConfigurationError("team_id must be the UUID of your E2B team") from None
    response = httpx.get(
        f"https://api.e2b.app/teams/{team}/metrics",
        headers={"X-API-Key": key}, params={"start": int(time.time()) - 60},
        timeout=10, follow_redirects=False, trust_env=False,
    )
    if response.status_code in (401, 403):
        raise ConfigurationError("E2B API key does not grant access to this team")
    response.raise_for_status()
    return team


def configure(options, key):
    settings = {}
    if "templates" in options:
        try:
            templates = json.loads(options["templates"])
        except ValueError:
            raise ConfigurationError("templates must be a JSON object") from None
        if not isinstance(templates, dict) or not templates:
            raise ConfigurationError("templates must map pinned images to E2B template IDs")
        for image, template in templates.items():
            if len(image) > 512 or not re.fullmatch(r"[A-Za-z0-9/_.:-]+@sha256:[a-f0-9]{64}", image):
                raise ConfigurationError("Pin each OCI image by SHA-256 digest")
            validate_template(template)
        settings["MAGICMTN_E2B_TEMPLATES"] = json.dumps(templates, separators=(",", ":"))
    if "inference_sandbox" in options or "inference_port" in options:
        sandbox = options.get("inference_sandbox", "")
        port = options.get("inference_port", "8000")
        validate_inference(sandbox, port)
        settings["MAGICMTN_E2B_INFERENCE_SANDBOX"] = sandbox
        settings["MAGICMTN_E2B_INFERENCE_PORT"] = port
    if not settings:
        raise ConfigurationError("Provide templates or inference_sandbox")
    team = verify_team(options.get("team_id", ""), key)
    settings["MAGICMTN_E2B_TEAM_ID"] = team
    return {"account": team, "configuration": settings}


def validate_template(template):
    if not isinstance(template, str) or not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", template):
        raise ConfigurationError("Map the pinned OCI image to a prepared E2B template ID in templates")


def validate_inference(sandbox, port):
    if not re.fullmatch(r"[a-z0-9]{1,128}", sandbox):
        raise ConfigurationError("Set inference_sandbox to the E2B model server sandbox ID")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ConfigurationError("Invalid inference_port")


def template_for(image):
    try:
        mapping = json.loads(os.environ.get("MAGICMTN_E2B_TEMPLATES", "{}"))
    except ValueError:
        raise ConfigurationError("templates must be a JSON object") from None
    template = mapping.get(image) if isinstance(mapping, dict) else None
    validate_template(template)
    return template


def record_metadata(record):
    data = record["metadata"]
    return {
        "magicmtn_provider": "e2b",
        "magicmtn_session": data["session"],
        "magicmtn_image": data["image"],
        "magicmtn_template": data["template_id"],
    }


def verify(info, record):
    expected = record_metadata(record)
    if info.sandbox_id != record["provider_id"] or any(
        info.metadata.get(key) != value for key, value in expected.items()
    ) or info.template_id != expected["magicmtn_template"]:
        raise ConfigurationError("E2B sandbox identity or template changed")


def get_verified(record, key):
    info = Sandbox.get_info(record["provider_id"], api_key=key, retries=0)
    verify(info, record)
    return info


def create(request, key):
    image = request["image"]
    session = request["session"]
    template = template_for(image)
    metadata = {
        "magicmtn_provider": "e2b",
        "magicmtn_session": session,
        "magicmtn_image": image,
        "magicmtn_template": template,
    }
    # The session UUID is stable across an uncertain MagicMtn create result.
    # E2B's v2 API accepts this key for safe replay within its retention window.
    sandbox = Sandbox.create(
        api_key=key,
        allow_internet_access=request["allow_internet_access"],
        template=template,
        timeout=request["ttl_seconds"],
        metadata=metadata,
        network={"allow_public_traffic": False},
        lifecycle={"on_timeout": "kill"},
        api_headers={"Idempotency-Key": session.replace("-", "")},
        retries=0,
    )
    if not sandbox.traffic_access_token:
        sandbox.kill(retries=0)
        raise ConfigurationError("E2B did not issue a private traffic credential")
    try:
        sandbox.commands.run(
            "test -x /usr/local/bin/magicmtn-sandbox-agent && test -w /workspace && command -v python3 >/dev/null",
            timeout=8,
        )
    except CommandExitException:
        sandbox.kill(retries=0)
        raise ConfigurationError("prepared E2B template lacks MagicMtn sandbox agent or writable /workspace") from None
    info = sandbox.get_info(retries=0)
    if info.sandbox_id != sandbox.sandbox_id or info.template_id != template or any(
        info.metadata.get(key) != value for key, value in metadata.items()
    ):
        raise ConfigurationError("created E2B sandbox template or metadata did not match the request")
    if request.get("check_shape"):
        try:
            # Filesystem capacity is rounded down to the SDK's whole GiB unit.
            size = sandbox.commands.run(
                """python3 -c 'import os; s=os.statvfs("/workspace"); print(s.f_blocks*s.f_frsize//2**30)'""",
                user="sandbox", timeout=8,
            )
            if info.cpu_count != 2 or info.memory_mb != 1024 or size.stdout.strip() != "11":
                raise ConfigurationError("prepared E2B template does not match the elected computer offering")
        except Exception:
            sandbox.kill(retries=0)
            raise
    return {
        "provider_id": sandbox.sandbox_id,
        "status": "running",
        "create_time_ms": int(info.started_at.timestamp() * 1000),
        "metadata": {
            "provider": "e2b", "session": session, "image": image,
            "template_id": template, "isolated": True, "runtime": "vm",
        },
    }


def status(request, key):
    record = request["sandbox"]
    query = SandboxQuery(metadata={"magicmtn_session": record["metadata"]["session"]})
    pages = Sandbox.list(query=query, limit=100, api_key=key, retries=0)
    found = None
    while True:
        for item in pages.next_items():
            if item.sandbox_id == record["provider_id"]:
                verify(item, record)
                found = item
        if not pages.has_next:
            break
    if found is None:
        return "missing"
    if found.state == SandboxState.RUNNING:
        return "running"
    if found.state == SandboxState.PAUSED:
        return "stopped"
    raise RuntimeError("unknown E2B sandbox state")


def terminate(request, key):
    record = request["sandbox"]
    try:
        get_verified(record, key)
    except (SandboxNotFoundException, NotFoundException):
        return None
    Sandbox.kill(record["provider_id"], api_key=key, retries=0)
    return None


EXEC_SCRIPT = r"""import base64,json,os,selectors,signal,subprocess,sys,time
argv=json.loads(base64.b64decode(sys.argv[1]))
timeout_ms=int(sys.argv[2]); limit=int(sys.argv[3]); start=time.monotonic()
proc=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True,cwd='/workspace')
selector=selectors.DefaultSelector()
selector.register(proc.stdout,selectors.EVENT_READ,'stdout')
selector.register(proc.stderr,selectors.EVENT_READ,'stderr')
kept={'stdout':bytearray(),'stderr':bytearray()}; truncated=False; timed_out=False
while selector.get_map():
    remaining=timeout_ms/1000-(time.monotonic()-start)
    if remaining<=0:
        timed_out=True; break
    for key,_ in selector.select(min(remaining,0.1)):
        chunk=os.read(key.fd,4096)
        if not chunk:
            selector.unregister(key.fileobj); continue
        output=kept[key.data]
        length=max(0,limit-len(output))
        output.extend(chunk[:length])
        truncated |= len(chunk)>length
if timed_out:
    try: os.killpg(proc.pid,signal.SIGKILL)
    except ProcessLookupError: pass
proc.wait()
def text(value):
    return bytes(value).decode('utf-8',errors='replace').encode('utf-8')[:limit].decode('utf-8',errors='ignore')
result={'stdout':text(kept['stdout']),'stderr':text(kept['stderr']),'exit_code':None if timed_out else proc.returncode,'elapsed_ms':int((time.monotonic()-start)*1000),'timed_out':timed_out,'truncated':truncated}
print(json.dumps(result,separators=(',',':')))
"""


def execute(request, key):
    record = request["sandbox"]
    info = get_verified(record, key)
    if info.state != SandboxState.RUNNING:
        raise ConfigurationError("E2B sandbox is not running")
    sandbox = Sandbox.connect(record["provider_id"], timeout=1, api_key=key, retries=0)
    argv = [request["command"], *request["args"]]
    payload = base64.b64encode(json.dumps(argv).encode()).decode()
    command = "python3 -c " + shlex.quote(EXEC_SCRIPT) + " " + shlex.join([
        payload, str(request["timeout_ms"]), str(request["max_output_bytes"]),
    ])
    result = sandbox.commands.run(command, timeout=request["timeout_ms"] / 1000 + 5)
    output = json.loads(result.stdout)
    if not isinstance(output, dict) or not all(key in output for key in (
        "stdout", "stderr", "exit_code", "elapsed_ms", "timed_out", "truncated",
    )):
        raise RuntimeError("invalid E2B command result")
    return output


INFERENCE_SCRIPT = """import json,os,sys,urllib.request
body=json.load(sys.stdin)
url='http://127.0.0.1:'+os.environ['MAGICMTN_MODEL_PORT']+'/v1/chat/completions'
req=urllib.request.Request(url,json.dumps(body).encode(),{'Content-Type':'application/json'})
with urllib.request.urlopen(req,timeout=50) as response:
    sys.stdout.buffer.write(response.read(800001))
"""


def infer(request, key):
    sandbox_id = os.environ.get("MAGICMTN_E2B_INFERENCE_SANDBOX", "")
    port = os.environ.get("MAGICMTN_E2B_INFERENCE_PORT", "8000")
    validate_inference(sandbox_id, port)
    info = Sandbox.get_info(sandbox_id, api_key=key, retries=0)
    if info.state != SandboxState.RUNNING:
        raise ConfigurationError("inference E2B sandbox is not running")
    if info.metadata.get("magicmtn_inference") != "e2b":
        raise ConfigurationError("inference E2B sandbox lacks magicmtn_inference=e2b metadata")
    body = dict(request["parameters"])
    body.update({"model": request["model"], "messages": request["input"]["messages"], "stream": False})
    if request["input"].get("tools"):
        body["tools"] = request["input"]["tools"]
    command = "MAGICMTN_MODEL_PORT=" + shlex.quote(port) + " python3 -c " + shlex.quote(INFERENCE_SCRIPT)
    sandbox = Sandbox.connect(sandbox_id, timeout=1, api_key=key, retries=0)
    handle = sandbox.commands.run(command, background=True, stdin=True, timeout=55)
    try:
        sandbox.commands.stream_input(handle.pid, [json.dumps(body, separators=(",", ":")).encode()], timeout=55)
        sandbox.commands.close_stdin(handle.pid)
        result = handle.wait()
    except BaseException:
        try:
            sandbox.commands.kill(handle.pid)
        except Exception:
            pass
        raise
    if len(result.stdout.encode()) > 800000:
        raise RuntimeError("inference response too large")
    raw = json.loads(result.stdout)
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0].get("message"), dict):
        raise RuntimeError("invalid model server response")
    choice = choices[0]
    message = choice["message"]
    if message.get("role") != "assistant":
        raise RuntimeError("invalid model server role")
    if message.get("content") is None:
        message["content"] = ""
    if not isinstance(message.get("content"), str):
        raise RuntimeError("invalid model server content")
    calls = message.get("tool_calls") or []
    for index, call in enumerate(calls):
        if call.get("type") != "function" or not isinstance(call.get("function"), dict):
            raise RuntimeError("invalid model server tool call")
        call.setdefault("id", "call_e2b_" + str(index))
        arguments = call["function"].get("arguments")
        if isinstance(arguments, dict):
            call["function"]["arguments"] = json.dumps(arguments, separators=(",", ":"))
        elif not isinstance(arguments, str):
            raise RuntimeError("invalid model server tool arguments")
    finish = choice.get("finish_reason")
    if not isinstance(finish, str) or finish == "error":
        raise RuntimeError("invalid model server finish reason")
    model = raw.get("model") or request["model"]
    if not isinstance(model, str):
        raise RuntimeError("invalid served model")
    return {"model": model, "output": {"message": message, "usage": raw.get("usage") or {}, "finish_reason": finish}}


def dispatch(request):
    key = request.pop("credential", {}).get("E2B_API_KEY")
    if not key:
        raise ConfigurationError("Missing E2B API key")
    operation = request.get("operation")
    if operation == "configure":
        return configure(request["options"], key)
    if operation == "verify_account":
        return verify_team(os.environ.get("MAGICMTN_E2B_TEAM_ID", ""), key)
    if operation == "create": return create(request, key)
    if operation == "status": return status(request, key)
    if operation == "terminate": return terminate(request, key)
    if operation == "exec": return execute(request, key)
    if operation == "infer": return infer(request, key)
    raise ConfigurationError("unsupported E2B operation")


if __name__ == "__main__":
    try:
        result = dispatch(json.load(sys.stdin))
    except ConfigurationError as error:
        result = {"error": str(error), "code": "invalid_request"}
    except Exception as error:
        # SDK exceptions may contain command text, prompts or credentials.
        result = {"error": "E2B operation failed (" + type(error).__name__ + ")", "code": "upstream_unavailable"}
    print(json.dumps(result, separators=(",", ":")))
