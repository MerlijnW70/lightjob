import importlib.abc
import importlib.machinery
import json
import os
import sys
import tempfile
import threading
import time
import unittest

IMPORT = "<import>"
PYTEST_VALUE_FLAGS = {
    "-c", "-o", "-k", "-m", "-p", "-W", "-r", "-n",
    "--rootdir", "--confcutdir", "--basetemp", "--import-mode", "--override-ini",
    "--ignore", "--ignore-glob", "--deselect", "--tb", "--maxfail", "--durations",
    "--durations-min", "--junitxml", "--junit-prefix", "--capture", "--color",
    "--show-capture", "--pythonwarnings", "--assert", "--log-level", "--log-cli-level",
    "--log-file", "--lfnf", "--last-failed-no-failures",
}


def write_json_atomic(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.replace(tmp, path)


def pytest_option_args(argv):
    options = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            break
        if token.startswith("-"):
            options.append(token)
            if token in PYTEST_VALUE_FLAGS and index + 1 < len(argv):
                index += 1
                options.append(argv[index])
        index += 1
    return options


def norm(path):
    return os.path.normcase(os.path.abspath(path))


class Collect(unittest.TestProgram):
    def runTests(self):
        pass


def collect(argv):
    return Collect(module=None, argv=["python -m unittest", *argv], exit=False).test


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def load_failed(tests):
    return any(type(test).__name__ == "_FailedTest" for test in tests)


class Recorder:
    def __init__(self, targets):
        self.targets = {norm(path) for path in targets}
        self.known = {}
        self.current = IMPORT
        self.hits = {}
        self.restart = None

    def wanted(self, filename):
        path = self.known.get(filename)
        if path is None:
            full = norm(filename)
            path = self.known[filename] = full if full in self.targets else ""
        return path

    def record(self, path, line):
        self.hits.setdefault(path, {}).setdefault(line, set()).add(self.current)

    def switch(self, test_id):
        self.current = test_id
        if self.restart is not None:
            self.restart()


def free_tool_id(monitoring):
    for tool in (monitoring.COVERAGE_ID, 0, 1, 2, 3, 4, 5):
        if monitoring.get_tool(tool) is None:
            return tool
    raise RuntimeError("no free sys.monitoring tool id")


def start_monitoring(recorder):
    monitoring = sys.monitoring
    tool = free_tool_id(monitoring)
    monitoring.use_tool_id(tool, "lightjob")

    def line(code, number):
        path = recorder.wanted(code.co_filename)
        if path:
            recorder.record(path, number)
        return monitoring.DISABLE

    monitoring.register_callback(tool, monitoring.events.LINE, line)
    monitoring.set_events(tool, monitoring.events.LINE)
    recorder.restart = monitoring.restart_events


def start_settrace(recorder):
    def call(frame, event, arg):
        path = recorder.wanted(frame.f_code.co_filename)
        if not path:
            return None

        def local(frame, event, arg):
            if event == "line":
                recorder.record(path, frame.f_lineno)
            return local

        return local

    threading.settrace(call)
    sys.settrace(call)


def pick_tracer(asked):
    if asked == "auto":
        return "monitoring" if hasattr(sys, "monitoring") else "settrace"
    return asked


class CoverResult(unittest.TestResult):
    def __init__(self, recorder):
        super().__init__()
        self.buffer = True
        self.recorder = recorder
        self.times = {}
        self.started = 0.0

    def startTest(self, test):
        self.recorder.switch(test.id())
        self.started = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        self.times[test.id()] = self.times.get(test.id(), 0.0) + time.perf_counter() - self.started
        self.recorder.switch(IMPORT)


def cover(request):
    tracer = pick_tracer(request.get("tracer", "auto"))
    recorder = Recorder(request["targets"])
    if tracer == "monitoring":
        start_monitoring(recorder)
    else:
        start_settrace(recorder)
    tests = list(flatten(collect(request["argv"])))
    if "tests" in request:
        wanted = set(request["tests"])
        tests = [test for test in tests if test.id() in wanted]
    result = CoverResult(recorder)
    unittest.TestSuite(tests).run(result)
    sys.settrace(None)
    threading.settrace(None)
    failed = [test.id() for test, _ in result.failures + result.errors + result.unexpectedSuccesses]
    if load_failed(tests):
        failed.append("loading the tests failed")
    hits = {path: {str(line): sorted(ids) for line, ids in sorted(lines.items())}
            for path, lines in recorder.hits.items()}
    return {
        "tracer": tracer,
        "tests": [{"id": test.id(), "seconds": round(result.times.get(test.id(), 0.0), 6)} for test in tests],
        "failed": failed,
        "hits": hits,
    }


def listing(request):
    return {"tests": [test.id() for test in flatten(collect(request["argv"]))]}


class MutantLoader(importlib.machinery.SourceFileLoader):
    source = ""

    def get_code(self, fullname):
        return compile(self.source, self.path, "exec", dont_inherit=True)

    def get_source(self, fullname):
        return self.source


class MutantFinder(importlib.abc.MetaPathFinder):
    def __init__(self, path, source):
        self.path = norm(path)
        self.source = source

    def find_spec(self, fullname, path, target=None):
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.origin is None or norm(spec.origin) != self.path:
            return None
        loader = MutantLoader(fullname, spec.origin)
        loader.source = self.source
        spec.loader = loader
        return spec


class WatchedResult(unittest.TestResult):
    def __init__(self, limits, out):
        super().__init__()
        self.failfast = True
        self.buffer = True
        self.limits = limits
        self.out = out
        self.current = None
        self.started = 0.0
        self.lock = threading.Lock()

    def startTest(self, test):
        with self.lock:
            self.current = test.id()
            self.started = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        with self.lock:
            self.current = None

    def watch(self):
        while True:
            time.sleep(0.05)
            with self.lock:
                current = self.current
                over = current is not None and time.perf_counter() - self.started > self.limits.get(current, 1e9)
            if over:
                write_json_atomic(self.out, {"ran": self.testsRun, "failures": [], "missing": [], "killed": True,
                                             "timeout": current})
                os._exit(3)


def run(request):
    with open(request["source"], "r", encoding="utf-8", newline="") as handle:
        source = handle.read()
    sys.meta_path.insert(0, MutantFinder(request["target"], source))
    every = list(flatten(collect(request["argv"])))
    wanted = set(request["tests"])
    by_id = {test.id(): test for test in every}
    tests = [by_id[test_id] for test_id in request["tests"] if test_id in by_id]
    missing = sorted(wanted - set(by_id))
    result = WatchedResult(request.get("limits", {}), request["out"])
    threading.Thread(target=result.watch, daemon=True).start()
    if not load_failed(every) and not missing:
        unittest.TestSuite(tests).run(result)
    failures = [test.id() for test, _ in result.failures + result.errors + result.unexpectedSuccesses]
    killed = bool(failures) or bool(missing) or load_failed(every)
    return {"ran": result.testsRun, "failures": failures, "missing": missing, "killed": killed}


def pytest_listing(request):
    import pytest

    found = []

    class Collector:
        def pytest_collection_modifyitems(self, items):
            found.extend(item.nodeid for item in items)

    pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *request["argv"]], plugins=[Collector()])
    return {"tests": found}


