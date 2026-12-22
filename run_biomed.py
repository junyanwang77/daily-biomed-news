#!/usr/bin/env python3
"""
Daily Biomed News — Prototype Generator (reusing V4 simple pipeline architecture).

Produces both Markdown and a clean mobile-first HTML preview in:
  /Users/wangyuan/Developer/daily-biomed-news/output/YYYY-MM-DD/
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as H
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from schemas import AUDIT_SCHEMA, BIOMED_SCHEMA
import tracking

DEFAULT_STATE_ROOT = Path.home() / ".local" / "state" / "daily-biomed-news"
DEFAULT_CODEX_BIN = "/opt/homebrew/bin/codex"
BJT = dt.timezone(dt.timedelta(hours=8))
WEEKDAYS_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

BLOCKED_DOMAINS = frozenset({
    "zharf.ai",
    "stocktitan.net",
    "baijiahao.baidu.com",
    "sohu.com",
    "163.com",
    "toutiao.com",
    "xueqiu.com",
    "guba.eastmoney.com",
})

STAGE_BADGE_CLASS = {
    "已获批上市": "stage-approved",
    "上市审评中": "stage-review",
    "III期临床": "stage-p3",
    "I/II期临床": "stage-early",
    "临床前探索": "stage-pre",
    "监管与行业动态": "stage-reg",
}


def compute_window(issue_date: dt.date) -> tuple[str, str, str, str]:
    # Monday covers Friday 08:50 -> Monday 08:50 (72h); Tue-Fri covers 24h
    lookback = 3 if issue_date.weekday() == 0 else 1
    prev = issue_date - dt.timedelta(days=lookback)
    start_iso = f"{prev.isoformat()}T08:50:00+08:00"
    end_iso = f"{issue_date.isoformat()}T08:50:00+08:00"
    label = f"{prev.month}月{prev.day}日 08:50 — {issue_date.month}月{issue_date.day}日 08:50（北京时间）"
    return start_iso, end_iso, label, WEEKDAYS_CN[issue_date.weekday()]


def is_blocked_url(url: str) -> tuple[bool, str]:
    raw = url.strip()
    if any(ch.isspace() or ch in "()<>" for ch in raw):
        return True, "malformed_url_chars"
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return True, "invalid_url"
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return True, "non_http_url"
    host = parsed.hostname.lower().removeprefix("www.")
    if host in BLOCKED_DOMAINS or any(host.endswith("." + d) for d in BLOCKED_DOMAINS):
        return True, f"blocked_domain:{host}"
    if (host == "reddit.com" or host.endswith(".reddit.com")) and parsed.path.lower().endswith(".json"):
        return True, "blocked_reddit_json"
    return False, ""


def probe_url(url: str, timeout: float = 8.0) -> tuple[str, str]:
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    for method in ("HEAD", "GET"):
        req = Request(url, headers={**headers, **({"Range": "bytes=0-1024"} if method == "GET" else {})}, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                return ("ok", str(getattr(resp, "status", 200)))
        except HTTPError as exc:
            if exc.code in (404, 410):
                return ("dead", str(exc.code))
            if exc.code in (401, 403, 429):
                return ("tolerated_anti_bot", str(exc.code))
            if exc.code == 405 and method == "HEAD":
                continue
            return ("warn", f"http_{exc.code}")
        except (URLError, TimeoutError, OSError) as exc:
            return ("warn", f"net_err:{type(exc).__name__}")
    return ("warn", "probe_exhausted")


def sanitize_and_isolate(briefing: dict, *, check_urls: bool = True, url_prober=probe_url) -> tuple[dict, dict]:
    report: dict = {"dropped_sources": [], "dropped_stories": [], "dropped_watchlist": [], "url_warnings": []}
    cleaned = json.loads(json.dumps(briefing))

    def filter_sources(sources: list[dict], item_label: str) -> list[dict]:
        kept = []
        seen = set()
        for src in sources:
            url = src.get("url", "").strip()
            if url in seen:
                continue
            blocked, reason = is_blocked_url(url)
            if blocked:
                report["dropped_sources"].append({"item": item_label, "url": url, "reason": reason})
                continue
            if check_urls:
                st, detail = url_prober(url)
                if st == "dead":
                    report["dropped_sources"].append({"item": item_label, "url": url, "reason": f"dead_{detail}"})
                    continue
                if st != "ok":
                    report["url_warnings"].append({"item": item_label, "url": url, "status": st, "detail": detail})
            seen.add(url)
            kept.append({"name": src["name"].strip(), "title": src["title"].strip(), "url": url})
        return kept

    kept_stories = []
    for st in cleaned.get("stories", []):
        valid_sources = filter_sources(st.get("sources", []), st.get("title", ""))
        if not valid_sources:
            report["dropped_stories"].append({"title": st.get("title", ""), "reason": "no_valid_sources"})
            continue
        st["sources"] = valid_sources
        kept_stories.append(st)
    if cleaned.get("stories") and not kept_stories:
        raise RuntimeError("所有候选新药新闻均未通过信源/链接校验")
    cleaned["stories"] = kept_stories[:5]

    kept_wl = []
    for item in cleaned.get("watchlist", []):
        valid_sources = filter_sources(item.get("sources", []), f"watchlist:{item.get('title', '')}")
        if not valid_sources:
            report["dropped_watchlist"].append({"title": item.get("title", ""), "reason": "no_valid_sources"})
            continue
        item["sources"] = valid_sources
        kept_wl.append(item)
    cleaned["watchlist"] = kept_wl[:3]
    return cleaned, report


def collect_all_urls(briefing: dict) -> set[str]:
    urls: set[str] = set()
    for sec in ("stories", "watchlist"):
        for item in briefing.get(sec, []):
            for s in item.get("sources", []):
                if s.get("url"):
                    urls.add(s["url"].strip())
    return urls


def render_markdown(briefing: dict, date_str: str, window_label: str) -> str:
    lines = [
        "# 每日新药与医学进展",
        "",
        f"日期：{date_str}",
        f"新闻窗口：{window_label}",
        "",
        "## 先说结论",
        "",
    ]
    for b in briefing["summary"]:
        lines.extend([f"- {b.strip()}", ""])

    stories = briefing["stories"]
    lines.extend([f"## 今日最值得关注的 {len(stories)} 项医学进展", ""])

    all_sources: list[dict] = []
    seen_urls: set[str] = set()

    def reg(srcs: list[dict]):
        for s in srcs:
            if s["url"] not in seen_urls:
                seen_urls.add(s["url"])
                all_sources.append(s)

    for idx, st in enumerate(stories, 1):
        reg(st["sources"])
        src_links = "、".join(f"[{s['name']} · {s['title']}]({s['url']})" for s in st["sources"])
        lines.extend([
            f"### {idx}. {st['title'].strip()}",
            "",
            f"- 研发阶段：{st['stage']} ｜ 疾病领域：{st['disease_area']}",
            f"- 核查状态：{st['check_status']} ｜ 可信度：{st['credibility']}",
            f"- 来源：{src_links}",
            "",
            f"**发生了什么**：{st['what_happened'].strip()}",
            "",
            f"**风险与证据局限**：{st['risks_and_limitations'].strip()}",
            "",
            f"**离普通人用上还有多远**：{st['distance_to_patients'].strip()}",
            "",
            f"**为什么重要**：{st['why_it_matters'].strip()}",
            "",
        ])

    if briefing.get("watchlist"):
        lines.extend(["## 值得持续关注", ""])
        for item in briefing["watchlist"]:
            reg(item["sources"])
            lines.extend([
                f"- **{item['title'].strip()}**（{item['stage']}）",
                "",
                item["summary"].strip(),
                "",
                f"后续关注：{item['follow_up'].strip()}",
                "",
            ])

    lines.extend(["## 主编观察", "", briefing["verdict"].strip(), "", "## 来源链接", ""])
    for idx, s in enumerate(all_sources, 1):
        lines.append(f"{idx}. [{s['name']} · {s['title']}]({s['url']})")

    lines.extend([
        "",
        "## 核查与免责说明",
        "",
        briefing["verification_note"].strip(),
        "",
        "> 免责声明：本早报仅作公开医学科研与新药监管信息的通俗整理，不构成任何医疗诊断、用药指导或投资建议。具体诊疗请务必咨询执业医生。",
        "",
    ])
    return "\n".join(lines)


def render_mobile_html(briefing: dict, date_str: str, window_label: str) -> str:
    all_sources: list[dict] = []
    seen_urls: set[str] = set()

    def reg(srcs: list[dict]):
        for s in srcs:
            if s["url"] not in seen_urls:
                seen_urls.add(s["url"])
                all_sources.append(s)

    def link_a(s: dict) -> str:
        return f'<a href="{H.escape(s["url"], quote=True)}" target="_blank" rel="noopener noreferrer">{H.escape(s["name"])} · {H.escape(s["title"])}</a>'

    summary_html = "".join(f"<li>{H.escape(b.strip())}</li>" for b in briefing["summary"])

    cards_html = []
    for idx, st in enumerate(briefing["stories"], 1):
        reg(st["sources"])
        cls = STAGE_BADGE_CLASS.get(st["stage"], "stage-reg")
        links = "、".join(link_a(s) for s in st["sources"])
        cards_html.append(f"""
