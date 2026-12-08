import fcntl
from contextlib import contextmanager
from pathlib import Path

from . import git_ops, message, state as state_mod
from .notify import notify
from .providers import ProviderError


@contextmanager
def _lock(repo: Path):
    """Serialize pipeline mutations (hook vs daemon vs CLI) per repo."""
    state_mod.gitbot_dir(repo).mkdir(parents=True, exist_ok=True)
    lock_path = state_mod.gitbot_dir(repo) / "lock"
    with lock_path.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""


def _auto_enabled(cfg: dict, st: dict) -> bool:
    if "auto_commit" in st:
        return bool(st["auto_commit"])
    return bool(cfg.get("auto_commit", False))


def _stage_and_fill(repo: Path, cfg: dict, st: dict, task: dict, announce: bool = True) -> bool:
    """Stage a done task's files and fill slot 1 with a generated message.

    Returns False when the task produced no staged changes (nothing to commit).
    """
    skipped = git_ops.stage(repo, task.get("files") or None)
    if skipped:
        print(f"note: skipped gitignored file(s): {', '.join(skipped)}")
    if not git_ops.has_staged(repo):
        return False

    msg, model, error = message.generate_or_fallback(repo, cfg, task)
    if error:
        state_mod.clear_commit_msg(repo)
        state_mod.save(repo, st)
        notify("gitbot", f"Commit paused: {error.splitlines()[0]}",
               cfg.get("notifications", True))
        raise ProviderError(error)
    task["model"] = model
    st["slot"] = {
        "task_id": task["id"],
        "message": msg,
        "model": model,
        "staged_at": state_mod.now(),
        "head": git_ops.head_sha(repo),
    }
    task["status"] = "staged"
    state_mod.write_commit_msg(repo, msg)

    if announce:
        note = f"Task {task['id']} staged · {model}: {_first_line(msg)}"
        notify("gitbot", note, cfg.get("notifications", True))
    return True


def _auto_commit_all(repo: Path, cfg: dict, st: dict) -> list[str]:
    """Auto mode: commit slot 1 and keep draining the queue. Returns subjects."""
    subjects: list[str] = []
    while st.get("slot"):
        slot = st["slot"]
        git_ops.run(repo, "commit", "-m", slot["message"])
        subject = _first_line(slot["message"])
        subjects.append(subject)
        task = state_mod.get_task(st, slot["task_id"])
        if task:
            task["status"] = "committed"
        st["slot"] = None
        state_mod.clear_commit_msg(repo)
        notify("gitbot", f"auto-committed · {slot.get('model', 'unknown')}: {subject}",
               cfg.get("notifications", True))

        while st["queue"]:
            next_id = st["queue"].pop(0)
            queued = state_mod.get_task(st, next_id)
            if queued is None:
                continue
            if _stage_and_fill(repo, cfg, st, queued, announce=False):
                break
            queued["status"] = "committed"
    return subjects


def task_done(repo: Path, cfg: dict, task_id: int, files: list[str] | None = None) -> str:
    with _lock(repo):
        st = state_mod.load(repo)
        task = state_mod.get_task(st, task_id)
        if task is None:
            task = {
                "id": task_id,
                "title": f"Task {task_id}",
                "description": "",
                "files": [],
                "status": "pending",
            }
            st["plan"].append(task)

        if files:
            task["files"] = files
        elif not task.get("files"):
            task["files"] = git_ops.dirty_files(repo)
        task["status"] = "done"

        auto = _auto_enabled(cfg, st)
        if st.get("slot") is None:
            if _stage_and_fill(repo, cfg, st, task, announce=not auto):
                outcome = f"staged in slot 1 (message ready, model={st['slot']['model']})"
            else:
                task["status"] = "committed"
                outcome = "no changes to stage — task marked committed"
        else:
            if task_id not in st["queue"]:
                st["queue"].append(task_id)
            outcome = f"queued behind slot 1 (queue position {st['queue'].index(task_id) + 1})"

        if auto and st.get("slot"):
            subjects = _auto_commit_all(repo, cfg, st)
            if subjects:
                outcome = f"auto-committed {len(subjects)} commit(s): " + "; ".join(subjects)

        state_mod.save(repo, st)
        return outcome


