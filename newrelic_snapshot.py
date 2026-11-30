#!/usr/bin/env python3
"""
Fetch a New Relic dashboard page as a rendered PNG snapshot, scoped to a
time window, via the NerdGraph API. Used to embed the Kubernetes
infrastructure line graphs that already exist in New Relic directly into
the performance report, instead of rebuilding them locally from kubectl
metrics.

Requires NEW_RELIC_API_KEY to be set in the environment. Never pass the
key on the command line or write it to a file.
"""
import os
import sys
from typing import Dict, List, Optional

import requests

NERDGRAPH_URL = "https://api.newrelic.com/graphql"


class NewRelicSnapshotError(Exception):
    pass


def _graphql(api_key: str, query: str, variables: dict, timeout: int = 30) -> dict:
    response = requests.post(
        NERDGRAPH_URL,
        json={"query": query, "variables": variables},
        headers={"Api-Key": api_key, "Content-Type": "application/json"},
        timeout=timeout,
    )
    if response.status_code != 200:
        raise NewRelicSnapshotError(f"NerdGraph request failed: HTTP {response.status_code}")

    data = response.json()
    if data.get("errors"):
        raise NewRelicSnapshotError(f"NerdGraph errors: {data['errors']}")
    return data["data"]


def get_dashboard_pages(api_key: str, dashboard_guid: str) -> List[dict]:
    """Return [{guid, name}, ...] for each page on a dashboard entity.

    Snapshot export needs a page GUID, not the dashboard GUID itself.
    """
    query = """
    query($guid: EntityGuid!) {
      actor {
        entity(guid: $guid) {
          ... on DashboardEntity {
            pages { guid name }
          }
        }
      }
    }
    """
    data = _graphql(api_key, query, {"guid": dashboard_guid})
    entity = data["actor"]["entity"]
    if not entity or not entity.get("pages"):
        raise NewRelicSnapshotError(
            f"GUID {dashboard_guid} did not resolve to a dashboard with pages"
        )
    return entity["pages"]


def create_page_snapshot_url(
    api_key: str,
    page_guid: str,
    begin_ms: int,
    end_ms: int,
    fmt: str = "PNG",
) -> str:
    """Render one dashboard page as an image for the given time window.

    Returns a public, signed URL (valid for ~30 days) to the rendered image.
    """
    mutation = """
    mutation($guid: EntityGuid!, $params: DashboardSnapshotUrlInput) {
      dashboardCreateSnapshotUrl(guid: $guid, params: $params)
    }
    """
    variables = {
        "guid": page_guid,
        "params": {
            "format": fmt,
            "timeWindow": {"beginTime": begin_ms, "endTime": end_ms},
        },
    }
    data = _graphql(api_key, mutation, variables)
    url = data.get("dashboardCreateSnapshotUrl")
    if not url:
        raise NewRelicSnapshotError("New Relic did not return a snapshot URL")
    return url


def fetch_dashboard_snapshots(
    api_key: str,
    dashboard_guid: str,
    begin_ms: int,
    end_ms: int,
    page_name: Optional[str] = None,
) -> Dict[str, str]:
    """Return {page_name: image_url} for the dashboard's page(s).

    If page_name is given, only that page (case-insensitive substring
    match) is snapshotted; otherwise every page on the dashboard is.
    """
    pages = get_dashboard_pages(api_key, dashboard_guid)
    if page_name:
        matched = [p for p in pages if page_name.lower() in p["name"].lower()]
        pages = matched or pages

    return {
        page["name"]: create_page_snapshot_url(api_key, page["guid"], begin_ms, end_ms)
        for page in pages
    }


if __name__ == "__main__":
    if len(sys.argv) < 4:
        print(
            "Usage: python newrelic_snapshot.py <dashboard_guid> <begin_ms> <end_ms> [page_name]",
            file=sys.stderr,
        )
        sys.exit(2)

    api_key = os.environ.get("NEW_RELIC_API_KEY")
    if not api_key:
        print("NEW_RELIC_API_KEY is not set in the environment", file=sys.stderr)
        sys.exit(1)

    dashboard_guid, begin_ms, end_ms = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    page_name = sys.argv[4] if len(sys.argv) > 4 else None

    try:
        snapshots = fetch_dashboard_snapshots(api_key, dashboard_guid, begin_ms, end_ms, page_name)
    except NewRelicSnapshotError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)

    for name, url in snapshots.items():
        print(f"{name}: {url}")
