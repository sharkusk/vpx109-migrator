"""VBScript lexer, expression evaluator, and VPX table script metadata extraction."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterator

from .cfb import CompoundFileReader, is_cfb_file, olefile
from .models import (
    ASSIGN_RE,
    AUDIO_QUOTE_RE,
    CASE_RE,
    CGAME_ASSIGN_RE,
    CGAME_COMPARE_RE,
    CONTROL_RE,
    CORE_VBS,
    ELSE_RE,
    END_IF_RE,
    END_SELECT_RE,
    FLEXDMD_RE,
    GAMENAME_ASSIGN_RE,
    GETTEXT_RE,
    IF_EQ_RE,
    LOADVPM_CALL_RE,
    MUSIC_DIR_VAR_RE,
    PATH_IDENTS,
    PLAYMUSIC_CALL_RE,
    PLAYMUSIC_LITERAL_RE,
    PROJECT_RE,
    PUP_AUDIO_CALL_RE,
    PUP_B2SINIT_RE,
    PUP_INIT_RE,
    PUP_PLACEHOLDERS,
    PUP_RE,
    QUOTE_RE,
    ROM_TOKEN_RE,
    SAVEVALUE_CALL_RE,
    SAVEVALUE_RE,
    SCRIPT_START,
    SELECT_CASE_RE,
    ScriptInfo,
    ULTRADMD_RE,
    VPINSPA_RE,
    VPMU_RE,
    VPM_HW_VBS,
    read_text,
    safe_parts,
)

def comment_body(line: str) -> str:
    """Return the text after a VBScript comment marker, outside strings."""

    has_quote_mark = "'" in line
    has_rem = ("rem " in line or "REM " in line or "Rem " in line or "rem " in line.lower())
    if not has_quote_mark and not has_rem:
        return ""
    if not has_rem and '"' not in line:
        return line.split("'", 1)[1]
    in_string = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                index += 2
                continue
            in_string = not in_string
            index += 1
            continue
        if not in_string and char == "'":
            return line[index + 1 :]
        if not in_string and line[index : index + 4].lower() == "rem " and (
            index == 0 or line[index - 1].isspace()
        ):
            return line[index + 4 :]
        index += 1
    return ""


def strip_vbs_comment(line: str) -> str:
    """Drop a VBScript comment, keeping apostrophes that sit inside strings."""

    has_quote_mark = "'" in line
    has_rem = ("rem " in line or "REM " in line or "Rem " in line or "rem " in line.lower())
    if not has_quote_mark and not has_rem:
        return line
    if not has_rem and '"' not in line:
        return line.split("'", 1)[0]
    in_string = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                index += 2
                continue
            in_string = not in_string
            index += 1
            continue
        if not in_string and char == "'":
            return line[:index]
        if not in_string and line[index : index + 4].lower() == "rem " and (
            index == 0 or line[index - 1].isspace()
        ):
            return line[:index]
        index += 1
    return line


def logical_lines(text: str) -> list[str]:
    """Join VBScript line continuations (a trailing `` _`` on uncommented code)."""

    lines: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if buffer:
                lines.append(buffer)
                buffer = ""
            continue
        if " _" not in stripped:
            if buffer:
                lines.append(buffer + stripped)
                buffer = ""
            else:
                lines.append(stripped)
            continue
        code = strip_vbs_comment(stripped).rstrip()
        if code.endswith(" _"):
            buffer += code[:-2].rstrip() + " "
            continue
        buffer += stripped
        if buffer:
            lines.append(buffer)
        buffer = ""
    if buffer:
        lines.append(buffer)
    return lines


def split_top_level(line: str, delimiter: str) -> list[str]:
    """Split a VBScript expression on ``delimiter`` outside quotes and parentheses."""

    if delimiter not in line:
        stripped = line.strip()
        return [stripped] if stripped else []
    parts: list[str] = []
    buffer: list[str] = []
    in_string = False
    depth = 0
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                buffer.append('""')
                index += 2
                continue
            in_string = not in_string
            buffer.append(char)
        elif not in_string and char == "(":
            depth += 1
            buffer.append(char)
        elif not in_string and char == ")" and depth > 0:
            depth -= 1
            buffer.append(char)
        elif char == delimiter and not in_string and depth == 0:
            parts.append("".join(buffer).strip())
            buffer = []
        else:
            buffer.append(char)
        index += 1
    if buffer:
        parts.append("".join(buffer).strip())
    return [part for part in parts if part]


def split_colon(line: str) -> list[str]:
    """Split a VBScript line on ``:`` statement separators, not on string contents."""

    return split_top_level(line, ":")


def _mostly_text(line: str) -> bool:
    if not line:
        return False
    if line.isascii() and (line.isprintable() or line.replace("\t", "").isprintable()):
        return True
    readable = sum(32 <= ord(char) < 127 or char == "\t" for char in line)
    return readable >= len(line) * 0.75


def code_statements(text: str) -> Iterator[str]:
    """Yield uncommented statements from the script portion of a table.

    Only gates on ``SCRIPT_START`` when binary preamble lines were stripped
    (raw GameData fallback); clean scripts from the BIFF ``CODE`` chunk,
    ``vpxtool``, or ``.vbs`` files start from line 1 so top-of-file
    declarations like ``RomSet = 0`` are never skipped.
    """

    raw_lines = logical_lines(text)
    lines = [line for line in raw_lines if _mostly_text(line)]
    had_binary_preamble = len(lines) < len(raw_lines)
    has_marker = False
    if had_binary_preamble:
        for line in lines:
            code = strip_vbs_comment(line).strip()
            if code and SCRIPT_START.search(code):
                has_marker = True
                break
    started = not has_marker
    for line in lines:
        code = strip_vbs_comment(line).strip()
        if not started:
            if code and SCRIPT_START.search(code):
                started = True
            else:
                continue
        if not code:
            continue
        for statement in split_colon(code):
            if statement:
                yield statement


def eval_vbs_expr(expr: str, env: dict[str, str], allow_unknown_paths: bool) -> str | None:
    """Evaluate a ``&`` concatenation of string literals and known constants.

    Identifiers such as ``curDir`` are directory prefixes the migration does
    not need. They are dropped only on the last pass, so a later constant can
    still fill in. Returns None when an unknown piece is not one of those.
    """

    pieces = split_top_level(expr.strip(), "&")
    output: list[str] = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if len(piece) >= 2 and piece[0] == '"' and piece[-1] == '"':
            output.append(piece[1:-1].replace('""', '"'))
            continue
        if piece.endswith(",") and len(piece) >= 3 and piece[0] == '"' and piece[-2] == '"':
            output.append(piece[1:-2].replace('""', '"'))
            continue
        clean = piece.rstrip(",")
        if re.fullmatch(r"[A-Za-z_][\w]*", clean):
            known = env.get(clean.casefold())
            if known is not None:
                output.append(known)
                continue
            if allow_unknown_paths and clean.casefold() in PATH_IDENTS:
                continue
            return None
        return None
    if not output:
        return None
    return "".join(output)


def _eval_int_literal(expr: str) -> int | None:
    text = expr.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return None


def _extract_leading_prefix(expr: str, env: dict[str, str]) -> str | None:
    """Return the static prefix of a concatenated expression like ``"gotham" & n & ".mp3"``."""

    pieces = split_top_level(expr.strip(), "&")
    prefix: list[str] = []
    for piece in pieces:
        val = eval_vbs_expr(piece, env, True)
        if val is None:
            break
        prefix.append(val)
    joined = "".join(prefix).strip()
    return joined or None


def _normalize_music_folder(value: str) -> str | None:
    """Extract a relative music subfolder from a path or MusicDirectory value."""

    cleaned = value.replace("\\", "/").strip().strip("/")
    if not cleaned:
        return None
    lower = cleaned.casefold()
    marker = "/music/"
    if marker in lower:
        idx = lower.rfind(marker)
        cleaned = cleaned[idx + len(marker) :]
    elif lower.startswith("music/"):
        cleaned = cleaned[len("music/") :]
    elif ":" in cleaned:
        # Unrecognized absolute path without /music/
        return None
    parts = safe_parts(cleaned)
    if not parts:
        return None
    return "/".join(parts)


def _split_const_decl(statement: str) -> list[str]:
    """Expand comma-separated ``Const a=1, b=2`` declarations into individual assignments."""

    match = re.match(r"(?i)^(?:(?:Public|Private)\s+)?(?:Const|Dim)\s+(.+)$", statement)
    if not match or "," not in match.group(1):
        return [statement]
    pieces = split_top_level(match.group(1), ",")
    if len(pieces) <= 1:
        return [statement]
    return pieces


def _extract_rom_value(expr: str, env: dict[str, str]) -> str | None:
    """Evaluate a ROM assignment RHS to a clean ROM token."""

    val = eval_vbs_expr(expr, env, False)
    if val is None:
        m = re.match(r'^\s*"([^"]+)"', expr.strip())
        if m:
            val = m.group(1)
    if val is None:
        return None
    val = val.strip().strip(".,;:")
    if val.casefold().endswith(".zip"):
        val = val[:-4].strip().strip(".,;:")
    return val if ROM_TOKEN_RE.fullmatch(val) else None


def parse_script(text: str) -> ScriptInfo:
    info = ScriptInfo()
    statements = list(code_statements(text))
    env: dict[str, str] = {}
    num_env: dict[str, int] = {}
    pending: list[tuple[str, str]] = []

    def consider(expr: str, allow_unknown: bool) -> str | None:
        return eval_vbs_expr(expr, env, allow_unknown)

    # Pass 1: collect string & integer constants/variables (expanding comma-separated Const/Dim).
    for statement in statements:
        for piece in _split_const_decl(statement):
            if CONTROL_RE.match(piece) and not ASSIGN_RE.match(piece):
                continue
            match = ASSIGN_RE.match(piece)
            if not match:
                continue
            name, expr = match.group(1), match.group(2).strip()
            num = _eval_int_literal(expr)
            if num is not None:
                num_env.setdefault(name.casefold(), num)
                continue
            value = consider(expr, False)
            if value is None:
                pending.append((name, expr))
            else:
                if MUSIC_DIR_VAR_RE.match(name) and value.strip():
                    folder = _normalize_music_folder(value)
                    if folder and folder not in info.music_folders:
                        info.music_folders.append(folder)
                env[name.casefold()] = value

    for _ in range(6):
        still_pending: list[tuple[str, str]] = []
        progressed = False
        for name, expr in pending:
            value = consider(expr, False)
            if value is None:
                still_pending.append((name, expr))
            else:
                env[name.casefold()] = value
                progressed = True
        pending = still_pending
        if not progressed:
            break
    for name, expr in pending:
        value = consider(expr, True)
        if value is not None:
            env[name.casefold()] = value

    # Capture MusicDirectory / MusicSubDirectory variables resolved in later passes.
    for key, val in env.items():
        if MUSIC_DIR_VAR_RE.match(key):
            folder = _normalize_music_folder(val)
            if folder and folder not in info.music_folders:
                info.music_folders.append(folder)

    # Pass 2: walk statements with lightweight If/Select Case tracking for RomSet selection.
    select_stack: list[tuple[str, bool, bool]] = []  # (var_key, any_matched, current_active)
    if_stack: list[tuple[str | None, bool, bool]] = []  # (var_key, any_matched, current_active)

    def current_branch_state() -> str:
        """Return 'unconditional', 'active', 'inactive', or 'unknown'."""

        if not select_stack and not if_stack:
            return "unconditional"
        active = True
        unknown = False
        for var_key, _matched, branch_active in select_stack:
            if var_key not in num_env and var_key not in env:
                unknown = True
            elif not branch_active:
                active = False
        for var_key, _matched, branch_active in if_stack:
            if var_key is None or (var_key not in num_env and var_key not in env):
                unknown = True
            elif not branch_active:
                active = False
        if not active:
            return "inactive"
        return "unknown" if unknown else "active"

    def record_cgame(rom_name: str, state: str) -> None:
        if state in ("unconditional", "active"):
            info.roms.append(rom_name)
        elif state == "unknown":
            info.conditional_roms.append(rom_name)
        else:
            info.alternate_roms.append(rom_name)

    def _matches_var(var_key: str, raw_val: str) -> bool | None:
        if var_key in num_env:
            num = _eval_int_literal(raw_val)
            return None if num is None else (num_env[var_key] == num)
        if var_key in env:
            val = consider(raw_val, False)
            return None if val is None else (env[var_key].casefold() == val.casefold())
        return None

    for statement in statements:
        if VPINSPA_RE.search(statement):
            info.uses_vpinspa = True
        if VPMU_RE.search(statement):
            info.uses_vpmu = True
        if LOADVPM_CALL_RE.match(statement):
            info.uses_vpinmame = True

        # Track Select Case / Case / End Select
        sel = SELECT_CASE_RE.match(statement)
        if sel:
            select_stack.append((sel.group(1).casefold(), False, False))
            continue
        if END_SELECT_RE.match(statement):
            if select_stack:
                select_stack.pop()
            continue
        case_m = CASE_RE.match(statement)
        if case_m and select_stack:
            var_key, any_matched, _ = select_stack[-1]
            expr_part = case_m.group(1).strip()
            if expr_part.casefold() == "else":
                branch_active = not any_matched
            else:
                branch_active = False
                for opt in split_top_level(expr_part, ","):
                    res = _matches_var(var_key, opt)
                    if res is True:
                        branch_active = True
                        break
            select_stack[-1] = (var_key, any_matched or branch_active, branch_active)
            continue

        # Track If / ElseIf / Else / End If
        if END_IF_RE.match(statement):
            if if_stack:
                if_stack.pop()
            continue
        if_eq = IF_EQ_RE.match(statement)
        if if_eq:
            var_key = if_eq.group(1).casefold()
            raw_val = if_eq.group(2)
            inline_body = (if_eq.group(3) or "").strip()
            is_elseif = statement.casefold().startswith("elseif")
            res = _matches_var(var_key, raw_val)
            if var_key == "cgamename":
                # Comparison like `If cGameName = "SS_01" then` — record as alternate ROM!
                cmp_rom = _extract_rom_value(raw_val, env)
                if cmp_rom:
                    info.alternate_roms.append(cmp_rom)
            if inline_body:
                # Single-line If ... Then <body> [End If]
                body_clean = re.sub(r"(?i)\s+End\s+If\s*$", "", inline_body).strip()
                cgame_in = CGAME_ASSIGN_RE.search(body_clean)
                if cgame_in:
                    rom_val = _extract_rom_value(cgame_in.group(1), env)
                    if rom_val:
                        branch_state = (
                            "active" if res is True else ("inactive" if res is False else "unknown")
                        )
                        record_cgame(rom_val, branch_state)
            else:
                if is_elseif and if_stack:
                    prev_var, prev_matched, _ = if_stack[-1]
                    branch_active = (not prev_matched) and (res is True)
                    if_stack[-1] = (prev_var or var_key, prev_matched or branch_active, branch_active)
                else:
                    if_stack.append((var_key, res is True, res is True))
            continue

        else_m = ELSE_RE.match(statement)
        if else_m and if_stack:
            var_key, prev_matched, _ = if_stack[-1]
            branch_active = not prev_matched
            if_stack[-1] = (var_key, True, branch_active)
            inline_body = (else_m.group(1) or "").strip()
            if inline_body:
                cgame_in = CGAME_ASSIGN_RE.search(inline_body)
                if cgame_in:
                    rom_val = _extract_rom_value(cgame_in.group(1), env)
                    if rom_val:
                        record_cgame(rom_val, "active" if branch_active else "inactive")
            continue

        # Check `If cGameName = "..."` in complex conditions (e.g., `If x And cGameName = "foo" Then`)
        for cmp_match in CGAME_COMPARE_RE.finditer(statement):
            cmp_rom = cmp_match.group(1).strip()
            if ROM_TOKEN_RE.fullmatch(cmp_rom):
                info.alternate_roms.append(cmp_rom)

        if SAVEVALUE_RE.search(statement):
            info.uses_vpreg = True
            for sv_match in SAVEVALUE_CALL_RE.finditer(statement):
                arg0 = sv_match.group(1).strip()
                val = consider(arg0, False)
                if val:
                    info.vpreg_keys.append(val.strip())

        # Expand comma-separated Const declarations so `Const cGameName="poto",UseSolenoids=2` works.
        for sub_stmt in _split_const_decl(statement):
            if not re.match(r"(?i)^(?:If|ElseIf)\b", sub_stmt):
                rom_m = CGAME_ASSIGN_RE.search(sub_stmt)
                if rom_m:
                    rom_val = _extract_rom_value(rom_m.group(1), env)
                    if rom_val:
                        record_cgame(rom_val, current_branch_state())

        game_m = GAMENAME_ASSIGN_RE.search(statement)
        if game_m:
            gval = _extract_rom_value(game_m.group(1), env)
            if gval:
                info.game_name_literals.append(gval)

        pup_m = PUP_RE.search(statement)
        if pup_m and not re.match(r"(?i)^(?:If|ElseIf)\b", statement):
            pval = consider(pup_m.group(1), False)
            if pval and pval.strip() and pval.strip().casefold() not in PUP_PLACEHOLDERS:
                info.pup_packs.append(pval.strip())

        for init_re in (PUP_B2SINIT_RE, PUP_INIT_RE):
            init_m = init_re.search(statement)
            if init_m:
                pval = consider(init_m.group(1).strip(), False)
                if pval and pval.strip() and pval.strip().casefold() not in PUP_PLACEHOLDERS:
                    info.pup_packs.append(pval.strip())

        pm_m = PLAYMUSIC_CALL_RE.search(statement)
        if pm_m and not PLAYMUSIC_LITERAL_RE.search(statement):
            info.dynamic_music += 1
            pm_arg = split_top_level(pm_m.group(1), ",")[0].rstrip(")") if pm_m.group(1) else ""
            prefix = _extract_leading_prefix(pm_arg, env)
            if prefix:
                if "/" in prefix or "\\" in prefix:
                    parent_part = prefix.replace("\\", "/").rsplit("/", 1)[0]
                    folder = _normalize_music_folder(parent_part)
                    if folder and folder not in info.music_folders:
                        info.music_folders.append(folder)
                if prefix not in info.music_prefixes:
                    info.music_prefixes.append(prefix)

        if not PUP_AUDIO_CALL_RE.search(statement):
            info.music.extend(match.group(1) for match in AUDIO_QUOTE_RE.finditer(statement))

        for include in GETTEXT_RE.finditer(statement):
            filename = Path(include.group(1).replace("\\", "/")).name
            if filename and "." not in filename:
                filename += ".vbs"
            if filename:
                info.includes.append(filename)
                if filename.casefold() in VPM_HW_VBS:
                    info.uses_vpinmame = True
                if filename.casefold() in {"spike2.vbs", "cgc.vbs"}:
                    info.uses_vpmu = True

        if FLEXDMD_RE.search(statement) or ULTRADMD_RE.search(statement):
            info.uses_flex_or_ultradmd = True

        project = PROJECT_RE.search(statement)
        if project:
            raw_proj = project.group(1).strip()
            value = consider(raw_proj, True)
            if value is None:
                value = env.get(raw_proj.casefold())
            if value:
                cleaned_parts = [
                    p for p in value.replace("\\", "/").split("/") if p not in ("", ".", "..")
                ]
                if cleaned_parts:
                    info.project_folders.append(cleaned_parts[-1])

        info.quoted.extend(match.group(1) for match in QUOTE_RE.finditer(statement))

    info.alternate_roms.extend(commented_rom_names(text))
    return info


def merge_included_scripts(
    text: str,
    info: ScriptInfo,
    scripts_map: dict[str, Path],
    *,
    max_includes: int = 30,
) -> tuple[str, list[str], list[str]]:
    """Follow non-core ``ExecuteGlobal GetTextFile(...)`` includes and merge into ``info``.

    Shared by both Migrate (``planner.py``) and Manage 10.9 (``manage109.py``) so
    tables that declare ``cGameName`` or PuP/DMD helpers inside external ``.vbs``
    files resolve identically in both workflows.

    Returns ``(combined_script_text, included_filenames, missing_filenames)``.
    """

    included: list[str] = []
    missing: list[str] = []
    seen_includes: set[str] = set()
    queue = list(info.includes)
    combined = text
    while queue and len(seen_includes) < max_includes:
        filename = queue.pop(0)
        key = filename.casefold()
        if key in seen_includes:
            continue
        seen_includes.add(key)
        if key in CORE_VBS:
            continue
        path = scripts_map.get(key)
        if path is None:
            missing.append(filename)
            continue
        included.append(filename)
        try:
            extra_text = read_text(path)
        except OSError:
            continue
        extra = parse_script(extra_text)
        info.music.extend(extra.music)
        info.music_folders.extend(extra.music_folders)
        info.music_prefixes.extend(extra.music_prefixes)
        info.dynamic_music += extra.dynamic_music
        info.project_folders.extend(extra.project_folders)
        info.quoted.extend(extra.quoted)
        info.pup_packs.extend(extra.pup_packs)
        info.conditional_roms.extend(extra.conditional_roms)
        info.alternate_roms.extend(extra.alternate_roms)
        info.vpreg_keys.extend(extra.vpreg_keys)
        info.uses_vpreg = info.uses_vpreg or extra.uses_vpreg
        info.uses_vpinmame = info.uses_vpinmame or extra.uses_vpinmame
        info.uses_vpinspa = info.uses_vpinspa or extra.uses_vpinspa
        info.uses_vpmu = info.uses_vpmu or extra.uses_vpmu
        info.uses_flex_or_ultradmd = info.uses_flex_or_ultradmd or extra.uses_flex_or_ultradmd
        if not info.roms:
            info.roms.extend(extra.roms)
        if not info.game_name_literals:
            info.game_name_literals.extend(extra.game_name_literals)
        queue.extend(extra.includes)
        combined = combined + "\n" + extra_text
    return combined, included, missing


def select_script_rom(
    info: ScriptInfo, *, preferred_rom: str | None = None
) -> tuple[str | None, str, list[str], str | None]:
    """Select the primary ROM from parsed ``ScriptInfo`` using one shared precedence rule.

    Precedence:
      1. Active ``cGameName`` assignments (``preferred_rom`` if among multiple, else last assignment).
      2. Conditional ``cGameName`` assignments (``preferred_rom`` if among multiple, else first).
      3. Direct ``.GameName = "..."`` literals (last assignment).

    Returns ``(rom, source_label, extra_alternate_roms, warning_or_none)``.
    """

    active_candidates = list(dict.fromkeys(info.roms))
    conditional_candidates = list(dict.fromkeys(info.conditional_roms))
    if active_candidates:
        distinct_ci = {name.casefold(): name for name in active_candidates}
        if len(distinct_ci) > 1 and preferred_rom and preferred_rom.casefold() in distinct_ci:
            rom = distinct_ci[preferred_rom.casefold()]
        else:
            rom = active_candidates[-1]
        warning = (
            "multiple cGameName values ({}); active {} (all potential ROMs copied)".format(
                ", ".join(active_candidates), rom
            )
            if len(distinct_ci) > 1
            else None
        )
        extras = [c for c in active_candidates + conditional_candidates if c.casefold() != rom.casefold()]
        return rom, "script", extras, warning

    if conditional_candidates:
        distinct_ci = {name.casefold(): name for name in conditional_candidates}
        if preferred_rom and preferred_rom.casefold() in distinct_ci:
            rom = distinct_ci[preferred_rom.casefold()]
        else:
            rom = conditional_candidates[0]
        warning = (
            "conditional cGameName values ({}); active {} (all potential ROMs copied)".format(
                ", ".join(conditional_candidates), rom
            )
            if len(distinct_ci) > 1
            else None
        )
        extras = [c for c in conditional_candidates if c.casefold() != rom.casefold()]
        return rom, "script (conditional)", extras, warning

    if info.game_name_literals:
        literals = list(dict.fromkeys(info.game_name_literals))
        rom = literals[-1]
        extras = [c for c in literals[:-1] if c.casefold() != rom.casefold()]
        return rom, "script .GameName", extras, None

    return None, "", [], None


_FLEX_OR_ULTRA_ON_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?"
    r"(?:turnonultradmd|UseUltraDMD|EnableUltraDMD|UseFlexDMD|EnableFlexDMD)\s*=\s*(?:1|True)\b"
)
_FLEX_OR_ULTRA_OFF_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?"
    r"(?:turnonultradmd|UseUltraDMD|EnableUltraDMD|UseFlexDMD|EnableFlexDMD)\s*=\s*(?:0|False)\b"
)


def table_has_dmd(
    info: ScriptInfo,
    script_text: str = "",
    *,
    rom: str | None = None,
    dmd_disabled: bool = False,
    is_native_pupdmd: bool = False,
) -> bool:
    """Return True when a table drives a live DMD (PinMAME/VPinSPA, FlexDMD/UltraDMD, or native PuPDMD).

    Used by both Migrate (``planner.py``) and Manage 10.9 (``manage109.py``) to distinguish
    DMD tables from EM / non-DMD original tables when classifying ScoreView defaults and layouts.
    """

    if dmd_disabled:
        return False
    if info.uses_vpinmame or info.uses_vpinspa or info.uses_vpmu or is_native_pupdmd or bool((rom or "").strip()):
        return True
    if info.uses_flex_or_ultradmd:
        if script_text:
            code = "\n".join(strip_vbs_comment(line) for line in script_text.splitlines())
            if _FLEX_OR_ULTRA_OFF_RE.search(code) and not _FLEX_OR_ULTRA_ON_RE.search(code):
                return False
        return True
    # If script extraction failed completely, default safely to True rather than assuming EM/No-DMD.
    if not (script_text or "").strip():
        return True
    return False


_COMMENT_CGAME_RE = re.compile(r'(?i)(?<![\w])(?<!if\s)cGameName\s*=\s*"([^"]+)"')

_COMMENT_GAMENAME_RE = re.compile(r'(?i)\.GameName\s*=\s*"([^"]+)"')

_COMMENT_ROM_SKIP = frozenset({"rom_name", "romname", "game_name", "gamename"})


def commented_rom_names(text: str) -> list[str]:
    """ROM assignments an author left commented out, so a player can switch.

    Only a quoted ``cGameName = "..."`` or ``.GameName = "..."`` inside a
    comment counts. A ROM name is the token PinMAME uses: letters, digits,
    underscore, dot, or hyphen.
    """

    if "gamename" not in text.lower():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if "gamename" not in low or ("'" not in line and "rem " not in low):
            continue
        if not _mostly_text(line):
            continue
        comment = comment_body(line)
        if not comment:
            continue
        for pattern in (_COMMENT_CGAME_RE, _COMMENT_GAMENAME_RE):
            for match in pattern.finditer(comment):
                name = match.group(1).strip()
                if not ROM_TOKEN_RE.fullmatch(name):
                    continue
                key = name.casefold()
                if key in seen or key in _COMMENT_ROM_SKIP:
                    continue
                seen.add(key)
                found.append(name)
    return found


def extract_biff_code(data: bytes) -> str | None:
    """Extract the exact VBScript payload from VPX's ``CODE`` BIFF chunk in GameData."""

    offset = 0
    while True:
        pos = data.find(b"CODE", offset)
        if pos == -1 or pos + 8 > len(data):
            return None
        length = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if 16 <= length <= len(data) - (pos + 8):
            chunk = data[pos + 8 : pos + 8 + length]
            for encoding in ("utf-8-sig", "cp1252", "latin-1"):
                try:
                    text = chunk.decode(encoding)
                except UnicodeDecodeError:
                    continue
                if SCRIPT_START.search(text) or "Sub " in text or "End Sub" in text:
                    return text
        offset = pos + 4


