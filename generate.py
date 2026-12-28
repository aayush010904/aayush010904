#!/usr/bin/env python3
"""
github-neofetch — render theme-adaptive neofetch SVG panels (with live
GitHub Rank ring, 52-week dot-matrix contribution heatmap, and top languages
bar) and clickable project cards populated with live GitHub stats.

Reads:
    profile.yml      who to fetch, neofetch rows, and featured projects
    theme.yml        dark theme colors + layout constants
    theme-light.yml  light theme colors + layout constants
    ascii-art.txt    the art shown on the left

Writes:
    output/neofetch-dark.svg
    output/neofetch-light.svg
    output/neofetch.svg          (dark copy for backward compatibility)
    output/cards/<repo>-dark.svg
    output/cards/<repo>-light.svg

Usage:
    python3 generate.py
    GITHUB_TOKEN=ghp_xxx python3 generate.py
"""

from __future__ import annotations

import html
import math
import os
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import yaml

ROOT = Path(__file__).parent

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
if GITHUB_TOKEN is None:
    token_file = ROOT / ".token"
    if token_file.exists():
        GITHUB_TOKEN = token_file.read_text(encoding="utf-8").strip() or None

PROFILE: dict[str, Any] = yaml.safe_load((ROOT / "profile.yml").read_text(encoding="utf-8"))
THEME_DARK: dict[str, Any] = yaml.safe_load((ROOT / "theme.yml").read_text(encoding="utf-8"))
THEME_LIGHT_PATH = ROOT / "theme-light.yml"
THEME_LIGHT: dict[str, Any] = (
    yaml.safe_load(THEME_LIGHT_PATH.read_text(encoding="utf-8"))
    if THEME_LIGHT_PATH.exists()
    else THEME_DARK
)

ASCII_ART_PATH = ROOT / "ascii-art.txt"
OUTPUT_DIR = ROOT / "output"
CARDS_DIR = OUTPUT_DIR / "cards"

KV_WIDTH = 49
PANEL_MIN_CHARS = 58
MIN_W = 760
MIN_H = 320
TITLEBAR_H = 34
PAD_TOP = 26
PAD_RIGHT = 18
ASCII_X = 18

DEFAULT_HEATMAP_DARK = ["#21262d", "#0e4429", "#006d32", "#26a641", "#39d353"]
LEVEL_MAP: dict[str, int] = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

