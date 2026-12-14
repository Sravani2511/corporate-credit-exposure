"""Unit tests for automated GLEIF + SBA sync client (offline mocked HTTP)."""

import io
import json
import zipfile
from pathlib import Path

from credit_exposure import data_sync


def _make_zip_bytes(csv_name: str, csv_body: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(csv_name, csv_body.encode("utf-8"))
    return buf.getvalue()


def test_sync_real_datasets_downloads_extracts_and_skips_when_current(tmp_path, monkeypatch):
    l1_zip = _make_zip_bytes("lei2.csv", "LEI,Entity.LegalName\n5493001KJTIIGC8Y1R12,Acme Corp\n")
    l2_zip = _make_zip_bytes(
        "rr.csv",
        "Relationship.StartNode.NodeID,Relationship.EndNode.NodeID\nA,B\n",
    )
    sba_csv = b"BorrName,GrossApproval\nAcme Corp,100000\n"

    download_calls: list[str] = []

    monkeypatch.setattr(
        data_sync,
        "fetch_latest_gleif_metadata",
        lambda: {
            "publish_date": "2026-12-14 16:00:00",
            "l1_url": "https://example.org/lei2.csv.zip",
            "l1_size": "1 MB",
            "l2_url": "https://example.org/rr.csv.zip",
            "l2_size": "1 MB",
        },
    )
    monkeypatch.setattr(
        data_sync,
        "fetch_latest_sba_metadata",
        lambda include_7a=True, include_504=True: [
            {"title": "FOIA 7a", "url": "https://example.org/FOIA_7a_FY2020_Present.csv"}
        ],
    )

    def fake_download(url: str, dest_path: Path, timeout_s: int = 120, progress_cb=None) -> Path:
        download_calls.append(url)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if "lei2" in url:
            dest_path.write_bytes(l1_zip)
        elif "rr" in url:
            dest_path.write_bytes(l2_zip)
        else:
            dest_path.write_bytes(sba_csv)
        return dest_path

    monkeypatch.setattr(data_sync, "_download_file", fake_download)

    # First sync downloads all 3 resources
    manifest = data_sync.sync_real_datasets(tmp_path)
    assert len(download_calls) == 3
    assert Path(manifest.gleif_l1_csv).exists()
    assert Path(manifest.gleif_l2_csv).exists()
    assert Path(manifest.sba_files[0]).exists()
    assert json.loads((tmp_path / "sync_manifest.json").read_text())["gleif_publish_date"] == (
        "2026-12-14 16:00:00"
    )

    # Second sync sees identical publish_date & files -> skips all downloads
    download_calls.clear()
    _ = data_sync.sync_real_datasets(tmp_path)
    assert download_calls == []
