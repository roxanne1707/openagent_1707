import json
from pathlib import Path
from uuid import uuid4

import pytest

from internal.payrecon import followup, followup_state as state
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday
from test_followup import ScriptedModel


@pytest.mark.parametrize("coverage_first", [True,False])
def test_x75_keeps_slots_for_the_selected_bank(tmp_path, monkeypatch, coverage_first):
    from next.independent.worker import import_file

    frozen = Path(__file__).parent / "next/independent/extended/frozen/inputs.json"
    item = next(row for row in json.loads(frozen.read_bytes()) if row["id"]=="X75")
    owner = uuid4().hex
    store = Store(tmp_path,owner)
    scope = dict(channel=item["channel"],currency=item["currency"],to=item["period"][1])
    scope["from"] = item["period"][0]
    files = [import_file(store,scope,f,i) for i,f in enumerate(item["files"])]
    run = run_workday(store,item["observed"],scope,files)["run"]
    key = next(r["id"] for r in store.board(run)["cases"] if r["reference"]==item["reference"])
    before = store.case(key)
    bank = "D97090740"
    first = ("check_statement_coverage","")
    find = ("find_bank_candidates","")
    model = ScriptedModel([first,find] if coverage_first else [find,("lookup_payout_group",bank),first])
    for task in item["turns"]:
        turn,_ = state.submit(store,key,uuid4().hex,task["question"],run)
        followup.process_turn(store,owner,key,turn,model_loader=lambda:model,projector=lambda *_:None)
    last = state.conversation(store,key)["turns"][-1]
    assert last["state"]=="COMPLETE" and len(last["steps"])==5
    assert last["steps"][-1]["trigger"]=="answer_completion"
    assert last["steps"][-1]["facts"]["bank_reference"]==bank
    candidate, = last["result"]["candidates"]
    assert candidate["expected"]==candidate["actual"]==18006
    assert candidate["eligible_for_review"] and candidate["currency"]=="BHD"
    assert before["state"]==store.case(key)["state"]
    assert before["version"]==store.case(key)["version"]
    assert "recalculate_settlement" not in model.tool_options[-1]
    with store.connect() as db:
        assert not db.execute("SELECT * FROM case_match_claims").fetchall()
