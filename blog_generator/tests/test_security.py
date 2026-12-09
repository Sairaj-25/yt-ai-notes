import os
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from blog_generator.models import BlogPost


class SecurityRegressionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="secuser",
            email="sec@example.com",
            password="SecTestPass#2026",
        )

    @patch("blog_generator.views.YoutubeDL")
    def test_ssrf_and_malicious_urls_never_reach_ytdlp(self, mock_ydl_cls):
        self.client.force_login(self.user)
        malicious_urls = [
            "http://127.0.0.1:8000/admin/",
            "http://localhost:8080/watch?v=dQw4w9WgXcQ",
            "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
            "http://[::1]/watch?v=dQw4w9WgXcQ",
            "file:///etc/passwd",
            "javascript:alert(document.cookie)",
            "https://youtube.com.attacker.example/watch?v=dQw4w9WgXcQ",
            "https://attacker.example/@www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=../../etc/passwd",
            "https://user:secret@www.youtube.com/watch?v=dQw4w9WgXcQ",
        ]
        for url in malicious_urls:
            with self.subTest(url=url):
                response = self.client.post(reverse("generate-blog"), {"link": url})
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "partials/error.html")
        mock_ydl_cls.assert_not_called()
        self.assertEqual(BlogPost.objects.count(), 0)

    def test_csrf_enforcement_on_mutating_endpoints(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)

        for route, payload in [
            ("generate-blog", {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}),
            ("logout", {}),
            ("login", {"username": "secuser", "password": "SecTestPass#2026"}),
            (
                "signup",
                {
                    "username": "csrf_u",
                    "email": "c@example.com",
                    "password": "SecTestPass#2026",
                    "repeatPassword": "SecTestPass#2026",
                },
            ),
        ]:
            with self.subTest(route=route):
                response = csrf_client.post(reverse(route), payload)
                self.assertEqual(response.status_code, 403)

    def test_open_redirect_prevented_on_login(self):
        for evil_next in ["https://evil.example.com", "//evil.example.com/phish"]:
            with self.subTest(evil_next=evil_next):
                response = self.client.post(
                    f"{reverse('login')}?next={evil_next}",
                    {"username": "secuser", "password": "SecTestPass#2026"},
                )
                self.assertRedirects(response, "/", fetch_redirect_response=False)

    @patch(
        "blog_generator.views.generate_blog_from_transcription",
        return_value=(
            "<script>alert(1)</script>\n"
            "<img src=x onerror=alert(2)>\n"
            "[click](javascript:alert(3))"
        ),
    )
    @patch("blog_generator.views.get_transcription", return_value="Transcript")
    @patch(
        "blog_generator.views.yt_title",
        return_value="<script>alert('xss-title')</script>",
    )
    def test_xss_payloads_escaped_in_server_html_and_sanitized_in_client_template(
        self, _mock_title, _mock_transcribe, _mock_generate
    ):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("generate-blog"),
            {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertNotIn("<script>alert(", body)
        self.assertNotIn("<img src=x onerror=", body)
        self.assertIn("&lt;script&gt;alert(", body)

        index_resp = self.client.get(reverse("index"))
        index_html = index_resp.content.decode("utf-8")
        self.assertIn("function sanitizeHtml(dirtyHtml)", index_html)
        self.assertIn("function isSafeUrl(urlValue)", index_html)
        self.assertIn("sanitizeHtml(marked.parse(rawText))", index_html)

    def test_external_sdk_errors_do_not_leak_secrets_in_response(self):
        self.client.force_login(self.user)
        leaked_secret = "FAKE_SECRET_TOKEN_XYZ_987"
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = RuntimeError(
            f"Upstream failure using key={leaked_secret}"
        )

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": leaked_secret}),
            patch("blog_generator.views.yt_title", return_value="Safe Title"),
            patch("blog_generator.views.get_transcription", return_value="Transcript"),
            patch("blog_generator.views.genai.Client", return_value=mock_client),
        ):
            response = self.client.post(
                reverse("generate-blog"),
                {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(leaked_secret, response.content.decode("utf-8"))

    def test_non_staff_user_cannot_access_admin_and_security_headers_present(self):
        login_resp = self.client.post(
            reverse("login"),
            {"username": "secuser", "password": "SecTestPass#2026"},
        )
        self.assertRedirects(login_resp, "/", fetch_redirect_response=False)
        session_cookie = login_resp.cookies.get("sessionid")
        self.assertIsNotNone(session_cookie)
        self.assertTrue(session_cookie["httponly"])
        self.assertEqual(session_cookie["samesite"], "Lax")

        admin_resp = self.client.get("/admin/")
        self.assertEqual(admin_resp.status_code, 302)
        self.assertIn("/admin/login/", admin_resp["Location"])

        index_resp = self.client.get(reverse("index"))
        self.assertEqual(index_resp["X-Frame-Options"], "DENY")
        self.assertEqual(index_resp["X-Content-Type-Options"], "nosniff")
        self.assertEqual(index_resp["Referrer-Policy"], "same-origin")
