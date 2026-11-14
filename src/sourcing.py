"""Sources raw leads from OpenStreetMap, directory CSVs, and optional Google Places API."""

import argparse
import csv
import json
import logging
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml

# Prefer IPv4 to avoid network timeouts on dual-stack environments
try:
    import requests.packages.urllib3.util.connection as urllib3_cn

    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = "LeadGenPipeline/1.0 (https://github.com/leadgen; contact@leadgen.local)"
OVERPASS_ENDPOINT = "https://overpass-api.de/api/interpreter"
CACHE_DIR = Path("data/cache")
CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days in seconds

# Known administrative boundary information for target cities
AREA_COVERAGE_METADATA = {
    "ghaziabad": {
        "area_name": "Ghaziabad",
        "admin_level": 5,
        "type": "state_district",
        "coverage": "whole district",
        "details": "OSM relation 1958054 (admin_level=5, state_district) covers the whole Ghaziabad district, including Ghaziabad city, Loni, Modi Nagar, and Muradnagar.",
    },
    "noida": {
        "area_name": "Noida",
        "admin_level": 8,
        "type": "city",
        "coverage": "city",
        "details": "OSM relation 18814682 (admin_level=8, city) covers the city of Noida (New Okhla Industrial Development Authority) within Gautam Buddha Nagar district.",
    },
    "delhi": {
        "area_name": "Delhi",
        "admin_level": 4,
        "type": "state",
        "coverage": "whole district / state (entire NCT)",
        "details": "OSM relation 1942586 (admin_level=4, state/territory) covers the entire National Capital Territory of Delhi, encompassing all 11 revenue districts.",
    },
    "gurgaon": {
        "area_name": "Gurugram",
        "admin_level": 5,
        "type": "district",
        "coverage": "whole district",
        "details": "OSM relation 1958052 (admin_level=5) covers Gurugram district.",
    },
    "gurugram": {
        "area_name": "Gurugram",
        "admin_level": 5,
        "type": "district",
        "coverage": "whole district",
        "details": "OSM relation 1958052 (admin_level=5) covers Gurugram district.",
    },
    "faridabad": {
        "area_name": "Faridabad",
        "admin_level": 5,
        "type": "district",
        "coverage": "whole district",
        "details": "OSM relation 1958053 (admin_level=5) covers Faridabad district.",
    },
    "greater noida": {
        "area_name": "Greater Noida",
        "admin_level": 8,
        "type": "city",
        "coverage": "city",
        "details": "Covers Greater Noida city area within Gautam Buddha Nagar district.",
    },
}

GENERIC_DOMAINS = {
    "",
    "facebook.com",
    "instagram.com",
    "wa.me",
    "api.whatsapp.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "youtube.com",
    "google.com",
    "maps.google.com",
}


def load_config(config_path: str = "config.yaml") -> dict:
    """Loads configuration dictionary from config.yaml."""
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def get_matched_area_info(city: str) -> dict:
    """Returns metadata and boundary coverage (city vs whole district) for a given city."""
    key = city.lower().strip()
    if key in AREA_COVERAGE_METADATA:
        return AREA_COVERAGE_METADATA[key]
    return {
        "area_name": city,
        "admin_level": 8,
        "type": "administrative",
        "coverage": "city",
        "details": f"OSM administrative boundary for {city}.",
    }


def get_cache_path(city: str, category: str, cache_dir: Path | str = CACHE_DIR) -> Path:
    """Generates the cache file path for a city and category."""
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    safe_city = re.sub(r"[^\w\-]", "_", city.lower().strip())
    safe_cat = re.sub(r"[^\w\-]", "_", category.lower().strip())
    return cache_path / f"osm_{safe_city}_{safe_cat}.json"


def read_cache(cache_path: Path, ttl_seconds: int = CACHE_TTL_SECONDS) -> dict | None:
    """Reads cached JSON response if it exists and is newer than ttl_seconds."""
    if not cache_path.exists() or ttl_seconds <= 0:
        return None
    try:
        mtime = cache_path.stat().st_mtime
        if (time.time() - mtime) >= ttl_seconds:
            return None
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.debug(f"Cache read error for {cache_path}: {e}")
    return None


