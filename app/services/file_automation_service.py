"""
Local Laptop File Automation Service
Allows KRONOS to safely locate, read, open, create, and perform targeted
AI-powered edits on files across the user's Workspace, Desktop, Documents,
and Downloads folders. Supports English, Hinglish, and Devanagari voice input.
"""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from app.core.config import settings
from app.core.logger import logger

PROJECT_ROOT = Path(__file__).resolve().parents[2]
HOME_DIR = Path.home()

# Resolve actual Desktop / Documents / Downloads (supporting OneDrive redirection on Windows)
def _existing_dirs(candidates: List[Path]) -> List[Path]:
    seen = set()
    out: List[Path] = []
    for p in candidates:
        try:
            rp = p.resolve()
            if rp.exists() and rp.is_dir() and str(rp).lower() not in seen:
                seen.add(str(rp).lower())
                out.append(rp)
        except Exception:
            pass
    return out


DESKTOP_DIRS = _existing_dirs([HOME_DIR / "OneDrive" / "Desktop", HOME_DIR / "Desktop"])
DOCUMENTS_DIRS = _existing_dirs([HOME_DIR / "OneDrive" / "Documents", HOME_DIR / "Documents"])
DOWNLOADS_DIRS = _existing_dirs([HOME_DIR / "Downloads"])
ALLOWED_ROOTS = _existing_dirs([PROJECT_ROOT, HOME_DIR])

BLOCKED_SEGMENTS = {".ssh", ".gnupg", ".git", "appdata", "windows", "program files", "program files (x86)"}
SKIP_SEARCH_DIRS = {"venv", ".venv", "node_modules", "__pycache__", ".git", "appdata", "dist", "build"}

FILE_DEVANAGARI_MAP = {
    "फाइल": "file",
    "फ़ाइल": "file",
    "रीड": "read",
    "पढ़ो": "read",
    "पढो": "read",
    "पढ़": "read",
    "दिखाओ": "show",
    "एडिट": "edit",
    "चेंज": "change",
    "बदलो": "change",
    "अपडेट": "update",
    "बनाओ": "create",
    "क्रिएट": "create",
    "लिखो": "write",
    "ढूंढो": "find",
    "खोजो": "find",
    "डेस्कटॉप": "desktop",
    "डॉक्यूमेंट्स": "documents",
    "डाउनलोड्स": "downloads",
    "ओपन": "open",
    "खोलो": "open",
    "डिलीट": "delete",
    "हटाओ": "delete",
    "पर": "par",
    "में": "mein",
}

FILE_ACTION_WORDS = (
    "read", "open", "show", "edit", "change", "update", "modify",
    "replace", "fix", "add", "create", "make", "write", "find", "list",
    "delete", "remove",
)


def normalize_file_query(text: str) -> str:
    out = (text or "").strip()
    for dev, asc in sorted(FILE_DEVANAGARI_MAP.items(), key=lambda kv: len(kv[0]), reverse=True):
        out = out.replace(dev, f" {asc} ")
    return re.sub(r"\s+", " ", out).strip()


def _is_safe_path(p: Path) -> bool:
    resolved = p.resolve()
    parts_lower = {part.lower() for part in resolved.parts}
    if parts_lower & BLOCKED_SEGMENTS:
        return False
    return any(str(resolved).lower().startswith(str(r).lower()) for r in ALLOWED_ROOTS)


def is_file_command_intent(message: str) -> bool:
    """Return True if the user is asking to read, edit, create, open, or find a local file."""
    q = normalize_file_query(message).lower()
    has_file_word = "file" in q or bool(
        re.search(r"\b[\w\-]+\.(?:py|js|ts|html|css|json|md|txt|csv|yaml|yml|env|bat|ps1|java|kt|cpp|c)\b", q)
    )
    has_action = any(re.search(rf"\b{w}\b", q) for w in FILE_ACTION_WORDS)
    return has_file_word and has_action


def _extract_filename_or_path(norm_msg: str) -> Optional[str]:
    """Extract an explicit Windows path, relative path, or filename with extension."""
    # 1. Explicit Windows drive path e.g. C:\Users\...\foo.txt
    win_match = re.search(r'([A-Za-z]:\\[^\s"\']+)', norm_msg)
    if win_match:
        return win_match.group(1).strip("\"'.,;")

    # 2. Relative path with slash e.g. app/main.py or data/notes.txt
    rel_match = re.search(r'([\w.\-]+(?:[/\\][\w.\-]+)+)', norm_msg)
    if rel_match:
        return rel_match.group(1).strip("\"'.,;")

    # 3. Standalone filename with extension e.g. notes.txt, script.py
    fn_match = re.search(
        r'\b([\w\-]+\.(?:py|js|ts|html|css|json|md|txt|csv|yaml|yml|bat|ps1|java|kt|cpp|c|log))\b',
        norm_msg,
        re.IGNORECASE,
    )
    if fn_match:
        return fn_match.group(1)

    return None


