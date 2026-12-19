from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute("""CREATE TABLE waitlist (
        id bigserial PRIMARY KEY,
        user_id bigint NOT NULL REFERENCES accounts,
        resource_id bigint NOT NULL REFERENCES rooms,
        starts_at timestamptz NOT NULL,
        ends_at timestamptz NOT NULL CHECK(ends_at>starts_at),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        status text NOT NULL DEFAULT 'waiting'
            CHECK(status IN ('waiting','allocated','withdrawn','skipped','expired')),
        booking_id bigint UNIQUE REFERENCES bookings,
        CHECK ((status='allocated') = (booking_id IS NOT NULL))
    )""")
    op.execute("""CREATE UNIQUE INDEX one_wait_per_user ON waitlist
        (resource_id, starts_at, ends_at, user_id) WHERE status='waiting'""")
    op.execute("""CREATE INDEX wait_fifo ON waitlist
        (resource_id, starts_at, ends_at, id) WHERE status='waiting'""")
    op.execute("CREATE INDEX wait_owner ON waitlist(user_id,id DESC)")
    op.execute(
        "CREATE INDEX wait_deadline ON waitlist(starts_at) WHERE status='waiting'"
    )


def downgrade():
    op.drop_table("waitlist")
