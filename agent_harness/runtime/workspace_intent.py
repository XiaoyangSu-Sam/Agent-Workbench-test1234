"""Extract explicit workspace requests without treating quoted examples as commands."""
import re
from pathlib import Path
from typing import NamedTuple


_INTRO = re.compile(r"^\s*(?:(?:could|can|would|will) you(?: kindly)?\s+|(?:please|kindly)[,\s]+|"
                    r"(?:请(?:你|您)?|麻烦(?:你|您)?|能否|可以|帮我|帮忙)[，,\s]*)*", re.I)
_EXAMPLE = re.compile(r"(?:explain|translate|rewrite|what does|what is meant by|"
                      r"give (?:me )?an example of|解释|翻译|改写|这句话).{0,60}?[\"“‘'「\x60]"
                      r"(?:please |请)?(?:read|summari[zs]e|save|export|write|cancel|stop|保存|导出|阅读|取消|总结)", re.I)
_READ = re.compile(r"(?:read|quote|open|compare|look up|inspect|summari[sz]e|check|review|"
                   r"give me (?:a |the )?summary of|what (?:is in|does)|show (?:me )?the contents of)\b"
                   r"|读(?:取|一下)?|阅读|引用|打开|查看|看看|检查|查阅|总结|概括|对比|比较", re.I)
_WRITE = re.compile(r"(?:create|save|write|edit|update|export|generate)\b|"
                    r"(?:(?:将|把).{1,180}?)?(?:保存|写入|导出|另存|创建|生成|编辑|更新|输出)", re.I)
_DESTINATION = re.compile(r"(?:\b(?:as|into|(?<!according )to)\s+(?:(?:a|the)\s+(?:workspace\s+)?"
                          r"file(?:\s+named)?\s+)?|到|至|另存为|保存为|导出为|写入)\s*$", re.I)
_PATH = re.compile(
    r"""[\x60"“'「]([^\x60"”'」\n]{1,250}?\.[a-z0-9_]{1,12})[\x60"”'」]"""
    r"""|(?<![a-z0-9_./\\-])([a-z0-9_./\\-]+\.[a-z0-9_]{1,12})(?![a-z0-9_/\\-])"""
    r"""|(?<![\w./\\-])([\w./\\-]+\.[a-z0-9_]{1,12})(?![\w/\\-])""", re.I)
_DOC = re.compile(r"\.(?:csv|tsv|txt|md|xlsx|json|pdf|docx)$", re.I)
_SOURCE = re.compile(r"\.(?:pyi?|[cm]?[jt]sx?|html?|css|ps1|bat|cmd|sh|go|rs|java|cs|cpp|c|vue|sql|ya?ml|toml|xml)$", re.I)
_FOLLOW_ON = re.compile(r"\b(?:edit|update|modify|change|implement|write|refactor|add|fix|replace)\b"
                        r"|修改|实现|更新|修复|添加|写入|新建", re.I)
_REPLACE = re.compile(r"(?:(?:start (?:a )?)?new task\b|(?:forget|drop|cancel|ignore|stop) (?:working on )?"
                      r"(?:the |that |my |this )?(?:previous |last |original |current )?(?:task|request|assignment)\b|"
                      r"换个任务|新任务|(?:取消|停止|放弃)(?:上个|之前的?|原来的?|当前的?|这个)?(?:任务|请求)|"
                      r"(?:cancel|stop|never mind|取消|停止|算了)(?=$|[.!?。！？，,;；]))", re.I)


def request_body(text):
    body = _INTRO.sub("", text.partition("\n\n[Workspace context]\n")[0], count=1)
    if _EXAMPLE.match(body):
        return ""
    # A URL or an example code block is not a path in the selected workspace.
    return re.sub(r"https?://\S+|[\x60]{3}.*?(?:[\x60]{3}|$)", " ", body, flags=re.I | re.S)


def replaces_task(text):
    return _REPLACE.match(request_body(text))


def file_correction(text, *, editing=False):
    """Only a whole selector can replace an object. A use of a dependency cannot."""
    body = request_body(text).rstrip(" .!。！")
    matches = list(_PATH.finditer(body))
    if len(matches) != 1:
        return
    match, = matches
    prefix = body[:match.start()].strip()
    suffix = body[match.end():].strip()
    action = r"edit|fix|update|modify" if editing else r"read|save"
    if (not suffix and (re.fullmatch(r"switch to|change (?:the )?target to|改用|换成|切换到|目标改为", prefix, re.I)
                        or re.fullmatch(rf"instead (?:{action})", prefix, re.I)
                        or not editing and prefix.lower() == "use")
            or suffix.lower() == "instead" and re.fullmatch(rf"use|{action}", prefix, re.I)):
        return next(name for name in match.groups() if name)


