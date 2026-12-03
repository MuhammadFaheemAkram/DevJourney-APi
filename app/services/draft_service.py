"""
THE CMS DRAFT (Phase 4): editors change a COPY of the catalog; learners
keep seeing the published release until an admin publishes the draft.

    GET    /admin/draft                    revision, problems, what would change
    GET    /admin/draft/diff               the full diff against the published release
    GET    /admin/draft/{kind}             the draft's roadmaps / sections / topics / ...
    GET    /admin/draft/{kind}/{id}        one entity + ETag: "v3"
    PUT    /admin/draft/{kind}/{id}        create (If-None-Match: *) or update (If-Match: "v3")
    DELETE /admin/draft/{kind}/{id}        delete (If-Match: "v3")

WHERE THE DRAFT COMES FROM
--------------------------
The first time anyone opens it, the draft is FILLED from the published
catalog (lazily: no setup step). From then on the DATABASE draft is where
editing happens. The YAML files are the bootstrap: scripts/import_content.py
can still publish them, but refuses while the draft has unpublished edits
(it would silently throw those edits away), unless told --discard-draft.

OPTIMISTIC CONCURRENCY: If-Match (the "lost update" problem)
------------------------------------------------------------
Two editors open the Room topic (version 3). A fixes a typo and saves:
version 4. B, still looking at version 3, changes the minutes and saves.
Without a check, B's save would put the OLD typo back, and nobody would
notice. So every change says which version it was based on:

    PUT /admin/draft/topic/android-room   If-Match: "v3"
      version is still 3  -> saved as version 4, ETag: "v4"
      version is 4 now    -> 412 PRECONDITION_FAILED: reload, re-apply, retry
    no If-Match at all    -> 428 PRECONDITION_REQUIRED
    If-None-Match: *      -> "create; fail if it already exists" (412 if it does)

"Optimistic": nothing is locked while an editor is thinking; conflicts are
detected at save time. (Momentum's sync used last-write-wins instead,
which is right for a learner's own data on two phones, wrong for shared
editorial content.)

ONE LOCK FOR ALL CMS WRITES
---------------------------
Every draft write, review decision and publish takes the catalog lock
first (take_publish_lock, app/services/catalog_import.py), then bumps the
draft revision. So draft writes never interleave with a publish, the
revision has no races, and there is one lock order (no deadlocks). Editors
are a handful of people; one lock costs nothing at that scale.

RULES CHECKED ON EVERY WRITE (one entity at a time)
  - the fields: the same Pydantic models as the content files (Fields);
  - the parent: section -> roadmap, topic -> section, resource -> topic,
    challenge -> topic or none; it must exist in the draft;
  - ids never change (they're in learners' progress): a "move" is a new parent;
  - delete only leaves: a topic with resources or challenges can't go
    (409 HAS_CHILDREN), so nothing is left pointing at nothing;
  - prerequisites (Phase 5): each must be a draft topic, and the save may
    not close a cycle (422 PREREQUISITE_CYCLE, with the cycle); a topic
    that other topics need can't be deleted (409 HAS_DEPENDENTS).
The WHOLE draft is checked when it is shown and when it is submitted
(assemble_draft): e.g. a section must have at least one topic.
"""

import uuid
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import delete, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import (
    BusinessRuleError,
    ConflictError,
    NotFoundError,
    PreconditionFailedError,
    PreconditionRequiredError,
)
from app.domain.content import (
    ChallengeFields,
    Content,
    ContentError,
    ResourceContent,
    RoadmapFields,
    SectionFields,
    TopicFields,
    cross_check,
)
from app.domain.content_diff import diff, flatten
from app.domain.graph import find_cycle
from app.models import AuditAction, ContentReview, DraftEntity, DraftKind, DraftWorkspace, ReviewStatus, User
from app.services.audit import record
from app.services.catalog_import import (
    ImportResult,
    load_published_content,
    newest_release,
    publish_content,
    take_publish_lock,
)

