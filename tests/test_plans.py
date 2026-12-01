from unittest.mock import patch

from app.models import Agency
from app.services import plans

INVITE_EMAIL = "app.services.team_service.email_service.send_email"


def _property(client, agency, title="Casa"):
    body = {"title": title, "listingType": "SALE", "category": "HOUSE"}
    return client.post("/api/properties/", headers=agency["headers"], json=body)


def _invite(client, agency, email):
    body = {"name": "Persona", "email": email, "role": "AGENT"}
    with patch(INVITE_EMAIL):
        return client.post("/api/team/", headers=agency["headers"], json=body)


def _status(client, agency):
    return client.get("/api/billing/status", headers=agency["headers"]).get_json()


def test_status_says_what_the_trial_includes(client, register_agency):
    body = _status(client, register_agency(plan="trial"))
    assert body["features"] == {"import": False, "reports": False, "reviews": False, "siteDesign": False}
    assert body["limits"] == {"users": 2, "properties": 20}
    assert body["usage"] == {"users": 1, "properties": 0}


def test_trial_has_no_reports_or_reviews(client, register_agency):
    agency = register_agency(plan="trial")
    for url in ("/api/reports/", "/api/reviews/"):
        res = client.get(url, headers=agency["headers"])
        assert (res.status_code, res.get_json()["code"]) == (403, "plan_required")


def test_pro_has_reports_and_reviews(client, register_agency):
    agency = register_agency(plan="pro")
    for url in ("/api/reports/", "/api/reviews/"):
        assert client.get(url, headers=agency["headers"]).status_code == 200


def test_trial_team_stops_at_the_limit(client, register_agency):
    agency = register_agency(plan="trial")
    assert _invite(client, agency, "uno@demo.com").status_code == 201
    res = _invite(client, agency, "dos@demo.com")
    assert (res.status_code, res.get_json()["code"]) == (403, "plan_required")
    # Someone already on the team still gets the usual answer, not the plan one.
    assert _invite(client, agency, "uno@demo.com").status_code == 409


def test_trial_properties_stop_at_the_limit_and_the_trash_frees_room(client, register_agency, monkeypatch):
    monkeypatch.setitem(plans.PLANS["trial"]["limits"], "properties", 1)
    agency = register_agency(plan="trial")
    first = _property(client, agency).get_json()
    assert _property(client, agency, "Otra").status_code == 403

    client.delete(f"/api/properties/{first['id']}", headers=agency["headers"])
    assert _property(client, agency, "Otra").status_code == 201
    restore = client.post(f"/api/properties/{first['id']}/restore", headers=agency["headers"])
    assert restore.status_code == 403


def test_pro_has_no_property_limit(client, register_agency, monkeypatch):
    monkeypatch.setitem(plans.PLANS["trial"]["limits"], "properties", 0)
    assert _property(client, register_agency(plan="pro")).status_code == 201


def test_trial_site_keeps_the_basic_design(client, register_agency):
    agency = register_agency(plan="trial")

    def save(**body):
        return client.patch("/api/agency/site", headers=agency["headers"], json=body).status_code

    assert save(accent="#112233", heroTitle="Hola") == 200
    assert save(template="portada", fonts="moderna", sections=[], templateMobile=None) == 200
    assert save(template="editorial") == 403
    assert save(templateMobile="mosaico") == 403
    assert save(fonts="clasica") == 403
    assert save(sections=[{"id": "a", "type": "text"}]) == 403


def test_a_design_saved_before_stays_and_can_go_back_to_basic(app, client, register_agency):
    from app.extensions import db

    agency = register_agency(plan="trial")
    Agency.query.one().site = {"template": "editorial"}
    db.session.commit()

    def save(**body):
        return client.patch("/api/agency/site", headers=agency["headers"], json=body).status_code

    assert save(template="editorial", heroTitle="Hola") == 200
    assert save(template="compacto") == 403
    assert save(template="portada") == 200


def test_upgrading_the_trial_unlocks_pro(client, register_agency):
    agency = register_agency(plan="trial")
    res = client.post("/api/billing/upgrade", headers=agency["headers"])
    assert res.status_code == 200
    assert res.get_json()["plan"] == "pro"
    assert client.get("/api/reports/", headers=agency["headers"]).status_code == 200
    assert client.post("/api/billing/upgrade", headers=agency["headers"]).status_code == 409
