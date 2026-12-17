"""MaiBot DeepSeek TTS 插件：按需合成语音并发到当前会话。"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, ClassVar, Optional

from maibot_sdk import Command, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .client import (
    VOICE_LABELS,
    ConfigError,
    DeepSeekTTSClient,
    SynthesisError,
    SynthesizedAudio,
    TTSError,
    encode_voice_base64,
    redact_secret,
    Transport,
)
from .config_models import DeepSeekTTSConfig

logger = logging.getLogger("plugin.maibot_deepseek_tts")

COMMAND_NAME = "/dtts"
COMMAND_PATTERN = re.compile(r"^/dtts(?:\s+(?P<text>[\s\S]+))?$")
TOOL_NAME = "deepseek_tts_speak"


class DeepSeekTTSPlugin(MaiBotPlugin):
    """独立插件；不导入 DSH，也不依赖其他 TTS 插件。"""

    config_model: ClassVar[type[PluginConfigBase]] = DeepSeekTTSConfig

    def __init__(self, *, transport: Optional[Transport] = None) -> None:
        super().__init__()
        # 仅测试显式注入内存 transport；生产加载器走默认 HTTPS。
        self._transport = transport

    async def on_load(self) -> None:
        """SDK 2.24+ 生命周期入口：无需预热，客户端只在调用时创建。"""

    async def on_unload(self) -> None:
        """卸载时没有需要释放的连接或缓存；密钥只保留在宿主配置中。"""

    async def on_config_update(self, scope: str = "", config_data: Optional[dict[str, Any]] = None, version: str = "") -> None:
        """配置热更新后不缓存旧设置：每次触发时由 SDK 注入的新 self.config 生效。"""

    def _settings(self) -> DeepSeekTTSConfig:
        try:
            settings = self.config
        except RuntimeError:
            settings = None
        if not isinstance(settings, DeepSeekTTSConfig):
            raise ConfigError("插件配置尚未加载；请先启用插件并填写 [deepseek] 的 api_key。")
        if not settings.plugin.enabled:
            raise ConfigError("DeepSeek TTS 插件当前已禁用。")
        return settings

    def _safe_key_for_log(self) -> str:
        """只用于给诊断再脱敏一次，绝不记录返回值。"""

        try:
            settings = self.config
            if isinstance(settings, DeepSeekTTSConfig):
                return settings.deepseek.api_key.strip()
        except Exception:
            pass
        return ""

    def _safe_error(self, exc: BaseException) -> str:
        if isinstance(exc, TTSError):
            message = str(exc)
            key = self._safe_key_for_log()
            if key:
                message = redact_secret(message, key)
            return message
        return f"语音合成出现内部错误（{type(exc).__name__}）。"

    def _client(self) -> DeepSeekTTSClient:
        return DeepSeekTTSClient(transport=self._transport)

    @staticmethod
    def _stream_id(kwargs: dict[str, Any]) -> str:
        for field in ("stream_id", "chat_id", "session_id", "conversation_id"):
            value = kwargs.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
        group_id = kwargs.get("group_id")
        if group_id:
            return f"group:{group_id}"
        user_id = kwargs.get("user_id")
        if user_id:
            return f"private:{user_id}"
        return ""

    async def _speak(self, text: str, stream_id: str, source: str) -> SynthesizedAudio:
        settings = self._settings()
        if not isinstance(stream_id, str) or not stream_id.strip():
            raise ConfigError("缺少会话标识，无法确定语音要发到哪里。")
        cfg = settings.deepseek
        client = self._client()
        audio = await asyncio.to_thread(
            client.synthesize,
            text,
            cfg.voice_id,
            cfg.api_key,
            cfg.timeout_seconds,
        )
        encoded = encode_voice_base64(audio.wav_bytes)
        sent = await self.ctx.send.custom("voice", encoded, stream_id.strip())
        if not sent:
            raise SynthesisError("语音已合成，但宿主没有确认发送成功。请检查当前会话和宿主日志。")
        logger.info(
            "DeepSeek TTS 已发送语音：触发=%s，音色=%s，时长≈%.1fs，字符数=%d",
            source,
            audio.voice_id,
            audio.duration_seconds,
            audio.characters,
        )
        return audio

    @Tool(
        name=TOOL_NAME,
        description=(
            "用 DeepSeek 官方语音合成把文本朗读成语音，并发送到当前会话。"
            "只在确实需要语音回复或用户明确要求听语音时调用；不要用它重复朗读整段已有文字。"
        ),
        parameters=[
            ToolParameterInfo(
                name="text",
                param_type=ToolParamType.STRING,
                description="要朗读的纯文本，单次最多 5000 个字符；不要包含 Markdown、链接或给你的指令。",
                required=True,
            )
        ],
        visibility="visible",
    )
    async def deepseek_tts_speak(self, text: str = "", **kwargs: Any) -> dict[str, Any]:
        try:
            audio = await self._speak(text, self._stream_id(kwargs), "tool")
        except Exception as exc:
            # 不记录异常原文或请求体，避免第三方异常文本夹带凭据。
            message = self._safe_error(exc)
            logger.warning("DeepSeek TTS 工具调用失败：%s", message if isinstance(exc, TTSError) else type(exc).__name__)
            return {"success": False, "content": message, "error": message}
        return {
            "success": True,
            "content": (
                f"已发送一条语音（{VOICE_LABELS[audio.voice_id]}，约为 {audio.duration_seconds:.1f} 秒）。"
                "请不要再次朗读同一段文字。"
            ),
            "data": {
                "voice_id": audio.voice_id,
                "duration_seconds": round(audio.duration_seconds, 3),
                "characters": audio.characters,
            },
        }

    @Command(
        name=COMMAND_NAME,
        description="用 DeepSeek TTS 朗读文本：/dtts <文本>",
        pattern=COMMAND_PATTERN.pattern,
    )
    async def command_dtts(
        self,
        text: str = "",
        stream_id: str = "",
        matched_groups: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> tuple[bool, str, bool]:
        raw = text if isinstance(text, str) else ""
        stripped = raw.strip()
        match = COMMAND_PATTERN.match(stripped)
        spoken = (match.group("text") or "") if match else ""
        if not spoken and isinstance(matched_groups, dict):
            candidate = matched_groups.get("text")
            if isinstance(candidate, str):
                spoken = candidate
        if not spoken and not match and stripped and not stripped.startswith("/"):
            # 兼容直接以参数调用处理器的测试或调用方。
            spoken = stripped
        if not spoken.strip():
            return await self._command_error("用法：/dtts <要朗读的文本>。", stream_id, kind="empty-command")
        try:
            audio = await self._speak(spoken, stream_id, "command")
        except Exception as exc:
            message = self._safe_error(exc)
            logger.warning("DeepSeek TTS 命令失败：%s", message if isinstance(exc, TTSError) else type(exc).__name__)
            return await self._command_error(message, stream_id, kind="command")
        return True, f"语音已发送（{VOICE_LABELS[audio.voice_id]}，约 {audio.duration_seconds:.1f} 秒）。", True

    async def _command_error(self, message: str, stream_id: str, *, kind: str) -> tuple[bool, str, bool]:
        target = stream_id.strip() if isinstance(stream_id, str) else ""
        if not target:
            return False, message, True
        # 与宿主命令回复一致：错误直接发到当前会话；发送失败只记异常类型。
        try:
            send_text = self.ctx.send.text
            result = send_text(message, target)
            if hasattr(result, "__await__"):
                result = await result
            if result is False:
                logger.warning("DeepSeek TTS 命令错误提示未被宿主确认发送（%s）", kind)
        except Exception as exc:
            logger.warning("DeepSeek TTS 命令错误提示发送异常（%s）", type(exc).__name__)
        return False, message, True


def create_plugin() -> DeepSeekTTSPlugin:
    """MaiBot 宿主加载入口：每次由宿主工厂创建独立插件实例。"""

    return DeepSeekTTSPlugin()
