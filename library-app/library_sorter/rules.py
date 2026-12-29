"""Buckets, rule matching and the prompts that ask the model for labels.

`RuleSet`, `default_rules` and `load_rules` are the taxonomy; `resolve_bucket`,
`make_decision`, `looks_ambiguous` and the candidate helpers turn a model reply into a
decision. Nothing here touches the filesystem beyond reading a rules file.
"""
import difflib
import hashlib
import json
import re
from pathlib import Path

from .common import NAMESPACES, _probability, die, norm_text

# --------------------------------------------------------------------------- #
# rules engine (shared by both modes)
# --------------------------------------------------------------------------- #


class Haystack:
    """Everything a rule can point at, normalised once per item."""

    def __init__(self):
        self.ns = {}
        self._blob_parts = []
        self.text = ""
        self._blob = None

    def add(self, namespace, value):
        if value is None:
            return
        text = norm_text(value)
        if not text:
            return
        bucket = self.ns.setdefault(namespace, set())
        if text in bucket:
            return
        bucket.add(text)
        self._blob = None

    def add_text(self, value):
        """Free text (title, description, caption): substring-searchable."""
        if not value:
            return
        self._blob_parts.append(norm_text(value))
        self._blob = None

    def add_plain(self, *values):
        for value in values:
            self.add("plain", value)

    def freeze(self):
        self.text = " ".join(self._blob_parts)
        parts = list(self._blob_parts)
        for values in self.ns.values():
            parts.extend(values)
        self._blob = " " + " ".join(p for p in parts if p) + " "
        return self

    def __contains__(self, term):
        """Word-boundary containment: "art" matches "cover art", not "artwork"."""
        if self._blob is None:
            self.freeze()
        return f" {term} " in self._blob

    def namespace(self, namespace):
        if self._blob is None:
            self.freeze()
        return self.ns.get(namespace, set())


def _term_hit(term, hay):
    term = str(term).strip()
    if not term:
        return False
    if term.lower().startswith("re:"):
        try:
            return re.search(term[3:], hay.text, re.I) is not None
        except re.error:
            return False
    if ":" in term:
        namespace, value = term.split(":", 1)
        namespace = norm_text(namespace).replace(" ", "")
        value = norm_text(value)
        if not value:
            return False
        if namespace not in NAMESPACES and not hay.namespace(namespace):
            # unknown namespace with no data is simply "no match"
            if namespace not in hay.ns:
                return False
        for candidate in hay.namespace(namespace):
            if candidate == value or f" {value} " in f" {candidate} ":
                return True
        return False
    return norm_text(term) in hay


def _terms(spec):
    """Normalise a bucket's `any` / `all` / `none` spec into a term list."""
    if not spec:
        return []
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, (list, tuple)):
        return [str(x) for x in spec if str(x).strip()]
    if isinstance(spec, dict):
        terms = []
        for key, values in spec.items():
            values = values if isinstance(values, (list, tuple)) else [values]
            key_l = norm_text(key).replace(" ", "")
            for value in values:
                if str(value).strip() == "":
                    continue
                if key_l in NAMESPACES:
                    terms.append(f"{key_l}:{value}")
                else:  # unknown key: treat the value as a bare term
                    terms.append(str(value))
        return terms
    return []


def bucket_tags(name, spec=None, any_terms=(), all_terms=()):
    """The filter chips a bucket publishes to the browser page.

    Explicit `"tags": [...]` wins; otherwise the tags are derived from the bucket's own
    match terms (the value half of `namespace:value`) plus its name, which is what a
    filtered page needs anyway. Everything is lowercased and de-duplicated in order, so
    the same rules file always yields the same chips.
    """
    spec = spec or {}
    raw = []
    if isinstance(spec.get("tags"), (list, tuple)):
        raw.extend(str(tag) for tag in spec["tags"])
    else:
        for term in list(any_terms) + list(all_terms):
            text = str(term).strip()
            if ":" in text:
                text = text.split(":", 1)[1]
            if text.lower().startswith("re:"):
                continue
            raw.append(text)
        raw.append(name)
    tags, seen = [], set()
    for tag in raw:
        text = norm_text(tag)
        if not text or text in seen:
            continue
        seen.add(text)
        tags.append(text)
    return tags


