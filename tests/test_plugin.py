"""插件入口测试：SDK 注册、工具触发、命令触发、发送失败与脱敏。"""

from __future__ import annotations

import asyncio
import base64
import inspect
import io
import unittest
import wave

from support import FAKE_KEY, load_modules

modules = load_modules()
plugin_module = modules.plugin
models = modules.config_models
DeepSeekTTSPlugin = plugin_module.DeepSeekTTSPlugin
PCM = b"\x01\x02" * 24000  # 48000 字节 = 1 秒。


class StubTransport:
    def __init__(self, responses=None, exc=None):
        self.requests = []
        self.responses = list(responses or [(200, {"content-type": "audio/pcm"}, PCM)])
        self.exc = exc

    def __call__(self, request):
        self.requests.append(request)
        if self.exc is not None:
            raise self.exc
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class FakeSend:
    def __init__(self):
        self.custom_calls = []
        self.text_calls = []
        self.custom_result = True
        self.text_result = True
        self.custom_exc = None
        self.text_exc = None

    async def custom(self, *args, **kwargs):
        self.custom_calls.append((args, kwargs))
        if self.custom_exc is not None:
            raise self.custom_exc
        return self.custom_result

    async def text(self, *args, **kwargs):
        self.text_calls.append((args, kwargs))
        if self.text_exc is not None:
            raise self.text_exc
        return self.text_result


class FakeContext:
    def __init__(self):
        self.send = FakeSend()


def make_plugin(transport=None, *, enabled=True, key=FAKE_KEY, voice="stella", timeout=60, configure=True):
    transport = transport or StubTransport()
    instance = DeepSeekTTSPlugin(transport=transport)
    instance._ctx = FakeContext()
    if configure:
        instance.set_plugin_config(
            {
                "plugin": {"enabled": enabled, "config_version": "0.1.0"},
                "deepseek": {"api_key": key, "voice_id": voice, "timeout_seconds": timeout},
            }
        )
    return instance, transport


def decode_voice(call):
    args, kwargs = call
    custom_type, encoded, stream_id = args
    assert isinstance(encoded, str)
    return custom_type, base64.b64decode(encoded), stream_id, kwargs


