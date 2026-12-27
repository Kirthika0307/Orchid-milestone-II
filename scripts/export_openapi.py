"""Write the FastAPI OpenAPI schema for frontend type generation."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://cdsco:cdsco@localhost:5432/cdsco")
os.environ["APP_ENV_FILE"] = ""

from app.main import create_app  # noqa: E402


def main() -> None:
    schema = create_app().openapi()
    destination = ROOT / "web" / "openapi.json"
    destination.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {destination.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
