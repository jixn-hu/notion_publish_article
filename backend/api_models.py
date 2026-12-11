from typing import Any

from pydantic import BaseModel, Field


ARTICLE_TYPE_DESCRIPTION = (
    "内容类型：article=文章（默认，长文及穿插配图）；image=小绿书（多图配文，旧称图文）；video=视频。"
    "公众号支持 article 和 image，不支持 video。官方 API 将 image 作为 newspic 发布；"
    "用户要求小绿书时使用 image，长文章使用 article；本接口不接受“小绿书”或 news/newspic 作为类型值。浏览器模式的 image 使用文章编辑器排版。"
)
CONTENT_MD_DESCRIPTION = (
    "Markdown 正文或配文。公众号官方 API 的 image 类型按正文图片引用顺序提取多图，"
    "必须写入 ![说明](<图片路径>)，不能只设置 media_paths 或 cover_url。"
)
COVER_URL_DESCRIPTION = (
    "封面路径，推荐使用 POST /api/v1/media 返回的 path。"
    "公众号官方 API 发布 article 时必需，image 分支不读取此字段。"
)
MEDIA_PATHS_DESCRIPTION = (
    "媒体路径列表，使用上传接口返回的 path；不会自动插入 Markdown。"
    "小红书图文从此字段读取图片，视频稿件填写一个视频文件；"
    "公众号官方 API 小绿书从 content_md 读取图片。"
)


class ArticlePayload(BaseModel):
    title: str = Field(description="稿件标题，创建时必填且不能为空")
    author: str = Field(default="", description="作者；公众号官方 API 小绿书分支未透传此字段")
    article_type: str = Field(
        default="article", description=ARTICLE_TYPE_DESCRIPTION,
        examples=["article", "image", "video"],
    )
    content_md: str = Field(default="", description=CONTENT_MD_DESCRIPTION)
    cover_url: str = Field(default="", description=COVER_URL_DESCRIPTION)
    source_url: str = Field(default="", description="原文或转载来源 URL；公众号官方 API 小绿书分支未透传此字段")
    tags: list[str] = Field(default_factory=list, description="标签列表；CSDN 直发和 Bilibili 视频需要标签")
    media_paths: list[str] = Field(default_factory=list, description=MEDIA_PATHS_DESCRIPTION)
    content_status: str | None = Field(
        default=None,
        description="本地内容状态 draft/ready，不是平台发布动作；省略时手动模式为 draft，自动模式为 ready",
    )
    publish_mode: str | None = Field(
        default=None,
        description="manual（默认）/automatic；automatic 且内容 ready 时可能被自动化规则选中",
    )
    target_platforms: list[str] = Field(
        default_factory=lambda: ["wechat"], description="保存的目标平台；创建稿件本身不会立即发布",
    )
    platform_actions: dict[str, str] = Field(
        default_factory=lambda: {"wechat": "draft"},
        description="保存的平台动作 draft/publish；提交发布任务时仍需明确传入本次动作",
    )
    platform_accounts: dict[str, int] = Field(
        default_factory=dict,
        description="保存的平台账号 ID，如 {wechat: 3}；使用 /accounts 查询的正整数 ID",
    )


class ArticleUpdatePayload(BaseModel):
    title: str | None = None
    author: str | None = None
    article_type: str | None = Field(
        default=None, description=ARTICLE_TYPE_DESCRIPTION,
        examples=["article", "image", "video"],
    )
    content_md: str | None = Field(default=None, description=CONTENT_MD_DESCRIPTION)
    cover_url: str | None = Field(default=None, description=COVER_URL_DESCRIPTION)
    source_url: str | None = None
    tags: list[str] | None = None
    media_paths: list[str] | None = Field(default=None, description=MEDIA_PATHS_DESCRIPTION)
    content_status: str | None = None
    publish_mode: str | None = None
    target_platforms: list[str] | None = None
    platform_actions: dict[str, str] | None = None
    platform_accounts: dict[str, int] | None = None
    ai_result: dict[str, Any] | None = None
    status: str | None = None
