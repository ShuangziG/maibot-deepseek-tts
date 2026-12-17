<div align="center">

<img src="icon.svg" width="148" alt="DeepSeek TTS 插件图标：蓝色鲸鱼与斜置麦克风">

# DeepSeek TTS

**基于DeepSeek官方API的TTS插件，支持男女两种音色，按字符计费。**

把想说的话，变成一条真正发到聊天里的语音。

[![Release](https://img.shields.io/github/v/release/ShuangziG/maibot-deepseek-tts?label=Release&color=4D6BFE)](https://github.com/ShuangziG/maibot-deepseek-tts/releases)
[![MaiBot](https://img.shields.io/badge/MaiBot-1.4.x-4D6BFE)](https://docs.maibot.chat/)
[![SDK](https://img.shields.io/badge/SDK-2.7.1%2B-79a7b8)](https://github.com/Mai-with-u/maibot-plugin-sdk)
[![Python](https://img.shields.io/badge/Python-3.12-79a7b8?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

</div>

给 MaiBot 装上 DeepSeek TTS，再填一个可用的 DeepSeek API Key，麦麦就能用**女声或男声**把文字读出来。可以让它按对话需要主动发一条语音，也可以用 `/dtts` 指定要读的内容。

插件直接请求 DeepSeek 官方语音合成端点，不依赖 DSH 登录、DSH Provider 或其他 TTS 插件，也不需要额外部署语音服务。

## 两种音色，两种开口方式

| 音色 | `voice_id` | 说明 |
| --- | --- | --- |
| 女声 | `stella` | 默认音色 |
| 男声 | `tide` | 在配置里切换 |

### 让麦麦自己决定什么时候说

插件向 MaiBot 注册了一个可见工具 **`deepseek_tts_speak`**。工具只有一个必填参数 `text`：要朗读的纯文本。

> 用户：“用语音跟我说句晚安。”
>
> 麦麦调用 `deepseek_tts_speak(text="晚安，今天也辛苦了。")`，当前会话收到一条语音。

是否调用由模型根据对话意图决定。它是**按需语音**，并非每条消息都自动朗读。

### 用手动命令点播

```text
/dtts 今天也要好好吃饭。
```

命令直接把后面的文字送去合成，不经过模型改写。只输入 `/dtts` 而没有文本时会回复用法。合成后的语音发回发起命令的会话；私聊回私聊，群聊回原群。

## 从文字到聊天里的一条语音

```text
你的文字（最多 5000 字符）
          │
          ▼
POST https://api.deepseek.com/v1/tools/tts
Authorization: Bearer <配置中的 API Key>
          │
          ▼
24 kHz · 16-bit · 单声道 PCM
          │  插件本地封装 WAV、Base64 编码
          ▼
ctx.send.custom("voice", …)  →  当前会话
```

DeepSeek 的 TTS 不在 OpenAI 风格的 `/v1/audio/speech`，也不是聊天补全模型。本插件使用的是 DSH 内置 DeepSeek 语音 Provider 同款的工具端点，请求体为：

```json
{"text": "今天也要好好吃饭。", "voice_id": "stella", "format": "pcm", "filter_markdown": false}
```

插件收到完整音频后才会发送，不做边下边播；请求不自动重试、不跟随重定向。

## 安装

把插件放到 **MaiBot 实际运行的那个 bot 实例**的 `plugins/maibot-deepseek-tts/` 目录。目录名与插件 ID 保持一致。

任选一种方式：

- **下载压缩包**：到 [Releases](https://github.com/ShuangziG/maibot-deepseek-tts/releases/latest) 下载 `maibot-deepseek-tts-v1.0.0.zip`，解压到 MaiBot 的 `plugins` 目录，得到 `plugins/maibot-deepseek-tts/`。
- **从仓库获取**：

  ```powershell
  git clone https://github.com/ShuangziG/maibot-deepseek-tts.git maibot-deepseek-tts
  ```

把 `maibot-deepseek-tts` 整个目录移入实际运行的 MaiBot 的 `plugins` 目录，然后由宿主加载或热重载插件。

## 填上 API Key

把插件目录里的 `config.toml.example` 复制为同目录的 `config.toml`，填入你的 DeepSeek API Key：

```toml
[plugin]
enabled = true
config_version = "0.1.0"

[deepseek]
api_key = "你的 DeepSeek API Key"  # 换成真实 Key，不要带 Bearer 前缀
voice_id = "stella"               # stella = 女声（默认），tide = 男声
timeout_seconds = 60              # 5–300 秒
```

| 配置项 | 默认值 | 作用 |
| --- | --- | --- |
| `[plugin].enabled` | `true` | 是否启用语音合成 |
| `[deepseek].api_key` | 空 | DeepSeek API Key；必须填写，只保存在本机配置中 |
| `[deepseek].voice_id` | `stella` | 输出音色：`stella` 女声 / `tide` 男声 |
| `[deepseek].timeout_seconds` | `60` | 单次合成请求超时，可设 5–300 秒 |

如果宿主提供插件配置页，也可以在页面中填写这些字段。插件每次调用读取当前配置，修改后不需要重新安装。

> **Key 需要能调用这个语音工具端点。** 仅有普通聊天权限不代表一定有权合成。配置里的 Key 只应留在本机，`config.toml` 已被仓库的 `.gitignore` 排除。

## 费用与限制

- **按提交字符计费。** 账单来自 DeepSeek，而不是 MaiBot。按 DSH 内置 Provider 的口径，汉字计 2 个计费单位、单次请求最多 10000 单位；本插件更保守，每次最多提交 **5000 个字符**。实际单价、额度和可用范围以 DeepSeek 账户及服务端为准。
- **不会偷偷重复提交。** 失败不自动重试，避免超时后重复计费；但一次成功提交只要已经到达服务端，是否计费就不由插件决定。
- **这是语音合成，不是声音克隆。** 只提供 `stella` 与 `tide` 两种固定音色，不需要上传参考音频。
- **长文本会直接提示超限。** 不会自动拆分后用多份请求绕过单次上限。

## 错误会怎么说

典型错误会转成中文提示，而不是把上游响应整页丢给聊天：

| 情况 | 插件给出的方向 |
| --- | --- |
| `400` | 文本被拒绝，换一段内容再试 |
| `401` / `403` | Key 无效、无权限或该凭据不能使用此端点 |
| `402` | 余额或额度不足 |
| `404` | 当前端点或模型服务不可用 |
| `408` / `504` | 合成超时，可稍后重试或调大超时时间 |
| `413` | 提交文本过大 |
| `429` / `503` | 请求被限流或服务繁忙 |
| `5xx` | DeepSeek 服务暂不可用 |
| `200` 却不是音频 | 上游返回 JSON/文本、音频为空或 PCM 数据不完整，按失败处理 |

宿主没有确认发送语音时，工具也会如实报告失败，不会声称已经送达。

## 隐私与密钥边界

- API Key 只从 `[deepseek].api_key` 读取，源码、配置模板和仓库不包含真实 Key。
- Key 只进入 HTTPS 请求的 `Authorization` 头，不进入 URL、请求 JSON、日志、聊天消息或返回给模型的工具结果。
- 上游错误只保留短的 JSON `message`，先替换当前 Key，再遮蔽 Bearer 串和 `sk-…` 形式，并截断长度；HTML、非 JSON、超大错误页不直接展示。
- 音频在内存中处理，不落地保存为临时文件；宿主是否存储已发送的语音由 MaiBot 决定。
- 要合成的文字会发送给 DeepSeek 的官方 HTTPS 端点。敏感内容请先自行判断是否适合交给第三方服务。

## 插件包结构

```text
maibot-deepseek-tts/
├── _manifest.json          # MaiBot 扩展清单：名称、版本、作者、图标、兼容范围
├── __init__.py             # 导出插件类与宿主工厂入口
├── plugin.py               # Tool、/dtts 命令、发送逻辑与生命周期
├── config_models.py        # 强类型配置与 WebUI 字段说明
├── client.py               # 标准库 HTTPS 客户端、协议、WAV 封装、脱敏
├── icon.svg                # DeepSeek 蓝鲸与斜置麦克风插件图标
├── config.toml.example     # 不含密钥的配置模板
├── tests/                  # 离线单元测试与替身（仅仓库开发使用）
├── README.md
└── LICENSE
```

运行时只用 Python 标准库，不需要安装额外的 Python 第三方包。`tests/` 依赖 MaiBot Plugin SDK。

## 本地验证

在插件目录运行：

```powershell
python -m unittest discover -s tests -v
```

测试使用内存传输替身和宿主替身，覆盖：

- 固定端点、POST 方法、Bearer 鉴权头、请求 JSON、两会话字段与两会话发送；
- PCM 到 WAV 的采样率、声道、位深和数据一致性，女声与男声切换；
- 空 Key、空文本、超长文本、非法音色、非 200 状态、200 JSON 错误与截断；
- Key 和错误细节脱敏、不自动重试、宿主发送失败；
- 工具与 `/dtts` 命令的成功/失败、配置热更新、SDK 组件注册和宿主工厂。

**验证范围说明：** 上述测试全部离线完成，不代表真实服务响应。发布前未使用真实 API Key 做端到端合成与真实聊天投递验证；这两项取决于你的 Key 权限、账户额度和实际 MaiBot 运行环境。

## 许可证

[MIT](LICENSE) © 2026 Evil双子
