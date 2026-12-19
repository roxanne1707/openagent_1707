"""Conservative loop detection for prose from the local homepage assistant."""

import re

from langchain_core.messages import AIMessage, HumanMessage


_BOUNDARY = re.compile(r'[。！？!?]+[”’」』"]*|[.](?=\s|$)|\n')
_STRUCTURED = re.compile(r"(?m)^[ \t]*(?:[-*+] |\d+[.)] |[|>#]|~~~|[\[{])|\x60\x60\x60")
_VERBATIM = re.compile(
    r"重复.{0,12}[次遍行]|复读|照抄|原样|逐字|[说写读抄打].{0,5}[遍次]|歌词|诗歌|\b(?:repeat|verbatim|lyrics|poem)\b",
    re.I,
)


def wants_prose(query) -> bool:
    return isinstance(query, str) and not _VERBATIM.search(query)


def collapse_repeats(text: str) -> str:
    """Keep the first copy of adjacent complete sentences, including short paragraph cycles."""
    if not text or len(text) < 24 or _STRUCTURED.search(text):
        return text
    pieces = []
    keys = []
    start = 0
    for end in _BOUNDARY.finditer(text):
        piece = text[start:end.end()]
        key = piece.strip()
        if not key:
            continue
        start = end.end()
        pieces.append(piece)
        keys.append(key)
    output = []
    i = 0
    tail = text[start:]
    while i < len(keys):
        # Up to six adjacent sentences per cycle. Preserve isolated emphasis.
        for width in range(1, min(6, (len(keys) - i) // 2) + 1):
            block = keys[i:i + width]
            if block != keys[i + width:i + 2 * width]:
                continue
            size = sum(map(len, block))
            if size < 8 or (size < 24 and block != keys[i + 2 * width:i + 3 * width]):
                continue
            original = "".join(pieces[i:i + width])
            # An ABC ABC C C C loop shares the last sentence of its two runs.
            if width != 1 or i == 0 or keys[i - 1] != block[0]:
                output.append(original)
            i += width * 2
            while keys[i:i + width] == block:
                i += width
            # A previously saved response may hit the token limit mid-copy.
            if i == len(keys) and len(tail.strip()) >= 6 and original.strip().startswith(tail.strip()):
                tail = ""
            break
        else:
            output.append(pieces[i])
            i += 1
    return "".join(output) + tail


def repeated_stream_text(chunks: list[str]) -> bool:
    """Scan only on sentence boundaries, even when the model splits words across chunks."""
    if not _BOUNDARY.search(chunks[-1]):
        return False
    text = "".join(chunks)
    return collapse_repeats(text) != text


def clean_history(history):
    """Return prompt copies. Never rewrite stored messages, questions or tool calls."""
    result = []
    for message in history:
        if (isinstance(message, AIMessage) and isinstance(message.content, str)
                and not message.tool_calls and result and isinstance(result[-1], HumanMessage)
                and wants_prose(result[-1].content)):
            cleaned = collapse_repeats(message.content)
            if cleaned != message.content:
                message = message.model_copy(update={"content": cleaned})
        result.append(message)
    return result
