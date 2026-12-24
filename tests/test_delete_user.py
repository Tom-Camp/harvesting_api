"""DELETE /api/v1/users/{user_id}"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, col, delete, func, select
from structlog.testing import capture_logs

from app.models.garden import Garden, GardenNote
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.password_reset import PasswordResetToken
from app.models.plant import CareInfo, Harvest, Note, Plant, UnitType
from app.models.site_invitation import SiteInvitation
from app.models.user import User
from app.services import garden_member as member_service


async def _count(session: AsyncSession, model: type[SQLModel]) -> int:
    count: int = (await session.execute(select(func.count()).select_from(model))).scalar_one()
    return count


async def _user_exists(session: AsyncSession, user: User) -> bool:
    result = await session.execute(select(User.id).where(User.id == user.id))
    return result.scalar_one_or_none() is not None


async def test_delete_bare_user(admin_client: AsyncClient, session: AsyncSession, pending_user: User):
    response = await admin_client.delete(f"/api/v1/users/{pending_user.id}")
    assert response.status_code == 204
    assert not await _user_exists(session, pending_user)


async def test_delete_user_with_dependent_rows(
    admin_client: AsyncClient,
    session: AsyncSession,
    admin_user: User,
    test_user: User,
    second_user: User,
    test_garden: Garden,
):
    now = datetime.now(UTC)
    session.add(GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER))
    session.add_all([PasswordResetToken(user_id=second_user.id), PasswordResetToken(user_id=test_user.id)])
    for inviter in (second_user, test_user):
        for accepted_at in (None, now):
            state = "accepted" if accepted_at else "pending"
            email = f"{state}-from-{inviter.first_name}@example.com".lower()
            expires_at = now + timedelta(days=1)
            session.add_all(
                [
                    GardenInvitation(
                        garden_id=test_garden.id,
                        invited_by_user_id=inviter.id,
                        invited_email=email,
                        expires_at=expires_at,
                        accepted_at=accepted_at,
                    ),
                    SiteInvitation(
                        invited_by_user_id=inviter.id,
                        invited_email=email,
                        expires_at=expires_at,
                        accepted_at=accepted_at,
                    ),
                ]
            )
    await session.commit()

    with capture_logs() as logs:
        response = await admin_client.delete(f"/api/v1/users/{second_user.id}")
    assert response.status_code == 204
    assert not await _user_exists(session, second_user)
    [entry] = [log for log in logs if log["event"] == "user_deleted"]
    assert (entry["user_id"], entry["deleted_by"]) == (str(second_user.id), str(admin_user.id))

    # Only the deleted user's rows are gone.
    for model in (GardenMember, PasswordResetToken):
        assert (await session.execute(select(model.user_id))).scalars().all() == [test_user.id]
    for invitation in (GardenInvitation, SiteInvitation):
        rows = await session.execute(select(invitation.invited_email, invitation.invited_by_user_id))
        assert {email: inviter_id for email, inviter_id in rows} == {
            "accepted-from-second@example.com": None,
            "accepted-from-test@example.com": test_user.id,
            "pending-from-test@example.com": test_user.id,
        }

    # The kept invitation can still be listed.
    listed = await admin_client.get("/api/v1/admin/invitations")
    assert listed.status_code == 200
    assert None in [invitation["invited_by_user_id"] for invitation in listed.json()]


async def test_delete_garden_owner_is_refused(
    admin_client: AsyncClient, session: AsyncSession, test_user: User, test_garden: Garden
):
    session.add(
        SiteInvitation(
            invited_by_user_id=test_user.id,
            invited_email="guest@example.com",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await session.commit()

    response = await admin_client.delete(f"/api/v1/users/{test_user.id}")
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "message": "User owns gardens",
        "gardens": [{"id": str(test_garden.id), "name": test_garden.name, "slug": test_garden.slug}],
    }
    assert await _user_exists(session, test_user)
    for model in (Garden, GardenMember, SiteInvitation):
        assert await _count(session, model) == 1


async def test_delete_garden_owner_with_cascade(
    admin_client: AsyncClient,
    session: AsyncSession,
    test_user: User,
    second_user: User,
    test_garden: Garden,
    test_plant: Plant,
):
    other_garden = Garden(user_id=second_user.id, name="Other", slug="other", location="Austin, TX")
    session.add(other_garden)
    session.add_all(
        [
            GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER),
            GardenNote(garden_id=test_garden.id, note="Garden note"),
            Note(plant_id=test_plant.id, note="Plant note"),
            Harvest(plant_id=test_plant.id, amount=1, unit=UnitType.ITEMS),
            GardenInvitation(
                garden_id=test_garden.id,
                invited_by_user_id=test_user.id,
                invited_email="guest@example.com",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            ),
        ]
    )
    await session.commit()

    response = await admin_client.delete(f"/api/v1/users/{test_user.id}", params={"cascade": "true"})
    assert response.status_code == 204
    assert not await _user_exists(session, test_user)
    assert await _user_exists(session, second_user)
    assert (await session.execute(select(Garden.id))).scalars().all() == [other_garden.id]
    for model in (GardenMember, GardenNote, Plant, Note, Harvest, GardenInvitation):
        assert await _count(session, model) == 0


async def test_delete_removes_pending_invitations_to_the_user(
    admin_client: AsyncClient,
    session: AsyncSession,
    admin_user: User,
    second_user: User,
    test_garden: Garden,
):
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=1)
    # The first differs in case only, as rows from before emails were lowercased could.
    for email, accepted_at in [
        (second_user.email.upper(), None),
        (second_user.email, now),
        ("someone-else@example.com", None),
    ]:
        for invitation in (
            SiteInvitation(invited_by_user_id=admin_user.id, invited_email=email, expires_at=expires_at),
            GardenInvitation(
                garden_id=test_garden.id,
                invited_by_user_id=test_garden.user_id,
                invited_email=email,
                expires_at=expires_at,
            ),
        ):
            invitation.accepted_at = accepted_at
            session.add(invitation)
    await session.commit()

    response = await admin_client.delete(f"/api/v1/users/{second_user.id}")
    assert response.status_code == 204
    for model in (SiteInvitation, GardenInvitation):
        emails = (await session.execute(select(model.invited_email))).scalars().all()
        assert sorted(emails) == [second_user.email, "someone-else@example.com"]


async def test_cascade_returns_409_if_a_garden_changes_during_the_deletion(
    admin_client: AsyncClient, session: AsyncSession, test_user: User, test_garden: Garden, test_plant: Plant
):
    session.add(Note(plant_id=test_plant.id, note="Plant note"))
    # Stands in for a garden member who adds a note at the same time.
    await session.execute(
        text(
            "CREATE TRIGGER add_note AFTER DELETE ON note BEGIN "
            "INSERT INTO note (id, plant_id, note, label, created_at, updated_at) "
            "VALUES (lower(hex(randomblob(16))), OLD.plant_id, OLD.note, OLD.label, OLD.created_at, OLD.updated_at); END"
        )
    )
    await session.commit()

    response = await admin_client.delete(f"/api/v1/users/{test_user.id}", params={"cascade": "true"})
    assert response.status_code == 409
    assert "try again" in response.json()["detail"]
    assert await _user_exists(session, test_user)
    for model in (Garden, GardenMember, Plant, Note):
        assert await _count(session, model) == 1


@pytest.mark.parametrize("target", ["user", "garden", "plant"])
async def test_plant_with_duplicate_care_info_can_be_deleted(
    admin_client: AsyncClient,
    session: AsyncSession,
    test_user: User,
    test_garden: Garden,
    test_plant: Plant,
    target: str,
):
    # Two care requests at once can each add a row.
    for _ in range(2):
        session.add(
            CareInfo(
                plant_id=test_plant.id,
                planting=None,
                care=None,
                harvesting=None,
                summary=None,
                latin_name=None,
            )
        )
    await session.commit()

    path = {
        "user": f"/api/v1/users/{test_user.id}?cascade=true",
        "garden": f"/api/v1/gardens/{test_garden.slug}",
        "plant": f"/api/v1/gardens/{test_garden.slug}/plants/{test_plant.id}",
    }[target]
    response = await admin_client.delete(path)
    assert response.status_code == 204
    for model in (Plant, CareInfo):
        assert await _count(session, model) == 0


async def test_deleted_user_cannot_accept_invitations(
    session: AsyncSession, second_user: User, test_garden: Garden
):
    """A request that loaded the user just before they were deleted."""
    invitation = await member_service.create_invitation(
        session, garden_id=test_garden.id, invited_by_user_id=test_garden.user_id, email=second_user.email
    )
    await session.execute(delete(User).where(col(User.id) == second_user.id))
    await session.commit()

    for accept in (
        member_service.accept_invitation(session, invitation, second_user),
        member_service.accept_pending_invitations(session, second_user),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await accept
        assert exc_info.value.status_code == 404
    assert await _count(session, GardenMember) == 1  # the owner


async def test_database_refuses_to_delete_a_garden_owner(
    session: AsyncSession, test_user: User, test_garden: Garden
):
    with pytest.raises(IntegrityError):
        await session.execute(delete(User).where(col(User.id) == test_user.id))


async def test_delete_user_requires_admin(client: AsyncClient, session: AsyncSession, second_user: User):
    response = await client.delete(f"/api/v1/users/{second_user.id}")
    assert response.status_code == 403
    assert await _user_exists(session, second_user)


async def test_admin_cannot_delete_themselves(
    admin_client: AsyncClient, session: AsyncSession, admin_user: User
):
    response = await admin_client.delete(f"/api/v1/users/{admin_user.id}")
    assert response.status_code == 400
    assert await _user_exists(session, admin_user)


async def test_delete_unknown_user(admin_client: AsyncClient):
    response = await admin_client.delete(f"/api/v1/users/{uuid.uuid4()}")
    assert response.status_code == 404
