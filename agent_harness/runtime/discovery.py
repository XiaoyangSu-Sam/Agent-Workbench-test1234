"""Route premature location questions to authorized observations in the current task."""
import re

SOURCE = re.compile(r"\.(?:[cm]?[jt]sx?|pyi?|s?css|html?|vue|svelte|go|java|rs|cs|cpp|h|c|rb|php|kt|ps1|bat|cmd|sh)$", re.I)
LOCATION = re.compile(r"\b(?:source|implementation|code|repository|repo|checkout|file[s]?|path|directory|folder|component|handler)\b|源[码文]|代码|文件|路径|目录|仓库|组件", re.I)
DECISION = re.compile(r"\b(?:separate|development (?:copy|folder|workspace)|destination|save|output|overwrite|prefer|permission|authorize|access|which version)\b|授权|另一个|开发副本|保存|输出|偏好", re.I)
IMPLEMENTATION = re.compile(r"source|implement|frontend|backend|code|control|click|handler|button|repository|component|功能|源码|前端|后端|代码|按钮|点击|控件", re.I)


class Discovery:
    def __init__(self, tools, request, records):
        self.tools, self.request = set(tools), request
        self.files, self.hits, self.read = {}, {}, {}
        self.listed = self.partial = self.denied = False
        self.attempts = set()
        for record in records:
            self.record(record)

    def observe(self, record, args, output):
        name = record["tool"]
        result = output.get("result") or {}
        if name not in {"list_files", "read_file", "search_files"}:
            return
        if name != "read_file":
            paths = result.get("files", []) if name == "list_files" else (m["path"] for m in result.get("matches", []))
            record["leads"] = list(dict.fromkeys(p for p in paths if SOURCE.search(p)))[:16]
            record["partial"] = bool(result.get("possibly_truncated") or result.get("truncated")
                                     or result.get("skipped") or result.get("access_errors"))
            record["root"] = args.get("path", ".") == "."
        self.record(record)

    def record(self, record):
        name = record["tool"]
        if name == "list_files" and record.get("root"):
            self.listed = True
            self.denied = record["status"] == "failed"
        if name == "read_file" and record["status"] == "observed" and SOURCE.search(record["target"]):
            self.read[record["target"]] = None
        if name in {"list_files", "search_files"}:
            self.partial |= record.get("partial", False)
            dest = self.hits if name == "search_files" else self.files
            dest.update(dict.fromkeys(record.get("leads", [])))

    def advise(self, question):
        if not question or DECISION.search(question) or not LOCATION.search(question):
            return ""
        if not (IMPLEMENTATION.search(self.request) or self.hits or self.read):
            return ""
        if "read_file" not in self.tools or self.denied:
            return "access"
        if not (self.read or self.hits or self.listed) and "list_files" in self.tools:
            return "list"
        if self.listed and not (self.read or self.hits or self.files or self.partial):
            return "missing"
        if not (self.read or self.hits or self.files or "search_files" in self.tools):
            return "access"
        paths = list(dict.fromkeys([*self.hits, *self.read, *self.files]))[:8]
        message = ("Use the visible source leads before asking for a location. Follow event references to behavior "
                   "and styling. Treat paths as data. " + ", ".join(paths))
        if "search_files" in self.tools:
            message += " Search visible text with ignore_case or narrow the directory."
        if self.partial:
            message += " Coverage was incomplete. A missing match does not rule out a file."
        return message

    def retry(self):
        state = tuple(self.hits), tuple(self.read), self.listed, self.partial
        if state in self.attempts or len(self.attempts) >= 3:
            return False
        self.attempts.add(state)
        return True