class ModelAndRegistrationTests(unittest.TestCase):
    def test_config_defaults_and_field_constraints(self):
        config = models.DeepSeekTTSConfig()
        self.assertTrue(config.plugin.enabled)
        self.assertEqual(config.plugin.config_version, "0.1.0")
        self.assertEqual(config.deepseek.api_key, "")
        self.assertEqual(config.deepseek.voice_id, "stella")
        self.assertEqual(config.deepseek.timeout_seconds, 60)
        for voice in ("stella", "tide"):
            self.assertEqual(models.DeepSeekSectionConfig(voice_id=voice).voice_id, voice)
        for bad in ({"voice_id": "echo"}, {"timeout_seconds": 4}, {"timeout_seconds": 301}):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                models.DeepSeekSectionConfig(**bad)
        self.assertEqual(models.DeepSeekSectionConfig(api_key="").api_key, "")
        extra = models.DeepSeekSectionConfig.model_json_schema()["properties"]["api_key"]
        self.assertEqual(extra["input_type"], "password")

    def test_sdk_discovers_tool_and_command_without_old_action(self):
        from maibot_sdk.components import collect_components

        instance, _ = make_plugin()
        components = collect_components(instance)
        self.assertEqual({item["name"] for item in components}, {plugin_module.TOOL_NAME, plugin_module.COMMAND_NAME})
        by_name = {item["name"]: item for item in components}
        tool = by_name[plugin_module.TOOL_NAME]
        self.assertEqual(tool["type"], "TOOL")
        self.assertEqual(tool["metadata"]["handler_name"], "deepseek_tts_speak")
        self.assertEqual(tool["metadata"].get("visibility"), "visible")
        params = tool["metadata"].get("parameters")
        self.assertTrue(params)
        command = by_name[plugin_module.COMMAND_NAME]
        self.assertEqual(command["type"], "COMMAND")
        self.assertEqual(command["metadata"]["handler_name"], "command_dtts")
        self.assertEqual(command["metadata"].get("command_pattern"), plugin_module.COMMAND_PATTERN.pattern)

    def test_host_factory_exports_fresh_plugin_instances(self):
        import importlib
        from support import PACKAGE_NAME

        package = importlib.import_module(PACKAGE_NAME)
        first = package.create_plugin()
        second = plugin_module.create_plugin()
        self.assertIsInstance(first, plugin_module.DeepSeekTTSPlugin)
        self.assertIsInstance(second, plugin_module.DeepSeekTTSPlugin)
        self.assertIsNot(first, second)
        self.assertIn("create_plugin", package.__all__)

    def test_host_lifecycle_hooks_are_async_noops(self):
        plugin, _ = make_plugin()
        required = ("on_load", "on_unload", "on_config_update")
        for hook in required:
            self.assertIsNot(getattr(DeepSeekTTSPlugin, hook), getattr(plugin_module.MaiBotPlugin, hook))
            self.assertTrue(inspect.iscoroutinefunction(getattr(DeepSeekTTSPlugin, hook)))
        asyncio.run(plugin.on_load())
        asyncio.run(plugin.on_unload())
        asyncio.run(plugin.on_config_update("self", {}, "0.1.0"))

    def test_normalize_config_accepts_template_shape(self):
        instance, _ = make_plugin(key="")
        self.assertEqual(instance.config.deepseek.api_key, "")
        self.assertIsInstance(instance.config, models.DeepSeekTTSConfig)


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_success_sends_base64_voice_to_injected_stream(self):
        plugin, transport = make_plugin()
        result = await plugin.deepseek_tts_speak(text="  你好  ", stream_id="stream-1", group_id="ignored")
        self.assertTrue(result["success"])
        self.assertIn("女声", result["content"])
        self.assertEqual(result["data"], {"voice_id": "stella", "duration_seconds": 1.0, "characters": 2})
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(len(plugin._ctx.send.custom_calls), 1)
        self.assertEqual(plugin._ctx.send.text_calls, [])
        custom_type, wav_bytes, stream_id, kwargs = decode_voice(plugin._ctx.send.custom_calls[0])
        self.assertEqual((custom_type, stream_id), ("voice", "stream-1"))
        self.assertEqual(kwargs, {})
        with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
            self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, 24000))
            self.assertEqual(reader.readframes(reader.getnframes()), PCM)
        self.assertNotIn(FAKE_KEY, str(result))

    async def test_tool_uses_tide_and_live_config_update(self):
        plugin, transport = make_plugin(voice="tide")
        result = await plugin.deepseek_tts_speak(text="男声", chat_id="chat-2")
        self.assertTrue(result["success"])
        self.assertIn("男声", result["content"])
        self.assertEqual(decode_voice(plugin._ctx.send.custom_calls[-1])[2], "chat-2")
        plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}, "deepseek": {"api_key": "sk-new-fixture", "voice_id": "stella"}}
        )
        result = await plugin.deepseek_tts_speak(text="更新", stream_id="stream-3")
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["voice_id"], "stella")
        self.assertIn("女声", result["content"])
        self.assertIn("stella", transport.requests[-1].body.decode("utf-8"))
        self.assertEqual(transport.requests[-1].headers["Authorization"], "Bearer sk-new-fixture")

    async def test_tool_context_field_fallbacks(self):
        cases = [
            ({"stream_id": "s1", "chat_id": "ignored"}, "s1"),
            ({"chat_id": "s2"}, "s2"),
            ({"session_id": "s3"}, "s3"),
            ({"conversation_id": "s4"}, "s4"),
            ({"group_id": "g1"}, "group:g1"),
            ({"user_id": "u1"}, "private:u1"),
        ]
        for kwargs, expected in cases:
            with self.subTest(expected=expected):
                plugin, _ = make_plugin()
                result = await plugin.deepseek_tts_speak(text="目标", **kwargs)
                self.assertTrue(result["success"])
                self.assertEqual(decode_voice(plugin._ctx.send.custom_calls[0])[2], expected)

    async def test_tool_missing_stream_or_text_or_key_makes_no_request(self):
        cases = [
            ({}, "会话标识"),
            ({"stream_id": "s", "text": "   "}, "文本为空"),
            ({"stream_id": "s", "text": None}, "字符串"),
        ]
        for kwargs, expected in cases:
            with self.subTest(expected=expected):
                plugin, transport = make_plugin()
                result = await plugin.deepseek_tts_speak(**kwargs)
                self.assertFalse(result["success"])
                self.assertIn(expected, result["error"])
                self.assertEqual(transport.requests, [])
                self.assertEqual(plugin._ctx.send.custom_calls, [])
        plugin, transport = make_plugin(key="")
        result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("API Key", result["error"])
        self.assertEqual(transport.requests, [])

    async def test_tool_disabled_or_unconfigured(self):
        plugin, transport = make_plugin(enabled=False)
        result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("禁用", result["error"])
        self.assertEqual(transport.requests, [])
        bare, bare_transport = make_plugin(configure=False)
        result = await bare.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("尚未加载", result["error"])
        self.assertEqual(bare_transport.requests, [])

    async def test_tool_send_custom_false_is_failure(self):
        plugin, transport = make_plugin()
        plugin._ctx.send.custom_result = False
        result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("没有确认发送成功", result["error"])
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(len(plugin._ctx.send.custom_calls), 1)

    async def test_tool_generic_exception_never_leaks_or_logs_secret(self):
        plugin, transport = make_plugin()
        plugin._ctx.send.custom_exc = RuntimeError("secret " + FAKE_KEY)
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("RuntimeError", result["error"])
        exposed = str(result) + "\n".join(logs.output)
        self.assertNotIn(FAKE_KEY, exposed)
        self.assertNotIn("secret ", exposed)
        self.assertNotIn("secret ", result["error"])

    async def test_tool_upstream_error_logged_and_returned_redacted(self):
        body = ('{"error":{"message":"bad ' + FAKE_KEY + ' sk-upstreamfixture987"}}').encode()
        plugin, transport = make_plugin(transport=StubTransport([(401, {"content-type": "application/json"}, body)]))
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("HTTP 401", result["error"])
        exposed = str(result) + "\n".join(logs.output)
        for raw in (FAKE_KEY, "sk-upstreamfixture987"):
            self.assertNotIn(raw, exposed)
        self.assertEqual(plugin._ctx.send.custom_calls, [])
        self.assertEqual(len(transport.requests), 1)

    async def test_tool_transport_exception_logs_type_only(self):
        plugin, _ = make_plugin(transport=StubTransport(exc=RuntimeError("raw " + FAKE_KEY)))
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            result = await plugin.deepseek_tts_speak(text="你好", stream_id="s")
        self.assertFalse(result["success"])
        self.assertIn("RuntimeError", result["error"])
        output = "\n".join(logs.output) + str(result)
        self.assertNotIn(FAKE_KEY, output)
        self.assertNotIn("raw ", output)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_success_sends_voice_and_intercepts(self):
        plugin, transport = make_plugin(key="sk-cmd-fixture")
        ok, message, intercept = await plugin.command_dtts(text="/dtts 你好呀", stream_id="group-g")
        self.assertTrue(ok)
        self.assertTrue(intercept)
        self.assertIn("语音已发送", message)
        self.assertIn("女声", message)
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(plugin._ctx.send.text_calls, [])
        custom_type, wav_bytes, stream_id, _ = decode_voice(plugin._ctx.send.custom_calls[0])
        self.assertEqual((custom_type, stream_id), ("voice", "group-g"))
        self.assertEqual(wav_bytes[:4], b"RIFF")

    async def test_command_multiline_and_named_group_fallback(self):
        plugin, transport = make_plugin()
        text = "/dtts 第一行\n第二行"
        ok, _, _ = await plugin.command_dtts(text=text, stream_id="s")
        self.assertTrue(ok)
        first_body = transport.requests[-1].body.decode("utf-8")
        self.assertIn("第一行\\n第二行", first_body)
        ok, _, _ = await plugin.command_dtts(text="", matched_groups={"text": "来自命名分组"}, stream_id="s")
        self.assertTrue(ok)
        self.assertEqual(transport.requests[-1].body.decode("utf-8").count("来自命名分组"), 1)

    async def test_command_missing_text_replies_usage_and_intercepts(self):
        plugin, transport = make_plugin()
        ok, message, intercept = await plugin.command_dtts(text="/dtts   ", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("/dtts <要朗读的文本>", message)
        self.assertEqual(plugin._ctx.send.text_calls, [(('用法：/dtts <要朗读的文本>。', 's'), {})])
        self.assertEqual(transport.requests, [])
        self.assertEqual(plugin._ctx.send.custom_calls, [])

    async def test_command_missing_stream_does_not_guess_target(self):
        plugin, transport = make_plugin()
        ok, message, intercept = await plugin.command_dtts(text="/dtts 你好")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("会话标识", message)
        self.assertEqual(plugin._ctx.send.text_calls, [])
        self.assertEqual(transport.requests, [])

    async def test_command_disabled_reports_error_without_network(self):
        plugin, transport = make_plugin(enabled=False)
        ok, message, intercept = await plugin.command_dtts(text="/dtts 你好", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("禁用", message)
        self.assertEqual(len(plugin._ctx.send.text_calls), 1)
        self.assertIn("禁用", plugin._ctx.send.text_calls[0][0][0])
        self.assertEqual(transport.requests, [])

    async def test_command_service_error_replies_redacted_and_single_attempt(self):
        body = ('{"error":{"message":"quota issue for ' + FAKE_KEY + ' / sk-cmdupstream12345"}}').encode()
        plugin, transport = make_plugin(transport=StubTransport([(402, {"content-type": "application/json"}, body)]))
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            ok, message, intercept = await plugin.command_dtts(text="/dtts 你好", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("余额或额度不足", message)
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(len(plugin._ctx.send.text_calls), 1)
        to_user = message + plugin._ctx.send.text_calls[0][0][0] + "\n".join(logs.output)
        self.assertNotIn(FAKE_KEY, to_user)
        self.assertNotIn("sk-cmdupstream12345", to_user)
        self.assertIn("[已隐藏]", to_user)

    async def test_command_send_voice_false_reports_failure(self):
        plugin, _ = make_plugin()
        plugin._ctx.send.custom_result = False
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING"):
            ok, message, intercept = await plugin.command_dtts(text="/dtts 你好", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("没有确认发送成功", message)
        self.assertEqual(len(plugin._ctx.send.text_calls), 1)

    async def test_command_text_reply_exception_is_contained(self):
        plugin, _ = make_plugin(key="")
        plugin._ctx.send.text_exc = RuntimeError("secret " + FAKE_KEY)
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            ok, message, intercept = await plugin.command_dtts(text="/dtts 你好", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("API Key", message)
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output) + message)

    async def test_unexpected_command_exception_sanitized(self):
        plugin, _ = make_plugin()
        plugin._ctx.send.custom_exc = RuntimeError("secret " + FAKE_KEY)
        with self.assertLogs("plugin.maibot_deepseek_tts", level="WARNING") as logs:
            ok, message, intercept = await plugin.command_dtts(text="/dtts 你好", stream_id="s")
        self.assertFalse(ok)
        self.assertTrue(intercept)
        self.assertIn("RuntimeError", message)
        self.assertNotIn(FAKE_KEY, message + "\n".join(logs.output))
        self.assertNotIn("secret ", message + "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
