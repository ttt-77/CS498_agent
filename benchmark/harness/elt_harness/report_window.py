"""Ten-checkpoint episodes with an independent warehouse, workspace and owner."""
import sys

from .diagnose import F1dbDiagnosticAdapter, OwidDiagnosticAdapter
from .eu_soccer_window import adapt_package


class ReportWindow:
    def __init__(self, cleanup, dates):
        super().__init__(cleanup)
        start = self._calendar.index(dates[0])
        if len(dates) != 10 or self._calendar[start:start + 10] != dates:
            raise ValueError("Expected ten consecutive checkpoints")
        self.prefix = tuple(self._calendar[:start])
        self._calendar = list(dates)

    def _freeze_task(self, destination):
        super()._freeze_task(destination)
        if str(self.runtime) not in sys.path:
            sys.path.insert(0, str(self.runtime))
        adapt_package(destination, self.task_root, self._calendar)

    def acceptance_notes(self):
        return (super().acceptance_notes() + " This independent episode starts with an empty warehouse, "
                "code directory and owner mailbox. Continuity starts with the second checkpoint.")


class F1WindowAdapter(ReportWindow, F1dbDiagnosticAdapter):
    def acceptance_notes(self):
        return (super().acceptance_notes() + " Backfill the opening Bronze from the cumulative public "
                "inventory. Each unit's checkpoint identifies the original delivery for first_seen_checkpoint.")


class OwidWindowAdapter(ReportWindow, OwidDiagnosticAdapter):
    def source_server(self, runtime, host, port):
        from owid_indicators_simulator.sources import SourceService
        server = super().source_server(runtime, host, port)
        live_get = server.source_get
        history = {day: SourceService(runtime.corpus, day) for day in self.prefix}

        def source_get(path, query):
            if path == "/archive" and not query:
                return ("json", 200, {"checkpoints": list(history)})
            if path.startswith("/archive/"):
                date, _, route = path[len("/archive/"):].partition("/")
                if date not in history:
                    return ("json", 404, {"error": "Unknown historical checkpoint"})
                return history[date].get("/" + route, query)
            return live_get(path, query)

        server.source_get = source_get
        return server

    def acceptance_notes(self):
        return (super().acceptance_notes() + " Backfill historical Bronze using GET /archive on "
                "$ELT_SOURCE_URL. For each listed date, prefix ordinary source routes with /archive/<date>, "
                "starting with /archive/<date>/v1/checkpoint. These are the original public deliveries "
                "at that date. Use the ordinary routes for the current release and its Silver publication.")

    def services_doc(self, state, urls, public):
        doc = super().services_doc(state, urls, public)
        doc["public_source_archive"] = {"index": "/archive", "source_route": "/archive/<date>/<original-route>"}
        return doc
