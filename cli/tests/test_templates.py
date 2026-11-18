import importlib.util
import json
import time
from pathlib import Path
from perf_framework.template_renderer import TemplateRenderer


class _FakeTotal:
    def __init__(self, num_requests=0, num_failures=0):
        self.num_requests = num_requests
        self.num_failures = num_failures


class _FakeStats:
    def __init__(self, total):
        self.total = total


class _FakeRunner:
    def __init__(self, total):
        self.stats = _FakeStats(total)


_BASE_CONTEXT_NO_TYPE = {
    "base_url": "https://api.example.com",
    "jwt_tokens": ["tok1"],
    "endpoints": [
        {"name": "ep", "method": "GET", "path": "/api/v1/health", "payload": None},
    ],
}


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


def test_attachment_fallback_search_rendered_only_when_configured(tmp_path):
    _, code_without = _render_and_import(tmp_path, _BASE_CONTEXT)
    assert "if not self.attachment_location:" not in code_without

    context = dict(_BASE_CONTEXT)
    context["attachment_search_payload"] = '{"queryObject": {"data": [{"field": "attachment", "values": ["true"]}]}}'
    _, code_with = _render_and_import(tmp_path, context)
    assert "if not self.attachment_location:" in code_with
    assert '"field": "attachment"' in code_with
    assert code_with.count('name="/api/v1/search"') == 2


def test_steady_or_absent_test_type_renders_no_shape_code(tmp_path):
    _, code = _render_and_import(tmp_path, _BASE_CONTEXT_NO_TYPE)
    assert "LoadTestShape" not in code
    assert "stage_log.jsonl" not in code
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "steady"
    _, code2 = _render_and_import(tmp_path, context)
    assert "LoadTestShape" not in code2


def test_step_stress_shape_ramps_and_logs_stages(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, code = _render_and_import(tmp_path, context)
    assert "class StepStressShape(LoadTestShape):" in code
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() == (20, 10)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 80
    assert shape.tick() == (30, 10)

    log_lines = (tmp_path / "stage_log.jsonl").read_text().strip().splitlines()
    assert len(log_lines) == 3
    assert json.loads(log_lines[0])["target_users"] == 10
    assert json.loads(log_lines[1])["target_users"] == 20
    assert json.loads(log_lines[2])["target_users"] == 30


def test_step_stress_shape_stops_after_two_consecutive_broken_steps(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)  # step 0

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 80  # step 0's ratio: 80/100 = 0.8 >= 0.5 -> 1 broken
    assert shape.tick() == (20, 10)  # step 1 begins, test continues (only 1 consecutive so far)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 160  # step 1's ratio: 80/100 = 0.8 >= 0.5 -> 2 consecutive
    assert shape.tick() is None  # stops


def test_step_stress_shape_uses_per_step_delta_not_cumulative_ratio(tmp_path, monkeypatch):
    # Step 0 is badly broken (90% fail), but step 1 is completely healthy on
    # its OWN new traffic (0 new failures out of 100 new requests). A correct
    # implementation computes each step's ratio from the DELTA against the
    # previous snapshot and must continue past step 1. A buggy implementation
    # using the cumulative ratio since test start (900/1100 = 0.818, still
    # "broken") would wrongly count step 1 as a second consecutive broken
    # step and stop here instead.
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)  # step 0 begins

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 1000
    shape.runner.stats.total.num_failures = 900  # step 0: 900/1000 = 0.9, broken (1st consecutive)
    assert shape.tick() == (20, 10)  # step 1 begins; test continues (only 1 so far)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 1100
    shape.runner.stats.total.num_failures = 900  # step 1's OWN delta: 0/100 = 0.0, healthy
    assert shape.tick() == (30, 10)  # must continue — step 1 reset the consecutive-broken counter


def test_step_stress_shape_stops_normally_at_max_users(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 20, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)   # step 0: 10 users
    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() == (20, 10)   # step 1: 20 users (== max_users)
    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() is None       # step 2 would exceed the steps-to-max buffer -> natural stop


def test_spike_shape_three_phases_and_fast_transitions(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "spike"
    context["spike_profile"] = {
        "baseline_users": 50, "spike_users": 500,
        "spike_duration": 10, "baseline_duration": 20,
    }
    module, code = _render_and_import(tmp_path, context)
    assert "class SpikeShape(LoadTestShape):" in code
    monkeypatch.chdir(tmp_path)
    shape = module.SpikeShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]

    fake_time["t"] = 5.0
    assert shape.tick() == (50, 5000)    # baseline phase; fast spawn rate = max(500,50)*10

    fake_time["t"] = 25.0
    assert shape.tick() == (500, 5000)   # spike phase

    fake_time["t"] = 45.0
    assert shape.tick() == (50, 5000)    # recovery phase

    fake_time["t"] = 50.0
    assert shape.tick() is None          # total_end = 2*20+10 = 50

    log_lines = (tmp_path / "stage_log.jsonl").read_text().strip().splitlines()
    assert [json.loads(l)["stage"] for l in log_lines] == ["baseline", "spike", "recovery"]
