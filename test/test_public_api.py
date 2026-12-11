import asyncio
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import backend.app as app_module
import backend.db
import backend.media
from backend.publish_progress import publish_progress
from backend.publish_tasks import (
    PublishTaskConflict,
    PublishTaskWorker,
    get_publish_task,
    recover_interrupted_publish_tasks,
    run_next_publish_task,
    submit_publish_task,
)
from backend.services import operation_lock


class PublicApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for target, name, value in (
            (backend.db, "DB_PATH", Path(temp.name) / "test.db"),
            (backend.media, "MEDIA_DIR", Path(temp.name) / "media"),
            (app_module, "migrate_legacy_config", Mock()),
            (app_module.publish_task_worker, "start", Mock()),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env_patch = patch.dict(os.environ, {"MOFLOW_API_KEY": "test-api-key"})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        client_context = TestClient(app_module.app)
        self.client = client_context.__enter__()
        self.addCleanup(client_context.__exit__, None, None, None)
        self.client.headers["Authorization"] = "Bearer test-api-key"
        publish_progress.clear()

    def article(self, **values):
        response = self.client.post("/api/v1/articles", json={"title": "API 测试", **values})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def submit(self, article_id, **values):
        return self.client.post(
            f"/api/v1/articles/{article_id}/publish",
            json={"platform_actions": {"csdn": "draft"}, **values},
        )

    def publisher(self, **output):
        publisher = Mock(implemented=True, name="测试平台")
        publisher.is_enabled.return_value = True
        publisher.is_configured.return_value = True
        publisher.publish.return_value = {"status": "drafted", "external_id": "draft-1", **output}
        return publisher

    def test_api_is_disabled_without_key_and_requires_valid_credentials(self):
        with patch.dict(os.environ, {"MOFLOW_API_KEY": ""}):
            self.assertEqual(self.client.get("/api/v1/health").status_code, 503)
        self.client.headers.pop("Authorization")
        for route_path, operations in app_module.app.openapi()["paths"].items():
            if route_path.startswith("/api/v1/"):
                path = route_path.replace("{article_id}", "1").replace("{task_id}", "unknown")
                for method in operations:
                    with self.subTest(path=path, method=method):
                        self.assertEqual(self.client.request(method, path).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/health", headers={"X-API-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/health", headers={"X-API-Key": "test-api-key"}).status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_frontend_switch_generates_key_and_persists_across_reinitialization(self):
        with patch.dict(os.environ, {"MOFLOW_API_KEY": ""}):
            self.assertFalse(self.client.get("/api/integration").json()["enabled"])
            enabled = self.client.put("/api/integration", json={"enabled": True})
            self.assertEqual(enabled.status_code, 200)
            key = enabled.json()["api_key"]
            self.assertGreaterEqual(len(key), 40)
            headers = {"Authorization": f"Bearer {key}"}
            self.assertEqual(self.client.get("/api/v1/health", headers=headers).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/health").status_code, 401)
            self.assertNotIn(key, self.client.get("/api/integration").text)
            with backend.db.connection() as conn:
                saved = dict(conn.execute("SELECT * FROM api_integration").fetchone())
            self.assertNotIn(key, str(saved))
            self.assertTrue(saved["api_key_encrypted"])
            backend.db.init_db()
            self.assertEqual(self.client.get("/api/v1/health", headers=headers).status_code, 200)
            disabled = self.client.put("/api/integration", json={"enabled": False})
            self.assertEqual(disabled.status_code, 200)
            self.assertNotIn("api_key", disabled.json())
            self.assertEqual(self.client.get("/api/v1/health", headers=headers).status_code, 503)
            backend.db.init_db()
            self.assertFalse(self.client.get("/api/integration").json()["enabled"])
            self.assertEqual(self.client.get("/api/v1/health", headers=headers).status_code, 503)
            reenabled = self.client.put("/api/integration", json={"enabled": True})
            self.assertEqual(reenabled.json()["api_key"], key)
            self.assertEqual(self.client.get("/api/v1/health", headers=headers).status_code, 200)

    def test_frontend_can_disable_environment_key_and_preserve_compatibility(self):
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
        self.client.put("/api/integration", json={"enabled": False})
        backend.db.init_db()
        self.assertEqual(self.client.get("/api/v1/health").status_code, 503)
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        enabled = self.client.put("/api/integration", json={"enabled": True}).json()
        self.assertEqual(enabled["api_key"], "test-api-key")
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)

    def test_saved_key_can_be_read_after_refresh_without_changing_configuration(self):
        with patch.dict(os.environ, {"MOFLOW_API_KEY": ""}):
            missing = self.client.post("/api/integration/key")
            self.assertEqual(missing.status_code, 400)
            self.assertIn("请先启用 API", missing.json()["detail"])
            self.assertFalse(self.client.get("/api/integration").json()["enabled"])
            key = self.client.put("/api/integration", json={"enabled": True}).json()["api_key"]
            backend.db.init_db()
            for enabled in (True, False):
                with self.subTest(enabled=enabled):
                    self.client.put("/api/integration", json={"enabled": enabled})
                    with backend.db.connection() as conn:
                        before = dict(conn.execute("SELECT * FROM api_integration").fetchone())
                    response = self.client.post("/api/integration/key")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {"api_key": key})
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(self.client.get("/api/integration").json()["enabled"], enabled)
                    self.assertNotIn(key, self.client.get("/api/integration").text)
                    with backend.db.connection() as conn:
                        after = dict(conn.execute("SELECT * FROM api_integration").fetchone())
                    self.assertEqual(before, after)

    def test_environment_key_can_be_read_without_creating_saved_configuration(self):
        response = self.client.post("/api/integration/key")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"api_key": "test-api-key"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        with backend.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM api_integration").fetchone()[0], 0)

    def test_frontend_switch_rejects_invalid_boolean(self):
        for payload in ({}, {"enabled": "false"}, {"enabled": 1}, {"enabled": None}):
            with self.subTest(payload=payload):
                response = self.client.put("/api/integration", json=payload)
                self.assertEqual(response.status_code, 422)
        self.assertTrue(self.client.get("/api/integration").json()["enabled"])

    def test_concurrent_enable_requests_keep_one_generated_key(self):
        from backend.integration import set_integration_enabled

        with patch.dict(os.environ, {"MOFLOW_API_KEY": ""}):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(set_integration_enabled, [True] * 4))
            self.assertEqual(len({result["api_key"] for result in results}), 1)

    def test_disabling_api_keeps_accepted_publish_tasks(self):
        task = self.submit(self.article()["id"]).json()
        self.client.put("/api/integration", json={"enabled": False})
        self.assertEqual(self.client.get(task["status_url"]).status_code, 503)
        with patch("backend.services.get_platforms", return_value={"csdn": self.publisher()}):
            run_next_publish_task()
        self.assertEqual(get_publish_task(task["id"])["status"], "completed")

    def test_article_media_and_discovery_endpoints(self):
        upload = self.client.post("/api/v1/media", files={"file": ("cover.png", b"image", "image/png")})
        self.assertEqual(upload.status_code, 201)
        article = self.article(content_md="# 正文", cover_url=upload.json()["path"])
        article_id = article["id"]
        self.assertEqual(self.client.get("/api/v1/articles?q=API").json()[0]["id"], article_id)
        self.assertEqual(self.client.patch(f"/api/v1/articles/{article_id}", json={"title": "已更新"}).status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/articles/{article_id}").json()["title"], "已更新")
        self.assertEqual(self.client.get(f"/api/v1/articles/{article_id}/status").json()["tasks"], [])
        self.assertTrue(self.client.get("/api/v1/platforms").json())
        self.client.post("/api/accounts", json={"platform": "csdn", "name": "账号"})
        account = self.client.get("/api/v1/accounts?platform=csdn").json()[0]
        self.assertEqual(set(account), {"id", "platform", "name", "status", "last_error", "last_checked_at"})
        self.assertEqual(self.client.delete(f"/api/v1/articles/{article_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/articles/{article_id}").status_code, 404)

    def test_publish_returns_queued_task_then_persists_result_and_progress(self):
        article_id = self.article()["id"]
        publisher = self.publisher()
        with patch("backend.services.get_platforms", return_value={"csdn": publisher}):
            response = self.submit(article_id)
            self.assertEqual(response.status_code, 202, response.text)
            task = response.json()
            self.assertEqual(task["status"], "queued")
            self.assertEqual(response.headers["Location"], task["status_url"])
            publisher.publish.assert_not_called()
            self.assertEqual(self.client.get("/api/v1/health").json()["publish_tasks"]["queued"], 1)
            run_next_publish_task()
            publisher.publish.assert_called_once()
        completed = self.client.get(task["status_url"]).json()
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["result"]["status"], "drafted")
        self.assertEqual(completed["result"]["results"][0]["external_id"], "draft-1")
        self.assertEqual(completed["progress"]["current"], 1)
        self.assertEqual(completed["progress"]["article_id"], article_id)
        publish_progress.clear()
        self.assertEqual(self.client.get(task["status_url"]).json()["progress"], completed["progress"])
        status = self.client.get(f"/api/v1/articles/{article_id}/status").json()
        self.assertEqual(status["status"], "drafted")
        self.assertEqual(status["tasks"][0]["id"], task["id"])
        self.assertEqual(self.client.get("/api/v1/publish-tasks?status=completed&limit=1").json()["total"], 1)

    def test_idempotency_conflicts_and_concurrent_retries(self):
        article_id = self.article()["id"]
        values = {"platform_actions": {"csdn": "draft"}, "platform_accounts": {}, "force": False}
        def submit(_):
            return submit_publish_task(article_id, values, "same-request")["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(submit, range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.submit(article_id).status_code, 409)
        replay = self.client.post(
            f"/api/v1/articles/{article_id}/publish", json=values,
            headers={"Idempotency-Key": "same-request"},
        )
        self.assertEqual(replay.json()["id"], ids[0])
        with self.assertRaises(PublishTaskConflict):
            submit_publish_task(article_id, {**values, "force": True}, "same-request")
        conflict = self.client.post(
            f"/api/v1/articles/{article_id}/publish", json={**values, "force": True},
            headers={"Idempotency-Key": "same-request"},
        )
        self.assertEqual(conflict.status_code, 409)

    def test_completed_request_replay_and_explicit_republish(self):
        article_id = self.article()["id"]
        values = {"platform_actions": {"csdn": "draft"}}
        publisher = self.publisher()
        with patch("backend.services.get_platforms", return_value={"csdn": publisher}):
            first = self.client.post(
                f"/api/v1/articles/{article_id}/publish", json=values,
                headers={"Idempotency-Key": "completed-request"},
            ).json()
            run_next_publish_task()
            replay = self.client.post(
                f"/api/v1/articles/{article_id}/publish", json=values,
                headers={"Idempotency-Key": "completed-request"},
            ).json()
            self.assertEqual(replay["id"], first["id"])
            self.assertEqual(replay["status"], "completed")
            skipped = self.submit(article_id).json()
            run_next_publish_task()
            self.assertTrue(get_publish_task(skipped["id"])["result"]["results"][0]["skipped"])
            self.assertEqual(publisher.publish.call_count, 1)
            forced = self.submit(article_id, force=True).json()
            run_next_publish_task()
            self.assertEqual(publisher.publish.call_count, 2)
        self.assertEqual(get_publish_task(forced["id"])["status"], "completed")
        self.assertEqual(get_publish_task(first["id"])["progress"]["id"], first["operation_id"] or replay["operation_id"])
        record = self.client.get(f"/api/v1/articles/{article_id}").json()["publish_records"][0]
        self.assertEqual(record["trigger_source"], "api")
        self.assertEqual(record["forced"], 1)

    def test_invalid_publish_requests_are_rejected_before_queueing(self):
        article_id = self.article()["id"]
        cases = [
            ({"platform_actions": {}}, 422),
            ({"platform_actions": {"csdn": "typo"}}, 422),
            ({"platform_actions": {"unknown": "publish"}}, 400),
            ({"platform_actions": {"douyin": "publish"}}, 400),
            ({"platform_accounts": {"csdn": -1}}, 422),
            ({"platform_accounts": {"csdn": True}}, 422),
            ({"platform_accounts": {"wechat": None}}, 400),
            ({"force": True, "unexpected": 1}, 422),
        ]
        for values, expected in cases:
            with self.subTest(values=values):
                response = self.submit(article_id, **values)
                self.assertEqual(response.status_code, expected, response.text)
        image_id = self.article(article_type="image")["id"]
        self.assertEqual(self.submit(image_id, platform_actions={"xiaohongshu": "draft"}).status_code, 400)
        account = self.client.post("/api/accounts", json={"platform": "wechat", "name": "错误平台账号"}).json()
        self.assertEqual(self.submit(article_id, platform_accounts={"csdn": account["id"]}).status_code, 400)
        self.assertEqual(self.submit(99999).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/publish-tasks/missing").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/publish-tasks?limit=101").status_code, 422)
        self.assertEqual(self.client.get("/api/v1/publish-tasks").json()["total"], 0)

    def test_running_task_can_be_polled_while_publisher_is_blocked(self):
        article_id = self.article()["id"]
        task = self.submit(article_id).json()
        started, release = threading.Event(), threading.Event()
        publisher = self.publisher()
        def publish(*_args, **_kwargs):
            started.set()
            if not release.wait(10):
                raise RuntimeError("测试超时")
            return {"status": "drafted"}
        publisher.publish.side_effect = publish
        with patch("backend.services.get_platforms", return_value={"csdn": publisher}):
            worker = threading.Thread(target=run_next_publish_task)
            worker.start()
            try:
                self.assertTrue(started.wait(5))
                running = self.client.get(task["status_url"]).json()
                self.assertEqual(running["status"], "running")
                self.assertEqual(running["progress"]["article_id"], article_id)
                self.assertEqual(self.submit(article_id).status_code, 409)
            finally:
                release.set()
                worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(get_publish_task(task["id"])["status"], "completed")

    def test_failures_and_partial_results_are_not_reported_as_success(self):
        article_id = self.article()["id"]
        failed = self.publisher()
        failed.publish.side_effect = RuntimeError("平台服务不可用")
        task = self.submit(article_id).json()
        with patch("backend.services.get_platforms", return_value={"csdn": failed}):
            run_next_publish_task()
        result = self.client.get(task["status_url"]).json()
        self.assertEqual(result["status"], "failed")
        self.assertIn("平台服务不可用", result["error"])
        partial = self.submit(article_id, platform_actions={"wechat": "draft", "csdn": "draft"}).json()
        with patch("backend.services.get_platforms", return_value={"wechat": self.publisher(), "csdn": failed}):
            run_next_publish_task()
        self.assertEqual(get_publish_task(partial["id"])["status"], "partial")

    def test_worker_exception_and_restart_recovery(self):
        first = self.article()["id"]
        task = self.submit(first).json()
        with patch("backend.publish_tasks.publish_article", side_effect=RuntimeError("发布异常")):
            run_next_publish_task()
        self.assertEqual(get_publish_task(task["id"])["status"], "failed")
        running = self.submit(first).json()
        queued = self.submit(self.article()["id"]).json()
        with backend.db.connection() as conn:
            conn.execute("UPDATE publish_tasks SET status = 'running' WHERE id = ?", (running["id"],))
            conn.execute("UPDATE articles SET status = 'publishing' WHERE id = ?", (first,))
        self.assertEqual(recover_interrupted_publish_tasks(), 1)
        recovered = get_publish_task(running["id"])
        self.assertEqual(recovered["status"], "failed")
        self.assertIn("不会自动重发", recovered["error"])
        self.assertEqual(get_publish_task(queued["id"])["status"], "queued")
        self.assertEqual(self.client.get(f"/api/v1/articles/{first}/status").json()["status"], "failed")

    def test_idle_queue_does_not_block_existing_ui_operations(self):
        with patch("backend.publish_tasks.operation_lock") as lock:
            run_next_publish_task()
            lock.acquire.assert_not_called()

    def test_busy_ui_operation_leaves_task_queued(self):
        task = self.submit(self.article()["id"]).json()
        with operation_lock:
            worker = threading.Thread(target=run_next_publish_task)
            worker.start()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(get_publish_task(task["id"])["status"], "queued")

    def test_background_worker_processes_queue_and_stops_cleanly(self):
        task = self.submit(self.article()["id"]).json()
        worker = PublishTaskWorker()
        async def exercise():
            worker.start()
            try:
                async def wait_for_completion():
                    while get_publish_task(task["id"])["status"] in {"queued", "running"}:
                        await asyncio.sleep(0.02)
                await asyncio.wait_for(wait_for_completion(), timeout=5)
            finally:
                await worker.stop()
        with patch("backend.services.get_platforms", return_value={"csdn": self.publisher()}):
            asyncio.run(exercise())
        self.assertIsNone(worker.task)
        self.assertEqual(get_publish_task(task["id"])["status"], "completed")

    def test_openapi_documents_auth_and_task_schema(self):
        schema = self.client.get("/openapi.json").json()
        operation = schema["paths"]["/api/v1/articles/{article_id}/publish"]["post"]
        self.assertEqual(operation["security"], [{"BearerToken": []}, {"APIKey": []}])
        self.assertIn("202", operation["responses"])
        self.assertIn("PublishTaskResponse", schema["components"]["schemas"])
