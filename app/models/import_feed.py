from app.extensions import db
from app.models.base import TimestampMixin, uuid_pk


class ImportFeed(db.Model, TimestampMixin):
    """A feed URL the agency keeps in sync: it's read again several times a day
    (see services/feed_sync_service.py). One per origin, since the origin is what
    identifies the properties a feed brought."""

    __tablename__ = "import_feeds"
    __table_args__ = (db.UniqueConstraint("agency_id", "source", name="uq_import_feed_source"),)

    id = uuid_pk()
    agency_id = db.Column(db.String(36), db.ForeignKey("agencies.id"), nullable=False, index=True)
    # Whoever set it up: the properties it creates are theirs.
    created_by = db.Column(db.String(36), db.ForeignKey("users.id"), nullable=False)

    url = db.Column(db.String(2000), nullable=False)
    format = db.Column(db.String(20), nullable=False)
    source = db.Column(db.String(60), nullable=False)
    mapping = db.Column(db.JSON, nullable=True)  # column mapping, for table feeds
    publish = db.Column(db.Boolean, nullable=False, default=False)
    archive_missing = db.Column(db.Boolean, nullable=False, default=False)
    active = db.Column(db.Boolean, nullable=False, default=True)

    # Naive UTC. running_since is the lock that keeps two syncs of a feed apart.
    last_run_at = db.Column(db.DateTime, nullable=True, index=True)
    running_since = db.Column(db.DateTime, nullable=True)

    runs = db.relationship(
        "ImportRun", back_populates="feed", cascade="all, delete-orphan", lazy="dynamic"
    )


class ImportRun(db.Model):
    """What one sync of a feed did."""

    __tablename__ = "import_runs"

    id = uuid_pk()
    feed_id = db.Column(db.String(36), db.ForeignKey("import_feeds.id"), nullable=False, index=True)
    trigger = db.Column(db.String(10), nullable=False)  # AUTO | MANUAL
    # OK, PARTIAL (some rows failed), HELD (too many removals, waiting for
    # someone to approve them) or FAILED (nothing was imported).
    status = db.Column(db.String(10), nullable=False)
    counts = db.Column(db.JSON, nullable=True)
    errors = db.Column(db.JSON, nullable=True)  # [{row, externalId, error}], capped
    message = db.Column(db.String(500), nullable=True)  # why it FAILED
    created_at = db.Column(db.DateTime, nullable=False, index=True)

    feed = db.relationship("ImportFeed", back_populates="runs")
