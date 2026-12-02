import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.models.garden import Garden


def _instant(value: str) -> datetime:
    """Parse a response timestamp as an aware datetime for instant comparison.

    Postgres returns an offset; the SQLite test DB drops it, but values are normalized
    to UTC before storage, so a naive value here is UTC.
    """
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


async def test_add_garden_note(client: AsyncClient, test_garden: Garden):
    response = await client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "Planted the spring beds"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["note"] == "Planted the spring beds"
    assert data["label"] == "note"


async def test_add_garden_note_with_label(client: AsyncClient, test_garden: Garden):
    response = await client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "Spotted aphids in the beds", "label": "pest"},
    )
    assert response.status_code == 201
    assert response.json()["label"] == "pest"


async def test_add_garden_note_garden_not_found(client: AsyncClient):
    response = await client.post(
        "/api/v1/gardens/does-not-exist/notes",
        json={"note": "Should fail"},
    )
    assert response.status_code == 404


async def test_list_garden_notes(client: AsyncClient, test_garden: Garden):
    await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "First note"})
    await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Second note"})

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes")
    assert response.status_code == 200
    notes = response.json()
    assert len(notes) == 2
    assert {n["note"] for n in notes} == {"First note", "Second note"}


async def test_get_garden_note(client: AsyncClient, test_garden: Garden):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Original note"})
    note_id = create.json()["id"]

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert response.status_code == 200
    assert response.json()["note"] == "Original note"


async def test_get_garden_note_not_found(client: AsyncClient, test_garden: Garden):
    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{uuid.uuid4()}")
    assert response.status_code == 404


async def test_update_garden_note(client: AsyncClient, test_garden: Garden):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Original note"})
    note_id = create.json()["id"]

    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}",
        json={"note": "Updated note", "label": "milestone"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["note"] == "Updated note"
    assert data["label"] == "milestone"


async def test_update_garden_note_created_at(client: AsyncClient, test_garden: Garden):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Backdated note"})
    note_id = create.json()["id"]

    new_created_at = datetime(2020, 1, 15, 12, 0, tzinfo=UTC)
    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}",
        json={"created_at": new_created_at.isoformat()},
    )
    assert response.status_code == 200
    assert _instant(response.json()["created_at"]) == new_created_at

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert _instant(response.json()["created_at"]) == new_created_at


async def test_update_garden_note_created_at_non_utc_offset(client: AsyncClient, test_garden: Garden):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Offset note"})
    note_id = create.json()["id"]

    new_created_at = datetime(2020, 1, 15, 12, 0, tzinfo=timezone(timedelta(hours=5)))
    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}",
        json={"created_at": new_created_at.isoformat()},
    )
    assert response.status_code == 200
    assert _instant(response.json()["created_at"]) == new_created_at

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert _instant(response.json()["created_at"]) == new_created_at


@pytest.mark.parametrize("field", ["created_at", "note", "label"])
async def test_update_garden_note_null_field_rejected(client: AsyncClient, test_garden: Garden, field: str):
    create = await client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Keep me", "label": "pest"}
    )
    original = create.json()

    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{original['id']}",
        json={field: None},
    )
    assert response.status_code == 422

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{original['id']}")
    assert response.json() == original


@pytest.mark.parametrize(
    "created_at",
    [
        (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "2020-01-15T12:00:00",
    ],
    ids=["future", "naive"],
)
async def test_update_garden_note_invalid_created_at(
    client: AsyncClient, test_garden: Garden, created_at: str
):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Keep me"})
    original = create.json()

    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{original['id']}",
        json={"created_at": created_at},
    )
    assert response.status_code == 422

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{original['id']}")
    assert response.json() == original


async def test_update_garden_note_omitted_fields_unchanged(client: AsyncClient, test_garden: Garden):
    create = await client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Original", "label": "pest"}
    )
    original = create.json()

    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{original['id']}",
        json={"note": "Changed"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["note"] == "Changed"
    assert data["label"] == original["label"]
    assert data["created_at"] == original["created_at"]


async def test_update_garden_note_not_found(client: AsyncClient, test_garden: Garden):
    response = await client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{uuid.uuid4()}",
        json={"note": "Does not exist"},
    )
    assert response.status_code == 404


async def test_delete_garden_note(client: AsyncClient, test_garden: Garden):
    create = await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "To be deleted"})
    note_id = create.json()["id"]

    response = await client.delete(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert response.status_code == 204

    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert response.status_code == 404


async def test_delete_garden_note_not_found(client: AsyncClient, test_garden: Garden):
    response = await client.delete(f"/api/v1/gardens/{test_garden.slug}/notes/{uuid.uuid4()}")
    assert response.status_code == 404


async def test_note_appears_on_garden(client: AsyncClient, test_garden: Garden):
    await client.post(f"/api/v1/gardens/{test_garden.slug}/notes", json={"note": "Visible on garden"})
    response = await client.get(f"/api/v1/gardens/{test_garden.slug}")
    assert response.status_code == 200
    notes = response.json()["notes"]
    assert any(n["note"] == "Visible on garden" for n in notes)


async def test_member_can_add_garden_note(member_client: AsyncClient, test_garden: Garden):
    response = await member_client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "Added by member"},
    )
    assert response.status_code == 201
    assert response.json()["note"] == "Added by member"


async def test_member_can_update_garden_note(member_client: AsyncClient, test_garden: Garden):
    create = await member_client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "Original"},
    )
    note_id = create.json()["id"]

    response = await member_client.patch(
        f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}",
        json={"note": "Updated by member"},
    )
    assert response.status_code == 200
    assert response.json()["note"] == "Updated by member"


async def test_member_can_delete_garden_note(member_client: AsyncClient, test_garden: Garden):
    create = await member_client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "To be deleted by member"},
    )
    note_id = create.json()["id"]

    response = await member_client.delete(f"/api/v1/gardens/{test_garden.slug}/notes/{note_id}")
    assert response.status_code == 204


async def test_non_member_cannot_add_garden_note(second_client: AsyncClient, test_garden: Garden):
    response = await second_client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "Sneaky note"},
    )
    assert response.status_code == 403


async def test_unauthenticated_cannot_add_garden_note(unauthed_client: AsyncClient, test_garden: Garden):
    response = await unauthed_client.post(
        f"/api/v1/gardens/{test_garden.slug}/notes",
        json={"note": "No auth"},
    )
    assert response.status_code == 401
