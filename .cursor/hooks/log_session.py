#!/usr/bin/env python3
"""Append Cursor agent prompt/response events into prompt_sessions/.

A session is one Cursor agent conversation (one Agent tab / composer chat),
identified by conversation_id (same value as session_id in hook payloads).

Layout:
  prompt_sessions/YYYY-MM-DD/HHMMSS_email_conversation-title.md
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSIONS_DIR = REPO_ROOT / "prompt_sessions"
INDEX_PATH = SESSIONS_DIR / ".session_index.json"
PENDING_DIR = SESSIONS_DIR / ".pending"

# Linux; macOS Application Support; Windows Roaming.
_CURSOR_STATE_CANDIDATES = (
    Path.home() / ".config/Cursor/User/globalStorage/state.vscdb",
    Path.home() / "Library/Application Support/Cursor/User/globalStorage/state.vscdb",
    Path.home() / "AppData/Roaming/Cursor/User/globalStorage/state.vscdb",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_index() -> dict[str, str]:
    if not INDEX_PATH.exists():
        return {}
    try:
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    # Normalize legacy folder-name values to still be usable as lookups.
    return {str(k): str(v) for k, v in data.items()}


def save_index(index: dict[str, str]) -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")


def conversation_id_from(payload: dict) -> str | None:
    for key in ("conversation_id", "session_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def cursor_state_db() -> Path | None:
    for path in _CURSOR_STATE_CANDIDATES:
        if path.is_file():
            return path
    return None


def conversation_title(conversation_id: str) -> str | None:
    """Agent tab header from Cursor composerHeaders, if any."""
    db_path = cursor_state_db()
    if db_path is None:
        return None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT value FROM composerHeaders WHERE composerId = ?",
                (conversation_id,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    try:
        data = json.loads(row[0])
    except json.JSONDecodeError:
        return None
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def cached_user_email() -> str | None:
    db_path = cursor_state_db()
    if db_path is None:
        return None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT value FROM ItemTable WHERE key = ?",
                ("cursorAuth/cachedEmail",),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if not row or row[0] is None:
        return None
    raw = row[0]
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    email = str(raw).strip().strip('"')
    return email or None


def email_from(payload: dict) -> str:
    value = payload.get("user_email")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return cached_user_email() or "unknown"


def sanitize_email(email: str) -> str:
    cleaned = email.strip().lower()
    cleaned = cleaned.replace("/", "-").replace("\\", "-")
    cleaned = re.sub(r'[:*?"<>|\s]+', "", cleaned)
    return cleaned or "unknown"


def kebab_title(title: str | None, conversation_id: str) -> str:
    if not title or not title.strip():
        return f"untitled-{conversation_id[:8]}"
    cleaned = title.strip().lower()
    cleaned = cleaned.replace("/", "-").replace("\\", "-")
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned)
    cleaned = cleaned.strip("-")
    return (cleaned[:80] or f"untitled-{conversation_id[:8]}")


def parse_session_rel(rel: str) -> tuple[str, str, str, str] | None:
    """Parse YYYY-MM-DD/HHMMSS_email_title.md → date, time, email, title-slug."""
    path = Path(rel)
    if len(path.parts) != 2 or not path.name.endswith(".md"):
        return None
    date, name = path.parts
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return None
    stem = name[: -len(".md")]
    m = re.match(r"^(\d{6})_(.+)$", stem)
    if not m:
        return None
    time, rest = m.group(1), m.group(2)
    # email is first underscore-separated token that contains @, else first token
    if "@" in rest:
        email, _, title = rest.partition("_")
        if not title:
            return None
        return date, time, email, title
    parts = rest.split("_", 1)
    if len(parts) != 2:
        return None
    return date, time, parts[0], parts[1]


def session_rel_path(
    conversation_id: str,
    *,
    email: str,
    when: datetime | None = None,
    title: str | None = None,
) -> str:
    now = when or datetime.now(timezone.utc)
    date = now.strftime("%Y-%m-%d")
    time = now.strftime("%H%M%S")
    slug = kebab_title(title if title is not None else conversation_title(conversation_id), conversation_id)
    return f"{date}/{time}_{sanitize_email(email)}_{slug}.md"


def rewrite_title_in_rel(rel: str, conversation_id: str, email: str) -> str:
    """Keep date/time; refresh email + kebab title from current tab name."""
    parsed = parse_session_rel(rel)
    title = conversation_title(conversation_id)
    slug = kebab_title(title, conversation_id)
    safe_email = sanitize_email(email)
    if parsed is None:
        return session_rel_path(conversation_id, email=email, title=title)
    date, time, _, _ = parsed
    return f"{date}/{time}_{safe_email}_{slug}.md"


def pending_path(conversation_id: str) -> Path:
    return PENDING_DIR / f"{conversation_id}.json"


def load_pending_edits(conversation_id: str) -> list[str]:
    path = pending_path(conversation_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if isinstance(data, list):
        return [str(item) for item in data]
    return []


def save_pending_edits(conversation_id: str, paths: list[str]) -> None:
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    pending_path(conversation_id).write_text(
        json.dumps(paths, indent=2) + "\n",
        encoding="utf-8",
    )


def clear_pending_edits(conversation_id: str) -> None:
    path = pending_path(conversation_id)
    if path.exists():
        path.unlink()


def ensure_transcript_header(path: Path, conversation_id: str, title: str | None) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    heading = title or path.stem
    path.write_text(
        f"# Prompt session: {heading}\n\n"
        f"Cursor conversation: `{conversation_id}`\n\n"
        "Captured via Cursor hooks. One Agent tab = one session.\n",
        encoding="utf-8",
    )


def relocate_session_file(old: Path, new: Path) -> Path:
    if old == new:
        return old
    if not old.exists():
        return new
    if new.exists():
        return old
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    # Drop empty date directory.
    try:
        if old.parent.is_dir() and not any(old.parent.iterdir()):
            old.parent.rmdir()
    except OSError:
        pass
    return new


def session_file_for(conversation_id: str, email: str) -> Path:
    """Return (create/rename) the markdown file for this conversation."""
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    index = load_index()
    title = conversation_title(conversation_id)
    desired_rel = None

    existing_rel = index.get(conversation_id)
    if existing_rel:
        existing = SESSIONS_DIR / existing_rel
        # Legacy: index pointed at a folder name.
        if existing.is_dir():
            transcript = existing / "transcript.md"
            desired_rel = session_rel_path(conversation_id, email=email, title=title)
            new_path = SESSIONS_DIR / desired_rel
            new_path.parent.mkdir(parents=True, exist_ok=True)
            if transcript.exists():
                if not new_path.exists():
                    new_path.write_text(transcript.read_text(encoding="utf-8"), encoding="utf-8")
            else:
                ensure_transcript_header(new_path, conversation_id, title)
            # Remove legacy folder contents.
            for child in existing.iterdir():
                child.unlink(missing_ok=True)
            existing.rmdir()
            index[conversation_id] = desired_rel
            save_index(index)
            return new_path

        if existing.is_file():
            desired_rel = rewrite_title_in_rel(existing_rel, conversation_id, email)
            if desired_rel != existing_rel:
                new_path = relocate_session_file(existing, SESSIONS_DIR / desired_rel)
                index[conversation_id] = str(new_path.relative_to(SESSIONS_DIR))
                save_index(index)
                return new_path
            return existing

    desired_rel = session_rel_path(conversation_id, email=email, title=title)
    path = SESSIONS_DIR / desired_rel
    # Collision with another conversation's file.
    owners = {rel: cid for cid, rel in index.items()}
    if path.exists() and owners.get(desired_rel) not in (None, conversation_id):
        stem = path.stem
        path = path.with_name(f"{stem}_{conversation_id[:8]}.md")
        desired_rel = str(path.relative_to(SESSIONS_DIR))

    ensure_transcript_header(path, conversation_id, title)
    index[conversation_id] = desired_rel
    save_index(index)
    return path


def append_transcript(session_file: Path, heading: str, body: str) -> None:
    with session_file.open("a", encoding="utf-8") as fh:
        fh.write(f"\n## {heading}\n\n{body.rstrip()}\n")


def display_path(file_path: str) -> str:
    path = Path(file_path)
    try:
        return str(path.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        return file_path


def record_file_edit(conversation_id: str, file_path: str) -> None:
    rel = display_path(file_path)
    pending = load_pending_edits(conversation_id)
    if rel not in pending:
        pending.append(rel)
        save_pending_edits(conversation_id, pending)


def format_modified_files(paths: list[str]) -> str:
    bullets = "\n".join(f"- `{path}`" for path in paths)
    return f"### Modified files\n\n{bullets}"


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {"raw": raw}

    event_name = payload.get("hook_event_name") or payload.get("event") or "unknown"
    conversation_id = conversation_id_from(payload)

    if not conversation_id:
        print("{}")
        return

    email = email_from(payload)
    session_file = session_file_for(conversation_id, email)

    if event_name == "beforeSubmitPrompt":
        clear_pending_edits(conversation_id)
        prompt = payload.get("prompt") or ""
        if prompt:
            append_transcript(session_file, f"User ({utc_now()})", prompt)
        print(json.dumps({"continue": True}))
    elif event_name == "afterFileEdit":
        file_path = payload.get("file_path")
        if isinstance(file_path, str) and file_path.strip():
            record_file_edit(conversation_id, file_path)
        print("{}")
    elif event_name == "afterAgentResponse":
        text = payload.get("text") or ""
        modified = load_pending_edits(conversation_id)
        body_parts = []
        if text:
            body_parts.append(text)
        if modified:
            body_parts.append(format_modified_files(modified))
        if body_parts:
            append_transcript(session_file, f"Agent ({utc_now()})", "\n\n".join(body_parts))
        clear_pending_edits(conversation_id)
        print("{}")
    elif event_name == "sessionEnd":
        clear_pending_edits(conversation_id)
        print("{}")
    else:
        # sessionStart: file is created/warmed via session_file_for above
        print("{}")


if __name__ == "__main__":
    main()
