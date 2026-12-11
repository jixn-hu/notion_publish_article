# 外部 API 调用指南

外部 API 复用墨流工作台的文章、账号与发布器。先在界面启用目标平台、添加账号并完成登录，然后通过 API 创建文章和提交发布任务。浏览器平台仍需要运行墨流的电脑有桌面和可用浏览器。

工作台左侧 **API 接入** 页面展示启用状态、调用地址和接口清单。API 密钥是其他 AI 调用本系统时使用的访问凭证；启用后自动保存，可通过 **显示密钥 / 隐藏密钥** 查看，通过 **复制密钥** 单独复制，刷新页面后仍可使用这些按钮取回已保存的密钥。点击 **一键复制给 AI** 会自动带上密钥、完整接入说明及 Python 示例。页面可修改为 AI 能访问的服务地址，也可手动填写其他密钥用于复制，手动填写不会修改服务端配置。说明预览始终使用密钥占位符，浏览器不保存密钥。

## 启用与鉴权

推荐在 **API 接入 → 调用信息** 中打开开关，立即启用，无需重启。没有已有密钥时，系统自动生成随机密钥并加密保存到本地；关闭再启用会沿用原密钥。开关状态保存在数据库中，重启后继续生效。关闭 API 只拒绝新的外部请求，已受理的发布任务继续执行。

也可继续使用环境变量方式生成密钥：

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:MOFLOW_API_KEY = "上一步生成的密钥"
python main.py
```

环境变量必须在启动服务的同一个终端中设置；本地启动不会自动读取 `.env`。Docker Compose 用户在 `.env` 中配置 `MOFLOW_API_KEY`，然后执行 `docker compose up -d` 重建容器。

尚未在前端保存开关状态时，配置 `MOFLOW_API_KEY` 会自动启用 API。前端保存的开关状态优先，因此设置了环境变量也可在前端关闭。没有本地生成的密钥时沿用环境变量密钥；一旦生成本地密钥，后续使用该密钥。

- 本地 Base URL：`http://127.0.0.1:8021/api/v1`。
- Docker 默认 Base URL：`http://127.0.0.1:8000/api/v1`。
- 每次请求携带 `Authorization: Bearer <密钥>`，或 `X-API-Key: <密钥>`。
- API 关闭或没有可用密钥时，外部 API 返回 `503`；启用后密钥错误或缺失返回 `401`。
- Swagger UI：`/docs`，点击 **Authorize** 填写密钥；OpenAPI：`/openapi.json`。

该密钥只保护 `/api/v1`，原有 `/api` 和管理界面仍是本地单用户接口。远程接入时在反向代理中只转发 `/api/v1/`，使用 HTTPS；不要将整个工作台直接开放。服务应以单进程运行（`--workers 1`），与现有自动化调度器共用部署方式。

## 接口

