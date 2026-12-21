#!/usr/bin/env python3
"""Refresh data/profile.json from the GitHub GraphQL API.

Run by the scheduled workflow (and locally: GH_TOKEN=$(gh auth token) python scripts/fetch_data.py).
The card renderer only ever reads the JSON, so it works offline.

Note: the default Actions GITHUB_TOKEN only sees *public* contributions. To count
private ones too, add a PAT (read:user) as a repo secret named PROFILE_TOKEN and
enable "Private contributions" in your profile settings.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

LOGIN = "notprayasmitra"
# Featured repos, in display order (cards are rendered for whatever is in data/profile.json).
FEATURED = []  # repo names to show as cards; empty = no repo cards
OUT = Path(__file__).resolve().parent.parent / "data" / "profile.json"

QUERY = """
query($login: String!) {
  user(login: $login) {
    name
    contributionsCollection {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
%s
}
"""


def gql(query, variables, token):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "User-Agent": "profile-cards"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.load(r)
    if body.get("errors"):
        sys.exit(f"GraphQL error: {body['errors']}")
    return body["data"]


def main():
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("Set GH_TOKEN (e.g. GH_TOKEN=$(gh auth token))")
    # One aliased repository() lookup per featured repo.
    aliases = "\n".join(
        f'r{i}: repository(name: "{n}") {{ name description url stargazerCount forkCount pushedAt '
        f"primaryLanguage {{ name color }} }}"
        for i, n in enumerate(FEATURED)
    )
    repo_block = f"repos: repositoryOwner(login: $login) {{ ... on User {{ {aliases} }} }}" if FEATURED else ""
    data = gql(QUERY % repo_block, {"login": LOGIN}, token)
    cal = data["user"]["contributionsCollection"]["contributionCalendar"]
    days = [
        {"date": d["date"], "count": d["contributionCount"]}
        for w in cal["weeks"]
        for d in w["contributionDays"]
    ]
    repos = []
    for i in range(len(FEATURED)):
        r = (data.get("repos") or {}).get(f"r{i}")
        if not r:
            print(f"warning: repo {FEATURED[i]} not visible, skipped", file=sys.stderr)
            continue
        lang = r["primaryLanguage"] or {}
        repos.append({
            "name": r["name"], "description": r["description"], "url": r["url"],
            "stars": r["stargazerCount"], "forks": r["forkCount"], "pushed": r["pushedAt"],
            "language": lang.get("name"), "language_color": lang.get("color"),
        })
    out = {
        "login": LOGIN,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "total": cal["totalContributions"],
        "days": days,
        "repos": repos,
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    print(f"wrote {OUT}: {len(days)} days, {cal['totalContributions']} contributions, {len(repos)} repos")


if __name__ == "__main__":
    main()