_FILE_LIST = re.compile(r"(?:[,，、&]\s*)?(?:and|和|与|及|以及)?", re.I)
_ALTERNATIVE = re.compile(r"[,，]?\s*(?:or\b|或(?:者)?|还是)\s*", re.I)
_EDIT_CLAUSE = re.compile(r"[,，](?!\s*(?:or\b|或))|[;；。！？!?]|\.(?:\s|$)|\b(?:but|then)\b|但是?|随后", re.I)
_EDIT_VERB = (r"(?:\b(?:edit|modify|change|write|update|fix|repair|correct|patch|refactor|implement|"
              r"add|create|touch)\b|修改|[修改](?:正|好|一下)|编辑|修复|改动|实现|新增|添加|更新|开发|[改动](?=$|\s|[，。！？]))")
EDIT_ACTION = re.compile(_EDIT_VERB, re.I)
_ONLY = r"(?:\bonly\b|[只仅](?:允许|能|许|限|可以|需要)?)"
_LIMIT = re.compile(rf"(?:{_ONLY}\s*{_EDIT_VERB}|{_EDIT_VERB}\s+only)"
                    r"(?:\s+the)?(?:\s+files?)?\s*$", re.I)
_GUARD = re.compile(rf"(?:(?:\b(?:do not|don['’]t|never|cannot)\s+|禁止|不[要得许能用]?|别|勿){_EDIT_VERB}"
                    r"|\b(?:leave|protect)\b|保护)(?:\s+the)?(?:\s+files?)?\s*$", re.I)
_PROTECTED_SUFFIX = re.compile(r"\s*(?:(?:must|should|needs? to|has to)\s+)?"
                               r"(?:not\s+(?:be\s+)?(?:edit|modif|chang|touch)|(?:remain\s+)?unchanged\b"
                               r"|(?:保持|保留)(?:原样|不变|原状)|不(?:得|要|能|许)?(?:改|动|修|变))", re.I)
DEFER_EDIT = re.compile(rf"(?:\b(?:do not|don['’]t)\s+{_EDIT_VERB}(?:\s+anything)?(?:\s+yet)?"
                        rf"|(?:先|还)?(?:不要|别|禁止){_EDIT_VERB}(?:代码|文件)?)\s*(?=$|[,.;!?，。；！？])", re.I)


class EditGroup(NamedTuple):
    names: set[str]
    left: str
    after: str
    last: bool
    choice: bool

    @property
    def protected(self):
        return bool(_GUARD.search(self.left) or _PROTECTED_SUFFIX.match(self.after))

    @property
    def exclusive(self):
        return bool(_LIMIT.search(self.left)
                    or EDIT_ACTION.search(self.left) and re.match(r"\s*only\b", self.after, re.I)
                    or re.search(r"(?:\bonly|只有|仅限)$", self.left, re.I) and re.match(
                        r"\s*(?:(?:can|may|must) be (?:edit|modif|chang)|(?:可[以]?|允许|能)(?:修改|改动|编辑))",
                        self.after, re.I))


def edit_groups(line):
    """Keep a shared verb with a list of objects, stopping at the next independent clause."""
    # A Chinese predicate can meet an unquoted Latin filename with no whitespace.
    line = re.sub(r"(?<=[\u3400-\u9fff])(?=[a-zA-Z0-9_])", " ", line)
    files = [m for m in _PATH.finditer(line)
             if (_SOURCE.search(m[m.lastindex]) or _DOC.search(m[m.lastindex]))]
    start, choice = 0, False
    for i, match in enumerate(files):
        last = i + 1 == len(files)
        end = len(line) if last else files[i + 1].start()
        after = line[match.end():end]
        join = after.strip()
        if not last:
            if (either := _ALTERNATIVE.match(join)) and (not join[either.end():]
                    or re.fullmatch(_EDIT_VERB, join[either.end():], re.I)):
                choice = True
                continue
            if _FILE_LIST.fullmatch(join):
                # A bare comma can also introduce an independent subject. Inspect
                # the next gap only, using the same list grammar as this one.
                limit = files[i + 2].start() if i + 2 < len(files) else len(line)
                tail = line[files[i + 1].end():limit].strip()
                listed = limit < len(line) and (_FILE_LIST.fullmatch(tail) or _ALTERNATIVE.fullmatch(tail))
                if join not in {",", "，"} or listed or not tail or _EDIT_CLAUSE.match(tail):
                    continue
        before = line[files[start - 1].end() if start else 0:files[start].start()]
        names = {m[m.lastindex] for m in files[start:i + 1]}
        left = _EDIT_CLAUSE.split(before)[-1].strip()
        if not start and not left and before.rstrip().endswith((",", "，")):
            left = _EDIT_CLAUSE.split(before.rstrip()[:-1])[-1].strip()
        # A later independent request can follow an unrelated negative condition.
        left = re.split(rf"(?:\band\s+|然后)(?={_ONLY}\s*{_EDIT_VERB})", left, flags=re.I)[-1]
        yield EditGroup(names, left, after, last, choice)
        start, choice = i + 1, False


