@echo off
SETLOCAL EnableDelayedExpansion

REM VPX 10.9 per-table-folder HiScore generator for PinUP Popper Close Script.
REM Keeps 10.8's pinemhi.ini completely untouched by running PINemHi against a
REM tiny temporary pinemhi.ini pointing at THIS table's pinmame\nvram\ folder.
REM
REM Usage from Popper's VPX 10.9 Close Script (after PUPCLOSER.EXE):
REM   CALL "[STARTDIR]Scripts\hiscore_vpx109.bat" "[?ROM?]" "[GAMENAME]" "[?GameType?]" "[GAMEFULLNAME]"

REM --- Adjust paths below to match your cabinet ---
SET "PINemHiPath=C:\PinUPSystem\Utils\PINemHi"
SET "ImageMagick=C:\PinUPSystem\Utils\ImageMagick"
SET "PINemHiHS=%PINemHiPath%\Text"
SET "PINemHiPNG=%PINemHiPath%\PNGs"
SET "Background=highscore_background.png"
SET "Zexepath=C:\Program Files\7-Zip"
SET "POPVPMedia=C:\PinUPSystem\POPMedia\Visual Pinball X\DMD"
SET "Suffix="
SET "Font=C:\PinUPSystem\Utils\Fonts\RubikMonoOneRegular-6pqq.ttf"
SET "Video_Font=C:\\PinUPSystem\\Utils\\Fonts\\HIGHSPEED.TTF"
SET "HiScoreDir=C:\PinUPSystem\Scripts"
SET "LogPath=C:\PinUPSystem\Scripts\logs\debug.log"
REM --- End user configuration ---

IF NOT EXIST "%PINemHiHS%" mkdir "%PINemHiHS%"

SET "ORIG_ROM=%~1"
SET "ROM_NAME=%~1"
SET "GAME_NAME=%~2"
SET "GAME_TYPE=%~3"
SET "GAME_FULL=%~4"

IF "%ROM_NAME%"=="" exit /B
IF "%GAME_FULL%"=="" exit /B

REM Resolve per-table VPX 10.9 subfolder paths from [GAMEFULLNAME]
FOR %%F IN ("%GAME_FULL%") DO SET "TABLE_DIR=%%~dpF"
SET "NVRamPath=%TABLE_DIR%pinmame\nvram"
SET "UserPath=%TABLE_DIR%user"
SET "AliasPath=%TABLE_DIR%pinmame\alias.txt"

ECHO VPX 10.9 HiScore start (%GAME_NAME%, ROM=%ROM_NAME%, Dir=%TABLE_DIR%)>> "%LogPath%"

REM Resolve ROM alias from this table's pinmame\alias.txt when present
IF EXIST "%AliasPath%" (
    FOR /F "usebackq tokens=1,2 delims=," %%i IN ("%AliasPath%") DO (
        IF /I "%%i"=="%ROM_NAME%" (
            SET "ROM_NAME=%%j"
            ECHO Found per-table aliased ROM, using !ROM_NAME!>> "%LogPath%"
        )
    )
)

SET "OUTPUT=%POPVPMedia%"
REM Keep cache filename keyed to the table's original ROM/alias so variants (e.g. [BW]) don't collide
SET "TEMPTXT=%ORIG_ROM%"

IF /I "%GAME_TYPE%"=="UltraDMD" GOTO ULTRADMD
IF /I "%ROM_NAME:~-4%"==".txt" GOTO POSTIT
GOTO NVRAM

:ULTRADMD
ECHO Getting VPX 10.9 UltraDMD High Score>> "%LogPath%"
IF NOT EXIST "%UserPath%\VPReg.stg" exit /B
@echo HIGHEST SCORES>"%PINemHiHS%\%TEMPTXT%.txt"
"%Zexepath%\7z.exe" x -y -o"%PINemHiHS%" "%UserPath%\VPReg.stg" "%ORIG_ROM%" >NUL 2>&1
IF NOT EXIST "%PINemHiHS%\%ORIG_ROM%" (
    DEL /Q "%PINemHiHS%\%TEMPTXT%.txt" 2>NUL
    exit /B
)
FOR /L %%G IN (1,1,4) DO (
    IF EXIST "%PINemHiHS%\%ORIG_ROM%\HighScore%%GName" more "%PINemHiHS%\%ORIG_ROM%\HighScore%%GName">>"%PINemHiHS%\%TEMPTXT%.txt"
    IF EXIST "%PINemHiHS%\%ORIG_ROM%\HighScore%%G" more "%PINemHiHS%\%ORIG_ROM%\HighScore%%G">>"%PINemHiHS%\%TEMPTXT%.txt"
    echo.>>"%PINemHiHS%\%TEMPTXT%.txt"
)
rmdir "%PINemHiHS%\%ORIG_ROM%" /s /q 2>NUL
FOR %%I IN ("%PINemHiHS%\%TEMPTXT%.txt") DO IF %%~zI==0 DEL "%PINemHiHS%\%TEMPTXT%.txt"
IF EXIST "%PINemHiHS%\%TEMPTXT%.txt" CALL python "%HiScoreDir%\reformat_scores.py" "%PINemHiHS%\%TEMPTXT%.txt" "%PINemHiHS%\%TEMPTXT%.txt" UltraDMD
GOTO PNG