def script_from_gamedata(data: bytes) -> str | None:
    """Pull the table script out of a GameData stream.

    Tries the exact BIFF ``CODE`` chunk first; falls back to heuristic decoding
    with ``cp1252`` ahead of ``latin-1`` so Windows punctuation survives.
    """

    exact = extract_biff_code(data)
    if exact is not None:
        return exact
    best: tuple[int, str] | None = None
    for encoding in ("cp1252", "utf-16-le", "latin-1"):
        text = data.decode(encoding, errors="ignore")
        score = 0
        if SCRIPT_START.search(text):
            score += 5
        score += text.count("Sub ")
        score += text.count("End Sub")
        if score and (best is None or score > best[0]):
            best = (score, text)
    if best is None:
        raw = re.search(br'(?i)cGameName\s*=\s*"([^"]+)"', data)
        if raw:
            return raw.group(0).decode("cp1252", errors="ignore")
        return None
    return best[1]


def extract_script_ole(vpx: Path) -> str | None:
    if not is_cfb_file(vpx):
        return None
    try:
        with CompoundFileReader(vpx) as compound:
            entries = compound.listdir()
            ordered = [entry for entry in entries if "/".join(entry).lower() == "gamestg/gamedata"]
            ordered.extend(
                entry
                for entry in entries
                if entry not in ordered and compound.get_size(entry) <= 2_000_000
            )
            for entry in ordered:
                text = script_from_gamedata(compound.read_stream(entry))
                if text and (SCRIPT_START.search(text) or "Sub " in text):
                    return text
            return None
    except Exception:
        if olefile is None or not olefile.isOleFile(str(vpx)):
            raise
    compound_ole = olefile.OleFileIO(str(vpx))
    try:
        entries = compound_ole.listdir()
        ordered = [entry for entry in entries if "/".join(entry).lower() == "gamestg/gamedata"]
        ordered.extend(
            entry
            for entry in entries
            if entry not in ordered and compound_ole.get_size(entry) <= 2_000_000
        )
        for entry in ordered:
            text = script_from_gamedata(compound_ole.openstream(entry).read())
            if text and (SCRIPT_START.search(text) or "Sub " in text):
                return text
    finally:
        compound_ole.close()
    return None