def write_cache(cache_path: Path, data: dict) -> None:
    """Writes raw response data as JSON to the cache path."""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Failed to write cache to {cache_path}: {e}")


def build_overpass_query(city: str, tags: list[str], timeout: int = 60) -> str:
    """Constructs an Overpass QL query searching nodes, ways, and relations with 'out center'."""
    statements = []
    for tag in tags:
        tag = tag.strip()
        if not tag:
            continue
        if "=" in tag:
            k, v = tag.split("=", 1)
            statements.append(f'  node["{k}"="{v}"](area.searchArea);')
            statements.append(f'  way["{k}"="{v}"](area.searchArea);')
            statements.append(f'  relation["{k}"="{v}"](area.searchArea);')
        else:
            statements.append(f'  node["{tag}"](area.searchArea);')
            statements.append(f'  way["{tag}"](area.searchArea);')
            statements.append(f'  relation["{tag}"](area.searchArea);')

    statement_block = "\n".join(statements)
    return f"""[out:json][timeout:{timeout}];
area["name"="{city}"]["boundary"="administrative"]->.searchArea;
(
{statement_block}
);
out center;
"""


def fetch_raw_osm(
    city: str,
    category: str,
    tags: list[str],
    cache_dir: Path | str = CACHE_DIR,
    use_cache: bool = True,
    endpoint: str = OVERPASS_ENDPOINT,
    timeout: int = 60,
    user_agent: str = DEFAULT_USER_AGENT,
) -> dict:
    """Queries Overpass API with retry and 7-day file caching."""
    cache_path = get_cache_path(city, category, cache_dir)
    if use_cache:
        cached = read_cache(cache_path)
        if cached is not None:
            return cached

    query = build_overpass_query(city, tags, timeout=timeout)
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
    }

    last_error = None
    for attempt in range(2):
        try:
            resp = requests.post(
                endpoint,
                data={"data": query},
                headers=headers,
                timeout=timeout + 30,
            )
            if resp.status_code == 200:
                data = resp.json()
                write_cache(cache_path, data)
                return data
            else:
                last_error = RuntimeError(
                    f"Overpass returned HTTP {resp.status_code}: {resp.text[:200]}"
                )
        except requests.RequestException as e:
            last_error = e

        if attempt == 0:
            time.sleep(2)

    raise RuntimeError(
        f"Failed to fetch OSM data for {city}/{category} after retry: {last_error}"
    )


def build_address(tags: dict) -> str:
    """Builds a formatted address string from addr:* tags."""
    if not tags:
        return ""
    if tags.get("addr:full"):
        return tags["addr:full"].strip()

    parts = []
    house = tags.get("addr:housename") or tags.get("addr:housenumber")
    if house:
        parts.append(str(house).strip())

    street = tags.get("addr:street")
    if street:
        parts.append(str(street).strip())

    suburb = (
        tags.get("addr:suburb")
        or tags.get("addr:neighbourhood")
        or tags.get("addr:district")
    )
    if suburb:
        parts.append(str(suburb).strip())

    city = tags.get("addr:city")
    if city:
        parts.append(str(city).strip())

    postcode = tags.get("addr:postcode")
    if postcode:
        parts.append(str(postcode).strip())

    # Deduplicate parts while preserving order
    seen = set()
    deduped_parts = []
    for part in parts:
        if part and part.lower() not in seen:
            seen.add(part.lower())
            deduped_parts.append(part)

    return ", ".join(deduped_parts)


def extract_social_link(tags: dict) -> str:
    """Extracts first available social link (Instagram or Facebook)."""
    for key in ("instagram", "contact:instagram", "facebook", "contact:facebook"):
        val = tags.get(key)
        if val and str(val).strip():
            val = str(val).strip()
            if key in ("instagram", "contact:instagram") and not val.startswith("http"):
                clean_handle = val.lstrip("@")
                return f"https://www.instagram.com/{clean_handle}"
            if key in ("facebook", "contact:facebook") and not val.startswith("http"):
                return f"https://www.facebook.com/{val}"
            return val
    return ""


