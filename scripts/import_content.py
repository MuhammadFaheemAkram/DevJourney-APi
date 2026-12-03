"""
Publish the content files (content/) as the next catalog release.

    python -m scripts.import_content                 check + publish (if anything changed)
    python -m scripts.import_content --check         only check the files (no database)
    python -m scripts.import_content --note "Fix Room topic typo"

Safe to run any number of times: unchanged content makes no new release
(see app/services/catalog_import.py). Run it after every deploy, or after
editing a content file.
"""

import argparse
import asyncio
import sys

from app.core.config import PROJECT_ROOT
from app.domain.content import ContentError, load_content

CONTENT_DIR = PROJECT_ROOT / "content"


async def publish(note: str | None) -> None:
    from app.core.database import SessionLocal, engine
    from app.services.catalog_import import import_content

    content = load_content(CONTENT_DIR)
    async with SessionLocal() as session:
        result = await import_content(session, content, note=note)
    await engine.dispose()

    if result.changed:
        print(f"Published release {result.release}: {result.counts}")
        removed = []
        for name, count in result.removed.items():
            if count:
                removed.append(f"{count} {name}")
        if removed:
            print("Removed: " + ", ".join(removed))
    else:
        print(f"No changes: release {result.release} is current.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only validate the files")
    parser.add_argument("--note", help="a short description of this release")
    arguments = parser.parse_args()

    try:
        if arguments.check:
            content = load_content(CONTENT_DIR)
            print(f"Content OK: {content.counts()}")
            return
        asyncio.run(publish(arguments.note))
    except ContentError as error:
        print(error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
