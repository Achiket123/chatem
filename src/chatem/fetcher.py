import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup


@dataclass
class Message:
    role: str
    content: str
    model: Optional[str] = None


@dataclass
class RawChat:
    title: Optional[str]
    source_url: str
    source_provider: str
    messages: list[Message] = field(default_factory=list)


def detect_provider(url: str) -> str:
    if "claude.ai" in url:
        return "claude"
    if "chatgpt.com" in url or "chat.openai.com" in url:
        return "chatgpt"
    if "gemini.google.com" in url or "g.co/gemini" in url:
        return "gemini"
    return "unknown"


def fetch_raw_html(url: str, cookie_header: Optional[str] = None) -> str:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Cache-Control": "no-cache",
    }
    if cookie_header:
        headers["Cookie"] = cookie_header
    with httpx.Client(follow_redirects=True, timeout=30, http2=True) as client:
        resp = client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.text


def _load_cookie_header(url: str, cookies_path: str) -> Optional[str]:
    if not os.path.exists(cookies_path):
        return None

    with open(cookies_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        return None

    parsed = urlparse(url)
    host = parsed.hostname or ""
    req_path = parsed.path or "/"

    cookie_parts: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        value = str(item.get("value", ""))
        domain = str(item.get("domain", "")).lstrip(".")
        path = str(item.get("path", "/")) or "/"
        if not name:
            continue
        if domain and not (host == domain or host.endswith(f".{domain}")):
            continue
        if not req_path.startswith(path):
            continue
        cookie_parts.append(f"{name}={value}")

    if not cookie_parts:
        return None
    return "; ".join(cookie_parts)


def _project_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def fetch_with_browser(
    url: str,
    cookies_path: Optional[str],
    browser_timeout_ms: int = 90000,
) -> str:
    script_path = os.path.join(_project_root(), "fetch.js")
    if not os.path.exists(script_path):
        raise RuntimeError("browser fetch helper script not found: fetch.js")

    with tempfile.TemporaryDirectory(prefix="chatem_fetch_") as temp_dir:
        out_path = os.path.join(temp_dir, "rendered.html")
        json_out_path = os.path.join(temp_dir, "conversation.json")

        cmd = [
            "node",
            script_path,
            "--url",
            url,
            "--out",
            out_path,
            "--json-out",
            json_out_path,
            "--timeout",
            str(browser_timeout_ms),
            "--headless",
            "true",
        ]
        if cookies_path:
            cmd.extend(["--cookies", cookies_path])

        try:
            result = subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "node is required for browser fetch but was not found on PATH"
            ) from exc
        except subprocess.CalledProcessError as exc:
            details = exc.stderr.strip() or exc.stdout.strip() or "unknown error"
            raise RuntimeError(f"browser fetch failed: {details}") from exc

        if not os.path.exists(out_path):
            output = result.stdout.strip() or "no output produced"
            raise RuntimeError(f"browser fetch did not produce HTML: {output}")

        if os.path.exists(json_out_path) and os.path.getsize(json_out_path) > 0:
            with open(json_out_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()

        with open(out_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()


def _extract_text_from_content_block(block: "dict | str") -> str:
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return ""
    block_type = block.get("type", "")
    if block_type == "text":
        return block.get("text", "")
    if block_type in ("thinking", "tool_use", "tool_result"):
        return ""
    return block.get("text", "")


def _messages_from_claude_conversation(conversation: dict) -> list[Message]:
    messages = []
    for turn in conversation.get("chat_messages", []):
        role_raw = turn.get("sender", turn.get("role", ""))
        role = "user" if role_raw in ("human", "user") else "assistant"

        raw_content = turn.get("content", turn.get("text", ""))

        if isinstance(raw_content, list):
            parts = [_extract_text_from_content_block(b) for b in raw_content]
            content = "\n".join(p for p in parts if p.strip())
        elif isinstance(raw_content, str):
            content = raw_content
        else:
            content = str(raw_content)

        if content.strip():
            messages.append(Message(role=role, content=content.strip()))
    return messages


def _find_conversation_in_blob(obj: object, depth: int = 0) -> Optional[dict]:
    if depth > 10:
        return None
    if isinstance(obj, dict):
        if "chat_messages" in obj:
            return obj
        for v in obj.values():
            result = _find_conversation_in_blob(v, depth + 1)
            if result:
                return result
    elif isinstance(obj, list):
        for item in obj:
            result = _find_conversation_in_blob(item, depth + 1)
            if result:
                return result
    return None


def _clean_text(el) -> str:
    raw = el.get_text(separator=" ")
    return re.sub(r"\s+", " ", raw).strip()


def _parse_claude_spa_dom(soup: BeautifulSoup) -> list[Message]:
    # claude share pages are a React SPA - data lives in the rendered DOM
    # structure: flex-1 max-w-3xl mx-auto container holds all turn divs
    # odd children = user turns (contain data-testid=user-message)
    # even children = assistant turns (plain divs with rendered markdown)
    container = soup.find(
        "div",
        class_=lambda c: c and "flex-1" in c and "max-w-3xl" in c and "mx-auto" in c,
    )
    if not container:
        return []

    conv_children = [c for c in container.children if hasattr(c, "name") and c.name]
    if not conv_children:
        return []

    # first child is the actual conversation wrapper
    conv_div = conv_children[0]
    turns = [c for c in conv_div.children if hasattr(c, "name") and c.name]

    messages = []
    for turn in turns:
        user_el = turn.find(attrs={"data-testid": "user-message"})
        if user_el:
            text = _clean_text(user_el)
            if text:
                messages.append(Message(role="user", content=text))
        else:
            # skip the "this is a copy of a chat" header banner
            cls = " ".join(turn.get("class", []))
            if "border-border" in cls:
                continue
            text = _clean_text(turn)
            if text:
                messages.append(Message(role="assistant", content=text))

    return messages


def parse_claude_chat(html: str, url: str) -> RawChat:
    soup = BeautifulSoup(html, "html.parser")

    title = None
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text(strip=True).replace(" - Claude", "").strip()

    messages = []

    next_data_tag = soup.find("script", {"id": "__NEXT_DATA__"})
    if next_data_tag and next_data_tag.string:
        try:
            data = json.loads(next_data_tag.string)
            conversation = _find_conversation_in_blob(data)
            if conversation:
                name = conversation.get("name") or conversation.get("title")
                if name and not title:
                    title = name
                messages = _messages_from_claude_conversation(conversation)
        except (json.JSONDecodeError, KeyError, TypeError):
            pass

    if not messages:
        messages = _parse_claude_spa_dom(soup)

    if not messages:
        for turn_el in soup.select(
            "[data-testid='human-turn'], [data-testid='ai-turn'], .human-turn, .ai-turn"
        ):
            testid = turn_el.get("data-testid", "") or ""
            cls = " ".join(turn_el.get("class") or [])
            role = "user" if ("human" in testid or "human" in cls) else "assistant"
            text = _clean_text(turn_el)
            if text:
                messages.append(Message(role=role, content=text))

    return RawChat(
        title=title, source_url=url, source_provider="claude", messages=messages
    )


def parse_chatgpt_chat(html: str, url: str) -> RawChat:
    soup = BeautifulSoup(html, "html.parser")

    title = None
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text(strip=True).replace("- ChatGPT", "").strip()

    messages = []

    next_data_tag = soup.find("script", {"id": "__NEXT_DATA__"})
    if next_data_tag and next_data_tag.string:
        try:
            data = json.loads(next_data_tag.string)
            props = data.get("props", {}).get("pageProps", {})
            shared = props.get("serverResponse", {}).get("data", {})
            linear_conv = shared.get("linear_conversation", [])

            if not title:
                title = shared.get("title")

            for node in linear_conv:
                msg = node.get("message")
                if not msg:
                    continue
                author_role = msg.get("author", {}).get("role", "")
                if author_role not in ("user", "assistant"):
                    continue
                parts = msg.get("content", {}).get("parts", [])
                content = "\n".join(str(p) for p in parts if p and str(p).strip())
                if content.strip():
                    role = "user" if author_role == "user" else "assistant"
                    model_slug = msg.get("metadata", {}).get("model_slug")
                    messages.append(
                        Message(role=role, content=content.strip(), model=model_slug)
                    )
        except (json.JSONDecodeError, KeyError, TypeError):
            pass

    if not messages:
        for article in soup.select("article[data-testid]"):
            testid = article.get("data-testid", "")
            if "conversation-turn" not in testid:
                continue
            role_el = article.select_one("[data-message-author-role]")
            role_attr = role_el.get("data-message-author-role") if role_el else ""
            role = "user" if role_attr == "user" else "assistant"
            content = article.get_text(separator="\n", strip=True)
            if content:
                messages.append(Message(role=role, content=content))

    return RawChat(
        title=title, source_url=url, source_provider="chatgpt", messages=messages
    )


def parse_gemini_chat(html: str, url: str) -> RawChat:
    soup = BeautifulSoup(html, "html.parser")

    title = None
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text(strip=True).replace("- Gemini", "").strip()

    messages = []

    for script in soup.find_all("script"):
        text = script.string or ""
        if "AF_initDataCallback" in text:
            match = re.search(
                r"AF_initDataCallback\(\{[^{]*data:(.*?),\s*sideChannel",
                text,
                re.DOTALL,
            )
            if match:
                try:
                    blob = json.loads(match.group(1))
                    turns = _walk_for_text_pairs(blob)
                    for role, content in turns:
                        if content.strip():
                            messages.append(Message(role=role, content=content.strip()))
                except (json.JSONDecodeError, TypeError):
                    pass

    if not messages:
        for el in soup.select(
            ".model-response-text, .user-query-text, .query-text, .response-text"
        ):
            classes = " ".join(el.get("class", []))
            role = "user" if ("user" in classes or "query" in classes) else "assistant"
            content = el.get_text(separator="\n", strip=True)
            if content:
                messages.append(Message(role=role, content=content))

    return RawChat(
        title=title, source_url=url, source_provider="gemini", messages=messages
    )


def _walk_for_text_pairs(obj: object, depth: int = 0) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    if depth > 12:
        return results
    if isinstance(obj, list):
        for item in obj:
            results.extend(_walk_for_text_pairs(item, depth + 1))
    elif isinstance(obj, dict):
        for v in obj.values():
            results.extend(_walk_for_text_pairs(v, depth + 1))
    return results


def _parse_html(html: str, url: str, provider: str) -> RawChat:
    if provider == "claude":
        return parse_claude_chat(html, url)
    elif provider == "chatgpt":
        return parse_chatgpt_chat(html, url)
    elif provider == "gemini":
        return parse_gemini_chat(html, url)
    else:
        soup = BeautifulSoup(html, "html.parser")
        text = soup.get_text(separator="\n", strip=True)
        return RawChat(
            title=None,
            source_url=url,
            source_provider="unknown",
            messages=[Message(role="assistant", content=text)],
        )


CLAUDE_BLOCK_HINT = """\
claude.ai blocks automated HTTP requests (Cloudflare protection).

To use a Claude share link, save the page from your browser first:
  1. Open the share URL in Chrome or Firefox
  2. Press Ctrl+S (or Cmd+S) and save as "Webpage, Complete" or "Webpage, HTML Only"
  3. Run: uv run main.py <url> --file path/to/saved.html

Or pipe it directly:
  cat saved.html | uv run main.py <url> --stdin
"""


def fetch_chat(
    url: str,
    file_path: Optional[str] = None,
    from_stdin: bool = False,
    debug_html: bool = False,
    cookies_path: Optional[str] = None,
    use_browser: bool = False,
) -> RawChat:
    provider = detect_provider(url)

    if from_stdin:
        html = sys.stdin.read()
    elif file_path:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            html = f.read()
    else:
        env_cookies = os.environ.get("COOKIES_FILE")
        resolved_cookies_path = cookies_path or env_cookies
        auto_browser = use_browser or (
            provider == "claude" and resolved_cookies_path and os.path.exists(resolved_cookies_path)
        )

        if auto_browser:
            try:
                html = fetch_with_browser(url, resolved_cookies_path)
            except RuntimeError as e:
                if provider == "claude":
                    raise RuntimeError(f"{e}\n\n{CLAUDE_BLOCK_HINT}") from e
                raise
        else:
            cookie_header = None
            if resolved_cookies_path:
                try:
                    cookie_header = _load_cookie_header(url, resolved_cookies_path)
                except (json.JSONDecodeError, OSError):
                    cookie_header = None

            try:
                html = fetch_raw_html(url, cookie_header=cookie_header)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 403 and resolved_cookies_path:
                    try:
                        html = fetch_with_browser(url, resolved_cookies_path)
                    except RuntimeError:
                        if provider == "claude":
                            raise RuntimeError(CLAUDE_BLOCK_HINT) from e
                        raise
                elif e.response.status_code == 403:
                    raise RuntimeError(
                        f"{url} returned 403. The site may block automated requests.\n"
                        "Try saving the page from your browser and using --file path/to/saved.html"
                    ) from e
                else:
                    raise

        if provider == "claude" and not html.strip():
            raise RuntimeError(CLAUDE_BLOCK_HINT)

    if debug_html:
        debug_path = "/tmp/chatem_debug.html"
        with open(debug_path, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"raw HTML written to {debug_path}")

    json_result = _try_parse_as_json(html, url, provider)
    if json_result:
        return json_result

    return _parse_html(html, url, provider)


def _try_parse_as_json(raw: str, url: str, provider: str) -> Optional[RawChat]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None

    if provider == "claude":
        conversation = _find_conversation_in_blob(data)
        if conversation:
            title = conversation.get("name") or conversation.get("title")
            messages = _messages_from_claude_conversation(conversation)
            return RawChat(
                title=title,
                source_url=url,
                source_provider="claude",
                messages=messages,
            )

    if provider == "chatgpt":
        linear_conv = None
        title = None
        if isinstance(data, dict):
            linear_conv = data.get("linear_conversation")
            title = data.get("title")
        if linear_conv:
            messages = []
            for node in linear_conv:
                msg = node.get("message")
                if not msg:
                    continue
                author_role = msg.get("author", {}).get("role", "")
                if author_role not in ("user", "assistant"):
                    continue
                parts = msg.get("content", {}).get("parts", [])
                content = "\n".join(str(p) for p in parts if p and str(p).strip())
                if content.strip():
                    role = "user" if author_role == "user" else "assistant"
                    messages.append(Message(role=role, content=content.strip()))
            if messages:
                return RawChat(
                    title=title,
                    source_url=url,
                    source_provider="chatgpt",
                    messages=messages,
                )

    return None
