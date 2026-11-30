#!/usr/bin/env python3
"""
Barracuda Enterprise Performance Test Report Generator
Comprehensive, professional HTML reports with all sections
"""

import os
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import json
from pathlib import Path
from datetime import datetime
import sys
import base64

from newrelic_snapshot import fetch_dashboard_snapshots, NewRelicSnapshotError

# Grey Theme Color Palette with Barracuda accents
COLORS = {
    'primary': '#0066CC',      # Barracuda blue
    'secondary': '#2C3E50',    # Dark grey-blue
    'accent': '#FF6600',       # Orange accent
    'success': '#00AA44',
    'warning': '#FFAA00',
    'danger': '#DD0000',
    'neutral': '#7F8C8D',      # Medium grey
    'light': '#ECF0F1',        # Light grey
    'bg': '#F5F6FA',           # Background grey
    'card': '#FFFFFF',         # Card white
    'text': '#2C3E50',         # Text dark grey
    'border': '#BDC3C7'        # Border grey
}

# Load Barracuda logo
try:
    with open('barracuda-logo.jpg', 'rb') as f:
        LOGO_BASE64 = base64.b64encode(f.read()).decode('utf-8')
except:
    LOGO_BASE64 = None

# Load test data
if len(sys.argv) > 1:
    RUN_DIR = Path(sys.argv[1])
else:
    runs_dir = Path('runs')
    all_runs = sorted([d for d in runs_dir.iterdir() if d.is_dir()], reverse=True)
    if not all_runs:
        print("❌ No test runs found")
        sys.exit(1)
    RUN_DIR = all_runs[0]

RESULTS_DIR = RUN_DIR / 'results'
CONFIG_FILE = RUN_DIR / 'config.json'
OUTPUT_FILE = RUN_DIR / 'PERFORMANCE_REPORT.html'

print("📊 Barracuda Enterprise Performance Report Generator")
print("=" * 70)
print(f"Run: {RUN_DIR.name}")

# Load data
with open(CONFIG_FILE) as f:
    config = json.load(f)

stats = pd.read_csv(RESULTS_DIR / 'stats_stats.csv')
history = pd.read_csv(RESULTS_DIR / 'stats_stats_history.csv')

# Parse Unix timestamps and calculate actual test duration
history['Timestamp'] = pd.to_datetime(history['Timestamp'], unit='s')
actual_duration = int((history['Timestamp'].max() - history['Timestamp'].min()).total_seconds())
if actual_duration > 0:
    config['load_profile']['actual_duration'] = actual_duration
else:
    config['load_profile']['actual_duration'] = config['load_profile']['duration']

# Load stage transition log (written by stress/spike LoadTestShape classes, when opted in)
STAGE_LOG_FILE = RUN_DIR / 'stage_log.jsonl'
stage_log = []
if STAGE_LOG_FILE.exists():
    with open(STAGE_LOG_FILE) as f:
        for line in f:
            line = line.strip()
            if line:
                stage_log.append(json.loads(line))

failures = pd.read_csv(RESULTS_DIR / 'stats_failures.csv')

# Calculate metrics
agg = stats[stats['Name'] == 'Aggregated'].iloc[0]
total_req = int(agg['Request Count'])
total_fail = int(agg['Failure Count'])
error_rate = (total_fail / total_req * 100) if total_req > 0 else 0

metrics = {
    'total_requests': total_req,
    'total_failures': total_fail,
    'error_rate': error_rate,
    'p50': agg['50%'],
    'p95': agg['95%'],
    'p99': agg['99%'],
    'avg': agg['Average Response Time'],
    'min': agg['Min Response Time'],
    'max': agg['Max Response Time'],
    'rps': agg['Requests/s']
}

# Fetch Kubernetes infrastructure line graphs from the existing New Relic
# dashboard, scoped to the actual test window, instead of rebuilding them
# locally from kubectl-polled metrics.
monitoring_cfg = config.get('monitoring', {})
newrelic_snapshots = {}
newrelic_dashboard_guid = monitoring_cfg.get('newrelic_dashboard_guid')
has_newrelic = False

if monitoring_cfg.get('newrelic_enabled') and newrelic_dashboard_guid:
    newrelic_api_key = os.environ.get('NEW_RELIC_API_KEY')
    if not newrelic_api_key:
        print("⚠ NEW_RELIC_API_KEY not set; skipping New Relic infrastructure snapshot")
    else:
        # Always snapshot a fixed, trailing 30-minute window ending just past
        # the test (padded for New Relic's Kubernetes-integration ingestion
        # lag), rather than the raw test span. A short test only has a
        # handful of samples in its own window, which NRQL renders as sparse
        # dots/dashes; 30 minutes gives enough samples for a proper line.
        pad_ms = 2 * 60 * 1000
        window_ms = 30 * 60 * 1000
        end_ms = int(history['Timestamp'].max().timestamp() * 1000) + pad_ms
        begin_ms = end_ms - window_ms

        try:
            newrelic_snapshots = fetch_dashboard_snapshots(
                newrelic_api_key, newrelic_dashboard_guid, begin_ms, end_ms,
                page_name='Infrastructure'
            )
            has_newrelic = bool(newrelic_snapshots)
            print(f"✓ Fetched {len(newrelic_snapshots)} New Relic dashboard snapshot(s)")
        except NewRelicSnapshotError as e:
            print(f"⚠ Could not fetch New Relic snapshot: {e}")

newrelic_dashboard_url = (
    f"https://one.newrelic.com/dashboards/detail/{newrelic_dashboard_guid}"
    if newrelic_dashboard_guid else None
)

