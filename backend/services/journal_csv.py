"""使用标准库读取期刊 CSV；先校验全文件，再生成可确认的更新计划。"""

import csv
import io

from pydantic import ValidationError

from app.schemas.admin_journals import JournalValues
from db.admin_journals import MAX_NEW_EXPLICIT_ID, journal_snapshot

MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_CSV_ROWS = 50000
PREVIEW_LIMIT = 100
ERROR_LIMIT = 100
CSV_COLUMNS = {
    "id": "id", "name": "name", "abbreviation": "abbreviation",
    "if": "impact_factor", "if5": "impact_factor_5year", "sci": "sci",
    "casup": "cas_upper", "casbase": "cas_basic", "publisher": "publisher",
    "issn": "issn", "eissn": "eissn", "official_url": "official_url", "rss_url": "rss_url",
    "impact_factor": "impact_factor", "impact_factor_5year": "impact_factor_5year",
    "cas_upper": "cas_upper", "cas_basic": "cas_basic",
}
TEMPLATE_HEADER = "id,name,abbreviation,if,if5,sci,casup,casbase,publisher,issn,eissn,official_url,rss_url\r\n"


def csv_text(content: bytes) -> str:
    if not content or len(content) > MAX_CSV_BYTES:
        raise ValueError("CSV 不能为空，文件大小不能超过 10 MiB")
    try:
        value = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            value = content.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV 编码不受支持，请另存为 UTF-8 CSV") from exc
    if "\x00" in value:
        raise ValueError("CSV 包含空字符，请检查文件是否为正确的文本 CSV")
    return value


def parse_csv(content: bytes) -> tuple[list[dict], list[dict], int]:
    reader = csv.reader(io.StringIO(csv_text(content), newline=""), strict=True)
    try:
        header = next(reader)
    except (StopIteration, csv.Error) as exc:
        raise ValueError("CSV 缺少有效表头") from exc
    fields = []
    for title in header:
        field = CSV_COLUMNS.get(title.strip().lower())
        if field is None:
            raise ValueError("CSV 包含不支持的列，请按下载模板填写")
        if field in fields:
            raise ValueError("CSV 表头存在重复列或重复别名")
        fields.append(field)
    if "name" not in fields:
        raise ValueError("CSV 必须包含 name 列")

    rows = []
    errors = []
    error_count = 0
    previous_line = reader.line_num
    try:
        for record_number, cells in enumerate(reader, start=1):
            # CSV 单元格可跨多行：数量上限按记录数算，提示位置按实际起始行算。
            line = previous_line + 1
            previous_line = reader.line_num
            if record_number > MAX_CSV_ROWS:
                raise ValueError("CSV 最多支持 50000 行数据（包括中间空行）")
            if not cells or not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(fields):
                message = "单元格数量与表头不一致"
            else:
                values = dict(zip(fields, cells))
                raw_id = values.pop("id", "").strip()
                if raw_id and (len(raw_id) > 10 or not raw_id.isascii() or not raw_id.isdecimal() or not 1 <= int(raw_id) <= 2147483647):
                    message = "id 必须为空或 1 到 2147483647 的整数"
                else:
                    # 可选数字留空清为 NULL；缺少整列则不参与更新。
                    for field in ("impact_factor", "impact_factor_5year"):
                        if values.get(field) == "" or (field in values and not values[field].strip()):
                            values[field] = None
                    try:
                        validated = JournalValues.model_validate(values)
                        supplied = validated.model_dump(include=set(values))
                        rows.append({"line": line, "id": int(raw_id) if raw_id else None, "values": supplied})
                        continue
                    except ValidationError as exc:
                        # 只返回字段名，避免在错误摘要中回显带查询凭据的来源地址。
                        invalid = ", ".join(str(error["loc"][0]) for error in exc.errors())
                        message = "字段无效：" + invalid
            error_count += 1
            if len(errors) < ERROR_LIMIT:
                errors.append({"line": line, "message": message})
    except csv.Error as exc:
        raise ValueError("CSV 格式错误，请检查引号、分隔符或过长的单元格") from exc
    if not rows and not errors:
        raise ValueError("CSV 没有可导入的数据行")
    return rows, errors, error_count


def build_import_plan(rows: list[dict], existing: list[dict], errors: list[dict], error_count: int) -> dict:
    total = len(rows) + error_count
    by_id = {row["id"]: row for row in existing}
    by_name = {row["name"]: row for row in existing}
    used_ids = set()
    used_names = set()
    entries = []
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    for row in rows:
        values = row["values"]
        name = values["name"]
        requested_id = row["id"]
        target = by_name.get(name)
        if requested_id is not None:
            target = by_id.get(requested_id)
        target_id = requested_id
        if target is not None:
            target_id = target["id"]
        owner = by_name.get(name)
        message = None
        if name in used_names or (target_id is not None and target_id in used_ids):
            message = "文件内重复匹配同一期刊 ID 或名称"
        elif owner is not None and (target is None or owner["id"] != target["id"]):
            message = "该名称属于另一 ID，不能合并或交换期刊身份"
        elif target is None and requested_id is not None and requested_id > MAX_NEW_EXPLICIT_ID:
            message = "新增期刊的指定 ID 过大，请留空使用自动编号"
        used_names.add(name)
        if target_id is not None:
            used_ids.add(target_id)
        if message:
            error_count += 1
            if len(errors) < ERROR_LIMIT:
                errors.append({"line": row["line"], "message": message})
            continue

        merged = JournalValues(name=name).model_dump()
        before = None
        if target is not None:
            before = journal_snapshot(target)
            for field in merged:
                merged[field] = target[field]
        merged.update(values)
        changes = []
        for field in values:
            old_value = target[field] if target is not None else None
            if old_value != merged[field]:
                changes.append({"field": field, "before": old_value, "after": merged[field]})
        action = "created"
        if target is not None:
            action = "updated" if changes else "unchanged"
        counts[action] += 1
        entries.append({"line": row["line"], "id": target_id, "name": name, "action": action,
                        "values": merged, "before": before, "changes": changes})
    return {"entries": entries, "counts": counts, "errors": errors, "error_count": error_count, "total": total}
