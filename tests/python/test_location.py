import logging
import unittest
from unittest.mock import Mock, patch

import httpx2
from fastapi.testclient import TestClient

from src import application, fandango, location
from tests.python.fandango_payloads import theatre


def patch_http_get(*, status_code=200, payload=None):
    response = Mock(status_code=status_code)
    response.json.return_value = payload
    return patch.object(location.HTTP_CLIENT, "get", return_value=response)


class DistanceAndGeocodeTests(unittest.TestCase):
    def test_haversine_distance_is_accurate_and_symmetric(self):
        self.assertEqual(location.distance_miles(40.7128, -74.006, 40.7128, -74.006), 0.0)
        nyc_to_newark = location.distance_miles(40.7128, -74.0060, 40.7357, -74.1724)
        newark_to_nyc = location.distance_miles(40.7357, -74.1724, 40.7128, -74.0060)
        self.assertAlmostEqual(nyc_to_newark, newark_to_nyc, places=6)
        self.assertAlmostEqual(nyc_to_newark, 8.86, delta=0.1)

    def test_geocode_zip_raises_not_found_on_404(self):
        location.geocode_zip.cache_clear()
        with patch_http_get(status_code=404), self.assertRaises(location.ZipNotFoundError):
            location.geocode_zip("00000")

    def test_httpx2_info_logging_is_silenced(self):
        self.assertGreaterEqual(logging.getLogger("httpx2").level, logging.WARNING)

    def test_geocode_zip_raises_upstream_data_error_for_malformed_coordinates(self):
        location.geocode_zip.cache_clear()
        payload = {
            "post code": "10001",
            "places": [
                {
                    "place name": "New York",
                    "state abbreviation": "NY",
                    "latitude": "not-a-number",
                    "longitude": "-74.0",
                }
            ],
        }
        with patch_http_get(payload=payload), self.assertRaises(location.UpstreamDataError):
            location.geocode_zip("10001")

    def test_reverse_geocode_raises_no_zip_for_non_us_postcode(self):
        location._reverse_geocode_zip_cached.cache_clear()
        with (
            patch_http_get(payload={"address": {"postcode": "SW1A 1AA"}}),
            self.assertRaises(location.NoZipCodeError),
        ):
            location.reverse_geocode_zip(51.501, -0.141)


class LocationApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(application.app)

    def test_invalid_zip_is_rejected_with_location_code(self):
        response = self.client.get("/api/theatres", params={"zip": "abc", "radius": 5})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "location")

    def test_half_coordinates_are_rejected_as_400_not_502(self):
        for params in ({"lat": 40.7, "radius": 5}, {"lon": -74.0, "radius": 5}):
            with self.subTest(params=params):
                response = self.client.get("/api/theatres", params=params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], "location")

    @patch("src.location.reverse_geocode_zip", return_value="10001")
    @patch.object(fandango, "fandango_json")
    def test_radius_uses_coordinates_instead_of_upstream_distance(self, upstream, _zip):
        upstream.return_value = {
            "theaters": [theatre("Nearby", 40.03, -75.0), theatre("Too far", 40.10, -75.0)]
        }
        fandango._fetch_fandango_theatres.cache_clear()

        response = self.client.get("/api/theatres", params={"lat": 40, "lon": -75, "radius": 5})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["theatres"], [{"name": "Nearby"}])

    def test_nominatim_outage_returns_502_while_missing_us_zip_returns_400(self):
        with patch(
            "src.location.reverse_geocode_zip",
            side_effect=httpx2.TimeoutException("nominatim slow"),
        ):
            outage = self.client.get("/api/theatres", params={"lat": 40, "lon": -75, "radius": 5})
        self.assertEqual(outage.status_code, 502)
        self.assertEqual(outage.json()["code"], "location")

        with patch(
            "src.location.reverse_geocode_zip", side_effect=location.NoZipCodeError("No US ZIP")
        ):
            non_us = self.client.get(
                "/api/theatres", params={"lat": 51.5, "lon": -0.1, "radius": 5}
            )
        self.assertEqual(non_us.status_code, 400)
        self.assertEqual(non_us.json()["code"], "location")
