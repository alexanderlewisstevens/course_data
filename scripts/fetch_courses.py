#!/usr/bin/env python3
"""
Quick scraper for the DU course offerings legacy HTML forms.

Flow:
1) GET pducrs.p_duSlctCrsOff to read term/college options.
2) POST pducrs.p_duSlctSubj with term+college to read subjects.
3) POST pducrs.p_duSrchCrsOff with p_subj to get course rows.

This is intentionally simple for demonstration and can be extended
to loop over all terms/colleges/subjects.
"""

from __future__ import annotations

import csv
import dataclasses
import pathlib
import re
from datetime import datetime
import sys
from typing import Optional

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://apps25.du.edu/mdb/"
COURSE_LIST_PATH = pathlib.Path("data/sample_courses.csv")
COURSE_JSON_PATH = pathlib.Path("data/json/sample_courses.json")
TIMEOUT = 30  # seconds


@dataclasses.dataclass
class TermOption:
    value: str
    label: str


@dataclasses.dataclass
class CollegeOption:
    value: str
    label: str


@dataclasses.dataclass
class SubjectOption:
    value: str  # e.g., "COMP,202670,ALL,"
    code: str
    term: str
    college: str
    label: str


@dataclasses.dataclass
class CourseRow:
    term: str
    college: str
    subject_code: str
    subject_label: str
    crn: str
    course: str
    section: str
    title: str
    course_type: str
    meeting_dates: str
    time: str
    days: str
    hours: str
    room: str
    instructor: str
    seats: str
    enrolled: str
    exam_meeting_dates: str = ""
    exam_time: str = ""
    exam_days: str = ""
    exam_room: str = ""
    description: str = ""


def make_session() -> requests.Session:
    """Retry only these read-only registrar form submissions, with backoff."""
    session = requests.Session()
    session.headers.update({"User-Agent": "du-course-scraper/0.1"})
    retries = Retry(
        total=2, backoff_factor=4, allowed_methods={"GET", "POST"},
        status_forcelist=(429, 500, 502, 503, 504), respect_retry_after_header=True,
    )
    session.mount(BASE_URL, HTTPAdapter(max_retries=retries))
    return session


def span(dates: str) -> int:
    try:
        first, last = [datetime.strptime(s.strip(), "%d-%b-%Y") for s in dates.split(" to ")]
    except ValueError:
        raise ValueError(f"Unrecognized meeting dates: {dates!r}") from None
    if first > last:
        raise ValueError(f"Reversed meeting dates: {dates!r}")
    return (last - first).days


def attach_meeting(row: CourseRow, fields: list[str]) -> None:
    """Keep the recurring class as primary even when DU lists the final first."""
    extra = tuple(fields[i] for i in (5, 6, 7, 9))
    primary = (row.meeting_dates, row.time, row.days, row.room)
    if extra == primary:
        return
    if not primary[0]:
        row.meeting_dates, row.time, row.days, row.room = extra
        row.course_type = fields[4] or row.course_type
        return
    a, b = span(primary[0]), span(extra[0])
    if row.exam_meeting_dates or (a == 0) == (b == 0):
        raise ValueError(f"CRN {row.crn}: ambiguous multiple meetings, review before publishing")
    if a == 0:
        row.meeting_dates, row.time, row.days, row.room = extra
        row.course_type = fields[4] or row.course_type
        extra = primary
    row.exam_meeting_dates, row.exam_time, row.exam_days, row.exam_room = extra


