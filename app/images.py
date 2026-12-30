"""草稿、拼多多、第三方货源、发货素材的图片和问题反馈的截图存在本机：data/images/<sha256>.jpg。

传进来的图片统一转成 JPEG（按 EXIF 摆正、透明的地方铺白、长边超过 2048 缩小），文件名是转好以后的
SHA-256，同一张图只存一份。发布时再传到闲鱼，传过的地址记在草稿里，下次发布不用再传。
这些记录共用图片文件，删的时候所有记录都没在用才删（drop_unused）。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

from xianyu_core.errors import InvalidInput

if TYPE_CHECKING:
    from app.db import Database

ImageLayout = Literal["original", "square", "portrait"]

DEFAULT_DIR = Path("data/images")
MAX_BYTES = 20 * 1024 * 1024  # 传进来的原图最大 20 MB
MAX_SIDE = 2048
QUALITY = 90
FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}

# 超过这么多像素的图不解，防止有人传一张解压后几十 GB 的图
Image.MAX_IMAGE_PIXELS = 60_000_000


@dataclass(frozen=True)
class StoredImage:
    sha: str
    width: int
    height: int


class ImageStore:
    def __init__(self, root: str | Path = DEFAULT_DIR):
        self.root = Path(root)

    def save(self, data: bytes, layout: ImageLayout = "original") -> StoredImage:
        """转成 JPEG 存下来。不是图片、格式不支持、太大时抛 ValueError。"""
        content, width, height = normalize(data, layout)
        sha = hashlib.sha256(content).hexdigest()
        path = self.path(sha)
        if not path.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            # 临时文件名每次不一样：两张内容一样的图同时存（下载拼多多图片时在线程里存）不会互相踩
            tmp = path.with_name(f"{sha}.{uuid.uuid4().hex}.tmp")
            tmp.write_bytes(content)
            os.replace(tmp, path)
        return StoredImage(sha=sha, width=width, height=height)

    async def save_async(self, data: bytes, layout: ImageLayout = "original") -> StoredImage:
        worker = asyncio.create_task(asyncio.to_thread(self.save, data, layout))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # 临时目录的所有者须等线程停止写文件，才能退出并清除目录。
            await worker
            raise

    def read(self, sha: str) -> bytes:
        return self.path(sha).read_bytes()

    def path(self, sha: str) -> Path:
        if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
            raise InvalidInput("图片编号不对")
        return self.root / f"{sha}.jpg"

    def delete(self, sha: str) -> None:
        self.path(sha).unlink(missing_ok=True)


@contextmanager
def image_transaction(db: Database):
    # 文件系统和数据库共用同一把事务锁，只包住落盘和登记引用，不包住下载或解码。
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(71802531)")
        yield


@contextmanager
def stage_images(store: ImageStore):
    """工作线程写独立目录，提交时才将 JPEG 原子移入公共目录。"""
    store.root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=store.root) as directory:
        yield ImageStore(directory)


def publish_images(staged: ImageStore, store: ImageStore) -> None:
    for path in staged.root.glob("*.jpg"):
        os.replace(path, store.root / path.name)


def drop_unused(db: Database, store: ImageStore, shas: Iterable[str]) -> None:
    candidates = set(shas)
    if candidates:
        with image_transaction(db):
            for sha in _unused(db, candidates):
                store.delete(sha)


def _unused(db: Database, shas: Iterable[str]) -> list[str]:
    rows = db.execute(
        "SELECT sha FROM unnest(%s::text[]) AS candidate(sha) WHERE NOT EXISTS ("
        "SELECT 1 FROM drafts WHERE"
        " jsonb_path_query_array(images::jsonb, '$[*].sha') ? candidate.sha"
        " UNION ALL SELECT 1 FROM pdd_goods WHERE"
        " jsonb_path_query_array(data::jsonb, '$.**.sha') ? candidate.sha"
        " UNION ALL SELECT 1 FROM third_party_sources WHERE"
        " jsonb_path_query_array(images::jsonb, '$[*].sha') ? candidate.sha"
        " UNION ALL SELECT 1 FROM delivery_materials WHERE sha = candidate.sha"
        " UNION ALL SELECT 1 FROM feedback WHERE (images::jsonb) ? candidate.sha"
        " UNION ALL SELECT 1 FROM feedback_uploads WHERE sha = candidate.sha)",
        (list(shas),),
    )
    return [r["sha"] for r in rows]


def collect_old_files(db: Database, store: ImageStore, *, apply: bool) -> int:
    """升级前没有上传记录的孤儿文件。只检查超过一天、符合存储命名的 JPEG。"""
    cutoff = time.time() - 86400
    count = 0
    candidates = (p for p in store.root.glob("*.jpg") if re.fullmatch(r"[0-9a-f]{64}", p.stem))
    for paths in batched(candidates, 256):
        with image_transaction(db):
            shas = [
                p.stem
                for p in paths
                if not p.is_symlink() and p.is_file() and p.stat().st_mtime < cutoff
            ]
            unused = _unused(db, shas)
            count += len(unused)
            if apply:
                for sha in unused:
                    store.delete(sha)
    return count


def expire_uploads(db: Database, store: ImageStore) -> None:
    with image_transaction(db):
        cutoff = time.time() - 86400
        db.execute(
            "UPDATE feedback_uploads u SET pending=false WHERE pending AND created_at < %s"
            " AND EXISTS (SELECT 1 FROM feedback f WHERE f.user_id=u.user_id"
            " AND f.images::jsonb ? u.sha)",
            (cutoff,),
        )
        rows = db.execute(
            "DELETE FROM feedback_uploads u WHERE pending AND created_at < %s"
            " AND NOT EXISTS (SELECT 1 FROM feedback f WHERE f.user_id=u.user_id"
            " AND f.images::jsonb ? u.sha) RETURNING sha",
            (cutoff,),
        )
        drop_unused(db, store, [r["sha"] for r in rows])


def normalize(data: bytes, layout: ImageLayout = "original") -> tuple[bytes, int, int]:
    """任意支持的图片 → (JPEG 内容, 宽, 高)。"""
    if len(data) > MAX_BYTES:
        raise InvalidInput(f"图片太大，最大 {MAX_BYTES // 1024 // 1024} MB")
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in FORMATS:
                raise InvalidInput("只支持 JPG、PNG、WEBP、GIF、BMP 图片")
            img = ImageOps.exif_transpose(img)
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            img = _flatten(img)
            if layout != "original":
                # 只裁背景，完整保留前景，避免截掉商品或长图上的文字。
                size = (1200, 1200) if layout == "square" else (960, 1200)
                background = ImageOps.fit(img, size).filter(ImageFilter.GaussianBlur(36))
                photo = ImageOps.contain(
                    img, (size[0] - 72, size[1] - 72), Image.Resampling.LANCZOS
                )
                background.paste(
                    photo, ((size[0] - photo.width) // 2, (size[1] - photo.height) // 2)
                )
                img = background
            out = io.BytesIO()
            img.save(out, "JPEG", quality=QUALITY, optimize=True)
            return out.getvalue(), img.width, img.height
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise InvalidInput("不是能识别的图片") from exc


def _flatten(img: Image.Image) -> Image.Image:
    """透明的部分铺白，转成 RGB。"""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img.convert("RGB")
