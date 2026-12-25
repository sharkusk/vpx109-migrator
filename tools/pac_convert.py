#!/usr/bin/env python3
"""Standalone Pin2DMD PAC (v1/v2) to PAL + VNI/FSQ converter CLI.

SPDX-License-Identifier: GPL-3.0-or-later

Copyright (C) 2026 vpx109-migrator contributors

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

Format credit: Pin2DMD PAC container structure and AES-128-CBC (Key = IV = vni.key)
loader specification are based on the open-source Pin2DMD/VNI loader in
freezy/dmd-extensions (https://github.com/freezy/dmd-extensions, GPL-3.0).

Security note: This tool NEVER bundles, stores, or logs any decryption key.
Pass your 32-hex-char ``vni.key`` via the ``VNI_KEY`` environment variable
(recommended) or ``--key``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
import zlib
from pathlib import Path


class PacDecryptError(ValueError):
    """Raised when a .pac file cannot be parsed or decrypted."""


_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def validate_key(raw: str | None) -> str:
    """Validate and normalize a 32-hex-char (16-byte) AES-128 key without echoing it."""

    cleaned = (raw or "").strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    cleaned = re.sub(r"[\s:-]+", "", cleaned)
    if not cleaned:
        raise PacDecryptError("PAC decryption key is empty (set VNI_KEY or pass --key)")
    if len(cleaned) != 32:
        raise PacDecryptError(
            f"PAC decryption key must be 32 hex characters (16 bytes), got {len(cleaned)}"
        )
    if not _HEX32_RE.match(cleaned):
        raise PacDecryptError("PAC decryption key contains non-hexadecimal characters")
    return cleaned.lower()


# ---------------------------------------------------------------------------
# FIPS-197 AES-128 with 32-bit T-tables (pure Python 3.9+, zero dependencies)
# ---------------------------------------------------------------------------


def _gf_mul(a: int, b: int) -> int:
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return res


def _build_aes_tables() -> tuple[
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
]:
    exp_tbl = [0] * 512
    log_tbl = [0] * 256
    val = 1
    for i in range(255):
        exp_tbl[i] = val
        exp_tbl[i + 255] = val
        log_tbl[val] = i
        val = _gf_mul(val, 3)

    sbox = [0] * 256
    inv_sbox = [0] * 256
    for x in range(256):
        inv = 0 if x == 0 else exp_tbl[255 - log_tbl[x]]
        s = (
            inv
            ^ ((inv << 1) | (inv >> 7))
            ^ ((inv << 2) | (inv >> 6))
            ^ ((inv << 3) | (inv >> 5))
            ^ ((inv << 4) | (inv >> 4))
            ^ 0x63
        ) & 0xFF
        sbox[x] = s
        inv_sbox[s] = x

    rcon = [0] * 11
    rc = 1
    for i in range(1, 11):
        rcon[i] = rc << 24
        rc = _gf_mul(rc, 2)

    te0, te1, te2, te3 = [0] * 256, [0] * 256, [0] * 256, [0] * 256
    td0, td1, td2, td3 = [0] * 256, [0] * 256, [0] * 256, [0] * 256
    for x in range(256):
        s = sbox[x]
        s2 = _gf_mul(s, 2)
        s3 = s2 ^ s
        w = (s2 << 24) | (s << 16) | (s << 8) | s3
        te0[x] = w
        te1[x] = ((w >> 8) | (w << 24)) & 0xFFFFFFFF
        te2[x] = ((w >> 16) | (w << 16)) & 0xFFFFFFFF
        te3[x] = ((w >> 24) | (w << 8)) & 0xFFFFFFFF

        isb = inv_sbox[x]
        dw = (
            (_gf_mul(isb, 14) << 24)
            | (_gf_mul(isb, 9) << 16)
            | (_gf_mul(isb, 13) << 8)
            | _gf_mul(isb, 11)
        )
        td0[x] = dw
        td1[x] = ((dw >> 8) | (dw << 24)) & 0xFFFFFFFF
        td2[x] = ((dw >> 16) | (dw << 16)) & 0xFFFFFFFF
        td3[x] = ((dw >> 24) | (dw << 8)) & 0xFFFFFFFF

    return (
        tuple(sbox),
        tuple(inv_sbox),
        tuple(rcon),
        tuple(te0),
        tuple(te1),
        tuple(te2),
        tuple(te3),
        tuple(td0),
        tuple(td1),
        tuple(td2),
        tuple(td3),
    )


(
    _SBOX,
    _INV_SBOX,
    _RCON,
    _TE0,
    _TE1,
    _TE2,
    _TE3,
    _TD0,
    _TD1,
    _TD2,
    _TD3,
) = _build_aes_tables()

_REV_BYTE = tuple(int(f"{i:08b}"[::-1], 2) for i in range(256))


def _expand_key_enc(key: bytes) -> list[int]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    w = list(struct.unpack(">4I", key))
    sbox = _SBOX
    rcon = _RCON
    for i in range(4, 44):
        temp = w[i - 1]
        if (i & 3) == 0:
            temp = (
                (sbox[(temp >> 16) & 0xFF] << 24)
                | (sbox[(temp >> 8) & 0xFF] << 16)
                | (sbox[temp & 0xFF] << 8)
                | sbox[(temp >> 24) & 0xFF]
            ) ^ rcon[i >> 2]
        w.append(w[i - 4] ^ temp)
    return w


def _expand_key_dec(key: bytes) -> list[int]:
    ek = _expand_key_enc(key)
    dk = [0] * 44
    dk[0:4] = ek[40:44]
    dk[40:44] = ek[0:4]
    sbox = _SBOX
    td0, td1, td2, td3 = _TD0, _TD1, _TD2, _TD3
    for r in range(1, 10):
        src = (10 - r) * 4
        dst = r * 4
        for j in range(4):
            word = ek[src + j]
            dk[dst + j] = (
                td0[sbox[(word >> 24) & 0xFF]]
                ^ td1[sbox[(word >> 16) & 0xFF]]
                ^ td2[sbox[(word >> 8) & 0xFF]]
                ^ td3[sbox[word & 0xFF]]
            )
    return dk


def aes128_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    n = len(ciphertext)
    if n == 0 or (n & 15) != 0:
        raise PacDecryptError(
            f"AES-128-CBC ciphertext length must be a non-zero multiple of 16 bytes (got {n})"
        )
    rk = _expand_key_dec(key)
    (
        rk0, rk1, rk2, rk3,
        rk4, rk5, rk6, rk7,
        rk8, rk9, rk10, rk11,
        rk12, rk13, rk14, rk15,
        rk16, rk17, rk18, rk19,
        rk20, rk21, rk22, rk23,
        rk24, rk25, rk26, rk27,
        rk28, rk29, rk30, rk31,
        rk32, rk33, rk34, rk35,
        rk36, rk37, rk38, rk39,
        rk40, rk41, rk42, rk43,
    ) = rk

    td0, td1, td2, td3 = _TD0, _TD1, _TD2, _TD3
    isb = _INV_SBOX

    p0, p1, p2, p3 = struct.unpack(">4I", iv)
    out = bytearray(n)
    pack_into = struct.Struct(">4I").pack_into
    iter_blocks = struct.Struct(">4I").iter_unpack

    offset = 0
    for c0, c1, c2, c3 in iter_blocks(ciphertext):
        s0 = c0 ^ rk0
        s1 = c1 ^ rk1
        s2 = c2 ^ rk2
        s3 = c3 ^ rk3

        t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^ td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk4
        t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^ td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk5
        t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^ td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk6
        t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^ td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk7

        s0 = td0[t0 >> 24] ^ td1[(t3 >> 16) & 0xFF] ^ td2[(t2 >> 8) & 0xFF] ^ td3[t1 & 0xFF] ^ rk8
        s1 = td0[t1 >> 24] ^ td1[(t0 >> 16) & 0xFF] ^ td2[(t3 >> 8) & 0xFF] ^ td3[t2 & 0xFF] ^ rk9
        s2 = td0[t2 >> 24] ^ td1[(t1 >> 16) & 0xFF] ^ td2[(t0 >> 8) & 0xFF] ^ td3[t3 & 0xFF] ^ rk10
        s3 = td0[t3 >> 24] ^ td1[(t2 >> 16) & 0xFF] ^ td2[(t1 >> 8) & 0xFF] ^ td3[t0 & 0xFF] ^ rk11

        t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^ td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk12
        t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^ td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk13
        t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^ td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk14
        t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^ td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk15

        s0 = td0[t0 >> 24] ^ td1[(t3 >> 16) & 0xFF] ^ td2[(t2 >> 8) & 0xFF] ^ td3[t1 & 0xFF] ^ rk16
        s1 = td0[t1 >> 24] ^ td1[(t0 >> 16) & 0xFF] ^ td2[(t3 >> 8) & 0xFF] ^ td3[t2 & 0xFF] ^ rk17
        s2 = td0[t2 >> 24] ^ td1[(t1 >> 16) & 0xFF] ^ td2[(t0 >> 8) & 0xFF] ^ td3[t3 & 0xFF] ^ rk18
        s3 = td0[t3 >> 24] ^ td1[(t2 >> 16) & 0xFF] ^ td2[(t1 >> 8) & 0xFF] ^ td3[t0 & 0xFF] ^ rk19

        t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^ td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk20
        t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^ td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk21
        t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^ td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk22
        t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^ td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk23

        s0 = td0[t0 >> 24] ^ td1[(t3 >> 16) & 0xFF] ^ td2[(t2 >> 8) & 0xFF] ^ td3[t1 & 0xFF] ^ rk24
        s1 = td0[t1 >> 24] ^ td1[(t0 >> 16) & 0xFF] ^ td2[(t3 >> 8) & 0xFF] ^ td3[t2 & 0xFF] ^ rk25
        s2 = td0[t2 >> 24] ^ td1[(t1 >> 16) & 0xFF] ^ td2[(t0 >> 8) & 0xFF] ^ td3[t3 & 0xFF] ^ rk26
        s3 = td0[t3 >> 24] ^ td1[(t2 >> 16) & 0xFF] ^ td2[(t1 >> 8) & 0xFF] ^ td3[t0 & 0xFF] ^ rk27

        t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^ td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk28
        t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^ td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk29
        t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^ td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk30
        t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^ td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk31

        s0 = td0[t0 >> 24] ^ td1[(t3 >> 16) & 0xFF] ^ td2[(t2 >> 8) & 0xFF] ^ td3[t1 & 0xFF] ^ rk32
        s1 = td0[t1 >> 24] ^ td1[(t0 >> 16) & 0xFF] ^ td2[(t3 >> 8) & 0xFF] ^ td3[t2 & 0xFF] ^ rk33
        s2 = td0[t2 >> 24] ^ td1[(t1 >> 16) & 0xFF] ^ td2[(t0 >> 8) & 0xFF] ^ td3[t3 & 0xFF] ^ rk34
        s3 = td0[t3 >> 24] ^ td1[(t2 >> 16) & 0xFF] ^ td2[(t1 >> 8) & 0xFF] ^ td3[t0 & 0xFF] ^ rk35

        t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^ td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk36
        t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^ td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk37
        t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^ td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk38
        t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^ td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk39

        o0 = (
            (isb[t0 >> 24] << 24)
            | (isb[(t3 >> 16) & 0xFF] << 16)
            | (isb[(t2 >> 8) & 0xFF] << 8)
            | isb[t1 & 0xFF]
        ) ^ rk40 ^ p0
        o1 = (
            (isb[t1 >> 24] << 24)
            | (isb[(t0 >> 16) & 0xFF] << 16)
            | (isb[(t3 >> 8) & 0xFF] << 8)
            | isb[t2 & 0xFF]
        ) ^ rk41 ^ p1
        o2 = (
            (isb[t2 >> 24] << 24)
            | (isb[(t1 >> 16) & 0xFF] << 16)
            | (isb[(t0 >> 8) & 0xFF] << 8)
            | isb[t3 & 0xFF]
        ) ^ rk42 ^ p2
        o3 = (
            (isb[t3 >> 24] << 24)
            | (isb[(t2 >> 16) & 0xFF] << 16)
            | (isb[(t1 >> 8) & 0xFF] << 8)
            | isb[t0 & 0xFF]
        ) ^ rk43 ^ p3

        pack_into(out, offset, o0, o1, o2, o3)
        p0, p1, p2, p3 = c0, c1, c2, c3
        offset += 16

    return bytes(out)


def aes128_cbc_encrypt(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    n = len(plaintext)
    if n == 0 or (n & 15) != 0:
        raise ValueError("AES-128-CBC plaintext length must be a non-zero multiple of 16 bytes")
    rk = _expand_key_enc(key)
    te0, te1, te2, te3 = _TE0, _TE1, _TE2, _TE3
    sbox = _SBOX

    p0, p1, p2, p3 = struct.unpack(">4I", iv)
    out = bytearray(n)
    pack_into = struct.Struct(">4I").pack_into
    iter_blocks = struct.Struct(">4I").iter_unpack

    offset = 0
    for b0, b1, b2, b3 in iter_blocks(plaintext):
        s0 = b0 ^ p0 ^ rk[0]
        s1 = b1 ^ p1 ^ rk[1]
        s2 = b2 ^ p2 ^ rk[2]
        s3 = b3 ^ p3 ^ rk[3]
        for r in range(1, 10):
            base = r * 4
            t0 = te0[s0 >> 24] ^ te1[(s1 >> 16) & 0xFF] ^ te2[(s2 >> 8) & 0xFF] ^ te3[s3 & 0xFF] ^ rk[base]
            t1 = te0[s1 >> 24] ^ te1[(s2 >> 16) & 0xFF] ^ te2[(s3 >> 8) & 0xFF] ^ te3[s0 & 0xFF] ^ rk[base + 1]
            t2 = te0[s2 >> 24] ^ te1[(s3 >> 16) & 0xFF] ^ te2[(s0 >> 8) & 0xFF] ^ te3[s1 & 0xFF] ^ rk[base + 2]
            t3 = te0[s3 >> 24] ^ te1[(s0 >> 16) & 0xFF] ^ te2[(s1 >> 8) & 0xFF] ^ te3[s2 & 0xFF] ^ rk[base + 3]
            s0, s1, s2, s3 = t0, t1, t2, t3
        p0 = (
            (sbox[s0 >> 24] << 24)
            | (sbox[(s1 >> 16) & 0xFF] << 16)
            | (sbox[(s2 >> 8) & 0xFF] << 8)
            | sbox[s3 & 0xFF]
        ) ^ rk[40]
        p1 = (
            (sbox[s1 >> 24] << 24)
            | (sbox[(s2 >> 16) & 0xFF] << 16)
            | (sbox[(s3 >> 8) & 0xFF] << 8)
            | sbox[s0 & 0xFF]
        ) ^ rk[41]
        p2 = (
            (sbox[s2 >> 24] << 24)
            | (sbox[(s3 >> 16) & 0xFF] << 16)
            | (sbox[(s0 >> 8) & 0xFF] << 8)
            | sbox[s1 & 0xFF]
        ) ^ rk[42]
        p3 = (
            (sbox[s3 >> 24] << 24)
            | (sbox[(s0 >> 16) & 0xFF] << 16)
            | (sbox[(s1 >> 8) & 0xFF] << 8)
            | sbox[s2 & 0xFF]
        ) ^ rk[43]
        pack_into(out, offset, p0, p1, p2, p3)
        offset += 16
    return bytes(out)


# ---------------------------------------------------------------------------
# Pin2DMD PAC v1 / v2 container decoder
# ---------------------------------------------------------------------------


def _bit_reverse_u32_words(data: bytes) -> bytes:
    n = len(data)
    if (n & 3) != 0:
        raise PacDecryptError(f"PAC v2 chunk length must be a multiple of 4 bytes (got {n})")
    rev = _REV_BYTE
    out = bytearray(n)
    for i in range(0, n, 4):
        out[i] = rev[data[i + 3]]
        out[i + 1] = rev[data[i + 2]]
        out[i + 2] = rev[data[i + 1]]
        out[i + 3] = rev[data[i]]
    return bytes(out)


def _gunzip_chunk(decrypted: bytes) -> bytes:
    try:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decomp.decompress(decrypted) + decomp.flush()
    except zlib.error as exc:
        raise PacDecryptError(
            "Decrypted PAC chunk is not valid gzip (incorrect PAC key or corrupted file)"
        ) from exc
    if not raw:
        raise PacDecryptError("Decrypted PAC chunk decompressed to empty payload")
    return raw


def decrypt_pac_bytes(data: bytes, key_hex: str) -> dict[str, object]:
    key_bytes = bytes.fromhex(validate_key(key_hex))
    if len(data) < 5 or data[:4] != b"PAC ":
        raise PacDecryptError("Not a valid PAC file (missing 'PAC ' header)")
    version = data[4]
    if version not in (1, 2):
        raise PacDecryptError(f"Unsupported PAC version v{version} (only v1 and v2 are supported)")

    pos = 5
    end = len(data)
    pal_bytes: bytes | None = None
    anim_bytes: bytes | None = None
    warnings: list[str] = []

    while pos < end:
        if pos + 6 > end:
            raise PacDecryptError("Truncated PAC chunk header")
        chunk_type, chunk_len = struct.unpack_from(">HI", data, pos)
        pos += 6
        if pos + chunk_len > end:
            raise PacDecryptError("Truncated PAC chunk payload")
        raw_chunk = data[pos : pos + chunk_len]
        pos += chunk_len

        if chunk_type not in (1, 2):
            warnings.append(f"skipped unknown PAC chunk type {chunk_type}")
            continue

        enc = _bit_reverse_u32_words(raw_chunk) if version == 2 else raw_chunk
        dec = aes128_cbc_decrypt(enc, key_bytes, key_bytes)
        payload = _gunzip_chunk(dec)

        if chunk_type == 1:
            if pal_bytes is not None:
                warnings.append("multiple PAL chunks in PAC; kept the last one")
            pal_bytes = payload
        else:
            if anim_bytes is not None:
                warnings.append("multiple animation chunks in PAC; kept the last one")
            anim_bytes = payload

    if pal_bytes is None and anim_bytes is None:
        raise PacDecryptError("PAC file contained no PAL or animation chunks")

    anim_ext = ".vni"
    if anim_bytes is not None:
        if anim_bytes.startswith(b"VPIN"):
            anim_ext = ".vni"
        elif anim_bytes.startswith(b"FSQ ") or (
            pal_bytes is not None and len(pal_bytes) > 0 and pal_bytes[0] == 1
        ):
            anim_ext = ".fsq"
            warnings.append(
                "PAC contains an FSQ animation (PAL v1 format); VPX 10.9's VNI plugin expects .pal + .vni"
            )

    return {
        "version": version,
        "pal_bytes": pal_bytes,
        "anim_bytes": anim_bytes,
        "anim_ext": anim_ext,
        "warnings": warnings,
    }


def build_synthetic_pac_bytes(
    pal_bytes: bytes | None,
    anim_bytes: bytes | None,
    key_hex: str,
    *,
    version: int = 1,
) -> bytes:
    key_bytes = bytes.fromhex(validate_key(key_hex))
    if version not in (1, 2):
        raise ValueError("version must be 1 or 2")
    out = bytearray(b"PAC " + bytes([version]))
    for ctype, payload in ((1, pal_bytes), (2, anim_bytes)):
        if payload is None:
            continue
        comp = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
        gz = comp.compress(payload) + comp.flush()
        pad_len = 16 - (len(gz) % 16)
        padded = gz + bytes([pad_len]) * pad_len
        enc = aes128_cbc_encrypt(padded, key_bytes, key_bytes)
        if version == 2:
            enc = _bit_reverse_u32_words(enc)
        out.extend(struct.pack(">HI", ctype, len(enc)))
        out.extend(enc)
    return bytes(out)


def _atomic_write(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(dest.name.encode("utf-8", errors="replace")).hexdigest()[:8]
    tmp = dest.with_name(f"._pac_{digest}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _run_selftest() -> int:
    # 1. NIST FIPS-197 Appendix B AES-128 block test vector
    k = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    ct = aes128_cbc_encrypt(pt, k, bytes(16))
    assert ct.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a", ct.hex()
    assert aes128_cbc_decrypt(ct, k, bytes(16)) == pt

    # 2. NIST SP 800-38A F.2.1 CBC-AES128 multi-block test vector
    k2 = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv2 = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt2 = bytes.fromhex(
        "6bc1bee22e409f96e93d7e117393172a"
        "ae2d8a571e03ac9c9eb76fac45af8e51"
        "30c81c46a35ce411e5fbc1191a0a52ef"
        "f69f2445df4f9b17ad2b417be66c3710"
    )
    ct2 = bytes.fromhex(
        "7649abac8119b246cee98e9b12e9197d"
        "5086cb9b507219ee95db113a917678b2"
        "73bed6b8e3c1743b7116e69e22229516"
        "3ff1caa1681fac09120eca307586e1a7"
    )
    assert aes128_cbc_encrypt(pt2, k2, iv2) == ct2
    assert aes128_cbc_decrypt(ct2, k2, iv2) == pt2

    # 3. Synthetic PAC v1 & v2 round-trip + wrong-key failure
    dummy_key = "00112233445566778899aabbccddeeff"
    for ver in (1, 2):
        pac_blob = build_synthetic_pac_bytes(
            b"\x02PAL_TEST" * 16, b"VPIN_TEST_ANIM" * 32, dummy_key, version=ver
        )
        res = decrypt_pac_bytes(pac_blob, dummy_key)
        assert res["version"] == ver
        assert res["pal_bytes"] == b"\x02PAL_TEST" * 16
        assert res["anim_bytes"] == b"VPIN_TEST_ANIM" * 32
        assert res["anim_ext"] == ".vni"
        try:
            decrypt_pac_bytes(pac_blob, "ff" * 16)
            raise AssertionError("Expected PacDecryptError for wrong key")
        except PacDecryptError:
            pass
    print("pac_convert selftest passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Decrypt a Pin2DMD .pac file into .pal and .vni/.fsq files (GPL-3.0-or-later)."
    )
    parser.add_argument("input_pac", nargs="?", help="Input .pac file path")
    parser.add_argument("--out-dir", help="Output directory (default: same folder as input)")
    parser.add_argument("--name", help="Output base filename without extension (default: input stem)")
    parser.add_argument("--key", help="32-hex-char PAC key (prefer VNI_KEY env var)")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing output files")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary on stdout")
    parser.add_argument("--selftest", action="store_true", help="Run built-in AES/PAC self-test and exit")
    parser.add_argument(
        "--encode-synthetic-test",
        metavar="OUT_PAC",
        help="Write a synthetic PAC file for testing (uses VNI_KEY/--key and --version)",
    )
    parser.add_argument("--version", type=int, default=1, choices=(1, 2), help="Synthetic PAC version")
    args = parser.parse_args(argv)

    if args.selftest:
        return _run_selftest()

    key_hex = args.key or os.environ.get("VNI_KEY", "")
    if args.encode_synthetic_test:
        try:
            out_path = Path(args.encode_synthetic_test)
            blob = build_synthetic_pac_bytes(
                b"\x02SYNTH_PAL" * 8,
                b"VPIN_SYNTH_ANIM" * 16,
                key_hex,
                version=args.version,
            )
            _atomic_write(out_path, blob)
            return 0
        except (PacDecryptError, ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if not args.input_pac:
        parser.error("input_pac is required unless --selftest is used")

    src = Path(args.input_pac)
    if not src.is_file():
        print(f"PAC file not found: {src}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir) if args.out_dir else src.parent
    base_name = (args.name or src.stem).strip() or src.stem

    try:
        res = decrypt_pac_bytes(src.read_bytes(), key_hex)
        pal_path: Path | None = None
        anim_path: Path | None = None
        pal_bytes = res["pal_bytes"]
        anim_bytes = res["anim_bytes"]
        anim_ext = str(res["anim_ext"])

        if isinstance(pal_bytes, bytes):
            pal_path = out_dir / f"{base_name}.pal"
            if args.overwrite or not pal_path.exists():
                _atomic_write(pal_path, pal_bytes)
        if isinstance(anim_bytes, bytes):
            anim_path = out_dir / f"{base_name}{anim_ext}"
            if args.overwrite or not anim_path.exists():
                _atomic_write(anim_path, anim_bytes)

        summary = {
            "ok": True,
            "version": int(res["version"]),
            "pal": str(pal_path) if pal_path else "",
            "pal_size": len(pal_bytes) if isinstance(pal_bytes, bytes) else 0,
            "anim": str(anim_path) if anim_path else "",
            "anim_size": len(anim_bytes) if isinstance(anim_bytes, bytes) else 0,
            "anim_ext": anim_ext,
            "warnings": list(res["warnings"]),
        }
        if args.json:
            print(json.dumps(summary))
        else:
            print(f"Converted PAC v{summary['version']} -> {pal_path or '(no pal)'}, {anim_path or '(no anim)'}")
        return 0
    except (PacDecryptError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
