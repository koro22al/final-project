import asyncio, hashlib, secrets, logging
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone, UTC, date
from sqlalchemy.exc import IntegrityError
from app.repositories.store import engine, Store
from app.errors import Problem
from app.schemas import Booking, NewBooking
from app.config import settings

MSK = timezone(timedelta(hours=3))


@asynccontextmanager
async def transaction():
    async with engine.begin() as conn:
        yield Store(conn)


async def health():
    async with transaction() as db:
        await db.query("SELECT 1")
    return {"status": "ok"}


async def login(data):
    async with transaction() as db:
        row = await db.account(data.username) if "\0" not in data.username else None
    digest = await asyncio.to_thread(
        hashlib.scrypt,
        data.password.encode(),
        salt=row.salt if row else bytes(16),
        n=16384,
        r=8,
        p=1,
    )
    if not row or not secrets.compare_digest(row.digest, digest):
        raise Problem("UNAUTHORIZED", "Неверный логин или пароль")
    token = secrets.token_urlsafe(32)
    async with transaction() as db:
        await db.issue(row.id, hashlib.sha256(token.encode()).digest())
    return dict(access_token=token)


async def identify(token):
    async with transaction() as db:
        user = await db.identify(hashlib.sha256(token.encode()).digest())
    if not user:
        raise Problem("UNAUTHORIZED", "Требуется действующий токен")
    return user


def require_admin(user):
    if not user.is_admin:
        raise Problem("FORBIDDEN", "Требуются права администратора")


async def create_room(user, data):
    require_admin(user)
    async with transaction() as db:
        return await db.add_room(data.model_dump())


async def require_room(db, rid):
    room = await db.room(rid)
    if not room:
        raise Problem("NOT_FOUND", "Переговорка не найдена")
    return room


async def room(rid):
    async with transaction() as db:
        return await require_room(db, rid)


async def rooms(active, limit, offset):
    async with transaction() as db:
        return await db.rooms(active, min(limit, 100), offset)


async def bookings(uid, rid, state, lower, upper, sort, limit, offset):
    if sort not in ("starts_at", "-starts_at", "created_at", "-created_at") or (
        lower and upper and lower >= upper
    ):
        raise Problem("INVALID_REQUEST", "Проверьте сортировку и границы периода")
    async with transaction() as db:
        return await db.bookings(
            uid, rid, state, lower, upper, sort, min(limit, 100), offset
        )


async def availability(rid, day):
    if day in (date.min, date.max):
        raise Problem("VALIDATION_ERROR", "Дата вне диапазона", "date")
    cursor = datetime.combine(day, time.min, MSK)
    end = cursor + timedelta(days=1)
    slots = []
    async with transaction() as db:
        room = await require_room(db, rid)
        if room.is_active:
            for a, b in await db.occupied(rid, cursor, end):
                if cursor < a:
                    slots.append(dict(starts_at=cursor, ends_at=a))
                cursor = max(cursor, b)
            if cursor < end:
                slots.append(dict(starts_at=cursor, ends_at=end))
    return dict(resource_id=rid, date=day, slots=slots)


def validate_interval(data):
    start, end = data.starts_at, data.ends_at
    if (
        start <= datetime.now(UTC)
        or start.minute % 15
        or start.second
        or start.microsecond
    ):
        raise Problem("VALIDATION_ERROR", "Выберите будущую четверть часа", "starts_at")
    if not timedelta(minutes=15) <= end - start <= timedelta(hours=8):
        raise Problem(
            "VALIDATION_ERROR", "Продолжительность от 15 минут до 8 часов", "ends_at"
        )
    if (
        start.astimezone(MSK).date()
        != (end - timedelta(microseconds=1)).astimezone(MSK).date()
    ):
        raise Problem("VALIDATION_ERROR", "Бронь выходит за границы суток", "ends_at")


async def replay(db, uid, key, data):
    old = await db.replay(uid, key)
    if old:
        if old.payload != data.model_dump(mode="json"):
            raise Problem(
                "IDEMPOTENCY_MISMATCH", "Ключ уже использован для другого запроса"
            )
        return Booking.model_validate(old.result)


