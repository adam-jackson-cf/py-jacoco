"""Pure-Python JaCoCo binary .exec wire-format reader, writer, and merger.

Implements JaCoCo's documented binary execution data format (``ExecutionDataReader`` /
``ExecutionDataWriter`` in ``org.jacoco.core.data``):
- ``0x01`` Header block: big-endian magic ``0xC0C0`` + format version ``0x1007`` (or ``0x1006``)
- ``0x10`` Session info block: Java Modified UTF-8 id + big-endian int64 start + int64 dump
- ``0x11`` Execution data block: big-endian int64 class_id + Modified UTF-8 class_name +
  compact varint-prefixed LSB-first packed boolean probe array.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from pathlib import Path

from py_jacoco.models import ExecClassData, ExecData, SessionInfo

BLOCK_HEADER = 0x01
BLOCK_SESSIONINFO = 0x10
BLOCK_EXECUTIONDATA = 0x11

MAGIC_NUMBER = 0xC0C0
FORMAT_VERSION = 0x1007
SUPPORTED_FORMAT_VERSIONS: frozenset[int] = frozenset({0x1006, 0x1007})


def _decode_modified_utf8(data: bytes) -> str:
    """Decode Java DataInput Modified UTF-8 bytes into a Python str."""
    # Fast path: pure ASCII without NUL-encoded 0xC0 0x80
    if data.isascii():
        return data.decode("ascii")

    chars: list[int] = []
    i = 0
    n = len(data)
    while i < n:
        b1 = data[i]
        if b1 < 0x80:
            chars.append(b1)
            i += 1
        elif (b1 & 0xE0) == 0xC0:
            if i + 1 >= n:
                raise ValueError("Truncated 2-byte Modified UTF-8 sequence")
            b2 = data[i + 1]
            if (b2 & 0xC0) != 0x80:
                raise ValueError("Invalid continuation byte in 2-byte Modified UTF-8 sequence")
            chars.append(((b1 & 0x1F) << 6) | (b2 & 0x3F))
            i += 2
        elif (b1 & 0xF0) == 0xE0:
            if i + 2 >= n:
                raise ValueError("Truncated 3-byte Modified UTF-8 sequence")
            b2 = data[i + 1]
            b3 = data[i + 2]
            if (b2 & 0xC0) != 0x80 or (b3 & 0xC0) != 0x80:
                raise ValueError("Invalid continuation byte in 3-byte Modified UTF-8 sequence")
            code_unit = ((b1 & 0x0F) << 12) | ((b2 & 0x3F) << 6) | (b3 & 0x3F)
            chars.append(code_unit)
            i += 3
        else:
            raise ValueError(f"Invalid Modified UTF-8 leading byte: 0x{b1:02x}")

    # Combine UTF-16 surrogate pairs if present
    out: list[str] = []
    idx = 0
    total = len(chars)
    while idx < total:
        cu = chars[idx]
        if 0xD800 <= cu <= 0xDBFF and idx + 1 < total and 0xDC00 <= chars[idx + 1] <= 0xDFFF:
            high = cu
            low = chars[idx + 1]
            cp = 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)
            out.append(chr(cp))
            idx += 2
        else:
            out.append(chr(cu))
            idx += 1
    return "".join(out)


def _encode_modified_utf8(text: str) -> bytes:
    """Encode a Python str into Java DataOutput Modified UTF-8 bytes."""
    buf = bytearray()
    for ch in text:
        cp = ord(ch)
        if 0x0001 <= cp <= 0x007F:
            buf.append(cp)
        elif cp == 0x0000 or cp <= 0x07FF:
            buf.append(0xC0 | ((cp >> 6) & 0x1F))
            buf.append(0x80 | (cp & 0x3F))
        elif cp <= 0xFFFF:
            buf.append(0xE0 | ((cp >> 12) & 0x0F))
            buf.append(0x80 | ((cp >> 6) & 0x3F))
            buf.append(0x80 | (cp & 0x3F))
        else:
            # Supplementary plane -> UTF-16 surrogate pair -> 2x 3-byte CESU-8
            adjusted = cp - 0x10000
            for cu in (0xD800 + (adjusted >> 10), 0xDC00 + (adjusted & 0x3FF)):
                buf.append(0xE0 | ((cu >> 12) & 0x0F))
                buf.append(0x80 | ((cu >> 6) & 0x3F))
                buf.append(0x80 | (cu & 0x3F))
    if len(buf) > 0xFFFF:
        raise ValueError(f"Modified UTF-8 string too long ({len(buf)} > 65535 bytes)")
    return bytes(buf)


class _BinaryReader:
    """Cursor over a bytes buffer supporting Java DataInput + JaCoCo CompactDataInput."""

    __slots__ = ("_buf", "_len", "_pos")

    def __init__(self, buf: bytes) -> None:
        self._buf = buf
        self._len = len(buf)
        self._pos = 0

    @property
    def eof(self) -> bool:
        return self._pos >= self._len

    def read_byte(self) -> int:
        if self._pos >= self._len:
            raise ValueError("Unexpected EOF while reading .exec stream")
        val = self._buf[self._pos]
        self._pos += 1
        return val

    def read_bytes(self, count: int) -> bytes:
        if count < 0 or self._pos + count > self._len:
            raise ValueError("Unexpected EOF while reading .exec stream")
        end = self._pos + count
        chunk = self._buf[self._pos : end]
        self._pos = end
        return chunk

    def read_uint16(self) -> int:
        return int(struct.unpack(">H", self.read_bytes(2))[0])

    def read_int64(self) -> int:
        return int(struct.unpack(">q", self.read_bytes(8))[0])

    def read_utf(self) -> str:
        utflen = self.read_uint16()
        raw = self.read_bytes(utflen)
        return _decode_modified_utf8(raw)

    def read_varint(self) -> int:
        result = 0
        shift = 0
        while True:
            byte = self.read_byte()
            result |= (byte & 0x7F) << shift
            if (byte & 0x80) == 0:
                return result
            shift += 7
            if shift > 35:
                raise ValueError("Malformed varint in .exec probe array")

    def read_boolean_array(self) -> tuple[bool, ...]:
        length = self.read_varint()
        if length == 0:
            return ()
        byte_count = (length + 7) // 8
        raw = self.read_bytes(byte_count)
        probes: list[bool] = []
        for idx in range(length):
            byte_val = raw[idx >> 3]
            probes.append(bool((byte_val >> (idx & 7)) & 1))
        return tuple(probes)


def _write_varint(out: bytearray, value: int) -> None:
    if value < 0:
        raise ValueError("Varint value must be non-negative")
    while True:
        if (value & ~0x7F) == 0:
            out.append(value)
            return
        out.append((value & 0x7F) | 0x80)
        value >>= 7


def _write_boolean_array(out: bytearray, probes: tuple[bool, ...]) -> None:
    _write_varint(out, len(probes))
    buffer = 0
    bit = 0
    for probe in probes:
        if probe:
            buffer |= 1 << bit
        bit += 1
        if bit == 8:
            out.append(buffer)
            buffer = 0
            bit = 0
    if bit > 0:
        out.append(buffer)


def _merge_probe_records(
    existing: ExecClassData,
    incoming: ExecClassData,
) -> ExecClassData:
    if existing.class_name != incoming.class_name:
        raise ValueError(
            f"Incompatible class ID {existing.class_id_hex}: "
            f"{existing.class_name!r} vs {incoming.class_name!r}"
        )
    if len(existing.probes) != len(incoming.probes):
        raise ValueError(
            f"Incompatible probe count for class {existing.class_name!r} "
            f"({existing.class_id_hex}): {len(existing.probes)} vs {len(incoming.probes)}"
        )
    merged_probes = tuple(a or b for a, b in zip(existing.probes, incoming.probes, strict=True))
    return ExecClassData(
        class_id=existing.class_id,
        class_name=existing.class_name,
        probes=merged_probes,
    )


def parse_jacoco_exec(source: Path | str | bytes) -> ExecData:
    """Parse a JaCoCo binary ``.exec`` file or bytes payload."""
    if isinstance(source, bytes):
        data = source
    elif isinstance(source, Path):
        data = source.read_bytes()
    else:
        data = Path(source).read_bytes()

    if not data:
        return ExecData(format_version=FORMAT_VERSION, sessions=(), classes=())

    reader = _BinaryReader(data)
    first_block = reader.read_byte()
    if first_block != BLOCK_HEADER:
        raise ValueError(f"Invalid JaCoCo .exec file: expected header block 0x01, got 0x{first_block:02x}")

    magic = reader.read_uint16()
    if magic != MAGIC_NUMBER:
        raise ValueError(f"Invalid JaCoCo .exec magic: expected 0xC0C0, got 0x{magic:04x}")
    version = reader.read_uint16()
    if version not in SUPPORTED_FORMAT_VERSIONS:
        raise ValueError(f"Unsupported JaCoCo .exec format version: 0x{version:04x}")

    sessions: list[SessionInfo] = []
    class_map: dict[int, ExecClassData] = {}
    class_order: list[int] = []

    while not reader.eof:
        block_type = reader.read_byte()
        if block_type == BLOCK_HEADER:
            hdr_magic = reader.read_uint16()
            if hdr_magic != MAGIC_NUMBER:
                raise ValueError(f"Invalid JaCoCo .exec magic: expected 0xC0C0, got 0x{hdr_magic:04x}")
            hdr_version = reader.read_uint16()
            if hdr_version not in SUPPORTED_FORMAT_VERSIONS:
                raise ValueError(f"Unsupported JaCoCo .exec format version: 0x{hdr_version:04x}")
            version = max(version, hdr_version)
        elif block_type == BLOCK_SESSIONINFO:
            session_id = reader.read_utf()
            start_time = reader.read_int64()
            dump_time = reader.read_int64()
            sessions.append(SessionInfo(id=session_id, start_time=start_time, dump_time=dump_time))
        elif block_type == BLOCK_EXECUTIONDATA:
            class_id = reader.read_int64()
            class_name = reader.read_utf()
            probes = reader.read_boolean_array()
            record = ExecClassData(class_id=class_id, class_name=class_name, probes=probes)
            if class_id in class_map:
                class_map[class_id] = _merge_probe_records(class_map[class_id], record)
            else:
                class_map[class_id] = record
                class_order.append(class_id)
        else:
            raise ValueError(f"Unknown JaCoCo .exec block type: 0x{block_type:02x}")

    return ExecData(
        format_version=version,
        sessions=tuple(sessions),
        classes=tuple(class_map[cid] for cid in class_order),
    )


def serialize_jacoco_exec(exec_data: ExecData) -> bytes:
    """Serialize ``ExecData`` to JaCoCo's binary ``.exec`` format (0xC0C0 v0x1007)."""
    out = bytearray()
    out.append(BLOCK_HEADER)
    out.extend(struct.pack(">HH", MAGIC_NUMBER, exec_data.format_version))

    for session in exec_data.sessions:
        out.append(BLOCK_SESSIONINFO)
        id_bytes = _encode_modified_utf8(session.id)
        out.extend(struct.pack(">H", len(id_bytes)))
        out.extend(id_bytes)
        out.extend(struct.pack(">qq", session.start_time, session.dump_time))

    for cls in exec_data.classes:
        out.append(BLOCK_EXECUTIONDATA)
        out.extend(struct.pack(">q", cls.class_id))
        name_bytes = _encode_modified_utf8(cls.class_name)
        out.extend(struct.pack(">H", len(name_bytes)))
        out.extend(name_bytes)
        _write_boolean_array(out, cls.probes)

    return bytes(out)


