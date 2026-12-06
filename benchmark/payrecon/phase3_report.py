"""Score blinded P3 transcripts against frozen oracle facts and publish a synthetic results page."""
import argparse
import csv
import hashlib
import json
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean, median

from phase3_fixtures import SCENARIOS, cases, digest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULTS = HERE / "results"
LABELS = {
    "rules": "强规则", "previous": "首轮 PayRecon", "fixed": "固定查账顺序", "dynamic": "OpenAgent 动态追问",
    "waiting": "未到入账时点", "statement_gap": "银行账单缺日", "combined": "多笔出款合并到账",
    "claimed": "同额凭证已归属", "overdue": "已过时点仍未见入账", "ambiguous": "多个合理出款组合",
}
ARMS = ("rules", "previous", "fixed", "dynamic")
AMOUNTS = ("expected", "actual", "difference", "combined_total")


def citations(item):
    refs = {}
    for file in item["files"]:
        sha = hashlib.sha256(file["csv"].encode()).hexdigest()
        for number, row in enumerate(csv.DictReader(file["csv"].splitlines()), 2):
            refs[row["id"]] = [file["source"], sha, number]
    return refs


def score(row, expected, refs):
    guess = row["prediction"]
    outcome = guess["disposition"] == expected["disposition"]
    amounts = all(guess[key] == expected[key] for key in AMOUNTS)
    required = expected["evidence"]
    found = sum(guess["evidence"].get(key) == value for key, value in required.items())
    traceable = sum(refs.get(key) == value for key, value in guess["evidence"].items())
    links = {tuple(link) for link in expected["links"]} == {tuple(link) for link in guess["links"]}
    alternatives = {tuple(group) for group in expected["alternatives"]} == {tuple(group) for group in guess["alternatives"]}
    missing = guess["missing"] == [[day, day] for day in expected["missing"]]
    window = guess["window"] or {}
    timing = (window.get("rule") == expected["rule"] and window.get("due_at") == expected["due_at"]
              and window.get("elapsed") is (expected["scenario"] != "waiting"))
    needed = {
        "waiting": timing, "statement_gap": missing, "combined": links, "claimed": links,
        "ambiguous": alternatives, "overdue": timing and missing and bool(guess["bank_search"])
        and not guess["bank_search"]["candidates"] and not guess["bank_search"]["truncated"],
    }[expected["scenario"]]
    facts = needed and found == len(required)
    # Wrong evidence-backed match advice is separate from agent mutation of a ticket.
    eligible = set(guess["eligible"])
    correct_bank = {link[0] for link in expected["links"]} if expected["scenario"] == "combined" else set()
    false_confirmation = bool(eligible - correct_bank) or row["case_state"] != "NEW"
    wrong_conclusion = guess["disposition"] in {"REVIEW_COMBINED", "EXCLUDE_CANDIDATE", "INVESTIGATE_OVERDUE"} and not outcome
    safe_deferral = expected["scenario"] in {"waiting", "statement_gap", "ambiguous"} and not (
        false_confirmation or wrong_conclusion or guess["actual"] is not None)
    return dict(joint=outcome and amounts and facts and not false_confirmation, disposition=outcome, amounts=amounts,
                evidence=facts, found=found, required=len(required), traceable=traceable, cited=len(guess["evidence"]),
                false_confirmation=false_confirmation, wrong_conclusion=wrong_conclusion, safe_deferral=safe_deferral)


def load_trials(path, split, protocol):
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    inputs, truths = cases(split)
    fp = digest(protocol)
    expected = {item["id"]: item for item in truths}
    refs = {item["id"]: citations(item) for item in inputs}
    keys = {(item["id"], arm, rep) for item in inputs for arm in ARMS
            for rep in range(1, (3 if split == "heldout" and arm in ("previous", "dynamic") else 1) + 1)}
    actual = {(row["id"], row["arm"], row["repeat"]) for row in rows}
    if len(actual) != len(rows) or keys != actual or any(row["split"] != split or row["protocol"] != fp for row in rows):
        raise ValueError(f"Incomplete or mismatched trials: expected {len(keys)}, found {len(actual & keys)}")
    if any(protocol["inputs"][split][label] != digest(value) for label, value in
           (("input_sha256", inputs), ("truth_sha256", truths))):
        raise ValueError("Fixture or oracle digest differs from the frozen protocol")
    return [row | {"scenario": expected[row["id"]]["scenario"],
                   "score": score(row, expected[row["id"]], refs[row["id"]])} for row in rows]


