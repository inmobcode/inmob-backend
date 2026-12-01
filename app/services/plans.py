"""What each plan includes. This is the only place that says it: routes and services
ask here, and the frontend reads it from /api/billing/status.

Limits block adding more; they never delete or hide what an agency already has.
"""
from app.models import Agency, AgencyMembership, Property

# None means no limit.
PLANS = {
    "trial": {
        "features": {"import": False, "reports": False, "reviews": False, "siteDesign": False},
        "limits": {"users": 2, "properties": 20},
    },
    "pro": {
        "features": {"import": True, "reports": True, "reviews": True, "siteDesign": True},
        "limits": {"users": None, "properties": None},
    },
}

# What the free trial's site uses: the first layout and type pairing, no content blocks.
BASIC_SITE = {"template": "portada", "template_mobile": None, "fonts": "moderna", "sections": []}


class PlanError(Exception):
    """The agency's plan doesn't include this. The app answers it as a 403 `plan_required`."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
        self.status_code = 403


def _plan(agency: Agency) -> dict:
    return PLANS.get(agency.plan, PLANS["trial"])


def features(agency: Agency) -> dict:
    return dict(_plan(agency)["features"])


def limits(agency: Agency) -> dict:
    return dict(_plan(agency)["limits"])


def usage(agency: Agency) -> dict:
    return {
        "users": AgencyMembership.query.filter_by(agency_id=agency.id).count(),
        # A hotel counts once, however many rooms it has; the trash doesn't count.
        "properties": Property.query.filter_by(
            agency_id=agency.id, parent_property_id=None, deleted_at=None
        ).count(),
    }


def require_feature(agency: Agency, feature: str) -> None:
    if not _plan(agency)["features"][feature]:
        raise PlanError("This isn't included in your plan")


_LIMIT_MESSAGES = {
    "users": "Your plan's team is full",
    "properties": "You reached your plan's property limit",
}


def require_room(agency: Agency, resource: str) -> None:
    """Raises if adding one more of `resource` would go over the plan's limit."""
    limit = _plan(agency)["limits"][resource]
    if limit is not None and usage(agency)[resource] >= limit:
        raise PlanError(_LIMIT_MESSAGES[resource])


def require_site_change(agency: Agency, changes: dict) -> None:
    """Without the site design feature, layout, fonts and blocks can stay as saved or
    go back to the basic ones, but not change to something else."""
    if _plan(agency)["features"]["siteDesign"]:
        return
    saved = agency.site or {}
    for key, basic in BASIC_SITE.items():
        if key in changes and changes[key] not in (basic, saved.get(key, basic)):
            raise PlanError("This isn't included in your plan")
