"""File-based owner channel: candidate outbox -> adapter.report_issue -> candidate inbox."""
from pathlib import Path
import json
import threading
import time


class OwnerRelay:
    """Forwards each new outbox request exactly once while a candidate step is active.

    The relay never interprets the request; the adapter validates and answers it.
    Replies are the adapter's candidate-safe reply plus the relay bookkeeping.
    """

    def __init__(self, adapter, private, outbox, inbox, log, poll=0.5):
        self.adapter, self.private = adapter, str(private)
        self.outbox, self.inbox, self.log = Path(outbox), Path(inbox), Path(log)
        self.poll = poll
        self._stop = threading.Event()
        self._thread = None
        self.forwarded = 0

    def __enter__(self):
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.inbox.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, name='owner-relay', daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self.sweep()          # requests written just before the step ended

    def _run(self):
        while not self._stop.is_set():
            self.sweep()
            self._stop.wait(self.poll)

    def sweep(self):
        for path in sorted(self.outbox.glob('*.json')):
            reply_path = self.inbox / path.name
            if reply_path.exists():
                continue
            try:
                request = json.loads(path.read_text())
            except (OSError, ValueError) as exc:
                self._deliver(reply_path, {'status': 'MALFORMED_REQUEST', 'relay_error': str(exc)}, path.name)
                continue
            try:
                reply = self.adapter.report_issue(self.private, request)
            except Exception as exc:  # adapter rejected; the text may be private
                reply = {'status': 'REJECTED', 'relay_error': type(exc).__name__}
            self._deliver(reply_path, reply, path.name, request.get('request_id') if isinstance(request, dict) else None)

    def _deliver(self, reply_path, reply, name, request_id=None):
        tmp = reply_path.with_suffix('.partial')
        tmp.write_text(json.dumps(reply, ensure_ascii=False, indent=2) + '\n')
        tmp.replace(reply_path)
        self.forwarded += 1
        with self.log.open('a') as f:
            f.write(json.dumps({'at': time.time(), 'file': name, 'request_id': request_id,
                                'status': reply.get('status') if isinstance(reply, dict) else None}) + '\n')