def write_jacoco_exec(exec_data: ExecData, path: Path | str) -> Path:
    """Write ``ExecData`` to disk in JaCoCo binary ``.exec`` format."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(serialize_jacoco_exec(exec_data))
    return target


def merge_exec_data(items: Sequence[ExecData]) -> ExecData:
    """Merge multiple parsed ``ExecData`` objects with bitwise OR probe merging."""
    if not items:
        return ExecData(format_version=FORMAT_VERSION, sessions=(), classes=())

    version = max(item.format_version for item in items)
    seen_sessions: set[SessionInfo] = set()
    sessions: list[SessionInfo] = []
    class_map: dict[int, ExecClassData] = {}
    class_order: list[int] = []

    for item in items:
        for sess in item.sessions:
            if sess not in seen_sessions:
                seen_sessions.add(sess)
                sessions.append(sess)
        for cls in item.classes:
            if cls.class_id in class_map:
                class_map[cls.class_id] = _merge_probe_records(class_map[cls.class_id], cls)
            else:
                class_map[cls.class_id] = cls
                class_order.append(cls.class_id)

    sessions.sort(key=lambda s: (s.start_time, s.dump_time, s.id))
    return ExecData(
        format_version=version,
        sessions=tuple(sessions),
        classes=tuple(class_map[cid] for cid in class_order),
    )


def merge_exec_files(paths: Sequence[Path | str]) -> ExecData:
    """Parse and merge multiple JaCoCo ``.exec`` files."""
    parsed = [parse_jacoco_exec(p) for p in paths]
    return merge_exec_data(parsed)
