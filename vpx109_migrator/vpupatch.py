"""Zero-dependency JojoDiff (``.dif``) VPU Remix patcher and VPX validator."""

from __future__ import annotations

import io
import os
import re
import struct
from pathlib import Path
from typing import BinaryIO, Sequence

from .cfb import CompoundFileReader
from .models import _temp_sibling_path
from .script_parser import extract_script

ESC = 0xA7
MOD = 0xA6
INS = 0xA5
DEL = 0xA4
EQL = 0xA3
BKT = 0xA2
NONE = -1

_OPCODES = frozenset((MOD, INS, DEL, EQL, BKT))
_CHUNK_SIZE = 262_144  # 256 KiB buffered patch read
_COPY_CHUNK = 65_536   # 64 KiB EQL stream copy

_SINGLE_BYTES = tuple(bytes((i,)) for i in range(256))
_ESC_BYTE = _SINGLE_BYTES[ESC]
_ESC_MOD_BYTES = bytes((ESC, MOD))
_ESC_INS_BYTES = bytes((ESC, INS))

_VPU_PATCH_COMMENT_RE = re.compile(
    r"(?i)VPU\s*Remix|VPU\s*Patch|Patch(?:ing|er)\s+(?:System|Tool)"
)


class VpuPatchError(OSError):
    """Base error raised when applying or validating a VPU JojoDiff patch."""


class VpuPatchMismatchError(VpuPatchError):
    """Raised when the base file does not match the patch offsets or VPX structure."""


class VpuPatchCorruptError(VpuPatchError):
    """Raised when the ``.dif`` patch stream is truncated or malformed."""


def is_opcode(b: int) -> bool:
    """Return True if byte ``b`` is a JojoDiff opcode."""

    return b in _OPCODES


IsOpcode = is_opcode


def _decode_length_prefix(first: int, read_exact) -> int:
    """Decode a JojoDiff variable-length integer given its first byte."""

    if first <= 251:
        return first + 1
    if first == 252:
        nxt = read_exact(1)[0]
        return 253 + nxt
    if first == 253:
        return struct.unpack(">H", read_exact(2))[0]
    if first == 254:
        return struct.unpack(">I", read_exact(4))[0]
    val = struct.unpack(">q", read_exact(8))[0]
    if val < 0:
        raise VpuPatchCorruptError(f"negative JojoDiff 64-bit length: {val}")
    return val


def _read_length(stream: BinaryIO) -> int:
    """Read a JojoDiff variable-length integer from ``stream``."""

    first_raw = stream.read(1)
    if not first_raw:
        raise VpuPatchCorruptError("unexpected EOF reading JojoDiff length")

    def _exact(n: int) -> bytes:
        data = stream.read(n)
        if len(data) != n:
            raise VpuPatchCorruptError("unexpected EOF reading JojoDiff length")
        return data

    return _decode_length_prefix(first_raw[0], _exact)


class _PatchBuffer:
    """Buffered chunk reader over a ``.dif`` binary stream."""

    __slots__ = ("_stream", "buf", "mv", "pos")

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self.buf = b""
        self.mv = memoryview(self.buf)
        self.pos = 0

    def refill(self) -> bool:
        self.buf = self._stream.read(_CHUNK_SIZE)
        self.mv = memoryview(self.buf)
        self.pos = 0
        return bool(self.buf)

    def read_byte(self) -> int | None:
        if self.pos >= len(self.buf) and not self.refill():
            return None
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def read_exact(self, n: int) -> bytes:
        avail = len(self.buf) - self.pos
        if avail >= n:
            out = self.buf[self.pos : self.pos + n]
            self.pos += n
            return out
        parts: list[bytes] = []
        if avail > 0:
            parts.append(self.buf[self.pos :])
        remaining = n - avail
        while remaining > 0:
            if not self.refill():
                raise VpuPatchCorruptError("unexpected EOF in JojoDiff stream")
            take = len(self.buf) if len(self.buf) < remaining else remaining
            parts.append(self.buf[:take])
            self.pos = take
            remaining -= take
        return b"".join(parts)

    def read_length(self) -> int:
        first = self.read_byte()
        if first is None:
            raise VpuPatchCorruptError("unexpected EOF reading JojoDiff length")
        return _decode_length_prefix(first, self.read_exact)