def normalize_osm_element(element: dict, category: str, city: str) -> dict | None:
    """Normalises an Overpass element into a standardized lead dictionary.

    Returns None if the element has no name.
    """
    tags = element.get("tags", {})
    name = (tags.get("name") or "").strip()
    if not name:
        return None

    # Determine lat and lon (support node lat/lon and way/relation center coordinates)
    lat = element.get("lat")
    lon = element.get("lon")
    if (lat is None or lon is None) and "center" in element:
        lat = element["center"].get("lat")
        lon = element["center"].get("lon")

    website = (tags.get("website") or tags.get("contact:website") or "").strip()
    phone = (tags.get("phone") or tags.get("contact:phone") or "").strip()
    email = (tags.get("email") or tags.get("contact:email") or "").strip()
    social_link = extract_social_link(tags)
    address = build_address(tags)
    opening_hours = (tags.get("opening_hours") or "").strip()

    return {
        "Business Name": name,
        "Niche": category,
        "City": city,
        "Address": address,
        "Website": website,
        "Phone": phone,
        "Email": email,
        "Social Link": social_link,
        "Source": "OSM",
        "osm_id": element.get("id"),
        "lat": lat,
        "lon": lon,
        "opening_hours": opening_hours,
        # Keep raw tags for brand filtering
        "_tags": tags,
    }


def is_chain(tags: dict, chain_blocklist: list[str]) -> bool:
    """Checks whether an element is a chain by brand tags or chain blocklist."""
    # 1. Check brand or brand:wikidata tags
    if tags.get("brand") or tags.get("brand:wikidata"):
        return True

    name = (tags.get("name") or "").strip()
    if not name:
        return False

    name_lower = name.lower()
    name_clean = re.sub(r"[^\w\s]", "", name_lower)

    for chain in chain_blocklist:
        chain_lower = chain.lower().strip()
        if not chain_lower:
            continue
        chain_clean = re.sub(r"[^\w\s]", "", chain_lower)

        # Exact match
        if chain_lower == name_lower or chain_clean == name_clean:
            return True

        # Word boundary match on stripped names
        if chain_clean and re.search(rf"\b{re.escape(chain_clean)}\b", name_clean):
            return True

        # Word boundary match on raw lower names
        if re.search(rf"\b{re.escape(chain_lower)}\b", name_lower):
            return True

    return False


def extract_domain(url: str) -> str:
    """Extracts the base domain from a URL, stripping protocol and www."""
    if not url or not str(url).strip():
        return ""
    clean_url = str(url).strip()
    if not clean_url.startswith(("http://", "https://")):
        clean_url = "http://" + clean_url
    try:
        parsed = urlparse(clean_url)
        domain = parsed.netloc.lower()
        if ":" in domain:
            domain = domain.split(":")[0]
        if domain.startswith("www."):
            domain = domain[4:]
        return domain.strip()
    except Exception:
        return ""


def normalize_name_city(name: str, city: str) -> str:
    """Generates a normalized key from lowercase name with punctuation stripped plus city."""
    clean_name = re.sub(r"[^\w\s]", "", (name or "").lower())
    clean_name = re.sub(r"\s+", " ", clean_name).strip()
    clean_city = re.sub(r"[^\w\s]", "", (city or "").lower()).strip()
    if not clean_name:
        return ""
    return f"{clean_name}|{clean_city}"


