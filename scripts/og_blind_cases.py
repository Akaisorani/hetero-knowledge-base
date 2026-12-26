"""Replay pinned openGauss functions with small, offline C++17 adapters.

The diagnosis was frozen before publishing this file. Never put this script,
the harnesses, reports or fixed sources in an input library.
"""
import argparse
import difflib
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request


REPO = "https://raw.githubusercontent.com/opengauss-mirror/openGauss-server"
ARCHIVE = Path(__file__).resolve().parents[1] / "docs" / "measurements" / "og-blind-frozen.json"
PATCHES = {
    "og1": "7f71f4bb8455e40221eb92c62e604ee0d9a20f9ad25a85e862fe9674987bb6fe",
    "og2": "fece4bdadfcd4f801064dfd58f65cd686862a569296db97af7e00f83579c9754",
    "og3": "6927ae01c42af30bc181e4d8211f49c9777042568f16c3e2631ba5a4bb77b7f8",
}
# parent, fix, path, original SHA-256, fixed SHA-256, function start
PINS = {
    "og1": ("1537dbf0c0666172c0fe03fc15a798574ffae717", "0531ade8c5ddc991fa16bf602f02ed67bdb4eb26",
            "src/gausskernel/runtime/executor/nodeLimit.cpp",
            "971d51b5cda5dfb9105c58ae42fe732489cd7d6fdbc43c09a185903f183b8d6c",
            "b65d257dc00f61e143ff9eeef366e036e5435c74bfdf8ca3affc68cd6f03155c",
            "static TupleTableSlot* ExecLimit(PlanState* state) /* return:"),
    "og2": ("0b7220f4659a10fdb265b59556ccd114bb65bec9", "32a99d1c40598d2c74dfd6b0b475439c35859881",
            "src/gausskernel/storage/access/transam/double_write.cpp",
            "ec41b1429f7dfb9f6293a73474ffa81f9b27401a5cb2f3131b2edb3833cdc39b",
            "5b912e8a67cf818b39df2636ae6679d2b8a49670cf5987ffab8eb46ec40fc893",
            "static bool dw_batch_file_recycle(dw_batch_file_context *cxt, uint16 pages_to_write, bool trunc_file)\n{"),
    "og3": ("2d130223a5b527c7829e20f6dddfce70af3f97de", "ddeeea67f3a8c0fdcec13ec7f3be8faf2169d9a9",
            "src/common/backend/utils/adt/float.cpp",
            "715636fe79fa6b799a02c94b760eb255211cbfcf9530d2c08348410ec6fc054e",
            "25b6412751bc9bec3056066652d7e5be3f83b9b299f2e30406f79a0a83e23859",
            "Datum float8out(PG_FUNCTION_ARGS)\n{"),
}

CONTEXT = {
    "og1": [
        ("src/include/executor/node/nodeLimit.h", "b66a9dd0a3af514409cb819534ce07da119f8f4dc80e2cee68be6d19e5c52114"),
        ("src/gausskernel/runtime/executor/nodeSort.cpp", "17886c4695365711bdce40a0fd4033e96c69ef7c8a3b3f0ab02b56bc7e0b4ee7"),
    ],
    "og2": [("src/include/access/double_write.h", "88a605c3c22a3968f85476d23d048e8520aea8b7c1dc731421b5fee8f9c44e4d")],
    "og3": [
        ("src/include/utils/builtins.h", "ab4d4de4532fc3d3c7083c3fbde0723c63bbe73408d8725314ab4562c4ccf636"),
        ("src/common/backend/utils/adt/formatting.cpp", "9a73e9cf9601ba2879f0bf6c36b55d658a1949eb2ee19cd582a1990ce18f6b90"),
    ],
}

PROBLEMS = {
    "og1": "报表采用 FETCH FIRST ... PERCENT 取样。相同数据不变，调用端只调整百分比，某些小批次取到的行数偏少，偶尔结果为空。固定行数取样未见同样异常。排查执行链，给出具体源码依据、触发条件、修复建议和最小回归验证。",
    "og2": "存储模块在持续刷脏的负载下做检查点，偶发发现批量双写文件记录的恢复区间与实际落盘进度不符。单一写入线程、低负载复测较难出现。请判断最可能的执行路径和状态变化，给出修复建议和可独立验证的最小回归方法。",
    "og3": "某业务库开启兼容性相关配置后，Java 侧通过 JDBC 的文本结果读取双精度特殊值时出现解析异常。相同查询的普通有限数未见异常，交互式客户端仍可显示结果。连接观测标签 application_name 为 PostgreSQL JDBC Driver。请定位相关转换路径，指出影响范围、改动方案及回归验证。",
}

