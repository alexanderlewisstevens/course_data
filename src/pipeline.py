"""
Processing pipeline for DU course data.

Responsibilities:
- Normalize time/day/date fields (flattened + nested normalized).
- Compute crosslists (siblings, crosslisted set, totals, lower_crosslist).
- Compute conflicts (overlapping time/day within term, excluding crosslist siblings).
- Compute GTA eligibility (seats > 0 and course_type contains lecture/lab/online/distance).
- Write processed per-input JSONs and optional combined master JSON.

CLI entrypoint: use `scripts/process_courses.py` (thin wrapper) or call `cli()` here.
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import re
import sys
from typing import Dict, List, Iterable


def _to_int(value) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def _course_number(row: Dict) -> int | None:
    course = row.get("course", "")
    m = re.search(r"(\d{3,})", course)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


def _parse_time_range(time_str: str) -> tuple[int, int] | None:
    """Parse times like '10:00AM-11:50AM' into minutes since midnight."""
    if not time_str:
        return None
    m = re.match(r"\s*(\d{1,2}):(\d{2})(AM|PM)\s*-\s*(\d{1,2}):(\d{2})(AM|PM)\s*", time_str, re.IGNORECASE)
    if not m:
        return None
    h1, m1, ap1, h2, m2, ap2 = m.groups()

    def to_minutes(h, mi, ap):
        h = int(h) % 12
        if ap.upper() == "PM":
            h += 12
        return h * 60 + int(mi)

    start = to_minutes(h1, m1, ap1)
    end = to_minutes(h2, m2, ap2)
    return (start, end) if end > start else None


def _parse_days(days_str: str) -> List[str]:
    if not days_str:
        return []
    # Split on commas or whitespace, keep original order
    tokens = [t.upper() for t in re.split(r"[,\s]+", days_str.strip()) if t]
    return tokens


def _times_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _parse_date_range(date_str: str) -> tuple[str, str] | None:
    if not date_str:
        return None
    m = re.match(r"\s*(\d{2}-[A-Za-z]{3}-\d{4})\s+to\s+(\d{2}-[A-Za-z]{3}-\d{4})\s*", date_str)
    if not m:
        return None
    from datetime import datetime

    try:
        start_dt = datetime.strptime(m.group(1).upper(), "%d-%b-%Y")
        end_dt = datetime.strptime(m.group(2).upper(), "%d-%b-%Y")
        return start_dt.date().isoformat(), end_dt.date().isoformat()
    except Exception:
        return None


def _is_gta_eligible(row: Dict) -> bool:
    seats = _to_int(row.get("seats", 0))
    if seats <= 0:
        return False
    ctype = (row.get("course_type") or "").lower()
    return any(token in ctype for token in ["lecture", "lab", "online", "distance"])


def _section_sort_key(section: str) -> tuple[int, object]:
    section = (section or "").strip()
    if section.isdigit():
        return (0, int(section))
    return (1, section)


def _gta_sort_key(row: Dict) -> tuple[object, object, str]:
    num = _course_number(row)
    section_key = _section_sort_key(row.get("section", ""))
    crn = (row.get("crn") or "").strip()
    return (num if num is not None else 10**9, section_key, crn)


def _row_sort_key(row: Dict) -> tuple[object, object, object, str]:
    term = (row.get("term") or "").strip()
    num = _course_number(row)
    section_key = _section_sort_key(row.get("section", ""))
    crn = (row.get("crn") or "").strip()
    return (term, num if num is not None else 10**9, section_key, crn)


def write_gta_compatibility_matrix(term: str, rows: List[Dict], outdir: pathlib.Path) -> pathlib.Path | None:
    eligible = [r for r in rows if r.get("gta_eligible") and r.get("crn")]
    if not eligible:
        return None

    sorted_rows = sorted(eligible, key=_gta_sort_key)
    crns = [(r.get("crn") or "").strip() for r in sorted_rows]
    conflict_map = {
        (r.get("crn") or "").strip(): set(c for c in (r.get("conflicts", "") or "").split(",") if c)
        for r in sorted_rows
    }

    dest = outdir / f"gta_compatibility_term_{term}.csv"
    with dest.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["CRN"] + crns)
        for row_crn in crns:
            conflicts = conflict_map.get(row_crn, set())
            row_values = [row_crn]
            for col_crn in crns:
                if row_crn == col_crn:
                    row_values.append("TRUE")
                else:
                    row_values.append("FALSE" if col_crn in conflicts else "TRUE")
            writer.writerow(row_values)
    return dest


def write_gta_subset(term: str, rows: List[Dict], outdir: pathlib.Path) -> pathlib.Path | None:
    """Write GTA-eligible rows with a minimal field set."""
    eligible = [r for r in rows if r.get("gta_eligible") and r.get("crn")]
    if not eligible:
        return None

    payload = []
    for r in eligible:
        enrolled = _to_int(r.get("enrolled", 0))
        total_enr = r.get("total_enrollment", 0)
        crosslist_enr = max(_to_int(total_enr) - enrolled, 0)
        payload.append(
            {
                "gta_review": r["gta_review"],
                "lower_crosslist": r["lower_crosslist"],
                "crosslisted_crn": r["crosslisted_crn"],
                "crn": (r.get("crn") or "").strip(),
                "course": r.get("course", ""),
                "section": r.get("section", ""),
                "title": r.get("title", ""),
                "course_type": r.get("course_type", ""),
                "meeting_dates": r.get("meeting_dates", ""),
                "time": r.get("time", ""),
                "days": r.get("days", ""),
                "hours": r.get("hours", ""),
                "room": r.get("room", ""),
                "instructor": r.get("instructor", ""),
                "seats": _to_int(r.get("seats", 0)),
                "enrolled": enrolled,
                "crosslisted_enrollment": crosslist_enr,
                "total_enrollment": _to_int(total_enr),
            }
        )

    dest = outdir / f"gta_eligible_term_{term}.json"
    dest.write_text(json.dumps(payload, indent=2))
    return dest


def process_rows(rows: List[Dict]) -> List[Dict]:
    seen = set()
    for row in rows:
        key = (row.get("term"), row.get("crn"))
        if not all(key) or key in seen:
            raise ValueError(f"Missing or duplicate term / CRN: {key}")
        seen.add(key)
        for field in ("seats", "enrolled"):
            if not str(row.get(field, "")).isdigit():
                raise ValueError(f"{key}: invalid {field}")
        # Reprocessing a record after a schedule change must clear old siblings.
        for field in ("crosslist", "crosslisted_crn", "crosslisted_enrollment",
                      "total_seats", "total_enrollment", "lower_crosslist", "conflicts"):
            row.pop(field, None)
        trange = _parse_time_range(row.get("time", ""))
        days_list = _parse_days(row.get("days", ""))
        drange = _parse_date_range(row.get("meeting_dates", ""))
        normalized = {
            "time": {
                "start_24": f"{trange[0]//60:02d}:{trange[0]%60:02d}" if trange else "",
                "end_24": f"{trange[1]//60:02d}:{trange[1]%60:02d}" if trange else "",
                "start_minutes": trange[0] if trange else None,
                "end_minutes": trange[1] if trange else None,
            },
            "days": {
                "list": days_list,
                "canonical": "".join(days_list),
            },
            "dates": {
                "start": drange[0] if drange else "",
                "end": drange[1] if drange else "",
            },
        }
        row["normalized"] = normalized
        # Flattened convenience fields for downstream (PQ/Excel) conflict checks
        row["time_start_24"] = normalized["time"]["start_24"]
        row["time_end_24"] = normalized["time"]["end_24"]
        row["time_start_minutes"] = normalized["time"]["start_minutes"]
        row["time_end_minutes"] = normalized["time"]["end_minutes"]
        row["days_canonical"] = normalized["days"]["canonical"]
        row["days_list"] = ",".join(normalized["days"]["list"])
        row["date_start"] = normalized["dates"]["start"]
        row["date_end"] = normalized["dates"]["end"]
        row["gta_eligible"] = _is_gta_eligible(row)

    # Group by (term, time, days, instructor) within the same term for crosslisting
    xlist_groups = {}
    for idx, row in enumerate(rows):
        term = row.get("term", "").strip()
        time = row.get("time", "").strip()
        days = row.get("days", "").strip()
        instructor = row.get("instructor", "").strip()
        if term and time and days and instructor:
            key = (term, time, days, instructor)
            xlist_groups.setdefault(key, []).append(idx)

    for key, indices in xlist_groups.items():
        if len(indices) < 2:
            continue
        total_seats = 0
        total_enrolled = 0
        crns_in_group = []

        for i in indices:
            row = rows[i]
            crn = row.get("crn", "").strip()
            if crn:
                crns_in_group.append(crn)
            total_seats += _to_int(row.get("seats", "0"))
            total_enrolled += _to_int(row.get("enrolled", "0"))

        # A zero-capacity sibling must not hide the whole group in the Excel filter.
        candidates = [i for i in indices if rows[i]["gta_eligible"]] or indices
        lead = min(candidates, key=lambda i: _gta_sort_key(rows[i]))

        for i in indices:
            row = rows[i]
            crn = row.get("crn", "").strip()
            row["crosslisted_crn"] = ",".join(sorted(crns_in_group)) if crns_in_group else crn
            others = [c for c in crns_in_group if c != crn]
            row["crosslist"] = ",".join(sorted(others)) if others else ""
            row["lower_crosslist"] = i == lead
            row["total_seats"] = total_seats if total_seats else _to_int(row.get("seats", "0"))
            row["total_enrollment"] = total_enrolled if total_enrolled else _to_int(row.get("enrolled", "0"))
            enrolled_val = _to_int(row.get("enrolled", 0))
            row["crosslisted_enrollment"] = max(row["total_enrollment"] - enrolled_val, 0)

    for row in rows:
        row.setdefault("crosslist", "")
        row.setdefault("lower_crosslist", True)
        row.setdefault("total_seats", _to_int(row.get("seats", "0")))
        row.setdefault("total_enrollment", _to_int(row.get("enrolled", "0")))
        row.setdefault("crosslisted_enrollment", 0)
        crn_self = (row.get("crn") or "").strip()
        row.setdefault("crosslisted_crn", crn_self)
        row.setdefault("conflicts", "")

    # Compute conflicts (same term, overlapping time ranges with overlapping days), excluding self and crosslist siblings
    term_records: Dict[str, List[Dict]] = {}
    for r in rows:
        term = r.get("term", "").strip()
        term_records.setdefault(term, []).append(r)

    for term, term_rows in term_records.items():
        parsed = []
        for r in term_rows:
            trange = _parse_time_range(r.get("time", ""))
            days = _parse_days(r.get("days", ""))
            parsed.append((r, trange, set(days)))
        conflict_sets = {id(r): set() for r, _, _ in parsed}
        n = len(parsed)
        for i in range(n):
            r1, t1, d1 = parsed[i]
            if not t1 or not d1:
                continue
            crn1 = r1.get("crn", "").strip()
            sib1 = set(r1.get("crosslist", "").split(",")) if r1.get("crosslist") else set()
            for j in range(i + 1, n):
                r2, t2, d2 = parsed[j]
                if not t2 or not d2:
                    continue
                if not (d1 & d2):
                    continue
                if not _times_overlap(t1, t2):
                    continue
                crn2 = r2.get("crn", "").strip()
                sib2 = set(r2.get("crosslist", "").split(",")) if r2.get("crosslist") else set()
                if crn2 in sib1 or crn1 in sib2:
                    continue
                if crn1 and crn2 and crn1 != crn2:
                    conflict_sets[id(r1)].add(crn2)
                    conflict_sets[id(r2)].add(crn1)
        for r, _, _ in parsed:
            r["conflicts"] = ",".join(sorted(conflict_sets[id(r)]))

    for row in rows:
        row.setdefault("conflicts", "")
        row["seats"] = _to_int(row.get("seats", 0))
        row["enrolled"] = _to_int(row.get("enrolled", 0))
        row["total_seats"] = _to_int(row.get("total_seats", 0))
        row["total_enrollment"] = _to_int(row.get("total_enrollment", 0))
        row["crosslisted_enrollment"] = _to_int(row.get("crosslisted_enrollment", 0))
        row["gta_eligible"] = bool(row.get("gta_eligible", False))
        row["lower_crosslist"] = bool(row.get("lower_crosslist", False))

        review = []
        if row["gta_eligible"]:
            if row["time_start_minutes"] is None or not row["days_list"]:
                review.append("meeting time unknown")
            if not row.get("instructor"):
                review.append("instructor unknown")
            if row["crosslist"]:
                review.append("confirm inferred crosslist")
        if row["enrolled"] and not row["seats"]:
            review.append("enrolled with zero seats")
        row["gta_review"] = review

    rows.sort(key=_row_sort_key)
    return rows


def _default_inputs(raw_dir: pathlib.Path) -> List[pathlib.Path]:
    return sorted(raw_dir.glob("course_COMP_*.json"))


def process_inputs(inputs: Iterable[pathlib.Path], outdir: pathlib.Path, combine: pathlib.Path | None = None) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    all_processed: List[Dict] = []
    term_buckets: Dict[str, List[Dict]] = {}
    for input_path in inputs:
        rows = json.loads(input_path.read_text())
        processed = process_rows(rows)
        dest = outdir / input_path.name
        dest.write_text(json.dumps(processed, indent=2))
        all_processed.extend(processed)
        for r in processed:
            term = r.get("term", "").strip()
            if term:
                term_buckets.setdefault(term, []).append(r)

    for term, rows in term_buckets.items():
        term_path = outdir / f"term_{term}_processed.json"
        term_path.write_text(json.dumps(rows, indent=2))
        write_gta_compatibility_matrix(term, rows, outdir)
        write_gta_subset(term, rows, outdir)

    if combine:
        combine.parent.mkdir(parents=True, exist_ok=True)
        combine.write_text(json.dumps(all_processed, indent=2))


def cli(argv: List[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Post-process course JSON files.")
    parser.add_argument("inputs", nargs="*", help="Input JSON files to process. Default: data/course_COMP_*.json")
    parser.add_argument("--outdir", default="data/processed", help="Directory for processed JSON outputs.")
    parser.add_argument("--combine", default="data/processed/course_all_processed.json", help="Combined output JSON path.")
    args = parser.parse_args(argv)

    raw_dir = pathlib.Path("data")
    input_paths = [pathlib.Path(p) for p in args.inputs] if args.inputs else _default_inputs(raw_dir)
    if not input_paths:
        print("No input files found. Provide inputs or place files under data/raw/")
        sys.exit(1)

    process_inputs(input_paths, pathlib.Path(args.outdir), pathlib.Path(args.combine) if args.combine else None)


if __name__ == "__main__":
    cli()
