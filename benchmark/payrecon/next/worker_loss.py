"""Exercise the journal fence with a real worker termination and a controlled model wait."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
from time import time
from uuid import uuid4

import psycopg2
import requests

from internal.payrecon import followup_state
from internal.payrecon.store import Store
from live_smoke import authenticate


def check_worker_loss(api, model_port, out, account, dsn, stop_worker, start_worker, await_turn):
    reached,allow_response=Event(),Event()

    class ModelFixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            schema=request["response_format"]["json_schema"]["schema"]
            options=[branch["properties"]["tool"]["const"] for branch in schema["anyOf"]]
            reached.set()
            allow_response.wait(timeout=40)
            name="check_statement_coverage" if "check_statement_coverage" in options else "stop"
            result={"id":"acceptance-standin","object":"chat.completion","created":int(time()),
                    "model":"controlled-acceptance-fixture",
                    "choices":[{"index":0,"finish_reason":"stop",
                                "message":{"role":"assistant","content":json.dumps({"tool":name,"bank_reference":""})}}],
                    "usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}
            body=json.dumps(result).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

    with ThreadingHTTPServer(("127.0.0.1",model_port),ModelFixture) as server:
        runner=Thread(target=server.serve_forever,daemon=True)
        runner.start()
        try:
            with requests.Session() as client:
                client.trust_env=False
                authenticate(client,api,account["login"])
                scope=client.get(api+"/payrecon/workday",timeout=10).json()["data"]
                case=scope["cases"][0]["id"]
                endpoint="/payrecon/cases/"+case
                question={"query":"请核实这笔款的账单覆盖和缺少的证据。","request_id":str(uuid4()),
                          "snapshot":scope["run"]}
                receipt=client.post(api+endpoint+"/conversation/turns",json=question,timeout=15).json()
                assert receipt["code"]=="success"
                turn_id=receipt["data"]["turn_id"]
                assert reached.wait(35),"Worker never reached the controlled model call"
                stop_worker()
                store=Store(out/"ledger",account["owner"])
                with store.connect() as db:
                    old=dict(db.execute("SELECT * FROM case_turns WHERE id=?",(turn_id,)).fetchone())
                    assert old["state"]=="RUNNING" and old["attempts"]==1 and old["lease"]
                    # Advance only this synthetic job's clocks instead of waiting for the default lease.
                    db.execute("UPDATE case_turns SET lease_until=? WHERE id=?",(time()-1,turn_id))
                    db.execute("UPDATE case_turn_dispatch SET next_attempt=0 WHERE turn_id=?",(turn_id,))
                allow_response.set()
                start_worker()
                client.post(api+"/payrecon/operations/sweep",json={},timeout=10)
                turn=await_turn(client,endpoint,turn_id)
                assert turn["state"]=="COMPLETE" and turn["attempts"]==2
                try:
                    followup_state.record_step(store,old,1,{})
                except RuntimeError:
                    stale_fenced=True
                else:
                    raise AssertionError("Old worker was able to persist a tool result")
                with store.connect() as db:
                    decisions=db.execute("SELECT count(*),sum(actual_tokens IS NULL) FROM case_turn_decisions WHERE turn_id=?",
                                         (turn_id,)).fetchone()
                with closing(psycopg2.connect(dsn)) as db,db.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM message WHERE id=%s AND invoke_from='payrecon'",(turn_id,))
                    projection=cursor.fetchone()[0]
                assert projection==1 and decisions[1]==1
                return {"worker_terminated_after_model_arrival":True,"lease_clock_advanced_in_test":True,
                        "execution_attempts":2,"stale_token_fenced":stale_fenced,
                        "unknown_prior_usage_reservations":decisions[1],"projected_messages":projection,
                        "model":"controlled HTTP fixture","state":turn["state"]}
        finally:
            allow_response.set()
            server.shutdown()
            runner.join(timeout=5)