COMMON = r"""
#include <cassert>
#include <cfloat>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
using namespace std;
#define Assert assert
#define ereport(level, message) ((void)0)
"""

# Only the row source, tuple store, settings and side effects are simulated.
# The count, state machine, ties and window boundaries belong to ExecLimit.
LIMIT = r"""
using int64 = int64_t;
enum State { LIMIT_INITIAL, LIMIT_RESCAN, LIMIT_EMPTY, LIMIT_INWINDOW,
             LIMIT_SUBPLANEOF, LIMIT_WINDOWSTART, LIMIT_WINDOWEND };
using ScanDirection = int;
struct TupleTableSlot { int v; };
struct Plan { int operatorMemKB[1], dop, operatorMaxMem; } plan;
struct EState { ScanDirection es_direction=1; } executor;
struct ExprContext {};
struct PlanState { Plan *plan; TupleTableSlot *ps_ResultTupleSlot; EState *state=&executor; ExprContext* ps_ExprContext; };
using Datum=double;
struct LimitState {
    PlanState ps;
    State lstate;
    int64 position, count, offset;
    bool noCount, isPercent, withTies;
    double fraction;
    Datum *limitCount, *limitOffset;
    TupleTableSlot *subSlot, *outputSlot;
    void *tuplestorestate;
};
TupleTableSlot tuples[1000]={{1},{2},{2},{4},{5},{6}}, saved;
int current, total, buffered;
#define castNode(type, obj) reinterpret_cast<type*>(obj)
#define CHECK_FOR_INTERRUPTS() ((void)0)
#define outerPlanState(x) (&(x)->ps)
#define ScanDirectionIsForward(x) true
#define ExecEvalExprSwitchContext(x,...) (*(x))
#define DatumGetInt64(d) ((int64)(d))
#define DatumGetFloat8(d) (d)
#define REPORT_LIMIT_THRESHOLD 5000
#define instr_stmt_report_cause_type(...) ((void)0)
#define pass_down_bound(...) ((void)0)
#define MakeSingleTupleTableSlot(type) (&saved)
#define ExecClearTuple(x) ((void)0)
#define TupIsNull(x) ((x)==nullptr)
#define SET_NODEMEM(...) 0
#define ExecCopySlot(to, from) (*(to)=*(from))
#define tuplestore_end(...) ((void)0)
#define tuplestore_begin_heap(...) nullptr
#define tuplestore_puttupleslot(...) ((void)0)
#define EARLY_FREE_LOG(...) ((void)0)
#define ExecEarlyFree(...) ((void)0)
#define execTuplesMatch(a,b,...) ((a)->v==(b)->v)
TupleTableSlot *ExecProcNode(PlanState*) { return current < total ? &tuples[current++] : nullptr; }
TupleTableSlot *exec_get_tuple(LimitState* n) {
    return n->isPercent ? (buffered < total ? &tuples[buffered++] : nullptr) : ExecProcNode(&n->ps);
}
@FUNCTION@
int main() {
    int rows, ties, fixed;
    double percent;
    while (cin >> rows >> percent >> ties >> fixed) {
        assert(rows>=0 && rows<=1000);
        TupleTableSlot out{};
        LimitState n{};
        n.ps.plan=&plan;
        n.ps.ps_ResultTupleSlot=&out;
        n.lstate=LIMIT_INITIAL;
        n.isPercent=(fixed<0);
        Datum value=n.isPercent ? percent : fixed;
        n.limitCount=&value;
        n.withTies=ties;
        current=0; total=rows; buffered=1;
        int returned=0;
        while (ExecLimit(&n.ps)) { ++returned; assert(returned<=total); }
        cout << returned << '\n';
    }
}
"""

