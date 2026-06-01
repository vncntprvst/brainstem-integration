"""
Fetch subject metadata from the brainstem.org API and save as JSON.

Usage
-----
As a script:
    python fetch_subject.py --subject-id af011e8f-9148-4d55-8b42-582db06dd06d \
        --output-dir /orcd/scratch/bcs/002/Vincent/TJO_optotag_06/

As a module:
    from processing.brainstem_api.fetch_subject import fetch_subject_json
    data = fetch_subject_json("af011e8f-9148-4d55-8b42-582db06dd06d")

API token is read from:
    processing/brainstem_api/brainstem-api-engaging-access.txt

Known subject IDs:
    TJO_optotag_06: af011e8f-9148-4d55-8b42-582db06dd06d
    TJO_optotag_07: 06111dae-1dfa-47ed-9656-87143be45000
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import urllib.error
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────────────

BRAINSTEM_BASE_URL = "https://www.brainstem.org"
SUBJECT_ENDPOINT = "/api/private/stem/subject/{subject_id}/"

TOKEN_FILE = Path(__file__).parent / "brainstem-api-engaging-access.txt"

KNOWN_SUBJECTS = {
    "TJO_optotag_06": "af011e8f-9148-4d55-8b42-582db06dd06d",
    "TJO_optotag_07": "06111dae-1dfa-47ed-9656-87143be45000",
}


# ──────────────────────────────────────────────────────────────────────────────
# Core API function
# ──────────────────────────────────────────────────────────────────────────────

def _load_token(token_file: Path | None = None) -> str:
    """Read the JWT Bearer token from disk."""
    path = Path(token_file) if token_file else TOKEN_FILE
    if not path.exists():
        raise FileNotFoundError(
            f"API token file not found: {path}\n"
            "Place a valid Bearer token in processing/brainstem_api/brainstem-api-engaging-access.txt"
        )
    return path.read_text().strip()


def fetch_subject_json(
    subject_id: str,
    token: str | None = None,
    token_file: Path | None = None,
    base_url: str = BRAINSTEM_BASE_URL,
) -> dict:
    """
    Fetch subject metadata from brainstem.org.

    Parameters
    ----------
    subject_id : str
        UUID of the subject (see KNOWN_SUBJECTS for TJO_optotag subjects).
    token : str, optional
        JWT Bearer token. If None, read from TOKEN_FILE.
    token_file : Path, optional
        Override path to token file.
    base_url : str
        Base URL for the brainstem API (default: https://www.brainstem.org).

    Returns
    -------
    dict  – parsed JSON response from the API.
    """
    if token is None:
        token = _load_token(token_file)

    url = base_url + SUBJECT_ENDPOINT.format(subject_id=subject_id)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"brainstem API returned HTTP {exc.code} for subject {subject_id}: {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not reach brainstem.org: {exc.reason}"
        ) from exc


def fetch_and_save_subject(
    subject_id: str,
    output_dir: Path | str,
    filename: str | None = None,
    token: str | None = None,
    token_file: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """
    Fetch subject JSON from brainstem.org and write it to disk.

    Parameters
    ----------
    subject_id : str
        UUID of the subject.
    output_dir : str or Path
        Directory where the JSON file will be saved.
    filename : str, optional
        Output filename.  Defaults to ``<subject_name>.json`` if the name
        can be parsed from the response, else ``subject_<uuid>.json``.
    token, token_file : str / Path, optional
        API credentials (see fetch_subject_json).
    overwrite : bool
        If False (default), skip if the file already exists.

    Returns
    -------
    Path  – path to the saved JSON file.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    data = fetch_subject_json(subject_id, token=token, token_file=token_file)

    if filename is None:
        name = data.get("subject", {}).get("name") or f"subject_{subject_id}"
        filename = f"{name}.json"

    out_path = output_dir / filename
    if out_path.exists() and not overwrite:
        print(f"File already exists (use --overwrite to replace): {out_path}")
        return out_path

    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    print(f"Saved subject JSON to: {out_path}")
    return out_path


# ──────────────────────────────────────────────────────────────────────────────
# HTML description parser
# ──────────────────────────────────────────────────────────────────────────────

def parse_description_text(html_description: str) -> str:
    """
    Strip HTML tags from a brainstem subject description field.

    Returns plain-text recording notes.
    """
    try:
        from html.parser import HTMLParser

        class _StripHTMLParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self._text_parts: list[str] = []
                self._current_tag: str = ""

            def handle_starttag(self, tag, attrs):
                self._current_tag = tag
                if tag in ("li", "p"):
                    self._text_parts.append("\n")

            def handle_data(self, data):
                self._text_parts.append(data)

            def get_text(self):
                return "".join(self._text_parts).strip()

        parser = _StripHTMLParser()
        parser.feed(html_description)
        return parser.get_text()
    except Exception:
        # Fallback: crude tag stripping
        import re
        return re.sub(r"<[^>]+>", "", html_description).strip()


def print_subject_notes(subject_data: dict) -> None:
    """Pretty-print recording notes from a fetched subject dict."""
    subj = subject_data.get("subject", subject_data)
    name = subj.get("name", "Unknown")
    description_html = subj.get("description", "")
    print(f"\n=== {name} ===")
    print(parse_description_text(description_html))
    print()


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Fetch subject metadata from brainstem.org and save as JSON."
    )
    id_group = p.add_mutually_exclusive_group(required=True)
    id_group.add_argument(
        "--subject-id",
        help="UUID of the subject (e.g. af011e8f-9148-4d55-8b42-582db06dd06d).",
    )
    id_group.add_argument(
        "--subject-name",
        choices=list(KNOWN_SUBJECTS.keys()),
        help="Known subject name (resolves to UUID automatically).",
    )
    p.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="Directory to save the JSON file.",
    )
    p.add_argument(
        "--filename",
        default=None,
        help="Output filename override (default: <subject_name>.json).",
    )
    p.add_argument(
        "--token-file",
        default=None,
        type=Path,
        help=f"Path to JWT token file (default: {TOKEN_FILE}).",
    )
    p.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing file.",
    )
    p.add_argument(
        "--print-notes",
        action="store_true",
        help="Print the parsed recording notes to stdout after saving.",
    )
    return p


def main(argv=None):
    args = _build_parser().parse_args(argv)

    subject_id = args.subject_id
    if subject_id is None:
        subject_id = KNOWN_SUBJECTS[args.subject_name]

    out = fetch_and_save_subject(
        subject_id=subject_id,
        output_dir=args.output_dir,
        filename=args.filename,
        token_file=args.token_file,
        overwrite=args.overwrite,
    )

    if args.print_notes:
        data = json.loads(out.read_text())
        print_subject_notes(data)


if __name__ == "__main__":
    main()