# Which Pydantic model checks each kind's own fields (the files use the same ones).
FIELDS_MODEL = {
    DraftKind.ROADMAP: RoadmapFields,
    DraftKind.SECTION: SectionFields,
    DraftKind.TOPIC: TopicFields,
    DraftKind.RESOURCE: ResourceContent,
    DraftKind.CHALLENGE: ChallengeFields,
}
# The kind each kind's parent must be (None = no parent at all).
PARENT_KIND = {
    DraftKind.ROADMAP: None,
    DraftKind.SECTION: DraftKind.ROADMAP,
    DraftKind.TOPIC: DraftKind.SECTION,
    DraftKind.RESOURCE: DraftKind.TOPIC,
    DraftKind.CHALLENGE: DraftKind.TOPIC,
}
CHILD_KINDS = {
    DraftKind.ROADMAP: [DraftKind.SECTION],
    DraftKind.SECTION: [DraftKind.TOPIC],
    DraftKind.TOPIC: [DraftKind.RESOURCE, DraftKind.CHALLENGE],
    DraftKind.RESOURCE: [],
    DraftKind.CHALLENGE: [],
}
OPEN_REVIEW_STATUSES = (ReviewStatus.SUBMITTED, ReviewStatus.APPROVED)


class ContentInvalidError(BusinessRuleError):
    """422: one entity's fields break the content rules (same rules as the files)."""

    code = "CONTENT_INVALID"


class DraftInvalidError(BusinessRuleError):
    """422: the draft as a whole isn't publishable yet (e.g. an empty section)."""

    code = "DRAFT_INVALID"


class HasChildrenError(ConflictError):
    code = "HAS_CHILDREN"


class HasDependentsError(ConflictError):
    code = "HAS_DEPENDENTS"


class PrerequisiteCycleError(BusinessRuleError):
    code = "PREREQUISITE_CYCLE"


def etag_for(entity: DraftEntity) -> str:
    return f'"v{entity.version}"'


def _opaque(tag: str) -> str:
    tag = tag.strip()
    if tag.startswith("W/"):
        tag = tag[2:]
    return tag


def if_match_holds(header: str, entity: DraftEntity) -> bool:
    """If-Match: "v3" (or a list "v2", "v3", or *). Compared exactly, as RFC 9110 asks for If-Match."""
    if header.strip() == "*":
        return True
    for candidate in header.split(","):
        if _opaque(candidate) == etag_for(entity):
            return True
    return False


def problems_as_errors(problems: list[str]) -> list[dict]:
    errors = []
    for problem in problems:
        errors.append({"field": None, "location": "draft", "message": problem})
    return errors


def describe(entity: DraftEntity) -> dict:
    """The audit log's before/after picture of one entity."""
    return {"parentId": entity.parent_id, "position": entity.position, "data": entity.data}


# ------------------------------------------------------ module-level helpers
# Used by this service, the review service and the import script.


def entities_from_content(content: Content, updated_by: uuid.UUID | None) -> list[DraftEntity]:
    """The catalog as draft rows (version 1 each). Positions are 0, 1, 2 ... per parent."""
    entities = []
    for kind_name, items in flatten(content).items():
        for entity_id, entry in items.items():
            data = dict(entry)
            parent_id = data.pop("parent")
            position = data.pop("position")
            entities.append(
                DraftEntity(
                    kind=DraftKind(kind_name),
                    id=entity_id,
                    parent_id=parent_id,
                    position=position,
                    data=data,
                    version=1,
                    updated_by=updated_by,
                )
            )
    return entities


async def ensure_draft(db: AsyncSession) -> DraftWorkspace:
    """
    The workspace row, created and filled from the published catalog the
    first time. Call it while holding the catalog lock.
    """
    workspace = await db.get(DraftWorkspace, 1)
    if workspace is not None:
        return workspace
    newest = await newest_release(db)
    workspace = DraftWorkspace(id=1, revision=0, based_on_release=newest.number if newest else None)
    db.add(workspace)
    published = await load_published_content(db)
    if published is not None:
        db.add_all(entities_from_content(published, updated_by=None))
    await db.flush()
    return workspace


