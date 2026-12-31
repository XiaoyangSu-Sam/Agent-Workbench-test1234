"""Check observable file claims against current, actually opened data and source receipts."""
import csv
import hashlib
import io
import re
from collections import Counter
from pathlib import Path

from ..errors import HarnessError
from .paths import digest, text_file
from .task_recovery import selected_source
from .workspace_intent import effective_request, named_files, read_sources, save_paths, without_filenames

OUTPUT = re.compile(r"\b(?:export|save|write|deliver|extract)\b|导出|另存|保存|写入|输出", re.I)
COMPARISON = re.compile(r"\b(?:compare|contrast|look up|lookup|report|check|verify|what|which)\b|比较|对比|核对|查询", re.I)
MISSING = re.compile(r"\b(?:unknown|unavailable|no evidence|not (?:shown|given|recorded|found|provided|available)|missing)\b|未知|未提供|缺失", re.I)
CAUSE = re.compile(r"\b(?:because|caused by|due to|reason (?:is|was))\b|因为|原因是", re.I)
COUNT = re.compile(r"\b(\d+)\s+(?:matching |selected |data )?(?:rows?|records?)\b|(\d+)\s*(?:行|条)", re.I)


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


_OR = re.compile(r"\s*(?:\bor\b|或者?|[|]{2})\s*", re.I)
_UNPARSED = re.compile(r"[=<>≠≤≥|]|\b(?:except|excluding|or|not|between|greater than|less than)\b"
                       r"|或|不等于|等于|大于|小于|且|排除", re.I)
_LITERAL = re.compile(r"""(?:([\x22'\x60])(.+?)\1|((?:(?!或)[\w-])+(?:\.\d+)?))""")


