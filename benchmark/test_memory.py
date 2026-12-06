from internal.core.research.memory import Memory


def test_scope_disable_dedupe_and_update(tmp_path):
    path = tmp_path/"memory.db"
    a = Memory(path, "A", "1", True)
    a.preference("concise")
    a.preference("detailed")
    a.episode("budget", "verified")
    assert {m["value"] for m in a.recall("费用", 128)} == {"detailed", "verified"}
    assert len(a.recall("天气", 128)) == 1
    assert Memory(path, "B","1",True).items() == []
    assert Memory(path, "A","2",True).items() == []
    off = Memory(path,"A","1",False)
    off.preference("concise")
    assert off.recall("budget") == []
    assert a.items()[0]["value"] != "concise"
    a.delete("format")
    assert len(a.items()) == 1

