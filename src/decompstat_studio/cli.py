"""Loopback-only, token-authenticated CLI entry point for DecompStat Studio (serve, verify, stop)."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import secrets
import socket
import sys
import threading
import time
import webbrowser

import panel as pn

from decompstat_studio import __version__
from decompstat_studio.core.exporters import verify_exported_bundle
from decompstat_studio.core.native_import import (
    NativeImportError,
    NativeSourceSpec,
    assemble_native_comparison,
    inspect_native_decomposition,
)
from decompstat_studio.core.resources import default_exports_dir, package_assets_dir
from decompstat_studio.core.security import (
    LOOPBACK_HOSTS,
    build_protected_handlers,
    build_token_auth_provider,
    generate_launch_token,
    instance_record_path,
    probe_port_service,
    register_instance,
    stop_studio_instance,
)

DEFAULT_PORT = 5071


def _open_browser_when_ready(host: str, port: int, url: str) -> None:
    """Wait until the loopback server accepts connections, then open the authenticated launch URL."""
    for _ in range(120):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, int(port))) == 0:
                webbrowser.open(url)
                return
        time.sleep(0.25)


def _cmd_verify(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="decompstat-studio verify",
        description="Verify checksums, input hashes, and optional numerical replay of an exported provenance bundle.",
    )
    parser.add_argument("bundle_dir", help="Path to exported bundle directory containing provenance.json.")
    parser.add_argument("--data", default=None, help="Optional path to original input CSV/CSV.GZ to verify SHA-256 and replay.")
    parser.add_argument("--meta", default=None, help="Optional path to original metadata YAML/JSON to verify SHA-256 and replay.")
    parser.add_argument("--pdb", default=None, help="Optional path to original PDB structure file to verify SHA-256.")
    parser.add_argument("--replay", action="store_true", help="Re-run decompstat==1.0.1 CLI and replay_uncertainty.py to verify numerical parity.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON output.")
    args = parser.parse_args(argv)

    ok, report = verify_exported_bundle(
        args.bundle_dir,
        data_path=args.data,
        meta_path=args.meta,
        pdb_path=args.pdb,
        replay=args.replay,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if ok else "FAIL"
        print(f"DecompStat Studio Bundle Verification: {status}")
        print(f"  Bundle: {report['bundle_dir']}")
        print(f"  Output files verified: {report['output_files_matched']} / {report['output_files_checked']}")
        if report["input_files_checked"]:
            print(f"  Input files verified:  {report['input_files_checked']}")
        if report.get("bundled_inputs_used"):
            print("  Bundled inputs:        used (converted CSV/metadata retained inside the bundle)")
        if report["replay_executed"]:
            for fname, diff in report["replay_max_abs_diff"].items():
                print(f"  Replay parity ({fname}): max_abs_diff = {diff:.3e}")
        for err in report.get("errors", []):
            print(f"  ERROR: {err}", file=sys.stderr)
    return 0 if ok else 1


def _cmd_stop(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="decompstat-studio stop",
        description="Safely stop only this user's DecompStat Studio instance on the target port.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port of the Studio instance to stop (default: {DEFAULT_PORT}).",
    )
    args = parser.parse_args(argv)
    if args.host not in LOOPBACK_HOSTS:
        print(f"ERROR: Refusing non-loopback host '{args.host}'.", file=sys.stderr)
        return 2
    ok, msg = stop_studio_instance(args.port, host=args.host)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def _broadcast_arg(name: str, values: list[str] | None, count: int) -> list[str]:
    vals = [str(v) for v in (values or [])]
    if len(vals) == count:
        return vals
    if len(vals) == 1:
        return vals * count
    if not vals:
        raise NativeImportError(
            "MISSING_REQUIRED_METADATA",
            f"Missing required argument --{name}.",
            remediation=f"Supply --{name} once (shared across inputs) or once per --input.",
        )
    raise NativeImportError(
        "INVALID_METADATA_IDENTIFIER",
        f"--{name} was supplied {len(vals)} time(s) for {count} --input file(s).",
        remediation=f"Supply --{name} either once (broadcast) or exactly {count} time(s).",
    )


def _cmd_import_native(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="decompstat-studio import-native",
        description=(
            "Inspect, validate, and convert one or more native AMBER MMPBSA.py or gmx_MMPBSA per-frame "
            "per-residue DELTAS TDC CSV files into a canonical DecompStat Schema v0.1 CSV + YAML metadata pair."
        ),
    )
    parser.add_argument(
        "--input",
        action="append",
        required=True,
        help="Path to native per-frame -deo CSV (repeat to assemble a multi-protocol comparison dataset).",
    )
    parser.add_argument("--system-id", action="append", default=None, help="User-confirmed system_id (required unless --inspect-only; repeatable).")
    parser.add_argument("--state-id", action="append", default=None, help="User-confirmed state_id (required unless --inspect-only; repeatable).")
    parser.add_argument("--method-id", action="append", default=None, help="User-confirmed method_id (required unless --inspect-only; repeatable per input).")
    parser.add_argument("--replica-id", action="append", default=None, help="User-confirmed replica_id (required unless --inspect-only; repeatable).")
    parser.add_argument("--out-dir", default=None, help="Output directory for canonical CSV and YAML metadata (default: user exports dir).")
    parser.add_argument("--output-stem", default="", help="Optional single-segment filename stem for output files.")
    parser.add_argument(
        "--snapshots-shared-across-methods",
        action="store_true",
        help="Explicitly confirm that integer Frame # values represent identical snapshots across assembled methods (default: false).",
    )
    parser.add_argument("--overwrite", action="store_true", help="Allow overwriting existing canonical output files.")
    parser.add_argument("--inspect-only", action="store_true", help="Inspect and validate native input(s) without writing canonical files.")
    parser.add_argument("--workspace", action="append", default=None, help="Optional allowlisted directory for local file reads/writes (repeatable).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON output.")
    args = parser.parse_args(argv)

    allowed_roots = [pathlib.Path(p).expanduser().resolve() for p in args.workspace] if args.workspace else None

    try:
        if args.inspect_only:
            reports = [inspect_native_decomposition(p, allowed_roots=allowed_roots).to_summary_dict() for p in args.input]
            all_ok = all(r["supported"] for r in reports)
            if args.as_json:
                print(json.dumps({"ok": all_ok, "sources": reports}, indent=2))
            else:
                for r in reports:
                    tag = "SUPPORTED" if r["supported"] else f"REFUSED [{r['error_code']}]"
                    print(f"{r['source_basename']}: {tag}")
                    print(f"  Producer / Shape: {r['producer']} | {r['format_shape']}")
                    if r.get("blocks_found"):
                        unused = ", ".join(r.get("blocks_unused") or []) or "none"
                        print(
                            f"  Blocks found: {', '.join(r['blocks_found'])} | Block used: {r.get('block_used') or 'none'} "
                            f"| Blocks not imported: {unused}"
                        )
                    if r["supported"]:
                        print(f"  Frames: {r['n_frames']} ({r['frame_min']}..{r['frame_max']}) | Entities: {r['n_entities']} | Rows: {r['n_rows']}")
                        print(f"  Frame semantics: {r['frame_semantics']} | Max |TOTAL-sum|: {r['max_component_sum_diff']:.3e}")
                        print(f"  Precision: {r['precision_note']}")
                    else:
                        print(f"  Reason: {r['error_message']}", file=sys.stderr)
                        if r["remediation"]:
                            print(f"  Remediation: {r['remediation']}", file=sys.stderr)
            return 0 if all_ok else 1

        n_in = len(args.input)
        systems = _broadcast_arg("system-id", args.system_id, n_in)
        states = _broadcast_arg("state-id", args.state_id, n_in)
        methods = _broadcast_arg("method-id", args.method_id, n_in)
        replicas = _broadcast_arg("replica-id", args.replica_id, n_in)
        specs = [
            NativeSourceSpec(path=p, system_id=s, state_id=st, method_id=m, replica_id=r)
            for p, s, st, m, r in zip(args.input, systems, states, methods, replicas)
        ]
        out_dir = pathlib.Path(args.out_dir) if args.out_dir else default_exports_dir()
        res = assemble_native_comparison(
            specs,
            out_dir,
            snapshots_shared_across_methods=bool(args.snapshots_shared_across_methods),
            output_stem=args.output_stem,
            overwrite=bool(args.overwrite),
            allowed_roots=allowed_roots,
        )
        if args.as_json:
            print(json.dumps({"ok": True, **res.to_dict()}, indent=2))
        else:
            print("Native Decomposition Import: PASS")
            print(f"  Canonical CSV:      {res.canonical_csv_path}")
            print(f"  Canonical Metadata: {res.metadata_path}")
            print(f"  CSV SHA-256:        {res.canonical_csv_sha256}")
            print(f"  Rows / Frames / Entities: {res.n_rows} / {res.n_frames} / {res.n_entities}")
            print(f"  snapshots_shared_across_methods: {res.snapshots_shared_across_methods}")
            for w in res.warnings:
                print(f"  WARNING: {w}")
        return 0
    except (NativeImportError, ValueError, FileNotFoundError) as exc:
        if args.as_json:
            payload = {
                "ok": False,
                "error_code": getattr(exc, "code", type(exc).__name__),
                "error_message": getattr(exc, "message", str(exc)),
                "remediation": getattr(exc, "remediation", ""),
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "verify":
        return _cmd_verify(raw_argv[1:])
    if raw_argv and raw_argv[0] == "stop":
        return _cmd_stop(raw_argv[1:])
    if raw_argv and raw_argv[0] == "import-native":
        return _cmd_import_native(raw_argv[1:])

    parser = argparse.ArgumentParser(
        prog="decompstat-studio",
        description=(
            "Interactive local scientific GUI for DecompStat statistical auditing (decompstat==1.0.1). "
            "Subcommands: 'import-native', 'verify <bundle_dir>', and 'stop --port <port>'."
        ),
    )
    parser.add_argument("--version", action="version", version=f"decompstat-studio {__version__}")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Local TCP port (default: {DEFAULT_PORT}; browser-safe loopback port).",
    )
    parser.add_argument("--cache-mb", type=float, default=512.0, help="LRU dataset cache budget in MiB (default: 512).")
    parser.add_argument("--workspace", action="append", default=None, help="Optional allowlisted directory for local file reads/exports (repeatable).")
    parser.add_argument("--show", action="store_true", help="Open the local browser automatically with the per-launch token.")
    parser.add_argument("--no-demo", action="store_true", help="Do not auto-load the bundled Thrombin 1PPB demo.")
    args = parser.parse_args(raw_argv)

    if args.host not in LOOPBACK_HOSTS:
        print(
            f"ERROR: Refusing non-loopback host '{args.host}'. DecompStat Studio binds strictly to loopback (127.0.0.1/localhost).",
            file=sys.stderr,
        )
        return 2

    # Safe port collision detection (Checklist #10)
    port_state, health = probe_port_service(args.host, args.port)
    if port_state == "other_service":
        print(
            f"ERROR: Port {args.port} on {args.host} is already occupied by a non-Studio service. "
            f"Refusing to attach or overwrite. Choose another port, e.g.: decompstat-studio --port {args.port + 1}",
            file=sys.stderr,
        )
        return 3
    if port_state == "studio":
        rec_p = instance_record_path(args.port)
        launch_url = f"http://{args.host}:{args.port}/"
        if rec_p.is_file():
            try:
                rec = json.loads(rec_p.read_text(encoding="utf-8"))
                if rec.get("instance_id") == (health or {}).get("instance_id") and rec.get("launch_url"):
                    launch_url = str(rec["launch_url"])
            except Exception:
                pass
        print(f"DecompStat Studio is already running on {args.host}:{args.port} (PID {(health or {}).get('pid')}).")
        print(f"Authenticated URL: {launch_url}")
        if args.show:
            webbrowser.open(launch_url)
        return 0

    # Strictly serve all Bokeh/Panel/Tabulator/3Dmol assets from localhost — ZERO external CDN
    os.environ["BOKEH_RESOURCES"] = "server"
    assets_dir = package_assets_dir()
    allowed_roots = [pathlib.Path(w).expanduser().resolve() for w in args.workspace] if args.workspace else None

    # Per-launch high-entropy access token & cookie secret (Checklist #2)
    env_token = os.environ.get("DECOMPSTAT_STUDIO_TOKEN", "").strip()
    token = env_token if len(env_token) >= 24 else generate_launch_token()
    cookie_secret = generate_launch_token()
    instance_id = secrets.token_hex(6)
    pid = os.getpid()

    register_instance(host=args.host, port=args.port, instance_id=instance_id, pid=pid, token=token)
    auth_provider = build_token_auth_provider(token)
    extra_patterns = build_protected_handlers(
        expected_token=token,
        assets_dir=assets_dir,
        instance_id=instance_id,
        pid=pid,
    )

    from decompstat_studio.ui.studio_app import create_studio_app

    launch_url = f"http://{args.host}:{args.port}/login?token={token}"
    print(
        f"Starting DecompStat Studio v{__version__} (instance {instance_id}, PID {pid}, "
        f"100% offline local assets, cache cap {args.cache_mb:.0f} MiB)"
    )
    print(f"Authenticated local URL (token required): {launch_url}", flush=True)

    if args.show:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(args.host, args.port, launch_url),
            daemon=True,
        ).start()

    pn.serve(
        {
            "/": lambda: create_studio_app(
                cache_mb=args.cache_mb,
                auto_load_demo=not args.no_demo,
                allowed_roots=allowed_roots,
            )
        },
        address=args.host,
        port=args.port,
        show=False,
        auth_provider=auth_provider,
        cookie_secret=cookie_secret,
        extra_patterns=extra_patterns,
        allow_websocket_origin=[f"{args.host}:{args.port}", f"localhost:{args.port}"],
        title=f"DecompStat Studio v{__version__}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
