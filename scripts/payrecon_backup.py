"""Create and verify an online PayRecon SQLite backup in a new directory."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from time import perf_counter


def inspect(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("SQLite integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite foreign-key check failed")
        raw_count=0
        for expected,raw in db.execute("SELECT hash,raw FROM files"):
            if hashlib.sha256(raw).hexdigest()!=expected:
                raise ValueError("Source file digest does not match the journal")
            raw_count+=1
        return {"files":raw_count,"cases":db.execute("SELECT count(*) FROM cases").fetchone()[0],
                "runs":db.execute("SELECT count(*) FROM runs").fetchone()[0],
                "turns":db.execute("SELECT count(*) FROM case_turns").fetchone()[0]}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def create(source, destination):
    source=source.resolve(strict=True)
    if source.suffix!=".sqlite3":
        raise ValueError("Select a PayRecon SQLite file")
    destination.mkdir(parents=True,exist_ok=False)
    start=perf_counter()
    copy=(destination/"ledger.sqlite3").resolve()
    with (destination/"ledger.sqlite3").open("xb"):
        pass
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as original:
        with closing(sqlite3.connect(copy)) as backup:
            original.backup(backup)
    result={"sha256":digest(copy),"verified":inspect(copy),"seconds":round(perf_counter()-start,4)}
    with (destination/"manifest.json").open("x",encoding="utf8") as stream:
        json.dump(result,stream,indent=2)
    return result


def restore(source, destination):
    start=perf_counter()
    manifest=json.loads((source/"manifest.json").read_text(encoding="utf8"))
    original=(source/"ledger.sqlite3").resolve(strict=True)
    if digest(original)!=manifest["sha256"]:
        raise ValueError("Backup file digest mismatch")
    result=create(original,destination)
    if result["verified"]!=manifest["verified"]:
        raise ValueError("Restore record counts do not match")
    return {**result,"restore_seconds":round(perf_counter()-start,4)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=["backup","restore"])
    parser.add_argument("source",type=Path)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    operation=create if args.operation=="backup" else restore
    print(json.dumps(operation(args.source,args.destination)))


if __name__=="__main__":
    main()
