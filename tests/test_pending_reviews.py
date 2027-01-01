from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from master import main


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "pending-reviews.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "pending-token")
    monkeypatch.setattr(main, "state", main.HubState())
    with TestClient(main.app, headers={"Authorization": "Bearer pending-token"}) as value:
        yield value


def test_pending_review_contains_review_packet(client: TestClient):
    pipeline_id = "pipeline-review-1"
    subtask_id = "subtask-review-1"
    pipeline = {
        "pipeline_id": pipeline_id,
        "requirement": "实现待审查队列接口",
        "status": "waiting_review",
        "created_at": 1,
        "subtasks": [{
            "subtask_id": subtask_id,
            "title": "增加审查 API",
            "description": "返回待审查任务与 Markdown 审查包",
            "acceptance": "GET 接口返回 count 和 reviews",
            "status": "reviewing",
            "coder_slot_id": "coder-1",
            "diff": "+ 新增 /api/reviews/pending",
            "test_output": "2 passed",
            "attempt": 1,
        }],
    }
    main.state.orchestrator.pipelines[pipeline_id] = pipeline

    response = client.get("/api/reviews/pending")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    review = payload["reviews"][0]
    assert review["id"] == f"{pipeline_id}:{subtask_id}"
    packet = review["review_packet"]
    assert "实现待审查队列接口" in packet
    assert "GET 接口返回 count 和 reviews" in packet
    assert "2 passed" in packet
    assert "+ 新增 /api/reviews/pending" in packet


def test_pending_reviews_empty_database(client: TestClient):
    response = client.get("/api/reviews/pending")
    assert response.status_code == 200
    assert response.json() == {"count": 0, "reviews": []}