<article class="card">
  <div class="meta-row">
    <span class="badge {cls}">{H.escape(st['stage'])}</span>
    <span class="tag">{H.escape(st['disease_area'])}</span>
    <span class="trust">{H.escape(st['check_status'])} · 可信度{H.escape(st['credibility'])}</span>
  </div>
  <h3>{idx}. {H.escape(st['title'].strip())}</h3>
  <div class="block"><div class="label">发生了什么</div><p>{H.escape(st['what_happened'].strip())}</p></div>
  <div class="block risk"><div class="label">风险与证据局限</div><p>{H.escape(st['risks_and_limitations'].strip())}</p></div>
  <div class="block distance"><div class="label">离普通人用上还有多远</div><p>{H.escape(st['distance_to_patients'].strip())}</p></div>
  <div class="block"><div class="label">为什么重要</div><p>{H.escape(st['why_it_matters'].strip())}</p></div>
  <div class="sources-inline">来源：{links}</div>
</article>""")

    wl_html = ""
    if briefing.get("watchlist"):
        wl_items = []
        for item in briefing["watchlist"]:
            reg(item["sources"])
            cls = STAGE_BADGE_CLASS.get(item["stage"], "stage-reg")
            wl_items.append(f"""
<div class="watch-card">
  <div class="meta-row"><span class="badge {cls}">{H.escape(item['stage'])}</span></div>
  <div class="watch-title">{H.escape(item['title'].strip())}</div>
  <p>{H.escape(item['summary'].strip())}</p>
  <p class="follow">后续关注：{H.escape(item['follow_up'].strip())}</p>
