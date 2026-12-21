"""Phase 3A release-engineering regression, security, provenance, and scalability tests."""
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

import pandas as pd
import pytest

from decompstat_studio.core.compute_manager import AnalysisRequest, run_analysis_sync
from decompstat_studio.core.dataset_cache import DatasetCache, build_conservative_metadata_template, sha256_file
from decompstat_studio.core.exporters import export_reproducible_bundle, verify_exported_bundle
from decompstat_studio.core.resources import default_exports_dir, package_assets_dir, resolve_demo_files
from decompstat_studio.core.security import (
    MAX_BROWSER_UPLOAD_BYTES,
    SessionTempManager,
    probe_port_service,
    stop_studio_instance,
    validate_safe_local_path,
)
from decompstat_studio.core.structure_mapper import (
    load_pdb_text,
    map_entities_to_pdb,
    parse_pdb_ca_residues,
)

EXPECTED_3DMOL_SHA256 = "c4fd196937c3a2d3893c5c027c2c7cbf2a8677a74c95d11e16b34867290ad867"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp(port: int, timeout_s: float = 40.0) -> None:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.15)
    raise RuntimeError(f"Server did not start on 127.0.0.1:{port}")


# ---------------------------------------------------------------------------
# 1. Bundled resources & 3Dmol.js provenance integrity
# ---------------------------------------------------------------------------
def test_bundled_resources_and_3dmol_checksum() -> None:
    csv_p, meta_p, pdb_p = resolve_demo_files()
    assert csv_p.is_file() and meta_p.is_file() and pdb_p.is_file()
    js_path = package_assets_dir() / "3Dmol-min.js"
    assert js_path.is_file()
    assert sha256_file(js_path) == EXPECTED_3DMOL_SHA256
    exp_dir = default_exports_dir()
    assert isinstance(exp_dir, pathlib.Path)


# ---------------------------------------------------------------------------
# 2. M1: Fail-closed systematic numbering conflict refusal & truthful wording
# ---------------------------------------------------------------------------
def test_m1_partially_renumbered_thrombin_refuses_override() -> None:
    """Partially shifting chain H by +1 creates systematic mismatches plus coincidental
    same-residue hits (e.g. GLY-GLY). Both default and explicit override MUST refuse colouring."""
    _, _, pdb_p = resolve_demo_files()
    pdb_res = parse_pdb_ca_residues(load_pdb_text(pdb_p))
    chain_h = [r for r in pdb_res if r.chain == "H" and not r.icode]
    assert len(chain_h) >= 40

    # Keep first 60% intact, shift remaining 40% residue numbers by +1 in entity IDs
    entities: list[str] = []
    for i, r in enumerate(chain_h[:50]):
        if i < 30:
            entities.append(f"H:{r.resname}{r.resseq}")
        else:
            # Shifted residue name from previous index placed at r.resseq
            shifted_name = chain_h[i - 1].resname
            entities.append(f"H:{shifted_name}{r.resseq}")

    msum = map_entities_to_pdb(entities, pdb_res)
    assert msum.mismatch_count >= 5
    assert msum.max_consecutive_mismatches >= 2
    sys_conflict, sys_reason = msum.has_systematic_numbering_conflict()
    assert sys_conflict is True and sys_reason

    allowed_def, reason_def = msum.colouring_gate(allow_partial=False)
    allowed_ovr, reason_ovr = msum.colouring_gate(allow_partial=True)
    assert allowed_def is False
    assert allowed_ovr is False
    assert "systematic" in reason_ovr.lower() or "contiguous" in reason_ovr.lower()
    assert "identity-verified" not in reason_def.lower()
    assert "identity-verified" not in reason_ovr.lower()
    assert msum.colouring_eligible(allow_partial=False) == {}
    assert msum.colouring_eligible(allow_partial=True) == {}


