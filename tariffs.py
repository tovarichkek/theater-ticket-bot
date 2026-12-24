import json


def attendees(request) -> list[tuple[str, str, bool]]:
    rows = request["attendees"] if "attendees" in request.keys() else json.loads(request["attendees_json"])
    legacy_discount = "membership_confirmed" in request.keys() and bool(request["membership_confirmed"])
    return [(row[0], row[1], bool(row[2]) if len(row) > 2 else legacy_discount) for row in rows]


def requested_discounts(request) -> list[int]:
    return [index for index, (_, _, discount) in enumerate(attendees(request), 1) if discount]


def saved_tariff_review(request) -> dict | None:
    stored = request["tariff_review_json"] if "tariff_review_json" in request.keys() else None
    return json.loads(stored) if stored is not None else None


def has_tariffs(request) -> bool:
    return "member_price" in request.keys() and request["member_price"] is not None and request["regular_price"] is not None


def tariff_total(request, discounted: list[int]) -> int:
    member, regular = request["member_price"], request["regular_price"]
    return len(discounted) * member + (request["quantity"] - len(discounted)) * regular


def requested_total(request) -> int:
    old_price = request["unit_price"] if "unit_price" in request.keys() else None
    if old_price is not None:
        return old_price * request["quantity"]
    return tariff_total(request, requested_discounts(request))