def extract_script_vpxtool(vpx: Path, tool: str) -> str | None:
    """Run ``vpxtool extractvbs`` without ever modifying the source Tables folder."""

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_vpx = Path(tmpdir) / vpx.name
        try:
            os.symlink(vpx.resolve(), tmp_vpx)
        except OSError:
            shutil.copy2(vpx, tmp_vpx)
        sidecar = tmp_vpx.with_suffix(".vbs")
        try:
            completed = subprocess.run(
                [tool, "extractvbs", str(tmp_vpx)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        file_text = read_text(sidecar) if sidecar.is_file() else ""
        stdout = completed.stdout or ""
        for candidate in (stdout, file_text):
            if candidate and ("cGameName" in candidate or "Sub " in candidate):
                return candidate
    return None


def extract_script(
    vpx: Path, vpxtool: str | None, prefer_vpxtool: bool = False
) -> tuple[str | None, str]:
    """Extract the VBScript from a ``.vpx`` file.

    Prefers the built-in read-only CFB reader unless ``--vpxtool`` was
    explicitly supplied, avoiding subprocess overhead and filesystem writes.
    """

    if prefer_vpxtool and vpxtool:
        text = extract_script_vpxtool(vpx, vpxtool)
        if text:
            return text, "vpxtool"
    try:
        text = extract_script_ole(vpx)
    except Exception as exc:  # a bad OLE file should not stop the cabinet scan
        if vpxtool:
            fallback = extract_script_vpxtool(vpx, vpxtool)
            if fallback:
                return fallback, "vpxtool"
        return None, f"cfb reader failed: {exc}"
    if text:
        return text, "cfb"
    if vpxtool:
        text = extract_script_vpxtool(vpx, vpxtool)
        if text:
            return text, "vpxtool"
    return None, "no script found in the vpx file"


def find_vpxtool(explicit: str | None) -> str | None:
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(explicit)
        return found
    return shutil.which("vpxtool") or shutil.which("vpxtool.exe")


_VERSION_VAR_NAME_RE = re.compile(
    r"^(?:c|t|g|my)?(?:table_?|mod_?|release_?|script_?)?ver(?:sion)?$",
    re.IGNORECASE,
)
_VERSION_VAR_SKIP_RE = re.compile(
    r"(?:vpm|pinmame|core|vbs|b2s|dmd|flex|ultra|pup|pinup|vpx|engine|dof|rom|controller)",
    re.IGNORECASE,
)
_VERSION_DECL_PREFIX_RE = re.compile(
    r"^\s*(?:(?:Public|Private)\s+)?(Const|Dim)\b",
    re.IGNORECASE,
)
_PROC_START_RE = re.compile(
    r"^\s*(?:(?:Public|Private)\s+)?(?:Sub|Function|Class|Property)\b",
    re.IGNORECASE,
)
_PROC_END_RE = re.compile(
    r"^\s*End\s+(?:Sub|Function|Class|Property)\b",
    re.IGNORECASE,
)
_ENGINE_VER_RE = re.compile(
    r"(?:Visual\s+Pinball(?:\s+X)?|VPX|VP10|VP|Core\.vbs|VPinMAME|PinMAME|VPM|B2S(?:\s+Server)?|FlexDMD|UltraDMD|PinUP(?:\s+Popper)?|DOF)\s*[:\-]?\s*v?\d+(?:\.\d+)*(?:\s*(?:RC\d+|beta|final))?",
    re.IGNORECASE,
)
_HEADER_KW_VER_RE = re.compile(
    r"\b(?:ver(?:sion)?|rev(?:ision)?|rel(?:ease)?)\s*[:.\-#]?\s*v?(\d+(?:\.\d+)*[a-z]?)\b",
    re.IGNORECASE,
)
_HEADER_V_VER_RE = re.compile(
    r"\bv(\d+(?:\.\d+)+[a-z]?)\b",
    re.IGNORECASE,
)
_HEADER_BARE_VER_RE = re.compile(
    r"^\s*(\d+\.\d+(?:\.\d+)?[a-z]?)\s*[-:]\s+\S+",
)
_DATE_LIKE_VER_RE = re.compile(
    r"^(?:\d{1,2}\.\d{1,2}\.(?:19|20)\d{2}|(?:19|20)\d{2}\.\d{1,2}\.\d{1,2}|\d{6,})$"
)


def _is_valid_table_version_value(raw_val: str) -> str | None:
    text = (raw_val or "").strip()
    if not text or len(text) > 32:
        return None
    if not any(ch.isdigit() for ch in text):
        return None
    if _DATE_LIKE_VER_RE.fullmatch(text.lstrip("vV")):
        return None
    if re.fullmatch(r"v?\d+(?:\.\d+)*[a-z]?", text, re.IGNORECASE):
        return text
    return None


def _clean_comment_snippet(raw_comment: str) -> str:
    text = re.sub(r"\s+", " ", (raw_comment or "").strip())
    text = text.strip("=*#~-| \t")
    if len(text) > 64:
        text = text[:61].rstrip() + "..."
    return text


def extract_script_version_hints(script_text: str) -> list[str]:
    """Extract up to 3 deduplicated table version hints from header comments and declarations."""

    if not script_text:
        return []

    raw_lines = script_text.splitlines()
    decl_hints: list[str] = []
    header_hints: list[str] = []
    seen_hints: set[str] = set()
    seen_header_bare_vers: set[str] = set()
    dim_vars: set[str] = set()

    def _add_hint(bucket: list[str], hint: str) -> None:
        key = hint.casefold()
        if key not in seen_hints:
            seen_hints.add(key)
            bucket.append(hint)

    # 1. Scan top-level Const/Dim declarations across the script (skipping Sub/Function bodies).
    in_proc = False
    for raw_line in raw_lines:
        stripped_code = strip_vbs_comment(raw_line).strip()
        if not stripped_code:
            continue
        if _PROC_START_RE.match(stripped_code):
            in_proc = True
            continue
        if _PROC_END_RE.match(stripped_code):
            in_proc = False
            continue
        if in_proc:
            continue

        for sub_stmt in split_colon(stripped_code):
            stmt = sub_stmt.strip()
            if not stmt:
                continue
            decl_m = _VERSION_DECL_PREFIX_RE.match(stmt)
            decl_kind = decl_m.group(1).capitalize() if decl_m else ""
            if decl_kind == "Dim":
                dim_body = re.sub(r"^\s*(?:(?:Public|Private)\s+)?Dim\s+", "", stmt, flags=re.IGNORECASE)
                for piece in split_top_level(dim_body, ","):
                    lhs = piece.split("=", 1)[0].strip()
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", lhs):
                        dim_vars.add(lhs.casefold())

            for piece in _split_const_decl(stmt):
                assign_m = ASSIGN_RE.match(piece.strip())
                if not assign_m:
                    continue
                var_name = assign_m.group(1).strip()
                expr = assign_m.group(2).strip()
                var_cf = var_name.casefold()
                if _VERSION_VAR_SKIP_RE.search(var_name):
                    continue
                if not _VERSION_VAR_NAME_RE.match(var_name):
                    continue

                raw_val: str | None = None
                str_m = re.fullmatch(r'"([^"]+)"', expr)
                if str_m:
                    raw_val = str_m.group(1)
                elif re.fullmatch(r"\d+\.\d+", expr):
                    raw_val = expr
                clean_ver = _is_valid_table_version_value(raw_val or "")
                if not clean_ver:
                    continue

                if decl_kind == "Const":
                    label = f"Const {var_name}"
                elif decl_kind == "Dim" or var_cf in dim_vars:
                    label = f"Dim {var_name}"
                else:
                    label = var_name
                _add_hint(decl_hints, f"{clean_ver} ({label})")
                if len(decl_hints) >= 3:
                    break
        if len(decl_hints) >= 3:
            break

    # 2. Scan header comments (first 160 lines) for explicit version/rev/release strings.
    for raw_line in raw_lines[:160]:
        cbody = comment_body(raw_line).strip()
        if not cbody:
            continue
        low = cbody.casefold()
        if "option explicit" in low or "loadvpm" in low or "http://" in low or "https://" in low:
            continue

        # Strip engine/library version references so VPX 10.8 / Core.vbs 3.55 do not trigger.
        filtered = _ENGINE_VER_RE.sub(" ", cbody)
        if "core.vbs" in filtered.casefold():
            continue

        matched_ver: str | None = None
        is_bare_phrase = False
        kw_m = _HEADER_KW_VER_RE.search(filtered)
        if kw_m:
            matched_ver = _is_valid_table_version_value(kw_m.group(1))
            if matched_ver and filtered.strip().casefold() == kw_m.group(0).strip().casefold():
                is_bare_phrase = True
        if matched_ver is None:
            v_m = _HEADER_V_VER_RE.search(filtered)
            if v_m:
                matched_ver = _is_valid_table_version_value("v" + v_m.group(1))
                if matched_ver and filtered.strip().casefold() == v_m.group(0).strip().casefold():
                    is_bare_phrase = True
        if matched_ver is None:
            bare_m = _HEADER_BARE_VER_RE.match(filtered)
            if bare_m:
                matched_ver = _is_valid_table_version_value(bare_m.group(1))

        if not matched_ver:
            continue

        norm_ver = matched_ver.lstrip("vV").casefold()
        if is_bare_phrase and norm_ver in seen_header_bare_vers:
            continue
        seen_header_bare_vers.add(norm_ver)

        snippet = _clean_comment_snippet(cbody)
        if not snippet:
            continue
        _add_hint(header_hints, f"{snippet} (header comment)")
        if len(decl_hints) + len(header_hints) >= 3:
            break

    combined: list[str] = []
    for item in decl_hints + header_hints:
        if item not in combined:
            combined.append(item)
        if len(combined) >= 3:
            break
    return combined
