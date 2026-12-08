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
MAX_COLUMNS = 150
MAX_FIELD_LENGTH = 4096
MAX_RECORDS = 125_000


def minor(value, currency):
    if currency not in SCALES:
        raise ValueError("未知币种精度")
    try:
        number = Decimal(value)
        if not number.is_finite() or abs(number) > 10**14:
            raise ValueError("金额超出范围")
        if number.is_zero():
            return 0
        digits = number.as_tuple().digits
        exponent = number.as_tuple().exponent+SCALES[currency]
        if exponent<0 and any(digits[exponent:]):
            raise ValueError("金额超过币种精度")
        return int(number.scaleb(SCALES[currency]))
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


def csv_records(raw):
    """Return header and a bounded iterator of physical starting lines and cells."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
    try:
        fields = next(reader, [])
    except csv.Error as exc:
        raise ValueError("CSV 表头无效") from exc
    if (not fields or len(fields)>MAX_COLUMNS or len(set(fields))!=len(fields)
            or any(not name.strip() or "\x00" in name or len(name)>200 for name in fields)):
        raise ValueError("CSV 表头须为非空唯一列名并且不超过 150 列")

    def records():
        count = 0
        while True:
            line = reader.line_num+1
            try:
                cells = next(reader)
            except StopIteration:
                return
            except csv.Error as exc:
                raise ValueError(f"CSV 第 {line} 行格式不完整") from exc
            if not cells:
                continue
            count += 1
            if count>MAX_RECORDS:
                raise ValueError(f"账单最多 {MAX_RECORDS} 条记录")
            if len(cells)!=len(fields):
                raise ValueError(f"CSV 第 {line} 行列数不符")
            if any(len(cell)>MAX_FIELD_LENGTH or "\x00" in cell for cell in cells):
                raise ValueError(f"CSV 第 {line} 行含过长字段或非法字符")
            yield line, cells

    return fields, records()


def parse(source, raw, mapping=None, *, allow_empty=False):
    if source not in KINDS or not raw or len(raw) > 24_000_000:
        raise ValueError("文件类型或大小不受支持")
    digest = hashlib.sha256(raw).hexdigest()
    fields, records = csv_records(raw)
    mapping = mapping or {}
    required = HEADER[:6]
    if (set(mapping)-set(HEADER) or any(value not in fields for value in mapping.values())
            or any(mapping.get(key,key) not in fields for key in required)):
        raise ValueError("字段映射无效或缺少必要列")
    active = [mapping.get(key,key) for key in HEADER if mapping.get(key,key) in fields]
    if len(active)!=len(set(active)):
        raise ValueError("同一源列不能映射到多个标准字段")
    values = []
    for start, cells in records:
        try:
            record = dict(zip(fields,cells))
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
