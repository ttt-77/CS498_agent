"""Independent episodes for tasks that open after a dataset's first checkpoint.

A task is a run of consecutive checkpoints of one dataset. The episode starts with an empty
warehouse, code directory and owner mailbox at the task's first checkpoint. The frozen task copy
keeps only the task's checkpoints: the first one drops the continuity checks, rule scopes that
appeared earlier become available (and, when already in force, required) at the opening
checkpoint, and every other check is audited against the full dataset plan.

Trusted state (Bronze ledger, owner, schema releases) is still built from the dataset's first
checkpoint, so the expected outputs equal those of a full run at the same checkpoint.
"""
import json
import re
import shutil
import sys

from . import diagnose
from .eu_soccer_window import replace_text


def adapt_window(root, original, days):
    """Cut the frozen task copy at `root` to the consecutive checkpoints `days`."""
    import yaml
    from lhe.plans import PlanResolver

    parent = PlanResolver(original)
    start, end, count = days[0], days[-1], len(days)
    index = parent.calendar.index(start)
    if parent.calendar[index:index + count] != list(days):
        raise ValueError("Task checkpoints are not consecutive in the dataset calendar")
    config = root / "task.toml"
    preamble = config.read_text().split("[[steps]]", 1)[0]
    preamble = re.sub(r"(?m)^episode = \{[^\n]+\}$",
                      f'episode = {{ first_checkpoint = "{start}", last_checkpoint = "{end}", checkpoints = {count} }}',
                      preamble)
    preamble = re.sub(r"across \d+ ", f"across {count} ", preamble, count=1)
    replace_text(config, preamble + "".join(f'[[steps]]\nname = "{day}"\n\n' for day in days))

    layout_path = root / "task_layout.json"
    layout = json.loads(layout_path.read_text())
    layout["checkpoints"].update(count=count, first=start, last=end)
    layout["checkpoint_count"] = count
    steps = root / layout["paths"]["steps"]
    local_steps = root / "window_steps"
    local_steps.mkdir()
    layout["paths"]["steps"] = local_steps.name
    replace_text(layout_path, json.dumps(layout, indent=2) + "\n")
    for day in days:
        shutil.copytree(steps / day, local_steps / day)
    first = local_steps / start / "tests/checks.yaml"
    selection = yaml.safe_load(first.read_text())
    selection["include"] = [ref for ref in selection["include"] if ref != "bundle:continuity"]
    replace_text(first, yaml.safe_dump(selection, sort_keys=False))

    catalog = root / layout["paths"]["lhe_scopes"]
    policy = json.loads(catalog.read_text())
    kept = {}
    for key, spec in policy["scopes"].items():
        if spec["available_from"] > end:
            continue
        required = spec["required_from"]
        kept[key] = dict(spec, available_from=max(start, spec["available_from"]),
                         required_from=max(start, required) if required and required <= end else None)
    policy["scopes"] = kept
    replace_text(catalog, json.dumps(policy, indent=2) + "\n")

    # Audit the effective grader: the same checks and required authorizations as the full plan.
    local = PlanResolver(root)
    if local.calendar != list(days):
        raise ValueError("Frozen task calendar mismatch")
    for day in days:
        old, new = parent.resolve(day), local.resolve(day)
        expected = [c for c in old["checks"] if day != start or c["when"]["kind"] != "previous_checkpoint"]
        if expected != new["checks"] or old["required_scopes"] != new["required_scopes"]:
            raise ValueError(f"Task window changed the applicable checks or required authorizations on {day}")


class IndependentWindow:
    """Mixin over a dataset's diagnostic adapter."""

    def __init__(self, cleanup, dates):
        super().__init__(cleanup)
        dates = list(dates)
        start = self._calendar.index(dates[0])
        if self._calendar[start:start + len(dates)] != dates:
            raise ValueError("Expected consecutive checkpoints of the dataset calendar")
        self.dataset_calendar = list(self._calendar)
        self.prefix = tuple(self._calendar[:start])
        self._calendar = dates

    def _freeze_task(self, destination):
        super()._freeze_task(destination)
        if str(self.runtime) not in sys.path:
            sys.path.insert(0, str(self.runtime))
        adapt_window(destination, self.task_root, self._calendar)

    def acceptance_notes(self):
        return (super().acceptance_notes() + f" This is an independent {len(self._calendar)}-checkpoint episode. "
                "It starts with an empty warehouse, code directory and owner mailbox. Backfill the opening "
                "Bronze from the public sources visible at the first checkpoint. Earlier authorizations must be "
                "obtained through this episode's owner. Continuity starts with the second checkpoint.")