def _search_roots_for_hint(q_lower: str) -> List[Path]:
    if "desktop" in q_lower:
        return DESKTOP_DIRS + [PROJECT_ROOT]
    if "document" in q_lower:
        return DOCUMENTS_DIRS + [PROJECT_ROOT]
    if "download" in q_lower:
        return DOWNLOADS_DIRS + [PROJECT_ROOT]
    return [PROJECT_ROOT] + DESKTOP_DIRS + DOCUMENTS_DIRS + DOWNLOADS_DIRS


def _find_matching_files(name_or_pattern: str, roots: List[Path], max_results: int = 8) -> List[Path]:
    target_lower = name_or_pattern.lower()
    matches: List[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for current, dirs, files in os.walk(root):
            # Prune heavy/system dirs and limit walk depth to 3
            rel_depth = len(Path(current).relative_to(root).parts)
            dirs[:] = [
                d for d in dirs
                if d.lower() not in SKIP_SEARCH_DIRS and not d.startswith(".") and rel_depth < 3
            ]
            for f in files:
                if target_lower == f.lower() or target_lower in f.lower():
                    candidate = Path(current) / f
                    if _is_safe_path(candidate):
                        matches.append(candidate)
                        if len(matches) >= max_results:
                            return matches
    return matches


def resolve_target_file(norm_msg: str, must_exist: bool) -> Tuple[Optional[Path], Optional[str]]:
    """Resolve a user-referenced file path or filename safely."""
    raw = _extract_filename_or_path(norm_msg)
    if not raw:
        return None, "Please mention the file name or path (for example `notes.txt` or `app/main.py`)."

    q_lower = norm_msg.lower()
    p = Path(raw)

    if p.is_absolute():
        if not _is_safe_path(p):
            return None, f"Access denied for safety outside user/workspace directories: `{p}`"
        if must_exist and not p.exists():
            return None, f"File not found at `{p}`."
        return p.resolve(), None

    # Check direct relative to hinted folder or project root
    roots = _search_roots_for_hint(q_lower)
    for r in roots:
        cand = (r / raw).resolve()
        if _is_safe_path(cand) and cand.exists() and cand.is_file():
            return cand, None

    if must_exist:
        matches = _find_matching_files(Path(raw).name, roots, max_results=5)
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            listed = "\n".join(f"- `{m}`" for m in matches)
            return None, f"Found multiple matching files, sir. Please specify which path:\n{listed}"
        return None, f"Could not find `{raw}` in Workspace, Desktop, Documents, or Downloads."

    # For creation: place in hinted folder (Desktop/Documents/Downloads) or PROJECT_ROOT
    base_dir = roots[0] if roots else PROJECT_ROOT
    target = (base_dir / raw).resolve()
    if not _is_safe_path(target):
        return None, f"Access denied outside user/workspace directories: `{target}`"
    return target, None


async def _call_gemini_file_helper(prompt: str) -> Optional[str]:
    gemini_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()
    if not gemini_key:
        return None

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-flash-lite-latest:generateContent?key={gemini_key}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.15, "maxOutputTokens": 4096},
    }
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                parts = (
                    resp.json().get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])
                )
                text = (parts[0].get("text", "") if parts else "").strip()
                # Strip markdown code fences if model wrapped output
                text = re.sub(r"^```[a-zA-Z0-9_-]*\n", "", text)
                text = re.sub(r"\n```$", "", text)
                return text
    except Exception as e:
        logger.warning(f"[FileAuto] Gemini helper failed: {e}")
    return None


def _open_file_in_editor(path: Path) -> None:
    code_exts = {".py", ".js", ".ts", ".html", ".css", ".json", ".md", ".yaml", ".yml", ".ps1", ".bat"}
    if path.suffix.lower() in code_exts:
        try:
            subprocess.Popen(["cmd", "/c", "code", str(path)], shell=False)
            return
        except Exception:
            pass
    os.startfile(str(path))


