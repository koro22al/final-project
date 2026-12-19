from alembic import op
from sqlalchemy import text
from hashlib import scrypt
from secrets import token_bytes

revision = "001"
down_revision = None


def upgrade():
    statements = [
        """CREATE TABLE accounts(
      id bigserial PRIMARY KEY, username varchar(64) UNIQUE NOT NULL,
      salt bytea NOT NULL, digest bytea NOT NULL, is_admin boolean NOT NULL)""",
        """CREATE TABLE tokens(
      digest bytea PRIMARY KEY, user_id bigint NOT NULL REFERENCES accounts,
      expires_at timestamptz NOT NULL DEFAULT now()+interval '8 hours')""",
        "CREATE INDEX token_expiry ON tokens(expires_at)",
        """CREATE TABLE rooms(
      id bigserial PRIMARY KEY, name varchar(120) NOT NULL,
      capacity integer NOT NULL CHECK(capacity BETWEEN 1 AND 500),
      is_active boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""",
        "CREATE INDEX room_activity ON rooms(is_active,id)",
        """CREATE TABLE bookings(
      id bigserial PRIMARY KEY, resource_id bigint NOT NULL REFERENCES rooms,
      user_id bigint NOT NULL REFERENCES accounts,
      starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL,
      comment varchar(500), calendar_data_stale boolean NOT NULL,
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','cancelled')),
      CHECK(ends_at-starts_at BETWEEN interval '15 minutes' AND interval '8 hours'),
      CONSTRAINT no_overlap EXCLUDE USING gist(
        int8range(resource_id,resource_id,'[]') WITH &&,
        tstzrange(starts_at,ends_at,'[)') WITH &&
      ) WHERE(status <> 'cancelled'))""",
        "CREATE INDEX owner_start ON bookings(user_id,starts_at,id)",
        "CREATE INDEX owner_created ON bookings(user_id,created_at,id)",
        "CREATE INDEX owner_room ON bookings(user_id,resource_id,starts_at,id)",
        "CREATE INDEX owner_state ON bookings(user_id,status,starts_at,id)",
        "CREATE INDEX active_end ON bookings(user_id,ends_at) WHERE status <> 'cancelled'",
        "CREATE INDEX pending_expiry ON bookings(created_at) WHERE status='pending'",
        """CREATE TABLE replays(
      user_id bigint REFERENCES accounts, key uuid, payload jsonb NOT NULL,
      result jsonb NOT NULL, PRIMARY KEY(user_id,key))""",
    ]
    for statement in statements:
        op.execute(statement)
    # Public demonstration accounts specified by the assignment.
    for name in ("alice", "bob", "admin"):
        salt = token_bytes(16)
        digest = scrypt(f"{name}-secret".encode(), salt=salt, n=16384, r=8, p=1)
        op.get_bind().execute(
            text(
                "INSERT INTO accounts(username,salt,digest,is_admin) VALUES(:name,:salt,:digest,:admin)"
            ),
            dict(name=name, salt=salt, digest=digest, admin=name == "admin"),
        )


def downgrade():
    op.execute("DROP TABLE replays, bookings, rooms, tokens, accounts")
