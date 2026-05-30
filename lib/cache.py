"""Disk cache layout and resume helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SEARCH_DIR = DATA_DIR / "search"
PR_DIR = DATA_DIR / "pr"
ISSUES_DIR = DATA_DIR / "issues"
MANIFEST_PATH = DATA_DIR / "manifest.json"
FETCH_STATE_PATH = DATA_DIR / "fetch_state.json"


def ensure_dirs() -> None:
    """ Ensure all data directories exist. """
    for d in (DATA_DIR, SEARCH_DIR, PR_DIR, ISSUES_DIR):
        d.mkdir(parents=True, exist_ok=True)


def read_json(path: Path) -> Any | None:
    """ Read a JSON file and return the data. """
    
    if not path.exists():
        return None
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def write_json(path: Path, data: Any) -> None:
    """ Write data to a JSON file. """
    
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)


def pr_dir(number: int) -> Path:
    """ Get the directory for a given PR number. """
    
    return PR_DIR / str(number)


def pr_path(number: int, name: str) -> Path:
    """ Get the path for a given PR number and name. """
    
    return pr_dir(number) / name


def has_cached(path: Path) -> bool:
    """ Check if a file has been cached. """
    
    return path.exists() and path.stat().st_size > 2


def load_fetch_state() -> dict:
    """ Load the fetch state from a file. """
    
    state = read_json(FETCH_STATE_PATH)
    if not state:
        return {"completed": [], "failed": {}, "updated_at": None}
    return state


def save_fetch_state(state: dict) -> None:
    """ Save the fetch state to a file. """
    
    write_json(FETCH_STATE_PATH, state)


def mark_pr_complete(number: int, state: dict) -> None:
    """ Mark a PR as complete. """
    
    completed = set(state.get("completed", []))
    completed.add(number)
    state["completed"] = sorted(completed)
    failed = dict(state.get("failed", {}))
    failed.pop(str(number), None)
    state["failed"] = failed


def mark_pr_failed(number: int, err: str, state: dict) -> None:
    """ Mark a PR as failed. """
    
    state.setdefault("failed", {})[str(number)] = err
