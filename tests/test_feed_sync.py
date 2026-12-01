from datetime import timedelta
from unittest.mock import patch

from app.extensions import db
from app.models import ImportFeed, ImportRun, Notification, Property
from app.services import feed_sync_service
from app.services.importers.records import ImportParseError

FETCH = "app.services.import_service.fetch_feed"
URL = "https://feeds.example.com/kyero.xml"


def _feed(*refs, price=100000):
    items = "".join(
        f"<property><ref>{ref}</ref><type>villa</type><town>Paphos</town><price>{price}</price></property>"
        for ref in refs
    )
    return f"<root><kyero><feed_version>3</feed_version></kyero>{items}</root>".encode(), "kyero.xml"


def _start(client, agency, content, **extra):
    form = {"format": "kyero", "url": URL, "keepSynced": "true", **extra}
    with patch(FETCH, return_value=content):
        return client.post("/api/imports/apply", headers=agency["headers"], data=form)


def _sync(client, agency, content, **body):
    feed = ImportFeed.query.one()
    kwargs = {"side_effect": content} if isinstance(content, Exception) else {"return_value": content}
    with patch(FETCH, **kwargs):
        res = client.post(f"/api/imports/feeds/{feed.id}/sync", headers=agency["headers"], json=body)
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def _live():
    return Property.query.filter_by(deleted_at=None).count()


def test_keeping_a_url_synced_saves_it_with_its_first_run(client, register_agency):
    agency = register_agency()
    res = _start(client, agency, _feed("a", "b"))
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["done"]["create"] == 2

    [feed] = client.get("/api/imports/feeds", headers=agency["headers"]).get_json()
    assert (feed["url"], feed["active"], feed["lastRun"]["status"]) == (URL, True, "OK")
    assert feed["nextRunAt"]


def test_an_unreadable_url_is_not_saved(client, register_agency):
    agency = register_agency()
    with patch(FETCH, side_effect=ImportParseError("El feed pesa más de 25 MB.")):
        res = client.post(
            "/api/imports/apply",
            headers=agency["headers"],
            data={"format": "kyero", "url": URL, "keepSynced": "true"},
        )
    assert res.status_code == 400
    assert ImportFeed.query.count() == 0


def test_sync_updates_without_duplicating(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed("a", "b"))
    run = _sync(client, agency, _feed("a", "b", "c", price=200000))
    assert (run["status"], run["counts"]["create"], run["counts"]["update"]) == ("OK", 1, 2)
    assert _live() == 3


def test_a_few_removals_go_to_the_trash(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed(*"abcdefgh"), archiveMissing="true")
    run = _sync(client, agency, _feed(*"abcdef"))
    assert (run["status"], run["counts"]["trash"]) == ("OK", 2)
    assert _live() == 6


def test_many_removals_wait_for_approval(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed(*"abcdefgh"), archiveMissing="true")

    run = _sync(client, agency, _feed("a", "b"))
    assert (run["status"], run["counts"]["held"], run["counts"]["trash"]) == ("HELD", 6, 0)
    assert _live() == 8
    assert Notification.query.filter_by(type="IMPORT").count() == 1
    # Still held: no second bell.
    _sync(client, agency, _feed("a", "b"))
    assert Notification.query.filter_by(type="IMPORT").count() == 1

    run = _sync(client, agency, _feed("a", "b"), allowRemovals=True)
    assert (run["status"], run["counts"]["trash"]) == ("OK", 6)
    assert _live() == 2


def test_a_failing_feed_is_recorded_and_unlocked(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed("a"))

    run = _sync(client, agency, ImportParseError("El servidor del feed respondió 500."))
    assert run["status"] == "FAILED"
    assert "500" in run["message"]
    assert ImportFeed.query.one().running_since is None
    assert _live() == 1
    assert Notification.query.filter_by(type="IMPORT").count() == 1

    run = _sync(client, agency, RuntimeError("boom"))
    assert run["status"] == "FAILED"
    assert ImportFeed.query.one().running_since is None


def test_run_due_waits_eight_hours_and_skips_paused_feeds(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed("a"))
    feed = ImportFeed.query.one()

    with patch(FETCH, return_value=_feed("a")):
        assert feed_sync_service.run_due() == []
        feed.last_run_at -= timedelta(hours=8)
        db.session.commit()
        client.patch(f"/api/imports/feeds/{feed.id}", headers=agency["headers"], json={"active": False})
        assert feed_sync_service.run_due() == []
        client.patch(f"/api/imports/feeds/{feed.id}", headers=agency["headers"], json={"active": True})
        [run] = feed_sync_service.run_due()
    assert (run.trigger, run.status) == ("AUTO", "OK")


def test_run_due_skips_plans_without_import(app, client, register_agency):
    from app.models import Agency

    agency = register_agency()
    _start(client, agency, _feed("a"))
    ImportFeed.query.one().last_run_at = None
    Agency.query.one().plan = "trial"
    db.session.commit()
    assert feed_sync_service.run_due() == []


def test_a_running_feed_is_not_synced_twice(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed("a"))
    feed = ImportFeed.query.one()
    feed.running_since = feed.last_run_at
    db.session.commit()
    res = client.post(f"/api/imports/feeds/{feed.id}/sync", headers=agency["headers"], json={})
    assert res.status_code == 409


def test_another_agency_cannot_touch_a_feed_and_deleting_keeps_properties(client, register_agency):
    agency = register_agency()
    _start(client, agency, _feed("a"))
    other = register_agency(agency_name="Otra", email="otra@demo.com")
    url = f"/api/imports/feeds/{ImportFeed.query.one().id}"
    assert client.delete(url, headers=other["headers"]).status_code == 404
    assert client.delete(url, headers=agency["headers"]).status_code == 204
    assert (ImportFeed.query.count(), ImportRun.query.count(), _live()) == (0, 0, 1)


def test_the_command_runs(app):
    assert "0 feed(s) synced" in app.test_cli_runner().invoke(args=["sync-feeds"]).output