以下路径均相对 Base URL。请求和响应使用 JSON，媒体上传使用 multipart/form-data。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/health` | API 可用性及排队、执行中任务数量 |
| GET | `/platforms` | 平台名称、启用和配置状态、支持的内容类型 |
| GET | `/accounts?platform=csdn` | 账号 ID、名称及已保存的登录状态 |
| POST | `/media` | 上传文件，表单字段 `file`；返回本机媒体路径 |
| GET | `/articles?status=draft&q=关键词&article_type=article` | 按状态、标题或作者、内容类型查询文章 |
| POST | `/articles` | 创建文章，成功返回 `201` |
| GET | `/articles/{article_id}` | 完整文章、发布历史与各平台状态 |
| PATCH | `/articles/{article_id}` | 更新指定文章字段 |
| DELETE | `/articles/{article_id}` | 删除文章及关联任务、记录；执行发布时拒绝删除 |
| GET | `/articles/{article_id}/status` | 文章状态、各平台状态与最近 10 个任务 |
| POST | `/articles/{article_id}/publish` | 提交发布任务，立即返回 `202` |
| GET | `/publish-tasks/{task_id}` | 指定任务的进度、结果和错误 |
| GET | `/publish-tasks?article_id=1&status=failed&limit=50&offset=0` | 分页查询任务，`limit` 为 1–100 |

`/accounts` 返回数据库中最近一次检查的结果，不会打开浏览器重新检查；登录状态过期时请在工作台重新登录。

## 内容类型与平台能力

`/articles` 是文章、小绿书、视频共用的稿件接口。本文将公众号的多图配文内容统一称为“小绿书”（旧称“图文”）。创建或更新稿件时用 `article_type` 选择内容类型；发布时用 `platform_actions` 选择平台和动作，这两个维度互相独立。

| 内容类型 | `article_type` | 内容组织方式 |
| --- | --- | --- |
| 文章（默认） | `article` | 长文与穿插配图，正文写入 `content_md`；公众号官方 API 模式需要 `cover_url` |
| 小绿书（多图配文） | `image` | 公众号小绿书的官方 API 从 `content_md` 提取图片；小红书图片笔记也使用 `image`，从 `media_paths` 读取图片 |
| 视频 | `video` | `media_paths` 填一个视频文件，`content_md` 为说明文字；当前不支持发布到公众号 |

**用户要求“小绿书”时，明确使用 `article_type: "image"`；要求长文章时使用 `article_type: "article"`。** 小绿书是公众号的一种内容形式，平台标识仍是 `wechat`，不要把“小绿书”写成平台标识或类型参数值。公众号文章和小绿书共用发布 URL。 两者都先调用 `POST /articles`，再调用 `POST /articles/{article_id}/publish`。长文中插入图片仍然是 `article`；希望发布多图配文时明确填写 `image`，不要省略类型后让它落到默认的 `article`。`news` / `newspic` 是微信侧类型，不能作为本系统的 `article_type` 值。

| 平台 | 标识 | 支持的 `article_type` | 支持的动作及条件 |
| --- | --- | --- | --- |
| 微信公众号 | `wechat` | `article`、`image` | `draft`；`publish` 取决于账号方式和权限，见下方公众号专节 |
| CSDN | `csdn` | `article` | `draft`、`publish`；直发需要标签 |
| 小红书 | `xiaohongshu` | `image`、`video` | `publish`；图片笔记至少一张图片，视频只能一个文件 |
| 抖音 | `douyin` | `video` | `publish`；只能一个视频文件 |
| 视频号 | `channels` | `video` | `publish`；只能一个视频文件 |
| Bilibili | `bilibili` | `video` | `publish`；只能一个视频文件，需要标签、分区及自制/转载配置，转载还需要来源 URL |

调用时以 `GET /platforms` 的 `content_types`、`enabled`、`configured` 为准。它返回平台级能力，不能据此认定某个公众号账号拥有正式发布权限。

## 创建稿件与上传媒体

创建文章的最小请求：

```json
{
  "title": "文章标题",
  "article_type": "article",
  "content_md": "## 开始\n\n正文支持 **Markdown**。",
  "tags": ["技术", "实践"]
}
```

这只是创建本地稿件，不会立即保存到公众号或其他平台。`POST /articles` 的字段如下，`PATCH /articles/{article_id}` 可更新同名字段：

| 字段 | 类型 / 默认值 | 含义 |
| --- | --- | --- |
| `title` | string，创建时必填 | 非空标题 |
| `article_type` | string，`article` | `article` / `image` / `video`，见上方类型表 |
| `author` | string，空字符串 | 作者；公众号官方 API 文章会使用此字段 |
| `content_md` | string，空字符串 | Markdown 正文、小绿书配文或视频说明；公众号官方 API 小绿书的图片必须在这里引用 |
| `cover_url` | string，空字符串 | 封面路径；推荐填 `/media` 返回的 `path`，公众号官方 API 文章必须提供 |
| `source_url` | string，空字符串 | 原文或转载来源链接 |
| `tags` | string[]，`[]` | 标签列表，如 `["技术", "实践"]` |
| `media_paths` | string[]，`[]` | 素材路径列表；不会自动插入 Markdown，公众号官方 API 小绿书不能仅填写此字段 |
| `content_status` | string，可省略 | `draft` / `ready`，表示本地内容是否就绪，不是平台发布动作 |
| `publish_mode` | string，`manual` | `manual` / `automatic`；自动模式且内容就绪时可能被自动化规则选中 |
| `target_platforms` | string[]，`["wechat"]` | 保存的目标平台配置 |
| `platform_actions` | object，`{"wechat":"draft"}` | 保存的平台动作配置；提交发布任务时仍需明确传入本次动作 |
| `platform_accounts` | object，`{}` | 保存的平台账号 ID，如 `{"wechat":3}`；创建/更新时值为正整数，发布任务中另支持 `null` 选择默认账号 |

创建时不指定 `content_status`，手动模式保存为本地草稿，自动模式保存为 `ready`。手动 API 发布可直接使用本地草稿，无需先改为 `ready`。PATCH 只修改传入且非 `null` 的字段；清空文本用 `""`，清空列表用 `[]`。创建成功返回完整稿件，其中 `id` 用于后续发布。

上传封面示例（Python 的 `requests`）：

```python
with open("cover.png", "rb") as file:
    response = requests.post(
        f"{base}/media", headers=headers,
        files={"file": ("cover.png", file, "image/png")}, timeout=120,
    )
