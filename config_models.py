"""插件配置模型；密钥只来自本配置，不出现在默认值中。"""

from __future__ import annotations

from typing import Literal

from maibot_sdk import Field, PluginConfigBase


class PluginSectionConfig(PluginConfigBase):
    enabled: bool = Field(
        default=True,
        description="是否启用 DeepSeek 语音合成。",
        json_schema_extra={"label": "启用插件"},
    )
    config_version: str = Field(
        default="1.0.1",
        description="配置文件版本。",
        json_schema_extra={"label": "配置版本", "hidden": True},
    )


class DeepSeekSectionConfig(PluginConfigBase):
    api_key: str = Field(
        default="",
        description="DeepSeek API Key；只保存在本机插件配置中，用于 Bearer 鉴权。",
        json_schema_extra={
            "label": "DeepSeek API Key",
            "placeholder": "sk-...",
            "hint": "填写可调用语音合成端点的 Key；不要填写 Bearer 前缀，不要把真实 Key 提交到仓库。",
            "input_type": "password",
        },
    )
    voice_id: Literal["stella", "tide"] = Field(
        default="stella",
        description="合成音色：stella 为女声，tide 为男声。",
        json_schema_extra={"label": "音色", "hint": "stella：女声；tide：男声。"},
    )
    timeout_seconds: int = Field(
        default=60,
        ge=5,
        le=300,
        description="单次语音合成请求的超时时间（秒）。",
        json_schema_extra={"label": "请求超时（秒）"},
    )


class DeepSeekTTSConfig(PluginConfigBase):
    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    deepseek: DeepSeekSectionConfig = Field(default_factory=DeepSeekSectionConfig)
