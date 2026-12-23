#!/usr/bin/env python3
"""Generate minimalist dark/light GitHub Stats and Top Languages SVGs.

Zero third-party dependencies (Python 3 standard library only).
Works both in GitHub Actions (via GITHUB_TOKEN) and locally (via `gh api` or `--input-json`).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USERNAME = os.environ.get("GITHUB_USERNAME", "wangxi223")
INCLUDE_FORKS: dict[str, int] = {
    # Active deep modification forks capped to a fair representative byte budget
    # so upstream megabytes do not drown out original C/C++ repositories.
    "agent-hud-open": 36_000,
}
EXCLUDE_REPOS = {USERNAME}
EXCLUDE_LANGUAGES = {"Mermaid", "NewLisp", "NSIS", "Batchfile", "Inno Setup"}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    createdAt
    followers { totalCount }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
            date
          }
        }
      }
    }
    repositories(first: 100, ownerAffiliations: OWNER, privacy: PUBLIC) {
      totalCount
      nodes {
        name
        isFork
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
""".strip()

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0d1117",
        "border": "#30363d",
        "title": "#e6edf3",
        "text": "#c9d1d9",
        "muted": "#8b949e",
        "subtle": "#21262d",
        "accent": "#58a6ff",
        "bar_empty": "#161b22",
        "bar_1": "#0e4429",
        "bar_2": "#006d32",
        "bar_3": "#26a641",
        "bar_4": "#39d353",
    },
    "light": {
        "bg": "#ffffff",
        "border": "#d0d7de",
        "title": "#1f2328",
        "text": "#24292f",
        "muted": "#656d76",
        "subtle": "#eaeef2",
        "accent": "#0969da",
        "bar_empty": "#ebedf0",
        "bar_1": "#9be9a8",
        "bar_2": "#40c463",
        "bar_3": "#30a14e",
        "bar_4": "#216e39",
    },
}

DEFAULT_LANG_COLORS = {
    "C++": "#f34b7d",
    "C": "#555555",
    "Rust": "#dea584",
    "TypeScript": "#3178c6",
    "Python": "#3572A5",
    "Shell": "#89e051",
    "HTML": "#e34c26",
    "CSS": "#663399",
    "JavaScript": "#f1e05a",
    "Makefile": "#427819",
}


def fetch_via_token(login: str, token: str) -> dict[str, Any]:
    payload = json.dumps(
        {"query": GRAPHQL_QUERY, "variables": {"login": login}}
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{login}-profile-stats",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub GraphQL HTTP {exc.code}: {body}") from exc
    if "errors" in data:
        raise RuntimeError(f"GitHub GraphQL errors: {data['errors']}")
    return data