response.raise_for_status()
cover_path = response.json()["path"]
```

将返回的 `path` 写入文章 `cover_url`、`media_paths`，或正文的 Markdown 图片引用。这里的路径属于墨流服务所在电脑；外部调用方电脑上的路径不能直接使用。图片支持 jpg/jpeg/png/webp/gif，视频支持 mp4/mov/m4v/webm。

## 微信公众号：文章与小绿书分别调用

先用 `GET /accounts?platform=wechat` 查询账号 ID。以下示例假设账号 ID 为 `3`，必须替换为实际值。账号采用浏览器还是官方 API，在工作台账号管理中设置，不是发布请求中的字段。外部 `/accounts` 只返回账号基本信息和最近检查状态，不返回账号发布方式或微信接口权限；请在工作台核对。

### 公众号文章：`article_type: "article"`

用于长文、教程和带段落排版的内容。先上传封面和正文配图，再创建稿件：

```http
POST /api/v1/articles
Authorization: Bearer <密钥>
Content-Type: application/json

{
  "title": "公众号文章示例",
  "article_type": "article",
  "author": "作者名",
  "content_md": "## 正文标题\n\n这是一篇带配图的长文。\n\n![正文配图](<上传配图后返回的 path>)\n\n图片后继续正文。",
  "cover_url": "上传封面后返回的 path",
  "source_url": "https://example.com/original",
  "target_platforms": ["wechat"],
  "platform_actions": {"wechat": "draft"},
  "platform_accounts": {"wechat": 3}
}
```

将示例中的素材占位文字替换为 `/media` 的实际 `path`。Markdown 的 `(<路径>)` 写法可处理路径中的空格；Windows 路径在 Markdown 中可把反斜杠换成 `/`。正文配图按 `content_md` 中的位置排版，单独填写 `media_paths` 不会把图片插入文章。公众号官方 API 模式缺少 `cover_url` 时会在执行发布任务时报错；创建本地稿件成功不代表已满足平台发布条件。

### 公众号小绿书：`article_type: "image"`

用于多张图片配一段说明文字。**官方 API 模式走微信 `newspic` 图片消息，图片从 `content_md` 中的图片引用依次提取。** 至少准备一张图片，并逐张上传：

```http
POST /api/v1/articles
Authorization: Bearer <密钥>
Content-Type: application/json

