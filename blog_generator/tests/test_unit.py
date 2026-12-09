import os
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import assemblyai as aai
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from blog_generator.admin import BlogPostadmin
from blog_generator.models import BlogPost
from blog_generator.views import (
    MAX_TITLE_LENGTH,
    MAX_TRANSCRIPT_CHARS,
    download_audio,
    generate_blog_from_transcription,
    get_gemini_client,
    get_transcription,
    validate_youtube_url,
    yt_title,
)


class BlogPostModelAndAdminTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="unituser",
            email="unit@example.com",
            password="UnitTestPass123!",
        )

    def test_blog_post_creation_and_str(self):
        post = BlogPost.objects.create(
            user=self.user,
            youtube_link="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Sample Video Title",
            content="# Heading\n\n- Key takeaway",
        )
        self.assertEqual(str(post), "Sample Video Title")
        self.assertEqual(post.user, self.user)
        self.assertIsNotNone(post.created_at)
        self.assertEqual(self.user.blog_posts.count(), 1)

    def test_blog_post_cascades_on_user_delete(self):
        BlogPost.objects.create(
            user=self.user,
            youtube_link="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Cascade Post",
            content="Body",
        )
        self.user.delete()
        self.assertEqual(BlogPost.objects.count(), 0)

    def test_admin_readonly_fields_and_add_permission(self):
        admin_instance = BlogPostadmin(BlogPost, AdminSite())
        expected_fields = [field.name for field in BlogPost._meta.fields]
        self.assertEqual(list(admin_instance.readonly_fields), expected_fields)
        self.assertFalse(admin_instance.has_add_permission(request=None))


class ValidateYoutubeUrlTests(TestCase):
    def test_accepts_valid_youtube_variants_and_canonicalizes(self):
        canonical = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        valid_urls = [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "http://youtube.com/watch?v=dQw4w9WgXcQ",
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=42s&list=PL12345",
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?si=tracking123",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "https://www.youtube.com/embed/dQw4w9WgXcQ",
            "https://www.youtube.com/live/dQw4w9WgXcQ",
            "https://www.youtube.com/v/dQw4w9WgXcQ",
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
            "  https://www.youtube.com/watch?v=dQw4w9WgXcQ  ",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                self.assertEqual(validate_youtube_url(url), canonical)

    def test_rejects_invalid_and_unsupported_urls(self):
        for non_string in [None, 123]:
            with self.subTest(url=non_string), self.assertRaises(TypeError):
                validate_youtube_url(non_string)

        invalid_urls = [
            "",
            "   ",
            "not-a-url",
            "https://www.youtube.com/",
            "https://www.youtube.com/watch",
            "https://www.youtube.com/playlist?list=PL12345",
            "https://www.youtube.com/watch?v=too_short",
            "https://www.youtube.com/watch?v=waytoolongvideoid123",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&v=other123456",
            "https://youtu.be/",
            "https://youtu.be/dQw4w9WgXcQ/extra",
            "https://www.youtube.com/channel/UC1234567890",
            "ftp://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://user:pass@www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://example.com/watch?v=dQw4w9WgXcQ",
            "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
            "http://127.0.0.1:8000/watch?v=dQw4w9WgXcQ",
            "http://169.254.169.254/latest/meta-data/",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&pad=" + ("a" * 500),
        ]
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_youtube_url(url)


class GetGeminiClientTests(TestCase):
    def test_missing_api_key_raises_value_error(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False),
            self.assertRaises(ValueError),
        ):
            get_gemini_client()

    @patch("blog_generator.views.genai.Client")
    def test_valid_api_key_configures_client_with_timeout(self, mock_client_cls):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-gemini-key"}, clear=False):
            get_gemini_client()
        mock_client_cls.assert_called_once()
        kwargs = mock_client_cls.call_args.kwargs
        self.assertEqual(kwargs["api_key"], "fake-gemini-key")
        self.assertIsNotNone(kwargs["http_options"].timeout)


