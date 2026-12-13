"""Run the frozen PayRecon study against one dedicated loopback model process."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from score import aggregate, compare, grade

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
WINDOWS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sha(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def study(folder=HERE):
    protocol = json.loads((folder / "protocol.json").read_bytes())
    inputs = (folder / "inputs.json").read_bytes()
    gold = (folder / "gold.json").read_bytes()
    if (sha(inputs) != protocol["fixtures"]["inputs_sha256"] or sha(gold) != protocol["fixtures"]["gold_sha256"]):
        raise ValueError("Fixture or judgment data differs from the frozen protocol")
    cases = {case["id"]: case for case in json.loads(inputs)}
    expected = json.loads(gold)
    if len(cases) != protocol["fixtures"]["cases"] or cases.keys() != expected.keys():
        raise ValueError("The frozen case roster and gold differ")
    if sum(len(case["turns"]) for case in cases.values()) != protocol["fixtures"]["turns"]:
        raise ValueError("The frozen turn count differs")
    return protocol, cases, expected


def schedule(protocol, cases, arms):
    rng = random.Random(protocol["seed"])
    for repeat in range(1, 1 + max(arm["repeats"] for arm in arms.values())):
        order = list(cases)
        rng.shuffle(order)
        for case in order:
            methods = [name for name, arm in arms.items()
                       if repeat <= arm["repeats"] and case in arm.get("cases", cases)]
            rng.shuffle(methods)
            for method in methods:
                yield {"case": case, "arm": method, "repeat": repeat}


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked_sources(api, commit):
    paths = ("internal/payrecon/followup.py", "internal/payrecon/followup_state.py",
             "internal/payrecon/followup_tools.py", "internal/payrecon/reconcile.py",
             "internal/payrecon/routing.py", "internal/payrecon/store.py", "internal/payrecon/workday.py",
             "internal/payrecon/settlement_calendar.py",
             "internal/core/language_model/providers/openai/chat.py")
    hashes = {}
    for relative in paths:
        path = api / relative
        if not path.exists():
            if relative.endswith(("routing.py", "settlement_calendar.py")):
                continue
            raise FileNotFoundError(path)
        reference = subprocess.check_output(["git", "show", f"{commit}:api/{relative}"], cwd=REPO)
        digest = sha(path.read_bytes())
        if digest != sha(reference):
            raise ValueError(f"{relative} differs from frozen source {commit[:7]}")
        hashes[relative] = digest
    return {"commit": commit, "sources": hashes}


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


@contextmanager
def model_server(server, weights, config, folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    if file_digest(weights) != config["weights_sha256"]:
        raise ValueError("The local model is different from the frozen model")
    version = subprocess.run([str(server), "--version"], cwd=server.parent, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, check=True, timeout=15).stdout.strip()
    cmd = [str(server), "-m", str(weights), "--host", "127.0.0.1", "--port", str(port),
           "--alias", config["alias"], "-c", str(config["context"]), "-np", str(config["slots"]),
           "-t", str(config["threads"]), "-ngl", "0", "--jinja", "--no-webui", "--no-slots"]
    with (folder / "llama.log").open("x", encoding="utf-8") as log:
        process = subprocess.Popen(cmd, cwd=server.parent, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=WINDOWS_FLAGS)
        try:
            opener = build_opener(ProxyHandler({}))
            health = f"http://127.0.0.1:{port}/health"
            started = monotonic()
            while monotonic() - started < 120:
                if process.poll() is not None:
                    raise RuntimeError("Dedicated llama.cpp process exited before becoming ready")
                try:
                    with opener.open(health, timeout=2) as response:
                        if json.load(response)["status"] == "ok":
                            break
                except (URLError, TimeoutError):
                    sleep(.5)
            else:
                raise TimeoutError("Dedicated loopback model did not become ready within 120 seconds")
            warm = {"model": config["alias"], "temperature": 0, "max_tokens": 4,
                    "messages": [{"role": "user", "content": "Reply OK."}]}
            load_seconds = monotonic() - started
            started = monotonic()
            request = Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                              data=json.dumps(warm).encode("utf-8"), headers={"Content-Type": "application/json"})
            with opener.open(request, timeout=35) as response:
                if not json.load(response).get("choices"):
                    raise RuntimeError("Dedicated model did not complete the warmup")
            yield port, {"version": version, "server_sha256": file_digest(server),
                         "load_seconds": round(load_seconds, 3), "warmup_seconds": round(monotonic() - started, 3)}
        finally:
            stop(process)


class Worker:
    def __init__(self, api, port, log):
        env = {**os.environ, "PYTHONPATH": str(api), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
               "OPENAI_BASE_URL": "http://127.0.0.1:9/v1"}
        self.process = subprocess.Popen([sys.executable, "-B", "-u", str(HERE / "worker.py"), str(port)],
                                        cwd=api.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, encoding="utf-8", env=env, creationflags=WINDOWS_FLAGS)
        try:
            response = self.read()
            if not response.get("ready") or Path(response["api"]).resolve() != api:
                raise RuntimeError("Worker is not executing the intended source tree")
        except Exception:
            self.close()
            raise

    def read(self):
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Benchmark worker closed its result stream; see its log")
        return json.loads(line)

    def execute(self, request):
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        return self.read()

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            stop(self.process)
        self.process.stdout.close()


def summarize(rows):
    names = dict.fromkeys(row["arm"] for row in rows)
    trials = {name: aggregate([row for row in rows if row["arm"] == name]) for name in names}
    paired = {f"{left}_vs_{right}": compare(trials[left], trials[right]) for left, right in
              [("B4", "B0"), ("B4", "B1"), ("B4", "B2"), ("B4", "B3"),
               ("B4", "A-completion"), ("B4", "A-history")] if left in trials and right in trials}
    return {"results": trials, "paired_all_repeats": paired}


def write_json(path, payload):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--legacy", type=Path)
    parser.add_argument("--llama-server", type=Path)
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--offline", action="store_true", help="Run only the deterministic B1 and B2 arms")
    parser.add_argument("--rescore", type=Path, help="Rebuild a summary from recorded traces without a model")
    parser.add_argument("--extended", action="store_true", help="Use the frozen 90-case protocol")
    args = parser.parse_args()
    folder = HERE / "extended" / "frozen" if args.extended else HERE
    protocol, cases, expected = study(folder)
    if not (args.offline or args.rescore) and not all((args.legacy, args.llama_server, args.weights)):
        parser.error("Live comparison requires the frozen legacy tree, llama-server and local GGUF file")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if args.rescore:
        with args.rescore.open(encoding="utf-8") as stream:
            rows = [json.loads(line) for line in stream]
        for row in rows:
            verified = grade(row, expected[row["case"]])
            if row["grade"] != verified:
                raise ValueError(f"Recorded grade differs for {row['case']} {row['arm']} repeat {row['repeat']}")
        write_json(out / "summary.json", summarize(rows))
        return

    arms = {name: arm for name, arm in protocol["arms"].items() if not args.offline or name in ("B1", "B2")}
    source = {"current": (REPO / "api").resolve()}
    if not args.offline:
        source["legacy"] = (args.legacy / "api").resolve(strict=True)
    roster = list(schedule(protocol, cases, arms))
    config = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(), "system": platform.platform(), "logical_cpus": os.cpu_count(),
        "protocol_sha256": sha((folder / "protocol.json").read_bytes()),
        "sources": {name: checked_sources(api, protocol["source"][name]) for name, api in source.items()},
        "harness": {name: sha((HERE / name).read_bytes()) for name in ("run.py", "worker.py", "score.py")},
    }
    write_json(out / "schedule.json", roster)
    rows = []
    with ExitStack() as stack:
        port = 0
        if not args.offline:
            port, active = stack.enter_context(model_server(args.llama_server.resolve(strict=True),
                                                            args.weights.resolve(strict=True), protocol["model"], out))
            config["model"] = {**protocol["model"], **active}
        write_json(out / "run.json", config)
        workers = {}
        for name, api in source.items():
            log = stack.enter_context((out / f"worker-{name}.log").open("x", encoding="utf-8"))
            workers[name] = Worker(api, port, log)
            stack.callback(workers[name].close)
        with (out / "traces.jsonl").open("x", encoding="utf-8", newline="\n") as traces:
            for ordinal, entry in enumerate(roster, 1):
                case, arm = entry["case"], entry["arm"]
                trace = workers[arms[arm]["engine"]].execute({"arm": arm, "input": cases[case]})
                row = {**entry, "family": expected[case]["family"], **trace, "grade": grade(trace, expected[case])}
                rows.append(row)
                traces.write(json.dumps(row, ensure_ascii=False) + "\n")
                traces.flush()
                print(f"{ordinal}/{len(roster)} {case} {arm} r{entry['repeat']} "
                      f"{row['status']} {'PASS' if row['grade']['strict'] else 'FAIL'}", flush=True)
    write_json(out / "summary.json", summarize(rows))


if __name__ == "__main__":
    main()
