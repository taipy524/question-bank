import io

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select

from app.models.knowledge_point import KnowledgePoint
from app.models.learning_analysis import (
    LearningAttempt,
    LearningReviewSchedule,
    LearningStudent,
    LearningWrongStat,
)
from app.models.question import Question, QuestionType
from app.models.subject import Subject
from app.services import learning_analysis_service as service


async def _seed(db):
    subject = Subject(name="数学", slug="math-learning")
    db.add(subject)
    await db.commit()
    await db.refresh(subject)
    kp1 = KnowledgePoint(name="一元二次方程", slug="kp-quadratic", subject_id=subject.id)
    kp2 = KnowledgePoint(name="二次函数", slug="kp-function", subject_id=subject.id)
    db.add_all([kp1, kp2])
    await db.commit()
    await db.refresh(kp1)
    await db.refresh(kp2)
    question = Question(
        content='{"type":"doc","content":[]}',
        q_type=QuestionType.SINGLE_CHOICE,
        status="published",
        difficulty=3,
        subject_id=subject.id,
    )
    question.knowledge_points.append(kp1)
    db.add(question)
    await db.commit()
    await db.refresh(question)
    return subject, kp1, kp2, question


async def test_student_attempt_stats_and_mastery(db_session):
    subject, kp1, kp2, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="张三", grade=9, user_id=None
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["计算错误"], note="第一次",
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["思路错误"],
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="partial", error_reasons=["表达不规范"],
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="correct",
    )
    attempts = await service.list_attempts(db_session, subject_id=subject.id, student_id=student["id"])
    assert len(attempts) == 4
    wrong = await service.list_wrong_questions(db_session, subject_id=subject.id, student_id=student["id"])
    assert wrong[0]["wrong_count"] == 2
    assert wrong[0]["partial_count"] == 1
    mastery = await service.compute_mastery(db_session, subject_id=subject.id, student_id=student["id"])
    entry = mastery["knowledge_points"][0]
    assert entry["knowledge_point_id"] == kp1.id
    assert entry["attempts"] == 4
    assert entry["score"] == pytest.approx(0.375)
    assert entry["status"] == "weak"
    scheduled = (await db_session.execute(select(LearningReviewSchedule))).scalars().all()
    assert len(scheduled) == 1
    assert scheduled[0].last_result == "correct"


async def test_student_delete_cascades_learning_data(db_session):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="李四", grade=9, user_id=None
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["概念不清"],
    )
    await service.delete_student(
        db_session, subject_id=subject.id, student_id=student["id"], user_id=None
    )
    assert (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one() == 0
    assert (await db_session.execute(select(func.count()).select_from(LearningWrongStat))).scalar_one() == 0
    assert (await db_session.execute(select(func.count()).select_from(LearningReviewSchedule))).scalar_one() == 0
    assert (await db_session.execute(select(func.count()).select_from(LearningStudent))).scalar_one() == 0


async def test_recommendation_status_and_practiced_filter(db_session):
    subject, kp1, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="王五", grade=9, user_id=None
    )
    question.status = "pending"
    await db_session.commit()
    empty = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"]
    )
    assert empty["items"] == []
    assert empty["reason"] == "no_published_questions"
    pending = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], include_unpublished=True
    )
    assert pending["items"][0]["question_id"] == question.id
    question.status = "published"
    await db_session.commit()
    filtered = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], knowledge_point_ids=[kp1.id]
    )
    assert filtered["items"][0]["question_id"] == question.id
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["计算错误"],
    )
    recommended = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], exclude_practiced=True
    )
    # Wrong answers remain eligible for further practice.
    assert recommended["items"][0]["question_id"] == question.id
    assert "错题/部分正确历史" in recommended["items"][0]["reasons"]

    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="correct",
    )
    recommended = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], exclude_practiced=True
    )
    # Only the latest result counts: once answered correctly, it is de-duplicated.
    assert recommended["items"] == []
    assert recommended["reason"] == "all_candidates_already_practiced"


