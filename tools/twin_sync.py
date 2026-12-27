#!/usr/bin/env python3
"""Check and safely synchronize the video/manga twin contract.

The split gives each domain its own package, but the *shared* parts of the
drive-thru UI/API must stay in step:

  video-enhancer/         video-only   (upscale + frame interpolation + encode)
  manga-picture-upscale/  still-image  (upscale + encode, strip slicing)

`check` validates TWIN.md byte-equality, the shared manifest sections, the
real preset payloads (loaded from each package), and the required UI control
IDs.  `review` prints the manual mirror/adapt/drop checklist.  `sync` copies
only TWIN.md and the shared manifest sections; it never rewrites application
Python, HTML, or processing logic.
"""
from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = {
    "video": ROOT / "video-enhancer",
    "manga": ROOT / "manga-picture-upscale",
}
PACKAGES = {"video": "video_enhancer", "manga": "manga_picture_upscale"}
MANIFEST = "twin_features.json"
POLICY = "TWIN.md"
UI_FILES = {
    "video": FOLDERS["video"] / "video_enhancer" / "server.py",
    "manga": FOLDERS["manga"] / "manga_picture_upscale" / "ui.py",
}
# Python-side contract: a shared feature may name a symbol that must be
# defined in each package's server module (e.g. the CORS allowlist helper).
SOURCE_FILES = {
    "video": FOLDERS["video"] / "video_enhancer" / "server.py",
    "manga": FOLDERS["manga"] / "manga_picture_upscale" / "server.py",
}
# The preset-payload entry point each package exposes for the UI.
PAYLOAD_FUNCS = {"video": "_presets_payload", "manga": "presets_payload"}
_MISSING = object()


