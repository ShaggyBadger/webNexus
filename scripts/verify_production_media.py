"""Verify a staged media copy against its source and imported database references."""

import argparse
import sys
from pathlib import Path

if __package__:
    from .media_manifest import scan_media
    from .transfer_media import load_references, verify_references, write_report
else:
    from media_manifest import scan_media
    from transfer_media import load_references, verify_references, write_report


def verify_copy(
    source: Path, destination: Path, references: Path, report: Path
) -> None:
    source_root, destination_root = source.resolve(), destination.resolve()
    if (
        source_root == destination_root
        or source_root in destination_root.parents
        or destination_root in source_root.parents
    ):
        raise ValueError("The source and staged media trees must be separate.")
    report_path = report.resolve()
    if any(
        root == report_path or root in report_path.parents
        for root in (source_root, destination_root)
    ):
        raise ValueError("The report must be outside both media trees.")

    source_manifest = scan_media(source)
    missing = verify_references(load_references(references), source_manifest)
    if scan_media(destination) != source_manifest:
        raise ValueError("The staged media does not match the source media.")
    if scan_media(source) != source_manifest:
        raise ValueError("The source media changed during verification.")
    write_report(report, source_manifest, missing)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--references", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        verify_copy(args.source, args.destination, args.references, args.report)
    except (OSError, ValueError):
        sys.exit(
            "Media verification failed. Check tree differences, safe paths, "
            "database checksums, and whether files changed during the scan."
        )


if __name__ == "__main__":
    main()
