"""Evaluate archived matched specialist forecasts locally, without a database."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus_titan.intelligence.specialist_performance import evaluate_specialist_performance
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("Duplicate JSON key")
        result[k] = v
    return result


def _constant(value):
    raise ValueError("Non-finite JSON number")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--adaptive", action="store_true", help="Evaluate fixed walk-forward adaptation policy")
    args = parser.parse_args()
    try:
        with args.plan.open("rb") as stream:
            data = stream.read(16_777_217)
        if len(data) > 16_777_216:
            raise ValueError("Input exceeds 16 MiB")
        evaluate = evaluate_adaptive_specialists if args.adaptive else evaluate_specialist_performance
        report = evaluate(json.loads(data.decode("utf-8"),
                            object_pairs_hook=_unique, parse_constant=_constant))
        print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(f"Specialist performance review rejected: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
