"""Admin rules from v1 PRD 2.3 and 2.4.6, found missing by the owner on his first real login (December 4, 2026).

- Admin accounts are not deactivated: they are changed to role 'user' first.
- The last active Admin is never changed to 'user', so the system keeps one account that can manage it.
- Admin MAY force any project state transition, but only to a state that exists.
"""
import pytest

from backend.tests.conftest import act_as, make_user


def _err(resp) -> str:
    d = resp.json()["detail"]
    return d["error_code"] if isinstance(d, dict) else d


@pytest.mark.asyncio
async def test_admin_accounts_and_the_last_admin_are_protected(client, db_session):
    # This module starts with an empty users table, so `admin` is the only active Admin.
    admin = await make_user(db_session)
    member = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(admin)

    # Deactivating an ordinary user still works (PATCH, as the PRD names it)
    resp = await client.patch(f"/api/users/{member.id}", json={"is_active": False})
    assert resp.status_code == 200 and resp.json()["is_active"] is False
    resp = await client.patch(f"/api/users/{member.id}", json={"is_active": True})
    assert resp.status_code == 200 and resp.json()["is_active"] is True

    # An Admin account cannot be deactivated, not even by itself, through either route
    resp = await client.patch(f"/api/users/{admin.id}", json={"is_active": False})
    assert resp.status_code == 400 and _err(resp) == "admin_not_deactivatable"
    resp = await client.delete(f"/api/users/{admin.id}")
    assert resp.status_code == 400

    # The only active Admin cannot be changed to user
    resp = await client.patch(f"/api/users/{admin.id}", json={"global_role": "user"})
    assert resp.status_code == 400 and _err(resp) == "last_admin"
    resp = await client.patch(f"/api/users/{admin.id}", json={"global_role": "superuser"})
    assert resp.status_code == 422 and _err(resp) == "invalid_role"

    # With a second Admin, the first can be changed to user, and then deactivated in the same request
    resp = await client.patch(f"/api/users/{member.id}", json={"global_role": "admin"})
    assert resp.status_code == 200 and resp.json()["global_role"] == "admin"
    resp = await client.patch(f"/api/users/{admin.id}", json={"global_role": "user", "is_active": False})
    assert resp.status_code == 200 and (resp.json()["global_role"], resp.json()["is_active"]) == ("user", False)


@pytest.mark.asyncio
async def test_admin_can_force_any_phase_but_only_a_real_one(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "Phases", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    assert (await client.get(f"/api/projects/{pid}")).json()["state"] == "draft"

    # Draft straight to Engineering, and back to Creative: an Admin may skip the role-gated steps
    for state in ("eng_active", "creative_active", "completed", "draft"):
        resp = await client.patch(f"/api/projects/{pid}", json={"state": state})
        assert resp.status_code == 200 and resp.json()["state"] == state

    resp = await client.patch(f"/api/projects/{pid}", json={"state": "anything"})
    assert resp.status_code == 422
    assert (await client.get(f"/api/projects/{pid}")).json()["state"] == "draft"