class TwinError(RuntimeError):
    pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TwinError(f"cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise TwinError(f"{path} must contain a JSON object")
    return value


def _manifest(folder: str) -> dict[str, Any]:
    return _read_json(FOLDERS[folder] / MANIFEST)


def _get_path(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _payloads() -> dict[str, dict[str, Any]]:
    result = {}
    for name, func in PAYLOAD_FUNCS.items():
        program = (
            "import json,sys;sys.path.insert(0,sys.argv[1]);"
            f"from {PACKAGES[name]}.server import {func} as f;"
            "print(json.dumps(f()))"
        )
        try:
            proc = subprocess.run(
                [sys.executable, "-c", program, str(FOLDERS[name])],
                cwd=ROOT, capture_output=True, text=True, timeout=45)
        except subprocess.TimeoutExpired as exc:
            raise TwinError(f"could not load {name} preset payload: timeout") from exc
        if proc.returncode:
            lines = (proc.stderr or proc.stdout).strip().splitlines()
            raise TwinError(f"could not load {name} preset payload: "
                            + (lines[-1] if lines else f"exit {proc.returncode}"))
        try:
            value = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise TwinError(f"{name} preset payload is not JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise TwinError(f"{name} preset payload must be an object")
        result[name] = value
    return result


def _compare(rule: str, video: Any, manga: Any) -> bool:
    if rule == "equal":
        return video == manga
    if rule == "manga_subset_video":
        if not isinstance(video, (list, tuple, set)) or not isinstance(manga, (list, tuple, set)):
            return False
        return bool(manga) and set(manga).issubset(set(video))
    raise TwinError(f"unknown comparison rule: {rule}")


def _has_id(source: str, element_id: str) -> bool:
    return f'id="{element_id}"' in source or f"id='{element_id}'" in source


def check() -> list[str]:
    """Return contract errors; an empty list means the twin check passed."""
    errors: list[str] = []
    manifests = {}
    try:
        for name, folder in FOLDERS.items():
            if not folder.is_dir():
                errors.append(f"{name}: missing package folder {folder.name}/")
            if not (folder / POLICY).is_file():
                errors.append(f"{name}: missing {POLICY}")
            if not (folder / MANIFEST).is_file():
                errors.append(f"{name}: missing {MANIFEST}")
            else:
                manifests[name] = _manifest(name)
        if len(manifests) != 2:
            return errors
        if (FOLDERS["video"] / POLICY).read_text(encoding="utf-8") != \
                (FOLDERS["manga"] / POLICY).read_text(encoding="utf-8"):
            errors.append("TWIN.md differs between video and manga")
        for key in ("shared_features", "domain_exclusions"):
            if manifests["video"].get(key) != manifests["manga"].get(key):
                errors.append(f"{key} differs between video and manga manifests")
        if errors:
            return errors

        features = manifests["video"].get("shared_features")
        exclusions = manifests["video"].get("domain_exclusions")
        if not isinstance(features, list) or not features:
            return ["shared_features must be a non-empty list"]
        if not isinstance(exclusions, dict):
            return ["domain_exclusions must be an object"]
        ids = [item.get("id") for item in features if isinstance(item, dict)]
        if len(ids) != len(features) or len(set(ids)) != len(ids) \
                or any(not isinstance(item, str) or not item for item in ids):
            return ["shared_features must have unique non-empty string ids"]

        payloads = _payloads()
        ui = {}
        for name, path in UI_FILES.items():
            try:
                ui[name] = path.read_text(encoding="utf-8")
            except OSError as exc:
                errors.append(f"{name}: cannot read UI source {path}: {exc}")
        source = {}
        for name, path in SOURCE_FILES.items():
            try:
                source[name] = path.read_text(encoding="utf-8")
            except OSError as exc:
                errors.append(f"{name}: cannot read server source {path}: {exc}")

        for feature in features:
            feature_id = feature.get("id", "<unknown>")
            api_key = feature.get("api_key")
            rule = feature.get("comparison")
            if not isinstance(api_key, str) or not isinstance(rule, str):
                errors.append(f"{feature_id}: api_key and comparison are required")
                continue
            video_value = _get_path(payloads["video"], api_key)
            manga_value = _get_path(payloads["manga"], api_key)
            if video_value is _MISSING or manga_value is _MISSING:
                errors.append(f"{feature_id}: missing API key {api_key}")
            elif not _compare(rule, video_value, manga_value):
                errors.append(f"{feature_id}: {api_key} mismatch "
                              f"(video={video_value!r}, manga={manga_value!r}, rule={rule})")
            for name in ("video", "manga"):
                markers = feature.get(f"{name}_ui", [])
                if not isinstance(markers, list):
                    errors.append(f"{feature_id}: {name}_ui must be a list")
                    continue
                for marker in markers:
                    if not _has_id(ui.get(name, ""), str(marker)):
                        errors.append(f"{feature_id}: {name} UI missing id={marker!r}")
            symbol = feature.get("source_symbol")
            if symbol is not None:
                if not isinstance(symbol, str) or not symbol:
                    errors.append(f"{feature_id}: source_symbol must be a string")
                else:
                    for name in ("video", "manga"):
                        if f"def {symbol}(" not in source.get(name, ""):
                            errors.append(f"{feature_id}: {name} server missing "
                                          f"def {symbol}(...)")

        # Still-image controls must not leak back into the video UI/API,
        # and video-only controls must not appear in the still-image side.
        for element_id in exclusions.get("video_ui_ids", []):
            if _has_id(ui.get("video", ""), str(element_id)):
                errors.append(f"video UI contains forbidden still-image control {element_id!r}")
        for key in exclusions.get("video_api_keys", []):
            if key in payloads["video"]:
                errors.append(f"video API contains forbidden still-image key {key!r}")
        for element_id in exclusions.get("manga_ui_ids", []):
            if _has_id(ui.get("manga", ""), str(element_id)):
                errors.append(f"manga UI contains forbidden video control {element_id!r}")
        for key in exclusions.get("manga_api_keys", []):
            if key in payloads["manga"]:
                errors.append(f"manga API contains forbidden video key {key!r}")
        for name, expected in exclusions.get("domain_capabilities", {}).items():
            capabilities = payloads[name].get("capabilities", {})
            for key, value in expected.items():
                if capabilities.get(key) is not value:
                    errors.append(f"{name}: capabilities.{key} must be {value!r}, "
                                  f"got {capabilities.get(key)!r}")
        return errors
    except (TwinError, OSError) as exc:
        return [str(exc)]


def _changed_files() -> list[str]:
    roots = [str(FOLDERS["video"].relative_to(ROOT)),
             str(FOLDERS["manga"].relative_to(ROOT))]
    commands = [
        ["git", "diff", "--name-only", "--", *roots],
        ["git", "diff", "--cached", "--name-only", "--", *roots],
        ["git", "ls-files", "--others", "--exclude-standard", "--", *roots],
    ]
    files = set()
    for command in commands:
        proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        if proc.returncode == 0:
            files.update(line for line in proc.stdout.splitlines() if line)
    return sorted(files)


def review() -> int:
    print("Twin review checklist (manual mirror/adapt/drop decisions):")
    files = _changed_files()
    if not files:
        print("  No changed files reported in the companion folders.")
    for path in files:
        print(f"  - {path}")
    print("\nFor every UI/logic change:")
    print("  1. Mirror only shared features that make sense in both domains.")
    print("  2. Adapt media types, catalogs, API fields, token headers, and job protocols.")
    print("  3. Drop video-only features from manga and manga-only UI from video.")
    print("  4. Update both manifests for shared changes; record exceptions.")
    print("  5. Run: python3 tools/twin_sync.py check")
    print("\nAutomatic sync is limited to TWIN.md and shared manifest sections;")
    print("application source is never rewritten by this tool.")
    return 0


def sync(source: str, apply: bool = False) -> int:
    """Synchronize only shared policy/manifest data; dry run by default."""
    target = "manga" if source == "video" else "video"
    try:
        source_manifest = _manifest(source)
        target_manifest = _manifest(target)
        for key in ("schema_version", "shared_features", "domain_exclusions"):
            if key in source_manifest:
                target_manifest[key] = source_manifest[key]
        target_path = FOLDERS[target] / MANIFEST
        old_text = target_path.read_text(encoding="utf-8")
        new_text = json.dumps(target_manifest, indent=2, ensure_ascii=False) + "\n"
        policy_path = FOLDERS[target] / POLICY
        old_policy = policy_path.read_text(encoding="utf-8")
        source_policy = (FOLDERS[source] / POLICY).read_text(encoding="utf-8")
        if not apply:
            if old_text != new_text:
                print("".join(difflib.unified_diff(
                    old_text.splitlines(True), new_text.splitlines(True),
                    fromfile=str(target_path), tofile=str(target_path) + " (synced)")))
            if old_policy != source_policy:
                print("".join(difflib.unified_diff(
                    old_policy.splitlines(True), source_policy.splitlines(True),
                    fromfile=str(policy_path), tofile=str(policy_path) + " (synced)")))
            if old_text == new_text and old_policy == source_policy:
                print("Shared policy/manifest already synchronized.")
            print("Dry run only: no application source was changed.")
            return 0
        if old_text != new_text:
            target_path.write_text(new_text, encoding="utf-8")
        if old_policy != source_policy:
            policy_path.write_text(source_policy, encoding="utf-8")
        print(f"Synchronized shared policy/manifest: {source} -> {target}")
        print("UI/logic changes still require manual mirror/adapt/drop review.")
        return 0
    except (TwinError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="check manifests, API payloads, and UI controls")
    sub.add_parser("review", help="print a manual mirror/adapt/drop checklist")
    sync_parser = sub.add_parser("sync", help="sync shared policy/manifest only")
    sync_parser.add_argument("--source", choices=sorted(FOLDERS), required=True)
    sync_parser.add_argument("--apply", action="store_true",
                             help="write target files; default is a dry run")
    args = parser.parse_args(argv)
    if args.command == "check":
        errors = check()
        if errors:
            for error in errors:
                print(f"ERROR: {error}", file=sys.stderr)
            return 1
        manifest = _manifest("video")
        print(f"twin contract: OK ({len(manifest['shared_features'])} shared features, "
              f"{len(manifest['domain_exclusions'].get('video_ui_ids', []))} video-only "
              f"UI ids, {len(manifest['domain_exclusions'].get('manga_ui_ids', []))} "
              f"manga-only UI ids)")
        return 0
    if args.command == "review":
        return review()
    return sync(args.source, apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