RECYCLE = r"""
using uint16=uint16_t;
struct dw_file_head_t { uint16 start; struct { uint16 dwn; } head,tail; };
struct dw_batch_file_context {
    dw_file_head_t* file_head;
    int file_size=8192*64, id=0, flush_lock=0;
    uint16 flush_page;
};
dw_batch_file_context* live;
int in_flight, appended, acquire, epoch, writes;
#define BLCKSZ 8192
#define DW_BATCH_FILE_START 1
#define AmStartupProcess() true
#define AmCheckpointerProcess() true
#define AmBootstrapProcess() false
#define AmPageWriterProcess() false
#define IsUnderPostmaster true
#define LW_EXCLUSIVE 1
#define LWLockRelease(...) ((void)0)
#define LWLockConditionalAcquire(...) acquire
#define get_dw_page_min_idx(...) in_flight
#define wait_dw_page_finish_flush(...) ((void)0)
#define pgstat_report_waitevent(...) ((void)0)
#define pg_atomic_add_fetch_u64(...) ((void)0)
#define dw_pwrite_file(...) (++writes)
void dw_prepare_file_head(char* h, uint16 start, uint16 dwn) {
    auto f=reinterpret_cast<dw_file_head_t*>(h);
    f->start=start; f->head.dwn=f->tail.dwn=dwn;
}
void PageWriterSync() {
    live->flush_page+=appended;
    if (epoch) ++live->file_head->head.dwn;
}
@FUNCTION@
int main() {
    while (cin >> in_flight >> appended >> acquire >> epoch) {
        dw_file_head_t h{10,{1},{1}};
        dw_batch_file_context c{};
        c.file_head=&h; c.flush_page=5;
        live=&c; writes=0;
        bool done=dw_batch_file_recycle(&c,0,true);
        cout << done << ',' << h.start << ',' << c.flush_page << ',' << writes << '\n';
    }
}
"""

FLOAT = r"""
using float8=double;
using Datum=char*;
using errno_t=int;
struct {struct {struct {bool enable_binary_special_o_format;} attr_sql;
                struct {int extra_float_digits; const char* application_name;} attr_common;} attr;} session;
auto u_sess=&session;
#define PG_FUNCTION_ARGS double number
#define PG_GETARG_FLOAT8(i) number
#define palloc malloc
#define palloc0(n) calloc(1,n)
#define pfree_ext free
#define EOK 0
#define MAXDOUBLEWIDTH 128
#define MAXFLOATWIDTH 128
#define securec_check(...) ((void)0)
#define securec_check_ss(...) ((void)0)
#define PG_RETURN_CSTRING(p) return (p)
#define DISPLAY_LEADING_ZERO true
#define snprintf_s(p,n,k,...) snprintf(p,n,__VA_ARGS__)
#define strcpy_s(p,n,s) (strcpy(p,s),0)
#define strncat_s(p,n,s,k) (strncat(p,s,k),0)
int is_infinite(double n){ return isinf(n) ? (n>0 ? 1 : -1) : 0; }
@FUNCTION@
int main(){
    int format,app,idx;
    const char* names[]={"PostgreSQL JDBC Driver","gsql","PostgreSQL JDBC Driver (custom)"};
    double values[]={NAN,INFINITY,-INFINITY,12.5};
    while(cin >> format >> app >> idx) {
        session.attr.attr_common.application_name=names[app];
        session.attr.attr_sql.enable_binary_special_o_format=format;
        char *text=float8out(values[idx]);
        cout << text << '\n';
        free(text);
    }
}
"""


def vectors():
    # Tuples are (1,2,2,4,5,6). Ties at the second row include the third.
    limit = [("6 20 0 -1", "2"), ("6 20 1 -1", "3"), ("6 1 0 -1", "1"),
             ("6 50 0 -1", "3"), ("6 100 0 -1", "6"), ("6 0 0 -1", "0"),
             ("0 20 0 -1", "0"), ("6 0 0 2", "2"), ("6 0 1 2", "3")]
    # Initial head=10, flush_page=5. Result columns: success, start, pending, writes.
    recycle = [("0 3 1 0", "1,15,3,1"), ("0 1 1 0", "1,15,1,1"), ("0 0 1 0", "1,15,0,1"),
               ("12 3 1 0", "1,12,6,1"), ("0 3 0 0", "0,10,8,0"), ("0 3 1 1", "1,10,8,0")]
    normal = ["NaN", "Infinity", "-Infinity", "12.5"]
    special = ["Nan", "Inf", "-Inf", "12.5"]
    floating = [(f"{flag} {client} {i}", (special if flag and client else normal)[i])
                for flag in (0, 1) for client in range(3) for i in range(4)]
    return {"og1": (LIMIT, limit), "og2": (RECYCLE, recycle), "og3": (FLOAT, floating)}