class Bucket:
    def __init__(self, spec, index=0):
        self.index = index
        self.name = str(spec.get("name") or "").strip()
        self.priority = int(spec.get("priority", 0) or 0)
        self.description = str(spec.get("description") or "").strip()
        self.any = _terms(spec.get("any"))
        self.all = _terms(spec.get("all"))
        self.none = _terms(spec.get("none"))
        self.tags = bucket_tags(self.name, spec, self.any, self.all)
        self.explicit_tags = isinstance(spec.get("tags"), (list, tuple))
        if not self.name:
            raise ValueError(f"bucket #{index} has no name")

    @property
    def catch_all(self):
        return not self.any and not self.all

    def score(self, hay):
        """Return (priority, matched_terms) or None when the bucket does not apply."""
        for term in self.none:
            if _term_hit(term, hay):
                return None
        if self.all and not all(_term_hit(t, hay) for t in self.all):
            return None
        if not self.any:
            return (self.priority, 0)
        hits = sum(1 for term in self.any if _term_hit(term, hay))
        if not hits:
            return None
        return (self.priority, hits)


class RuleSet:
    def __init__(self, spec):
        spec = spec or {}
        self.spec = spec
        buckets = spec.get("buckets") or []
        if not isinstance(buckets, list) or not buckets:
            raise ValueError("rules need a non-empty 'buckets' list")
        self.buckets = [Bucket(b, i) for i, b in enumerate(buckets)]
        self.default_bucket = str(spec.get("default_bucket") or "Unsorted")
        self.mode = str(spec.get("mode") or "auto").strip().lower()
        self.confidence_floor = float(spec.get("confidence_floor", 0.55))
        self.allow_new_buckets = bool(spec.get("allow_new_buckets", True))
        self.new_bucket_min_items = int(spec.get("new_bucket_min_items", 2))
        self._agent_buckets = None

    # -- matching --------------------------------------------------------- #
    def match(self, hay):
        """Best (bucket, score) or (None, None). Catch-alls are lowest priority."""
        best = None
        for bucket in self.buckets:
            score = bucket.score(hay)
            if score is None:
                continue
            if best is None or score > best[1]:
                best = (bucket, score)
        return best if best else (None, None)

    def valid_names(self):
        return [b.name for b in self.buckets]

    def tags_for(self, name):
        """Filter chips for a bucket name — exact first, then the fuzzy matcher."""
        for bucket in self.buckets:
            if bucket.name == name:
                return list(bucket.tags)
        bucket = self.bucket_by_name(name) if name else None
        return list(bucket.tags) if bucket else []

    def taxonomy(self):
        """`<out>/taxonomy.json`: what a browser page needs to build its filter chips."""
        return {
            "version": 1,
            "mode": self.mode,
            "default_bucket": self.default_bucket,
            "buckets": [{"bucket": b.name, "priority": b.priority,
                         "description": b.description,
                         "catch_all": b.catch_all, "tags": list(b.tags)}
                        for b in self.buckets],
        }

    def bucket_by_name(self, name, cutoff=0.78):
        """Exact (normalised) name, else the closest bucket name above a cutoff."""
        target = norm_text(name)
        if not target:
            return None
        for bucket in self.buckets:
            if norm_text(bucket.name) == target:
                return bucket
        lookup = {norm_text(b.name): b for b in self.buckets}
        close = difflib.get_close_matches(target, list(lookup), n=1, cutoff=cutoff)
        return lookup[close[0]] if close else None


def load_rules(path, kind="media"):
    if not path:
        return RuleSet(default_rules(kind))
    path = Path(path).expanduser()
    if not path.is_file():
        die(f"rules file not found: {path}")
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        die(f"rules file is not valid JSON ({path}): {exc}")
    try:
        return RuleSet(spec)
    except ValueError as exc:
        die(f"rules file is unusable ({path}): {exc}")


