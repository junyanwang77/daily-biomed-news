#!/usr/bin/env python3
"""
Atomic Worktree Publisher for Daily Biomed News.

Guarantees:
1. Completely isolated from daily-ai-news (own repo, own archive, own Pages).
2. Updates ONLY the 7 whitelisted public files in a detached temp worktree.
3. Hard-asserts `git diff --cached --no-renames --name-status` stays inside
   the 7-file whitelist and modifies/deletes ZERO prior archive files.
4. Guards against latest.json date rollback, existing archive overwrite,
   empty 0-story publishing, and broken index.html anchors.
5. Defaults to safe --dry-run unless --push is explicitly passed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as H
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent


def expected_whitelist(issue_date: dt.date) -> set[str]:
    ym = f"{issue_date:%Y-%m}"
    ds = issue_date.isoformat()
    return {
        "index.html",
        "archive.html",
        "latest.json",
        "daily-biomed-briefing-latest.md",
        "daily-biomed-briefing-latest-mobile.html",
        f"archive/{ym}/daily-biomed-briefing-{ds}.md",
        f"archive/{ym}/daily-biomed-briefing-{ds}-mobile.html",
    }


def validate_biomed_artifacts(md_text: str, html_text: str, date_str: str) -> int:
    if f"日期：{date_str}" not in md_text:
        raise RuntimeError(f"Markdown 缺少或日期不匹配：日期：{date_str}")
    for sec in ("## 先说结论", "## 主编观察", "## 来源链接", "## 核查与免责说明"):
        if sec not in md_text:
            raise RuntimeError(f"Markdown 缺少必需板块：{sec}")
    stories = re.findall(r"(?m)^###\s+\d+\.\s+(.+)$", md_text)
    if len(stories) > 5:
        raise RuntimeError(f"主新闻超过 5 条上限（实际 {len(stories)} 条）")
    if "免责声明" not in html_text or date_str not in html_text:
        raise RuntimeError("HTML 缺少日期或免责声明")
    for title in stories:
        # Ensure every story title rendered into HTML (matching H.escape in render_mobile_html)
        if H.escape(title.strip()[:12]) not in html_text:
            raise RuntimeError(f"HTML 完整性失败：缺少主新闻标题 {title[:20]}")
    return len(stories)


def update_index_html(html_text: str, issue_date: dt.date) -> str:
    compact = f"{issue_date:%Y%m%d}"
    cn_date = f"{issue_date.year} 年 {issue_date.month} 月 {issue_date.day} 日"
    out, n1 = re.subn(
        r'href="\./daily-biomed-briefing-latest-mobile\.html(?:\?t=\d+)?"',
        f'href="./daily-biomed-briefing-latest-mobile.html?t={compact}"',
        html_text,
        count=1,
    )
    out, n2 = re.subn(
        r"最新一期：<strong>[^<]+</strong>",
        f"最新一期：<strong>{cn_date}</strong>",
        out,
        count=1,
    )
    if (n1, n2) != (1, 1):
        raise RuntimeError(f"index.html 模板锚点未完整命中（href={n1}, date={n2}）")
    return out


def update_archive_html(html_text: str, issue_date: dt.date) -> str:
    ym = f"{issue_date:%Y-%m}"
    ds = issue_date.isoformat()
    compact = f"{issue_date:%Y%m%d}"
    cn_month = f"{issue_date.year} 年 {issue_date.month} 月"
    cn_date = f"{issue_date.year} 年 {issue_date.month} 月 {issue_date.day} 日"
    li_line = f'    <li><a href="./archive/{ym}/daily-biomed-briefing-{ds}-mobile.html?t={compact}">{cn_date}</a></li>'

    if f"daily-biomed-briefing-{ds}-mobile.html" in html_text:
        return html_text

    month_header = f"  <h2>{cn_month}</h2>\n  <ul>"
    if month_header in html_text:
        return html_text.replace(month_header, f"{month_header}\n{li_line}", 1)

    new_block = f'<div class="month">\n  <h2>{cn_month}</h2>\n  <ul>\n{li_line}\n  </ul>\n</div>\n'
    marker = '    <div class="card">\n'
    if marker not in html_text:
        raise RuntimeError('archive.html 缺少 <div class="card"> 锚点')
    return html_text.replace(marker, marker + new_block, 1)


def build_latest_json(issue_date: dt.date) -> str:
    ym = f"{issue_date:%Y-%m}"
    ds = issue_date.isoformat()
    payload = {
        "version": 1,
        "date": ds,
        "title": f"每日新药与医学进展 · {issue_date.year} 年 {issue_date.month} 月 {issue_date.day} 日",
        "path": f"archive/{ym}/daily-biomed-briefing-{ds}-mobile.html",
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def assert_whitelist_git_diff(worktree: Path, issue_date: dt.date) -> list[str]:
    allowed = expected_whitelist(issue_date)
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--cached", "--no-renames", "--name-status"],
        text=True,
        capture_output=True,
        check=True,
    )
    changed_files: list[str] = []
    for line in proc.stdout.strip().splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        for rel_path in parts[1:]:
            if rel_path not in allowed:
                raise RuntimeError(f"安全门禁拦截：发现白名单外变更 {status} {rel_path}")
            if status.startswith("D"):
                raise RuntimeError(f"安全门禁拦截：禁止删除文件 {rel_path}")
            changed_files.append(rel_path)
    return changed_files


def publish_from_draft(
    repo_root: Path,
    draft_dir: Path,
    issue_date: dt.date,
    *,
    base_ref: str = "origin/main",
    push: bool = False,
    fetch: bool = False,
    allow_overwrite: bool = False,
    allow_empty: bool = False,
) -> dict:
    ds = issue_date.isoformat()
    ym = f"{issue_date:%Y-%m}"
    md_src = draft_dir / f"daily-biomed-briefing-{ds}.md"
    html_src = draft_dir / f"daily-biomed-briefing-{ds}-mobile.html"
    if not md_src.exists() or not html_src.exists():
        raise FileNotFoundError(f"草稿目录缺少 {md_src.name} 或 {html_src.name}")

    md_text = md_src.read_text(encoding="utf-8")
    html_text = html_src.read_text(encoding="utf-8")
    count = validate_biomed_artifacts(md_text, html_text, ds)
    if count == 0 and not allow_empty:
        raise RuntimeError("安全门禁拦截：本期主新闻为 0 条，默认禁止无人值守发布空日报")

    if fetch or push:
        subprocess.run(["git", "-C", str(repo_root), "fetch", "origin", "main"], check=True, capture_output=True, text=True)

    wt_parent = Path(tempfile.mkdtemp(prefix="biomed-publish-"))
    wt_dir = wt_parent / "wt"
    try:
        subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(wt_dir), base_ref],
            check=True,
            capture_output=True,
            text=True,
        )
        latest_path = wt_dir / "latest.json"
        if latest_path.exists():
            current_latest = dt.date.fromisoformat(json.loads(latest_path.read_text(encoding="utf-8"))["date"])
            if issue_date < current_latest:
                raise RuntimeError(f"安全门禁拦截：禁止将 latest 日期从 {current_latest} 倒退至 {issue_date}")

        arch_dir = wt_dir / "archive" / ym
        arch_md = arch_dir / f"daily-biomed-briefing-{ds}.md"
        arch_html = arch_dir / f"daily-biomed-briefing-{ds}-mobile.html"
        if (arch_md.exists() or arch_html.exists()) and not allow_overwrite:
            raise RuntimeError(f"安全门禁拦截：历史归档 {arch_md.name} 已存在，默认禁止覆盖")

        (wt_dir / "daily-biomed-briefing-latest.md").write_text(md_text, encoding="utf-8")
        (wt_dir / "daily-biomed-briefing-latest-mobile.html").write_text(html_text, encoding="utf-8")
        latest_path.write_text(build_latest_json(issue_date), encoding="utf-8")

        arch_dir.mkdir(parents=True, exist_ok=True)
        arch_md.write_text(md_text, encoding="utf-8")
        (arch_dir / f"daily-biomed-briefing-{ds}-mobile.html").write_text(html_text, encoding="utf-8")

        idx_path = wt_dir / "index.html"
        idx_path.write_text(update_index_html(idx_path.read_text(encoding="utf-8"), issue_date), encoding="utf-8")
        arc_path = wt_dir / "archive.html"
        arc_path.write_text(update_archive_html(arc_path.read_text(encoding="utf-8"), issue_date), encoding="utf-8")

        subprocess.run(["git", "-C", str(wt_dir), "add", "-A"], check=True)
        changed = assert_whitelist_git_diff(wt_dir, issue_date)

        commit_msg = f"发布 {issue_date.year} 年 {issue_date.month} 月 {issue_date.day} 日新药与医学进展"
        if changed:
            subprocess.run(["git", "-C", str(wt_dir), "commit", "-m", commit_msg], check=True, capture_output=True, text=True)
            if push:
                subprocess.run(["git", "-C", str(wt_dir), "push", "origin", "HEAD:main"], check=True)
        return {
            "mode": "pushed" if (push and changed) else "dry_run",
            "date": ds,
            "story_count": count,
            "changed_files": changed,
        }
    finally:
        subprocess.run(["git", "-C", str(repo_root), "worktree", "remove", "--force", str(wt_dir)], capture_output=True)
        shutil.rmtree(wt_parent, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Biomed News atomic worktree publisher")
    parser.add_argument("--date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--draft-dir", required=True, help="Directory with daily-biomed-briefing-YYYY-MM-DD.{md,-mobile.html}")
    parser.add_argument("--base-ref", default="origin/main", help="Git ref to publish onto")
    parser.add_argument("--push", action="store_true", help="Push to origin/main (omit for dry-run)")
    parser.add_argument("--fetch", action="store_true", help="Fetch origin main before worktree checkout")
    parser.add_argument("--allow-overwrite", action="store_true")
    parser.add_argument("--allow-empty", action="store_true")
    args = parser.parse_args()

    res = publish_from_draft(
        REPO_ROOT,
        Path(args.draft_dir).expanduser(),
        dt.date.fromisoformat(args.date),
        base_ref=args.base_ref,
        push=args.push,
        fetch=args.fetch,
        allow_overwrite=args.allow_overwrite,
        allow_empty=args.allow_empty,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
