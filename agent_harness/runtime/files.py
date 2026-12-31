import difflib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from .paths import inside, text_file, digest, walk
from ..errors import HarnessError

class FileTools:
    def __init__(self, root, state, access=None):
        self.root, self.state = root, state
        self.access = access

    def target(self, path, must_exist=False, *, write=False):
        target = inside(self.root, path, must_exist)
        if self.access is not None and not self.access(target, write):
            raise HarnessError("path_denied", "This agent cannot access that path with ordinary file tools.", "tool")
        return target

    def visible(self, base, coverage=None):
        for path in walk(base, coverage):
            if self.access is None or self.access(path, False):
                yield path

    def scan(self, path):
        base = self.target(path, True)
        if not base.is_dir():
            raise HarnessError("not_directory", "Expected a directory.", "tool")
        coverage = {"scan_limit": 2000, "walk_limit": False, "access_errors": 0}
        return self.visible(base, coverage), coverage

    def list_files(self, path="."):
        visible, coverage = self.scan(path)
        paths = [p.relative_to(self.root).as_posix() for p in visible]
        partial = bool(len(paths) > 500 or coverage["walk_limit"] or coverage["access_errors"])
        return {"files": paths[:500], "possibly_truncated": partial, **coverage}

    def read_file(self, path, start_line=1, end_line=300):
        p = self.target(path, True)
        data, value = text_file(p)
        lines = value.splitlines()
        if end_line < start_line or end_line-start_line > 1000:
            raise HarnessError("invalid_range", "Read at most 1001 lines with end_line >= start_line.", "tool")
        return {"path": p.relative_to(self.root).as_posix(), "sha256": digest(data),
                "total_lines": len(lines), "start_line": start_line,
                "truncated": len("\n".join(lines[start_line-1:end_line])) > 30000,
                "content": "\n".join(lines[start_line-1:end_line])[:30000]}

    def search_files(self, query, path=".", ignore_case=False):
        visible, coverage = self.scan(path)
        matches = []
        coverage.update(skipped=0, ignore_case=ignore_case)
        needle = query.casefold() if ignore_case else query
        for p in visible:
            try:
                _, value = text_file(p)
            except HarnessError:
                coverage["skipped"] += 1
                continue
            except OSError:
                coverage["access_errors"] += 1
                continue
            for n, line in enumerate(value.splitlines(), 1):
                if needle in (line.casefold() if ignore_case else line):
                    matches.append({"path": p.relative_to(self.root).as_posix(), "line": n, "text": line[:500]})
                    if len(matches) == 100:
                        return {"matches": matches, "truncated": True, **coverage}
        return {"matches": matches, "truncated": bool(coverage["walk_limit"] or coverage["access_errors"]), **coverage}

    def write_file(self, path, content, expected_sha256=""):
        return self._write(path, content, expected_sha256, preserve_bom=False)

    def _write(self, path, content, expected_sha256, *, preserve_bom):
        p = self.target(path, write=True)
        before, old = text_file(p) if p.exists() else (b"", "")
        actual = digest(before) if p.exists() else ""
        if actual != expected_sha256:
            raise HarnessError("file_conflict", "File changed or overwrite lacks the current SHA256. Read it again.", "tool")
        after = content.encode("utf-8-sig" if preserve_bom and before.startswith(b"\xef\xbb\xbf") else "utf-8")
        if len(after) > 1_000_000:
            raise HarnessError("file_too_large", "Write exceeds 1 MB.", "tool")
        rel = p.relative_to(self.root).as_posix()
        change_id = uuid.uuid4().hex
        diff = "".join(difflib.unified_diff(old.splitlines(True), content.splitlines(True),
                                          fromfile=rel+" (before)", tofile=rel+" (after)"))
        backup = self.state / "changes"
        backup.mkdir(parents=True, exist_ok=True)
        (backup / (change_id+".json")).write_text(json.dumps(
            {"workspace": str(self.root.resolve()), "path": rel, "existed": p.exists(), "before": old, "before_sha256": actual,
             "after_sha256": digest(after)}, ensure_ascii=False), encoding="utf-8")
        p.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
                temp = f.name
                f.write(after)
            os.replace(temp, p)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
        return {"path": rel, "sha256": digest(after), "change_id": change_id,
                "diff": diff[:24000], "diff_truncated": len(diff)>24000,
                "bytes_written": len(after)}

    def edit_file(self, path, old_text, new_text, expected_sha256):
        p = self.target(path, True, write=True)
        _, value = text_file(p)
        # Match logical lines as read_file presents them. Map the selected span
        # back to bytes without normalizing any surrounding mixed line endings.
        newline = re.compile(r"\r\n?|\n")
        source, old, new = (newline.sub("\n", s) for s in (value, old_text, new_text))
        if not old or source.count(old) != 1:
            raise HarnessError("ambiguous_edit", "old_text must match exactly once.", "tool")
        start = source.index(old)
        offset = source.count("\n", 0, start)
        endings = newline.findall(value)
        first = start + endings[:offset].count("\r\n")
        replaced = endings[offset:offset + old.count("\n")]
        last = first + len(old) + replaced.count("\r\n")
        nearby = endings[min(offset, len(endings) - 1)] if endings else "\n"
        separators = iter(replaced)
        replacement = re.sub("\n", lambda _: next(separators, nearby), new)
        return self._write(path, value[:first] + replacement + value[last:], expected_sha256, preserve_bom=True)

    def read_diff(self, path, change_id):
        p = self.target(path, True)
        if not isinstance(change_id, str) or not re.fullmatch(r"[0-9a-f]{32}", change_id):
            raise HarnessError("unknown_change", "Use a change ID returned by an Agentlab file edit.", "tool")
        record = self.state / "changes" / (change_id + ".json")
        if not record.is_file():
            raise HarnessError("unknown_change", "This change is unavailable.", "tool")
        change = json.loads(record.read_text(encoding="utf-8"))
        relative = p.relative_to(self.root)
        if (not change.get("workspace") or Path(change["workspace"]) != self.root.resolve()
                or Path(change["path"]) != relative):
            raise HarnessError("unknown_change", "This change is unavailable for this workspace file.", "tool")
        raw, current = text_file(p)
        if digest(raw) != change["after_sha256"]:
            raise HarnessError("file_conflict", "The current file differs from this change. Inspect the latest revision.", "tool")
        rel = relative.as_posix()
        diff = "".join(difflib.unified_diff(change["before"].splitlines(True), current.splitlines(True),
                                          fromfile=rel + " (before)", tofile=rel + " (after)"))
        return {"path": rel, "change_id": change_id, "sha256": digest(raw),
                "diff": diff[:24000], "diff_truncated": len(diff) > 24000}