</div>""")
        wl_html = f'<section><h2>值得持续关注</h2>{"".join(wl_items)}</section>'

    src_list_html = "".join(f"<li>{link_a(s)}</li>" for s in all_sources)

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>每日新药与医学进展 · {H.escape(date_str)}</title>
<style>
  *,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
  body{{background:#f5f4f0;color:#1f2926;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif;line-height:1.7;padding:18px 14px 48px}}
  .wrap{{max-width:640px;margin:0 auto}}
  header{{background:linear-gradient(135deg,#0f4c52,#1a6b6e);color:#fff;border-radius:22px;padding:24px 22px 22px;margin-bottom:18px;box-shadow:0 6px 22px rgba(15,76,82,.16)}}
  .eyebrow{{display:inline-block;font-size:11px;letter-spacing:.08em;text-transform:uppercase;background:rgba(255,255,255,.16);padding:3px 10px;border-radius:99px;margin-bottom:10px}}
  header h1{{font-size:24px;font-weight:800;letter-spacing:-.01em}}
  .sub{{font-size:13px;color:rgba(255,255,255,.78);margin-top:6px}}
  section{{margin-bottom:20px}}
  h2{{font-size:16px;font-weight:700;color:#0f4c52;margin:0 0 10px 4px;letter-spacing:.02em}}
  .box,.card,.watch-card{{background:#fff;border-radius:16px;padding:18px 18px;box-shadow:0 2px 12px rgba(0,0,0,.04);margin-bottom:12px}}
  .box ul{{padding-left:18px}}
  .box li{{margin:6px 0;font-size:15px}}
  .meta-row{{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px}}
  .badge{{font-size:11.5px;font-weight:700;padding:2px 9px;border-radius:99px}}
  .stage-approved{{background:#e3f5ec;color:#166534}}
  .stage-review{{background:#e0f2fe;color:#075985}}
  .stage-p3{{background:#ede9fe;color:#5b21b6}}
  .stage-early{{background:#fef3c7;color:#92400e}}
  .stage-pre{{background:#f3f4f6;color:#4b5563}}
  .stage-reg{{background:#e6f4f1;color:#0f4c52}}
  .tag{{font-size:11.5px;background:#f3f2ed;color:#555;padding:2px 8px;border-radius:99px}}
  .trust{{font-size:11.5px;color:#888;margin-left:auto}}
  .card h3{{font-size:17px;font-weight:700;line-height:1.4;margin-bottom:12px;color:#111}}
  .block{{margin-bottom:10px}}
  .label{{font-size:12px;font-weight:700;color:#0f4c52;margin-bottom:3px}}
  .block p{{font-size:14.8px;color:#2c3330}}
  .distance{{background:#f6faf9;border-left:3px solid #1a6b6e;padding:9px 12px;border-radius:8px}}
  .risk{{background:#fdf8f3;border-left:3px solid #c27803;padding:9px 12px;border-radius:8px}}
  .risk .label{{color:#9a5b00}}
  .sources-inline{{font-size:12.5px;color:#666;border-top:1px solid #f0efe9;padding-top:10px;margin-top:10px;word-break:break-word}}
  a{{color:#0f5c63;text-decoration:none;border-bottom:1px solid rgba(15,92,99,.25)}}
  .watch-title{{font-size:15.5px;font-weight:700;margin-bottom:6px}}
  .watch-card p{{font-size:14.5px;color:#333;margin-bottom:6px}}
  .watch-card .follow{{font-size:13.5px;color:#0f4c52}}
  .verdict{{background:#fcfbf7;border:1px solid #e6e2d5;border-radius:16px;padding:18px;font-size:15px;color:#222}}
  .src-list{{padding-left:20px;font-size:13px;word-break:break-word}}
  .src-list li{{margin:5px 0}}
  .disclaimer{{font-size:12.5px;color:#666;background:#efeee9;border-radius:12px;padding:14px 16px;line-height:1.6}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="eyebrow">Daily Biomed Briefing · 试刊中</div>
    <h1>每日新药与医学进展</h1>
    <div class="sub">{H.escape(date_str)} · 新闻窗口：{H.escape(window_label)}</div>
  </header>

  <section>
    <h2>先说结论</h2>
    <div class="box"><ul>{summary_html}</ul></div>
  </section>

  <section>
    <h2>今日最值得关注的 {len(briefing['stories'])} 项医学进展</h2>
    {"".join(cards_html)}
  </section>

  {wl_html}

  <section>
    <h2>主编观察</h2>
    <div class="verdict">{H.escape(briefing['verdict'].strip())}</div>
  </section>

  <section>
    <h2>来源链接</h2>
    <div class="box"><ol class="src-list">{src_list_html}</ol></div>
  </section>

  <section>
    <h2>核查与免责说明</h2>
    <div class="disclaimer">
      <p style="margin-bottom:8px">{H.escape(briefing['verification_note'].strip())}</p>
      <p><strong>免责声明：</strong>本早报仅作公开医学科研与新药监管信息的通俗整理，不构成任何医疗诊断、用药指导或投资建议。具体诊疗请务必咨询执业医生。</p>
      <p style="margin-top:8px"><strong>访问统计：</strong>本站使用 Cloudflare Web Analytics 统计聚合访问量，不设置 Cookie，不追踪个人身份。</p>
    </div>
  </section>
</div>
<script type="module" async src="/assets/js/analytics.js"></script>
</body>
</html>
"""


