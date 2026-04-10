#!/usr/bin/env python3
"""
update_feed.py — lapinecore profile feed generator

Run from repo root: python .lapine/update_feed.py

Requires: GITHUB_TOKEN environment variable

Repo topic tags:
  lapinecore-project  → new releases become posts
  lapinecore-feed     → new .md file additions become posts
"""

import base64
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import requests

# --- Config ---
GITHUB_USER    = "lapinecore"
FEED_SIZE      = 10
ARCHIVE_DIR    = Path("archive")
STATE_FILE     = Path(".lapine/state.json")
PROJECT_TOPIC  = "lapinecore-project"
FEED_TOPIC     = "lapinecore-feed"

# --- Auth ---
TOKEN = os.environ.get("GITHUB_TOKEN")
if not TOKEN:
    print("Error: GITHUB_TOKEN environment variable not set", file=sys.stderr)
    sys.exit(1)

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def gh_get(url, params=None):
    resp = requests.get(url, headers=HEADERS, params=params)
    resp.raise_for_status()
    return resp.json()


def fetch_repos_with_topic(topic):
    data = gh_get(
        "https://api.github.com/search/repositories",
        params={"q": f"topic:{topic}+user:{GITHUB_USER}", "per_page": 100},
    )
    return data.get("items", [])


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Archive file writing
# ---------------------------------------------------------------------------

def slugify(text):
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text[:50]


def write_archive_file(date_str, slug, frontmatter, body=""):
    """Write archive/YYYY-MM/DD-{slug}.md. Returns True if written, False if skipped."""
    dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    folder = ARCHIVE_DIR / dt.strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)

    base = f"{dt.strftime('%d')}-{slug}"
    target = folder / f"{base}.md"

    # Deduplicate by URL: if a file with matching url already exists, skip.
    post_url = frontmatter.get("url", "")
    if post_url:
        for existing in folder.glob(f"{dt.strftime('%d')}-*.md"):
            if f"url: {post_url}" in existing.read_text():
                return False

    # Handle filename collisions (same day, different posts)
    counter = 2
    while target.exists():
        target = folder / f"{base}-{counter}.md"
        counter += 1

    fm_lines = ["---"]
    for key, val in frontmatter.items():
        fm_lines.append(f"{key}: {val}")
    fm_lines.append("---")

    content = "\n".join(fm_lines) + "\n"
    if body:
        content += "\n" + body.strip() + "\n"

    target.write_text(content)
    print(f"  + {target}")
    return True


# ---------------------------------------------------------------------------
# Project repos: releases
# ---------------------------------------------------------------------------

def process_project_repo(repo, state):
    full_name = repo["full_name"]
    repo_state = state.get(full_name, {})
    last_id = repo_state.get("last_release_id", 0)

    print(f"\n[project] {full_name}")

    releases = gh_get(
        f"https://api.github.com/repos/{full_name}/releases",
        params={"per_page": 100},
    )

    # Collect only new, non-draft releases; stop at cursor
    new_releases = []
    for release in releases:
        if release["id"] <= last_id:
            break
        if not release.get("draft", False):
            new_releases.append(release)

    if not new_releases:
        print("  (no new releases)")
        repo_state["type"] = "project"
        return repo_state

    # Process oldest-first so cursor advances monotonically
    for release in reversed(new_releases):
        date_str  = release["published_at"] or release["created_at"]
        tag       = release["tag_name"]
        title     = release["name"] or tag
        url       = release["html_url"]

        body_text = (release.get("body") or "").strip()
        first_line = body_text.split("\n")[0].strip() if body_text else ""
        summary = re.sub(r"^#+\s*", "", first_line) or tag

        write_archive_file(date_str, f"{slugify(repo['name'])}-{slugify(tag)}", {
            "title":    title,
            "date":     date_str[:10],
            "repo":     full_name,
            "repo_url": repo["html_url"],
            "type":     "release",
            "url":      url,
            "summary":  summary,
        })

        repo_state["last_release_id"] = release["id"]

    repo_state["type"] = "project"
    return repo_state


# ---------------------------------------------------------------------------
# Feed repos: new .md file additions
# ---------------------------------------------------------------------------

def extract_title_and_summary(raw):
    """Return (title, summary) from raw markdown content."""
    lines = [l.strip() for l in raw.split("\n") if l.strip()]
    title, summary = "", ""

    for line in lines:
        if line.startswith("#"):
            title = re.sub(r"^#+\s*", "", line)
            break
        else:
            title = line[:80]
            break

    for line in lines:
        if not line.startswith("#") and line != title:
            summary = line[:200]
            break

    return title, summary


