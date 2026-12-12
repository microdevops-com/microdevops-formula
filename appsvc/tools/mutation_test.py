"""Run appsvc formula mutations against its pytest suite in temporary trees.

    just mutants                 # everything
    just mutants lib/web.py      # one file
    just mutants lib/web.py:web_plan --list

Mutations: flip one comparison operator, flip one True/False, empty one
requisite list (require=, watch=, onchanges=, onchanges_any=). Each mutant
runs the tests that cover its file, with -x:

- formula code (compat.py, edge.py, lib/, blocks/): every test file except
  the helper-script ones; tests/test_emit.py only for edge.py / *.sls and only
  with APPSVC_SALT_IMAGE set (it renders through Salt in docker).
- a helper script files/scripts/<name>/<name>.py: tests/test_<name>.py, plus
  tests/test_scripts.py for the appsvc_* helpers.

killed = a test failed (or collection broke); survived = all tests passed,
i.e. no test notices the change - read those. Exit status: 0 all killed,
1 some survived, 2 a baseline failed, an error or a timeout.
"""

import argparse
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FORMULA_PATTERNS = ("compat.py", "edge.py", "lib/*.py", "blocks/*.py")
SCRIPT_PATTERN = "files/scripts/*/*.py"
EMIT_TEST = "tests/test_emit.py"
COPY_IGNORE = shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".venv", "tools", "docs")
REQUISITES = {"require", "watch", "onchanges", "onchanges_any"}
COMPARISONS = {
    ast.Eq: "!=", ast.NotEq: "==", ast.Lt: "<=", ast.LtE: "<",
    ast.Gt: ">=", ast.GtE: ">", ast.Is: "is not", ast.IsNot: "is",
    ast.In: "not in", ast.NotIn: "in",
}


@dataclass
class Mutation:
    path: Path
    start: int
    end: int
    replacement: bytes
    label: str


def mutations(path, source, function):
    # Pyobjects imports occupy a full line. Mask them for AST parsing only.
    # AST columns are UTF-8 byte offsets into the original lines.
    parsed = re.sub(rb"(?m)^([ \t]*)from salt://[^\n]+", rb"\1pass", source)
    tree = ast.parse(parsed, filename=str(path))
    offsets = [0] + [m.end() for m in re.finditer(b"\n", source)]

    def span(node):
        return (offsets[node.lineno - 1] + node.col_offset,
                offsets[node.end_lineno - 1] + node.end_col_offset)

    roots = [tree] if function is None else [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function]
    if not roots:
        raise ValueError(f"{path} has no function named {function}")

    for root in roots:
        for node in ast.walk(root):
            if isinstance(node, ast.Compare) and len(node.ops) == 1:
                # Keep operands (including their original parentheses) intact.
                # Replacing an operator on a separate line can break line continuation.
                left_end = span(node.left)[1]
                right_start = span(node.comparators[0])[0]
                gap = source[left_end:right_start]
                operator = re.fullmatch(rb"([ \t]*)([=!<>]+|is not|not in|is|in)([ \t]*)", gap)
                if not operator:
                    continue
                start = left_end + operator.start(2)
                end = left_end + operator.end(2)
                replacement = COMPARISONS[type(node.ops[0])]
                # Word operators need whitespace even when the operand starts with '('.
                new = b" " + replacement.encode() + b" "
                label = f"{operator[2].decode()} -> {replacement}"
            elif isinstance(node, ast.Constant) and type(node.value) is bool:
                start, end = span(node)
                new = str(not node.value).encode()
                label = f"{node.value} -> {not node.value}"
            elif isinstance(node, ast.keyword) and node.arg in REQUISITES:
                start, end = span(node.value)
                if source[start:end] == b"[]":
                    continue
                new = b"[]"
                label = f"clear {node.arg}"
            else:
                continue
            yield Mutation(path, start, end, new, f"{path}:{node.lineno}:{node.col_offset + 1} {label}")


def sources():
    formula = sorted(p.relative_to(ROOT) for pattern in FORMULA_PATTERNS for p in ROOT.glob(pattern))
    scripts = sorted(p.relative_to(ROOT) for p in ROOT.glob(SCRIPT_PATTERN)
                     if p.parent.name == p.stem)
    return formula + scripts


def suite_for(path):
    tests = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob("tests/test_*.py"))
    if path.parts[:2] == ("files", "scripts"):
        suite = [f"tests/test_{path.stem}.py"]
        if path.stem.startswith("appsvc_"):
            suite.append("tests/test_scripts.py")
        return tuple(t for t in suite if t in tests)
    script_tests = {f"tests/test_{p.stem}.py" for p in ROOT.glob(SCRIPT_PATTERN)} | {"tests/test_scripts.py"}
    suite = [t for t in tests if t not in script_tests and t != EMIT_TEST]
    if (path == Path("edge.py") or path.suffix == ".sls") and os.environ.get("APPSVC_SALT_IMAGE"):
        suite.append(EMIT_TEST)
    return tuple(suite)


