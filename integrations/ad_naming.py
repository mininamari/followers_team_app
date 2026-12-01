from __future__ import annotations

import re

REGION_PROFILE_FALLBACKS = {
    "arab": "novakid_mena",
    "cz": "novakid_czech",
    "de": "novakid_de",
    "es": "novakidespana",
    "fr": "novakid_france",
    "global": "novakid_global",
    "he": "novakid_israel",
    "il": "novakid_israel",
    "it": "novakiditalia",
    "jp": "novakid_jp",
    "kr": "novakid_korea",
    "pl": "novakidpolska",
    "ro": "novakid_romania",
    "school": "novakid_english",
    "tr": "novakidturkiye",
    "ww": "novakid_global",
}
REGION_PROFILE_RE = re.compile(r"\br:([a-z0-9_-]+)\s*-\s*@?(novakid[a-z0-9_.]*)\b", re.IGNORECASE)
REGION_CODE_RE = re.compile(r"\[r:([a-z0-9_-]+)\]", re.IGNORECASE)


def region_profile_from_ad_names(*names: object) -> tuple[str, str | None] | None:
    for value in names:
        text = str(value or "").strip()
        explicit = REGION_PROFILE_RE.search(text)
        if explicit:
            return explicit.group(1).lower(), explicit.group(2).lower()
    for value in names:
        region = REGION_CODE_RE.search(str(value or ""))
        if region:
            region_code = region.group(1).lower()
            return region_code, REGION_PROFILE_FALLBACKS.get(region_code)
    return None


def profile_from_ad_names(*names: object) -> str | None:
    """Resolve a Novakid Instagram username from the ad naming convention."""
    match = region_profile_from_ad_names(*names)
    return match[1] if match else None


def publication_candidates(name: object, media_id: object = None) -> list[str]:
    """Keep exact names first; allow an explicit trailing _<ID> or leading <ID>_."""
    text = str(name or "").strip()
    suffix = re.fullmatch(r".+_(\d+)", text)
    prefix = re.fullmatch(r"(\d+)_.+", text)
    values = [
        text,
        suffix.group(1) if suffix else "",
        prefix.group(1) if prefix else "",
        str(media_id or "").strip(),
    ]
    return list(dict.fromkeys(value for value in values if value))


def is_ba_campaign(name: object) -> bool:
    return bool(re.search(r"(?:^|[\[\s])a:ba(?=$|[\]_\s-])", str(name or ""), re.I))


def is_partnership_ad(name: object) -> bool:
    return "partnership" in str(name or "").casefold()


def growth_channel(campaign_name: object, ad_name: object) -> str:
    """Exclusive budgets; partnership ads never contribute follows or spend."""
    if is_partnership_ad(ad_name):
        return "partnership"
    if is_ba_campaign(campaign_name):
        return "ba"
    if re.search(r"\[c:smm\]", str(campaign_name or ""), re.I):
        return "smm"
    return "paid_social"
