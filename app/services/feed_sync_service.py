"""Keeping a feed in sync: the same import as the wizard, run again every few
hours without anyone there.

Because nobody reviews a preview first, a sync that would send an unusual share
of the catalog to the trash holds the removals back (a truncated feed is still
valid XML) and asks someone to approve them. Everything else is applied, and
each run is recorded so the agency can see what happened.

`flask sync-feeds` runs the feeds that are due; schedule it every 15 minutes.
"""
from datetime import timedelta

from flask import current_app
from sqlalchemy import or_, update

from app.extensions import db
from app.models import Agency, ImportFeed, ImportRun, Property
from app.services import billing_service, feed as bell, import_service, plans
from app.utils import trash

# Three times a day.
INTERVAL = timedelta(hours=8)
# A sync still marked as running after this long died halfway: it can be retried.
STALE_LOCK = timedelta(hours=1)
# Removals wait for approval when they're more than this many AND this share of the feed's properties.
SAFE_REMOVALS = 3
SAFE_REMOVAL_SHARE = 0.2
RUNS_KEPT = 100
ERRORS_KEPT = 100


class SyncError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def get_feed(agency_id: str, feed_id: str) -> ImportFeed:
    feed = ImportFeed.query.filter_by(id=feed_id, agency_id=agency_id).first()
    if feed is None:
        raise SyncError("Not found", 404)
    return feed


def list_feeds(agency_id: str) -> list[ImportFeed]:
    return ImportFeed.query.filter_by(agency_id=agency_id).order_by(ImportFeed.created_at).all()


def list_runs(feed: ImportFeed, limit: int = 30) -> list[ImportRun]:
    return feed.runs.order_by(ImportRun.created_at.desc()).limit(limit).all()


def save_feed(
    agency_id: str,
    user_id: str,
    *,
    url: str,
    fmt: str,
    source: str,
    mapping: dict | None,
    publish: bool,
    archive_missing: bool,
) -> ImportFeed:
    """Starts keeping a URL in sync. Saving the same origin again replaces its settings."""
    if len(url) > 2000:
        raise SyncError("La URL es demasiado larga.")
    feed = ImportFeed.query.filter_by(agency_id=agency_id, source=source).first()
    if feed is None:
        feed = ImportFeed(agency_id=agency_id, source=source)
        db.session.add(feed)
    feed.created_by = user_id
    feed.url = url
    feed.format = fmt
    feed.mapping = mapping
    feed.publish = publish
    feed.archive_missing = archive_missing
    feed.active = True
    db.session.commit()
    return feed


def delete_feed(feed: ImportFeed) -> None:
    """Stops syncing. The properties it brought stay."""
    db.session.delete(feed)
    db.session.commit()


def _claim(feed_id: str) -> bool:
    now = trash.now()
    claimed = db.session.execute(
        update(ImportFeed)
        .where(
            ImportFeed.id == feed_id,
            or_(ImportFeed.running_since.is_(None), ImportFeed.running_since < now - STALE_LOCK),
        )
        .values(running_since=now)
    ).rowcount
    db.session.commit()
    return claimed == 1


def _too_many_removals(feed: ImportFeed, missing: int) -> bool:
    if missing <= SAFE_REMOVALS:
        return False
    total = Property.query.filter_by(agency_id=feed.agency_id, source=feed.source, deleted_at=None).count()
    return missing > total * SAFE_REMOVAL_SHARE


def _import(feed: ImportFeed, allow_removals: bool) -> dict:
    content, filename = import_service.read_input(fmt=feed.format, content=None, filename="", url=feed.url)
    plan = import_service.analyze(
        feed.agency_id,
        fmt=feed.format,
        source=feed.source,
        content=content,
        filename=filename,
        mapping=feed.mapping,
        archive_missing=feed.archive_missing,
    )
    counts = plan.counts()
    held = 0
    if not allow_removals and _too_many_removals(feed, len(plan.missing)):
        held, plan.missing = len(plan.missing), []
    errors = [
        {"row": e.row, "externalId": e.record.get("external_id"), "error": " ".join(e.errors)}
        for e in plan.entries
        if e.action == "error"
    ]
    result = import_service.run(feed.agency_id, feed.created_by, plan, publish=feed.publish)
    errors += result["failures"]
    done = result["done"]
    status = "HELD" if held else "PARTIAL" if errors else "OK"
    return {
        "status": status,
        "counts": {**counts, "create": done["create"], "update": done["update"], "trash": done["trash"],
                   "error": len(errors), "held": held},
        "errors": errors[:ERRORS_KEPT],
        "result": {**result, "counts": counts},
    }


def sync(feed: ImportFeed, *, trigger: str, allow_removals: bool = False) -> tuple[ImportRun, dict | None]:
    """Reads the feed and applies it. Returns the recorded run and, unless it
    failed, the same result the wizard gets from an import."""
    feed_id = feed.id
    if not _claim(feed_id):
        raise SyncError("This feed is already syncing", 409)

    outcome, message = None, None
    try:
        outcome = _import(feed, allow_removals)
    except import_service.ImportFailure as err:
        db.session.rollback()
        message = err.message
    except Exception:  # noqa: BLE001 - one feed's surprise must not stop the others or stay locked
        db.session.rollback()
        current_app.logger.exception("Feed %s failed to sync", feed_id)
        message = "No se pudo completar la sincronización."

    feed = db.session.get(ImportFeed, feed_id)
    previous = feed.runs.order_by(ImportRun.created_at.desc()).first()
    now = trash.now()
    run = ImportRun(
        feed_id=feed_id,
        trigger=trigger,
        status=outcome["status"] if outcome else "FAILED",
        counts=outcome["counts"] if outcome else None,
        errors=outcome["errors"] if outcome else None,
        message=message[:500] if message else None,
        created_at=now,
    )
    db.session.add(run)
    feed.last_run_at = now
    feed.running_since = None
    db.session.commit()
    for old in feed.runs.order_by(ImportRun.created_at.desc()).offset(RUNS_KEPT).all():
        db.session.delete(old)
    db.session.commit()

    # The bell rings when things change for the worse, not on every run that's still wrong.
    if run.status != "OK" and (previous is None or previous.status != run.status):
        count = run.counts["held" if run.status == "HELD" else "error"] if run.counts else 0
        bell.notify_import(feed, run.status, count)
    return run, outcome["result"] if outcome else None


def can_sync(agency: Agency) -> bool:
    return plans.features(agency)["import"] and billing_service.has_access(agency)


def run_due() -> list[ImportRun]:
    """Syncs every active feed whose turn has come."""
    due = (
        ImportFeed.query.filter(
            ImportFeed.active.is_(True),
            or_(ImportFeed.last_run_at.is_(None), ImportFeed.last_run_at <= trash.now() - INTERVAL),
        )
        .order_by(ImportFeed.last_run_at)
        .all()
    )
    runs = []
    for feed_id in [feed.id for feed in due]:
        feed = db.session.get(ImportFeed, feed_id)
        if feed is None or not can_sync(db.session.get(Agency, feed.agency_id)):
            continue
        try:
            runs.append(sync(feed, trigger="AUTO")[0])
        except SyncError:
            continue  # someone is syncing it right now
    return runs