def fetch_via_gh_cli(login: str, gh_bin: str) -> dict[str, Any]:
    payload = json.dumps(
        {"query": GRAPHQL_QUERY, "variables": {"login": login}}
    )
    proc = subprocess.run(
        [gh_bin, "api", "graphql", "--input", "-"],
        input=payload,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh api graphql failed: {proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    if "errors" in data:
        raise RuntimeError(f"GitHub GraphQL errors: {data['errors']}")
    return data


def compute_metrics(raw: dict[str, Any]) -> dict[str, Any]:
    user = raw["data"]["user"]
    contrib = user["contributionsCollection"]
    cal = contrib["contributionCalendar"]
    repos = user["repositories"]["nodes"]

    total_stars = sum(r["stargazerCount"] for r in repos)
    original_count = sum(1 for r in repos if not r["isFork"])
    active_mod_count = sum(
        1 for r in repos if r["isFork"] and r["name"] in INCLUDE_FORKS
    )
    public_repos = user["repositories"]["totalCount"]
    created_year = user["createdAt"][:4]

    # Last 24 weeks weekly totals for minimalist activity sparkline
    weekly_totals: list[int] = []
    for week in cal["weeks"][-24:]:
        weekly_totals.append(
            sum(day["contributionCount"] for day in week["contributionDays"])
        )

    # Language aggregation: full weight for original repos, capped budget for whitelisted active forks
    lang_bytes: dict[str, float] = {}
    lang_colors: dict[str, str] = {}

    for repo in repos:
        name = repo["name"]
        if name in EXCLUDE_REPOS:
            continue
        is_fork = repo["isFork"]
        if is_fork and name not in INCLUDE_FORKS:
            continue

        edges = [
            e
            for e in repo["languages"]["edges"]
            if e["node"]["name"] not in EXCLUDE_LANGUAGES and e["size"] > 0
        ]
        if not edges:
            continue

        total_repo_size = sum(e["size"] for e in edges)
        scale = 1.0
        if is_fork:
            cap = INCLUDE_FORKS[name]
            if total_repo_size > cap:
                scale = cap / total_repo_size

        for edge in edges:
            lang_name = edge["node"]["name"]
            color = edge["node"].get("color") or DEFAULT_LANG_COLORS.get(
                lang_name, "#8b949e"
            )
            lang_bytes[lang_name] = lang_bytes.get(lang_name, 0.0) + (
                edge["size"] * scale
            )
            lang_colors.setdefault(lang_name, color)

    sorted_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)
    top_langs = sorted_langs[:6]
    total_lang_weight = sum(v for _, v in top_langs) or 1.0

    languages = [
        {
            "name": name,
            "pct": (weight / total_lang_weight) * 100.0,
            "color": lang_colors.get(name, "#8b949e"),
        }
        for name, weight in top_langs
    ]

    return {
        "login": user["login"],
        "created_year": created_year,
        "contributions_year": cal["totalContributions"],
        "commits_year": contrib["totalCommitContributions"]
        + contrib["restrictedContributionsCount"],
        "prs_and_issues": contrib["totalPullRequestContributions"]
        + contrib["totalIssueContributions"],
        "stars": total_stars,
        "public_repos": public_repos,
        "curated_repos": original_count + active_mod_count,
        "followers": user["followers"]["totalCount"],
        "weekly_totals": weekly_totals,
        "languages": languages,
        "updated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def render_stats_svg(metrics: dict[str, Any], theme_name: str) -> str:
    t = THEMES[theme_name]
    login = html.escape(metrics["login"])
    updated = html.escape(metrics["updated_date"])

    kpis = [
        ("Contributions (1y)", f"{metrics['contributions_year']:,}"),
        ("Public Repos", f"{metrics['public_repos']}"),
        ("PRs & Issues", f"{metrics['prs_and_issues']}"),
        ("Active Since", f"{metrics['created_year']}"),
    ]

    # Build 2x2 KPI cells (aligned cleanly to x=24..234 and x=261..471)
    kpi_svg: list[str] = []
    positions = [(24, 58), (261, 58), (24, 100), (261, 100)]
    for (label, value), (x, y) in zip(kpis, positions):
        kpi_svg.append(
            f'<text x="{x}" y="{y}" class="label">{html.escape(label)}</text>'
            f'<text x="{x + 210}" y="{y}" text-anchor="end" class="value">{html.escape(value)}</text>'
        )

    # Build minimalist 24-week contribution sparkline
    weekly = metrics["weekly_totals"] or [0] * 24
    max_w = max(weekly) if max(weekly) > 0 else 1
    bar_area_x = 166
    bar_area_w = 305
    bar_base_y = 148
    bar_max_h = 20
    n_bars = len(weekly)
    gap = 4
    bar_w = (bar_area_w - gap * (n_bars - 1)) / max(n_bars, 1)

    bars_svg: list[str] = []
    for idx, cnt in enumerate(weekly):
        bx = bar_area_x + idx * (bar_w + gap)
        if cnt <= 0:
            bh = 3.0
            fill = t["bar_empty"]
        else:
            ratio = cnt / max_w
            bh = max(4.0, ratio * bar_max_h)
            if ratio < 0.25:
                fill = t["bar_1"]
            elif ratio < 0.5:
                fill = t["bar_2"]
            elif ratio < 0.75:
                fill = t["bar_3"]
            else:
                fill = t["bar_4"]
        by = bar_base_y - bh
        bars_svg.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" '
            f'height="{bh:.1f}" rx="2" fill="{fill}" />'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="495" height="175" viewBox="0 0 495 175" role="img" aria-label="GitHub Stats for {login}">
  <style>
    .title {{ font: 600 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {t["title"]}; }}
    .meta {{ font: 400 11px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["muted"]}; }}
    .label {{ font: 400 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {t["muted"]}; }}
    .value {{ font: 600 13px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["text"]}; }}
    .foot {{ font: 400 10px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["muted"]}; }}
  </style>
  <rect x="0.5" y="0.5" width="494" height="174" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" />
  <text x="24" y="29" class="title">GitHub Stats</text>
  <text x="471" y="29" text-anchor="end" class="meta">@{login}</text>
  <line x1="24" y1="40" x2="471" y2="40" stroke="{t["subtle"]}" stroke-width="1" />
  {"".join(kpi_svg)}
  <line x1="24" y1="117" x2="471" y2="117" stroke="{t["subtle"]}" stroke-width="1" />
  <text x="24" y="143" class="foot">24-week pulse</text>
  {"".join(bars_svg)}
  <text x="24" y="164" class="foot">updated {updated} UTC</text>
  <text x="471" y="164" text-anchor="end" class="foot">{metrics["stars"]} stars · {metrics["followers"]} followers</text>
