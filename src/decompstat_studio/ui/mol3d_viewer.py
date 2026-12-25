"""Offline locally-bundled 3Dmol.js Panel JSComponent implementing Guardrail #1 (CA click proxies + predicate icode)."""
from __future__ import annotations

import param
from panel.custom import JSComponent


class Mol3DViewer(JSComponent):
    """Offline 3Dmol.js component with simultaneous energy+uncertainty channels and real mouse-click picking."""

    pdb_text = param.String(default="", doc="Local PDB file text (zero remote fetches).")
    residue_data = param.Dict(
        default={},
        doc="Mapping canonical PDB key ('H:60A') -> {chain, resseq, icode, resname, entity_id, mean_energy, delta_energy, ci_width, top_k_prob, n_eff, color_hex, delta_hex, uncertainty_hex, radius}.",
    )
    color_mode = param.Selector(
        default="energy_plus_radius_uncertainty",
        objects=[
            "energy_plus_radius_uncertainty",
            "energy_only",
            "uncertainty_ci_width",
            "top_k_probability",
            "paired_delta_energy",
        ],
    )
    selected_key = param.String(default="", doc="Bidirectionally synced PDB key 'CHAIN:RESSEQ[ICODE]'.")
    selection_source = param.String(default="", doc="Origin of latest selection: 'table' or 'viewer'.")
    scale_info = param.Dict(
        default={},
        doc="Numeric scale bounds for legends: {energy_vmax, delta_vmax, ci_max, energy_unit, range_mode}.",
    )
    render_status = param.String(default="init", doc="Browser lifecycle state ('ready' once rendered).")
    init_error = param.String(
        default="",
        doc="User-visible 3D viewer initialisation error (Phase 2E, audit R3); empty when the viewer is ready.",
    )
    unresolved_keys = param.List(
        default=[],
        doc=(
            "Mapped keys that do not resolve to any 3Dmol atom (audit F-16/P0-2). "
            "The Python side displays a warning whenever this list is non-empty."
        ),
    )

    _esm = """
    function ensureLocal3Dmol() {
      if (window.$3Dmol) return Promise.resolve(window.$3Dmol);
      if (window.__decompstat_studio_3dmol_promise) return window.__decompstat_studio_3dmol_promise;
      window.__decompstat_studio_3dmol_promise = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = "/assets/3Dmol-min.js";
        s.onload = () => resolve(window.$3Dmol);
        s.onerror = (e) => reject(e);
        document.head.appendChild(s);
      });
      return window.__decompstat_studio_3dmol_promise;
    }

    export function render({ model }) {
      const root = document.createElement("div");
      root.style.position = "relative";
      root.style.width = "100%";
      root.style.height = "540px";
      root.style.border = "1px solid #cbd5e1";
      root.style.borderRadius = "8px";
      root.style.overflow = "hidden";
      root.style.background = "#ffffff";

      const stage = document.createElement("div");
      stage.className = "decompstat-mol3d-stage";
      stage.style.width = "100%";
      stage.style.height = "100%";
      stage.style.position = "relative";
      root.appendChild(stage);

      const tooltip = document.createElement("div");
      tooltip.style.position = "absolute";
      tooltip.style.top = "10px";
      tooltip.style.left = "10px";
      tooltip.style.right = "110px";
      tooltip.style.zIndex = "20";
      tooltip.style.padding = "6px 10px";
      tooltip.style.borderRadius = "6px";
      tooltip.style.background = "rgba(15, 23, 42, 0.88)";
      tooltip.style.color = "#f8fafc";
      tooltip.style.fontFamily = "system-ui, -apple-system, sans-serif";
      tooltip.style.fontSize = "12px";
      tooltip.style.pointerEvents = "none";
      tooltip.textContent = "Click any mapped residue; hover to inspect mapped or unmapped residues (100% offline 3Dmol.js)";
      root.appendChild(tooltip);

      const resetBtn = document.createElement("button");
      resetBtn.textContent = "Reset View";
      resetBtn.style.position = "absolute";
      resetBtn.style.top = "10px";
      resetBtn.style.right = "10px";
      resetBtn.style.zIndex = "25";
      resetBtn.style.padding = "5px 10px";
      resetBtn.style.borderRadius = "6px";
      resetBtn.style.border = "1px solid #94a3b8";
      resetBtn.style.background = "#ffffff";
      resetBtn.style.color = "#0f172a";
      resetBtn.style.fontSize = "12px";
      resetBtn.style.cursor = "pointer";
      root.appendChild(resetBtn);

      const legend = document.createElement("div");
      legend.className = "decompstat-mol3d-legend";
      legend.style.position = "absolute";
      legend.style.bottom = "10px";
      legend.style.left = "10px";
      legend.style.zIndex = "20";
      legend.style.padding = "6px 10px";
      legend.style.borderRadius = "6px";
      legend.style.background = "rgba(255, 255, 255, 0.93)";
      legend.style.border = "1px solid #cbd5e1";
      legend.style.fontFamily = "system-ui, -apple-system, sans-serif";
      legend.style.fontSize = "11px";
      legend.style.color = "#0f172a";
      root.appendChild(legend);

      // Phase 2E (audit R3): visible, informative initialization error (WebGL / 3Dmol.js failures).
      const initErrorBox = document.createElement("div");
      initErrorBox.className = "decompstat-mol3d-init-error";
      initErrorBox.setAttribute("role", "alert");
      initErrorBox.style.display = "none";
      initErrorBox.style.position = "absolute";
      initErrorBox.style.top = "12%";
      initErrorBox.style.left = "8%";
      initErrorBox.style.right = "8%";
      initErrorBox.style.zIndex = "40";
      initErrorBox.style.padding = "14px 16px";
      initErrorBox.style.borderRadius = "8px";
      initErrorBox.style.border = "1px solid #fca5a5";
      initErrorBox.style.background = "#fef2f2";
      initErrorBox.style.color = "#7f1d1d";
      initErrorBox.style.fontFamily = "system-ui, -apple-system, sans-serif";
      initErrorBox.style.fontSize = "13px";
      initErrorBox.style.lineHeight = "1.45";
      initErrorBox.style.whiteSpace = "pre-wrap";
      root.appendChild(initErrorBox);

      function reportInitError(stage, detail) {
        const message =
          "3D molecular viewer failed to initialize (" + stage + "): " + String(detail || "unknown error") +
          ".\\nThis usually means WebGL is unavailable or disabled in this browser (hardware acceleration off, " +
          "blocked GPU, or a restricted remote/headless session), or the locally bundled 3Dmol.js failed to load. " +
          "Tables, plots and exports remain fully usable; enable WebGL/hardware acceleration or use a " +
          "WebGL-capable browser to restore the 3D view.";
        initErrorBox.textContent = message;
        initErrorBox.style.display = "block";
        model.init_error = message;
        model.render_status = "error";
        window.__decompstat_mol3d_error = { stage: stage, message: message };
      }

      let viewer = null;
      let clickableSignature = null;

      function updateLegend(mode) {
        const s = model.scale_info || {};
        const unit = s.energy_unit || "kcal/mol";
        const eMax = Number(s.energy_vmax || 5.5);
        const dMax = Number(s.delta_vmax || 1.0);
        const ciMax = Number(s.ci_max || 2.5);
        const rangeTag = s.range_mode === "manual" ? "manual cap" : "mapped range";
        const noDataSwatch =
          "<span style='display:inline-flex;align-items:center;gap:4px;margin-left:8px'>" +
          "<span style='display:inline-block;width:14px;height:4px;background:#94a3b8;opacity:0.48;border:1px dashed #64748b'></span>" +
          "<span>No data / unmapped / excluded</span></span>";
        function thicknessKey(label, cap) {
          return (
            "<div style='margin-top:4px;display:flex;align-items:center;gap:8px;flex-wrap:wrap'>" +
            "<b>" + label + ":</b>" +
            "<span style='display:inline-flex;align-items:center;gap:3px'><span style='display:inline-block;width:16px;height:2px;background:#334155'></span>0.0</span>" +
            "<span style='display:inline-flex;align-items:center;gap:3px'><span style='display:inline-block;width:16px;height:5px;background:#334155'></span>" + (cap / 2).toFixed(2) + "</span>" +
            "<span style='display:inline-flex;align-items:center;gap:3px'><span style='display:inline-block;width:16px;height:8px;background:#334155'></span>" + cap.toFixed(2) + " " + unit + "</span>" +
            noDataSwatch + "</div>"
          );
        }
        const thicknessKeyHtml = thicknessKey("95% CI Thickness", ciMax);

        if (mode === "energy_plus_radius_uncertainty") {
          legend.innerHTML =
            "<div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>" +
            "<b>Mean ΔE (" + rangeTag + "):</b> " +
            "<span>−" + eMax.toFixed(2) + "</span>" +
            "<span style='display:inline-block;width:120px;height:10px;border:1px solid #94a3b8;background:linear-gradient(to right,#0072b2 0%,#f5f5f5 50%,#d55e00 100%)'></span>" +
            "<span>+" + eMax.toFixed(2) + " " + unit + "</span>" +
            "<span style='color:#475569'>(0 = #f5f5f5 opaque + CA bead)</span></div>" +
            thicknessKeyHtml;
        } else if (mode === "energy_only") {
          legend.innerHTML =
            "<div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>" +
            "<b>Mean ΔE (" + rangeTag + "):</b> " +
            "<span>−" + eMax.toFixed(2) + "</span>" +
            "<span style='display:inline-block;width:120px;height:10px;border:1px solid #94a3b8;background:linear-gradient(to right,#0072b2 0%,#f5f5f5 50%,#d55e00 100%)'></span>" +
            "<span>+" + eMax.toFixed(2) + " " + unit + "</span>" + noDataSwatch + "</div>";
        } else if (mode === "uncertainty_ci_width") {
          legend.innerHTML =
            "<div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>" +
            "<b>95% CI Width:</b> " +
            "<span>0.00</span>" +
            "<span style='display:inline-block;width:120px;height:10px;border:1px solid #94a3b8;background:linear-gradient(to right,#31688e 0%,#97a859 50%,#fde725 100%)'></span>" +
            "<span>" + ciMax.toFixed(2) + " " + unit + "</span></div>" +
            thicknessKeyHtml;
        } else if (mode === "top_k_probability") {
          legend.innerHTML =
            "<div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>" +
            "<b>Top-k Stability Prob:</b> " +
            "<span>0.00</span>" +
            "<span style='display:inline-block;width:120px;height:10px;border:1px solid #94a3b8;background:linear-gradient(to right,#e2e8f0 0%,#16a34a 100%)'></span>" +
            "<span>1.00</span>" + noDataSwatch + "</div>";
        } else {
          const pCiMax = Number(s.paired_ci_max || ciMax);
          const pairedOk = s.paired_available !== false;
          legend.innerHTML =
            "<div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>" +
            "<b>Protocol difference in residue energy (Target − Ref, " + rangeTag + "):</b> " +
            "<span>−" + dMax.toFixed(2) + "</span>" +
            "<span style='display:inline-block;width:120px;height:10px;border:1px solid #94a3b8;background:linear-gradient(to right,#0072b2 0%,#f5f5f5 50%,#d55e00 100%)'></span>" +
            "<span>+" + dMax.toFixed(2) + " " + unit + "</span></div>" +
            (pairedOk
              ? thicknessKey("Paired 95% CI Thickness (Target − Ref)", pCiMax)
              : "<div style='margin-top:4px'><b>Paired comparison unavailable:</b> no paired results for this run; residues stay in the no-data style.</div>" + noDataSwatch);
        }
      }

      function normChain(c) {
        // Python keys a blank chain as "_"; 3Dmol.js stores it as " " (audit F-16/P0-2).
        return (c === " " || c === "" || c === null || c === undefined) ? "_" : c;
      }

      function atomKey(atom) {
        const ic = (atom.icode || "").trim();
        return `${normChain(atom.chain)}:${atom.resi}${ic}`;
      }

      function parseKey(key) {
        if (!key || !key.includes(":")) return null;
        const [chain, rest] = key.split(":", 2);
        const m = /^(-?\\d+)([A-Za-z]?)$/.exec(rest.trim());
        if (!m) return null;
        return { chain, resi: parseInt(m[1], 10), icode: m[2] || "" };
      }

      function exactSel(chain, resseq, icode, extra = {}) {
        const ic = (icode || "").trim();
        const ch = normChain(chain);
        return Object.assign(
          {
            resi: resseq,
            predicate: (atom) => (normChain(atom.chain) === ch && ((atom.icode || "").trim() === ic)),
          },
          extra
        );
      }

      function topKColor(prob) {
        const p = Math.max(0, Math.min(1, Number(prob) || 0));
        const r = Math.round(226 + (22 - 226) * p);
        const g = Math.round(232 + (163 - 232) * p);
        const b = Math.round(240 + (74 - 240) * p);
        return `rgb(${r},${g},${b})`;
      }

      function describeResidue(info, key, mode) {
        const label = info.entity_label || info.entity_id || key;
        const warn = info.warning ? ` | backend warning: ${info.warning}` : "";
        const topkTxt =
          info.top_k_prob === null || info.top_k_prob === undefined
            ? "n/a"
            : Number(info.top_k_prob).toFixed(2);
        if (mode === "paired_delta_energy") {
          const pairedTxt = info.paired_available
            ? `Protocol difference (Target−Ref)=${Number(info.paired_delta_energy).toFixed(3)} | ` +
              `Paired 95% CI W=${Number(info.paired_ci_width).toFixed(3)}`
            : "Paired result: not available (residue not compared; no-data style)";
          return (
            `${label} (${key}) | ${pairedTxt} | Top-k P=${topkTxt} | ` +
            `N_eff=${Number(info.n_eff).toFixed(1)}${warn}`
          );
        }
        return (
          `${label} (${key}) | Energy=${Number(info.mean_energy).toFixed(3)} | ` +
          `95% CI W=${Number(info.ci_width).toFixed(3)} | Top-k P=${topkTxt} | ` +
          `N_eff=${Number(info.n_eff).toFixed(1)}${warn}`
        );
      }

      function applyStyles() {
        if (!viewer) return;
        const rdata = model.residue_data || {};
        const mode = model.color_mode || "energy_plus_radius_uncertainty";
        const selKey = model.selected_key || "";
        updateLegend(mode);

        // Distinct "no data / unmapped / excluded" style (Checklist #6): translucent thin slate ribbon
        // with NO visible CA anchor bead, clearly separated from opaque mapped neutral (#f5f5f5 + CA bead).
        viewer.setStyle({}, { cartoon: { color: "#94a3b8", thickness: 0.22, opacity: 0.48 } });
        viewer.addStyle({ atom: "CA" }, { sphere: { radius: 0.50, color: "#94a3b8", opacity: 0.01 } });
        viewer.removeAllLabels();

        for (const [key, info] of Object.entries(rdata)) {
          const sel = exactSel(info.chain, info.resseq, info.icode);
          const caSel = exactSel(info.chain, info.resseq, info.icode, { atom: "CA" });
          // PRA-02: missing paired / top-k values stay missing -> leave the base "no data" style.
          if (mode === "paired_delta_energy" && !info.paired_available) continue;
          if (mode === "top_k_probability" && (info.top_k_prob === null || info.top_k_prob === undefined)) continue;
          let color = info.color_hex || "#f5f5f5";
          let thickness = 0.48;
          if (mode === "energy_plus_radius_uncertainty") {
            color = info.color_hex || "#f5f5f5";
            thickness = Number(info.radius) || 0.48;
          } else if (mode === "energy_only") {
            color = info.color_hex || "#f5f5f5";
            thickness = 0.48;
          } else if (mode === "uncertainty_ci_width") {
            color = info.uncertainty_hex || "#31688e";
            thickness = Number(info.radius) || 0.48;
          } else if (mode === "top_k_probability") {
            color = topKColor(info.top_k_prob);
            thickness = 0.42 + 0.58 * (Number(info.top_k_prob) || 0);
          } else if (mode === "paired_delta_energy") {
            color = info.delta_hex || "#f5f5f5";
            thickness = Number(info.paired_radius) || 0.48;
          }

          viewer.setStyle(sel, { cartoon: { color, thickness, opacity: 0.98 } });
          // Guardrail #1: Crisp opaque clickable CA marker bead guarantees direct WebGL mouse raycasting hits exact residue
          viewer.addStyle(caSel, { sphere: { radius: 0.75, color, opacity: 0.96 } });
        }

        // Audit F-16 / P0-2: report every mapped key that resolves to zero 3Dmol atoms so the
        // Python side can warn instead of silently colouring nothing.
        const unresolved = [];
        for (const [key, info] of Object.entries(rdata)) {
          const sel = exactSel(info.chain, info.resseq, info.icode);
          if (viewer.selectedAtoms(sel).length === 0) unresolved.push(key);
        }
        if (JSON.stringify(unresolved) !== JSON.stringify(model.unresolved_keys || [])) {
          model.unresolved_keys = unresolved;
        }

        if (selKey) {
          const parsed = parseKey(selKey);
          if (parsed) {
            const targetSel = exactSel(parsed.chain, parsed.resi, parsed.icode);
            const info = rdata[selKey];
            viewer.setStyle(targetSel, {
              cartoon: { color: "#facc15", thickness: 1.05 },
              stick: { radius: 0.28, color: "#facc15" },
              sphere: { radius: 0.45, color: "#eab308" },
            });
            let labelTxt = selKey;
            if (info) {
              if (mode === "paired_delta_energy") {
                labelTxt = info.paired_available
                  ? `${info.entity_label || info.entity_id} | Protocol difference=${Number(info.paired_delta_energy).toFixed(2)} (paired CI W=${Number(info.paired_ci_width).toFixed(2)})`
                  : `${info.entity_label || info.entity_id} | paired result: not available`;
              } else {
                labelTxt = `${info.entity_label || info.entity_id} | Energy=${Number(info.mean_energy).toFixed(2)} (CI W=${Number(info.ci_width).toFixed(2)})`;
              }
            }
            viewer.addLabel(labelTxt, {
              position: targetSel,
              backgroundColor: "rgba(15, 23, 42, 0.92)",
              fontColor: "#fde047",
              fontSize: 12,
              borderThickness: 1,
              borderColor: "#facc15",
            });
            tooltip.textContent = info
              ? `Selected: ${describeResidue(info, selKey, mode)}`
              : `Selected: ${selKey} (unmapped in analysis table)`;
            viewer.zoomTo(targetSel, 320);
          }
        } else {
          tooltip.textContent = "Click any mapped residue; hover to inspect mapped or unmapped residues (100% offline 3Dmol.js)";
        }
        refreshClickable();
        viewer.render();
      }

      function refreshClickable() {
        if (!viewer) return;
        const rdata = model.residue_data || {};
        const signature = Object.keys(rdata).sort().join("|");
        if (signature === clickableSignature) return;
        clickableSignature = signature;

        // Only mapped analysis residues are clickable. Unmapped CA proxies must not
        // intercept a raycast and silently select a different structural identity.
        viewer.setClickable({}, false, () => {});
        viewer.setClickable({ predicate: (atom) => Boolean(rdata[atomKey(atom)]) }, true, (atom) => {
          if (!atom) return;
          const key = atomKey(atom);
          model.selection_source = "viewer";
          model.selected_key = key;
          applyStyles();
        });
      }

      function bindInteractions() {
        if (!viewer) return;
        viewer.setHoverable({}, true, (atom) => {
          if (!atom) return;
          const key = atomKey(atom);
          const rdata = model.residue_data || {};
          const info = rdata[key];
          if (info) {
            tooltip.textContent = describeResidue(info, key, model.color_mode || "energy_plus_radius_uncertainty");
          } else {
            tooltip.textContent = `${atom.chain}:${atom.resn}${atom.resi}${(atom.icode || "").trim()} (${key}) — unmapped residue`;
          }
        }, () => {});
      }

      resetBtn.addEventListener("click", () => {
        if (viewer) {
          viewer.zoomTo();
          viewer.render();
        }
      });

      function initViewer() {
        ensureLocal3Dmol()
          .then(() => {
            if (!window.$3Dmol) {
              reportInitError("load-3Dmol", "3Dmol.js loaded but window.$3Dmol is undefined");
              return;
            }
            try {
              viewer = window.$3Dmol.createViewer(stage, { backgroundColor: "white" });
            } catch (err) {
              viewer = null;
              reportInitError("webgl-createViewer", err && err.message ? err.message : err);
              return;
            }
            if (!viewer) {
              reportInitError("webgl-createViewer", "3Dmol.js createViewer returned no viewer (WebGL context unavailable)");
              return;
            }
            try {
              if (model.pdb_text) {
                viewer.addModel(model.pdb_text, "pdb");
                bindInteractions();
                applyStyles();
                viewer.zoomTo();
                viewer.render();
              }
            } catch (err) {
              viewer = null;
              reportInitError("webgl-render", err && err.message ? err.message : err);
              return;
            }
            initErrorBox.style.display = "none";
            model.init_error = "";

            window.__decompstat_mol3d = {
            getSelectedKey: () => model.selected_key,
            getSelectionSource: () => model.selection_source,
            getCanvasStats: () => {
              const canvas = stage.querySelector("canvas");
              if (!canvas) return { exists: false };
              const rect = canvas.getBoundingClientRect();
              const png = viewer && typeof viewer.pngURI === "function" ? viewer.pngURI() : null;
              return {
                exists: true,
                width: Math.round(rect.width),
                height: Math.round(rect.height),
                has_png_uri: Boolean(png && png.startsWith("data:image/png;base64,")),
                png_uri_len: png ? png.length : 0,
                mapped_count: Object.keys(model.residue_data || {}).length,
                unresolved_count: (model.unresolved_keys || []).length,
                unresolved_keys: (model.unresolved_keys || []).slice(0, 20),
              };
            },
            getMappedResidues: () =>
              Object.entries(model.residue_data || {}).map(([k, v]) => ({
                key: k,
                entity_id: v.entity_id,
                entity_label: v.entity_label || "",
                resname: v.resname,
                chain: v.chain,
                resseq: v.resseq,
                icode: v.icode || "",
                warning: v.warning || "",
                paired_available: Boolean(v.paired_available),
                paired_ci_width: v.paired_ci_width === undefined ? null : v.paired_ci_width,
                paired_radius: v.paired_radius === undefined ? null : v.paired_radius,
                paired_delta_energy: v.paired_delta_energy === undefined ? null : v.paired_delta_energy,
                top_k_prob: v.top_k_prob === undefined ? null : v.top_k_prob,
              })),
            getColouredKeys: () => {
              if (!viewer) return [];
              const out = new Set();
              for (const a of viewer.selectedAtoms({ atom: "CA" })) {
                const st = (a.style || {}).sphere;
                if (st && st.opacity > 0.5) out.add(atomKey(a));
              }
              return Array.from(out);
            },
            getUnresolvedKeys: () => (model.unresolved_keys || []).slice(),
            countAtomsForKey: (key) => {
              const p = parseKey(key);
              if (!p || !viewer) return 0;
              return viewer.selectedAtoms(exactSel(p.chain, p.resi, p.icode)).length;
            },
            getResidueScreenPos: (key) => {
              const p = parseKey(key);
              if (!p || !viewer) return null;
              const atoms = viewer.selectedAtoms(exactSel(p.chain, p.resi, p.icode, { atom: "CA" }));
              if (!atoms || atoms.length === 0) return null;
              viewer.zoomTo(exactSel(p.chain, p.resi, p.icode, { atom: "CA" }), 0);
              viewer.render();
              if (typeof viewer.modelToScreen === "function") {
                const pts = viewer.modelToScreen([atoms[0]]);
                if (pts && pts.length > 0) {
                  // modelToScreen already includes canvasOffset(): these are viewport coordinates.
                  return { x: pts[0].x, y: pts[0].y, key };
                }
              }
              const rect = stage.getBoundingClientRect();
              return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2, key };
            },
            resetZoom: () => {
              if (viewer) {
                viewer.zoomTo();
                viewer.render();
              }
            },
          };
          model.render_status = "ready";
          })
          .catch((err) => {
            const detail =
              err && err.message
                ? err.message
                : err && err.type
                  ? "script load error: " + err.type
                  : err;
            reportInitError("load-3Dmol", detail);
          });
      }

      model.on("pdb_text", () => {
        if (!viewer) return;
        viewer.clear();
        if (model.pdb_text) {
          viewer.addModel(model.pdb_text, "pdb");
          bindInteractions();
          applyStyles();
          viewer.zoomTo();
          viewer.render();
        }
      });

      model.on("residue_data", applyStyles);
      model.on("color_mode", applyStyles);
      model.on("scale_info", applyStyles);
      model.on("selected_key", applyStyles);

      setTimeout(initViewer, 30);
      return root;
    }
    """
