"""Owner-invoked market data survey. No journal writes or strategy changes."""
import getpass
import json
import sys
import warnings

from nexus_titan.data.dhan_intelligence import survey


def main():
    if not sys.stdin.isatty():
        print("Interactive terminal required.")
        return 1
    try:
        if input("Read-only market data survey (up to 10 requests). Type DATA > ") != "DATA":
            return 1
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            client = getpass.getpass("Dhan client ID (hidden) > ").strip()
            token = getpass.getpass("Dhan token (hidden) > ").strip()
        print("Checking data access. No orders; allow about one minute.",flush=True)
        result = survey(client,token,authorized=True)
        print(json.dumps(result,sort_keys=True,allow_nan=False))
        print("TITAN 285 | capability survey | no promotion | 0 broker orders")
        return 0 if all(v["status"]=="PASS_SCHEMA" for v in result["results"].values()) else 2
    except (Exception,KeyboardInterrupt):
        print("TITAN 285 | survey blocked | no broker orders")
        return 1


if __name__ == "__main__":
    sys.exit(main())
