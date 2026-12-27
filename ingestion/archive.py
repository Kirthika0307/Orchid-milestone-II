"""Durable archive for original ingestion documents."""

from __future__ import annotations

from pathlib import Path


def archive_document(path: Path, source_id: str, sha256: str, bucket: str | None) -> str:
    """Upload a verified document to S3 when configured; otherwise keep its local path."""
    if bucket is None:
        return str(path)

    import boto3

    key = f"{source_id}/{sha256}.pdf"
    client = boto3.client("s3")
    with path.open("rb") as document:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=document,
            ContentType="application/pdf",
            Metadata={"sha256": sha256, "source-id": source_id},
            ServerSideEncryption="AES256",
        )
    return f"s3://{bucket}/{key}"
