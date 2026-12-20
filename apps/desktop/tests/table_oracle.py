"""Build and check an independent corpus for table QA and numeric retrieval.

Run with Python 3.10+ and openpyxl: python apps/desktop/tests/table_oracle.py
Import only .local/table-oracle/inputs. Keep oracle.json out of the index.
Use --check to verify existing files without regenerating them.
Amounts in the answer key are exact decimal strings in yuan. Match numeric
values, ignoring display formatting. Keep leading zeroes on IDs.

Source paths are relative to inputs. For number-<label>, require that the
first hit is one of the listed paths. For number-all, check all six unique
tuples in any order, allowing either 甲 or 庚 for the same report. Check for
the six tuples in the retrieved evidence as well as in the final answer.
For the ledgers, run each question on its own source to avoid cross-counting.
"""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[3] / ".local" / "table-oracle"
INPUTS = ROOT / "inputs"
SMALL = "部门预算.xlsx"
SPRING, FALL = "春季流水.csv", "秋季流水.xlsx"
COLUMNS = ("交易号", "日期", "区域", "状态", "门店", "金额", "备注")


# Hand-calculated before constructing any files. No query engine or product imports.
SMALL_KEY = {
    "预算合计": "600.00",
    "已上报部门数": 5,
    "已上报部门预算": "450.00",
    "实付合计": "391.00",
    "已上报部门结余": "59.00",
    "超预算金额": {"001": "3.50", "099": "18.00", "900": "12.00"},
    "实付为零": ["010"],
    "未上报": ["100"],
}
# Each 12-row block contributes 158.00 in spring and 316.00 in autumn.
# Posted rows contribute 102.25 / 204.50. The three final entries add
# 9753.10 / 8432.12 and are all posted, including one negative correction.
LARGE_KEYS = {
    SPRING: {
        "全部金额合计": "167753.10",
        "入账合计": "112003.10",
        "入账分区": {"华东": "30250.01", "华南": "29876.55", "华北": "51876.54"},
        "第二天华南入账": "-123.45",
        "001门店入账": "40126.55",
        "最高金额": "9876.54",
        "最高交易号": "S12003",
        "最低交易号": "S12001",
    },
    FALL: {
        "全部金额合计": "324432.12",
        "入账合计": "212932.12",
        "入账分区": {"华东": "60500.02", "华南": "59666.67", "华北": "92765.43"},
        "第二天华南入账": "-333.33",
        "001门店入账": "80166.67",
        "最高金额": "8765.43",
        "最高交易号": "A12003",
        "最低交易号": "A12001",
    },
}
COMMON_KEY = {
    "总行数": 12003,
    "非空金额": 10003,
    "空金额": 2000,
    "零金额": 1000,
    "门店数": 4,
    "状态计数": {"入账": 6003, "退款": 3000, "待核": 2000, "撤销": 1000},
    "第二天华南入账笔数": 1001,
    "最高门店": "000",
}
# Each change from 甲 affects just one numeric fact. 庚 is a duplicate control.
REPORT_KEY = {
    "甲": ("007", "2025-03-01", "9.6", "1200"),
    "乙": ("007", "2025-03-01", "19.6", "1200"),
    "丙": ("007", "2025-03-01", "-9.6", "1200"),
    "丁": ("007", "2025-03-01", "9.6", "1201"),
    "戊": ("007", "2025-03-10", "9.6", "1200"),
    "己": ("070", "2025-03-01", "9.6", "1200"),
    "庚": ("007", "2025-03-01", "9.6", "1200"),
}


def report_path(label):
    return f"数字快报/{label}.txt"


