"""Locale negotiation, catalog integrity and server errors."""
from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import translation

from mediasmith.i18n import _catalog, translate_error
from tools.update_translations import fields, messages


@override_settings(REQUIRE_LOGIN=True)
class StationLanguageTests(TestCase):
    def test_only_a_supported_cookie_overrides_french(self):
        for cookie, code, heading in [(None, "fr", "CONNEXION"), ("invalid", "fr", "CONNEXION"), ("en", "en", "SIGN IN")]:
            if cookie:
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = cookie
            response = self.client.get("/connexion/", HTTP_ACCEPT_LANGUAGE="en-US")
            self.assertContains(response, f'<html lang="{code}">')
            self.assertContains(response, f'>{heading}</h1>')
            self.assertEqual(response.headers["Content-Language"], code)
            self.assertIn("Cookie", response.headers["Vary"])

    def test_api_error_and_cookie_survive_logout(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.client.post("/deconnexion/")
        response = self.client.get("/api/jobs/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "Sign in to access MediaSmith.")
        self.assertEqual(response.json()["error_source"], "Connectez-vous pour accéder à MediaSmith.")


class CatalogTests(SimpleTestCase):
    def test_translations_and_placeholders(self):
        source = set(messages())
        catalog = _catalog("en")
        self.assertEqual(source - catalog.keys(), set())
        for key, value in catalog.items():
            self.assertTrue(value.strip(), key)
            self.assertEqual(fields(key), fields(value), key)

    def test_worker_messages(self):
        with translation.override("en"):
            self.assertEqual(translate_error("Cette vidéo dure 10 h 00 min 01 s. La limite est de 10 h."),
                             "This video is 10 h 00 min 01 s long. The limit is 10 h.")
            self.assertEqual(translate_error("Renseignez le champ « Titre » (500 caractères au maximum)."),
                             "Fill in “Title” (up to 500 characters).")
            self.assertIn("01.5 s", translate_error("Cette vidéo dure 10 h 00 min 01,5 s. La limite est de 10 h."))
            self.assertEqual(translate_error("Message sans traduction."), "Message sans traduction.")
