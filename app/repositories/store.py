from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncConnection
from app.config import settings

engine = create_async_engine(
    settings.database_url, pool_pre_ping=True, hide_parameters=True
)


class Store:
    def __init__(self, conn: AsyncConnection):
        self.conn = conn

    async def query(self, sql, **params):
        return await self.conn.execute(text(sql), params)

    async def one(self, sql, **params):
        return (await self.query(sql, **params)).mappings().first()

    async def account(self, name):
        return await self.one("SELECT * FROM accounts WHERE username=:name", name=name)

    async def issue(self, uid, digest):
        await self.query(
            "INSERT INTO tokens(user_id,digest) VALUES(:uid,:digest)",
            uid=uid,
            digest=digest,
        )

    async def identify(self, digest):
        return await self.one(
            """SELECT a.id,a.is_admin FROM accounts a JOIN tokens t ON a.id=t.user_id
         WHERE t.digest=:digest AND t.expires_at>now()""",
            digest=digest,
        )

    async def add_room(self, data):
        return await self.one(
            "INSERT INTO rooms(name,capacity,is_active) VALUES(:name,:capacity,:is_active) RETURNING *",
            **data
        )

    async def room(self, rid):
        return await self.one("SELECT * FROM rooms WHERE id=:rid", rid=rid)

    async def page(self, source, order, params, limit, offset):
        total = (await self.query("SELECT count(*) " + source, **params)).scalar_one()
        rows = await self.query(
            "SELECT * " + source + " ORDER BY " + order + " LIMIT :lim OFFSET :off",
            **params,
            lim=limit,
            off=offset
        )
        return dict(
            data=rows.mappings().all(),
            pagination=dict(
                total=total, limit=limit, offset=offset, has_more=offset + limit < total
            ),
        )

    async def rooms(self, active, limit, offset):
        sql = "FROM rooms WHERE true"
        args = {}
        if active is not None:
            sql += " AND is_active=:active"
            args["active"] = active
        return await self.page(sql, "id", args, limit, offset)

    async def bookings(self, uid, rid, state, lower, upper, sort, limit, offset):
        args = {"uid": uid}
        sql = "FROM bookings WHERE user_id=:uid"
        for clause, key, value in [
            ("resource_id=:rid", "rid", rid),
            ("status=:state", "state", state),
            ("starts_at>=:lo", "lo", lower),
            ("starts_at<:hi", "hi", upper),
        ]:
            if value is not None:
                sql += " AND " + clause
                args[key] = value
        order = {
            "starts_at": "starts_at,id",
            "-starts_at": "starts_at DESC,id DESC",
            "created_at": "created_at,id",
            "-created_at": "created_at DESC,id DESC",
        }[sort]
        return await self.page(sql, order, args, limit, offset)

    async def occupied(self, rid, start, end):
        rows = await self.query(
            """SELECT starts_at,ends_at FROM bookings WHERE status<>'cancelled'
          AND int8range(resource_id,resource_id,'[]') && int8range(:rid,:rid,'[]')
          AND tstzrange(starts_at,ends_at,'[)') && tstzrange(:start,:end,'[)')
          ORDER BY starts_at""",
            rid=rid,
            start=start,
            end=end,
        )
        return rows.all()

    async def lock_owner(self, uid):
        await self.query(
            "SELECT id FROM accounts WHERE id=:uid FOR NO KEY UPDATE", uid=uid
        )

    async def active_count(self, uid):
        return (
            await self.query(
                "SELECT count(*) FROM bookings WHERE user_id=:uid AND status<>'cancelled' AND ends_at>clock_timestamp() AND (status='confirmed' OR created_at>statement_timestamp()-interval '15 minutes')",
                uid=uid,
            )
        ).scalar_one()

    async def replay(self, uid, key):
        return await self.one(
            "SELECT payload,result FROM replays WHERE user_id=:uid AND key=:key",
            uid=uid,
            key=key,
        )

    async def remember(self, uid, key, payload, result):
        await self.query(
            "INSERT INTO replays VALUES(:uid,:key,CAST(:payload AS jsonb),CAST(:result AS jsonb))",
            uid=uid,
            key=key,
            payload=payload,
            result=result,
        )

    async def insert(self, uid, data, stale):
        return await self.one(
            """INSERT INTO bookings(user_id,resource_id,starts_at,ends_at,comment,calendar_data_stale)
        VALUES(:uid,:resource_id,:starts_at,:ends_at,:comment,:stale) RETURNING *""",
            uid=uid,
            stale=stale,
            **data
        )

    async def booking(self, bid, lock):
        return await self.one(
            "SELECT * FROM bookings WHERE id=:bid" + (" FOR UPDATE" if lock else ""),
            bid=bid,
        )

    async def change(self, bid, target):
        return await self.one(
            "UPDATE bookings SET status=:target WHERE id=:bid RETURNING *",
            bid=bid,
            target=target,
        )

    async def exact_booking(self, slot):
        return await self.one(
            """SELECT * FROM bookings WHERE resource_id=:resource_id
          AND starts_at=:starts_at AND ends_at=:ends_at AND status<>'cancelled' FOR UPDATE""",
            **slot
        )

    async def enqueue(self, uid, slot):
        return await self.one(
            """INSERT INTO waitlist(user_id,resource_id,starts_at,ends_at)
            VALUES(:uid,:resource_id,:starts_at,:ends_at) ON CONFLICT DO NOTHING RETURNING *""",
            uid=uid,
            **slot
        )

    async def queue(self, uid, limit, offset):
        return await self.page(
            "FROM waitlist WHERE user_id=:uid", "id DESC", {"uid": uid}, limit, offset
        )

    async def queue_entry(self, eid):
        return await self.one(
            "SELECT * FROM waitlist WHERE id=:eid FOR UPDATE", eid=eid
        )

    async def finish_entry(self, eid, state, bid=None):
        return await self.one(
            """UPDATE waitlist SET status=:state,booking_id=:bid
              WHERE id=:eid AND status='waiting' RETURNING *""",
            eid=eid,
            state=state,
            bid=bid,
        )

    async def candidates(self, slot):
        rows = await self.query(
            """SELECT id,user_id FROM waitlist WHERE resource_id=:resource_id
            AND starts_at=:starts_at AND ends_at=:ends_at AND status='waiting'
            ORDER BY id FOR UPDATE""",
            **slot
        )
        return rows.all()

    async def capacity_blocked(self, users):
        # Lock owners in a stable order even if two rooms have opposite FIFO orders.
        await self.query(
            """SELECT id FROM accounts WHERE id=ANY(CAST(:users AS bigint[]))
             ORDER BY id FOR NO KEY UPDATE""",
            users=users,
        )
        rows = await self.query(
            """SELECT user_id FROM bookings WHERE user_id=ANY(CAST(:users AS bigint[]))
             AND status<>'cancelled' AND ends_at>statement_timestamp()
             AND (status='confirmed' OR created_at>statement_timestamp()-interval '15 minutes')
             GROUP BY user_id HAVING count(*)>=5""",
            users=users,
        )
        return set(rows.scalars())

    async def expired_ids(self, rid=None):
        sql = """SELECT id FROM bookings WHERE status='pending'
             AND created_at<=statement_timestamp()-interval '15 minutes'"""
        if rid is not None:
            sql += " AND resource_id=:rid"
        return (await self.query(sql + " ORDER BY id", rid=rid)).scalars().all()

    async def cleanup(self):
        await self.query("DELETE FROM tokens WHERE expires_at<=now()")
        await self.query("""UPDATE waitlist SET status='expired'
            WHERE status='waiting' AND starts_at<=statement_timestamp()""")

    async def lock_room(self, rid):
        return await self.one(
            "SELECT * FROM rooms WHERE id=:rid FOR NO KEY UPDATE", rid=rid
        )