async def open_draft_for_reading(db: AsyncSession) -> DraftWorkspace:
    """
    Reads don't need the lock, EXCEPT the very first one, which creates the
    draft. Double-checked: look without the lock; if missing, lock, look
    again (someone may have created it while we waited), create, commit.
    """
    workspace = await db.get(DraftWorkspace, 1)
    if workspace is not None:
        return workspace
    await take_publish_lock(db)
    workspace = await ensure_draft(db)
    await db.commit()
    return workspace


async def assemble_draft(db: AsyncSession) -> tuple[Content | None, list[str]]:
    """
    The whole draft as ONE Content object (the same type the files load
    into), or the list of reasons it can't be one yet.
    """
    rows = list(
        await db.scalars(select(DraftEntity).order_by(DraftEntity.position, DraftEntity.id))
    )  # ordered: children come out in their display order
    by_kind: dict[DraftKind, list[DraftEntity]] = {}
    children: dict[tuple[DraftKind, str], list[DraftEntity]] = {}
    for row in rows:
        by_kind.setdefault(row.kind, []).append(row)
        if row.parent_id is not None:
            children.setdefault((row.kind, row.parent_id), []).append(row)

    problems: list[str] = []
    if not by_kind.get(DraftKind.ROADMAP):
        problems.append("the catalog needs at least one roadmap")

    def with_id(row: DraftEntity) -> dict:
        return {**row.data, "id": row.id}

    roadmaps = []
    for roadmap in by_kind.get(DraftKind.ROADMAP, []):
        sections = []
        for section in children.get((DraftKind.SECTION, roadmap.id), []):
            topics = []
            for topic in children.get((DraftKind.TOPIC, section.id), []):
                resources = []
                for resource in children.get((DraftKind.RESOURCE, topic.id), []):
                    resources.append(with_id(resource))
                topics.append({**with_id(topic), "resources": resources})
            if not topics:
                problems.append(f"section {section.id!r} has no topics")
            sections.append({**with_id(section), "topics": topics})
        if not sections:
            problems.append(f"roadmap {roadmap.id!r} has no sections")
        roadmaps.append({**with_id(roadmap), "sections": sections})

    challenges = []
    for challenge in by_kind.get(DraftKind.CHALLENGE, []):
        challenges.append({**with_id(challenge), "topic": challenge.parent_id})

    if problems:
        return None, problems
    try:
        content = Content.model_validate({"roadmaps": roadmaps, "challenges": challenges})
    except ValidationError as error:
        for raw in error.errors():
            parts = []
            for part in raw["loc"]:
                parts.append(str(part))
            problems.append(f"{'.'.join(parts)}: {raw['msg']}")
        return None, problems
    problems.extend(cross_check(content))
    if problems:
        return None, problems
    return content, []


async def draft_matches_published(db: AsyncSession) -> bool:
    """True when publishing the draft would change nothing (or there is no draft)."""
    if await db.get(DraftWorkspace, 1) is None:
        return True
    content, problems = await assemble_draft(db)
    if problems:
        return False  # a half-finished edit is an unpublished change too
    # Hash the LIVE catalog now instead of reading the hash stored on the
    # release: a stored hash was computed with the content format of ITS
    # day. Phase 5 added `prerequisites` to every topic, so release 3's
    # stored hash could never match again (found in the live check).
    published = await load_published_content(db)
    return published is not None and published.content_hash() == content.content_hash()


async def reset_draft(db: AsyncSession, content: Content, release: int | None) -> None:
    """
    Throw the draft away and start it again from `content` (the command-line
    import does this after publishing the files). The revision goes UP,
    never back to 0, and open reviews are superseded, so no old review can
    ever match the new draft by accident.
    """
    workspace = await ensure_draft(db)
    await db.execute(delete(DraftEntity))
    db.add_all(entities_from_content(content, updated_by=None))
    workspace.revision = workspace.revision + 1
    workspace.based_on_release = release
    await supersede_open_reviews(db)
    await db.flush()


