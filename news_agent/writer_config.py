"""Keep GPT writer credentials outside the source tree and run artifacts."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlparse


def config_path() -> Path:
    override = os.environ.get("NEWS_AGENT_WRITER_CONFIG_FILE")
    return Path(override).expanduser() if override else Path.home() / ".config" / "news-agent" / "writer.json"


def writer_settings() -> dict[str, str]:
    """Read a private server-side file, then apply explicit process overrides."""
    path = config_path()
    saved: dict[str, str] = {}
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file():
            raise ValueError("Writer configuration must be a regular file")
        if os.name == "posix" and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise PermissionError("Writer configuration must have owner-only permissions (0600)")
        contents = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(contents, dict):
            raise ValueError("Writer configuration must be a JSON object")
        saved = {name: value for name in ("api_key", "model", "base_url")
                 if isinstance((value := contents.get(name)), str) and value}
    for field, environment in (("api_key", "NEWS_AGENT_WRITER_API_KEY"),
                               ("model", "NEWS_AGENT_WRITER_MODEL"),
                               ("base_url", "NEWS_AGENT_WRITER_BASE_URL")):
        value = os.environ.get(environment)
        if value:
            saved[field] = value
    return saved


def install_writer_config(model: str, base_url: str, api_key: str | None = None) -> Path:
    """Atomically create a private runtime secret; CLI prompts without echoing."""
    if not model.strip() or not model.startswith("gpt-"):
        raise ValueError("Writer model must be a GPT model ID")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("Writer base URL must be an HTTPS URL without embedded credentials")
    key = api_key if api_key is not None else getpass.getpass("Writer API key: ")
    if not key or not key.strip():
        raise ValueError("Writer API key is empty")
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Writer configuration cannot be a symlink")
    descriptor, temporary = tempfile.mkstemp(prefix=".writer-", dir=path.parent)
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump({"api_key": key.strip(), "model": model.strip(),
                       "base_url": base_url.rstrip("/")}, output, ensure_ascii=False)
            output.write("\n")
        os.replace(temporary, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage the private GPT writer configuration")
    command = parser.add_subparsers(dest="command", required=True)
    installer = command.add_parser("install", help="Prompt for the key and install server-side config")
    installer.add_argument("--model", required=True)
    installer.add_argument("--base-url", default="https://api.openai.com/v1")
    command.add_parser("status", help="Show configuration presence without printing the key")
    args = parser.parse_args(argv)
    if args.command == "install":
        path = install_writer_config(args.model, args.base_url)
        print(f"Writer configuration installed at {path}")
    else:
        settings = writer_settings()
        print(json.dumps({"configured": bool(settings.get("api_key") and settings.get("model")),
                          "model": settings.get("model"), "base_url": settings.get("base_url")},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
