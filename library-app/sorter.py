#!/usr/bin/env python3
"""sorter.py — entry point and public surface; the code lives in `library_sorter/`.

Two modes, one engine:

  mihon   read a Mihon/Tachiyomi backup, decide a category per entry, write a NEW backup
  media   copy pictures from a folder into `out/<bucket>/` with a resumable manifest

Run `python3 sorter.py --help` for the flags (the parser lives in `library_sorter/cli.py`,
which is also where the long description above comes from).

Layout, in dependency order — each module imports only the ones before it:

  common     settings, errors, paths, atomic writes, sidecars, slugs
  protobuf   the `.tachibk` reader/writer
  rules      rules.json, buckets, prompts, decisions
  journal    the review journal and its session file
  model      the KoboldCpp client: chat, vision check, decision cache
  suggest    `suggest` / `init-rules`: learn rules from a backup
  review     answers file, destinations, the per-pass options
  media      the picture flow, its review queue, re-ask
  mihon      the backup flow, ComicInfo.xml, its review queue
  doctor     `doctor`: the preflight a real run deserves
  slot       `serve`: routes, token, containment, the two-pane page
  cli        the parser, `main`, and the three small commands

Every name they define is re-exported here, so `sorter.pb_fields(...)`, `import sorter` and
`from sorter import ...` keep working: this file is a facade, not a second copy.
"""

import sys
from pathlib import Path

# `library-app/` must be importable before the package below is: the Colab cell runs this file
# as a script, and `librarian`/`library_sorter` live beside it.
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# Everything below is re-exported, never redefined: `as NAME` keeps pyflakes honest.

from library_sorter.common import (  # noqa: E402
    COMICINFO_NAME as COMICINFO_NAME,
    EXTRA_EXTS as EXTRA_EXTS,
    IMAGE_EXTS as IMAGE_EXTS,
    MANIFEST_NAME as MANIFEST_NAME,
    MODEL_MODES as MODEL_MODES,
    ModelError as ModelError,
    NAMESPACES as NAMESPACES,
    REJECT_DIR as REJECT_DIR,
    REPORT_NAME as REPORT_NAME,
    RETRY_SLEEP as RETRY_SLEEP,
    REVIEW_CATEGORY as REVIEW_CATEGORY,
    REVIEW_DIR as REVIEW_DIR,
    REVIEW_MANIFEST as REVIEW_MANIFEST,
    SlotError as SlotError,
    SlugRegistry as SlugRegistry,
    TAXONOMY_NAME as TAXONOMY_NAME,
    _move_file as _move_file,
    _move_with_sidecar as _move_with_sidecar,
    _patch_sidecar as _patch_sidecar,
    _probability as _probability,
    _sidecar_of as _sidecar_of,
    atomic_write_bytes as atomic_write_bytes,
    chunked as chunked,
    die as die,
    info as info,
    is_loopback as is_loopback,
    norm_text as norm_text,
    now_iso as now_iso,
    parse_qs as parse_qs,
    sha256_file as sha256_file,
    slugify as slugify,
    unique_destination as unique_destination,
    urlparse_module as urlparse_module,
    warn as warn,
)

from library_sorter.protobuf import (  # noqa: E402
    MihonBackup as MihonBackup,
    MihonCategory as MihonCategory,
    MihonManga as MihonManga,
    _looks_like_backup_proto as _looks_like_backup_proto,
    _pb_read_varint as _pb_read_varint,
    load_backup as load_backup,
    pb_all as pb_all,
    pb_encode as pb_encode,
    pb_fields as pb_fields,
    pb_get as pb_get,
    pb_int as pb_int,
    pb_text as pb_text,
    pb_varint as pb_varint,
    unwrap_backup as unwrap_backup,
    wrap_backup as wrap_backup,
)