def _run_jojodiff(
    source: BinaryIO | None,
    patch: BinaryIO,
    output: BinaryIO | None,
    *,
    source_size: int | None = None,
) -> int:
    """Execute the JojoDiff state machine, returning ``max_org``."""

    if source is not None and source_size is None and source.seekable():
        source.seek(0, io.SEEK_END)
        source_size = source.tell()
        source.seek(0, io.SEEK_SET)

    source_cursor = 0
    if source is not None and source.seekable():
        source_cursor = source.tell()

    reader = _PatchBuffer(patch)
    op = NONE
    pos_org = 0
    max_org = 0

    while True:
        if op == NONE:
            b = reader.read_byte()
            if b is None:
                break
            if b != ESC:
                if output is not None:
                    output.write(_SINGLE_BYTES[b])
                pos_org += 1
                if pos_org > max_org:
                    max_org = pos_org
                op = MOD
            else:
                nxt = reader.read_byte()
                if nxt is None:
                    raise VpuPatchCorruptError("unexpected EOF after ESC in JojoDiff stream")
                if nxt in _OPCODES:
                    op = nxt
                elif nxt == ESC:
                    if output is not None:
                        output.write(_ESC_BYTE)
                    pos_org += 1
                    if pos_org > max_org:
                        max_org = pos_org
                    op = MOD
                else:
                    if output is not None:
                        output.write(bytes((ESC, nxt)))
                    pos_org += 2
                    if pos_org > max_org:
                        max_org = pos_org
                    op = MOD
            continue

        if op == DEL:
            length = reader.read_length()
            if source_size is not None and length > source_size - pos_org:
                raise VpuPatchMismatchError(
                    f"JojoDiff DEL exceeds base size (pos={pos_org}, len={length}, base={source_size})"
                )
            pos_org += length
            if pos_org > max_org:
                max_org = pos_org
            op = NONE
            continue

        if op == EQL:
            length = reader.read_length()
            if source_size is not None and length > source_size - pos_org:
                raise VpuPatchMismatchError(
                    f"JojoDiff EQL exceeds base size (pos={pos_org}, len={length}, base={source_size})"
                )
            if source is not None and output is not None and length > 0:
                if source_cursor != pos_org:
                    source.seek(pos_org)
                    source_cursor = pos_org
                remaining = length
                while remaining > 0:
                    to_read = _COPY_CHUNK if remaining > _COPY_CHUNK else remaining
                    chunk = source.read(to_read)
                    if len(chunk) != to_read:
                        raise VpuPatchMismatchError(
                            f"JojoDiff EQL hit unexpected EOF in base file at pos={pos_org}"
                        )
                    output.write(chunk)
                    remaining -= to_read
                    source_cursor += to_read
            pos_org += length
            if pos_org > max_org:
                max_org = pos_org
            op = NONE
            continue

        if op == BKT:
            length = reader.read_length()
            if length > pos_org:
                raise VpuPatchMismatchError(
                    f"JojoDiff BKT underflow (pos={pos_org}, back={length})"
                )
            pos_org -= length
            op = NONE
            continue

        # MOD or INS data run: scan for 0xA7 in C via bytes.find().
        is_mod = op == MOD
        while op in (MOD, INS):
            if reader.pos >= len(reader.buf) and not reader.refill():
                op = NONE
                break
            esc_idx = reader.buf.find(ESC, reader.pos)
            if esc_idx == -1:
                span_len = len(reader.buf) - reader.pos
                if output is not None:
                    output.write(reader.mv[reader.pos :])
                if is_mod:
                    pos_org += span_len
                    if pos_org > max_org:
                        max_org = pos_org
                reader.pos = len(reader.buf)
                continue

            if esc_idx > reader.pos:
                span_len = esc_idx - reader.pos
                if output is not None:
                    output.write(reader.mv[reader.pos : esc_idx])
                if is_mod:
                    pos_org += span_len
                    if pos_org > max_org:
                        max_org = pos_org
                reader.pos = esc_idx

            reader.pos += 1  # consume ESC
            nxt = reader.read_byte()
            if nxt is None:
                raise VpuPatchCorruptError("unexpected EOF after ESC in JojoDiff stream")
            if nxt == ESC:
                if output is not None:
                    output.write(_ESC_BYTE)
                if is_mod:
                    pos_org += 1
                    if pos_org > max_org:
                        max_org = pos_org
            elif nxt == op:
                if output is not None:
                    output.write(_ESC_MOD_BYTES if is_mod else _ESC_INS_BYTES)
                if is_mod:
                    pos_org += 2
                    if pos_org > max_org:
                        max_org = pos_org
            elif nxt in _OPCODES:
                op = nxt
                break
            else:
                if output is not None:
                    output.write(bytes((ESC, nxt)))
                if is_mod:
                    pos_org += 2
                    if pos_org > max_org:
                        max_org = pos_org

    return max_org


