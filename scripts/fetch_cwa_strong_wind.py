#!/usr/bin/env python3
"""Sync the official CWA land strong-wind CAP data for township mapping.

A successful empty response is published as an empty info list to clear expired
alerts. Failed or malformed responses never overwrite the last known-good file.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from pathlib import Path

API_KEY = os.environ.get("CWA_API_KEY", "").strip()
if not API_KEY:
    raise SystemExit("ERROR: GitHub Actions secret CWA_API_KEY is missing.")

TZ = timezone(timedelta(hours=8))
ENDPOINT = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/W-C0033-006"
OUTPUT = Path("data/cwa-W-C0033-006.json")


def parse_time(value):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    except ValueError:
        return None


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def get_area_entries(info):
    areas = as_list(info.get("area") or info.get("Area") or info.get("areas"))
    result = []
    for area in areas:
        if not isinstance(area, dict):
            continue
        name = str(area.get("areaDesc") or area.get("areaDescName") or area.get("name") or "").strip()
        geocode = area.get("geocode") or area.get("Geocode") or {}
        if isinstance(geocode, list):
            geocode = next((x for x in geocode if isinstance(x, dict) and
                            "Taiwan_Geocode_103" in str(x.get("valueName", ""))),
                           geocode[0] if geocode else {})
        code = str(geocode.get("value") or geocode.get("Value") or "").strip() if isinstance(geocode, dict) else ""
        if name:
            result.append((name, code))
    return result


def fetch_payload():
    query = urllib.parse.urlencode({"Authorization": API_KEY, "format": "JSON"})
    url = ENDPOINT + "?" + query
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "XuanWeather-StrongWind-Sync/1.0", "Accept": "application/json"},
    )
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
            payload = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(payload, dict) or str(payload.get("success", "true")).lower() == "false" or payload.get("error"):
                raise ValueError("CWA API returned an error response")
            return payload
        except (urllib.error.URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"CWA W-C0033-006 request failed after 3 attempts: {type(last_error).__name__}")


payload = fetch_payload()
records = payload.get("records") or (payload.get("result") or {}).get("records")
if not isinstance(records, dict):
    # CAP-style API mirrors may expose alert.info instead of records.info.
    alert = payload.get("alert") or payload.get("Alert") or {}
    infos = alert.get("info") if isinstance(alert, dict) else None
    if infos is None:
        raise SystemExit("ERROR: CWA response has no records/info or alert/info; preserving old file.")
    records = {"info": infos}

info_value = records.get("info") or records.get("Info")
if info_value is None:
    raise SystemExit("ERROR: CWA response has no records.info field; preserving old file.")
infos = as_list(info_value)
now = datetime.now(TZ)
active = []
for item in infos:
    if not isinstance(item, dict):
        continue
    event = str(item.get("event") or item.get("Event") or "")
    headline = str(item.get("headline") or item.get("Headline") or "")
    description = str(item.get("description") or item.get("Description") or "")
    if "強風" not in " ".join((event, headline, description)):
        continue
    if str(item.get("status") or payload.get("status") or "Actual").lower() not in ("actual", "test"):
        continue
    if str(item.get("msgType") or payload.get("msgType") or "").lower() == "cancel":
        continue

    start = parse_time(item.get("effective") or item.get("onset"))
    end = parse_time(item.get("expires"))
    # CAP effective/onset/expires are required to safely decide whether a warning is current.
    if start is None or end is None or not (start <= now < end):
        continue

    areas = get_area_entries(item)
    if not areas:
        # Do not publish a current-looking alert that cannot produce township polygons.
        print(f"Skipping current strong-wind info without township area entries: {headline}")
        continue
    active.append(item)

# Keep the original CWA response shape expected by the website's CAP parser.
output_payload = deepcopy(payload)
if not isinstance(output_payload.get("records"), dict):
    output_payload["records"] = {}
output_payload["records"]["info"] = active
output_payload["syncMeta"] = {
    "source": "CWA Open Data W-C0033-006",
    "fetchedAt": now.isoformat(timespec="seconds"),
    "receivedInfoCount": len(infos),
    "activeInfoCount": len(active),
    "activeTownshipAreaCount": sum(len(get_area_entries(x)) for x in active),
}

OUTPUT.parent.mkdir(parents=True, exist_ok=True)
tmp = OUTPUT.with_suffix(".json.tmp")
tmp.write_text(json.dumps(output_payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
tmp.replace(OUTPUT)

print(f"Fetched W-C0033-006 info records: {len(infos)}")
print(f"Current active strong-wind CAP records: {len(active)}")
print(f"Current township area entries: {output_payload['syncMeta']['activeTownshipAreaCount']}")
print(f"Updated {OUTPUT}; old expired CAP records were not retained.")