from library_sorter.rules import (  # noqa: E402
    Bucket as Bucket,
    Haystack as Haystack,
    MEDIA_PROMPT as MEDIA_PROMPT,
    MIHON_PROMPT as MIHON_PROMPT,
    RuleSet as RuleSet,
    SECOND_OPINION_PROMPT as SECOND_OPINION_PROMPT,
    SORT_PERSONA as SORT_PERSONA,
    _LABEL_LOOKUP as _LABEL_LOOKUP,
    _LABEL_SYNONYMS as _LABEL_SYNONYMS,
    _bucket_menu as _bucket_menu,
    _reply_ambiguous as _reply_ambiguous,
    _term_hit as _term_hit,
    _terms as _terms,
    candidate_buckets as candidate_buckets,
    canon_label as canon_label,
    default_bucket as default_bucket,
    default_rules as default_rules,
    load_rules as load_rules,
    looks_ambiguous as looks_ambiguous,
    make_decision as make_decision,
    media_haystack as media_haystack,
    media_prompt as media_prompt,
    mihon_haystack as mihon_haystack,
    mihon_prompt as mihon_prompt,
    resolve_bucket as resolve_bucket,
    review_question as review_question,
    rules_fingerprint as rules_fingerprint,
)

from library_sorter.journal import (  # noqa: E402
    JOURNAL_MAX_BYTES as JOURNAL_MAX_BYTES,
    JOURNAL_ROTATED as JOURNAL_ROTATED,
    REVIEW_JOURNAL as REVIEW_JOURNAL,
    REVIEW_SESSION as REVIEW_SESSION,
    _SESSION_LOCK as _SESSION_LOCK,
    _entry_id as _entry_id,
    _journal_path as _journal_path,
    _session_path as _session_path,
    journal_append as journal_append,
    read_journal as read_journal,
    read_session as read_session,
    replay_staged as replay_staged,
    staged_changes as staged_changes,
    write_session as write_session,
)

from library_sorter.model import (  # noqa: E402
    ABLITERATED_HINTS as ABLITERATED_HINTS,
    DecisionCache as DecisionCache,
    cache_worthy as cache_worthy,
    chat as chat,
    check_model as check_model,
    check_second as check_second,
    require_vision as require_vision,
    second_endpoint as second_endpoint,
)

from library_sorter.suggest import (  # noqa: E402
    collect_suggestions as collect_suggestions,
    confirm_suggestions as confirm_suggestions,
    write_jsonl as write_jsonl,
    write_learned_rules as write_learned_rules,
)

from library_sorter.review import (  # noqa: E402
    Answers as Answers,
    ReviewOptions as ReviewOptions,
    _answered as _answered,
    _ask as _ask,
    _choose_bucket as _choose_bucket,
    _review_destination as _review_destination,
    _rewrite_manifest_paths as _rewrite_manifest_paths,
    _wanted_bucket as _wanted_bucket,
    load_answers as load_answers,
)

from library_sorter.media import (  # noqa: E402
    _DOWNLOAD_WARNINGS as _DOWNLOAD_WARNINGS,
    _ambiguous_groups as _ambiguous_groups,
    _bucket_of as _bucket_of,
    _download_warning as _download_warning,
    _media_destination as _media_destination,
    classify_images as classify_images,
    cmd_media as cmd_media,
    collect_images as collect_images,
    decide_media as decide_media,
    fetch_thumbnail as fetch_thumbnail,
    media_apply_answers as media_apply_answers,
    media_recheck as media_recheck,
    media_review_queue as media_review_queue,
    merge_second_opinion as merge_second_opinion,
    model_knob as model_knob,
    normalize_media_reply as normalize_media_reply,
    pick_reply as pick_reply,
    prepare_image_item as prepare_image_item,
    probe_image as probe_image,
    review_media as review_media,
    second_opinion as second_opinion,
)

from library_sorter.mihon import (  # noqa: E402
    COMICINFO_CLEAN as COMICINFO_CLEAN,
    _manga_prompt_item as _manga_prompt_item,
    _mihon_second_opinion as _mihon_second_opinion,
    _model_classify_image as _model_classify_image,
    _model_classify_text as _model_classify_text,
    _split_list as _split_list,
    _xml_text as _xml_text,
    cmd_mihon as cmd_mihon,
    mihon_review_queue as mihon_review_queue,
    resolve_local_folder as resolve_local_folder,
    review_mihon as review_mihon,
    update_comicinfo as update_comicinfo,
)

