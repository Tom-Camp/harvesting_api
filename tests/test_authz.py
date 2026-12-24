"""Authorization of every route, using real JWTs and no overridden auth dependencies.

ROUTES says who may call each route; RBAC.md is the readable version. A new route fails
test_every_route_has_an_authz_entry until it is added here.
"""

import base64
import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import combinations
from string import Formatter
from typing import Any
from unittest.mock import AsyncMock

import jwt
import pytest
import pytest_asyncio
from fastapi.routing import iter_route_contexts
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.garden_advisor import PlantCareOutput
from app.auth.tokens import AUDIENCE, ISSUER, create_access_token
from app.main import app
from app.models.garden import Garden, GardenNote
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.plant import Harvest, Note, Plant, PlantType, UnitType
from app.models.user import User, UserRole, UserStatus
from app.utils.config import settings

ClientFactory = Callable[[User], AsyncClient]


class Persona(StrEnum):
    ANON = "anon"
    PENDING = "pending"
    SUSPENDED = "suspended"
    NON_MEMBER = "non_member"
    MEMBER = "member"
    OWNER = "owner"
    ADMIN = "admin"


# (status, detail) of each refusal. The detail shows which check refused the request.
NO_TOKEN = (401, "Not authenticated")
PENDING = (403, "Account pending approval")
SUSPENDED = (403, "Account suspended")
NOT_MEMBER = (403, "Not a member of this garden")
NOT_OWNER = (403, "Owner access required")
NOT_ADMIN = (403, "Admin access required")

Refusals = dict[Persona, tuple[int, str]]

# Who each kind of route refuses. Everyone else is allowed.
PUBLIC: Refusals = {}
SIGNED_IN: Refusals = {Persona.ANON: NO_TOKEN}
ACTIVE: Refusals = SIGNED_IN | {Persona.PENDING: PENDING, Persona.SUSPENDED: SUSPENDED}
GARDEN_MEMBER: Refusals = ACTIVE | {Persona.NON_MEMBER: NOT_MEMBER}
GARDEN_OWNER: Refusals = GARDEN_MEMBER | {Persona.MEMBER: NOT_OWNER}
ADMIN: Refusals = ACTIVE | dict.fromkeys((Persona.NON_MEMBER, Persona.MEMBER, Persona.OWNER), NOT_ADMIN)


@dataclass(frozen=True)
class Route:
    refuses: Refusals
    status: int  # when allowed
    body: dict[str, Any] | None = None
    # Path parameter -> key in GardenData.ids, where it isn't the parameter's own name.
    ids: dict[str, str] = field(default_factory=dict)


