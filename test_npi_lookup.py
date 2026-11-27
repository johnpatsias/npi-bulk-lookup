"""Tests for npi_lookup. No network: every API call goes to a fake fetcher.
All practices, NPIs, people and addresses below are fictional."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import npi_lookup as nl  # noqa: E402


def record(npi, name, *, status="A", others=(), primary_code="207Q00000X", primary_desc="Family Medicine",
           loc_zip="334011234"):
    return {
        "number": npi,
        "enumeration_type": "NPI-2",
        "basic": {
            "organization_name": name, "status": status, "organizational_subpart": "NO",
            "enumeration_date": "2010-05-01", "last_updated": "2024-02-03",
            "authorized_official_first_name": "JANE", "authorized_official_last_name": "EXAMPLE",
            "authorized_official_credential": "MD", "authorized_official_name_suffix": "--",
            "authorized_official_title_or_position": "Owner",
        },
        "other_names": [{"organization_name": o, "type": "Doing Business As"} for o in others],
        "taxonomies": [
            {"code": "261QP2300X", "desc": "Clinic/Center, Primary Care", "primary": False, "state": "FL",
             "license": None},
            {"code": primary_code, "desc": primary_desc, "primary": True, "state": "FL", "license": "ME000000"},
        ],
        "addresses": [
            {"address_purpose": "MAILING", "address_1": "PO BOX 1", "city": "WEST PALM BEACH", "state": "FL",
             "postal_code": "33402"},
            {"address_purpose": "LOCATION", "address_1": "100 EXAMPLE ST", "address_2": "STE 200",
             "city": "WEST PALM BEACH", "state": "FL", "postal_code": loc_zip, "telephone_number": "561-555-0100"},
        ],
    }


class FakeApi:
    """Answers by organization_name; records every request."""

    def __init__(self, answers):
        self.answers = answers      # org_name -> list of records, or {"Errors": [...]}
        self.calls = []

    def __call__(self, url):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.calls.append(q)
        ans = self.answers.get(q["organization_name"][0], [])
        if isinstance(ans, dict):
            return ans
        skip, limit = int(q["skip"][0]), int(q["limit"][0])
        page = ans[skip:skip + limit]
        return {"result_count": len(page), "results": page}


class NameQueries(unittest.TestCase):
    def test_exact_then_starts_with_core(self):
        self.assertEqual(nl.name_queries("Sunrise Family Practice, LLC"),
                         [("exact", "Sunrise Family Practice, LLC"), ("starts with", "SUNRISE FAMILY PRACTICE*")])

    def test_core_drops_initials_and_suffixes(self):
        self.assertEqual(nl.core_name("Smith & Jones, M.D., P.A."), "SMITH & JONES")
        self.assertEqual(nl.core_name("The Heart Center of the Palm Beaches, LLC"),
                         "THE HEART CENTER OF THE PALM BEACHES")
        self.assertEqual(nl.core_name("P.A."), "PA")   # never strips the whole name

    def test_wildcard_needs_two_characters(self):
        self.assertEqual(nl.name_queries("A"), [("exact", "A")])

    def test_url_has_filters(self):
        url = nl.build_url("ACME*", nl.Practice("Acme", "FL", "Jupiter", "33458"), 10, 20)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["enumeration_type"], ["NPI-2"])
        self.assertEqual(q["version"], ["2.1"])
        self.assertEqual((q["state"], q["city"], q["postal_code"]), (["FL"], ["Jupiter"], ["33458"]))
        self.assertEqual((q["limit"], q["skip"]), (["10"], ["20"]))


class Lookup(unittest.TestCase):
    def test_exact_matches_first_then_starts_with_deduped(self):
        exact = record("1000000004", "ACME CLINIC")
        api = FakeApi({"Acme Clinic": [exact],
                       "ACME CLINIC*": [exact, record("1000000012", "ACME CLINIC, LLC", others=["ACME KIDS"])]})
        found = nl.lookup(nl.Practice("Acme Clinic"), api)
        self.assertEqual([(t, r["number"]) for t, r in found],
                         [("exact", "1000000004"), ("starts with", "1000000012")])

    def test_punctuation_variant_found_by_starts_with(self):
        api = FakeApi({"SUNRISE FAMILY PRACTICE*": [record("1000000020", "SUNRISE FAMILY PRACTICE, P.A.")]})
        found = nl.lookup(nl.Practice("Sunrise Family Practice PA"), api)
        self.assertEqual([(t, r["number"]) for t, r in found], [("starts with", "1000000020")])

    def test_exact_flag_skips_starts_with(self):
        api = FakeApi({"SUNRISE FAMILY PRACTICE*": [record("1000000020", "X")]})
        self.assertEqual(nl.lookup(nl.Practice("Sunrise Family Practice, LLC"), api, wildcard=False), [])
        self.assertEqual(len(api.calls), 1)

    def test_pages_until_max_results_and_skips_second_query_when_full(self):
        many = [record(str(1000000000 + i), f"BIG HEALTH {i}") for i in range(450)]
        api = FakeApi({"Big Health": many})
        found = nl.lookup(nl.Practice("Big Health"), api, max_results=300)
        self.assertEqual(len(found), 300)
        self.assertEqual([c["skip"][0] for c in api.calls], ["0", "200"])

    def test_error_on_one_query_still_uses_the_other(self):
        api = FakeApi({"St. Mary's?": {"Errors": [{"description": "bad character"}]},
                       "ST MARY'S*": [record("1000000038", "ST MARY'S CLINIC")]})
        found = nl.lookup(nl.Practice("St. Mary's?"), api)
        self.assertEqual([r["number"] for _, r in found], ["1000000038"])

    def test_api_error_on_every_query_is_raised(self):
        api = FakeApi({"J": {"Errors": [{"description": "Wildcards require at least two leading characters"}]}})
        with self.assertRaises(nl.ApiError):
            nl.lookup(nl.Practice("J"), api)


class Flatten(unittest.TestCase):
    def test_fields(self):
        row = nl.flatten(record("1000000020", "ACME CLINIC LLC", others=["ACME URGENT CARE", "ACME KIDS"]))
        self.assertEqual(row["npi"], "1000000020")
        self.assertEqual(row["status"], "Active")
        self.assertEqual(row["other_names"], "ACME URGENT CARE; ACME KIDS")
        self.assertEqual(row["primary_taxonomy_code"], "207Q00000X")       # the primary one, not the first
        self.assertEqual(row["primary_license"], "ME000000")
        self.assertEqual(row["location_address"], "100 EXAMPLE ST STE 200")  # LOCATION, not MAILING
        self.assertEqual(row["location_zip"], "33401-1234")
        self.assertEqual(row["mailing_address"], "PO BOX 1")
        self.assertEqual(row["authorized_official"], "JANE EXAMPLE, MD")   # "--" placeholders dropped

    def test_deactivated_and_missing_parts(self):
        row = nl.flatten({"number": "1000000038", "basic": {"status": "D"}})
        self.assertEqual(row["status"], "Deactivated")
        self.assertEqual(row["location_address"], "")
        self.assertEqual(row["primary_taxonomy_code"], "")

    def test_zip_formats(self):
        self.assertEqual(nl.fmt_zip("334011234"), "33401-1234")
        self.assertEqual(nl.fmt_zip("33401"), "33401")
        self.assertEqual(nl.fmt_zip(""), "")


class ReadInput(unittest.TestCase):
    def _write(self, text, suffix):
        f = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_csv_with_optional_columns(self):
        path = self._write("Name,State,City\nAcme Clinic,fl,Jupiter\n\nSunrise Family Practice,,\n", ".csv")
        ps = nl.read_practices(path)
        self.assertEqual([(p.name, p.state, p.city) for p in ps],
                         [("Acme Clinic", "FL", "Jupiter"), ("Sunrise Family Practice", "", "")])

    def test_text_one_name_per_line(self):
        path = self._write("# my list\nAcme Clinic\n\nSunrise Family Practice, LLC\n", ".txt")
        self.assertEqual([p.name for p in nl.read_practices(path)], ["Acme Clinic", "Sunrise Family Practice, LLC"])


class Network(unittest.TestCase):
    def test_retries_on_503_then_succeeds(self):
        calls, waits = [], []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): self.close()

        def opener(req, timeout):
            calls.append(req.full_url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, None)
            return Resp(json.dumps({"result_count": 0, "results": []}).encode())

        fetch = nl.http_fetcher(sleep=waits.append, opener=opener)
        self.assertEqual(fetch("https://example.test/"), {"result_count": 0, "results": []})
        self.assertEqual(len(calls), 3)
        self.assertEqual(waits, [2.0, 4.0])

    def test_does_not_retry_400(self):
        calls = []

        def opener(req, timeout):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)

        with self.assertRaises(urllib.error.HTTPError):
            nl.http_fetcher(sleep=lambda s: None, opener=opener)("https://example.test/")
        self.assertEqual(len(calls), 1)


class EndToEnd(unittest.TestCase):
    def test_run_writes_one_row_per_match_and_a_row_for_misses(self):
        api = FakeApi({
            "Acme Clinic": [record("1000000004", "ACME CLINIC"), record("1000000046", "ACME CLINIC", status="D")],
            "J": {"Errors": [{"description": "Wildcards require at least two leading characters"}]},
        })
        out = io.StringIO()
        stats = nl.run([nl.Practice("Acme Clinic", "FL"), nl.Practice("Nowhere Medical Group"), nl.Practice("J")],
                       out, api, delay=0, log=None)
        rows = list(__import__("csv").DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(stats, {"practices": 3, "matched": 1, "rows": 4})
        self.assertEqual([r["npi"] for r in rows], ["1000000004", "1000000046", "", ""])
        self.assertEqual([r["match_type"] for r in rows], ["exact", "exact", "", ""])
        self.assertEqual(rows[0]["input_state"], "FL")
        self.assertEqual(rows[1]["status"], "Deactivated")
        self.assertEqual(rows[2]["note"], "no match")
        self.assertTrue(rows[3]["note"].startswith("error: Wildcards require"))

    def test_max_results_note(self):
        api = FakeApi({"Big Health": [record(str(1000000000 + i), "BIG HEALTH") for i in range(5)]})
        out = io.StringIO()
        nl.run([nl.Practice("Big Health")], out, api, max_results=2, delay=0, log=None)
        rows = list(__import__("csv").DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["note"], "showing first 2")


if __name__ == "__main__":
    unittest.main()