from library_sorter.doctor import (  # noqa: E402
    CHECKS as CHECKS,
    CONTEXT_FLOOR as CONTEXT_FLOOR,
    FAIL as FAIL,
    OK as OK,
    SKIP as SKIP,
    WARN as WARN,
    check_capabilities as check_capabilities,
    check_context as check_context,
    check_endpoint as check_endpoint,
    check_input as check_input,
    check_model as check_model_status,
    check_output as check_output,
    check_overlap as check_overlap,
    check_pillow as check_pillow,
    check_rules as check_rules,
    check_second as check_second_endpoint,
    cmd_doctor as cmd_doctor,
    doctor_report as doctor_report,
    render as render_doctor,
    resolve_key as resolve_key,
    resolve_url as resolve_url,
)

from library_sorter.slot import (  # noqa: E402
    DOCS as DOCS,
    DOCTOR_TTL as DOCTOR_TTL,
    DRAIN_CEILING as DRAIN_CEILING,
    JOB_CACHE_LIMIT as JOB_CACHE_LIMIT,
    REVIEW_PAGE as REVIEW_PAGE,
    SLOT_NAME as SLOT_NAME,
    START_PAGE as START_PAGE,
    SLOT_TOKEN_HEADER as SLOT_TOKEN_HEADER,
    SLOT_VERSION as SLOT_VERSION,
    _DOCTOR_CACHE as _DOCTOR_CACHE,
    _PAGE_CACHE as _PAGE_CACHE,
    _drain_body as _drain_body,
    _slot_classify as _slot_classify,
    _slot_multipart as _slot_multipart,
    _slot_review as _slot_review,
    _slot_ruleset as _slot_ruleset,
    _slot_sort_mihon as _slot_sort_mihon,
    cmd_serve as cmd_serve,
    doc_text as doc_text,
    doctor_args as doctor_args,
    doctor_payload as doctor_payload,
    review_page_html as review_page_html,
    slot_health as slot_health,
    start_page_html as start_page_html,
)

from library_sorter.cli import (  # noqa: E402
    SORTER_VERSION as SORTER_VERSION,
    build_parser as build_parser,
    cmd_init_rules as cmd_init_rules,
    cmd_review as cmd_review,
    cmd_suggest as cmd_suggest,
    main as main,
)

# The modules behind this facade, in dependency order: each one may import only the ones
# above it (and `slot` borrows the parser from `cli` lazily, so nothing imports back here).
__all_modules__ = (
    "common", "protobuf", "rules", "journal", "model", "suggest", "review",
    "media", "mihon", "doctor", "slot", "cli",
)

