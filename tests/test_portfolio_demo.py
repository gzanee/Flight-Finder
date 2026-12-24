"""The portfolio demo uses the real browser logic without calling a provider."""

import unittest

from demo import app


class PortfolioDemoTest(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_sample_recommendations(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Best trade-off", response.data)
        self.assertIn(b"61", response.data)
        self.assertIn(b"+12", response.data.replace("€".encode(), b""))
        self.assertIn(b"6 of 6 trips", response.data)

    def test_filter(self):
        response = self.client.get("/?origin=MAD")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"1 of 6 trips", response.data)

    def test_empty_and_invalid_filters(self):
        self.assertIn(b"0 of 6 trips", self.client.get("/?max_price=1").data)
        self.assertEqual(self.client.get("/?min_hours=NaN").status_code, 400)


if __name__ == "__main__":
    unittest.main()
