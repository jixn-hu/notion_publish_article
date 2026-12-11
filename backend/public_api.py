"""Authenticated, versioned API for integrations. The local UI API is separate."""

import secrets
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, File, Header, HTTPException, Query, Response, UploadFile
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from backend.accounts import list_accounts
from backend.api_models import ArticlePayload, ArticleUpdatePayload
from backend.integration import get_api_credentials
from backend.media import save_upload
from backend.platforms import get_platforms
from backend.publish_tasks import (
    PublishTaskConflict, get_publish_task, list_publish_tasks, submit_publish_task,
)
from backend.services import create_article, delete_article, get_article, list_articles, update_article
from backend.settings import get_settings


bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerToken")
key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False, scheme_name="APIKey")


def require_api_key(
    bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    api_key: str | None = Depends(key_scheme),
):
    enabled, expected = get_api_credentials()
    if not enabled:
        raise HTTPException(503, "外部 API 已关闭，请在工作台的 API 接入页面启用")
    supplied = bearer.credentials if bearer else api_key
    if not supplied or not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "API 密钥缺失或无效", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/api/v1", tags=["外部 API"], dependencies=[Depends(require_api_key)])
TaskStatus = Literal["queued", "running", "completed", "partial", "failed"]
AccountID = Annotated[int, Field(strict=True, gt=0)]


class PublishTaskPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform_actions: dict[str, Literal["draft", "publish"]] = Field(
        min_length=1, max_length=6,
        description="本次平台动作，必填。公众号 {wechat: draft} 保存草稿，{wechat: publish} 正式发布；文章/小绿书由已有稿件的 article_type 决定，不在这里指定。官方 API 直发需要发布权限，浏览器发表可能需要管理员扫码确认。",
        examples=[{"wechat": "draft"}, {"wechat": "publish"}],
    )
    platform_accounts: dict[str, AccountID | None] = Field(
        default_factory=dict,
        description="本次平台账号 ID，如 {wechat: 3}；省略复用稿件配置或默认账号，null 使用默认选择。账号的浏览器/官方 API 方式在工作台设置。",
    )
    force: bool = Field(default=False, description="是否明确再次发布已成功的目标；仅在需要重复发布时使用 true")


class PublishTaskResponse(BaseModel):
    id: str
    article_id: int
    status: TaskStatus
    request: PublishTaskPayload
    operation_id: str | None
    result: dict[str, Any] | None
    progress: dict[str, Any] | None
    error: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    status_url: str


def api_call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except PublishTaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/health", summary="查询 API 与发布队列状态")
def health():
    return {
        "status": "ok", "api_version": "v1",
        "publish_tasks": {
            status: list_publish_tasks(status=status, limit=0)["total"]
            for status in ("queued", "running")
        },
    }


@router.get(
    "/platforms", summary="查询平台能力和配置状态",
    description="content_types 中 article=文章、image=小绿书、video=视频。公众号支持 article/image。返回平台级能力，不代表具体账号具备微信正式发布权限。",
)
def platforms_get():
    return [publisher.status() for publisher in get_platforms(get_settings()).values()]


@router.get("/accounts", summary="查询账号及已保存的登录状态")
def accounts_get(platform: str | None = None):
    # Do not expose browser paths, proxy credentials or account secrets.
    return [
        {key: account[key] for key in ("id", "platform", "name", "status", "last_error", "last_checked_at")}
        for account in list_accounts(platform)
    ]


@router.post("/media", status_code=201, summary="上传封面、图片或视频")
def media_post(file: UploadFile = File(...)):
    return api_call(save_upload, file)


@router.get("/articles", summary="查询稿件列表（文章、小绿书、视频）")
def articles_get(
    status: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    article_type: str | None = Query(default=None, description="按内容类型筛选：article=文章、image=小绿书、video=视频；省略或 all 查询全部"),
):
    return api_call(list_articles, status=status, query=q, article_type=article_type)