class DraftHasEditsError(ContentError):
    def __init__(self):
        super().__init__(
            [
                "the CMS draft has edits that are not published yet; publishing the files would discard "
                "them. Publish the draft through the CMS first, or run again with --discard-draft."
            ]
        )


async def publish_files(
    db: AsyncSession, content: Content, note: str | None, discard_draft: bool = False
) -> ImportResult:
    """
    Publish the CONTENT FILES (scripts/import_content.py, scripts/seed_demo_data.py),
    in ONE transaction: lock -> check the draft -> publish -> reset the draft -> COMMIT.
    Raises DraftHasEditsError (nothing published) unless `discard_draft`.
    The "system" actor: the release's published_by stays empty.
    """
    await take_publish_lock(db)
    if not discard_draft and not await draft_matches_published(db):
        await db.rollback()
        raise DraftHasEditsError()
    result = await publish_content(db, content, note=note)
    if result.changed or discard_draft:
        await reset_draft(db, content, result.release)
    await db.commit()
    return result


async def supersede_open_reviews(db: AsyncSession) -> None:
    for review in await db.scalars(select(ContentReview).where(ContentReview.status.in_(OPEN_REVIEW_STATUSES))):
        review.status = ReviewStatus.SUPERSEDED


@dataclass
class DraftOverview:
    revision: int
    based_on_release: int | None
    problems: list[str]
    summary: dict | None  # counts per kind; None while the draft has problems
    has_changes: bool


@dataclass
class DraftWrite:
    parent_id: str | None
    position: int | None
    data: dict