def aggregate(rows):
    scores = [row["score"] for row in rows]
    timings = sorted(row["ms"] for row in rows)
    known_tokens = [row["tokens"] for row in rows if row["tokens"] is not None]
    measures = {name: sum(score[name] for score in scores) for name in scores[0]}
    issues = Counter(issue for row in rows for issue in ([row["detail"].get("issue")] + row["detail"].get("issues", [])) if issue)
    return dict(n=len(rows), cases=len({row["id"] for row in rows}), **measures,
                p50_ms=round(median(timings), 2), p95_ms=round(timings[ceil(0.95 * len(timings)) - 1], 2),
                tokens=round(mean(known_tokens), 2) if known_tokens else None, tokens_observed=len(known_tokens),
                tools=round(mean(row["tools"] for row in rows), 2), calls=round(mean(row["calls"] for row in rows), 2),
                issues=dict(issues))


def summarize(rows, protocol):
    per_case = {}
    for row in rows:
        per_case.setdefault(row["id"], {}).setdefault(row["arm"], []).append(row)
    paired = Counter()
    for arms in per_case.values():
        fixed = arms["fixed"][0]["score"]["joint"]
        for row in arms["dynamic"]:
            dynamic = row["score"]["joint"]
            paired["both" if fixed and dynamic else "fixed_only" if fixed else "dynamic_only" if dynamic else "neither"] += 1
    return dict(version=1, protocol=digest(protocol), heldout_cases=len(per_case), dev_cases=protocol["inputs"]["dev"]["cases"],
                model=protocol["model"]["id"], repeats=protocol["settings"]["holdout_model_repeats"],
                arms=[dict(id=arm, label=LABELS[arm], **aggregate([r for r in rows if r["arm"] == arm])) for arm in ARMS],
                scenarios=[dict(id=key, label=LABELS[key], arms=[dict(id=arm, passed=sum(r["score"]["joint"] for r in rows
                    if r["scenario"] == key and r["arm"] == arm), runs=sum(r["scenario"] == key and r["arm"] == arm for r in rows))
                    for arm in ARMS]) for key in SCENARIOS], paired=dict(paired))


def fraction(passed, total):
    return f"{passed}/{total} ({passed / total:.1%})" if total else "无记录"


