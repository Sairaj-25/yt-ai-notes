import os
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import assemblyai as aai
import requests
from django.contrib.auth.models import User
from django.test import LiveServerTestCase, override_settings

from blog_generator.models import BlogPost


def _extract_csrf_token(html):
    match = re.search(
        r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']', html
    )
    if not match:
        raise AssertionError("CSRF token not found in HTML response")
    return match.group(1)


class EndToEndUserJourneyTests(LiveServerTestCase):
    def test_complete_signup_generate_and_logout_journey(self):
        session = requests.Session()
        with tempfile.TemporaryDirectory() as media_root:
            with (
                override_settings(MEDIA_ROOT=media_root),
                patch.dict(
                    os.environ,
                    {
                        "ASSEMBLYAI_API_KEY": "fake-e2e-aai-key",
                        "GEMINI_API_KEY": "fake-e2e-gemini-key",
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
                            handle.write(b"e2e-audio")
                    return {"id": "dQw4w9WgXcQ", "title": "E2E Architecture Talk"}

                mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
                mock_ydl.extract_info.side_effect = fake_extract_info
                mock_ydl.prepare_filename.side_effect = lambda info: (
                    mock_ydl_cls.call_args.args[0]["outtmpl"].replace("%(ext)s", "webm")
                )

                mock_transcriber_cls.return_value.transcribe.return_value = (
                    SimpleNamespace(
                        status=aai.TranscriptStatus.completed,
                        text="Modular tests keep deployments reliable.",
                    )
                )
                mock_gemini_cls.return_value.models.generate_content.return_value = (
                    SimpleNamespace(
                        text=(
                            "## Key Insights\n\n"
                            "- **Modular tests** catch regressions early."
                        )
                    )
                )

                # 1. Anonymous user visiting home is redirected to login
                home_anon = session.get(f"{self.live_server_url}/", timeout=5)
                self.assertEqual(home_anon.status_code, 200)
                self.assertIn("/login/", home_anon.url)

                # 2. User visits signup page and registers
                signup_page = session.get(f"{self.live_server_url}/signup/", timeout=5)
                self.assertEqual(signup_page.status_code, 200)
                signup_csrf = _extract_csrf_token(signup_page.text)

                signup_resp = session.post(
                    f"{self.live_server_url}/signup/",
                    data={
                        "csrfmiddlewaretoken": signup_csrf,
                        "username": "e2e_user",
                        "email": "e2e@example.com",
                        "password": "E2EStrongPass#2026",
                        "repeatPassword": "E2EStrongPass#2026",
                    },
                    headers={"Referer": f"{self.live_server_url}/signup/"},
                    timeout=5,
                )
                self.assertEqual(signup_resp.status_code, 200)
                self.assertEqual(signup_resp.url.rstrip("/"), self.live_server_url)
                self.assertIn("e2e_user", signup_resp.text)

                # 3. User submits an unsupported URL and recovers cleanly
                index_csrf = _extract_csrf_token(signup_resp.text)
                bad_submit = session.post(
                    f"{self.live_server_url}/generate-blog/",
                    data={
                        "csrfmiddlewaretoken": index_csrf,
                        "link": "https://evil.example.com/not-youtube",
                    },
                    headers={
                        "Referer": f"{self.live_server_url}/",
                        "HX-Request": "true",
                    },
                    timeout=5,
                )
                self.assertEqual(bad_submit.status_code, 200)
                self.assertIn("Generation Failed", bad_submit.text)
                self.assertIn("generateBtn", bad_submit.text)
                self.assertEqual(BlogPost.objects.count(), 0)

                # 4. User submits a valid YouTube URL and receives structured notes
                good_submit = session.post(
                    f"{self.live_server_url}/generate-blog/",
                    data={
                        "csrfmiddlewaretoken": index_csrf,
                        "link": "https://youtu.be/dQw4w9WgXcQ",
                    },
                    headers={
                        "Referer": f"{self.live_server_url}/",
                        "HX-Request": "true",
                    },
                    timeout=5,
                )
                self.assertEqual(good_submit.status_code, 200)
                self.assertIn("resultCard", good_submit.text)
                self.assertIn("E2E Architecture Talk", good_submit.text)
                self.assertIn("Modular tests", good_submit.text)
                self.assertEqual(os.listdir(media_root), [])

                # 5. Verify persistence in DB for the logged-in user
                user = User.objects.get(username="e2e_user")
                post = BlogPost.objects.get(user=user)
                self.assertEqual(
                    post.youtube_link, "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
                )

                # 6. User logs out via POST form and can no longer access dashboard
                logout_resp = session.post(
                    f"{self.live_server_url}/logout/",
                    data={"csrfmiddlewaretoken": index_csrf},
                    headers={"Referer": f"{self.live_server_url}/"},
                    timeout=5,
                )
                self.assertEqual(logout_resp.status_code, 200)
                self.assertIn("/login/", logout_resp.url)