class DraftService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    # ------------------------------------------------------------- reading

    async def overview(self) -> DraftOverview:
        workspace = await open_draft_for_reading(self.db)
        content, problems = await assemble_draft(self.db)
        summary = None
        has_changes = True
        if content is not None:
            changes = diff(await load_published_content(self.db), content)
            summary = changes["summary"]
            has_changes = not changes["isEmpty"]
        return DraftOverview(
            revision=workspace.revision,
            based_on_release=workspace.based_on_release,
            problems=problems,
            summary=summary,
            has_changes=has_changes,
        )

    async def full_diff(self) -> tuple[int, dict]:
        """(draft revision, the diff). 422 DRAFT_INVALID while the draft can't be assembled."""
        workspace = await open_draft_for_reading(self.db)
        content, problems = await assemble_draft(self.db)
        if content is None:
            raise DraftInvalidError("The draft isn't valid yet.", errors=problems_as_errors(problems))
        return workspace.revision, diff(await load_published_content(self.db), content)

    async def list(self, kind: DraftKind, parent_id: str | None) -> list[DraftEntity]:
        await open_draft_for_reading(self.db)
        query = select(DraftEntity).where(DraftEntity.kind == kind)
        if parent_id is not None:
            query = query.where(DraftEntity.parent_id == parent_id)
        query = query.order_by(DraftEntity.parent_id, DraftEntity.position, DraftEntity.id)
        return list(await self.db.scalars(query))

    async def get(self, kind: DraftKind, entity_id: str) -> DraftEntity:
        await open_draft_for_reading(self.db)
        entity = await self.db.get(DraftEntity, (kind, entity_id))
        if entity is None:
            raise NotFoundError(f"No {kind.value} {entity_id!r} in the draft.")
        return entity

    # ------------------------------------------------------------- writing

    async def put(
        self,
        kind: DraftKind,
        entity_id: str,
        write: DraftWrite,
        if_match: str | None,
        if_none_match: str | None,
    ) -> tuple[DraftEntity, bool]:
        """Create or update one entity. Returns (entity, created)."""
        # The fields FIRST, before the lock and the ETag: a malformed request
        # is a 422 whatever the If-Match says (RFC 9110 13.2.1: preconditions
        # are checked only for a request that would otherwise succeed).
        data = self._check_fields(kind, entity_id, write.data)
        await take_publish_lock(self.db)
        workspace = await ensure_draft(self.db)
        # populate_existing: re-read the row NOW, under the lock, not a copy
        # this session loaded earlier.
        existing = await self.db.get(DraftEntity, (kind, entity_id), populate_existing=True)

        if if_none_match is not None and if_none_match.strip() == "*":
            if existing is not None:
                raise PreconditionFailedError(
                    f"{kind.value} {entity_id!r} already exists (If-None-Match: *). Load it and send If-Match."
                )
        elif if_match is not None:
            if existing is None:
                raise PreconditionFailedError(f"{kind.value} {entity_id!r} doesn't exist (any more).")
            if not if_match_holds(if_match, existing):
                raise PreconditionFailedError(
                    f"{kind.value} {entity_id!r} changed since you loaded it (now {etag_for(existing)}). "
                    "Reload it, re-apply your change and try again."
                )
        else:
            raise PreconditionRequiredError(
                "Send If-Match with the ETag you loaded (update), or If-None-Match: * (create)."
            )

        await self._check_parent(kind, write.parent_id)
        if kind == DraftKind.TOPIC:
            await self._check_prerequisites(entity_id, data.get("prerequisites", []))
        position = write.position
        if position is None:
            position = await self._next_position(kind, write.parent_id, existing)

        if existing is not None:
            unchanged = (
                existing.data == data and existing.parent_id == write.parent_id and existing.position == position
            )
            if unchanged:
                # Idempotent: the same save twice is not a new version. COMMIT,
                # not rollback: ensure_draft() may have just created the draft.
                await self.db.commit()
                return existing, False
            before = describe(existing)
            existing.data = data
            existing.parent_id = write.parent_id
            existing.position = position
            existing.version = existing.version + 1
            existing.updated_by = self.user_id
            existing.updated_at = clock.utc_now()
            entity = existing
            action = AuditAction.DRAFT_UPDATED
        else:
            before = None
            entity = DraftEntity(
                kind=kind,
                id=entity_id,
                parent_id=write.parent_id,
                position=position,
                data=data,
                version=1,
                updated_by=self.user_id,
                updated_at=clock.utc_now(),
            )
            self.db.add(entity)
            action = AuditAction.DRAFT_CREATED

        workspace.revision = workspace.revision + 1
        record(
            self.db,
            self.user_id,
            action,
            kind.value,
            entity_id,
            before=before,
            after=describe(entity),
            details={"draftRevision": workspace.revision},
        )
        await self.db.commit()
        return entity, existing is None

    async def delete(self, kind: DraftKind, entity_id: str, if_match: str | None) -> None:
        await take_publish_lock(self.db)
        workspace = await ensure_draft(self.db)
        existing = await self.db.get(DraftEntity, (kind, entity_id), populate_existing=True)
        if existing is None:
            raise NotFoundError(f"No {kind.value} {entity_id!r} in the draft.")
        if if_match is None:
            raise PreconditionRequiredError("Send If-Match with the ETag you loaded.")
        if not if_match_holds(if_match, existing):
            raise PreconditionFailedError(
                f"{kind.value} {entity_id!r} changed since you loaded it (now {etag_for(existing)})."
            )

        child_kinds = CHILD_KINDS[kind]
        if child_kinds:
            child_rows = await self.db.scalars(
                select(DraftEntity)
                .where(DraftEntity.kind.in_(child_kinds), DraftEntity.parent_id == entity_id)
                .order_by(DraftEntity.kind, DraftEntity.id)
            )
            child_names = []
            for child in child_rows:
                child_names.append(f"{child.kind.value} {child.id}")
            if child_names:
                raise HasChildrenError(
                    f"{kind.value} {entity_id!r} still has: {', '.join(child_names)}. "
                    "Move or delete those first."
                )

        if kind == DraftKind.TOPIC:
            dependents = await self.db.scalars(
                select(DraftEntity.id)
                .where(
                    DraftEntity.kind == DraftKind.TOPIC,
                    # JSONB containment (@>): "data.prerequisites includes this id".
                    DraftEntity.data["prerequisites"].contains([entity_id]),
                )
                .order_by(DraftEntity.id)
            )
            names = list(dependents)
            if names:
                raise HasDependentsError(
                    f"topic {entity_id!r} is a prerequisite of: {', '.join(names)}. Remove it from their lists first."
                )

        before = describe(existing)
        await self.db.delete(existing)
        workspace.revision = workspace.revision + 1
        record(
            self.db,
            self.user_id,
            AuditAction.DRAFT_DELETED,
            kind.value,
            entity_id,
            before=before,
            details={"draftRevision": workspace.revision},
        )
        await self.db.commit()

    # ------------------------------------------------------------- checks

    @staticmethod
    def _check_fields(kind: DraftKind, entity_id: str, data: dict) -> dict:
        """The content rules, then the normalized fields to store (camelCase, trimmed)."""
        model = FIELDS_MODEL[kind]
        try:
            checked = model.model_validate({**data, "id": entity_id})  # the id comes from the URL
        except ValidationError as error:
            errors = []
            for raw in error.errors():
                parts = []
                for part in raw["loc"]:
                    parts.append(str(part))
                where = ".".join(parts)
                errors.append(
                    {
                        "field": "id" if where == "id" else f"data.{where}",
                        "location": "path" if where == "id" else "body",
                        "message": raw["msg"].removeprefix("Value error, "),
                    }
                )
            raise ContentInvalidError(f"This {kind.value} breaks the content rules.", errors=errors)
        return checked.model_dump(mode="json", by_alias=True, exclude={"id"})

    async def _check_parent(self, kind: DraftKind, parent_id: str | None) -> None:
        parent_kind = PARENT_KIND[kind]
        if parent_kind is None:
            if parent_id is not None:
                raise BusinessRuleError("A roadmap has no parent (parentId must be null).")
            return
        if parent_id is None:
            if kind == DraftKind.CHALLENGE:
                return  # a challenge may belong to no topic ("Two Sum")
            raise BusinessRuleError(f"A {kind.value} needs a parent {parent_kind.value} (parentId).")
        if await self.db.get(DraftEntity, (parent_kind, parent_id)) is None:
            raise BusinessRuleError(f"No {parent_kind.value} {parent_id!r} in the draft.")

    async def _check_prerequisites(self, topic_id: str, needed: list[str]) -> None:
        """Every prerequisite is a draft topic, and this save doesn't close a cycle (the whole graph, checked now)."""
        graph: dict[str, list[str]] = {}
        for row in await self.db.execute(
            select(DraftEntity.id, DraftEntity.data).where(DraftEntity.kind == DraftKind.TOPIC)
        ):
            graph[row.id] = list(row.data.get("prerequisites", []))
        unknown = []
        for prerequisite_id in needed:
            if prerequisite_id not in graph:
                unknown.append(prerequisite_id)
        if unknown:
            raise BusinessRuleError(f"No topic {', '.join(repr(item) for item in unknown)} in the draft.")
        graph[topic_id] = list(needed)  # the graph AS IT WOULD BE after this save
        cycle = find_cycle(graph)
        if cycle is not None:
            raise PrerequisiteCycleError(
                "These prerequisites would form a cycle (each needs the next): " + " -> ".join(cycle)
            )

    async def _next_position(self, kind: DraftKind, parent_id: str | None, existing: DraftEntity | None) -> int:
        """
        No position sent: keep the current one, or go to the end of the new
        siblings. Challenges are ONE list (the Challenges screen), whatever
        their topic, so their siblings are all challenges.
        """
        if existing is not None and (existing.parent_id == parent_id or kind == DraftKind.CHALLENGE):
            return existing.position
        if kind == DraftKind.CHALLENGE:
            same_parent = true()
        elif parent_id is None:
            same_parent = DraftEntity.parent_id.is_(None)
        else:
            same_parent = DraftEntity.parent_id == parent_id
        highest = await self.db.scalar(
            select(func.max(DraftEntity.position)).where(DraftEntity.kind == kind, same_parent)
        )
        if highest is None:
            return 0
        return highest + 1
