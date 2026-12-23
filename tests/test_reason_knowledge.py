import json
import sqlite3
import threading
import time
from datetime import UTC

import pytest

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
    assert store.list_active()[0].created_at.tzinfo == UTC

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


# --- Baseline additions (màn "Dữ liệu lý do AI") -------------------------------------------


def _store(tmp_path, name="reasons.db"):
    return ReasonKnowledgeStore(str(tmp_path / name))


def test_page_sorts_by_last_change_and_counts_before_paging(tmp_path):
    store = _store(tmp_path)
    ids = []
    for i in range(5):
        ids.append(store.create(f"Restart service number {i} after timeout", "incident", "", "admin").id)
        time.sleep(0.002)
    store.update(ids[0], guidance="moved to the top", actor="admin")

    items, total = store.page(limit=2, offset=0)
    assert total == 5
    assert [item.id for item in items] == [ids[0], ids[4]]
    items, total = store.page(limit=2, offset=4)
    assert (total, [item.id for item in items]) == (5, [ids[1]])
    items, total = store.page(limit=2, offset=10)  # past the end: empty page, total kept
    assert (items, total) == ([], 5)


def test_search_ignores_case_in_vietnamese_and_looks_at_every_text_field(tmp_path):
    store = _store(tmp_path)
    store.create("Khởi động lại dịch vụ nginx", "Sự cố", "Nêu rõ mã CR", "admin")
    store.create("Deploy application after approval", "deployment", "", "admin")

    for needle in ("KHỞI ĐỘNG", "khởi   động", "sự cố", "mã cr", "NGINX"):
        items, total = store.page(search=needle)
        assert total == 1, needle
        assert items[0].reason_text == "Khởi động lại dịch vụ nginx"
    assert store.page(search="không có")[1] == 0


def test_category_filter_is_exact_after_trim_and_disabled_rows_are_opt_in(tmp_path):
    store = _store(tmp_path)
    kept = store.create("Restart nginx after timeout", "incident", "", "admin")
    gone = store.create("Restart redis after timeout", "incident", "", "admin")
    store.create("Deploy application after approval", "deployment", "", "admin")
    store.disable(gone.id, "admin")

    assert [i.id for i in store.page(category="  incident ")[0]] == [kept.id]
    assert store.page(category="incid")[1] == 0
    assert {i.id for i in store.page(category="incident", include_disabled=True)[0]} == {kept.id, gone.id}


@pytest.mark.parametrize(
    ("reason_text", "category", "guidance", "ok"),
    [
        ("123456789", "incident", "", False),            # 9 chars
        ("1234567890", "incident", "", True),            # 10 chars
        ("  12345   6789  ", "incident", "", True),      # collapses to "12345 6789" (10)
        ("    1234    ", "incident", "", False),         # only 4 after trim
        ("x" * 2000, "incident", "", True),
        ("x" * 2001, "incident", "", False),
        ("Restart nginx after timeout", "   ", "", False),
        ("Restart nginx after timeout", "c" * 100, "", True),
        ("Restart nginx after timeout", "c" * 101, "", False),
        ("Restart nginx after timeout", "incident", "g" * 2000, True),
        ("Restart nginx after timeout", "incident", "g" * 2001, False),
    ],
)
def test_create_validates_lengths_after_trimming(tmp_path, reason_text, category, guidance, ok):
    store = _store(tmp_path)
    if ok:
        assert store.create(reason_text, category, guidance, "admin").enabled
    else:
        with pytest.raises(ValueError):
            store.create(reason_text, category, guidance, "admin")
        assert store.page(include_disabled=True)[1] == 0


def test_duplicates_fold_case_and_spaces_and_a_disabled_row_frees_the_key(tmp_path):
    store = _store(tmp_path)
    first = store.create("Restart nginx after timeout", "incident", "", "admin")
    with pytest.raises(ValueError, match="duplicate"):
        store.create("  RESTART   nginx after TIMEOUT ", " Incident ", "other", "admin")
    store.disable(first.id, "admin")
    again = store.create("Restart nginx after timeout", "incident", "", "admin")
    assert again.id != first.id and again.enabled