async def test_four_stage_session(db_session):
    subject, kp1, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="赵六", grade=9, user_id=None
    )
    session = await service.create_session(
        db_session,
        subject_id=subject.id,
        student_id=student["id"],
        question_ids=[question.id],
        mode="four_stage",
        stage=2,
        reasons={question.id: ["核心巩固"]},
    )
    assert session["stage"] == 2
    assert session["items"][0]["question_id"] == question.id
    assert session["items"][0]["reason"]["reasons"] == ["核心巩固"]


async def test_excel_preview_commit_and_duplicate_warning(db_session):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="钱七", grade=9, user_id=None
    )
    wb = Workbook()
    ws = wb.active
    ws.append(["学生姓名", "年级", "学科", "题目ID", "错误原因", "备注", "错误时间"])
    ws.append(["钱七", 9, subject.name, question.id, "计算错误,粗心失误", "导入", "2026-01-01 10:00"])
    buf = io.BytesIO()
    wb.save(buf)
    preview = await service.preview_excel_import(
        db_session, subject_id=subject.id, file_bytes=buf.getvalue(), filename="wrong.xlsx", user_id=None
    )
    assert preview["summary"]["ready"] == 1
    assert (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one() == 0
    committed = await service.commit_import(
        db_session, subject_id=subject.id, batch_id=preview["batch_id"], user_id=None
    )
    assert committed["created"] == 1
    assert (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one() == 1
    second = await service.preview_excel_import(
        db_session, subject_id=subject.id, file_bytes=buf.getvalue(), filename="wrong.xlsx", user_id=None
    )
    assert second["summary"]["duplicate_of_batch_id"] == preview["batch_id"]


async def test_import_rejects_unknown_reason_and_bad_student(db_session):
    subject, _, _, question = await _seed(db_session)
    wb = Workbook()
    ws = wb.active
    ws.append(["学生姓名", "年级", "学科", "题目ID", "错误原因", "备注", "错误时间"])
    ws.append(["不存在", 9, subject.name, question.id, "未知原因", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    preview = await service.preview_excel_import(
        db_session, subject_id=subject.id, file_bytes=buf.getvalue(), filename="bad.xlsx", user_id=None
    )
    row = preview["rows"][0]
    assert row["status"] == "error"
    assert any("未找到学生" in item for item in row["errors"])
    assert any("未知错误原因" in item for item in row["errors"])


async def test_report_contains_required_sections(db_session):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="孙八", grade=9, user_id=None
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="partial", error_reasons=["表达不规范"],
    )
    report = await service.student_report(db_session, subject_id=subject.id, student_id=student["id"])
    assert report["student"]["name"] == "孙八"
    assert report["summary"]["attempts"] == 1
    assert report["summary"]["partial"] == 1
    assert report["wrong_questions"]
    assert report["mastery"]["knowledge_points"]
    assert report["type_mastery"]


async def test_natural_language_import_preview(db_session, monkeypatch):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="周九", grade=9, user_id=None
    )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            yield '```json\n[{"student_name":"周九","grade":9,"subject":"数学","question_id":%d,"error_reasons":["计算错误"],"note":"nl","answered_at":""}]\n```' % question.id

    monkeypatch.setattr(
        "app.services.importing.provider_config.resolve_active_provider", fake_resolve
    )
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    preview = await service.preview_nl_import(
        db_session, subject_id=subject.id, text="周九第 %d 题计算错误" % question.id, user_id=None
    )
    assert preview["summary"]["ready"] == 1
    assert preview["rows"][0]["student_id"] == student["id"]
    assert (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one() == 0


async def test_natural_language_import_invalid_json(db_session, monkeypatch):
    subject, _, _, _ = await _seed(db_session)

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            yield "not json"

    monkeypatch.setattr(
        "app.services.importing.provider_config.resolve_active_provider", fake_resolve
    )
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    with pytest.raises(service.LearningError):
        await service.preview_nl_import(
            db_session, subject_id=subject.id, text="坏数据", user_id=None
        )


async def test_import_errors_csv(db_session):
    subject, _, _, question = await _seed(db_session)
    wb = Workbook()
    ws = wb.active
    ws.append(["学生姓名", "年级", "学科", "题目ID", "错误原因", "备注", "错误时间"])
    ws.append(["不存在", 9, subject.name, question.id, "计算错误", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    preview = await service.preview_excel_import(
        db_session, subject_id=subject.id, file_bytes=buf.getvalue(), filename="bad.xlsx", user_id=None
    )
    csv_bytes = await service.import_errors_csv(
        db_session, subject_id=subject.id, batch_id=preview["batch_id"]
    )
    text = csv_bytes.decode("utf-8-sig")
    assert "未找到学生" in text
    assert "不存在" in text


async def test_csv_import_preview(db_session):
    subject, _, _, question = await _seed(db_session)
    await service.create_student(
        db_session, subject_id=subject.id, name="吴十", grade=9, user_id=None
    )
    csv_text = "学生姓名,年级,学科,题目ID,错误原因,备注,错误时间\n吴十,9,%s,%d,计算错误,CSV,\n" % (subject.name, question.id)
    preview = await service.preview_excel_import(
        db_session,
        subject_id=subject.id,
        file_bytes=csv_text.encode("utf-8-sig"),
        filename="wrong.csv",
        user_id=None,
    )
    assert preview["summary"]["ready"] == 1
    assert preview["rows"][0]["student_id"] is not None


async def test_natural_language_ai_failure_is_reported(db_session, monkeypatch):
    subject, _, _, _ = await _seed(db_session)

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            raise TimeoutError("upstream timeout")
            yield ""

    monkeypatch.setattr(
        "app.services.importing.provider_config.resolve_active_provider", fake_resolve
    )
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    with pytest.raises(service.LearningError) as exc:
        await service.preview_nl_import(db_session, subject_id=subject.id, text="任意文本", user_id=None)
    assert "AI 调用失败" in str(exc.value)


async def test_ambiguous_student_match_is_rejected(db_session):
    subject, _, _, question = await _seed(db_session)
    await service.create_student(db_session, subject_id=subject.id, name="重复", grade=9, user_id=None)
    await service.create_student(db_session, subject_id=subject.id, name="重复", grade=9, user_id=None)
    wb = Workbook()
    ws = wb.active
    ws.append(["学生姓名", "年级", "学科", "题目ID", "错误原因", "备注", "错误时间"])
    ws.append(["重复", 9, subject.name, question.id, "计算错误", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    preview = await service.preview_excel_import(
        db_session, subject_id=subject.id, file_bytes=buf.getvalue(), filename="ambiguous.xlsx", user_id=None
    )
    row = preview["rows"][0]
    assert row["status"] == "error"
    assert any("不唯一" in item for item in row["errors"])


async def test_recommend_four_stage_difficulty_range(db_session):
    subject, kp1, _, question = await _seed(db_session)
    question.difficulty = 2
    question.status = "pending"
    await db_session.commit()
    student = await service.create_student(
        db_session, subject_id=subject.id, name="孙八", grade=9, user_id=None
    )
    result = await service.recommend_questions(
        db_session,
        subject_id=subject.id,
        student_id=student["id"],
        mode="four_stage",
        stage=1,
        limit=3,
        include_unpublished=True,
    )
    assert result["items"], result
    assert result["items"][0]["question_id"] == question.id


async def test_recommendation_includes_question_payload(db_session):
    subject, kp1, _, question = await _seed(db_session)
    question.content = '{"type":"doc","content":[{"type":"paragraph","content":[{"type":"text","text":"1+1=?"}]}]}'
    question.options = [
        {"id": "opt_a", "label": "A", "content": {"type": "doc", "content": []}},
        {"id": "opt_b", "label": "B", "content": {"type": "doc", "content": []}},
    ]
    question.answer = '{"kind":"single_choice","correct":"opt_b"}'
    question.thinking = '{"type":"doc","content":[]}'
    question.analysis = '{"type":"doc","content":[]}'
    await db_session.commit()
    student = await service.create_student(
        db_session, subject_id=subject.id, name="周九", grade=9, user_id=None
    )
    result = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"]
    )
    item = result["items"][0]
    assert item["content"]["content"][0]["content"][0]["text"] == "1+1=?"
    assert item["options"][1]["id"] == "opt_b"
    assert item["answer"] == {"kind": "single_choice", "correct": "opt_b"}
    assert item["knowledge_points"] == [{"id": kp1.id, "name": "一元二次方程"}]
    assert item["thinking"]["type"] == "doc"
    assert item["analysis"]["type"] == "doc"


async def test_stage1_window_trend_confidence_and_risk(db_session):
    from datetime import datetime, timedelta

    subject, kp1, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="窗口测试", grade=9, user_id=None
    )
    now = datetime.utcnow()
    # previous window: 3 wrong; recent window: 3 correct
    for offset in (45, 44, 43):
        await service.create_attempt(
            db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
            result="wrong", answered_at=(now - timedelta(days=offset)).isoformat(),
        )
    for offset in (3, 2, 1):
        await service.create_attempt(
            db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
            result="correct", answered_at=(now - timedelta(days=offset)).isoformat(),
        )
    mastery = await service.compute_mastery(db_session, subject_id=subject.id, student_id=student["id"])
    entry = mastery["knowledge_points"][0]
    assert mastery["window_days"] == 30
    assert entry["attempts"] == 6
    assert entry["recent_attempts"] == 3
    assert entry["recent_score"] == 1.0
    assert entry["previous_score"] == 0.0
    assert entry["trend"] == "improving"
    assert entry["confidence"] == "medium"
    assert entry["consecutive_wrong"] == 0
    assert entry["risk"] is False
    assert entry["last_attempt_at"] is not None
    types = await service.compute_type_mastery(db_session, subject_id=subject.id, student_id=student["id"])
    assert types[0]["recent_attempts"] == 3
    assert types[0]["trend"] == "improving"


async def test_stage1_insufficient_sample_and_consecutive_risk(db_session):
    from datetime import datetime, timedelta

    subject, kp1, kp2, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="风险测试", grade=9, user_id=None
    )
    now = datetime.utcnow()
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", answered_at=(now - timedelta(days=2)).isoformat(),
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", answered_at=(now - timedelta(days=1)).isoformat(),
    )
    mastery = await service.compute_mastery(db_session, subject_id=subject.id, student_id=student["id"])
    entry = mastery["knowledge_points"][0]
    assert entry["attempts"] == 2
    assert entry["confidence"] == "insufficient"
    assert entry["trend"] == "unknown"
    assert entry["consecutive_wrong"] == 2
    assert entry["risk"] is True


async def test_ai_diagnosis_structured_and_not_persisted(db_session, monkeypatch):
    subject, kp1, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="诊断学生", grade=9, user_id=None
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["计算错误"],
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["思路错误"],
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["概念不清"],
    )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "deepseek-flash"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            payload = {
                "summary": "先补基础",
                "insufficient_data": False,
                "confidence": 0.8,
                "weak_knowledge_points": [
                    {"id": kp1.id, "name": kp1.name, "reason": "连续错误", "confidence": 0.9, "evidence": "2次错误"}
                ],
                "prerequisite_gaps": [],
                "error_patterns": [{"pattern": "计算错误", "evidence": "错题记录"}],
                "recommended_stage": 1,
                "recommended_difficulty": [1, 2],
                "training_goal": "基础补弱",
                "suggestions": ["先复习概念", "再做基础题"],
            }
            yield "```json\n" + __import__("json").dumps(payload, ensure_ascii=False) + "\n```"

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", fake_resolve)
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    before = (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one()
    result = await service.diagnose_student(db_session, subject_id=subject.id, student_id=student["id"])
    after = (await db_session.execute(select(func.count()).select_from(LearningAttempt))).scalar_one()
    assert result["available"] is True
    assert result["provider"] == "openai"
    assert result["model"] == "deepseek-flash"
    assert result["diagnosis"]["weak_knowledge_points"][0]["id"] == kp1.id
    assert result["diagnosis"]["recommended_stage"] == 1
    assert result["diagnosis"]["recommended_difficulty"] == [1, 2]
    assert before == after


async def test_ai_diagnosis_filters_unknown_knowledge_point(db_session, monkeypatch):
    subject, kp1, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="越界诊断", grade=9, user_id=None
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"], question_id=question.id,
        result="wrong", error_reasons=["计算错误"],
    )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            yield __import__("json").dumps({
                "weak_knowledge_points": [{"id": 999999, "name": "不存在", "reason": "x"}],
                "recommended_stage": 3,
                "recommended_difficulty": [3, 4],
            })

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", fake_resolve)
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    result = await service.diagnose_student(db_session, subject_id=subject.id, student_id=student["id"])
    assert result["diagnosis"]["weak_knowledge_points"] == []
    assert any("不在候选范围" in item for item in result["diagnosis"]["warnings"])


async def test_ai_diagnosis_failure_falls_back_without_writes(db_session, monkeypatch):
    subject, _, _, _ = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="失败诊断", grade=9, user_id=None
    )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            raise TimeoutError("timeout")
            yield ""

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", fake_resolve)
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    with pytest.raises(service.LearningError) as exc:
        await service.diagnose_student(db_session, subject_id=subject.id, student_id=student["id"])
    assert exc.value.status_code == 503
    assert "规则推荐仍可正常使用" in str(exc.value)


async def test_ai_diagnosis_requires_active_model(db_session, monkeypatch):
    subject, _, _, _ = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="无模型", grade=9, user_id=None
    )

    async def no_provider(db, is_vision=False):
        return None, {}

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", no_provider)
    with pytest.raises(service.LearningError) as exc:
        await service.diagnose_student(db_session, subject_id=subject.id, student_id=student["id"])
    assert exc.value.status_code == 503


