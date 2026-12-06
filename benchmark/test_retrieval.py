from types import SimpleNamespace as Row
from internal.core.research.retrieval import fuse, compress, rewrite


def doc(n, text=""):
    return Row(metadata={"segment_id": n}, page_content=text)


def test_rrf_counts_each_channel_once():
    a, b = doc("a"), doc("b")
    assert fuse([[a, a, a, b], [b]])[0] is b


def test_compression_preserves_matching_sentence():
    assert "budget" in compress("Noise. The budget is 40 dollars.", "budget", 26)
    assert rewrite("请问   哪些 资料") == "哪些 资料"

