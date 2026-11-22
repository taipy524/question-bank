"""RichDoc 公式兜底识别与结构校验。

两个目的：
1. 模型有时丢失 ``\\(...\\)`` 定界符，只留下 ``(\\sqrt{3})`` 这种普通文本。
   本模块用括号配对扫描把它保守地提升为 ``inlineMath``。
2. 转换后检查普通文本里是否还残留明显 LaTeX 命令、未配对的定界符、
   或结构异常，供导入结果触发 ``needs_review`` / warning。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

# 只收录数学题目里高置信度的 LaTeX 命令；避免把普通代码里的 \path 等误判为公式。
_MATH_COMMAND_RE = re.compile(
    r"\\("
    r"sqrt|frac|triangle|angle|perp|parallel|cdot|times|div|pm|mp|circ|degree|"
    r"mathrm|text|left|right|begin|end|overline|underline|vec|overrightarrow|"
    r"ldots|cdots|dots|quad|qquad|approx|neq|leq|geq|le|ge|in|notin|subset|supset|"
    r"cup|cap|infty|sum|prod|int|lim|log|ln|sin|cos|tan|cot|sec|csc|alpha|beta|"
    r"gamma|delta|theta|lambda|mu|pi|sigma|phi|omega|therefore|because|Rightarrow|"
    r"rightarrow|leftrightarrow|sim|cong|equiv|propto|partial|nabla|mathbb|mathcal|"
    r"mathbf|operatorname|stackrel|overset|underset|boxed|color|not|exists|forall|"
    r"emptyset|varnothing|mid|nmid|land|lor|neg"
    r")(?![A-Za-z])"
)
_SPACING_RE = re.compile(r"\\[ ,;:!]")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
# 严格数学表达式允许的字符（命令已在上方单独处理）。
_STRICT_ALLOWED_RE = re.compile(r"^[A-Za-z0-9 \t+\-*/=<>.,^_{}()\[\]|@%]+$")
# 整段裸 LaTeX（没有 $...$ / \(...\) 包裹）的宽松字符集。
_BARE_LATEX_ALLOWED_RE = re.compile(r"^[A-Za-z0-9 \t\\{}^_+\-*/=<>.,:;!\[\]()|%]+$")
_BLOCK_TYPES = {"codeBlock", "code_block"}


@dataclass
class ParenthesizedLatexReport:
    promoted: int = 0
    uncertain: list[str] = field(default_factory=list)
    unmatched: int = 0

    @property
    def has_issues(self) -> bool:
        return bool(self.uncertain) or self.unmatched > 0


@dataclass
class RichDocValidation:
    status: str = "pass"  # pass | warning | fail
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    @property
    def needs_review(self) -> bool:
        return self.status != "pass"


def _balanced_braces(latex: str) -> bool:
    depth = 0
    i = 0
    while i < len(latex):
        ch = latex[i]
        if ch == "\\":
            # \{ / \} 是命令的一部分，不参与括号计数。
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def _matching_paren(text: str, start: int) -> int | None:
    depth = 0
    for i in range(start, len(text)):
        if text[i] in "(（":
            depth += 1
        elif text[i] in ")）":
            depth -= 1
            if depth == 0:
                return i
    return None


def _classify_inner(inner: str) -> tuple[bool, str | None]:
    """返回 (是否提升为公式, 不确定原因)。"""
    s = inner.strip()
    if not s:
        return False, None

    has_cjk = bool(_CJK_RE.search(s))
    has_command = bool(_MATH_COMMAND_RE.search(s))

    if has_cjk:
        if has_command:
            # 中文混入公式（例如 \mathrm{元}）：不自动改写，交人工。
            return False, "cjk_in_formula"
        return False, None

    if has_command:
        if not _balanced_braces(s):
            return False, "unbalanced_formula"
        return True, None

    # LaTeX 空格命令（\ 、\, 等）在严格判断时按普通空格处理，但仍保留原文。
    check = _SPACING_RE.sub(" ", s)
    if not _STRICT_ALLOWED_RE.fullmatch(check):
        return False, None

    # 仅凭 ^ / _ / = 不足以判定；要求整体是完整数学表达式，且不是 (1)/(2) 这类编号。
    if ("^" in check or "_" in check) and re.search(r"[A-Za-z0-9]", check):
        return True, None
    if "=" in check:
        parts = [p.strip() for p in check.split("=")]
        if len(parts) >= 2 and all(parts):
            return True, None
    return False, None


def _split_parenthesized_text(text: str, report: ParenthesizedLatexReport) -> list[tuple[str, str]]:
    """把文本拆成 [(kind, value)]，kind 为 text/math。"""
    segments: list[tuple[str, str]] = []
    text_start = 0
    i = 0
    while i < len(text):
        if text[i] not in "(（":
            i += 1
            continue
        close = _matching_paren(text, i)
        if close is None:
            if _MATH_COMMAND_RE.search(text[i + 1:]):
                report.unmatched += 1
            i += 1
            continue

        inner = text[i + 1:close]
        promote, reason = _classify_inner(inner)
        if promote:
            if text_start < i:
                segments.append(("text", text[text_start:i]))
            segments.append(("math", inner.strip()))
            report.promoted += 1
            i = close + 1
            text_start = i
            continue
        if reason:
            report.uncertain.append(f"{reason}:({inner.strip()[:80]})")
        # 不提升时只前进一个字符，允许继续发现内部的嵌套公式。
        i += 1

    if text_start < len(text):
        segments.append(("text", text[text_start:]))
    return segments


def _looks_like_bare_latex(text: str) -> bool:
    """判断整段 text 是否是裸 LaTeX（如 ``\\sqrt2``）。

    只处理整段都是公式的情况；混合自然语言保留原文，交校验 warning。
    """
    s = text.strip()
    if not s or _CJK_RE.search(s):
        return False
    if "\\(" in s or "\\[" in s or "$" in s:
        return False
    if not _MATH_COMMAND_RE.search(s):
        return False
    return bool(_BARE_LATEX_ALLOWED_RE.fullmatch(s))


def _split_text_node(node: dict[str, Any], report: ParenthesizedLatexReport) -> Any:
    text = node.get("text")
    if not isinstance(text, str):
        return node

    if "(" not in text and "（" not in text:
        if _looks_like_bare_latex(text):
            report.promoted += 1
            return [{"type": "inlineMath", "attrs": {"latex": text.strip()}}]
        return node

    segments = _split_parenthesized_text(text, report)
    if not any(kind == "math" for kind, _ in segments):
        if _looks_like_bare_latex(text):
            report.promoted += 1
            return [{"type": "inlineMath", "attrs": {"latex": text.strip()}}]
        return node

    out: list[dict[str, Any]] = []
    for kind, value in segments:
        if kind == "text":
            if value:
                clone = dict(node)
                clone["text"] = value
                out.append(clone)
        else:
            out.append({"type": "inlineMath", "attrs": {"latex": value}})
    return out


def _promote_container(value: Any, report: ParenthesizedLatexReport) -> Any:
    if isinstance(value, list):
        out: list[Any] = []
        for item in value:
            promoted = _promote_container(item, report)
            if isinstance(promoted, list):
                out.extend(promoted)
            else:
                out.append(promoted)
        return out
    if isinstance(value, dict):
        node_type = value.get("type")
        if node_type in _BLOCK_TYPES:
            return value
        if node_type == "text":
            return _split_text_node(value, report)
        new = dict(value)
        for key, child in value.items():
            if key == "attrs" or not isinstance(child, (dict, list)):
                continue
            new[key] = _promote_container(child, report)
        return new
    return value


def promote_parenthesized_latex(doc: Any) -> tuple[Any, ParenthesizedLatexReport]:
    """对 RichDoc/AnswerSpec 中的 text 节点做括号内 LaTeX 提升。

    只改 text 节点；已存在的 inlineMath/blockMath 不会被重复处理。
    """
    report = ParenthesizedLatexReport()
    if doc is None:
        return None, report
    promoted = _promote_container(copy.deepcopy(doc), report)
    return promoted, report


def _raw_delimiter_imbalance(text: str) -> bool:
    return text.count("\\(") != text.count("\\)") or text.count("\\[") != text.count("\\]")


def validate_rich_doc(doc: Any) -> RichDocValidation:
    """校验单个 RichDoc/AnswerSpec 值；PASS/WARNING/FAIL 三态。"""
    result = RichDocValidation()
    stats = {"text": 0, "inlineMath": 0, "blockMath": 0, "images": 0, "tables": 0}
    result.stats = stats

    def fail(message: str) -> None:
        result.errors.append(message)

    def warn(message: str) -> None:
        result.warnings.append(message)

    def walk(value: Any, path: str) -> None:
        if isinstance(value, list):
            for idx, item in enumerate(value):
                walk(item, f"{path}[{idx}]")
            return
        if not isinstance(value, dict):
            return

        node_type = value.get("type")
        if node_type in _BLOCK_TYPES:
            return

        if node_type == "text":
            stats["text"] += 1
            text = value.get("text")
            if not isinstance(text, str):
                fail(f"{path}: text 节点缺少字符串 text")
                return
            if _raw_delimiter_imbalance(text):
                fail(f"{path}: 未配对的 LaTeX 定界符")
            if "\\(" in text or "\\[" in text:
                warn(f"{path}: 残留未转换的行间/行内 LaTeX 定界符")
            if _MATH_COMMAND_RE.search(text):
                warn(f"{path}: 普通文本残留 LaTeX 命令: {text[:80]!r}")
        elif node_type in {"inlineMath", "blockMath"}:
            stats["inlineMath" if node_type == "inlineMath" else "blockMath"] += 1
            latex = (value.get("attrs") or {}).get("latex")
            if not isinstance(latex, str) or not latex.strip():
                fail(f"{path}: {node_type} 缺少 latex")
            else:
                if not _balanced_braces(latex):
                    fail(f"{path}: {node_type} 花括号不平衡")
                if latex.rstrip().endswith("\\"):
                    warn(f"{path}: {node_type} 以反斜杠结尾，疑似不完整")
                if latex.count("\\left") != latex.count("\\right"):
                    warn(f"{path}: {node_type} 的 \\left / \\right 数量不一致")
        elif node_type == "image":
            stats["images"] += 1
        elif node_type == "table":
            stats["tables"] += 1

        # 只有真正的 RichDoc 节点才要求 content 为数组；option/answer 容器的
        # content 字段本身可以是嵌套 RichDoc 对象。
        if node_type is not None:
            content = value.get("content")
            if content is not None and not isinstance(content, list):
                fail(f"{path}: content 不是数组")
                return
        for key, child in value.items():
            if key == "attrs":
                continue
            if isinstance(child, (dict, list)):
                walk(child, f"{path}.{key}")

    if doc is not None:
        if isinstance(doc, dict) and doc.get("type") == "doc":
            walk(doc, "doc")
        elif isinstance(doc, (dict, list)):
            # options / answer 等容器不是 RichDoc 根，但内部可包含 RichDoc。
            walk(doc, "value")
        else:
            fail("内容必须是 RichDoc 对象或容器")

    if result.errors:
        result.status = "fail"
    elif result.warnings:
        result.status = "warning"
    else:
        result.status = "pass"
    return result


def validate_rich_doc_fields(fields: dict[str, Any]) -> RichDocValidation:
    """聚合 content/options/answer/analysis 等字段的校验结果。"""
    merged = RichDocValidation(stats={"text": 0, "inlineMath": 0, "blockMath": 0, "images": 0, "tables": 0})
    for label, value in fields.items():
        if value is None:
            continue
        checked = validate_rich_doc(value)
        for key, count in checked.stats.items():
            merged.stats[key] = merged.stats.get(key, 0) + count
        merged.warnings.extend(f"{label}: {item}" for item in checked.warnings)
        merged.errors.extend(f"{label}: {item}" for item in checked.errors)
    if merged.errors:
        merged.status = "fail"
    elif merged.warnings:
        merged.status = "warning"
    else:
        merged.status = "pass"
    return merged