def advance(repo: Path, cfg: dict, group: bool = False) -> str | None:
    """Task-scoped stepping for `gitbot commit`: when the index is free, stage
    ONLY the next task's files and prepare its message.

    Candidates are taken queue-first, then plan order. Tasks without recorded
    files, or whose files have no dirty changes, are skipped. With group=True,
    when no task matches, the model splits the dirty files into logical commit
    groups: the first group is staged, the rest join the queue as ad-hoc tasks.
    Returns an outcome string, or None if nothing to do.
    """
    with _lock(repo):
        st = state_mod.load(repo)
        if st.get("slot") or git_ops.has_staged(repo):
            return None
        dirty = set(git_ops.dirty_files(repo))
        if not dirty:
            return None

        seen: set[int] = set()
        candidates: list[dict] = []
        for task_id in st["queue"]:
            task = state_mod.get_task(st, task_id)
            if task and task["id"] not in seen:
                candidates.append(task)
                seen.add(task["id"])
        for task in st["plan"]:
            if task["status"] in ("pending", "in_progress", "done") and task["id"] not in seen:
                candidates.append(task)
                seen.add(task["id"])

        for task in candidates:
            files = task.get("files") or []
            if not files or not (set(files) & dirty):
                continue
            if _stage_and_fill(repo, cfg, st, task, announce=False):
                if task["id"] in st["queue"]:
                    st["queue"].remove(task["id"])
                state_mod.save(repo, st)
                return f"task {task['id']} ({task['title']}) — only its files staged, message ready"

        if not group:
            return None
        groups = message.group_changes(repo, cfg)
        if not groups:
            return None
        next_id = max((t.get("id", 0) for t in st["plan"]), default=0) + 1
        new_tasks: list[dict] = []
        for entry in groups:
            new_tasks.append(
                {
                    "id": next_id,
                    "title": entry["title"],
                    "description": "",
                    "files": entry["files"],
                    "status": "done",
                }
            )
            next_id += 1
        st["plan"].extend(new_tasks)
        st["queue"].extend(t["id"] for t in new_tasks[1:])

        first = new_tasks[0]
        if _stage_and_fill(repo, cfg, st, first, announce=False):
            state_mod.save(repo, st)
            rest = f", {len(new_tasks) - 1} more group(s) queued" if len(new_tasks) > 1 else ""
            return f"grouped changes → staged '{first['title']}' ({len(first['files'])} file(s)){rest}"
        state_mod.save(repo, st)
        return None


def on_commit(repo: Path, cfg: dict) -> str:
    """Called after a commit: retire slot 1, promote the next queued task."""
    with _lock(repo):
        st = state_mod.load(repo)
        head = git_ops.head_sha(repo)
        slot = st.get("slot")

        if slot and slot.get("head") == head:
            return "no-op (commit already accounted for)"

        state_mod.clear_commit_msg(repo)

        if slot:
            task = state_mod.get_task(st, slot["task_id"])
            if task:
                task["status"] = "committed"
            st["slot"] = None
            notify("gitbot", f"committed · {slot.get('model', 'unknown')}: "
                   f"{git_ops.head_subject(repo) or _first_line(slot['message'])}",
                   cfg.get("notifications", True))

        promoted = None
        while st["queue"]:
            next_id = st["queue"].pop(0)
            task = state_mod.get_task(st, next_id)
            if task is None:
                continue
            if _stage_and_fill(repo, cfg, st, task):
                promoted = next_id
                break
            task["status"] = "committed"  # absorbed by an earlier commit

        if promoted is not None and _auto_enabled(cfg, st):
            subjects = _auto_commit_all(repo, cfg, st)
            state_mod.save(repo, st)
            return f"auto-committed {len(subjects)} commit(s): " + "; ".join(subjects)

        state_mod.save(repo, st)
        if promoted is not None:
            return f"promoted task {promoted} into slot 1"
        return "slot cleared (queue empty)"