async def create_booking(uid, key, data: NewBooking, calendar):
    try:
        data = data.model_copy(
            update={
                k: getattr(data, k).astimezone(UTC) for k in ("starts_at", "ends_at")
            }
        )
        day = data.starts_at.astimezone(MSK).date()
    except OverflowError:
        raise Problem("VALIDATION_ERROR", "Дата вне диапазона", "starts_at")
    async with transaction() as db:
        if old := await replay(db, uid, key, data):
            return old
        validate_interval(data)
        room = await require_room(db, data.resource_id)
        if not room.is_active:
            raise Problem("RESOURCE_INACTIVE", "Переговорка отключена")
    working, stale = await calendar.workday(day)
    await expire_pending(room.id)
    try:
        async with transaction() as db:
            await db.lock_room(room.id)
            await db.lock_owner(uid)
            if old := await replay(db, uid, key, data):
                return old
            if not working:
                raise Problem("NON_WORKING_DAY", "Нерабочий день", "starts_at")
            validate_interval(data)
            if await db.occupied(room.id, data.starts_at, data.ends_at):
                raise Problem("SLOT_TAKEN", "Время уже занято")
            if await db.active_count(uid) >= 5:
                raise Problem("BOOKING_LIMIT_REACHED", "Уже есть пять активных броней")
            result = Booking.model_validate(
                await db.insert(uid, data.model_dump(), stale)
            )
            await db.remember(
                uid, key, data.model_dump_json(), result.model_dump_json()
            )
            return result
    except IntegrityError as exc:
        if exc.orig.sqlstate == "23P01":
            raise Problem("SLOT_TAKEN", "Время уже занято") from exc
        raise


def expired(row):
    return row.status == "pending" and row.created_at + timedelta(
        minutes=15
    ) <= datetime.now(UTC)


async def join_queue(uid, data):
    try:
        slot = data.model_dump()
        for key in ("starts_at", "ends_at"):
            slot[key] = slot[key].astimezone(UTC)
        validate_interval(data.model_copy(update=slot))
    except OverflowError:
        raise Problem("VALIDATION_ERROR", "Дата вне диапазона", "starts_at")
    await expire_pending(data.resource_id)
    async with transaction() as db:
        room = await require_room(db, data.resource_id)
        if not room.is_active:
            raise Problem("RESOURCE_INACTIVE", "Переговорка отключена")
        current = await db.exact_booking(slot)
        if not current or expired(current):
            raise Problem("SLOT_NOT_BOOKED", "Нужен точный интервал действующей брони")
        if current.user_id == uid:
            raise Problem("OWN_SLOT", "Это время уже забронировано вами")
        entry = await db.enqueue(uid, slot)
        if not entry:
            raise Problem("ALREADY_WAITING", "Вы уже в очереди на этот интервал")
        return entry


async def queue(uid, limit, offset):
    async with transaction() as db:
        return await db.queue(uid, min(limit, 100), offset)


async def queue_entry(uid, eid, withdraw=False):
    async with transaction() as db:
        entry = await db.queue_entry(eid)
        if not entry:
            raise Problem("NOT_FOUND", "Заявка не найдена")
        if entry.user_id != uid:
            raise Problem("FORBIDDEN", "Доступ только владельцу")
        if entry.status == "waiting" and entry.starts_at <= datetime.now(UTC):
            entry = await db.finish_entry(eid, "expired")
        if not withdraw:
            return entry
        if entry.status == "waiting":
            return await db.finish_entry(eid, "withdrawn")
    raise Problem("INVALID_STATE", "Можно отозвать только ожидающую заявку")


async def release(db, row):
    """Caller holds the booking lock. Cancellation and allocation commit together."""
    room = await db.lock_room(row.resource_id)
    cancelled = await db.change(row.id, "cancelled")
    slot = dict(
        resource_id=row.resource_id, starts_at=row.starts_at, ends_at=row.ends_at
    )
    waiting = await db.candidates(slot)
    if not waiting:
        return cancelled
    blocked = await db.capacity_blocked([w.user_id for w in waiting])
    for w in waiting:
        if row.starts_at <= datetime.now(UTC) or not room.is_active:
            await db.finish_entry(w.id, "expired")
        elif w.user_id in blocked:
            await db.finish_entry(w.id, "skipped")
        else:
            # The original calendar decision applies to exactly the same interval.
            new = await db.insert(
                w.user_id, dict(**slot, comment=None), row.calendar_data_stale
            )
            await db.finish_entry(w.id, "allocated", new.id)
            break
    return cancelled


async def booking(uid, bid, target=None):
    async with transaction() as db:
        row = await db.booking(bid, True)
        if not row:
            raise Problem("NOT_FOUND", "Бронь не найдена")
        if row.user_id != uid:
            raise Problem("FORBIDDEN", "Доступ только владельцу")
        if expired(row):
            row = await release(db, row)
        if not target:
            return row
        if target == "cancelled" and row.status in ("pending", "confirmed"):
            return await release(db, row)
        if target == "confirmed" and row.status == "pending":
            return await db.change(bid, target)
    raise Problem("INVALID_STATE", "Переход из текущего состояния невозможен")


async def expire_pending(rid=None):
    async with transaction() as db:
        ids = await db.expired_ids(rid)
    for bid in ids:
        async with transaction() as db:
            row = await db.booking(bid, True)
            if row and expired(row):
                await release(db, row)


async def sweeper():
    while True:
        try:
            await expire_pending()
            async with transaction() as db:
                await db.cleanup()
        except Exception:
            logging.exception("Ошибка фоновой очистки")
        await asyncio.sleep(settings.sweep_seconds)
