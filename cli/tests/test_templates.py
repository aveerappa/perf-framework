import importlib.util
from pathlib import Path
from perf_framework.template_renderer import TemplateRenderer


def _render_and_import(tmp_path, context):
    """Render template and import as a module for testing."""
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
         "weight": 1, "payload": {"queryObject": {}}},
        {"name": "doc_ep", "method": "GET", "path": "/api/v1/archive/documents/{documentId}",
         "weight": 1, "dynamic_document_id": True},
        {"name": "attach_ep", "method": "GET",
         "path": "/api/v1/archive/documents/{documentId}/attachments/{attachmentIdx}",
         "weight": 1, "dynamic_document_id": True, "dynamic_attachment": True},
    ],
}


def test_resolve_archive_target_picks_first_doc_and_its_attachment(tmp_path):
    """Test that _resolve_archive_target returns first doc with attachment."""
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    search_json = {
        "date_groups": [{"documents": [
            {"_id": "doc-a", "fields": {"has_attachment": [False]}},
            {"_id": "doc-b", "fields": {"has_attachment": [True], "storage_location": ["s3://bucket/doc-b.zstd"]}},
        ]}]
    }
    assert module._resolve_archive_target(search_json) == ("doc-b", "s3://bucket/doc-b.zstd")


def test_resolve_archive_target_no_attachment_anywhere(tmp_path):
    """Test that _resolve_archive_target returns doc without attachment if none has one."""
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    search_json = {
        "date_groups": [{"documents": [
            {"_id": "doc-a", "fields": {"has_attachment": [False]}},
        ]}]
    }
    assert module._resolve_archive_target(search_json) == ("doc-a", None)


def test_resolve_archive_target_empty_results(tmp_path):
    """Test that _resolve_archive_target handles empty results."""
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert module._resolve_archive_target({"date_groups": []}) == (None, None)


def test_resolve_archive_target_missing_date_groups_key(tmp_path):
    """Test that _resolve_archive_target handles missing date_groups key."""
    module, _ = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert module._resolve_archive_target({}) == (None, None)


def test_rest_api_jwt_template():
    """Test REST API JWT template renders valid Locust code."""
    templates_dir = Path.home() / "perf-framework/templates"
    renderer = TemplateRenderer(templates_dir)

    context = {
        "base_url": "https://api.example.com",
        "jwt_tokens": [
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9-second-token",
        ],
        "endpoints": [
            {
                "name": "create_order",
                "method": "POST",
                "path": "/api/v1/orders",
                "weight": 1,
                "payload": {"product_id": 123, "quantity": 2}
            },
            {
                "name": "get_order",
                "method": "GET",
                "path": "/api/v1/orders/123",
                "weight": 1,
                "payload": None
            }
        ]
    }

    code = renderer.render("rest-api-jwt.py.j2", context)

    # Verify valid Python syntax
    is_valid, error = renderer.validate_syntax(code)
    assert is_valid, f"Generated code has syntax error: {error}"

    # Verify key components present
    assert "from locust import HttpUser, task" in code
    assert 'host = "https://api.example.com"' in code
    assert "import itertools" in code
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..." in code
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9-second-token" in code
    assert "_token_cycle" in code
    assert 'self.client.post' in code
    assert '"/api/v1/orders"' in code
    assert 'self.client.get' in code
    assert '"/api/v1/orders/123"' in code
    assert "'product_id': 123" in code
    assert "'quantity': 2" in code


def test_dynamic_endpoints_render_skip_guards_and_stats_names(tmp_path):
    """Test that dynamic endpoints render skip guards and proper stat names."""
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
    """Test that templates without search_payload omit resolution call but keep safety defaults."""
    context = dict(_BASE_CONTEXT)
    context["search_payload"] = None
    _, code = _render_and_import(tmp_path, context)
    # Safety defaults always present (Global Constraints) ...
    assert "self.document_id = None" in code
    # ... but no network resolution call or helper function without a search endpoint configured
    assert "_resolve_archive_target" not in code
    assert 'name="/api/v1/search"' not in code


def test_project_without_any_dynamic_endpoints_is_unaffected(tmp_path):
    """Test that templates without dynamic endpoints are unaffected."""
    context = {
        "base_url": "https://api.example.com",
        "jwt_tokens": ["tok1"],
        "search_payload": None,
        "endpoints": [
            {"name": "get_order", "method": "GET", "path": "/api/v1/orders/123", "weight": 1, "payload": None},
        ],
    }
    _, code = _render_and_import(tmp_path, context)
    assert "_resolve_archive_target" not in code
    assert "self.document_id" not in code


def test_resolution_summary_counters_and_listener_present(tmp_path):
    """Test that resolution summary counters and listener are emitted when search_payload is set."""
    _, code = _render_and_import(tmp_path, _BASE_CONTEXT)
    # Counters and listener should be present
    assert "_resolution_stats" in code
    assert "_resolution_stats_lock" in code
    assert "@events.test_stop.add_listener" in code
    assert "_print_resolution_summary" in code
    assert "Archive document resolution:" in code
    assert "from locust import events" in code
