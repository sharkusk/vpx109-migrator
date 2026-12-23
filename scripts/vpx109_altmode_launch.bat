@ECHO OFF
REM PinUP Popper Launch Script example for VPX 10.9 with [ALTMODE] support.
REM Paste into Popper Setup -> Emulators -> Visual Pinball X 10.9 -> Launch Script
REM (or call from Popper). No registry edits or restore_settings.bat required!
REM
REM Supported Popper [ALTMODE] values:
REM   backglass  - disable built-in PUP plugin so the table's .directb2s runs
REM   origsound  - disable AltSound (use original ROM audio) + disable PUP
REM   altsound   - explicitly enable AltSound plugin
REM
REM Optional dual-mode FullDMD (.nix + Popper KeepDisplays video):
REM   Uncomment the INI_ARG line below if you created VPinballX_Popper.ini.

START "" "[STARTDIR]Launch\VPXSTARTER.exe" 30 10 60 "Visual Pinball Player" 2
CD /d "[DIREMU]"

SET "VPXARGS="
REM SET "VPXARGS=-Ini "%APPDATA%\VPinballX\10.9\VPinballX_Popper.ini""

IF /I "[ALTMODE]"=="backglass" SET "VPXARGS=%VPXARGS% -c Plugin.PUP.Enable=0"
IF /I "[ALTMODE]"=="origsound" SET "VPXARGS=%VPXARGS% -c Plugin.AltSound.Enable=0 -c Plugin.PUP.Enable=0"
IF /I "[ALTMODE]"=="altsound"  SET "VPXARGS=%VPXARGS% -c Plugin.AltSound.Enable=1"

START /min "" VPinballX_BGFX64.exe %VPXARGS% -play "[GAMEFULLNAME]"
