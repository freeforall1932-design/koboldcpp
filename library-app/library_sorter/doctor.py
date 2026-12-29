"""`sorter.py doctor` — the preflight a real run deserves.

Phase 0 is one live Colab session: a model download, a tunnel, a phone, a library. Every
mistake this catches is one that would otherwise surface at item 40 of that session — a
text-only endpoint, a model that will refuse an ecchi cover, a rules file that never parsed,
an `--out` folder on a full disk, an escalation endpoint that is secretly the primary one.

One line per check, and a non-zero exit when something is a hard failure, so it works both as
a thing a human reads and as a step at the top of a Colab cell. `--json` prints the same data
for a notebook or a UI (see `NHDW_WIRING.md`); nothing here writes a file or calls the model.
"""

import importlib.util
import json
import os
import shutil
import sys
import urllib.request

from pathlib import Path

import librarian

from .common import (
    IMAGE_EXTS,
    MODEL_MODES,
    REVIEW_CATEGORY,
    norm_text,
)
from .media import collect_images
from .model import ABLITERATED_HINTS
from .protobuf import load_backup
from .rules import RuleSet, default_rules

OK = "ok"          # nothing to do
WARN = "warn"      # a run will start, but something will be worse than it should be
FAIL = "fail"      # a run would stall, mislabel, or refuse; fix before starting
SKIP = "skip"      # not applicable to this invocation (no --second-url, no --backup, …)

CONTEXT_FLOOR = 2048        # below this a 1024 px picture plus its answer cannot fit
CONTEXT_COMFORT = 8192      # below this the run is one long description away from truncation
FREE_SPACE_FLOOR = 1 << 30  # 1 GiB: a copy-only sort needs room for a second library


def _check(name, status, detail, hint=""):
    return {"name": name, "status": status, "detail": detail, "hint": hint}