def apply_jojodiff_stream(
    source: BinaryIO,
    patch: BinaryIO,
    output: BinaryIO,
    *,
    source_size: int | None = None,
) -> int:
    """Apply a JojoDiff ``.dif`` stream from ``patch`` onto ``source``, writing ``output``.

    Returns the highest source byte offset (``max_org``) referenced by the patch.
    """

    return _run_jojodiff(source, patch, output, source_size=source_size)


def estimate_base_size(patch_path: Path) -> int | None:
    """Walk a ``.dif`` patch without a base file and return ``max_org``, or None on error."""

    try:
        with patch_path.open("rb") as patch_fp:
            return _run_jojodiff(None, patch_fp, None, source_size=None)
    except (OSError, VpuPatchError):
        return None


def base_size_fits(table_size: int, orig_size: int) -> bool:
    """Return True if ``table_size`` is within tolerance of a patch's ``orig_size``."""

    if orig_size < 0 or table_size < orig_size:
        return False
    return (table_size - orig_size) <= max(4096, orig_size // 200)


def validate_patched_vpx(vpx_path: Path) -> tuple[bool, str]:
    """Verify ``vpx_path`` is a valid MS-CFB VPX file with readable GameData and script."""

    if not vpx_path.is_file():
        return False, f"patched file does not exist: {vpx_path}"
    try:
        with CompoundFileReader(vpx_path) as compound:
            gamedata_entry: list[str] | None = None
            for entry in compound.listdir():
                if "/".join(entry).lower() == "gamestg/gamedata":
                    gamedata_entry = entry
                    break
            if gamedata_entry is None:
                return False, "missing GameStg/GameData stream"
            gamedata = compound.read_stream(gamedata_entry)
            if not gamedata:
                return False, "empty GameStg/GameData stream"
    except Exception as exc:
        return False, f"invalid MS-CFB container: {exc}"

    try:
        script_text, reason = extract_script(vpx_path, None)
    except Exception as exc:
        return False, f"script extraction failed: {exc}"
    if not script_text or not script_text.strip():
        return False, f"empty or missing table script ({reason})"
    return True, ""


def apply_vpu_patch(
    base_path: Path,
    patch_path: Path,
    output_path: Path,
    *,
    validate_vpx: bool = True,
) -> Path:
    """Apply a VPU Remix JojoDiff ``.dif`` patch atomically to produce ``output_path``."""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _temp_sibling_path(output_path, ".tmp")
    try:
        base_size = base_path.stat().st_size
        with base_path.open("rb") as base_fp, patch_path.open("rb") as patch_fp, tmp_path.open(
            "wb"
        ) as out_fp:
            apply_jojodiff_stream(base_fp, patch_fp, out_fp, source_size=base_size)

        if validate_vpx:
            ok, reason = validate_patched_vpx(tmp_path)
            if not ok:
                raise VpuPatchMismatchError(f"patched VPX validation failed: {reason}")

        os.replace(tmp_path, output_path)
        return output_path
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def is_vpu_patch_entry(features: Sequence[str], comment: str = "") -> bool:
    """Return True if archive/manifest metadata identifies a VPU Remix patch release."""

    for feat in features:
        if feat.strip().lower() == "vpu patch":
            return True
    if comment and _VPU_PATCH_COMMENT_RE.search(comment):
        return True
    return False


__all__ = [
    "BKT",
    "DEL",
    "EQL",
    "ESC",
    "INS",
    "IsOpcode",
    "MOD",
    "NONE",
    "VpuPatchCorruptError",
    "VpuPatchError",
    "VpuPatchMismatchError",
    "apply_jojodiff_stream",
    "apply_vpu_patch",
    "base_size_fits",
    "estimate_base_size",
    "is_opcode",
    "is_vpu_patch_entry",
    "validate_patched_vpx",
]
