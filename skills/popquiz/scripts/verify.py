"""Check a single eligible answer from stdin. Never log text or credentials."""
import getpass
import http.client
import json
import ssl
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
ROOT = Path.home() / ".codex" / "popquiz"


def request(key, path, payload=None):
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    conn = http.client.HTTPSConnection(
        "text.external-api.pangram.com", timeout=10, context=context
    )
    try:
        body = json.dumps(payload) if payload else None
        conn.request(
            "POST" if body else "GET",
            path,
            body,
            {"x-api-key": key, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError("API request failed")
        return json.load(response)
    finally:
        conn.close()


def verify(answer):
    if not (ROOT / "pangram.enabled").is_file():
        return "disabled"
    if len(answer.split()) < 50:
        return "short"
    key = subprocess.check_output(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-a",
            getpass.getuser(),
            "-s",
            "popquiz-pangram",
            "-w",
        ],
        stderr=subprocess.DEVNULL,
        timeout=30,
    ).strip()
    if not key:
        return "unavailable"
    task = request(
        key,
        "/task",
        {"model": "pangram-4.1", "text": answer, "public_dashboard_link": False},
    )
    path = "/task/" + str(UUID(task["task_id"]))
    for _ in range(15):
        time.sleep(2)
        result = request(key, path)
        if result["stage"] == "STAGE_FAILED":
            break
        if result["stage"] == "STAGE_SUCCESS":
            return "human_signal" if result.get("fraction_human") == 1 else "follow_up"
    return "unavailable"


if __name__ == "__main__":
    try:
        print(verify(sys.stdin.read().strip()))
    except Exception:
        print("unavailable")
        sys.exit(1)