_NOTE = {"note": "Watered"}
_GARDEN_NOTE = {"note_id": "garden_note_id"}
_GARDEN = "/api/v1/gardens/{slug}"
_PLANT = f"{_GARDEN}/plants/{{plant_id}}"

ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/"): Route(PUBLIC, 404),  # redirects to the API docs where they are enabled
    # Sent without a body: a 422 shows that the request got past any auth check, which would run first.
    ("POST", "/api/v1/auth/register"): Route(PUBLIC, 422),
    ("POST", "/api/v1/auth/login"): Route(PUBLIC, 422),
    ("POST", "/api/v1/auth/forgot-password"): Route(PUBLIC, 422),
    ("POST", "/api/v1/auth/reset-password"): Route(PUBLIC, 422),
    # Pending and suspended users may read their own account, and so its status.
    ("GET", "/api/v1/users/me"): Route(SIGNED_IN, 200),
    ("PATCH", "/api/v1/users/me"): Route(ACTIVE, 200, {"first_name": "New"}),
    ("GET", "/api/v1/users"): Route(ADMIN, 200),
    ("GET", "/api/v1/users/{user_id}"): Route(ADMIN, 200),
    ("DELETE", "/api/v1/users/{user_id}"): Route(ADMIN, 204, ids={"user_id": "unattached_user_id"}),
    ("POST", "/api/v1/gardens"): Route(ACTIVE, 201, {"name": "New", "location": "Austin, TX"}),
    ("GET", "/api/v1/gardens"): Route(ACTIVE, 200),
    ("GET", _GARDEN): Route(GARDEN_MEMBER, 200),
    ("PATCH", _GARDEN): Route(GARDEN_OWNER, 200, {"name": "New"}),
    ("DELETE", _GARDEN): Route(GARDEN_OWNER, 204),
    ("GET", f"{_GARDEN}/notes"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_GARDEN}/notes"): Route(GARDEN_MEMBER, 201, _NOTE),
    ("GET", f"{_GARDEN}/notes/{{note_id}}"): Route(GARDEN_MEMBER, 200, ids=_GARDEN_NOTE),
    ("PATCH", f"{_GARDEN}/notes/{{note_id}}"): Route(GARDEN_MEMBER, 200, _NOTE, _GARDEN_NOTE),
    ("DELETE", f"{_GARDEN}/notes/{{note_id}}"): Route(GARDEN_MEMBER, 204, ids=_GARDEN_NOTE),
    ("GET", f"{_GARDEN}/plants"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_GARDEN}/plants"): Route(GARDEN_MEMBER, 201, {"plant_type": "herb", "species": "basil"}),
    ("GET", _PLANT): Route(GARDEN_MEMBER, 200),
    ("PATCH", _PLANT): Route(GARDEN_MEMBER, 200, {"plot": "Bed 2"}),
    ("DELETE", _PLANT): Route(GARDEN_OWNER, 204),
    ("POST", f"{_PLANT}/archive"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_PLANT}/unarchive"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_PLANT}/care"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_PLANT}/notes"): Route(GARDEN_MEMBER, 201, _NOTE),
    ("PATCH", f"{_PLANT}/notes/{{note_id}}"): Route(GARDEN_MEMBER, 200, _NOTE),
    ("DELETE", f"{_PLANT}/notes/{{note_id}}"): Route(GARDEN_MEMBER, 204),
    ("POST", f"{_PLANT}/harvests"): Route(GARDEN_MEMBER, 201, {"amount": 2, "unit": "items"}),
    ("PATCH", f"{_PLANT}/harvests/{{harvest_id}}"): Route(GARDEN_MEMBER, 200, {"amount": 3}),
    ("DELETE", f"{_PLANT}/harvests/{{harvest_id}}"): Route(GARDEN_MEMBER, 204),
    ("GET", f"{_GARDEN}/members"): Route(GARDEN_MEMBER, 200),
    ("POST", f"{_GARDEN}/members/invite"): Route(GARDEN_OWNER, 201, {"email": "invitee@example.com"}),
    ("DELETE", f"{_GARDEN}/members/{{user_id}}"): Route(GARDEN_OWNER, 204),
    ("POST", "/api/v1/invitations/{token}/accept"): Route(ACTIVE, 201),
    ("GET", "/api/v1/admin/gardens"): Route(ADMIN, 200),
    ("GET", "/api/v1/admin/users"): Route(ADMIN, 200),
    ("PATCH", "/api/v1/admin/users/{user_id}/approve"): Route(ADMIN, 200),
    ("PATCH", "/api/v1/admin/users/{user_id}/suspend"): Route(ADMIN, 200),
    ("PATCH", "/api/v1/admin/users/{user_id}/role"): Route(ADMIN, 200, {"role": "admin"}),
    ("GET", "/api/v1/admin/invitations"): Route(ADMIN, 200),
    ("POST", "/api/v1/admin/invitations"): Route(ADMIN, 201, {"email": "invitee@example.com"}),
    ("POST", "/api/v1/feedback"): Route(
        ACTIVE, 201, {"type": "bug", "title": "Broken", "description": "It broke"}
    ),
}


@dataclass
class GardenData:
    """A garden with one of everything in it."""

    slug: str
    ids: dict[str, str]


@dataclass
class World:
    users: dict[Persona, User]
    garden: GardenData  # OWNER and MEMBER belong to this one
    other_garden: GardenData  # none of the personas belong to this one


async def _add_garden(session: AsyncSession, name: str, owner: User, member: User) -> GardenData:
    garden = Garden(user_id=owner.id, name=name, slug=name, location="Austin, TX")
    plant = Plant(garden_id=garden.id, plant_type=PlantType.VEGETABLE, species="tomato")
    note = Note(plant_id=plant.id, note="Plant note")
    harvest = Harvest(plant_id=plant.id, amount=1, unit=UnitType.ITEMS)
    garden_note = GardenNote(garden_id=garden.id, note="Garden note")
    # Admin routes that take a user use the extra member too, except for deletion: see #157.
    extra_member = User(email=f"extra-{name}@example.com", status=UserStatus.ACTIVE)
    unattached = User(email=f"unattached-{name}@example.com", status=UserStatus.ACTIVE)
    session.add_all([garden, plant, note, harvest, garden_note, extra_member, unattached])
    for user, role in [
        (owner, GardenMemberRole.OWNER),
        (member, GardenMemberRole.MEMBER),
        (extra_member, GardenMemberRole.MEMBER),
    ]:
        session.add(GardenMember(garden_id=garden.id, user_id=user.id, role=role))
    ids = {
        "plant_id": plant.id,
        "note_id": note.id,
        "harvest_id": harvest.id,
        "garden_note_id": garden_note.id,
        "user_id": extra_member.id,
        "unattached_user_id": unattached.id,
    }
    return GardenData(slug=name, ids={key: str(value) for key, value in ids.items()})


