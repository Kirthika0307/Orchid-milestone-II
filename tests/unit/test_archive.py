from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType

import pytest

from ingestion.archive import archive_document


def test_archive_uses_local_path_when_bucket_is_not_configured(tmp_path: Path) -> None:
    document = tmp_path / "source.pdf"
    document.write_bytes(b"%PDF-")

    assert archive_document(document, "ct18_rdna", "abc123", None) == str(document)


def test_archive_uploads_document_to_private_s3_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = tmp_path / "source.pdf"
    document.write_bytes(b"%PDF-")
    uploaded: dict[str, object] = {}

    class S3Client:
        def put_object(self, **kwargs: object) -> None:
            body = kwargs.pop("Body")
            assert hasattr(body, "read")
            uploaded.update(kwargs)
            uploaded["contents"] = body.read()

    boto3 = ModuleType("boto3")
    boto3.client = lambda name: S3Client()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", boto3)

    uri = archive_document(document, "ct18_rdna", "abc123", "omii-raw")

    assert uri == "s3://omii-raw/ct18_rdna/abc123.pdf"
    assert uploaded == {
        "Bucket": "omii-raw",
        "Key": "ct18_rdna/abc123.pdf",
        "ContentType": "application/pdf",
        "Metadata": {"sha256": "abc123", "source-id": "ct18_rdna"},
        "ServerSideEncryption": "AES256",
        "contents": b"%PDF-",
    }
