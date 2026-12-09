import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import session


def event(method, payload):
    result = Mock(method=method)
    result.payload.model_dump.return_value = payload
    return result


class MemoryTurns(unittest.TestCase):
    def test_fresh_turns_scope_retries_and_task_isolation(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            code = root / "candidate/code"
            code.mkdir(parents=True)
            ws = root / "workspace"
            ws.mkdir()
            public = root / "public"
            for name in ("sources", "notices", "contracts"):
                (public / name).mkdir(parents=True)
            def put(name, data):
                (public / name).write_text(json.dumps(data))

            put("sources/services.json", {"url": "http://127.0.0.1:1000", "state": {}})
            put("sources/manifest.json", {"units": [{"stream": "orders", "cursor": 1}]})
            put("contracts/relations.json", {"relations": [{"name": "orders", "columns": ["id"]}]})
            put("notices/index.json", {"notices": []})
            env = dict(ELT_TASK="fixture", ELT_ATTEMPT="1", ELT_CODE_DIR=str(code),
                       ELT_SESSION_MD=str(code.parent / "SESSION.md"), ELT_PUBLIC_DIR=str(public),
                       ELT_CONTEXT_JSON=str(code.parent / "CONTEXT.json"), ELT_WORKSPACE=str(ws),
                       ELT_INBOX=str(code.parent / "inbox"), ELT_OUTBOX=str(code.parent / "outbox"))
            def invoke(index, answer, status="completed"):
                inputs = dict(env, ELT_CHECKPOINT_INDEX=str(index), ELT_CHECKPOINT=f"day-{index}")
                with patch.dict(os.environ, inputs, clear=True), patch.object(session, "Codex") as client:
                    sdk = client.return_value.__enter__.return_value
                    thread = sdk.thread_start.return_value
                    thread.id = "thread"
                    turn = thread.turn.return_value
                    turn.id = "turn"
                    turn.stream.return_value = [
                        event("item/completed", {"item": {"type": "agentMessage", "phase": "commentary",
                                                          "text": "Intermediate draft"}}),
                        event("item/completed", {"item": {"type": "agentMessage", "phase": "final_answer",
                                                          "text": answer}}),
                        event("turn/completed", {"turn": {"status": status}})]
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(session.run(list(session.SKILLS)), int(status != "completed"))
                    call = sdk.thread_start.call_args.kwargs
                    self.assertTrue(call["ephemeral"])
                    self.assertEqual(call["model"], "gpt-6.1-sol")
                    self.assertEqual(thread.turn.call_args.kwargs["effort"].value, "high")
                    prompt = thread.turn.call_args.args[0]
                    for name in session.SKILLS:
                        self.assertIn("## " + name, prompt)
                    return prompt, call["config"]

            prompt, config = invoke(0, "Run .checkpoint-checks/orders.py on new orders")
            self.assertIn("no prior completed handoff", prompt)
            put("sources/manifest.json", {"units": [{"stream": "orders", "cursor": 2}]})
            put("contracts/relations.json", {"relations": [{"name": "orders", "columns": ["id", "date"]}]})
            put("notices/index.json", {"notices": [{"authorization_id": "order-date"}]})
            prompt, config = invoke(1, "Unfinished", "failed")
            self.assertIn("data: changed (1): manifest/orders", prompt)
            self.assertIn("schema: changed (1): contract/orders", prompt)
            self.assertIn("notices: added (1): order-date", prompt)
            self.assertNotIn("orders.py", prompt)
            prior = config["shell_environment_policy"]["set"]["ELT_PREVIOUS_HANDOFF"]
            self.assertEqual(config["permissions"]["elt"]["filesystem"][prior], "read")
            self.assertEqual(json.loads(Path(prior).read_text())["handoff"],
                             "Run .checkpoint-checks/orders.py on new orders")
            memory = code.parent / "checkpoint-memory"
            self.assertEqual(len(list(memory.glob("*.json"))), 1)
            invoke(1, "Inspected new date and ran orders.py")
            invoke(2, "")
            prompt, config = invoke(3, "Later handoff")
            self.assertIn("day-1 (index 1, current index 3)", prompt)
            self.assertIn("data: no indexed metadata change", prompt)
            prompt, _ = invoke(1, "Retry after a later saved record")
            self.assertIn("day-0 (index 0, current index 1)", prompt)
            other = root / "another-run/candidate/code"
            other.mkdir(parents=True)
            env["ELT_CODE_DIR"] = str(other)
            prompt, _ = invoke(1, "Separate run")
            self.assertIn("no prior completed handoff", prompt)


if __name__ == "__main__":
    unittest.main()
