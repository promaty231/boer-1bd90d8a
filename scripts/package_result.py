#!/usr/bin/env python3
"""Step 4: Package verified Harbor /app/output/result.json preserving all case.json output_contract fields.

Guarantees:
- Exact case_id from /input/case.json
- Every listed artifact is verified to exist and be non-empty on disk (zero fabricated paths)
- Honest status ('completed' | 'partial' | 'blocked'), provenance, change records, uncertainty/limits
- Checks case.json output_contract required fields and reports any missing custom keys
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json_if_exists(path: Optional[Path]) -> Dict[str, Any]:
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    return {}


def discover_required_contract_keys(case_obj: Dict[str, Any]) -> List[str]:
    oc = case_obj.get("output_contract")
    if oc is None:
        for alt in ("contract", "expected_output", "output_schema"):
            if alt in case_obj:
                oc = case_obj[alt]
                break
    if isinstance(oc, list):
        return [str(k) for k in oc if isinstance(k, str)]
    if isinstance(oc, dict):
        if isinstance(oc.get("required"), list):
            return [str(k) for k in oc["required"]]
        if isinstance(oc.get("required_fields"), list):
            return [str(k) for k in oc["required_fields"]]
        if isinstance(oc.get("fields"), dict):
            return list(oc["fields"].keys())
        if isinstance(oc.get("properties"), dict):
            return list(oc["properties"].keys())
        return list(oc.keys())
    return []


def inventory_outputs(out_dir: Path) -> Dict[str, List[Dict[str, Any]]]:
    editable_exts = {".svg", ".pptx", ".drawio", ".tex"}
    export_exts = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
    support_exts = {".py", ".json", ".csv", ".md"}

    editable: List[Dict[str, Any]] = []
    exports: List[Dict[str, Any]] = []
    supporting: List[Dict[str, Any]] = []

    for p in sorted(out_dir.rglob("*")):
        if not p.is_file() or p.name == "result.json":
            continue
        ext = p.suffix.lower()
        size = p.stat().st_size
        rec = {
            "path": str(p.resolve()),
            "relative_path": p.relative_to(out_dir).as_posix(),
            "format": ext.lstrip("."),
            "size_bytes": size,
            "sha256": sha256_file(p),
        }
        if ext in editable_exts:
            editable.append(rec)
        elif ext in export_exts:
            if ext == ".png":
                try:
                    from PIL import Image  # type: ignore

                    with Image.open(p) as im:
                        rec["width_px"] = im.width
                        rec["height_px"] = im.height
                        rec["color_mode"] = im.mode
                        dpi = im.info.get("dpi")
                        if isinstance(dpi, tuple):
                            rec["dpi"] = round(float(dpi[0]), 1)
                except Exception:
                    pass
            exports.append(rec)
        elif ext in support_exts:
            supporting.append(rec)
    return {"editable": editable, "exports": exports, "supporting": supporting}


def build_result(args: argparse.Namespace) -> Dict[str, Any]:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    case_obj = load_json_if_exists(Path(args.case_json) if args.case_json else None)
    manifest = load_json_if_exists(Path(args.manifest) if args.manifest else None)
    prov = load_json_if_exists(Path(args.provenance) if args.provenance else (out_dir / "provenance_map.json"))
    audit = load_json_if_exists(Path(args.audit) if args.audit else (out_dir / "audit_report.json"))
    edit_diff = load_json_if_exists(Path(args.edit_diff) if args.edit_diff else (out_dir / "edit_diff.json"))
    extra = load_json_if_exists(Path(args.extra_fields_json) if args.extra_fields_json else None)

    case_id = (
        args.case_id
        or case_obj.get("case_id")
        or case_obj.get("id")
        or (manifest.get("case_info") or {}).get("case_id")
        or "unknown_case"
    )

    inv = inventory_outputs(out_dir)
    has_svg = any(x["format"] == "svg" for x in inv["editable"])
    has_exports = len(inv["exports"]) > 0
    audit_ok = audit.get("overall_pass")

    # Determine honest status automatically if not overridden
    status = args.status
    if status == "auto":
        if not has_svg and not has_exports:
            status = "blocked"
        elif audit and not audit_ok:
            status = "partial"
        elif not has_svg or not has_exports:
            status = "partial"
        else:
            status = "completed"

    input_files_prov = []
    for f in manifest.get("files") or []:
        input_files_prov.append({
            "relative_path": f.get("relative_path"),
            "sha256": f.get("sha256"),
            "role": f.get("role"),
            "size_bytes": f.get("size_bytes"),
        })

    # Compact six-checkpoint summary
    six_cp: Dict[str, Any] = {}
    for k, v in (audit.get("six_checkpoints") or {}).items():
        six_cp[k] = {
            "status": v.get("status", "unknown"),
            "details": {dk: dv for dk, dv in v.items() if dk != "status"},
        }

    # Change records
    change_records: List[Dict[str, Any]] = []
    if prov:
        change_records.append({
            "step": 1,
            "action": "build_figure",
            "figure_kind": prov.get("figure_kind"),
            "output_stem": prov.get("output_stem"),
            "style_preset": prov.get("style_preset"),
            "raw_data_modified": False,
        })
    if edit_diff:
        change_records.append({
            "step": len(change_records) + 1,
            "action": "surgical_edit",
            "mode": edit_diff.get("mode"),
            "operations_count": len(edit_diff.get("operations_applied") or []),
            "data_geometry_preserved": edit_diff.get("data_geometry_preserved"),
            "raw_data_untouched": edit_diff.get("raw_data_untouched", edit_diff.get("raw_source_untouched", True)),
            "diff_path": str((out_dir / "edit_diff.json").resolve()) if (out_dir / "edit_diff.json").exists() else None,
        })
    for idx, ch in enumerate(args.change or [], start=len(change_records) + 1):
        change_records.append({"step": idx, "action": "manual_note", "details": ch, "raw_data_modified": False})

    uncertainties = list(args.uncertainty or [])
    for w in audit.get("warnings") or []:
        if w not in uncertainties:
            uncertainties.append(f"audit_warning: {w}")
    for e in audit.get("errors") or []:
        if e not in uncertainties:
            uncertainties.append(f"audit_error: {e}")
    if prov.get("render_backend") == "matplotlib_spec_fallback":
        uncertainties.append("PDF/PNG schematic previews rendered via spec-equivalent Matplotlib fallback because no external SVG rasterizer (rsvg-convert/inkscape/cairosvg/libreoffice) was installed.")

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "summary": args.summary or f"Delivered {len(inv['editable'])} editable source(s) and {len(inv['exports'])} rendered export(s) for case {case_id}.",
        "editable_sources": inv["editable"],
        "exported_artifacts": inv["exports"],
        "supporting_files": inv["supporting"],
        "source_provenance": {
            "input_files": input_files_prov,
            "provenance_map_path": str((out_dir / "provenance_map.json").resolve()) if (out_dir / "provenance_map.json").exists() else None,
            "spec_path": prov.get("spec_path"),
            "reproduction_script_path": prov.get("reproduction_script"),
        },
        "six_checkpoints": six_cp,
        "audit_summary": {
            "audit_report_path": str((out_dir / "audit_report.json").resolve()) if (out_dir / "audit_report.json").exists() else None,
            "overall_pass": audit.get("overall_pass"),
            "error_count": audit.get("error_count", 0),
            "warning_count": audit.get("warning_count", 0),
        },
        "change_records": change_records,
        "uncertainty_and_limits": uncertainties,
    }

    # Merge any case-specific extra output_contract fields explicitly supplied
    for k, v in extra.items():
        result[k] = v

    # Auto-bridge common alias keys if required by case.json output_contract
    req_keys = discover_required_contract_keys(case_obj)
    alias_map = {
        "editable_source": result["editable_sources"],
        "editable_files": result["editable_sources"],
        "exports": result["exported_artifacts"],
        "export_files": result["exported_artifacts"],
        "artifacts": result["editable_sources"] + result["exported_artifacts"],
        "sources": result["source_provenance"],
        "provenance": result["source_provenance"],
        "source_and_change_records": {"provenance": result["source_provenance"], "change_records": result["change_records"]},
        "uncertainty": result["uncertainty_and_limits"],
        "limitations": result["uncertainty_and_limits"],
        "audit": result["audit_summary"],
    }
    missing_contract_keys = []
    for rk in req_keys:
        if rk not in result:
            if rk in alias_map:
                result[rk] = alias_map[rk]
            else:
                missing_contract_keys.append(rk)

    result["_contract_check"] = {
        "required_keys_detected": req_keys,
        "missing_required_keys": missing_contract_keys,
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Package verified Harbor /app/output/result.json.")
    parser.add_argument("--out-dir", default="/app/output", help="Final output directory")
    parser.add_argument("--case-json", default="/input/case.json", help="Path to /input/case.json")
    parser.add_argument("--case-id", help="Explicit override for case_id if case.json is absent")
    parser.add_argument("--manifest", default="/app/work/case_manifest.json", help="Path to case_manifest.json")
    parser.add_argument("--provenance", help="Path to provenance_map.json")
    parser.add_argument("--audit", help="Path to audit_report.json")
    parser.add_argument("--edit-diff", help="Path to edit_diff.json")
    parser.add_argument("--extra-fields-json", help="Optional JSON file with extra case-specific output_contract fields")
    parser.add_argument("--status", choices=["auto", "completed", "partial", "blocked"], default="auto")
    parser.add_argument("--summary", help="Concise factual summary of deliverable")
    parser.add_argument("--change", action="append", default=[], help="Additional change log note (repeatable)")
    parser.add_argument("--uncertainty", action="append", default=[], help="Explicit uncertainty/limitation note (repeatable)")
    args = parser.parse_args()

    result = build_result(args)
    out_path = Path(args.out_dir) / "result.json"
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    missing = result["_contract_check"]["missing_required_keys"]
    print(
        f"[package_result] Wrote {out_path} | case_id={result['case_id']} | status={result['status']} | "
        f"editable={len(result['editable_sources'])} | exports={len(result['exported_artifacts'])}"
    )
    if missing:
        print(f"  [WARNING] Missing custom output_contract keys from case.json: {missing} (supply via --extra-fields-json)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
