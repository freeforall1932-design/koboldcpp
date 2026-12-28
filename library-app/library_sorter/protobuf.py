"""A tiny protobuf codec and the Mihon backup model.

Wire order and unknown fields are preserved byte-for-byte, so a rewrite only touches
the fields the sorter actually edits.
"""
import gzip
import io
import zipfile
from pathlib import Path


# --------------------------------------------------------------------------- #
# tiny protobuf codec (write/read, unknown fields preserved byte-for-byte)
# --------------------------------------------------------------------------- #


def _pb_read_varint(buf, i):
    shift = 0
    value = 0
    n = len(buf)
    while True:
        if i >= n:
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def pb_varint(value):
    if value < 0:
        raise ValueError("negative varint")
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        out.append(b | (0x80 if value else 0))
        if not value:
            return bytes(out)


def pb_fields(data):
    """Decode one message into [(field_no, wire_type, value)] in wire order.

    Varints decode to int, length-delimited/fixed decode to bytes. Order and every
    unknown field is kept so a re-encode is lossless for fields we do not touch.
    """
    fields = []
    i, n = 0, len(data)
    while i < n:
        key, i = _pb_read_varint(data, i)
        fno, wt = key >> 3, key & 7
        if fno == 0:
            raise ValueError("field number 0 is invalid")
        if wt == 0:
            value, i = _pb_read_varint(data, i)
        elif wt == 1:
            if i + 8 > n:
                raise ValueError("truncated fixed64")
            value = bytes(data[i:i + 8])
            i += 8
        elif wt == 2:
            length, i = _pb_read_varint(data, i)
            if i + length > n:
                raise ValueError("truncated length-delimited field")
            value = bytes(data[i:i + length])
            i += length
        elif wt == 5:
            if i + 4 > n:
                raise ValueError("truncated fixed32")
            value = bytes(data[i:i + 4])
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        fields.append((fno, wt, value))
    return fields


def pb_encode(fields):
    out = bytearray()
    for fno, wt, value in fields:
        out += pb_varint((fno << 3) | wt)
        if wt == 0:
            out += pb_varint(int(value))
        elif wt == 2:
            if isinstance(value, str):
                data = value.encode("utf-8")
            elif isinstance(value, int):
                data = pb_varint(value)
            else:
                data = bytes(value)
            out += pb_varint(len(data))
            out += data
        elif wt in (1, 5):
            raw = bytes(value)
            if len(raw) != (8 if wt == 1 else 4):
                raise ValueError("bad fixed-width payload")
            out += raw
        else:
            raise ValueError(f"unsupported wire type {wt}")
    return bytes(out)


def pb_get(fields, no, default=None):
    for fno, _wt, value in fields:
        if fno == no:
            return value
    return default


def pb_all(fields, no):
    return [value for fno, _wt, value in fields if fno == no]


def pb_text(fields, no):
    value = pb_get(fields, no)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("utf-8", "replace")
    return None


def pb_int(fields, no, default=0):
    value = pb_get(fields, no)
    return value if isinstance(value, int) else default


# --------------------------------------------------------------------------- #
# Mihon / Tachiyomi backup container + model
# --------------------------------------------------------------------------- #


def _looks_like_backup_proto(data):
    try:
        fields = pb_fields(data)
    except Exception:
        return False
    if not fields:
        return False
    # A Backup is a flat stream of field 1 (manga) / 2 (categories) messages.
    return any(fno == 1 and wt == 2 for fno, wt, _v in fields)


def unwrap_backup(blob):
    """Return (protobuf_bytes, container) for gzip / zip / raw backup bytes."""
    if blob[:2] == b"\x1f\x8b":
        try:
            proto = gzip.decompress(blob)
        except OSError as exc:
            raise ValueError(f"gzip container is damaged: {exc}") from exc
        if not _looks_like_backup_proto(proto):
            raise ValueError("gunzipped data is not a Mihon backup")
        return proto, "gzip"
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                try:
                    data = zf.read(info)
                except Exception:
                    continue
                try:
                    cand = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
                except OSError:
                    continue
                if _looks_like_backup_proto(cand):
                    return cand, "zip"
        raise ValueError("zip container holds no Mihon backup")
    if _looks_like_backup_proto(blob):
        return blob, "proto"
    raise ValueError("not a Mihon/Tachiyomi backup (expected gzip, zip or protobuf)")


def wrap_backup(proto, container="gzip"):
    if container == "proto":
        return proto
    if container == "zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("backup.proto", gzip.compress(proto, 6, mtime=0))
        return buf.getvalue()
    return gzip.compress(proto, 6, mtime=0)