class ArchiveRoutes:
    """Serve the original public deliveries of earlier checkpoints under /archive/<checkpoint>/...

    For datasets whose source service lists some deliveries only in the release that made them.
    """

    def historical_source(self, runtime, checkpoint):
        raise NotImplementedError

    def ensure_service(self, private):
        fresh = self.task_runtime is None
        urls = super().ensure_service(private)
        if fresh:
            runtime, live_get, history = self.task_runtime, self.task_runtime.handle_get, {}
            cls = type(runtime)

            class View:
                lock = runtime.lock

            def handle_get(path, query):
                if path == "/archive" and not query:
                    return ("json", 200, {"checkpoints": list(self.prefix)})
                if path.startswith("/archive/"):
                    day, _, route = path[len("/archive/"):].partition("/")
                    if day not in self.prefix:
                        return ("json", 404, {"error": "Unknown historical checkpoint"})
                    with runtime.lock:
                        if day not in history:
                            view = View()
                            view.source, view.visible = self.historical_source(runtime, day), day
                            history[day] = view
                    return cls.handle_get(history[day], "/" + route, query)
                return live_get(path, query)

            runtime.handle_get = handle_get
        return urls

    def services_doc(self, state, urls, public):
        doc = super().services_doc(state, urls, public)
        doc["public_source_archive"] = {"index": "/archive", "source_route": "/archive/<checkpoint>/<original-route>"}
        return doc

    def acceptance_notes(self):
        return (super().acceptance_notes() + " Backfill historical Bronze using GET /archive on $ELT_SOURCE_URL. "
                "For each listed checkpoint, prefix ordinary source routes with /archive/<checkpoint>, starting "
                "with /archive/<checkpoint>/v1/checkpoint. These are the original public deliveries of that "
                "checkpoint. Use the ordinary routes for the current release.")


class BecWindow(ArchiveRoutes, IndependentWindow, diagnose.BecDiagnosticAdapter):
    """Brazilian E-Commerce lists a CSV delivery only in its own release."""

    def ensure_service(self, private):
        if self.task_runtime is not None:
            return super().ensure_service(private)
        # The runtime reads its months from task.toml; the trusted ledger and owner need them all.
        load, months = diagnose.import_file, self.dataset_calendar

        def import_runtime(name, path, extra_sys_path=()):
            module = load(name, path, extra_sys_path)
            module._calendar = lambda: list(months)
            return module

        diagnose.import_file = import_runtime
        try:
            return super().ensure_service(private)
        finally:
            diagnose.import_file = load

    def historical_source(self, runtime, checkpoint):
        return sys.modules[type(runtime).__module__].SourceService(runtime.catalog_db, checkpoint)


class ComplexOracleWindow(IndependentWindow, diagnose.ComplexOracleDiagnosticAdapter):
    pass


class CongressWindow(IndependentWindow, diagnose.CongressDiagnosticAdapter):
    """Congress writes each row with the Silver schema version in force when its unit was released.

    A full run sees every earlier version take effect; this episode publishes them instead, under
    contracts/schema_history/, at its first checkpoint.
    """

    def ensure_service(self, private):
        fresh = self.task_runtime is None
        urls = super().ensure_service(private)
        if fresh:
            self._publish_schema_history(self.task_runtime)
        return urls

    def _publish_schema_history(self, runtime):
        module = sys.modules[type(runtime).__module__]
        target = runtime.contracts / "schema_history"
        if target.exists():
            return
        start = self._calendar[0]
        index = json.loads((runtime.releases / "index.json").read_text())["releases"]
        earlier = [r for r in index if int(r["effective_checkpoint"]) <= int(start)]
        staging = runtime.contracts / ".schema_history.tmp"
        shutil.rmtree(staging, ignore_errors=True)
        for release in earlier:
            (staging / release["schema_version"]).mkdir(parents=True)
            for name in module.RELEASE_FILES:
                shutil.copyfile(runtime.releases / release["schema_version"] / name, staging / release["schema_version"] / name)
        (staging / "index.json").write_text(json.dumps({"releases": [
            {"schema_version": r["schema_version"], "effective_checkpoint": r["effective_checkpoint"],
             "files": sorted(module.RELEASE_FILES)} for r in earlier]}, indent=1) + "\n")
        staging.rename(target)

    def acceptance_notes(self):
        return (super().acceptance_notes() + " contracts/schema_history/index.json lists every Silver schema version "
                "in force up to the first checkpoint, with the checkpoint at which it took effect; each version's "
                "relations.json and silver_schema.md are in contracts/schema_history/<version>/.")


class DeliveryCenterWindow(IndependentWindow, diagnose.DiagnosticAdapter):
    pass


class ImdbWindow(IndependentWindow, diagnose.ImdbDiagnosticAdapter):
    pass


WINDOWS = {"brazilian-e-commerce": BecWindow, "complex-oracle": ComplexOracleWindow,
           "congress-legislators": CongressWindow, "delivery-center": DeliveryCenterWindow,
           "imdb": ImdbWindow}
