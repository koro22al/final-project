import asyncio
from datetime import date
import httpx
import pytest
from app.calendar_client import Calendar
from .acceptance.conftest import (
    admin,
    alice,
    bob,
    anon,
    resource,
    booking_payload,
    slot,
    idem,
)

pytestmark = pytest.mark.asyncio


async def test_private(alice, bob, booking_payload):
    created = await alice.post("/bookings", json=booking_payload, headers=idem())
    url = created.headers["location"].removeprefix("/api/v1")
    assert (await bob.get(url)).status_code == 403
    assert (await bob.post(url + "/confirm")).status_code == 403
    assert (
        await bob.get(
            "/bookings", params={"resource_id": booking_payload["resource_id"]}
        )
    ).json()["data"] == []


async def test_two_owners(alice, bob, booking_payload):
    a, b = await asyncio.gather(
        *(
            c.post("/bookings", json=booking_payload, headers=idem())
            for c in (alice, bob)
        )
    )
    try:
        assert sorted([a.status_code, b.status_code]) == [201, 409]
        assert (
            next(r for r in (a, b) if r.status_code == 409).json()["error"]["code"]
            == "SLOT_TAKEN"
        )
    finally:
        if b.status_code == 201:
            await bob.post(f"/bookings/{b.json()['id']}/cancel")


async def test_key_snapshot(alice, anon, booking_payload):
    key = idem()
    first = await alice.post("/bookings", headers=key, json=booking_payload)
    bid = first.json()["id"]
    await alice.post(f"/bookings/{bid}/cancel")
    # Use a second client so the cleanup hook does not treat the replay as a new booking.
    replay = await anon.post(
        "/bookings",
        headers={
            "Authorization": alice.headers["Authorization"],
            "X-Idempotency-Key": key["Idempotency-Key"],
        },
        json=booking_payload,
    )
    assert replay.status_code == 201 and replay.json() == first.json()
    assert (await alice.get(f"/bookings/{bid}")).json()["status"] == "cancelled"


async def test_simultaneous_retries(alice, booking_payload):
    key = idem()
    results = await asyncio.gather(
        *(alice.post("/bookings", headers=key, json=booking_payload) for _ in range(4))
    )
    assert all(r.status_code == 201 and r.json() == results[0].json() for r in results)


async def test_parallel_limit(alice, resource):
    results = await asyncio.gather(
        *(
            alice.post("/bookings", headers=idem(), json=slot(resource["id"], hour=h))
            for h in range(7, 13)
        )
    )
    assert sum(r.status_code == 201 for r in results) == 5
    assert [r.json()["error"]["code"] for r in results if r.status_code != 201] == [
        "BOOKING_LIMIT_REACHED"
    ]


async def test_midnight(alice, resource):
    for minutes, expected in [(61, 422), (60, 201)]:
        r = await alice.post(
            "/bookings",
            headers=idem(),
            json=slot(resource["id"], hour=23, minutes=minutes),
        )
        assert r.status_code == expected


async def test_calendar_cache():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, text="1")

    async with httpx.AsyncClient(
        base_url="http://stub", transport=httpx.MockTransport(handler)
    ) as client:
        cal = Calendar(client)
        assert (
            await asyncio.gather(*(cal.workday(date(2030, 1, 1)) for _ in range(3)))
            == [(False, False)] * 3
        )
        assert calls == ["/20300101"]


async def test_calendar_no_retry_on_4xx():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(404)

    async with httpx.AsyncClient(
        base_url="http://stub", transport=httpx.MockTransport(handler)
    ) as client:
        assert await Calendar(client).workday(date(2030, 1, 1)) == (True, True)
        assert len(calls) == 1