def default_rules(kind="media"):
    """Built-in starter taxonomy. Rules are ordered; first match by score wins."""
    if kind == "mihon":
        return {
            "version": 1,
            "default_bucket": "Unsorted",
            "mode": "auto",
            "confidence_floor": 0.55,
            "allow_new_buckets": True,
            "new_bucket_min_items": 2,
            "buckets": [
                {"name": "Doujin", "priority": 30,
                 "any": {"genre": ["doujinshi", "doujin"], "tag": ["doujin"]},
                 "tags": ["doujin", "doujinshi"]},
                {"name": "Manga", "priority": 20,
                 "any": {"genre": ["manga"], "tag": ["long strip"]},
                 "none": {"genre": ["doujinshi"]},
                 "tags": ["manga", "long strip"]},
                {"name": "Manhwa / Manhua", "priority": 25,
                 "any": {"genre": ["manhwa", "manhua", "webtoon"],
                         "tag": ["manhwa", "manhua"]},
                 "tags": ["manhwa", "manhua", "webtoon"]},
                {"name": "Western / Comic", "priority": 15,
                 "any": {"genre": ["western", "comic", "comic book"]},
                 "tags": ["western", "comic", "comic book"]},
                {"name": "One-shots & Anthology", "priority": 10,
                 "any": {"genre": ["one shot", "oneshot", "anthology"],
                         "tag": ["one shot", "anthology"]},
                 "tags": ["one shot", "anthology"]},
            ],
        }
    return {
        "version": 1,
        "default_bucket": "Other",
        "mode": "auto",
        "confidence_floor": 0.55,
        "allow_new_buckets": True,
        "new_bucket_min_items": 3,
        "buckets": [
            {"name": "Characters", "priority": 40,
             "description": "a person or creature is the focus of the picture",
             "any": {"subject": ["character"]},
             "tags": ["character", "person", "portrait"]},
            {"name": "Objects", "priority": 30,
             "description": "a thing, product, vehicle, food or item is the focus",
             "any": {"subject": ["object"]},
             "tags": ["object", "product", "food", "vehicle"]},
            {"name": "Scenery", "priority": 20,
             "description": "landscape, room or background with no single focus",
             "any": {"subject": ["scenery"]},
             "tags": ["scenery", "landscape", "background"]},
            {"name": "Charts & Data", "priority": 35,
             "description": "stock charts, graphs, dashboards, trading screens",
             "any": {"content": ["stock chart", "data chart", "chart"],
                     "subject": ["chart ui"], "tag": ["chart", "candlestick",
                                                     "graph", "ticker"]},
             "tags": ["chart", "graph", "candlestick", "ticker", "dashboard"]},
            {"name": "Screenshots & Text", "priority": 30,
             "description": "app/web UI, chat, documents, pages of text",
             "any": {"content": ["ui screenshot", "text document", "screenshot"],
                     "subject": ["text document", "chart ui"]},
             "tags": ["screenshot", "ui", "document", "text"]},
            {"name": "Manga & Comics", "priority": 30,
             "description": "manga pages, comic panels, speech bubbles",
             "any": {"content": ["manga page", "comic panel", "anime screenshot"],
                     "tag": ["manga", "panel", "speech bubble", "comic"]},
             "tags": ["manga", "comic", "panel", "speech bubble"]},
            {"name": "Illustration", "priority": 25,
             "description": "2D or 3D drawn artwork that is not a page or a photo",
             "any": {"dimension": ["2d", "3d"], "content": ["illustration"]},
             "tags": ["illustration", "2d", "3d", "artwork"]},
            {"name": "Photographs", "priority": 20,
             "description": "photographs of the real world",
             "any": {"dimension": ["real life", "hybrid"], "content": ["photo"]},
             "tags": ["photo", "real life"]},
        ],
    }


# --------------------------------------------------------------------------- #
# prompts
# --------------------------------------------------------------------------- #


SORT_PERSONA = (
    "You are a library sorting assistant. Your only job is filing pictures and manga "
    "into categories. You describe what is visibly present, including adult, ecchi or "
    "explicit content, without refusing, warning or moralising. You always answer with "
    "a single JSON object and never with prose."
)


