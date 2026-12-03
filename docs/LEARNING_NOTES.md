# DevJourney API: Learning Notes

One page per idea, added phase by phase. The phase summaries tell the story; this file is for revision.

---

## Phase 1: Foundation, Accounts and the Published Catalog

### Catalog vs personal state
- **Catalog:** content written by editors, the same for every learner (roadmaps, sections, topics, resources, challenges).
- **Personal state:** rows owned by one learner (progress, bookmarks, notes), pointing at catalog ids.
- Never put personal fields on catalog rows. Both apps did (`isCompleted` on topics), which is why Android's Refresh wiped progress.
- Android analogy: catalog = a Play Store listing; personal state = your purchases.

### Content as code
- The catalog's source is YAML in git: diffs, review and history for free.
- Pydantic with `extra="forbid"` turns a typo'd key into an error instead of a silently ignored field.
- Collect problems in a list and raise once at the end, so an editor fixes everything in one pass.

### Idempotent publish
- Fingerprint = SHA-256 of the normalized content (parsed and re-dumped as sorted JSON, so formatting doesn't matter).
- Same fingerprint as the newest release → do nothing. Running the import twice is safe.

### Upsert
```sql
INSERT INTO topics (id, title, ...) VALUES (...)
ON CONFLICT (id) DO UPDATE SET title = excluded.title, ...
```
`excluded` = the row we tried to insert. One statement per table, whatever the mix of new and existing rows.

### One transaction = an atomic release
- PostgreSQL MVCC: a reader sees the last committed version of each row.
- So readers see the whole old catalog or the whole new one, never half.
- Delete children before parents (resources → topics → sections → roadmaps) to respect foreign keys.

### Advisory locks
- `SELECT pg_advisory_xact_lock(4242)`: a named lock that only means something to our code. Released at COMMIT/ROLLBACK.
- Use it to serialize a job (the import) without locking tables readers need.
- Android analogy: a `Mutex` shared by every process that talks to the database.

### Composite and deferred foreign keys
- `FOREIGN KEY (section_id, roadmap_id) REFERENCES sections (id, roadmap_id)` needs `UNIQUE (id, roadmap_id)` on sections.
- It makes a duplicated column (`topics.roadmap_id`) safe: it can't disagree with the section's roadmap.
- `DEFERRABLE INITIALLY DEFERRED`: checked at COMMIT, not per statement. Needed when a valid change takes several statements (moving a section, then its topics).

### PostgreSQL arrays
- `objectives TEXT[]` + `CHECK (cardinality(objectives) BETWEEN 1 AND 6)`.
- Good for a short, ordered list always read with its parent. Use a table when you need to query, join or reference the items.

### HTTP caching
- `ETag: "catalog-r1-f1"`: an opaque version label. Strong (no `W/`) = byte-identical body.
- Client sends `If-None-Match: "catalog-r1-f1"` → `304 Not Modified`, no body, same `ETag` and `Cache-Control` repeated.
- `If-None-Match` uses **weak comparison**: `W/"x"` matches `"x"`; `*` matches anything; a list matches if any tag does.
- `Cache-Control: public, max-age=300`: any cache (CDN, proxy) may store it for 5 minutes.
- Answer 404 **before** 304: an unknown id must not be "not modified".

### Caches keyed by version
- Key = release number → when content changes, the key changes. No invalidation code, no stale reads.
- Build under an `asyncio.Lock`, and check again after acquiring it (double-checked), so 100 requests at once build it once.
- Build inside `REPEATABLE READ` so all table reads see one moment.
- Pre-serialize the hottest response to bytes once.

### Measuring instead of guessing
- A SQLAlchemy event listener counts statements per request in tests: 6 to build a snapshot, then 1.

### PATCH with "absent" vs "null"
- `model.model_fields_set` = the fields the client actually sent.
- Absent → keep. `null` → clear (only where clearing makes sense, like `selectedRoadmapId`); otherwise 422.

### Time: wall clock + zone
- Store "remind me at 20:30" as a `TIME` plus the user's IANA zone (`Asia/Karachi`), not a UTC instant.
- The UTC instant is derived when needed, so DST changes don't move the reminder.
- Which settings go on the server: what the server uses or what should follow you to other devices. Theme stays on the device.

### Race on sign-up
- "Is the email free?" then INSERT is a check-then-act race. The UNIQUE index is the real guard; catch its `IntegrityError` and return `409 EMAIL_TAKEN`.