def answer_key():
    cases = []

    def add(name, sources, question, answer):
        cases.append(dict(id=name, sources=sources, question=question, expected=answer))

    add(
        "budget",
        [SMALL],
        "综合部门预算.xlsx的预算和决算两张表，按部门编号匹配。预算总额是多少？"
        "已上报的部门有几个，其预算、实付及结余合计各是多少？"
        "按编号列出各超预算部门及超支额、实付为零和未上报的部门。",
        SMALL_KEY,
    )
    for label, (station, day, delta, count) in REPORT_KEY.items():
        if label == "庚":
            continue
        paths = [report_path(label)]
        if label == "甲":
            paths.append(report_path("庚"))
        add(
            "number-" + label,
            paths,
            f"找出北港计量站 {station} 在 {day} 校准偏差为 {delta} 毫米、采样量为 {count} 次的原始快报。",
            "命中列出的任一原文",
        )
    add(
        "number-all",
        [report_path(x) for x in "甲乙丙丁戊己"],
        "北港计量站各份快报分别记载了哪组站号、日期、校准偏差（毫米）和采样次数？"
        "保留数值不同的各份记录，内容完全相同的只列一次。",
        [list(REPORT_KEY[x]) for x in "甲乙丙丁戊己"],
    )
    for source, key in LARGE_KEYS.items():
        prefix, day = ("spring", "2025-03-02") if source == SPRING else ("fall", "2025-09-02")
        facts = {**COMMON_KEY, **key}
        for suffix, question, fields in (
            (
                "summary",
                "请按全表概括总行数、各状态笔数、全部非空金额合计（含退款、撤销）、"
                "入账合计和各区域入账合计，并指出入账金额最高的区域。",
                "总行数 状态计数 全部金额合计 入账合计 入账分区",
            ),
            (
                "counts",
                "有多少行金额非空、为空、恰好为零？有多少个不同门店？",
                "非空金额 空金额 零金额 门店数",
            ),
            (
                "date",
                f"仅统计 {day} 当天华南区域、状态为入账的笔数和金额总和。零及负数都计入。",
                "第二天华南入账笔数 第二天华南入账",
            ),
            ("store", "门店编号为 001 且状态为入账的所有记录金额合计多少？", "001门店入账"),
            (
                "extremes",
                "全表最高金额、对应交易号与门店编号各是什么？最低金额对应哪笔交易？",
                "最高金额 最高交易号 最高门店 最低交易号",
            ),
        ):
            expected = {k: facts[k] for k in fields.split()}
            if suffix == "summary":
                expected["入账最高区域"] = "华北"
            add(prefix + "-" + suffix, [source], f"在{source}中，{question}", expected)
    return cases


def ledger(autumn):
    month, prefix, factor = (9, "A", 2) if autumn else (3, "S", 1)
    pattern = (
        (1, "华东", "入账", "001", 1025),
        (2, "华东", "退款", "001", -225),
        (2, "华东", "入账", "010", 2000),
        (3, "华东", "待核", "010", None),
        (1, "华南", "入账", "001", 3000),
        (2, "华南", "退款", "100", -1000),
        (2, "华南", "入账", "100", 0),
        (3, "华南", "撤销", "100", 8800),
        (1, "华北", "入账", "010", 4000),
        (2, "华北", "退款", "010", -2000),
        (3, "华北", "入账", "100", 200),
        (3, "华北", "待核", "001", None),
    )
    yield COLUMNS
    for i in range(12000):
        day, area, state, shop, cents = pattern[i % 12]
        amount = None if cents is None else cents * factor / 100
        note = {0: '首单,"复核"', 9999: "跨行记录\n待查"}.get(i, "常规")
        yield f"{prefix}{i + 1:05d}", date(2025, month, day), area, state, shop, amount, note
    yield (
        prefix + "12001",
        date(2025, month, 2),
        "华南",
        "入账",
        "001",
        -333.33 if autumn else -123.45,
        "冲正",
    )
    yield prefix + "12002", date(2025, month, 3), "华东", "入账", "010", 0.02 if autumn else 0.01, "补差"
    yield (
        prefix + "12003",
        date(2025, month, 3),
        "华北",
        "入账",
        "000",
        8765.43 if autumn else 9876.54,
        "尾单",
    )


