"""Audit the original P3 logs and rerun the deterministic arms on the unchanged inputs."""

from collections import Counter
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from phase3 import run_trial
from phase3_fixtures import cases, digest
from phase3_report import RESULTS, citations, load_trials, score, summarize


def main():
    protocol=json.loads((RESULTS/"phase3-protocol.json").read_text(encoding="utf8"))
    archived=load_trials(RESULTS/"phase3-heldout.jsonl","heldout",protocol)
    assert summarize(archived,protocol)==json.loads((RESULTS/"phase3-summary.json").read_text(encoding="utf8"))
    samples,gold=cases("heldout")
    expected={row["id"]:row for row in gold}
    results=Counter()
    for sample in samples:
        for arm in ("rules","fixed"):
            with TemporaryDirectory(prefix="payrecon-frozen-") as root:
                trial=run_trial(root,sample,arm)
            scored=score(trial,expected[sample["id"]],citations(sample))
            assert not scored["false_confirmation"],(arm,sample["id"])
            results[arm]+=scored["joint"]
    output={"protocol":digest(protocol),"archived_trials":len(archived),"cases":len(samples),
            "rerun_strict":dict(results)}
    print(json.dumps(output),flush=True)
    if any(results[arm]!=len(samples) for arm in ("fixed","rules")):
        raise SystemExit(1)


if __name__=="__main__":
    main()
