"""公式定界符、括号兜底识别和 RichDoc 校验回归测试。"""

import json

from app.services.latex_delimiters import normalize_latex_delimiters
from app.services.question_content_converter import (
    convert_answer,
    convert_options_with_review,
    markdown_to_rich_doc,
    markdown_to_rich_doc_with_review,
)
from app.services.rich_doc_latex import (
    promote_parenthesized_latex,
    validate_rich_doc,
    validate_rich_doc_fields,
)


def _inline(doc):
    out = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "inlineMath":
                out.append(node["attrs"]["latex"])
            for child in node.get("content") or []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(doc)
    return out


def _blocks(doc):
    return [n["attrs"]["latex"] for n in doc.get("content", []) if n.get("type") == "blockMath"]


def _plain(doc):
    out = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text":
                out.append(node.get("text", ""))
            elif node.get("type") == "inlineMath":
                out.append((node.get("attrs") or {}).get("latex", ""))
            for child in node.get("content") or []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(doc)
    return "".join(out)


def test_inline_paren_delimiter_becomes_inline_math():
    doc, review = markdown_to_rich_doc_with_review(r"值为 \(\sqrt{3}\)。")
    assert _inline(doc) == [r"\sqrt{3}"]
    assert review is False


def test_block_bracket_delimiter_becomes_block_math():
    doc, review = markdown_to_rich_doc_with_review(r"\[\frac{1}{2}\]")
    assert _blocks(doc) == [r"\frac{1}{2}"]
    assert review is False


def test_existing_dollar_delimiters_still_work():
    doc = markdown_to_rich_doc(r"$x^2$ 与 $$\frac{a}{b}$$")
    assert _inline(doc) == ["x^2", r"\frac{a}{b}"]


def test_nested_parenthesized_latex_is_one_math_node():
    src = r"(\frac{(\sqrt{2}+1)^2}{(\sqrt{2}-1)(\sqrt{2}+1)})"
    doc, review = markdown_to_rich_doc_with_review(src)
    assert _inline(doc) == [r"\frac{(\sqrt{2}+1)^2}{(\sqrt{2}-1)(\sqrt{2}+1)}"]
    assert review is False


def test_geometry_parentheses_are_promoted():
    doc = markdown_to_rich_doc(r"在 (\triangle ABC) 中， (FD \perp AB)")
    assert _inline(doc) == [r"\triangle ABC", r"FD \perp AB"]


def test_ordinary_parentheses_stay_text():
    src = "(1) 与 (D, E) 与 (填“是”或“不是”)"
    doc = markdown_to_rich_doc(src)
    assert _inline(doc) == []
    assert "(1)" in _plain(doc)
    assert "(D, E)" in _plain(doc)


def test_fullwidth_parentheses_are_supported():
    doc = markdown_to_rich_doc(r"（\sqrt{3}）")
    assert _inline(doc) == [r"\sqrt{3}"]


def test_mixed_formula_and_text_keeps_text_outside_math():
    doc = markdown_to_rich_doc(r"已知 (\sqrt{3}) 与 (x) 的大小")
    assert _inline(doc) == [r"\sqrt{3}"]
    assert "(x)" in _plain(doc)


def test_code_fence_is_not_converted():
    src = "```\n\\(x\\)\n```\n\n正文 \\(y\\)"
    doc = markdown_to_rich_doc(src)
    assert _inline(doc) == ["y"]
    assert r"\(x\)" in _plain(doc)


def test_unclosed_delimiter_is_not_converted_and_needs_review():
    doc, review = markdown_to_rich_doc_with_review(r"未闭合 \(\sqrt{3}")
    assert _inline(doc) == []
    assert review is True


def test_escaped_backslash_is_not_treated_as_delimiter():
    normalized, report = normalize_latex_delimiters(r"\\(\sqrt{3}\\)")
    assert normalized == r"\\(\sqrt{3}\\)"
    assert report.inline_converted == 0


def test_options_answer_and_analysis_are_covered():
    options, review = convert_options_with_review(
        [{"label": "A", "content": r"\(\sqrt{3}\)"}]
    )
    assert _inline(options[0]["content"]) == [r"\sqrt{3}"]
    assert review is False

    answer, review = convert_answer("free_response", r"\(\frac{1}{2}\)")
    assert _inline(answer["reference"]) == [r"\frac{1}{2}"]
    assert review is False

    validation = validate_rich_doc_fields(
        {
            "content": markdown_to_rich_doc(r"(\sqrt{3})"),
            "options": options,
            "answer": answer,
            "analysis": markdown_to_rich_doc(r"(\triangle ABC)"),
        }
    )
    assert validation.status == "pass"


