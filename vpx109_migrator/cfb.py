"""Pure-Python MS-CFB (OLE2) v3/v4 compound file reader/writer and VPReg.stg utilities."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import BinaryIO, Sequence

try:
    import olefile
except ImportError:  # pure-Python CompoundFileReader handles .vpx and VPReg.stg with zero deps
    olefile = None  # type: ignore[assignment]

def _cfb_name_key(name: str) -> tuple[int, str]:
    """MS-CFB directory sibling sort order: length first, then uppercase UTF-16."""

    return (len(name), name.upper())


def _cfb_build_bst(
    indices: list[int],
    names: dict[int, str],
    left_sib: dict[int, int],
    right_sib: dict[int, int],
    colors: dict[int, int],
) -> int:
    """Arrange sibling directory entry IDs into a valid balanced red-black tree."""

    NOSTREAM = 0xFFFFFFFF
    ordered = sorted(indices, key=lambda idx: _cfb_name_key(names[idx]))
    if not ordered:
        return NOSTREAM
    max_depth = ordered and (len(ordered).bit_length() - 1)

    def build(lo: int, hi: int, depth: int) -> int:
        if lo > hi:
            return NOSTREAM
        mid = (lo + hi) // 2
        node = ordered[mid]
        left_sib[node] = build(lo, mid - 1, depth + 1)
        right_sib[node] = build(mid + 1, hi, depth + 1)
        # Keep every complete level black; only leaves on an incomplete deepest level are red.
        colors[node] = 0 if (depth == max_depth and depth > 0) else 1
        return node

    root = build(0, len(ordered) - 1, 0)
    colors[root] = 1
    return root


def build_compound_file(storages: dict[str, dict[str, bytes]]) -> bytes:
    """Build a valid MS-CFB v3 OLE compound file for ``user/VPReg.stg``.

    ``storages`` maps top-level storage names (e.g., table registry keys) to
    ``{stream_name: data}``. Streams under 4096 bytes are stored in the Mini
    Stream per MS-CFB §2.2; larger streams use regular 512-byte sectors.
    """

    SECTOR = 512
    MINI_SECTOR = 64
    MINI_CUTOFF = 4096
    FREESECT = 0xFFFFFFFF
    ENDOFCHAIN = 0xFFFFFFFE
    FATSECT = 0xFFFFFFFD
    NOSTREAM = 0xFFFFFFFF

    regular_sectors: list[bytes] = []
    fat_entries: list[int] = []
    mini_stream = bytearray()
    minifat_entries: list[int] = []

    def alloc_regular(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        start = len(regular_sectors)
        chunks = [data[i : i + SECTOR] for i in range(0, len(data), SECTOR)]
        for offset, chunk in enumerate(chunks):
            regular_sectors.append(chunk.ljust(SECTOR, b"\x00"))
            is_last = offset == len(chunks) - 1
            fat_entries.append(ENDOFCHAIN if is_last else start + offset + 1)
        return start

    def alloc_mini(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        start = len(minifat_entries)
        chunks = [data[i : i + MINI_SECTOR] for i in range(0, len(data), MINI_SECTOR)]
        for offset, chunk in enumerate(chunks):
            mini_stream.extend(chunk.ljust(MINI_SECTOR, b"\x00"))
            is_last = offset == len(chunks) - 1
            minifat_entries.append(ENDOFCHAIN if is_last else start + offset + 1)
        return start

    # Directory entry records: (name, obj_type, start_sector, size)
    dir_records: list[list[object]] = [["Root Entry", 5, ENDOFCHAIN, 0]]
    names: dict[int, str] = {0: "Root Entry"}
    left_sib: dict[int, int] = {0: NOSTREAM}
    right_sib: dict[int, int] = {0: NOSTREAM}
    child_id: dict[int, int] = {0: NOSTREAM}
    colors: dict[int, int] = {0: 1}

    top_ids: list[int] = []
    for storage_name, streams in storages.items():
        storage_id = len(dir_records)
        dir_records.append([storage_name, 1, 0, 0])
        names[storage_id] = storage_name
        left_sib[storage_id] = NOSTREAM
        right_sib[storage_id] = NOSTREAM
        child_id[storage_id] = NOSTREAM
        colors[storage_id] = 1
        top_ids.append(storage_id)

        stream_ids: list[int] = []
        for stream_name, data in streams.items():
            sid = len(dir_records)
            if not data:
                start_sec = ENDOFCHAIN
            elif len(data) < MINI_CUTOFF:
                start_sec = alloc_mini(data)
            else:
                start_sec = alloc_regular(data)
            dir_records.append([stream_name, 2, start_sec, len(data)])
            names[sid] = stream_name
            left_sib[sid] = NOSTREAM
            right_sib[sid] = NOSTREAM
            child_id[sid] = NOSTREAM
            colors[sid] = 1
            stream_ids.append(sid)
        child_id[storage_id] = _cfb_build_bst(stream_ids, names, left_sib, right_sib, colors)

    child_id[0] = _cfb_build_bst(top_ids, names, left_sib, right_sib, colors)

    # Store the Mini Stream in regular sectors (if non-empty) and wire it to Root Entry.
    if mini_stream:
        mini_start = alloc_regular(bytes(mini_stream))
        dir_records[0][2] = mini_start
        dir_records[0][3] = len(mini_stream)

    # MiniFAT sectors
    minifat_start = ENDOFCHAIN
    minifat_sector_count = 0
    if minifat_entries:
        entries_per_sector = SECTOR // 4
        while len(minifat_entries) % entries_per_sector != 0:
            minifat_entries.append(FREESECT)
        minifat_bytes = b"".join(val.to_bytes(4, "little") for val in minifat_entries)
        minifat_start = alloc_regular(minifat_bytes)
        minifat_sector_count = len(minifat_bytes) // SECTOR

    # Directory sectors (4 entries of 128 bytes per 512-byte sector)
    dir_bytes = bytearray()
    for idx, (entry_name, obj_type, start_sec, size) in enumerate(dir_records):
        encoded = str(entry_name).encode("utf-16-le")[:62] + b"\x00\x00"
        entry = bytearray(128)
        entry[0:64] = encoded.ljust(64, b"\x00")
        entry[64:66] = len(encoded).to_bytes(2, "little")
        entry[66] = int(obj_type)
        entry[67] = colors[idx]
        entry[68:72] = left_sib[idx].to_bytes(4, "little")
        entry[72:76] = right_sib[idx].to_bytes(4, "little")
        entry[76:80] = child_id[idx].to_bytes(4, "little")
        entry[116:120] = int(start_sec).to_bytes(4, "little")
        entry[120:124] = int(size).to_bytes(4, "little")
        dir_bytes.extend(entry)
    while len(dir_bytes) % SECTOR != 0:
        dir_bytes.extend(bytes(128))
    dir_start = alloc_regular(bytes(dir_bytes))

    # FAT sectors (each holds 128 4-byte sector pointers; FAT sectors mark themselves FATSECT)
    entries_per_fat = SECTOR // 4
    fat_count = 1
    while (len(fat_entries) + fat_count) > fat_count * entries_per_fat:
        fat_count += 1
    if fat_count > 109:
        raise ValueError("VPReg.stg split exceeds 109 FAT sectors")
    fat_sector_ids: list[int] = []
    for _ in range(fat_count):
        fat_sector_ids.append(len(fat_entries))
        fat_entries.append(FATSECT)
    while len(fat_entries) < fat_count * entries_per_fat:
        fat_entries.append(FREESECT)
    for idx in range(fat_count):
        chunk = fat_entries[idx * entries_per_fat : (idx + 1) * entries_per_fat]
        regular_sectors.append(b"".join(val.to_bytes(4, "little") for val in chunk))

    header = bytearray(SECTOR)
    header[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    header[24:26] = (0x003E).to_bytes(2, "little")
    header[26:28] = (0x0003).to_bytes(2, "little")
    header[28:30] = (0xFFFE).to_bytes(2, "little")
    header[30:32] = (9).to_bytes(2, "little")
    header[32:34] = (6).to_bytes(2, "little")
    header[44:48] = fat_count.to_bytes(4, "little")
    header[48:52] = dir_start.to_bytes(4, "little")
    header[56:60] = MINI_CUTOFF.to_bytes(4, "little")
    header[60:64] = minifat_start.to_bytes(4, "little")
    header[64:68] = minifat_sector_count.to_bytes(4, "little")
    header[68:72] = ENDOFCHAIN.to_bytes(4, "little")
    for slot in range(109):
        value = fat_sector_ids[slot] if slot < len(fat_sector_ids) else FREESECT
        header[76 + slot * 4 : 80 + slot * 4] = value.to_bytes(4, "little")
    return bytes(header) + b"".join(regular_sectors)


def empty_compound_file() -> bytes:
    """A valid empty OLE compound file, which is what an empty VPReg.stg is."""

    return build_compound_file({})


class CompoundFileReader:
    """Minimal zero-dependency MS-CFB v3/v4 (OLE Compound File) reader.

    Reads streams from ``.vpx`` tables (both v3 512-byte and v4 4096-byte
    sectors, including DIFAT chains for 100+ MB tables) and ``VPReg.stg``
    without external packages. Only seeks to the sectors of requested streams.
    """

    MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    FREESECT = 0xFFFFFFFF
    ENDOFCHAIN = 0xFFFFFFFE
    NOSTREAM = 0xFFFFFFFF

    def __init__(self, path: Path) -> None:
        self._fp: BinaryIO = path.open("rb")
        try:
            header = self._fp.read(512)
            if len(header) < 512 or header[:8] != self.MAGIC:
                raise ValueError("not an OLE compound file")
            self.major_version = struct.unpack_from("<H", header, 26)[0]
            sector_shift = struct.unpack_from("<H", header, 30)[0]
            mini_shift = struct.unpack_from("<H", header, 32)[0]
            if sector_shift not in (9, 12) or mini_shift != 6:
                raise ValueError(f"unsupported CFB sector shift {sector_shift}/{mini_shift}")
            self.sector_size = 1 << sector_shift
            self.mini_sector_size = 1 << mini_shift
            self.first_dir_sector = struct.unpack_from("<I", header, 48)[0]
            self.mini_cutoff = struct.unpack_from("<I", header, 56)[0]
            self.first_minifat_sector = struct.unpack_from("<I", header, 60)[0]
            self.first_difat_sector = struct.unpack_from("<I", header, 68)[0]
            self.difat_count = struct.unpack_from("<I", header, 72)[0]

            # Build DIFAT -> FAT sector ID list
            fat_sector_ids = [
                sid
                for sid in struct.unpack_from("<109I", header, 76)
                if sid < 0xFFFFFFFA
            ]
            difat_sec = self.first_difat_sector
            seen_difat: set[int] = set()
            entries_per_difat = (self.sector_size // 4) - 1
            while difat_sec < 0xFFFFFFFA and difat_sec not in seen_difat and len(seen_difat) <= self.difat_count + 16:
                seen_difat.add(difat_sec)
                raw = self._read_sector(difat_sec)
                vals = struct.unpack_from(f"<{entries_per_difat + 1}I", raw, 0)
                fat_sector_ids.extend(sid for sid in vals[:-1] if sid < 0xFFFFFFFA)
                difat_sec = vals[-1]

            # Load FAT
            per_fat = self.sector_size // 4
            self._fat: list[int] = []
            for fsid in fat_sector_ids:
                raw = self._read_sector(fsid)
                self._fat.extend(struct.unpack_from(f"<{per_fat}I", raw, 0))

            # Load Directory entries
            dir_bytes = self._read_regular_chain(self.first_dir_sector)
            self._dir_entries: list[tuple[str, int, int, int, int, int, int]] = []
            for off in range(0, len(dir_bytes), 128):
                chunk = dir_bytes[off : off + 128]
                if len(chunk) < 128:
                    break
                name_len = struct.unpack_from("<H", chunk, 64)[0]
                obj_type = chunk[66]
                left_id, right_id, child_id = struct.unpack_from("<3I", chunk, 68)
                start_sec = struct.unpack_from("<I", chunk, 116)[0]
                if self.major_version >= 4:
                    size = struct.unpack_from("<Q", chunk, 120)[0]
                else:
                    size = struct.unpack_from("<I", chunk, 120)[0]
                if 2 <= name_len <= 64:
                    raw_name = chunk[: name_len - 2]
                    name = raw_name.decode("utf-16-le", errors="replace")
                else:
                    name = ""
                self._dir_entries.append((name, obj_type, left_id, right_id, child_id, start_sec, size))

            if not self._dir_entries or self._dir_entries[0][1] != 5:
                raise ValueError("missing CFB root entry")
            self._root_start = self._dir_entries[0][5]
            self._root_size = self._dir_entries[0][6]
            self._minifat: list[int] | None = None
            self._ministream: bytes | None = None

            # Walk directory tree into {path_tuple: (start_sector, size)}
            self._streams: dict[tuple[str, ...], tuple[int, int]] = {}
            self._walk_dir(self._dir_entries[0][4], (), set())
        except BaseException:
            self._fp.close()
            raise

    def __enter__(self) -> "CompoundFileReader":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._fp.close()

    def _read_sector(self, sector_id: int) -> bytes:
        self._fp.seek((sector_id + 1) * self.sector_size)
        return self._fp.read(self.sector_size)

    def _read_regular_chain(self, start_sector: int, max_bytes: int | None = None) -> bytes:
        if start_sector >= 0xFFFFFFFA:
            return b""
        chunks: list[bytes] = []
        total = 0
        sec = start_sector
        seen: set[int] = set()
        fat_len = len(self._fat)
        while sec < 0xFFFFFFFA and sec < fat_len and sec not in seen:
            seen.add(sec)
            data = self._read_sector(sec)
            chunks.append(data)
            total += len(data)
            if max_bytes is not None and total >= max_bytes:
                break
            sec = self._fat[sec]
        joined = b"".join(chunks)
        return joined[:max_bytes] if max_bytes is not None else joined

    def _ensure_mini(self) -> None:
        if self._minifat is not None:
            return
        if self.first_minifat_sector >= 0xFFFFFFFA or self._root_start >= 0xFFFFFFFA:
            self._minifat = []
            self._ministream = b""
            return
        mf_bytes = self._read_regular_chain(self.first_minifat_sector)
        count = len(mf_bytes) // 4
        self._minifat = list(struct.unpack_from(f"<{count}I", mf_bytes, 0))
        self._ministream = self._read_regular_chain(self._root_start, self._root_size)

    def _walk_dir(self, entry_id: int, prefix: tuple[str, ...], visited: set[int]) -> None:
        if entry_id == self.NOSTREAM or entry_id >= len(self._dir_entries) or entry_id in visited:
            return
        visited.add(entry_id)
        name, obj_type, left_id, right_id, child_id, start_sec, size = self._dir_entries[entry_id]
        self._walk_dir(left_id, prefix, visited)
        if obj_type == 1:  # storage
            self._walk_dir(child_id, prefix + (name,), set())
        elif obj_type == 2:  # stream
            self._streams[prefix + (name,)] = (start_sec, size)
        self._walk_dir(right_id, prefix, visited)

    def listdir(self) -> list[list[str]]:
        return [list(key) for key in self._streams]

    def get_size(self, entry: Sequence[str]) -> int:
        return self._streams[tuple(entry)][1]

    def read_stream(self, entry: Sequence[str]) -> bytes:
        start_sec, size = self._streams[tuple(entry)]
        if size == 0 or start_sec >= 0xFFFFFFFA:
            return b""
        if size < self.mini_cutoff:
            self._ensure_mini()
            assert self._minifat is not None and self._ministream is not None
            chunks: list[bytes] = []
            total = 0
            sec = start_sec
            seen: set[int] = set()
            msize = self.mini_sector_size
            mf_len = len(self._minifat)
            while sec < 0xFFFFFFFA and sec < mf_len and sec not in seen and total < size:
                seen.add(sec)
                off = sec * msize
                chunks.append(self._ministream[off : off + msize])
                total += msize
                sec = self._minifat[sec]
            return b"".join(chunks)[:size]
        return self._read_regular_chain(start_sec, size)


def is_cfb_file(path: Path) -> bool:
    try:
        with path.open("rb") as fp:
            return fp.read(8) == CompoundFileReader.MAGIC
    except OSError:
        return False


def read_vpreg_storages(path: Path) -> dict[str, tuple[str, dict[str, bytes]]]:
    """Read top-level storages from a shared ``User/VPReg.stg``.

    Uses the built-in zero-dependency ``CompoundFileReader`` (falling back to
    ``olefile`` only if installed and needed).
    Returns ``{casefolded_storage_name: (original_name, {stream_name: bytes})}``.
    """

    if not path.is_file() or not is_cfb_file(path):
        return {}
    result: dict[str, tuple[str, dict[str, bytes]]] = {}
    try:
        with CompoundFileReader(path) as compound:
            for entry in compound.listdir():
                if len(entry) != 2:
                    continue
                storage_name, stream_name = entry
                key = storage_name.casefold()
                if key not in result:
                    result[key] = (storage_name, {})
                result[key][1][stream_name] = compound.read_stream(entry)
        return result
    except Exception:
        if olefile is None:
            return {}
    compound_ole = olefile.OleFileIO(str(path))
    try:
        for entry in compound_ole.listdir():
            if len(entry) != 2:
                continue
            storage_name, stream_name = entry
            key = storage_name.casefold()
            if key not in result:
                result[key] = (storage_name, {})
            result[key][1][stream_name] = compound_ole.openstream(entry).read()
    finally:
        compound_ole.close()
    return result


_VPX_TABLEINFO_FIELDS = (
    "TableName",
    "AuthorName",
    "TableVersion",
    "ReleaseDate",
    "TableDescription",
    "TableBlurb",
    "AuthorWebSite",
    "AuthorEmail",
    "TableRules",
)


def _decode_vpx_tableinfo_bytes(raw: bytes) -> str:
    """Decode a VPX ``TableInfo/*`` stream (UTF-16LE, falling back to UTF-8/latin-1)."""
    if not raw:
        return ""
    if len(raw) >= 2 and (len(raw) % 2 == 0) and (b"\x00" in raw or raw[:2] == b"\xff\xfe"):
        try:
            text = raw.decode("utf-16-le", errors="ignore").lstrip("\ufeff")
            return text.replace("\x00", "").strip()
        except Exception:
            pass
    try:
        return raw.decode("utf-8").replace("\x00", "").strip()
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace").replace("\x00", "").strip()


def read_vpx_table_info(path: Path) -> dict[str, str]:
    """Read ``TableInfo/*`` metadata streams from a ``.vpx`` OLE compound file.

    Returns a dict containing any non-empty fields among ``TableName``, ``AuthorName``,
    ``TableVersion``, ``ReleaseDate``, ``TableDescription``, ``TableBlurb``,
    ``AuthorWebSite``, ``AuthorEmail``, and ``TableRules``.
    """
    if not path.is_file() or not is_cfb_file(path):
        return {}
    wanted_cf = {name.casefold(): name for name in _VPX_TABLEINFO_FIELDS}
    out: dict[str, str] = {}
    try:
        with CompoundFileReader(path) as compound:
            for entry in compound.listdir():
                if len(entry) != 2 or entry[0].casefold() != "tableinfo":
                    continue
                canon = wanted_cf.get(entry[1].casefold())
                if canon is None:
                    continue
                val = _decode_vpx_tableinfo_bytes(compound.read_stream(entry))
                if val:
                    out[canon] = val
    except Exception:
        return {}
    return out