async def test_recommendation_ai_diagnosis_weighting_and_goal(db_session, monkeypatch):
    subject, kp1, kp2, question = await _seed(db_session)
    other = Question(
        content='{"type":"doc","content":[]}',
        q_type=QuestionType.SINGLE_CHOICE,
        status="published",
        difficulty=3,
        subject_id=subject.id,
    )
    other.knowledge_points.append(kp2)
    db_session.add(other)
    await db_session.commit()
    await db_session.refresh(other)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="AI推荐", grade=9, user_id=None
    )
    for _ in range(3):
        await service.create_attempt(
            db_session, subject_id=subject.id, student_id=student["id"],
            question_id=question.id, result="wrong", error_reasons=["计算错误"],
        )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "deepseek-flash"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            yield __import__("json").dumps({
                "summary": "补基础",
                "insufficient_data": False,
                "confidence": 0.8,
                "weak_knowledge_points": [
                    {"id": kp1.id, "name": kp1.name, "reason": "连续错误", "confidence": 0.9, "evidence": "3次错误"}
                ],
                "prerequisite_gaps": [],
                "error_patterns": [],
                "recommended_stage": 2,
                "recommended_difficulty": [2, 3],
                "training_goal": "专项巩固薄弱知识点",
                "suggestions": ["练习基础题"],
            })

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", fake_resolve)
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    result = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], use_ai_diagnosis=True
    )
    assert result["ai"]["used"] is True
    assert result["ai"]["model"] == "deepseek-flash"
    assert result["training_goal"] == "专项巩固薄弱知识点"
    assert result["target_stage"] == 2
    assert result["target_difficulty"] == [2, 3]
    first = result["items"][0]
    assert first["question_id"] == question.id
    assert "AI 诊断薄弱知识点" in first["reasons"]


