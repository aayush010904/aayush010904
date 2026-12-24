#!/usr/bin/env python3
"""
github-neofetch — render theme-adaptive neofetch SVG panels and clickable
project cards populated with live GitHub stats.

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

LANG_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "Jupyter Notebook": "#DA5B0B",
    "JavaScript": "#F1E05A",
    "TypeScript": "#3178C6",
    "C++": "#F34B7D",
    "Rust": "#DEA584",
    "Go": "#00ADD8",
    "HTML": "#E34C26",
    "CSS": "#563D7C",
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
    repositories(
      ownerAffiliations: OWNER
      first: 100
      privacy: PUBLIC
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      totalCount
      nodes {
        name
        description
        stargazerCount
        forkCount
        primaryLanguage { name }
      }
    }
    contributionsCollection {
      contributionCalendar { totalContributions }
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


# --------------------- GitHub data ---------------------


def _fetch_graphql(username: str, token: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    response = requests.post(
        "https://api.github.com/graphql",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": GRAPHQL_QUERY, "variables": {"login": username}},
        timeout=15,
    )
    response.raise_for_status()
    user = response.json()["data"]["user"]
    repos = user["repositories"]["nodes"]

    stars = sum(r["stargazerCount"] for r in repos)
    forks = sum(r["forkCount"] for r in repos)

    languages: dict[str, int] = {}
    repo_map: dict[str, dict[str, Any]] = {}
    for repo in repos:
        lang_obj = repo.get("primaryLanguage")
        lang_name = lang_obj["name"] if lang_obj else None
        if lang_name:
            languages[lang_name] = languages.get(lang_name, 0) + 1
        repo_map[repo["name"]] = {
            "stars": repo["stargazerCount"],
            "forks": repo["forkCount"],
            "language": lang_name or "Code",
            "description": repo.get("description") or "",
        }

    top_language = max(languages, key=languages.get, default="N/A")
    stats = {
        "username": user["login"],
        "name": user["name"] or user["login"],
        "bio": user["bio"] or "",
        "company": user["company"] or "",
        "location": user["location"] or "",
        "website": user["websiteUrl"] or "",
        "avatar": user["avatarUrl"],
        "repos": user["repositories"]["totalCount"],
        "followers": user["followers"]["totalCount"],
        "following": user["following"]["totalCount"],
        "stars": stars,
        "forks": forks,
        "contributions": (
            user["contributionsCollection"]["contributionCalendar"]["totalContributions"]
        ),
        "uptime": fmt_uptime(user["createdAt"]),
        "top_language": top_language,
    }
    return stats, repo_map


def _fetch_rest(username: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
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
    stats = {
        "username": user_data.get("login", username),
        "name": user_data.get("name") or user_data.get("login", username),
        "bio": user_data.get("bio") or "",
        "company": user_data.get("company") or "",
        "location": user_data.get("location") or "",
        "website": user_data.get("blog") or "",
        "avatar": user_data.get("avatar_url") or "",
        "repos": user_data.get("public_repos", len(repos)),
        "followers": user_data.get("followers", 0),
        "following": user_data.get("following", 0),
        "stars": stars,
        "forks": forks,
        "contributions": "Live via Actions",
        "uptime": fmt_uptime(user_data["created_at"]),
        "top_language": top_language,
    }
    return stats, repo_map


def fetch_github_data(
    username: str, token: str | None
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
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


def render_neofetch(
    ascii_lines: list[str],
    header: str,
    rows: list[tuple[str, ...]],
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

    content_h = body_top + row * line_h + 22
    ascii_h = len(ascii_lines) * line_h
    total_h = max(MIN_H, content_h, body_top + ascii_h + 22)
    ascii_y0 = TITLEBAR_H + max(24, (total_h - TITLEBAR_H - ascii_h) // 2 + 12)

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

    # Build pill badges along the bottom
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
        # Header divider
        f'<line x1="1" y1="38" x2="{w - 1}" y2="38" stroke="{border}" stroke-width="1"/>',
        # Repo title (terminal path style)
        f'<text x="18" y="24" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
        f'font-size="13.5px" font-weight="700" fill="{key_c}">'
        f'<tspan fill="{muted}" font-weight="400">~/</tspan>{esc(repo_name)}</text>',
        # Right meta: language dot + language / stars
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
        stats, repo_map = fetch_github_data(username, GITHUB_TOKEN)
    except requests.HTTPError as e:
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
        svg, w, h = render_neofetch(ascii_lines, header, rows, theme)
        target = OUTPUT_DIR / f"neofetch-{variant}.svg"
        target.write_text(svg, encoding="utf-8")
        print(f"Wrote {target} ({w}x{h}px)")
        if variant == "dark":
            (OUTPUT_DIR / "neofetch.svg").write_text(svg, encoding="utf-8")

    for project in PROFILE.get("projects", []):
        repo_name = project["repo"]
        meta = repo_map.get(repo_name, {"stars": 0, "forks": 0, "language": "Code", "description": ""})
        for variant, theme in (("dark", THEME_DARK), ("light", THEME_LIGHT)):
            card_svg = render_project_card(project, meta, theme)
            card_path = CARDS_DIR / f"{repo_name}-{variant}.svg"
            card_path.write_text(card_svg, encoding="utf-8")
            print(f"Wrote {card_path}")


if __name__ == "__main__":
    main()