@router.post(
    "/articles", status_code=201, summary="创建稿件（文章、小绿书、视频）",
    description="仅创建本地稿件，返回的 id 用于后续发布。公众号文章选 article，官方 API 模式需封面；原生小绿书选 image 并使用官方 API 账号，图片必须写入 content_md。示例素材路径及账号 ID 须替换为实际值。",
)
def articles_post(payload: Annotated[ArticlePayload, Body(openapi_examples={
    "wechat_article": {
        "summary": "公众号文章：长文与穿插配图",
        "value": {
            "title": "公众号文章示例",
            "article_type": "article",
            "author": "作者名",
            "content_md": "## 正文\n\n文章内容。\n\n![配图](<上传配图后返回的 path>)",
            "cover_url": "上传封面后返回的 path",
            "platform_accounts": {"wechat": 3},
        },
    },
    "wechat_image": {
        "summary": "公众号小绿书：官方 API 的 newspic 多图配文",
        "value": {
            "title": "公众号小绿书示例",
            "article_type": "image",
            "content_md": "小绿书配文。\n\n![第1张](<上传第1张图片后返回的 path>)\n\n![第2张](<上传第2张图片后返回的 path>)",
            "cover_url": "上传第1张图片后返回的 path",
            "media_paths": ["上传第1张图片后返回的 path", "上传第2张图片后返回的 path"],
            "platform_accounts": {"wechat": 3},
        },
    },
})]):
    return api_call(create_article, payload.model_dump())


@router.get("/articles/{article_id}", summary="查询文章详情和发布记录")
def article_get(article_id: int):
    return api_call(get_article, article_id)


@router.patch(
    "/articles/{article_id}", summary="更新稿件（文章、小绿书、视频）",
    description="仅更新传入且非 null 的字段；清空文本用空字符串，清空列表用 []。用 article_type 切换文章/小绿书/视频，发布任务读取执行时的稿件类型与内容。",
)
def article_patch(article_id: int, payload: ArticleUpdatePayload):
    return api_call(update_article, article_id, payload.model_dump(exclude_none=True))


@router.delete("/articles/{article_id}", summary="删除文章及其排队任务")
def article_delete(article_id: int):
    return api_call(delete_article, article_id)


@router.get("/articles/{article_id}/status", summary="查询文章和各平台发布状态")
def article_status(article_id: int):
    article = api_call(get_article, article_id)
    return {
        "article_id": article_id,
        **{key: article[key] for key in ("status", "content_status", "last_error", "published_at", "platform_states")},
        "tasks": list_publish_tasks(article_id=article_id, limit=10)["items"],
    }


@router.post(
    "/articles/{article_id}/publish", status_code=202,
    response_model=PublishTaskResponse, summary="提交异步发布任务",
    description="立即返回任务 ID；通过 status_url 轮询结果。Idempotency-Key 可安全重试同一请求。公众号文章与小绿书共用此接口，内容类型读取稿件的 article_type，请勿在发布请求中传入该字段。draft 保存平台草稿，publish 正式发布；completed 也可能仅表示草稿成功，正式发布需核对平台结果 published。",
)
def article_publish(
    article_id: int, payload: PublishTaskPayload, response: Response,
    idempotency_key: str | None = Header(default=None, min_length=1, max_length=200),
):
    if idempotency_key is not None and not idempotency_key.strip():
        raise HTTPException(422, "Idempotency-Key 不能为空白")
    task = api_call(submit_publish_task, article_id, payload.model_dump(), idempotency_key)
    response.headers["Location"] = task["status_url"]
    response.headers["Retry-After"] = "2"
    return task


@router.get("/publish-tasks", summary="分页查询发布任务")
def tasks_get(
    article_id: int | None = Query(default=None, ge=1),
    status: TaskStatus | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return list_publish_tasks(article_id, status, limit, offset)


@router.get("/publish-tasks/{task_id}", response_model=PublishTaskResponse, summary="查询任务进度、结果与错误")
def task_get(task_id: str):
    return api_call(get_publish_task, task_id)
