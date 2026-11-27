# npi-bulk-lookup

Give it a list of practice names and it returns everything the CMS NPI Registry has on file for each one: NPI, legal and "doing business as" names, status, primary taxonomy and license, practice location, mailing address and authorized official. The output is one CSV you can open in Excel.

I built it for provider-data work. Credentialing, payer enrollment and network management teams constantly need to confirm a practice's NPI and the address and taxonomy it registered, and the registry website only looks up one name at a time.

- Python 3.9+, standard library only (nothing to install)
- Uses the public [NPPES NPI Registry API](https://npiregistry.cms.hhs.gov/api-page) (v2.1), which needs no key
- 19 unit tests that run offline against made-up registry records

## Quick start

```
python npi_lookup.py example_practices.csv -o results.csv
```

```
Jupiter Medical Center Pavilion, Inc.: 3 match(es)
Cleveland Clinic Florida: 9 match(es)
Mayo Clinic: 13 match(es)
Nonexistent Example Practice LLC: 0 match(es) no match
Done: 3 of 4 names matched, 26 rows written.
```

## Input

Either a CSV with a `name` column and optional `state`, `city` and `postal_code` columns:

```
name,state,city
"Jupiter Medical Center Pavilion, Inc.",FL,
Mayo Clinic,FL,Jacksonville
```

or a plain text file with one practice name per line (lines starting with `#` are skipped). Adding a state or city keeps common names like "Family Practice" from returning hundreds of matches. Use `--state FL` to apply one state to every name that doesn't have one.

## Output

One row per registry match. Names with no match still get a row, so nothing on your list disappears.

| Column | What it holds |
|---|---|
| `input_name`, `input_state`, `input_city` | What you searched for |
| `match_count`, `match_type` | Matches for this name; `exact` or `starts with` (see below) |
| `npi`, `organization_name`, `other_names` | NPI, legal name, DBA and other names |
| `status`, `enumeration_date`, `last_updated` | Active or Deactivated, and registry dates |
| `organizational_subpart`, `parent_organization` | Whether the NPI is a subpart, and its parent |
| `primary_taxonomy_code`, `primary_taxonomy_desc` | The taxonomy marked primary (for example 207Q00000X, Family Medicine) |
| `primary_license`, `primary_license_state` | License number reported with that taxonomy |
| `location_*`, `mailing_*` | Practice location and mailing address, phone, ZIP+4 |
| `authorized_official`, `authorized_official_title` | Person who signed the NPI application |
| `note` | `no match`, an API error, or `showing first N` when a name hit the limit |

## How matching works

The registry matches organization names exactly, punctuation included. "SUNRISE FAMILY PRACTICE, P.A." and "Sunrise Family Practice PA" are different names to it. It also matches DBA names, not only legal names. So for each name the tool runs two searches:

1. **exact:** the name as you typed it.
2. **starts with:** the name in capitals with punctuation and trailing words like LLC, INC, P.A. or M.D. removed, plus a wildcard. "Smith & Jones, M.D., P.A." becomes `SMITH & JONES*`.

Results are merged by NPI, exact matches first, and each row says which search found it. Use `--exact` to skip the second search.

Punctuation inside a name still matters to the registry (`ST. MARY'S` vs `ST MARYS`), so if a name you expect comes back empty, try another spelling.

## Options

```
python npi_lookup.py INPUT [-o OUTPUT] [--state ST] [--max-results N] [--exact] [--delay SECONDS]
```

- `--max-results` (default 50): the most matches kept per name. The API returns 200 per page and won't page past 1,200 results.
- `--delay` (default 0.3): pause between names, to go easy on a free public API. The tool also retries 429 and 5xx responses with backoff.

## Tests

```
python -m unittest -v
```

The tests use a fake API with fictional practices and NPIs, so they never touch the network. They cover the search strings, the exact + starts-with merge, paging, API error responses, retries, input parsing and the CSV columns.

## Notes

- Only organization NPIs (type 2) are searched. Individual providers (type 1) are a possible next step.
- Registry data is public and self-reported by providers. Check anything important against the source.
- Not affiliated with CMS.

## License

MIT
