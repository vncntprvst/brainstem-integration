"""
Push subject and session metadata from local JSON files to brainstem.org.

Local data layout (relative to project root):
    docs/subjects/<SUBJECT_ID>.json          - one file per subject
    docs/sessions/<SUBJECT_ID>_<DATE>.json   - one recording-day per file

What each run does
------------------
For every subject JSON:
  - Looks up the subject by name in brainstem.
  - If found -> PATCH with updated fields.
  - If not found -> POST to create it  (requires --strain-id or auto-lookup).

For every session (= one recording inside a session JSON):
  - Looks up the session by name in brainstem.
  - If found -> PATCH with updated fields.
  - If not found -> POST to create it.

Usage
-----
  # Dry-run - preview all changes, nothing is sent
  python push_subject.py --dry-run

  # Push everything (subjects + sessions)
  python push_subject.py

  # Push a single subject and its sessions
  python push_subject.py --subject LO_06

  # Push subjects only (skip sessions)
  python push_subject.py --no-sessions

  # Push sessions only (skip subjects)
  python push_subject.py --no-subjects

  # List projects available in brainstem (to confirm names / IDs)
  python push_subject.py --list-projects

  # List mouse strains available in brainstem (to find the strain UUID)
  python push_subject.py --list-strains [--strain-search C57]

  # Override default docs directories
  python push_subject.py \\
      --subjects-dir /path/to/docs/subjects \\
      --sessions-dir /path/to/docs/sessions

Field mapping
-------------
Subject JSON field     -> Brainstem API field
  subject_id           -> name, subject_identifier
  sex                  -> sex  ("M" / "F" / "U")
  date_of_birth        -> birth_date  (YYYY-MM-DD)
  genotype             -> genotype
  goal                 -> description
  project              -> projects  [project_uuid]
  cage_id, tag, rig,
  experimenter,
  institution          -> extra_fields  (custom key/value)

Session recording field -> Brainstem API field
  session_id            -> name
  date                  -> date_time  (YYYY-MM-DDT00:00:00Z)
  notes                 -> description
  task, to_analyze,
  ephys_processing,
  behavior_processing,
  b_frame_conv, facemap,
  recording_name, rig,
  experimenter,
  institution,
  subject_id            -> extra_fields

Authored by: Vincent Prevosto
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

# ------------------------------------------------------------------------------
# Paths & constants
# ------------------------------------------------------------------------------

BRAINSTEM_BASE_URL = "https://www.brainstem.org"

_SUBJECT_EP  = "/api/private/stem/subject/"
_SESSION_EP  = "/api/private/stem/session/"
_PROJECT_EP  = "/api/private/stem/project/"
_STRAIN_EP   = "/api/private/taxonomies/strain/"

TOKEN_FILE   = Path(__file__).parent / "brainstem-api-workstation-access.txt"
_REPO_ROOT   = Path(__file__).parents[2]
SUBJECTS_DIR = _REPO_ROOT / "docs" / "subjects"
SESSIONS_DIR = _REPO_ROOT / "docs" / "sessions"


# ------------------------------------------------------------------------------
# HTTP helpers
# ------------------------------------------------------------------------------

def _load_token(token_file: Path | None = None) -> str:
    """Read the JWT Bearer token from disk."""
    path = Path(token_file) if token_file else TOKEN_FILE
    if not path.exists():
        raise FileNotFoundError(
            f"API token file not found: {path}\n"
            "Place a valid Bearer token in processing/brainstem_api/brainstem-api-workstation-access.txt"
        )
    return path.read_text().strip()


def _request(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict | None = None,
    base_url: str = BRAINSTEM_BASE_URL,
) -> dict | list:
    """
    Execute a single API request and return the parsed JSON body.

    Raises RuntimeError on HTTP errors.
    """
    full_url = url if url.startswith("http") else base_url + url
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(full_url, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"brainstem API {method} {full_url} -> HTTP {exc.code}: {body_text}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach brainstem.org: {exc.reason}") from exc


def _build_filter_query(filters: dict[str, str]) -> str:
    """
    Build a query string for brainstem's filter syntax without percent-encoding
    the curly braces in filter keys (e.g. ``filter{name}=LO_06``).

    Regular values are still percent-encoded via urllib.parse.quote.
    """
    parts = []
    for key, val in filters.items():
        parts.append(f"{key}={urllib.parse.quote(str(val), safe='')}")
    return "?" + "&".join(parts) if parts else ""


def _get_list(
    endpoint: str,
    token: str,
    filters: dict[str, str] | None = None,
    base_url: str = BRAINSTEM_BASE_URL,
) -> list[dict]:
    """
    GET a list endpoint, following pagination, and return all records.

    ``filters`` keys use brainstem's filter{field} syntax, e.g.
        {"filter{name}": "LO_06"}

    The curly braces are intentionally kept un-encoded in the URL (brainstem
    requires literal braces; urllib.parse.urlencode would percent-encode them).
    """
    query   = _build_filter_query(filters) if filters else ""
    url     = endpoint + query
    records: list[dict] = []

    while url:
        data = _request(url, token=token, method="GET", base_url=base_url)
        # Brainstem may return {"count": N, "next": ..., "results": [...]}
        # or a plain list, or a dict with the plural model name as key.
        if isinstance(data, list):
            records.extend(data)
            break
        # Try "results" (standard DRF pagination), then the plural model key.
        model_key = endpoint.rstrip("/").split("/")[-1] + "s"
        results   = data.get("results") or data.get(model_key) or []
        records.extend(results)
        next_url: str | None = data.get("next")
        url = next_url or ""   # empty string stops the loop

    return records


def _find_by_name(
    endpoint: str,
    name: str,
    token: str,
    base_url: str = BRAINSTEM_BASE_URL,
) -> tuple[str | None, dict | None]:
    """
    Search for a record whose ``name`` field matches exactly.

    Returns (uuid, record_dict) if found, else (None, None).

    Strategy:
      1. Try server-side filter{name}=<name> (fast, avoids full scan).
      2. If the filtered response is empty (filter syntax may vary between
         brainstem versions), fall back to scanning all records.
    """
    # 1. Server-side filter
    records = _get_list(
        endpoint,
        token=token,
        filters={"filter{name}": name},
        base_url=base_url,
    )
    for rec in records:
        if rec.get("name") == name:
            return rec["id"], rec

    # 2. Full scan fallback
    if not records:
        all_records = _get_list(endpoint, token=token, base_url=base_url)
        for rec in all_records:
            if rec.get("name") == name:
                return rec["id"], rec

    return None, None


# ------------------------------------------------------------------------------
# Payload builders
# ------------------------------------------------------------------------------

def _subject_payload(subject_json: dict, project_id: str, strain_id: str | None) -> dict:
    """
    Build a brainstem subject payload from our local JSON format.

    Required brainstem fields for POST: name, projects, strain, sex.
    """
    sid = subject_json.get("subject_id", "")

    extra: dict[str, Any] = {}
    for key in ("goal", "cage_id", "tag", "experimenter", "institution", "rig"):
        val = subject_json.get(key)
        if val:
            extra[key] = val

    payload: dict[str, Any] = {
        "name":               sid,
        "subject_identifier": sid,
        "projects":           [project_id],
        "sex":                subject_json.get("sex", "U"),   # "M"/"F"/"U"
        "genotype":           subject_json.get("genotype", ""),
        "description":        subject_json.get("goal", ""),
        "extra_fields":       extra,
    }

    birth = subject_json.get("date_of_birth")
    if birth:
        payload["birth_date"] = birth          # already "YYYY-MM-DD"

    tag = subject_json.get("tag")
    if tag:
        payload["tags"] = [tag]

    if strain_id:
        payload["strain"] = strain_id

    return payload


def _session_payload(
    session_json: dict,
    recording: dict,
    project_id: str,
) -> dict:
    """
    Build a brainstem session payload for one recording entry.
    """
    date_str = session_json.get("date", "")
    date_time = f"{date_str}T00:00:00Z" if date_str else None

    extra: dict[str, Any] = {"subject_id": session_json.get("subject_id", "")}
    for key in ("experimenter", "institution", "rig"):
        val = session_json.get(key)
        if val:
            extra[key] = val
    for key in ("recording_name", "task", "to_analyze",
                "ephys_processing", "behavior_processing",
                "b_frame_conv", "facemap"):
        val = recording.get(key)
        if val:
            extra[key] = val

    payload: dict[str, Any] = {
        "name":         recording["session_id"],
        "description":  recording.get("notes", ""),
        "projects":     [project_id],
        "extra_fields": extra,
    }
    if date_time:
        payload["date_time"] = date_time

    task = recording.get("task")
    if task:
        payload["tags"] = [task]

    return payload


# ------------------------------------------------------------------------------
# Subject push
# ------------------------------------------------------------------------------

def push_subject(
    subject_json: dict,
    project_id: str,
    token: str,
    strain_id: str | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
    base_url: str = BRAINSTEM_BASE_URL,
) -> str | None:
    """
    Create or update a subject in brainstem.

    Returns the brainstem UUID of the subject, or None on dry-run / skip.
    """
    sid   = subject_json["subject_id"]
    found_id, existing = _find_by_name(_SUBJECT_EP, sid, token, base_url)

    if found_id and not overwrite:
        print(f"[subject] {sid}: already exists ({found_id}) - sending PATCH")
        payload = _subject_payload(subject_json, project_id, strain_id)
        # Remove fields that cannot be PATCH-ed or are read-only
        payload.pop("name", None)
        if dry_run:
            print(f"  DRY-RUN PATCH {_SUBJECT_EP}{found_id}/ <- {json.dumps(payload, indent=4)}")
            return found_id
        _request(f"{_SUBJECT_EP}{found_id}/", token, method="PATCH", payload=payload, base_url=base_url)
        print(f"  [OK] updated")
        return found_id

    if found_id and overwrite:
        print(f"[subject] {sid}: overwriting ({found_id}) - sending PATCH")
        payload = _subject_payload(subject_json, project_id, strain_id)
        payload.pop("name", None)
        if dry_run:
            print(f"  DRY-RUN PATCH {_SUBJECT_EP}{found_id}/ <- {json.dumps(payload, indent=4)}")
            return found_id
        _request(f"{_SUBJECT_EP}{found_id}/", token, method="PATCH", payload=payload, base_url=base_url)
        print(f"  [OK] updated (overwrite)")
        return found_id

    # Not found -> POST
    if not strain_id:
        print(
            f"[subject] {sid}: not found in brainstem - would POST, but --strain-id is required "
            "for new subjects.\n"
            "  Run with --list-strains to find the right UUID, then re-run with --strain-id <UUID>."
        )
        return None

    payload = _subject_payload(subject_json, project_id, strain_id)
    print(f"[subject] {sid}: not found - sending POST")
    if dry_run:
        print(f"  DRY-RUN POST {_SUBJECT_EP} <- {json.dumps(payload, indent=4)}")
        return None
    result = _request(_SUBJECT_EP, token, method="POST", payload=payload, base_url=base_url)
    new_id = result.get("id")
    print(f"  [OK] created  -> {new_id}")
    return new_id


# ------------------------------------------------------------------------------
# Session push
# ------------------------------------------------------------------------------

def push_session(
    session_json: dict,
    recording: dict,
    project_id: str,
    token: str,
    dry_run: bool = False,
    overwrite: bool = False,
    base_url: str = BRAINSTEM_BASE_URL,
) -> str | None:
    """
    Create or update one session (recording) in brainstem.

    Returns the brainstem UUID of the session, or None on dry-run / skip.
    """
    ses_id = recording["session_id"]
    found_id, _ = _find_by_name(_SESSION_EP, ses_id, token, base_url)

    payload = _session_payload(session_json, recording, project_id)

    if found_id and not overwrite:
        print(f"  [session] {ses_id}: already exists ({found_id}) - sending PATCH")
        patch_payload = {k: v for k, v in payload.items() if k != "name"}
        if dry_run:
            print(f"    DRY-RUN PATCH {_SESSION_EP}{found_id}/ <- {json.dumps(patch_payload, indent=6)}")
            return found_id
        _request(f"{_SESSION_EP}{found_id}/", token, method="PATCH", payload=patch_payload, base_url=base_url)
        print(f"    [OK] updated")
        return found_id

    if found_id and overwrite:
        print(f"  [session] {ses_id}: overwriting ({found_id}) - sending PATCH")
        patch_payload = {k: v for k, v in payload.items() if k != "name"}
        if dry_run:
            print(f"    DRY-RUN PATCH {_SESSION_EP}{found_id}/ <- {json.dumps(patch_payload, indent=6)}")
            return found_id
        _request(f"{_SESSION_EP}{found_id}/", token, method="PATCH", payload=patch_payload, base_url=base_url)
        print(f"    [OK] updated (overwrite)")
        return found_id

    # Not found -> POST
    print(f"  [session] {ses_id}: not found - sending POST")
    if dry_run:
        print(f"    DRY-RUN POST {_SESSION_EP} <- {json.dumps(payload, indent=6)}")
        return None
    result = _request(_SESSION_EP, token, method="POST", payload=payload, base_url=base_url)
    new_id = result.get("id")
    print(f"    [OK] created  -> {new_id}")
    return new_id


# ------------------------------------------------------------------------------
# Project / strain helpers
# ------------------------------------------------------------------------------

def find_project_id(
    project_name: str,
    token: str,
    base_url: str = BRAINSTEM_BASE_URL,
) -> str:
    """
    Look up a project by name and return its UUID.

    Raises ValueError if not found.
    """
    proj_id, _ = _find_by_name(_PROJECT_EP, project_name, token, base_url)
    if proj_id is None:
        # Try case-insensitive fallback
        projects = _get_list(_PROJECT_EP, token, base_url=base_url)
        for p in projects:
            if p.get("name", "").lower() == project_name.lower():
                return p["id"]
        available = [p.get("name", "?") for p in projects]
        raise ValueError(
            f"Project '{project_name}' not found in brainstem.\n"
            f"Available projects: {available}\n"
            "Use --project-name to specify the correct name."
        )
    return proj_id


def list_projects(token: str, base_url: str = BRAINSTEM_BASE_URL) -> None:
    """Print all projects accessible with the current token."""
    projects = _get_list(_PROJECT_EP, token, base_url=base_url)
    if not projects:
        print("No projects found.")
        return
    print(f"{'Name':<40}  {'UUID'}")
    print("-" * 80)
    for p in projects:
        print(f"{p.get('name', '?'):<40}  {p.get('id', '?')}")


def list_strains(
    token: str,
    search: str | None = None,
    base_url: str = BRAINSTEM_BASE_URL,
) -> None:
    """Print available strains, optionally filtered by a search string."""
    strains = _get_list(_STRAIN_EP, token, base_url=base_url)
    if search:
        strains = [s for s in strains if search.lower() in s.get("name", "").lower()]
    if not strains:
        print(f"No strains found{f' matching \"{search}\"' if search else ''}.")
        return
    print(f"{'Name':<40}  {'UUID'}")
    print("-" * 80)
    for s in strains:
        print(f"{s.get('name', '?'):<40}  {s.get('id', '?')}")


def _auto_strain_id(
    token: str,
    genotype: str,
    base_url: str = BRAINSTEM_BASE_URL,
) -> str | None:
    """
    Try to find a matching strain UUID from the genotype string.

    Simple heuristic: looks for "C57" or the first word of genotype in strain names.
    Returns the UUID of the first match, or None.
    """
    strains = _get_list(_STRAIN_EP, token, base_url=base_url)
    search_terms = []
    gtype_upper = genotype.upper()
    if "C57" in gtype_upper:
        search_terms.append("C57BL/6J")
        search_terms.append("C57BL/6")
        search_terms.append("C57")
    # Try the genotype string verbatim
    search_terms.append(genotype)

    for term in search_terms:
        for s in strains:
            if term.lower() in s.get("name", "").lower():
                return s["id"]
    return None


# ------------------------------------------------------------------------------
# Main orchestration
# ------------------------------------------------------------------------------

def push_all(
    subjects_dir: Path,
    sessions_dir: Path,
    project_name: str,
    token: str,
    strain_id: str | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
    subject_filter: str | None = None,
    push_subjects: bool = True,
    push_sessions: bool = True,
    base_url: str = BRAINSTEM_BASE_URL,
) -> None:
    """
    Push all (or a filtered subset of) subjects and sessions to brainstem.

    Parameters
    ----------
    subjects_dir : Path
        Directory containing per-subject JSON files (e.g. docs/subjects/).
    sessions_dir : Path
        Directory containing per-day session JSON files (e.g. docs/sessions/).
    project_name : str
        Exact name of the brainstem project to associate subjects/sessions with.
    token : str
        Bearer token for the brainstem API.
    strain_id : str | None
        Brainstem UUID of the mouse strain.  Required for creating new subjects.
        If None and a new subject is encountered, the script tries to auto-detect
        the strain from the genotype field; if that fails, creation is skipped.
    dry_run : bool
        If True, print what would be sent but do not call the API.
    overwrite : bool
        If True, send a PATCH even for records that already exist (replaces fields).
        Existing records are always patched (never re-POSTed); this flag controls
        whether already-in-sync records are still sent an update.
    subject_filter : str | None
        If given, only process subjects whose subject_id matches this string.
    push_subjects : bool
        Whether to push subject records.
    push_sessions : bool
        Whether to push session records.
    base_url : str
        Override the brainstem base URL (useful for testing).
    """
    # -- 1. Look up project ----------------------------------------------------
    print(f"\n{'[DRY RUN] ' if dry_run else ''}Looking up project: {project_name!r}")
    project_id = find_project_id(project_name, token, base_url=base_url)
    print(f"  -> project UUID: {project_id}\n")

    # -- 2. Collect subject JSON files -----------------------------------------
    subject_files = sorted(subjects_dir.glob("*.json"))
    if subject_filter:
        subject_files = [f for f in subject_files if subject_filter in f.stem]
    if not subject_files:
        print(f"No subject JSON files found in {subjects_dir}")

    # -- 3. Push subjects ------------------------------------------------------
    pushed_subjects: dict[str, str] = {}   # subject_id -> brainstem UUID (for info only)

    if push_subjects:
        print(f"-- Subjects ({len(subject_files)}) ----------------------------------")
        for f in subject_files:
            subj = json.loads(f.read_text(encoding="utf-8"))

            # Resolve project name from file if it differs from CLI arg
            proj_name_in_file = subj.get("project", project_name)

            # Auto-detect strain if not supplied
            effective_strain = strain_id
            if effective_strain is None and not dry_run:
                effective_strain = _auto_strain_id(token, subj.get("genotype", ""), base_url)
                if effective_strain:
                    print(f"  auto-detected strain: {effective_strain}")

            try:
                uid = push_subject(
                    subj,
                    project_id=project_id,
                    token=token,
                    strain_id=effective_strain,
                    dry_run=dry_run,
                    overwrite=overwrite,
                    base_url=base_url,
                )
                if uid:
                    pushed_subjects[subj["subject_id"]] = uid
            except RuntimeError as exc:
                print(f"  [ERR] {subj.get('subject_id', f.stem)}: {exc}")

    # -- 4. Collect and push sessions ------------------------------------------
    if push_sessions:
        session_files = sorted(sessions_dir.glob("*.json"))
        if subject_filter:
            session_files = [f for f in session_files if subject_filter in f.stem]

        print(f"\n-- Sessions ({len(session_files)} day-files) -----------------------------")
        for f in session_files:
            sess = json.loads(f.read_text(encoding="utf-8"))
            sid  = sess.get("subject_id", f.stem.split("_")[0])

            # Allow per-session project override
            proj_name_in_file = sess.get("project", project_name)
            if proj_name_in_file != project_name:
                try:
                    effective_project_id = find_project_id(proj_name_in_file, token, base_url)
                except ValueError:
                    print(f"  [WARN] project '{proj_name_in_file}' not found; falling back to '{project_name}'")
                    effective_project_id = project_id
            else:
                effective_project_id = project_id

            print(f"\n[{sid}  {sess.get('date', '?')}]  ({len(sess.get('recordings', []))} recordings)")
            for rec in sess.get("recordings", []):
                try:
                    push_session(
                        sess,
                        rec,
                        project_id=effective_project_id,
                        token=token,
                        dry_run=dry_run,
                        overwrite=overwrite,
                        base_url=base_url,
                    )
                except RuntimeError as exc:
                    print(f"    [ERR] {rec.get('session_id', '?')}: {exc}")

    print("\n-- Done -----------------------------------------------------------------")


# ------------------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Push subject and session metadata to brainstem.org.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # -- Info / listing modes --------------------------------------------------
    info_group = p.add_argument_group("info / listing modes (no push)")
    info_group.add_argument(
        "--list-projects",
        action="store_true",
        help="List projects available in brainstem and exit.",
    )
    info_group.add_argument(
        "--list-strains",
        action="store_true",
        help="List mouse strains available in brainstem and exit.",
    )
    info_group.add_argument(
        "--strain-search",
        default=None,
        metavar="TERM",
        help="Filter --list-strains results to names containing TERM.",
    )

    # -- Data sources ----------------------------------------------------------
    src_group = p.add_argument_group("data sources")
    src_group.add_argument(
        "--subjects-dir",
        type=Path,
        default=SUBJECTS_DIR,
        help=f"Directory with per-subject JSON files (default: {SUBJECTS_DIR}).",
    )
    src_group.add_argument(
        "--sessions-dir",
        type=Path,
        default=SESSIONS_DIR,
        help=f"Directory with per-day session JSON files (default: {SESSIONS_DIR}).",
    )
    src_group.add_argument(
        "--subject",
        default=None,
        metavar="SUBJECT_ID",
        help="Process only this subject (e.g. LO_06).  Filters both subjects and sessions.",
    )

    # -- Push options ----------------------------------------------------------
    push_group = p.add_argument_group("push options")
    push_group.add_argument(
        "--project-name",
        default="Tongue Jaw Oscillators",
        help='Brainstem project name to associate records with (default: "Tongue Jaw Oscillators").',
    )
    push_group.add_argument(
        "--strain-id",
        default=None,
        metavar="UUID",
        help=(
            "Brainstem UUID of the mouse strain (needed when creating new subjects).\n"
            "Run --list-strains to discover available UUIDs."
        ),
    )
    push_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be sent without calling the API.",
    )
    push_group.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-send PATCH even for records that already appear up-to-date.",
    )
    push_group.add_argument(
        "--no-subjects",
        action="store_true",
        help="Skip pushing subject records.",
    )
    push_group.add_argument(
        "--no-sessions",
        action="store_true",
        help="Skip pushing session records.",
    )

    # -- Auth ------------------------------------------------------------------
    auth_group = p.add_argument_group("authentication")
    auth_group.add_argument(
        "--token-file",
        type=Path,
        default=None,
        help=f"Path to JWT token file (default: {TOKEN_FILE}).",
    )

    return p


def main(argv: list[str] | None = None) -> None:
    args   = _build_parser().parse_args(argv)
    token  = _load_token(args.token_file)

    # -- Info modes ------------------------------------------------------------
    if args.list_projects:
        list_projects(token)
        return

    if args.list_strains:
        list_strains(token, search=args.strain_search)
        return

    # -- Push ------------------------------------------------------------------
    push_all(
        subjects_dir   = args.subjects_dir,
        sessions_dir   = args.sessions_dir,
        project_name   = args.project_name,
        token          = token,
        strain_id      = args.strain_id,
        dry_run        = args.dry_run,
        overwrite      = args.overwrite,
        subject_filter = args.subject,
        push_subjects  = not args.no_subjects,
        push_sessions  = not args.no_sessions,
    )


if __name__ == "__main__":
    main()