__all__ = [

    # library_sorter.doctor

    "CHECKS",

    "CONTEXT_FLOOR",

    "FAIL",

    "OK",

    "SKIP",

    "WARN",

    "check_capabilities",

    "check_context",

    "check_endpoint",

    "check_input",

    "check_model_status",

    "check_output",

    "check_overlap",

    "check_pillow",

    "check_rules",

    "check_second_endpoint",

    "cmd_doctor",

    "doctor_report",

    "render_doctor",

    "resolve_key",

    "resolve_url",


    # library_sorter.common

    "COMICINFO_NAME",

    "EXTRA_EXTS",

    "IMAGE_EXTS",

    "MANIFEST_NAME",

    "MODEL_MODES",

    "ModelError",

    "NAMESPACES",

    "REJECT_DIR",

    "REPORT_NAME",

    "RETRY_SLEEP",

    "REVIEW_CATEGORY",

    "REVIEW_DIR",

    "REVIEW_MANIFEST",

    "TAXONOMY_NAME",

    "SlotError",

    "SlugRegistry",

    "_move_file",

    "_move_with_sidecar",

    "_patch_sidecar",

    "_probability",

    "_sidecar_of",

    "atomic_write_bytes",

    "chunked",

    "die",

    "info",

    "is_loopback",

    "norm_text",

    "now_iso",

    "parse_qs",

    "sha256_file",

    "slugify",

    "unique_destination",

    "urlparse_module",

    "warn",

    # library_sorter.protobuf

    "MihonBackup",

    "MihonCategory",

    "MihonManga",

    "_looks_like_backup_proto",

    "_pb_read_varint",

    "load_backup",

    "pb_all",

    "pb_encode",

    "pb_fields",

    "pb_get",

    "pb_int",

    "pb_text",

    "pb_varint",

    "unwrap_backup",

    "wrap_backup",

    # library_sorter.rules

    "Bucket",

    "Haystack",

    "MEDIA_PROMPT",

    "MIHON_PROMPT",

    "RuleSet",

    "SECOND_OPINION_PROMPT",

    "SORT_PERSONA",

    "_LABEL_LOOKUP",

    "_LABEL_SYNONYMS",

    "_bucket_menu",

    "_reply_ambiguous",

    "_term_hit",

    "_terms",

    "candidate_buckets",

    "canon_label",

    "default_bucket",

    "default_rules",

    "load_rules",

    "looks_ambiguous",

    "make_decision",

    "media_haystack",

    "media_prompt",

    "mihon_haystack",

    "mihon_prompt",

    "resolve_bucket",

    "review_question",

    "rules_fingerprint",

    # library_sorter.journal

    "JOURNAL_MAX_BYTES",

    "JOURNAL_ROTATED",

    "REVIEW_JOURNAL",

    "REVIEW_SESSION",

    "_SESSION_LOCK",

    "_entry_id",

    "_journal_path",

    "_session_path",

    "journal_append",

    "read_journal",

    "read_session",

    "replay_staged",

    "staged_changes",

    "write_session",

    # library_sorter.model

    "ABLITERATED_HINTS",

    "DecisionCache",

    "cache_worthy",

    "chat",

    "check_model",

    "check_second",

    "require_vision",

    "second_endpoint",

    # library_sorter.suggest

    "collect_suggestions",

    "confirm_suggestions",

    "write_jsonl",

    "write_learned_rules",

    # library_sorter.review

    "Answers",

    "ReviewOptions",

    "_answered",

    "_ask",

    "_choose_bucket",

    "_review_destination",

    "_rewrite_manifest_paths",

    "_wanted_bucket",

    "load_answers",

    # library_sorter.media

    "_DOWNLOAD_WARNINGS",

    "_ambiguous_groups",

    "_bucket_of",

    "_download_warning",

    "_media_destination",

    "classify_images",

    "cmd_media",

    "collect_images",

    "decide_media",

    "fetch_thumbnail",

    "media_apply_answers",

    "media_recheck",

    "media_review_queue",

    "merge_second_opinion",

    "model_knob",

    "normalize_media_reply",

    "pick_reply",

    "prepare_image_item",

    "probe_image",

    "review_media",

    "second_opinion",

    # library_sorter.mihon

    "COMICINFO_CLEAN",

    "_manga_prompt_item",

    "_mihon_second_opinion",

    "_model_classify_image",

    "_model_classify_text",

    "_split_list",

    "_xml_text",

    "cmd_mihon",

    "mihon_review_queue",

    "resolve_local_folder",

    "review_mihon",

    "update_comicinfo",

    # library_sorter.slot

    "DRAIN_CEILING",

    "JOB_CACHE_LIMIT",

    "REVIEW_PAGE",

    "START_PAGE",

    "DOCS",

    "DOCTOR_TTL",

    "SLOT_NAME",

    "SLOT_TOKEN_HEADER",

    "SLOT_VERSION",

    "_DOCTOR_CACHE",

    "_PAGE_CACHE",

    "_drain_body",

    "_slot_classify",

    "_slot_multipart",

    "_slot_review",

    "_slot_ruleset",

    "_slot_sort_mihon",

    "cmd_serve",

    "review_page_html",

    "start_page_html",

    "doc_text",

    "doctor_args",

    "doctor_payload",

    "slot_health",

    # library_sorter.cli

    "SORTER_VERSION",

    "build_parser",

    "cmd_init_rules",

    "cmd_review",

    "cmd_suggest",

    "main",

]


if __name__ == "__main__":
    main()
