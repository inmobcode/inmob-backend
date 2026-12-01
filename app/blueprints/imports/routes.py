import json

from flask import jsonify, request
from flask_jwt_extended import get_jwt_identity

from app.blueprints.imports import bp
from app.extensions import db
from app.i18n import request_locale
from app.i18n.errors import localize
from app.i18n.imports import field_label, localize_plan
from app.services import feed_sync_service, import_service
from app.services.importers.fields import IMPORT_FIELDS
from app.utils.tenancy import current_agency_id, require_plan_feature, require_role

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
PREVIEW_ROWS = 500


# The data-migration tool is not part of every plan.
bp.before_request(require_plan_feature("import"))


def _plan_from_request():
    """Both endpoints take the same multipart form (file or url, format,
    source, mapping, archiveMissing), so the preview and the import are
    computed from identical input."""
    form = request.form
    fmt = form.get("format", "")
    uploaded = request.files.get("file")
    content = uploaded.read() if uploaded else None
    if content is not None and len(content) > MAX_UPLOAD_BYTES:
        raise import_service.ImportFailure("El archivo pesa más de 10 MB.")

    mapping = None
    if form.get("mapping"):
        try:
            mapping = json.loads(form["mapping"])
        except ValueError as err:
            raise import_service.ImportFailure("El mapeo de columnas no es válido.") from err
        if not isinstance(mapping, dict):
            raise import_service.ImportFailure("El mapeo de columnas no es válido.")

    data, filename = import_service.read_input(
        fmt=fmt,
        content=content,
        filename=(uploaded.filename if uploaded else "") or "",
        url=form.get("url"),
    )
    return import_service.analyze(
        current_agency_id(),
        fmt=fmt,
        source=form.get("source"),
        content=data,
        filename=filename,
        mapping=mapping,
        archive_missing=form.get("archiveMissing") == "true",
    )


@bp.route("/fields", methods=["GET"])
@require_role("OWNER", "ADMIN")
def list_fields():
    """What an import can fill: the targets of the column-mapping step."""
    locale = request_locale()
    return jsonify(
        [
            {"key": f.key, "label": field_label(f.key, f.label, locale) if locale else f.label, "kind": f.kind}
            for f in IMPORT_FIELDS
        ],
    )


def _in_locale(payload: dict):
    locale = request_locale()
    return jsonify(localize_plan(payload, locale) if locale else payload)


@bp.route("/preview", methods=["POST"])
@require_role("OWNER", "ADMIN")
def preview():
    """Dry run: what the import would create, update, skip or archive."""
    try:
        plan = _plan_from_request()
    except import_service.ImportFailure as err:
        return jsonify({"message": err.message}), err.status_code
    return _in_locale(plan.to_dict(limit_rows=PREVIEW_ROWS))


def _keep_synced_apply():
    """The wizard's "keep in sync": saves the URL and makes this import its first
    run. The person has just seen the preview, so its removals are approved."""
    url = (request.form.get("url") or "").strip()
    if not url or request.files.get("file") is not None:
        return jsonify({"message": "Para sincronizar hace falta la URL del feed."}), 400
    try:
        plan = _plan_from_request()  # nothing is saved if the feed can't even be read
        if not any(e.record.get("external_id") for e in plan.entries):
            return jsonify({"message": "Para sincronizar, las propiedades necesitan referencias (ID)."}), 400
        feed = feed_sync_service.save_feed(
            current_agency_id(),
            get_jwt_identity(),
            url=url,
            fmt=request.form.get("format", ""),
            source=plan.source,
            mapping=plan.table["mapping"] if plan.table else None,
            publish=request.form.get("publish") == "true",
            archive_missing=request.form.get("archiveMissing") == "true",
        )
        run, result = feed_sync_service.sync(feed, trigger="MANUAL", allow_removals=True)
    except (import_service.ImportFailure, feed_sync_service.SyncError) as err:
        return jsonify({"message": err.message}), err.status_code
    if result is None:
        return jsonify({"message": run.message}), 400
    return _in_locale(result)