def function(source, signature):
    start = source.index(signature)
    end = source.index("\n}", start) + 2
    return source[start:end]


def source_file(args, directory, revision, relative, sha):
    path = directory / Path(relative).name
    if not path.is_file() and args.fetch:
        data = urllib.request.urlopen(f"{REPO}/{revision}/{relative}", timeout=45).read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError(f"unexpected upstream content: {path.name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError(f"unexpected contents of {path}")
    return data.decode("utf8")


def load(args, case, index):
    parent, fixed, path, before_sha, after_sha, _ = PINS[case]
    if index:
        return source_file(args, args.root / "sealed" / case, fixed, path, after_sha)
    return source_file(args, args.root / "input" / case, parent, path, before_sha)


def prepare(args):
    for case, pin in PINS.items():
        directory = args.root / "input" / case
        load(args, case, 0)
        for path, sha in CONTEXT[case]:
            source_file(args, directory, pin[0], path, sha)
        problem = directory / "problem.md"
        text = ("openGauss 现场记录（基于历史缺陷改写）\n\n" + PROBLEMS[case] + "\r\n").encode()
        if not problem.exists():
            problem.write_bytes(text)
        names = {Path(item[0]).name for item in CONTEXT[case]} | {problem.name, Path(pin[2]).name}
        if problem.read_bytes() != text or {p.name for p in directory.iterdir()} != names:
            raise RuntimeError(f"unexpected task files in {directory}")
        print(case, "verified", len(names), "inputs")


def apply_candidate(case, original, temp, archive):
    patch = archive[case]["patch"].encode("utf8")
    if hashlib.sha256(patch).hexdigest() != PATCHES[case]:
        raise RuntimeError("candidate hash mismatch")
    target = temp / Path(PINS[case][2]).name
    target.write_bytes(original.encode("utf8"))
    subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "-"],
                   cwd=temp, input=patch, check=True, timeout=15)
    return target.read_text(encoding="utf8")


def java_check(java, temp, output):
    # Only the exact application name takes the JDBC text path in the fixture.
    path = temp / "CheckOG.java"
    path.write_text("""
class CheckOG {
    public static void main(String[] args){
        double[] expected={Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, 12.5};
        for(int i=0;i<args.length;i++){
            try {
                double actual=Double.parseDouble(args[i]);
                if(Double.compare(actual,expected[i%4])==0) continue;
            } catch (NumberFormatException ignored) {}
            System.out.println(args[i]);
        }
    }
}
""", encoding="utf8")
    args = output[:4] + output[12:16]
    failed = subprocess.check_output([java, str(path), *args], text=True, timeout=30).splitlines()
    return dict(tests=len(args), passed=len(args) - len(failed), rejected=failed)


# Optional follow-up, deliberately separate from the frozen candidate.
# In this experiment LimitState.fraction carries the raw percent until ExecLimit.
PERCENT_HELPER = r"""
#include <charconv>
#include <cmath>
#include <cstdint>
static int64 CountPercentRows(double percent, size_t rows)
{
    if (!std::isfinite(percent) || percent < 0 || rows > INT64_MAX) {
        ereport(ERROR, (errmsg("invalid FETCH PERCENT arguments")));
        return 0;
    }
    if (rows == 0 || percent == 0) return 0;
    if (percent >= 100) return (int64)rows;

    // Define the contract on the shortest decimal round-tripping to the input
    // float8, BEFORE dividing by 100. This cannot recover lost SQL digits.
    char text[48];
    auto out = std::to_chars(text, text + sizeof(text), percent, std::chars_format::scientific);
    if (out.ec != std::errc()) {
        ereport(ERROR, (errmsg("cannot format percentage")));
        return 0;
    }
    const char* p = text;
    uint64_t mantissa = 0;
    int digits = 0;
    for (; p != out.ptr && *p != 'e'; ++p) {
        if (*p == '.') continue;
        mantissa = mantissa * 10 + (*p - '0');
        ++digits;
    }
    // Scientific notation always has a signed exponent and one leading digit.
    ++p;
    const bool negative = (*p++ == '-');
    int exponent = 0;
    for (; p != out.ptr; ++p) exponent = exponent * 10 + (*p - '0');
    if (negative) exponent = -exponent;
    const int scale = 2 + digits - 1 - exponent;

    // product < 10^17 * 2^63 < 10^36. Positive sub-row results need one row.
    if (scale >= 36) return 1;
    unsigned __int128 divisor = 1;
    for (int i = 0; i < scale; ++i) divisor *= 10;
    const unsigned __int128 product = (unsigned __int128)mantissa * rows;
    return (int64)(product / divisor) + (product % divisor != 0);
}
"""


