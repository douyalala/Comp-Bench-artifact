"""Read released compiler instances and their semantic-approved tests."""
import json
from .config import DATA_DIR


def get_pids():
    return ["gcc", "llvm"]


def records(project):
    if project not in get_pids():
        raise SystemExit(f"Unknown compiler: {project}")
    with (DATA_DIR / f"{project}.jsonl").open() as stream:
        yield from map(json.loads, stream)


def get_bids(project):
    return [r["instance_id"] for r in records(project)]


def find_instance(project, instance_id):
    for r in records(project):
        if r["instance_id"] == instance_id:
            selection = json.loads((DATA_DIR / "selection.json").read_text())
            r["tests"] = [e for e in selection["entries"] if e["instance_id"] == instance_id]
            return r
    raise SystemExit(f"Unknown {project} instance: {instance_id}")