def run_codex_json(prompt: str, schema: dict, *, search: bool, timeout: int, work_dir: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="biomed-codex-") as tmp:
        tmp_path = Path(tmp)
        schema_path = tmp_path / "schema.json"
        out_path = tmp_path / "output.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = [
            DEFAULT_CODEX_BIN,
            "exec",
            "--sandbox", "read-only",
            "--ephemeral",
            "--skip-git-repo-check",
            "-C", str(work_dir),
            "--output-schema", str(schema_path),
            "-o", str(out_path),
            "-c", 'web_search="live"' if search else 'web_search="disabled"',
            "-",
        ]
        proc = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"Codex exec 退出码 {proc.returncode}: {(proc.stderr or proc.stdout)[-600:]}")
        return json.loads(out_path.read_text(encoding="utf-8"))


def load_recent_headlines(repo_root: Path, issue_date: dt.date, lookback_days: int = 10) -> list[str]:
    """Read recent published headlines from origin/main (fallback local archive/) for anti-duplication."""
    headlines: list[str] = []
    issues_found = 0
    for delta in range(1, lookback_days + 1):
        if issues_found >= 5:
            break
        d = issue_date - dt.timedelta(days=delta)
        rel = f"archive/{d:%Y-%m}/daily-biomed-briefing-{d:%Y-%m-%d}.md"
        proc = subprocess.run(["git", "-C", str(repo_root), "show", f"origin/main:{rel}"], text=True, capture_output=True)
        text = proc.stdout if proc.returncode == 0 else ((repo_root / rel).read_text(encoding="utf-8") if (repo_root / rel).exists() else "")
        if not text:
            continue
        issues_found += 1
        for m in re.finditer(r"^###\s+\d+\.\s+(.+)$", text, re.MULTILINE):
            headlines.append(f"- [{d:%Y-%m-%d}] {m.group(1).strip()}")
    return headlines


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Biomed News generator")
    parser.add_argument("--date", default=dt.datetime.now(BJT).date().isoformat())
    parser.add_argument("--out-dir", default="", help="Output directory (default: ~/.local/state/daily-biomed-news/DATE)")
    parser.add_argument("--state-root", default="", help="State root for tracking ledger")
    parser.add_argument("--skip-audit", action="store_true")
    parser.add_argument("--skip-url-check", action="store_true")
    args = parser.parse_args()

    t0 = time.monotonic()
    issue_date = dt.date.fromisoformat(args.date)
    date_str = issue_date.isoformat()
    start_iso, end_iso, window_label, weekday_cn = compute_window(issue_date)

    state_root = Path(args.state_root).expanduser() if args.state_root else DEFAULT_STATE_ROOT
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else (state_root / date_str)
    out_dir.mkdir(parents=True, exist_ok=True)

    recent_list = load_recent_headlines(BASE_DIR, issue_date)
    recent_block = "\n".join(recent_list) if recent_list else "- （暂无历史归档）"
    ledger_block = tracking.format_active_ledger(tracking.load_ledger(state_root))

    produce_prompt = (BASE_DIR / "prompt_produce.md").read_text(encoding="utf-8").format(
        date=date_str,
        weekday_cn=weekday_cn,
        window_start=start_iso,
        window_end=end_iso,
        recent_headlines=recent_block,
        tracking_ledger=ledger_block,
    )

    probe_cache: dict[str, tuple[str, str]] = {}

    def cached_prober(u: str) -> tuple[str, str]:
        if u not in probe_cache:
            probe_cache[u] = probe_url(u)
        return probe_cache[u]

    with tempfile.TemporaryDirectory(prefix="biomed-sandbox-") as sb:
        t1 = time.monotonic()
        raw = run_codex_json(produce_prompt, BIOMED_SCHEMA, search=True, timeout=600, work_dir=Path(sb))
        produce_sec = round(time.monotonic() - t1, 1)

        stage1, filter_report = sanitize_and_isolate(raw, check_urls=not args.skip_url_check, url_prober=cached_prober)
        (out_dir / "briefing.stage1.json").write_text(json.dumps(stage1, ensure_ascii=False, indent=2), encoding="utf-8")

        final_briefing = stage1
        audit_result = None
        audit_error = None
        audit_sec = 0.0
        if not args.skip_audit:
            audit_prompt = (BASE_DIR / "prompt_audit.md").read_text(encoding="utf-8").format(
                date=date_str,
                window_start=start_iso,
                window_end=end_iso,
                recent_headlines=recent_block,
                draft_json=json.dumps(stage1, ensure_ascii=False, indent=2),
            )
            t2 = time.monotonic()
            try:
                audit_result = run_codex_json(audit_prompt, AUDIT_SCHEMA, search=False, timeout=180, work_dir=Path(sb))
                if audit_result.get("verdict") == "revise" and audit_result.get("revised_briefing"):
                    rev = audit_result["revised_briefing"]
                    invented = sorted(collect_all_urls(rev) - collect_all_urls(stage1))
                    if invented:
                        raise RuntimeError(f"离线终审擅自引入新 URL：{invented}")
                    final_briefing, _ = sanitize_and_isolate(rev, check_urls=not args.skip_url_check, url_prober=cached_prober)
            except Exception as exc:
                audit_error = f"{type(exc).__name__}: {exc}"
            audit_sec = round(time.monotonic() - t2, 1)

    md_text = render_markdown(final_briefing, date_str, window_label)
    html_text = render_mobile_html(final_briefing, date_str, window_label)

    # Update long-term medical event ledger (watchlist display remains optional)
    tracking.update_ledger(final_briefing, date_str, state_root)

    md_path = out_dir / f"daily-biomed-briefing-{date_str}.md"
    html_path = out_dir / f"daily-biomed-briefing-{date_str}-mobile.html"
    md_path.write_text(md_text, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")
    (out_dir / "briefing.json").write_text(json.dumps(final_briefing, ensure_ascii=False, indent=2), encoding="utf-8")
    if audit_result is not None:
        (out_dir / "audit.json").write_text(json.dumps(audit_result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "date": date_str,
        "window": window_label,
        "story_count": len(final_briefing["stories"]),
        "watchlist_count": len(final_briefing.get("watchlist", [])),
        "produce_seconds": produce_sec,
        "audit_seconds": audit_sec,
        "total_seconds": round(time.monotonic() - t0, 1),
        "audit_verdict": audit_result["verdict"] if audit_result else f"fallback:{audit_error}",
        "audit_issues": audit_result["issues"] if audit_result else [],
        "filter_report": filter_report,
        "outputs": {"markdown": str(md_path), "html": str(html_path)},
    }
    (out_dir / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