def resolve_url(args):
    """Where the endpoint comes from, or ("", "") when nothing is configured.

    The same order `librarian.resolve_endpoint` uses, but non-fatal: `doctor` is the command
    that is *supposed* to report a missing endpoint rather than exit on it.
    """
    base = str(getattr(args, "url", None) or "").strip()
    source = "--url" if base else ""
    if not base:
        env = str(os.environ.get("KCPP_URL") or "").strip()
        if env:
            base, source = env, "$KCPP_URL"
    if not base:
        for candidate in (Path.cwd() / "koboldcpp_endpoint.json",
                          Path(librarian.SCRIPT_DIR) / "koboldcpp_endpoint.json"):
            if not candidate.is_file():
                continue
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict) and data.get("url"):
                base, source = str(data["url"]), str(candidate)
                break
    base = base.rstrip("/")
    for suffix in ("/api", "/v1"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
    return base, source


def resolve_key(args):
    """`(--api-key | $KCPP_API_KEY | koboldcpp_endpoint.json)`, as (key, source)."""
    key = str(getattr(args, "api_key", None) or "").strip()
    if key:
        return key, "--api-key"
    env = str(os.environ.get("KCPP_API_KEY") or "").strip()
    if env:
        return env, "$KCPP_API_KEY"
    for candidate in (Path.cwd() / "koboldcpp_endpoint.json",
                      Path(librarian.SCRIPT_DIR) / "koboldcpp_endpoint.json"):
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("api_key"):
            return str(data["api_key"]), str(candidate)
    return "", ""


def _get_json(url, include_auth=False, timeout=15):
    return librarian.http_json(url, timeout=timeout, include_auth=include_auth)


def check_endpoint(args):
    """Reachable at all, and what it says its capabilities are."""
    base, source = resolve_url(args)
    if not base:
        return (_check("endpoint", FAIL, "no endpoint configured",
                       "pass --url http://... (the Colab PUBLIC ENDPOINT URL banner), set "
                       "$KCPP_URL, or drop koboldcpp_endpoint.json beside sorter.py"), None, "")
    try:
        info = _get_json(base + "/api/extra/version", include_auth=False)
    except Exception as exc:  # noqa: BLE001 - any transport failure is the finding
        return (_check("endpoint", FAIL, f"{base} not reachable ({type(exc).__name__})",
                       "is the Colab VM still running? a stopped VM and a wrong URL look the "
                       "same from here"), None, base)
    if not isinstance(info, dict):
        return (_check("endpoint", FAIL, f"{base} answered, but not with capability JSON",
                       "is this the KoboldCpp port, or the review slot's port?"), None, base)
    caps = info.get("capabilities") if isinstance(info.get("capabilities"), dict) else info
    version = info.get("version") or "?"
    return (_check("endpoint", OK, f"{base} (KoboldCpp {version}; from {source})",
                   ""), caps, base)


def check_capabilities(caps):
    if caps is None:
        return _check("capabilities", SKIP, "endpoint unreachable — nothing to ask")
    keys = ("llm", "vision", "embeddings", "jinja", "protected")
    shown = ", ".join(f"{key}={caps.get(key)}" for key in keys if key in caps) or "none reported"
    if caps.get("vision") is False:
        return _check("capabilities", FAIL, f"{shown} — vision=false",
                      "load a preset with an mmproj ('Library Sort 8B (Library)' or "
                      "'Library Find 8B (Library)' in colab.ipynb); without one there is no "
                      "image input at all")
    if caps.get("vision") is None:
        return _check("capabilities", WARN, f"{shown} — this build does not report vision",
                      "an older KoboldCpp cannot tell us; run one picture through "
                      "`sorter.py media --dry-run --limit 1` to be sure")
    return _check("capabilities", OK, shown)


def check_model(base, caps):
    """The friendly name, and the abliterated heuristic that makes or breaks a bulk run."""
    if not base:
        return _check("model", SKIP, "endpoint unreachable — nothing to ask")
    try:
        req = urllib.request.Request(
            base + "/v1/models",
            headers=librarian.request_headers(base + "/v1/models"))
        with librarian._open_url(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return _check("model", WARN, f"could not read /v1/models ({type(exc).__name__})",
                      "the abliterated guard is advisory; --require-abliterated would refuse "
                      "here, so check the preset by hand")
    entries = data.get("data") if isinstance(data, dict) else None
    name = str((entries[0] or {}).get("id") or "") if entries else ""
    if not name:
        return _check("model", WARN, "the endpoint does not name its model",
                      "KoboldCpp reports the friendly filename; an unnamed model cannot be "
                      "checked for refusals")
    if any(hint in name.lower() for hint in ABLITERATED_HINTS):
        return _check("model", OK, f"{name} (abliterated/uncensored build recognised)")
    return _check("model", WARN, f"{name} does not look abliterated/uncensored",
                  "refusals on NSFW covers arrive as unparseable answers; see MODEL.md — a "
                  "bulk run over ecchi/explicit art wants an abliterated build")


def check_context(base):
    """The real context window: too small truncates a picture, huge ones cost VRAM."""
    if not base:
        return _check("context", SKIP, "endpoint unreachable — nothing to ask")
    try:
        payload = _get_json(base + "/api/extra/true_max_context_length", include_auth=True)
        value = int((payload or {}).get("value") or 0)
    except Exception as exc:  # noqa: BLE001 - an older build may not have the route
        return _check("context", SKIP, f"this build does not report it ({type(exc).__name__})",
                      "the preset's CustomCtxSize is the number; 16384 for Sort, 32768 for Find")
    if value <= 0:
        return _check("context", SKIP, "reported as 0 — treating it as unknown")
    if value < CONTEXT_FLOOR:
        return _check("context", FAIL, f"{value} tokens",
                      "a 1024 px picture is ~1.3k tokens before the answer starts; raise "
                      "CustomCtxSize in colab.ipynb")
    if value < CONTEXT_COMFORT:
        return _check("context", WARN, f"{value} tokens — tight for a batch",
                      "one 1024 px picture plus its answer fits, a --batch 4 request may not; "
                      "use --batch 1 or the Library Find preset")
    return _check("context", OK, f"{value} tokens")


def check_second(args, primary):
    """An escalation endpoint that cannot answer costs review items, not the run — so: warn."""
    base = str(getattr(args, "second_url", None) or "").strip().rstrip("/")
    if not base:
        return _check("escalation", SKIP, "no --second-url (the escalation pass uses the "
                                          "primary endpoint)")
    if primary and base == primary:
        return _check("escalation", WARN, f"{base} is the primary endpoint",
                      "the second opinion would re-ask the same model; point it at a bigger "
                      "quant, a different model, or drop the flag")
    try:
        info = _get_json(base + "/api/extra/version", include_auth=False)
    except Exception as exc:  # noqa: BLE001
        return _check("escalation", WARN, f"{base} not reachable ({type(exc).__name__})",
                      "ambiguous items will keep their first reading; the run itself is fine")
    if info.get("vision") is False:
        return _check("escalation", WARN, f"{base} reports vision=false",
                      "re-asking with a text-only model fails item by item")
    if not getattr(args, "second_api_key", None):
        return _check("escalation", WARN, f"{base} is up, no --second-api-key",
                      "--api-key is never sent to another origin: a protected escalation "
                      "endpoint needs its own token")
    return _check("escalation", OK, f"{base} (vision=true, own bearer)")


def check_pillow():
    have = importlib.util.find_spec("PIL") is not None
    if have:
        return _check("pillow", OK, "installed — exact dimensions, ≤448 px downscaling")
    return _check("pillow", WARN, "not installed",
                  "the sorter falls back to a file-header probe and cannot downscale; "
                  "`pip install Pillow` if a run is slow or a format will not probe")


def check_rules(args, kind):
    """Parse the file the run will actually use, and say what it will do."""
    path = getattr(args, "rules", None)
    if not path:
        try:
            ruleset = RuleSet(default_rules(kind))
        except ValueError as exc:  # a bug, not a user mistake
            return _check("rules", FAIL, f"the built-in {kind} taxonomy is broken ({exc})"), None
        source = f"built-in {kind} taxonomy"
    else:
        target = Path(path).expanduser()
        if not target.is_file():
            return (_check("rules", FAIL, f"rules file not found: {target}",
                           "`sorter.py init-rules --kind media --out rules.json` writes a "
                           "starter file"), None)
        try:
            spec = json.loads(target.read_text(encoding="utf-8"))
        except OSError as exc:
            return _check("rules", FAIL, f"cannot read {target} ({exc})"), None
        except json.JSONDecodeError as exc:
            return (_check("rules", FAIL, f"{target} is not valid JSON (line {exc.lineno}: "
                                          f"{exc.msg})"), None)
        try:
            ruleset = RuleSet(spec)
        except ValueError as exc:
            return (_check("rules", FAIL, f"{target}: {exc}",
                           "every bucket needs a name; see README's rules schema"), None)
        source = str(target)
    detail = (f"{source}: {len(ruleset.buckets)} bucket(s), default "
              f"{ruleset.default_bucket!r}, mode {ruleset.mode}")
    if len(ruleset.buckets) < 2:
        return _check("rules", WARN, detail, "one bucket means every picture lands there"), ruleset
    if ruleset.mode not in MODEL_MODES:
        return (_check("rules", WARN, f"{detail} — mode {ruleset.mode!r} is not one of "
                                      f"{', '.join(MODEL_MODES)}", "the run will refuse to start"),
                ruleset)
    return _check("rules", OK, detail), ruleset


def check_input(args, kind):
    """How much work is actually queued, and whether it is the thing you think it is."""
    if kind == "mihon":
        backup = getattr(args, "backup", None)
        if not backup:
            return _check("input", SKIP, "pass --backup FILE to check a Mihon library"), None
        target = Path(backup).expanduser()
        if not target.is_file():
            return (_check("input", FAIL, f"backup not found: {target}"), None)
        try:
            loaded, container = load_backup(str(target))
        except Exception as exc:  # noqa: BLE001 - a corrupt backup is the finding
            return (_check("input", FAIL, f"{target.name} will not open ({type(exc).__name__}: "
                                          f"{exc})", "is it a .tachibk / .proto / .proto.gz?"),
                    None)
        detail = (f"{len(loaded.mangas)} entries, {len(loaded.categories)} categories "
                  f"({container}, {target.stat().st_size / 1024:.0f} KB)")
        report = target.with_name(target.name + ".report.jsonl")
        if report.is_file():
            detail += f"; a previous report exists ({report.name})"
        has_review = any(norm_text(category.name) == norm_text(REVIEW_CATEGORY)
                         for category in loaded.categories)
        if has_review:
            detail += f"; {REVIEW_CATEGORY!r} present — there are questions waiting"
        return (_check("input", OK, detail), len(loaded.mangas))
    source = getattr(args, "input", None)
    if not source:
        return _check("input", SKIP, "pass --input DIR to check a picture folder"), None
    target = Path(source).expanduser()
    if target.is_file():
        files = [target]
    elif target.is_dir():
        files = collect_images(target, recursive=not getattr(args, "no_recursive", False),
                               exts=set(IMAGE_EXTS))
    else:
        return (_check("input", FAIL, f"folder not found: {target}"), None)
    if not files:
        return (_check("input", FAIL, f"no pictures under {target}",
                       f"looked for {', '.join(sorted(IMAGE_EXTS))}"), None)
    total = sum(path.stat().st_size for path in files if path.is_file())
    return (_check("input", OK, f"{len(files)} picture(s), {total / (1 << 20):.1f} MB, "
                                f"under {target}"), len(files))


def check_output(args, kind):
    """A copy-only sort needs room for a second copy of the library, and a writable parent."""
    target = getattr(args, "out", None)
    if not target:
        return _check("output", SKIP, "pass --out PATH to check the destination"), None
    path = Path(target).expanduser()
    anchor = path if path.is_dir() else path.parent
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    if not anchor.is_dir():
        return (_check("output", FAIL, f"{path}: no usable parent directory"), None)
    if not os.access(anchor, os.W_OK):
        return (_check("output", FAIL, f"{anchor} is not writable",
                       "the run stages every file before promoting it, so it needs write "
                       "access to the parent as well as the folder"), None)
    try:
        usage = shutil.disk_usage(anchor)
    except OSError:
        return (_check("output", WARN, f"{anchor} is writable (free space unknown)"), anchor)
    free = usage.free
    detail = f"{path} (parent {anchor} writable, {free / (1 << 30):.1f} GB free)"
    if free < FREE_SPACE_FLOOR:
        return (_check("output", FAIL, detail,
                       "a copy-only sort writes a second copy of the library; free some space "
                       "or use --move with a destination on the same filesystem"), anchor)
    return (_check("output", OK, detail), anchor)


def check_overlap(args):
    source = getattr(args, "input", None)
    target = getattr(args, "out", None)
    if not source or not target:
        return _check("overlap", SKIP, "needs both --input and --out")
    src = Path(source).expanduser().resolve()
    out = Path(target).expanduser().resolve()
    if out == src or src in out.parents:
        return _check("overlap", WARN, "the output folder is inside the input folder",
                      "the sorted copies would be re-scanned on the next run; pick a "
                      "separate --out")
    return _check("overlap", OK, "output and input are separate trees")


def check_session(args):
    target = getattr(args, "session_dir", None)
    if not target:
        return _check("session", SKIP, "no --session-dir (only the browser copy of a Mihon "
                                       "review survives a restart)")
    path = Path(target).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return _check("session", FAIL, f"{path} is not writable ({exc})",
                      "staged Mihon answers would be lost on a restart")
    return _check("session", OK, f"{path} writable (staged answers survive a restart)")


CHECKS = ("endpoint", "capabilities", "model", "context", "escalation", "pillow", "rules",
          "input", "output", "overlap", "session")


def doctor_report(args):
    """Every check, as data: used by the printer, `--json`, and the tests."""
    kind = (getattr(args, "kind", None) or "").strip().lower()
    if kind not in ("media", "mihon"):
        kind = "mihon" if getattr(args, "backup", None) else "media"
    args.kind = kind

    endpoint, caps, base = check_endpoint(args)
    report = [
        endpoint,
        check_capabilities(caps),
        check_model(base, caps),
        check_context(base),
        check_second(args, base),
        check_pillow(),
    ]
    rules, _ruleset = check_rules(args, kind)
    report.append(rules)
    source, count = check_input(args, kind)
    report.append(source)
    output, _anchor = check_output(args, kind)
    report.append(output)
    report.append(check_overlap(args))
    report.append(check_session(args))

    failures = sum(1 for check in report if check["status"] == FAIL)
    warnings = sum(1 for check in report if check["status"] == WARN)
    return {
        "ok": failures == 0,
        "kind": kind,
        "failures": failures,
        "warnings": warnings,
        "checks": report,
        "next": _next_step(args, kind, report, count),
    }


def _next_step(args, kind, report, count):
    """The command to run once the failures are gone — the point of a preflight."""
    if any(check["status"] == FAIL for check in report):
        return ""
    if kind == "mihon":
        backup = getattr(args, "backup", None)
        if not backup:
            return "python3 sorter.py mihon --backup mihon.tachibk --out mihon.sorted.tachibk --dry-run"
        stem = Path(backup).expanduser()
        return (f"python3 sorter.py mihon --backup {stem} --out {stem.with_suffix('.sorted.tachibk')} "
                "--dry-run")
    source = getattr(args, "input", None)
    target = getattr(args, "out", None)
    if source and target:
        return f"python3 sorter.py media --input {source} --out {target} --limit 5 --dry-run"
    return "python3 sorter.py media --input DIR --out DIR --limit 5 --dry-run"


_SYMBOLS = {OK: "ok  ", WARN: "warn", FAIL: "FAIL", SKIP: "skip"}


def render(report):
    """One aligned table a human can read on a phone screen."""
    lines = [f"sorter.py doctor — {report['kind']} run, {len(report['checks'])} check(s)", ""]
    width = max(len(check["name"]) for check in report["checks"])
    for check in report["checks"]:
        lines.append(f"  {_SYMBOLS.get(check['status'], check['status'])}  "
                     f"{check['name'].ljust(width)}  {check['detail']}")
        if check["hint"] and check["status"] in (FAIL, WARN):
            lines.append(f"        {' ' * width}  → {check['hint']}")
    lines.append("")
    if report["failures"]:
        lines.append(f"{report['failures']} failure(s), {report['warnings']} warning(s) — "
                     "fix the failures before a real run")
    elif report["warnings"]:
        lines.append(f"ready to run, with {report['warnings']} warning(s)")
    else:
        lines.append("ready to run")
    if report["next"]:
        lines.append("")
        lines.append(f"next: {report['next']}")
    return "\n".join(lines)


def cmd_doctor(args):
    """`sorter.py doctor` — print the report, exit 1 if anything is a hard failure."""
    report = doctor_report(args)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        print(render(report))
    if not report["ok"]:
        sys.exit(1)
    return report
