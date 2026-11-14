"""Tests for OpenStreetMap sourcing module."""

import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import pytest
import requests

from src.sourcing import (
    build_address,
    build_overpass_query,
    dedupe,
    extract_domain,
    extract_social_link,
    fetch_osm_leads,
    fetch_raw_osm,
    get_matched_area_info,
    is_chain,
    normalize_name_city,
    normalize_osm_element,
    read_cache,
    write_cache,
)


@pytest.fixture
def overpass_fixture_json() -> dict:
    """Fixture containing diverse Overpass API element types and edge cases."""
    return {
        "version": 0.6,
        "generator": "Overpass API",
        "elements": [
            # 1. Valid independent node cafe with complete details
            {
                "type": "node",
                "id": 1001,
                "lat": 28.6692,
                "lon": 77.4304,
                "tags": {
                    "name": "The Reader's Cafe",
                    "amenity": "cafe",
                    "addr:housenumber": "B-12",
                    "addr:street": "RDC Raj Nagar",
                    "addr:city": "Ghaziabad",
                    "addr:postcode": "201002",
                    "phone": "+91 120 4123456",
                    "email": "info@readerscafe.com",
                    "website": "https://readerscafe.com",
                    "instagram": "@readerscafe_gzb",
                    "opening_hours": "10:00-23:00",
                },
            },
            # 2. Way cafe with center coordinates and contact:* tags
            {
                "type": "way",
                "id": 2002,
                "center": {"lat": 28.6710, "lon": 77.4320},
                "tags": {
                    "name": "Artisan Coffee Roasters",
                    "amenity": "cafe",
                    "addr:housename": "Shop 4, Ground Floor",
                    "addr:street": "Sector 14",
                    "addr:suburb": "Kaushambi",
                    "addr:city": "Ghaziabad",
                    "contact:phone": "0120 9876543",
                    "contact:website": "http://artisancoffee.in/menu",
                    "contact:facebook": "https://www.facebook.com/artisancoffeegzb",
                    "opening_hours": "09:00-22:00",
                },
            },
            # 3. Missing name - must be skipped
            {
                "type": "node",
                "id": 1003,
                "lat": 28.6650,
                "lon": 77.4200,
                "tags": {
                    "amenity": "cafe",
                    "phone": "9999999999",
                },
            },
            # 4. Chain by name in chain_blocklist (Starbucks)
            {
                "type": "node",
                "id": 1004,
                "lat": 28.6600,
                "lon": 77.4100,
                "tags": {
                    "name": "Starbucks Coffee",
                    "amenity": "cafe",
                    "website": "https://www.starbucks.in",
                },
            },
            # 5. Chain with brand tag
            {
                "type": "node",
                "id": 1005,
                "lat": 28.6550,
                "lon": 77.4050,
                "tags": {
                    "name": "Airport Lounge Cafe",
                    "brand": "Barista",
                    "amenity": "cafe",
                },
            },
            # 6. Chain with brand:wikidata tag
            {
                "type": "node",
                "id": 1006,
                "lat": 28.6500,
                "lon": 77.4000,
                "tags": {
                    "name": "CCD Express",
                    "brand:wikidata": "Q37158",
                    "amenity": "cafe",
                },
            },
            # 7. Duplicate by domain of #1 (readerscafe.com)
            {
                "type": "node",
                "id": 1007,
                "lat": 28.6800,
                "lon": 77.4500,
                "tags": {
                    "name": "The Reader's Cafe - Vaishali",
                    "amenity": "cafe",
                    "website": "http://www.readerscafe.com/vaishali",
                },
            },
            # 8. Duplicate by normalized name + city of #2 (Artisan Coffee Roasters in Ghaziabad)
            {
                "type": "node",
                "id": 1008,
                "lat": 28.6715,
                "lon": 77.4325,
                "tags": {
                    "name": "Artisan Coffee Roasters!",
                    "amenity": "cafe",
                    "addr:city": "Ghaziabad",
                },
            },
        ],
    }


# ============================================================================
# 1. NORMALISATION TESTS
# ============================================================================


def test_normalize_osm_element_complete(overpass_fixture_json):
    """Test full normalization of node element with all tags."""
    node_el = overpass_fixture_json["elements"][0]
    lead = normalize_osm_element(node_el, category="cafe", city="Ghaziabad")

    assert lead is not None
    assert lead["Business Name"] == "The Reader's Cafe"
    assert lead["Niche"] == "cafe"
    assert lead["City"] == "Ghaziabad"
    assert lead["Address"] == "B-12, RDC Raj Nagar, Ghaziabad, 201002"
    assert lead["Website"] == "https://readerscafe.com"
    assert lead["Phone"] == "+91 120 4123456"
    assert lead["Email"] == "info@readerscafe.com"
    assert lead["Social Link"] == "https://www.instagram.com/readerscafe_gzb"
    assert lead["Source"] == "OSM"
    assert lead["osm_id"] == 1001
    assert lead["lat"] == 28.6692
    assert lead["lon"] == 77.4304
    assert lead["opening_hours"] == "10:00-23:00"