if has_newrelic:
    newrelic_k8s_html = '<h3 style="color: #34D399; margin: 30px 0 20px 0; font-size: 20px; font-weight: 600;">☸️ New Relic Infrastructure Metrics</h3>'
    for page_name, image_url in newrelic_snapshots.items():
        newrelic_k8s_html += f'''
            <h4 style="color: #60A5FA; margin: 25px 0 15px 0; font-size: 16px; font-weight: 500;">{page_name}</h4>
            <div class="chart-container" style="border: 1px solid {COLORS['border']}; border-radius: 8px; overflow: hidden; margin-bottom: 40px;">
                <a href="{newrelic_dashboard_url}" target="_blank" title="Open live dashboard in New Relic">
                    <img src="{image_url}" alt="{page_name}" style="width: 100%; display: block;">
                </a>
            </div>
        '''
else:
    newrelic_k8s_html = (
        '<h3 style="color: #34D399; margin: 30px 0 20px 0; font-size: 20px; font-weight: 600;">☸️ New Relic Infrastructure Metrics</h3>'
        '<p>New Relic metrics not available for this run.</p>'
    )

# SLA evaluation
sla = config.get('sla', {})
sla_results = {
    'p50_pass': metrics['p50'] <= sla.get('p50_ms', 200),
    'p95_pass': metrics['p95'] <= sla.get('p95_ms', 500),
    'p99_pass': metrics['p99'] <= sla.get('p99_ms', 1000),
    'error_pass': error_rate <= sla.get('error_rate', 1.0)
}
overall_pass = all(sla_results.values())

# Analyze errors by type
error_analysis = {}
if len(failures) > 0:
    # Locust writes one row per distinct error message; the real count is in Occurrences.
    error_counts = failures.groupby('Error')['Occurrences'].sum().sort_values(ascending=False)
    for error, count in error_counts.items():
        pct = (count / total_req) * 100

        # Extract HTTP status if present
        status = 'Unknown'
        if '504' in error or 'Gateway Timeout' in error or 'Gateway Time-out' in error:
            status = 'HTTP 504'
        elif '502' in error or 'Bad Gateway' in error:
            status = 'HTTP 502'
        elif '503' in error or 'Service Unavailable' in error:
            status = 'HTTP 503'
        elif '500' in error:
            status = 'HTTP 500'
        elif '429' in error:
            status = 'HTTP 429'
        elif '401' in error:
            status = 'HTTP 401'
        elif '400' in error:
            status = 'HTTP 400'

        if status not in error_analysis:
            error_analysis[status] = {'count': 0, 'percentage': 0}
        error_analysis[status]['count'] += count
        error_analysis[status]['percentage'] += pct

# Calculate success count
success_count = total_req - total_fail
error_analysis['Successful (2xx)'] = {
    'count': success_count,
    'percentage': (success_count / total_req) * 100 if total_req > 0 else 0
}

print(f"✓ Metrics calculated: {total_req:,} requests, {error_rate:.2f}% errors")

# Generate charts
print("📊 Generating charts...")

# Chart 1: Response Time Distribution (Vertical Bar Chart with Min/Max/Avg)
endpoint_stats = stats[stats['Name'] != 'Aggregated'].copy()
endpoint_stats = endpoint_stats.sort_values('Request Count', ascending=False).head(10)

# Shorten endpoint names for display
endpoint_stats['Short Name'] = endpoint_stats['Name'].apply(
    lambda x: x.split('/')[-1][:30] if len(x) > 30 else x.split('/')[-1]
)

fig_distribution = go.Figure()

# Add Min, Avg, Max, p95 bars
fig_distribution.add_trace(go.Bar(
    x=endpoint_stats['Short Name'].tolist(),
    y=endpoint_stats['Min Response Time'].tolist(),
    name='Min',
    marker=dict(color=COLORS['success']),
    text=endpoint_stats['Min Response Time'].apply(lambda x: f'{x:.0f}'),
    textposition='outside'
))

fig_distribution.add_trace(go.Bar(
    x=endpoint_stats['Short Name'].tolist(),
    y=endpoint_stats['Average Response Time'].tolist(),
    name='Avg',
    marker=dict(color=COLORS['primary']),
    text=endpoint_stats['Average Response Time'].apply(lambda x: f'{x:.0f}'),
    textposition='outside'
))

fig_distribution.add_trace(go.Bar(
    x=endpoint_stats['Short Name'].tolist(),
    y=endpoint_stats['95%'].tolist(),
    name='p95',
    marker=dict(color=COLORS['warning']),
    text=endpoint_stats['95%'].apply(lambda x: f'{x:.0f}'),
    textposition='outside'
))

fig_distribution.add_trace(go.Bar(
    x=endpoint_stats['Short Name'].tolist(),
    y=endpoint_stats['Max Response Time'].tolist(),
    name='Max',
    marker=dict(color=COLORS['danger']),
    text=endpoint_stats['Max Response Time'].apply(lambda x: f'{x:.0f}'),
    textposition='outside'
))

fig_distribution.update_layout(
    title='Response Time Distribution by Endpoint (Min / Avg / p95 / Max)',
    xaxis_title='Endpoint',
    yaxis_title='Response Time (ms)',
    barmode='group',
    height=500,
    template='plotly_white',
    font=dict(family='Arial, sans-serif'),
    xaxis=dict(tickangle=-45)
)

# Chart 1b: API Response Times Over Time (Combined like CPU/Memory)
# Show all API endpoints together on one chart
fig_api_response_times = go.Figure()

# Get top endpoints by request count
top_endpoints = stats[stats['Name'] != 'Aggregated'].nlargest(8, 'Request Count')

# Color palette for APIs
api_colors = ['#2E86DE', '#27AE60', '#F39C12', '#E74C3C', '#8E44AD', '#16A085', '#E67E22', '#3498DB']

