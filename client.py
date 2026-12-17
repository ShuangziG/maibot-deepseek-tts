"""DeepSeek 语音合成的无状态 HTTP 客户端与 PCM/WAV 工具。

生产请求固定发往 DeepSeek 官方工具端点，不跟随重定向、不自动重试、不依赖 DSH。
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import re
import socket
import ssl
import wave
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Tuple
from urllib.parse import urlsplit

TTS_ENDPOINT = "https://api.deepseek.com/v1/tools/tts"
VOICE_IDS = ("stella", "tide")
VOICE_LABELS = {"stella": "女声", "tide": "男声"}
SAMPLE_RATE = 24000
CHANNELS = 1
SAMPLE_WIDTH = 2
MAX_TEXT_CHARS = 5000
MAX_AUDIO_BYTES = 32 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MAX_ERROR_MESSAGE = 300
READ_CHUNK = 64 * 1024
REDACTED = "[已隐藏]"


class TTSError(Exception):
    """可直接展示给用户的错误；消息不包含 API Key。"""


class ConfigError(TTSError):
    """本地配置或输入不满足请求条件。"""


class SynthesisError(TTSError):
    """请求、服务响应或发送阶段失败。"""


@dataclass(frozen=True)
class Request:
    """一次待发送的 HTTP 请求。"""

    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes
    timeout: float


@dataclass(frozen=True)
class SynthesizedAudio:
    """已封装为 WAV 的音频及少量元数据，不含请求密钥。"""

    wav_bytes: bytes
    voice_id: str
    duration_seconds: float
    characters: int


# transport(request) -> (status, headers, body)；headers 的键按小写读取。
Transport = Callable[[Request], Tuple[int, Mapping[str, str], bytes]]


def redact_secret(value: str, secret: str = "") -> str:
    """从诊断文本中移除配置的密钥，并遮蔽常见的 Bearer / sk- 形式。"""

    text = str(value)
    if secret:
        text = text.replace(secret, REDACTED)
    text = re.sub(r"(?i)Bearer\s+\S+", "Bearer " + REDACTED, text)
    text = re.sub(r"\bsk-[A-Za-z0-9_\-]{6,}\b", "sk-" + REDACTED, text)
    return text


def validate_text(text: Any) -> str:
    """整理朗读文本，拒绝空文本和超过保守上限的输入。"""

    if not isinstance(text, str):
        raise ConfigError("要朗读的文本必须是字符串。")
    cleaned = text.strip()
    if not cleaned:
        raise ConfigError("要朗读的文本为空。")
    if len(cleaned) > MAX_TEXT_CHARS:
        raise ConfigError(
            f"要朗读的文本过长（{len(cleaned)} 个字符）；单次最多 {MAX_TEXT_CHARS} 个字符，请缩短后重试。"
        )
    return cleaned


def _validate_key(api_key: Any) -> str:
    if not isinstance(api_key, str) or not api_key.strip():
        raise ConfigError("尚未配置 DeepSeek API Key。请在插件配置的 [deepseek] 段填写 api_key，然后重试。")
    key = api_key.strip()
    # HTTP 头不允许控制字符；这里只给出位置类别，不回显任何密钥内容。
    if any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise ConfigError("DeepSeek API Key 含有空白或非 ASCII 字符，请只粘贴 Key 本身。")
    return key


def wrap_pcm_as_wav(pcm: bytes) -> bytes:
    """把 24 kHz / 16-bit / 单声道 s16le PCM 封装成 WAV。"""

    if not pcm:
        raise SynthesisError("语音合成失败：PCM 音频为空。")
    if len(pcm) % SAMPLE_WIDTH != 0:
        raise SynthesisError("语音合成失败：PCM 数据长度不是完整的 16 位采样帧。")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(CHANNELS)
        writer.setsampwidth(SAMPLE_WIDTH)
        writer.setframerate(SAMPLE_RATE)
        writer.writeframes(pcm)
    return buffer.getvalue()


def encode_voice_base64(wav_bytes: bytes) -> str:
    """把 WAV 编码为宿主 send.custom('voice') 所需的 Base64 字符串。"""

    return base64.b64encode(wav_bytes).decode("ascii")


def _service_detail(body: bytes, secret: str) -> Optional[str]:
    """只保留服务返回的 JSON 错误消息，移除密钥并限制长度。"""

    if not body or len(body) > MAX_ERROR_BYTES:
        return None
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    message: Any = None
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
    elif isinstance(error, str):
        message = error
    if not isinstance(message, str):
        candidate = payload.get("message", payload.get("detail"))
        message = candidate if isinstance(candidate, str) else None
    if message is None:
        return None
    cleaned = " ".join(redact_secret(message, secret).split())
    if not cleaned:
        return None
    return cleaned[:MAX_ERROR_MESSAGE]


def _explain_status(status: int) -> str:
    if status == 400:
        return "请求被拒绝（HTTP 400）：请检查文本是否为空、过长或包含不支持的字符。"
    if status == 401:
        return "鉴权失败（HTTP 401）：请检查 DeepSeek API Key 是否正确，以及该 Key 是否可用语音合成。"
    if status == 402:
        return "余额或额度不足（HTTP 402）：请检查 DeepSeek 账户余额或语音合成额度。"
    if status == 403:
        return "访问被拒绝（HTTP 403）：请检查该 API Key 的权限，或当前账户是否已开通语音合成。"
    if status == 404:
        return "语音合成端点不可用（HTTP 404）：请确认当前账户已开通该服务。"
    if status == 408:
        return "语音合成超时（HTTP 408），请稍后重试。"
    if status == 413:
        return "提交的文本过大（HTTP 413），请缩短后重试。"
    if status in (429, 503):
        return f"请求过于频繁或服务繁忙（HTTP {status}），请稍后重试。"
    if status == 504:
        return "语音合成超时（HTTP 504），请稍后重试。"
    if 300 <= status < 400:
        return f"服务返回了重定向（HTTP {status}），已停止且未跟随。"
    if 500 <= status:
        return f"服务暂时不可用（HTTP {status}），请稍后重试。"
    return f"语音合成失败（HTTP {status}）。"


def _http_post(request: Request) -> Tuple[int, Mapping[str, str], bytes]:
    """用标准库 https 发出一次 POST，不跟随重定向，流式分块读取响应。"""

    parsed = urlsplit(request.url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ConfigError("语音合成端点必须是 HTTPS 地址。")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    connection = http.client.HTTPSConnection(
        parsed.hostname,
        parsed.port,
        timeout=request.timeout,
        context=ssl.create_default_context(),
    )
    try:
        connection.request(request.method, path, body=request.body, headers=dict(request.headers))
        response = connection.getresponse()
        status = int(response.status)
        headers = {key.lower(): value for key, value in response.getheaders()}
        audio_response = status == 200
        limit = MAX_AUDIO_BYTES if audio_response else MAX_ERROR_BYTES
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                if audio_response:
                    raise SynthesisError("服务返回的音频过长（超过 32 MiB），已停止读取。")
                # 错误页过大时只保留超出上限的事实，诊断退回状态码。
                return status, headers, b""
            chunks.append(chunk)
        return status, headers, b"".join(chunks)
    finally:
        connection.close()


class DeepSeekTTSClient:
    """调用 `POST /v1/tools/tts` 并把 PCM 响应封装成 WAV。"""

    def __init__(self, *, endpoint: str = TTS_ENDPOINT, transport: Optional[Transport] = None) -> None:
        self._endpoint = endpoint
        self._transport = transport or _http_post

    def build_request(self, text: str, voice_id: str, api_key: str, timeout_seconds: float = 60) -> Request:
        """构造唯一一种请求；body 与鉴权头在这里一次定型。"""

        cleaned = validate_text(text)
        if voice_id not in VOICE_IDS:
            raise ConfigError("不支持的音色；可用值为 stella（女声）或 tide（男声）。")
        key = _validate_key(api_key)
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ConfigError("请求超时必须是正数秒。")
        body = json.dumps(
            {"text": cleaned, "voice_id": voice_id, "format": "pcm", "filter_markdown": False},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "audio/pcm, application/octet-stream",
        }
        return Request("POST", self._endpoint, headers, body, float(timeout_seconds))

    def synthesize(self, text: str, voice_id: str, api_key: str, timeout_seconds: float = 60) -> SynthesizedAudio:
        """执行一次合成；任何失败均转为不含密钥的 TTSError。"""

        request = self.build_request(text, voice_id, api_key, timeout_seconds)
        secret = _validate_key(api_key)
        try:
            status, headers, body = self._transport(request)
        except TTSError:
            raise
        except (TimeoutError, socket.timeout):
            raise SynthesisError(f"语音合成请求超时（{timeout_seconds:g} 秒），请稍后重试。") from None
        except Exception as exc:
            raise SynthesisError(f"语音合成请求失败：网络连接异常（{type(exc).__name__}）。") from None

        status = int(status)
        if not isinstance(body, (bytes, bytearray)):
            raise SynthesisError("语音合成失败：传输层返回了无法识别的响应。")
        raw = bytes(body)
        content_type = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "content-type":
                content_type = str(value).lower()
                break

        detail = _service_detail(raw, secret)
        if status != 200:
            message = _explain_status(status)
            if detail:
                message += " 服务返回：" + detail
            raise SynthesisError(message)
        if content_type.startswith("application/json") or content_type.startswith("text/"):
            message = "语音合成失败：服务返回了文本响应而不是音频。"
            if detail:
                message += " 服务返回：" + detail
            raise SynthesisError(message)
        if not raw:
            raise SynthesisError("语音合成失败：服务返回了空音频。")
        wav_bytes = wrap_pcm_as_wav(raw)
        duration = len(raw) / float(SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS)
        return SynthesizedAudio(wav_bytes=wav_bytes, voice_id=voice_id, duration_seconds=duration, characters=len(request_text(request)))

def request_text(request: Request) -> str:
    """读取请求里的朗读文本（只用于统计字符数）。"""

    return str(json.loads(request.body.decode("utf-8")).get("text", ""))