def test_normalize_osm_element_way_with_center(overpass_fixture_json):
    """Test way element normalization with center coordinates and contact tags."""
    way_el = overpass_fixture_json["elements"][1]
    lead = normalize_osm_element(way_el, category="cafe", city="Ghaziabad")

    assert lead is not None
    assert lead["Business Name"] == "Artisan Coffee Roasters"
    assert lead["lat"] == 28.6710
    assert lead["lon"] == 77.4320
    assert lead["Phone"] == "0120 9876543"
    assert lead["Website"] == "http://artisancoffee.in/menu"
    assert lead["Social Link"] == "https://www.facebook.com/artisancoffeegzb"
    assert (
        lead["Address"]
        == "Shop 4, Ground Floor, Sector 14, Kaushambi, Ghaziabad"
    )


def test_normalize_osm_element_missing_name_skipped(overpass_fixture_json):
    """Elements without name tag must return None (skipped)."""
    anon_el = overpass_fixture_json["elements"][2]
    lead = normalize_osm_element(anon_el, category="cafe", city="Ghaziabad")
    assert lead is None

    # Empty name string also skipped
    blank_el = {"type": "node", "id": 999, "tags": {"name": "   ", "amenity": "cafe"}}
    assert normalize_osm_element(blank_el, "cafe", "Ghaziabad") is None


def test_build_address():
    """Verify address construction from addr:* tags and addr:full precedence."""
    # Complete addr tags
    tags1 = {
        "addr:housenumber": "15",
        "addr:street": "Main Road",
        "addr:suburb": "Indirapuram",
        "addr:city": "Ghaziabad",
        "addr:postcode": "201014",
    }
    assert build_address(tags1) == "15, Main Road, Indirapuram, Ghaziabad, 201014"

    # Precedence of addr:full
    tags2 = {
        "addr:full": "Plot 5, Sector 62, Noida, UP",
        "addr:street": "Sector 62",
    }
    assert build_address(tags2) == "Plot 5, Sector 62, Noida, UP"

    # Empty tags
    assert build_address({}) == ""


def test_extract_social_link():
    """Verify Instagram and Facebook URL formatting and precedence."""
    # Handle without URL
    assert (
        extract_social_link({"instagram": "@my_cafe"})
        == "https://www.instagram.com/my_cafe"
    )
    # Direct URL
    assert (
        extract_social_link({"facebook": "https://facebook.com/mycafe"})
        == "https://facebook.com/mycafe"
    )
    # contact:instagram
    assert (
        extract_social_link({"contact:instagram": "coffee_shoppe"})
        == "https://www.instagram.com/coffee_shoppe"
    )
    # Empty
    assert extract_social_link({}) == ""


# ============================================================================
# 2. CHAIN FILTERING TESTS
# ============================================================================


def test_chain_filtering_by_blocklist_name():
    """Test filtering out chain names in blocklist (case-insensitive)."""
    blocklist = [
        "Starbucks",
        "Cafe Coffee Day",
        "Barista",
        "Costa",
        "Third Wave Coffee",
        "Blue Tokai",
        "Chaayos",
        "Haldiram's",
        "McDonald's",
        "Domino's",
        "KFC",
        "Burger King",
        "Subway",
        "Theobroma",
    ]

    # Exact matches
    assert is_chain({"name": "Starbucks"}, blocklist) is True
    assert is_chain({"name": "starbucks"}, blocklist) is True
    assert is_chain({"name": "THEOBROMA"}, blocklist) is True

    # Punctuation variations and suffixes
    assert is_chain({"name": "Starbucks Coffee"}, blocklist) is True
    assert is_chain({"name": "Haldiram's Sweets & Restaurant"}, blocklist) is True
    assert is_chain({"name": "Haldirams"}, blocklist) is True
    assert is_chain({"name": "Domino's Pizza"}, blocklist) is True
    assert is_chain({"name": "Costa Coffee India"}, blocklist) is True
    assert is_chain({"name": "Cafe Coffee Day - Express"}, blocklist) is True


def test_chain_filtering_by_brand_tags():
    """Any element with brand or brand:wikidata tag must be flagged as a chain."""
    blocklist = ["Starbucks"]

    # Even if name does not match blocklist, brand tag triggers drop
    assert is_chain({"name": "Local Express", "brand": "Barista"}, blocklist) is True
    assert (
        is_chain({"name": "Highway Cafe", "brand:wikidata": "Q12345"}, blocklist)
        is True
    )