def percent_revision(source):
    revised = source.replace("static constexpr double PERCENTAGE_BASE = 100;", PERCENT_HELPER.strip())
    revised = revised.replace("DatumGetFloat8(val) / PERCENTAGE_BASE;", "DatumGetFloat8(val); /* raw percent */")
    revised = revised.replace("(int64)(node->fraction * tuple_num);", "CountPercentRows(node->fraction, tuple_num);")
    if "PERCENTAGE_BASE" in revised or "/* raw percent */" not in revised:
        raise RuntimeError("percentage input not revised")
    delta = "".join(difflib.unified_diff(source.splitlines(True), revised.splitlines(True),
                                         "a/nodeLimit.cpp", "b/nodeLimit.cpp"))
    return revised, delta


def percent_checks():
    # Every integral boundary for the selected row counts and both immediately
    # adjacent float8 inputs. Expected counts use exact rational arithmetic.
    for rows in (10, 25, 50, 100, 125, 200, 250, 500, 1000):
        for count in range(1, rows):
            exact = count * 100 / rows
            for tag, value in (("below", math.nextafter(exact, 0.0)), ("exact", exact),
                               ("above", math.nextafter(exact, math.inf))):
                expected = math.ceil(Fraction(repr(value)) * rows / 100)
                if expected != count + int(tag == "above"):
                    raise RuntimeError("unexpected decimal boundary")
                yield tag, f"{rows} {value!r} 0 -1", expected


def check_edges(exe):
    probes = list(percent_checks())
    out = subprocess.check_output([str(exe)], text=True, timeout=30,
                                  input="".join(line + "\n" for _, line, _ in probes)).splitlines()
    if len(probes) != len(out):
        raise RuntimeError("missing decimal probes")
    result = {k: dict(tests=0, failures=0) for k in ("below", "exact", "above")}
    examples = {}
    for (tag, line, expected), actual in zip(probes, out):
        result[tag]["tests"] += 1
        result[tag]["failures"] += int(int(actual) != expected)
        if (line.startswith("100 ") and 6.99 < float(line.split()[1]) < 7.01
                or line.startswith("1000 0.") and 0.899 < float(line.split()[1]) < 0.901):
            examples[line] = dict(expected=expected, actual=int(actual))
    return dict(boundaries=result, examples=examples)


