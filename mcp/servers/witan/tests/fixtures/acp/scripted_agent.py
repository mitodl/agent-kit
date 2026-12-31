"""An ACP v1 agent on stdio that plays a script, for the unattended adapter.

``ACP_SCRIPT`` is a JSON object:

- ``capabilities``: the ``agentCapabilities`` it advertises.
- ``protocol``: the protocol version it answers (1).
- ``turn``: steps played for a prompt, each one of ``{"update": {...}}``,
  ``{"ask": {...}}`` (a permission request's ``toolCall``, with ``options``
  optionally beside it), ``{"ask_nowait": {...}}``, ``{"elicit": {...}}``,
  ``{"sleep": seconds}`` and ``{"exit": status}``.
- ``result``: the prompt's result; ``error``: a JSON-RPC error instead.
- ``ignore_cancel``: never end the turn once cancelled.

Every message it receives is written to ``ACP_RECORD``.
"""

import json
import os
import sys
import time

script = json.loads(os.environ["ACP_SCRIPT"])
seen = {
    "messages": [],
    "permission": os.environ.get("OPENCODE_PERMISSION"),
    "session_env": os.environ.get("CLAUDE_SESSION_ID"),
}
ONCE = [
    {"optionId": "always", "name": "Always", "kind": "allow_always"},
    {"optionId": "once", "name": "Once", "kind": "allow_once"},
    {"optionId": "no", "name": "No", "kind": "reject_once"},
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
    with open(os.environ["ACP_RECORD"], "w", encoding="utf-8") as f:
        json.dump(seen, f)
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


def turn(session):
    for step in script.get("turn", []):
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
    if method == "initialize":
        result = {
            "protocolVersion": script.get("protocol", 1),
            "agentCapabilities": script.get("capabilities", {}),
        }
    elif method == "session/new":
        result = {"sessionId": "s-1", "configOptions": script.get("options", [])}
    elif method == "session/load":
        update(
            params["sessionId"],
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "replayed"},
            },
        )
    elif method == "session/prompt":
        turn(params["sessionId"])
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
    send(id=message["id"], result=result)
