"""Export service — model, report, and code export (H-0005, H-0027)."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from lizystudio.backends.base import BackendAdapter
from lizystudio.security import resolve_user_path
from lizystudio.services.jobs import Job

_log = logging.getLogger(__name__)

# Plotly bundle pinned for the HTML report. The SRI hash is verified by
# the browser before the script is allowed to execute, so a tampered
# CDN cannot inject arbitrary JavaScript into the report. Bumping the
# version requires recomputing the hash AND updating the matching
# constants in tests/regression/test_reg_0074_export_report_plotly_sri.py.
_PLOTLY_VERSION = "plotly-2.27.0.min.js"
_PLOTLY_SRI = "sha384-Hl48Kq2HifOWdXEjMsKo6qxqvRLTYqIGbvlENBmkHAxZKIGCXv43H6W1jA671RzC"


def _exported_path(written: str, submitted: str, absolute: str) -> str:
    """Keep the response JSON-encodable when a filesystem name is not UTF-8."""
    for candidate in (written, absolute):
        try:
            candidate.encode("utf-8")
        except UnicodeEncodeError:
            continue
        return candidate
    return submitted


def export_model(
    *,
    job: Job,
    backend: BackendAdapter,
    output_path: str,
    submitted_path: str | None = None,
) -> str:
    """Export a trained model to the given path.

    Loads the model from the job's saved model_path and re-exports it to
    a user-specified location.
    """
    if job.model_path is None:
        msg = f"Job {job.job_id} has no saved model"
        raise ValueError(msg)

    out = resolve_user_path(Path(output_path))
    model: Any = backend.load_model(job.model_path)
    if out.is_dir():
        for entry in out.iterdir():
            if entry.is_symlink():
                resolve_user_path(entry)
    submitted = output_path if submitted_path is None else submitted_path
    absolute = str(Path(submitted).absolute())
    resolved = backend.export_model(model, str(out))
    return _exported_path(resolved, submitted, absolute)


def export_report(
    *,
    job: Job,
    backend: BackendAdapter,
    output_path: str,
    submitted_path: str | None = None,
) -> str:
    """Export an HTML report with metrics and plots.

    Generates a self-contained HTML file summarizing the job results.
    """
    if job.model_path is None:
        msg = f"Job {job.job_id} has no saved model"
        raise ValueError(msg)

    model: Any = backend.load_model(job.model_path)

    # Collect report data
    metrics = backend.evaluate_table(model)
    info = backend.model_info(model)
    plots = backend.available_plots(model)
    plot_jsons: list[str] = []
    for pt in plots[:5]:  # Limit to first 5 plots
        try:
            pd = backend.plot(model, pt)
            plot_jsons.append(pd.plotly_json)
        except Exception:  # noqa: BLE001
            _log.warning("Failed to generate plot %r for report", pt, exc_info=True)

    # Build HTML
    out = resolve_user_path(Path(output_path))
    submitted = output_path if submitted_path is None else submitted_path
    if out.is_dir() or not Path(submitted).suffix:
        filename = f"report_{job.job_id}.html"
        out = out / filename
        submitted = os.path.join(submitted, filename)

    html = _build_report_html(
        job=job, info=info, metrics=metrics, plot_jsons=plot_jsons
    )
    out = resolve_user_path(out)
    response_path = _exported_path(str(out), submitted, str(Path(submitted).absolute()))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return response_path


def export_code_as_zip(
    *,
    job: Job,
    backend: BackendAdapter,
) -> Path:
    """Generate standalone Python code from a completed job and return a ZIP archive.

    Loads the model from the job's saved model_path, generates standalone code via
    the backend adapter, and archives the output into a ZIP file.

    The caller is responsible for removing the returned file after serving it.
    The ZIP is written outside the temporary working directory so it survives cleanup.
    """
    if job.model_path is None:
        msg = f"Job {job.job_id} has no saved model"
        raise ValueError(msg)

    model: Any = backend.load_model(job.model_path)

    with tempfile.TemporaryDirectory() as tmpdir:
        code_dir = Path(tmpdir) / "code"
        backend.export_code(model, str(code_dir))
        zip_base = Path(tmpdir) / "export"
        shutil.make_archive(str(zip_base), "zip", str(code_dir))
        # Move to a persistent temp file (survives TemporaryDirectory cleanup)
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp_file:
            final = Path(tmp_file.name)
        shutil.move(str(zip_base) + ".zip", str(final))
        return final


def _build_report_html(
    *,
    job: Job,
    info: dict[str, Any],
    metrics: list[dict[str, Any]],
    plot_jsons: list[str],
) -> str:
    """Build a minimal self-contained HTML report."""
    import html
    import json
    import secrets

    nonce = secrets.token_urlsafe(16)
    title = html.escape(f"Job {job.job_id} — {job.job_type.title()} Report")
    task = html.escape(str(info.get("task", "")))
    model_name = html.escape(str(info.get("model_name", "")))

    # Metrics table rows
    metric_rows = ""
    if metrics:
        cols = list(metrics[0].keys())
        header = "".join(f"<th>{html.escape(str(c))}</th>" for c in cols)
        rows_html = ""
        for row in metrics:
            cells = "".join(
                f"<td>{html.escape(str(row.get(c, '')))}</td>" for c in cols
            )
            rows_html += f"<tr>{cells}</tr>"
        metric_rows = (
            f"<table border='1' cellpadding='4'><tr>{header}</tr>{rows_html}</table>"
        )

    # Plotly divs. ``</script>`` inside a JSON string is perfectly valid
    # JSON, but drops out of the HTML <script> context and enables
    # script-injection via plot labels or traces. Escape the ``/`` so the
    # serialized payload cannot terminate the surrounding script block.
    def _js_safe(payload: Any) -> str:
        return json.dumps(payload).replace("</", "<\\/")

    plot_divs = ""
    for i, pj in enumerate(plot_jsons):
        parsed = json.loads(pj)
        data_js = _js_safe(parsed.get("data", []))
        layout_js = _js_safe(parsed.get("layout", {}))
        plot_divs += f"""
        <div id="plot-{i}" style="width:100%;height:500px;margin-bottom:20px;"></div>
        <script nonce="{nonce}">
            Plotly.newPlot('plot-{i}', {data_js}, {layout_js});
        </script>
        """

    # HIGH-5 / Issue #92 / Issue #104: Plotly is pulled from a CDN
    # because bundling ~4 MB of JS into every HTML report is wasteful.
    # We layer three mitigations against script injection:
    #
    # 1. ``Content-Security-Policy`` whitelists ``cdn.plot.ly`` as the
    #    only allowed external script origin.
    # 2. ``integrity="sha384-..."`` (Subresource Integrity) makes the
    #    browser hash the fetched bundle and refuse to execute it if the
    #    hash differs from the pinned value.
    # 3. A per-report CSP **nonce** authorises the inline
    #    ``Plotly.newPlot(...)`` bootstraps without ``'unsafe-inline'``.
    #    Each report gets a fresh nonce via ``secrets.token_urlsafe``,
    #    so an attacker who can inject markup still cannot execute
    #    scripts unless they also guess the nonce.
    #
    # ``crossorigin="anonymous"`` is required for SRI to take effect on
    # cross-origin scripts.
    #
    # When bumping the Plotly version, recompute the SRI hash and
    # update both ``_PLOTLY_VERSION`` / ``_PLOTLY_SRI`` AND the matching
    # constants in
    # ``tests/regression/test_reg_0074_export_report_plotly_sri.py``.
    csp = (
        "default-src 'none'; "
        f"script-src https://cdn.plot.ly 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; "
        "img-src data:;"
    )

    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="{csp}">
    <title>{title}</title>
    <script src="https://cdn.plot.ly/{_PLOTLY_VERSION}"
            integrity="{_PLOTLY_SRI}"
            crossorigin="anonymous"
            nonce="{nonce}"></script>
    <style>
        body {{ font-family: system-ui, sans-serif;
               max-width: 1000px; margin: 0 auto;
               padding: 20px; }}
        table {{ border-collapse: collapse; margin: 10px 0; }}
        th {{ background: #f0f0f0; }}
        td, th {{ padding: 6px 12px; text-align: left; }}
    </style>
</head>
<body>
    <h1>{title}</h1>
    <p><strong>Task:</strong> {task} | <strong>Model:</strong> {model_name}</p>
    <p><strong>Created:</strong> {html.escape(job.created_at)}</p>
    <h2>Metrics</h2>
    {metric_rows if metric_rows else "<p>No metrics available.</p>"}
    <h2>Plots</h2>
    {plot_divs if plot_divs else "<p>No plots available.</p>"}
</body>
</html>"""
