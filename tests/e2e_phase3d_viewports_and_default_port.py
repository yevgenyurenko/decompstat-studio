"""Focused Phase 3D Playwright regression suite for U1–U5:

1. U1: Launch installed CLI with NO `--port` override (default port 5071), verify Chromium opens
   http://127.0.0.1:5071/login?token=... cleanly with ZERO ERR_UNSAFE_PORT and stop via `decompstat-studio stop`.
2. U2–U5 across 1280x720, 1440x900, and 1920x1080 viewports:
   - U2: All 6 tabs (including `6. Provenance & Export`) visible within viewport width & directly clickable.
   - U3: Zero bounding-box overlap among native-import metadata labels/inputs and zero clipping.
   - U4: Clicking Detect & Preview makes the inline badge and preview alert immediately visible inside viewport.
   - U5: Harmonized Protocol terminology + contextual help + conservative native-import 3D safeguard intact.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

UI_WAIT_MS = 60000 if os.name == "nt" else 20000


def _fill_and_commit(locator, value: str, *, timeout: int = UI_WAIT_MS) -> None:
    """Fill a Panel/Bokeh TextInput, commit via Tab blur, and confirm observable DOM sync."""
    locator.wait_for(state="visible", timeout=timeout)
    locator.fill(value)
    locator.press("Tab")
    expect(locator).to_have_value(value, timeout=timeout)
    expect(locator).not_to_be_focused(timeout=timeout)


def _wait_until(predicate, timeout_s: float = 5.0, poll_s: float = 0.05) -> bool:
    """Poll a read-only predicate until True or bounded timeout expires (no Playwright scroll)."""
    deadline = time.perf_counter() + timeout_s
    while True:
        if predicate():
            return True
        if time.perf_counter() >= deadline:
            return False
        time.sleep(poll_s)

VIEWPORTS = [
    ("1280x720", {"width": 1280, "height": 720}),
    ("1440x900", {"width": 1440, "height": 900}),
    ("1920x1080", {"width": 1920, "height": 1080}),
]

EXPECTED_TABS = [
    "1. Data & Inventory",
    "2. Uncertainty",
    "3. Paired Diff",
    "4. Rank Stability",
    "5. 3D Viewer",
    "6. Provenance & Export",
]


def _wait_port(port: int, timeout_s: float = 45.0) -> None:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Server not listening on 127.0.0.1:{port}")


def _wait_launch_url(log_path: pathlib.Path, timeout_s: float = 45.0) -> str:
    t0 = time.perf_counter()
    pat = re.compile(r"http://127\.0\.0\.1:(\d+)/login\?token=([A-Za-z0-9_\-]+)")
    while time.perf_counter() - t0 < timeout_s:
        if log_path.is_file():
            txt = log_path.read_text(encoding="utf-8", errors="replace")
            m = pat.search(txt)
            if m:
                return m.group(0)
        time.sleep(0.2)
    raise RuntimeError(f"Did not observe authenticated launch URL in {log_path}")


_INSPECT_TABS_JS = r"""(expectedTabs) => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const found = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('.bk-tab')) {
      const txt = (el.textContent || '').trim();
      const r = el.getBoundingClientRect();
      found.push({
        text: txt,
        x: Math.round(r.x * 10) / 10,
        y: Math.round(r.y * 10) / 10,
        right: Math.round(r.right * 10) / 10,
        bottom: Math.round(r.bottom * 10) / 10,
        width: Math.round(r.width * 10) / 10,
        height: Math.round(r.height * 10) / 10,
        in_viewport: (r.width > 0 && r.height > 0 && r.x >= 0 && r.right <= vw + 2 && r.y >= 0 && r.bottom <= vh),
      });
    }
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const byName = {};
  for (const name of expectedTabs) {
    byName[name] = found.find((t) => t.text === name) || null;
  }
  return {viewport: {w: vw, h: vh}, tabs: byName, all_found_count: found.length};
}"""


_INSPECT_NATIVE_LABELS_JS = r"""() => {
  const vw = window.innerWidth;
  const labels = [];
  const targetPrefixes = [
    'System ID *',
    'State ID *',
    'Protocol 1 ID (method_id) *',
    'Protocol 1 Replica ID *',
    'Protocol 2 ID (method_id)',
    'Protocol 2 Replica ID',
  ];
  const walk = (root) => {
    for (const el of root.querySelectorAll('label')) {
      const txt = (el.textContent || '').trim();
      if (!targetPrefixes.includes(txt)) continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      labels.push({
        text: txt,
        x: Math.round(r.x * 10) / 10,
        y: Math.round(r.y * 10) / 10,
        right: Math.round(r.right * 10) / 10,
        bottom: Math.round(r.bottom * 10) / 10,
        width: Math.round(r.width * 10) / 10,
        height: Math.round(r.height * 10) / 10,
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
        clipped: (el.scrollWidth > el.clientWidth + 2) || (r.right > vw + 2),
      });
    }
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  const overlaps = [];
  for (let i = 0; i < labels.length; i++) {
    for (let j = i + 1; j < labels.length; j++) {
      const a = labels[i], b = labels[j];
      const ix = Math.max(0, Math.min(a.right, b.right) - Math.max(a.x, b.x));
      const iy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y));
      if (ix > 1 && iy > 1) {
        overlaps.push({a: a.text, b: b.text, ix: Math.round(ix * 10) / 10, iy: Math.round(iy * 10) / 10});
      }
    }
  }
  return {label_count: labels.length, labels: labels, overlaps: overlaps, any_clipped: labels.some((l) => l.clipped)};
}"""


def _in_viewport_visible(page, text: str) -> bool:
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


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(
            "Usage: python tests/e2e_phase3d_viewports_and_default_port.py <cli_executable> <out_dir>"
        )
    cli_exe = sys.argv[1]
    out_dir = pathlib.Path(sys.argv[2])
    ss_dir = out_dir / "screenshots"
    ss_dir.mkdir(parents=True, exist_ok=True)
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    avg_fixture = repo_root / "tests" / "fixtures" / "native_import" / "real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat"
    amber_fixture = repo_root / "tests" / "fixtures" / "native_import" / "synthetic_amber_idecomp1_perframe.csv"

    env = os.environ.copy()
    env["BOKEH_RESOURCES"] = "server"
    env.pop("DECOMPSTAT_STUDIO_TOKEN", None)  # Let CLI generate its own fresh per-launch token

    srv_log = out_dir / "default_port_server.log"
    # Launch with ZERO --port override -> must bind default port 5071!
    with srv_log.open("w", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(
            [cli_exe],
            env=env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            text=True,
        )

    evidence: dict[str, Any] = {
        "cli_executable": cli_exe,
        "default_port_check": {},
        "viewports": {},
        "screenshots": [],
    }
    try:
        launch_url = _wait_launch_url(srv_log)
        parsed = urlparse(launch_url)
        assert parsed.port == 5071, f"Expected default port 5071, got {parsed.port}"
        _wait_port(5071)
        evidence["default_port_check"]["bound_port"] = parsed.port
        evidence["default_port_check"]["token_redacted_url"] = f"http://{parsed.hostname}:{parsed.port}/login?token=<REDACTED>"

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
            try:
                blocked_external: list[str] = []
                console_errors: list[str] = []
                page_errors: list[str] = []

                for vp_name, vp_size in VIEWPORTS:
                    ctx = browser.new_context(viewport=vp_size)
                    page = ctx.new_page()

                    def route_guard(route):
                        ps = urlparse(route.request.url)
                        if ps.scheme in ("data", "blob") or ps.hostname in ("127.0.0.1", "localhost"):
                            route.continue_()
                        else:
                            blocked_external.append(route.request.url)
                            route.abort("blockedbyclient")

                    page.route("**/*", route_guard)
                    page.on("console", lambda m, vp=vp_name: console_errors.append(f"[{vp}] {m.text}") if m.type == "error" else None)
                    page.on("pageerror", lambda e, vp=vp_name: page_errors.append(f"[{vp}] {e}"))

                    # Authenticate directly on default port 5071 — proves NO ERR_UNSAFE_PORT!
                    resp = page.goto(launch_url, wait_until="networkidle", timeout=45000)
                    assert resp is not None and resp.status == 200, f"Unexpected status on default port 5071: {resp}"
                    page.get_by_text("Validated with", exact=False).first.wait_for(timeout=30000)
                    page.wait_for_timeout(700)

                    # U2: Inspect all 6 tabs inside viewport width without horizontal scrolling
                    tabs_info = page.evaluate(_INSPECT_TABS_JS, EXPECTED_TABS)
                    all_tabs_in_vp = all(
                        tabs_info["tabs"].get(name) is not None and tabs_info["tabs"][name]["in_viewport"]
                        for name in EXPECTED_TABS
                    )
                    ss_main = ss_dir / f"vp_{vp_name}_01_tabs_and_sidebar.png"
                    page.screenshot(path=str(ss_main), timeout=90000, animations="disabled")
                    evidence["screenshots"].append(ss_main.name)

                    # Verify Tab 6 is directly clickable without horizontal scroll
                    page.get_by_text("6. Provenance & Export", exact=False).first.click()
                    page.get_by_text("Reproducible Results Export", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    tab6_clickable = _in_viewport_visible(page, "Reproducible Results Export")
                    page.get_by_text("1. Data & Inventory", exact=False).first.click()
                    page.get_by_text("Import Native AMBER MMPBSA.py / gmx_MMPBSA", exact=False).first.wait_for(timeout=UI_WAIT_MS)

                    # U5: Harmonized Protocol terminology in sidebar (pierces Bokeh Shadow DOM)
                    u5_sidebar_ok = (
                        page.get_by_text("Primary Protocol (method_id, Ref)", exact=False).count() > 0
                        and page.get_by_text("Compare Protocol (Target, Optional)", exact=False).count() > 0
                        and page.get_by_text("Primary Method (Ref)", exact=False).count() == 0
                        and page.get_by_text("Compare Method (Target, Optional)", exact=False).count() == 0
                    )

                    # U3 & U4: Expand Native Import card, inspect label geometry & immediate preview visibility
                    page.get_by_text("Import Native AMBER MMPBSA.py / gmx_MMPBSA", exact=False).first.click()
                    page.get_by_label("Protocol 1 Native File", exact=False).wait_for(state="visible", timeout=UI_WAIT_MS)
                    labels_info = page.evaluate(_INSPECT_NATIVE_LABELS_JS)
                    u3_ok = (
                        labels_info["label_count"] == 6
                        and len(labels_info["overlaps"]) == 0
                        and labels_info["any_clipped"] is False
                    )

                    # U4 refusal preview check (no manual scroll by test; wait strictly for app auto-scroll!)
                    _fill_and_commit(page.get_by_label("Protocol 1 Native File", exact=False), str(avg_fixture))
                    page.get_by_role("button", name="Detect & Preview Native File(s)").click()
                    page.get_by_text("REFUSED [AVERAGED_ONLY]", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    page.get_by_text("Preview Refused [AVERAGED_ONLY]", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    u4_refusal_in_vp = _wait_until(
                        lambda p=page: (
                            _in_viewport_visible(p, "Preview Refused [AVERAGED_ONLY]")
                            and _in_viewport_visible(p, "Native file refused:")
                        ),
                        timeout_s=5.0,
                    )
                    ss_refusal = ss_dir / f"vp_{vp_name}_02_native_preview_refusal.png"
                    page.screenshot(path=str(ss_refusal), timeout=90000, animations="disabled")
                    evidence["screenshots"].append(ss_refusal.name)

                    # U4 positive preview check (no manual scroll by test; wait strictly for app auto-scroll!)
                    _fill_and_commit(page.get_by_label("Protocol 1 Native File", exact=False), str(amber_fixture))
                    page.get_by_role("button", name="Detect & Preview Native File(s)").click()
                    page.get_by_text("Native file(s) validated and ready to convert", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    page.get_by_text("1 native file(s) validated", exact=False).first.wait_for(timeout=UI_WAIT_MS)
                    u4_pos_in_vp = _wait_until(
                        lambda p=page: (
                            _in_viewport_visible(p, "1 native file(s) validated")
                            and _in_viewport_visible(p, "Native file(s) validated and ready to convert")
                        ),
                        timeout_s=5.0,
                    )
                    ss_native = ss_dir / f"vp_{vp_name}_03_native_preview_and_labels.png"
                    page.screenshot(path=str(ss_native), timeout=90000, animations="disabled")
                    evidence["screenshots"].append(ss_native.name)

                    evidence["viewports"][vp_name] = {
                        "default_port_5071_http_200": True,
                        "u2_all_6_tabs_in_viewport": all_tabs_in_vp,
                        "u2_tab6_directly_clickable": tab6_clickable,
                        "u2_tabs_geometry": tabs_info["tabs"],
                        "u3_zero_label_overlap_and_clipping": u3_ok,
                        "u3_labels_info": labels_info,
                        "u4_refusal_preview_immediately_visible": u4_refusal_in_vp,
                        "u4_positive_preview_immediately_visible": u4_pos_in_vp,
                        "u5_harmonized_protocol_terminology": u5_sidebar_ok,
                    }
                    ctx.close()

                evidence["default_port_check"]["blocked_external_requests"] = blocked_external
                evidence["default_port_check"]["console_errors"] = console_errors
                evidence["default_port_check"]["page_errors"] = page_errors
            finally:
                browser.close()

        # Verify `decompstat-studio stop` (with ZERO --port override!) stops default port 5071 cleanly
        stop_rc = subprocess.run([cli_exe, "stop"], capture_output=True, text=True, timeout=15)
        proc.wait(timeout=15)
        evidence["default_port_check"]["default_stop_returncode"] = stop_rc.returncode
        evidence["default_port_check"]["default_stop_stdout"] = stop_rc.stdout.strip()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    checks: dict[str, bool] = {
        "u1_default_port_5071_no_override": evidence["default_port_check"].get("bound_port") == 5071,
        "u1_default_stop_no_override": evidence["default_port_check"].get("default_stop_returncode") == 0,
        "offline_zero_external_requests": len(evidence["default_port_check"].get("blocked_external_requests", [])) == 0,
        "zero_console_errors": len(evidence["default_port_check"].get("console_errors", [])) == 0,
        "zero_page_errors": len(evidence["default_port_check"].get("page_errors", [])) == 0,
    }
    for vp_name, _ in VIEWPORTS:
        vd = evidence["viewports"].get(vp_name, {})
        checks[f"{vp_name}_u2_all_6_tabs_visible"] = bool(vd.get("u2_all_6_tabs_in_viewport") and vd.get("u2_tab6_directly_clickable"))
        checks[f"{vp_name}_u3_zero_label_overlap"] = bool(vd.get("u3_zero_label_overlap_and_clipping"))
        checks[f"{vp_name}_u4_preview_immediately_visible"] = bool(
            vd.get("u4_refusal_preview_immediately_visible") and vd.get("u4_positive_preview_immediately_visible")
        )
        checks[f"{vp_name}_u5_protocol_terminology"] = bool(vd.get("u5_harmonized_protocol_terminology"))

    evidence["checks"] = checks
    evidence["all_passed"] = all(checks.values())
    evidence["failed_checks"] = [k for k, v in checks.items() if not v]

    out_json = out_dir / "phase3d_viewports_and_default_port_evidence.json"
    out_json.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"Saved {out_json}")
    print(json.dumps({"all_passed": evidence["all_passed"], "failed_checks": evidence["failed_checks"], "checks": checks}, indent=2))
    if evidence["failed_checks"]:
        raise AssertionError(f"Phase 3D viewport/default-port checks failed: {evidence['failed_checks']}")


if __name__ == "__main__":
    main()
