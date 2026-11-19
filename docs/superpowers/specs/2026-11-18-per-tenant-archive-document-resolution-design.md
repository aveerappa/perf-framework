# Per-tenant archive document resolution

## Intent / why

The load test's two archive endpoints (`GET /api/v1/archive/documents/{documentId}`
and its `/attachments/{attachmentIdx}` child) use one hardcoded `documentId`
baked into the rendered Locust file at template-render time, shared by every
simulated user regardless of which JWT/tenant they're assigned via the
round-robin token pool. That document belongs to one specific tenant
(`missloane`). Once the multi-account feature put several tenants into the
same run, any simulated user whose token belonged to a different tenant
(`earthbound2`, `cybercuda-*`) got a 404/timeout on that document and its
attachment — confirmed live: two identical 500-user/11-account runs produced
0.3% and 34.5% aggregate failure rates, with 100% of failures concentrated on
these two endpoints, and a single-tenant 50-user run produced 0% failures on
the same endpoints.

`/search` and `/mixpanel/track` also showed a handful of failures at 500
users in one run — that's a separate, genuine load-saturation signal (payload
has no tenant-specific hardcoded data) and is explicitly out of scope here.

Confirmed live against the real service (`POST /api/v1/search` with a valid
token): `fields.storage_location[0]` is returned as a **raw, unencoded**
`s3://...` URL (e.g.
`s3://bcas-qa-ue2-messages/tenant_id=.../day=.../<id>.zstd`) — not
pre-encoded like the old hardcoded config value was. `quote(..., safe='')`
in the design below is doing real work, not re-encoding an already-encoded
string. Also confirmed: no document in the sampled tenant's recent results
had `has_attachment: true`, which is itself evidence this path needs a clean
per-user skip rather than any fallback.

## Goals

- Each simulated user resolves its own tenant-correct document (and, if
  available, an attachment) at `on_start()`, instead of using one hardcoded
  ID shared by every user.
- A tenant with zero archived documents, or zero attachment-bearing
  documents, causes that user to simply skip the affected task(s) — never a
  synthetic cross-tenant 404.
- The Locust report still shows one aggregated stats row per logical
  endpoint (not one row per distinct document ID/tenant).
- Every other project's config using `templates/rest-api-jwt.py.j2` is
  completely unaffected — this only activates for endpoints that opt in via
  new config flags.

## Non-goals / anti-goals

- Not touching `/search` or `/mixpanel/track`'s own failure behavior at
  high load — those reflect real backend saturation and are the actual
  signal the user is trying to measure with the load-ramp plan.
- Not building a generic "resolve any dynamic param from any other
  endpoint's response" indirection system — this solves the one real need
  (archive document + attachment, resolved from `/search`), named plainly,
  not a reusable framework no one asked for.
- Not hiding the setup search call from Locust stats — it's a real request
  a real user would make (search, then open a result), so it's counted
  normally under the same `/api/v1/search` stats name. Confirmed with the
  user.
- Not retrying or falling back to the old hardcoded document ID when
  resolution fails or finds nothing — that would silently reintroduce the
  cross-tenant bug this change fixes. A resolution miss means "skip the
  task for this user," full stop.

## Design

### `projects/bcas-add-in-config.json` schema

Replace the two archive endpoints' `path_params` with boolean flags:

```json
{
  "path": "/api/v1/archive/documents/{documentId}",
  "method": "GET",
  "requires_auth": true,
  "weight": 15,
  "description": "Retrieve archived document",
  "dynamic_document_id": true
},
{
  "path": "/api/v1/archive/documents/{documentId}/attachments/{attachmentIdx}",
  "method": "GET",
  "requires_auth": true,
  "weight": 10,
  "description": "Retrieve document attachment",
  "dynamic_document_id": true,
  "dynamic_attachment": true
}
```

`dynamic_document_id: true` means: this endpoint's path is built at request
time from `self.document_id`, not substituted at render time.
`dynamic_attachment: true` means: this endpoint additionally needs
`self.attachment_location`, and is skipped per-user when that's unset.

No new field is added to the existing `/api/v1/search` endpoint entry — it's
identified structurally, by being the one entry in `config['endpoints']`
with `method == "POST"` and `path == "/api/v1/search"`. This project has
exactly one such entry; its `payload` is reused verbatim for the per-user
resolution call, so the resolution query always matches whatever search
criteria the project is actually configured to exercise.

### `run_test.sh`'s endpoint-prep step (inline Python, ~line 99-114)

For each endpoint, in addition to today's fields, set:

```python
ep_data['dynamic_document_id'] = ep.get('dynamic_document_id', False)
ep_data['dynamic_attachment'] = ep.get('dynamic_attachment', False)
```

Skip the existing `path_params` substitution block for an endpoint that has
`dynamic_document_id` set (its `path` stays as the raw
`/api/v1/archive/documents/{documentId}` template string — see below for how
the Jinja template turns that into an f-string). Concretely, wrap the
existing substitution block's condition:

