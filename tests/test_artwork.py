import unittest

from shaderdeck.artwork import artwork_candidates


class ArtworkTests(unittest.TestCase):
    def test_steam_artwork_has_standard_and_header_fallbacks(self):
        url = "https://cdn.cloudflare.steamstatic.com/steam/apps/123/library_600x900_2x.jpg"
        self.assertEqual(artwork_candidates(url), [
            url,
            "https://cdn.cloudflare.steamstatic.com/steam/apps/123/library_600x900.jpg",
            "https://cdn.cloudflare.steamstatic.com/steam/apps/123/header.jpg",
        ])

    def test_other_artwork_is_unchanged(self):
        url = "https://example.com/cover.png"
        self.assertEqual(artwork_candidates(url), [url])