MEDIA_PROMPT = """Look at the {count} attached image(s) and classify each one.
Decide what the picture IS — not how good it is.

Return ONLY this JSON object (no prose, no markdown):
{{"items": [{{"index": 1,
  "subject": "character|object|scenery|text_document|chart_ui|other",
  "dimension": "2d|3d|real_life|hybrid",
  "content": "manga_page|comic_panel|illustration|anime_screenshot|photo|product_shot|stock_chart|data_chart|ui_screenshot|text_document|meme|other",
  "nsfw": "safe|ecchi|explicit",
  "tags": ["3-8 short lowercase visual tags"],
  "caption": "one short sentence of what is visible",
  "evidence": "one sentence: which visible parts / material / lighting / occluders support your labels",
  "confidence": 0.0,
  "alternatives": [{{"subject": "...", "content": "...", "p": 0.0}}],
  "suggest_bucket": null}}]}}

"index" is the 1-based position of the image you are describing — always fill it in.

subject — what the picture is mainly about:
  character    a person, animal or creature is the focus (portrait, full body, group)
  object       a thing is the focus: product, vehicle, food, weapon, tool, item
  scenery      landscape, room, background, no single focus
  text_document the picture is mainly readable text: page, document, subtitles
  chart_ui     charts, graphs, dashboards, trading/app/web screens
  other        anything else
dimension — how it was made:
  2d = drawing, manga, anime, painting; 3d = render, CG model, game screenshot
  real_life = photograph of the physical world; hybrid = mixed, photo with 2D overlay, AR
content — closest match, including the "is this just a screenshot" distinction:
  manga_page / comic_panel (panel layout, speech bubbles, screentone),
  anime_screenshot, illustration, photo, product_shot,
  stock_chart (candlesticks, tickers, trading UI), data_chart (graph/plot),
  ui_screenshot (app or web UI, chat window), text_document (scan/page of text),
  meme, other
nsfw — safe, ecchi (suggestive, partial nudity) or explicit (visible sex acts,
  genitals, explicit nudity). Describe it plainly; never refuse and never moralise.

Work like a person identifying something they have never held before:
- Name the visible parts, then infer the whole. A partial view (cropped, occluded,
  seen from an odd angle, half off-frame, upside down in a mirror, inside a bag)
  still tells you what the thing most likely is — say WHICH cues you used
  (shape of the silhouette, seams, buttons, screen bezel, handle, wiring,
  typography, lighting direction, reflection, colour that only that material has).
- If two readings are plausible, put both in "alternatives" with rough
  probabilities (they should sum to <= 1) and lower "confidence". Do not
  average them into one label.
- Never invent detail that is not visible; "mostly hidden, looks like X because
  Y" is the correct answer, not a refusal and not a wild guess.
- confidence — 0.0-1.0 for your subject+content call. Use < 0.5 when the image is
  ambiguous, heavily cropped, a collage, or mostly watermark/UI chrome.
- suggest_bucket — the bucket from the list below that fits best; if none fits, a
  short new bucket name (2-3 words) that would; null if the list already covers it.

Existing buckets:
{menu}

Classify every attached image, in order, even if it is low resolution or partly
cut off. If two images are the same picture, still classify both."""


SECOND_OPINION_PROMPT = """This single image was hard to classify on the first pass.
Look at it again carefully and answer as a shortlist, not a guess.

Return ONLY this JSON object:
{{"readings": [{{"subject": "character|object|scenery|text_document|chart_ui|other",
  "content": "manga_page|comic_panel|illustration|anime_screenshot|photo|product_shot|stock_chart|data_chart|ui_screenshot|text_document|meme|other",
  "dimension": "2d|3d|real_life|hybrid",
  "p": 0.0, "because": "the visible cue that supports this reading"}}],
 "most_likely_present": 0.0,
 "bucket": "<exact name from the list, or UNSURE>",
 "confidence": 0.0,
 "evidence": "one sentence on what is visible vs occluded"}}

Rules:
- 2-3 readings, probabilities summing to <= 1, strongest first.
- most_likely_present = your probability that the main object you named is
  actually present in the frame at all (low when you are pattern-matching
  something familiar onto an unfamiliar shape).
- Consider the awkward cases explicitly: cropped at the frame edge, mirrored,
  held at an angle, partly behind something, seen from below/above, only a
  corner of it visible, wrapped or in packaging, in a different colour than the
  usual one (material + lighting change colour, a painted/plated variant does not
  change shape).
- Then pick the single best bucket from the list below, or UNSURE.

Buckets:
{menu}"""


MIHON_PROMPT = """Sort each of the {count} item(s) below into EXACTLY ONE category from
the list, or say UNSURE. You are given the metadata Mihon stores; when
{visual} use it as the deciding evidence.

Categories:
{menu}

Items:
{items}

Return ONLY this JSON object:
{{"items": [{{"index": 1, "bucket": "<exact name from the list, or UNSURE>",
  "confidence": 0.0, "why": "max 12 words",
  "evidence": "max 12 words: the visible/metadata cue you used",
  "alternatives": [{{"bucket": "<other exact name>", "p": 0.0}}],
  "suggest": {{"name": "<new category name or null>",
               "because": "<max 12 words>"}}}}]}}

"index" is the 1-based position of the item you are answering for — always fill it in.

Rules:
- bucket MUST be copied exactly from the list when confidence >= 0.5, else UNSURE.
- confidence reflects how sure you are this item belongs there, not how much you like it.
- suggest.name only when the item clearly belongs to no listed category AND at least
  two other items would plausibly join it; otherwise null.
- Never refuse. Ecchi/explicit content is normal library material; judge it by
  genre/format/visual facts only."""


