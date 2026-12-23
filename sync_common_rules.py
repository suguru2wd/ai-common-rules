#!/usr/bin/env python3
"""AI共通ルールの同期ツール（NOTE-20261223-051）。

正本ファイル（AI_COMMON_RULES.md）を取得し、ファイル形式のAI製品が
起動時に読む場所へ、管理ブロックとして差し込む。標準ライブラリのみ。

製品ごとの配置先（公式ドキュメント準拠）:
- codex:       <home>/.codex/AGENTS.md
- claude-code: <home>/.claude/CLAUDE.md
- opencode:    <home>/.config/opencode/AGENTS.md
  または --opencode-remote 指定時、<home>/.config/opencode/opencode.json の
  instructions に正本URLを登録する（OpenCode が起動時に自動取得する公式方式）。

安全規則:
- 取得失敗・版番号マーカーなし・空の正本は「不正な取得」として全体を中止し、
  既存ファイルには一切触らない（旧版を保持する）。
- 書き込みは --home の配下だけ。配下から外れるパスは拒否する。
- 既存ファイルの管理ブロック外（個人の記述）は保持する。変更時は
  <ファイル>.ai-common-rules.bak に直前の内容を残す。
- 版番号が同じなら書き換えない（up-to-date）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION_RE = re.compile(r"<!--\s*ai-common-rules:\s*version\s+([0-9]+\.[0-9]+\.[0-9]+)")
BLOCK_BEGIN = "<!-- BEGIN AI-COMMON-RULES (managed by sync_common_rules.py) -->"
BLOCK_END = "<!-- END AI-COMMON-RULES -->"
BLOCK_VERSION_RE = re.compile(
    r"<!-- BEGIN AI-COMMON-RULES \(managed by sync_common_rules\.py\) version ([0-9]+\.[0-9]+\.[0-9]+) -->"
)

PRODUCT_PATHS = {
    "codex": Path(".codex") / "AGENTS.md",
    "claude-code": Path(".claude") / "CLAUDE.md",
    "opencode": Path(".config") / "opencode" / "AGENTS.md",
}
OPENCODE_CONFIG = Path(".config") / "opencode" / "opencode.json"


class SyncError(Exception):
    pass


def parse_version(text: str) -> str | None:
    m = VERSION_RE.search(text)
    return m.group(1) if m else None


def fetch_source(source: str, timeout: float) -> str:
    """正本を取得する。URL（http/https/file）またはローカルパス。"""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", source):
        req = urllib.request.Request(source, headers={"User-Agent": "ai-common-rules-sync/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (配布元URLは管理者が指定)
            raw = resp.read()
        return raw.decode("utf-8")
    path = Path(source).expanduser()
    if not path.is_file():
        raise SyncError(f"source not found: {source}")
    return path.read_text(encoding="utf-8")


def build_block(content: str, version: str) -> str:
    begin = f"<!-- BEGIN AI-COMMON-RULES (managed by sync_common_rules.py) version {version} -->"
    return f"{begin}\n{content.rstrip()}\n{BLOCK_END}\n"


def installed_version(text: str) -> str | None:
    m = BLOCK_VERSION_RE.search(text)
    return m.group(1) if m else None


def merge_block(existing: str, block: str) -> str:
    """管理ブロックだけを差し替え、ブロック外の記述は保持する。"""
    pattern = re.compile(
        r"<!-- BEGIN AI-COMMON-RULES \(managed by sync_common_rules\.py\)(?: version [0-9.]+)? -->"
        r".*?<!-- END AI-COMMON-RULES -->\n?",
        re.DOTALL,
    )
    if pattern.search(existing):
        return pattern.sub(block, existing, count=1)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + block


def ensure_under_home(home: Path, target: Path) -> Path:
    resolved_home = home.resolve()
    resolved = (resolved_home / target.relative_to(home)) if target.is_absolute() else (resolved_home / target)
    resolved = resolved.resolve() if resolved.exists() else Path(os.path.normpath(resolved))
    if resolved != resolved_home and resolved_home not in resolved.parents:
        raise SyncError(f"refusing to write outside home: {target}")
    return resolved


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def install_file_target(home: Path, product: str, content: str, version: str, check: bool) -> str:
    rel = PRODUCT_PATHS[product]
    target = ensure_under_home(home, home / rel)
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    current = installed_version(existing)
    if current == version:
        return f"{product}: up-to-date (version {version})"
    if check:
        return f"{product}: would-update (installed={current or 'none'} -> {version}) at {target}"
    merged = merge_block(existing, build_block(content, version))
    if existing:
        atomic_write(target.with_name(target.name + ".ai-common-rules.bak"), existing)
    atomic_write(target, merged)
    return f"{product}: updated (installed={current or 'none'} -> {version}) at {target}"


def install_opencode_remote(home: Path, source_url: str, check: bool) -> str:
    target = ensure_under_home(home, home / OPENCODE_CONFIG)
    data: dict = {}
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SyncError(f"existing opencode.json is not valid JSON, refusing to overwrite: {target}") from exc
        if not isinstance(data, dict):
            raise SyncError(f"existing opencode.json is not a JSON object, refusing to overwrite: {target}")
    instructions = data.get("instructions")
    if not isinstance(instructions, list):
        instructions = []
    if source_url in instructions:
        return "opencode-remote: up-to-date (instructions URL already registered)"
    if check:
        return "opencode-remote: would-register instructions URL in opencode.json"
    instructions.append(source_url)
    data["instructions"] = instructions
    atomic_write(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return "opencode-remote: registered instructions URL in opencode.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI共通ルールを各AI製品の永続指示へ同期する")
    parser.add_argument("--source", required=True, help="正本のURLまたはローカルパス")
    parser.add_argument("--home", default=str(Path.home()), help="同期先ホーム（既定: 実行ユーザーのホーム）")
    parser.add_argument(
        "--products",
        default="codex,claude-code,opencode",
        help="対象製品（カンマ区切り）: codex, claude-code, opencode",
    )
    parser.add_argument(
        "--opencode-remote",
        action="store_true",
        help="OpenCodeはファイル複写でなく opencode.json の instructions に正本URLを登録する（--source が http(s) のとき有効）",
    )
    parser.add_argument("--check", action="store_true", help="書き込まず、状態だけ報告する")
    parser.add_argument("--timeout", type=float, default=10.0, help="取得タイムアウト秒")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser()
    products = [p.strip() for p in args.products.split(",") if p.strip()]
    unknown = [p for p in products if p not in PRODUCT_PATHS]
    if unknown:
        print(f"error: unknown products: {', '.join(unknown)}", file=sys.stderr)
        return 2

    # 取得と検証を先に済ませる。失敗時はどのファイルにも触らない。
    try:
        content = fetch_source(args.source, args.timeout)
    except Exception as exc:  # 取得失敗は安全側: 旧版保持
        print(f"error: failed to fetch source ({exc}); existing files left untouched", file=sys.stderr)
        return 2
    version = parse_version(content)
    if version is None or not content.strip():
        print("error: source has no ai-common-rules version marker; existing files left untouched", file=sys.stderr)
        return 2

    results: list[str] = []
    try:
        for product in products:
            if product == "opencode" and args.opencode_remote:
                if not re.match(r"^https?://", args.source):
                    raise SyncError("--opencode-remote requires an http(s) source URL")
                results.append(install_opencode_remote(home, args.source, args.check))
            else:
                results.append(install_file_target(home, product, content, version, args.check))
    except SyncError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    # Codex の注意: グローバルの上書きファイルがあると AGENTS.md が読まれない
    override = home / ".codex" / "AGENTS.override.md"
    if "codex" in products and override.is_file() and override.read_text(encoding="utf-8").strip():
        results.append(
            "warning: ~/.codex/AGENTS.override.md が存在します。Codex はそちらを優先するため、"
            "共通ルールは override 側にも入れるか override を外してください"
        )

    for line in results:
        print(line)
    print(f"source version: {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