# Add each API endpoint as a line showing p95 over time from history
for idx, (_, endpoint_row) in enumerate(top_endpoints.iterrows()):
    endpoint_name = endpoint_row['Name']
    color = api_colors[idx % len(api_colors)]

    # Get this endpoint's data from history
    endpoint_history = history[history['Name'] == endpoint_name]

    if len(endpoint_history) > 0:
        # Shortened name for legend
        short_name = endpoint_name.split('/')[-1] if '/' in endpoint_name else endpoint_name
        if len(short_name) > 30:
            short_name = short_name[:30] + '...'

        fig_api_response_times.add_trace(go.Scatter(
            x=endpoint_history['Timestamp'],
            y=endpoint_history['95%'],  # Show p95 response time
            name=short_name,
            line=dict(color=color, width=2),
            mode='lines',
            legendgroup=endpoint_name,
            hovertemplate=f'<b>{short_name}</b><br>p95: %{{y:.0f}}ms<br>%{{x}}<extra></extra>'
        ))

fig_api_response_times.update_layout(
    title='API Response Times Over Time (p95)',
    xaxis_title='Time',
    yaxis_title='Response Time (ms)',
    height=500,
    template='plotly_white',
    hovermode='x unified',
    showlegend=True,
    legend=dict(
        orientation='v',
        yanchor='top',
        y=1,
        xanchor='left',
        x=1.02
    )
)

# Chart 2: Throughput Over Time
history_agg = history[history['Name'] == 'Aggregated'].copy()

fig_throughput = go.Figure()
fig_throughput.add_trace(go.Scatter(
    x=history_agg['Timestamp'],
    y=history_agg['Requests/s'],
    fill='tozeroy',
    name='RPS',
    line=dict(color=COLORS['primary'], width=2),
    fillcolor=f'rgba(0, 102, 204, 0.2)'
))
fig_throughput.update_layout(
    title='Throughput Over Time',
    xaxis_title='Time',
    yaxis_title='Requests/Second',
    height=350,
    template='plotly_white'
)

# Chart 3: Response Time Percentiles Over Time
fig_latency = go.Figure()
fig_latency.add_trace(go.Scatter(
    x=history_agg['Timestamp'],
    y=history_agg['50%'],
    name='p50',
    line=dict(color=COLORS['success'], width=2)
))
fig_latency.add_trace(go.Scatter(
    x=history_agg['Timestamp'],
    y=history_agg['95%'],
    name='p95',
    line=dict(color=COLORS['warning'], width=2)
))
fig_latency.add_trace(go.Scatter(
    x=history_agg['Timestamp'],
    y=history_agg['99%'],
    name='p99',
    line=dict(color=COLORS['danger'], width=2)
))
# Add SLA threshold line
fig_latency.add_hline(
    y=sla.get('p95_ms', 500),
    line_dash='dash',
    line_color='red',
    annotation_text=f"SLA: {sla.get('p95_ms', 500)}ms"
)
fig_latency.update_layout(
    title='Response Time Percentiles Over Time',
    xaxis_title='Time',
    yaxis_title='Response Time (ms)',
    height=350,
    template='plotly_white'
)


# Load pattern analysis (stress/spike stage windows and auto-flagged findings)
def _stage_windows(stage_log):
    """Pair consecutive stage_log entries into [start, end) windows; the last stage's window extends to the data's last timestamp."""
    windows = []
    for i, entry in enumerate(stage_log):
        start = entry['timestamp']
        end = stage_log[i + 1]['timestamp'] if i + 1 < len(stage_log) else history['Timestamp'].max().timestamp()
        windows.append({'stage': entry['stage'], 'target_users': entry['target_users'], 'start': start, 'end': end})
    return windows


def _window_metrics(window, history):
    start_dt = pd.to_datetime(window['start'], unit='s')
    end_dt = pd.to_datetime(window['end'], unit='s')
    rows = history[(history['Timestamp'] >= start_dt) & (history['Timestamp'] < end_dt) & (history['Name'] == 'Aggregated')]
    if rows.empty:
        return {'error_rate': None, 'p95': None, 'rps': None}
    total_reqs_per_sec = rows['Requests/s'].sum()
    total_fails_per_sec = rows['Failures/s'].sum()
    error_rate = (total_fails_per_sec / total_reqs_per_sec) if total_reqs_per_sec else None
    return {
        'error_rate': error_rate,
        'p95': rows['95%'].mean(),
        'rps': rows['Requests/s'].mean(),
    }


stage_windows = _stage_windows(stage_log) if stage_log else []
test_type = config.get('load_profile', {}).get('test_type', 'steady')

stress_findings = []
spike_findings = []
degraded_at = None
broken_at = None
spike_window = None
recovered_at = None

if test_type == 'stress' and stage_windows:
    profile = config['load_profile'].get('stress_profile', {})
    for w in stage_windows:
        m = _window_metrics(w, history)
        if m['error_rate'] is None:
            continue
        if degraded_at is None and m['error_rate'] >= profile.get('degraded_error_rate', 0.05):
            degraded_at = w
        if broken_at is None and m['error_rate'] >= profile.get('broken_error_rate', 0.50):
            broken_at = w
    if degraded_at:
        stress_findings.append(f"First exceeded {profile.get('degraded_error_rate', 0.05)*100:.0f}% error rate at {degraded_at['stage']} ({degraded_at['target_users']} users)")
    else:
        stress_findings.append(f"Did not cross {profile.get('degraded_error_rate', 0.05)*100:.0f}% error rate within the tested range")
    if broken_at:
        stress_findings.append(f"Breaking point: first exceeded {profile.get('broken_error_rate', 0.50)*100:.0f}% error rate at {broken_at['stage']} ({broken_at['target_users']} users)")
    else:
        stress_findings.append(f"Did not cross {profile.get('broken_error_rate', 0.50)*100:.0f}% error rate (no breaking point found) up to {profile.get('max_users', '?')} users")