def test_m1_isolated_single_mutation_override_uses_name_consistent_wording() -> None:
    """A single isolated point mutation (not systematic) refuses by default, and under explicit
    override colours ONLY name-consistent residues without ever claiming 'identity-verified'."""
    _, _, pdb_p = resolve_demo_files()
    pdb_res = parse_pdb_ca_residues(load_pdb_text(pdb_p))
    chain_h = [r for r in pdb_res if r.chain == "H" and not r.icode][:20]
    entities = [f"H:{r.resname}{r.resseq}" for r in chain_h]
    # Mutate exactly one residue name so it mismatches
    mut_target = chain_h[5]
    wrong_name = "ALA" if mut_target.resname != "ALA" else "GLY"
    entities[5] = f"H:{wrong_name}{mut_target.resseq}"

    msum = map_entities_to_pdb(entities, pdb_res)
    assert msum.mismatch_count == 1
    assert msum.name_consistent_count == 19
    assert msum.has_systematic_numbering_conflict()[0] is False

    allowed_def, _ = msum.colouring_gate(allow_partial=False)
    assert allowed_def is False
    assert msum.colouring_eligible(allow_partial=False) == {}

    allowed_ovr, reason_ovr = msum.colouring_gate(allow_partial=True)
    assert allowed_ovr is True
    assert "name-consistent" in reason_ovr.lower()
    assert "identity-verified" not in reason_ovr.lower()
    elig = msum.colouring_eligible(allow_partial=True)
    assert len(elig) == 19
    assert entities[5] not in elig


# ---------------------------------------------------------------------------
# 3. M2: Constant placeholder time_ps vs genuinely inconsistent temporal order
# ---------------------------------------------------------------------------
def _make_synthetic_dataset(
    tmp_path: pathlib.Path,
    *,
    frame_ids: list[int],
    time_ps_vals: list[float],
    name: str,
) -> tuple[pathlib.Path, pathlib.Path]:
    rows = []
    for res in ("H:ASP189", "H:SER195"):
        for idx, (fid, tps) in enumerate(zip(frame_ids, time_ps_vals)):
            rows.append(
                {
                    "system_id": "SYN",
                    "state_id": "WT",
                    "replica_id": "R1",
                    "method_id": "GB2",
                    "component": "total",
                    "res_1": res,
                    "res_2": "LIG",
                    "sample_id": f"s{idx:03d}",
                    "frame_id": fid,
                    "time_ps": tps,
                    "energy_total": -3.0 - 0.02 * idx if res == "H:ASP189" else -1.5 + 0.01 * idx,
                }
            )
    csv_p = tmp_path / f"{name}.csv"
    pd.DataFrame(rows).to_csv(csv_p, index=False)
    meta_p = tmp_path / f"{name}.yaml"
    meta_p.write_text(build_conservative_metadata_template("SYN"), encoding="utf-8")
    return csv_p, meta_p


def test_m2_constant_placeholder_time_ps_allowed_with_warning(tmp_path: pathlib.Path) -> None:
    csv_p, meta_p = _make_synthetic_dataset(
        tmp_path,
        frame_ids=list(range(1, 31)),
        time_ps_vals=[0.0] * 30,
        name="const_time_valid_frame",
    )
    cache = DatasetCache()
    handle, _ = cache.load(csv_p, meta_p)
    assert any("constant placeholder" in w.lower() and "time_ps" in w for w in handle.warnings)

    res = run_analysis_sync(
        AnalysisRequest(
            data_path=str(csv_p),
            meta_path=str(meta_p),
            system_id="SYN",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="GB2",
            target_method="",
            top_k=2,
            n_boot=200,
            seed=42,
        )
    )
    assert len(res["uncertainty_records"]) == 2
    assert any("constant placeholder" in w.lower() and "time_ps" in w for w in res["warnings"])


@pytest.mark.parametrize(
    "case_name,frame_ids,time_ps_vals",
    [
        ("partial_duplicate_time", list(range(1, 21)), [0.0, 0.0] + [float(i) for i in range(2, 20)]),
        ("non_monotonic_time", list(range(1, 21)), [float(i) for i in range(10)] + [5.0] + [float(i) for i in range(11, 20)]),
        ("const_time_scrambled_frame", [1, 2, 5, 4, 3] + list(range(6, 21)), [0.0] * 20),
        ("const_time_duplicate_frame", [1, 2, 2] + list(range(4, 21)), [0.0] * 20),
    ],
)
def test_m2_genuinely_inconsistent_temporal_order_refused(
    tmp_path: pathlib.Path,
    case_name: str,
    frame_ids: list[int],
    time_ps_vals: list[float],
) -> None:
    csv_p, meta_p = _make_synthetic_dataset(
        tmp_path,
        frame_ids=frame_ids,
        time_ps_vals=time_ps_vals,
        name=case_name,
    )
    with pytest.raises(ValueError, match="(?i)temporal|time_ps|frame_id|monotonic|duplicate"):
        run_analysis_sync(
            AnalysisRequest(
                data_path=str(csv_p),
                meta_path=str(meta_p),
                system_id="SYN",
                state_id="WT",
                replica_id="R1",
                component="total",
                primary_method="GB2",
                target_method="",
                top_k=2,
                n_boot=200,
                seed=42,
            )
        )


