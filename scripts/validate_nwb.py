"""Validate an NWB file using PyNWB, NWBInspector, and DANDI."""

import argparse
import subprocess
from pathlib import Path

from pynwb import validate, NWBHDF5IO


def validate_pynwb(path: Path) -> None:
    # Open the NWB file and validate using the IO object
    with NWBHDF5IO(str(path), 'r') as io_r:
        errors = validate(io=io_r)
    if errors:
        print("PyNWB validation errors:")
        for err in errors:
            print(err)
    else:
        print("PyNWB validation passed")


def validate_nwbinspector(path: Path) -> None:
    print("Running nwbinspector...")
    subprocess.run(["nwbinspector", str(path)], check=False)


def validate_dandi(path: Path) -> None:
    print("Running dandi validate...")
    subprocess.run(["dandi", "validate", str(path)], check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Path to NWB file")
    args = parser.parse_args()
    file_path = Path(args.path)

    validate_pynwb(file_path)
    validate_nwbinspector(file_path)
    validate_dandi(file_path)


if __name__ == "__main__":
    main()
