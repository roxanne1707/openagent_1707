"""Deterministic intents for the small set of audited, unambiguous queries."""

import unicodedata


TOOLSET_VERSION = "payrecon-tools-v2"
FIXED_INTENTS = {
    "这次调查查了哪几天的银行账单": "check_statement_coverage",
    "还有哪些账单需要补充": "check_statement_coverage",
    "银行账单覆盖范围": "check_statement_coverage",
    "重新核算工单金额": "recalculate_settlement",
    "复算工单金额": "recalculate_settlement",
    "是否存在分笔到账": "find_split_deposits",
}


def fixed_tool(question: str) -> str | None:
    # Preserve compounds and extra instructions. Only an exact reviewed intent can bypass the model.
    normalized = unicodedata.normalize("NFKC", question).strip().rstrip("?。").strip()
    return FIXED_INTENTS.get(normalized)
