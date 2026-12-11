import base64
import binascii
import os
from pathlib import Path
import re
from urllib.parse import unquote_to_bytes, urlparse
from uuid import uuid4

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

import backend.media as media


MAX_IMAGE_BYTES = 25 * 1024 * 1024
IMAGE_GENERATION_TIMEOUT_SECONDS = 180
WECHAT_COVER_SIZE = (900, 383)
COVER_TEXT_MAX_WIDTH = 370
COVER_TEXT_MAX_HEIGHT = 270


def _cover_font_candidates():
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    return (
        windows_fonts / "msyhbd.ttc",
        windows_fonts / "simhei.ttf",
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/STHeiti Medium.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    )


class AIImageService:
    def __init__(self, settings):
        self.base_url = (
            settings.get("ai_image_base_url") or settings.get("ai_base_url") or ""
        ).rstrip("/")
        self.api_key = (
            settings.get("ai_image_api_key") or settings.get("ai_api_key") or ""
        )
        self.model = str(settings.get("ai_image_model") or "").strip()
        self.size = str(settings.get("ai_image_size") or "1024x1024").strip()
        self.image_post_size = str(
            settings.get("ai_image_post_size") or "1024x1536"
        ).strip()
        self.cover_size = str(
            settings.get("ai_cover_image_size") or "1536x1024"
        ).strip()
        self.session = requests.Session()
        self.session.trust_env = False
        proxy_url = str(settings.get("ai_proxy_url") or "").strip()
        if proxy_url:
            self.session.proxies.update({"http": proxy_url, "https": proxy_url})

    def validate(self):
        if not self.base_url:
            raise ValueError("请配置图片 API Base URL，或复用 AI API Base URL")
        if not self.api_key:
            raise ValueError("请配置图片 API Key，或复用 AI API Key")
        if not self.model:
            raise ValueError("请配置图片生成模型")

    def generate_images(self, image_plan):
        plans = list(image_plan or [])
        if not plans:
            return []
        self.validate()
        generated = []
        try:
            for item in plans:
                generated.append(self._generate_one(item))
        except Exception:
            for item in generated:
                Path(item["path"]).unlink(missing_ok=True)
            raise
        return generated

    def _generate_one(self, plan):
        content_kind = plan.get("content_kind")
        if content_kind == "image_post":
            size = self.image_post_size
        elif content_kind == "wechat_cover":
            size = self.cover_size
        else:
            size = self.size
        response = self.session.post(
            f"{self.base_url}/images/generations",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "prompt": plan["prompt"],
                "size": size,
                "n": 1,
                "response_format": "b64_json",
            },
            timeout=(15, IMAGE_GENERATION_TIMEOUT_SECONDS),
        )
        self._raise(response)
        payload = response.json()
        image_bytes = self._image_bytes(payload)
        extension = self._image_extension(image_bytes)
        directory = media.MEDIA_DIR / "ai"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{uuid4().hex}{extension}"
        target.write_bytes(image_bytes)
        try:
            if content_kind == "wechat_cover":
                self._normalize_wechat_cover(
                    target,
                    str(plan.get("cover_text") or "").strip(),
                )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        result = {
            "position": plan.get("position") or "",
            "alt": plan.get("alt") or "文章配图",
            "purpose": plan.get("purpose") or "",
            "prompt": plan["prompt"],
            "path": str(target.resolve()),
        }
        if content_kind == "wechat_cover":
            result.update(
                {
                    "width": 900,
                    "height": 383,
                    "cover_text": str(plan.get("cover_text") or "").strip(),
                }
            )
        return result

    @staticmethod
    def _load_cover_font(size):
        for candidate in _cover_font_candidates():
            if not candidate.is_file():
                continue
            try:
                return ImageFont.truetype(str(candidate), size=size)
            except OSError:
                continue
        raise RuntimeError(
            "系统缺少可用的中文粗体字体，请安装微软雅黑或 Noto Sans CJK"
        )

    @staticmethod
    def _wrap_cover_text(draw, text, font, max_width):
        tokens = re.findall(
            r"[A-Za-z0-9][A-Za-z0-9._+/\-]*|\s+|.",
            text,
        )
        lines = []
        current = ""
        for token in tokens:
            candidate = f"{current}{token}"
            width = draw.textbbox((0, 0), candidate, font=font)[2]
            if not current or width <= max_width:
                current = candidate
                continue
            lines.append(current.rstrip())
            current = token.lstrip()
            if not current:
                continue
            if draw.textbbox((0, 0), current, font=font)[2] <= max_width:
                continue
            fragment = ""
            for character in current:
                candidate = f"{fragment}{character}"
                if (
                    fragment
                    and draw.textbbox((0, 0), candidate, font=font)[2]
                    > max_width
                ):
                    lines.append(fragment)
                    fragment = character
                else:
                    fragment = candidate
            current = fragment
        if current.strip():
            lines.append(current.rstrip())
        return lines

    @classmethod
    def _cover_text_layout(cls, draw, text):
        semantic_parts = [part.strip() for part in text.split(" ") if part.strip()]
        largest_font = cls._load_cover_font(58)
        needs_wrapping = (
            draw.textbbox((0, 0), text, font=largest_font)[2]
            > COVER_TEXT_MAX_WIDTH
        )
        if len(semantic_parts) == 2 and needs_wrapping:
            for size in range(58, 25, -2):
                font = cls._load_cover_font(size)
                if any(
                    draw.textbbox((0, 0), part, font=font)[2]
                    > COVER_TEXT_MAX_WIDTH
                    for part in semantic_parts
                ):
                    continue
                bounds = draw.textbbox(
                    (0, 0),
                    "国Ag",
                    font=font,
                    stroke_width=1,
                )
                line_height = bounds[3] - bounds[1]
                spacing = max(8, size // 5)
                total_height = line_height * 2 + spacing
                if total_height <= COVER_TEXT_MAX_HEIGHT:
                    return (
                        font,
                        semantic_parts,
                        line_height,
                        spacing,
                        total_height,
                    )
        for max_lines in (3, 4):
            for size in range(58, 25, -2):
                font = cls._load_cover_font(size)
                lines = cls._wrap_cover_text(
                    draw,
                    text,
                    font,
                    COVER_TEXT_MAX_WIDTH,
                )
                bounds = draw.textbbox(
                    (0, 0),
                    "国Ag",
                    font=font,
                    stroke_width=1,
                )
                line_height = bounds[3] - bounds[1]
                spacing = max(8, size // 5)
                total_height = (
                    line_height * len(lines) + spacing * (len(lines) - 1)
                )
                if len(lines) <= max_lines and total_height <= COVER_TEXT_MAX_HEIGHT:
                    return font, lines, line_height, spacing, total_height
        raise RuntimeError("封面标题过长，无法在安全区域内完整排版")

    @classmethod
    def _draw_cover_text(cls, image, cover_text):
        text = " ".join(str(cover_text or "").split()).strip()
        if not text:
            return image

        canvas = image.convert("RGBA")
        shade = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shade_draw = ImageDraw.Draw(shade)
        solid_width = 520
        shade_width = 610
        for x in range(shade_width):
            if x < solid_width:
                alpha = 255
            else:
                ratio = 1 - ((x - solid_width) / (shade_width - solid_width))
                alpha = int(255 * ratio * ratio)
            shade_draw.line((x, 0, x, canvas.height), fill=(8, 15, 24, alpha))
        canvas = Image.alpha_composite(canvas, shade)

        draw = ImageDraw.Draw(canvas)
        font, lines, line_height, spacing, total_height = cls._cover_text_layout(
            draw,
            text,
        )
        x = 54
        y = max(42, (canvas.height - total_height) // 2)
        draw.rounded_rectangle(
            (x - 16, y + 4, x - 9, y + min(42, line_height)),
            radius=3,
            fill=(54, 211, 153, 255),
        )
        for line in lines:
            draw.text(
                (x, y),
                line,
                font=font,
                fill=(255, 255, 255, 255),
                stroke_width=1,
                stroke_fill=(10, 18, 28, 210),
            )
            y += line_height + spacing
        return canvas

    @classmethod
    def _normalize_wechat_cover(cls, target, cover_text=""):
        with Image.open(target) as source:
            image = ImageOps.exif_transpose(source)
            has_alpha = "A" in image.getbands()
            mode = "RGBA" if target.suffix.lower() == ".png" and has_alpha else "RGB"
            normalized = ImageOps.fit(
                image.convert(mode),
                WECHAT_COVER_SIZE,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            normalized = cls._draw_cover_text(normalized, cover_text)
            if mode == "RGB":
                normalized = normalized.convert("RGB")
            save_options = {}
            if target.suffix.lower() in {".jpg", ".jpeg", ".webp"}:
                save_options["quality"] = 92
            normalized.save(target, **save_options)

    def _image_bytes(self, payload):
        items = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(items, dict):
            image_urls = items.get("image_urls")
            if isinstance(image_urls, list) and image_urls:
                return self._download(image_urls[0])
        if not isinstance(items, list) or not items:
            raise RuntimeError("图片生成响应缺少 data")
        item = items[0]
        if not isinstance(item, dict):
            raise RuntimeError("图片生成响应格式无效")
        if item.get("b64_json"):
            try:
                data = base64.b64decode(item["b64_json"], validate=True)
            except (ValueError, binascii.Error) as exc:
                raise RuntimeError("图片生成响应包含无效 Base64") from exc
            return self._validated_bytes(data)
        if item.get("url"):
            return self._download(item["url"])
        image_urls = item.get("image_urls")
        if isinstance(image_urls, list) and image_urls:
            source = image_urls[0]
            if isinstance(source, dict):
                source = source.get("url")
            return self._download(source)
        raise RuntimeError("图片生成响应缺少 b64_json 或 url")

    def _download(self, source):
        source = str(source or "").strip()
        if source.startswith("data:"):
            try:
                metadata, encoded = source.split(",", 1)
                data = (
                    base64.b64decode(encoded, validate=True)
                    if ";base64" in metadata
                    else unquote_to_bytes(encoded)
                )
            except (ValueError, binascii.Error) as exc:
                raise RuntimeError("图片生成响应包含无效 Data URL") from exc
            return self._validated_bytes(data)
        if urlparse(source).scheme not in {"http", "https"}:
            raise RuntimeError("图片生成响应包含无效图片地址")
        response = self.session.get(source, timeout=120, stream=True)
        self._raise(response)
        chunks = []
        total = 0
        for chunk in response.iter_content(64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_IMAGE_BYTES:
                raise RuntimeError("生成图片超过 25MB 限制")
            chunks.append(chunk)
        return self._validated_bytes(b"".join(chunks))

    @staticmethod
    def _validated_bytes(data):
        if not data:
            raise RuntimeError("生成图片内容为空")
        if len(data) > MAX_IMAGE_BYTES:
            raise RuntimeError("生成图片超过 25MB 限制")
        AIImageService._image_extension(data)
        return data

    @staticmethod
    def _image_extension(data):
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return ".png"
        if data.startswith(b"\xff\xd8\xff"):
            return ".jpg"
        if data.startswith((b"GIF87a", b"GIF89a")):
            return ".gif"
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
        raise RuntimeError("图片生成接口返回的不是受支持的图片")

    @staticmethod
    def _raise(response):
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            detail = ""
            try:
                payload = response.json()
                detail = payload.get("error", {}).get("message") or payload.get("message")
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise RuntimeError(
                f"图片生成接口请求失败：{detail or response.status_code}"
            ) from exc
