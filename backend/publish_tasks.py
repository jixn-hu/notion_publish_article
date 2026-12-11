"""Durable API publish queue, processed by the application's single worker."""

import asyncio
import json
import logging
import uuid

from backend.accounts import get_account
from backend.db import connection, utc_now
from backend.logging_config import redact_text
from backend.platforms import get_platforms
from backend.publish_progress import publish_progress
from backend.services import get_article, operation_lock, publish_article
from backend.settings import get_settings


logger = logging.getLogger("mozhou.publish_tasks")
INTERRUPTED_ERROR = "发布任务因服务重启中断，请核对平台结果后再提交，系统不会自动重发"


class PublishTaskConflict(RuntimeError):
    pass


def _row_to_task(row):
    task = dict(row)
    task["request"] = json.loads(task.pop("request_json"))
    task["result"] = json.loads(task.pop("result_json") or "null")
    task["progress"] = json.loads(task.pop("progress_json") or "null")
    task.pop("idempotency_key")
    live_progress = publish_progress.snapshot(task["operation_id"]) if task["operation_id"] else None
    if task["status"] == "running" and live_progress:
        task["progress"] = live_progress
    task["status_url"] = f"/api/v1/publish-tasks/{task['id']}"
    return task


def get_publish_task(task_id):
    with connection() as conn:
        row = conn.execute("SELECT * FROM publish_tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        raise LookupError("发布任务不存在")
    return _row_to_task(row)


def list_publish_tasks(article_id=None, status=None, limit=50, offset=0):
    clauses, params = [], []
    if article_id is not None:
        clauses.append("article_id = ?")
        params.append(article_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with connection() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM publish_tasks {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM publish_tasks {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    return {"items": [_row_to_task(row) for row in rows], "total": total, "limit": limit, "offset": offset}


def submit_publish_task(article_id, values, idempotency_key=None):
    request_json = json.dumps(values, ensure_ascii=False, sort_keys=True)
    if idempotency_key:
        with connection() as conn:
            existing = conn.execute(
                "SELECT * FROM publish_tasks WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
        if existing:
            return _replay_task(existing, article_id, request_json)
    # Validation can normalize article content or initialize settings, so perform
    # it before acquiring SQLite's write transaction.
    article = get_article(article_id, include_records=False)
    actions = values["platform_actions"]
    publishers = get_platforms(get_settings())
    accounts = {**article["platform_accounts"], **values["platform_accounts"]}
    if set(values["platform_accounts"]) - set(actions):
        raise ValueError("platform_accounts 只能包含本次发布的平台")
    for platform, action in actions.items():
        publisher = publishers.get(platform)
        if not publisher:
            raise ValueError(f"未知平台：{platform}")
        if not publisher.supports_content_type(article["article_type"]):
            raise ValueError(f"当前稿件类型不支持发布到：{publisher.name}")
        if action == "draft" and platform not in {"wechat", "csdn"}:
            raise ValueError(f"{publisher.name}暂不支持保存草稿")
        account_id = accounts.get(platform)
        if account_id is not None and get_account(account_id)["platform"] != platform:
            raise ValueError(f"账号 {account_id} 不属于平台 {platform}")
    # Serialize replay checks and insertion, including concurrent HTTP retries.
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if idempotency_key:
            existing = conn.execute(
                "SELECT * FROM publish_tasks WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                return _replay_task(existing, article_id, request_json)
        if not conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone():
            raise LookupError("文章不存在")
        active = conn.execute(
            "SELECT id FROM publish_tasks WHERE article_id = ? AND status IN ('queued', 'running')",
            (article_id,),
        ).fetchone()
        if active:
            raise PublishTaskConflict(f"该稿件已有待完成的发布任务：{active['id']}")
        task_id = uuid.uuid4().hex
        conn.execute(
            """INSERT INTO publish_tasks (id, article_id, request_json, idempotency_key, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (task_id, article_id, request_json, idempotency_key, utc_now()),
        )
    return get_publish_task(task_id)


def _replay_task(row, article_id, request_json):
    if row["article_id"] != article_id or row["request_json"] != request_json:
        raise PublishTaskConflict("Idempotency-Key 已用于不同的发布请求")
    return _row_to_task(row)


def recover_interrupted_publish_tasks():
    with connection() as conn:
        now = utc_now()
        article_ids = [row[0] for row in conn.execute(
            "SELECT article_id FROM publish_tasks WHERE status = 'running'"
        ).fetchall()]
        for article_id in article_ids:
            conn.execute(
                """UPDATE article_platform_states SET status = 'failed', last_error = ?,
                   completed_at = ?, updated_at = ? WHERE article_id = ? AND status = 'publishing'""",
                (INTERRUPTED_ERROR, now, now, article_id),
            )
            conn.execute(
                """UPDATE articles SET status = CASE WHEN EXISTS (
                   SELECT 1 FROM article_platform_states WHERE article_id = ?
                   AND status IN ('drafted', 'published')) THEN 'partial' ELSE 'failed' END,
                   last_error = ?, updated_at = ? WHERE id = ? AND status = 'publishing'""",
                (article_id, INTERRUPTED_ERROR, now, article_id),
            )
        conn.execute(
            "UPDATE publish_tasks SET status = 'failed', error = ?, finished_at = ? WHERE status = 'running'",
            (INTERRUPTED_ERROR, now),
        )
    return len(article_ids)


def run_next_publish_task():
    # An idle queue must not take the UI/scheduler operation lock or a SQLite
    # write lock; both existing callers reject busy operations immediately.
    with connection() as conn:
        if not conn.execute("SELECT 1 FROM publish_tasks WHERE status = 'queued' LIMIT 1").fetchone():
            return
    # The publishing service uses the same reentrant lock for UI and automation.
    if not operation_lock.acquire(blocking=False):
        return
    task_id = operation_id = None
    try:
        with connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM publish_tasks WHERE status = 'queued' ORDER BY created_at, rowid LIMIT 1"
            ).fetchone()
            if not row:
                return
            task_id = row["id"]
            values = json.loads(row["request_json"])
            operation_id = publish_progress.begin(
                "api", f"稿件 #{row['article_id']}",
                total=len(values["platform_actions"]), article_id=row["article_id"],
            )
            conn.execute(
                "UPDATE publish_tasks SET status = 'running', operation_id = ?, started_at = ? WHERE id = ?",
                (operation_id, utc_now(), task_id),
            )
        article = get_article(row["article_id"], include_records=False)
        publish_progress.configure(operation_id, title=article["title"])
        result = publish_article(
            row["article_id"], requested_actions=values["platform_actions"],
            requested_accounts=values["platform_accounts"], force=values["force"],
            operation_id=operation_id, operation_kind="api",
        )
        status = result["status"] if result["status"] in {"failed", "partial"} else "completed"
        error = "；".join(item["error"] for item in result["results"] if item.get("status") == "failed")
        publish_progress.finish(operation_id, status, error or "发布任务已完成")
        _finish_task(task_id, operation_id, status, result, error)
    except Exception as exc:
        logger.exception("API 发布任务失败 task_id=%s", task_id)
        if task_id and operation_id:
            error = redact_text(exc)
            publish_progress.finish(operation_id, "failed", error)
            _finish_task(task_id, operation_id, "failed", None, error)
    finally:
        operation_lock.release()


def _finish_task(task_id, operation_id, status, result, error):
    with connection() as conn:
        conn.execute(
            """UPDATE publish_tasks SET status = ?, result_json = ?, progress_json = ?,
               error = ?, finished_at = ? WHERE id = ?""",
            (status, json.dumps(result, ensure_ascii=False),
             json.dumps(publish_progress.snapshot(operation_id), ensure_ascii=False),
             redact_text(error), utc_now(), task_id),
        )


class PublishTaskWorker:
    def __init__(self):
        self.task = None
        self._stop = None

    def start(self):
        self._stop = asyncio.Event()
        self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self._stop.set()
            await self.task
            self.task = None

    async def _loop(self):
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(run_next_publish_task)
            except Exception:
                logger.exception("API 发布队列处理失败")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1)
            except asyncio.TimeoutError:
                pass