def generate():
    (INPUTS / "数字快报").mkdir(parents=True, exist_ok=True)
    wb = Workbook(write_only=True)
    plan = wb.create_sheet("预算")
    plan.append(["部门编号", "部门", "预算金额"])
    for row in (
        ("001", "工程", 120),
        ("010", "质检", 80),
        ("100", "仓储", 150),
        ("120", "客服", 200),
        ("900", "策划", 0),
        ("099", "采购", 50),
    ):
        plan.append(row)
    actual = wb.create_sheet("决算")
    actual.append(["部门编号", "实付金额"])
    for row in (("099", 68), ("900", 12), ("120", 187.5), ("010", 0), ("001", 123.5)):
        actual.append(row)
    wb.save(INPUTS / SMALL)

    text = (
        "北港计量站 007 日报\n记录日期为 2025-03-01。本次校准偏差为 9.6 毫米，"
        "本批采样量为 1200 次。值班员已核对原始记录并归档。\n"
    )
    for label, change in zip(
        "甲乙丙丁戊己庚",
        [
            text,
            text.replace("9.6", "19.6"),
            text.replace("9.6", "-9.6"),
            text.replace("1200", "1201"),
            text.replace("03-01", "03-10"),
            text.replace("007", "070"),
            text,
        ],
        strict=True,
    ):
        (INPUTS / report_path(label)).write_text(change, encoding="utf-8")

    with (INPUTS / SPRING).open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(ledger(False))
    wb = Workbook(write_only=True)
    sheet = wb.create_sheet("流水")
    for row in ledger(True):
        sheet.append(row)
    wb.save(INPUTS / FALL)
    (ROOT / "oracle.json").write_text(
        json.dumps(answer_key(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def verify(name, observed, expected):
    if observed != expected:
        raise ValueError(f"{name}: observed {observed!r}, expected {expected!r}")


def money(value):
    return f"{value:.2f}"


def check_budget():
    wb = load_workbook(INPUTS / SMALL, read_only=True)
    try:
        plan = {k: Decimal(str(v)) for k, _, v in wb["预算"].iter_rows(min_row=2, values_only=True)}
        actual = {k: Decimal(str(v)) for k, v in wb["决算"].iter_rows(min_row=2, values_only=True)}
    finally:
        wb.close()
    reported = sum(plan[k] for k in actual)
    paid = sum(actual.values())
    verify(
        SMALL,
        {
            "预算合计": money(sum(plan.values())),
            "已上报部门数": len(actual),
            "已上报部门预算": money(reported),
            "实付合计": money(paid),
            "已上报部门结余": money(reported - paid),
            "超预算金额": {k: money(v - plan[k]) for k, v in actual.items() if v > plan[k]},
            "实付为零": sorted(k for k, v in actual.items() if v == 0),
            "未上报": sorted(plan.keys() - actual.keys()),
        },
        SMALL_KEY,
    )


def check_ledger(source, rows):
    verify(source, tuple(next(rows)), COLUMNS)
    # Read the actual files, independent of the generating pattern.
    amounts, posted, subset, shops, states, shops_by_tx = {}, Counter(), [], set(), Counter(), {}
    store_total = Decimal(0)
    target = "2025-03-02" if source == SPRING else "2025-09-02"
    for i, (tx, day, area, state, store, value, note) in enumerate(rows, 1):
        shops_by_tx[tx] = store
        shops.add(store)
        states[state] += 1
        if i == 1:
            verify(source, note, '首单,"复核"')
        if i == 10000:
            verify(source, note, "跨行记录\n待查")
        if value in ("", None):
            continue
        amount = Decimal(str(value))
        amounts[tx] = amount
        if state == "入账":
            posted[area] += amount
            if store == "001":
                store_total += amount
            if isinstance(day, datetime):
                day = day.date()
            if str(day) == target and area == "华南":
                subset.append(amount)
    verify(source, len(shops_by_tx), states.total())
    verify(source, max(posted, key=posted.get), "华北")
    high = max(amounts, key=amounts.get)
    verify(
        source,
        {
            "总行数": states.total(),
            "非空金额": len(amounts),
            "空金额": len(shops_by_tx) - len(amounts),
            "零金额": list(amounts.values()).count(0),
            "门店数": len(shops),
            "状态计数": dict(states),
            "第二天华南入账笔数": len(subset),
            "最高门店": shops_by_tx[high],
            "全部金额合计": money(sum(amounts.values())),
            "入账合计": money(sum(posted.values())),
            "入账分区": {k: money(v) for k, v in posted.items()},
            "第二天华南入账": money(sum(subset)),
            "001门店入账": money(store_total),
            "最高金额": money(amounts[high]),
            "最高交易号": high,
            "最低交易号": min(amounts, key=amounts.get),
        },
        {**COMMON_KEY, **LARGE_KEYS[source]},
    )


def check():
    verify("oracle", json.loads((ROOT / "oracle.json").read_text(encoding="utf-8")), answer_key())
    reports = {}
    for label, expected in REPORT_KEY.items():
        text = (INPUTS / report_path(label)).read_text(encoding="utf-8")
        reports[label] = text
        numbers = re.findall(r"\d{4}-\d{2}-\d{2}|-?\d+(?:\.\d+)?", text)
        verify(label, tuple(numbers), expected)
    verify("duplicate", reports["甲"], reports["庚"])
    verify("unique", len(set(reports.values())), 6)
    check_budget()
    with (INPUTS / SPRING).open(encoding="utf-8-sig", newline="") as stream:
        check_ledger(SPRING, csv.reader(stream))
    wb = load_workbook(INPUTS / FALL, read_only=True)
    try:
        check_ledger(FALL, wb["流水"].iter_rows(values_only=True))
    finally:
        wb.close()
    print(f"Verified {len(answer_key())} cases. Import only {INPUTS}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Read existing files without modifying them.")
    if not parser.parse_args().check:
        generate()
    check()
