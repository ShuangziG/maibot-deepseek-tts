"""客户端、协议、WAV 封装、错误映射与脱敏测试；全部使用内存替身。"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import unittest
import wave
from unittest import mock

from support import FAKE_KEY, load_modules

client = load_modules().client
PCM = b"\x00\x00\xff\x7f" * 24000  # 96000 字节 = 24000 帧 × 2 字节 × 1 声道 = 2 秒。


class RecordingTransport:
    def __init__(self, responses=None, exc=None):
        self.requests = []
        self.responses = list(responses or [])
        self.exc = exc

    def __call__(self, request):
        self.requests.append(request)
        if self.exc is not None:
            raise self.exc
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return response


class ClientRequestTests(unittest.TestCase):
    def test_success_request_shape_and_wav_conversion(self):
        transport = RecordingTransport([(200, {"content-type": "audio/pcm"}, PCM)])
        audio = client.DeepSeekTTSClient(transport=transport).synthesize(
            "  你好，世界！  ", "stella", FAKE_KEY, 45
        )
        self.assertEqual(len(transport.requests), 1)
        request = transport.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, "https://api.deepseek.com/v1/tools/tts")
        self.assertEqual(request.headers["Authorization"], "Bearer " + FAKE_KEY)
        self.assertEqual(request.headers["Content-Type"], "application/json")
        self.assertEqual(request.timeout, 45.0)
        payload = json.loads(request.body.decode("utf-8"))
        self.assertEqual(
            payload,
            {"text": "你好，世界！", "voice_id": "stella", "format": "pcm", "filter_markdown": False},
        )
        self.assertNotIn(FAKE_KEY.encode(), request.body)
        self.assertEqual(audio.voice_id, "stella")
        self.assertAlmostEqual(audio.duration_seconds, 2.0)
        self.assertEqual(audio.characters, len("你好，世界！"))
        self.assertEqual(audio.wav_bytes[:4], b"RIFF")
        with wave.open(io.BytesIO(audio.wav_bytes), "rb") as reader:
            self.assertEqual(reader.getnchannels(), 1)
            self.assertEqual(reader.getsampwidth(), 2)
            self.assertEqual(reader.getframerate(), 24000)
            self.assertEqual(reader.getnframes(), len(PCM) // 2)
            self.assertEqual(reader.readframes(len(PCM) // 2), PCM)
        encoded = client.encode_voice_base64(audio.wav_bytes)
        self.assertIsInstance(encoded, str)
        self.assertEqual(base64.b64decode(encoded), audio.wav_bytes)

    def test_both_supported_voices_and_key_outer_whitespace(self):
        for voice in ("stella", "tide"):
            with self.subTest(voice=voice):
                transport = RecordingTransport([(200, {}, PCM)])
                audio = client.DeepSeekTTSClient(transport=transport).synthesize(
                    "测试", voice, "  " + FAKE_KEY + "  ", 5
                )
                self.assertEqual(audio.voice_id, voice)
                self.assertEqual(json.loads(transport.requests[0].body)["voice_id"], voice)
                self.assertEqual(transport.requests[0].headers["Authorization"], "Bearer " + FAKE_KEY)

    def test_invalid_voice_rejected_without_request(self):
        for voice in ("echo", "", None, "STELLA", 1):
            with self.subTest(voice=voice):
                transport = RecordingTransport([(200, {}, PCM)])
                with self.assertRaises(client.ConfigError) as caught:
                    client.DeepSeekTTSClient(transport=transport).synthesize("测试", voice, FAKE_KEY, 5)
                self.assertIn("音色", str(caught.exception))
                self.assertEqual(transport.requests, [])

    def test_bad_text_rejected_without_request(self):
        for bad in ("", "   \n\t ", None, 123, "字" * 5001):
            with self.subTest(bad=type(bad).__name__ if not isinstance(bad, str) else len(bad)):
                transport = RecordingTransport([(200, {}, PCM)])
                with self.assertRaises(client.ConfigError):
                    client.DeepSeekTTSClient(transport=transport).synthesize(bad, "stella", FAKE_KEY, 5)
                self.assertEqual(transport.requests, [])

    def test_maximum_text_is_accepted_and_trimmed(self):
        transport = RecordingTransport([(200, {}, PCM)])
        text = "字" * client.MAX_TEXT_CHARS
        client.DeepSeekTTSClient(transport=transport).synthesize("  " + text + "  ", "stella", FAKE_KEY, 5)
        self.assertEqual(json.loads(transport.requests[0].body)["text"], text)

    def test_missing_or_malformed_key_is_not_echoed(self):
        for bad in ("", "   ", "sk-bad key", "sk-bad\nkey", "sk-bad\r\nX: y", "密钥"):
            with self.subTest(length=len(bad)):
                transport = RecordingTransport([(200, {}, PCM)])
                with self.assertRaises(client.ConfigError) as caught:
                    client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", bad, 5)
                message = str(caught.exception)
                if bad.strip():
                    self.assertNotIn(bad, message)
                self.assertEqual(transport.requests, [])

    def test_timeout_must_be_finite_positive_number(self):
        for bad in (0, -1, math.inf, math.nan, True, "60", None):
            with self.subTest(bad=bad):
                transport = RecordingTransport([(200, {}, PCM)])
                with self.assertRaises(client.ConfigError):
                    client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", FAKE_KEY, bad)
                self.assertEqual(transport.requests, [])


class ClientErrorTests(unittest.TestCase):
    def _assert_failure(self, response, *expected):
        transport = RecordingTransport([response])
        with self.assertRaises(client.SynthesisError) as caught:
            client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", FAKE_KEY, 5)
        message = str(caught.exception)
        for text in expected:
            self.assertIn(text, message)
        self.assertNotIn(FAKE_KEY, message)
        self.assertEqual(len(transport.requests), 1, "失败后不应自动重试")
        return message

    def test_http_status_categories_and_single_attempt(self):
        cases = {
            400: "HTTP 400",
            401: "API Key",
            402: "余额或额度不足",
            403: "权限",
            404: "不可用",
            408: "超时",
            413: "过大",
            429: "频繁",
            500: "HTTP 500",
            503: "繁忙",
            504: "超时",
            418: "HTTP 418",
            302: "重定向",
        }
        for status, expected in cases.items():
            with self.subTest(status=status):
                message = self._assert_failure(
                    (status, {"content-type": "application/json"}, b'{"error":{"message":"specific detail"}}'),
                    expected,
                    "specific detail",
                )
                if 300 <= status < 400:
                    self.assertIn("未跟随", message)

    def test_upstream_detail_is_sanitized_and_shortened(self):
        body = json.dumps(
            {
                "error": {
                    "message": f"bad {FAKE_KEY} and sk-otherfixture123 and Bearer tokenfixture456 " + "x" * 1000
                }
            }
        ).encode()
        message = self._assert_failure((400, {}, body), "HTTP 400", "[已隐藏]")
        for raw in (FAKE_KEY, "sk-otherfixture123", "tokenfixture456"):
            self.assertNotIn(raw, message)
        self.assertLess(len(message), 500)

    def test_non_json_and_oversized_error_body_not_echoed(self):
        for body in (
            b"<html>internal sk-leakfromhtml</html>",
            b"not json " + FAKE_KEY.encode(),
            b'{"error":{"message":"' + b"a" * (client.MAX_ERROR_BYTES + 1) + b'"}}',
        ):
            with self.subTest(size=len(body)):
                message = self._assert_failure((500, {"content-type": "text/html"}, body), "HTTP 500")
                self.assertNotIn("leakfromhtml", message)
                self.assertNotIn("aaaa", message)
                self.assertNotIn(FAKE_KEY, message)

    def test_http_200_json_is_error_not_audio(self):
        body = json.dumps({"error": {"message": f"refused {FAKE_KEY}"}}).encode()
        message = self._assert_failure(
            (200, {"content-type": "application/json; charset=utf-8"}, body),
            "而不是音频", "refused", "[已隐藏]",
        )
        self.assertIn("而不是音频", message)

    def test_http_200_plain_text_rejected(self):
        self._assert_failure((200, {"Content-Type": "text/html"}, b"<html>gateway</html>"), "而不是音频")

    def test_http_200_no_content_type_is_accepted(self):
        transport = RecordingTransport([(200, {}, PCM)])
        audio = client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", FAKE_KEY, 5)
        self.assertEqual(audio.voice_id, "stella")

    def test_empty_audio_and_odd_pcm_rejected(self):
        self._assert_failure((200, {"content-type": "audio/pcm"}, b""), "空音频")
        self._assert_failure((200, {"content-type": "audio/pcm"}, b"\x00\x01\x02"), "16 位")

    def test_transport_exception_details_not_exposed_or_retried(self):
        for exc, expected in (
            (TimeoutError("Bearer " + FAKE_KEY), "超时"),
            (RuntimeError("sensitive " + FAKE_KEY), "RuntimeError"),
        ):
            with self.subTest(exc=type(exc).__name__):
                transport = RecordingTransport(exc=exc)
                with self.assertRaises(client.SynthesisError) as caught:
                    client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", FAKE_KEY, 7)
                message = str(caught.exception)
                self.assertIn(expected, message)
                self.assertNotIn(FAKE_KEY, message)
                self.assertNotIn("sensitive", message)
                self.assertEqual(len(transport.requests), 1)

    def test_transport_must_return_bytes(self):
        self._assert_failure((200, {}, "text audio"), "无法识别")

    def test_client_has_no_logging_of_key(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("maibot_deepseek_tts_under_test.client").debug("probe")
            transport = RecordingTransport([(200, {}, PCM)])
            client.DeepSeekTTSClient(transport=transport).synthesize("测试", "stella", FAKE_KEY, 5)
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))


class FakeResponse:
    def __init__(self, status, headers, chunks):
        self.status = status
        self._headers = headers
        self._chunks = list(chunks)

    def getheaders(self):
        return list(self._headers)

    def read(self, size):
        return self._chunks.pop(0) if self._chunks else b""


class FakeHTTPSConnection:
    created = []

    def __init__(self, host, port, timeout, context):
        self.init_args = (host, port, timeout, context)
        self.request_args = None
        self.response = None
        self.closed = False
        FakeHTTPSConnection.created.append(self)

    def request(self, method, path, body=None, headers=None):
        self.request_args = (method, path, body, headers)

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class DefaultHttpPostTests(unittest.TestCase):
    def setUp(self):
        FakeHTTPSConnection.created = []

    def test_standard_library_transport_sends_post_and_reads_in_chunks(self):
        def factory(*args, **kwargs):
            conn = FakeHTTPSConnection(*args, **kwargs)
            conn.response = FakeResponse(200, [("Content-Type", "audio/pcm")], [PCM[:4096], PCM[4096:]])
            return conn

        with mock.patch.object(client.http.client, "HTTPSConnection", side_effect=factory):
            audio = client.DeepSeekTTSClient().synthesize("官方端点测试", "tide", FAKE_KEY, 33)
        self.assertEqual(len(FakeHTTPSConnection.created), 1)
        conn = FakeHTTPSConnection.created[0]
        self.assertEqual(conn.init_args[:3], ("api.deepseek.com", None, 33.0))
        self.assertTrue(conn.closed)
        method, path, body, headers = conn.request_args
        self.assertEqual((method, path), ("POST", "/v1/tools/tts"))
        self.assertEqual(headers["Authorization"], "Bearer " + FAKE_KEY)
        self.assertEqual(json.loads(body)["voice_id"], "tide")
        self.assertAlmostEqual(audio.duration_seconds, 2.0)

    def test_redirect_is_not_followed(self):
        def factory(*args, **kwargs):
            conn = FakeHTTPSConnection(*args, **kwargs)
            conn.response = FakeResponse(302, [("Location", "https://elsewhere.invalid/")], [b""])
            return conn

        with mock.patch.object(client.http.client, "HTTPSConnection", side_effect=factory):
            with self.assertRaises(client.SynthesisError) as caught:
                client.DeepSeekTTSClient().synthesize("测试", "stella", FAKE_KEY, 5)
        self.assertIn("重定向", str(caught.exception))
        self.assertEqual(len(FakeHTTPSConnection.created), 1)
        self.assertTrue(FakeHTTPSConnection.created[0].closed)

    def test_standard_library_transport_enforces_audio_size_cap(self):
        def factory(*args, **kwargs):
            conn = FakeHTTPSConnection(*args, **kwargs)
            conn.response = FakeResponse(200, [("Content-Type", "audio/pcm")], [b"1234", b"5678"])
            return conn

        with mock.patch.object(client.http.client, "HTTPSConnection", side_effect=factory), mock.patch.object(client, "MAX_AUDIO_BYTES", 6):
            with self.assertRaises(client.SynthesisError) as caught:
                client.DeepSeekTTSClient().synthesize("测试", "stella", FAKE_KEY, 5)
        self.assertIn("32 MiB", str(caught.exception))
        self.assertTrue(FakeHTTPSConnection.created[0].closed)

    def test_standard_library_transport_rejects_non_https(self):
        with self.assertRaises(client.ConfigError):
            client.DeepSeekTTSClient(endpoint="http://api.deepseek.com/v1/tools/tts").synthesize(
                "测试", "stella", FAKE_KEY, 5
            )


if __name__ == "__main__":
    unittest.main()