def test_validation_flags_raw_latex_text():
    raw = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": r"(\sqrt{3})"}]}
        ],
    }
    result = validate_rich_doc(raw)
    assert result.status == "warning"
    assert result.needs_review is True


def test_validation_fails_on_unbalanced_math_braces():
    bad = {
        "type": "doc",
        "content": [
            {"type": "inlineMath", "attrs": {"latex": r"\frac{1}{2"}},
        ],
    }
    result = validate_rich_doc(bad)
    assert result.status == "fail"


def test_promotion_does_not_double_convert_math_nodes():
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "inlineMath", "attrs": {"latex": r"\sqrt{3}"}},
                    {"type": "text", "text": r" 与 (\frac{1}{2})"},
                ],
            }
        ],
    }
    repaired, report = promote_parenthesized_latex(doc)
    assert _inline(repaired) == [r"\sqrt{3}", r"\frac{1}{2}"]
    assert report.promoted == 1


def test_question_create_sets_needs_review_for_raw_latex_text():
    from app.models.question import QuestionStatus, QuestionType
    from app.schemas.question import QuestionCreate

    raw = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": r"(\sqrt{3})"}]}
        ],
    }
    question = QuestionCreate(
        content=raw,
        q_type=QuestionType.FREE_RESPONSE,
        status=QuestionStatus.DRAFT,
    )
    assert question.needs_review is True


def test_question_create_does_not_flag_clean_math():
    from app.models.question import QuestionStatus, QuestionType
    from app.schemas.question import QuestionCreate

    question = QuestionCreate(
        content=markdown_to_rich_doc(r"(\sqrt{3})"),
        q_type=QuestionType.FREE_RESPONSE,
        status=QuestionStatus.DRAFT,
    )
    assert question.needs_review is False


def test_legacy_adapter_propagates_formula_review_signal():
    from app.services.question_legacy_adapter import adapt_legacy_question

    clean = adapt_legacy_question(
        q_type="free_response",
        status="draft",
        content=r"\(\sqrt{3}\)",
        answer=r"\(\frac{1}{2}\)",
    )
    assert _inline(clean["content"]) == [r"\sqrt{3}"]
    assert _inline(clean["answer"]["reference"]) == [r"\frac{1}{2}"]
    assert clean["needs_review"] is False

    unresolved = adapt_legacy_question(
        q_type="free_response",
        status="draft",
        content=r"未闭合 \(\sqrt{3}",
    )
    assert unresolved["needs_review"] is True
    assert any("formula_or_content_needs_review" in w for w in unresolved["warnings"])


def test_review_extraction_propagates_formula_review_signal():
    from app.services.importing.review import extracted_to_v2_review

    out = extracted_to_v2_review(
        [{"q_type": "free_response", "content": r"\(\sqrt{3}\)"}]
    )
    assert len(out) == 1
    assert _inline(out[0]["content"]) == [r"\sqrt{3}"]
    assert out[0]["needs_review"] is False


def test_latex_command_followed_by_digit_is_promoted():
    doc = markdown_to_rich_doc(r"(6^{2}+8^{2}=4\times5^{2}=100)")
    assert _inline(doc) == [r"6^{2}+8^{2}=4\times5^{2}=100"]


def test_latex_spacing_command_in_strict_math_is_promoted():
    doc = markdown_to_rich_doc(r"(BM_{1}=CM_{2}=375\ m)")
    assert _inline(doc) == [r"BM_{1}=CM_{2}=375\ m"]


def test_bare_latex_whole_text_is_promoted():
    doc = markdown_to_rich_doc(r"\sqrt2")
    assert _inline(doc) == [r"\sqrt2"]


def test_fill_blank_bare_latex_does_not_trigger_review():
    answer, review = convert_answer("fill_in_the_blank", [["2", r"\sqrt2"], ["3"]])
    assert review is False
    assert _inline(answer["blanks"][0]["accept"][1]) == [r"\sqrt2"]