{
  "title": "公众号小绿书示例",
  "article_type": "image",
  "content_md": "今天分享两张图片。\n\n![第1张](<上传第1张图片后返回的 path>)\n\n![第2张](<上传第2张图片后返回的 path>)",
  "cover_url": "上传第1张图片后返回的 path",
  "media_paths": ["上传第1张图片后返回的 path", "上传第2张图片后返回的 path"],
  "target_platforms": ["wechat"],
  "platform_actions": {"wechat": "draft"},
  "platform_accounts": {"wechat": 3}
}
```

官方 API 小绿书会提取正文图片形成图片列表，剩余文字作为配文，不保留文章式的图片穿插位置。`cover_url` 和 `media_paths` 便于工作台及浏览器模式使用，但官方 API 的小绿书分支不读取这两个字段，也未透传稿件的 `author` 和 `source_url`。因此只填封面或 `media_paths`、不在 `content_md` 引用图片，不能生成有效的公众号官方 API 小绿书。

浏览器模式目前使用文章编辑器处理这两种稿件：`article` 保持正文图片位置，`image` 将图片集中在前、文字放在后；它不等同于官方 API 的原生 `newspic`。需要微信原生小绿书时，请选择具备相应权限的官方 API 账号。

### 保存草稿与正式发布

上面任一种稿件创建成功后，取返回的 `id`，再提交以下请求。`{article_id}` 是墨流的稿件 ID，不是微信的素材 ID：

```http
POST /api/v1/articles/{article_id}/publish
Authorization: Bearer <密钥>
Idempotency-Key: wechat-draft-本次请求的唯一标识
Content-Type: application/json

{
  "platform_actions": {"wechat": "draft"},
  "platform_accounts": {"wechat": 3},
  "force": false
}
```

`draft` 表示保存到公众号草稿箱，成功的平台结果是 `drafted`。用户明确要求正式发布时，把本次请求的 `wechat` 动作改为 `publish` 并使用新的幂等键，成功的平台结果是 `published`。内容类型读取已有稿件的 `article_type`，不要把 `article_type`、`news` 或 `newspic` 放到发布请求里；需要改类型时先 PATCH 稿件。

| 账号发布方式 | `draft` | `publish` |
| --- | --- | --- |
| 官方 API | 需要配置 AppID / AppSecret，并具备草稿权限 | 需要在工作台检查并确认具有发布权限；无权限时任务失败 |
| 浏览器 | 需要有效的公众号后台登录会话 | 会尝试发表，可能需要管理员在打开的浏览器中扫码确认；超时未确认会失败，不能视为无人值守直发 |

发布入口会重新创建微信草稿，再按动作决定是否发表；它不是一个按已有微信草稿 `media_id` 直接发表的接口。不要因任务返回 `202` 或 `completed` 就宣称已经正式发布，需继续检查平台结果，见“任务状态与结果”。

## 提交发布

```http
POST /api/v1/articles/1/publish
Authorization: Bearer <密钥>
Idempotency-Key: article-1-csdn-draft-001
Content-Type: application/json

