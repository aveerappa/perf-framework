# Per-Tenant Archive Document Resolution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the one hardcoded, cross-tenant `documentId` baked into the rendered Locust file with a per-simulated-user resolution step that finds a document (and, if available, an attachment) belonging to that user's own tenant via a live `/api/v1/search` call, so archive-endpoint failures reflect real tenant data instead of a stale single-tenant ID.

**Architecture:** `run_test.sh`'s endpoint-prep step gains two new boolean flags read from config (`dynamic_document_id`, `dynamic_attachment`) and passes the project's `/api/v1/search` payload to the template as `search_payload`. The template, only when `search_payload` is provided, emits a pure module-level helper function plus an `on_start()` resolution call; the two archive endpoints' task bodies build their path from `self.document_id`/`self.attachment_location` at request time instead of a path baked in at render time. Every project without the new flags renders behaviorally identical code to today.

**Tech Stack:** Python 3 stdlib (`urllib.parse.quote`), Jinja2, pytest, existing `cli/tests/test_templates.py` conventions (rendered-output string/AST assertions — this project's established boundary for template tests, since the generated Locust file isn't executed by the test suite).

**Spec:** `docs/superpowers/specs/2026-11-18-per-tenant-archive-document-resolution-design.md`

## Global Constraints

- New config flags, exact names: `dynamic_document_id` (bool) and `dynamic_attachment` (bool). No other new config schema fields.
- `search_payload` passed to `template.render(...)` is the JSON-stringified `payload` of the one config endpoint with `method == "POST"` and `path == "/api/v1/search"`, or `None` if no such endpoint exists.
- Attachment index is always literal `0` (first attachment of whichever document the resolution step picked) — not derived from the search response, which only reports `has_attachment` as a boolean.
- `fields.storage_location[0]` from the live `/api/v1/search` response is a **raw, unencoded** `s3://...` URL (confirmed via a live call against the real service) — `quote(self.attachment_location, safe='')` encodes it fresh; it must never be pre-encoded before this call.
- Locust stats grouping: dynamic requests use literal `name="/api/v1/archive/documents/[id]"` and `name="/api/v1/archive/documents/[id]/attachments/[idx]"` respectively, so the report keeps one aggregated row per logical endpoint regardless of how many distinct tenant document IDs got used.
- The on_start resolution call itself uses `name="/api/v1/search"` (same name as the regular weighted `/search` task) — it is a real request and must be counted normally in stats, not suppressed. Confirmed with the project owner.
- A failed or erroring resolution call (non-2xx response, or a raised exception from `self.client.post`) must leave `self.document_id` and `self.attachment_location` as `None` and must never raise out of `on_start()` — a bare `except Exception: pass` scoped tightly around just that one call is correct and required.
- `self.document_id = None` and `self.attachment_location = None` are set **unconditionally** in `on_start()` for every rendered locustfile (regardless of whether `search_payload` was provided) — this is a deliberate, safety-motivated deviation from the design doc's "no resolution logic emitted at all" phrasing: it guards against a misconfigured project that sets `dynamic_document_id` on an endpoint but has no `/api/v1/search` POST endpoint in its config, which would otherwise raise `AttributeError` on every simulated user at startup instead of cleanly skipping the two dynamic tasks forever. The actual network call, and the helper function it uses, stay gated behind `{% if search_payload %}` exactly as designed — only those two harmless `None` assignments are unconditional, so every other project's behavior is unaffected in substance (the lines are never read unless a dynamic flag is present).

## Review Focus

- A project config with a `dynamic_document_id` endpoint but no `/api/v1/search` POST endpoint (misconfiguration) must not raise `AttributeError` — both dynamic tasks must cleanly and permanently skip (see Global Constraints above). Task 1's tests must cover this.
- A `/api/v1/search` response with documents but none having `has_attachment: true` must still set `document_id` to the first document's `_id`, leaving `attachment_location` as `None` — the document task runs, the attachment task skips.
- A `/api/v1/search` response with zero documents in `date_groups` (empty tenant archive) must leave both `document_id` and `attachment_location` as `None` — both dynamic tasks skip, no exception.
- A resolution call that raises (connection error) or returns a non-ok HTTP status must be caught and leave both fields `None`, not propagate out of `on_start()`.
- A project with `dynamic_document_id` set but `dynamic_attachment` unset on all endpoints (document endpoint only, no attachment endpoint configured at all) must render and run correctly using only `self.document_id` — nothing should reference `self.attachment_location` incorrectly in that case.