def fetch_terms_and_colleges(session: requests.Session) -> tuple[list[TermOption], list[CollegeOption]]:
    resp = session.get(f"{BASE_URL}pducrs.p_duSlctCrsOff", timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    def parse_select(name: str, cls):
        sel = soup.find("select", attrs={"name": name})
        if not sel:
            raise RuntimeError(f"select {name} not found")
        opts = []
        for opt in sel.find_all("option"):
            opts.append(cls(value=opt.get("value", "").strip(), label=opt.text.strip()))
        return opts

    return parse_select("p_term", TermOption), parse_select("p_coll", CollegeOption)


def fetch_subjects(session: requests.Session, term: str, college: str) -> list[SubjectOption]:
    resp = session.post(
        f"{BASE_URL}pducrs.p_duSlctSubj",
        data={"p_term": term, "p_coll": college},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    sel = soup.find("select", attrs={"name": "p_subj"})
    if not sel:
        raise RuntimeError("subject select not found; check term/college")

    subjects: list[SubjectOption] = []
    for opt in sel.find_all("option"):
        val = opt.get("value", "")
        parts = val.split(",")
        code = parts[0] if parts else ""
        subj_term = parts[1] if len(parts) > 1 else ""
        subj_coll = parts[2] if len(parts) > 2 else ""
        subjects.append(
            SubjectOption(
                value=val,
                code=code,
                term=subj_term,
                college=subj_coll,
                label=opt.text.strip(),
            )
        )
    return subjects


def fetch_courses(
    session: requests.Session,
    subject: SubjectOption,
    college_label: str | None = None,
    term_label: str | None = None,
) -> list[CourseRow]:
    resp = session.post(
        f"{BASE_URL}pducrs.p_duSrchCrsOff",
        data={"p_subj": subject.value},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    rows: list[CourseRow] = []
    last_course: Optional[CourseRow] = None
    seen: set[str] = set()

    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) != 13:
            continue
        texts = [td.get_text(strip=True) for td in tds]
        if not texts[0]:
            if last_course and texts[5] and re.search(r"\d{2}-[A-Za-z]{3}-\d{4}", texts[5]):
                attach_meeting(last_course, texts)
            elif last_course and any(texts[3:8]):
                parts = [last_course.description, *texts[3:8], texts[9]]
                last_course.description = " | ".join(p for p in parts if p)
            continue
        if not texts[0].isdigit():
            if texts[0].casefold() == "crn":
                last_course = None
                continue
            raise ValueError(f"Unexpected CRN field {texts[0]!r}")
        if texts[0] in seen or not texts[1].startswith(subject.code + " "):
            raise ValueError(f"Duplicate or mismatched CRN {texts[0]}")
        if not all(s.isdigit() for s in texts[11:13]):
            raise ValueError(f"CRN {texts[0]} has invalid seat or enrollment counts")
        seen.add(texts[0])
        rows.append(
            CourseRow(
                term=subject.term or term_label or "",
                college=subject.college or college_label or "",
                subject_code=subject.code,
                subject_label=subject.label,
                crn=texts[0],
                course=texts[1],
                section=texts[2],
                title=texts[3],
                course_type=texts[4],
                meeting_dates=texts[5],
                time=texts[6],
                days=texts[7],
                hours=texts[8],
                room=texts[9],
                instructor=texts[10],
                seats=texts[11],
                enrolled=texts[12],
            )
        )
        last_course = rows[-1]
    if not rows:
        raise ValueError(f"No course rows for {subject.value}")
    for row in rows:
        if row.meeting_dates and span(row.meeting_dates) == 0 and row.course_type.lower() in (
            "lecture", "lecture/lab", "online/distance", "lab"
        ):
            raise ValueError(f"CRN {row.crn}: single date without a recurring class, review before publishing")
    return rows


def write_courses_csv(rows: list[CourseRow], path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([field.name for field in dataclasses.fields(CourseRow)])
        for row in rows:
            writer.writerow(dataclasses.astuple(row))


def write_courses_json(rows: list[CourseRow], path: pathlib.Path) -> None:
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        json.dump([dataclasses.asdict(r) for r in rows], f, indent=2)


def demo(
    term_value: str = "202670",
    college_value: str = "EN",
    subject_code: str = "COMP",
    output_path: pathlib.Path = COURSE_LIST_PATH,
) -> None:
    session = make_session()

    subjects = fetch_subjects(session, term_value, college_value)
    match: Optional[SubjectOption] = None
    for subj in subjects:
        if subj.code.upper() == subject_code.upper():
            match = subj
            break

    if not match:
        raise SystemExit(f"Subject {subject_code} not found for term {term_value} + college {college_value}")

    courses = fetch_courses(session, match)
    write_courses_csv(courses, output_path)
    json_path = output_path.with_suffix(".json") if output_path.suffix else COURSE_JSON_PATH
    write_courses_json(courses, json_path)

    # Print a quick preview
    print(f"Term: {term_value} | College: {college_value} | Subject: {match.code} ({match.label})")
    print(f"Found {len(courses)} course rows; saved to {output_path} and {json_path}")
    for course in courses[:5]:
        print(f"- {course.course} {course.section}: {course.title} [{course.time} {course.days}] by {course.instructor}")


if __name__ == "__main__":
    term = sys.argv[1] if len(sys.argv) > 1 else "202670"  # Autumn Quarter 2026
    college = sys.argv[2] if len(sys.argv) > 2 else "EN"  # Engineering & Computer Science
    subject = sys.argv[3] if len(sys.argv) > 3 else "COMP"  # Computer Science
    out_path = pathlib.Path(sys.argv[4]) if len(sys.argv) > 4 else COURSE_LIST_PATH
    demo(term, college, subject, out_path)
