from typing import Annotated
from uuid import UUID
from datetime import date
from fastapi import APIRouter, Depends, Header, Query, Response, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime
from app.services import core
from app.errors import Problem
from app.schemas import (
    Id,
    Login,
    Token,
    NewRoom,
    Room,
    NewBooking,
    Booking,
    JoinQueue,
    QueueEntry,
    State,
    Page,
    Availability,
)

router = APIRouter(prefix="/api/v1")


async def current(
    auth: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
):
    if not auth:
        raise Problem("UNAUTHORIZED", "Нужен Bearer-токен")
    return await core.identify(auth.credentials)


User = Annotated[object, Depends(current)]
Limit = Annotated[int, Query(ge=1)]
Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]


@router.get("/health")
async def health():
    return await core.health()


@router.post("/auth/token")
async def login(data: Login) -> Token:
    return await core.login(data)


@router.post("/resources", status_code=201)
async def create_room(user: User, data: NewRoom, response: Response) -> Room:
    room = await core.create_room(user, data)
    response.headers["Location"] = f"/api/v1/resources/{room.id}"
    return room


@router.get("/resources")
async def rooms(
    user: User,
    is_active: bool | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> Page[Room]:
    return await core.rooms(is_active, limit, offset)


@router.get("/resources/{resource_id}")
async def room(user: User, resource_id: Id) -> Room:
    return await core.room(resource_id)


@router.get("/resources/{resource_id}/availability")
async def availability(user: User, resource_id: Id, date: date) -> Availability:
    return await core.availability(resource_id, date)


@router.post("/waitlist", status_code=201)
async def join_queue(user: User, data: JoinQueue, response: Response) -> QueueEntry:
    entry = await core.join_queue(user.id, data)
    response.headers["Location"] = f"/api/v1/waitlist/{entry.id}"
    return entry


@router.get("/waitlist")
async def queue(user: User, limit: Limit = 20, offset: Offset = 0) -> Page[QueueEntry]:
    return await core.queue(user.id, limit, offset)


@router.get("/waitlist/{entry_id}")
async def queue_entry(user: User, entry_id: Id) -> QueueEntry:
    return await core.queue_entry(user.id, entry_id)


@router.post("/waitlist/{entry_id}/withdraw")
async def withdraw(user: User, entry_id: Id) -> QueueEntry:
    return await core.queue_entry(user.id, entry_id, withdraw=True)


@router.get("/bookings")
async def bookings(
    user: User,
    resource_id: Id | None = None,
    status: State | None = None,
    lower: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: AwareDatetime | None = None,
    sort: str = "starts_at",
    limit: Limit = 20,
    offset: Offset = 0,
) -> Page[Booking]:
    return await core.bookings(
        user.id, resource_id, status, lower, to, sort, limit, offset
    )


@router.post("/bookings", status_code=201)
async def create_booking(
    user: User,
    data: NewBooking,
    request: Request,
    response: Response,
    idempotency_key: Annotated[UUID | None, Header()] = None,
    x_idempotency_key: Annotated[UUID | None, Header()] = None,
) -> Booking:
    key = idempotency_key or x_idempotency_key
    if key is None or (x_idempotency_key and key != x_idempotency_key):
        raise Problem("INVALID_REQUEST", "Укажите один Idempotency-Key")
    booking = await core.create_booking(user.id, key, data, request.app.state.calendar)
    response.headers["Location"] = f"/api/v1/bookings/{booking.id}"
    return booking


@router.get("/bookings/{booking_id}")
async def booking(user: User, booking_id: Id) -> Booking:
    return await core.booking(user.id, booking_id)


@router.post("/bookings/{booking_id}/confirm")
async def confirm(user: User, booking_id: Id) -> Booking:
    return await core.booking(user.id, booking_id, "confirmed")


@router.post("/bookings/{booking_id}/cancel")
async def cancel(user: User, booking_id: Id) -> Booking:
    return await core.booking(user.id, booking_id, "cancelled")