def test_disable_is_idempotent_and_missing_ids_raise(tmp_path):
    store = _store(tmp_path)
    record = store.create("Restart nginx after timeout", "incident", "", "admin")
    first = store.disable(record.id, "admin")
    second = store.disable(record.id, "admin")
    assert first.enabled is False and second.enabled is False
    assert second.updated_at == first.updated_at
    audit = (tmp_path / "reasons.db.audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in audit].count("reason_knowledge.disable") == 1
    with pytest.raises(KeyError):
        store.disable("rk-doesnotexist", "admin")
    with pytest.raises(KeyError):
        store.update("rk-doesnotexist", guidance="x", actor="admin")


def test_audit_keeps_ids_and_actor_but_not_the_reason_text(tmp_path):
    store = _store(tmp_path)
    secret = "Restart nginx password=Hunter2-secret token=abc"
    record = store.create(secret, "incident", "guidance with token=abc", "sec.admin<script>")
    store.add_feedback(reason_text=secret, feedback="correct", actor="sec.admin", reason_id=record.id)
    text = (tmp_path / "reasons.db.audit.jsonl").read_text(encoding="utf-8")
    assert "Hunter2" not in text and "token=abc" not in text
    entries = [json.loads(line) for line in text.splitlines()]
    assert [e["event"] for e in entries] == ["reason_knowledge.create", "reason_knowledge.feedback"]
    assert entries[0]["record_id"] == record.id
    assert entries[0]["actor"] == "sec.adminscript"  # unsafe characters stripped
    assert all(e["outcome"] == "success" and e["ts"] for e in entries)


def test_reopening_an_existing_database_keeps_rows_and_feedback(tmp_path):
    store = _store(tmp_path)
    record = store.create("Restart nginx after timeout", "incident", "", "admin")
    store.add_feedback(reason_text="Restart nginx", feedback="correct", actor="op")
    reopened = _store(tmp_path)
    assert [i.id for i in reopened.list_active()] == [record.id]
    assert reopened.list_feedback()[1] == 1


def test_database_created_before_the_current_indexes_still_opens(tmp_path):
    path = tmp_path / "reasons.db"
    with sqlite3.connect(path) as db:  # the table without any index, as an older build left it
        db.execute(
            """CREATE TABLE security_reason_knowledge (id TEXT PRIMARY KEY, reason_text TEXT NOT NULL,
            category TEXT NOT NULL, guidance TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""
        )
        db.execute(
            "INSERT INTO security_reason_knowledge VALUES ('rk-old00001','Old reason text here','incident','',1,"
            "'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')"
        )
    store = ReasonKnowledgeStore(str(path))
    assert [i.id for i in store.list_active()] == ["rk-old00001"]
    assert store.list_feedback() == ([], 0)  # the feedback table was added


def test_legacy_json_list_is_migrated_and_backed_up(tmp_path):
    path = tmp_path / "reasons.db"
    path.write_text(json.dumps([{
        "id": "rk-legacy001", "reason_text": "Legacy restart reason", "category": "incident",
        "guidance": "", "enabled": False,
        "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-02T00:00:00+00:00",
    }]), encoding="utf-8")
    store = ReasonKnowledgeStore(str(path))
    assert store.list_active() == []
    assert [i.id for i in store.list(include_disabled=True)] == ["rk-legacy001"]
    assert (tmp_path / "reasons.db.legacy.json").exists()


def test_concurrent_writers_never_create_the_same_active_reason_twice(tmp_path):
    stores = [_store(tmp_path), _store(tmp_path)]  # two instances, like two worker processes
    outcomes: list[str] = []
    lock = threading.Lock()

    def write(i: int) -> None:
        store = stores[i % 2]
        try:
            store.create("Restart nginx after timeout", "incident", "", f"op{i}")
            result = "created"
        except ValueError:
            result = "duplicate"
        store.create(f"Distinct reason number {i:03d}", "incident", "", f"op{i}")
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("created") == 1
    assert stores[0].page(limit=100)[1] == 17