class MihonCategory:
    """BackupCategory { name = 1, order = 2, flags = 100 }."""

    __slots__ = ("name", "order", "flags")

    def __init__(self, name, order, flags=0):
        self.name = name
        self.order = int(order)
        self.flags = int(flags or 0)

    @classmethod
    def parse(cls, payload):
        fields = pb_fields(payload)
        return cls(pb_text(fields, 1) or "", pb_int(fields, 2, 0), pb_int(fields, 100, 0))

    def encode(self):
        fields = [(1, 2, self.name), (2, 0, self.order)]
        if self.flags:
            fields.append((100, 0, self.flags))
        return pb_encode(fields)


class MihonManga:
    """The subset of BackupManga the sorter reads, plus a lossless re-encode."""

    def __init__(self, fields):
        self.fields = list(fields)

    # -- read ------------------------------------------------------------- #
    @property
    def source(self):
        return pb_int(self.fields, 1, 0)

    @property
    def url(self):
        return pb_text(self.fields, 2) or ""

    @property
    def title(self):
        return pb_text(self.fields, 3) or ""

    @property
    def artist(self):
        return pb_text(self.fields, 4) or ""

    @property
    def author(self):
        return pb_text(self.fields, 5) or ""

    @property
    def description(self):
        return pb_text(self.fields, 6) or ""

    @property
    def genres(self):
        out = []
        for value in pb_all(self.fields, 7):
            if isinstance(value, bytes):
                out.append(value.decode("utf-8", "replace"))
        return [g.strip() for g in out if g.strip()]

    @property
    def thumbnail_url(self):
        return pb_text(self.fields, 9) or ""

    @property
    def favorite(self):
        # kotlinx omits default scalars: an absent `favorite` (100) means true.
        value = pb_get(self.fields, 100)
        return True if value is None else bool(value)

    @property
    def categories(self):
        """Category orders, whether Mihon wrote them one varint at a time or packed.

        Mihon writes repeated varints today. A packed (length-delimited) field 17 would
        otherwise look like "no categories" and be dropped by ``with_categories``, so both
        encodings are read here and always re-emitted as repeated varints.
        """
        orders = []
        for fno, wt, value in self.fields:
            if fno != 17:
                continue
            if wt == 0 and isinstance(value, int):
                orders.append(value)
            elif wt == 2 and isinstance(value, (bytes, bytearray)):
                index, blob = 0, bytes(value)
                while index < len(blob):
                    order, index = _pb_read_varint(blob, index)
                    orders.append(order)
        return orders

    @property
    def key(self):
        return f"{self.source}:{self.url}"

    # -- write ------------------------------------------------------------ #
    def with_categories(self, orders):
        """Replace the category list, keeping every other field exactly as parsed."""
        orders = sorted({int(o) for o in orders})
        new_fields = []
        inserted = False
        for fno, wt, value in self.fields:
            if fno == 17:
                if not inserted:
                    new_fields.extend((17, 0, o) for o in orders)
                    inserted = True
                continue
            new_fields.append((fno, wt, value))
        if not inserted:
            new_fields.extend((17, 0, o) for o in orders)
        return MihonManga(new_fields)

    def encode(self):
        return pb_encode(self.fields)


class MihonBackup:
    """Flat parse of the backup stream: manga (1), categories (2), everything else raw."""

    def __init__(self, proto):
        self.fields = pb_fields(proto)
        self.mangas = [MihonManga(pb_fields(v)) for fno, wt, v in self.fields
                       if fno == 1 and wt == 2]
        self.categories = [MihonCategory.parse(v) for fno, wt, v in self.fields
                           if fno == 2 and wt == 2]
        if not self.mangas and not self.categories:
            raise ValueError("backup contains neither manga nor categories")

    def category_by_name(self):
        return {c.name.strip().lower(): c for c in self.categories}

    def replace_mangas(self, mangas):
        if len(mangas) != len(self.mangas):
            raise ValueError("manga count changed during rewrite")
        self.mangas = list(mangas)

    def encode(self, categories=None):
        cats = self.categories if categories is None else categories
        out = []
        index = 0
        for fno, wt, value in self.fields:
            if fno == 1 and wt == 2:
                out.append((1, 2, self.mangas[index].encode()))
                index += 1
            elif fno == 2 and wt == 2:
                continue  # re-emitted at the end, in Mihon's own wire order
            else:
                out.append((fno, wt, value))
        out.extend((2, 2, c.encode()) for c in cats)
        return pb_encode(out)


def load_backup(path):
    path = Path(path).expanduser()
    blob = path.read_bytes()
    proto, container = unwrap_backup(blob)
    backup = MihonBackup(proto)
    return backup, container