```python
if 'path_params' in ep and not ep_data['dynamic_document_id']:
    for param, value in ep['path_params'].items():
        ep_data['path'] = ep_data['path'].replace(f'{{{param}}}', value)
```

(An endpoint with `dynamic_document_id: true` should not also carry
`path_params` in config going forward, but this guard keeps any config that
still has stale `path_params` on such an endpoint from clobbering the
f-string placeholder.)

Find the search-resolution source once, outside the per-endpoint loop:

```python
search_endpoint = next(
    (e for e in config['endpoints'] if e.get('method') == 'POST' and e.get('path') == '/api/v1/search'),
    None
)
search_payload_json = json.dumps(search_endpoint['payload']) if search_endpoint else None
```

Pass `search_payload=search_payload_json` into `template.render(...)` alongside the
existing `base_url`, `jwt_tokens`, `graph_token`, `endpoints` kwargs. When no
project's config has a `/api/v1/search` POST endpoint, `search_payload` is
`None` and the template renders its existing, unchanged behavior for every
endpoint (no resolution logic emitted at all) — this is the backward
compatibility guarantee for every other project.

### `templates/rest-api-jwt.py.j2`

Add `from urllib.parse import quote` to the top-level imports (used only by
the attachment path construction below; harmless for templates that don't
use it).

`on_start()` gains a resolution step that only runs when `search_payload` was
provided to the render call:

```python
{% if search_payload %}
        self.document_id = None
        self.attachment_location = None
        try:
            resp = self.client.post(
                "/api/v1/search",
                headers=self.headers,
                json=json.loads('''{{ search_payload }}'''),
                name="/api/v1/search"
            )
            if resp.ok:
                data = resp.json()
                for group in data.get("date_groups", []):
                    for doc in group.get("documents", []):
                        doc_id = doc.get("_id")
                        if not doc_id:
                            continue
                        if self.document_id is None:
                            self.document_id = doc_id
                        fields = doc.get("fields", {})
                        has_attachment = bool(fields.get("has_attachment", [False])[0])
                        if has_attachment and fields.get("storage_location"):
                            self.document_id = doc_id
                            self.attachment_location = fields["storage_location"][0]
                            break
                    if self.attachment_location:
                        break
        except Exception:
            pass
{% endif %}
```

(First loop pass records the first document seen as a fallback `document_id`;
if a later document in the same response has an attachment, that document's
ID and location are preferred together, so the attachment path always
points at the same document as its parent. A bare `except Exception` here is
deliberate and scoped tightly around one optional setup call — a search
failure must never crash a simulated user's `on_start`, it must just leave
both resolved fields `None`, which the two archive tasks below already treat
as "skip me.")

Per-endpoint task body gains a new branch, checked before the existing
`payload` / plain-path branches:

```python
{% for ep in endpoints %}
    @task({{ ep.weight }})
    def {{ ep.name }}(self):
        """{{ ep.method }} {{ ep.path }}"""
        {% if ep.requires_graph_token %}
        headers = self.graph_headers
        {% else %}
        headers = self.headers
        {% endif %}
        {% if ep.dynamic_attachment %}
        if not self.document_id or not self.attachment_location:
            return
        self.client.{{ ep.method.lower() }}(
            f"/api/v1/archive/documents/{self.document_id}/attachments/0?location={quote(self.attachment_location, safe='')}",
            headers=headers,
            name="/api/v1/archive/documents/[id]/attachments/[idx]"
        )
        # Attachment index is always literal 0 — this is an intentional
        # simplification (always fetch the first attachment of whichever
        # document the resolution step picked), matching the original
        # hardcoded config's attachmentIdx value of "0?location=...". The
        # search response's has_attachment is a boolean, not a count, so
        # there is no multi-attachment index to discover from it.
        {% elif ep.dynamic_document_id %}
        if not self.document_id:
            return
        self.client.{{ ep.method.lower() }}(
            f"/api/v1/archive/documents/{self.document_id}",
            headers=headers,
            name="/api/v1/archive/documents/[id]"
        )
        {% elif ep.payload %}
        ... (existing payload branch, unchanged)
        {% else %}
        ... (existing plain-path branch, unchanged)
        {% endif %}
{% endfor %}
```

### What's left to the builder

- Exact variable names inside the resolution block are fixed above; the
  builder writes the tests (rendered-output assertions, consistent with
  this project's existing `cli/tests/test_templates.py` style — string/AST
  checks on rendered output, not live execution of the generated Locust
  file, matching this project's established, pre-existing test boundary for
  templates) and wires `search_payload` through `TemplateRenderer`-adjacent
  code paths if any exist beyond `run_test.sh` (there's a parallel block in
  `.claude/skills/perf-execute/SKILL.md`'s "Render Locust File" section that
  mirrors `run_test.sh`'s logic for documentation purposes only — update it
  to match, as pure documentation, no behavior change since it's not
  executed).