@pytest_asyncio.fixture
async def world(session: AsyncSession) -> World:
    users: dict[Persona, User] = {
        persona: User(email=f"{persona}@example.com", status=UserStatus.ACTIVE)
        for persona in Persona
        if persona is not Persona.ANON
    }
    users[Persona.PENDING].status = UserStatus.PENDING
    users[Persona.SUSPENDED].status = UserStatus.SUSPENDED
    users[Persona.ADMIN].role = UserRole.ADMIN
    others = [User(email=f"other-{n}@example.com", status=UserStatus.ACTIVE) for n in range(2)]
    session.add_all([*users.values(), *others])

    garden = await _add_garden(session, "garden", users[Persona.OWNER], users[Persona.MEMBER])
    other_garden = await _add_garden(session, "other-garden", others[0], others[1])
    inviting_garden = Garden(user_id=others[0].id, name="Inviting", slug="inviting", location="Austin, TX")
    session.add(inviting_garden)
    for persona, user in users.items():
        session.add(
            GardenInvitation(
                garden_id=inviting_garden.id,
                invited_by_user_id=others[0].id,
                invited_email=user.email,
                token=f"invitation-{persona}",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
    await session.commit()
    return World(users=users, garden=garden, other_garden=other_garden)


@pytest.fixture(autouse=True)
def _no_outside_services(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.v1.plants._populate_latin_name", AsyncMock())
    monkeypatch.setattr("app.api.v1.plants.get_plant_tips", AsyncMock(return_value=PlantCareOutput()))
    monkeypatch.setattr("app.api.v1.members.send_invitation_email", AsyncMock())
    monkeypatch.setattr("app.api.v1.admin.send_site_invitation_email", AsyncMock())
    monkeypatch.setattr(
        "app.api.v1.feedback.feedback_service.create_github_issue",
        AsyncMock(return_value="https://example.com/issues/1"),
    )


def _path_params(path: str) -> list[str]:
    return [name for _, name, _, _ in Formatter().parse(path) if name]


def _registered_routes() -> Iterator[tuple[str, str]]:
    docs = {app.openapi_url, app.docs_url, app.swagger_ui_oauth2_redirect_url, app.redoc_url}
    for route in iter_route_contexts(app.routes):
        if route.path in docs:
            continue
        # Anything without methods, such as a websocket or a mounted app, is reported rather than skipped.
        for method in (route.methods or {type(route.original_route).__name__}) - {"HEAD"}:
            yield method, str(route.path)


def test_every_route_has_an_authz_entry():
    registered = list(_registered_routes())
    assert len(registered) == len(set(registered)), "two routes share a method and path"
    missing = set(registered) - ROUTES.keys()
    assert not missing, f"add these routes to ROUTES, and to RBAC.md: {sorted(missing)}"
    stale = ROUTES.keys() - set(registered)
    assert not stale, f"remove these routes from ROUTES: {sorted(stale)}"


@pytest.mark.parametrize("persona", list(Persona))
@pytest.mark.parametrize(("method", "path"), list(ROUTES))
async def test_authz_matrix(
    method: str,
    path: str,
    persona: Persona,
    world: World,
    authed_client: ClientFactory,
    unauthed_client: AsyncClient,
):
    route = ROUTES[method, path]
    ids = world.garden.ids
    params = {name: ids.get(route.ids.get(name, name)) for name in _path_params(path)}
    params |= {"slug": world.garden.slug, "token": f"invitation-{persona}"}
    client = unauthed_client if persona is Persona.ANON else authed_client(world.users[persona])

    response = await client.request(method, path.format(**params), json=route.body)

    if persona in route.refuses:
        assert (response.status_code, response.json().get("detail")) == route.refuses[persona]
    else:
        assert response.status_code == route.status, response.text


def _foreign_id_cases() -> Iterator[Any]:
    """Each garden route that takes IDs, with every combination of them pointing into the other garden.

    One foreign ID alone isn't enough: with a foreign plant and an own note, the note check would hide a missing
    plant check.
    """
    for (method, path), route in ROUTES.items():
        params = _path_params(path)
        if "slug" not in params:
            continue
        params.remove("slug")
        for size in range(1, len(params) + 1):
            for foreign in combinations(params, size):
                yield pytest.param(method, path, route, foreign, id=f"{method} {path} {'+'.join(foreign)}")


@pytest.mark.parametrize(("method", "path", "route", "foreign"), list(_foreign_id_cases()))
async def test_ids_from_another_garden_are_not_found(
    method: str,
    path: str,
    route: Route,
    foreign: tuple[str, ...],
    world: World,
    authed_client: ClientFactory,
):
    params = {"slug": world.garden.slug}
    for name in _path_params(path):
        if name != "slug":
            source = world.other_garden if name in foreign else world.garden
            params[name] = source.ids[route.ids.get(name, name)]

    client = authed_client(world.users[Persona.OWNER])
    response = await client.request(method, path.format(**params), json=route.body)

    assert response.status_code == 404, response.text


async def test_garden_list_only_has_own_gardens(world: World, authed_client: ClientFactory):
    for persona, expected in [(Persona.NON_MEMBER, []), (Persona.MEMBER, ["garden"])]:
        response = await authed_client(world.users[persona]).get("/api/v1/gardens")
        assert [garden["slug"] for garden in response.json()] == expected


async def test_invitation_for_someone_else_is_refused(world: World, authed_client: ClientFactory):
    response = await authed_client(world.users[Persona.NON_MEMBER]).post(
        f"/api/v1/invitations/invitation-{Persona.MEMBER}/accept"
    )
    assert response.status_code == 403


# --- Tokens ---

_SECRET = settings.jwt_secret


def _token(user: User, secret: str = _SECRET, algorithm: str = "HS256", **overrides: Any) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "token_version": user.token_version,
    } | overrides
    return jwt.encode(payload, secret, algorithm=algorithm)


def _with_another_subject(user: User) -> str:
    """A genuine token for someone else, with its subject changed to the user but its signature kept."""
    header, payload, signature = create_access_token(uuid.uuid4(), user.token_version).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["sub"] = str(user.id)
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{forged}.{signature}"


BAD_TOKENS: dict[str, Callable[[User], str]] = {
    "garbage": lambda user: "not.a.token",
    "wrong_secret": lambda user: _token(user, secret="wrong-secret-that-is-long-enough-for-hs256"),
    "alg_none": lambda user: _token(user, secret="", algorithm="none"),
    "other_algorithm": lambda user: _token(user, algorithm="HS512"),
    "changed_subject": _with_another_subject,
    "expired": lambda user: _token(user, exp=datetime.now(UTC) - timedelta(seconds=1)),
    "wrong_issuer": lambda user: _token(user, iss="someone-else"),
    "wrong_audience": lambda user: _token(user, aud="someone-else"),
    "old_token_version": lambda user: _token(user, token_version=user.token_version - 1),
}

# One route for each of the dependencies that can be the first to see the token.
TOKEN_PATHS = ["/api/v1/users/me", "/api/v1/gardens", "/api/v1/gardens/garden", "/api/v1/admin/users"]


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")  # the HS512 token's key
@pytest.mark.parametrize("path", TOKEN_PATHS)
@pytest.mark.parametrize("make_token", BAD_TOKENS.values(), ids=BAD_TOKENS.keys())
async def test_bad_token_is_rejected(
    make_token: Callable[[User], str], path: str, world: World, unauthed_client: AsyncClient
):
    # An admin, so that a token that was wrongly accepted would get a 200 from every path.
    token = make_token(world.users[Persona.ADMIN])
    response = await unauthed_client.get(path, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired token"
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("path", TOKEN_PATHS)
async def test_handmade_token_is_accepted(path: str, world: World, unauthed_client: AsyncClient):
    """Shows that the tokens above are rejected for their one flaw, not for how _token builds them."""
    token = _token(world.users[Persona.ADMIN])
    response = await unauthed_client.get(path, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


@pytest.mark.parametrize("path", TOKEN_PATHS)
async def test_deleted_users_token_is_rejected(
    path: str, admin_user: User, session: AsyncSession, authed_client: ClientFactory
):
    client = authed_client(admin_user)
    await session.delete(await session.get_one(User, admin_user.id))
    await session.commit()
    response = await client.get(path)
    assert (response.status_code, response.json()["detail"]) == (401, "User not found")


async def test_suspending_a_user_ends_their_session(world: World, authed_client: ClientFactory):
    member = world.users[Persona.MEMBER]
    client = authed_client(member)
    assert (await client.get("/api/v1/gardens/garden")).status_code == 200

    admin = authed_client(world.users[Persona.ADMIN])
    assert (await admin.patch(f"/api/v1/admin/users/{member.id}/suspend")).status_code == 200

    assert (await client.get("/api/v1/gardens/garden")).status_code == 401
