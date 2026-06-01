"""Export brainSTEM entities to an NWB file.

This script allows exporting entities from the brainSTEM REST API as DynamicTable
entries inside an NWB file. The script requires a valid API token provided via
``BRAINSTEM_API_TOKEN`` environment variable.

Example usage:
    python export_notes_to_nwb.py --project -o project.nwb
    python export_notes_to_nwb.py --session -n "Recording Session 1" -o session.nwb
    python export_notes_to_nwb.py --subject -i 42 -o subject.nwb
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from typing import Dict, List, Optional

from brainstem_api_tools import BrainstemClient
from pynwb import NWBFile, NWBHDF5IO
# DynamicTable and VectorData may reside in hdmf.common or pynwb.misc
try:
    from hdmf.common import DynamicTable, VectorData  # type: ignore
except ImportError:
    from pynwb.misc import DynamicTable, VectorData  # type: ignore

# Entity type to model mapping
ENTITY_MODEL_MAP = {
    "project": ("stem", "project"),
    "subject": ("stem", "subject"),
    "session": ("stem", "session"),
    "cohort": ("stem", "cohort"),
    "collection": ("stem", "collection"),
    "subjectlog": ("stem", "subjectlog"),
    "behavior": ("module", "behavior"),
    "dataacquisition": ("module", "dataacquisition"),
    "manipulation": ("module", "manipulation"),
    "procedure": ("module", "procedure"),
    "procedurelog": ("module", "procedurelog"),
    "behavioralparadigm": ("personal", "behavioralparadigm"),
    "setup": ("personal", "setup"),
    "datastorage": ("personal", "datastorage"),
    "inventory": ("personal", "inventory"),
    "resource": ("misc", "resource"),
    "taxonomy": ("misc", "taxonomy"),
    "dissemination": ("misc", "dissemination"),
    "user": ("misc", "user"),
    "schema": ("misc", "schema"),
}

# Mapping of API models to their pluralized key in the returned JSON
STEM_KEYS: Dict[str, str] = {
    "subjectlog": "subject_logs",
    "project": "projects",
    "session": "sessions",
    "cohort": "cohorts",
    "collection": "collections",
}

MODULE_KEYS: Dict[str, str] = {
    "behavior": "behaviors",
    "consumablestock": "consumable stocks",
    "dataacquisition": "data_acquisitions",
    "equipment": "equipment",
    "manipulation": "manipulations",
    "procedure": "procedures",
    "procedurelog": "procedure_logs",
    "subjectlog": "subject_logs",
}

PA_KEYS: Dict[str, str] = {
    "behavioralparadigm": "behavioral_paradigms",
    "datastorage": "data_storages",
    "inventory": "inventories",
    "setup": "setups",
}

MISC_KEYS: Dict[str, str] = {
    "resource": "resources",
    "taxonomy": "taxonomies",
    "dissemination": "disseminations",
    "user": "users",
    "schema": "schemas",
}

CATEGORY_MAP: Dict[str, Dict[str, str]] = {
    "stem": STEM_KEYS,
    "module": MODULE_KEYS,
    "personal": PA_KEYS,
    "misc": MISC_KEYS,
}


def fetch_items(
    client: BrainstemClient, 
    model: str, 
    category: str, 
    name: Optional[str] = None,
    id: Optional[str] = None
) -> List[dict]:
    """Return a list of items for the given model and category.
    
    Args:
        client: BrainstemClient instance
        model: The model name to fetch
        category: The category of the model
        name: Optional name to filter by
        id: Optional ID to filter by
    
    Returns:
        List of items matching the criteria
    """
    response = client.load_model(model)
    data = response.json()
    key = CATEGORY_MAP[category].get(model, model + "s")
    items = data.get(key, [])
    
    # Filter by name or id if provided
    if name:
        items = [item for item in items if item.get("name") == name]
    if id:
        items = [item for item in items if item.get("id") == id]
        
    return items


def build_nwb(model: str, items: List[dict]) -> NWBFile:
    """Create an NWBFile with a DynamicTable populated from the items."""
    nwbfile = NWBFile(
        session_description=f"brainSTEM {model} export",
        identifier=f"brainstem-{model}-{datetime.utcnow().isoformat()}",
        session_start_time=datetime.utcnow(),
    )

    table = DynamicTable(
        name=f"{model}_records",
        description=f"{model} records imported from brainSTEM",
        columns=[
            VectorData(name="entity_id", data=[], description="Unique ID for each record from brainSTEM"),
            VectorData(name="record_name", data=[], description="Name of the record"),
            VectorData(name="record_description", data=[], description="Description of the record"),
            VectorData(name="notes", data=[], description="Notes associated with the record"),
        ],
    )
    # Remove the description attribute to avoid write-time conflicts with the built-in description column
    table.description = None

    for item in items:
        table.add_row(
            entity_id=item.get("id"),
            record_name=item.get("record_name", ""),
            record_description=item.get("record_description", ""),
            notes=item.get("notes") or item.get("note", ""),
        )

    mod = nwbfile.create_processing_module(
        name="brainstem", description="Data imported from brainSTEM"
    )
    mod.add(table)
    return nwbfile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    
    # Create a group for entity types (only one can be chosen)
    entity_group = parser.add_mutually_exclusive_group(required=True)
    for entity in ENTITY_MODEL_MAP:
        entity_group.add_argument(
            f"--{entity}", 
            action="store_true",
            help=f"Export {entity} data"
        )
    
    # Filter options
    filter_group = parser.add_mutually_exclusive_group()
    filter_group.add_argument(
        "-n", "--name",
        help="Filter by name"
    )
    filter_group.add_argument(
        "-i", "--id",
        help="Filter by ID"
    )
    
    # Output file path
    parser.add_argument(
        "-o", "--output",
        required=True,
        help="Path to output NWB file"
    )
    
    # Verbosity flag
    parser.add_argument(
        "-v", "--verbose", 
        action="store_true",
        help="Increase output verbosity"
    )
    
    args = parser.parse_args()
    
    # Determine which entity type was selected
    selected_entity = None
    for entity in ENTITY_MODEL_MAP:
        if getattr(args, entity, False):
            selected_entity = entity
            break
    
    if selected_entity is None:
        parser.error("No entity type specified")
    
    # Get category and model
    category, model = ENTITY_MODEL_MAP[selected_entity]
    
    token = os.environ.get("BRAINSTEM_API_TOKEN")
    if not token:
        raise SystemExit("BRAINSTEM_API_TOKEN environment variable not set")

    if args.verbose:
        print(f"Connecting to brainSTEM API...")
    
    client = BrainstemClient(token=token)
    
    if args.verbose:
        print(f"Fetching {selected_entity} data...")
    
    items = fetch_items(
        client, 
        model, 
        category, 
        name=args.name, 
        id=args.id
    )
    
    if not items:
        print(f"No {selected_entity} items found matching the criteria.")
        return
    
    if args.verbose:
        print(f"Found {len(items)} {selected_entity} items.")
        print(f"Building NWB file...")
    
    nwbfile = build_nwb(model, items)

    if args.verbose:
        print(f"Writing NWB file to {args.output}...")
    
    with NWBHDF5IO(args.output, "w") as io:
        io.write(nwbfile)
    
    print(f"Successfully exported {len(items)} {selected_entity} items to {args.output}")


if __name__ == "__main__":
    main()
