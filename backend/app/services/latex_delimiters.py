"""LaTeX 定界符归一化。

把模型常见的 ``\\(...\\)`` / ``\\[...\\]`` 转成项目 Markdown 解析器认识的
``$...$`` / ``$$...$$``。

实现约束：
- 只处理成对、未转义、且不在代码块/行内代码中的定界符。
- 代码围栏（``` / ~~~）与行内代码（`...`）原样保留。
- 不完整/未闭合的定界符原样保留，并写入报告，交给上层标 warning。
- ``\\\\(`` 这种被反斜杠转义的序列不当作公式定界符。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class LatexDelimiterReport:
    inline_converted: int = 0
    block_converted: int = 0
    unclosed: list[str] = field(default_factory=list)

    @property
    def has_issues(self) -> bool:
        return bool(self.unclosed)


def _is_escaped(text: str, pos: int) -> bool:
    """``pos`` 处的反斜杠是否被前一个反斜杠转义。"""
    count = 0
    i = pos - 1
    while i >= 0 and text[i] == "\\":
        count += 1
        i -= 1
    return count % 2 == 1


def _find_unescaped(text: str, token: str, start: int) -> int:
    pos = start
    while True:
        found = text.find(token, pos)
        if found == -1:
            return -1
        if not _is_escaped(text, found):
            return found
        pos = found + 1


def _fence_end(text: str, start: int) -> int | None:
    """若 ``start`` 是代码围栏起始行，返回围栏结束后的位置；否则 None。"""
    if start > 0 and text[start - 1] != "\n":
        return None
    j = start
    while j < len(text) and text[j] in " \t":
        j += 1
    if j >= len(text) or text[j] not in "`~":
        return None
    marker = text[j]
    run_start = j
    while j < len(text) and text[j] == marker:
        j += 1
    run_len = j - run_start
    if run_len < 3:
        return None
    newline = text.find("\n", j)
    if newline == -1:
        return len(text)
    pos = newline + 1
    while pos < len(text):
        line_end = text.find("\n", pos)
        if line_end == -1:
            line_end = len(text)
        line = text[pos:line_end]
        stripped = line.lstrip(" \t")
        close_run = len(stripped) - len(stripped.lstrip(marker))
        if close_run >= run_len and stripped[close_run:].strip() == "":
            return line_end + 1 if line_end < len(text) else line_end
        pos = line_end + 1
    return len(text)


def _inline_code_end(text: str, start: int) -> int | None:
    """若 ``start`` 是行内代码起始反引号，返回闭合反引号后的位置。"""
    j = start
    while j < len(text) and text[j] == "`":
        j += 1
    run = text[start:j]
    end = text.find(run, j)
    return None if end == -1 else end + len(run)


def normalize_latex_delimiters(markdown: str) -> tuple[str, LatexDelimiterReport]:
    """返回 ``(归一化文本, 报告)``；不修改代码块/行内代码。"""
    report = LatexDelimiterReport()
    if not markdown:
        return markdown, report

    out: list[str] = []
    i = 0
    n = len(markdown)
    while i < n:
        fence_end = _fence_end(markdown, i)
        if fence_end is not None:
            out.append(markdown[i:fence_end])
            i = fence_end
            continue

        if markdown[i] == "`":
            code_end = _inline_code_end(markdown, i)
            if code_end is not None:
                out.append(markdown[i:code_end])
                i = code_end
                continue

        if markdown.startswith("\\(", i) and not _is_escaped(markdown, i):
            close = _find_unescaped(markdown, "\\)", i + 2)
            if close == -1:
                report.unclosed.append("inline")
                out.append(markdown[i:])
                break
            inner = markdown[i + 2:close].strip()
            if inner:
                out.append("$" + inner + "$")
                report.inline_converted += 1
            else:
                report.unclosed.append("empty_inline")
                out.append(markdown[i:close + 2])
            i = close + 2
            continue

        if markdown.startswith("\\[", i) and not _is_escaped(markdown, i):
            close = _find_unescaped(markdown, "\\]", i + 2)
            if close == -1:
                report.unclosed.append("block")
                out.append(markdown[i:])
                break
            inner = markdown[i + 2:close].strip()
            if inner:
                # 与既有 MinerU 归一化保持兼容；独立成段时 markdown-it 会产出 blockMath。
                out.append("$$" + inner + "$$")
                report.block_converted += 1
            else:
                report.unclosed.append("empty_block")
                out.append(markdown[i:close + 2])
            i = close + 2
            continue

        out.append(markdown[i])
        i += 1

    return "".join(out), report