LANG_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "Jupyter Notebook": "#DA5B0B",
    "JavaScript": "#F1E05A",
    "TypeScript": "#3178C6",
    "C++": "#F34B7D",
    "C": "#555555",
    "Rust": "#DEA584",
    "Go": "#00ADD8",
    "HTML": "#E34C26",
    "CSS": "#563D7C",
    "Shell": "#89E051",
    "Java": "#B07219",
}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    name
    bio
    company
    location
    websiteUrl
    avatarUrl
    createdAt
    followers { totalCount }
    following { totalCount }
    pullRequests(first: 1) { totalCount }
    issues(first: 1) { totalCount }
    repositoriesContributedTo(
      first: 1
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
    ) { totalCount }
    repositories(
      ownerAffiliations: OWNER
      first: 100
      privacy: PUBLIC
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      totalCount
      nodes {
        name
        isFork
        description
        stargazerCount
        forkCount
        primaryLanguage { name }
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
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
    contributionsCollection {
      totalCommitContributions
      restrictedContributionsCount
      totalPullRequestReviewContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
    }
  }
}
"""


def esc(s: Any) -> str:
    return html.escape(str(s), quote=False)


def dotted_kv(key: str, value: str, width: int = KV_WIDTH) -> tuple[str, str, str]:
    used = len(key) + 1 + len(str(value))
    dots = max(3, width - used)
    return key, "." * dots, str(value)


def rule_after(text: str, total_chars: int) -> str:
    remaining = max(3, total_chars - len(text) - 1)
    return "-" + ("\u2014" * (remaining - 2)) + "-"


def fmt_uptime(created_at_iso: str) -> str:
    created = datetime.fromisoformat(created_at_iso.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    months_total = (now.year - created.year) * 12 + (now.month - created.month)
    years, months = divmod(max(months_total, 0), 12)
    parts: list[str] = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    parts.append(f"{months} month{'s' if months != 1 else ''}")
    return ", ".join(parts)


def _exp_cdf(x: float) -> float:
    return 1.0 - (2.0 ** (-x))


def _log_normal_cdf(x: float) -> float:
    return x / (1.0 + x)


def calculate_rank(
    commits: int,
    prs: int,
    issues: int,
    reviews: int,
    stars: int,
    followers: int,
) -> tuple[str, int, float]:
    """Compute GitHub rank grade using the github-readme-stats percentile model."""
    weighted = (
        2.0 * _exp_cdf(commits / 250.0)
        + 3.0 * _exp_cdf(prs / 50.0)
        + 1.0 * _exp_cdf(issues / 25.0)
        + 1.0 * _exp_cdf(reviews / 2.0)
        + 4.0 * _log_normal_cdf(stars / 50.0)
        + 1.0 * _log_normal_cdf(followers / 10.0)
    )
    total_weight = 12.0
    rank_pct = max(1.0, min(99.0, (1.0 - weighted / total_weight) * 100.0))

    thresholds = [
        (1.0, "S"),
        (12.5, "A+"),
        (25.0, "A"),
        (37.5, "A-"),
        (50.0, "B+"),
        (62.5, "B"),
        (75.0, "B-"),
        (87.5, "C+"),
        (100.0, "C"),
    ]
    grade = "C"
    for cutoff, label in thresholds:
        if rank_pct <= cutoff:
            grade = label
            break

    ring_fill = max(0.14, min(0.95, 1.0 - rank_pct / 100.0))
    return grade, max(1, round(rank_pct)), ring_fill


def compute_streaks(days: list[dict[str, Any]]) -> tuple[int, int]:
    """Return (current_streak, longest_streak) from chronological contribution days."""
    longest = 0
    running = 0
    for day in days:
        if day.get("contributionCount", 0) > 0:
            running += 1
            if running > longest:
                longest = running
        else:
            running = 0

    current = 0
    idx = len(days) - 1
    if idx >= 0 and days[idx].get("contributionCount", 0) == 0:
        idx -= 1
    while idx >= 0 and days[idx].get("contributionCount", 0) > 0:
        current += 1
        idx -= 1

    return current, longest


def shorten_lang_name(name: str) -> str:
    if name == "Jupyter Notebook":
        return "Jupyter"
    return name


def build_language_breakdown(
    lang_bytes: dict[str, int],
    lang_colors: dict[str, str],
) -> list[dict[str, Any]]:
    total = sum(lang_bytes.values())
    if total <= 0:
        return [{"name": "Code", "pct": 100.0, "color": "#8b949e"}]

    ranked = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)
    top = ranked[:4]
    rest_bytes = sum(sz for _, sz in ranked[4:])

    result: list[dict[str, Any]] = []
    for name, sz in top:
        result.append(
            {
                "name": shorten_lang_name(name),
                "pct": (sz / total) * 100.0,
                "color": lang_colors.get(name) or LANG_COLORS.get(name, "#8b949e"),
            }
        )

    rest_pct = (rest_bytes / total) * 100.0
    if rest_pct >= 0.5:
        result.append({"name": "Other", "pct": rest_pct, "color": "#8b949e"})
    elif result:
        # Absorb negligible tail into the last item so percentages sum to ~100%
        result[-1]["pct"] += rest_pct

    return result


# --------------------- GitHub data ---------------------


def _fetch_graphql(
    username: str, token: str
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]]:
    response = requests.post(
        "https://api.github.com/graphql",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": GRAPHQL_QUERY, "variables": {"login": username}},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if "errors" in payload:
        raise RuntimeError(f"GitHub GraphQL errors: {payload['errors']}")

    user = payload["data"]["user"]
    repos = user["repositories"]["nodes"]

    stars = sum(r["stargazerCount"] for r in repos)
    forks = sum(r["forkCount"] for r in repos)

    lang_repo_counts: dict[str, int] = {}
    lang_bytes_owned: dict[str, int] = {}
    lang_bytes_all: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    repo_map: dict[str, dict[str, Any]] = {}

    for repo in repos:
        lang_obj = repo.get("primaryLanguage")
        lang_name = lang_obj["name"] if lang_obj else None
        if lang_name:
            lang_repo_counts[lang_name] = lang_repo_counts.get(lang_name, 0) + 1
        repo_map[repo["name"]] = {
            "stars": repo["stargazerCount"],
            "forks": repo["forkCount"],
            "language": lang_name or "Code",
            "description": repo.get("description") or "",
        }
        edges = (repo.get("languages") or {}).get("edges") or []
        for edge in edges:
            node = edge.get("node") or {}
            name = node.get("name")
            size = int(edge.get("size") or 0)
            if not name or size <= 0:
                continue
            if node.get("color"):
                lang_colors[name] = node["color"]
            lang_bytes_all[name] = lang_bytes_all.get(name, 0) + size
            if not repo.get("isFork"):
                lang_bytes_owned[name] = lang_bytes_owned.get(name, 0) + size

    chosen_bytes = lang_bytes_owned or lang_bytes_all
    languages_breakdown = build_language_breakdown(chosen_bytes, lang_colors)
    top_language = max(lang_repo_counts, key=lang_repo_counts.get, default="N/A")

    contrib_col = user["contributionsCollection"]
    calendar = contrib_col["contributionCalendar"]
    total_contributions = int(calendar["totalContributions"])
    commits_yr = int(contrib_col.get("totalCommitContributions", 0)) + int(
        contrib_col.get("restrictedContributionsCount", 0)
    )
    reviews_yr = int(contrib_col.get("totalPullRequestReviewContributions", 0))
    prs_total = int(user["pullRequests"]["totalCount"])
    issues_total = int(user["issues"]["totalCount"])
    contributed_to = int(user["repositoriesContributedTo"]["totalCount"])
    followers = int(user["followers"]["totalCount"])
    following = int(user["following"]["totalCount"])

    raw_weeks = calendar.get("weeks") or []
    weeks_52 = raw_weeks[-52:]
    all_days = [d for w in raw_weeks for d in w.get("contributionDays", [])]
    current_streak, longest_streak = compute_streaks(all_days)

    grade, top_pct, ring_fill = calculate_rank(
        commits=max(commits_yr, total_contributions),
        prs=prs_total,
        issues=issues_total,
        reviews=reviews_yr,
        stars=stars,
        followers=followers,
    )

    stats = {
        "username": user["login"],
        "name": user["name"] or user["login"],
        "bio": user["bio"] or "",
        "company": user["company"] or "",
        "location": user["location"] or "",
        "website": user["websiteUrl"] or "",
        "avatar": user["avatarUrl"],
        "repos": user["repositories"]["totalCount"],
        "followers": followers,
        "following": following,
        "stars": stars,
        "forks": forks,
        "contributions": total_contributions,
        "uptime": fmt_uptime(user["createdAt"]),
        "top_language": top_language,
    }

    telemetry = {
        "grade": grade,
        "top_pct": top_pct,
        "ring_fill": ring_fill,
        "commits_yr": commits_yr or total_contributions,
        "prs": prs_total,
        "issues": issues_total,
        "contributed_to": contributed_to,
        "contributions": total_contributions,
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "weeks": weeks_52,
        "languages": languages_breakdown,
    }
    return stats, repo_map, telemetry


def _fetch_rest(
    username: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "github-neofetch"}
    user = requests.get(f"https://api.github.com/users/{username}", headers=headers, timeout=15)
    user.raise_for_status()
    user_data = user.json()

    repos_resp = requests.get(
        f"https://api.github.com/users/{username}/repos?per_page=100&type=owner&sort=updated",
        headers=headers,
        timeout=15,
    )
    repos_resp.raise_for_status()
    repos = repos_resp.json()

    stars = sum(r.get("stargazers_count", 0) for r in repos)
    forks = sum(r.get("forks_count", 0) for r in repos)

    languages: dict[str, int] = {}
    repo_map: dict[str, dict[str, Any]] = {}
    for repo in repos:
        lang_name = repo.get("language")
        if lang_name:
            languages[lang_name] = languages.get(lang_name, 0) + 1
        repo_map[repo["name"]] = {
            "stars": repo.get("stargazers_count", 0),
            "forks": repo.get("forks_count", 0),
            "language": lang_name or "Code",
            "description": repo.get("description") or "",
        }

    top_language = max(languages, key=languages.get, default="N/A")
    followers = int(user_data.get("followers", 0))
    grade, top_pct, ring_fill = calculate_rank(
        commits=0, prs=0, issues=0, reviews=0, stars=stars, followers=followers
    )

    stats = {
        "username": user_data.get("login", username),
        "name": user_data.get("name") or user_data.get("login", username),
        "bio": user_data.get("bio") or "",
        "company": user_data.get("company") or "",
        "location": user_data.get("location") or "",
        "website": user_data.get("blog") or "",
        "avatar": user_data.get("avatar_url") or "",
        "repos": user_data.get("public_repos", len(repos)),
        "followers": followers,
        "following": user_data.get("following", 0),
        "stars": stars,
        "forks": forks,
        "contributions": 0,
        "uptime": fmt_uptime(user_data["created_at"]),
        "top_language": top_language,
    }
    telemetry = {
        "grade": grade,
        "top_pct": top_pct,
        "ring_fill": ring_fill,
        "commits_yr": 0,
        "prs": 0,
        "issues": 0,
        "contributed_to": 0,
        "contributions": 0,
        "current_streak": 0,
        "longest_streak": 0,
        "weeks": [],
        "languages": build_language_breakdown(languages, {}),
    }
    return stats, repo_map, telemetry


def fetch_github_data(
    username: str, token: str | None
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]]:
    if token:
        return _fetch_graphql(username, token)
    return _fetch_rest(username)


def apply_placeholders(text: str, stats: dict[str, Any]) -> str:
    for k, v in stats.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


def build_rows(profile_rows: list[dict[str, Any]], stats: dict[str, Any]) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for i, item in enumerate(profile_rows):
        if not isinstance(item, dict):
            raise ValueError(f"profile.yml rows[{i}] must be a mapping — got: {item!r}")
        if "blank" in item:
            rows.append(("blank",))
        elif "section" in item:
            rows.append(("section", apply_placeholders(item["section"], stats)))
        elif "key" in item and "value" in item:
            key = apply_placeholders(item["key"], stats)
            value = apply_placeholders(item["value"], stats)
            rows.append(("kv", key, value))
        else:
            raise ValueError(f"profile.yml rows[{i}] missing key/value/section/blank: {item!r}")
    return rows


# --------------------- Neofetch SVG rendering ---------------------


def _render_grade_ring(
    cx: float,
    cy: float,
    r: float,
    grade: str,
    sublabel: str,
    ring_fill: float,
    fg: str,
    muted: str,
    track: str,
    accent: str,
) -> list[str]:
    circ = 2.0 * math.pi * r
    dash = circ * ring_fill
    rest = circ - dash
    return [
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="none" stroke="{track}" stroke-width="5"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="none" stroke="{accent}" stroke-width="5" '
        f'stroke-dasharray="{dash:.1f} {rest:.1f}" stroke-linecap="round" '
        f'transform="rotate(-90 {cx:.1f} {cy:.1f})"/>',
        f'<text x="{cx:.1f}" y="{cy + 6:.1f}" text-anchor="middle" fill="{fg}" '
        f'font-size="20px" font-weight="700">{esc(grade)}</text>',
        f'<text x="{cx:.1f}" y="{cy + r + 16:.1f}" text-anchor="middle" fill="{muted}" '
        f'font-size="10.5px">{esc(sublabel)}</text>',
    ]


def _render_heatmap_section(
    weeks: list[dict[str, Any]],
    hm_x: float,
    hm_y: float,
    cell: float,
    gap: float,
    ramp: list[str],
    muted: str,
) -> list[str]:
    out: list[str] = []
    step = cell + gap

    # Dynamic month labels based on actual calendar week start dates
    if weeks:
        last_month = ""
        last_label_col = -10
        for col_idx, week in enumerate(weeks):
            days = week.get("contributionDays") or []
            if not days:
                continue
            dt = datetime.fromisoformat(days[0]["date"])
            mon = dt.strftime("%b")
            if mon != last_month and (col_idx - last_label_col) >= 3:
                mx = hm_x + col_idx * step
                out.append(
                    f'<text x="{mx:.1f}" y="{hm_y - 8:.1f}" fill="{muted}" '
                    f'font-size="10.5px">{mon}</text>'
                )
                last_month = mon
                last_label_col = col_idx

        for col_idx, week in enumerate(weeks):
            days = week.get("contributionDays") or []
            for day_idx, day in enumerate(days[:7]):
                lvl = LEVEL_MAP.get(day.get("contributionLevel", "NONE"), 0)
                color = ramp[min(lvl, len(ramp) - 1)]
                cx = hm_x + col_idx * step + cell / 2.0
                cy = hm_y + day_idx * step + cell / 2.0
                r = cell * 0.34 if lvl == 0 else cell * 0.45
                out.append(
                    f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{color}"/>'
                )
    else:
        # Empty 52x7 dot grid placeholder when running without token
        for col_idx in range(52):
            for day_idx in range(7):
                cx = hm_x + col_idx * step + cell / 2.0
                cy = hm_y + day_idx * step + cell / 2.0
                out.append(
                    f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{cell * 0.34:.1f}" fill="{ramp[0]}"/>'
                )
    return out


def _render_heatmap_legend(
    x_right: float,
    y: float,
    cell: float,
    gap: float,
    ramp: list[str],
    muted: str,
) -> list[str]:
    total_dots_w = 5 * cell + 4 * gap
    start_x = x_right - 32 - total_dots_w - 6
    out = [
        f'<text x="{start_x - 6:.1f}" y="{y + cell - 1:.1f}" text-anchor="end" '
        f'fill="{muted}" font-size="10px">Less</text>'
    ]
    for i in range(5):
        cx = start_x + i * (cell + gap) + cell / 2.0
        cy = y + cell / 2.0
        r = cell * 0.34 if i == 0 else cell * 0.45
        out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{ramp[i]}"/>')
    out.append(
        f'<text x="{x_right:.1f}" y="{y + cell - 1:.1f}" text-anchor="end" '
        f'fill="{muted}" font-size="10px">More</text>'
    )
    return out


def _render_languages_strip(
    languages: list[dict[str, Any]],
    x: float,
    bar_top: float,
    total_w: float,
    fg: str,
    muted: str,
    border: str,
) -> list[str]:
    bar_w = total_w - 2 * x
    bar_y = bar_top + 14.0
    bar_h = 6.5
    gap = 3.0
    n = max(1, len(languages))
    avail_w = bar_w - gap * (n - 1)

    out = [
        f'<line x1="20" y1="{bar_top - 12:.1f}" x2="{total_w - 20:.1f}" y2="{bar_top - 12:.1f}" '
        f'stroke="{border}" stroke-width="1" stroke-dasharray="2 4"/>',
        f'<text x="{x:.1f}" y="{bar_top + 4:.1f}" fill="{muted}" '
        f'font-size="10.5px" font-weight="600">TOP LANGUAGES</text>',
    ]

    # Allocate widths cleanly while keeping minimum visual visibility
    raw_widths = [max(8.0, avail_w * (lang["pct"] / 100.0)) for lang in languages]
    scale = avail_w / sum(raw_widths) if raw_widths else 1.0
    cur_x = x
    for lang, rw in zip(languages, raw_widths):
        seg_w = rw * scale
        out.append(
            f'<rect x="{cur_x:.1f}" y="{bar_y:.1f}" width="{seg_w:.1f}" height="{bar_h:.1f}" '
            f'rx="{bar_h / 2.0:.2f}" fill="{lang["color"]}"/>'
        )
        cur_x += seg_w + gap

    spacing = bar_w / n
    for idx, lang in enumerate(languages):
        lx = x + idx * spacing
        out.append(
            f'<circle cx="{lx + 4:.1f}" cy="{bar_y + bar_h + 16:.1f}" r="3.5" fill="{lang["color"]}"/>'
        )
        out.append(
            f'<text x="{lx + 13:.1f}" y="{bar_y + bar_h + 20:.1f}" fill="{fg}" font-size="11.5px">'
            f'{esc(lang["name"])} <tspan fill="{muted}">{lang["pct"]:.1f}%</tspan></text>'
        )

    return out


def render_neofetch(
    ascii_lines: list[str],
    header: str,
    rows: list[tuple[str, ...]],
    telemetry: dict[str, Any],
    theme: dict[str, Any],
) -> tuple[str, int, int]:
    font_size = theme["font_size"]
    line_h = theme["line_height"]
    char_w = font_size * 0.6
    ascii_gap = theme["ascii_gap"]

    bg = theme["background"]
    border = theme.get("border", "#30363d")
    fg = theme["foreground"]
    muted = theme.get("muted", theme["dots"])
    key_c = theme["key"]
    val_c = theme["value"]
    dot_c = theme["dots"]
    ring_track = theme.get("ring_track", "#21262d")
    ramp: list[str] = theme.get("heatmap", DEFAULT_HEATMAP_DARK)
    accent = ramp[-1]

    ascii_cols = max((len(line) for line in ascii_lines), default=0)
    ascii_w = ASCII_X + int(ascii_cols * char_w)
    panel_x = ascii_w + ascii_gap
    panel_chars = PANEL_MIN_CHARS
    panel_w_px = int(panel_chars * char_w) + PAD_RIGHT
    total_w = max(MIN_W, panel_x + panel_w_px)

    body_top = TITLEBAR_H + PAD_TOP
    panel_svg: list[str] = []
    row = 1
    for item in rows:
        kind = item[0]
        yy = body_top + row * line_h
        if kind == "blank":
            row += 1
            continue
        if kind == "kv":
            key, dots, value = dotted_kv(item[1], item[2])
            panel_svg.append(
                f'<text x="{panel_x}" y="{yy}" fill="{fg}">. '
                f'<tspan fill="{key_c}">{esc(key)}</tspan>:'
                f'<tspan fill="{dot_c}"> {esc(dots)} </tspan>'
                f'<tspan fill="{val_c}">{esc(value)}</tspan></text>'
            )
        elif kind == "section":
            title = "- " + item[1]
            rule = rule_after(title, panel_chars)
            panel_svg.append(
                f'<text x="{panel_x}" y="{yy}" fill="{fg}" font-weight="bold">{esc(title)}'
                f'<tspan font-weight="normal" fill="{dot_c}"> {esc(rule)}</tspan></text>'
            )
        row += 1

    header_rule = rule_after(header, panel_chars)
    header_svg = (
        f'<text x="{panel_x}" y="{body_top}" fill="{fg}" font-weight="bold">{esc(header)}'
        f'<tspan font-weight="normal" fill="{dot_c}"> {esc(header_rule)}</tspan></text>'
    )

    # Top pane height & vertically centered ASCII art
    ascii_h = len(ascii_lines) * line_h
    div_y = max(body_top + row * line_h + 14, TITLEBAR_H + ascii_h + 48)
    ascii_y0 = TITLEBAR_H + max(24, (div_y - TITLEBAR_H - ascii_h) // 2 + 12)

    # Footer: GitHub Rank Ring + Vercel stats (left) | 52-week Dot-Matrix Heatmap (right)
    foot_y = div_y + 26
    hm_cell = 9.0
    hm_gap = 2.5
    num_weeks = max(len(telemetry.get("weeks") or []), 52)
    hm_w = num_weeks * (hm_cell + hm_gap) - hm_gap
    hm_x = total_w - 24 - hm_w
    hm_y = foot_y + 26
    hm_bottom = hm_y + 7 * (hm_cell + hm_gap) - hm_gap

    # Bottom Strip: Top Languages bar
    bar_top = hm_bottom + 42
    total_h = max(MIN_H, int(bar_top + 58))

    # Streak label (prefer active streak; fall back to longest streak if 0 today)
    cur_streak = int(telemetry.get("current_streak", 0))
    best_streak = int(telemetry.get("longest_streak", 0))
    if cur_streak > 0:
        streak_prefix, streak_val = "Streak: ", f"{cur_streak}d"
    else:
        streak_prefix, streak_val = "Best streak: ", f"{best_streak}d"

    footer_svg: list[str] = [
        f'<line x1="20" y1="{div_y}" x2="{total_w - 20}" y2="{div_y}" '
        f'stroke="{border}" stroke-width="1"/>',
        f'<text x="26" y="{foot_y}" fill="{muted}" font-size="11px" font-weight="600">GITHUB RANK</text>',
        *_render_grade_ring(
            cx=68.0,
            cy=float(foot_y + 58),
            r=34.0,
            grade=str(telemetry["grade"]),
            sublabel=f'Top {telemetry["top_pct"]}%',
            ring_fill=float(telemetry["ring_fill"]),
            fg=fg,
            muted=muted,
            track=ring_track,
            accent=accent,
        ),
        '<g font-size="12.5px">',
        f'<text x="128" y="{foot_y + 32}" fill="{muted}">Commits (yr)</text>',
        f'<text x="284" y="{foot_y + 32}" text-anchor="end" fill="{val_c}" font-weight="600">{esc(telemetry["commits_yr"])}</text>',
        f'<text x="128" y="{foot_y + 54}" fill="{muted}">Pull Requests</text>',
        f'<text x="284" y="{foot_y + 54}" text-anchor="end" fill="{val_c}" font-weight="600">{esc(telemetry["prs"])}</text>',
        f'<text x="128" y="{foot_y + 76}" fill="{muted}">Issues Opened</text>',
        f'<text x="284" y="{foot_y + 76}" text-anchor="end" fill="{val_c}" font-weight="600">{esc(telemetry["issues"])}</text>',
        f'<text x="128" y="{foot_y + 98}" fill="{muted}">Contributed to</text>',
        f'<text x="284" y="{foot_y + 98}" text-anchor="end" fill="{val_c}" font-weight="600">{esc(telemetry["contributed_to"])}</text>',
        "</g>",
        f'<line x1="302" y1="{foot_y - 6}" x2="302" y2="{hm_bottom + 16:.1f}" '
        f'stroke="{border}" stroke-width="1" stroke-dasharray="2 3"/>',
        f'<text x="{hm_x:.1f}" y="{foot_y}" fill="{fg}" font-size="11.5px" font-weight="600">'
        f'{esc(telemetry["contributions"])} contributions '
        f'<tspan fill="{muted}" font-weight="400">in the last year</tspan></text>',
        f'<text x="{total_w - 24}" y="{foot_y}" text-anchor="end" fill="{muted}" font-size="11px">'
        f'{esc(streak_prefix)}<tspan fill="{key_c}" font-weight="600">{esc(streak_val)}</tspan></text>',
        *_render_heatmap_section(
            weeks=telemetry.get("weeks") or [],
            hm_x=hm_x,
            hm_y=hm_y,
            cell=hm_cell,
            gap=hm_gap,
            ramp=ramp,
            muted=muted,
        ),
        *_render_heatmap_legend(
            x_right=float(total_w - 24),
            y=hm_bottom + 8.0,
            cell=8.5,
            gap=3.0,
            ramp=ramp,
            muted=muted,
        ),
        f'<text x="{hm_x:.1f}" y="{hm_bottom + 16:.1f}" fill="{muted}" font-size="10.5px">Mon · Wed · Fri</text>',
        *_render_languages_strip(
            languages=telemetry.get("languages") or [],
            x=26.0,
            bar_top=bar_top,
            total_w=float(total_w),
            fg=fg,
            muted=muted,
            border=border,
        ),
    ]

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {total_w} {total_h}" width="{total_w}" height="{total_h}" '
        f'font-family="ConsolasFallback, Consolas, ui-monospace, SFMono-Regular, Menlo, monospace" '
        f'font-size="{font_size}px">',
        "<style>",
        "@font-face { src: local('Consolas'), local('Consolas Bold'); "
        "font-family: 'ConsolasFallback'; font-display: swap; "
        "-webkit-size-adjust: 109%; size-adjust: 109%; }",
        "text, tspan { white-space: pre; }",
        "</style>",
        f'<rect x="0.5" y="0.5" width="{total_w - 1}" height="{total_h - 1}" '
        f'fill="{bg}" stroke="{border}" stroke-width="1" rx="14"/>',
        # Minimal terminal titlebar
        f'<line x1="1" y1="{TITLEBAR_H}" x2="{total_w - 1}" y2="{TITLEBAR_H}" '
        f'stroke="{border}" stroke-width="1"/>',
        f'<circle cx="22" cy="{TITLEBAR_H // 2}" r="5.5" fill="#ff5f56"/>',
        f'<circle cx="40" cy="{TITLEBAR_H // 2}" r="5.5" fill="#ffbd2e"/>',
        f'<circle cx="58" cy="{TITLEBAR_H // 2}" r="5.5" fill="#27c93f"/>',
        f'<text x="{total_w // 2}" y="{TITLEBAR_H // 2 + 4}" text-anchor="middle" '
        f'fill="{muted}" font-size="12px">{esc(header)} — neofetch</text>',
        # ASCII art
        f'<text x="{ASCII_X}" y="{ascii_y0}" fill="{fg}">',
    ]
    for i, line in enumerate(ascii_lines):
        yy = ascii_y0 + i * line_h
        out.append(f'<tspan x="{ASCII_X}" y="{yy}">{esc(line)}</tspan>')
    out.append("</text>")
    out.append(header_svg)
    out.extend(panel_svg)
    out.extend(footer_svg)
    out.append("</svg>")
    return "\n".join(out), total_w, int(total_h)


# --------------------- Project Card SVG rendering ---------------------


def render_project_card(
    project: dict[str, Any],
    repo_meta: dict[str, Any],
    theme: dict[str, Any],
) -> str:
    w, h = 420, 148
    bg = theme["background"]
    border = theme.get("border", "#30363d")
    fg = theme["foreground"]
    muted = theme.get("muted", theme["dots"])
    key_c = theme["key"]
    val_c = theme["value"]
    pill_bg = theme.get("pill_bg", "#21262d")

    repo_name = project["repo"]
    tagline = project.get("tagline") or repo_meta.get("description") or ""
    tags: list[str] = project.get("tags", [])
    stars = repo_meta.get("stars", 0)
    lang = repo_meta.get("language", "Code")
    lang_dot = LANG_COLORS.get(lang, key_c)

    wrapped = textwrap.wrap(tagline, width=48)[:2]

    pills_svg: list[str] = []
    px = 18
    py = 110
    for tag in tags[:4]:
        pill_w = max(44, len(tag) * 7 + 16)
        if px + pill_w > w - 18:
            break
        pills_svg.append(
            f'<rect x="{px}" y="{py}" width="{pill_w}" height="22" rx="6" '
            f'fill="{pill_bg}" stroke="{border}" stroke-width="0.8"/>'
            f'<text x="{px + pill_w / 2:.1f}" y="{py + 14.5}" text-anchor="middle" '
            f'fill="{val_c}" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
            f'font-size="11px">{esc(tag)}</text>'
        )
        px += pill_w + 7

    star_text = f"\u2605 {stars}" if stars else lang
    meta_x = w - 18

    lines_svg = []
    for idx, line in enumerate(wrapped):
        lines_svg.append(
            f'<text x="18" y="{68 + idx * 19}" fill="{fg}" '
            f'font-family="Inter, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif" '
            f'font-size="13px">{esc(line)}</text>'
        )

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
        f'<rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="12" '
        f'fill="{bg}" stroke="{border}" stroke-width="1"/>',
        f'<line x1="1" y1="38" x2="{w - 1}" y2="38" stroke="{border}" stroke-width="1"/>',
        f'<text x="18" y="24" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
        f'font-size="13.5px" font-weight="700" fill="{key_c}">'
        f'<tspan fill="{muted}" font-weight="400">~/</tspan>{esc(repo_name)}</text>',
        f'<circle cx="{meta_x - (len(star_text) * 7 + 12)}" cy="20" r="4" fill="{lang_dot}"/>',
        f'<text x="{meta_x}" y="24" text-anchor="end" '
        f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
        f'font-size="12px" fill="{muted}">{esc(star_text)}</text>',
        *lines_svg,
        *pills_svg,
        "</svg>",
    ]
    return "\n".join(out)


def main() -> None:
    username = PROFILE["github"]["username"]

    try:
        stats, repo_map, telemetry = fetch_github_data(username, GITHUB_TOKEN)
    except (requests.HTTPError, RuntimeError) as e:
        print(f"GitHub API error: {e}", file=sys.stderr)
        sys.exit(1)

    header = apply_placeholders(PROFILE["header"], stats)
    rows = build_rows(PROFILE["rows"], stats)

    ascii_lines = ASCII_ART_PATH.read_text(encoding="utf-8").splitlines()
    while ascii_lines and ascii_lines[-1].strip() == "":
        ascii_lines.pop()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CARDS_DIR.mkdir(parents=True, exist_ok=True)

    for variant, theme in (("dark", THEME_DARK), ("light", THEME_LIGHT)):
        svg, w, h = render_neofetch(ascii_lines, header, rows, telemetry, theme)
        target = OUTPUT_DIR / f"neofetch-{variant}.svg"
        target.write_text(svg, encoding="utf-8")
        print(f"Wrote {target} ({w}x{h}px)")
        if variant == "dark":
            (OUTPUT_DIR / "neofetch.svg").write_text(svg, encoding="utf-8")

    for project in PROFILE.get("projects", []):
        repo_name = project["repo"]
        meta = repo_map.get(
            repo_name, {"stars": 0, "forks": 0, "language": "Code", "description": ""}
        )
        for variant, theme in (("dark", THEME_DARK), ("light", THEME_LIGHT)):
            card_svg = render_project_card(project, meta, theme)
            card_path = CARDS_DIR / f"{repo_name}-{variant}.svg"
            card_path.write_text(card_svg, encoding="utf-8")
            print(f"Wrote {card_path}")


if __name__ == "__main__":
    main()