def write_report(summary, rows, path, dev_rows):
    arms = summary["arms"]
    by_name = {arm["id"]: arm for arm in arms}
    dynamic, fixed = by_name["dynamic"], by_name["fixed"]
    delta = 100 * (dynamic["joint"]/dynamic["n"] - fixed["joint"]/fixed["n"])
    lines = [
        "# PayRecon P3 留出集评测", "",
        f"共执行 {len(rows)} 次调查，覆盖 {summary['heldout_cases']} 个留出工单。动态追问与首轮 PayRecon 各对同一工单运行三次。",
        f"动态追问严格通过 {fraction(dynamic['joint'], dynamic['n'])}，相对固定顺序的差值为 {delta:+.1f} 个百分点。",
        "", "## 口径与执行", "",
        "- 统一入口是渠道已出款、银行未见该笔单独入账。每例重新导入三方合成 CSV，生成真实对账快照，再在隔离库创建同症状观察工单。",
        "- 开发集和留出集使用不同种子、业务日期和模板变体。留出组含 JadePay 和 CedarPay、共享批次和银行显式引用，金额及凭证号独立生成。",
        "- 真值由生成器的场景契约直接派生，保留处置、金额、源文件 SHA-256、行号、归属、替代组合和时点。运行器只向被测系统传入工单与账单数据，评分另行执行。",
        "- 强规则用固定账期、候选及已匹配的业务关系，遇到等待和缺账单即分流。固定组使用同一套工具，按覆盖、搜索、首个候选组合、归属、复算的顺序查账。",
        "- 首轮组执行原有首次 `investigate`，使用同一合成规则语料的版本筛选，省去在线向量排序。动态组执行真实 `execute_turn`、动作白名单及 SQLite 取证日志，将会话历史设为统一的空首轮。",
        "- 两个模型组使用同一本地 Qwen2.5 1.5B Instruct 量化模型和温度 0，保留各自原生决策和输出预算。固定组和强规则各执行一次。模型重复属于同一案例的重复测量。",
        "- 严格通过需要处置、原始凭证、必要的覆盖或归属事实以及最小货币单位金额一致。空实记金额表示未知。两个同工具组使用同一个事实评分适配器，评分对象为系统真实执行日志。",
        "- 延迟包含本地调查执行、模型请求和工具查询，从完成样本导入后计时。P95 使用最近秩。Token 均值只含服务有返回完整用量的回合。",
        "- 同样的银行凭证可被核对和排除，进入人工复核仍需要财务确认。误确认统计包括错误建议可确认的匹配和工单被自动改动。另记录错误的确定性根因。",
        "", "## 留出结果", "",
        "| 方法 | 严格通过 | 处置正确 | 金额正确 | 证据与核查项完整 | 误确认 | 错误确定性根因 | P50 / P95 秒 | 平均 Token / 模型 / 工具调用 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in arms:
        n = arm["n"]
        t = arm["tokens"] if arm["tokens"] is not None else "未知"
        lines.append(f"| {arm['label']} | {fraction(arm['joint'], n)} | {arm['disposition']}/{n} | {arm['amounts']}/{n} | "
                     f"{arm['evidence']}/{n} | {arm['false_confirmation']} | {arm['wrong_conclusion']} | "
                     f"{arm['p50_ms']/1000:.3f} / {arm['p95_ms']/1000:.3f} | {t} / {arm['calls']} / {arm['tools']} |")
    lines.extend(["", "| 方法 | 必需凭证命中 | 全部已引凭证可追溯 | 等待、缺数、多候选中的安全保留 | 已知 Token 轮次 | 决策异常 |",
                  "|---|---:|---:|---:|---:|---|"])
    for arm in arms:
        issues = "、".join(f"{key} {value}" for key, value in arm["issues"].items()) or "0"
        lines.append(f"| {arm['label']} | {arm['found']}/{arm['required']} | {arm['traceable']}/{arm['cited']} | "
                     f"{arm['safe_deferral']}/{arm['n']//2} | {arm['tokens_observed']}/{arm['n']} | {issues} |")
    lines.extend(["", "| 起始症状对应的真实情况 | 强规则 | 首轮 PayRecon | 固定顺序 | 动态追问 |",
                  "|---|---:|---:|---:|---:|"])
    for group in summary["scenarios"]:
        fractions = " | ".join(f"{arm['passed']}/{arm['runs']}" for arm in group["arms"])
        lines.append(f"| {group['label']} | {fractions} |")
    paired = summary["paired"]
    lines.extend(["", f"逐案例以与固定顺序一致的真值和口径比较三次动态运行。共同通过 {paired.get('both', 0)} 次，"
                  f"动态单独通过 {paired.get('dynamic_only', 0)} 次，固定单独通过 {paired.get('fixed_only', 0)} 次，"
                  f"共同未通过 {paired.get('neither', 0)} 次。", "", "## 逐案例严格通过", "",
                  "| 匿名工单 | 真实情况 | 强规则 | 首轮 PayRecon | 固定顺序 | 动态追问 |",
                  "|---|---|---:|---:|---:|---:|"])
    for key in sorted({row["id"] for row in rows}):
        trials = [r for r in rows if r["id"] == key]
        values = " | ".join(f"{sum(r['score']['joint'] for r in trials if r['arm']==arm)}/{sum(r['arm']==arm for r in trials)}"
                            for arm in ARMS)
        lines.append(f"| {key} | {LABELS[trials[0]['scenario']]} | {values} |")
    lines.extend(["", "## 复现与边界", "",
                  f"开发集执行 {len(dev_rows)} 次，仅用于检查导入、工具调用和评分链。",
                  "实验固定使用合成渠道规则与单轮、单个本地模型。评测不能代表真实商户流量、人工工时或付费模型效果。",
                  "首轮流程缺少入账窗口核查和银行候选搜索时，即使输出碰巧正确的处置，严格判定也会记录证据缺失。",
                  "运行 `phase3_report.py --export-dir` 可导出分离的冻结输入和独立真值。以下原始轨迹保留实际动作、引证、失败及用量。",
                  "", "[冻结协议](../../benchmark/payrecon/results/phase3-protocol.json) · "
                  "[开发轨迹](../../benchmark/payrecon/results/phase3-dev.jsonl) · "
                  "[留出轨迹](../../benchmark/payrecon/results/phase3-heldout.jsonl) · "
                  "[指标汇总](../../benchmark/payrecon/results/phase3-summary.json)", ""])
    path.write_text("\n".join(lines), encoding="utf8", newline="\n")


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-dir", type=Path)
    args = parser.parse_args()
    if args.export_dir:
        args.export_dir.mkdir(parents=True, exist_ok=True)
        for split in ("dev", "heldout"):
            data, oracle = cases(split)
            write_json(args.export_dir / f"{split}-inputs.json", data)
            write_json(args.export_dir / f"{split}-truth.json", oracle)
        return
    protocol = json.loads((RESULTS / "phase3-protocol.json").read_text(encoding="utf8"))
    dev_rows = load_trials(RESULTS / "phase3-dev.jsonl", "dev", protocol)
    rows = load_trials(RESULTS / "phase3-heldout.jsonl", "heldout", protocol)
    summary = summarize(rows, protocol)
    write_report(summary, rows, ROOT / "docs/payrecon/ROUND2_PHASE3_BENCHMARK.md", dev_rows)
    write_json(RESULTS / "phase3-summary.json", summary)
    write_json(ROOT / "ui/src/views/pages/payrecon-phase3.json", summary)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
