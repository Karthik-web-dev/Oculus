"""Compare incremental execution, detection parity, and claim eligibility from a JSON fixture."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from oculus.incremental import score_incremental


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON containing full/incremental case, finding, and deployment data")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("comparison input must be a JSON object")
        result = score_incremental(payload)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