def run_case(args, case, source, temp, followup=None, label=None):
    template, tests = vectors()[case]
    target = function(source, PINS[case][5])
    if case == "og1":
        helper = PERCENT_HELPER if label == "revision" else "static constexpr double PERCENTAGE_BASE = 100;"
        target = helper + "\n" + function(source, "void recompute_limits(LimitState* node)\n{") + "\n" + target
    if case == "og3" and "bool is_req_from_jdbc()" in source:
        target = function(source, "bool is_req_from_jdbc()") + "\n" + target
    if case == "og3" and "bool use_float8_special_o_format()" in source:
        target = function(source, "static inline bool use_float8_special_o_format()") + "\n" + target
    code = temp / "test.cpp"
    exe = temp / "replay.exe"
    code.write_text(COMMON + template.replace("@FUNCTION@", target), encoding="utf8")
    subprocess.run([args.compiler, "-std=c++17", "-O0", str(code), "-o", str(exe)], check=True, timeout=90)
    output = subprocess.run([str(exe)], text=True, capture_output=True, check=True, timeout=10,
                            input="".join(value + "\n" for value, _ in tests)).stdout.splitlines()
    if len(output) != len(tests):
        raise RuntimeError(f"{case}: incomplete output")
    failed = [dict(input=token, expected=expected, actual=actual)
              for (token, expected), actual in zip(tests, output) if actual != expected]
    report = {"tests": len(tests), "passed": len(tests) - len(failed), "failures": failed}
    if case == "og3" and args.java:
        report["java_parse_double"] = java_check(args.java, temp, output)
    if case == "og1":
        # Disclosed after the diagnosis. Excluded from the sealed score.
        probes = ["100 7 0 -1", "1000 0.9 0 -1"]
        observed = subprocess.check_output([str(exe)], text=True, timeout=10,
                                          input="\n".join(probes) + "\n").splitlines()
        if len(observed) != len(probes):
            raise RuntimeError("incomplete decimal probe")
        report["additional_decimal_probes"] = dict(zip(probes, observed))
        if followup is not None:
            followup[label] = check_edges(exe)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(".local/db-blind"))
    parser.add_argument("--compiler", default="g++")
    parser.add_argument("--java", help="Optional JDK 17 java executable for an independent text conversion check.")
    parser.add_argument("--fetch", action="store_true", help="Download missing pinned source files.")
    parser.add_argument("--prepare-only", action="store_true", help="Prepare and verify only the three input sets.")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--percent-report", type=Path, help="Separate post-freeze OG1 decimal experiment.")
    args = parser.parse_args()
    prepare(args)
    if args.prepare_only:
        return
    if not args.report or (args.root / "input").resolve() in args.report.resolve().parents:
        parser.error("supply --report outside the input tree")
    if args.percent_report and ((args.root / "input").resolve() in args.percent_report.resolve().parents
                                or args.percent_report.resolve() == args.report.resolve()):
        parser.error("use a separate --percent-report outside the input tree")
    if os.name == "nt":
        # Keep GCC and the DLLs used by cc1plus from the same MSYS2 installation.
        args.compiler = shutil.which(args.compiler) or args.compiler
        os.environ["PATH"] = str(Path(args.compiler).resolve().parent) + os.pathsep + os.environ["PATH"]
    archive = json.loads(ARCHIVE.read_bytes())
    followup = {} if args.percent_report else None
    report = {"compiler": subprocess.check_output([args.compiler, "--version"], text=True).splitlines()[0],
              "cases": {}}
    if args.java:
        report["java"] = subprocess.check_output([args.java, "--version"], text=True).splitlines()[0]
    for case, pin in PINS.items():
        inputs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (args.root / "input" / case).iterdir()}
        if inputs != archive[case]["input_sha256"]:
            raise RuntimeError(f"changed inputs: {case}")
        with tempfile.TemporaryDirectory(prefix="og-replay-") as directory:
            before = load(args, case, 0)
            candidate = apply_candidate(case, before, Path(directory), archive)
            results = {name: run_case(args, case, source, Path(directory), followup, name)
                       for name, source in (("before", before), ("upstream", load(args, case, 1)),
                                            ("candidate", candidate))}
            if case == "og1" and followup is not None:
                revised, followup["optional_patch"] = percent_revision(before)
                followup["revision_controls"] = run_case(args, case, revised, Path(directory), followup, "revision")
                followup["parent"] = pin[0]
                followup["compiler"] = report["compiler"]
                args.percent_report.write_bytes((json.dumps(followup, indent=2) + "\n").encode())
                if (followup["revision_controls"]["failures"]
                        or any(x["failures"] for x in followup["revision"]["boundaries"].values())):
                    raise RuntimeError("optional decimal experiment failed")
        report["cases"][case] = {"parent": pin[0], "commit": pin[1], "path": pin[2], **results}
        print(case, results)
        if not results["before"]["failures"] or results["upstream"]["failures"]:
            raise RuntimeError("unreproduced defect or unexpected upstream behavior")
    args.report.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode())
    return int(any(r["candidate"]["failures"] or r["candidate"].get("java_parse_double", {}).get("rejected")
                   for r in report["cases"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