def pytest_cover(request):
    import pytest

    tracer = pick_tracer(request.get("tracer", "auto"))
    recorder = Recorder(request["targets"])
    if tracer == "monitoring":
        start_monitoring(recorder)
    else:
        start_settrace(recorder)

    collected = []
    times = {}
    failed = []

    class CoverPlugin:
        def pytest_collection_modifyitems(self, items):
            collected.extend(item.nodeid for item in items)

        def pytest_runtest_setup(self, item):
            recorder.switch(item.nodeid)

        def pytest_runtest_teardown(self, item):
            recorder.switch(IMPORT)

        def pytest_runtest_logreport(self, report):
            if report.when == "call":
                times[report.nodeid] = times.get(report.nodeid, 0.0) + report.duration
            if report.failed and report.nodeid not in failed:
                failed.append(report.nodeid)

    args = [*pytest_option_args(request.get("argv", [])), *request["tests"]] if "tests" in request else request["argv"]
    code = int(pytest.main(["-q", "--no-header", "-p", "no:cacheprovider", *args], plugins=[CoverPlugin()]))
    sys.settrace(None)
    threading.settrace(None)
    if code not in (0, 5) and not failed:
        failed.append("loading the tests failed")
    hits = {path: {str(line): sorted(ids) for line, ids in sorted(lines.items())}
            for path, lines in recorder.hits.items()}
    return {
        "tracer": tracer,
        "tests": [{"id": nodeid, "seconds": round(times.get(nodeid, 0.0), 6)} for nodeid in collected],
        "failed": failed,
        "hits": hits,
    }


def pytest_run(request):
    with open(request["source"], "r", encoding="utf-8", newline="") as handle:
        source = handle.read()
    sys.meta_path.insert(0, MutantFinder(request["target"], source))
    import pytest

    limits = request.get("limits", {})
    out = request["out"]
    lock = threading.Lock()
    state = {"current": None, "started": 0.0, "ran": 0}
    failures = []

    def watch():
        while True:
            time.sleep(0.05)
            with lock:
                current = state["current"]
                over = current is not None and time.perf_counter() - state["started"] > limits.get(current, 1e9)
                ran = state["ran"]
            if over:
                write_json_atomic(out, {"ran": ran, "failures": [], "missing": [], "killed": True, "timeout": current})
                os._exit(3)

    class RunPlugin:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_call(self, item):
            with lock:
                state["current"] = item.nodeid
                state["started"] = time.perf_counter()
            yield
            with lock:
                state["current"] = None

        def pytest_runtest_teardown(self, item):
            with lock:
                state["ran"] += 1

        def pytest_runtest_logreport(self, report):
            if report.failed and report.nodeid not in failures:
                failures.append(report.nodeid)

    threading.Thread(target=watch, daemon=True).start()
    opts = pytest_option_args(request.get("argv", []))
    code = int(pytest.main(["-x", "-q", "--no-header", "-p", "no:cacheprovider", *opts, *request["tests"]],
                           plugins=[RunPlugin()]))
    killed = bool(failures) or code != 0
    return {"ran": state["ran"], "failures": failures, "missing": [], "killed": killed}


def main(argv):
    sys.path[0] = os.getcwd()
    sys.dont_write_bytecode = True
    with open(argv[1], "r", encoding="utf-8") as handle:
        request = json.load(handle)
    if request.get("runner") == "pytest":
        handlers = {"cover": pytest_cover, "list": pytest_listing, "run": pytest_run}
    else:
        handlers = {"cover": cover, "list": listing, "run": run}
    outcome = handlers.get(request["mode"], handlers["run"])(request)
    write_json_atomic(request["out"], outcome)
    if request["mode"] != "run":
        return 0
    return 1 if outcome["killed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
