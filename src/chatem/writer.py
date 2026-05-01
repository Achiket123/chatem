import os
import re
from datetime import datetime, timezone

from .compressor import CompressedChat
from .fetcher import RawChat


def slugify(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", "-", text)
    text = text.strip("-")
    return text[:80] or "chat"


def build_metadata_header(
    chat: RawChat, compressed: CompressedChat, detail: str
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [
        "---",
        f"source: {chat.source_url}",
        f"fetched_from: {chat.source_provider}",
        f"compressed_by: {compressed.provider_used} / {compressed.model_used}",
        f"detail: {detail}",
        f"messages_in_source: {len(chat.messages)}",
        f"date: {now}",
        "---",
        "",
    ]
    return "\n".join(lines)


def write_output(
    chat: RawChat,
    compressed: CompressedChat,
    detail: str,
    out_dir: str = "~/Documents/chat-memory",
) -> str:
    out_root = os.path.expanduser(out_dir)
    chat_folder = slugify(compressed.title or chat.title or "chat")
    target_dir = os.path.join(out_root, chat_folder)
    os.makedirs(target_dir, exist_ok=True)

    filename = slugify(compressed.title) + ".md"
    filepath = os.path.join(target_dir, filename)

    if os.path.exists(filepath):
        base = slugify(compressed.title)
        count = 1
        while os.path.exists(os.path.join(target_dir, f"{base}-{count}.md")):
            count += 1
        filename = f"{base}-{count}.md"
        filepath = os.path.join(target_dir, filename)

    header = build_metadata_header(chat, compressed, detail)
    full_content = header + compressed.markdown

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(full_content)

    return filepath