def test_chain_filtering_independent_business_kept():
    """Independent businesses should not match chain blocklist."""
    blocklist = ["Starbucks", "Barista", "Costa"]
    assert is_chain({"name": "Blueberry Cafe"}, blocklist) is False
    assert is_chain({"name": "Chai Point local spot"}, blocklist) is False
    assert is_chain({"name": "Star Library & Cafe"}, blocklist) is False


# ============================================================================
# 3. DEDUPE TESTS
# ============================================================================


def test_dedupe_by_website_domain():
    """Leads sharing the same domain are deduplicated to the first occurrence."""
    leads = [
        {
            "Business Name": "Cafe Alfa",
            "City": "Ghaziabad",
            "Website": "https://www.alfa-cafe.com/home",
        },
        {
            "Business Name": "Alfa Cafe Express",
            "City": "Ghaziabad",
            "Website": "http://alfa-cafe.com/about",
        },
        {
            "Business Name": "Beta Cafe",
            "City": "Ghaziabad",
            "Website": "https://betacafe.in",
        },
    ]

    result = dedupe(leads)
    assert len(result) == 2
    assert result[0]["Business Name"] == "Cafe Alfa"
    assert result[1]["Business Name"] == "Beta Cafe"


def test_dedupe_by_normalized_name_and_city():
    """Leads with the same lowercase name with punctuation stripped and same city are deduped."""
    leads = [
        {"Business Name": "Coffee & More!", "City": "Ghaziabad", "Website": ""},
        {"Business Name": "coffee more", "City": "Ghaziabad", "Website": ""},
        # Same name in different city is NOT deduped
        {"Business Name": "Coffee & More", "City": "Noida", "Website": ""},
    ]

    result = dedupe(leads)
    assert len(result) == 2
    assert result[0]["City"] == "Ghaziabad"
    assert result[1]["City"] == "Noida"


def test_dedupe_with_existing_leads():
    """New leads colliding with existing leads must be dropped."""
    existing = [
        {"Business Name": "Old Cafe", "City": "Ghaziabad", "Website": "https://oldcafe.com"},
        {"Business Name": "Historic Tea House", "City": "Noida", "Website": ""},
    ]
    new_leads = [
        # Collides on domain
        {"Business Name": "Old Cafe New Branch", "City": "Ghaziabad", "Website": "http://www.oldcafe.com/menu"},
        # Collides on normalized name + city
        {"Business Name": "Historic Tea House!", "City": "Noida", "Website": "https://newtea.com"},
        # Brand new lead
        {"Business Name": "Fresh Brew", "City": "Ghaziabad", "Website": "https://freshbrew.com"},
    ]

    result = dedupe(new_leads, existing=existing)
    assert len(result) == 1
    assert result[0]["Business Name"] == "Fresh Brew"


def test_extract_domain():
    """Verify domain extraction and stripping."""
    assert extract_domain("https://www.example.com/path?arg=1") == "example.com"
    assert extract_domain("http://sub.example.com:8080/") == "sub.example.com"
    assert extract_domain("example.com") == "example.com"
    assert extract_domain("") == ""


def test_normalize_name_city():
    """Verify punctuation stripping and lowercasing for name+city keys."""
    assert normalize_name_city("Cafe, Coffee & Tea!", "Ghaziabad") == "cafe coffee tea|ghaziabad"
    assert normalize_name_city("  The  Roastery  ", " Noida ") == "the roastery|noida"
    assert normalize_name_city("", "Delhi") == ""


# ============================================================================
# 4. CACHING AND API TESTS (MOCKED WITH CREATE_AUTOSPEC)
# ============================================================================


def test_cache_write_and_read(tmp_path):
    """Test raw response caching to disk and expiration handling."""
    cache_file = tmp_path / "test_cache.json"
    data = {"elements": [{"id": 1, "tags": {"name": "Test"}}]}

    # Write cache
    write_cache(cache_file, data)
    assert cache_file.exists()

    # Set modified time to 2 hours (7200 seconds) in the past
    past_time = time.time() - 7200
    os.utime(cache_file, (past_time, past_time))

    # 1 hour TTL (3600s): expired, should return None
    assert read_cache(cache_file, ttl_seconds=3600) is None

    # 24 hours TTL (86400s): valid, should return data
    assert read_cache(cache_file, ttl_seconds=86400) == data

    # ttl_seconds=0: always expired, should return None
    assert read_cache(cache_file, ttl_seconds=0) is None


def test_fetch_raw_osm_uses_cache_without_network_call(tmp_path, overpass_fixture_json):
    """When a valid cache exists, requests.post must NOT be called."""
    # Pre-populate cache
    cache_path = tmp_path / "osm_ghaziabad_cafe.json"
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(overpass_fixture_json, f)

    # Create autospec mock for requests.post
    mock_post = create_autospec(requests.post)

    with patch("src.sourcing.requests.post", mock_post):
        result = fetch_raw_osm(
            city="Ghaziabad",
            category="cafe",
            tags=["amenity=cafe"],
            cache_dir=tmp_path,
            use_cache=True,
        )

    # API was NOT called
    assert mock_post.call_count == 0
    assert len(result["elements"]) == len(overpass_fixture_json["elements"])


