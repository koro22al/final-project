from datetime import datetime, date
from typing import Literal, Annotated, Generic, TypeVar
from pydantic import (
    BaseModel,
    Field,
    AwareDatetime,
    StrictBool,
    StrictInt,
    StringConstraints,
)

Id = Annotated[int, Field(gt=0, le=2**63 - 1)]
State = Literal["pending", "confirmed", "cancelled"]


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class NewRoom(BaseModel):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"
        ),
    ]
    capacity: StrictInt = Field(ge=1, le=500)
    is_active: StrictBool = True


class Room(NewRoom):
    id: int
    created_at: datetime


class Slot(BaseModel):
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class NewBooking(Slot):
    resource_id: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)]
    comment: str | None = Field(default=None, max_length=500, pattern=r"^[^\x00]*$")


class Booking(NewBooking):
    id: int
    user_id: int
    status: State
    created_at: datetime
    calendar_data_stale: bool


class Availability(BaseModel):
    resource_id: int
    date: date
    slots: list[Slot]


class Pagination(BaseModel):
    total: int
    limit: int
    offset: int
    has_more: bool


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    data: list[T]
    pagination: Pagination


class JoinQueue(Slot):
    resource_id: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)]


class QueueEntry(JoinQueue):
    id: int
    user_id: int
    created_at: datetime
    status: Literal["waiting", "allocated", "withdrawn", "skipped", "expired"]
    booking_id: int | None