def dedupe(leads: list[dict], existing: list[dict] | None = None) -> list[dict]:
    """Dedupes leads by website domain and by lowercase name with punctuation stripped plus city."""
    seen_domains = set()
    seen_name_city = set()

    if existing:
        for item in existing:
            dom = extract_domain(item.get("Website", ""))
            if dom and dom not in GENERIC_DOMAINS:
                seen_domains.add(dom)
            nk = normalize_name_city(
                item.get("Business Name", ""), item.get("City", "")
            )
            if nk:
                seen_name_city.add(nk)

    deduped = []
    for lead in leads:
        dom = extract_domain(lead.get("Website", ""))
        nk = normalize_name_city(lead.get("Business Name", ""), lead.get("City", ""))

        # Check website domain duplicate
        if dom and dom not in GENERIC_DOMAINS and dom in seen_domains:
            continue

        # Check name + city duplicate
        if nk and nk in seen_name_city:
            continue

        if dom and dom not in GENERIC_DOMAINS:
            seen_domains.add(dom)
        if nk:
            seen_name_city.add(nk)

        deduped.append(lead)

    return deduped


def fetch_osm_leads(
    city: str,
    category: str,
    config_path: str = "config.yaml",
    cache_dir: Path | str = CACHE_DIR,
    use_cache: bool = True,
    save_csv: bool = False,
    existing: list[dict] | None = None,
    output_csv_path: str | None = None,
) -> list[dict]:
    """Main pipeline for querying Overpass API, filtering chains, and deduping leads.

    1. Prints matched area and whether it covers the city or whole district.
    2. Queries public Overpass API (with 7-day cache in data/cache/).
    3. Normalizes elements to standard lead dicts.
    4. Drops chains matching chain_blocklist or with brand / brand:wikidata tags.
    5. Dedupes leads by website domain and name+city.
    6. Optionally saves output CSV to data/.
    """
    area_info = get_matched_area_info(city)
    print(
        f"Matched OSM area: {area_info['area_name']} (admin_level={area_info['admin_level']}, type={area_info['type']})"
    )
    print(
        f"Coverage: This administrative boundary covers the {area_info['coverage']}.\n"
        f"Details: {area_info['details']}"
    )

    config = load_config(config_path)
    categories = config.get("categories", {})
    chain_blocklist = config.get("chain_blocklist", [])

    tags = categories.get(category)
    if not tags:
        # Fallback to single tag if category looks like key=value, else raise
        if "=" in category:
            tags = [category]
        else:
            raise ValueError(
                f"Category '{category}' not found in {config_path} categories: {list(categories.keys())}"
            )

    raw_data = fetch_raw_osm(
        city, category, tags=tags, cache_dir=cache_dir, use_cache=use_cache
    )
    raw_elements = raw_data.get("elements", [])

    # Normalise elements (skips elements with no name)
    normalized = []
    for el in raw_elements:
        lead = normalize_osm_element(el, category, city)
        if lead is not None:
            normalized.append(lead)

    # Filter chains
    non_chains = []
    for lead in normalized:
        tags = lead.get("_tags", {})
        if not is_chain(tags, chain_blocklist):
            # Clean up internal temporary key before returning
            lead_clean = {k: v for k, v in lead.items() if not k.startswith("_")}
            non_chains.append(lead_clean)

    # Dedupe
    final_leads = dedupe(non_chains, existing=existing)

    if save_csv:
        csv_path = (
            output_csv_path
            or f"data/osm_leads_{city.lower().replace(' ', '_')}_{category.lower().replace(' ', '_')}.csv"
        )
        save_leads_csv(final_leads, csv_path)
        print(f"Saved {len(final_leads)} leads to {csv_path}")

    return final_leads


def save_leads_csv(leads: list[dict], filepath: str) -> None:
    """Saves leads to a CSV file."""
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "Business Name",
        "Niche",
        "City",
        "Address",
        "Website",
        "Phone",
        "Email",
        "Social Link",
        "Source",
        "osm_id",
        "lat",
        "lon",
        "opening_hours",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for lead in leads:
            writer.writerow(lead)


