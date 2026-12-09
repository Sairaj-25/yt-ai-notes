import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import assemblyai as aai
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from blog_generator.models import BlogPost


class AuthIntegrationTests(TestCase):
    def setUp(self):
        self.existing_user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="ValidUserPass#2026",
        )

    def test_index_requires_authentication(self):
        response = self.client.get(reverse("index"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('index')}")

    def test_generate_blog_requires_authentication(self):
        response = self.client.post(
            reverse("generate-blog"),
            {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        self.assertRedirects(
            response, f"{reverse('login')}?next={reverse('generate-blog')}"
        )

    def test_signup_success_creates_user_and_logs_in(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "newuser",
                "email": "newuser@example.com",
                "password": "StrongSignupPass#99",
                "repeatPassword": "StrongSignupPass#99",
            },
        )
        self.assertRedirects(response, "/")
        user = User.objects.get(username="newuser")
        self.assertTrue(user.check_password("StrongSignupPass#99"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_signup_validation_failures(self):
        cases = [
            (
                {
                    "username": "alice",
                    "email": "alice@example.com",
                    "password": "StrongSignupPass#99",
                    "repeatPassword": "StrongSignupPass#99",
                },
                "Username already taken",
            ),
            (
                {
                    "username": "bob",
                    "email": "bob@example.com",
                    "password": "StrongSignupPass#99",
                    "repeatPassword": "MismatchPass#99",
                },
                "Passwords do not match",
            ),
            (
                {
                    "username": "bob",
                    "email": "not-an-email",
                    "password": "StrongSignupPass#99",
                    "repeatPassword": "StrongSignupPass#99",
                },
                "Enter a valid email address",
            ),
            (
                {
                    "username": "bob",
                    "email": "bob@example.com",
                    "password": "123",
                    "repeatPassword": "123",
                },
                "too short",
            ),
            ({"username": "bob"}, "All fields are required"),
        ]
        for payload, expected_msg in cases:
            with self.subTest(expected_msg=expected_msg):
                response = self.client.post(reverse("signup"), payload)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_msg)

    def test_login_success_invalid_and_missing_fields(self):
        missing = self.client.post(reverse("login"), {})
        self.assertEqual(missing.status_code, 200)
        self.assertContains(missing, "Username and password are required")

        invalid = self.client.post(
            reverse("login"), {"username": "alice", "password": "wrong-password"}
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "Invalid credentials")

        ok = self.client.post(
            reverse("login"),
            {"username": "alice", "password": "ValidUserPass#2026"},
        )
        self.assertRedirects(ok, "/")

    def test_logout_requires_post_and_clears_session(self):
        self.client.force_login(self.existing_user)

        get_resp = self.client.get(reverse("logout"))
        self.assertEqual(get_resp.status_code, 405)
        self.assertIn("_auth_user_id", self.client.session)

        post_resp = self.client.post(reverse("logout"))
        self.assertRedirects(post_resp, "/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)


class GenerateBlogIntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="writer",
            email="writer@example.com",
            password="WriterPass#2026",
        )
        self.client.force_login(self.user)

    def test_get_generate_blog_returns_error_partial(self):
        response = self.client.get(reverse("generate-blog"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "partials/error.html")
        self.assertContains(response, "Invalid request method")

    def test_invalid_or_missing_url_returns_error_without_persisting(self):
        for payload in [{}, {"link": "   "}, {"link": "https://example.com/video"}]:
            response = self.client.post(reverse("generate-blog"), payload)
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "partials/error.html")
        self.assertEqual(BlogPost.objects.count(), 0)

    def test_full_pipeline_success_persists_and_cleans_media(self):
        with tempfile.TemporaryDirectory() as media_root:
            with (
                override_settings(MEDIA_ROOT=media_root),
                patch.dict(
                    os.environ,
                    {
                        "ASSEMBLYAI_API_KEY": "fake-aai-key",
                        "GEMINI_API_KEY": "fake-gemini-key",
                    },
                ),
                patch("blog_generator.views.YoutubeDL") as mock_ydl_cls,
                patch("blog_generator.views.aai.Transcriber") as mock_transcriber_cls,
                patch("blog_generator.views.genai.Client") as mock_gemini_cls,
            ):

                def fake_extract_info(url, download=False):
                    if download:
                        outtmpl = mock_ydl_cls.call_args.args[0]["outtmpl"]
                        mp3_file = outtmpl.replace("%(ext)s", "mp3")
                        with open(mp3_file, "wb") as handle:
                            handle.write(b"dummy-audio")
                    return {"id": "dQw4w9WgXcQ", "title": "System Design Basics"}

                mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
                mock_ydl.extract_info.side_effect = fake_extract_info
                mock_ydl.prepare_filename.side_effect = lambda info: (
                    mock_ydl_cls.call_args.args[0]["outtmpl"].replace("%(ext)s", "webm")
                )

                mock_transcriber = mock_transcriber_cls.return_value
                mock_transcriber.transcribe.return_value = SimpleNamespace(
                    status=aai.TranscriptStatus.completed,
                    text="Distributed systems require clear boundaries.",
                )

                mock_gemini = mock_gemini_cls.return_value
                mock_gemini.models.generate_content.return_value = SimpleNamespace(
                    text="# System Design Notes\n\n- **Boundaries** matter."
                )

                response = self.client.post(
                    reverse("generate-blog"),
                    {"link": "https://youtu.be/dQw4w9WgXcQ?t=10"},
                )

            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "partials/blog_result.html")
            self.assertContains(response, "System Design Basics")
            self.assertContains(response, "# System Design Notes")
            self.assertEqual(os.listdir(media_root), [])

            post = BlogPost.objects.get()
            self.assertEqual(post.user, self.user)
            self.assertEqual(
                post.youtube_link, "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
            )
            self.assertEqual(post.title, "System Design Basics")
            self.assertIn("**Boundaries**", post.content)

    def test_duplicate_submissions_succeed_without_collision(self):
        with tempfile.TemporaryDirectory() as media_root:
            with (
                override_settings(MEDIA_ROOT=media_root),
                patch.dict(
                    os.environ,
                    {
                        "ASSEMBLYAI_API_KEY": "fake-aai-key",
                        "GEMINI_API_KEY": "fake-gemini-key",
                    },
                ),
                patch("blog_generator.views.YoutubeDL") as mock_ydl_cls,
                patch("blog_generator.views.aai.Transcriber") as mock_transcriber_cls,
                patch("blog_generator.views.genai.Client") as mock_gemini_cls,
            ):

                def fake_extract_info(url, download=False):
                    if download:
                        outtmpl = mock_ydl_cls.call_args.args[0]["outtmpl"]
                        mp3_file = outtmpl.replace("%(ext)s", "mp3")
                        with open(mp3_file, "wb") as handle:
                            handle.write(b"dummy-audio")
                    return {"id": "dQw4w9WgXcQ", "title": "Duplicate Title"}

                mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
                mock_ydl.extract_info.side_effect = fake_extract_info
                mock_ydl.prepare_filename.side_effect = lambda info: (
                    mock_ydl_cls.call_args.args[0]["outtmpl"].replace("%(ext)s", "webm")
                )

                mock_transcriber_cls.return_value.transcribe.return_value = (
                    SimpleNamespace(
                        status=aai.TranscriptStatus.completed,
                        text="Transcript content",
                    )
                )
                mock_gemini_cls.return_value.models.generate_content.return_value = (
                    SimpleNamespace(text="# Generated Notes")
                )

                first = self.client.post(
                    reverse("generate-blog"),
                    {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
                )
                second = self.client.post(
                    reverse("generate-blog"),
                    {"link": "https://youtu.be/dQw4w9WgXcQ"},
                )

            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 200)
            self.assertEqual(BlogPost.objects.filter(user=self.user).count(), 2)
            self.assertEqual(os.listdir(media_root), [])

    @patch("blog_generator.views.yt_title", return_value=None)
    def test_title_failure_returns_error_partial(self, _mock_title):
        response = self.client.post(
            reverse("generate-blog"),
            {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "partials/error.html")
        self.assertContains(response, "Failed to fetch YouTube title.")
        self.assertEqual(BlogPost.objects.count(), 0)

    @patch("blog_generator.views.get_transcription", return_value=None)
    @patch("blog_generator.views.yt_title", return_value="Video Title")
    def test_transcription_failure_returns_error_partial(
        self, _mock_title, _mock_transcribe
    ):
        response = self.client.post(
            reverse("generate-blog"),
            {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "partials/error.html")
        self.assertContains(response, "Failed to get transcript.")
        self.assertEqual(BlogPost.objects.count(), 0)

    @patch("blog_generator.views.generate_blog_from_transcription", return_value=None)
    @patch("blog_generator.views.get_transcription", return_value="Some speech")
    @patch("blog_generator.views.yt_title", return_value="Video Title")
    def test_generation_failure_returns_error_partial(
        self, _mock_title, _mock_transcribe, _mock_generate
    ):
        response = self.client.post(
            reverse("generate-blog"),
            {"link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "partials/error.html")
        self.assertContains(response, "Failed to generate blog notes from transcript.")
        self.assertEqual(BlogPost.objects.count(), 0)