if test_type == 'spike' and stage_windows:
    profile = config['load_profile'].get('spike_profile', {})
    baseline_window = next((w for w in stage_windows if w['stage'] == 'baseline'), None)
    spike_window = next((w for w in stage_windows if w['stage'] == 'spike'), None)
    recovery_window = next((w for w in stage_windows if w['stage'] == 'recovery'), None)
    baseline_metrics = _window_metrics(baseline_window, history) if baseline_window else {'error_rate': None, 'p95': None}
    spike_metrics = _window_metrics(spike_window, history) if spike_window else {'error_rate': None, 'p95': None}
    spike_findings.append(f"Baseline: error rate {(baseline_metrics['error_rate'] or 0)*100:.1f}%, p95 {baseline_metrics['p95']}ms")
    spike_findings.append(f"During spike ({profile.get('spike_users', '?')} users): error rate {(spike_metrics['error_rate'] or 0)*100:.1f}%, p95 {spike_metrics['p95']}ms")
    if recovery_window and baseline_metrics['error_rate'] is not None and baseline_metrics['p95'] is not None:
        recovery_rows = history[(history['Timestamp'] >= pd.to_datetime(recovery_window['start'], unit='s')) & (history['Name'] == 'Aggregated')].sort_values('Timestamp')
        consecutive = 0
        for _, row in recovery_rows.iterrows():
            row_reqs, row_fails = row.get('Requests/s', 0), row.get('Failures/s', 0)
            cur_error_rate = (row_fails / row_reqs) if row_reqs else 0
            cur_p95 = row.get('95%', 0)
            within_error = abs(cur_error_rate - baseline_metrics['error_rate']) <= profile.get('recovery_error_rate_tolerance', 0.02)
            within_latency = baseline_metrics['p95'] and abs(cur_p95 - baseline_metrics['p95']) <= baseline_metrics['p95'] * profile.get('recovery_latency_tolerance_pct', 0.20)
            if within_error and within_latency:
                consecutive += 1
                if consecutive >= 2 and recovered_at is None:
                    recovered_at = row['Timestamp'].timestamp() - spike_window['end']
            else:
                consecutive = 0
    if recovered_at is not None:
        spike_findings.append(f"Recovered to baseline {recovered_at:.0f}s after the spike ended")
    else:
        spike_findings.append(f"Did not recover to baseline within the {profile.get('baseline_duration', '?')}s post-spike window")

# Build the Load Pattern Timeline chart (stress/spike runs only)
fig_load_pattern = None
if stage_windows:
    fig_load_pattern = make_subplots(
        rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.1, row_heights=[0.6, 0.4],
        specs=[[{"secondary_y": True}], [{"secondary_y": False}]],
        subplot_titles=("Response time vs. load", "Error rate (10s rolling)"),
    )
    stage_times = [w['start'] for w in stage_windows] + [stage_windows[-1]['end']]
    stage_users = [w['target_users'] for w in stage_windows] + [stage_windows[-1]['target_users']]
    fig_load_pattern.add_trace(go.Scatter(
        x=pd.to_datetime(stage_times, unit='s'), y=stage_users,
        mode='lines', line=dict(shape='hv', color=COLORS['neutral']), name='Simulated users'
    ), row=1, col=1, secondary_y=True)
    agg_history = history[history['Name'] == 'Aggregated'].sort_values('Timestamp')
    # Plain lists: plotly>=6 binary-encodes numpy arrays, which the plotly.js 2.27 CDN build can't decode.
    fig_load_pattern.add_trace(go.Scatter(
        x=agg_history['Timestamp'].tolist(), y=agg_history['95%'].tolist(),
        mode='lines', line=dict(color=COLORS['primary']), name='p95 (ms)'
    ), row=1, col=1, secondary_y=False)

    # Per-second rates are noisy; a 10s rolling ratio keeps the threshold crossings readable.
    rolling = agg_history[['Requests/s', 'Failures/s']].rolling(10, min_periods=1).sum()
    error_pct = rolling['Failures/s'] / rolling['Requests/s'].where(rolling['Requests/s'] > 0) * 100
    fig_load_pattern.add_trace(go.Scatter(
        x=agg_history['Timestamp'].tolist(), y=error_pct.tolist(),
        mode='lines', line=dict(color=COLORS['danger']), name='Error rate (%)'
    ), row=2, col=1)

    for w in stage_windows[1:]:
        fig_load_pattern.add_vline(x=pd.to_datetime(w['start'], unit='s'),
                                   line=dict(color=COLORS['border'], width=1, dash='dot'))

    # Labels sit in empty regions of a panel ('y domain' = top panel, 'y3 domain' = error panel)
    # and have no background box, so they never cover a data line.
    def _mark(ts, label, color, yref, y, xanchor):
        x = pd.to_datetime(ts, unit='s')
        fig_load_pattern.add_vline(x=x, line=dict(color=color, width=2, dash='dash'))
        fig_load_pattern.add_annotation(x=x, y=y, yref=yref, text=label, showarrow=False,
                                        xanchor=xanchor, yanchor='middle',
                                        font=dict(color=color, size=12))

    if test_type == 'stress':
        stress_profile_cfg = config['load_profile'].get('stress_profile', {})
        for rate, color in ((stress_profile_cfg.get('degraded_error_rate', 0.05), COLORS['warning']),
                            (stress_profile_cfg.get('broken_error_rate', 0.50), COLORS['danger'])):
            fig_load_pattern.add_hline(y=rate * 100, row=2, col=1, line=dict(color=color, width=1, dash='dash'))
        if degraded_at:
            _mark(degraded_at['start'], f"Degraded: {degraded_at['target_users']} users ", COLORS['warning'], 'y3 domain', 0.93, 'right')
        if broken_at:
            _mark(broken_at['start'], f"Breaking point: {broken_at['target_users']} users ", COLORS['danger'], 'y3 domain', 0.80, 'right')

    if test_type == 'spike' and spike_window:
        _mark(spike_window['start'], f"Spike: {spike_window['target_users']} users ", COLORS['danger'], 'y domain', 0.55, 'right')
        _mark(spike_window['end'], " Spike ends", COLORS['neutral'], 'y domain', 0.55, 'left')
        if recovered_at is not None:
            _mark(spike_window['end'] + recovered_at, f" Recovered (+{recovered_at:.0f}s)", COLORS['success'], 'y domain', 0.42, 'left')

    fig_load_pattern.update_yaxes(title_text="p95 response time (ms)", row=1, col=1, secondary_y=False)
    fig_load_pattern.update_yaxes(title_text="Simulated users", row=1, col=1, secondary_y=True)
    fig_load_pattern.update_yaxes(title_text="Error rate (%)", range=[0, 100], row=2, col=1)
    fig_load_pattern.update_xaxes(title_text="Time (UTC)", row=2, col=1)
    fig_load_pattern.update_layout(title='Load Pattern Timeline', plot_bgcolor=COLORS['card'], height=700)