@bp.route("/apply", methods=["POST"])
@require_role("OWNER", "ADMIN")
def apply():
    if request.form.get("keepSynced") == "true":
        return _keep_synced_apply()
    try:
        plan = _plan_from_request()
        result = import_service.run(
            current_agency_id(),
            get_jwt_identity(),
            plan,
            publish=request.form.get("publish") == "true",
        )
    except import_service.ImportFailure as err:
        return jsonify({"message": err.message}), err.status_code
    return _in_locale({**result, "counts": plan.counts()})


def _sync_error(err: feed_sync_service.SyncError):
    return jsonify({"message": err.message}), err.status_code


def _utc(value):
    return value.isoformat() + "Z" if value else None


def _run_payload(run) -> dict:
    locale = request_locale()

    def text(value):
        return localize(value, locale) if value and locale else value

    return {
        "id": run.id,
        "trigger": run.trigger,
        "status": run.status,
        "counts": run.counts,
        "errors": [{**item, "error": text(item["error"])} for item in run.errors or []],
        "message": text(run.message),
        "createdAt": _utc(run.created_at),
    }


def _feed_payload(feed) -> dict:
    last = feed_sync_service.list_runs(feed, limit=1)
    return {
        "id": feed.id,
        "url": feed.url,
        "source": feed.source,
        "publish": feed.publish,
        "archiveMissing": feed.archive_missing,
        "active": feed.active,
        "lastRunAt": _utc(feed.last_run_at),
        "nextRunAt": _utc(feed.last_run_at + feed_sync_service.INTERVAL)
        if feed.active and feed.last_run_at
        else None,
        "lastRun": _run_payload(last[0]) if last else None,
    }


@bp.route("/feeds", methods=["GET"])
@require_role("OWNER", "ADMIN")
def list_feeds():
    return jsonify([_feed_payload(feed) for feed in feed_sync_service.list_feeds(current_agency_id())])


@bp.route("/feeds/<feed_id>", methods=["PATCH"])
@require_role("OWNER", "ADMIN")
def update_feed(feed_id):
    """Pauses or resumes a feed."""
    active = (request.get_json(silent=True) or {}).get("active")
    if not isinstance(active, bool):
        return jsonify({"message": "Validation error", "errors": {"active": ["Required"]}}), 400
    try:
        feed = feed_sync_service.get_feed(current_agency_id(), feed_id)
    except feed_sync_service.SyncError as err:
        return _sync_error(err)
    feed.active = active
    db.session.commit()
    return jsonify(_feed_payload(feed))


@bp.route("/feeds/<feed_id>", methods=["DELETE"])
@require_role("OWNER", "ADMIN")
def delete_feed(feed_id):
    try:
        feed_sync_service.delete_feed(feed_sync_service.get_feed(current_agency_id(), feed_id))
    except feed_sync_service.SyncError as err:
        return _sync_error(err)
    return "", 204


@bp.route("/feeds/<feed_id>/sync", methods=["POST"])
@require_role("OWNER", "ADMIN")
def sync_feed(feed_id):
    """Syncs now. `allowRemovals` approves the removals a run held back."""
    allow = (request.get_json(silent=True) or {}).get("allowRemovals") is True
    try:
        feed = feed_sync_service.get_feed(current_agency_id(), feed_id)
        run, _ = feed_sync_service.sync(feed, trigger="MANUAL", allow_removals=allow)
    except feed_sync_service.SyncError as err:
        return _sync_error(err)
    return jsonify(_run_payload(run))


@bp.route("/feeds/<feed_id>/runs", methods=["GET"])
@require_role("OWNER", "ADMIN")
def list_runs(feed_id):
    try:
        feed = feed_sync_service.get_feed(current_agency_id(), feed_id)
    except feed_sync_service.SyncError as err:
        return _sync_error(err)
    return jsonify([_run_payload(run) for run in feed_sync_service.list_runs(feed)])
