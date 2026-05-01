import os
from dataclasses import dataclass
from typing import Optional

from .fetcher import RawChat

DETAIL_CONFIGS = {
    "low": {
        "description": "One short paragraph per phase. Only the single most important decision or artifact per phase, if any. Skip all back-and-forth clarification.",
        "max_verbatim_blocks": 2,
    },
    "medium": {
        "description": "A few sentences per phase capturing what was explored and decided. Retain code blocks, commands, and key conclusions verbatim. Skip pleasantries and filler.",
        "max_verbatim_blocks": 8,
    },
    "high": {
        "description": "Full phase breakdown with reasoning. Retain all code, commands, config, and important decisions verbatim. Capture why decisions were made, not just what.",
        "max_verbatim_blocks": 999,
    },
}


def build_prompt(chat: RawChat, detail: str) -> str:
    cfg = DETAIL_CONFIGS[detail]

    turns_text_parts = []
    for i, msg in enumerate(chat.messages):
        label = "USER" if msg.role == "user" else "ASSISTANT"
        turns_text_parts.append(f"[{i + 1}] {label}:\n{msg.content}")
    turns_text = "\n\n".join(turns_text_parts)

    return f"""You are a technical knowledge distiller. You receive a raw AI conversation transcript and produce a dense, structured markdown document that captures the conversation's intellectual value with minimal tokens.

DETAIL LEVEL: {detail}
COMPRESSION RULE: {cfg["description"]}
MAX VERBATIM BLOCKS: {cfg["max_verbatim_blocks"]} (code blocks, commands, schemas, configs that should be kept exactly as-is)

CONVERSATION SOURCE: {chat.source_provider}
CONVERSATION TITLE: {chat.title or "untitled"}

OUTPUT FORMAT RULES:
- Start with a single H1 title derived from what the conversation actually accomplished
- Write a 1-2 sentence abstract right after the title
- Divide into H2 phases. Phases are natural topic/goal shifts in the conversation, not individual messages. Name phases by what was achieved, not just discussed.
- Under each phase: prose summary + any verbatim blocks worth retaining
- End with an H2 "Outcomes" section: bullet list of concrete things produced (files, decisions, designs, answers)
- Do not include filler, pleasantries, repetition, or meta-commentary about the conversation itself
- Do not include timestamps or message numbers
- Code blocks must use correct language fences
- If the user made a key decision or constraint, capture it as a blockquote under the relevant phase

TRANSCRIPT:
{turns_text}

Produce only the markdown document. No preamble, no explanation."""


@dataclass
class CompressedChat:
    markdown: str
    title: str
    provider_used: str
    model_used: str


def compress_with_claude(prompt: str, model: Optional[str]) -> tuple[str, str]:
    import anthropic

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    model = model or "claude-opus-4-5"

    msg = client.messages.create(
        model=model,
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    return msg.content[0].text, model


def compress_with_openai(prompt: str, model: Optional[str]) -> tuple[str, str]:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    model = model or "gpt-4o"

    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=4096,
    )
    return resp.choices[0].message.content, model


def compress_with_gemini(prompt: str, model: Optional[str]) -> tuple[str, str]:
    import google.generativeai as genai

    genai.configure(api_key=os.environ["GEMINI_API_KEY"])

    model_name = model or "models/gemini-2.5-flash-lite"
    gen_model = genai.GenerativeModel(model_name)

    resp = gen_model.generate_content(prompt)
    return resp.text, model_name


def compress(
    chat: RawChat,
    provider: str = "claude",
    model: Optional[str] = None,
    detail: str = "medium",
) -> CompressedChat:
    if not chat.messages:
        raise ValueError("chat has no messages to compress")

    prompt = build_prompt(chat, detail)

    if provider == "claude":
        markdown, model_used = compress_with_claude(prompt, model)
    elif provider == "openai":
        markdown, model_used = compress_with_openai(prompt, model)
    elif provider == "gemini":
        markdown, model_used = compress_with_gemini(prompt, model)
    else:
        raise ValueError(f"unknown provider: {provider}")

    title = chat.title or "chat"
    for line in markdown.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break

    return CompressedChat(
        markdown=markdown,
        title=title,
        provider_used=provider,
        model_used=model_used,
    )
