"""Stage a complete DU refresh. No network access or changes at import time."""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config
from scripts import fetch_courses as du
from scripts.validate_processed import validate_conflicts, validate_crosslist, validate_sources
from src.pipeline import process_inputs


def plan(terms, published, today):
    # Preserve finished terms using the latest published snapshot. Never mask a
    # transport error on an active term by serving stale data as a new scrape.
    by_term = defaultdict(list)
    for row in published:
        by_term[row["term"]].append(row["date_end"])
    finished = {
        term for term, dates in by_term.items()
        if max(dates) and date.fromisoformat(max(dates)) < today
    }
    offered = {
        t.value for t in terms if len(t.value) == 6 and t.value.isdigit()
        and "quarter" in t.label.casefold()
        and today.year <= int(t.value[:4]) <= today.year + 1
    }
    missing = by_term.keys() - finished - offered
    if missing or not offered - finished:
        raise ValueError(f"Check registrar term discovery. Missing active terms: {sorted(missing)}")
    return sorted(offered - finished), finished


def check_matrix(path, rows):
    eligible = {r["crn"]: set(r["conflicts"].split(",")) for r in rows if r["gta_eligible"]}
    if not eligible:
        raise ValueError(f"No eligible sections for {path.name}, check the listing")
    with path.open(newline="") as source:
        header, *body = csv.reader(source)
    ids = header[1:]
    if sorted(ids) != sorted(eligible) or [r[0] for r in body] != ids:
        raise ValueError(f"Matrix identifiers disagree with {path.name}")
    for key, *cells in body:
        if cells != ["FALSE" if other in eligible[key] else "TRUE" for other in ids]:
            raise ValueError(f"Wrong compatibility entry for {key} in {path.name}")


def stage(data, tmp, session, today):
    master = Path("processed/course_all_processed.json")
    published = json.loads((data / master).read_text())
    old = defaultdict(set)
    for item in published:
        old[item["term"], item["subject_code"]].add(item["crn"])
    terms, _ = du.fetch_terms_and_colleges(session)
    active, finished = plan(terms, published, today)
    inputs = []
    for (term, subject), crns in sorted(old.items()):
        if term in finished:
            source = data / f"course_{subject}_{term}.json"
            cached = json.loads(source.read_text())
            if {r["crn"] for r in cached} != crns or any(r["term"] != term for r in cached):
                raise ValueError(f"Historical cache does not match {source}")
            inputs.append(source)
    print(f"Archived {sorted(finished)}. Checking {active}.")
    for index, term in enumerate(active):
        if index:
            time.sleep(8)
        subjects = du.fetch_subjects(session, term, config.COLLEGE)
        for subject in config.SUBJECTS:
            match = next((s for s in subjects if s.code == subject and s.term == term
                          and s.college == config.COLLEGE), None)
            if match is None:
                if (term, subject) in old:
                    raise ValueError(f"Missing published subject {subject} for {term}")
                print(f"No {subject} listing for new term {term}")
                continue
            rows = du.fetch_courses(session, match)
            missing = old[term, subject] - {r.crn for r in rows}
            if missing:
                raise ValueError(f"{term} {subject}: verify removed sections {sorted(missing)}")
            output = tmp / f"course_{subject}_{term}.json"
            du.write_courses_json(rows, output)
            du.write_courses_csv(rows, output.with_suffix(".csv"))
            inputs.append(output)
    if not any(p.parent == tmp for p in inputs):
        raise ValueError("No live course records fetched")
    inputs.sort(key=lambda path: path.name)
    combined = [r for path in inputs for r in json.loads(path.read_text())]
    raw = tmp / "json/course_all.json"
    raw.parent.mkdir(exist_ok=True)
    raw.write_text(json.dumps(combined, indent=2))
    process_inputs(inputs, tmp / "processed", tmp / master)
    actual = json.loads((tmp / master).read_text())
    errors = validate_sources(actual) + validate_conflicts(actual) + validate_crosslist(actual)
    if errors:
        raise ValueError(errors[:10])
    groups = defaultdict(list)
    for row in actual:
        groups[row["term"]].append(row)
    if {r["term"] for r in published} - groups.keys():
        raise ValueError("A previously published term is missing")
    for term, group in groups.items():
        check_matrix(tmp / "processed" / f"gta_compatibility_term_{term}.csv", group)
        if term in active:
            print(f"{term}: {len(group)} sections, {sum(r['gta_eligible'] for r in group)} eligible")
            for row in group:
                if row["gta_review"]:
                    print(term, row["crn"], ", ".join(row["gta_review"]))


def refresh(data: Path, *, write=False):
    today = datetime.now(ZoneInfo("America/Denver")).date()
    with tempfile.TemporaryDirectory() as folder, du.make_session() as session:
        tmp = Path(folder)
        stage(data, tmp, session, today)
        if write:
            for staged in tmp.rglob("*"):
                if staged.is_file():
                    dest = data / staged.relative_to(tmp)
                    dest.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(staged, dest)
        else:
            print("Dry run passed. No published files changed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Update local data after validation")
    refresh(Path("data"), write=parser.parse_args().write)
