"""Track changes in public release metadata and publish a completed turn's handoff."""
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def inventory(public):
    groups = {"data": {}, "schema": {}, "notices": {}}
    absent = []

    def read(name):
        path = public / name
        if not path.is_file():
            absent.append(name)
            return {}
        return json.loads(path.read_bytes())

    def add_units(origin, units):
        streams = defaultdict(list)
        for row in units:
            stream = next((row[k] for k in ("table", "stream", "bronze_table", "logical_source", "family")
                           if row.get(k)), "units")
            # Some exports stamp all historical rows with the current checkpoint label.
            streams[stream].append(digest({k: v for k, v in row.items() if k != "checkpoint_label"}))
        for stream, hashes in streams.items():
            groups["data"][f"{origin}/{stream}"] = digest(sorted(hashes))

    add_units("manifest", read("sources/manifest.json").get("units", []))
    state = read("sources/services.json").get("state", {})
    for key, value in state.items():
        if key in ("deliveries", "units"):
            add_units(key, value)
        elif key in ("schemas", "delivery_schemas") and isinstance(value, dict):
            groups["schema"].update({f"{key}/{k}": digest(v) for k, v in value.items()})
        elif key == "sources" and isinstance(value, dict):
            groups["data"].update({f"sources/{k}": digest(v) for k, v in value.items()})
        elif key == "release" and isinstance(value, dict) and isinstance(value.get("sources"), list):
            for source in value["sources"]:
                name = source["name"]
                groups["data"][f"sources/{name}"] = digest(source)
                if "schema" in source:
                    groups["schema"][f"sources/{name}"] = digest(source["schema"])
            groups["data"]["release metadata"] = digest({k: v for k, v in value.items() if k != "sources"})
        elif key not in ("checkpoint", "checkpoint_date"):
            groups["data"][f"state/{key}"] = digest(value)
    for relation in read("contracts/relations.json").get("relations", []):
        groups["schema"]["contract/" + relation["name"]] = digest(relation)
    for notice in read("notices/index.json").get("notices", []):
        groups["notices"][notice["authorization_id"]] = digest(notice)
    return groups, absent


def describe_changes(current, prior, absent):
    lines = []
    for name, entries in current.items():
        old = prior[name] if prior is not None else {}
        added = entries.keys() - old.keys()
        changed = {k for k in entries.keys() & old.keys() if entries[k] != old[k]}
        removed = old.keys() - entries.keys()
        parts = []
        for label, keys in (("visible" if prior is None else "added", added),
                            ("changed", changed), ("removed", removed)):
            if keys:
                sample = ", ".join(sorted(keys)[:24])
                parts.append(f"{label} ({len(keys)}): {sample}" + (" …" if len(keys) > 24 else ""))
        lines.append(f"{name}: " + ("; ".join(parts) if parts else "no indexed metadata change"))
    if absent:
        lines.append("Unavailable public metadata: " + ", ".join(absent))
    return "\n".join(lines)


def previous_record(directory, index):
    if directory.exists():
        for path in sorted(directory.glob("*.json"), reverse=True):
            if path.stem.isdecimal() and int(path.stem) < index:
                return path, json.loads(path.read_bytes())
    return None, None


def publish(directory, index, record):
    directory.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=directory, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(record, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(directory / f"{index:09d}.json")
    finally:
        temp.unlink(missing_ok=True)
