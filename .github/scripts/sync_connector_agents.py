"""Copy the shared agent guide into a connector checkout."""

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Root of the connector checkout")
    parser.add_argument(
        "--previous", type=Path, help="Exact copy of the previously distributed guide"
    )
    args = parser.parse_args()

    checkout = args.checkout
    if not (checkout / ".git").exists():
        parser.error(f"{checkout} is not a Git checkout root")

    destination = checkout / "AGENTS.md"
    local_guides = (checkout / "AGENTS.override.md", checkout / ".github" / "AGENTS.md")
    if destination.is_symlink() or any(path.exists() or path.is_symlink() for path in local_guides):
        print(f"Skipped {checkout}: local agent instructions exist")
        return

    canonical = Path(__file__).resolve().parents[1] / "AGENTS.md"
    guide = canonical.read_bytes()
    if destination.exists():
        if not destination.is_file():
            print(f"Skipped {checkout}: AGENTS.md is not a regular file")
            return
        current = destination.read_bytes()
        if current == guide:
            print(f"Current {destination}")
            return
        if args.previous is None or current != args.previous.read_bytes():
            print(f"Skipped {checkout}: local AGENTS.md differs from the shared guide")
            return
        destination.write_bytes(guide)
    else:
        with destination.open("xb") as output:
            output.write(guide)

    print(f"Synced {destination}")


if __name__ == "__main__":
    main()