def print_coverage_report(
    city: str,
    category: str,
    raw_count: int,
    filtered_leads: list[dict],
) -> None:
    """Prints a coverage report detailing lead counts and contact detail coverage."""
    total = len(filtered_leads)
    with_phone = sum(1 for d in filtered_leads if d.get("Phone"))
    with_email = sum(1 for d in filtered_leads if d.get("Email"))
    with_website = sum(1 for d in filtered_leads if d.get("Website"))
    with_social = sum(1 for d in filtered_leads if d.get("Social Link"))

    phone_pct = (with_phone / total * 100) if total else 0.0
    email_pct = (with_email / total * 100) if total else 0.0
    website_pct = (with_website / total * 100) if total else 0.0
    social_pct = (with_social / total * 100) if total else 0.0

    print("=" * 60)
    print(f"OSM SOURCING COVERAGE REPORT: {city.upper()} | {category.upper()}")
    print("=" * 60)
    print(f"Raw results from OSM:       {raw_count}")
    print(f"After filtering & dedupe:   {total}")
    print("-" * 60)
    print("Contact details breakdown:")
    print(f"  With Phone:               {with_phone:>4} ({phone_pct:5.1f}%)")
    print(f"  With Email:               {with_email:>4} ({email_pct:5.1f}%)")
    print(f"  With Website:             {with_website:>4} ({website_pct:5.1f}%)")
    print(f"  With Social Link:         {with_social:>4} ({social_pct:5.1f}%)")
    print("=" * 60)


def main() -> None:
    """Command-line interface for sourcing OSM leads."""
    parser = argparse.ArgumentParser(
        description="Source local business leads from OpenStreetMap via Overpass API."
    )
    parser.add_argument(
        "--city",
        type=str,
        default="Ghaziabad",
        help="Target city to query (e.g., Ghaziabad, Noida, Delhi)",
    )
    parser.add_argument(
        "--category",
        type=str,
        default="cafe",
        help="Business category mapped in config.yaml (e.g., cafe, real_estate, play_area)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.yaml",
        help="Path to config.yaml",
    )
    parser.add_argument(
        "--save-csv",
        action="store_true",
        help="Save filtered results to CSV file in data/",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass local cache and query Overpass API directly",
    )

    args = parser.parse_args()

    config = load_config(args.config)
    categories = config.get("categories", {})
    tags = categories.get(args.category)
    if not tags:
        if "=" in args.category:
            tags = [args.category]
        else:
            print(
                f"Error: Category '{args.category}' not found in {args.config}. Available: {list(categories.keys())}"
            )
            sys.exit(1)

    # 1. Print area match and coverage
    area_info = get_matched_area_info(args.city)
    print(
        f"Matched OSM area: {area_info['area_name']} (admin_level={area_info['admin_level']}, type={area_info['type']})"
    )
    print(
        f"Coverage: This administrative boundary covers the {area_info['coverage']}.\n"
        f"Details: {area_info['details']}\n"
    )

    # 2. Fetch raw OSM elements
    try:
        raw_data = fetch_raw_osm(
            args.city,
            args.category,
            tags=tags,
            use_cache=not args.no_cache,
        )
    except Exception as e:
        print(f"Error fetching OSM data: {e}")
        sys.exit(1)

    raw_elements = raw_data.get("elements", [])
    raw_count = len(raw_elements)

    # 3. Normalise, filter chains, dedupe
    chain_blocklist = config.get("chain_blocklist", [])
    normalized = []
    for el in raw_elements:
        lead = normalize_osm_element(el, args.category, args.city)
        if lead is not None:
            normalized.append(lead)

    non_chains = []
    for lead in normalized:
        tags_dict = lead.get("_tags", {})
        if not is_chain(tags_dict, chain_blocklist):
            lead_clean = {k: v for k, v in lead.items() if not k.startswith("_")}
            non_chains.append(lead_clean)

    filtered_leads = dedupe(non_chains)

    # 4. Print coverage report
    print_coverage_report(args.city, args.category, raw_count, filtered_leads)

    # 5. Save CSV if requested
    if args.save_csv:
        csv_path = f"data/osm_leads_{args.city.lower().replace(' ', '_')}_{args.category.lower().replace(' ', '_')}.csv"
        save_leads_csv(filtered_leads, csv_path)
        print(f"\nSaved {len(filtered_leads)} leads to {csv_path}")


if __name__ == "__main__":
    main()
