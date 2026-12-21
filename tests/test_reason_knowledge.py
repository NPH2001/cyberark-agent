from datetime import timezone

from app.reason_knowledge import ReasonKnowledgeStore


def test_reason_knowledge_crud_and_soft_delete(tmp_path):
    store = ReasonKnowledgeStore(str(tmp_path / "reasons.db"))
    created = store.create(
        "Restart nginx because port 443 timed out",
        "incident",
        "Nêu rõ dịch vụ và lỗi cần xử lý",
        "operator-1",
    )
    assert created.enabled
    assert store.list_active()[0].id == created.id
    assert store.list_active()[0].created_at.tzinfo == timezone.utc

    updated = store.update(created.id, category="maintenance", actor="operator-2")
    assert updated.category == "maintenance"
    assert store.disable(created.id, "operator-3").enabled is False
    assert store.list_active() == []
    assert len(store.list(include_disabled=True)) == 1
    audit = (tmp_path / "reasons.db.audit.jsonl").read_text(encoding="utf-8")
    assert "reason_knowledge.create" in audit
    assert "reason_knowledge.update" in audit
    assert "reason_knowledge.disable" in audit


def test_reason_knowledge_rejects_duplicate_update_and_normalizes_fields(tmp_path):
    store = ReasonKnowledgeStore(str(tmp_path / "reasons.db"))
    first = store.create("Restart nginx after timeout", "incident", "", "operator")
    second = store.create("Deploy application after approval", "deployment", "", "operator")

    try:
        store.update(second.id, reason_text=f"  {first.reason_text}  ", category=" INCIDENT ", actor="operator")
    except ValueError as exc:
        assert "duplicate" in str(exc)
    else:
        raise AssertionError("active duplicate update must be rejected")

    updated = store.update(second.id, reason_text="  Patch database after approved CR  ", category=" maintenance ", actor="operator")
    assert updated.reason_text == "Patch database after approved CR"
    assert updated.category == "maintenance"


def test_reason_knowledge_corrupt_store_fails_closed(tmp_path):
    path = tmp_path / "reasons.db"
    path.write_text("not-json", encoding="utf-8")
    store = ReasonKnowledgeStore(str(path))
    try:
        store.list()
    except RuntimeError as exc:
        assert "unavailable" in str(exc)
    else:
        raise AssertionError("corrupt store must fail closed")


def test_feedback_rejects_oversized_identifiers(tmp_path):
    store = ReasonKnowledgeStore(str(tmp_path / "reasons.db"))
    try:
        store.add_feedback(
            reason_text="Restart nginx because port 443 timed out",
            feedback="correct",
            actor="operator",
            reason_id="r" * 201,
        )
    except ValueError as exc:
        assert "reason_id" in str(exc)
    else:
        raise AssertionError("oversized reason_id must be rejected")


def test_feedback_history_rejects_malformed_entries(tmp_path):
    audit_path = tmp_path / "feedback.jsonl"
    audit_path.write_text(
        '{"event":"reason_feedback","id":"rf-1","reason_text":"missing fields"}\n',
        encoding="utf-8",
    )
    store = ReasonKnowledgeStore(str(tmp_path / "reasons.db"), str(audit_path))
    try:
        store.list_feedback()
    except RuntimeError as exc:
        assert "corrupted" in str(exc)
    else:
        raise AssertionError("malformed feedback history must fail closed")