---

## File Structure

- Modify: `run_test.sh` — endpoint-prep step gains the two new flags, a guarded `path_params` skip, and `search_payload` extraction/passthrough.
- Modify: `templates/rest-api-jwt.py.j2` — new `urllib.parse.quote` import, a module-level pure resolution helper, an `on_start()` resolution call, and two new task-body branches.
- Test: `cli/tests/test_templates.py` — rendered-output assertions (Task 1) plus direct unit tests of the pure resolution helper (Task 1) using the existing project's established string/AST testing style, extended with a real `exec`/import of just that one helper function since it has zero Locust/HTTP dependency.
- Modify: `projects/bcas-add-in-config.json` — replace the two archive endpoints' `path_params` with the new flags (Task 2).
- Modify: `.claude/skills/perf-execute/SKILL.md` — update the illustrative "Render Locust File" Python snippet to mention `search_payload` (doc-only, Task 2).

---

### Task 1: Resolution logic in `run_test.sh` and the Jinja template

**Files:**
- Modify: `run_test.sh`
- Modify: `templates/rest-api-jwt.py.j2`
- Test: `cli/tests/test_templates.py`

**Interfaces:**
- Consumes: nothing from a prior task (first task).
- Produces: config flags `dynamic_document_id` / `dynamic_attachment` (exact names, consumed by Task 2's config edit); `run_test.sh` passes `search_payload` (a JSON string or `None`) as a new keyword argument to `template.render(...)`.

- [ ] **Step 1: Write failing tests for the pure resolution helper**

The template defines a module-level function `_resolve_archive_target(search_json: dict) -> tuple[str | None, str | None]` (returns `(document_id, attachment_location)`), emitted only when `search_payload` is provided. Because it has no Locust/HTTP dependency, test it directly by rendering the template, writing the output to a temp `.py` file, and importing it (locust is installed in this environment, so `from locust import HttpUser, task` succeeds at import time):

```python
import importlib.util
import sys
from pathlib import Path
from perf_framework.template_renderer import TemplateRenderer

def _render_and_import(tmp_path, context):
    templates_dir = Path.home() / "perf-framework/templates"
    renderer = TemplateRenderer(templates_dir)
    code = renderer.render("rest-api-jwt.py.j2", context)
    mod_path = tmp_path / "rendered_locustfile.py"
    mod_path.write_text(code)
    spec = importlib.util.spec_from_file_location("rendered_locustfile", mod_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, code

_BASE_CONTEXT = {
    "base_url": "https://api.example.com",
    "jwt_tokens": ["tok1"],
    "search_payload": '{"queryObject": {}}',
    "endpoints": [
        {"name": "search_ep", "method": "POST", "path": "/api/v1/search",
         "payload": {"queryObject": {}}},
        {"name": "doc_ep", "method": "GET", "path": "/api/v1/archive/documents/{documentId}",
         "dynamic_document_id": True},
        {"name": "attach_ep", "method": "GET",
         "path": "/api/v1/archive/documents/{documentId}/attachments/{attachmentIdx}",
         "dynamic_document_id": True, "dynamic_attachment": True},
    ],
}

def test_resolve_archive_target_picks_first_doc_and_its_attachment(tmp_path):
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    search_json = {
        "date_groups": [{"documents": [
            {"_id": "doc-a", "fields": {"has_attachment": [False]}},
            {"_id": "doc-b", "fields": {"has_attachment": [True], "storage_location": ["s3://bucket/doc-b.zstd"]}},
        ]}]
    }
    assert module._resolve_archive_target(search_json) == ("doc-b", "s3://bucket/doc-b.zstd")

def test_resolve_archive_target_no_attachment_anywhere(tmp_path):
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    search_json = {
        "date_groups": [{"documents": [
            {"_id": "doc-a", "fields": {"has_attachment": [False]}},
        ]}]
    }
    assert module._resolve_archive_target(search_json) == ("doc-a", None)

def test_resolve_archive_target_empty_results(tmp_path):
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert module._resolve_archive_target({"date_groups": []}) == (None, None)

def test_resolve_archive_target_missing_date_groups_key(tmp_path):
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert module._resolve_archive_target({}) == (None, None)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_templates.py -v -k resolve_archive_target`
Expected: FAIL (`_resolve_archive_target` not yet emitted by the template / `AttributeError` on the imported module).

- [ ] **Step 3: Write failing tests for rendered-output shape and backward compatibility**

```python
def test_dynamic_endpoints_render_skip_guards_and_stats_names(tmp_path):
    _, code = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert "self.document_id = None" in code
    assert "self.attachment_location = None" in code
    assert "if not self.document_id:" in code
    assert "if not self.document_id or not self.attachment_location:" in code
    assert 'name="/api/v1/archive/documents/[id]"' in code
    assert 'name="/api/v1/archive/documents/[id]/attachments/[idx]"' in code
    assert "from urllib.parse import quote" in code
    assert "quote(self.attachment_location, safe=''" in code
    assert "except Exception:" in code

def test_no_search_payload_omits_resolution_call_but_keeps_safe_defaults(tmp_path):
    context = dict(_BASE_CONTEXT)
    context["search_payload"] = None
    _, code = _render_and_import(tmp_path, context)
    # Safety defaults always present (Global Constraints) ...
    assert "self.document_id = None" in code
    # ... but no network resolution call or helper function without a search endpoint configured
    assert "_resolve_archive_target" not in code
    assert '"/api/v1/search"' not in code or "self.client.post" not in code.split('"/api/v1/search"')[0][-50:]

def test_project_without_any_dynamic_endpoints_is_unaffected(tmp_path):
    context = {
        "base_url": "https://api.example.com",
        "jwt_tokens": ["tok1"],
        "search_payload": None,
        "endpoints": [
            {"name": "get_order", "method": "GET", "path": "/api/v1/orders/123", "payload": None},
        ],
    }
    _, code = _render_and_import(tmp_path, context)
    assert "_resolve_archive_target" not in code
    assert "self.document_id" not in code
```

- [ ] **Step 4: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_templates.py -v -k "dynamic_endpoints or no_search_payload or without_any_dynamic"`
Expected: FAIL.

- [ ] **Step 5: Implement the `run_test.sh` endpoint-prep changes**

In the inline Python block (around current line 99-122):

```python
endpoints_data = []
for i, ep in enumerate(config['endpoints']):
    ep_data = {
        'name': f"endpoint_{i}",
        'method': ep['method'],
        'path': ep['path'],
        'weight': ep['weight'],
        'requires_auth': ep.get('requires_auth', False),
        'requires_graph_token': ep.get('requires_graph_token', False),
        'dynamic_document_id': ep.get('dynamic_document_id', False),
        'dynamic_attachment': ep.get('dynamic_attachment', False),
    }
    if 'path_params' in ep and not ep_data['dynamic_document_id']:
        for param, value in ep['path_params'].items():
            ep_data['path'] = ep_data['path'].replace(f'{{{param}}}', value)
    if 'payload' in ep:
        ep_data['payload'] = json.dumps(ep['payload'])
    endpoints_data.append(ep_data)

search_endpoint = next(
    (e for e in config['endpoints'] if e.get('method') == 'POST' and e.get('path') == '/api/v1/search'),
    None
)
search_payload = json.dumps(search_endpoint['payload']) if search_endpoint else None

jwt_tokens_list = list(config['credentials']['jwt_tokens'].values()) if config['credentials'].get('jwt_tokens') else [config['credentials'].get('jwt_token', '')]
locustfile = template.render(
    base_url=config['base_url'],
    jwt_tokens=jwt_tokens_list,
    graph_token=config['credentials'].get('graph_token', ''),
    endpoints=endpoints_data,
    search_payload=search_payload
)
```

- [ ] **Step 6: Implement the template changes in `templates/rest-api-jwt.py.j2`**

Add after the existing imports:

```python
from urllib.parse import quote
```

Add, after the `_token_lock` definition and before the `class APIUser` line, gated:

```python
{% if search_payload %}
def _resolve_archive_target(search_json):
    """Pick a document id (and its attachment location, if any) from a /api/v1/search response."""
    document_id = None
    for group in search_json.get("date_groups", []):
        for doc in group.get("documents", []):
            doc_id = doc.get("_id")
            if not doc_id:
                continue
            if document_id is None:
                document_id = doc_id
            fields = doc.get("fields", {})
            has_attachment = bool(fields.get("has_attachment", [False])[0])
            if has_attachment and fields.get("storage_location"):
                return doc_id, fields["storage_location"][0]
    return document_id, None
{% endif %}
```

In `on_start()`, after the existing `self.headers = {...}` block (and the existing `{% if graph_token %}` block, unchanged), add:

```python
        self.document_id = None
        self.attachment_location = None
        {% if search_payload %}
        try:
            resp = self.client.post(
                "/api/v1/search",
                headers=self.headers,
                json=json.loads('''{{ search_payload }}'''),
                name="/api/v1/search"
            )
            if resp.ok:
                self.document_id, self.attachment_location = _resolve_archive_target(resp.json())
        except Exception:
            pass
        {% endif %}
```

In the per-endpoint task loop, add the new branches before the existing `{% if ep.payload %}` branch (order matters — `dynamic_attachment` checked before `dynamic_document_id`, since an attachment endpoint has both flags set):

```python
        {% if ep.dynamic_attachment %}
        if not self.document_id or not self.attachment_location:
            return
        self.client.{{ ep.method.lower() }}(
            f"/api/v1/archive/documents/{self.document_id}/attachments/0?location={quote(self.attachment_location, safe='')}",
            headers=headers,
            name="/api/v1/archive/documents/[id]/attachments/[idx]"
        )
        {% elif ep.dynamic_document_id %}
        if not self.document_id:
            return
        self.client.{{ ep.method.lower() }}(
            f"/api/v1/archive/documents/{self.document_id}",
            headers=headers,
            name="/api/v1/archive/documents/[id]"
        )
        {% elif ep.payload %}
        ...(existing branch, unchanged)
        {% else %}
        ...(existing branch, unchanged)
        {% endif %}
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `python3 -m pytest cli/tests/test_templates.py -v`
Expected: all tests in the file PASS, including the pre-existing `test_rest_api_jwt_template`. (If this file's collection still fails with the pre-existing, unrelated `ModuleNotFoundError: No module named 'perf_framework'` seen earlier this session, treat that exactly as previously established — out of scope, not a regression — and instead run Step 7a below as the authoritative check.)

- [ ] **Step 7a: Manual syntax verification independent of the `perf_framework` package**

Render the template directly with `jinja2.Template` (no `TemplateRenderer`/`perf_framework` import needed) using the same `_BASE_CONTEXT` from Step 1, write the output to a temp file, and confirm it's valid Python with `compile(code, '<generated>', 'exec')`. This isolates template-indentation/whitespace correctness from the pre-existing, unrelated package-import issue. Expected: no `SyntaxError`.

- [ ] **Step 8: Commit**

```bash
git add run_test.sh templates/rest-api-jwt.py.j2 cli/tests/test_templates.py
git commit -m "feat: resolve archive document/attachment per-tenant instead of one hardcoded id"
```

---

### Task 2: Config schema update and skill-doc mirror

**Files:**
- Modify: `projects/bcas-add-in-config.json`
- Modify: `.claude/skills/perf-execute/SKILL.md`

**Interfaces:**
- Consumes: Task 1's exact flag names `dynamic_document_id` / `dynamic_attachment`.

- [ ] **Step 1: Replace `path_params` with the new flags in `projects/bcas-add-in-config.json`**

For the `/api/v1/archive/documents/{documentId}` endpoint, remove its `path_params` key and add `"dynamic_document_id": true`.

For the `/api/v1/archive/documents/{documentId}/attachments/{attachmentIdx}` endpoint, remove its `path_params` key and add `"dynamic_document_id": true, "dynamic_attachment": true`.

Leave every other endpoint (including the existing `/api/v1/search` entry and its `payload`) exactly as-is — `/api/v1/search`'s presence as a `POST` to that exact path is what Task 1's `run_test.sh` logic keys off of.

Before staging, confirm `credentials` is `{}` in what you're about to commit (per this repo's established convention — `git diff --cached projects/bcas-add-in-config.json` and grep for JWT-shaped strings; the working copy may have live tokens from local testing that must never be committed).

- [ ] **Step 2: Update the illustrative snippet in `.claude/skills/perf-execute/SKILL.md`**

In the "4. Render Locust File" section's Python snippet (doc-only, this code is not executed — `run_test.sh` is authoritative), add a `search_payload` line mirroring Task 1's `run_test.sh` logic, with a one-line comment noting it resolves the archive-document endpoints' IDs per-tenant instead of using one hardcoded value.

- [ ] **Step 3: Commit**

```bash
git add projects/bcas-add-in-config.json .claude/skills/perf-execute/SKILL.md
git commit -m "feat: enable per-tenant archive document resolution on bcas-add-in"
```

(Live end-to-end verification against the real service — confirming a multi-tenant run now shows near-zero failures on the two archive endpoints — happens after this plan completes, run directly by the project owner, not as part of either task: it needs VPN/AWS SSO/live credentials that aren't available to a dispatched implementer.)
