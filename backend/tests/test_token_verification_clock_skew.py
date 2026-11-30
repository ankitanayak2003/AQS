"""
Unit tests for Firebase Token Verification, Clock Skew Tolerance, and Auth Header Handling.
"""

import pytest
from fastapi import HTTPException
from app.core.dependencies import get_current_user_context
from app.core.firebase import firebase_manager
from tests.mock_firestore import MockFirestoreClient


def sync_runner(coro):
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value


@pytest.fixture(autouse=True)
def mock_db_fixture(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def test_auth_header_case_insensitivity_and_whitespace(monkeypatch):
    monkeypatch.setattr(
        "app.core.dependencies.auth.verify_id_token",
        lambda token, *args, **kwargs: {"uid": "usr_test", "email": "test@sode-edu.in"},
    )
    from app.repositories import user_repository
    sync_runner(
        user_repository.create(
            "usr_test",
            {
                "id": "usr_test",
                "email": "test@sode-edu.in",
                "role": "DEAN",
                "is_active": True,
            },
        )
    )

    # 1. Standard Title Case
    ctx1 = sync_runner(get_current_user_context("Bearer valid-token"))
    assert ctx1.uid == "usr_test"

    # 2. Lowercase 'bearer'
    ctx2 = sync_runner(get_current_user_context("bearer valid-token"))
    assert ctx2.uid == "usr_test"

    # 3. Extra whitespace
    ctx3 = sync_runner(get_current_user_context("Bearer    valid-token"))
    assert ctx3.uid == "usr_test"


def test_clock_skew_argument_passed(monkeypatch):
    passed_kwargs = {}

    def spy_verify(token, **kwargs):
        passed_kwargs.update(kwargs)
        return {"uid": "usr_test_skew", "email": "skew@sode-edu.in"}

    monkeypatch.setattr("app.core.dependencies.auth.verify_id_token", spy_verify)
    from app.repositories import user_repository
    sync_runner(
        user_repository.create(
            "usr_test_skew",
            {
                "id": "usr_test_skew",
                "email": "skew@sode-edu.in",
                "role": "DEAN",
                "is_active": True,
            },
        )
    )

    ctx = sync_runner(get_current_user_context("Bearer valid-token"))
    assert ctx.uid == "usr_test_skew"
    assert passed_kwargs.get("clock_skew_seconds") == 15, "clock_skew_seconds must be passed as 15 to tolerate time jitter"


def test_missing_or_invalid_bearer_fails_closed():
    # 1. Missing header
    with pytest.raises(HTTPException) as exc1:
        sync_runner(get_current_user_context(None))
    assert exc1.value.status_code == 401
    assert "Expected 'Authorization: Bearer <token>'" in exc1.value.detail

    # 2. Basic auth instead of Bearer
    with pytest.raises(HTTPException) as exc2:
        sync_runner(get_current_user_context("Basic dXNlcjpwYXNz"))
    assert exc2.value.status_code == 401
    assert "Expected 'Authorization: Bearer <token>'" in exc2.value.detail
