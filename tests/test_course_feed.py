import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from scripts import fetch_courses as du, refresh_courses as refresh
from scripts.validate_processed import validate_sources, validate_crosslist, validate_conflicts
from src.pipeline import process_rows, process_inputs


def course(crn="1111", number="3000", seats="10", term="202710"):
    return dict(term=term, crn=crn, section="1", course=f"COMP {number}", course_type="Lecture",
                time="5:00PM-6:50PM", days="M,W", meeting_dates="04-JAN-2027 to 15-MAR-2027",
                instructor="Example", seats=seats, enrolled="2", subject_code="COMP")


class Parse(unittest.TestCase):
    regular = ["04-JAN-2027 to 15-MAR-2027", "5:00PM-6:50PM", "M,W", "A"]
    final = ["18-MAR-2027 to 18-MAR-2027", "4:00PM-5:50PM", "R", "B"]

    def parse(self, *meetings):
        session = Mock()
        rows = []
        for i, (dates, time, days, room) in enumerate(meetings):
            cells = ["1111", "COMP 3000", "1", "Test"] if not i else [""] * 4
            cells += ["Lecture", dates, time, days, "4" if not i else "", room]
            cells += ["Example", "12", "9"] if not i else [""] * 3
            rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        session.post.return_value.text = "<table>" + "".join(rows) + "</table>"
        subject = du.SubjectOption("COMP,202710,EN,", "COMP", "202710", "EN", "Computer Science")
        return du.fetch_courses(session, subject)[0]

    def test_final_order(self):
        a = self.parse(self.regular, self.final)
        b = self.parse(self.final, self.regular)
        self.assertEqual(a, b)
        self.assertEqual([a.meeting_dates, a.time, a.days, a.room], self.regular)
        self.assertEqual([a.exam_meeting_dates, a.exam_time, a.exam_days, a.exam_room], self.final)
        self.assertEqual(a.enrolled, "9")

    def test_reject_partial_and_ambiguous(self):
        for case in [(), (self.final,), (self.regular, [*self.regular[:2], "T", "C"])]:
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.parse(*case)

    def test_retry_policy(self):
        with du.make_session() as session:
            policy = session.get_adapter(du.BASE_URL).max_retries
            self.assertTrue(policy.is_retry("POST", 503))
            self.assertFalse(policy.is_retry("POST", 400))
            self.assertEqual(policy.total, 2)


class Logic(unittest.TestCase):
    def test_source_validation_catches_exam_first(self):
        rows = process_rows([dict(course(), meeting_dates=Parse.final[0], exam_meeting_dates=Parse.regular[0])])
        self.assertEqual(len(validate_sources(rows)), 2)

    def test_eligible_representative_with_ineligible_sibling_and_tie(self):
        rows = process_rows([course("1000", "3000", "0"), course("2000", "4000"), course("2001", "4000")])
        self.assertEqual([r["crn"] for r in rows if r["lower_crosslist"]], ["2000"])
        self.assertEqual(rows[0]["total_enrollment"], 6)
        self.assertIn("enrolled with zero seats", rows[0]["gta_review"])
        self.assertEqual(validate_crosslist(rows), [])
        rows[-1]["days"] = "T"
        process_rows(rows)
        self.assertEqual(rows[-1]["crosslist"], "")
        self.assertEqual(rows[-1]["total_enrollment"], 2)

    def test_time_edges_and_other_terms(self):
        rows = process_rows([course(), dict(course("2222"), instructor="Other", time="6:00PM-8:50PM"),
                             course(term="202730"), dict(course("3333"), time="6:50PM-8:00PM")])
        self.assertEqual(rows[0]["conflicts"], "2222")
        self.assertEqual(rows[-1]["conflicts"], "")
        self.assertEqual(validate_conflicts(rows), [])

    def test_bad_inputs(self):
        for rows in [[course(), course()], [course(seats="")], [course("")]]:
            with self.assertRaises(ValueError):
                process_rows(rows)
        self.assertTrue(validate_sources([]))

    def test_missing_info_is_reviewable(self):
        row, = process_rows([dict(course(), time="", days="", instructor="")])
        self.assertEqual(row["gta_review"], ["meeting time unknown", "instructor unknown"])

    def test_rollover(self):
        options = [du.TermOption("202710", "Winter Quarter 2027"), du.TermOption("202720", "Semester"),
                   du.TermOption("202610", "Winter Quarter 2026")]
        published = [dict(term="202610", date_end="2026-03-20"), dict(term="202710", date_end="2027-03-19")]
        for today in [date(2026, 12, 27), date(2027, 1, 1)]:
            self.assertEqual(refresh.plan(options, published, today), (["202710"], {"202610"}))
            with self.assertRaises(ValueError):
                refresh.plan(options[1:], published, today)

    def test_transport_failure_preserves_last_good_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            feed = root / "processed/course_all_processed.json"
            feed.parent.mkdir()
            feed.write_text("[]")
            with patch.object(du, "fetch_terms_and_colleges", side_effect=requests.Timeout), \
                    self.assertRaises(requests.Timeout):
                refresh.refresh(root, write=True)
            self.assertEqual(feed.read_text(), "[]")

    def test_removed_section_stops_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            feed = root / "processed/course_all_processed.json"
            feed.parent.mkdir()
            feed.write_text(json.dumps(process_rows([course(), course("2345")])))
            terms = [du.TermOption("202710", "Winter Quarter 2027")]
            subjects = [du.SubjectOption("COMP,202710,EN,", "COMP", "202710", "EN", "Computer Science")]
            with patch.object(du, "fetch_terms_and_colleges", return_value=(terms, [])), \
                 patch.object(du, "fetch_subjects", return_value=subjects), \
                 patch.object(du, "fetch_courses", return_value=[Mock(crn="1111")]), \
                 self.assertRaisesRegex(ValueError, "2345"):
                refresh.stage(root, root / "stage", Mock(), date(2026, 12, 27))

    def test_all_published_inputs_round_trip(self):
        files = sorted(Path("data").glob("course_COMP_*.json"))
        self.assertTrue(files)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            process_inputs(files, out, out / "all.json")
            rows = json.loads((out / "all.json").read_text())
            self.assertFalse(validate_sources(rows) + validate_crosslist(rows) + validate_conflicts(rows))
            for term in sorted({r["term"] for r in rows}):
                refresh.check_matrix(out / f"gta_compatibility_term_{term}.csv",
                                     [r for r in rows if r["term"] == term])
