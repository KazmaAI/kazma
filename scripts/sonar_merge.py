"""Require the SonarCloud app's completed analysis on this pull request head."""
from __future__ import annotations

import json
import os
import time
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode


def checks():
    head = os.environ["HEAD_SHA"]
    repo = os.environ["GITHUB_REPOSITORY"]
    query = urlencode({"check_name": "SonarCloud Code Analysis", "per_page": 100, "filter": "latest"})
    conn = HTTPSConnection("api.github.com", timeout=10)
    try:
        conn.request("GET", f"/repos/{repo}/commits/{head}/check-runs?{query}", headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json", "User-Agent": "Kazma-CI",
        })
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("Check status unavailable")
        return json.load(response)["check_runs"]
    finally:
        conn.close()


def wait_for_check(event, head, number, read=checks, clock=time.monotonic, sleep=time.sleep):
    if event == "merge_group":
        print("The pull request was already checked. SonarCloud reports on queue commits only after merge.")
        return 0
    if event != "pull_request" or not head or not number:
        print("Missing pull request identity.")
        return 1
    page = f"https://sonarcloud.io/dashboard?id=KazmaAI_kazma&pullRequest={number}"
    deadline = clock() + 1200
    while clock() < deadline:
        try:
            runs = read()
        except (OSError, HTTPException, ValueError, KeyError):
            runs = []
        latest = max((item for item in runs if item.get("head_sha") == head
                      and item.get("name") == "SonarCloud Code Analysis"
                      and (item.get("app") or {}).get("slug") == "sonarqubecloud"),
                     key=lambda row: row["id"], default=None)
        remaining = deadline - clock()
        if remaining <= 0:
            break
        if latest and latest.get("status") == "completed":
            if latest.get("conclusion") == "success":
                print("SonarCloud passed for this head.")
                return 0
            print("SonarCloud did not pass.", page)
            return 1
        sleep(min(15, remaining))
    print("SonarCloud did not answer within 20 minutes.", page)
    return 1


if __name__ == "__main__":
    raise SystemExit(wait_for_check(os.environ["GITHUB_EVENT_NAME"], os.getenv("HEAD_SHA"), os.getenv("PR_NUMBER")))
