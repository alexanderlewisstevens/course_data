# DU Course Offerings Scraper

Minimal scraper for the DU “Course Offerings Search” legacy site. It POSTs the same forms as the browser, parses the course table, and writes CSV + JSON.

- Source: https://apps25.du.edu/mdb/pducrs.p_duSlctCrsOff
- Schedule when enabled: GitHub Actions runs twice daily (02:00 / 14:00 UTC) via `.github/workflows/scrape.yml`.
- Outputs: per-term CSV/JSON in `data/` (e.g., `course_COMP_202610.csv/.json`) and a combined raw JSON `data/json/course_all.json`.
- Processed outputs: `data/processed/course_all_processed.json` (master). Enrichments include:
  - Crosslists: same term AND identical time/days/instructor. Fields: `crosslist` (siblings), `crosslisted_crn` (self + siblings), `crosslisted_enrollment`, `total_enrollment`, `total_seats`, `lower_crosslist`. The representative is the lowest eligible course number, then section and CRN. If none qualify, the lowest overall is used.
  - Conflicts: `conflicts` lists same-term CRNs with overlapping time windows and days (excluding crosslist siblings).
  - GTA flag: `gta_eligible` is true when seats > 0 and course_type contains lecture/lab/online/distance.
  - Time/day helpers: flattened `time_start_24`/`time_end_24`, `time_start_minutes`/`time_end_minutes`, `days_canonical`/`days_list`, `date_start`/`date_end`, plus the nested `normalized` block.
  - Rows are sorted by term, then course number, then section/CRN for consistency.

### Scrape failures and recovery

Run `python -m scripts.refresh_courses` from the repository root for a read-only dry run. Install the requirements first. Use `--write` only to update a local data directory after validation. The script retries temporary network errors, archives finished terms from the checked-in files and checks the active terms against the previous feed. The validator rejects missing terms, duplicate CRNs within a term, and incomplete or ambiguous class and exam records. The scraper uses DU's Engineering & Computer Science selection. It accepts either order of class and exam rows.

A missing CRN stops publication. Compare the DU listing and the previous feed before accepting a real cancellation. For a confirmed removal, remove the exact term and CRN from the previous master in a review branch, regenerate the complete dataset with `--write`, and review the entire diff before merging. Never edit the published feed directly.

A failed live run on `main` pauses the workflow and leaves the last published course feed available. A scrape that omits a previously published term fails before publishing.

After fixing the cause, open **Actions → scrape-courses**, choose **Enable workflow**, and run it on `main` with **dry_run** checked. A dry run validates the fetched data and leaves the published feed alone. Review the term counts and exceptions. After it passes, run it with **dry_run** unchecked to publish immediately, or wait for the next scheduled run.

Project layout (lean):
- `data/`: current per-term scrapes. The older `data/raw/` folder is an archive.
- `data/json/`: combined raw (`course_all.json`, optional).
- `data/processed/`: `course_all_processed.json` (master feed), `course_instructor_history.json`, `course_title_instructors.json`.
- `data/history/`: instructor survey inputs (`excel/`), templates (`templates/`), consolidated `instructor_history.json`.
- `data/exports/`: `Master_All_Terms.xlsx` (optional workbook artifact).
- `power_query/`: `master_all_terms.m` (base PQ script).
- `src/`: processing code (`pipeline.py`); `scripts/` are thin wrappers.

Instructor preference history:
- Place legacy instructor preference Excel files in `data/history/excel/` (headers like Term, Course, Section, Instructor, Office Hours, In Class, Grading, Notes).
- Build the consolidated JSON with `python scripts/build_instructor_history.py --input-dir data/history/excel --output data/history/instructor_history.json`.
- Output shape: `{term: {course: {instructor: [entries...]}}}` where each entry captures the preference flags, notes, and source metadata; entries are time-sorted for stability.
- Future files matching `data/history/templates/Faculty GTA Survey template.xlsx` headers (CRN/Course/Sec/Title/Course Type/.../In Class/Office Hours/Grading/Course Notes) are supported; term falls back to parsing the file name (e.g., “Fall 2025”) if no Term column is present.

Course -> title -> instructor map:
- Build with `python scripts/build_course_title_map.py --input data/processed/course_all_processed.json --output data/processed/course_title_instructors.json`.
- Output: nested JSON keyed by course number, then title, with a list of instructors per title.

Course/title/instructor history:
- Build with `python scripts/build_course_instructor_history.py --courses data/processed/course_all_processed.json --history data/history/instructor_history.json --output data/processed/course_instructor_history.json`.
- Output: nested JSON keyed course -> title -> canonical instructor. Each instructor entry includes `display_name`, `aliases` (raw name variants), and `history` (preference entries with term/flags/notes/source). Instructor names are grouped via a simple normalization to reduce duplicates like “Gao, Sky T.” vs “Sky Gao”; aliases are preserved so you can review/resolve collisions.

Power Query:
- Base M script lives in `power_query/master_all_terms.m` and pulls `data/processed/course_all_processed.json` (fields above) into Excel. Use per-term reference queries or `FILTER` sheets for separate tabs.

### Beginning a quarter

1. Check the last successful live scrape and compare the upcoming quarter with the [DU schedule](https://apps25.du.edu/mdb/pducrs.p_duSlctCrsOff). The workflow discovers current and next year quarters in Denver local time. It requires live discovery and keeps the last good feed if discovery fails.
2. Validate the source using `python -m unittest discover -s tests -v` and a dry run. Check each term's GTA matrix against the eligible CRNs. A TRUE value means there is no *known* regular class overlap. A missing time requires confirmation. Finals are separate.
3. Refresh the master query in a private workbook copy. Clear old date and instructor filters. Select the exact term and `gta_eligible`. Filter `Lower Crosslist` to TRUE only for the initial one-row-per-group view. Confirm inferred groups and inspect `gta_review` in the processed JSON for missing times, instructors and enrolled sections with zero seats.
4. Populate the new tab using text CRNs keyed with the term. Do not carry forward manual responses by position. Confirm each key matches exactly once, and no eligible group disappeared. Verify history, dropdowns and saved queries on reopen. Keep all private workbook data and personnel records outside this repository.

`config.py` selects the subject and college. The term examples are Winter 2027 (`202710`) and Spring 2027 (`202730`). To rebuild the derived files from local data without a live scrape, run `python scripts/process_courses.py` followed by `python scripts/validate_processed.py`.
