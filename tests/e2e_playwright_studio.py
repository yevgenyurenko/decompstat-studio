"""End-to-end Playwright Chromium verification of DecompStat Studio v0.2.0.

Verifies:
1. 100% offline zero-CDN serving (FastListTemplate + Tabulator + Bokeh + local /assets/3Dmol-min.js).
2. Full 6-tab scientific workflow with unmodified decompstat==1.0.1.
3. Guardrail #1: ACTUAL WebGL canvas mouse click (page.mouse.click) hitting CA beads directly across chains L/H and insertion codes (H:60, H:60A, H:60D, H:149A, L:1A) — zero JS callback fallback!
4. Live background cancellation with zero surviving children and UI heartbeat verification.
5. Reproducible non-overwriting provenance bundle export from the UI.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import psutil
from playwright.sync_api import expect, sync_playwright

PORT = int(os.environ.get("STUDIO_E2E_PORT", "5071"))
BASE_URL = f"http://127.0.0.1:{PORT}/"
UI_WAIT_MS = 60000 if os.name == "nt" else 20000


def _fill_and_commit(locator, value: str, *, timeout: int = UI_WAIT_MS) -> None:
    """Fill a Panel/Bokeh TextInput, commit via Tab blur, and confirm observable DOM sync."""
    locator.wait_for(state="visible", timeout=timeout)
    locator.fill(value)
    locator.press("Tab")
    expect(locator).to_have_value(value, timeout=timeout)
    expect(locator).not_to_be_focused(timeout=timeout)


def _http_status(url: str) -> tuple[int, str]:
    req = Request(url, headers={"User-Agent": "decompstat-studio-e2e"})
    try:
        with urlopen(req, timeout=10) as resp:
            return int(resp.status), resp.read(2048).decode("utf-8", errors="replace")
    except HTTPError as err:
        return int(err.code), err.read(2048).decode("utf-8", errors="replace")


def wait_port(port: int, timeout_s: float = 150.0) -> None:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"Server not listening on {port}")



def run_analysis(page, timeout_ms: int = 420000) -> None:
    """Click Run and wait for the *new* run to finish, handling both slow runs and fast (<180 ms) runs."""
    status_loc = page.locator("p", has_text="UI Heartbeat:").first
    prev_pid = ""
    try:
        m = re.search(r"PID:\s*(\d+)", status_loc.inner_text(timeout=3000))
        if m:
            prev_pid = m.group(1)
    except Exception:
        pass
    run_btn = page.get_by_role("button", name="Run DecompStat Analysis")
    run_btn.click()
    saw_running = False
    deadline = time.perf_counter() + (timeout_ms / 1000.0)
    while time.perf_counter() < deadline:
        try:
            txt = status_loc.inner_text(timeout=10000)
        except Exception:
            time.sleep(0.15)
            continue
        if "Status: running" in txt:
            saw_running = True
        if "Status: error" in txt:
            raise AssertionError(f"Analysis failed unexpectedly: {txt}")
        if "Status: completed" in txt:
            m = re.search(r"PID:\s*(\d+)", txt)
            cur_pid = m.group(1) if m else ""
            if saw_running or (cur_pid and cur_pid != prev_pid):
                expect(run_btn).to_be_enabled(timeout=UI_WAIT_MS)
                return
        time.sleep(0.1)
    raise TimeoutError(f"New analysis run did not complete within {timeout_ms} ms (prev_pid={prev_pid!r})")


def _any_visible(page, text: str) -> bool:
    """True when at least one matching element is actually visible (not merely in the DOM)."""
    loc = page.get_by_text(text, exact=False)
    for i in range(min(loc.count(), 40)):
        try:
            if loc.nth(i).is_visible():
                return True
        except Exception:
            continue
    return False


def _in_viewport_visible(page, text: str) -> bool:
    """True when a matching element is rendered AND intersects the current viewport."""
    loc = page.get_by_text(text, exact=False)
    vp = page.evaluate("() => ({w: window.innerWidth, h: window.innerHeight})")
    for i in range(min(loc.count(), 40)):
        el = loc.nth(i)
        try:
            if not el.is_visible():
                continue
            box = el.bounding_box()
            if box and box["width"] > 0 and box["height"] > 0:
                if (
                    box["x"] < vp["w"]
                    and box["y"] < vp["h"]
                    and box["x"] + box["width"] > 0
                    and box["y"] + box["height"] > 0
                ):
                    return True
        except Exception:
            continue
    return False


_TAB2_TABLE_JS = r"""() => {
  const all = [];
  const collect = (root) => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) collect(el.shadowRoot);
    }
  };
  collect(document);
  const shadowHosts = all.filter((el) => el.shadowRoot).slice(0, 6).map(
    (el) => el.tagName + '.' + String(el.className).slice(0, 50)
  );
  const hasText = (el) => (el.textContent || '').includes('Residue Uncertainty Table');
  const nodes = all.filter(hasText);
  const heading = nodes.find((el) => ![...el.querySelectorAll('*')].some(hasText));
  const tabulators = all.filter(
    (el) => String(el.getAttribute('class') || '').split(/\s+/).includes('tabulator')
  ).length;
  if (!heading) {
    return {heading: false, rows: 0, first: '', table: false, tabulators: tabulators,
            shadow_hosts: shadowHosts, body_has_text: (document.body.textContent || '').includes('Residue Uncertainty Table')};
  }
  const idx = all.indexOf(heading);
  let table = null;
  const near = [];
  for (let i = idx + 1; i < all.length; i++) {
    const cls = String(all[i].getAttribute('class') || '');
    if (!cls.toLowerCase().includes('tabulator')) continue;
    if (near.length < 10) near.push(all[i].tagName + '.' + cls.slice(0, 70));
    const token = cls.split(/\s+/).includes('tabulator');
    const wrap = all[i].querySelector && all[i].querySelector('.tabulator-row, .tabulator-header');
    if (token || wrap) { table = all[i]; break; }
  }
  if (!table) {
    return {heading: true, heading_tag: heading.tagName, rows: 0, first: '', table: false,
            near: near, tabulators: tabulators, shadow_hosts: shadowHosts};
  }
  const rows = table.querySelectorAll('.tabulator-row');
  let first = '';
  let cells_sample = [];
  if (rows.length) {
    const cells = [...rows[0].querySelectorAll('.tabulator-cell')];
    const texts = cells.map((c) => (c.textContent || '').trim());
    cells_sample = texts.slice(0, 8);
    // The Tabulator may lead with a filler/index cell ("0"); use the entity_key cell (contains "|").
    first = texts.find((t) => t.includes('|')) || texts.find((t) => t.includes('::')) ||
            texts.reduce((a, b) => (b.length > a.length ? b : a), '');
    first = first.slice(0, 120);
  }
  return {heading: true, heading_tag: heading.tagName, rows: rows.length, first: first,
          cells_sample: cells_sample, table: true, tabulators: tabulators, shadow_hosts: shadowHosts};
}"""


def _tab2_state(page) -> dict[str, Any]:
    """Rows/first-cell of the Tab 2 uncertainty table, anchored on its innermost rendered heading."""
    return dict(page.evaluate(_TAB2_TABLE_JS) or {})


def _tab2_rows(page) -> int:
    return int(_tab2_state(page).get("rows", 0))


def _tab2_first_row_cell_text(page) -> str:
    return str(_tab2_state(page).get("first", ""))


def _wait_until(predicate, timeout_s: float = 15.0, step_s: float = 0.12) -> bool:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        if predicate():
            return True
        time.sleep(step_s)
    return False


def _export_button_locator(page):
    """CSS locator for the export button (works even while its inactive tab is hidden)."""
    return page.locator("button:has-text('Export Reproducible Provenance Bundle')").first


def _export_disabled(page) -> bool:
    loc = _export_button_locator(page)
    if loc.count() == 0:
        return True
    return bool(loc.is_disabled(timeout=5000))


def _stale_state_sample(page, anchor: str) -> dict[str, Any]:
    return {
        "banner_visible": _in_viewport_visible(page, "Results invalidated"),
        "stale_anchor_visible": _any_visible(page, anchor) if anchor else False,
        "tab2_table_rows": _tab2_rows(page),
        "export_disabled": _export_disabled(page),
    }


def _assert_stale_state_stable(page, anchor: str, *, label: str, hold_s: float = 2.2) -> dict[str, Any]:
    """Continuously sample the visible DOM for >= 2 s (the poll tick is 180 ms)."""
    samples: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    while True:
        samples.append(_stale_state_sample(page, anchor))
        if time.perf_counter() - t0 >= hold_s:
            break
        page.wait_for_timeout(180)
    bad = [
        s
        for s in samples
        if not (
            s["banner_visible"]
            and not s["stale_anchor_visible"]
            and s["tab2_table_rows"] == 0
            and s["export_disabled"]
        )
    ]
    assert not bad, f"{label}: stale-result invariant violated in {len(bad)}/{len(samples)} samples: {bad[:3]}"
    return {
        "label": label,
        "hold_s": round(time.perf_counter() - t0, 2),
        "samples": len(samples),
        "all_samples_ok": True,
        "sample_first": samples[0],
        "sample_last": samples[-1],
    }


def _save_screenshot(page, path: pathlib.Path, *, timeout_ms: int = 90000) -> None:
    """Bounded screenshot capture tolerant of slow software WebGL compositors on 2-vCPU CI runners."""
    page.screenshot(path=str(path), timeout=timeout_ms, animations="disabled")


def _wait_camera_settled(page, target_key: str, *, max_polls: int = 12) -> tuple[dict[str, Any], int]:
    """Wait for observable WebGL render readiness & camera stability before a genuine mouse click.

    Table/viewer selections trigger a 320 ms async 3Dmol zoomTo tween; polling getResidueScreenPos
    across requestAnimationFrame pairs verifies the camera is no longer drifting before clicking.
    """
    prev: dict[str, Any] | None = None
    for poll in range(1, max_polls + 1):
        page.locator(".decompstat-mol3d-stage").scroll_into_view_if_needed()
        pos = page.evaluate("(k) => window.__decompstat_mol3d.getResidueScreenPos(k)", target_key)
        assert pos is not None, f"Could not project {target_key}"
        # Wait two animation frames so any WebGL draw / residual tween settles observably
        page.evaluate(
            "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        page.wait_for_timeout(120)
        stats = page.evaluate("() => window.__decompstat_mol3d.getCanvasStats()")
        if (
            prev is not None
            and stats.get("exists")
            and stats.get("has_png_uri")
            and abs(float(pos["x"]) - float(prev["x"])) < 1.0
            and abs(float(pos["y"]) - float(prev["y"])) < 1.0
        ):
            return pos, poll
        prev = pos
    assert prev is not None
    return prev, max_polls


def _wait_viewer_ready_or_error(page, timeout_ms: int = 25000) -> None:
    """Phase 2E R3 / audit Section 4: wait on the success hook OR the error hook."""
    page.wait_for_function(
        "() => window.__decompstat_mol3d !== undefined || window.__decompstat_mol3d_error !== undefined",
        timeout=timeout_ms,
    )
    err = page.evaluate("() => window.__decompstat_mol3d_error || null")
    assert not err, f"3D viewer failed to initialise: {err}"


def main() -> None:
    out_dir = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("/tmp/studio_e2e_out")
    ss_dir = out_dir / "screenshots"
    ss_dir.mkdir(parents=True, exist_ok=True)
    export_tmp = pathlib.Path(tempfile.mkdtemp(prefix="studio_e2e_export_"))

    env = os.environ.copy()
    env["BOKEH_RESOURCES"] = "server"
    launch_token = secrets.token_urlsafe(32)
    env["DECOMPSTAT_STUDIO_TOKEN"] = launch_token
    auth_url = f"{BASE_URL}login?token={launch_token}"

    # Always serve the repository source tree under test (never a stale installed copy).
    repo_src = str((pathlib.Path(__file__).resolve().parents[1] / "src").resolve())
    server_code = (
        "import sys; sys.path.insert(0, r'"
        + repo_src
        + "'); from decompstat_studio.cli import main; raise SystemExit(main())"
    )
    server_log = open(out_dir / "server_stdout.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-c", server_code, "--host", "127.0.0.1", "--port", str(PORT), "--cache-mb", "512"],
        env=env,
        stdout=server_log,
        stderr=subprocess.STDOUT,
        text=True,
    )

    evidence: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "security_audit": {},
        "offline_audit": {},
        "full_workflow": {},
        "presentation_audit": {},
        "actual_mouse_3d_picking": [],
        "table_to_3d_picking": [],
        "live_cancel_ui": {},
        "public_reference": {},
        "export_ui": {},
        "b1_parameter_change_stale": {},
        "b1_dataset_switch_stale": {},
        "viewer_init_error": {},
        "screenshots": [],
    }
    active_browser = None
    console_all: list[str] = []
    page_errors: list[str] = []
    failure_info: dict[str, Any] = {}

    try:
        wait_port(PORT)
        srv_ps = psutil.Process(proc.pid)

        # Phase 3A Security Audit: unauthenticated access MUST be rejected before token login.
        unauth_asset_code, _ = _http_status(f"{BASE_URL}assets/3Dmol-min.js")
        bad_login_code, _ = _http_status(f"{BASE_URL}login?token=invalid-token-value")
        health_code, health_body = _http_status(f"{BASE_URL}health")
        evidence["security_audit"] = {
            "unauth_assets_status": unauth_asset_code,
            "invalid_token_login_status": bad_login_code,
            "health_status": health_code,
            "health_has_service_id": "decompstat-studio" in health_body,
            "health_leaks_token": launch_token in health_body,
        }

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                    "--no-sandbox",
                ],
            )
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            active_browser = browser

            try:
                blocked_external: list[str] = []
                local_reqs: list[dict[str, Any]] = []
                console_errors: list[str] = []

                def route_guard(route):
                    url = route.request.url
                    ps = urlparse(url)
                    if ps.scheme in ("data", "blob") or ps.hostname in ("127.0.0.1", "localhost"):
                        route.continue_()
                    else:
                        blocked_external.append(url)
                        route.abort("blockedbyclient")

                page.route("**/*", route_guard)
                page.on(
                    "response",
                    lambda r: local_reqs.append({"url": r.url, "status": r.status})
                    if urlparse(r.url).hostname in ("127.0.0.1", "localhost")
                    else None,
                )
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("console", lambda m: console_all.append(f"[{m.type}] {m.text}"))
                page.on("pageerror", lambda e: page_errors.append(str(e)))

                t0 = time.perf_counter()
                # Verify unauthenticated browser navigation is gated to /login
                page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
                evidence["security_audit"]["unauth_root_redirected_to_login"] = "/login" in page.url
                # Clear intentional unauthenticated 403 console entry before authenticated session check
                console_errors.clear()
                # Now authenticate with the per-launch token (sets HttpOnly SameSite=Strict cookie)
                page.goto(auth_url, wait_until="networkidle", timeout=90000)
                page.get_by_text("Validated with", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.wait_for_timeout(800)
                load_s = round(time.perf_counter() - t0, 3)

                # Screenshot 1: Data & Inventory tab
                s1 = ss_dir / "01_studio_data_inventory.png"
                _save_screenshot(page, s1)
                evidence["screenshots"].append(s1.name)

                # Run full DecompStat Analysis via sidebar button
                t_run = time.perf_counter()
                run_analysis(page)
                run_s = round(time.perf_counter() - t_run, 2)

                # Tab 2: Decomposition & Uncertainty
                page.get_by_text("2. Uncertainty", exact=False).first.click()
                page.get_by_text("Residue Energy Decomposition", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                assert _wait_until(lambda: _tab2_rows(page) > 0, timeout_s=UI_WAIT_MS / 1000.0), (
                    "Tab 2 uncertainty table did not populate after completed run"
                )
                tab2_text = page.locator("body").inner_text()
                evidence["presentation_audit"]["tab2_raw_latex_absent"] = ("$g$" not in tab2_text and "$N_{\\text{eff}}$" not in tab2_text)
                s2 = ss_dir / "02_studio_uncertainty_convergence.png"
                _save_screenshot(page, s2)
                evidence["screenshots"].append(s2.name)

                # Tab 3: Paired Comparison
                page.get_by_text("3. Paired Diff", exact=False).first.click()
                page.get_by_text("Paired comparison", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                s3 = ss_dir / "03_studio_paired_comparison.png"
                _save_screenshot(page, s3)
                evidence["screenshots"].append(s3.name)

                # Tab 4: Rank Stability & Agreement
                page.get_by_text("4. Rank Stability", exact=False).first.click()
                page.get_by_text("Spearman ρ", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                tab4_text = page.locator("body").inner_text()
                evidence["presentation_audit"]["tab4_raw_latex_absent"] = (
                    "$\\rho$" not in tab4_text and _any_visible(page, "Spearman ρ")
                )
                s4 = ss_dir / "04_studio_rank_stability_agreement.png"
                _save_screenshot(page, s4)
                evidence["screenshots"].append(s4.name)

                # Tab 5: Synchronized 3D Viewer
                page.get_by_text("5. 3D Viewer", exact=False).first.click()
                _wait_viewer_ready_or_error(page)
                page.wait_for_function(
                    """() => {
                        if (!window.__decompstat_mol3d) return false;
                        const keys = window.__decompstat_mol3d.getColouredKeys();
                        return keys.length > 0 && keys.some(k => String(k).startsWith('H:'));
                    }""",
                    timeout=UI_WAIT_MS,
                )
                page.locator(".decompstat-mol3d-legend").first.wait_for(state="visible", timeout=UI_WAIT_MS)
                legend_text = page.locator(".decompstat-mol3d-legend").first.inner_text()
                evidence["presentation_audit"]["tab5_numeric_legend_text"] = legend_text
                evidence["presentation_audit"]["tab5_numeric_legend_ok"] = (
                    "kcal/mol" in legend_text
                    and "No data / unmapped" in legend_text
                    and "95% CI Thickness" in legend_text
                )

                canvas_stats = page.evaluate("() => window.__decompstat_mol3d.getCanvasStats()")
                # P0-2: every mapped key must resolve to at least one 3Dmol atom (no silent empty colouring)
                demo_mapped = page.evaluate("() => window.__decompstat_mol3d.getMappedResidues()")
                demo_coloured = page.evaluate("() => window.__decompstat_mol3d.getColouredKeys()")
                demo_mapped_count = len(demo_mapped)
                demo_coloured_count = len(demo_coloured)
                demo_unresolved_keys = canvas_stats.get("unresolved_keys", [])

                # Table -> 3D Selection for H:60A (insertion code) and L:14A (chain L + insertion code)
                for target_key in ("H:60A", "L:14A"):
                    found = False
                    tab5_tbl = page.locator(".tabulator:visible").last
                    for _pg in range(5):
                        row_loc = tab5_tbl.locator(".tabulator-row").filter(has_text=target_key).first
                        if row_loc.count() > 0 and row_loc.is_visible():
                            row_loc.click()
                            found = True
                            break
                        nxt = tab5_tbl.locator(".tabulator-page[data-page='next']").first
                        if nxt.count() > 0 and nxt.is_enabled():
                            nxt.click()
                            page.wait_for_timeout(250)
                    page.wait_for_timeout(600)
                    got_key = page.evaluate("() => window.__decompstat_mol3d.getSelectedKey()")
                    if got_key != target_key and found:
                        # one retry: table -> viewer sync can lag under load
                        row_loc.click()
                        try:
                            page.wait_for_function(
                                "(k) => window.__decompstat_mol3d.getSelectedKey() === k", arg=target_key, timeout=5000
                            )
                        except Exception:
                            pass
                        page.wait_for_timeout(300)
                        got_key = page.evaluate("() => window.__decompstat_mol3d.getSelectedKey()")
                    got_src = page.evaluate("() => window.__decompstat_mol3d.getSelectionSource()")
                    evidence["table_to_3d_picking"].append(
                        {"target_key": target_key, "clicked": found, "viewer_key": got_key, "source": got_src, "exact_match": (got_key == target_key and got_src == "table")}
                    )

                # Guardrail #1: ACTUAL WebGL canvas mouse click (NO JS callback fallback!) across H:60, H:60D, H:149A, L:1A
                # Wait for observable WebGL camera stability (resolves prior 320 ms zoomTo tween race on macOS SwiftShader)
                # and record every genuine mouse-click attempt transparently (bounded max 2 attempts).
                for target_key in ("H:60", "H:60D", "H:149A", "L:1A"):
                    attempt_records: list[dict[str, Any]] = []
                    got_key = ""
                    got_src = ""
                    badge = ""
                    pos: dict[str, Any] = {"x": 0.0, "y": 0.0}
                    hit_exact = False
                    for attempt_idx in range(1, 3):
                        pos, settle_polls = _wait_camera_settled(page, target_key)
                        page.mouse.click(pos["x"], pos["y"])
                        try:
                            page.wait_for_function(
                                "(k) => window.__decompstat_mol3d.getSelectedKey() === k "
                                "&& window.__decompstat_mol3d.getSelectionSource() === 'viewer'",
                                arg=target_key,
                                timeout=12000,
                            )
                            _wait_until(
                                lambda k=target_key: k in page.locator("p", has_text="Active Selection:").first.inner_text(),
                                timeout_s=15.0,
                            )
                        except Exception:
                            pass
                        page.wait_for_timeout(400)
                        got_key = page.evaluate("() => window.__decompstat_mol3d.getSelectedKey()")
                        got_src = page.evaluate("() => window.__decompstat_mol3d.getSelectionSource()")
                        badge = page.locator("p", has_text="Active Selection:").first.inner_text()
                        hit_exact = (got_key == target_key and got_src == "viewer" and target_key in badge)
                        attempt_records.append(
                            {
                                "attempt": attempt_idx,
                                "settle_polls": settle_polls,
                                "mouse_xy": [round(pos["x"], 1), round(pos["y"], 1)],
                                "viewer_selected_key": got_key,
                                "selection_source": got_src,
                                "hit_exact": hit_exact,
                            }
                        )
                        if hit_exact:
                            break
                    evidence["actual_mouse_3d_picking"].append(
                        {
                            "target_key": target_key,
                            "mouse_xy": [round(pos["x"], 1), round(pos["y"], 1)],
                            "viewer_selected_key": got_key,
                            "selection_source": got_src,
                            "badge": badge,
                            "attempts_used": len(attempt_records),
                            "attempts": attempt_records,
                            "direct_mouse_hit_exact": hit_exact,
                        }
                    )
                    if target_key == "H:60D":
                        s5 = ss_dir / "05_studio_3d_dual_channel_mouse_pick.png"
                        _save_screenshot(page, s5)
                        evidence["screenshots"].append(s5.name)

                # Tab 6: Export Reproducible Provenance Bundle
                page.get_by_text("6. Provenance & Export", exact=False).first.click()
                # Set Export Output Directory to our temp folder
                _fill_and_commit(page.get_by_label("Export Output Directory"), str(export_tmp))
                _fill_and_commit(page.get_by_label("Bundle Name (optional, non-overwriting)"), "e2e_verified_bundle")
                page.get_by_role("button", name="Export Reproducible Provenance Bundle").click()
                page.get_by_text("Exported reproducible bundle:", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.wait_for_timeout(400)
                s6 = ss_dir / "06_studio_provenance_export.png"
                _save_screenshot(page, s6)
                evidence["screenshots"].append(s6.name)
                exported_dir = export_tmp / "e2e_verified_bundle"
                exported_files = sorted(p.name for p in exported_dir.iterdir())
                token_leaked_in_export = any(
                    launch_token in p.read_text(encoding="utf-8", errors="ignore")
                    for p in exported_dir.iterdir()
                    if p.is_file()
                )
                evidence["security_audit"]["token_leaked_in_export"] = token_leaked_in_export
                evidence["export_ui"] = {"bundle_dir": str(exported_dir), "files": exported_files}

                # --------------------------------------------------------------------------------
                # Phase 2E B1: completed-run PARAMETER CHANGE must invalidate permanently.
                # Deliberately NO Cancel before this check: cancelling leaves status "cancelled"
                # and masked the Phase 2C stale-result defect in the previous E2E suite.
                # --------------------------------------------------------------------------------
                page.get_by_text("2. Uncertainty", exact=False).first.click()
                assert _wait_until(lambda: _tab2_rows(page) > 0, timeout_s=UI_WAIT_MS / 1000.0), (
                    f"expected visible result rows before parameter-change invalidation: {_tab2_state(page)}"
                )
                tab2_before = _tab2_state(page)
                evidence.setdefault("debug_tab2", {})["before_invalidation"] = tab2_before
                stale_anchor = _tab2_first_row_cell_text(page)
                assert stale_anchor, "could not read a stale entity anchor from the Tab 2 results table"
                assert _wait_until(lambda: not _export_disabled(page), timeout_s=UI_WAIT_MS / 1000.0), (
                    "export must be enabled for a completed run"
                )
                _fill_and_commit(page.get_by_label("Random Seed"), "43")
                assert _wait_until(lambda: _in_viewport_visible(page, "Results invalidated"), timeout_s=UI_WAIT_MS / 1000.0), (
                    "parameter change did not show the invalidation banner"
                )
                b1_param = _assert_stale_state_stable(page, stale_anchor, label="parameter_change")
                b1_param["changed_parameter"] = "seed 42 -> 43"
                b1_param["stale_anchor"] = stale_anchor
                s12 = ss_dir / "12_b1_parameter_change_invalidated.png"
                _save_screenshot(page, s12)
                evidence["screenshots"].append(s12.name)
                evidence["b1_parameter_change_stale"] = b1_param

                # Re-run to a completed state (still without any cancel) for the dataset-switch check.
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "400")
                run_analysis(page)
                assert _wait_until(lambda: not _in_viewport_visible(page, "Results invalidated"), timeout_s=UI_WAIT_MS / 1000.0), (
                    "a fresh completed run did not clear the invalidation banner"
                )
                page.get_by_text("2. Uncertainty", exact=False).first.click()
                assert _wait_until(lambda: _tab2_rows(page) > 0, timeout_s=UI_WAIT_MS / 1000.0), (
                    "the fresh run did not repopulate the results table"
                )
                stale_anchor_demo = _tab2_first_row_cell_text(page)
                assert stale_anchor_demo, "could not read a stale entity anchor after the fresh run"
                assert _wait_until(lambda: not _export_disabled(page), timeout_s=UI_WAIT_MS / 1000.0), (
                    "export was not re-enabled for the fresh completed run"
                )

                # Optional real public reference demonstration through the same UI.
                ref_data = os.environ.get("STUDIO_E2E_REF_DATA", "").strip()
                ref_meta = os.environ.get("STUDIO_E2E_REF_META", "").strip()
                ref_pdb = os.environ.get("STUDIO_E2E_REF_PDB", "").strip()
                if any((ref_data, ref_meta, ref_pdb)):
                    if not all((ref_data, ref_meta, ref_pdb)):
                        raise ValueError("Set STUDIO_E2E_REF_DATA, STUDIO_E2E_REF_META, and STUDIO_E2E_REF_PDB together.")
                    page.get_by_text("1. Data & Inventory", exact=False).first.click()
                    page.get_by_text("Local Files & Upload", exact=False).first.click()
                    _fill_and_commit(page.get_by_label("Dataset (.csv / .csv.gz", exact=False), ref_data)
                    _fill_and_commit(page.get_by_label("Metadata Sidecar (.yaml / .json)"), ref_meta)
                    _fill_and_commit(page.get_by_label("Structure (.pdb, optional)"), ref_pdb)
                    page.get_by_role("button", name="Load Local Files").click()
                    page.get_by_text(pathlib.Path(ref_data).name, exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    page.wait_for_timeout(800)

                    # Phase 2E B1 / audit F-8: a newly loaded dataset must invalidate the previous
                    # results permanently. The previous run was COMPLETED (no cancel immediately
                    # before this check): the Phase 2C suite cancelled just before it and masked the bug.
                    page.get_by_text("2. Uncertainty", exact=False).first.click()
                    assert _wait_until(lambda: _in_viewport_visible(page, "Results invalidated"), timeout_s=UI_WAIT_MS / 1000.0), (
                        "dataset switch did not show the invalidation banner"
                    )
                    b1_switch = _assert_stale_state_stable(page, stale_anchor_demo, label="dataset_switch")
                    b1_switch["stale_anchor"] = stale_anchor_demo
                    previous_entity_visible = _any_visible(page, "H:ASP189")
                    b1_switch["previous_entity_text_visible"] = previous_entity_visible
                    s13 = ss_dir / "13_b1_dataset_switch_invalidated.png"
                    _save_screenshot(page, s13)
                    evidence["screenshots"].append(s13.name)
                    evidence["b1_dataset_switch_stale"] = b1_switch
                    stale_info = {
                        "stale_banner_visible": b1_switch["sample_last"]["banner_visible"],
                        "previous_dataset_entity_visible": previous_entity_visible,
                        "export_button_disabled": b1_switch["sample_last"]["export_disabled"],
                        "b1_hold_2s": b1_switch,
                    }
                    _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "400")
                    run_analysis(page)
                    page.get_by_text("1. Data & Inventory", exact=False).first.click()
                    page.wait_for_timeout(400)

                    validated_anchor = page.get_by_text("Validated with", exact=False).first
                    validated_banner = validated_anchor.locator("xpath=..").inner_text()
                    ref_info: dict[str, Any] = {
                        "dataset_basename": pathlib.Path(ref_data).name,
                        "metadata_basename": pathlib.Path(ref_meta).name,
                        "structure_basename": pathlib.Path(ref_pdb).name,
                        "validated_banner": validated_banner,
                        "validated_rows_21084": "21,084" in validated_banner,
                        "stale_state_after_dataset_switch": stale_info,
                    }
                    s7 = ss_dir / "07_public_reference_data_inventory.png"
                    _save_screenshot(page, s7)
                    evidence["screenshots"].append(s7.name)

                    page.get_by_text("3. Paired Diff", exact=False).first.click()
                    page.get_by_text("Paired comparison", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    s8 = ss_dir / "08_public_reference_paired_comparison.png"
                    _save_screenshot(page, s8)
                    evidence["screenshots"].append(s8.name)

                    page.get_by_text("5. 3D Viewer", exact=False).first.click()
                    _wait_viewer_ready_or_error(page)
                    page.wait_for_function(
                        "() => window.__decompstat_mol3d && window.__decompstat_mol3d.getColouredKeys().length === 0",
                        timeout=UI_WAIT_MS,
                    )
                    ref_info["canvas_stats"] = page.evaluate("() => window.__decompstat_mol3d.getCanvasStats()")
                    # P0-1 / audit F-1: the public Diclofenac-COX2 reference has 23 residue-type
                    # mismatches. The strict mapper must reject them and disable colouring.
                    # The audit card auto-expands whenever anything is not exact; expand it manually
                    # only if the status text is not already rendered.
                    if page.get_by_text("Structure Mapping (", exact=False).count() == 0:
                        page.get_by_text("StructureMapper", exact=False).first.click()
                    page.get_by_text("Structure Mapping (", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    # the innermost match is the bold header; read its parent paragraph for the full text
                    ref_mapping_status = (
                        page.get_by_text("Structure Mapping (", exact=False).first.locator("xpath=..").inner_text()
                    )
                    ref_info["mapping_status_text"] = ref_mapping_status[:600]
                    ref_info["identity_counts"] = {
                        k: int(v)
                        for k, v in re.findall(r"(exact|alias|unverified|mismatch|ambiguous|unmatched)=(\d+)", ref_mapping_status)
                    }
                    ref_info["coloured_keys"] = len(page.evaluate("() => window.__decompstat_mol3d.getColouredKeys()"))
                    s9 = ss_dir / "09_public_reference_3d_mapping.png"
                    _save_screenshot(page, s9)
                    evidence["screenshots"].append(s9.name)

                    ref_export = export_tmp / "public_reference"
                    page.get_by_text("6. Provenance & Export", exact=False).first.click()
                    _fill_and_commit(page.get_by_label("Export Output Directory"), str(ref_export))
                    _fill_and_commit(page.get_by_label("Bundle Name (optional, non-overwriting)"), "public_reference_bundle")
                    page.get_by_role("button", name="Export Reproducible Provenance Bundle").click()
                    page.get_by_text("public_reference_bundle", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    ref_info["export_files"] = sorted(p.name for p in (ref_export / "public_reference_bundle").iterdir())
                    s10 = ss_dir / "10_public_reference_provenance_export.png"
                    _save_screenshot(page, s10)
                    evidence["screenshots"].append(s10.name)
                    evidence["public_reference"] = ref_info

                # P0-2 / audit F-16 + DSS-001: blank-chain PDB (ambpdb/cpptraj style) must colour all
                # 48 mapped demo residues when identifiers use matching blank-chain (_:) prefixes,
                # while explicit foreign chains (B:GLY:11 / R:B:GLY:11 on a chain-A PDB) must NEVER
                # cross-map or colour chain A.
                demo_dir = pathlib.Path(__file__).resolve().parents[1] / "examples" / "thrombin_1ppb"
                demo_pdb_text = (demo_dir / "1PPB.pdb").read_text(encoding="utf-8", errors="replace")
                blank_lines = [
                    ln[:21] + " " + ln[22:] if ln.startswith(("ATOM", "HETATM")) else ln
                    for ln in demo_pdb_text.splitlines()
                ]
                blank_pdb = out_dir / "1PPB_blank_chain.pdb"
                blank_pdb.write_text("\n".join(blank_lines), encoding="utf-8")
                blank_csv = out_dir / "thrombin_1ppb_blank_chain.csv"
                demo_csv_text = (demo_dir / "thrombin_1ppb_decomp.csv").read_text(encoding="utf-8")
                blank_csv_lines = []
                res1_idx = -1
                for idx_ln, ln in enumerate(demo_csv_text.splitlines()):
                    if idx_ln == 0:
                        res1_idx = ln.split(",").index("res_1")
                        blank_csv_lines.append(ln)
                    elif not ln:
                        blank_csv_lines.append(ln)
                    else:
                        parts = ln.split(",")
                        if res1_idx >= 0 and len(parts) > res1_idx and (parts[res1_idx].startswith("H:") or parts[res1_idx].startswith("L:")):
                            parts[res1_idx] = "_:" + parts[res1_idx][2:]
                        blank_csv_lines.append(",".join(parts))
                blank_csv.write_text("\n".join(blank_csv_lines) + "\n", encoding="utf-8")

                page.get_by_text("1. Data & Inventory", exact=False).first.click()
                ds_input = page.get_by_label("Dataset (.csv / .csv.gz", exact=False)
                if not ds_input.is_visible():
                    page.get_by_text("Local Files & Upload", exact=False).first.click()
                _fill_and_commit(ds_input, str(blank_csv))
                _fill_and_commit(page.get_by_label("Metadata Sidecar (.yaml / .json)"), str(demo_dir / "thrombin_1ppb_meta.yaml"))
                _fill_and_commit(page.get_by_label("Structure (.pdb, optional)"), str(blank_pdb))
                page.get_by_role("button", name="Load Local Files").click()
                page.get_by_text("thrombin_1ppb_blank_chain.csv", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "400")
                run_analysis(page)
                page.get_by_text("5. 3D Viewer", exact=False).first.click()
                _wait_viewer_ready_or_error(page)
                page.wait_for_function(
                    """() => {
                        if (!window.__decompstat_mol3d) return false;
                        const keys = window.__decompstat_mol3d.getColouredKeys();
                        return keys.length > 0 && keys.every(k => String(k).startsWith('_:'));
                    }""",
                    timeout=UI_WAIT_MS,
                )
                evidence["blank_chain_demo"] = page.evaluate(
                    """() => {
                        const stats = window.__decompstat_mol3d.getCanvasStats();
                        const coloured = window.__decompstat_mol3d.getColouredKeys();
                        const mapped = window.__decompstat_mol3d.getMappedResidues();
                        return {
                            mapped_count: stats.mapped_count,
                            unresolved_count: stats.unresolved_count,
                            coloured_count: coloured.length,
                            sample_keys: mapped.slice(0, 3).map(m => m.key),
                            all_keys_underscore: mapped.every(m => String(m.key).startsWith("_:")),
                        };
                    }"""
                )
                s11 = ss_dir / "11_blank_chain_pdb_3d.png"
                _save_screenshot(page, s11)
                evidence["screenshots"].append(s11.name)

                # DSS-001 browser regression: chain-B identifiers (B:GLY:11, R:B:GLY:11, B:ALA:12)
                # against a chain-A-only PDB must colour ZERO residues (no cross-chain fallback).
                cc_pdb = out_dir / "dss001_chain_a_only.pdb"
                cc_pdb.write_text(
                    "ATOM      1  CA  GLY A  11      10.000  10.000  10.000  1.00 20.00           C\n"
                    "ATOM      2  CA  ALA A  12      13.800  10.000  10.000  1.00 20.00           C\n"
                    "ATOM      3  CA  VAL A  13      17.600  10.000  10.000  1.00 20.00           C\n"
                    "END\n",
                    encoding="utf-8",
                )
                cc_csv = out_dir / "dss001_cross_chain_probe.csv"
                cc_rows = [
                    "system_id,state_id,replica_id,method_id,component,res_1,res_2,sample_id,frame_id,time_ps,energy_total,energy_unit"
                ]
                for fr in range(1, 13):
                    for res_tok, base_e in (("B:GLY:11", -5.0), ("R:B:GLY:12", -3.0), ("B:VAL:13", -1.5)):
                        e_val = round(base_e + 0.05 * ((fr % 4) - 1.5), 4)
                        cc_rows.append(
                            f"CC_SYS,WT,R1,GB2,total,{res_tok},DECOMP_PARTNER_ALL,f{fr},{fr},{fr * 10.0},{e_val},kcal/mol"
                        )
                cc_csv.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")
                cc_meta = out_dir / "dss001_cross_chain_meta.yaml"
                cc_meta.write_text(
                    'schema_version: "0.1"\nenergy_unit: kcal/mol\nsign_convention: negative_is_stabilizing\nsnapshots_shared_across_methods: false\n',
                    encoding="utf-8",
                )
                page.get_by_text("1. Data & Inventory", exact=False).first.click()
                ds_input = page.get_by_label("Dataset (.csv / .csv.gz", exact=False)
                if not ds_input.is_visible():
                    page.get_by_text("Local Files & Upload", exact=False).first.click()
                _fill_and_commit(ds_input, str(cc_csv))
                _fill_and_commit(page.get_by_label("Metadata Sidecar (.yaml / .json)"), str(cc_meta))
                _fill_and_commit(page.get_by_label("Structure (.pdb, optional)"), str(cc_pdb))
                page.get_by_role("button", name="Load Local Files").click()
                page.get_by_text("dss001_cross_chain_probe.csv", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                _fill_and_commit(page.get_by_label("Top-k Hotspots"), "2")
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "200")
                run_analysis(page)
                page.get_by_text("5. 3D Viewer", exact=False).first.click()
                _wait_viewer_ready_or_error(page)
                page.wait_for_function(
                    """() => {
                        if (!window.__decompstat_mol3d) return false;
                        return window.__decompstat_mol3d.getColouredKeys().length === 0
                            && window.__decompstat_mol3d.getCanvasStats().mapped_count === 0;
                    }""",
                    timeout=UI_WAIT_MS,
                )
                evidence["dss001_cross_chain"] = page.evaluate(
                    """() => ({
                        mapped_count: window.__decompstat_mol3d.getCanvasStats().mapped_count,
                        coloured_count: window.__decompstat_mol3d.getColouredKeys().length,
                    })"""
                )
                s19 = ss_dir / "19_dss001_cross_chain_refused.png"
                _save_screenshot(page, s19)
                evidence["screenshots"].append(s19.name)

                # DSS-002 browser regression: constant target ranking -> backend returns spearman_rho=None;
                # Tab 4 must show N/A explanation, preserve valid Jaccard + scatter, and export cleanly.
                tied_csv = out_dir / "dss002_constant_target.csv"
                tied_rows = [
                    "system_id,state_id,replica_id,method_id,component,res_1,res_2,sample_id,frame_id,time_ps,energy_total,energy_unit"
                ]
                for fr in range(1, 13):
                    for r_idx, r_tok in enumerate(("A:ALA:1", "A:ASP:2", "A:TRP:3", "A:SER:4", "A:GLU:5")):
                        e_ref = round(-4.5 + 0.9 * r_idx + 0.05 * ((fr % 4) - 1.5), 4)
                        e_tgt = -2.0  # Identical constant mean across all entities -> undefined Spearman
                        tied_rows.append(
                            f"TIED_SYS,WT,R1,A_REF,total,{r_tok},DECOMP_PARTNER_ALL,f{fr},{fr},{fr * 10.0},{e_ref},kcal/mol"
                        )
                        tied_rows.append(
                            f"TIED_SYS,WT,R1,B_CONST,total,{r_tok},DECOMP_PARTNER_ALL,f{fr},{fr},{fr * 10.0},{e_tgt},kcal/mol"
                        )
                tied_csv.write_text("\n".join(tied_rows) + "\n", encoding="utf-8")
                tied_meta = out_dir / "dss002_constant_target_meta.yaml"
                tied_meta.write_text(
                    'schema_version: "0.1"\nenergy_unit: kcal/mol\nsign_convention: negative_is_stabilizing\nsnapshots_shared_across_methods: true\n',
                    encoding="utf-8",
                )
                page.get_by_text("1. Data & Inventory", exact=False).first.click()
                ds_input = page.get_by_label("Dataset (.csv / .csv.gz", exact=False)
                if not ds_input.is_visible():
                    page.get_by_text("Local Files & Upload", exact=False).first.click()
                _fill_and_commit(ds_input, str(tied_csv))
                _fill_and_commit(page.get_by_label("Metadata Sidecar (.yaml / .json)"), str(tied_meta))
                _fill_and_commit(page.get_by_label("Structure (.pdb, optional)"), "")
                page.get_by_role("button", name="Load Local Files").click()
                page.get_by_text("dss002_constant_target.csv", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                _fill_and_commit(page.get_by_label("Top-k Hotspots"), "3")
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "200")
                run_analysis(page)
                page.get_by_text("4. Rank Stability", exact=False).first.click()
                page.get_by_text("undefined — constant input ranking", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("Top-3 Jaccard", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                dss002_na_ok = _any_visible(page, "undefined — constant input ranking") and _any_visible(page, "Top-3 Jaccard")
                dss002_no_display_err = not _any_visible(page, "Result display error")
                dss002_export_enabled = _wait_until(lambda: not _export_disabled(page), timeout_s=UI_WAIT_MS / 1000.0)
                s20 = ss_dir / "20_dss002_constant_ranking_spearman_na.png"
                _save_screenshot(page, s20)
                evidence["screenshots"].append(s20.name)
                evidence["dss002_constant_ranking"] = {
                    "spearman_na_explained": dss002_na_ok,
                    "no_result_display_error": dss002_no_display_err,
                    "export_enabled": dss002_export_enabled,
                }

                # Phase 3B: Native AMBER / gmx_MMPBSA import browser workflow
                # (refusal of real CC-BY averaged-only .dat -> two-protocol AMBER preview & convert ->
                #  stale-result invalidation -> paired analysis -> 3D native-import safeguard -> export & replay)
                repo_root_p = pathlib.Path(__file__).resolve().parents[1]
                avg_fixture = repo_root_p / "tests" / "fixtures" / "native_import" / "real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat"
                nat_dir = out_dir / "native_e2e_inputs"
                nat_dir.mkdir(parents=True, exist_ok=True)
                nat_gb2 = nat_dir / "e2e_amber_gb2.csv"
                nat_gb5 = nat_dir / "e2e_amber_gb5.csv"
                for fp_nat, off in ((nat_gb2, 0.0), (nat_gb5, -0.4)):
                    lns = [
                        "Generalized Born Decomposition Energies",
                        "",
                        "DELTAS:",
                        "",
                        "DELTA,Total Energy Decomposition:",
                        "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL",
                    ]
                    for fr in range(1, 16):
                        for r_i, (rname, rloc) in enumerate(
                            (("ALA   1", "R ALA   1"), ("ASP   2", "R ASP   2"), ("TRP   3", "R TRP   3"), ("SER   4", "R SER   4"), ("LIG   5", "L LIG   1"))
                        ):
                            vdw = round(-1.5 - 0.35 * r_i - 0.02 * ((fr + r_i) % 5) + off, 4)
                            ele = round(-2.0 + 0.4 * r_i + 0.03 * (fr % 6) - 0.4 * off, 4)
                            pol = round(0.95 - 0.08 * r_i, 4)
                            npv = round(-0.2 - 0.04 * r_i, 4)
                            tot = round(vdw + ele + pol + npv, 4)
                            lns.append(f"{fr},{rname},{rloc},0.0000,{vdw:.4f},{ele:.4f},{pol:.4f},{npv:.4f},{tot:.4f}")
                    fp_nat.write_text("\n".join(lns) + "\n", encoding="utf-8")

                page.get_by_text("1. Data & Inventory", exact=False).first.click()
                page.get_by_text("Import Native AMBER MMPBSA.py / gmx_MMPBSA", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("Import Native AMBER MMPBSA.py / gmx_MMPBSA", exact=False).first.click()

                # 1. Refusal of real CC-BY averaged-only .dat (X8: wait for both alert and markdown preview body)
                _fill_and_commit(page.get_by_label("Protocol 1 Native File", exact=False), str(avg_fixture))
                page.get_by_role("button", name="Detect & Preview Native File(s)").click()
                page.get_by_text("REFUSED [AVERAGED_ONLY]", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("-deo", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                nat_refused_ok = _any_visible(page, "REFUSED [AVERAGED_ONLY]") and _any_visible(page, "-deo")
                s15 = ss_dir / "15_phase3b_native_refusal_averaged_only.png"
                _save_screenshot(page, s15)
                evidence["screenshots"].append(s15.name)

                # 2. Two-protocol native AMBER preview -> explicit metadata -> convert & load (invalidates prior run!)
                nat_save_dir = out_dir / "native_e2e_canonical"
                _fill_and_commit(page.get_by_label("Protocol 1 Native File", exact=False), str(nat_gb2))
                _fill_and_commit(page.get_by_label("Protocol 2 Native File", exact=False), str(nat_gb5))
                page.get_by_role("button", name="Detect & Preview Native File(s)").click()
                page.get_by_text("Native file(s) validated and ready to convert", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("amber_mmpbsa", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("SUPPORTED", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                nat_preview_ok = _any_visible(page, "amber_mmpbsa") and _any_visible(page, "SUPPORTED")

                _fill_and_commit(page.get_by_label("System ID *", exact=False), "NATIVE_E2E")
                _fill_and_commit(page.get_by_label("State ID *", exact=False), "bound_complex")
                _fill_and_commit(page.get_by_label("Protocol 1 ID (method_id) *", exact=False), "GB2")
                _fill_and_commit(page.get_by_label("Protocol 1 Replica ID *", exact=False), "R1")
                _fill_and_commit(page.get_by_label("Protocol 2 ID (method_id)", exact=False), "GB5")
                page.locator("input[type='checkbox']:visible").first.check()
                _fill_and_commit(page.get_by_label("Persistent Output Directory", exact=False), str(nat_save_dir))
                page.get_by_role("button", name="Convert & Load Native Dataset(s)").click()
                page.get_by_text("Native dataset converted & loaded", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                nat_export_disabled_after_load = _wait_until(
                    lambda: _export_disabled(page), timeout_s=UI_WAIT_MS / 1000.0
                )
                s16 = ss_dir / "16_phase3b_native_two_protocol_import.png"
                _save_screenshot(page, s16)
                evidence["screenshots"].append(s16.name)

                # 3. Run analysis on assembled two-protocol native dataset -> verify Tab 3 paired + Tab 5 3D safeguard
                _fill_and_commit(page.get_by_label("Top-k Hotspots"), "4")
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "300")
                run_analysis(page)
                page.get_by_text("3. Paired Diff", exact=False).first.click()
                page.get_by_text("GB5 − GB2", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.get_by_text("Paired comparison", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                nat_paired_ok = _any_visible(page, "GB5 − GB2") and _any_visible(page, "Paired comparison")
                page.get_by_text("5. 3D Viewer", exact=False).first.click()
                page.get_by_text(
                    "3D colouring disabled for native MMPBSA.py / gmx_MMPBSA import", exact=False
                ).first.wait_for(timeout=UI_WAIT_MS)
                nat_3d_disabled_ok = _any_visible(page, "3D colouring disabled for native MMPBSA.py / gmx_MMPBSA import")
                s17 = ss_dir / "17_phase3b_native_3d_safeguard.png"
                _save_screenshot(page, s17)
                evidence["screenshots"].append(s17.name)

                # 4. Export bundle & verify native_import provenance + decompstat==1.0.1 replay!
                nat_export_root = export_tmp / "native_e2e_exports"
                page.get_by_text("6. Provenance & Export", exact=False).first.click()
                _fill_and_commit(page.get_by_label("Export Output Directory"), str(nat_export_root))
                _fill_and_commit(page.get_by_label("Bundle Name (optional, non-overwriting)"), "native_e2e_bundle")
                page.get_by_role("button", name="Export Reproducible Provenance Bundle").click()
                page.get_by_text("native_e2e_bundle", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                s18 = ss_dir / "18_phase3b_native_provenance_export.png"
                _save_screenshot(page, s18)
                evidence["screenshots"].append(s18.name)

                nat_bundle_dir = nat_export_root / "native_e2e_bundle"
                nat_prov_json = json.loads((nat_bundle_dir / "provenance.json").read_text(encoding="utf-8"))
                nat_prov_ok = bool(
                    isinstance(nat_prov_json.get("native_import"), dict)
                    and nat_prov_json["native_import"].get("native_import") is True
                    and len(nat_prov_json["native_import"].get("sources") or []) == 2
                )
                sys.path.insert(0, repo_src)
                from decompstat_studio.core.exporters import verify_exported_bundle

                nat_csv_p = next(nat_save_dir.glob("*.csv"))
                nat_meta_p = next(nat_save_dir.glob("*_metadata.yaml"))
                nat_replay_ok, nat_replay_det = verify_exported_bundle(
                    nat_bundle_dir, data_path=nat_csv_p, meta_path=nat_meta_p, replay=True
                )
                nat_replay_has_paired = "paired_comparison.csv" in (nat_replay_det.get("replay_max_abs_diff") or {})
                evidence["phase3b_native_import_e2e"] = {
                    "averaged_only_refused": nat_refused_ok,
                    "two_protocol_preview_ok": nat_preview_ok,
                    "export_disabled_on_native_load_invalidation": nat_export_disabled_after_load,
                    "paired_comparison_ok": nat_paired_ok and nat_replay_has_paired,
                    "native_3d_colouring_disabled_safeguard": nat_3d_disabled_ok,
                    "provenance_has_native_import_sources": nat_prov_ok,
                    "verify_replay_ok": nat_replay_ok and nat_replay_has_paired,
                    "verify_replay_diffs": nat_replay_det.get("replay_max_abs_diff"),
                }

                # Restore bundled 48-residue Thrombin demo so Live Cancel runs on the standard workload
                page.get_by_role("button", name="Load Demo (Thrombin 1PPB + PDB)").click()
                page.get_by_text("thrombin_1ppb_decomp.csv", exact=False).first.wait_for(timeout=UI_WAIT_MS)

                # Live Cancel Test in Sidebar UI (moved AFTER all completed-run stale checks so a
                # cancelled status can never mask the stale-result invariants).
                _fill_and_commit(page.get_by_label("Bootstrap Replicates (n_boot)"), "12000")
                page.get_by_role("button", name="Run DecompStat Analysis").click()
                page.get_by_text("Status: running", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                page.wait_for_timeout(900)
                running_txt = page.locator("p", has_text="UI Heartbeat:").first.inner_text()
                t_c = time.perf_counter()
                page.get_by_role("button", name="Cancel Analysis").click()
                page.get_by_text("Status: cancelled", exact=False).first.wait_for(timeout=10000)
                cancel_ui_ms = round((time.perf_counter() - t_c) * 1000.0, 1)
                cancelled_txt = page.locator("p", has_text="UI Heartbeat:").first.inner_text()
                evidence["live_cancel_ui"] = {
                    "running_status": running_txt,
                    "cancelled_status": cancelled_txt,
                    "ui_cancel_roundtrip_ms": cancel_ui_ms,
                    "zero_orphans_reported": ("Surviving Children: 0" in cancelled_txt or "surviving_children=0" in cancelled_txt),
                }

                # Phase 2E R3 + DSS-003: WebGL unavailability must yield a visible, informative error.
                # Deterministic pre-initialization fault injection via add_init_script BEFORE goto():
                # pn.Tabs mounts Mol3DViewer eagerly on page load, so defining a non-overwritable
                # window.$3Dmol stub prior to navigation guarantees createViewer throws on first init.
                fail_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                fail_ctx.add_init_script(
                    """(() => {
                        const stub = {
                            createViewer: function () {
                                throw new Error('Error creating WebGL context.');
                            }
                        };
                        Object.defineProperty(window, '$3Dmol', {
                            configurable: true,
                            enumerable: true,
                            get: function () { return stub; },
                            set: function () { /* keep fault stub active before viewer init */ },
                        });
                    })();"""
                )
                fail_page = fail_ctx.new_page()
                fail_page.goto(auth_url, wait_until="networkidle", timeout=90000)
                fail_page.get_by_text("Validated with", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                fail_page.get_by_text("5. 3D Viewer", exact=False).first.click()
                fail_page.wait_for_function(
                    "() => window.__decompstat_mol3d_error !== undefined || window.__decompstat_mol3d !== undefined",
                    timeout=25000,
                )
                fail_page.get_by_text("3D molecular viewer failed to initialize", exact=False).first.wait_for(
                    timeout=UI_WAIT_MS
                )
                init_error = fail_page.evaluate("() => window.__decompstat_mol3d_error || null")
                success_hook = fail_page.evaluate("() => window.__decompstat_mol3d !== undefined")
                error_box_visible = _any_visible(fail_page, "3D molecular viewer failed to initialize")
                s14 = ss_dir / "14_r3_webgl_failure_error.png"
                _save_screenshot(fail_page, s14)
                evidence["screenshots"].append(s14.name)
                evidence["viewer_init_error"] = {
                    "webgl_forced_unavailable": True,
                    "method": "pre-navigation context.add_init_script $3Dmol.createViewer fault ('Error creating WebGL context.')",
                    "error_hook": init_error,
                    "error_stage": (init_error or {}).get("stage"),
                    "success_hook_published": bool(success_hook),
                    "error_box_visible": bool(error_box_visible),
                    "message_mentions_webgl": bool(init_error and "WebGL" in str(init_error.get("message", ""))),
                    "positive_control_normal_webgl_ok": bool(
                        canvas_stats.get("exists")
                        and canvas_stats.get("has_png_uri")
                        and demo_coloured_count == 48
                    ),
                }
                fail_ctx.close()

                evidence["full_workflow"] = {
                    "initial_load_s": load_s,
                    "analysis_runtime_s": run_s,
                    "canvas_stats": canvas_stats,
                    "mapped_residue_keys": demo_mapped_count,
                    "coloured_residue_keys": demo_coloured_count,
                    "unresolved_keys": demo_unresolved_keys,
                    "server_rss_mb": round(srv_ps.memory_info().rss / (1024 * 1024), 1),
                }
                evidence["offline_audit"] = {
                    "blocked_external_requests_count": len(blocked_external),
                    "blocked_external_requests": blocked_external,
                    "local_requests_count": len(local_reqs),
                    "local_3dmol_200": any("/assets/3Dmol-min.js" in r["url"] and r["status"] == 200 for r in local_reqs),
                    "console_errors_count": len(console_errors),
                    "console_errors": console_errors[:10],
                }
                browser.close()
                active_browser = None
            except BaseException as exc:
                # Capture failure diagnostics while the Playwright driver is still alive.
                failure_info = {"error_type": type(exc).__name__, "error": str(exc)}
                try:
                    fail_shot = ss_dir / "FAILURE_state.png"
                    _save_screenshot(page, fail_shot, timeout_ms=45000)
                    failure_info["screenshot"] = f"screenshots/{fail_shot.name}"
                except Exception:
                    pass
                try:
                    failure_info["url"] = page.url
                except Exception:
                    pass
                raise
    except BaseException as exc:
        if not failure_info:
            failure_info = {"error_type": type(exc).__name__, "error": str(exc)}
        raise
    finally:
        if active_browser is not None:
            try:
                active_browser.close()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        try:
            server_log.flush()
            server_log.close()
        except Exception:
            pass
        (ss_dir / "console_full.log").write_text("\n".join(console_all), encoding="utf-8")
        (out_dir / "page_errors.log").write_text("\n".join(page_errors), encoding="utf-8")
        if failure_info:
            failure_info["console_tail"] = console_all[-40:]
            failure_info["page_errors"] = page_errors[-20:]
            partial = dict(evidence)
            partial["failure"] = failure_info
            (out_dir / "studio_e2e_playwright_evidence_PARTIAL.json").write_text(
                json.dumps(partial, indent=2, default=str), encoding="utf-8"
            )
            (out_dir / "failure_evidence.json").write_text(
                json.dumps(failure_info, indent=2, default=str), encoding="utf-8"
            )

    required_exports = {
        "paired_comparison.csv",
        "provenance.json",
        "rank_agreement.json",
        "rank_stability.csv",
        "replay_cli.ps1",
        "replay_cli.sh",
        "report.html",
        "residue_uncertainty.csv",
    }
    canvas = evidence["full_workflow"].get("canvas_stats", {})
    blank = evidence.get("blank_chain_demo") or {}
    viewer_init_error = evidence.get("viewer_init_error") or {}
    sec = evidence.get("security_audit") or {}
    pres = evidence.get("presentation_audit") or {}
    checks = {
        "auth_unauth_root_gated": sec.get("unauth_root_redirected_to_login") is True,
        "auth_unauth_assets_403": sec.get("unauth_assets_status") == 403,
        "auth_invalid_token_403": sec.get("invalid_token_login_status") == 403,
        "auth_no_token_leak": (sec.get("health_leaks_token") is False and sec.get("token_leaked_in_export") is False),
        "presentation_no_raw_latex": bool(pres.get("tab2_raw_latex_absent") and pres.get("tab4_raw_latex_absent")),
        "presentation_numeric_3d_legend": pres.get("tab5_numeric_legend_ok") is True,
        "zero_external_requests": evidence["offline_audit"].get("blocked_external_requests_count") == 0,
        "zero_console_errors": evidence["offline_audit"].get("console_errors_count") == 0,
        "local_3dmol_served": evidence["offline_audit"].get("local_3dmol_200") is True,
        "webgl_rendered": bool(canvas.get("exists") and canvas.get("has_png_uri") and canvas.get("mapped_count") == 48),
        "all_mapped_keys_resolve": bool(
            canvas.get("mapped_count") == 48
            and canvas.get("unresolved_count") == 0
            and evidence["full_workflow"].get("coloured_residue_keys") == 48
        ),
        "table_to_3d_exact": len(evidence["table_to_3d_picking"]) == 2 and all(
            row["exact_match"] for row in evidence["table_to_3d_picking"]
        ),
        "actual_mouse_3d_exact": len(evidence["actual_mouse_3d_picking"]) == 4 and all(
            row["direct_mouse_hit_exact"] for row in evidence["actual_mouse_3d_picking"]
        ),
        "export_complete": required_exports.issubset(set(evidence["export_ui"].get("files", []))),
        "cancel_without_orphans": evidence["live_cancel_ui"].get("zero_orphans_reported") is True,
        "blank_chain_demo_coloured": bool(
            blank.get("mapped_count") == 48
            and blank.get("unresolved_count") == 0
            and blank.get("coloured_count") == 48
            and blank.get("all_keys_underscore") is True
        ),
        # DSS-001: chain-qualified residues (B:GLY:11 / R:B:GLY:12) never cross-map onto chain A.
        "dss001_cross_chain_refused": bool(
            (evidence.get("dss001_cross_chain") or {}).get("mapped_count") == 0
            and (evidence.get("dss001_cross_chain") or {}).get("coloured_count") == 0
        ),
        # DSS-002: constant target ranking renders explicit N/A explanation without display error.
        "dss002_constant_ranking_handled": bool(
            (evidence.get("dss002_constant_ranking") or {}).get("spearman_na_explained") is True
            and (evidence.get("dss002_constant_ranking") or {}).get("no_result_display_error") is True
            and (evidence.get("dss002_constant_ranking") or {}).get("export_enabled") is True
        ),
        # Phase 2E B1: completed-run parameter change invalidated continuously for >= 2 s.
        "b1_parameter_change_invalidated": bool(evidence["b1_parameter_change_stale"].get("all_samples_ok")),
        # Phase 2E R3 + DSS-003: pre-init WebGL failure produces a visible error alongside positive WebGL control.
        "viewer_init_error_reported": bool(
            viewer_init_error.get("error_hook")
            and viewer_init_error.get("error_stage") == "webgl-createViewer"
            and viewer_init_error.get("success_hook_published") is False
            and viewer_init_error.get("error_box_visible") is True
            and viewer_init_error.get("message_mentions_webgl") is True
            and viewer_init_error.get("positive_control_normal_webgl_ok") is True
        ),
        # Phase 3B: Native AMBER / gmx_MMPBSA import real-browser workflow checks
        "phase3b_native_averaged_refused": bool((evidence.get("phase3b_native_import_e2e") or {}).get("averaged_only_refused")),
        "phase3b_native_two_protocol_preview_and_invalidate": bool(
            (evidence.get("phase3b_native_import_e2e") or {}).get("two_protocol_preview_ok")
            and (evidence.get("phase3b_native_import_e2e") or {}).get("export_disabled_on_native_load_invalidation")
        ),
        "phase3b_native_paired_and_3d_safeguard": bool(
            (evidence.get("phase3b_native_import_e2e") or {}).get("paired_comparison_ok")
            and (evidence.get("phase3b_native_import_e2e") or {}).get("native_3d_colouring_disabled_safeguard")
        ),
        "phase3b_native_export_provenance_and_replay": bool(
            (evidence.get("phase3b_native_import_e2e") or {}).get("provenance_has_native_import_sources")
            and (evidence.get("phase3b_native_import_e2e") or {}).get("verify_replay_ok")
        ),
    }
    if evidence["public_reference"]:
        ref = evidence["public_reference"]
        ref_canvas = ref.get("canvas_stats", {})
        stale = ref.get("stale_state_after_dataset_switch", {})
        counts = ref.get("identity_counts", {})
        # Phase 2E B1: completed-run dataset switch invalidated continuously for >= 2 s.
        checks["b1_dataset_switch_invalidated"] = bool(evidence["b1_dataset_switch_stale"].get("all_samples_ok"))
        checks["public_reference_stale_invalidated"] = bool(
            stale.get("stale_banner_visible") is True
            and stale.get("previous_dataset_entity_visible") is False
            and stale.get("export_button_disabled") is True
        )
        checks["public_reference_workflow"] = bool(
            ref.get("validated_rows_21084")
            and ref_canvas.get("exists")
            and ref_canvas.get("has_png_uri")
            and ref_canvas.get("png_uri_len", 0) > 100000
            and required_exports.issubset(set(ref.get("export_files", [])))
        )
        # P0-1 / audit F-1: 23 of 27 identifiers disagree in residue type with the public PDB;
        # the strict mapper must report that and colour nothing.
        checks["public_reference_residue_identity"] = bool(
            counts.get("mismatch", 0) > 0
            and counts.get("mismatch", 0) + counts.get("exact", 0) >= 27
            and ref.get("coloured_keys", 0) == 0
            and "colouring disabled" in str(ref.get("mapping_status_text", ""))
        )
    evidence["checks"] = checks
    evidence["all_passed"] = all(checks.values())
    evidence["failed_checks"] = [name for name, passed in checks.items() if not passed]

    out_json = out_dir / "studio_e2e_playwright_evidence.json"
    out_json.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"Saved {out_json}")
    print(json.dumps(evidence, indent=2))
    if evidence["failed_checks"]:
        raise AssertionError(f"Browser verification failed: {evidence['failed_checks']}")


if __name__ == "__main__":
    main()