def process_feed_repo(repo, state):
    full_name = repo["full_name"]
    repo_state = state.get(full_name, {})
    last_commit_at = repo_state.get("last_commit_at")

    print(f"\n[feed] {full_name}")

    params = {"per_page": 100}
    if last_commit_at:
        params["since"] = last_commit_at

    commits = gh_get(
        f"https://api.github.com/repos/{full_name}/commits",
        params=params,
    )

    if not commits:
        print("  (no new commits)")
        repo_state["type"] = "feed"
        return repo_state

    # Capture newest commit date before reversing
    newest_date = commits[0]["commit"]["committer"]["date"]

    for commit in reversed(commits):
        sha         = commit["sha"]
        commit_date = commit["commit"]["committer"]["date"]

        detail = gh_get(f"https://api.github.com/repos/{full_name}/commits/{sha}")

        for f in detail.get("files", []):
            if f["status"] != "added":
                continue
            if not f["filename"].startswith("warren/") or not f["filename"].endswith(".md"):
                continue

            filepath = f["filename"]
            slug = slugify(Path(filepath).stem)

            # Fetch file content at this commit
            try:
                file_data = gh_get(
                    f"https://api.github.com/repos/{full_name}/contents/{filepath}",
                    params={"ref": sha},
                )
                raw = base64.b64decode(file_data["content"]).decode("utf-8", errors="replace")
            except requests.HTTPError:
                raw = ""

            title, summary = extract_title_and_summary(raw)
            if not title:
                title = Path(filepath).stem

            file_url = (
                f"https://github.com/{full_name}/blob/"
                f"{repo['default_branch']}/{filepath}"
            )

            write_archive_file(commit_date, slug, {
                "title":    title,
                "date":     commit_date[:10],
                "repo":     full_name,
                "repo_url": repo["html_url"],
                "type":     "writing",
                "url":      file_url,
                "summary":  summary,
            })

    repo_state["last_commit_at"] = newest_date
    repo_state["type"] = "feed"
    return repo_state


# ---------------------------------------------------------------------------
# README generation
# ---------------------------------------------------------------------------

def read_archive_posts():
    """Parse all archive/YYYY-MM/*.md files, sorted newest-first."""
    posts = []
    if not ARCHIVE_DIR.exists():
        return posts

    for md_file in ARCHIVE_DIR.glob("*/*.md"):
        text = md_file.read_text()
        if not text.startswith("---"):
            continue
        try:
            end = text.index("---", 3)
        except ValueError:
            continue

        fm = {}
        for line in text[3:end].strip().split("\n"):
            if ": " in line:
                key, _, val = line.partition(": ")
                fm[key.strip()] = val.strip()

        fm["_body"] = text[end + 3:].strip()
        posts.append(fm)

    posts.sort(key=lambda p: p.get("date", ""), reverse=True)
    return posts


def format_date(date_str):
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return f"{dt.strftime('%B')} {dt.day}, {dt.year}"
    except ValueError:
        return date_str


def generate_readme(posts):
    lines = ["# lapinecore", "", "---", ""]

    for post in posts[:FEED_SIZE]:
        title    = post.get("title", "untitled")
        url      = post.get("url", "")
        date     = format_date(post.get("date", ""))
        repo     = post.get("repo", "")
        repo_url = post.get("repo_url", "")
        summary  = post.get("summary", "")
        body     = post.get("_body", "")

        lines.append(f"### [{title}]({url})" if url else f"### {title}")

        meta = f"*{date}"
        if repo and repo_url:
            meta += f" · [{repo}]({repo_url})"
        meta += "*"
        lines.append(meta)
        lines.append("")

        if body:
            lines.append(body)
        elif summary:
            lines.append(summary)

        lines.append("")
        lines.append("---")
        lines.append("")

    lines.append("*[all posts →](archive/)*")
    lines.append("")

    Path("README.md").write_text("\n".join(lines))
    shown = min(len(posts), FEED_SIZE)
    print(f"\nREADME.md updated ({shown} of {len(posts)} posts shown).")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    state = load_state()

    print(f"Fetching repos tagged '{PROJECT_TOPIC}'...")
    for repo in fetch_repos_with_topic(PROJECT_TOPIC):
        state[repo["full_name"]] = process_project_repo(repo, state)

    print(f"\nFetching repos tagged '{FEED_TOPIC}'...")
    for repo in fetch_repos_with_topic(FEED_TOPIC):
        state[repo["full_name"]] = process_feed_repo(repo, state)

    save_state(state)
    print("\nState saved to .lapine/state.json")

    posts = read_archive_posts()
    generate_readme(posts)


if __name__ == "__main__":
    main()
