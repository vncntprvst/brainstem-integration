# BrainSTEM integration

Tools for synchronizing experimental **notes and metadata** with
[BrainSTEM](https://www.brainstem.org/) (the collaborative electronic lab notebook
developed by Team BCP Oxytocin) via its REST API. Part of the U19 Data Science Core
([U19-data-management-and-processing](https://github.com/vncntprvst/U19-data-management-and-processing)).

Two complementary directions are supported:

- **Push** local subject/session metadata *into* BrainSTEM — keep the notebook in sync
  with the data pipeline (`scripts/push_subject.py`, `scripts/fetch_subject.py`).
- **Export** records *out of* BrainSTEM into NWB files — pull notes via the API and save
  them in NWB (`scripts/export_notes_to_nwb.py`, `scripts/validate_nwb.py`).

Both remain compatible with the spreadsheet-based metadata workflow used elsewhere in the
Core.

## Authentication

You need a BrainSTEM API **JWT Bearer token** (from your BrainSTEM account). The scripts
read it two different ways; **never commit a token** (`.gitignore` excludes `*access*.txt`,
`*token*.txt`, `.env`):

| Script | Token source |
|---|---|
| `push_subject.py`, `fetch_subject.py` | a local text file (e.g. `brainstem-api-access.txt`), path overridable via `--token-file` |
| `export_notes_to_nwb.py` | `BRAINSTEM_API_TOKEN` environment variable |

```bash
# file-based (push/fetch)
echo "<your-jwt-token>" > brainstem-api-access.txt   # gitignored

# env-based (export)
export BRAINSTEM_API_TOKEN="<your-jwt-token>"
```

## Install

```bash
pip install -r requirements.txt
```

The push/fetch scripts use only the Python standard library; `pynwb` and
`brainstem_python_api_tools` are needed for the export scripts and the notebook.

## Usage

### Push metadata to BrainSTEM

Local data layout (one file per subject, one per recording-day):

```
examples/subjects/<SUBJECT_ID>.json
examples/sessions/<SUBJECT_ID>_<DATE>.json
```

See [`examples/`](examples/) for the expected schema.

```bash
# Preview all changes without sending anything
python scripts/push_subject.py --dry-run --subjects-dir examples/subjects --sessions-dir examples/sessions

# Push everything (subjects + sessions)
python scripts/push_subject.py

# A single subject; or list projects / strains to find UUIDs
python scripts/push_subject.py --subject EX_01
python scripts/push_subject.py --list-projects
python scripts/push_subject.py --list-strains --strain-search C57
```

Existing records are updated (PATCH); missing ones are created (POST). Subject/session
JSON fields map to BrainSTEM fields (`subject_id`→name, `sex`, `date_of_birth`→birth_date,
`genotype`, `goal`→description, `rig`/`experimenter`/`institution`→extra_fields, …).

### Fetch a subject from BrainSTEM

```bash
python scripts/fetch_subject.py --subject-id <UUID> --output-dir ./out
```

### Export BrainSTEM records to NWB

```bash
python scripts/export_notes_to_nwb.py --project -o projects.nwb
python scripts/export_notes_to_nwb.py --session -n "Recording Session 1" -o session.nwb
python scripts/validate_nwb.py session.nwb
```

## Notebook

[`notebooks/session_metadata_export.ipynb`](notebooks/session_metadata_export.ipynb) is an
interactive walkthrough of downloading a session and its subject metadata and saving it as
NWB (outputs cleared).

## Provenance

Extracted from the U19 reference projects (Tongue–Jaw Oscillators `processing/brainstem_api`
and `wanglab_nwb/brainSTEM`). Hard-coded project/assay UUIDs in the push script are specific
to those projects and should be replaced with your own (use `--list-projects` /
`--list-strains` to discover them). No credentials are included in this repository.
