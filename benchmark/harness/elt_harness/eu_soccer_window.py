"""An independent cold-start EU Soccer episode over one consecutive report window."""
import json
import re
import shutil
import sys

from .diagnose import EuSoccerDiagnosticAdapter


def replace_text(path, text):
    # Frozen packages may share file inodes with the original task.
    tmp = path.with_suffix(path.suffix + ".new")
    tmp.write_text(text)
    tmp.replace(path)


class SoccerWindowAdapter(EuSoccerDiagnosticAdapter):
    def __init__(self, cleanup, dates):
        super().__init__(cleanup)
        start = self._calendar.index(dates[0])
        if len(dates) != 10 or self._calendar[start:start + 10] != dates:
            raise ValueError("Expected 10 consecutive dates from the frozen EU Soccer calendar")
        self._calendar = list(dates)

    def _freeze_task(self, destination):
        super()._freeze_task(destination)
        if str(self.runtime) not in sys.path:
            sys.path.insert(0, str(self.runtime))
        adapt_package(destination, self.task_root, self._calendar)

    def acceptance_notes(self):
        return (super().acceptance_notes() + " This is an independent ten-checkpoint episode. "
                "Start with an empty workspace and the cumulative public sources visible at the opening date. "
                "Earlier authorizations must be obtained through this episode's owner. "
                "Continuity compares accepted submissions within this episode starting at its second checkpoint.")


def adapt_package(root, original, days):
    import yaml
    from lhe.plans import PlanResolver

    parent = PlanResolver(original)
    start, end = days[0], days[-1]
    if len(days) != 10 or parent.calendar[parent.calendar.index(start):][:10] != days:
        raise ValueError("Invalid EU Soccer window dates")
    config = root / "task.toml"
    preamble = config.read_text().split("[[steps]]", 1)[0]
    preamble = re.sub(r"(?m)^episode = \{[^\n]+\}$",
                      f'episode = {{ first_checkpoint = "{start}", last_checkpoint = "{end}", checkpoints = 10 }}',
                      preamble)
    preamble = preamble.replace("across 584 mixed releases", "across ten selected releases")
    replace_text(config, preamble + "".join(f'[[steps]]\nname = "{day}"\n\n' for day in days))

    layout_path = root / "task_layout.json"
    layout = json.loads(layout_path.read_text())
    layout["checkpoints"].update(count=10, first=start, last=end)
    layout["checkpoint_count"] = 10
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

    # Audit the effective grader, including every business rule and its implementation.
    local = PlanResolver(root)
    if local.calendar != days:
        raise ValueError("Frozen window calendar mismatch")
    for day in days:
        old, new = parent.resolve(day), local.resolve(day)
        expected = [c for c in old["checks"] if day != start or c["when"]["kind"] != "previous_checkpoint"]
        if expected != new["checks"] or old["required_scopes"] != new["required_scopes"]:
            raise ValueError(f"Window changed applicable business checks or required authorizations on {day}")
