#!/usr/bin/env python3
"""
API Configuration Validator
Pre-validates API endpoints and credentials before running performance tests.
Catches configuration issues early to prevent wasted test runs.

Usage:
    python validate_config.py config.json
    python validate_config.py --config bcas-add-in-config.json
"""

import sys
import json
import requests
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
import argparse


class APIValidator:
    """Validates API configuration and endpoints before testing."""

    def __init__(self, config_file):
        self.config_file = Path(config_file)
        self.issues = []
        self.warnings = []
        self.successes = []

        if not self.config_file.exists():
            raise FileNotFoundError(f"Config file not found: {config_file}")

        with open(self.config_file) as f:
            self.config = json.load(f)

    def validate_all(self):
        """Run all validation checks."""
        print("🔍 API Configuration Validator")
        print("=" * 70)
        print(f"Config: {self.config_file}")
        print(f"Service: {self.config.get('service_name', 'Unknown')}")
        print(f"Base URL: {self.config['base_url']}")
        print("=" * 70)

        self.check_jwt_token()
        self.check_base_url()
        self.check_authentication()
        self.check_critical_endpoints()
        self.check_configuration_values()

        self.print_summary()
        return len(self.issues) == 0

    def check_jwt_token(self):
        """Validate JWT token expiration."""
        print("\n1️⃣  Checking JWT Token...")

        creds = self.config.get('credentials', {})
        jwt_tokens = creds.get('jwt_tokens')

        if isinstance(jwt_tokens, dict) and jwt_tokens:
            for mailbox, token in jwt_tokens.items():
                self._check_jwt_token_expiry(token, mailbox)
            return

        if 'jwt_token' not in creds:
            if 'session_cookie' in creds:
                print("   Cookie-based auth configured; no JWT token to validate.")
                return
            if 'access_token' in creds:
                print("   OAuth2 bearer token configured; no JWT token to validate.")
                return
            self.warnings.append("No JWT token in config (may not be needed)")
            return

        self._check_jwt_token_expiry(creds['jwt_token'])

    def _check_jwt_token_expiry(self, token, mailbox=None):
        """Decode a single JWT token and record its expiry status.

        When mailbox is given, every recorded message and printed line is
        prefixed with it (e.g. "✅ [user@example.com] JWT token valid...").
        """
        prefix = f"[{mailbox}] " if mailbox else ""

        try:
            # Decode without verification to read claims
            import jwt as jwt_lib
            decoded = jwt_lib.decode(token, options={"verify_signature": False})

            exp = decoded.get('exp')
            iat = decoded.get('iat')

            if exp:
                exp_time = datetime.fromtimestamp(exp)
                now = datetime.now()

                print(f"   {prefix}Issued at: {datetime.fromtimestamp(iat) if iat else 'Unknown'}")
                print(f"   {prefix}Expires at: {exp_time}")
                print(f"   {prefix}Current time: {now}")

                if now.timestamp() > exp:
                    self.issues.append(
                        f"❌ {prefix}JWT token EXPIRED at {exp_time} "
                        f"({(now.timestamp() - exp) / 3600:.1f} hours ago)"
                    )
                else:
                    time_left_min = (exp_time - now).total_seconds() / 60
                    if time_left_min < 5:
                        self.warnings.append(
                            f"⚠️ {prefix}JWT token expires in {time_left_min:.1f} minutes - "
                            "may expire during test"
                        )
                    else:
                        self.successes.append(
                            f"✅ {prefix}JWT token valid for {time_left_min:.0f} minutes"
                        )
        except ImportError:
            self.warnings.append(f"⚠️ {prefix}PyJWT not installed - cannot validate token expiry")
        except Exception as e:
            self.warnings.append(f"⚠️ {prefix}Could not decode JWT token: {e}")

    def _representative_jwt_token(self, creds):
        """Pick one token to use for live HTTP checks (auth + endpoint sampling).

        Prefers the first mailbox (alphabetically) in a non-empty jwt_tokens
        pool; falls back to the legacy singular jwt_token.
        """
        jwt_tokens = creds.get('jwt_tokens')
        if isinstance(jwt_tokens, dict) and jwt_tokens:
            return jwt_tokens[sorted(jwt_tokens)[0]]
        return creds.get('jwt_token')

    def check_base_url(self):
        """Check if base URL is reachable."""
        print("\n2️⃣  Checking Base URL Reachability...")

        base_url = self.config['base_url']

        # Try health endpoints
        health_paths = [
            '/api/health',
            '/api/v1/health',
            '/health',
            '/healthz',
            '/api/ping'
        ]

        for path in health_paths:
            url = f"{base_url}{path}"
            try:
                resp = requests.get(url, timeout=5)
                if resp.status_code == 200:
                    self.successes.append(f"✅ Health endpoint reachable: {path}")
                    print(f"   ✓ {path} → {resp.status_code}")
                    return
                else:
                    print(f"   ✗ {path} → {resp.status_code}")
            except requests.RequestException:
                print(f"   ✗ {path} → Connection failed")

        self.issues.append(f"❌ No health endpoint reachable at {base_url}")

    def check_authentication(self):
        """Test authentication with provided credentials."""
        print("\n3️⃣  Checking Authentication...")

        creds = self.config.get('credentials', {})
        if not creds:
            self.warnings.append("⚠️ No credentials in config")
            return

        # Build auth headers
        headers = {'Content-Type': 'application/json'}

        jwt_tokens = creds.get('jwt_tokens')
        has_jwt_pool = isinstance(jwt_tokens, dict) and jwt_tokens

        if has_jwt_pool or 'jwt_token' in creds:
            headers['Authorization'] = f"Bearer {self._representative_jwt_token(creds)}"
            auth_type = "JWT"
        elif 'api_key' in creds:
            key_header = creds.get('header_name', 'X-API-Key')
            headers[key_header] = creds['api_key']
            auth_type = "API Key"
        elif 'bearer_token' in creds:
            headers['Authorization'] = f"Bearer {creds['bearer_token']}"
            auth_type = "Bearer Token"
        elif 'session_cookie' in creds:
            cookie_name = creds.get('cookie_name', 'bcas-session')
            headers['Cookie'] = f"{cookie_name}={creds['session_cookie']}"
            auth_type = "Session Cookie"
        elif 'access_token' in creds:
            headers['Authorization'] = f"Bearer {creds['access_token']}"
            auth_type = "OAuth2 Bearer Token"
        else:
            self.warnings.append("⚠️ Unknown credential type")
            return

        print(f"   Auth type: {auth_type}")

        # Test authenticated endpoints
        auth_test_paths = [
            '/api/v1/me',
            '/api/me',
            '/api/v1/user',
            '/api/user'
        ]

        base_url = self.config['base_url']

        for path in auth_test_paths:
            url = f"{base_url}{path}"
            try:
                resp = requests.get(url, headers=headers, timeout=5)
                if resp.status_code == 200:
                    self.successes.append(f"✅ Authentication working: {path}")
                    print(f"   ✓ {path} → {resp.status_code} (authenticated)")
                    return
                elif resp.status_code == 401:
                    print(f"   ✗ {path} → 401 Unauthorized")
                    self.issues.append(
                        f"❌ Authentication failed (401) - token may be invalid or expired"
                    )
                    return
                elif resp.status_code == 404:
                    print(f"   ✗ {path} → 404 Not Found")
                else:
                    print(f"   ✗ {path} → {resp.status_code}")
            except requests.RequestException as e:
                print(f"   ✗ {path} → {e}")

        self.warnings.append("⚠️ Could not verify authentication (no test endpoint found)")

    def check_critical_endpoints(self):
        """Sample test critical endpoints from config."""
        print("\n4️⃣  Sampling Critical Endpoints...")

        endpoints = self.config.get('endpoints', [])
        if not endpoints:
            self.warnings.append("⚠️ No endpoints defined in config")
            return

        # Test first 5 endpoints
        sample_size = min(5, len(endpoints))
        print(f"   Testing {sample_size} of {len(endpoints)} endpoints...")

        base_url = self.config['base_url']
        creds = self.config.get('credentials', {})

        # Build auth headers
        headers = {'Content-Type': 'application/json'}
        jwt_tokens = creds.get('jwt_tokens')
        has_jwt_pool = isinstance(jwt_tokens, dict) and jwt_tokens
        if has_jwt_pool or 'jwt_token' in creds:
            headers['Authorization'] = f"Bearer {self._representative_jwt_token(creds)}"
        elif 'session_cookie' in creds:
            cookie_name = creds.get('cookie_name', 'bcas-session')
            headers['Cookie'] = f"{cookie_name}={creds['session_cookie']}"
        elif 'access_token' in creds:
            headers['Authorization'] = f"Bearer {creds['access_token']}"

        failed_count = 0
        skipped_count = 0

        for endpoint in endpoints[:sample_size]:
            path = endpoint['path']
            method = endpoint['method']

            if endpoint.get('dynamic_document_id') or endpoint.get('dynamic_document_download') or endpoint.get('dynamic_attachment'):
                path = self._resolve_dynamic_path(endpoint, endpoints, base_url, headers)
                if path is None:
                    print(f"   - {method} {endpoint['path']} → skipped (no matching document for the representative account)")
                    skipped_count += 1
                    continue

            # Replace path params with test values
            elif '{' in path and 'path_params' in endpoint:
                for param, value in endpoint['path_params'].items():
                    path = path.replace(f'{{{param}}}', str(value))

            url = f"{base_url}{path}"

            try:
                if method == 'GET':
                    resp = requests.get(url, headers=headers, timeout=5)
                elif method == 'POST':
                    payload = endpoint.get('payload', {})
                    resp = requests.post(url, json=payload, headers=headers, timeout=5)
                elif method == 'PUT':
                    payload = endpoint.get('payload', {})
                    resp = requests.put(url, json=payload, headers=headers, timeout=5)
                elif method == 'DELETE':
                    resp = requests.delete(url, headers=headers, timeout=5)
                else:
                    continue

                # Evaluate response
                if 200 <= resp.status_code < 300:
                    print(f"   ✓ {method} {path} → {resp.status_code}")
                elif resp.status_code == 401:
                    print(f"   ✗ {method} {path} → 401 Unauthorized")
                    self.issues.append(f"❌ {method} {path}: Authentication failed")
                    failed_count += 1
                elif resp.status_code == 404:
                    print(f"   ✗ {method} {path} → 404 Not Found")
                    self.warnings.append(f"⚠️ {method} {path}: Endpoint not found - check path")
                    failed_count += 1
                elif resp.status_code == 502:
                    print(f"   ✗ {method} {path} → 502 Bad Gateway")
                    self.issues.append(f"❌ {method} {path}: Backend service unavailable")
                    failed_count += 1
                elif resp.status_code == 400:
                    print(f"   ✗ {method} {path} → 400 Bad Request")
                    self.warnings.append(f"⚠️ {method} {path}: Invalid payload format")
                    failed_count += 1
                else:
                    print(f"   ✗ {method} {path} → {resp.status_code}")
                    self.warnings.append(f"⚠️ {method} {path}: Unexpected status {resp.status_code}")
                    failed_count += 1

            except requests.RequestException as e:
                print(f"   ✗ {method} {path} → Connection error")
                self.issues.append(f"❌ {method} {path}: {e}")
                failed_count += 1

        tested_count = sample_size - skipped_count
        if failed_count == 0:
            self.successes.append(f"✅ All {tested_count} sampled endpoints working")
        elif failed_count < tested_count:
            self.warnings.append(
                f"⚠️ {failed_count}/{tested_count} sampled endpoints failed"
            )
        else:
            self.issues.append(
                f"❌ All {tested_count} sampled endpoints failed - check config"
            )

    @staticmethod
    def _pick_archive_target(search_json, need_attachment):
        """Return (document_id, storage_location) from a search response, mirroring the load test's own pick.

        Two response shapes are supported: bcas-add-in's /api/v1/search
        (date_groups[]/documents[]) and WCA's /searches/run/search, confirmed
        live on 2026-11-26 to be a flat {"data": [...]} array.
        """
        first_document_id = None
        if 'data' in search_json:
            docs = search_json.get('data', [])
        else:
            docs = [
                doc
                for group in search_json.get('date_groups', [])
                for doc in group.get('documents', [])
            ]
        for doc in docs:
            doc_id = doc.get('_id')
            if not doc_id:
                continue
            first_document_id = first_document_id or doc_id
            fields = doc.get('fields', {})
            if fields.get('has_attachment', [False])[0] and fields.get('storage_location'):
                return doc_id, fields['storage_location'][0]
        return (None, None) if need_attachment else (first_document_id, None)

    def _resolve_dynamic_path(self, endpoint, endpoints, base_url, headers):
        """Build a real path for a dynamic endpoint, or None if this account has no suitable document.

        Generalized to work for both bcas-add-in (flat /api/v1/search, path
        placeholders like /api/archive/documents/{documentId}) and WCA
        (tenant-scoped /{tenantId}/searches/run/search, path placeholders
        like /api/{tenantId}/documents/{documentId}) by using the project's
        own configured search endpoint and the target endpoint's own path
        template instead of hardcoded literals.
        """
        need_attachment = bool(endpoint.get('dynamic_attachment'))
        search_endpoint = next(
            (e for e in endpoints if e.get('method') == 'POST' and (e.get('is_search_endpoint') or e.get('path') == '/api/v1/search')),
            None
        )
        if not search_endpoint:
            return None

        search_path = search_endpoint['path']
        for param, value in search_endpoint.get('path_params', {}).items():
            search_path = search_path.replace(f'{{{param}}}', str(value))

        payloads = [search_endpoint.get('payload')]
        attachment_endpoint = next(
            (e for e in endpoints if e.get('dynamic_attachment') and e.get('attachment_search_payload')),
            None
        )
        if attachment_endpoint:
            payloads.append(attachment_endpoint['attachment_search_payload'])

        tenant_id = self.config.get('tenant_id', '')
        for payload in payloads:
            try:
                resp = requests.post(f"{base_url}{search_path}", json=payload, headers=headers, timeout=15)
            except requests.RequestException:
                continue
            if not resp.ok:
                continue
            document_id, location = self._pick_archive_target(resp.json(), need_attachment)
            if not document_id:
                continue
            path = endpoint['path']
            path = path.replace('{tenantId}', tenant_id)
            path = path.replace('{documentId}', document_id)
            path = path.replace('{attachmentIdx}', '0')
            if need_attachment:
                path = f"{path}?location={quote(location, safe='')}"
            return path
        return None

    def check_configuration_values(self):
        """Validate configuration values."""
        print("\n5️⃣  Checking Configuration Values...")

        load_profile = self.config.get('load_profile', {})

        # Check required fields
        if 'users' not in load_profile:
            self.issues.append("❌ Missing 'users' in load_profile")
        elif load_profile['users'] <= 0:
            self.issues.append("❌ 'users' must be > 0")
        else:
            print(f"   ✓ Users: {load_profile['users']}")

        if 'spawn_rate' not in load_profile:
            self.issues.append("❌ Missing 'spawn_rate' in load_profile")
        elif load_profile['spawn_rate'] <= 0:
            self.issues.append("❌ 'spawn_rate' must be > 0")
        else:
            print(f"   ✓ Spawn rate: {load_profile['spawn_rate']}/sec")

        if 'duration' not in load_profile:
            self.issues.append("❌ Missing 'duration' in load_profile")
        elif load_profile['duration'] <= 0:
            self.issues.append("❌ 'duration' must be > 0")
        else:
            print(f"   ✓ Duration: {load_profile['duration']}s ({load_profile['duration']/60:.1f} min)")

        # Check SLA thresholds
        sla = self.config.get('sla', {})
        if sla:
            print(f"   ✓ SLA thresholds defined")
            if 'p95_ms' in sla:
                print(f"     - P95: < {sla['p95_ms']}ms")
            if 'error_rate' in sla:
                print(f"     - Error rate: < {sla['error_rate']*100:.1f}%")

    def print_summary(self):
        """Print validation summary."""
        print("\n" + "=" * 70)
        print("📊 VALIDATION SUMMARY")
        print("=" * 70)

        if self.successes:
            print(f"\n✅ Passed ({len(self.successes)}):")
            for success in self.successes:
                print(f"   {success}")

        if self.warnings:
            print(f"\n⚠️  Warnings ({len(self.warnings)}):")
            for warning in self.warnings:
                print(f"   {warning}")

        if self.issues:
            print(f"\n❌ Issues ({len(self.issues)}):")
            for issue in self.issues:
                print(f"   {issue}")

        print("\n" + "=" * 70)

        if self.issues:
            print("❌ VALIDATION FAILED")
            print("Fix the issues above before running performance tests.")
            print("\nRecommended actions:")
            if any("EXPIRED" in issue for issue in self.issues):
                print("  1. Refresh JWT token (current token expired)")
            if any("401" in issue for issue in self.issues):
                print("  2. Verify authentication credentials")
            if any("404" in issue for issue in self.issues):
                print("  3. Check endpoint paths (may have wrong prefix)")
            if any("502" in issue for issue in self.issues):
                print("  4. Verify backend services are running")
        else:
            print("✅ VALIDATION PASSED")
            print("Configuration is ready for performance testing.")
            print("\nNext steps:")
            print("  1. Run smoke test: perf-framework execute --users 5 --duration 60")
            print("  2. If smoke test passes, run full test")

        print("=" * 70)


def main():
    parser = argparse.ArgumentParser(
        description='Validate API configuration before performance testing'
    )
    parser.add_argument(
        'config',
        nargs='?',
        default='config.json',
        help='Path to configuration file (default: config.json)'
    )
    parser.add_argument(
        '--config',
        dest='config_alt',
        help='Alternative way to specify config file'
    )

    args = parser.parse_args()
    config_file = args.config_alt or args.config

    try:
        validator = APIValidator(config_file)
        passed = validator.validate_all()

        sys.exit(0 if passed else 1)

    except FileNotFoundError as e:
        print(f"❌ Error: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    main()
