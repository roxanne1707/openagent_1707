from uuid import uuid4
from internal.core.workflow.workflow import Workflow
from internal.core.workflow.entities.workflow_entity import WorkflowConfig

def test_sync_stream_runs_real_start_and_end_nodes():
    a,b = uuid4(),uuid4()
    graph = WorkflowConfig(account_id=uuid4(),name="echo_check",description="sync path",
                           nodes=[dict(id=a,node_type="start",title="start",inputs=[]),
                                  dict(id=b,node_type="end",title="end",outputs=[])],
                           edges=[dict(id=uuid4(),source=a,source_type="start",target=b,target_type="end")])
    events = list(Workflow(workflow_config=graph).stream({}))
    assert [next(iter(item)) for item in events] == [f"start_{a}",f"end_{b}"]

