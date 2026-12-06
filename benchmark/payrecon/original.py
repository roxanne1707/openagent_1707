"""Run original FunctionCallAgent against case-scoped read-only evidence on localhost."""
import argparse
import json
import os
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
OUT=Path(__file__).parent/"results"

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("upstream_api",type=Path)
    args=parser.parse_args()
    src=args.upstream_api.resolve()
    if src==(ROOT/"api").resolve() or not (src/"internal/core/agent/agents/function_call_agent.py").exists():
        raise ValueError("Provide an extracted original OpenAgent api tree")
    os.chdir(src)
    sys.path.insert(0,str(src))
    from dotenv import load_dotenv
    load_dotenv(ROOT/"api/.env")
    from langchain_core.tools import tool
    from langchain_core.messages import HumanMessage
    from internal.core.agent.agents.function_call_agent import FunctionCallAgent
    from internal.core.agent.entities.agent_entity import AgentConfig
    from internal.core.language_model.providers.openai.chat import Chat
    from app.http.app import app
    llm=Chat(model="qwen-local",base_url="http://127.0.0.1:8091/v1",api_key="local-only",temperature=0,max_tokens=40,
             max_retries=0,timeout=35,tiktoken_model_name="gpt-3.5-turbo",features=["tool_call"],metadata={"pricing":{"unit":1,"input":0,"output":0}})
    outputs=[]
    for data in json.loads((OUT/"baseline-input.json").read_text(encoding="utf8")):
        for rep in range(2):
            calls=[]
            @tool
            def lookup(group:str)->str:
                """Read current case rows. group is ledger, settlement, refunds or bank."""
                calls.append(group)
                return json.dumps(data["observations"].get(group,[]),ensure_ascii=False)
            start=perf_counter()
            result={}
            try:
                agent=FunctionCallAgent(llm=llm,agent_config=AgentConfig(user_id=uuid4(),max_iteration_count=3,tools=[lookup],runtime_flask_app=app))
                reply=agent.invoke(dict(messages=[HumanMessage(content=json.dumps(data["question"],ensure_ascii=False))],long_term_memory=""))
                answer=reply.answer.strip()
                result.update(answer=answer,tokens=reply.total_token_count,correct=answer.strip('"')==data["gold"])
            except Exception as exc:
                result.update(error=type(exc).__name__,correct=False)
            outputs.append(dict(case=data["question"]["reference"],repeat=rep,seconds=perf_counter()-start,tools=calls,**result))
            (OUT/"original.json").write_text(json.dumps(outputs,indent=2,ensure_ascii=False),encoding="utf8")

if __name__=="__main__":
    main()