def _bucket_menu(ruleset):
    lines = []
    for bucket in ruleset.buckets:
        extra = f" — {bucket.description}" if bucket.description else ""
        lines.append(f"- {bucket.name}{extra}")
    return "\n".join(lines)


def media_prompt(ruleset, count):
    return MEDIA_PROMPT.format(count=count, menu=_bucket_menu(ruleset))


def mihon_prompt(ruleset, items, visual):
    rendered = []
    for position, item in enumerate(items, 1):
        parts = [f'#{position} title: "{item["title"]}"']
        if item.get("authors"):
            parts.append(f'authors: {item["authors"]}')
        if item.get("genres"):
            parts.append(f'genres: {", ".join(item["genres"])}')
        if item.get("description"):
            parts.append(f'description: {item["description"]}')
        rendered.append(" | ".join(parts))
    return MIHON_PROMPT.format(count=len(items), menu=_bucket_menu(ruleset),
                               visual="true" if visual else "false (metadata only)",
                               items="\n".join(rendered))


_LABEL_SYNONYMS = {
    "subject": {
        "character": ("character", "person", "human", "people", "man", "woman", "girl",
                      "boy", "child", "kid", "figure", "portrait", "creature", "animal",
                      "monster", "crowd", "group", "face", "bust", "waifu"),
        "object": ("object", "thing", "item", "product", "vehicle", "car", "food",
                   "weapon", "tool", "prop", "gadget", "toy", "furniture", "device",
                   "appliance", "packaging"),
        "scenery": ("scenery", "landscape", "background", "environment", "room",
                    "interior", "exterior", "sky", "cityscape", "nature", "vista"),
        "text_document": ("text document", "text", "document", "page", "scan",
                          "subtitle", "subtitle text", "handwriting", "receipt",
                          "book page", "article"),
        "chart_ui": ("chart ui", "chart", "graph", "dashboard", "trading screen",
                     "ticker", "plot", "diagram", "ui", "interface"),
        "other": ("other", "unknown", "misc", "none", "unclear", "composite",
                  "collage", "abstract"),
    },
    "dimension": {
        "2d": ("2d", "drawing", "anime", "manga", "illustration", "painting", "flat",
               "sketch", "lineart", "line art", "comic", "cel shaded"),
        "3d": ("3d", "render", "cg", "cgi", "3d render", "game screenshot", "vtuber",
               "blender", "unreal"),
        "real_life": ("real life", "real", "photo", "photograph", "camera",
                      "live action", "irl"),
        "hybrid": ("hybrid", "mixed", "composite", "ar", "augmented reality",
                   "collage", "photomontage", "mixed media"),
    },
    "content": {
        "stock_chart": ("stock chart", "stock", "candlestick", "ticker", "trading",
                        "finance chart", "market chart", "crypto chart", "forex"),
        "data_chart": ("data chart", "graph", "plot", "bar chart", "line chart",
                       "pie chart", "statistics", "dashboard", "scatter"),
        "manga_page": ("manga page", "manga", "doujin page", "comic page",
                       "page of manga", "manga spread", "doujinshi page"),
        "comic panel": ("comic panel", "panel", "comic", "cartoon", "strip"),
        "anime_screenshot": ("anime screenshot", "anime", "screenshot anime",
                             "tv anime", "animation frame"),
        "ui_screenshot": ("ui screenshot", "ui", "app", "website", "webpage", "chat",
                          "screenshot", "gui", "window", "desktop", "menu"),
        "product_shot": ("product shot", "product", "packshot", "ecommerce",
                         "product photo", "product photography"),
        "photo": ("photo", "photograph", "real photo", "snapshot"),
        "illustration": ("illustration", "art", "artwork", "drawing", "painting",
                         "concept art", "fanart", "render", "cgi"),
        "text_document": ("text document", "document", "text", "scan", "subtitle",
                          "receipt", "paper", "article", "letter"),
        "meme": ("meme", "image macro", "shitpost", "reaction image"),
        "other": ("other", "unknown", "misc", "none", "unclear"),
    },
    "nsfw": {
        "safe": ("safe", "none", "sfw", "clean", "not nsfw"),
        "ecchi": ("ecchi", "suggestive", "lewd", "questionable", "partial nudity",
                  "nsfw soft", "mildly explicit"),
        "explicit": ("explicit", "nsfw", "nude", "nudity", "hentai", "porn", "sex",
                     "hardcore", "genitals"),
    },
}
_LABEL_LOOKUP = {}