def test_fetch_raw_osm_calls_api_when_no_cache(tmp_path, overpass_fixture_json):
    """When cache is missing, requests.post is called with valid parameters and result cached."""
    mock_post = create_autospec(requests.post)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = overpass_fixture_json
    mock_post.return_value = mock_resp

    with patch("src.sourcing.requests.post", mock_post):
        result = fetch_raw_osm(
            city="Ghaziabad",
            category="cafe",
            tags=["amenity=cafe"],
            cache_dir=tmp_path,
            use_cache=True,
        )

    # Verify requests.post was called once with data and headers
    assert mock_post.call_count == 1
    args, kwargs = mock_post.call_args
    assert "data" in kwargs
    assert "headers" in kwargs
    assert "User-Agent" in kwargs["headers"]
    assert "timeout" in kwargs

    # Verify result was written to cache file
    cache_file = tmp_path / "osm_ghaziabad_cafe.json"
    assert cache_file.exists()


def test_fetch_raw_osm_retries_once_on_failure(tmp_path, overpass_fixture_json):
    """If the first API call raises an exception, it should retry once and succeed."""
    mock_post = create_autospec(requests.post)

    # First call fails, second call succeeds
    mock_success = MagicMock()
    mock_success.status_code = 200
    mock_success.json.return_value = overpass_fixture_json

    mock_post.side_effect = [
        requests.exceptions.ConnectionError("Connection timed out"),
        mock_success,
    ]

    with patch("src.sourcing.requests.post", mock_post), patch("time.sleep", return_value=None):
        result = fetch_raw_osm(
            city="Ghaziabad",
            category="cafe",
            tags=["amenity=cafe"],
            cache_dir=tmp_path,
            use_cache=False,
        )

    assert mock_post.call_count == 2
    assert result == overpass_fixture_json


def test_fetch_osm_leads_full_pipeline(tmp_path, overpass_fixture_json):
    """End-to-end test of fetch_osm_leads verifying normalization, chain filtering, dedupe, and CSV."""
    # Write a test config.yaml
    config_file = tmp_path / "config.yaml"
    config_data = {
        "categories": {
            "cafe": ["amenity=cafe"],
        },
        "chain_blocklist": [
            "Starbucks",
            "Cafe Coffee Day",
            "Barista",
            "Costa",
        ],
    }
    with open(config_file, "w", encoding="utf-8") as f:
        import yaml

        yaml.dump(config_data, f)

    # Pre-write raw cache
    cache_file = tmp_path / "osm_ghaziabad_cafe.json"
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump(overpass_fixture_json, f)

    csv_output = tmp_path / "leads_out.csv"

    mock_post = create_autospec(requests.post)
    with patch("src.sourcing.requests.post", mock_post):
        leads = fetch_osm_leads(
            city="Ghaziabad",
            category="cafe",
            config_path=str(config_file),
            cache_dir=tmp_path,
            use_cache=True,
            save_csv=True,
            output_csv_path=str(csv_output),
        )

    # Out of 8 fixture elements:
    # 1: Valid (kept)
    # 2: Valid (kept)
    # 3: Missing name (skipped)
    # 4: Chain by name "Starbucks" (dropped)
    # 5: Chain by brand "Barista" (dropped)
    # 6: Chain by brand:wikidata (dropped)
    # 7: Duplicate domain of #1 (dropped by dedupe)
    # 8: Duplicate name+city of #2 (dropped by dedupe)
    # Expected remaining: 2 leads!
    assert len(leads) == 2
    assert leads[0]["Business Name"] == "The Reader's Cafe"
    assert leads[1]["Business Name"] == "Artisan Coffee Roasters"

    # Verify CSV was written
    assert csv_output.exists()
    content = csv_output.read_text(encoding="utf-8")
    assert "The Reader's Cafe" in content
    assert "Artisan Coffee Roasters" in content
    assert "Starbucks" not in content


# ============================================================================
# 5. AREA COVERAGE TESTS
# ============================================================================


def test_matched_area_coverage_reporting():
    """Verify that area coverage reporting identifies city vs whole district."""
    gzb = get_matched_area_info("Ghaziabad")
    assert gzb["coverage"] == "whole district"
    assert gzb["admin_level"] == 5

    noida = get_matched_area_info("Noida")
    assert noida["coverage"] == "city"
    assert noida["admin_level"] == 8

    delhi = get_matched_area_info("Delhi")
    assert "district" in delhi["coverage"] or "state" in delhi["coverage"]
    assert delhi["admin_level"] == 4
