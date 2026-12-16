"""Check observable file claims against current, actually opened data and source receipts."""
import csv
import io
import re
from collections import Counter
from pathlib import Path

from ..errors import HarnessError
from .paths import digest, text_file

TABLE = re.compile(r"(?<![\w./\\-])[\w./\\-]+\.(?:csv|tsv)\b", re.I)
OUTPUT = re.compile(r"\b(?:export|save|write|deliver|extract)\b|导出|另存|输出", re.I)
COMPARISON = re.compile(r"\b(?:compare|contrast|look up|lookup|report|check|verify|what|which)\b|比较|对比|核对|查询", re.I)
MISSING = re.compile(r"\b(?:unknown|unavailable|no evidence|not (?:shown|given|recorded|found|provided|available)|missing)\b|未知|未提供|缺失", re.I)
CAUSE = re.compile(r"\b(?:because|caused by|due to|reason (?:is|was))\b|因为|原因是", re.I)
COUNT = re.compile(r"\b(\d+)\s+(?:matching |selected |data )?(?:rows?|records?)\b|(\d+)\s*(?:行|条)", re.I)
FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]+\.(?:csv|tsv|txt|md|xlsx|json|pdf|docx)\b", re.I)


def mentions(text, value):
    return bool(value and re.search(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", text, re.I))


def table(data, path):
    rows = list(csv.reader(io.StringIO(data), delimiter="\t" if path.lower().endswith(".tsv") else ",", strict=True))
    if not rows or not all(rows[0]) or len(set(rows[0])) != len(rows[0]) or any(
            len(row) != len(rows[0]) for row in rows):
        raise ValueError("ambiguous header or ragged input")
    return rows[0], rows[1:]


def requested_columns(text, header):
    # Restrict an explicit projection to its clause. A filter can use another column.
    matches = re.findall(r"(?:\b(?:columns?|fields?)\b|列名|字段)\s*(?:are|:|=)?\s*"
                         r"(.+?)(?=\s+(?:where|when|from|into|to|for|with|only|in|if|and filter)\b|[.;\n。]|$)",
                         text, re.I)
    if not matches:
        return []
    section = matches[-1]
    names = [name for name in header if mentions(section, name)]
    if not names and not re.search(r"\b(?:all|every|original|same)\b", section, re.I):
        raise ValueError("identify the requested fields in the source header")
    return sorted(names, key=lambda name: section.casefold().find(name.casefold()))


def selection(text, header, rows):
    # Accept a single unambiguous equality or a unique literal category chosen by the operator.
    conditions = []
    for idx, name in enumerate(header):
        for match in re.finditer(r"(?<!\w)" + re.escape(name) +
                                 r"\s*(?:==?|:|\bis\b|为|等于)\s*(?:[\x22'\x60]([^\x22'\x60]+)[\x22'\x60]|([\w-]+))",
                                 text, re.I):
            conditions.append((match.start(), idx, match[1] or match[2]))
    if conditions:
        if len({c[1] for c in conditions}) != 1 or re.search(r"\b(?:or|except|excluding)\b", text, re.I):
            raise ValueError("use one explicit equality filter")
        _, idx, value = max(conditions)
        return [row for row in rows if row[idx].casefold() == value.casefold()]
    if re.search(r"\ball (?:rows|records)\b|全部行", text, re.I):
        return rows
    if re.search(r"\b(?:only|filter\w*|matching|where|selected|with|whose)\b|只|筛选|符合", text, re.I):
        choices = {(i, value.casefold()) for row in rows for i, value in enumerate(row)
                   if value and mentions(text, value) and value not in header}
        if len(choices) == 1:
            idx, value = choices.pop()
            return [row for row in rows if row[idx].casefold() == value]
        raise ValueError("confirm the intended selection using a source column and value")
    return rows


class ResultChecks:
    def __init__(self, coding):
        self.coding, self.outcome = coding, coding.outcome

    def current(self, path, *, delivery=False):
        receipts = list(self.outcome.receipts.values())
        latest = next((r for r in reversed(receipts) if r.get("tool") == "read_file"
                       and r.get("target") == path and r.get("status") == "observed"
                       and not r.get("historical")), None)
        if not latest:
            raise ValueError(f"Reopen {path} using read_file. A different file cannot verify it.")
        data, content = text_file(self.coding.files.target(path, True))
        if digest(data) != latest.get("readback") or not latest.get("full_read"):
            raise ValueError(f"Reopen the complete current {path}. The previous read is partial or stale.")
        if delivery:
            if not any(r.get("edits", {}).get(path, {}).get("after") == latest["readback"]
                       and r["status"] == "observed" and not r.get("historical") for r in receipts[:receipts.index(latest)]):
                raise ValueError(f"Verify an observed write to {path} and then reopen it.")
        return table(content, path), latest["receipt"]

    def check(self, reply="", evidence=()):
        instructions = self.coding.request
        receipts = self.outcome.receipts
        if evidence:
            for i, criterion in enumerate(self.outcome.criteria, 1):
                records = [receipts.get(e["receipt"], {}) for e in evidence if e["criterion"] == i]
                if any(r.get("historical") for r in records):
                    return "Recheck the current target. The cited observation predates a correction."
                for named in FILE.findall(criterion):
                    if not any(r.get("target") == named or named in r.get("edits", {}) for r in records):
                        return f"Criterion {i} requires an observation of {named}."
                if records and all(r.get("tool") in {"list_files", "search_files", "plan_feature"} for r in records):
                    if not re.search(r"\b(?:list|search|locate|find the file|file names?)\b", criterion, re.I):
                        return f"Criterion {i} needs an observation of the result. Discovery alone is insufficient."
        # A named read must refer to that file in this task, including direct final answers.
        if (self.coding.files and re.match(r"^(?:read|quote|open|compare|look up|inspect|summarize|check)\b", instructions, re.I)
                and not OUTPUT.search(instructions)):
            for file in FILE.findall(instructions):
                if file.lower().endswith((".csv", ".tsv")):
                    continue
                valid = [r for r in receipts.values() if r["target"] == Path(file).as_posix()
                         and r["tool"] in {"read_file","read_document"} and r["status"] == "observed"
                         and (not r.get("historical") or r.get("reference_only"))]
                if not valid:
                    if re.search(r"\b(?:read|quote|compare|summarize|inspect)\b", instructions, re.I):
                        return f"Read the requested source {file}. Another file cannot verify this result."
                    continue
                if (evidence and not valid[-1].get("reference_only")
                        and not any(r["receipt"] in {e["receipt"] for e in evidence} for r in valid)):
                    return f"Cite the requested source {file}."
                if valid[-1].get("readback"):
                    try:
                        raw, _ = text_file(self.coding.files.target(file, True))
                    except (HarnessError, OSError):
                        return f"Reopen the requested file {file}. It is no longer available."
                    if digest(raw) != valid[-1]["readback"]:
                        return f"Reopen {file}. Its bytes have changed."
        paths = list(dict.fromkeys(Path(p).as_posix() for p in TABLE.findall(instructions)))
        if not paths or not self.coding.files:
            return ""
        answer = "\n".join([reply or "", *(e["observation"] for e in evidence)])
        cited = {e["receipt"] for e in evidence}
        try:
            if OUTPUT.search(instructions):
                if len(paths) < 2:
                    # An output alone does not identify a comparison fixture.
                    if re.search(r"\b(?:filtered|matching|selected)\b", instructions, re.I):
                        return "Identify the source table and selection before verifying the export."
                    return ""
                if len(paths) != 2:
                    return "Identify one source and one destination for this comparison."
                dest = next((p for p in paths if re.search(r"(?:\bto|\binto|\bas|导出到)\s*[\x60'\x22]?"
                            + re.escape(p), instructions, re.I)), paths[-1])
                source = next(p for p in paths if p != dest)
                (header, rows), _ = self.current(source)
                (actual_header, actual), output = self.current(dest, delivery=True)
                selected = selection(instructions, header, rows)
                columns = requested_columns(instructions, header) or header
                if columns != actual_header:
                    return f"Recreate {dest} with columns {columns}. Found {actual_header}."
                expected = [tuple(row[header.index(k)] for k in columns) for row in selected]
                if Counter(expected) != Counter(map(tuple, actual)):
                    return (f"Wrong selection in {dest}. Expected {len(expected)} rows from {source}, found "
                            f"{len(actual)}. Recheck the filter, values and duplicates, then reopen the corrected file.")
                if cited and output not in cited:
                    return f"Cite the final readback of {dest}, receipt {output}."
                if any(int(a or b) != len(expected) for a, b in COUNT.findall(answer)):
                    return f"Correct the reported count to {len(expected)} matching rows."
            elif COMPARISON.search(instructions):
                for path in paths:
                    (header, rows), source = self.current(path)
                    if cited and source not in cited:
                        return f"Cite the current read of {path}, receipt {source}."
                    fields = requested_columns(instructions, header) or [k for k in header[1:] if mentions(instructions, k)]
                    identifiers = [row[0] for row in rows if mentions(instructions, row[0])]
                    for ref in re.findall(r"\b[A-Za-z]+[-_]?\d+\b", instructions):
                        if not mentions(path, ref) and not any(mentions(row[0], ref) for row in rows):
                            if not (mentions(answer, ref) and MISSING.search(answer)):
                                return f"Identify {ref} as missing from {path}."
                    for ident in identifiers:
                        matches = [row for row in rows if row[0] == ident]
                        if len(matches) != 1:
                            return f"Resolve duplicate record {ident} in {path}."
                        parts = re.split(r"[\n;。]|(?<=[.!?])\s+", answer)
                        segments = [p for line in parts for p in re.split(
                            r"(?<![\w-])(?=" + "|".join(map(re.escape, identifiers)) + r"(?![\w-]))", line, flags=re.I)]
                        segment = " ".join(p for p in segments if mentions(p, ident))
                        for field in fields:
                            value = matches[0][header.index(field)]
                            if not (mentions(segment, value) if value else MISSING.search(segment)):
                                return f"Report the observed {field} for {ident} in {path} or mark missing data."
                    if CAUSE.search(answer) and not any(k.lower() in {"reason", "cause", "explanation"} for k in header):
                        return f"Remove the unsupported cause. {path} has no observed explanation."
        except (ValueError, csv.Error) as exc:
            return f"Table verification incomplete. {exc}"
        except (HarnessError, OSError, IndexError):
            return "The current source or deliverable is inaccessible. Reopen the authorized file before delivery."
        return ""