def effective_request(text):
    """Resolve a clear single-file correction while keeping ambiguous or multi-file requests intact."""
    body = request_body(text)
    if task := _REPLACE.match(body):
        body = request_body(body[task.end():].lstrip(" .!,?，。！？;；:："))
    first, *updates = body.splitlines() or [""]
    paths = [m for m in _PATH.finditer(first) if not re.search(r"\.\d+\W?$", m[0])]
    if len(paths) == 1:
        match, = paths
        index = match.lastindex
        for update in updates:
            if replacement := file_correction(update):
                first = first[:match.start(index)] + replacement + match.string[match.end(index):]
    return "\n".join([first, *updates])


def _file_text(text):
    # Chinese verbs and particles may abut a filename.
    return re.sub(r"(阅读|读取|总结|概括|查看|打开|保存到?|另存为|保存为|导出到?|写入|生成|到|至)"
                  r"(?=[a-zA-Z0-9_])", r"\1 ", text)


def named_files(text, *, documents=False):
    for match in _PATH.finditer(_file_text(text)):
        path = next(value for value in match.groups() if value)
        if not path.rsplit(".", 1)[-1].isdecimal() and (not documents or _DOC.search(path)):
            yield match.start(), Path(path).as_posix()


def without_filenames(text):
    return _PATH.sub(lambda match: " " if not match[0].rsplit(".", 1)[-1].isdecimal() else match[0],
                     _file_text(text))


def read_sources(text):
    body = request_body(text)
    if not _READ.match(body):
        return []
    source_question = not _FOLLOW_ON.search(body)
    body = re.split(r"\s+(?:(?:and|then|and then)\s+)?(?:save|write|export|update|edit|create|implement|fix)\b"
                    r"|(?:并|然后|再)(?:保存|导出|修改|创建|写入)", body, maxsplit=1, flags=re.I)[0]
    return list(dict.fromkeys(path for _, path in named_files(body)
                              if _DOC.search(path) or (source_question and _SOURCE.search(path))))


def save_paths(text, *, destination_only=False, explicit=False):
    body = request_body(text)
    command = _WRITE.match(body)
    if not command:
        command = re.search(r"\b(?:and|then)\s+(?:save|write|export)\b|(?:并|然后|再)(?:保存|写入|导出)", body, re.I)
    if not command:
        return set()
    if explicit and not re.search(r"\b(?:save|export)\b|保存|导出|另存", body, re.I):
        return set()
    body = _file_text(body[command.start():])
    paths = list(named_files(body))
    if paths and not destination_only and re.fullmatch(r"(?:save|write|create|edit|update|保存|创建|编辑)\s*",
                                                        body[:paths[0][0]], re.I):
        # A link or an example in the requested content is not another output.
        limit = re.search(r"\s+(?:from|with|containing|based on|using|to say)\s+|，(?:内容|从)", body, re.I)
        if limit:
            return {path for start, path in paths if start < limit.start()}
    destinations = {path for start, path in paths if _DESTINATION.search(body[:start])}
    if destinations or destination_only:
        return destinations
    return {path for _, path in paths}


def table_inputs(text):
    body = effective_request(text)
    if not re.match(r"export\b|导出|(?:将|把).{1,180}导出", body, re.I):
        return set()
    tables = {path for _, path in named_files(body) if path.casefold().endswith((".csv", ".tsv"))}
    destinations = save_paths(body, destination_only=True)
    return tables - destinations if len(tables) == 2 and len(tables & destinations) == 1 else set()
