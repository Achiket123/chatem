import json
import os
import subprocess
from dataclasses import dataclass


@dataclass
class ArtifactFetchResult:
    out_dir: str
    manifest_path: str
    count: int


def _project_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _artifact_dir_for_markdown(markdown_path: str) -> str:
    md_abs = os.path.abspath(markdown_path)
    base = os.path.splitext(os.path.basename(md_abs))[0]
    return os.path.join(os.path.dirname(md_abs), f"{base}_artifacts")


def fetch_artifacts_for_chat(
    url: str,
    cookies_path: str,
    markdown_path: str,
    timeout_ms: int = 90000,
    wait_ms: int = 8000,
) -> ArtifactFetchResult:
    script_path = os.path.join(_project_root(), "artifact_fetcher.js")
    if not os.path.exists(script_path):
        raise RuntimeError("artifact_fetcher.js not found in project root")

    out_dir = _artifact_dir_for_markdown(markdown_path)
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = os.path.join(out_dir, "artifact_manifest.json")

    cmd = [
        "node",
        script_path,
        "--url",
        url,
        "--cookies",
        cookies_path,
        "--out",
        out_dir,
        "--meta-out",
        manifest_path,
        "--timeout",
        str(timeout_ms),
        "--wait-ms",
        str(wait_ms),
        "--headless",
        "true",
    ]

    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError("node is required for artifact fetching but was not found") from exc
    except subprocess.CalledProcessError as exc:
        details = exc.stderr.strip() or exc.stdout.strip() or "unknown error"
        raise RuntimeError(f"artifact fetching failed: {details}") from exc

    count = 0
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
            if isinstance(manifest, list):
                count = len(manifest)
        except (json.JSONDecodeError, OSError):
            count = 0

    return ArtifactFetchResult(
        out_dir=out_dir,
        manifest_path=manifest_path,
        count=count,
    )