async def test_recommendation_falls_back_when_ai_diagnosis_fails(db_session, monkeypatch):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="AI回退", grade=9, user_id=None
    )

    async def fake_resolve(db, is_vision=False):
        return "openai", {"API_KEY": "x", "MODEL_NAME": "m"}

    class FakeProvider:
        async def chat_stream(self, messages, config, tools=None):
            raise TimeoutError("down")
            yield ""

    monkeypatch.setattr("app.services.importing.provider_config.resolve_active_provider", fake_resolve)
    monkeypatch.setattr("app.services.ai_provider.get_ai_provider", lambda name: FakeProvider())
    result = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], use_ai_diagnosis=True
    )
    assert result["items"]
    assert result["ai"]["used"] is False
    assert "规则推荐" in result["ai"]["reason"] or "AI 诊断失败" in result["ai"]["reason"]


async def test_session_and_student_feedback(db_session):
    subject, kp1, kp2, question = await _seed(db_session)
    other = Question(
        content='{"type":"doc","content":[]}', q_type=QuestionType.SINGLE_CHOICE,
        status="published", difficulty=2, subject_id=subject.id,
    )
    other.knowledge_points.append(kp2)
    db_session.add(other)
    await db_session.commit()
    await db_session.refresh(other)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="反馈学生", grade=9, user_id=None
    )
    session = await service.create_session(
        db_session, subject_id=subject.id, student_id=student["id"],
        question_ids=[question.id, other.id], mode="recommendation",
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"],
        question_id=question.id, result="correct", session_id=session["id"],
    )
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"],
        question_id=other.id, result="partial", session_id=session["id"],
    )
    feedback = await service.session_feedback(
        db_session, subject_id=subject.id, session_id=session["id"]
    )
    assert feedback["summary"]["total"] == 2
    assert feedback["summary"]["completed"] == 2
    assert feedback["summary"]["completion_rate"] == 1.0
    assert feedback["summary"]["accuracy"] == pytest.approx(0.75)
    overall = await service.recommendation_feedback(
        db_session, subject_id=subject.id, student_id=student["id"], days=30
    )
    assert overall["overall"]["sessions"] == 1
    assert overall["overall"]["completed_questions"] == 2
    assert overall["overall"]["accuracy"] == pytest.approx(0.75)

    # Latest result per question wins.
    await service.create_attempt(
        db_session, subject_id=subject.id, student_id=student["id"],
        question_id=question.id, result="wrong", session_id=session["id"],
    )
    feedback = await service.session_feedback(
        db_session, subject_id=subject.id, session_id=session["id"]
    )
    assert feedback["summary"]["correct"] == 0
    assert feedback["summary"]["wrong"] == 1
    assert feedback["summary"]["partial"] == 1
    assert feedback["summary"]["accuracy"] == pytest.approx(0.25)


async def test_feedback_empty_session(db_session):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="空反馈", grade=9, user_id=None
    )
    session = await service.create_session(
        db_session, subject_id=subject.id, student_id=student["id"], question_ids=[question.id]
    )
    feedback = await service.session_feedback(
        db_session, subject_id=subject.id, session_id=session["id"]
    )
    assert feedback["summary"]["total"] == 1
    assert feedback["summary"]["completed"] == 0
    assert feedback["summary"]["completion_rate"] == 0.0
    assert feedback["summary"]["accuracy"] is None


async def test_recommendation_falls_back_on_unexpected_diagnosis_error(db_session, monkeypatch):
    subject, _, _, question = await _seed(db_session)
    student = await service.create_student(
        db_session, subject_id=subject.id, name="异常回退", grade=9, user_id=None
    )

    async def boom(db, *, subject_id, student_id):
        raise RuntimeError("unexpected diagnosis failure")

    monkeypatch.setattr(service, "diagnose_student", boom)
    result = await service.recommend_questions(
        db_session, subject_id=subject.id, student_id=student["id"], use_ai_diagnosis=True
    )
    assert result["items"]
    assert result["ai"]["used"] is False
    assert "RuntimeError" in result["ai"]["reason"]