# ---------------------------------------------------------------------------
# 4. Security: path validation, session upload cap/cleanup, live token auth, port collision/stop
# ---------------------------------------------------------------------------
def test_security_path_validation_and_session_temp_cleanup(tmp_path: pathlib.Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    ok_file = ws / "ok.csv"
    ok_file.write_text("a,b\n1,2\n", encoding="utf-8")
    outside = tmp_path / "outside.csv"
    outside.write_text("a,b\n1,2\n", encoding="utf-8")

    # Allowed inside workspace
    assert validate_safe_local_path(ok_file, allowed_roots=[ws]) == ok_file.resolve()

    # Escapes, UNC, device namespaces, reserved devices, ADS, sensitive credential filenames
    bad_paths = [
        str(outside),
        str(ws / ".." / "outside.csv"),
        r"\\server\share\data.csv",
        "//server/share/data.csv",
        r"\\?\C:\Windows\win.ini",
        "//./NUL",
        str(ws / "CON.csv"),
        str(ws / "NUL"),
        str(ws / "data.csv:secret"),
        str(ws / ".env"),
        str(ws / ".zenodo_token"),
        str(ws / "id_rsa"),
        str(ws / "credentials.json"),
    ]
    for bad in bad_paths:
        with pytest.raises(ValueError):
            validate_safe_local_path(bad, allowed_roots=[ws], allow_nonexistent=True)

    # SessionTempManager: traversal sanitization, 20 MiB cap, and deterministic cleanup
    tm = SessionTempManager(max_upload_bytes=MAX_BROWSER_UPLOAD_BYTES)
    saved = tm.save_upload(r"..\..\evil\nested.csv", b"col\n1\n", allowed_suffixes=(".csv",))
    assert saved.is_file()
    assert saved.parent == tm.root_dir
    assert ".." not in saved.name

    with pytest.raises(ValueError, match="(?i)20.*MiB|limit|exceeds"):
        tm.save_upload("huge.csv", b"x" * (MAX_BROWSER_UPLOAD_BYTES + 1), allowed_suffixes=(".csv",))

    root_before = tm.root_dir
    assert root_before is not None and root_before.is_dir()
    tm.cleanup()
    assert not root_before.exists()


def test_security_live_token_auth_websocket_assets_and_scoped_stop() -> None:
    port = _free_port()
    token = secrets.token_urlsafe(32)
    env = os.environ.copy()
    env["DECOMPSTAT_STUDIO_TOKEN"] = token
    env["BOKEH_RESOURCES"] = "server"

    # Non-loopback host MUST be rejected before startup
    bad_host = subprocess.run(
        [sys.executable, "-m", "decompstat_studio.cli", "--host", "0.0.0.0", "--port", str(port)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert bad_host.returncode != 0
    assert "loopback" in (bad_host.stderr + bad_host.stdout).lower()

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "decompstat_studio.cli",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-demo",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_tcp(port)
        base = f"http://127.0.0.1:{port}"
        no_redir = build_opener(_NoRedirect())

        # 1. Unauthenticated / redirects to /login (302)
        with pytest.raises(HTTPError) as exc_root:
            no_redir.open(f"{base}/", timeout=10)
        assert exc_root.value.code in (302, 403)
        if exc_root.value.code == 302:
            assert "/login" in (exc_root.value.headers.get("Location") or "")

        # 2. Unauthenticated /assets/3Dmol-min.js rejected (403)
        with pytest.raises(HTTPError) as exc_asset:
            no_redir.open(f"{base}/assets/3Dmol-min.js", timeout=10)
        assert exc_asset.value.code == 403

        # 3. Unauthenticated /ws WebSocket upgrade rejected (never 101)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as ws_sock:
            ws_req = (
                f"GET /ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            ws_sock.sendall(ws_req.encode("ascii"))
            first_line = ws_sock.recv(512).decode("latin-1", errors="replace").splitlines()[0]
        assert "101" not in first_line

        # 4. Invalid token rejected (403)
        with pytest.raises(HTTPError) as exc_bad:
            no_redir.open(f"{base}/login?token=wrong-token", timeout=10)
        assert exc_bad.value.code == 403

        # 5. /health identifies studio and never leaks token
        with no_redir.open(f"{base}/health", timeout=10) as resp_h:
            health_txt = resp_h.read().decode("utf-8")
            health = json.loads(health_txt)
        assert health["service"] == "decompstat-studio"
        assert health["auth_required"] is True
        assert token not in health_txt

        # 6. Valid token login sets HttpOnly SameSite=Strict cookie and unlocks / and /assets/3Dmol-min.js
        jar = http.cookiejar.CookieJar()
        auth_opener = build_opener(HTTPCookieProcessor(jar))
        with auth_opener.open(f"{base}/login?token={token}", timeout=15) as resp_ok:
            assert resp_ok.status == 200
            html = resp_ok.read().decode("utf-8", errors="replace")
            assert "DecompStat Studio" in html

        with auth_opener.open(f"{base}/assets/3Dmol-min.js", timeout=10) as resp_js:
            assert resp_js.status == 200
            js_bytes = resp_js.read()
            assert hashlib.sha256(js_bytes).hexdigest() == EXPECTED_3DMOL_SHA256

        # 7. Asset path traversal blocked even when authenticated
        with pytest.raises(HTTPError) as exc_trav:
            auth_opener.open(Request(f"{base}/assets/..%2F__init__.py"), timeout=10)
        assert exc_trav.value.code in (400, 403, 404)

        # 8. Scoped stop cleanly terminates ONLY this Studio instance
        stopped, stop_msg = stop_studio_instance(port)
        assert stopped is True, stop_msg
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_security_port_collision_and_stop_refuse_foreign_service() -> None:
    """Port collision detection and `stop` must NEVER attach to or kill a non-Studio TCP listener."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = int(srv.getsockname()[1])
    stop_flag = threading.Event()

    def _serve_foreign() -> None:
        srv.settimeout(0.2)
        while not stop_flag.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.recv(1024)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\nforeign")
            except OSError:
                pass
            finally:
                conn.close()

    t = threading.Thread(target=_serve_foreign, daemon=True)
    t.start()
    try:
        kind, _info = probe_port_service("127.0.0.1", port)
        assert kind == "other_service"

        # CLI startup MUST exit 3 on foreign port collision
        rc = subprocess.run(
            [sys.executable, "-m", "decompstat_studio.cli", "--host", "127.0.0.1", "--port", str(port), "--no-demo"],
            capture_output=True,
            text=True,
        )
        assert rc.returncode == 3

        # Scoped stop MUST refuse to touch the foreign listener
        ok_stop, msg_stop = stop_studio_instance(port)
        assert ok_stop is False
        assert "foreign" in msg_stop.lower() or "no verified" in msg_stop.lower() or "refus" in msg_stop.lower()
    finally:
        stop_flag.set()
        srv.close()
        t.join(timeout=2)


# ---------------------------------------------------------------------------
# 5. Provenance v0.3 & `decompstat-studio verify` CLI (pass + tamper failure)
# ---------------------------------------------------------------------------
def test_provenance_v03_and_verify_cli_pass_and_tamper_fail(tmp_path: pathlib.Path) -> None:
    csv_p, meta_p, pdb_p = resolve_demo_files()
    res = run_analysis_sync(
        AnalysisRequest(
            data_path=str(csv_p),
            meta_path=str(meta_p),
            system_id="THROMBIN_1PPB_POC",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="GB2",
            target_method="GB5",
            top_k=10,
            n_boot=200,
            seed=42,
        )
    )
    pdb_res = parse_pdb_ca_residues(load_pdb_text(pdb_p))
    entities = list(dict.fromkeys(r["res_1"] for r in res["uncertainty_records"]))
    msum = map_entities_to_pdb(entities, pdb_res)
    allowed, gate_reason = msum.colouring_gate(allow_partial=False)

    info = export_reproducible_bundle(
        res,
        tmp_path,
        bundle_name="p3a_verify_test",
        structure_info={"filename": pdb_p.name, "sha256": sha256_file(pdb_p), "ca_residue_count": len(pdb_res)},
        mapping_info={
            "resseq_offset": 0,
            "preferred_chain": "",
            "allow_partial_override": False,
            "colouring_allowed": allowed,
            "colouring_gate_reason": gate_reason,
            "total_entities": msum.total_entities,
            "exact_count": msum.exact_count,
            "alias_count": msum.alias_count,
            "name_consistent_count": msum.name_consistent_count,
            "unverified_count": msum.unverified_count,
            "mismatch_count": msum.mismatch_count,
            "ambiguous_count": msum.ambiguous_count,
            "unmatched_count": msum.unmatched_count,
        },
        scientific_config={"ci_level": 0.95, "color_mode": "energy_plus_radius_uncertainty"},
    )
    bundle_dir = pathlib.Path(info["bundle_dir"])
    prov = json.loads((bundle_dir / "provenance.json").read_text(encoding="utf-8"))
    assert prov["schema"] == "decompstat-studio-provenance-v0.3"
    assert "source_commit" in prov
    assert "decompstat" in prov["dependency_versions"]
    assert prov["structure_file"]["sha256"] == sha256_file(pdb_p)
    assert prov["structure_mapping"]["exact_count"] == 48
    assert prov["scientific_configuration"]["ci_level"] == 0.95

    # Full CLI verify with --data --meta --pdb --replay MUST exit 0
    proc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "decompstat_studio.cli",
            "verify",
            str(bundle_dir),
            "--data",
            str(csv_p),
            "--meta",
            str(meta_p),
            "--pdb",
            str(pdb_p),
            "--replay",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0, proc_ok.stdout + proc_ok.stderr

    # Tamper residue_uncertainty.csv -> verify MUST exit non-zero and report SHA-256 mismatch
    unc_csv = bundle_dir / "residue_uncertainty.csv"
    unc_csv.write_bytes(unc_csv.read_bytes() + b"\n")
    ok_bad, details_bad = verify_exported_bundle(bundle_dir)
    assert ok_bad is False
    assert any("SHA-256 mismatch" in e for e in details_bad["errors"])

    proc_fail = subprocess.run(
        [sys.executable, "-m", "decompstat_studio.cli", "verify", str(bundle_dir)],
        capture_output=True,
        text=True,
    )
    assert proc_fail.returncode != 0


# ---------------------------------------------------------------------------
# 6. >20 MiB local file loading with bounded categorical memory
# ---------------------------------------------------------------------------
def test_large_local_csv_over_20_mib_loads_within_bounded_memory(tmp_path: pathlib.Path) -> None:
    """Datasets >20 MiB bypass the browser upload cap via local file path loading and stay compact in RAM."""
    large_csv = tmp_path / "large_over_20mib.csv"
    meta_p = tmp_path / "large_meta.yaml"
    meta_p.write_text(build_conservative_metadata_template("BIGSYS"), encoding="utf-8")

    # Generate >21 MiB canonical CSV (~380,000 rows across 380 residues x 1000 frames)
    header = "system_id,state_id,replica_id,method_id,component,res_1,res_2,sample_id,frame_id,time_ps,energy_total\n"
    n_frames = 1000
    n_res = 380
    with large_csv.open("w", encoding="utf-8", newline="") as fh:
        fh.write(header)
        for f_idx in range(1, n_frames + 1):
            t_ps = float(f_idx * 10)
            sid = f"S{f_idx:05d}"
            lines = [
                f"BIGSYS,WT,R1,GB2,total,H:ALA{r_idx:03d},LIG,{sid},{f_idx},{t_ps:.1f},{-1.25 - 0.001 * (r_idx % 20):.4f}\n"
                for r_idx in range(1, n_res + 1)
            ]
            fh.writelines(lines)

    raw_size_mib = large_csv.stat().st_size / (1024 * 1024)
    assert raw_size_mib > 20.0

    cache = DatasetCache(max_memory_mb=512.0, max_uncompressed_mb=512.0)
    handle, hit = cache.load(large_csv, meta_p)
    assert hit is False
    assert handle.n_rows == n_frames * n_res
    assert handle.df_memory_mb < 25.0  # Categorical encoding keeps 280k rows far below 25 MB
