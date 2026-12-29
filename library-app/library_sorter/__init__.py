"""The sorter, split into layers (stage 1 of the `REVIEW.md` #14 restructure).

`common` / `protobuf` / `rules` / `journal` are leaf modules with no knowledge of each
other's callers; `sorter.py` keeps the flows (media, Mihon, the HTTP slot, the CLI) and
re-exports these names so `sorter.pb_fields` and friends keep working.
"""