async def try_handle_file_command(user_message: str) -> Optional[str]:
    """Execute file read, open, find, create, or targeted edit commands."""
    if not is_file_command_intent(user_message):
        return None

    norm_msg = normalize_file_query(user_message)
    q = norm_msg.lower()

    # 1. FIND / LIST files
    if any(re.search(rf"\b{w}\b", q) for w in ("find", "list")):
        raw = _extract_filename_or_path(norm_msg)
        if not raw:
            # List recent files in hinted folder
            roots = _search_roots_for_hint(q)
            entries = sorted(
                [p for p in roots[0].iterdir() if p.is_file()][:12],
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if not entries:
                return f"No files found in `{roots[0]}`."
            return f"Files in `{roots[0]}`:\n" + "\n".join(f"- `{e.name}`" for e in entries)
        matches = _find_matching_files(Path(raw).name, _search_roots_for_hint(q))
        if not matches:
            return f"No files matching `{raw}` found in Workspace, Desktop, Documents, or Downloads."
        return "Found matching files, sir:\n" + "\n".join(f"- `{m}`" for m in matches)

    # 2. TARGETED EDIT / CHANGE / UPDATE / REPLACE / FIX
    if any(re.search(rf"\b{w}\b", q) for w in ("edit", "change", "update", "modify", "replace", "fix")):
        target, err = resolve_target_file(norm_msg, must_exist=True)
        if err or not target:
            return f"❌ {err}"

        try:
            original = target.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"❌ Could not read `{target}`: {e}"

        # Deterministic "replace X with Y" fallback + fast path
        rep_match = re.search(r"replace\s+['\"]?(.+?)['\"]?\s+with\s+['\"]?(.+?)['\"]?$", norm_msg, re.IGNORECASE)
        updated: Optional[str] = None
        if rep_match and rep_match.group(1) in original:
            updated = original.replace(rep_match.group(1), rep_match.group(2))
        else:
            if len(original) > 25000:
                return f"❌ `{target}` is too large ({len(original)} chars) for single-shot AI editing."
            prompt = (
                "You are a precise code and file editor. Apply ONLY the user's requested change to the file below, "
                "keeping all unrelated lines, formatting, and comments intact. "
                "Return ONLY the complete updated file content with NO markdown fences and NO commentary.\n\n"
                f"File path: {target}\n"
                f"User instruction: {user_message}\n\n"
                f"Current file content:\n{original}"
            )
            updated = await _call_gemini_file_helper(prompt)

        if updated is None:
            return f"❌ Could not generate the edit for `{target}` (AI editor unavailable)."
        if updated.strip() == original.strip():
            return f"No changes were needed in `{target}`, sir."

        target.write_text(updated, encoding="utf-8")
        old_lines = len(original.splitlines())
        new_lines = len(updated.splitlines())
        logger.info(f"[FileAuto] Edited {target} ({old_lines} -> {new_lines} lines)")
        return (
            f"Done, sir. Updated `{target}` ({old_lines} → {new_lines} lines).\n"
            f"Preview of updated file:\n```\n{updated[:900]}\n```"
        )

    # 3. CREATE / MAKE / WRITE new file
    if any(re.search(rf"\b{w}\b", q) for w in ("create", "make", "write")):
        target, err = resolve_target_file(norm_msg, must_exist=False)
        if err or not target:
            return f"❌ {err}"

        lit_match = re.search(r"\b(?:with|content|text)\s+(.+)$", norm_msg, re.IGNORECASE | re.DOTALL)
        if lit_match and len(lit_match.group(1).split()) <= 12 and not any(
            k in lit_match.group(1).lower() for k in ("function", "program", "script", "code", "html", "class")
        ):
            content = lit_match.group(1).strip()
        else:
            prompt = (
                f"Generate clean, ready-to-use file content for `{target.name}` based on this instruction. "
                f"Return ONLY the raw file content with NO markdown fences and NO explanation.\n\n"
                f"Instruction: {user_message}"
            )
            content = await _call_gemini_file_helper(prompt)
            if content is None:
                content = lit_match.group(1).strip() if lit_match else ""

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        logger.info(f"[FileAuto] Created {target} ({len(content)} chars)")
        return (
            f"Done, sir. Created `{target}`.\n"
            f"```\n{content[:900]}\n```"
        )

    # 4. DELETE / REMOVE file
    if any(re.search(rf"\b{w}\b", q) for w in ("delete", "remove")):
        target, err = resolve_target_file(norm_msg, must_exist=True)
        if err or not target:
            return f"❌ {err}"
        if target.name in (".env", "gmail_token.json", "calendar_token.json", "gmail_credentials.json"):
            return f"❌ Protected credential file `{target.name}` cannot be deleted via chat, sir."
        try:
            target.unlink()
            logger.info(f"[FileAuto] Deleted {target}")
            return f"Done, sir. Deleted file `{target}`."
        except Exception as e:
            return f"❌ Could not delete `{target}`: {e}"

    # 5. READ / SHOW / OPEN file
    if any(re.search(rf"\b{w}\b", q) for w in ("read", "show", "open")):
        target, err = resolve_target_file(norm_msg, must_exist=True)
        if err or not target:
            return f"❌ {err}"

        if re.search(r"\bopen\b", q):
            try:
                _open_file_in_editor(target)
            except Exception as e:
                logger.warning(f"[FileAuto] Could not launch editor for {target}: {e}")

        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"❌ Could not read `{target}`: {e}"

        line_count = len(content.splitlines())
        preview = content[:3500]
        truncated = "\n... (truncated)" if len(content) > 3500 else ""
        action_note = "Opened and read" if re.search(r"\bopen\b", q) else "Read"
        return f"{action_note} `{target}` ({line_count} lines):\n```\n{preview}{truncated}\n```"

    return None
