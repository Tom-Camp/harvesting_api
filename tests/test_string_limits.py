"""User-supplied strings are bounded: oversize or blank values get a 422 and never reach a service."""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.models.garden import Garden
from app.models.plant import Plant

GARDEN = {"name": "Veggie Patch", "location": "Portland, OR"}
PLANT = {"plant_type": "vegetable", "species": "pepper"}
FEEDBACK = {"type": "bug", "title": "Broken", "description": "It broke"}
REGISTER = {"email": "new@example.com", "password": "correct-horse-battery-staple", "username": "newuser"}


def _assert_rejected(response, field: str) -> None:
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [["body", field]]


@pytest.mark.parametrize(("field", "limit"), [("name", 100), ("location", 200), ("description", 5000)])
async def test_garden_limits(client: AsyncClient, test_garden: Garden, field: str, limit: int):
    url = f"/api/v1/gardens/{test_garden.slug}"
    _assert_rejected(await client.post("/api/v1/gardens", json=GARDEN | {field: "x" * (limit + 1)}), field)
    _assert_rejected(await client.patch(url, json={field: "x" * (limit + 1)}), field)

    response = await client.post("/api/v1/gardens", json=GARDEN | {field: "x" * limit})
    assert response.status_code == 201
    assert response.json()[field] == "x" * limit


@pytest.mark.parametrize("field", ["name", "location"])
@pytest.mark.parametrize("value", ["", "   "])
async def test_garden_blank_rejected(client: AsyncClient, test_garden: Garden, field: str, value: str):
    _assert_rejected(await client.post("/api/v1/gardens", json=GARDEN | {field: value}), field)
    _assert_rejected(await client.patch(f"/api/v1/gardens/{test_garden.slug}", json={field: value}), field)


async def test_garden_description_can_be_cleared(client: AsyncClient, test_garden: Garden):
    response = await client.patch(f"/api/v1/gardens/{test_garden.slug}", json={"description": ""})
    assert response.status_code == 200
    assert response.json()["description"] == ""


@pytest.mark.parametrize("field", ["species", "variety", "plot"])
async def test_plant_create_limits(client: AsyncClient, test_garden: Garden, field: str):
    url = f"/api/v1/gardens/{test_garden.slug}/plants"
    with patch("app.api.v1.plants._populate_latin_name", new=AsyncMock()) as ai_call:
        _assert_rejected(await client.post(url, json=PLANT | {field: "x" * 101}), field)
        ai_call.assert_not_called()
        assert (await client.post(url, json=PLANT | {field: "x" * 100})).status_code == 201


@pytest.mark.parametrize("field", ["variety", "plot"])
async def test_plant_update_limits(client: AsyncClient, test_garden: Garden, test_plant: Plant, field: str):
    url = f"/api/v1/gardens/{test_garden.slug}/plants/{test_plant.id}"
    _assert_rejected(await client.patch(url, json={field: "x" * 101}), field)


async def test_plant_blank_species_rejected(client: AsyncClient, test_garden: Garden):
    url = f"/api/v1/gardens/{test_garden.slug}/plants"
    _assert_rejected(await client.post(url, json=PLANT | {"species": " "}), "species")


@pytest.mark.parametrize("on_plant", [True, False], ids=["plant", "garden"])
async def test_note_limits(client: AsyncClient, test_garden: Garden, test_plant: Plant, on_plant: bool):
    parent = f"/api/v1/gardens/{test_garden.slug}" + (f"/plants/{test_plant.id}" if on_plant else "")
    created = await client.post(f"{parent}/notes", json={"note": "x" * 5000})
    assert created.status_code == 201
    for value in ("x" * 5001, "", "  "):
        _assert_rejected(await client.post(f"{parent}/notes", json={"note": value}), "note")
        _assert_rejected(
            await client.patch(f"{parent}/notes/{created.json()['id']}", json={"note": value}), "note"
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [("title", "x" * 101), ("title", " "), ("description", "x" * 5001), ("description", "")],
)
async def test_feedback_limits(client: AsyncClient, field: str, value: str):
    with patch("app.api.v1.feedback.feedback_service.create_github_issue", new=AsyncMock()) as issue:
        _assert_rejected(await client.post("/api/v1/feedback", json=FEEDBACK | {field: value}), field)
    issue.assert_not_called()


@pytest.mark.parametrize("field", ["first_name", "last_name"])
async def test_user_update_name_limits(client: AsyncClient, field: str):
    _assert_rejected(await client.patch("/api/v1/users/me", json={field: "x" * 101}), field)
    assert (await client.patch("/api/v1/users/me", json={field: "x" * 100})).status_code == 200


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com/me.png",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "not a url",
        "https://example.com/" + "x" * 2048,
    ],
)
async def test_user_update_picture_rejected(client: AsyncClient, value: str):
    _assert_rejected(await client.patch("/api/v1/users/me", json={"picture": value}), "picture")


async def test_user_update_picture_https(client: AsyncClient):
    url = "https://example.com/me.png"
    response = await client.patch("/api/v1/users/me", json={"picture": url})
    assert response.status_code == 200
    assert response.json()["picture"] == url


@pytest.mark.parametrize(
    ("field", "value"),
    [("first_name", "x" * 101), ("last_name", "x" * 101), ("invitation_token", "x" * 256)],
)
async def test_register_limits(unauthed_client: AsyncClient, field: str, value: str):
    _assert_rejected(
        await unauthed_client.post("/api/v1/auth/register", json=REGISTER | {field: value}), field
    )


# The second is 40 characters but 80 bytes; bcrypt's limit is 72 bytes.
@pytest.mark.parametrize("password", ["x" * 73, "é" * 40], ids=["characters", "bytes"])
async def test_password_limits(unauthed_client: AsyncClient, test_user, password: str):
    for path, body in [
        ("register", REGISTER),
        ("login", {"email": test_user.email}),
        ("reset-password", {"token": "t"}),
    ]:
        response = await unauthed_client.post(f"/api/v1/auth/{path}", json=body | {"password": password})
        _assert_rejected(response, "password")


async def test_reset_token_limit(unauthed_client: AsyncClient):
    body = {"token": "x" * 256, "password": REGISTER["password"]}
    _assert_rejected(await unauthed_client.post("/api/v1/auth/reset-password", json=body), "token")