class YtTitleTests(TestCase):
    @patch("blog_generator.views.YoutubeDL")
    def test_yt_title_success_and_hardened_options(self, mock_ydl_cls):
        mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
        mock_ydl.extract_info.return_value = {"title": "  Learn Django Testing  "}

        title = yt_title("https://youtu.be/dQw4w9WgXcQ")

        self.assertEqual(title, "Learn Django Testing")
        opts = mock_ydl_cls.call_args.args[0]
        self.assertTrue(opts["noplaylist"])
        self.assertEqual(opts["allowed_extractors"], ["^youtube$"])
        self.assertGreater(opts["socket_timeout"], 0)
        mock_ydl.extract_info.assert_called_once_with(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False
        )

    @patch("blog_generator.views.YoutubeDL")
    def test_yt_title_handles_missing_null_and_long_titles(self, mock_ydl_cls):
        mock_ydl = mock_ydl_cls.return_value.__enter__.return_value

        mock_ydl.extract_info.return_value = {"title": None}
        self.assertEqual(yt_title("https://youtu.be/dQw4w9WgXcQ"), "Unknown Title")

        mock_ydl.extract_info.return_value = {"title": "   "}
        self.assertEqual(yt_title("https://youtu.be/dQw4w9WgXcQ"), "Unknown Title")

        mock_ydl.extract_info.return_value = {"title": "A" * (MAX_TITLE_LENGTH + 50)}
        result = yt_title("https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(len(result), MAX_TITLE_LENGTH)

    @patch("blog_generator.views.YoutubeDL")
    def test_yt_title_returns_none_on_invalid_url_or_error(self, mock_ydl_cls):
        self.assertIsNone(yt_title("https://evil.example.com/watch?v=dQw4w9WgXcQ"))
        mock_ydl_cls.assert_not_called()

        mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
        mock_ydl.extract_info.return_value = None
        self.assertIsNone(yt_title("https://youtu.be/dQw4w9WgXcQ"))

        mock_ydl.extract_info.side_effect = TimeoutError("timed out")
        self.assertIsNone(yt_title("https://youtu.be/dQw4w9WgXcQ"))


class DownloadAudioTests(TestCase):
    def test_download_audio_creates_isolated_temp_dir_and_cleans_on_failure(self):
        with (
            tempfile.TemporaryDirectory() as media_root,
            override_settings(MEDIA_ROOT=media_root),
        ):
            with patch("blog_generator.views.YoutubeDL") as mock_ydl_cls:
                mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
                mock_ydl.extract_info.return_value = {"id": "dQw4w9WgXcQ"}
                mock_ydl.prepare_filename.side_effect = lambda info: os.path.join(
                    mock_ydl_cls.call_args.args[0]["outtmpl"].replace("%(ext)s", "webm")
                )

                mp3_path = download_audio("https://youtu.be/dQw4w9WgXcQ")
                self.assertIsNotNone(mp3_path)
                self.assertTrue(mp3_path.endswith(".mp3"))
                self.assertTrue(
                    os.path.abspath(mp3_path).startswith(
                        os.path.abspath(media_root) + os.sep
                    )
                )

            with patch("blog_generator.views.YoutubeDL") as mock_ydl_cls:
                mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
                mock_ydl.extract_info.side_effect = RuntimeError("download failed")
                before_dirs = set(os.listdir(media_root))
                self.assertIsNone(download_audio("https://youtu.be/dQw4w9WgXcQ"))
                self.assertEqual(set(os.listdir(media_root)), before_dirs)

    @patch("blog_generator.views.YoutubeDL")
    def test_download_audio_rejects_invalid_url_before_ytdlp(self, mock_ydl_cls):
        self.assertIsNone(download_audio("http://127.0.0.1/audio.mp3"))
        mock_ydl_cls.assert_not_called()


class GetTranscriptionTests(TestCase):
    @patch("blog_generator.views.download_audio")
    def test_missing_assemblyai_key_fails_fast(self, mock_download):
        with patch.dict(os.environ, {"ASSEMBLYAI_API_KEY": ""}, clear=False):
            result = get_transcription("https://youtu.be/dQw4w9WgXcQ")
        self.assertIsNone(result)
        mock_download.assert_not_called()

    def test_transcription_success_and_cleans_up_temp_dir(self):
        with tempfile.TemporaryDirectory() as media_root:
            scoped_dir = tempfile.mkdtemp(prefix="yt_", dir=media_root)
            audio_path = os.path.join(scoped_dir, "audio.mp3")
            with open(audio_path, "wb") as handle:
                handle.write(b"fake-mp3-bytes")

            mock_transcriber = MagicMock()
            mock_transcriber.transcribe.return_value = SimpleNamespace(
                status=aai.TranscriptStatus.completed,
                text="  Hello world transcript  ",
            )

            with (
                override_settings(MEDIA_ROOT=media_root),
                patch.dict(os.environ, {"ASSEMBLYAI_API_KEY": "fake-aai-key"}),
                patch("blog_generator.views.download_audio", return_value=audio_path),
                patch(
                    "blog_generator.views.aai.Transcriber",
                    return_value=mock_transcriber,
                ),
            ):
                result = get_transcription("https://youtu.be/dQw4w9WgXcQ")

            self.assertEqual(result, "Hello world transcript")
            self.assertFalse(os.path.exists(audio_path))
            self.assertFalse(os.path.exists(scoped_dir))

    def test_transcription_handles_error_status_empty_text_and_exceptions(self):
        for fake_return, side_effect in [
            (SimpleNamespace(status=aai.TranscriptStatus.error, text="err"), None),
            (SimpleNamespace(status=aai.TranscriptStatus.completed, text="   "), None),
            (None, RuntimeError("network timeout")),
        ]:
            with tempfile.TemporaryDirectory() as media_root:
                scoped_dir = tempfile.mkdtemp(prefix="yt_", dir=media_root)
                audio_path = os.path.join(scoped_dir, "audio.mp3")
                with open(audio_path, "wb") as handle:
                    handle.write(b"fake-mp3-bytes")

                mock_transcriber = MagicMock()
                mock_transcriber.transcribe.return_value = fake_return
                mock_transcriber.transcribe.side_effect = side_effect

                with (
                    override_settings(MEDIA_ROOT=media_root),
                    patch.dict(os.environ, {"ASSEMBLYAI_API_KEY": "fake-aai-key"}),
                    patch(
                        "blog_generator.views.download_audio", return_value=audio_path
                    ),
                    patch(
                        "blog_generator.views.aai.Transcriber",
                        return_value=mock_transcriber,
                    ),
                ):
                    self.assertIsNone(get_transcription("https://youtu.be/dQw4w9WgXcQ"))

                self.assertFalse(os.path.exists(scoped_dir))


class GenerateBlogFromTranscriptionTests(TestCase):
    @patch("blog_generator.views.get_gemini_client")
    def test_empty_or_whitespace_transcript_returns_none(self, mock_get_client):
        for bad_input in ("", "   \n\t ", None):
            self.assertIsNone(generate_blog_from_transcription(bad_input))
        mock_get_client.assert_not_called()

    @patch("blog_generator.views.get_gemini_client")
    def test_success_preserves_legitimate_phrase_and_bounds_large_input(
        self, mock_get_client
    ):
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = SimpleNamespace(
            text="  ## Notes\n- Handle 'An unexpected error occurred' gracefully.  "
        )
        mock_get_client.return_value = mock_client

        huge_transcript = "word " * (MAX_TRANSCRIPT_CHARS // 4)
        result = generate_blog_from_transcription(huge_transcript)

        self.assertEqual(
            result, "## Notes\n- Handle 'An unexpected error occurred' gracefully."
        )
        sent_prompt = mock_client.models.generate_content.call_args.kwargs["contents"]
        self.assertLessEqual(len(sent_prompt), MAX_TRANSCRIPT_CHARS + 5000)

    @patch("blog_generator.views.get_gemini_client")
    def test_returns_none_on_empty_response_or_exception(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        mock_client.models.generate_content.return_value = SimpleNamespace(text=None)
        self.assertIsNone(generate_blog_from_transcription("Valid transcript"))

        mock_client.models.generate_content.side_effect = TimeoutError(
            "secret-leak-check"
        )
        self.assertIsNone(generate_blog_from_transcription("Valid transcript"))