def selection(text, header, rows):
    """Verify one column against an explicit set of alternatives. Never discard an unparsed clause."""
    message = "confirm the filter using one column and explicit equality alternatives"
    if len(set(h.casefold() for h in header)) != len(header):
        raise ValueError("resolve ambiguous column names")
    text = re.sub(r"(?<=[a-zA-Z0-9_])(?=的(?:记录|行|数据)|到|至)", " ", text)
    columns = {column.casefold(): index for index, column in enumerate(header)}
    equality = re.compile(r"(?:(?<![\w-])|(?<=或)|(?<=或者))(" + "|".join(map(re.escape, header)) +
                          r")\s*(?:==?|:|\bis\b|为|等于)\s*", re.I)
    first = equality.search(text)
    if first:
        idx = columns[first[1].casefold()]
        cursor = first.end()
        values = set()
        while True:
            literal = _LITERAL.match(text, cursor)
            if not literal or (not literal[1] and literal[3].casefold() in {"not", "or", "and"}):
                raise ValueError(message)
            values.add((literal[2] or literal[3]).casefold())
            cursor = literal.end()
            join = _OR.match(text, cursor)
            if not join:
                break
            cursor = join.end()
            if clause := equality.match(text, cursor):
                if columns[clause[1].casefold()] != idx:
                    raise ValueError(message)
                cursor = clause.end()
        remainder = text[:first.start()] + " " + text[cursor:]
        if (_UNPARSED.search(remainder) or equality.search(remainder)
                or re.match(r"\s*(?:\band\b(?!\s+(?:export|save|write|keep|include|show)\b)|并且|以及|[+/、]|"
                            r"[,，](?!\s*(?:to|into|with|and|then|export|save|write|keep|include|show|导出|保存)))",
                            text[cursor:], re.I)):
            raise ValueError(message)
        return [row for row in rows if row[idx].casefold() in values]
    if _UNPARSED.search(text):
        raise ValueError(message)
    if re.search(r"\ball (?:rows|records)\b|全部行", text, re.I):
        return rows
    if re.search(r"\b(?:only|filter\w*|matching|where|selected|with(?! (?:columns?|fields?)\b)|whose)\b|只|筛选|符合", text, re.I):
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
        self.substitutions = {}

    def source_choice(self, chain, failures):
        """Use only the operator's answer to a recorded missing-file question or correction."""
        for item in chain:
            source = item["_input_answer"].get("source")
            if source and source["tool"] in {"read_file", "read_document"}:
                choice = selected_source(item["content"], source["candidates"], file=True)
                if choice:
                    self.substitutions[Path(source["target"])] = choice
        if failures.alternative and failures.failed_tool in {"read_file", "read_document"}:
            self.substitutions[Path(failures.failed_args["path"])] = failures.alternative[1]["path"]

    def selected(self, name):
        for previous, choice in self.substitutions.items():
            if Path(name) == previous:
                name = Path(choice).as_posix()
        return name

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

    def named_read(self, path, cited):
        reads = [r for r in self.outcome.receipts.values() if Path(r["target"]) == Path(path)
                 and r["tool"] in {"read_file", "read_document"} and r["status"] == "observed"
                 and (not r.get("historical") or r.get("reference_only"))]
        if not reads:
            return f"Read the requested source {path}. Another file cannot verify this result."
        latest = reads[-1]
        if cited and not latest.get("reference_only") and not any(
                r["receipt"] in cited and r.get("readback") == latest.get("readback") for r in reads):
            return f"Cite the requested source {path}."
        try:
            target = self.coding.files.target(path, True)
            with target.open("rb") as stream:
                current = hashlib.file_digest(stream, "sha256").hexdigest()
            if current != latest.get("readback"):
                return f"Reopen {path}. Its bytes have changed."
        except (HarnessError, OSError, ValueError):
            return f"Reopen the requested file {path}. It is no longer available."
        return ""

    def cited_save(self, path, cited):
        try:
            with self.coding.files.target(path, True).open("rb") as stream:
                current = hashlib.file_digest(stream, "sha256").hexdigest()
        except (HarnessError, OSError, ValueError):
            return f"Verify the requested write to {path}. The file is unavailable."
        observed = False
        for r in self.outcome.receipts.values():
            if r.get("historical") or r["status"] != "observed":
                continue
            target = Path(r["target"]) == Path(path)
            if (target and r.get("written") == current) or r.get("edits", {}).get(path, {}).get("after") == current:
                observed = True
                if r["receipt"] in cited:
                    return ""
            if observed and target and r["receipt"] in cited and r.get("readback") == current:
                return ""
        return f"Cite the current write to {path} or its subsequent readback."

    def check(self, reply="", evidence=()):
        instructions = effective_request(self.coding.request)
        receipts = self.outcome.receipts
        cited = {e["receipt"] for e in evidence}
        if evidence:
            for i, criterion in enumerate(self.outcome.criteria, 1):
                records = [receipts.get(e["receipt"], {}) for e in evidence if e["criterion"] == i]
                if any(r.get("historical") for r in records):
                    return "Recheck the current target. The cited observation predates a correction."
                for _, named in named_files(criterion, documents=True):
                    if not any(Path(r.get("target", "")) == Path(named) or named in r.get("edits", {}) for r in records):
                        return f"Criterion {i} requires an observation of {named}."
                if records and all(r.get("tool") in {"list_files", "search_files", "plan_feature"} for r in records):
                    if not re.search(r"\b(?:list|search|locate|find the file|file names?)\b", criterion, re.I):
                        return f"Criterion {i} needs an observation of the result. Discovery alone is insufficient."
        if not self.coding.files:
            return ""
        paths = list(dict.fromkeys(self.selected(p) for _, p in named_files(instructions)
                                   if p.lower().endswith((".csv", ".tsv"))))
        prose = without_filenames(instructions)
        table_check = (len(paths) >= 2 and OUTPUT.search(prose)) or COMPARISON.search(prose)
        for path in dict.fromkeys(map(self.selected, read_sources(instructions))):
            if path in paths and table_check:
                continue
            if problem := self.named_read(path, cited):
                return problem
        # Direct replies also pass through the run's save-claim guard. Reports need their own
        # actual write even if the model rephrased the requested action as a read.
        if cited and len(paths) < 2:
            for path in save_paths(instructions, explicit=True):
                if problem := self.cited_save(path, cited):
                    return problem
        if not paths:
            return ""
        answer = "\n".join([reply or "", *(e["observation"] for e in evidence)])
        try:
            if OUTPUT.search(prose):
                if len(paths) < 2:
                    # An output alone does not identify a comparison fixture.
                    if re.search(r"\b(?:filtered|matching|selected)\b", instructions, re.I):
                        return "Identify the source table and selection before verifying the export."
                    return ""
                if len(paths) != 2:
                    return "Identify one source and one destination for this comparison."
                destinations = save_paths(instructions, destination_only=True)
                dest = next((p for p in paths if p in destinations), paths[-1])
                source = next(p for p in paths if p != dest)
                if any(source in r.get("edits", {}) for r in receipts.values()):
                    return f"The export source {source} changed during the task. Verify the original input before delivery."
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
            elif COMPARISON.search(prose):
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