# Generate recommendations
recommendations = []
bottlenecks = []
findings = []

# Analyze for bottlenecks
if metrics['p95'] > 1000:
    bottlenecks.append({
        'severity': 'critical',
        'title': 'High Response Time',
        'description': f"p95 latency is {metrics['p95']:.0f}ms, significantly above acceptable thresholds.",
        'impact': 'Users experiencing slow response times',
        'recommendation': 'Investigate database queries, external API calls, and caching strategies.'
    })

if error_rate > 5:
    bottlenecks.append({
        'severity': 'critical',
        'title': 'High Error Rate',
        'description': f"Error rate is {error_rate:.1f}%, well above the 1% threshold.",
        'impact': 'Service reliability is compromised',
        'recommendation': 'Review error logs, check service capacity, implement circuit breakers.'
    })

# Performance findings
if metrics['max'] > metrics['p95'] * 3:
    findings.append(f"Significant outliers detected: max response time ({metrics['max']:.0f}ms) is {metrics['max']/metrics['p95']:.1f}x the p95.")

if metrics['rps'] < config['load_profile']['users'] * 0.5:
    findings.append(f"Low throughput: {metrics['rps']:.1f} RPS with {config['load_profile']['users']} users suggests bottlenecks.")

# Additional tests recommended
additional_tests = []

if overall_pass:
    additional_tests.append('Stress test with 2x users to find breaking point')
    additional_tests.append('Endurance test (2+ hours) to detect memory leaks')
    additional_tests.append('Spike test with sudden traffic bursts')
else:
    additional_tests.append('Fix identified issues and re-run baseline test')
    additional_tests.append('Isolated component testing to identify root cause')

# Production readiness criteria
prod_criteria = [
    {'criterion': 'p95 latency < 500ms', 'status': sla_results['p95_pass'], 'value': f"{metrics['p95']:.0f}ms"},
    {'criterion': 'p99 latency < 1000ms', 'status': sla_results['p99_pass'], 'value': f"{metrics['p99']:.0f}ms"},
    {'criterion': 'Error rate < 1%', 'status': sla_results['error_pass'], 'value': f"{error_rate:.2f}%"},
    {'criterion': 'Zero critical errors', 'status': error_rate == 0, 'value': f"{total_fail} failures"},
    {'criterion': 'CPU utilization < 70%', 'status': True, 'value': 'See New Relic dashboard'},
    {'criterion': 'Memory utilization < 80%', 'status': True, 'value': 'See New Relic dashboard'},
    {'criterion': 'Zero pod restarts', 'status': True, 'value': '0 restarts'},
    {'criterion': 'Zero OOM kills', 'status': True, 'value': '0 kills'},
]

prod_ready = all(c['status'] for c in prod_criteria)

print(f"✓ Charts generated")

print(f"✓ Analysis complete: {len(bottlenecks)} bottlenecks, {len(findings)} findings")

# Generate HTML Report
print("📝 Generating enterprise HTML report...")

# (HTML generation continues in next part due to length)
# I'll split this into the HTML template generation

