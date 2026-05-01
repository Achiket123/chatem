import argparse
import os
import sys

from dotenv import load_dotenv
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

load_dotenv()

from chatem.compressor import compress
from chatem.artifacts import fetch_artifacts_for_chat
from chatem.fetcher import fetch_chat
from chatem.writer import write_output

console = Console()


def validate_env(provider: str) -> None:
    key_map = {
        "claude": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    key = key_map.get(provider)
    if key and not os.environ.get(key):
        console.print(f"[red]missing env var {key} for provider '{provider}'[/red]")
        console.print("copy env.example to .env and fill in your keys")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="chatem",
        description="convert a public AI chat share link to a compressed markdown file",
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=os.environ.get("TEST_URL"),
        help="public share URL of the chat (defaults to TEST_URL env var if omitted)",
    )
    parser.add_argument(
        "--provider",
        choices=["claude", "openai", "gemini"],
        default=os.environ.get("DEFAULT_PROVIDER", "claude"),
        help="LLM provider to use for compression (default: claude)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="specific model to use (overrides provider default)",
    )
    parser.add_argument(
        "--detail",
        choices=["low", "medium", "high"],
        default="medium",
        help="compression detail level (default: medium)",
    )
    parser.add_argument(
        "--out",
        default=os.path.expanduser("~/Documents/chat-memory"),
        help="output root directory (default: ~/Documents/chat-memory)",
    )
    parser.add_argument(
        "--file",
        default=None,
        metavar="PATH",
        help="read HTML from a saved file instead of fetching the URL",
    )
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="read HTML from stdin instead of fetching the URL",
    )
    parser.add_argument(
        "--debug-html",
        action="store_true",
        help="save raw HTML to /tmp/chatem_debug.html before parsing",
    )
    parser.add_argument(
        "--dump-raw",
        action="store_true",
        help="print parsed messages and exit without compressing",
    )
    parser.add_argument(
        "--cookies",
        default=os.environ.get("COOKIES_FILE", "cookies.json"),
        metavar="PATH",
        help="cookie jar JSON path used for protected/CSR pages (default: cookies.json)",
    )
    parser.add_argument(
        "--browser-fetch",
        action="store_true",
        help="always use headless browser fetch (recommended for Cloudflare-protected sites)",
    )
    parser.add_argument(
        "--artifacts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="fetch Claude artifacts/files into a folder next to the markdown output (default: enabled)",
    )
    parser.add_argument(
        "--artifact-timeout-ms",
        type=int,
        default=90000,
        help="artifact fetch browser timeout in milliseconds (default: 90000)",
    )
    parser.add_argument(
        "--artifact-wait-ms",
        type=int,
        default=8000,
        help="artifact fetch post-load wait in milliseconds (default: 8000)",
    )

    args = parser.parse_args()

    if not args.url:
        console.print("[red]missing chat URL[/red]")
        console.print("pass URL as an argument or set TEST_URL in your .env")
        sys.exit(1)

    validate_env(args.provider)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        progress.add_task("fetching chat...", total=None)
        try:
            chat = fetch_chat(
                args.url,
                file_path=args.file,
                from_stdin=args.stdin,
                debug_html=args.debug_html,
                cookies_path=args.cookies,
                use_browser=args.browser_fetch,
            )
        except RuntimeError as e:
            console.print(f"[red]{e}[/red]")
            sys.exit(1)

    if not chat.messages:
        console.print("[red]no messages found in the parsed HTML[/red]")
        if not args.file and not args.stdin:
            console.print(
                "save the page from your browser and use --file path/to/saved.html"
            )
        else:
            console.print(
                "run with --debug-html to inspect the raw HTML at /tmp/chatem_debug.html"
            )
        sys.exit(1)

    console.print(
        f"[dim]found {len(chat.messages)} messages from {chat.source_provider}[/dim]"
    )

    if args.dump_raw:
        for i, msg in enumerate(chat.messages):
            console.rule(f"{msg.role} [{i + 1}]")
            console.print(msg.content[:500] + ("..." if len(msg.content) > 500 else ""))
        sys.exit(0)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        progress.add_task(
            f"compressing with {args.provider} ({args.detail} detail)...", total=None
        )
        compressed = compress(
            chat, provider=args.provider, model=args.model, detail=args.detail
        )

    filepath = write_output(chat, compressed, detail=args.detail, out_dir=args.out)

    console.print(f"[green]saved:[/green] {filepath}")
    console.print(f"[dim]model: {compressed.model_used}[/dim]")

    if args.artifacts and chat.source_provider == "claude":
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
            transient=True,
        ) as progress:
            progress.add_task("fetching artifacts...", total=None)
            try:
                artifacts = fetch_artifacts_for_chat(
                    url=args.url,
                    cookies_path=args.cookies,
                    markdown_path=filepath,
                    timeout_ms=args.artifact_timeout_ms,
                    wait_ms=args.artifact_wait_ms,
                )
                console.print(
                    f"[green]artifacts:[/green] {artifacts.out_dir} ({artifacts.count} files)"
                )
                console.print(f"[dim]manifest: {artifacts.manifest_path}[/dim]")
            except RuntimeError as e:
                console.print(f"[yellow]artifact fetch skipped:[/yellow] {e}")


if __name__ == "__main__":
    main()
