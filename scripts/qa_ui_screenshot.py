#!/usr/bin/env python3
"""Self-contained UI screenshot QA: starts an isolated local dev service, captures shots, stops it.

Uses the already-present Chromium executable (read-only) and writes only inside
G:/harness/.omniharness/qa-light-20261205 and cache/tmp (never touching live
production runtime data or secrets, never touching C:).
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / ".omniharness" / "qa-light-20261205"
ISOLATED_ENV = ROOT / ".omniharness" / "cache" / "tmp" / "qa-light-env"
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1243" / "chrome-win64" / "chrome.exe"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def dev_env(port: int) -> dict[str, str]:
    env = os.environ.copy()
    data_dir = ISOLATED_ENV / "data"
    secret_dir = ISOLATED_ENV / "secrets"
    data_dir.mkdir(parents=True, exist_ok=True)
    secret_dir.mkdir(parents=True, exist_ok=True)
    env.update({
        "OMNI_DATABASE_URL": f"sqlite:///{(data_dir / 'qa-ui.db').as_posix()}",
        "OMNI_ALLOW_SQLITE": "true",
        "OMNI_ENABLE_AGENT": "false",
        "OMNI_ENABLE_TOOLS": "false",
        "OMNI_DATA_DIR": data_dir.as_posix(),
        "OMNI_SECRET_DIR": secret_dir.as_posix(),
        "OMNI_STATIC_DIR": (ROOT / "web" / "dist").as_posix(),
        "OMNI_HOST": "127.0.0.1",
        "OMNI_PORT": str(port),
        "OMNI_ALLOWED_ORIGINS": f"http://127.0.0.1:{port},http://localhost:{port}",
        "PYTHONIOENCODING": "utf-8",
    })
    return env


def _seed_sample_advisor_archive() -> None:
    """Copy Split A/B sanitized archive (if present) into isolated QA data dir for observatory QA."""
    src_archive = ROOT / ".omniharness" / "data" / "eval-advisor" / "split-ab-attempts.jsonl"
    if src_archive.is_file():
        dst = ISOLATED_ENV / "data" / "eval-advisor" / "split-ab-attempts.jsonl"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_archive, dst)


def pairing_code(env: dict[str, str]) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "omniharness.cli", "auth-code"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if done.returncode != 0:
        raise RuntimeError(f"auth-code failed: {done.stderr.strip()}")
    return [line.strip() for line in done.stdout.splitlines() if line.strip()][-1]


def wait_healthy(base_url: str, processes: list[subprocess.Popen[bytes]]) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(40):
        if any(item.poll() is not None for item in processes):
            raise RuntimeError("isolated QA service exited early; check qa-light-env/*.log")
        try:
            with opener.open(f"{base_url}/health", timeout=1) as reply:
                if reply.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("isolated QA service did not become healthy in 20s")


def start_service(port: int) -> tuple[dict[str, str], list[subprocess.Popen[bytes]]]:
    if ISOLATED_ENV.exists():
        shutil.rmtree(ISOLATED_ENV, ignore_errors=True)
    env = dev_env(port)
    _seed_sample_advisor_archive()
    bootstrap = subprocess.run(
        [sys.executable, "-m", "omniharness.cli", "bootstrap"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if bootstrap.returncode != 0:
        raise RuntimeError(f"migration failed: {bootstrap.stdout} {bootstrap.stderr}")
    processes: list[subprocess.Popen[bytes]] = []
    for name, command in (("api", "serve"), ("worker", "worker")):
        log_path = ISOLATED_ENV / f"qa-{name}.log"
        with open(log_path, "wb") as log:
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-m", "omniharness.cli", command],
                    cwd=str(ROOT),
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
    wait_healthy(f"http://127.0.0.1:{port}", processes)
    return env, processes


def stop_service(processes: list[subprocess.Popen[bytes]]) -> None:
    for item in processes:
        if item.poll() is None:
            item.terminate()
    for item in processes:
        try:
            item.wait(timeout=5)
        except subprocess.TimeoutExpired:
            item.kill()


def main() -> int:
    QA.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env, processes = start_service(port)
    shots: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
            page = context.new_page()

            page.goto(base_url, wait_until="networkidle")
            page.wait_for_selector(".workspace", timeout=10000)
            page.wait_for_timeout(300)
            page.screenshot(path=str(QA / "02-welcome.png"))
            shots.append("02-welcome.png")

            request = context.request
            # Seed representative tiered models so layered ModelPicker renders richly
            seed_specs = [
                {"name": "kimi-k3.1-pro", "adapter_type": "mock", "model_name": "kimi-k3.1-pro"},
                {"name": "glm-5.4", "adapter_type": "mock", "model_name": "glm-5.4"},
                {"name": "glm-5.3-flash", "adapter_type": "mock", "model_name": "glm-5.3-flash"},
                {"name": "deepseek-v4.1-flash", "adapter_type": "mock", "model_name": "deepseek-v4.1-flash"},
            ]
            created_ids: list[str] = []
            for spec in seed_specs:
                resp = request.post(f"{base_url}/api/v1/model-configs", data=spec, headers={"X-Omni-Request": "1"})
                created_ids.append(resp.json()["id"])
            model_id = created_ids[2]

            # Reload briefly so seeded models appear in welcome composer & capture layered ModelPicker
            page.reload(wait_until="networkidle")
            page.locator(".composer-model-picker").click()
            page.wait_for_selector(".model-picker-panel", timeout=5000)
            page.wait_for_timeout(200)
            page.screenshot(path=str(QA / "08-model-picker.png"))
            shots.append("08-model-picker.png")
            page.locator(".model-picker-close").click()
            page.wait_for_selector(".model-picker-panel", state="detached", timeout=5000)

            page.get_by_role("button", name="模型连接").click()
            page.wait_for_selector(".settings-page", timeout=8000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(QA / "03-models.png"))
            shots.append("03-models.png")

            request.put(
                f"{base_url}/api/v1/stage-bindings",
                data={
                    "expected_version": 0,
                    "bindings": [
                        {"stage": "think", "model_config_id": created_ids[0]},
                        {"stage": "plan", "model_config_id": created_ids[1]},
                        {"stage": "dispatch", "model_config_id": created_ids[2]},
                        {"stage": "execute", "model_config_id": created_ids[3]},
                        {"stage": "review", "model_config_id": created_ids[1]},
                    ],
                },
                headers={"X-Omni-Request": "1"},
            )
            page.get_by_role("button", name="编排", exact=True).click()
            page.wait_for_selector(".orch-page", timeout=8000)
            page.set_viewport_size({"width": 1440, "height": 1120})
            page.wait_for_timeout(450)
            page.screenshot(path=str(QA / "06-orchestration.png"))
            shots.append("06-orchestration.png")

            page.get_by_role("button", name="系统与评测", exact=True).click()
            page.wait_for_selector(".orch-table", timeout=8000)
            page.wait_for_timeout(450)
            page.screenshot(path=str(QA / "07-observatory.png"))
            shots.append("07-observatory.png")
            page.locator(".orch-table").scroll_into_view_if_needed()
            page.wait_for_timeout(250)
            page.screenshot(path=str(QA / "09-observatory-g5.png"))
            shots.append("09-observatory-g5.png")
            page.set_viewport_size({"width": 1440, "height": 900})

            page.get_by_role("button", name="对话", exact=True).click()
            page.wait_for_selector(".chat-layout", timeout=8000)
            conversation = request.post(
                f"{base_url}/api/v1/conversations",
                data={},
                headers={"X-Omni-Request": "1"},
            ).json()
            request.post(
                f"{base_url}/api/v1/conversations/{conversation['id']}/messages",
                data={
                    "content": "用两句话总结 OmniHarness 的检查点恢复与沙箱隔离特点。",
                    "model_config_id": model_id,
                    "client_request_id": f"qa-{int(time.time())}",
                },
                headers={"X-Omni-Request": "1"},
            )
            for _ in range(30):
                runs = request.get(f"{base_url}/api/v1/runs?conversation_id={conversation['id']}").json()
                if runs and runs[0]["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                    break
                time.sleep(0.4)
            page.goto(base_url, wait_until="networkidle")
            page.wait_for_selector(".conversation-link", timeout=8000)
            page.locator(".conversation-link").first.click()
            page.wait_for_selector(".assistant-message", timeout=15000)
            page.wait_for_timeout(900)
            page.screenshot(path=str(QA / "04-chat-run.png"))
            shots.append("04-chat-run.png")

            page.set_viewport_size({"width": 390, "height": 844})
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(500)
            page.screenshot(path=str(QA / "05-mobile.png"))
            shots.append("05-mobile.png")

            browser.close()
    finally:
        stop_service(processes)
        if ISOLATED_ENV.exists():
            shutil.rmtree(ISOLATED_ENV, ignore_errors=True)
    for name in shots:
        print(QA / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