{
  "platform_actions": {"csdn": "draft", "wechat": "draft"},
  "platform_accounts": {"csdn": 2, "wechat": 3},
  "force": false
}
```

`platform_actions` 必填且至少一个平台；动作只接受 `draft` 或 `publish`。平台标识为 `wechat`、`csdn`、`xiaohongshu`、`douyin`、`channels`、`bilibili`。只有微信公众号和 CSDN 支持草稿；可发布的内容类型由 `/platforms` 查询。公众号两种内容类型、素材要求及发布方式的区别见上方专节。

`platform_accounts` 可省略，届时复用文章配置或平台默认账号；多个账号时建议明确指定 ID。显式传入 `null` 使用平台默认选择。不存在或属于其他平台的账号会被拒绝。平台启用、配置、会话有效性和实际发布条件在执行时再次检查。

成功响应示例（省略空字段）：

```json
{
  "id": "1e90b0179ff9460299d559bc76709ab3",
  "article_id": 1,
  "status": "queued",
  "status_url": "/api/v1/publish-tasks/1e90b0179ff9460299d559bc76709ab3"
}
```

响应头 `Location` 指向任务查询地址，`Retry-After: 2` 建议两秒轮询一次。`202` 只表示任务已受理；发布是否成功以最终任务状态和 `result.results` 中的平台结果为准。

- 相同 `Idempotency-Key` + 相同文章和请求参数返回原任务，不会新建任务；同一键用于不同请求返回 `409`。该键在当前数据库中全局唯一，最长 200 个字符。
- 同一文章已有 `queued` 或 `running` 任务时，新的非幂等提交返回 `409`。
- 已成功的“文章 + 平台 + 账号 + 动作”默认跳过；失败的平台可再次提交。需要明确再次发布时使用新的幂等键和 `force: true`。
- 请求参数入队时保存，文章正文和账号配置在执行时读取；排队期间的修改会用于实际发布。
- 删除文章也会删除关联任务和幂等记录；需要保留历史时不要删除文章。

## 任务状态与结果

| `status` | 含义 | 是否结束 |
| --- | --- | --- |
| `queued` | 等待执行，已有同步或发布操作时继续排队 | 否 |
| `running` | 正在执行，可读取 `progress.events` | 否 |
| `completed` | 目标平台全部保存草稿或发布成功，也可能跳过已成功的目标 | 是 |
| `partial` | 部分平台成功，部分失败 | 是 |
| `failed` | 全部失败、执行异常或服务重启中断 | 是 |

`progress` 提供 `current`、`total`、`events`、`summary` 等信息；排队时为 `null`。`result` 提供发布结果，包含文章最终 `status` 和每个平台的 `platform`、`action`、`account_id`、`status`、`external_id`、`error` 等；任务未结束或执行异常时可能为 `null`。

任务状态的 `completed` 包含保存草稿成功；需要确认正式发布时检查 `result.results[*].status` 是否为 `published`。文章状态还包括 `draft`、`ready`、`publishing`、`drafted`、`published`、`partial`、`completed` 和 `failed`。

任务及最终进度保存在 SQLite，重启后仍可查询。未开始的任务继续排队；执行中的任务改为 `failed`，提示先核对平台结果，系统不会自动重发。平台侧操作与本地数据库不属于同一事务，进程中断时应先确认平台是否已经保存或发布。

## 完整 Python 示例

本例将文章保存到 CSDN 草稿箱，账号 ID 替换为 `/accounts` 中的 ID：

```python
import os
import time
import uuid

import requests

base = "http://127.0.0.1:8021/api/v1"
headers = {"Authorization": f"Bearer {os.environ['MOFLOW_API_KEY']}"}

response = requests.post(
    f"{base}/articles", headers=headers,
    json={"title": "通过 API 创建文章", "content_md": "## 正文\n\nAPI 发布示例。"},
    timeout=30,
)
response.raise_for_status()
article_id = response.json()["id"]

# 网络重试此发布请求时，复用这里的 key 和完全相同的请求参数。
key = str(uuid.uuid4())
response = requests.post(
    f"{base}/articles/{article_id}/publish",
    headers={**headers, "Idempotency-Key": key},
    json={"platform_actions": {"csdn": "draft"}, "platform_accounts": {"csdn": 2}},
    timeout=30,
)
response.raise_for_status()
task_id = response.json()["id"]
print("任务已提交：", task_id)

deadline = time.monotonic() + 900
while time.monotonic() < deadline:
    response = requests.get(f"{base}/publish-tasks/{task_id}", headers=headers, timeout=30)
    response.raise_for_status()
    task = response.json()
    if task["status"] in {"completed", "partial", "failed"}:
        print(task["status"], task["result"], task["error"])
        break
    time.sleep(2)
else:
    raise TimeoutError(f"等待超时，稍后继续查询任务 {task_id}；不要重复创建文章或任务")
```

## 错误码

错误响应使用 `{"detail": "错误说明"}`；字段校验错误的 `detail` 是 FastAPI 的校验明细数组。

| HTTP 状态 | 含义 |
| --- | --- |
| 400 | 平台、内容类型、账号配置等业务参数无效 |
| 401 | 密钥缺失或无效 |
| 404 | 文章、账号或任务不存在 |
| 409 | 文章已有活动任务，或幂等键与原请求冲突 |
| 422 | 请求字段类型、必填项或长度等校验失败 |
| 503 | 外部 API 已关闭，或没有可用的调用密钥 |

发布器的登录失效、平台故障等错误记录在任务结果中，通过任务查询返回 `200`；调用方还需检查任务 `status`。
