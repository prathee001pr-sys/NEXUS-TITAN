"""Owner CLI; offline audit by default, explicit confirmation for data acquisition."""
import getpass
import json
from pathlib import Path
import sys
import warnings

from nexus_titan.data.dhan_history_batch import audit,expand


def main():
    root=Path.home()/"titan-research"/"history286"
    try:
        if sys.argv[1:]==["--audit"]:
            result=audit(root)
        elif sys.argv[1:]==["--collect"] and sys.stdin.isatty():
            if input("Collect 84 calendar days of index history, up to 6 read requests. Type HISTORY > ")!="HISTORY":
                return 1
            with warnings.catch_warnings():
                warnings.simplefilter("error",getpass.GetPassWarning)
                client=getpass.getpass("Dhan client ID (hidden) > ").strip()
                token=getpass.getpass("Dhan token (hidden) > ").strip()
            result=expand(root,client,token,authorized=True)
        else:
            print("Use --audit or --collect")
            return 1
        print(json.dumps(result,sort_keys=True,allow_nan=False))
        print("TITAN 289 | historical research only | 0 broker orders")
        return 0 if result["status"]=="PASS" else 2
    except (Exception,KeyboardInterrupt):
        print("TITAN 289 | audit or collection blocked | no broker orders")
        return 1
