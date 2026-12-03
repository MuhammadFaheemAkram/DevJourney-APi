"""
Publish the content files (content/) as the next catalog release.

    python -m scripts.import_content                 check + publish (if anything changed)
    python -m scripts.import_content --check         only check the files (no database)
    python -m scripts.import_content --note "Fix Room topic typo"
    python -m scripts.import_content --discard-draft  publish even if the CMS draft has edits

Safe to run any number of times: unchanged content makes no new release
(see app/services/catalog_import.py).

THE FILES vs THE CMS DRAFT (Phase 4)
Once editors work in the CMS, the DATABASE draft is where editing happens;
the files are the bootstrap (a fresh server, tests, a disaster restore).
So this script refuses to publish while the draft has edits that aren't
published yet: publishing the files would silently throw them away. Publish
the draft through the CMS first, or pass --discard-draft on purpose.
After publishing, the draft is reset to what was just published.
The script is the "system" actor: the release's published_by is empty.
"""

import argparse
import asyncio
import sys

from app.core.config import PROJECT_ROOT
from app.domain.content import ContentError, load_content

CONTENT_DIR = PROJECT_ROOT / "content"


async def publish(note: str | None, discard_draft: bool) -> None:
    from app.core.database import SessionLocal, engine
    from app.services.draft_service import publish_files

    content = load_content(CONTENT_DIR)
    try:
        async with SessionLocal() as session:
            result = await publish_files(session, content, note, discard_draft=discard_draft)
    finally:
        await engine.dispose()

    if result.changed:
        print(f"Published release {result.release}: {result.counts}")
        for label, numbers in (("Changed rows", result.changed_rows), ("Retired", result.retired)):
            parts = []
            for name, count in numbers.items():
                if count:
                    parts.append(f"{count} {name}")
            if parts:
                print(f"{label}: " + ", ".join(parts))
    else:
        print(f"No changes: release {result.release} is current.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only validate the files")
    parser.add_argument("--note", help="a short description of this release")
    parser.add_argument(
        "--discard-draft", action="store_true", help="publish even if the CMS draft has unpublished edits (they are lost)"
    )
    arguments = parser.parse_args()

    try:
        if arguments.check:
            content = load_content(CONTENT_DIR)
            print(f"Content OK: {content.counts()}")
            return
        asyncio.run(publish(arguments.note, arguments.discard_draft))
    except ContentError as error:
        print(error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
