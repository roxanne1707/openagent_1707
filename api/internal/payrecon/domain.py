"""PayRecon canonical, signed accounting entries. No external payment APIs."""
import csv
import hashlib
import io
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

SCALES = {"CNY": 2, "USD": 2, "EUR": 2, "GBP": 2, "AUD": 2, "CAD": 2, "JPY": 0, "KWD": 3, "BHD": 3}
KINDS = {"merchant": {"order", "payment", "event", "refund", "chargeback"},
         "channel": {"charge", "refund_line", "chargeback_line", "fee", "adjustment", "batch", "payout"},
         "bank": {"deposit"}}
HEADER = ["kind", "id", "channel", "currency", "amount", "time", "order", "transaction", "batch", "payout", "state", "settle_currency", "fx_rate", "settled_gross"]


def minor(value, currency):
    if currency not in SCALES:
        raise ValueError("未知币种精度")
    try:
        number = Decimal(value)
        if not number.is_finite() or abs(number) > 10**14:
            raise ValueError("金额超出范围")
        integer = number.scaleb(SCALES[currency])
        if integer != integer.to_integral_value():
            raise ValueError("金额超过币种精度")
        return int(integer)
    except (TypeError, InvalidOperation) as exc:
        raise ValueError("金额格式错误") from exc


@dataclass(frozen=True)
class Entry:
    kind: str
    id: str
    channel: str
    currency: str
    amount: int
    time: str
    business_date: str
    original_time: str
    order: str
    transaction: str
    batch: str
    payout: str
    state: str
    file: str
    row: int

    settle_currency: str = ""
    fx_rate: str = ""
    settled_gross: int | None = None

    def dict(self):
        return asdict(self)


def parse(source, raw, mapping=None, *, allow_empty=False):
    if source not in KINDS or not raw or len(raw) > 24_000_000:
        raise ValueError("文件类型或大小不受支持")
    digest = hashlib.sha256(raw).hexdigest()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    mapping = mapping or {}
    fields = reader.fieldnames or []
    required = HEADER[:6]
    if len(set(fields)) != len(fields) or any(mapping.get(k, k) not in fields for k in required):
        raise ValueError("缺少必要列或列名重复")
    values = []
    previous = reader.line_num
    for record in reader:
        start = previous + 1
        previous = reader.line_num
        try:
            if None in record or None in record.values():
                raise ValueError("列数不符")
            item = {k:record.get(mapping.get(k, k), "").strip() for k in HEADER}
            if item["kind"] not in KINDS[source] or not item["id"] or not item["channel"]:
                raise ValueError("记录类型、标识或渠道无效")
            stamp = datetime.fromisoformat(item["time"])
            if stamp.utcoffset() is None:
                raise ValueError("时间必须含时区")
            item["original_time"] = item["time"]
            item["business_date"] = stamp.date().isoformat()
            item["time"] = stamp.astimezone(timezone.utc).isoformat()
            if "/" in item["id"] or len(item["id"])>200 or len(item["channel"])>100:
                raise ValueError("标识含不支持的字符或超过长度")
            if any(item[k] for k in ("settle_currency","fx_rate","settled_gross")):
                if item["kind"]!="charge" or item["settle_currency"] not in SCALES:
                    raise ValueError("换汇字段仅用于有结算币种的收款分录")
                try:
                    rate=Decimal(item["fx_rate"])
                except InvalidOperation as exc:
                    raise ValueError("汇率无效") from exc
                if not rate.is_finite() or not Decimal("0")<rate<=Decimal("1000000") or rate.as_tuple().exponent < -12:
                    raise ValueError("汇率不在支持范围")
                item["settled_gross"]=minor(item["settled_gross"],item["settle_currency"])
            else:
                item["settled_gross"]=None
            item["amount"] = minor(item["amount"], item["currency"])
            if item["kind"] in {"refund", "refund_line", "chargeback", "chargeback_line", "fee"} and item["amount"] > 0:
                raise ValueError("扣款应为负数")
            values.append(Entry(**item, file=digest, row=start))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"CSV 第 {start} 行：{exc}") from exc
    if not values and not allow_empty:
        raise ValueError("空文件")
    return digest, values


CHANNEL_EVENTS = {
    "JadePay": {"authorized":"AUTHORIZED","captured":"CAPTURED","partial_capture":"PARTIALLY_CAPTURED",
                "voided":"VOIDED","reversed":"REVERSED"},
    "CedarPay": {"AUTH":"AUTHORIZED","captured":"CAPTURED","CAPTURE":"CAPTURED","partial_capture":"PARTIALLY_CAPTURED",
                 "REVERSAL":"REVERSED","CANCEL":"VOIDED"},
}


def lifecycle(entry):
    """Record observations; different channels can omit or repeat any stage."""
    status=CHANNEL_EVENTS.get(entry["channel"],{}).get(entry["state"])
    if entry["kind"] not in {"event","payment","charge"} or not status:
        status={"order":"ORDER_CREATED","refund":"REFUND_RECORDED","chargeback":"CHARGEBACK_RECORDED",
                "adjustment":"ADJUSTMENT","batch":"BATCH_RECORDED","payout":"PAYOUT_RECORDED","deposit":"BANK_POSTED",
                "refund_line":"REFUND_SETTLED","fee":"FEE_RECORDED","chargeback_line":"CHARGEBACK_SETTLED"}.get(entry["kind"],"UNMAPPED")
    return dict(event=status,raw_state=entry["state"],time=entry["time"],entity=entry["kind"]+"/"+entry["id"],
                source_file=entry["file"],source_row=entry["row"])


def fee_minor(gross, rule):
    """All limits/minimums and flat amounts are in the settlement currency's minor units."""
    rate = rule["rate"]
    for threshold, tier_rate in sorted(rule.get("tiers", [])):
        if gross >= threshold:
            rate = tier_rate
    with localcontext() as ctx:
        ctx.prec = 38
        fee = (Decimal(gross)*Decimal(rate) + int(rule.get("flat", 0))).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return -min(rule.get("maximum", 10**18), max(rule.get("minimum", 0), int(fee)))
