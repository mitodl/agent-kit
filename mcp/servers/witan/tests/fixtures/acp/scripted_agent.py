"""A stand-in for the ``opencode`` CLI that plays a script.

``debug config`` and ``debug agent`` answer from ``OPENCODE_CONFIG_CONTENT`` as
OpenCode does. ``acp`` is an ACP v1 agent on stdio. ``ACP_SCRIPT`` is a JSON
object:

- ``capabilities``: the ``agentCapabilities`` it advertises.
- ``protocol``: the protocol version it answers (1).
- ``turn``: steps played for a prompt, each one of ``{"update": {...}}``,
  ``{"ask": {...}}`` (a permission request's ``toolCall``, with ``options``
  optionally beside it), ``{"ask_nowait": {...}}``, ``{"elicit": {...}}``,
  ``{"sleep": seconds}``, ``{"touch": path}``, ``{"child": path}`` (start a process that inherits
  this one's stdio and write its pid there, with ``"detach": true`` in a
  session of its own) and ``{"exit": status}``.
- ``on_new``: steps played before ``session/new`` is answered.
- ``unanswered``: methods it never answers.
- ``deaf``: stop reading stdin once the session is open.
- ``options``: the ``configOptions``, by default the adapter's mode and ``p/m``.
- ``worktree_config``: what the worktree adds to ``debug config``.
- ``later_rules``: rules ``debug agent`` reports after the session's own.
- ``debug_model``: the model ``debug agent`` reports.
- ``result``: the prompt's result; ``error``: a JSON-RPC error instead.
- ``wait_cancel``: end the turn only once cancelled.
- ``ignore_cancel``: never end the turn once cancelled.

Every message it receives is written to ``ACP_RECORD``.
"""

import json
import os
import subprocess
import sys
import time

script = json.loads(os.environ["ACP_SCRIPT"])
config = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT", "{}"))

if sys.argv[1:3] == ["debug", "config"]:
    if os.path.basename(os.getcwd()) == "wt":
        config.update(script.get("worktree_config", {}))
    print(json.dumps(config))
    sys.exit()
if sys.argv[1:3] == ["debug", "agent"]:
    agent = config["agent"][sys.argv[3]]
    provider, _, model = script.get("debug_model", agent["model"]).partition("/")
    rules = {"*": "allow", **config.get("permission", {})}
    ruleset = [*rules.items(), *agent["permission"].items()]
    ruleset += script.get("later_rules", {}).items()
    permission = [{"permission": k, "pattern": "*", "action": v} for k, v in ruleset]
    permission.append(
        {
            "permission": "external_directory",
            "pattern": "/home/me/.local/share/opencode/tool-output/*",
            "action": "allow",
        }
    )
    answer = {"model": {"providerID": provider, "modelID": model}}
    print(json.dumps({**answer, "permission": permission}))
    sys.exit()

seen = {
    "messages": [],
    "pid": os.getpid(),
    "config": os.environ.get("OPENCODE_CONFIG_CONTENT"),
    "session_env": os.environ.get("CLAUDE_SESSION_ID"),
}
ONCE = [
    {"optionId": "always", "name": "Always", "kind": "allow_always"},
    {"optionId": "once", "name": "Once", "kind": "allow_once"},
    {"optionId": "no", "name": "No", "kind": "reject_once"},
]
OPTIONS = [
    {
        "id": category,
        "category": category,
        "currentValue": value,
        "options": [{"value": value}],
    }
    for category, value in (("mode", "witan-worker"), ("model", "p/m"))
]
next_id = 100
cancelled = False


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def receive():
    global cancelled
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    message = json.loads(line)
    seen["messages"].append(message)
    # Replaced whole, because a test can read it while this runs.
    record = os.environ["ACP_RECORD"]
    with open(record + ".new", "w", encoding="utf-8") as f:
        json.dump(seen, f)
    os.replace(record + ".new", record)
    cancelled = cancelled or message.get("method") == "session/cancel"
    return message


def request(method, params, wait=True):
    global next_id
    next_id += 1
    send(id=next_id, method=method, params=params)
    while wait and receive().get("id") != next_id:
        pass


def update(session, value):
    send(method="session/update", params={"sessionId": session, "update": value})


def play(session, steps):
    for step in steps:
        if "update" in step:
            update(session, step["update"])
        elif "ask" in step or "ask_nowait" in step:
            request(
                "session/request_permission",
                {
                    "sessionId": session,
                    "toolCall": step.get("ask") or step["ask_nowait"],
                    "options": step.get("options", ONCE),
                },
                wait="ask" in step,
            )
        elif "elicit" in step:
            request("elicitation/create", {"sessionId": session, **step["elicit"]})
        elif "sleep" in step:
            time.sleep(step["sleep"])
        elif "touch" in step:
            open(step["touch"], "w", encoding="utf-8").close()
        elif "child" in step:
            child = subprocess.Popen(
                ["sleep", "60"], start_new_session=step.get("detach", False)
            )
            with open(step["child"], "w", encoding="utf-8") as f:
                f.write(str(child.pid))
        elif "exit" in step:
            print("agent crashed", file=sys.stderr, flush=True)
            sys.exit(step["exit"])


print("agent starting", file=sys.stderr, flush=True)
while True:
    message = receive()
    method, params = message.get("method"), message.get("params")
    if "id" not in message or method is None:
        continue
    result = {}
    if method in script.get("unanswered", []):
        continue
    if method == "initialize":
        result = {
            "protocolVersion": script.get("protocol", 1),
            "agentCapabilities": script.get("capabilities", {}),
        }
    elif method == "session/new":
        play("s-1", script.get("on_new", []))
        result = {"sessionId": "s-1", "configOptions": script.get("options", OPTIONS)}
    elif method == "session/load":
        result = {"configOptions": OPTIONS}
        update(
            params["sessionId"],
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "replayed"},
            },
        )
    elif method == "session/prompt":
        play(params["sessionId"], script.get("turn", []))
        while script.get("wait_cancel") and not cancelled:
            receive()
        while cancelled and script.get("ignore_cancel"):
            receive()
        if "error" in script:
            send(id=message["id"], error=script["error"])
            continue
        result = (
            {"stopReason": "cancelled"}
            if cancelled
            else script.get("result", {"stopReason": "end_turn"})
        )
    elif method == "session/resume":
        result = {"configOptions": OPTIONS}
    send(id=message["id"], result=result)
    if method == "session/new" and script.get("deaf"):
        time.sleep(60)