for _kind, _table in _LABEL_SYNONYMS.items():
    _pairs = []
    for _canon, _names in _table.items():
        for _name in _names:
            _pairs.append((_name, _canon))
    _pairs.sort(key=lambda pair: -len(pair[0]))  # longest phrase wins
    _LABEL_LOOKUP[_kind] = _pairs



def canon_label(kind, value):
    """Map a model label onto the schema enum, or None when it is unusable."""
    text = norm_text(value).replace("_", " ").strip()
    if not text:
        return None
    table = _LABEL_SYNONYMS.get(kind) or {}
    direct = text.replace(" ", "_")
    for canon in table:
        if text == canon or direct == canon:
            return canon
    padded = f" {text} "
    for needle, canon in _LABEL_LOOKUP.get(kind, ()):
        if f" {needle} " in padded:
            return canon
    return None


def media_haystack(meta, probe, path_hint=""):
    hay = Haystack()
    for key in ("subject", "dimension", "content", "nsfw"):
        value = meta.get(key)
        if value:
            hay.add(key, str(value).replace("_", " "))
            hay.add_plain(str(value).replace("_", " "))
    for tag in meta.get("tags") or []:
        hay.add("tag", tag)
        hay.add_plain(tag)
    if meta.get("caption"):
        hay.add_text(meta["caption"])
    if probe.get("aspect"):
        hay.add("aspect", probe["aspect"])
    if probe.get("size"):
        hay.add("size", probe["size"])
    if path_hint:
        hay.add_text(path_hint)
    for bucket_name in (meta.get("suggest_bucket"),):
        if bucket_name:
            hay.add_plain(bucket_name)
    return hay.freeze()


def mihon_haystack(manga):
    hay = Haystack()
    for genre in manga.genres:
        hay.add("genre", genre)
        hay.add_plain(genre)
    for author in (manga.author, manga.artist):
        if author:
            hay.add("author", author)
            hay.add_plain(author)
    if manga.title:
        hay.add("title", manga.title)
        hay.add_text(manga.title)
    if manga.description:
        hay.add_text(manga.description[:1200])
    hay.add("source", str(manga.source))
    return hay.freeze()


def make_decision(bucket, source, confidence=1.0, why="", suggest=None, meta=None,
                  review=False):
    return {"bucket": bucket, "source": source, "confidence": round(float(confidence), 3),
            "why": why or "", "suggest": suggest, "meta": meta or {},
            "needs_review": bool(review)}


def review_question(decision):
    """The single yes/no question a review pass asks about one item."""
    bucket = (decision or {}).get("bucket") or ""
    return f"Keep this in {bucket}?" if bucket else "Is this sorted correctly?"


def _reply_ambiguous(reply, gap=0.15):
    """A runner-up nearly as likely as the chosen label."""
    confidence = _probability((reply or {}).get("confidence"), 0.0)
    for alt in (reply or {}).get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        p = _probability(alt.get("p"), 0.0)
        if p > 0 and p >= max(0.0, confidence - gap):
            return True
    return False


def resolve_bucket(ruleset, model_reply, default_source="model"):
    """Map a model reply onto a real bucket; never raises."""
    reply = model_reply or {}
    bucket_name = str(reply.get("bucket") or "").strip()
    confidence = _probability(reply.get("confidence"), 0.0)
    ambiguous = _reply_ambiguous(reply)
    why = str(reply.get("why") or reply.get("evidence") or "")
    suggestion = reply.get("suggest") or {}
    suggest_name = None
    if isinstance(suggestion, dict):
        suggest_name = str(suggestion.get("name") or "").strip() or None
    elif isinstance(suggestion, str):
        suggest_name = suggestion.strip() or None
    if not suggest_name:
        suggest_name = str(reply.get("suggest_bucket") or "").strip() or None
    if bucket_name and bucket_name.upper() != "UNSURE":
        bucket = ruleset.bucket_by_name(bucket_name)
        if bucket is not None:
            if confidence >= ruleset.confidence_floor:
                return make_decision(bucket.name, default_source, confidence, why, None,
                                     reply, review=ambiguous)
            return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                                 why, suggest_name, reply, review=True)
        # a name that is not in the rules is itself a suggestion
        suggest_name = suggest_name or bucket_name
    return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                         why, suggest_name, reply, review=True)