:POSTIT
ECHO Getting VPX 10.9 PostIt High Score>> "%LogPath%"
IF NOT EXIST "%UserPath%\%ORIG_ROM%" exit /B
SET "var[0]=0"
SET /a idx=0
FOR /F "usebackq delims=" %%I IN ("%UserPath%\%ORIG_ROM%") DO (
    SET "var[!idx!]=%%I"
    SET /a idx+=1
)
@echo HIGHEST SCORES:>"%PINemHiHS%\%TEMPTXT%.txt"
SET /a "HSN=idx-5"
SET /a "HS=idx-10"
:WhilePostIt
IF %HSN% EQU %idx% GOTO EndWhilePostIt
    CALL echo %%var[!HSN!]%% %%var[!HS!]%%>>"%PINemHiHS%\%TEMPTXT%.txt"
    SET /a HSN+=1
    SET /a HS+=1
    GOTO WhilePostIt
:EndWhilePostIt
CALL python "%HiScoreDir%\reformat_scores.py" "%PINemHiHS%\%TEMPTXT%.txt" "%PINemHiHS%\%TEMPTXT%.txt" PostIt
GOTO PNG

:NVRAM
ECHO Getting VPX 10.9 PinMAME NVRAM High Score>> "%LogPath%"
SET "TMPINI_DIR=%PINemHiPath%\vpx109_tmp"
IF NOT EXIST "%TMPINI_DIR%" mkdir "%TMPINI_DIR%"

REM Handle aliased ROMs: VPinMAME writes <alias>.nv (e.g. afm_113bw.nv) while PINemHi expects <base_rom>.nv
SET "RUN_NVRAM_DIR=%NVRamPath%"
IF EXIST "%NVRamPath%\%ORIG_ROM%.nv" (
    IF /I NOT "%ORIG_ROM%"=="%ROM_NAME%" (
        COPY /Y "%NVRamPath%\%ORIG_ROM%.nv" "%TMPINI_DIR%\%ROM_NAME%.nv" >NUL
        SET "RUN_NVRAM_DIR=%TMPINI_DIR%"
    )
) ELSE (
    IF NOT EXIST "%NVRamPath%\%ROM_NAME%.nv" exit /B
)

REM Generate a tiny temporary pinemhi.ini in a scratch dir so 10.8's pinemhi.ini is untouched
(
    echo [paths]
    echo VP=%RUN_NVRAM_DIR%\
    echo FP=C:\Future Pinball\fpRAM\
    echo [options]
    echo replays=1
    echo hiscores=1
    echo buyins=0
) > "%TMPINI_DIR%\pinemhi.ini"

PUSHD "%TMPINI_DIR%"
FOR /F "usebackq delims=" %%A IN ("%PINemHiPath%\supported.txt") DO (
    IF /I "%%A"=="%ROM_NAME%" (
        "%PINemHiPath%\pinemhi.exe" %ROM_NAME%.nv>"%PINemHiHS%\%TEMPTXT%.txt"
    )
)
POPD
IF EXIST "%TMPINI_DIR%\%ROM_NAME%.nv" DEL /Q "%TMPINI_DIR%\%ROM_NAME%.nv" 2>NUL
FOR %%I IN ("%PINemHiHS%\%TEMPTXT%.txt") DO IF %%~zI==0 DEL "%PINemHiHS%\%TEMPTXT%.txt"
GOTO PNG

:PNG
IF NOT EXIST "%PINemHiHS%\%TEMPTXT%.txt" GOTO DONE
SET "CompResults=Not Checked"
IF EXIST "%PINemHiHS%\%TEMPTXT%-done.txt" (
    FOR /F "skip=1 tokens=*" %%G IN ('FC "%PINemHiHS%\%TEMPTXT%-done.txt" "%PINemHiHS%\%TEMPTXT%.txt"') DO SET "CompResults=%%G"
)
IF "%CompResults%"=="FC: no differences encountered" (
    ECHO High score is unchanged!>> "%LogPath%"
    DEL "%PINemHiHS%\%TEMPTXT%.txt"
)
IF EXIST "%PINemHiHS%\%TEMPTXT%.txt" (
    ECHO New High Score detected. Generating video...>> "%LogPath%"
    CALL python "%HiScoreDir%\text_to_video.py" --text_color #ff5820 --text_speed 120 "%PINemHiHS%\%TEMPTXT%.txt" "%OUTPUT%\%GAME_NAME%%Suffix%-new.mp4" "%Video_Font%"
    MOVE /Y "%PINemHiHS%\%TEMPTXT%.txt" "%PINemHiHS%\%TEMPTXT%-done.txt"
)
IF EXIST "%OUTPUT%\%GAME_NAME%%Suffix%-new.mp4" (
    MOVE /Y "%OUTPUT%\%GAME_NAME%%Suffix%-new.mp4" "%OUTPUT%\%GAME_NAME%%Suffix%.mp4" 2>> "%LogPath%"
)
IF EXIST "%PINemHiPNG%\%TEMPTXT%.png" (
    "%ImageMagick%\composite.exe" "%PINemHiPNG%\%TEMPTXT%.png" "%PINemHiPNG%\%Background%" -gravity center "%OUTPUT%\%GAME_NAME%%Suffix%.png"
    DEL "%PINemHiPNG%\%TEMPTXT%.png"
)

:DONE
ECHO VPX 10.9 HiScore processing complete>> "%LogPath%"
exit /B
