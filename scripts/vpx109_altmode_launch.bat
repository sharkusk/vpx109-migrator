@ECHO OFF
REM PinUP Popper Launch Script for VPX 10.9 with [ALTMODE] support.
REM Paste into Popper Setup -> Emulators -> Visual Pinball X 10.9 -> Launch Script.
REM
REM VPX 10.9.0 RC4 does not support a -c command-line flag (unknown flags cause VPX
REM to abort immediately on startup, which makes Popper's VPXSTARTER wait/hang).
REM Instead, AltMode launches copy the table's <TableName>.ini (if present) to
REM %TEMP%\VPinballX_altmode_table.ini, toggle [Plugin.PUP] / [Plugin.AltSound],
REM and pass -TableIni. Because -TableIni sits at the highest settings layer, it
REM overrides both global VPinballX.ini AND any per-table [Plugin.PUP] Enable = 1,
REM while keeping all other per-table settings (Priority.B2S=35, POV, LUT, PinMAME)
REM and leaving your real .ini files untouched.
REM
REM Supported Popper [ALTMODE] values:
REM   backglass  - disable built-in PUP plugin so the table's .directb2s runs
REM   origsound  - disable AltSound (use original ROM audio) + disable PUP
REM   altsound   - explicitly enable AltSound plugin

START "" "[STARTDIR]Launch\VPXSTARTER.exe" 30 10 60 "Visual Pinball Player" 2
CD /d "[DIREMU]"

SET "VPXARGS="
SET "ALT_PATCH="
IF /I "[ALTMODE]"=="backglass" SET "ALT_PATCH=Plugin.PUP=0"
IF /I "[ALTMODE]"=="origsound" SET "ALT_PATCH=Plugin.AltSound=0;Plugin.PUP=0"
IF /I "[ALTMODE]"=="altsound"  SET "ALT_PATCH=Plugin.AltSound=1"

IF NOT DEFINED ALT_PATCH GOTO :LAUNCH

SET "VPX_FILE=[GAMEFULLNAME]"
SET "ALT_INI=%TEMP%\VPinballX_altmode_table.ini"

powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$src=[System.IO.Path]::ChangeExtension($env:VPX_FILE,'.ini'); $dst=$env:ALT_INI; $lines=if(Test-Path -LiteralPath $src){[System.IO.File]::ReadAllLines($src)}else{@()}; foreach($kv in ($env:ALT_PATCH -split ';')){ $s,$v=$kv -split '='; $hdr='['+$s+']'; $in=$false; $sec=$false; $done=$false; $out=@(); foreach($l in $lines){ $t=$l.Trim(); if($t -match '^\[.*\]$'){ if($in -and -not $done){ $out+=('Enable = '+$v); $done=$true }; $in=($t -ieq $hdr); if($in){ $sec=$true }; $out+=$l } elseif($in -and $t -match '^Enable\s*='){ $out+=('Enable = '+$v); $done=$true } else { $out+=$l } }; if($in -and -not $done){ $out+=('Enable = '+$v); $done=$true }; if(-not $sec){ $out+=''; $out+=$hdr; $out+=('Enable = '+$v) }; $lines=$out }; [System.IO.File]::WriteAllLines($dst, [string[]]$lines, [System.Text.UTF8Encoding]::new($false))"

IF EXIST "%ALT_INI%" SET VPXARGS=-TableIni "%ALT_INI%"

:LAUNCH
START /min "" VPinballX_BGFX64.exe %VPXARGS% -play "[GAMEFULLNAME]"
