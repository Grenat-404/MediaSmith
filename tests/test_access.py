import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class StationAccess(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.password = secrets.token_urlsafe(24)
        cls.member = users.create_user("membre", password=cls.password)
        cls.staff = users.create_superuser("administrateur", password=cls.password)

    def sign_in(self, client, **fields):
        return client.post(reverse("login"), {"username": "membre", "password": self.password, **fields})

    def test_default_gate_and_redirect_safety(self):
        self.assertRedirects(self.client.get("/"), "/connexion/?next=/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/api/jobs/").status_code, 401)
        self.assertEqual(self.client.get("/inscription/").status_code, 404)
        for destination, expected in (("/compte/", "/compte/"), ("//autre.example/", "/"),
                                      ("https://autre.example/", "/"), ("/connexion/?next=/compte/", "/")):
            with self.subTest(destination=destination):
                client = Client()
                response = self.sign_in(client, next=destination)
                self.assertRedirects(response, expected, fetch_redirect_response=False)
                self.assertRedirects(client.get(reverse("login")), "/", fetch_redirect_response=False)

    def test_expiry_and_logout_revoke_server_session(self):
        for remember in (False, True):
            with self.subTest(remember=remember):
                client = Client(enforce_csrf_checks=True)
                client.get(reverse("login"))
                csrf = client.cookies["csrftoken"].value
                response = client.post(reverse("login"), {
                    "username": "membre", "password": self.password, "remember_me": "on" if remember else "",
                    "csrfmiddlewaretoken": csrf,
                })
                self.assertEqual(response.status_code, 302)
                cookie = response.cookies["sessionid"]
                if remember:
                    self.assertIn(int(cookie["max-age"]), range(30 * 86400 - 3, 30 * 86400 + 1))
                    self.assertGreater(client.session.get_expiry_date() - timezone.now(), timedelta(days=29))
                else:
                    self.assertEqual(cookie["expires"], "")
                    self.assertEqual(cookie["max-age"], "")
                self.assertIn("no-store", client.get(reverse("account")).headers["Cache-Control"])
                self.assertEqual(client.get(reverse("logout")).status_code, 405)
                self.assertEqual(client.post(reverse("logout")).status_code, 403)
                csrf = client.cookies["csrftoken"].value
                response = client.post(reverse("logout"), {"csrfmiddlewaretoken": csrf})
                self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
                self.assertFalse(Session.objects.filter(session_key=cookie.value).exists())
                client.cookies["sessionid"] = cookie.value
                self.assertEqual(client.get("/api/jobs/").status_code, 401)

    @override_settings(MAX_LOGIN_ATTEMPTS=1)
    def test_admin_login_uses_same_rate_limit(self):
        login = reverse("admin:login")
        self.assertRedirects(self.client.get(login), "/connexion/?next=/administration/", fetch_redirect_response=False)
        self.assertEqual(self.client.post(login).status_code, 405)
        response = self.sign_in(self.client, password="mot de passe invalide")
        self.assertContains(response, "Identifiant ou mot de passe incorrect")
        self.assertEqual(self.sign_in(self.client).status_code, 429)

    def test_account_admin_can_create_and_disable_users(self):
        users = get_user_model().objects
        add = reverse("admin:auth_user_add")
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get("/"), ">Administration</a>", html=False)
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 403)
        self.assertNotEqual(self.client.post(add, {"username": "interdit"}).status_code, 200)
        self.assertFalse(users.filter(username="interdit").exists())
        self.client.force_login(self.staff)
        self.assertContains(self.client.get("/"), 'href="/administration/"')
        self.assertEqual(self.client.get(add).status_code, 200)
        response = self.client.post(add, {"username": "nouveau", "usable_password": "true",
                                         "password1": self.password, "password2": self.password})
        self.assertEqual(response.status_code, 302)
        new_user = users.get(username="nouveau")
        self.assertFalse(new_user.is_staff)
        self.assertTrue(new_user.check_password(self.password))
        edit = reverse("admin:auth_user_change", args=[new_user.pk])
        edit_fields = {"username": new_user.username, "date_joined_0": new_user.date_joined.date().isoformat(),
                       "date_joined_1": new_user.date_joined.strftime("%H:%M:%S")}
        self.assertEqual(self.client.post(edit, edit_fields).status_code, 302)
        new_user.refresh_from_db()
        self.assertFalse(new_user.is_active)