def pytest(work, suite, timeout):
    env = dict(os.environ)
    env.pop("APPSVC_GOLDEN_WRITE", None)        # a mutant must never rewrite a snapshot
    if EMIT_TEST not in suite:
        env.pop("APPSVC_SALT_IMAGE", None)
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *suite],
        cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True)
    try:
        output, _ = process.communicate(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # Helper tests launch subprocesses. A timed-out mutant may still be running there.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise
    return subprocess.CompletedProcess(process.args, process.returncode, output)


def summary(output):
    lines = output.strip().splitlines()
    return lines[-1] if lines else "(no output)"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", nargs="?", help="source path relative to appsvc/, optionally followed by :function")
    parser.add_argument("--list", action="store_true", help="list mutations without running pytest")
    parser.add_argument("--timeout", type=int, default=120, help="seconds per pytest run (default 120)")
    parser.add_argument("--jobs", "-j", type=int, default=os.cpu_count() or 1,
                        help="mutants tested in parallel, one tree copy each (default: CPU count)")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    paths = sources()
    function = None
    if args.target:
        filename, _, function = args.target.partition(":")
        path = Path(filename)
        if path not in paths:
            parser.error("target must be one of: " + ", ".join(map(str, paths)))
        paths = [path]

    texts = {path: (ROOT / path).read_bytes() for path in paths}
    try:
        cases = [case for path, text in texts.items() for case in mutations(path, text, function or None)]
    except ValueError as exc:
        parser.error(str(exc))
    if not cases:
        parser.error("no mutations generated for this target")
    for path in dict.fromkeys(case.path for case in cases):
        if not suite_for(path):
            parser.error(f"no tests cover {path}")
    if args.list:
        for case in cases:
            print(case.label)
        return 0

    counts = Counter()
    survivors = []
    with tempfile.TemporaryDirectory(prefix="appsvc-mutations-") as tmp:
        trees = queue.Queue()
        for n in range(min(args.jobs, len(cases))):
            work = Path(tmp) / str(n) / "appsvc"
            shutil.copytree(ROOT, work, ignore=COPY_IGNORE)
            trees.put(work)

        # Baselines: an unmutated tree must pass and skip nothing: a skipped
        # test (redis_check's without the redis package) lets mutants survive
        # unseen.
        work = trees.queue[0]
        for suite in dict.fromkeys(suite_for(case.path) for case in cases):
            try:
                baseline = pytest(work, suite, args.timeout)
            except subprocess.TimeoutExpired:
                print(f"Baseline timed out: {' '.join(suite)}", file=sys.stderr)
                return 2
            if (baseline.returncode or " passed" not in summary(baseline.stdout)
                    or " skipped" in summary(baseline.stdout)):
                print(baseline.stdout, file=sys.stderr)
                print(f"Baseline did not pass, or skipped tests: {' '.join(suite)}", file=sys.stderr)
                return 2
            print(f"Baseline: {summary(baseline.stdout)}  [{' '.join(suite)}]", flush=True)
        print(f"Testing {len(cases)} mutations, {trees.qsize()} at a time.", flush=True)

        def run(case):
            work = trees.get()
            path = work / case.path
            text = texts[case.path]
            output = ""
            try:
                path.write_bytes(text[:case.start] + case.replacement + text[case.end:])
                result = pytest(work, suite_for(case.path), args.timeout)
                output = result.stdout
                # 1: a test failed; 2: collection failed (the mutant broke an import).
                status = {0: "survived", 1: "killed", 2: "killed"}.get(result.returncode, "error")
            except subprocess.TimeoutExpired:
                status = "timeout"
            finally:
                path.write_bytes(text)
                trees.put(work)
            return case, status, output

        with ThreadPoolExecutor(max_workers=trees.qsize()) as pool:
            for case, status, output in pool.map(run, cases):
                counts[status] += 1
                if status == "survived":
                    survivors.append(case.label)
                if status == "error":
                    print(output, file=sys.stderr)
                print(f"{status:8} {case.label}", flush=True)

    print(", ".join(f"{counts[key]} {key}" for key in ("killed", "survived", "error", "timeout")))
    if survivors:
        print("\nSurvived:\n  " + "\n  ".join(survivors))
    if counts["error"] or counts["timeout"]:
        return 2
    return int(bool(survivors))


if __name__ == "__main__":
    sys.exit(main())