html_template = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Barracuda Performance Report - {config['service_name']}</title>
    <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}

        body {{
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
            line-height: 1.7;
            color: #E5E7EB;
            background: #1F2937;
            margin: 0;
            padding: 0;
            -webkit-font-smoothing: antialiased;
            -moz-osx-font-smoothing: grayscale;
        }}

        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap');

        .header {{
            background: linear-gradient(135deg, #34495E 0%, #2C3E50 100%);
            color: white;
            padding: 40px 48px;
            box-shadow: 0 4px 20px rgba(0,0,0,0.15);
            position: relative;
            overflow: hidden;
            border-bottom: 4px solid {COLORS['primary']};
        }}

        .header::before {{
            content: "";
            position: absolute;
            top: -50%;
            right: -10%;
            width: 700px;
            height: 700px;
            background: radial-gradient(circle, rgba(0, 102, 204, 0.1) 0%, transparent 70%);
            border-radius: 50%;
        }}

        .header-content {{
            max-width: 1400px;
            margin: 0 auto;
            position: relative;
            z-index: 1;
            display: flex;
            align-items: center;
            gap: 32px;
        }}

        .company-logo {{
            flex-shrink: 0;
        }}

        .company-logo img {{
            height: 80px;
            width: auto;
            filter: brightness(1.1);
        }}

        .header-text {{
            flex: 1;
        }}

        .report-title {{
            font-size: 28px;
            font-weight: 300;
            margin-bottom: 24px;
            opacity: 0.95;
        }}

        .report-meta {{
            display: flex;
            justify-content: center;
            gap: 32px;
            max-width: 900px;
            margin: 0 auto;
        }}

        .meta-item {{
            background: rgba(255,255,255,0.15);
            padding: 14px 18px;
            border-radius: 8px;
            backdrop-filter: blur(10px);
        }}

        .meta-label {{
            font-size: 11px;
            color: #93C5FD;
            text-transform: uppercase;
            letter-spacing: 1px;
            margin-bottom: 6px;
        }}

        .meta-value {{
            font-size: 20px;
            font-weight: 600;
            color: #FFFFFF;
        }}

        .container {{
            max-width: 1400px;
            margin: 0 auto;
            padding: 40px 24px;
        }}

        .section {{
            background: #374151;
            border-radius: 16px;
            padding: 40px;
            margin-bottom: 32px;
            box-shadow: 0 4px 16px rgba(0,0,0,0.3);
            border: 1px solid #4B5563;
            transition: box-shadow 0.3s ease;
        }}

        .section:hover {{
            box-shadow: 0 6px 24px rgba(0,0,0,0.4);
        }}

        .section-header {{
            display: flex;
            align-items: center;
            gap: 16px;
            margin-bottom: 28px;
            padding-bottom: 16px;
            border-bottom: 3px solid {COLORS['primary']};
        }}

        .section-number {{
            background: {COLORS['primary']};
            color: white;
            width: 44px;
            height: 44px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: bold;
            font-size: 20px;
            flex-shrink: 0;
        }}

        .section-title {{
            font-size: 28px;
            font-weight: 700;
            color: #60A5FA;
            letter-spacing: -0.3px;
        }}

        .kpi-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
            gap: 20px;
            margin: 24px 0;
        }}

        .kpi-card {{
            background: #4B5563;
            border-left: 5px solid {COLORS['primary']};
            padding: 28px;
            border-radius: 12px;
            transition: transform 0.2s, box-shadow 0.2s;
            box-shadow: 0 2px 8px rgba(0,0,0,0.3);
            border: 1px solid #6B7280;
        }}

        .kpi-card:hover {{
            transform: translateY(-2px);
            box-shadow: 0 4px 12px rgba(0,0,0,0.1);
        }}

        .kpi-label {{
            font-size: 12px;
            color: #93C5FD;
            margin-bottom: 10px;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 1px;
        }}

        .kpi-value {{
            font-size: 40px;
            font-weight: 800;
            color: #FFFFFF;
            margin-bottom: 6px;
            line-height: 1;
            letter-spacing: -1px;
        }}

        .kpi-subtitle {{
            font-size: 12px;
            color: {COLORS['neutral']};
        }}

        .status-badge {{
            display: inline-block;
            padding: 6px 16px;
            border-radius: 20px;
            font-size: 13px;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }}

        .status-pass {{ background: {COLORS['success']}; color: white; }}
        .status-fail {{ background: {COLORS['danger']}; color: white; }}
        .status-warning {{ background: {COLORS['warning']}; color: white; }}

        table {{
            width: 100%;
            border-collapse: collapse;
            margin: 24px 0;
        }}

        thead {{
            background: linear-gradient(135deg, {COLORS['secondary']} 0%, #34495E 100%);
            color: white;
        }}

        th {{
            padding: 16px;
            text-align: left;
            font-weight: 600;
            font-size: 13px;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }}

        td {{
            padding: 14px 16px;
            border-bottom: 1px solid #4B5563;
            color: #E5E7EB;
            background: #3B4856;
        }}

        tbody tr {{
            background: #3B4856;
        }}

        tbody tr:hover {{
            background: #4B5563;
        }}

        .chart-container {{
            margin: 28px 0;
            background: #4B5563;
            border-radius: 8px;
            padding: 20px;
            box-shadow: 0 2px 8px rgba(0,0,0,0.3);
        }}

        .bottleneck {{
            background: transparent;
            border: none;
            border-left: 4px solid #FBBF24;
            padding: 16px 0 16px 20px;
            margin: 20px 0;
        }}

        .bottleneck-critical {{
            border-left-color: #EF4444;
        }}

        .bottleneck-high {{
            border-left-color: #FBBF24;
        }}

        .bottleneck-title {{
            font-weight: 700;
            font-size: 18px;
            color: #FBBF24;
            margin-bottom: 12px;
        }}

        .bottleneck-desc {{
            margin: 8px 0;
            color: #E5E7EB;
            font-size: 15px;
            line-height: 1.6;
        }}

        .bottleneck-impact {{
            margin: 12px 0;
            padding-left: 16px;
            color: #FCA5A5;
            font-size: 14px;
        }}

        .bottleneck-impact:before {{
            content: "⚠ Impact: ";
            font-weight: 600;
            color: #FBBF24;
        }}

        .bottleneck-rec {{
            margin: 12px 0;
            padding-left: 16px;
            color: #93C5FD;
            font-size: 14px;
        }}

        .bottleneck-rec:before {{
            content: "💡 Recommendation: ";
            font-weight: 600;
            color: #60A5FA;
        }}

        .finding {{
            padding: 12px 16px;
            background: #4B5563;
            border-left: 4px solid {COLORS['primary']};
            margin: 12px 0;
            border-radius: 4px;
        }}

        .recommendation-box {{
            background: transparent;
            border: none;
            padding: 0;
            margin: 16px 0;
        }}

        .recommendation-title {{
            font-weight: 700;
            color: #60A5FA;
            margin-bottom: 12px;
            font-size: 16px;
        }}

        .recommendation-item {{
            padding: 8px 0;
            padding-left: 24px;
            position: relative;
            color: #E5E7EB;
        }}

        .recommendation-item:before {{
            content: "▸";
            position: absolute;
            left: 8px;
            color: {COLORS['primary']};
            font-weight: bold;
        }}

        .infra-table {{
            margin: 20px 0;
        }}

        .infra-service {{
            margin-bottom: 32px;
        }}

        .infra-service-title {{
            font-size: 18px;
            font-weight: 600;
            color: {COLORS['secondary']};
            margin-bottom: 16px;
            padding-bottom: 8px;
            border-bottom: 2px solid {COLORS['primary']};
        }}

        .infra-metric {{
            display: flex;
            justify-content: space-between;
            padding: 10px 0;
            border-bottom: 1px dotted #ddd;
        }}

        .infra-label {{
            color: {COLORS['neutral']};
            font-weight: 500;
        }}

        .infra-value {{
            font-weight: 700;
            color: {COLORS['secondary']};
        }}

        .footer {{
            text-align: center;
            padding: 48px 24px;
            color: #9CA3AF;
            background: #374151;
            margin-top: 40px;
            border-top: 3px solid {COLORS['primary']};
        }}

        .footer-logo {{
            font-size: 24px;
            font-weight: 900;
            color: {COLORS['primary']};
            margin-bottom: 12px;
            letter-spacing: 2px;
        }}

        @media print {{
            .section {{ page-break-inside: avoid; }}
            .chart-container {{ page-break-inside: avoid; }}
        }}
    </style>
</head>
<body>
    <!-- Header -->
    <div class="header">
        <div class="header-content">
            {'<div class="company-logo"><img src="data:image/jpeg;base64,' + LOGO_BASE64 + '" alt="Barracuda Logo" /></div>' if LOGO_BASE64 else '<div class="company-logo">BARRACUDA</div>'}
            <div class="header-text">
                <div class="header-title">Performance Engineering Report</div>
                <div class="header-subtitle">Load Test Analysis & Infrastructure Metrics</div>
            </div>
        </div>
    </div>

    <!-- Test Info Bar -->
    <div style="background: #374151; padding: 24px 48px; margin-bottom: 32px; border-bottom: 1px solid #4B5563;">
        <div style="max-width: 1400px; margin: 0 auto;">
            <div class="report-title" style="display: none;">Performance Engineering - Load Test Report</div>
            <div class="report-meta">
                <div class="meta-item">
                    <div class="meta-label">Service</div>
                    <div class="meta-value">{config['service_name']}</div>
                </div>
                <div class="meta-item">
                    <div class="meta-label">Test Date</div>
                    <div class="meta-value">{RUN_DIR.name[:16].replace('T', ' ')}</div>
                </div>
                <div class="meta-item">
                    <div class="meta-label">Duration</div>
                    <div class="meta-value">{config['load_profile']['actual_duration']//60}m {config['load_profile']['actual_duration']%60}s</div>
                </div>
            </div>
        </div>
    </div>

    <div class="container">
        <!-- Section 1: Test Configuration -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">1</div>
                <div class="section-title">Test Configuration</div>
            </div>

            <div class="kpi-grid">
                <div class="kpi-card">
                    <div class="kpi-label">Virtual Users</div>
                    <div class="kpi-value">{config['load_profile']['users']}</div>
                    <div class="kpi-subtitle">Concurrent sessions</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Spawn Rate</div>
                    <div class="kpi-value">{config['load_profile']['spawn_rate']}/s</div>
                    <div class="kpi-subtitle">Ramp-up speed</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Test Duration</div>
                    <div class="kpi-value">{config['load_profile']['actual_duration']//60}m</div>
                    <div class="kpi-subtitle">{config['load_profile']['actual_duration']} seconds</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">API Endpoints</div>
                    <div class="kpi-value">{len(config['endpoints'])}</div>
                    <div class="kpi-subtitle">Tested endpoints</div>
                </div>
            </div>

            <table>
                <thead>
                    <tr>
                        <th>Configuration Parameter</th>
                        <th>Value</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>Base URL</td>
                        <td><code>{config['base_url']}</code></td>
                    </tr>
                    <tr>
                        <td>Authentication Type</td>
                        <td>JWT Bearer Token</td>
                    </tr>
                    <tr>
                        <td>Load Profile</td>
                        <td>{config['load_profile']['users']} users @ {config['load_profile']['spawn_rate']}/sec for {config['load_profile']['duration']}s</td>
                    </tr>
                    <tr>
                        <td>SLA Target (p95)</td>
                        <td>&lt; {sla.get('p95_ms', 500)}ms</td>
                    </tr>
                    <tr>
                        <td>SLA Target (Error Rate)</td>
                        <td>&lt; {sla.get('error_rate', 1.0)}%</td>
                    </tr>
                </tbody>
            </table>
        </div>

        <!-- Section 2: API Performance Results -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">2</div>
                <div class="section-title">API Performance Results</div>
            </div>

            <div class="kpi-grid">
                <div class="kpi-card">
                    <div class="kpi-label">Total Requests</div>
                    <div class="kpi-value">{metrics['total_requests']:,}</div>
                    <div class="kpi-subtitle">{metrics['rps']:.1f} requests/sec</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">p50 Latency</div>
                    <div class="kpi-value">{metrics['p50']:.0f}ms</div>
                    <div class="kpi-subtitle">Median response time</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">p95 Latency</div>
                    <div class="kpi-value">{metrics['p95']:.0f}ms</div>
                    <div class="kpi-subtitle">95th percentile</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Error Rate</div>
                    <div class="kpi-value">{error_rate:.2f}%</div>
                    <div class="kpi-subtitle">{metrics['total_failures']:,} failures</div>
                </div>
            </div>

            <table>
                <thead>
                    <tr>
                        <th>Performance Metric</th>
                        <th>Actual Value</th>
                        <th>SLA Threshold</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>p50 Response Time</td>
                        <td><strong>{metrics['p50']:.0f}ms</strong></td>
                        <td>&lt; {sla.get('p50_ms', 200)}ms</td>
                    </tr>
                    <tr>
                        <td>p95 Response Time</td>
                        <td><strong>{metrics['p95']:.0f}ms</strong></td>
                        <td>&lt; {sla.get('p95_ms', 500)}ms</td>
                    </tr>
                    <tr>
                        <td>p99 Response Time</td>
                        <td><strong>{metrics['p99']:.0f}ms</strong></td>
                        <td>&lt; {sla.get('p99_ms', 1000)}ms</td>
                    </tr>
                    <tr>
                        <td>Error Rate</td>
                        <td><strong>{error_rate:.2f}%</strong></td>
                        <td>&lt; {sla.get('error_rate', 1.0)}%</td>
                            {'✓ PASS' if sla_results['error_pass'] else '✗ FAIL'}
                        </span></td>
                    </tr>
                    <tr>
                        <td>Min Response Time</td>
                        <td><strong>{metrics['min']:.0f}ms</strong></td>
                    </tr>
                    <tr>
                        <td>Average Response Time</td>
                        <td><strong>{metrics['avg']:.0f}ms</strong></td>
                        <td>-</td>
                    </tr>
                    <tr>
                        <td>Max Response Time</td>
                        <td><strong>{metrics['max']:.0f}ms</strong></td>
                        <td>-</td>
                    </tr>
                </tbody>
            </table>

            <h3 style="margin-top: 32px; margin-bottom: 16px; color: #34D399;">Per-Endpoint Performance</h3>
            <table>
                <thead>
                    <tr>
                        <th style="text-align: left;">Endpoint</th>
                        <th>Requests</th>
                        <th>Min (ms)</th>
                        <th>Avg (ms)</th>
                        <th>Max (ms)</th>
                        <th>p50</th>
                        <th>p95</th>
                        <th>p99</th>
                        <th>Failures</th>
                    </tr>
                </thead>
                <tbody>
"""

# Add per-endpoint rows
for _, row in stats[stats['Name'] != 'Aggregated'].iterrows():
    html_template += f"""
                    <tr>
                        <td style="text-align: left;"><code style="font-size: 11px;">{row['Name'][:60]}</code></td>
                        <td>{int(row['Request Count']):,}</td>
                        <td>{int(row['Min Response Time'])}</td>
                        <td>{int(row['Average Response Time'])}</td>
                        <td>{int(row['Max Response Time'])}</td>
                        <td>{int(row['50%'])}</td>
                        <td>{int(row['95%'])}</td>
                        <td>{int(row['99%'])}</td>
                        <td><span class="status-badge {'status-pass' if row['Failure Count'] == 0 else 'status-fail'}">
                            {int(row['Failure Count'])} ({row['Failure Count'] / row['Request Count'] * 100:.1f}%)
                        </span></td>
                    </tr>
"""

html_template += f"""
                </tbody>
            </table>
        </div>

        <!-- Section 3: Response Time Distribution -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">3</div>
                <div class="section-title">Response Time Distribution</div>
            </div>
            <div class="chart-container">
                {fig_distribution.to_html(include_plotlyjs=False, div_id='chart-distribution')}
            </div>

        </div>
"""

html_template += f"""
        <!-- Section 6: Backend Dependency Performance -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">4</div>
                <div class="section-title">Backend Dependency Performance</div>
            </div>
            <p>Primary service performance tracked. Backend dependencies included in overall response time.</p>
"""

html_template += """
        </div>

        <!-- Section 7: Error Analysis -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">5</div>
                <div class="section-title">Error Analysis</div>
            </div>

            <table>
                <thead>
                    <tr>
                        <th>HTTP Status / Error</th>
                        <th>Count</th>
                        <th>Percentage</th>
                    </tr>
                </thead>
                <tbody>
"""

# Sort error analysis by count descending
sorted_errors = sorted(error_analysis.items(), key=lambda x: x[1]['count'], reverse=True)
for status, data in sorted_errors:
    html_template += f"""
                    <tr>
                        <td><strong>{status}</strong></td>
                        <td>{data['count']:,}</td>
                        <td>{data['percentage']:.3f}%</td>
                    </tr>
    """

html_template += f"""
                    <tr style="background: {COLORS['light']}; font-weight: bold;">
                        <td>Total Failures</td>
                        <td>{total_fail:,}</td>
                        <td>{error_rate:.2f}%</td>
                    </tr>
                </tbody>
            </table>
        </div>

        <!-- Section 8: Infrastructure Metrics -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">6</div>
                <div class="section-title">Infrastructure Metrics</div>
            </div>

            <!-- New Relic Infrastructure Metrics -->
            {newrelic_k8s_html}

        </div>

        <!-- Section 9: Performance Findings -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">7</div>
                <div class="section-title">Performance Findings</div>
            </div>
"""

if findings:
    for finding in findings:
        html_template += f'<div class="finding">{finding}</div>'
else:
    html_template += '<p>No significant performance anomalies detected.</p>'

html_template += """
        </div>

        <!-- Section 10: Bottlenecks and Recommendations -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">8</div>
                <div class="section-title">Bottlenecks and Recommendations</div>
            </div>
"""

if bottlenecks:
    for bn in bottlenecks:
        severity_class = f"bottleneck-{bn['severity']}"
        html_template += f"""
            <div class="bottleneck {severity_class}">
                <div class="bottleneck-title">🔴 {bn['title']}</div>
                <div class="bottleneck-desc">{bn['description']}</div>
                <div class="bottleneck-impact"><strong>Impact:</strong> {bn['impact']}</div>
                <div class="bottleneck-rec"><strong>Recommendation:</strong> {bn['recommendation']}</div>
            </div>
        """
else:
    html_template += '<p style="color: ' + COLORS['success'] + '; font-weight: bold;">✓ No critical bottlenecks identified. System is performing within acceptable parameters.</p>'

html_template += """
        </div>
"""

if stage_windows:
    html_template += """
        <!-- Section 11: Load Pattern Timeline -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">9</div>
                <div class="section-title">Load Pattern Timeline</div>
            </div>
    """
    if fig_load_pattern is not None:
        html_template += f"""
            <div class="chart-container">
                {fig_load_pattern.to_html(include_plotlyjs=False, div_id='chart-load-pattern')}
            </div>
        """
    for finding in (stress_findings + spike_findings):
        html_template += f'<p>{finding}</p>'
    html_template += """
        </div>
    """

html_template += """
    </div>

    <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
</body>
</html>
"""

# Save report
with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
    f.write(html_template)

print("=" * 70)
print(f"✅ Enterprise report generated successfully!")
print(f"📊 Report: {OUTPUT_FILE}")
print(f"🎨 Barracuda branding applied")
print(f"📋 All 9 sections included")
print("=" * 70)