</svg>
"""


def render_langs_svg(metrics: dict[str, Any], theme_name: str) -> str:
    t = THEMES[theme_name]
    langs = metrics["languages"]
    updated = html.escape(metrics["updated_date"])

    # Horizontal stacked bar
    bar_x = 24.0
    bar_y = 54.0
    bar_w = 447.0
    bar_h = 8.0

    segments: list[str] = []
    cursor = bar_x
    for idx, item in enumerate(langs):
        seg_w = (
            (bar_x + bar_w - cursor)
            if idx == len(langs) - 1
            else (bar_w * item["pct"] / 100.0)
        )
        if seg_w > 0.2:
            segments.append(
                f'<rect x="{cursor:.2f}" y="{bar_y:.1f}" width="{seg_w:.2f}" '
                f'height="{bar_h:.1f}" fill="{item["color"]}" />'
            )
            cursor += seg_w

    # 2-column legend (up to 6 items)
    legend_svg: list[str] = []
    for idx, item in enumerate(langs):
        col = idx % 2
        row = idx // 2
        x = 24 if col == 0 else 261
        y = 87 + row * 24
        pct_str = f"{item['pct']:.1f}%"
        legend_svg.append(
            f'<circle cx="{x + 4}" cy="{y - 4}" r="4" fill="{item["color"]}" />'
            f'<text x="{x + 16}" y="{y}" class="lang">{html.escape(item["name"])}</text>'
            f'<text x="{x + 210}" y="{y}" text-anchor="end" class="pct">{pct_str}</text>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="495" height="175" viewBox="0 0 495 175" role="img" aria-label="Top Languages">
  <defs>
    <clipPath id="lang-bar-clip">
      <rect x="24" y="54" width="447" height="8" rx="4" />
    </clipPath>
  </defs>
  <style>
    .title {{ font: 600 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {t["title"]}; }}
    .meta {{ font: 400 11px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["muted"]}; }}
    .lang {{ font: 500 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {t["text"]}; }}
    .pct {{ font: 400 12px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["muted"]}; }}
    .foot {{ font: 400 10px ui-monospace, SFMono-Regular, SF Mono, Menlo, Consolas, monospace; fill: {t["muted"]}; }}
  </style>
  <rect x="0.5" y="0.5" width="494" height="174" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" />
  <text x="24" y="29" class="title">Top Languages</text>
  <text x="471" y="29" text-anchor="end" class="meta">original &amp; active mods</text>
  <line x1="24" y1="40" x2="471" y2="40" stroke="{t["subtle"]}" stroke-width="1" />
  <rect x="24" y="54" width="447" height="8" rx="4" fill="{t["subtle"]}" />
  <g clip-path="url(#lang-bar-clip)">{"".join(segments)}</g>
  {"".join(legend_svg)}
  <text x="24" y="164" class="foot">forks filtered · updated {updated} UTC</text>
  <text x="471" y="164" text-anchor="end" class="foot">self-hosted svg</text>
</svg>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub profile SVGs")
    parser.add_argument("--username", default=USERNAME)
    parser.add_argument("--out-dir", default="assets")
    parser.add_argument("--input-json", help="Optional pre-fetched GraphQL JSON file")
    parser.add_argument("--gh-bin", default=None, help="Path to gh executable/cmd")
    args = parser.parse_args()

    if args.input_json:
        raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    elif os.environ.get("GITHUB_TOKEN"):
        raw = fetch_via_token(args.username, os.environ["GITHUB_TOKEN"])
    else:
        gh_bin = args.gh_bin or shutil.which("gh") or shutil.which("gh.cmd")
        if not gh_bin:
            print("Error: set GITHUB_TOKEN or provide --gh-bin / --input-json", file=sys.stderr)
            return 1
        raw = fetch_via_gh_cli(args.username, gh_bin)

    metrics = compute_metrics(raw)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    outputs = {
        "stats-dark.svg": render_stats_svg(metrics, "dark"),
        "stats-light.svg": render_stats_svg(metrics, "light"),
        "langs-dark.svg": render_langs_svg(metrics, "dark"),
        "langs-light.svg": render_langs_svg(metrics, "light"),
    }
    for filename, svg in outputs.items():
        (out_dir / filename).write_text(svg, encoding="utf-8")

    print(
        f"Generated {len(outputs)} SVGs for @{metrics['login']}: "
        f"{metrics['contributions_year']} contributions, "
        + ", ".join(f"{l['name']} {l['pct']:.1f}%" for l in metrics["languages"])
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