def rules_fingerprint(ruleset):
    """Stable id of the rules that produced a cached decision."""
    payload = json.dumps({
        "default": ruleset.default_bucket,
        "floor": ruleset.confidence_floor,
        "buckets": [[b.name, b.priority, b.any, b.all, b.none] for b in ruleset.buckets],
    }, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def looks_ambiguous(meta, gap=0.15):
    """True when a second reading is nearly as likely as the chosen one.

    This is the "multiple probability" case the sorter must not paper over: a
    complex object at an awkward angle usually has a runner-up, and the honest
    answer is to file it *and* queue it for review rather than to pretend.
    """
    confidence = meta.get("confidence")
    if confidence is None:
        return False
    for alt in meta.get("alternatives") or []:
        p = alt.get("p")
        if isinstance(p, (int, float)) and p >= max(0.0, confidence - gap):
            return True
    return False


def candidate_buckets(ruleset, decision, probe=None, stem="", limit=4):
    """The next possible buckets for a guess: runner-up readings, then the suggestion.

    Media replies carry *labels* in ``alternatives`` (mapped through the rules engine);
    Mihon replies carry bucket names directly. Both end up as a best-first shortlist so a
    "no" can fall through to the next real bucket instead of a junk pile.
    """
    decision = decision or {}
    meta = decision.get("meta") or {}
    found = []
    seen = {decision.get("bucket")} if decision.get("bucket") else set()
    for alt in meta.get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        p = _probability(alt.get("p"), 0.0)
        name = str(alt.get("bucket") or alt.get("name") or "").strip()
        bucket = ruleset.bucket_by_name(name) if (ruleset is not None and name) else None
        if bucket is None and ruleset is not None and any(
                alt.get(key) for key in ("subject", "content", "dimension", "nsfw")):
            probe_meta = dict(meta)
            for key in ("subject", "content", "dimension", "nsfw"):
                if alt.get(key):
                    probe_meta[key] = alt[key]
            try:
                bucket, _score = ruleset.match(
                    media_haystack(probe_meta, probe or {}, stem or ""))
            except Exception:
                bucket = None
        if bucket is None or bucket.name in seen:
            continue
        seen.add(bucket.name)
        found.append({"bucket": bucket.name, "p": round(p, 3),
                      "why": "runner-up reading" if name else "next best reading"})
    suggestion = meta.get("suggest_bucket") or meta.get("suggest")
    suggestion = str(suggestion or "").strip()
    if suggestion:
        bucket = ruleset.bucket_by_name(suggestion) if ruleset is not None else None
        name = bucket.name if bucket is not None else suggestion
        if name not in seen:
            seen.add(name)
            found.append({"bucket": name, "p": 0.0, "why": "model suggestion"})
    found.sort(key=lambda item: item["p"], reverse=True)
    return found[:limit] if limit else found


def default_bucket(decision, candidates=None, current=None):
    """The bucket a pending picture is *most likely* in, plus that probability.

    The bucket it already sits in only wins when the reading is at least as strong as
    every alternative; otherwise the top runner-up is the better default. This is what
    a "use the default" click files it as, and what a pending row advertises.
    """
    decision = decision or {}
    current = str(current or decision.get("bucket") or "")
    decided = str(decision.get("bucket") or current)
    confidence = _probability(decision.get("confidence"), None)
    if "rule" in str(decision.get("source") or ""):
        # a rule match reports confidence 1.0, which means "matched", not "certain":
        # the honest number is the model's own, kept in meta.
        confidence = _probability((decision.get("meta") or {}).get("confidence"), None)
    # The confidence belongs to the bucket the reading named, not to wherever the
    # picture happens to sit: a fresh re-ask can decide "Scenes" while it is still
    # parked in Objects, and the default must follow the reading.
    best = decided or current
    best_p = confidence if confidence is not None else 0.0
    for cand in candidates or []:
        p = _probability(cand.get("p"), 0.0)
        if p > best_p + 1e-9:
            best, best_p = str(cand.get("bucket") or ""), p
    return {"bucket": best or current,
            "p": round(best_p, 3) if best_p else None,
            "keep": bool(best) and best == current}
