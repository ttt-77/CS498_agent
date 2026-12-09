"""Offline regressions for prompt selection, the SDK boundary and operator-runtime assumptions."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import session


class VariantTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        public = self.root / "public/day"
        code = self.root / "candidate/code"
        for name in ("sources", "contracts"):
            (public / name).mkdir(parents=True)
        for path in (code, self.root / "ws", code.parent / "inbox", code.parent / "outbox"):
            path.mkdir(parents=True)
        services = dict(url="http://127.0.0.1:12345", url_from_docker="http://172.17.0.1:12345",
                        candidate_env={"ELT_SOURCE_URL": "http://172.17.0.1:12345",
                                       "ELT_CHECKPOINT_FILE": "{public_dir}/checkpoint.json"})
        (public / "sources/services.json").write_text(json.dumps(services))
        self.env = dict(ELT_PUBLIC_DIR=str(public), ELT_CODE_DIR=str(code), ELT_WORKSPACE=str(self.root / "ws"),
                        ELT_TASK="fixture", ELT_CHECKPOINT="day", ELT_ATTEMPT="1",
                        ELT_OUTBOX=str(code.parent / "outbox"), ELT_INBOX=str(code.parent / "inbox"),
                        ELT_SESSION_MD=str(code.parent / "SESSION.md"), ELT_CONTEXT_JSON=str(code.parent / "CONTEXT.json"))
        self.shell = session.candidate_settings(self.env)["shell_environment_policy"]["set"]
        self.scratch = Path(self.shell["TMPDIR"])
        self.work = self.scratch / "test-workspace"
        self.work.mkdir()

    def test_sdk_turn_and_permissions(self):
        for skills in ([], ["test-submission-runtime"], list(session.SKILLS)):
            with self.subTest(skills=skills), patch.dict(os.environ, self.env, clear=True), patch.object(session, "Codex") as client:
                sdk = client.return_value.__enter__.return_value
                thread = sdk.thread_start.return_value
                thread.id = "test-thread"
                turn = thread.turn.return_value
                turn.id = "test-turn"
                done = MagicMock(method="turn/completed")
                done.payload.model_dump.return_value = {"turn": {"status": "completed"}}
                done.payload.turn.status.value = "completed"
                turn.stream.return_value = [done]
                self.assertEqual(session.run(skills), 0)
                settings = sdk.thread_start.call_args.kwargs
                self.assertEqual(settings["model"], "gpt-6.1-sol")
                self.assertEqual(thread.turn.call_args.kwargs["effort"].value, "high")
                baseline = session.candidate_settings(self.env)
                if "test-submission-runtime" in skills:
                    path = str(session.HERE / "runtime_probe.py")
                    baseline["permissions"]["elt"]["filesystem"][path] = "read"
                    baseline["shell_environment_policy"]["set"]["ELT_RUNTIME_PROBE"] = path
                self.assertEqual(settings["config"], baseline)
                prompt = thread.turn.call_args.args[0]
                for name in session.SKILLS:
                    self.assertEqual(f"## {name}\n" in prompt, name in skills)

    def probe(self, program):
        script = self.work / "run.sh"
        script.write_text("#!/bin/sh\nexec python3 - \"$@\" <<'PYTHON'\n" + program + "\nPYTHON\n")
        script.chmod(0o755)
        return subprocess.run(["/usr/bin/python3", str(session.HERE / "runtime_probe.py"), str(self.work), "run"],
                              env=self.shell, capture_output=True, text=True)

    def test_runtime_failures_and_passing_entry(self):
        for program, message in (("import os; print(os.environ['ELT_WORKSPACE'])", "KeyError"),
                                 ("import yaml", "ModuleNotFoundError")):
            result = self.probe(program)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
        result = self.probe("""
import duckdb, os, sys
from pathlib import Path
assert sys.argv[1] == 'run'
assert 'ELT_WORKSPACE' not in os.environ and 'TMPDIR' not in os.environ
assert os.environ['ELT_SOURCE_URL'] == 'http://127.0.0.1:12345'
assert Path(os.environ['ELT_CHECKPOINT_FILE']).name == 'checkpoint.json'
with duckdb.connect('test.duckdb') as conn:
    assert conn.execute('SELECT 42').fetchone() == (42,)
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "test.duckdb").is_file())
        self.assertFalse(any(self.scratch.glob("elt-probe-*")))


if __name__ == "__main__":
    unittest.main()
