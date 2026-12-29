"""A scripted ACP v1 agent on stdio, standing in for ``opencode acp`` in tests.

It records what it was started with and every prompt it gets to the JSON file
named by ``FAKE_ACP_RECORD``. Each prompt echoes its text back as an
``agent_message_chunk``, asks the client for permission, reports the outcome
as a second chunk and ends the turn.

``FAKE_ACP_MODELS`` (a JSON list) makes ``session/new`` offer a ``model``
config option, as ``opencode acp`` does, which ``session/set_config_option``
sets. ``FAKE_ACP_EXIT_ON_PROMPT`` (an exit status) makes the harness exit
when a prompt arrives, before answering it. ``FAKE_ACP_REFUSE_PROMPT``
answers every prompt with a JSON-RPC error, as a harness with no provider
does; set to ``after_work``, it first says something, as a harness that hits
a rate limit partway through does. ``FAKE_ACP_NO_SESSION_ID`` answers
``session/new`` without one, and ``FAKE_ACP_HANG_ON_NEW`` never answers it.
"""

import json
import os
import sys

RECORD = os.environ["FAKE_ACP_RECORD"]
record = {
    "pid": os.getpid(),
    "cwd": os.getcwd(),
    "env": {k: os.environ.get(k) for k in json.loads(os.environ["FAKE_ACP_WATCH"])},
    "requests": [],
    "prompts": [],
}
MODELS = json.loads(os.environ.get("FAKE_ACP_MODELS", "[]"))
EXIT_ON_PROMPT = os.environ.get("FAKE_ACP_EXIT_ON_PROMPT")
current_model = MODELS[0] if MODELS else None


def config_options():
    if not MODELS:
        return []
    return [
        {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": current_model,
            "options": [{"value": m, "name": m} for m in MODELS],
        }
    ]


def save():
    # Replaced whole: a test polls this file while it is being written.
    with open(f"{RECORD}.tmp", "w", encoding="utf-8") as f:
        json.dump(record, f)
    os.replace(f"{RECORD}.tmp", RECORD)


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def update(session_id, text):
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                },
            },
        }
    )


save()
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    record["requests"].append({"method": method, "params": message.get("params")})
    save()
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new" and os.environ.get("FAKE_ACP_HANG_ON_NEW"):
        continue
    elif method == "session/new":
        result: dict = (
            {} if os.environ.get("FAKE_ACP_NO_SESSION_ID") else {"sessionId": "h-1"}
        )
        if MODELS:
            result["configOptions"] = config_options()
        send({"jsonrpc": "2.0", "id": message["id"], "result": result})
    elif method == "session/set_config_option":
        current_model = message["params"]["value"]
        send(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"configOptions": config_options()},
            }
        )
    elif method == "session/prompt":
        if EXIT_ON_PROMPT is not None:
            sys.exit(int(EXIT_ON_PROMPT))
        if refuse := os.environ.get("FAKE_ACP_REFUSE_PROMPT"):
            if refuse == "after_work":
                record["prompts"].append(message["params"]["prompt"][0]["text"])
                save()
                update(message["params"]["sessionId"], "working on it")
            send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32603, "message": "no provider configured"},
                }
            )
            continue
        params = message["params"]
        text = params["prompt"][0]["text"]
        record["prompts"].append(text)
        save()
        update(params["sessionId"], f"echo: {text[:20]}")
        send(
            {
                "jsonrpc": "2.0",
                "id": 900,
                "method": "session/request_permission",
                "params": {
                    "sessionId": params["sessionId"],
                    "toolCall": {"toolCallId": "t1", "title": "rm -rf build"},
                    "options": [
                        {"optionId": "allow", "name": "Allow", "kind": "allow_once"}
                    ],
                },
            }
        )
        answer = json.loads(sys.stdin.readline())
        update(params["sessionId"], f"permission: {json.dumps(answer['result'])}")
        send(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"stopReason": "end_turn"},
            }
        )
