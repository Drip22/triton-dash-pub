"""Google Places API (New) — Text Search for local subcontractor sourcing.

Finds real local businesses by trade + location and returns name, phone,
website, city/state, and rating signals. The point (per the operator's strategy) is to
surface LOCAL non-federal firms — the ones who'd actually welcome being handed a
federal job through a broker — not SAM/USAspending incumbents.

Requires GOOGLE_PLACES_API_KEY: a Google Cloud API key with the "Places API
(New)" enabled and billing turned on (there's a generous monthly free tier).
"""
from __future__ import annotations

import requests

TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"

# Only the fields we use — a tight field mask keeps the call in the cheaper SKU.
# nextPageToken is a top-level (not per-place) field — needed for pagination.
FIELD_MASK = ",".join([
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.internationalPhoneNumber",
    "places.websiteUri",
    "places.rating",
    "places.userRatingCount",
    "places.addressComponents",
    "places.businessStatus",
    "nextPageToken",
])


class PlacesError(Exception):
    pass


def _city_state(components: list[dict]) -> tuple[str | None, str | None]:
    """Pull city + 2-letter state out of Google's addressComponents."""
    city = state = None
    for c in components or []:
        types = c.get("types") or []
        if "locality" in types and not city:
            city = c.get("longText")
        elif "administrative_area_level_1" in types and not state:
            state = c.get("shortText")
    if not city:  # fall back to town/sublocality/county for places without a locality
        for c in components or []:
            if any(t in (c.get("types") or [])
                   for t in ("postal_town", "sublocality", "administrative_area_level_2")):
                city = c.get("longText")
                break
    return city, state


def normalize(p: dict) -> dict:
    """Map a raw Places result to our candidate shape. Pure (unit-testable)."""
    city, state = _city_state(p.get("addressComponents"))
    return {
        "name": (p.get("displayName") or {}).get("text"),
        "phone": p.get("nationalPhoneNumber") or p.get("internationalPhoneNumber"),
        "website": p.get("websiteUri"),
        "address": p.get("formattedAddress"),
        "city": city,
        "state": state,
        "rating": p.get("rating"),
        "rating_count": p.get("userRatingCount"),
        "business_status": p.get("businessStatus"),
    }


def search_text_page(query: str, api_key: str, max_results: int = 20, timeout: int = 30,
                     page_token: str | None = None) -> tuple[list[dict], str | None]:
    """Run one Places Text Search page. Returns (normalized candidates, next_page_token).
    Pass `page_token` (from a prior call's return) to fetch the next page of the
    SAME query — this is how "Find 5 more" reaches beyond the first page instead
    of re-fetching the same top results. Raises PlacesError on missing key /
    network / non-200."""
    if not api_key or api_key == "your_api_key_here":
        raise PlacesError("GOOGLE_PLACES_API_KEY not configured")
    body: dict = {"textQuery": query, "maxResultCount": min(max(max_results, 1), 20)}
    if page_token:
        body["pageToken"] = page_token
    try:
        resp = requests.post(
            TEXT_SEARCH_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": FIELD_MASK,
            },
            json=body,
            timeout=timeout,
        )
    except requests.RequestException as e:
        raise PlacesError(f"network error: {e}") from e
    if resp.status_code != 200:
        raise PlacesError(f"HTTP {resp.status_code}: {resp.text[:240]}")
    data = resp.json()
    places = data.get("places") or []
    candidates = [normalize(p) for p in places if (p.get("displayName") or {}).get("text")]
    return candidates, data.get("nextPageToken")


def search_text(query: str, api_key: str, max_results: int = 20, timeout: int = 30) -> list[dict]:
    """Run a Places Text Search. Returns normalized candidate dicts.
    Raises PlacesError on missing key / network / non-200."""
    candidates, _ = search_text_page(query, api_key, max_results=max_results, timeout=timeout)
    return candidates
