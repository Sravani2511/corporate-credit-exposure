"""Automated downloader/updater for real GLEIF Golden Copy L1/L2 and SBA FOIA datasets."""

from __future__ import annotations

import json
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

import requests

GLEIF_LATEST_API = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest"
SBA_DKAN_DATASET_API = (
    "https://data.sba.gov/api/1/metastore/schemas/dataset/items/SBA-OHA-2016-08-001"
)
SBA_DKAN_LIST_API = "https://data.sba.gov/api/1/metastore/schemas/dataset/items"

DEFAULT_HEADERS = {
    "User-Agent": "CreditExposureKG/0.1 (automated-open-data-sync)",
}


@dataclass
class SyncManifest:
    gleif_publish_date: str
    gleif_l1_csv: str
    gleif_l2_csv: str
    sba_files: list[str]
    sba_urls: list[str]


def fetch_latest_gleif_metadata(timeout_s: int = 20) -> dict:
    """Query GLEIF Golden Copy API for latest Level 1 (lei2) and Level 2 (rr) CSV URLs."""
    resp = requests.get(GLEIF_LATEST_API, headers=DEFAULT_HEADERS, timeout=timeout_s)
    resp.raise_for_status()
    data = resp.json()["data"]
    return {
        "publish_date": data["publish_date"],
        "l1_url": data["lei2"]["full_file"]["csv"]["url"],
        "l1_size": data["lei2"]["full_file"]["csv"].get("size_human_readable", ""),
        "l2_url": data["rr"]["full_file"]["csv"]["url"],
        "l2_size": data["rr"]["full_file"]["csv"].get("size_human_readable", ""),
    }


def fetch_latest_sba_metadata(
    include_7a: bool = True,
    include_504: bool = True,
    timeout_s: int = 25,
) -> list[dict[str, str]]:
    """Query data.sba.gov DKAN API for latest SBA 7(a) and 504 FOIA CSV download URLs."""
    dataset = None
    resp = requests.get(SBA_DKAN_DATASET_API, headers=DEFAULT_HEADERS, timeout=timeout_s)
    if resp.status_code == 200:
        dataset = resp.json()
    else:
        list_resp = requests.get(SBA_DKAN_LIST_API, headers=DEFAULT_HEADERS, timeout=timeout_s)
        list_resp.raise_for_status()
        for item in list_resp.json():
            if item.get("identifier") == "SBA-OHA-2016-08-001":
                dataset = item
                break

    if not dataset:
        raise RuntimeError("Could not locate SBA 7(a) & 504 FOIA dataset in data.sba.gov API.")

    selected: list[dict[str, str]] = []
    for dist in dataset.get("distribution", []):
        url = dist.get("downloadURL", "")
        title = dist.get("title", "")
        if not url.lower().endswith(".csv"):
            continue
        # Pick the most recent rolling cohorts (Present) to keep downloads practical & current
        u_lower = url.lower()
        if include_504 and "504" in u_lower and "present" in u_lower:
            selected.append({"title": title, "url": url})
        elif include_7a and "7a" in u_lower and "present" in u_lower:
            selected.append({"title": title, "url": url})

    # Fallback if naming changes: take the last CSV resource
    if not selected:
        csvs = [
            {"title": d.get("title", ""), "url": d.get("downloadURL", "")}
            for d in dataset.get("distribution", [])
            if d.get("downloadURL", "").lower().endswith(".csv")
        ]
        if csvs:
            selected.append(csvs[-1])

    return selected


def _download_file(
    url: str,
    dest_path: Path,
    timeout_s: int = 120,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    if progress_cb:
        progress_cb(f"Downloading {dest_path.name}...")

    with requests.get(url, headers=DEFAULT_HEADERS, stream=True, timeout=timeout_s) as r:
        r.raise_for_status()
        with tmp_path.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    tmp_path.replace(dest_path)
    return dest_path


def _extract_single_csv_from_zip(zip_path: Path, target_csv_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "r") as zf:
        csv_members = [m for m in zf.namelist() if m.lower().endswith(".csv")]
        if not csv_members:
            raise ValueError(f"No CSV file found inside {zip_path}")
        member = csv_members[0]
        target_csv_path.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(member) as src, target_csv_path.open("wb") as dst:
            while True:
                buf = src.read(1024 * 1024)
                if not buf:
                    break
                dst.write(buf)
    zip_path.unlink(missing_ok=True)
    return target_csv_path


def sync_real_datasets(
    target_dir: Path,
    include_7a: bool = True,
    include_504: bool = True,
    force: bool = False,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> SyncManifest:
    """Download/refresh latest GLEIF L1/L2 Golden Copy and SBA FOIA CSVs if newer upstream."""
    target_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = target_dir / "sync_manifest.json"

    gleif_meta = fetch_latest_gleif_metadata()
    sba_items = fetch_latest_sba_metadata(include_7a=include_7a, include_504=include_504)
    sba_urls = [item["url"] for item in sba_items]

    existing: Optional[dict] = None
    if manifest_path.exists() and not force:
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing = None

    l1_csv = target_dir / "gleif_lei2_latest.csv"
    l2_csv = target_dir / "gleif_rr_latest.csv"

    # Update GLEIF only if publish_date changed or files missing
    gleif_up_to_date = (
        existing is not None
        and existing.get("gleif_publish_date") == gleif_meta["publish_date"]
        and l1_csv.exists()
        and l2_csv.exists()
    )
    if not gleif_up_to_date:
        l2_zip = target_dir / "gleif_rr_latest.csv.zip"
        _download_file(gleif_meta["l2_url"], l2_zip, progress_cb=progress_cb)
        _extract_single_csv_from_zip(l2_zip, l2_csv)

        l1_zip = target_dir / "gleif_lei2_latest.csv.zip"
        _download_file(gleif_meta["l1_url"], l1_zip, progress_cb=progress_cb)
        _extract_single_csv_from_zip(l1_zip, l1_csv)

    # Update SBA CSVs if URL list changed or files missing
    sba_files: list[Path] = []
    for item in sba_items:
        fname = item["url"].rsplit("/", 1)[-1]
        dest = target_dir / fname
        if force or not dest.exists():
            _download_file(item["url"], dest, progress_cb=progress_cb)
        sba_files.append(dest)

    manifest = SyncManifest(
        gleif_publish_date=gleif_meta["publish_date"],
        gleif_l1_csv=str(l1_csv),
        gleif_l2_csv=str(l2_csv),
        sba_files=[str(p) for p in sba_files],
        sba_urls=sba_urls,
    )
    manifest_path.write_text(json.dumps(asdict(manifest), indent=2), encoding="utf-8")
    return manifest
